"""Static bindings at a YAML or Jinja use, including each literal caller of a shared file."""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
import posixpath
import re

from studio.project.project_data import _validated
from studio.analysis.reference_scan import _fragments, _part
from studio.project.source_workspace import _paths, action_of, line_of, role_directory
from studio.variables.variable_sources import _Inventory


def node_at(document, trail):
    value = document
    for part in trail:
        try:
            value = value[part]
        except (KeyError, IndexError, TypeError):
            return None
    return value


@dataclass(frozen=True)
class CallerScope:
    path: str
    line: int
    play: int | None
    owners: frozenset
    via: tuple = ()
    runtime: frozenset = frozenset()
    uncertain: str = ""


class CallerScopes:
    def __init__(self, definitions, inventory=""):
        self.defs = definitions
        self.inventory = inventory
        self.model = _Inventory()
        if inventory:
            try:
                self.model.add(inventory, _validated(definitions.documents[inventory], "inventory"))
            except (KeyError, ValueError):
                self.inventory = ""
        self.addresses = {(o["path"], tuple(o["trail"])): o["id"] for o in definitions.owners.values()}
        self.records = defaultdict(dict)
        for record in definitions.records:
            self.records[record["owner"]][record["name"]] = record
        self.incoming, self.play_files = defaultdict(list), defaultdict(set)
        self.dynamic = []
        self.edges_at = {}
        self.playbooks = set(definitions.graph.playbooks)
        self.task_trails = {(s["path"], tuple(s["trail"])) for s in definitions.graph.symbols}
        for edge in definitions.graph.edges:
            kind, target = edge["kind"], edge.get("target")
            if kind in ("tasks", "role", "variables", "playbook"):
                self.edges_at[edge["source"], tuple(edge["trail"])] = edge
            if target and kind in ("tasks", "template", "role", "variables", "playbook"):
                self.incoming[target].append(edge)
                trail = edge["trail"]
                if kind == "variables" and len(trail) >= 2 and trail[1] == "vars_files":
                    owner = self.addresses.get((target, ()))
                    if owner:
                        self.play_files[edge["source"], edge["play"]].add(owner)
            elif edge["status"] == "runtime" and kind in ("tasks", "template", "role", "variables", "playbook"):
                self.dynamic.append(edge)
        self.cache = {}
        self.play_owners = {}
        self.name_cache = {}
        self.runtime_cache = {}
        self.dependencies = {}

    def _inventory_owners(self, path, play):
        target = play.get("hosts", "")
        literal = target if isinstance(target, str) else ""
        hosts = set()
        if self.inventory:
            applies = self.model.match(target)
            hosts = {h for h in self.model.hosts if applies("host", h) is True}
        result = set()
        for owner in self.defs.owners.values():
            scope, label, source = owner["scope"], owner["label"], owner["path"]
            if scope in ("host file", "group file"):
                folder = "group_vars" if scope == "group file" else "host_vars"
                parts = PurePosixPath(source).parts
                parent = "/".join(parts[:parts.index(folder)])
                if parent not in {posixpath.dirname(path), posixpath.dirname(self.inventory) if self.inventory else None}:
                    continue
                group = scope == "group file"
            elif scope in ("inventory group", "inventory host") and source == self.inventory:
                group = scope == "inventory group"
            else:
                continue
            if (group and label == "all") or (not group and literal == label):
                result.add(owner["id"])
            elif hosts and hosts <= (self.model.members[label] if group else {label}):
                result.add(owner["id"])
        return result

    def role_owners(self, edge):
        role = role_directory(edge["target"])
        node = node_at(self.defs.documents[edge["source"]], edge["trail"])
        settings = node if isinstance(node, dict) else {}
        action = settings.get(action_of(settings))
        if isinstance(action, dict):
            settings = action
        result = set()
        for owner in self.defs.owners.values():
            if owner["label"] != role or owner["scope"] not in ("role defaults", "role vars"):
                continue
            section = owner["scope"].split()[-1]
            selected = settings.get(section + "_from", "main")
            if not isinstance(selected, str):
                continue
            short = PurePosixPath(owner["path"]).relative_to(PurePosixPath(role) / section)
            if str(short) in (selected, selected + ".yml", selected + ".yaml") or short.parts[0] == selected:
                result.add(owner["id"])
        return result

    def _possible_dynamic_caller(self, path):
        for edge in self.dynamic:
            dynamic = r"{{.*?}}|{%.*?%}|{#.*?#}"
            pattern = re.sub(dynamic, "STUDIO_DYNAMIC", edge["label"], flags=re.S)
            entry = re.sub(dynamic, "STUDIO_DYNAMIC", str(edge.get("entry", "main")), flags=re.S)
            for candidate in _paths(edge["source"], edge["kind"], pattern, entry):
                if re.fullmatch(re.escape(candidate).replace("STUDIO_DYNAMIC", ".*"), path):
                    return True
        return False

    def earlier_tasks(self, path, trail):
        """Yield potential predecessors, including tasks in the preceding branches of a block."""
        document = self.defs.documents[path]

        def items(prefix, stop=None):
            rows = node_at(document, prefix)
            if isinstance(rows, list):
                for i, task in enumerate(rows[:stop]):
                    if isinstance(task, dict):
                        yield (*prefix, i), task

        sections = ("pre_tasks", "roles", "tasks", "post_tasks", "handlers")
        if path in self.playbooks and len(trail) > 1 and trail[1] in sections:
            for section in sections[:sections.index(trail[1])]:
                if section != "roles":
                    yield from items((trail[0], section))
        for size in range(1, len(trail) + 1):
            prefix = trail[:size]
            if (path, prefix) not in self.task_trails:
                continue
            yield from items(prefix[:-1], prefix[-1])
            branch = trail[size] if size < len(trail) else None
            if branch in ("rescue", "always"):
                yield from items((*prefix, "block"))
            if branch == "always":
                yield from items((*prefix, "rescue"))

    def _task_writes(self, path, trail, task, seen, depth=0):
        key = path, trail
        if key in seen:
            return set()
        seen.add(key)
        if len(seen) > 3000 or depth >= 64:
            return {"*"}
        action = action_of(task)
        short = action.split(".")[-1]
        args = task.get(action)
        written = {task["register"]} if isinstance(task.get("register"), str) else set()
        if short == "set_fact":
            if isinstance(args, str) and args.strip():
                written.add("*")
            for values in (args, task.get("args")):
                if isinstance(values, dict):
                    written.update(k for k in values if isinstance(k, str) and k != "cacheable")
        if short in ("include_vars", "include_tasks", "import_tasks", "include_role", "import_role"):
            edge = self.edges_at.get(key, {})
            target = edge.get("target")
            other = self.defs.documents.get(target)
            if short == "include_vars" and isinstance(args, dict) and isinstance(args.get("name"), str):
                name = args["name"]
                written.add(name if name.isidentifier() else "*")
            elif isinstance(other, dict) and short == "include_vars":
                written.update(k for k in other if isinstance(k, str))
            elif isinstance(other, list):
                for i, child in enumerate(other):
                    if isinstance(child, dict):
                        written.update(self._task_writes(target, (i,), child, seen, depth+1))
            else:
                written.add("*")
        for branch in ("block", "rescue", "always"):
            rows = task.get(branch)
            if isinstance(rows, list):
                for i, child in enumerate(rows):
                    if isinstance(child, dict):
                        written.update(self._task_writes(path, (*trail, branch, i), child, seen, depth+1))
        return written

    def preceding_roles(self, path, trail):
        if path not in self.playbooks or len(trail) < 2 or trail[1] not in ("roles", "tasks", "post_tasks", "handlers"):
            return
        roles = node_at(self.defs.documents[path], (trail[0], "roles"))
        if isinstance(roles, list):
            count = trail[2] if trail[1] == "roles" and len(trail) > 2 else len(roles)
            for i in range(count):
                yield self.edges_at.get((path, (trail[0], "roles", i)), {})

    def _runtime_names(self, path, trail):
        active = [trail[:i] for i in range(1, len(trail) + 1) if (path, trail[:i]) in self.task_trails]
        if not active and not (len(trail) > 2 and trail[1] == "roles"):
            return frozenset()
        leaf = active[-1] if active else trail[:3]
        if (path, leaf) not in self.runtime_cache:
            seen, writes = set(), set()
            for before, task in self.earlier_tasks(path, leaf):
                writes.update(self._task_writes(path, before, task, seen))
            for edge in self.preceding_roles(path, leaf):
                target = edge.get("target")
                tasks = self.defs.documents.get(target)
                if isinstance(tasks, list):
                    for i, task in enumerate(tasks):
                        if isinstance(task, dict):
                            writes.update(self._task_writes(target, (i,), task, seen))
                else:
                    writes.add("*")
            self.runtime_cache[path, leaf] = frozenset(writes)
        names = set(self.runtime_cache[path, leaf])
        for prefix in active:
            task = node_at(self.defs.documents[path], prefix)
            field = trail[len(prefix)] if len(trail) > len(prefix) else ""
            if field == "loop" or str(field).startswith("with_"):
                continue
            if "loop" in task or any(str(k).startswith("with_") for k in task):
                loop = task.get("loop_control") or {}
                if isinstance(loop, dict):
                    names.update(str(v) for v in (loop.get("loop_var", "item"), loop.get("index_var")) if v)
        return frozenset(names)

    def for_use(self, path, trail):
        key = path, tuple(trail)
        if key not in self.cache:
            self.cache[key] = self._callers(path, tuple(trail), frozenset())
        return self.cache[key]

    def _callers(self, path, trail, ancestors):
        local = set()
        for i in range(len(trail) + 1):
            prefix = trail[:i]
            for address in (prefix, (*prefix, "vars")):
                identifier = self.addresses.get((path, address))
                if identifier:
                    local.add(identifier)
        runtime = self._runtime_names(path, trail)
        document = self.defs.documents.get(path)
        index = trail[0] if trail and isinstance(trail[0], int) else None
        play = node_at(document, (index,)) if index is not None else None
        if path in ancestors or len(ancestors) >= 64:
            return [CallerScope(path, 1, None, frozenset(local), uncertain="Recursive or deeply nested include.")]
        result = []
        if path in self.playbooks and isinstance(play, dict):
            if "hosts" in play:
                local.update(self.play_files[path, index])
                if (path, index) not in self.play_owners:
                    self.play_owners[path, index] = self._inventory_owners(path, play)
                local.update(self.play_owners[path, index])
            # An imported playbook may also be run directly.
            result.append(CallerScope(path, line_of(play), index, frozenset(local), runtime=runtime))
        for edge in self.incoming[path]:
            own = local | (self.role_owners(edge) if edge["kind"] == "role" else set())
            if edge["kind"] in ("role", "tasks"):
                node = node_at(self.defs.documents[edge["source"]], edge["trail"])
                if isinstance(node, dict):
                    for key in (action_of(node), "args"):
                        applied = self.addresses.get((edge["source"], (*edge["trail"], key, "apply", "vars")))
                        if applied:
                            own.add(applied)
            site = (edge["source"], edge["line"])
            parents = self._callers(edge["source"], tuple(edge["trail"]), ancestors | {path})
            for parent in parents:
                result.append(replace(parent, owners=parent.owners | own, via=(*parent.via, site), runtime=parent.runtime | runtime))
            if len(result) > 128:
                return [CallerScope(path, 1, None, frozenset(local), uncertain="Too many possible caller paths.")]
        if not result or self._possible_dynamic_caller(path):
            result.append(CallerScope(path, 1, None, frozenset(local), runtime=runtime, uncertain="Calling play depends on runtime inputs."))
        return result

    def names(self, context):
        if context.owners not in self.name_cache:
            self.name_cache[context.owners] = Counter(n for o in context.owners for n in self.records[o])
        return self.name_cache[context.owners]

    def dependents(self, context, variable):
        if context.owners not in self.dependencies:
            dependents = defaultdict(set)
            for o in context.owners:
                for name, record in self.records[o].items():
                    pending = [record["value"]]
                    while pending:
                        value = pending.pop()
                        if isinstance(value, dict):
                            pending.extend(value.values())
                        elif isinstance(value, list):
                            pending.extend(value)
                        elif isinstance(value, str):
                            for _, tokens in _fragments(value, False):
                                words = [t[0] for t in tokens]
                                for i, word in enumerate(words):
                                    if word == "vars" and (part := _part(words, i+1)):
                                        dependents[part[0]].add(name)
                                    elif word.isidentifier() and (not i or words[i-1] not in (".", "|", "is")):
                                        dependents[word].add(name)
            self.dependencies[context.owners] = dependents
        found, pending = {variable}, [variable]
        while pending:
            for name in self.dependencies[context.owners].get(pending.pop(), ()):
                if name not in found:
                    found.add(name)
                    pending.append(name)
        return found

    def sources(self, context, name):
        return [dict(path=self.defs.owners[o]["path"], line=self.records[o][name]["line"],
                     scope=self.defs.owners[o]["scope"], label=self.defs.owners[o]["label"])
                for o in sorted(context.owners) if name in self.records[o]]


class ReplacementReview:
    def __init__(self, definitions, owner, name, replacement, same_name):
        inventory_bound = owner["scope"] in ("inventory group", "inventory host", "host file", "group file")
        inventories = sorted({o["path"] for o in definitions.owners.values()
                              if o["scope"] in ("inventory host", "inventory group")}) if inventory_bound else []
        self.scopes = [CallerScopes(definitions, path) for path in inventories or [""]]
        self.owner, self.name, self.replacement = owner, name, replacement
        self.counts = Counter()
        self.possible = set()
        self.eligible = self.remaining = 0
        self.inventory_override = owner["scope"] in ("file", "host file", "group file") and any(
            r["owner"] != owner["id"] and definitions.owners[r["owner"]]["scope"] in
            ("inventory host", "inventory group", "host file", "group file") for r in same_name
        )

    def inspect(self, path, row, trail):
        contexts = [(scopes, c) for scopes in self.scopes for c in scopes.for_use(path, trail)]
        document = self.scopes[0].defs.documents.get(path)
        for i in range(len(trail)):
            parent = node_at(document, trail[:i])
            if isinstance(parent, dict) and parent.get("no_log") not in (None, False, "false", "no", "off"):
                row.setdefault("reason", "Protected task or play. Review this reference in its source.")
                break
        affected = any(self.owner["id"] in c.owners for _, c in contexts)
        uncertain = any(c.uncertain for _, c in contexts)
        external = self.owner["scope"] in ("file", "host file", "group file", "inventory host", "inventory group")
        bound_elsewhere = all(any(self.name in scopes.records[o] for o in c.owners) for scopes, c in contexts)
        row["affected"] = bool(affected or uncertain or (external and not bound_elsewhere))
        common = None
        callers = []
        for scopes, context in contexts:
            bindings = scopes.records
            original = {o for o in context.owners if self.name in bindings[o]}
            runtime_old = self.name in context.runtime or "*" in context.runtime
            known = original == {self.owner["id"]} and not (self.inventory_override or runtime_old or context.uncertain)
            names = scopes.names(context)
            if self.owner["id"] in context.owners:
                self.possible.update(names)
            choices = {n for n, count in names.items() if count == 1 and n not in context.runtime} if known else set()
            # Rewriting the replacement's own defining expression would introduce a self-reference.
            for i, part in enumerate(trail):
                if isinstance(part, str) and scopes.addresses.get((path, trail[:i])) in context.owners:
                    choices.difference_update(scopes.dependents(context, part))
            common = choices if common is None else common & choices
            sources = scopes.sources(context, self.replacement) if self.replacement else []
            caller = dict(path=context.path, line=context.line, play=context.play, inventory=scopes.inventory, sources=sources,
                          via=[dict(path=p, line=n) for p, n in context.via])
            if runtime_old or self.replacement in context.runtime:
                caller["reason"] = "A loop or earlier task can supply this name at runtime."
            elif not known:
                caller["reason"] = context.uncertain or "The selected definition is outside this caller or may be overridden."
            elif self.replacement and self.replacement not in choices:
                caller["reason"] = ("The replacement has several possible definitions." if len(sources) > 1
                                    else "Replacing this use would reference its own definition, directly or through another variable." if sources
                                    else "No reachable definition of the replacement in this caller.")
            callers.append(caller)
        row["callers"] = callers
        if not affected:
            row.setdefault("reason", "The selected definition is outside the known calling scope.")
        elif any(c.get("reason") for c in callers):
            row.setdefault("reason", next(c["reason"] for c in callers if c.get("reason")))
        if row.get("reason"):
            if row["affected"]:
                self.remaining += 1
            return
        choices = common or set()
        choices.discard(self.name)
        self.counts.update(choices)
        self.eligible += 1
