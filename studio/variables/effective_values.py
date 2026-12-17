"""Explain the standard static variable sources for one inventory, host and task."""

from collections import defaultdict
from pathlib import PurePosixPath
import json
import posixpath

from studio.project.project_data import _kind, _validated
from studio.variables.project_variables import Definitions, protected
from studio.project.source_workspace import action_of
from studio.analysis.task_execution_order import ExecutionOrder, play_sequence
from studio.analysis.task_inputs import task_inputs
from studio.variables.variable_context import CallerScopes, node_at


def host_groups(inventory):
    direct = defaultdict(set)
    parents = defaultdict(set)
    priorities = {}

    def visit(groups, parent=None):
        for name, node in groups.items():
            if parent:
                parents[name].add(parent)
            node = node or {}
            if not isinstance(node, dict):
                continue
            priority = (node.get("vars") or {}).get("ansible_group_priority", 1)
            if "ansible_group_priority" in (node.get("vars") or {}):
                priorities[name] = priority if isinstance(priority, int) else 1
            for host in node.get("hosts") or {}:
                direct[host].add(name)
            children = node.get("children") or {}
            if isinstance(children, dict):
                visit(children, name)

    visit(inventory)

    def ancestors(name, seen):
        if name in seen:
            return set()
        result = set()
        for parent in parents[name]:
            result.add(parent)
            result.update(ancestors(parent, seen | {name}))
        return result

    def depth(group, seen):
        if group == "all" or group in seen:
            return 0
        return 1 + max((depth(p, seen | {group}) for p in parents[group]), default=0)

    hosts = {}
    for host, names in direct.items():
        membership = set(names)
        for group in names:
            membership.update(ancestors(group, set()))
        if membership <= {"all", "ungrouped"}:
            membership.add("ungrouped")
        membership.add("all")
        hosts[host] = {g: (depth(g, set()), priorities.get(g, 1), g) for g in membership}
    return hosts


def _caller_address(identifier):
    """Keep structural locations so inserting source comments can relocate a pinned call."""
    try:
        book, play, encoded = json.loads(identifier)
        via, path, trail, name = json.loads(encoded)
        return book, play, [(owner, position) for owner, _, position in via], path, trail, name
    except (TypeError, ValueError):
        return None


def launch_extras(data):
    if "extraText" in data:
        raw = data["extraText"]
        if not isinstance(raw, str):
            raise ValueError("Launch extra vars must be a JSON object.")
        try:
            extras = json.loads(raw.strip() or "{}")
        except ValueError:
            raise ValueError("Launch extra vars must be valid JSON.") from None
    else:
        extras = data.get("extra", {})
    if not isinstance(extras, dict):
        raise ValueError("Launch extra vars must be a JSON object.")
    try:
        json.dumps(extras, allow_nan=False)
    except ValueError:
        raise ValueError("Launch extra vars must contain finite JSON values.") from None
    return extras


def effective(project, data):
    return effective_from_definitions(Definitions(project, data.get("drafts")), data)


def effective_from_definitions(definitions, data):
    books = set(definitions.graph.playbooks)
    inventories = []
    for path, doc in definitions.documents.items():
        try:
            if _kind(path)[1] == "inventory" and isinstance(doc, dict) and "plugin" not in doc:
                _validated(doc, "inventory")
                inventories.append(path)
        except ValueError:
            pass
    inventory = data.get("inventory") or next(iter(sorted(inventories)), "")
    hosts = host_groups(definitions.documents[inventory]) if inventory in inventories else {}
    preferred = data.get("preferredHost")
    host = data.get("host") or (preferred if preferred in hosts else next(iter(sorted(hosts)), ""))
    book = data.get("playbook") or next(iter(sorted(books)), "")
    name, extras = data.get("name", ""), launch_extras(data)
    scopes = CallerScopes(definitions, inventory if inventory in inventories else "")
    sequences = {}
    def sequence(entry):
        if entry not in sequences:
            sequences[entry] = play_sequence(scopes, entry)
        return sequences[entry]
    plays = sequence(book)
    playable = [i for i, play in enumerate(plays) if not play.issue]
    pi = int(data.get("play", playable[0] if playable else 0))
    if pi not in playable:
        pi = playable[0] if playable else 0
    hint = data.get("at") or {}
    plans, alternatives = {}, []
    caller_unknown = False
    if hint:
        symbols = [s for s in definitions.graph.symbols if s["path"] == hint.get("path") and s["line"] <= int(hint.get("line", 1))]
        if hint.get("trail") is not None:
            symbols = [s for s in symbols if s["trail"] == hint["trail"]]
        symbol = max(symbols, key=lambda s: (s["line"], len(s["trail"])), default=None)
        if symbol:
            for caller in scopes.for_use(symbol["path"], symbol["trail"]):
                if caller.uncertain:
                    caller_unknown = True
                if caller.path not in books or caller.play is None:
                    continue
                seq = sequence(caller.path)
                for i, occurrence in enumerate(seq):
                    root = caller.path, i
                    direct = occurrence.path == caller.path and occurrence.index == caller.play
                    imported = occurrence.via and occurrence.via[0][0] == caller.path and occurrence.via[0][2] == (caller.play,)
                    if root in plans or occurrence.issue or not (direct or imported):
                        continue
                    plan = plans[root] = ExecutionOrder(scopes, *root, host, name, seq)
                    for site in plan.sites:
                        if site.path == symbol["path"] and list(site.trail) == symbol["trail"]:
                            key = json.dumps([*root, site.key], separators=(",", ":"), ensure_ascii=False)
                            alternatives.append((key, plan, site))
    chosen = next((choice for choice in alternatives if choice[0] == data.get("caller")), None)
    relocated = False
    if not chosen and alternatives and data.get("relocateCaller") and data.get("caller"):
        address = _caller_address(data["caller"])
        matches = [choice for choice in alternatives if address and _caller_address(choice[0]) == address]
        if len(matches) == 1:
            chosen, relocated = matches[0], True
    missing_site = False
    if alternatives:
        _, order, site = chosen or alternatives[0]
        book, pi = order.entry, order.slot
        plays = sequence(book)
        playable = [i for i, p in enumerate(plays) if not p.issue]
    else:
        order = ExecutionOrder(scopes, book, pi, host, name, plays)
        ti = int(data.get("task", 0))
        site = next((s for s in order.sites if s.key == data.get("site")), None)
        missing_site = bool(data.get("site") and site is None and not hint)
        if site is None:
            site = next((s for s in order.sites if s.path == order.book and s.trail == (order.play, "tasks", ti)), None)
        if site is None:
            site = next(iter(order.sites), None)
    def play_data(occurrence):
        return definitions.documents[occurrence.path][occurrence.index]
    play = play_data(plays[pi]) if playable else {}
    top = play.get("tasks") or []
    choices = [dict(id=key, playbook=p.entry, play=p.slot, location=s.describe()) for key, p, s in alternatives]
    meta = dict(inventories=sorted(inventories), inventory=inventory, hosts=sorted(hosts), host=host,
                playbooks=sorted(books), playbook=book,
                plays=[dict(index=i, name=str(play_data(plays[i]).get("name") or f"Play {i+1}"), path=plays[i].path)
                       for i in playable], play=pi,
                tasks=[str(t.get("name") or action_of(t) or f"Task {i+1}") for i,t in enumerate(top) if isinstance(t, dict)],
                task=site.trail[2] if site and site.path == order.book and site.trail[1:2] == ("tasks",) else 0,
                sites=[s.describe() for s in order.sites], site=site.key if site else "",
                consumer=site.describe() if site else None, callers=choices, caller=chosen[0] if chosen else "",
                callerRelocated=relocated,
                taskNames=task_inputs(node_at(definitions.documents[site.path], site.trail)) if site and not site.private and not missing_site else [],
                truncated=order.truncated, missingSite=missing_site,
                names=sorted({r["name"] for r in definitions.records}.union(extras, order.known_names)))
    if missing_site:
        meta.update(site="", consumer=None)
        return dict(**meta, resolved=False, candidates=[], unknown=["The selected task moved or changed. Select its current location."])
    if hint and not alternatives:
        meta.update(site="", consumer=None)
        return dict(**meta, resolved=False, candidates=[], unknown=["No literal calling play was found for this task."])
    if not name or host not in hosts or not play:
        return dict(**meta, candidates=[], unknown=[], resolved=False)
    def explain(plan, target):
        return explain_site(definitions, scopes, plan, target, hosts[host], name, extras, data.get("launchUnknown"))
    if alternatives and not chosen and (len(alternatives) > 1 or caller_unknown):
        results = []
        for key, plan, target in alternatives:
            results.append(dict(id=key, playbook=plan.entry, play=plan.slot, location=target.describe(), **explain(plan, target)))
        if not caller_unknown and all(result["resolved"] for result in results):
            values = {json.dumps(result["candidates"][0]["value"], sort_keys=True, ensure_ascii=False) for result in results}
            if len(values) == 1:
                return dict(**meta, candidates=[], resolved=True, unknown=[], alternatives=results,
                            agreement=f"All {len(results)} calling contexts supply the same value.")
        unknown = ["Choose a calling context to see this task's effective value."]
        if caller_unknown:
            unknown.append("A dynamic include may introduce another calling context.")
        return dict(**meta, candidates=[], resolved=False, unknown=unknown, alternatives=results)
    return dict(**meta, **explain(order, site))


def _unavailable_variable_sources(definitions, links, inv_dir, play_dir, members, host):
    """Report only unavailable inputs that belong to this inventory, host or play."""
    issues = []
    for edge in links:
        if edge["kind"] != "variables" or edge["trail"][1:2] != ["vars_files"] or edge["status"] == "runtime":
            continue
        target = edge.get("target")
        if target not in definitions.documents or not isinstance(definitions.documents[target], (dict, type(None))):
            issues.append("A referenced variable file is unavailable at " + edge["source"] + " · line " + str(edge["line"]) + ".")
    unavailable = {item["path"] for item in definitions.skipped}
    unavailable.update(path for path, doc in definitions.documents.items()
                       if doc is not None and not isinstance(doc, dict)
                       and any(folder in PurePosixPath(path).parts[:-1] for folder in ("group_vars", "host_vars")))
    for path in sorted(unavailable):
        parts = PurePosixPath(path).parts
        for folder in ("group_vars", "host_vars"):
            if folder not in parts:
                continue
            index = parts.index(folder)
            if "/".join(parts[:index]) not in (inv_dir, play_dir):
                continue
            rest = parts[index+1:]
            owner = rest[0] if rest else None
            if len(rest) == 1:
                owner = PurePosixPath(rest[0]).stem
            if owner is None or (owner in members if folder == "group_vars" else owner == host):
                issues.append("Variable source is unavailable at " + path + ".")
    return issues


def explain_site(definitions, scopes, order, site, members, name, extras, launch_unknown):
    book, pi, host, inventory = order.book, order.play, order.host, scopes.inventory
    play = definitions.documents[book][pi]
    inv_dir, play_dir = posixpath.dirname(inventory), posixpath.dirname(book)
    links = [e for e in definitions.graph.edges if e["source"] == book and e["play"] == pi]
    role_owners = []
    for edge in links:
        if edge["kind"] == "role" and edge["trail"][1:2] == ["roles"] and edge.get("target"):
            role_owners.extend(sorted(scopes.role_owners(edge)))
    if site:
        role_owners.extend(site.roles)
    role_order = {owner: i for i, owner in enumerate(role_owners)}
    varfiles = [e["target"] for e in links if e["kind"] == "variables" and e["trail"][1:2] == ["vars_files"] and e.get("target")]
    unknown = []
    if any(e["status"] == "runtime" and e["trail"][1:2] == ["vars_files"] for e in links):
        unknown.append("A variable file is selected at runtime.")
    if any(isinstance(v, list) for v in play.get("vars_files") or []):
        unknown.append("The play selects the first available variable file from a list.")
    if any(isinstance(v, dict) and v.get("name") == name for v in play.get("vars_prompt") or []):
        unknown.append("The play prompts for this variable.")
    bindings = {ident: (rank, i) for i, (ident, rank) in enumerate(site.bindings if site else ())}
    entries = list(order.writes[:site.position]) if site else []
    if site:
        for i, (alias, path, line) in enumerate(site.loops):
            if name == alias:
                row = dict(path=path, line=line, scope="loop variable", owner=alias, value=None, runtime=True,
                           protected=False, runtimeReason="The loop supplies this value for the current iteration.")
                entries.append((21, (len(site.bindings)+i+1, 0, ""), path, row))
    for record in definitions.records:
        if record["name"] != name:
            continue
        owner = definitions.owners[record["owner"]]
        scope, source, label, ident = owner["scope"], owner["path"], owner["label"], owner["id"]
        rank, tie = None, (0, 0, "")
        if ident in role_order:
            rank, tie = (2 if scope == "role defaults" else 15), (role_order[ident], 0, "")
        elif scope == "inventory group" and source == inventory and label in members:
            rank, tie = 3, members[label]
        elif scope == "inventory host" and source == inventory and label == host:
            rank = 8
        elif scope in ("group file", "host file"):
            parts = PurePosixPath(source).parts
            folder = "group_vars" if scope == "group file" else "host_vars"
            parent = "/".join(parts[:parts.index(folder)])
            if parent in (inv_dir, play_dir):
                is_play = parent == play_dir and parent != inv_dir
                if scope == "group file" and label in members:
                    rank, tie = (4 if label == "all" else 6) + int(is_play), members[label]
                if scope == "host file" and label == host:
                    rank = 9 + int(is_play)
        elif source in varfiles and not owner["trail"]:
            rank, tie = 14, (varfiles.index(source), 0, "")
        elif ident in bindings:
            rank, depth = bindings[ident]
            tie = (depth, 0, "")
            if rank == 16:
                scope = "block vars"
            elif rank >= 20:
                scope = "include parameters" if rank == 21 else "role parameters"
        elif source == book and owner["play"] == pi and scope == "play":
            rank = 12
        if rank is not None:
            entries.append((rank, tie, source, dict(path=source, line=record["line"], scope=scope, owner=label,
                                                    value=record["value"], protected=not record["editable"])))
    if name in extras:
        masked = protected(name, extras[name])
        entries.append((22, (0, 0, ""), "", dict(path="", line=0, scope="extra vars", owner="Launch inputs",
                                                 value=None if masked else extras[name], protected=masked)))
        unknown = []
    unknown.extend(_unavailable_variable_sources(definitions, links, inv_dir, play_dir, members, host))
    if launch_unknown:
        unknown.append("Final launch inputs are unavailable and may override this value.")
    if site and any(reason.startswith("Skipped by a literal") for reason in site.guards):
        unknown.append("The consuming task is skipped by a literal condition.")
    applies = scopes.model.match(play["hosts"])("host", host)
    if applies is not True:
        unknown.append("Host selection depends on the runtime pattern." if applies is None
                       else "This play does not target the selected host.")
    entries.sort(key=lambda e: e[:3], reverse=True)
    candidates, definite = [], False
    for _, _, _, source in entries:
        row = dict(source)
        if site and site.private:
            row.update(protected=True, value=None)
        if row.get("value") is not None:
            try:
                json.dumps(row["value"], allow_nan=False)
            except ValueError:
                row.update(value=None, unsupported=True)
        row["possible"] = not definite
        if not definite:
            reasons = row.get("conditional") or []
            unknown.extend(reasons)
            if row["protected"]:
                unknown.append("A possible value is protected or read-only.")
            elif row.get("unsupported"):
                unknown.append("A possible value contains a YAML number outside the finite JSON range.")
            elif row.get("runtime"):
                unknown.append(row.get("runtimeReason") or "An earlier task produces this variable at runtime.")
            elif "{{" in str(row["value"]) or "{%" in str(row["value"]):
                unknown.append("A possible value is an expression evaluated at runtime.")
            if not reasons:
                definite = True
        candidates.append(row)
    if not definite:
        unknown.append("A static value is unavailable on at least one path. Facts or launch inputs may provide it.")
    return dict(candidates=candidates, unknown=list(dict.fromkeys(unknown)), resolved=bool(candidates and not unknown))
