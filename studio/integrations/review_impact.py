"""Compare static analysis of two immutable provider trees, independently of the checkout."""
from bisect import bisect_right
from collections import Counter, defaultdict, deque
from difflib import SequenceMatcher
from pathlib import PurePosixPath
import re

from studio.analysis.source_assist import syntax
from studio.project.source_workspace import LiteralLinks, _paths, action_of, mask_no_log, parsed_source, role_directory
from studio.variables.variable_context import node_at
from studio.refactor.template_paths import template_dependencies

_CASE = re.compile(r"tests/studio/([a-z][a-z0-9_-]{0,62})/(verify|vars|inventory)\.yml$")


def _changed(base, head, rename_hints):
    old_names, new_names = set(base.entries), set(head.entries)
    deleted, added = old_names - new_names, new_names - old_names
    renamed = {}
    sources, destinations = Counter(o for o, _ in rename_hints), Counter(n for _, n in rename_hints)
    for old, new in rename_hints:
        if sources[old] == destinations[new] == 1 and old in deleted and new in added:
            renamed[old] = new
            deleted.remove(old)
            added.remove(new)
    old_blobs, new_blobs = defaultdict(list), defaultdict(list)
    for name in sorted(deleted):
        old_blobs[base.entries[name][0]].append(name)
    for name in sorted(added):
        new_blobs[head.entries[name][0]].append(name)
    for oid in old_blobs.keys() & new_blobs.keys():
        if len(old_blobs[oid]) == len(new_blobs[oid]) == 1:
            old, new = old_blobs[oid][0], new_blobs[oid][0]
            renamed[old] = new
            deleted.remove(old)
            added.remove(new)
    rows = [{"kind": "renamed", "before": old, "after": new} for old, new in renamed.items()]
    for name in old_names & new_names:
        if base.entries[name][0] != head.entries[name][0] or base.modes[name] != head.modes[name]:
            rows.append({"kind": "modified", "before": name, "after": name})
    for name in deleted:
        rows.append({"kind": "unverified" if head.partial_tree else "deleted", "before": name, "after": ""})
    for name in added:
        rows.append({"kind": "unverified" if base.partial_tree else "added", "before": "", "after": name})
    return sorted(rows, key=lambda row: row["after"] or row["before"]), renamed


def _findings(snapshot):
    text = {}
    symbols = defaultdict(list)
    for symbol in snapshot.index["symbols"]:
        symbols[symbol["path"]].append(symbol)
    positions = {}
    for path, rows in symbols.items():
        rows.sort(key=lambda s: s["line"])
        positions[path] = [s["line"] for s in rows]
    result = []
    candidates = list(snapshot.index["problems"])
    invalid = {row["path"] for row in candidates if row["message"].startswith("Invalid YAML")}
    for path, body in snapshot.analyzed.items():
        if path not in invalid and any(mark in body for mark in ("{{", "{%", "{#")):
            for issue in syntax(path, body)["issues"]:
                if issue["kind"] == "Jinja":
                    invalid.add(path)
                    candidates.append({**issue, "path": path, "message": "Jinja syntax · " + issue["message"]})
    for finding in candidates:
        path, line = finding["path"], finding["line"]
        if path not in text:
            try:
                safe, _ = mask_no_log(path, snapshot.analyzed.get(path, ""))
                text[path] = safe.splitlines()
            except ValueError:
                text[path] = None
        lines = text[path]
        if lines is None or (0 < line <= len(lines) and lines[line - 1] == "# Hidden by no_log"):
            continue
        at = bisect_right(positions.get(path, ()), line) - 1
        symbol = symbols[path][at] if at >= 0 else None
        task = symbol["name"] if symbol and not (0 < symbol["line"] <= len(lines) and lines[symbol["line"]-1] == "# Hidden by no_log") else ""
        result.append(dict(finding, task=task))
    return result, invalid


def _certainty(snapshot, path):
    if path in snapshot.analyzed:
        return True
    return path not in snapshot.entries and not snapshot.partial_tree and path not in snapshot.unscanned


def _identity(item, path):
    message = re.sub(r" at line \d+, column \d+", "", item["message"])
    return path, item.get("kind", ""), item.get("name", ""), message


def _line_mapper(base, head, renamed):
    maps = {}
    def mapped(path, line):
        other = renamed.get(path, path)
        prior, current = base.analyzed.get(path, ""), head.analyzed.get(other, "")
        if prior == current:
            return line
        if path not in maps:
            maps[path] = None
            if len(prior) + len(current) <= 1500000:
                a, b = prior.splitlines(), current.splitlines()
                if len(a) < 30000 and len(b) < 30000:
                    blocks = SequenceMatcher(None, a, b).get_matching_blocks()
                    maps[path] = ([block.a for block in blocks], blocks)
        if maps[path] is None:
            return None
        starts, blocks = maps[path]
        at = bisect_right(starts, line - 1) - 1
        if at >= 0:
            old, new, size = blocks[at]
            if line - 1 < old + size:
                return new + line - old
        return 0
    return mapped


def _caller_sites(finding, renamed=None, mapped=None):
    rows = defaultdict(list)
    for caller in finding.get("callers", []):
        def place(site):
            path, line = site["path"], site["line"]
            if mapped:
                line = mapped(path, line) or line
            return (renamed or {}).get(path, path), line
        key = (place(caller), tuple(place(site) for site in caller.get("via", [])))
        rows[key].append(caller)
    return rows


def _coverage(snapshot, invalid):
    runtime = {(row["path"], row.get("kind"), row.get("name")) for row in snapshot.index["runtimeInputs"]}
    unclear = {edge["source"] for edge in snapshot.index["links"] if edge["kind"] in ("variables","tasks","playbook","role")
               and edge["status"] in ("protected or unsupported","outside the static scan")}
    return invalid, runtime, unclear


def _unknown_reason(snapshot, path, item, coverage):
    if not _certainty(snapshot, path):
        return "The other revision did not provide comparable source for this path."
    if item.get("kind") in ("handler", "variable"):
        invalid, runtime, unclear = coverage
        if path in invalid:
            return "A syntax error prevented comparable analysis in the other revision."
        if (path, item["kind"], item.get("name")) in runtime:
            return "The other revision classifies this reference as a runtime input."
        if snapshot.partial_tree:
            return "The other revision supplied a partial tree. Its calling scopes could not be verified."
        if snapshot.incomplete:
            sources = {path} | {c["path"] for c in item.get("callers", [])}
            sources.update(step["path"] for c in item.get("callers", []) for step in c.get("via", []))
            if sources & unclear:
                return "A caller or variable source in the other revision was unavailable."
    return ""


def _compare_findings(base, head, renamed):
    before, base_invalid = _findings(base)
    after, head_invalid = _findings(head)
    base_coverage, head_coverage = _coverage(base, base_invalid), _coverage(head, head_invalid)
    buckets = defaultdict(list)
    for row in before:
        buckets[_identity(row, renamed.get(row["path"], row["path"]))].append(row)
    inverse = {n: o for o, n in renamed.items()}
    mapped = _line_mapper(base, head, renamed)
    reverse = _line_mapper(head, base, inverse)

    def line_change(first, other, path, other_path, line, align):
        if not _certainty(other, other_path) or path not in first.analyzed:
            return "Line comparison unavailable"
        if other_path not in other.entries:
            return "File exists on one side"
        aligned = align(path, line)
        if aligned is None:
            return "Line comparison unavailable"
        return "Unchanged source line" if aligned else "Edited source line"

    result = {key: [] for key in ("introduced", "resolved", "existing", "unverified")}
    for row in after:
        candidates = buckets[_identity(row, row["path"])]
        matching = [r for r in candidates if r["task"] == row["task"] or not (r["task"] and row["task"])
                    or mapped(r["path"], r["line"]) == row["line"]]
        if matching:
            prior = min(matching, key=lambda r: (mapped(r["path"], r["line"]) != row["line"],
                                                  abs(r["line"] - row["line"])))
            candidates.remove(prior)
            old = _caller_sites(prior, renamed, mapped)
            new = _caller_sites(row)
            result["existing"].append({"before": prior, "after": row,
                                       "lineChange": line_change(head, base, row["path"], prior["path"], row["line"], reverse),
                                       "callersAdded": [c for k, sites in new.items() for c in sites[len(old.get(k, ())):]],
                                       "callersRemoved": [c for k, sites in old.items() for c in sites[len(new.get(k, ())):]]})
        else:
            other = inverse.get(row["path"], row["path"])
            reason = _unknown_reason(base, other, row, base_coverage)
            result["unverified" if reason else "introduced"].append({"after": row, "lineChange":
                line_change(head, base, row["path"], other, row["line"], reverse), **({"reason": reason} if reason else {})})
    for rows in buckets.values():
        for row in rows:
            other = renamed.get(row["path"], row["path"])
            reason = _unknown_reason(head, other, row, head_coverage)
            result["unverified" if reason else "resolved"].append({"before": row, "lineChange":
                line_change(base, head, row["path"], other, row["line"], mapped), **({"reason": reason} if reason else {})})
    return result


def _directory_inputs(owner, options, names, directories):
    folder = options.get("dir")
    if not isinstance(folder, str) or any(t in folder for t in ("{{", "{%")):
        return None
    if options.get("files_matching") or not isinstance(options.get("depth", 0), int):
        return None
    extensions = options.get("extensions", ["yaml", "yml", "json"])
    ignored = options.get("ignore_files", [])
    if not isinstance(extensions, list) or not isinstance(ignored, list):
        return None
    roots = set(_paths(owner, "variables", folder)).intersection(directories)
    if len(roots) != 1:
        return None
    root = roots.pop()
    prefix = root + "/" if root != "." else ""
    depth = options.get("depth", 0)
    return [path for path in names if path.startswith(prefix) and path.rsplit("/", 1)[-1] not in ignored and
            path.rsplit(".", 1)[-1] in extensions and (not depth or path[len(prefix):].count("/") < depth)]


def _dependencies(snapshot):
    if snapshot.impact_graph is not None:
        return snapshot.impact_graph
    parents = defaultdict(list)
    uncertain = []
    documents = {}
    def document(name):
        if name not in documents:
            try:
                documents[name] = parsed_source(name, snapshot.analyzed[name])
            except (KeyError, ValueError, RecursionError):
                documents[name] = None
        return documents[name]

    def config(link):
        task = node_at(document(link["source"]), link["trail"])
        return task.get(action_of(task), task) if isinstance(task, dict) else {}
    for link in snapshot.index["links"]:
        targets = link.get("targets") or ([{"path": link["target"]}] if link.get("target") else [])
        if link["status"] == "resolved":
            for target in targets:
                parents[target["path"]].append((link["source"], link["line"]))
        if link["status"] in ("runtime", "depends on caller", "unverified in partial tree"):
            uncertain.append({"path": link["source"], "line": link["line"], "kind": link["kind"]})
        if link["kind"] == "role" and link.get("target"):
            role = role_directory(link["target"])
            settings = config(link)
            for area in ("defaults", "vars", "handlers", "meta"):
                slot = settings.get(area + "_from", "main") if isinstance(settings, dict) and area != "meta" else "main"
                if not isinstance(slot, str) or any(t in slot for t in ("{{", "{%")):
                    uncertain.append({"path": link["source"], "line": link["line"], "kind": "Runtime role " + area})
                    continue
                start = f"{role}/{area}/{slot}"
                names = [name for name in (start, start + ".yml", start + ".yaml") if name in snapshot.entries]
                if not names and area in ("vars", "defaults"):
                    names = [n for n in snapshot.entries if n.startswith(start + "/") and n.endswith((".yml", ".yaml", ".json"))]
                for implicit in names:
                    parents[implicit].append((link["source"], link["line"]))
    names = set(snapshot.entries)
    directories = {str(parent) for path in names for parent in PurePosixPath(path).parents}
    for path, text in snapshot.analyzed.items():
        if path.lower().endswith((".yml", ".yaml")) and any(key in text for key in ("copy", "vars_files", "include_vars")):
            extra = LiteralLinks(())
            extra.names = names
            extra.collect(path, document(path))
            for link in extra.edges:
                key = str(link["field"])
                if "." in key and not key.startswith(("ansible.builtin.", "ansible.legacy.")):
                    continue
                if link["kind"] in ("file", "variables") and link.get("target"):
                    parents[link["target"]].append((path, link["line"]))
            for symbol in extra.symbols:
                if symbol["module"].rsplit(".", 1)[-1] != "include_vars":
                    continue
                params = config({"source": path, "trail": symbol["trail"]})
                if isinstance(params, dict) and "dir" in params:
                    members = _directory_inputs(path, params, names, directories)
                    if members is None:
                        uncertain.append({"path": path, "line": symbol["line"], "kind": "Variables loaded by directory"})
                    else:
                        for member in members:
                            parents[member].append((path, symbol["line"]))
        if path.lower().endswith((".j2", ".jinja", ".jinja2")):
            for line, targets in template_dependencies(path, text, snapshot.entries):
                if len(targets) == 1:
                    parents[targets[0]].append((path, line))
                else:
                    uncertain.append({"path": path, "line": line, "kind": "Jinja template"})
    snapshot.impact_graph = {p: sorted(set(edges)) for p, edges in parents.items()}, tuple(uncertain)
    return snapshot.impact_graph


def _inventory_candidate(name):
    parts = PurePosixPath(name).parts
    for area in ("group_vars", "host_vars"):
        if area in parts[:-1]:
            item = parts[parts.index(area)+1]
            return area, PurePosixPath(item).stem
    if ("inventories" in parts[:-1] or "inventory" in parts[:-1] or
            len(parts) == 1 and PurePosixPath(name).stem in ("hosts", "inventory")):
        return "inventory", ""
    return None


def _affected(snapshot, changed):
    parents, dynamic = _dependencies(snapshot)
    uncertain = list(dynamic)
    plays = set(snapshot.index["playbooks"])
    affected, cases = {}, {}
    # A multi-source traversal keeps one shortest, reproducible witness per reachable file.
    hit = {path: None for path in sorted(changed)}
    pending = deque(hit)
    while pending:
        path = pending.popleft()
        for parent, line in parents.get(path, ()):
            if parent not in hit:
                hit[parent] = (path, line)
                pending.append(parent)
    for path in sorted(hit):
        match = _CASE.fullmatch(path)
        if path not in plays and not match:
            continue
        here, route = path, []
        while hit[here] is not None:
            child, line = hit[here]
            route.append({"path": here, "line": line})
            here = child
        route.append({"path": here, "line": 1})
        row = {"path": path, "line": route[0]["line"], "changed": here, "chain": route}
        if match:
            verify = f"tests/studio/{match[1]}/verify.yml"
            if verify in snapshot.entries:
                cases.setdefault(match[1], {**row, "case": match[1], "path": verify, "line": row["line"] if path == verify else 1})
        else:
            affected[path] = row
    inventory_paths = [(name, scope) for name in sorted(changed) if (scope := _inventory_candidate(name))]
    possible = []
    if inventory_paths:
        for path in sorted(plays - affected.keys()):
            if _CASE.fullmatch(path):
                continue
            try:
                document = parsed_source(path, snapshot.analyzed[path])
            except (ValueError, KeyError, RecursionError):
                continue
            hosts = [str(play.get("hosts", "")) for play in document if isinstance(play, dict) and "hosts" in play]
            if not hosts:
                continue
            direct = next((name for name, (_, group) in inventory_paths if group and (group in hosts or group == "all")), None)
            changed_path = direct or inventory_paths[0][0]
            possible.append({"path": path, "line": 1, "changed": changed_path,
                             "reason": "Inventory selection and membership determine whether the play targets receive these changes."})
        uncertain.extend({"path": n, "line": 1, "kind": "Inventory selection and implicit variable loading"} for n, _ in inventory_paths)
    return list(affected.values()), list(cases.values()), uncertain, possible


def trace(base, head, changes):
    impacts = {}
    for side, snapshot, key in (("base", base, "before"), ("head", head, "after")):
        changed = {row[key] for row in changes if row[key]}
        plays, cases, uncertain, possible = _affected(snapshot, changed)
        impacts[side] = {"playbooks": plays, "cases": cases, "uncertain": uncertain, "possible": possible,
                         "partialTree": snapshot.partial_tree, "partialScan": snapshot.incomplete,
                         "excluded": snapshot.index["excluded"], "filteredPaths": snapshot.filtered}
    return impacts


def compare(base, head, rename_hints=()):
    changes, renamed = _changed(base, head, rename_hints)
    return {"base": base.revision, "head": head.revision, "changes": changes,
            "findings": _compare_findings(base, head, renamed), "impact": trace(base, head, changes)}
