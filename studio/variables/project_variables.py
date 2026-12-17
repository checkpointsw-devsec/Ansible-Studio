"""Variable definitions and read-only use reports for all editable project sources."""

import hashlib
import json
import keyword
import re
from pathlib import PurePosixPath

from studio.project.documents import _dump, _plain, _same, _simple
from studio.project.project_data import _apply, _kind
from studio.analysis.reference_scan import scan
from studio.refactor.rename_files import project_files
from studio.variables.variable_context import ReplacementReview
from studio.project.source_workspace import SourceIndex, action_of, line_of, parsed_source, role_directory, source_name
from studio.variables.variable_sources import _protected

_NAME = re.compile(r"[A-Za-z_]\w*", re.ASCII)


def protected(key, value):
    if _protected(str(key), value):
        return True
    if isinstance(value, dict):
        return any(protected(k, v) for k, v in value.items())
    if isinstance(value, list):
        return any(protected("", v) for v in value)
    return False


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Definitions:
    def __init__(self, project, drafts=None):
        self.texts, self.skipped = project_files(project)
        for name, text in (drafts or {}).items():
            self.texts[source_name(name)] = text
        self.documents = {}
        self.graph = SourceIndex(self.texts)
        for name, text in list(self.texts.items()):
            try:
                document = parsed_source(name, text)
                self.documents[name] = document
                self.graph.collect(name, document)
            except (ValueError, RecursionError):
                self.skipped.append({"path": name, "reason": "Protected, invalid or unsupported source."})
                del self.texts[name]
        self.collect_owners()

    @classmethod
    def from_index(cls, texts, documents, graph, skipped):
        instance = cls.__new__(cls)
        instance.texts, instance.documents = texts, documents
        instance.graph, instance.skipped = graph, skipped
        instance.collect_owners()
        return instance

    def collect_owners(self):
        self.owners, self.records = {}, []
        self.revisions = {name: digest(self.texts[name]) for name in self.documents}
        variable_files = {edge.get("target") for edge in self.graph.edges if edge["kind"] == "variables"}
        for path, document in self.documents.items():
            parts = PurePosixPath(path).parts
            role = role_directory(path)
            try:
                kind = _kind(path)[1]
            except ValueError:
                kind = ""
            if kind == "inventory" and isinstance(document, dict):
                self.inventory(path, document, [])
            elif isinstance(document, list):
                is_play = path in self.graph.playbooks
                if is_play:
                    for i, play in enumerate(document):
                        if not isinstance(play, dict):
                            continue
                        imported = play.get("import_playbook", play.get("ansible.builtin.import_playbook"))
                        if imported is not None:
                            self.add(path, [i, "vars"], "playbook import", str(imported), play.get("vars"), play_index=i)
                        if "hosts" in play:
                            self.add(
                                path,
                                [i, "vars"],
                                "play",
                                str(play.get("name") or f"Play {i+1}"),
                                play.get("vars"),
                                play_index=i,
                            )
                            roles = play.get("roles") or []
                            for index, entry in enumerate(roles if isinstance(roles, list) else []):
                                if isinstance(entry, dict) and isinstance(entry.get("vars"), dict):
                                    self.add(path, [i, "roles", index, "vars"], "role parameters",
                                             str(entry.get("role") or "Role"), entry["vars"], play_index=i)
                            for section in ("pre_tasks", "tasks", "post_tasks", "handlers"):
                                self.tasks(path, play.get(section), [i, section], i)
                else:
                    self.tasks(path, document, [])
            elif isinstance(document, dict) or (
                document is None and path.lower().endswith((".yaml", ".yml"))
            ):
                if role and len(parts) > len(PurePosixPath(role).parts):
                    area = parts[len(PurePosixPath(role).parts)]
                    if area in ("defaults", "vars"):
                        self.add(path, [], "role " + area, role, document)
                        continue
                if kind == "variables" or path in variable_files:
                    scope, target = "file", path
                    for folder, typ in (("group_vars", "group file"), ("host_vars", "host file")):
                        if folder in parts[:-1]:
                            rest = parts[parts.index(folder) + 1 :]
                            scope, target = typ, (PurePosixPath(rest[0]).stem if len(rest) == 1 else rest[0])
                    self.add(path, [], scope, target, document)

    def add(self, path, trail, scope, label, values, play_index=None, task_index=None):
        if values is not None and not isinstance(values, dict):
            return
        identifier = json.dumps([path, trail], ensure_ascii=False, separators=(",", ":"))
        owner = dict(
            id=identifier,
            path=path,
            trail=trail,
            scope=scope,
            label=label,
            play=play_index,
            task=task_index,
            revision=self.revisions[path],
        )
        self.owners[identifier] = owner
        for key, value in (values or {}).items():
            if not isinstance(key, str) or not _NAME.fullmatch(key):
                continue
            private = protected(key, value)
            self.records.append(
                dict(
                    owner=identifier,
                    name=key,
                    line=line_of(values, key),
                    value=None if private else _plain(value),
                    editable=not private and _simple(value),
                )
            )

    def tasks(self, path, items, trail, play=None):
        if not isinstance(items, list):
            return
        for i, task in enumerate(items):
            if not isinstance(task, dict) or task.get("no_log"):
                continue
            self.add(
                path,
                [*trail, i, "vars"],
                "task",
                str(task.get("name") or f"Task {i+1}"),
                task.get("vars"),
                play,
                i if len(trail) == 2 and trail[1] == "tasks" else None,
            )
            action = action_of(task)
            if action.split(".")[-1] in ("include_tasks", "include_role"):
                for key in (action, "args"):
                    options = task.get(key)
                    apply = options.get("apply") if isinstance(options, dict) else None
                    if isinstance(apply, dict) and isinstance(apply.get("vars"), dict) and not apply.get("no_log"):
                        self.add(path, [*trail, i, key, "apply", "vars"], "include apply",
                                 str(task.get("name") or action), apply["vars"], play)
            for section in ("block", "rescue", "always"):
                self.tasks(path, task.get(section), [*trail, i, section], play)

    def inventory(self, path, groups, trail):
        for name, group in groups.items():
            if not isinstance(group, dict):
                continue
            self.add(path, [*trail, name, "vars"], "inventory group", name, group.get("vars"))
            hosts = group.get("hosts") or {}
            for host, values in hosts.items() if isinstance(hosts, dict) else ():
                self.add(path, [*trail, name, "hosts", host], "inventory host", host, values)
            children = group.get("children")
            if isinstance(children, dict):
                self.inventory(path, children, [*trail, name, "children"])

    def find(self, request, replacement=None):
        name = request["name"]
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise ValueError("Choose a variable name.")
        owner = self.owners[request["owner"]]
        definitions = [r for r in self.records if r["name"] == name]
        if not any(r["owner"] == owner["id"] for r in definitions):
            raise ValueError("The selected definition changed. Refresh variables.")
        target = replacement or name
        impact = ReplacementReview(self, owner, name, replacement, definitions)
        refs, edits = [], {}
        for path, text in self.texts.items():
            if name not in text:
                continue
            template = not path.lower().endswith((".yaml", ".yml"))
            try:
                changed, rows = scan(
                    text,
                    [name],
                    [target],
                    template=template,
                    inspect=lambda row, trail: impact.inspect(path, row, trail),
                )
            except ValueError:
                self.skipped.append({"path": path, "reason": "Could not safely scan this source."})
                continue
            for row in rows:
                refs.append(dict(path=path, **row))
            if changed != text:
                edits[path] = changed
        stamp = digest(
            json.dumps(
                [owner["id"], name, [(p, digest(t)) for p, t in sorted(self.texts.items())]],
                ensure_ascii=False,
            )
        )
        return dict(references=refs, definitions=definitions, skipped=self.skipped, revision=stamp,
                    replacements=[dict(name=n, uses=count) for n, count in sorted(impact.counts.items())],
                    conditional=sorted(impact.possible - set(impact.counts) - {name}),
                    eligible=impact.eligible, remaining=impact.remaining), edits

    def change(self, request):
        owner = self.owners[request["owner"]]
        name, action = request["name"], request["operation"]
        if not _NAME.fullmatch(name) or keyword.iskeyword(name) or action not in ("add", "edit", "remove"):
            raise ValueError("Choose a valid variable name and operation.")
        if request.get("revision") != owner["revision"]:
            raise ValueError("The definition changed. Refresh variables.")
        path = owner["path"]
        record = next((r for r in self.records if r["owner"] == owner["id"] and r["name"] == name), None)
        if (action == "add") == bool(record):
            raise ValueError("This name already exists or its definition has changed.")
        if record and not record["editable"]:
            raise ValueError("This variable is protected or uses advanced YAML.")
        edits = {}
        if action == "remove":
            replacement = request.get("replacement") or None
            if replacement and (
                replacement == name or not any(r["name"] == replacement for r in self.records)
            ):
                raise ValueError("Choose a different, existing replacement variable.")
            review, edits = self.find(request, replacement)
            if review["revision"] != request.get("review"):
                raise ValueError("Variable uses changed. Review them again.")
            if replacement and not review["eligible"]:
                raise ValueError("The replacement has no verified uses in the affected callers.")
            if replacement and review["remaining"]:
                if not request.get("keepDefinition"):
                    raise ValueError("Some uses need manual review. Keep the definition when staging verified replacements.")
                return {"changes": edits, "before": {p: self.texts[p] for p in edits}, "keptDefinition": True}
        text = edits.get(path, self.texts[path])
        doc = parsed_source(path, text)
        if doc is None:
            doc = {}
        node = doc
        for part in owner["trail"]:
            if isinstance(node, dict) and node.get(part) is None:
                node[part] = {}
            node = node[part]
        if not _simple(node):
            raise ValueError("Edit advanced YAML in the source view.")
        if action == "remove":
            del node[name]
        else:
            value = request.get("value")
            if protected(name, value):
                raise ValueError("Use the protected variable editor for credentials.")
            if record and _same(node[name], value):
                return {"changes": {}, "before": {}}
            node[name] = _apply(node.get(name), value)
        edits[path] = _dump(doc, text)
        return {"changes": edits, "before": {p: self.texts[p] for p in edits}}


def variable_request(project, route, request):
    scope = Definitions(project, request.get("drafts"))
    if route == "workspace-definitions":
        return {"owners": list(scope.owners.values()), "records": scope.records, "skipped": scope.skipped}
    if route == "workspace-uses":
        return scope.find(request, request.get("replacement"))[0]
    return scope.change(request)
