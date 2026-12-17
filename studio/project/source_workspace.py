"""Static project navigation. Opening a source never evaluates Ansible or Jinja."""

from collections import defaultdict
from difflib import unified_diff
from pathlib import Path, PurePosixPath
import hashlib
import posixpath
import re

from studio.project.documents import _KEYWORDS, _load, _plain, _yaml, task_file
from studio.project.project_data import _check_path
from studio.project.ini_source import candidate, check_inventory_file, inventory_name, permitted_inventory
from studio.refactor.rename_files import (
    _EXTENSIONS,
    _current,
    _read,
    _validate_part,
    _validate_text,
    commit_files,
    project_files,
)


def source_name(name):
    if not isinstance(name, str) or not name or "\\" in name:
        raise ValueError("Choose a project-relative source path with forward slashes.")
    for part in name.split("/"):
        _validate_part(part)
    if PurePosixPath(name).suffix.lower() not in _EXTENSIONS:
        raise ValueError("Choose a YAML or Jinja source file.")
    return name


def editable_source_name(name):
    if isinstance(name, str) and candidate(name):
        return inventory_name(name)
    return source_name(name)


def protect_source(text):
    _validate_text(text)
    if re.search(r"-----BEGIN [^\n]*PRIVATE KEY|://[^\s/:@]+:[^\s/@]+@", text):
        raise ValueError("This source contains inline credentials.")


def parsed_source(name, text):
    protect_source(text)
    if not name.lower().endswith((".yaml", ".yml")):
        return None
    document = _load(text)
    _plain(document)
    return document


def permitted_text(name, text):
    if candidate(name):
        return permitted_inventory(name, text)
    try:
        parsed_source(name, text)
    except ValueError as exc:
        # A syntax error is precisely when a reviewer needs access to the source.
        if not str(exc).startswith("Invalid YAML"):
            raise
        if re.search(
            r"(?im)^\s*[- ]*(?:[\w-]*[_-])?(?:password|passwd|secret|token|private_key|api_key)\s*:\s*[^#{\s]",
            text,
        ):
            raise ValueError("This source contains inline credentials.") from None


def mask_no_log(name, text):
    """Mask whole no_log mappings without shifting any subsequent source lines."""
    hidden = set()
    if "no_log" in text:
        if not name.lower().endswith((".yaml", ".yml")):
            raise ValueError("Protected source.")
        try:
            nodes = [_yaml().compose(text)]
            seen = set()
            while nodes:
                node = nodes.pop()
                if node is None or id(node) in seen:
                    continue
                seen.add(id(node))
                if node.id == "mapping":
                    if any(key.value == "no_log" and str(value.value).lower() not in ("false", "no", "off", "0")
                           for key, value in node.value):
                        start = node.start_mark.line
                        fragment = text[node.start_mark.index:node.end_mark.index].rstrip()
                        hidden.update(range(start, start + max(1, len(fragment.splitlines()))))
                    else:
                        nodes.extend(value for _, value in node.value)
                elif node.id == "sequence":
                    nodes.extend(node.value)
        except Exception as exc:
            raise ValueError("Protected source could not be separated.") from exc
    if hidden:
        lines = text.splitlines(keepends=True)
        for i in hidden:
            if i < len(lines):
                ending = lines[i][len(lines[i].rstrip("\r\n")):]
                lines[i] = "# Hidden by no_log" + ending
        text = "".join(lines)
    return text, bool(hidden)


def read_source(root, name):
    name = editable_source_name(name)
    path = check_inventory_file(root, name) if candidate(name) else _check_path(root, name)
    text = _read(path)
    permitted_text(name, text)
    return {"path": name, "text": text}


def new_source(root, name):
    name = editable_source_name(name)
    if _check_path(root, name).exists():
        raise FileExistsError("That source already exists.")
    return {"path": name, "original": None, "text": "[all]\n" if candidate(name) else ""}


def compare_source(root, name, original, draft, *, basis=None, form=None, forms=None):
    try:
        latest = read_source(root, name)["text"]
    except FileNotFoundError:
        latest = None
    if candidate(name):
        permitted_inventory(name, draft, unfinished=True)
    else:
        permitted_text(name, draft)

    def diff(text, label, base=original):
        return "".join(
            unified_diff(
                (base or "").splitlines(keepends=True), (text or "").splitlines(keepends=True),
                "original/" + name, label + "/" + name
            )
        )[:120000]

    result = {"latest": latest, "diskDiff": diff(latest, "disk"), "draftDiff": diff(draft, "draft")}
    if form is not None and form != basis:
        permitted_text(name, form)
        result["formDiff"] = diff(form, "form", basis)
    if forms:
        result["formDiffs"] = []
        for variant in forms:
            owner, content = source_name(variant["owner"]), variant["text"]
            permitted_text(name, content)
            result["formDiffs"].append({"owner": owner, "diff": diff(content, "form")})
    return result


def source_revision(text):
    return None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def save_sources(root, changes, originals=None, *, save=False, revisions=None):
    if not isinstance(changes, dict) or not changes:
        raise ValueError("Select source drafts to review.")
    if revisions is not None:
        if originals is not None or not isinstance(revisions, dict) or changes.keys() != revisions.keys():
            raise ValueError("Each selected draft needs its original revision.")
        originals = {}
        for name, revision in revisions.items():
            try:
                original = read_source(root, name)["text"]
            except FileNotFoundError:
                original = None
            if source_revision(original) != revision:
                raise FileExistsError(f"{name} changed on disk. Compare the draft with disk before saving.")
            originals[name] = original
    if not isinstance(originals, dict) or changes.keys() != originals.keys():
        raise ValueError("Select source drafts and their original versions.")
    diffs, truncated = {}, []
    for name, value in changes.items():
        editable_source_name(name)
        if candidate(name):
            check_inventory_file(root, name)
            if originals[name] is not None:
                permitted_inventory(name, originals[name])
        permitted_text(name, value)
        _current(root, name, originals[name])
        diff = unified_diff(
            (originals[name] or "").splitlines(keepends=True),
            value.splitlines(keepends=True),
            "saved/" + name,
            "draft/" + name,
        )
        content = "".join(diff)
        if len(content) > 120000:
            truncated.append(name)
        diffs[name] = content[:120000]
    if save:
        commit_files(root, changes, originals, inventories=True)
    return {"paths": sorted(changes), "diffs": diffs, "truncated": truncated}


def line_of(node, key=None):
    try:
        if key is None:
            return node.lc.line + 1
        position = node.lc.item(key) if isinstance(node, list) else node.lc.key(key)
        return position[0] + 1
    except (AttributeError, IndexError, KeyError, TypeError):
        return 1


def role_directory(name):
    parts = PurePosixPath(name).parts
    if "roles" in parts:
        pos = parts.index("roles")
        if len(parts) > pos + 2:
            return "/".join(parts[: pos + 2])
    return ""


def action_of(task):
    return next(
        (
            str(key)
            for key in task
            if key not in _KEYWORDS
            and not str(key).startswith("with_")
            and key not in ("block", "rescue", "always")
        ),
        "",
    )


def _paths(owner, kind, value, entry="main"):
    parent = posixpath.dirname(owner)
    role = role_directory(owner)
    if kind == "role":
        roots = [posixpath.join(parent, "roles", value), posixpath.join("roles", value)]
        if role:
            roots.append(posixpath.join(posixpath.dirname(role), value))
        if value.startswith(("./", "../")):
            roots.insert(0, posixpath.join(parent, value))
        candidates = [posixpath.join(base, "tasks", entry) for base in roots]
    else:
        folder = {"template": "templates", "variables": "vars", "file": "files"}.get(kind)
        candidates = []
        if folder and role:
            candidates.append(posixpath.join(role, folder, value))
        if folder:
            candidates.extend((posixpath.join(parent, folder, value), posixpath.join(folder, value)))
        candidates.append(posixpath.join(parent, value))
        if role and kind == "tasks":
            candidates.append(posixpath.join(role, "tasks", value))
    for candidate in candidates:
        candidate = posixpath.normpath(candidate)
        yield candidate
        if kind == "role" and not posixpath.splitext(candidate)[1]:
            yield candidate + ".yml"
            yield candidate + ".yaml"


class SourceIndex:
    asset_links = False

    def __init__(self, names):
        self.names = set(names)
        self.symbols = []
        self.playbooks = []
        self.edges = []
        self.handlers = defaultdict(list)

    def link(self, owner, node, key, kind, value, play, task=None, entry="main", trail=()):
        if not isinstance(value, str) or not value:
            return
        edge = dict(source=owner, line=line_of(node, key), kind=kind, label=value, play=play, task=task, trail=list(trail))
        if kind == "role":
            edge["entry"] = entry
        if any(mark in value + str(entry) for mark in ("{{", "{%", "{#")):
            edge["status"] = "runtime"
        elif kind == "handler":
            edge["status"] = "unresolved"
        else:
            target = next((p for p in _paths(owner, kind, value, str(entry)) if p in self.names), None)
            if target:
                edge.update(target=target, targetLine=1, status="resolved")
            else:
                edge["status"] = "external or missing" if kind == "role" else "missing"
        self.edges.append(edge)

    def tasks(self, owner, items, play, section, nested=False, trail=()):
        if not isinstance(items, list):
            return
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            action = action_of(item)
            short = action.split(".")[-1]
            name = str(item.get("name") or action or "Block")
            position = index if not nested and (section == "tasks" or play is None) else None
            self.symbols.append(
                dict(
                    path=owner,
                    line=line_of(item),
                    name=name,
                    module=action,
                    trail=[*trail, index],
                    play=play,
                    task=position,
                    section=section,
                )
            )
            if section == "handlers":
                names = item.get("listen", [])
                for label in [name, *(names if isinstance(names, list) else [names])]:
                    if isinstance(label, str):
                        self.handlers[label].append((owner, line_of(item), play))
            value = item.get(action)
            if short in (
                "import_tasks",
                "include_tasks",
                "include_vars",
                "template",
                "copy",
                "import_role",
                "include_role",
            ):
                kind = {
                    "template": "template",
                    "copy": "file",
                    "include_vars": "variables",
                    "import_role": "role",
                    "include_role": "role",
                }.get(short, "tasks")
                key = {"template": "src", "file": "src", "role": "name"}.get(kind, "file")
                argument = value.get(key) if isinstance(value, dict) else value
                entry = value.get("tasks_from", "main") if isinstance(value, dict) else "main"
                if short != "copy" or (self.asset_links and isinstance(value, dict) and str(value.get("remote_src", False)).lower() in ("false", "no", "off", "0")):
                    self.link(owner, item, action, kind, argument, play, position, entry, (*trail, index))
            notify = item.get("notify", [])
            for number, label in enumerate(notify if isinstance(notify, list) else [notify]):
                if isinstance(label, str) and label:
                    self.link(owner, item, "notify", "handler", label, play, position, trail=(*trail, index))
                    if isinstance(notify, list):
                        edge = self.edges[-1]
                        edge["line"] = max(edge["line"], line_of(notify, number))
            for block in ("block", "rescue", "always"):
                self.tasks(owner, item.get(block), play, section, True, (*trail, index, block))

    def collect(self, owner, document):
        if not isinstance(document, list):
            return
        if not any(
            isinstance(v, dict)
            and any(k in v for k in ("hosts", "import_playbook", "ansible.builtin.import_playbook"))
            for v in document
        ):
            section = "handlers" if "handlers" in PurePosixPath(owner).parts[:-1] else "tasks"
            self.tasks(owner, document, None, section)
            return
        self.playbooks.append(owner)
        for index, play in enumerate(document):
            if not isinstance(play, dict):
                continue
            for key, value in play.items():
                if str(key).split(".")[-1] == "import_playbook":
                    self.link(owner, play, key, "playbook", value, index, trail=(index,))
            for field, kind in (("roles", "role"), ("vars_files", "variables")):
                values = play.get(field, [])
                for pos, value in enumerate(values if isinstance(values, list) else [values]):
                    trail = (index, field, pos) if isinstance(values, list) else (index, field)
                    if isinstance(value, dict):
                        self.link(owner, value, "role", kind, value.get("role"), index, trail=trail)
                    elif isinstance(value, str):
                        self.link(owner, play, field, kind, value, index, trail=trail)
            for section in ("pre_tasks", "tasks", "post_tasks", "handlers"):
                self.tasks(owner, play.get(section), index, section, trail=(index, section))

    def resolve_handlers(self):
        incoming = defaultdict(list)
        roles = defaultdict(set)
        for edge in self.edges:
            if edge.get("target") and edge["kind"] in ("tasks", "role"):
                incoming[edge["target"]].append((edge["source"], edge["play"]))
                if edge["kind"] == "role":
                    roles[edge["source"], edge["play"]].add(role_directory(edge["target"]))
        for edge in self.edges:
            if edge["kind"] != "handler" or edge["status"] == "runtime":
                continue
            contexts = set()
            pending = [(edge["source"], edge["play"])]
            while pending:
                context = pending.pop()
                if context not in contexts:
                    contexts.add(context)
                    pending.extend(incoming[context[0]])
            allowed = {role_directory(edge["source"])}
            for context in contexts:
                allowed.update(roles[context])
            allowed.discard("")
            label = edge["label"]
            qualifier, sep, bare = label.partition(" : ")
            hits = {
                (name, line)
                for name, line, play in self.handlers[bare if sep else label]
                if ((name, play) in contexts or role_directory(name) in allowed)
                and (not sep or posixpath.basename(role_directory(name)) == qualifier)
            }
            if len(hits) == 1:
                name, line = hits.pop()
                edge.update(target=name, targetLine=line, status="resolved")
            elif hits:
                edge["status"] = "multiple handlers"
                edge["targets"] = [dict(path=p, line=n) for p, n in sorted(hits)]


class LiteralLinks(SourceIndex):
    """Literal arguments and exact source lines for moves and impact analysis."""
    asset_links = True

    def collect(self, owner, document):
        super().collect(owner, document)
        if owner not in self.playbooks:
            return
        for play_index, play in enumerate(document):
            values = play.get("vars_files") if isinstance(play, dict) else None
            if not isinstance(values, list):
                continue
            for index, alternatives in enumerate(values):
                if isinstance(alternatives, list):
                    for position, value in enumerate(alternatives):
                        self.link(owner, alternatives, position, "variables", value, play_index,
                                  trail=(play_index, "vars_files", index, position))

    def link(self, owner, node, key, kind, value, play, task=None, entry="main", trail=()):
        before = len(self.edges)
        super().link(owner, node, key, kind, value, play, task, entry, trail)
        if len(self.edges) != before:
            edge = self.edges[-1]
            edge["field"] = key
            value_node = node.get(key) if isinstance(node, dict) else None
            if isinstance(value_node, dict) and kind != "handler":
                field = {"template": "src", "file": "src", "role": "name"}.get(kind, "file")
                if field in value_node:
                    edge["line"] = line_of(value_node, field)
            elif isinstance(value_node, list) and trail and isinstance(trail[-1], int):
                edge["line"] = line_of(value_node, trail[-1])


def workspace_index(root, overlays=None, launch_names=()):
    inventories = set()
    sources, excluded = project_files(root, inventory_paths=inventories)
    for name, value in (overlays or {}).items():
        editable_source_name(name)
        if candidate(name):
            try:
                check_inventory_file(root, name)
                permitted_inventory(name, value)
                inventories.add(name)
            except ValueError:
                pass
        else:
            sources[name] = value
    result = index_sources(sources, excluded, launch_names)
    result["files"] = sorted(set(result["files"]) | inventories)
    return result


def index_sources(sources, excluded, launch_names=(), *, known_names=None, unreadable=(), tree_complete=True):
    from studio.analysis.project_problems import semantic_problems
    from studio.project.task_canvas import empty_source, task_directory

    documents = {}
    index = SourceIndex(sources if known_names is None else known_names)
    problems = []
    available = []
    for name, text in sources.items():
        try:
            document = parsed_source(name, text)
            index.collect(name, document)
            documents[name] = document
        except (ValueError, RecursionError) as exc:
            message = str(exc)
            mark = re.search(r"line (\d+), column (\d+)", message)
            if not message.startswith("Invalid YAML"):
                excluded.append({"path": name, "reason": "Protected or unsupported source."})
                continue
            problems.append(dict(path=name, line=int(mark[1]) if mark else 1, message=message))
        available.append(name)
    index.resolve_handlers()
    available_set = set(available)
    for edge in index.edges:
        if edge.get("target") and edge["target"] not in available_set:
            if known_names is None or edge["target"] in unreadable:
                edge.pop("target")
                edge["status"] = "protected or unsupported"
            else:
                edge["status"] = "outside the static scan"
        if not tree_complete and edge["status"] in ("missing", "external or missing"):
            edge["status"] = "unverified in partial tree"
        if edge["status"] == "missing":
            problems.append(
                dict(
                    path=edge["source"],
                    line=edge["line"],
                    message="Missing " + edge["kind"] + " file: " + edge["label"],
                )
            )
    findings, runtime = semantic_problems(sources, documents, index, excluded, launch_names)
    problems.extend(findings)
    linked_tasks = {e.get("target") for e in index.edges if e["kind"] in ("role", "tasks")}
    task_files = []
    for path, document in documents.items():
        if not path.lower().endswith((".yml", ".yaml")):
            continue
        linked = path in linked_tasks
        if document is None and (linked or task_directory(path)) and empty_source(sources[path]):
            document = []
        if task_file(path, document, linked):
            task_files.append(path)
    return dict(
        taskFiles=sorted(task_files),
        runtimeInputs=runtime,
        files=sorted(available),
        playbooks=sorted(index.playbooks),
        symbols=index.symbols,
        links=index.edges,
        problems=problems,
        excluded=excluded,
    )
