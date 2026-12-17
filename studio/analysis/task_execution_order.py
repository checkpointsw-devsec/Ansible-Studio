"""Order literal Ansible tasks and track host-variable writers up to a selected consumer."""
from dataclasses import dataclass, replace
import json
import shlex

from studio.project.documents import _plain
from studio.variables.project_variables import protected
from studio.project.source_workspace import action_of, line_of, role_directory
from studio.variables.variable_context import node_at


@dataclass(frozen=True)
class TaskContext:
    via: tuple
    bindings: tuple
    guards: tuple
    private: bool
    seen: frozenset
    roles: tuple = ()
    loops: tuple = ()


@dataclass(frozen=True)
class TaskSite:
    path: str
    trail: tuple
    line: int
    name: str
    section: str
    via: tuple
    bindings: tuple
    roles: tuple
    guards: tuple
    position: int
    loops: tuple = ()
    private: bool = False

    @property
    def key(self):
        return json.dumps([self.via, self.path, self.trail, self.name], ensure_ascii=False, separators=(",", ":"))

    def describe(self):
        return dict(id=self.key, path=self.path, trail=list(self.trail), line=self.line, name=self.name,
                    section=self.section, guards=list(self.guards), protected=self.private,
                    via=[dict(path=p, line=n) for p, n, _ in self.via])


def task_guards(task, path, inherited):
    gates = list(inherited)
    when = task.get("when", [])
    values = when if isinstance(when, list) else [when]
    location = f"{path} · line {line_of(task)}"
    if any(v is False or isinstance(v, str) and v.strip().lower() == "false" for v in values):
        gates.append("Skipped by a literal condition at " + location)
    elif any(v is not True and not (isinstance(v, str) and v.strip().lower() == "true") for v in values):
        gates.append("The when condition is evaluated at " + location)
    if "loop" in task or any(str(k).startswith("with_") for k in task):
        gates.append("Depends on the loop at " + location)
    if task.get("run_once") or task.get("delegate_facts") or "delegate_to" in task:
        gates.append("Host selection or delegation is determined at " + location)
    tags = task.get("tags") or []
    if "never" in (tags if isinstance(tags, list) else [tags]):
        gates.append("Requires an explicit tag selection at " + location)
    return tuple(dict.fromkeys(gates))


@dataclass(frozen=True)
class PlayOccurrence:
    path: str
    index: int
    via: tuple
    bindings: tuple
    guards: tuple
    private: bool = False
    issue: str = ""


def play_sequence(scopes, entry):
    """Expand literal playbook imports while preserving their variables and positions."""
    result = []
    def visit(path, via, bindings, guards, private, seen):
        for i, play in enumerate(scopes.defs.documents.get(path, []) or []):
            if not isinstance(play, dict):
                continue
            if len(result) >= 512:
                if len(result) == 512:
                    result.append(PlayOccurrence(path, i, via, bindings, guards, private, "Play expansion limit"))
                return
            if "hosts" in play:
                result.append(PlayOccurrence(path, i, via, bindings, guards, private))
                continue
            edge = scopes.edges_at.get((path, (i,)), {})
            target = edge.get("target")
            if target not in scopes.playbooks or target in seen or len(seen) >= 48:
                result.append(PlayOccurrence(path, i, via, bindings, guards, private, "Unresolved playbook import"))
                continue
            owner = scopes.addresses.get((path, (i, "vars")))
            inherited = (*bindings, (owner, 12)) if owner else bindings
            visit(target, (*via, (path, edge["line"], (i,))), inherited, task_guards(play, path, guards),
                  private or bool(play.get("no_log")), seen | {target})
    visit(entry, (), (), (), False, {entry})
    return result


class ExecutionOrder:
    def __init__(self, scopes, entry, slot, host, name, sequence):
        self.scopes = scopes
        self.docs = scopes.defs.documents
        self.entry, self.slot, self.host, self.name = entry, slot, host, name
        self.book, self.play = (sequence[slot].path, sequence[slot].index) if 0 <= slot < len(sequence) else (entry, 0)
        self.sites, self.writes, self.known_names = [], [], set()
        self.count = 0
        self.truncated = False
        self.notifications = set()
        self.handler_groups = {}
        self.flushing = False
        for index, occurrence in enumerate(sequence[:slot+1]):
            play = self.docs[occurrence.path][occurrence.index]
            if occurrence.issue:
                self.possible(occurrence.path, line_of(play), occurrence.issue, occurrence.guards, private=occurrence.private)
            else:
                self.walk_play(occurrence, play, index == slot)

    def possible(self, path, line, source, guards, rank=19, private=False):
        if self.name:
            self.write(rank, path, line, source, "Runtime assignment", None,
                       (*guards, source + " may supply this variable."), private, runtime=True)

    def write(self, rank, path, line, scope, owner, value, guards, private, runtime=False):
        if scope != "register" and any(reason.startswith("Skipped by a literal") for reason in guards):
            return
        masked = private or protected(self.name, value)
        row = dict(path=path, line=line, scope=scope, owner=owner, value=None if masked or runtime else _plain(value),
                   protected=bool(masked), runtime=runtime, conditional=list(dict.fromkeys(guards)))
        self.writes.append((rank, (len(self.writes), 0, ""), path, row))

    def binding(self, path, trail, rank):
        owner = self.scopes.addresses.get((path, (*trail, "vars")))
        return ((owner, rank),) if owner else ()

    def walk_play(self, occurrence, play, selected):
        path, index, guards, via = occurrence.path, occurrence.index, occurrence.guards, occurrence.via
        seen = frozenset({path})
        applies = self.scopes.model.match(play["hosts"])("host", self.host)
        if not selected and applies is False:
            return
        if not selected and applies is not True:
            guards = (*guards, "The preceding play uses a runtime host pattern.")
        private = occurrence.private or bool(play.get("no_log"))
        bindings = self.binding(path, (index,), 12) + occurrence.bindings
        context = TaskContext(via, bindings, guards, private, seen)
        def section(key):
            self.walk_list(path, (index, key), selected, key, context)

        self.notifications = set()
        self.handler_groups = {(path, (index, "handlers")): context}
        roles = play.get("roles") or []
        for i, _ in enumerate(roles if isinstance(roles, list) else []):
            trail = (index, "roles", i)
            edge = self.scopes.edges_at.get((path, trail), {})
            self.role_handlers(path, trail, edge, replace(context, bindings=bindings+self.binding(path, trail, 20)))
        section("pre_tasks")
        self.flush_handlers(guards)
        for i, role in enumerate(roles if isinstance(roles, list) else []):
            trail = (index, "roles", i)
            node = role if isinstance(role, dict) else {}
            role_guards = task_guards(node, path, guards) if node else guards
            role_context = replace(context, bindings=bindings+self.binding(path, trail, 20),
                                   guards=role_guards, private=private or bool(node.get("no_log")))
            self.walk_include(path, trail, self.scopes.edges_at.get((path, trail), {}), selected, "roles", role_context)
        section("tasks")
        self.flush_handlers(guards)
        section("post_tasks")
        self.flush_handlers(guards, selected)

    def role_handlers(self, path, trail, edge, context):
        target = edge.get("target", "")
        role = role_directory(target)
        if not role:
            return
        entry = node_at(self.docs[path], trail)
        config = entry if isinstance(entry, dict) else {}
        action = config.get(action_of(config))
        if isinstance(action, dict):
            config = action
        filename = config.get("handlers_from", "main")
        if not isinstance(filename, str):
            return
        base = f"{role}/handlers/{filename}"
        source = next((p for p in (base, base+".yml", base+".yaml") if isinstance(self.docs.get(p), list)), None)
        if source:
            caller = (*context.via, (path, edge["line"], trail))
            self.handler_groups[source, ()] = replace(context, via=caller, seen=context.seen | {source})

    def flush_handlers(self, guards, selected=False):
        if self.flushing or not (selected or self.notifications):
            return
        labels, self.notifications = self.notifications, set()
        self.flushing = True
        try:
            for (path, prefix), context in list(self.handler_groups.items()):
                reasons = tuple(dict.fromkeys((*context.guards, *guards, "Handler execution depends on notification and flush order.")))
                self.walk_list(path, prefix, selected, "handlers", replace(context, guards=reasons),
                               handler_labels=None if selected else labels)
        finally:
            self.flushing = False

    def walk_include(self, path, trail, edge, selected, section, context):
        target = edge.get("target")
        line = edge.get("line", line_of(node_at(self.docs[path], trail)))
        if target in context.seen or len(context.seen) >= 48 or not isinstance(self.docs.get(target), list):
            self.possible(path, line, "Unresolved or recursive task include", context.guards, private=context.private)
            return
        node = node_at(self.docs[path], trail)
        if isinstance(node, dict):
            action = action_of(node)
            for key in (action, "args"):
                options = node.get(key)
                apply = options.get("apply") if isinstance(options, dict) else None
                if isinstance(apply, dict):
                    context = replace(context, guards=task_guards(apply, path, context.guards),
                                      private=context.private or bool(apply.get("no_log")),
                                      bindings=context.bindings+self.binding(path, (*trail, key, "apply"), 16))
        if edge.get("kind") == "role":
            context = replace(context, roles=(*context.roles, *sorted(self.scopes.role_owners(edge))))
            self.role_handlers(path, trail, edge, context)
        caller = replace(context, via=(*context.via, (path, line, trail)), seen=context.seen | {target})
        self.walk_list(target, (), selected, section, caller)

    def walk_list(self, path, prefix, selected, section, context, handler_labels=None):
        tasks = node_at(self.docs[path], prefix)
        if not isinstance(tasks, list):
            return
        for index, task in enumerate(tasks):
            if not isinstance(task, dict):
                continue
            if handler_labels is not None and "*" not in handler_labels:
                listen = task.get("listen") or []
                names = {str(task.get("name", "")), *(str(n) for n in (listen if isinstance(listen, list) else [listen]))}
                if names.isdisjoint(handler_labels):
                    continue
            if self.count >= 6000:
                if not self.truncated:
                    self.possible(path, line_of(task), "Task expansion limit", context.guards)
                self.truncated = True
                return
            self.count += 1
            trail = (*prefix, index)
            action = action_of(task)
            short = action.split(".")[-1]
            args = task.get(action)
            label = str(task.get("name") or action or "Block")
            hidden = context.private or bool(task.get("no_log"))
            gates = task_guards(task, path, context.guards)
            local = context.bindings + self.binding(path, trail, 16 if "block" in task else 17)
            local_loops = context.loops
            if "loop" in task or any(str(k).startswith("with_") for k in task):
                control = task.get("loop_control") or {}
                if isinstance(control, dict):
                    aliases = [control.get("loop_var", "item"), control.get("index_var")]
                    if control.get("extended"):
                        aliases.append("ansible_loop")
                    local_loops += tuple((n, path, line_of(task)) for n in aliases if isinstance(n, str))
            notify = task.get("notify")
            if notify and not any(g.startswith("Skipped by a literal") for g in gates):
                for topic in notify if isinstance(notify, list) else [notify]:
                    if isinstance(topic, str):
                        self.notifications.add("*" if "{{" in topic or "{%" in topic else topic.split(" : ")[-1])
            child = replace(context, guards=gates, private=hidden, bindings=local, loops=local_loops)
            if selected:
                self.sites.append(TaskSite(path, trail, line_of(task), label, section, context.via, local, context.roles,
                                           gates, len(self.writes), local_loops, hidden))
            if "block" in task:
                rescue = bool(task.get("rescue"))
                block_gates = (*gates, "A rescued failure can skip later tasks in this block.") if rescue else gates
                self.walk_list(path, (*trail, "block"), selected, section, replace(child, guards=block_gates))
                self.walk_list(path, (*trail, "rescue"), selected, section,
                               replace(child, guards=(*gates, "The rescue section requires a failed task.")))
                self.walk_list(path, (*trail, "always"), selected, section, child)
            elif short in ("include_tasks", "import_tasks", "include_role", "import_role"):
                rank = 20 if short.endswith("role") else (21 if short == "include_tasks" else 16)
                inherited = replace(child, bindings=context.bindings+self.binding(path, trail, rank))
                self.walk_include(path, trail, self.scopes.edges_at.get((path, trail), {}), selected, section, inherited)
            elif short == "meta" and args == "flush_handlers" and self.notifications:
                self.flush_handlers(gates)
            elif short == "set_fact":
                for values in (args, task.get("args")):
                    if isinstance(values, dict):
                        self.known_names.update(k for k in values if isinstance(k, str) and k != "cacheable")
                        if any(isinstance(k, str) and ("{{" in k or "{%" in k) for k in values):
                            self.possible(path, line_of(task), "Computed fact name", gates, private=hidden)
                        if self.name and self.name in values:
                            self.write(19, path, line_of(values, self.name), "set_fact", label, values[self.name], gates, hidden)
                    elif isinstance(values, str) and values.strip():
                        try:
                            fields = {item.split("=", 1)[0] for item in shlex.split(values) if "=" in item}
                        except ValueError:
                            fields = set()
                        if fields and all(k.isidentifier() for k in fields):
                            self.known_names.update(fields)
                            if self.name in fields:
                                self.write(19, path, line_of(task), "set_fact", label, None, gates, hidden, runtime=True)
                        else:
                            self.possible(path, line_of(task), "Free-form set_fact", gates, private=hidden)
            elif short == "include_vars":
                edge = self.scopes.edges_at.get((path, trail), {})
                target = edge.get("target")
                values = self.docs.get(target)
                namespace = args.get("name") if isinstance(args, dict) else None
                if isinstance(namespace, str) and namespace.isidentifier():
                    self.known_names.add(namespace)
                    if namespace == self.name:
                        self.write(18, path, line_of(task), "include_vars", label, values, gates, hidden, runtime=not isinstance(values, dict))
                elif isinstance(values, dict) and not namespace:
                    self.known_names.update(k for k in values if isinstance(k, str))
                    if self.name in values:
                        self.write(18, target, line_of(values, self.name), "include_vars", label, values[self.name], gates, hidden)
                else:
                    self.possible(path, line_of(task), "Runtime variable file", gates, rank=18, private=hidden)
            register = task.get("register")
            if isinstance(register, str):
                self.known_names.add(register)
                if register == self.name:
                    self.write(19, path, line_of(task, "register"), "register", label, None, gates, hidden, runtime=True)
