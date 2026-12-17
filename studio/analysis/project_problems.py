"""Read-only, caller-specific diagnostics for project sources and editor overlays."""

from collections import defaultdict
from difflib import get_close_matches
import posixpath

from ruamel.yaml.nodes import MappingNode, ScalarNode, SequenceNode

from studio.project.documents import _KEYWORDS, _yaml
from studio.analysis.jinja_references import VARIABLE_NAME, expressions
from studio.variables.project_variables import Definitions
from studio.analysis.reference_scan import _source
from studio.project.source_workspace import action_of, line_of, role_directory
from studio.analysis.task_execution_order import play_sequence
from studio.variables.variable_context import CallerScopes, node_at
from studio.variables.variable_sources import _protected


_BARE = {"when", "until", "failed_when", "changed_when"}


def play_at(document, line):
    for i in reversed(range(len(document))):
        if isinstance(document[i], dict) and line_of(document[i]) <= line:
            return i
    return None


class Diagnostics:
    def __init__(self, definitions, launch_names):
        self.defs = definitions
        self.scopes = CallerScopes(definitions)
        self.launch = set(launch_names)
        self.results = {}
        self.edges = defaultdict(list)
        self.symbols = defaultdict(list)
        self.handlers = {}
        self.handler_targets, self.handler_gaps = defaultdict(set), set()
        self.extras = {}
        self.sequences, self.play_writes, self.earlier = {}, {}, {}
        self.private_sites = set()
        self.role_parameters, self.standalone_roles = {}, {}
        self.guarded_sites = {}
        self.inventory_names = {r["name"] for r in definitions.records
                                if definitions.owners[r["owner"]]["scope"] in
                                ("host file", "group file", "inventory host", "inventory group")}
        for edge in definitions.graph.edges:
            self.edges[edge["source"]].append(edge)
            task = node_at(definitions.documents.get(edge["source"]), edge["trail"])
            if edge["kind"] == "role" and edge.get("target"):
                inputs = {definitions.owners[o]["path"] for o in self.scopes.role_owners(edge)}
                handler, _ = self.role_handler_source(edge, task)
                if handler:
                    inputs.add(handler)
                for name in inputs:
                    self.scopes.incoming[name].append(edge)
            if isinstance(task, dict):
                config = task.get(action_of(task))
                site = edge["source"], edge["line"]
                if edge["kind"] == "role" and "role" in task:
                    self.role_parameters[site] = set(task) - _KEYWORDS - {"role", "allow_duplicates"}
                for options in (config, task.get("args")):
                    apply = options.get("apply") if isinstance(options, dict) else None
                    if task.get("no_log") or isinstance(apply, dict) and apply.get("no_log"):
                        self.private_sites.add(site)
        for symbol in definitions.graph.symbols:
            self.symbols[symbol["path"]].append(symbol)

    def role_handler_source(self, edge, task):
        config = task.get(action_of(task), task) if isinstance(task, dict) else {}
        entry = config.get("handlers_from", "main") if isinstance(config, dict) else "main"
        if not isinstance(entry, str) or any(mark in entry for mark in ("{{", "{%")):
            return "", True
        base = f"{role_directory(edge['target'])}/handlers/{entry}"
        source = next((p for p in (base, base+".yml", base+".yaml") if p in self.defs.documents), "")
        return source, bool(not source and entry != "main")

    def caller_play(self, context):
        for path, line in reversed(context.via):
            if path in self.scopes.playbooks:
                index = play_at(self.defs.documents[path], line)
                if index is not None and "hosts" in self.defs.documents[path][index]:
                    return path, index
        return context.path, context.play

    def play_inputs(self, path, index):
        key = path, index
        if key in self.extras:
            return self.extras[key]
        play = node_at(self.defs.documents.get(path), (index,))
        names, unknown = set(), False
        if isinstance(play, dict):
            prompts = play.get("vars_prompt")
            for prompt in prompts if isinstance(prompts, list) else []:
                if isinstance(prompt, dict) and isinstance(prompt.get("name"), str):
                    names.add(prompt["name"])
            for edge in self.edges[path]:
                if edge["play"] != index:
                    continue
                if edge["kind"] == "role" and edge.get("target") and len(edge["trail"]) > 1 and edge["trail"][1] == "roles":
                    for owner in self.scopes.role_owners(edge):
                        names.update(self.scopes.records[owner])
                if edge["kind"] in ("role", "variables") and not edge.get("target"):
                    unknown = True
        self.extras[key] = names, unknown
        return names, unknown

    def earlier_writes(self, entry, play):
        key = entry, play
        if key in self.earlier:
            return self.earlier[key]
        if entry not in self.sequences:
            self.sequences[entry] = play_sequence(self.scopes, entry) if entry in self.scopes.playbooks else []
        names, before = set(), set()
        for occurrence in self.sequences[entry]:
            current = occurrence.path, occurrence.index
            if current == play:
                names.update(before)
            if occurrence.issue:
                before.add("*")
                continue
            if current not in self.play_writes:
                written, visited = set(), set()
                for symbol in self.symbols[occurrence.path]:
                    trail = tuple(symbol["trail"])
                    if symbol["play"] == occurrence.index and len(trail) == 3:
                        task = node_at(self.defs.documents[occurrence.path], trail)
                        written.update(self.scopes._task_writes(occurrence.path, trail, task, visited))
                for edge in self.edges[occurrence.path]:
                    if edge["play"] == occurrence.index and edge["kind"] == "role" and "roles" in edge["trail"]:
                        target = edge.get("target")
                        tasks = self.defs.documents.get(target)
                        if isinstance(tasks, list):
                            for i, task in enumerate(tasks):
                                if isinstance(task, dict):
                                    written.update(self.scopes._task_writes(target, (i,), task, visited))
                        else:
                            written.add("*")
                self.play_writes[current] = written
            before.update(self.play_writes[current])
        self.earlier[key] = names
        return names

    def handler_labels(self, path, index):
        key = path, index
        if key in self.handlers:
            return self.handlers[key]
        labels, visited = defaultdict(set), set()
        unknown = False

        def populate(owner, play, in_handlers=False, role=""):
            nonlocal unknown
            state = owner, play, in_handlers, role
            if state in visited:
                return
            if len(visited) >= 512:
                unknown = True
                return
            visited.add(state)
            for symbol in self.symbols[owner]:
                if symbol["play"] != play or not (in_handlers or symbol["section"] == "handlers"):
                    continue
                task = node_at(self.defs.documents[owner], symbol["trail"])
                listen = task.get("listen", [])
                for label in [task.get("name"), *(listen if isinstance(listen, list) else [listen])]:
                    if isinstance(label, str):
                        if "{{" in label or "{%" in label:
                            unknown = True
                        location = owner, symbol["line"]
                        labels[label].add(location)
                        if role:
                            labels[posixpath.basename(role) + " : " + label].add(location)
            for edge in self.edges[owner]:
                if edge["play"] != play or edge["kind"] not in ("role", "tasks"):
                    continue
                trail, target = edge["trail"], edge.get("target")
                section = in_handlers or len(trail) > 1 and trail[1] == "handlers"
                if not target or target not in self.defs.documents:
                    unknown = True
                    continue
                task = node_at(self.defs.documents[owner], trail)
                if edge["kind"] == "role":
                    source, dynamic = self.role_handler_source(edge, task)
                    unknown = unknown or dynamic
                    if source:
                        populate(source, None, True, role_directory(target))
                elif section and isinstance(task, dict) and action_of(task).split(".")[-1] == "include_tasks":
                    continue
                populate(target, None, section, role_directory(target) if edge["kind"] == "role" else role)
        folder = role_directory(path)
        if folder and index is None:
            source, _ = self.role_handler_source({"target": path}, {})
            if source:
                populate(source, None, True, folder)
        populate(path, index, role=folder)
        self.handlers[key] = labels, unknown
        return labels, unknown

    def report(self, kind, name, path, line, context, reason, runtime=False, suggestion=""):
        key = runtime, path, line, kind, name, reason
        if key not in self.results:
            message = reason + " · " + name
            self.results[key] = dict(kind=kind, name=name, path=path, line=line, message=message, callers=[])
        caller = dict(path=context.path, line=context.line, play=context.play,
                      via=[dict(path=p, line=n) for p, n in context.via])
        if suggestion:
            caller.update(suggestion=suggestion, definitions=self.scopes.sources(context, suggestion))
        if caller not in self.results[key]["callers"]:
            self.results[key]["callers"].append(caller)

    def inspect(self, kind, name, path, line, trail):
        if _protected(name, ""):
            return
        for context in self.scopes.for_use(path, trail):
            if any(site in self.private_sites or name in self.guarded_sites.get(site, ()) for site in context.via):
                continue
            play = self.caller_play(context)
            if kind == "handler":
                labels, unknown = self.handler_labels(*play)
                reference = path, line, name
                if name in labels:
                    self.handler_targets[reference].update(labels[name])
                else:
                    self.handler_gaps.add(reference)
                    uncertain = bool(context.uncertain or unknown)
                    self.report(kind, name, path, line, context,
                                "Handler depends on runtime includes" if uncertain else "Missing handler", uncertain)
                continue
            names = self.scopes.names(context)
            extra, dynamic = self.play_inputs(*play)
            folder = role_directory(path)
            if folder and context.uncertain and not context.via:
                if folder not in self.standalone_roles:
                    owners = self.scopes.role_owners(dict(source=path, target=path, trail=[]))
                    self.standalone_roles[folder] = {n for o in owners for n in self.scopes.records[o]}
                extra = extra | self.standalone_roles[folder]
            if (name in names or name in extra or name in context.runtime or
                    any(name in self.role_parameters.get(site, ()) for site in context.via)):
                continue
            earlier = self.earlier_writes(context.path, play)
            if name in self.launch:
                self.report(kind, name, path, line, context, "Variable supplied at launch", True)
            elif name in earlier or "*" in earlier:
                self.report(kind, name, path, line, context, "An earlier play may supply this host variable", True)
            elif context.uncertain or dynamic or "*" in context.runtime or name in self.inventory_names:
                self.report(kind, name, path, line, context, "Variable depends on caller or inventory", True)
            else:
                candidates = [candidate for candidate in names.keys() | extra if not _protected(candidate, "")]
                similar = get_close_matches(name, candidates, n=1, cutoff=.77)
                self.report(kind, name, path, line, context, "No reachable definition", suggestion=next(iter(similar), ""))

    def yaml_uses(self, path, text):
        tree = _yaml().compose(text)
        active = set()

        def walk(node, trail, guarded, bare=False):
            if id(node) in active or node.tag == "!unsafe":
                return
            active.add(id(node))
            try:
                if isinstance(node, MappingNode):
                    directive = ((path, trail) in self.scopes.task_trails or path in self.scopes.playbooks and
                                 (len(trail) == 1 or len(trail) == 3 and trail[1] == "roles"))
                    task = node_at(self.defs.documents[path], trail) if directive else None
                    if isinstance(task, dict) and task.get("no_log"):
                        return
                    when = task.get("when") if isinstance(task, dict) else None
                    result_name = task.get("register") if isinstance(task, dict) else None
                    local = guarded | set().union(*(expressions(w, True)[1] for w in
                        (when if isinstance(when, list) else [when]) if isinstance(w, str)))
                    for key, child in node.value:
                        if not isinstance(key, ScalarNode) or _protected(key.value, ""):
                            continue
                        field = key.value
                        if directive and field in ("register", "listen"):
                            continue
                        module = ""
                        if trail and (path, trail[:-1]) in self.scopes.task_trails:
                            parent = node_at(self.defs.documents[path], trail[:-1])
                            module = action_of(parent).split(".")[-1] if trail[-1] in ("args", action_of(parent)) else ""
                        condition = directive and field in _BARE or (module, field) in (("debug", "var"), ("assert", "that"))
                        bound = guarded if field == "when" else local
                        if field in ("failed_when", "changed_when", "until") and isinstance(result_name, str):
                            bound = bound | {result_name}
                        yield from walk(child, (*trail, field), bound, condition)
                elif isinstance(node, SequenceNode):
                    preceding = guarded
                    for i, child in enumerate(node.value):
                        yield from walk(child, (*trail, i), preceding, bare)
                        if bare and isinstance(child, ScalarNode):
                            preceding = preceding | expressions(child.value, True)[1]
                elif isinstance(node, ScalarNode) and (bare or "{{" in node.value or "{%" in node.value):
                    raw, _ = _source(text, node)
                    first = node.start_mark.line + 1 + (node.style in ("|", ">"))
                    for name, lineno in expressions(raw, bare)[0]:
                        if name not in guarded:
                            yield name, first+lineno-1, trail
            finally:
                active.remove(id(node))
        if tree is not None:
            yield from walk(tree, (), set())

    def scan(self):
        for path, edges in self.edges.items():
            for edge in edges:
                trail = edge["trail"]
                guards_here = set()
                for i in range(len(trail)+1):
                    ancestor = node_at(self.defs.documents.get(path), trail[:i])
                    if not isinstance(ancestor, dict):
                        continue
                    if ancestor.get("no_log"):
                        self.private_sites.add((path, edge["line"]))
                    when = ancestor.get("when")
                    for expr in when if isinstance(when, list) else [when]:
                        if isinstance(expr, str):
                            guards_here.update(expressions(expr, True)[1])
                self.guarded_sites[path, edge["line"]] = guards_here
        for path, document in self.defs.documents.items():
            text = self.defs.texts[path]
            if path.lower().endswith((".yaml", ".yml")):
                if not self.symbols[path] and "{{" not in text and "{%" not in text:
                    continue
                uses = self.yaml_uses(path, text)
            else:
                uses = ((name, line, ()) for name, line in expressions(text)[0])
            for name, line, trail in uses:
                self.inspect("variable", name, path, line, trail)
        for edge in self.defs.graph.edges:
            if edge["kind"] == "handler" and edge["status"] != "runtime":
                if (edge["source"], edge["line"]) not in self.private_sites:
                    self.inspect("handler", edge["label"], edge["source"], edge["line"], edge["trail"])
                    reference = edge["source"], edge["line"], edge["label"]
                    targets = sorted(self.handler_targets[reference])
                    if targets:
                        if len(targets) == 1:
                            edge.update(target=targets[0][0], targetLine=targets[0][1], status="resolved")
                        else:
                            edge.pop("target", None)
                            edge.update(targets=[dict(path=p, line=n) for p, n in targets], status="multiple handlers")
                        if reference in self.handler_gaps:
                            edge["status"] = "depends on caller"
                    elif reference in self.handler_gaps:
                        edge.pop("target", None)
                        edge.pop("targets", None)
                        edge["status"] = "unresolved"
        findings, runtime = [], []
        for key, row in sorted(self.results.items()):
            suggestions = {c.get("suggestion") for c in row["callers"]}
            if len(suggestions) == 1 and None not in suggestions:
                row["message"] += ". Did you mean " + suggestions.pop() + "?"
            (runtime if key[0] else findings).append(row)
        return findings, runtime


def semantic_problems(texts, documents, graph, skipped, launch_names=()):
    if (not isinstance(launch_names, (tuple, list)) or len(launch_names) > 256 or
            any(not isinstance(n, str) or len(n) > 200 or not VARIABLE_NAME.fullmatch(n) for n in launch_names)):
        raise ValueError("Enter up to 256 variable names supplied at launch.")
    definitions = Definitions.from_index(texts, documents, graph, skipped)
    return Diagnostics(definitions, launch_names).scan()
