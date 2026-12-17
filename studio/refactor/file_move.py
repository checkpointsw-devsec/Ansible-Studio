"""Plan a source move using Ansible's literal project links and the unmodified YAML bytes."""

from difflib import unified_diff
from hashlib import sha256
import json
import os
from pathlib import PurePosixPath
import posixpath
import re
import stat

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

from studio.analysis.reference_scan import _mapping
from studio.execution.failure_details import Redactor
from studio.project.project_data import _check_path
from studio.project.ini_source import candidate, inventory_name
from studio.refactor.inventory_move import config_move
from studio.project.source_workspace import LiteralLinks, _paths, mask_no_log, parsed_source, permitted_text, role_directory, editable_source_name, read_source, source_revision
from studio.refactor.rename_files import _EXTENSIONS, _read, _validate_part, case_alias, commit_files, project_files
from studio.refactor.template_paths import lookup_warnings, template_moves


class _Names:
    def __init__(self, root, names, missing=()):
        self.root, self.names, self.missing = root, set(names), set(missing)
        self.assets = {}

    def __contains__(self, name):
        if name in self.missing:
            return False
        if name in self.names:
            return True
        if PurePosixPath(name).suffix.lower() in _EXTENSIONS:
            return False
        if name not in self.assets:
            try:
                for part in name.split("/"):
                    _validate_part(part)
                info = _check_path(self.root, name).lstat()
                self.assets[name] = stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            except (OSError, ValueError):
                self.assets[name] = False
        return self.assets[name]


def _lookup(names, owner, kind, value, entry="main"):
    return next((p for p in _paths(owner, kind, value, entry) if p in names), None)


def _literal(owner, kind, target, names, prior, original_owner, original_target):
    locally_spelled = posixpath.normpath(posixpath.join(posixpath.dirname(original_owner), prior)) == original_target
    if kind in ("tasks", "playbook") or locally_spelled:
        relative = posixpath.relpath(target, posixpath.dirname(owner) or ".")
        if prior.startswith("./") and not relative.startswith("."):
            relative = "./" + relative
        if _lookup(names, owner, kind, relative) == target:
            return relative
    options = []
    for sample in _paths(owner, kind, "__studio_file__"):
        value = posixpath.relpath(target, posixpath.dirname(sample) or ".")
        if prior.startswith("./") and not value.startswith("."):
            value = "./" + value
        if value not in options and _lookup(names, owner, kind, value) == target:
            options.append(value)
    return min(options, key=lambda value: (value.count("../"), value.count("/"), len(value)), default=None)


def _node_at(root, trail):
    node = root
    for part in trail:
        if isinstance(node, SequenceNode) and isinstance(part, int) and 0 <= part < len(node.value):
            node = node.value[part]
        elif isinstance(node, MappingNode):
            node = _mapping(node).get(part)
        else:
            return None
    return node


def _argument(tree, edge):
    node = _node_at(tree, edge["trail"])
    decl = len(edge["trail"]) > 1 and edge["trail"][1] in ("roles", "vars_files")
    if decl:
        return node, True
    return (_mapping(node).get(edge["field"]) if isinstance(node, MappingNode) else None), False


def _replace(text, node, value):
    if not isinstance(node, ScalarNode) or node.tag != "tag:yaml.org,2002:str":
        raise ValueError("This path uses a YAML alias, tag or unsupported value.")
    start, end = node.start_mark.index, node.end_mark.index
    fragment = text[start:end]
    if node.style == "'" and fragment.startswith("'"):
        spelling = "'" + value.replace("'", "''") + "'"
    elif node.style == '"' and fragment.startswith('"'):
        spelling = json.dumps(value, ensure_ascii=False)
    elif not node.style and fragment == node.value:
        spelling = value if re.fullmatch(r"[a-zA-Z0-9_./-]+", value) else "'" + value.replace("'", "''") + "'"
    else:
        raise ValueError("The path uses an anchor, tag or block scalar. Edit this reference first.")
    return start, end, spelling


def _role_edit(text, arg, declared, role, owner, target, names, edge):
    before_role = role_directory(edge["target"])
    base = before_role + "/tasks/"
    if not before_role or not target.startswith(base) or role_directory(target) != before_role:
        raise ValueError("Moving this role entry would change its role context. Update the caller first.")
    fields = _mapping(arg) if isinstance(arg, MappingNode) else {}
    new = target[len(base):]
    old = str(edge.get("entry", "main"))
    without_ext = posixpath.splitext(new)[0]
    if not posixpath.splitext(old)[1] and _lookup(names, owner, "role", role, without_ext) == target:
        new = without_ext
    if _lookup(names, owner, "role", role, new) != target:
        raise ValueError("The role entry cannot be resolved from its new directory.")
    if "tasks_from" in fields:
        return _replace(text, fields["tasks_from"], new), new
    if declared or "name" not in fields:
        raise ValueError("This role declaration loads its entry implicitly. Use an explicit role task before moving the entry.")
    key = next(k for k, _ in arg.value if k.value == "name")
    quoted = "'" + new.replace("'", "''") + "'"
    if arg.flow_style and text[arg.start_mark.index:arg.start_mark.index + 1] == "{":
        at = arg.start_mark.index + 1
        return (at, at, "tasks_from: " + quoted + ", "), new
    at = key.start_mark.index
    newline = "\r\n" if "\r\n" in text else "\n"
    return (at, at, "tasks_from: " + quoted + newline + " " * key.start_mark.column), new


def _indirect_paths(document, index, owner, old, new):
    warnings = []
    for symbol in index.symbols:
        module = symbol["module"]
        node = document
        for part in symbol["trail"]:
            node = node[part]
        args = node.get(module) if isinstance(node, dict) else None
        short = module.rsplit(".", 1)[-1]
        if short == "include_vars" and isinstance(args, dict) and isinstance(args.get("dir"), str):
            label = args["dir"]
            folders = list(_paths(owner, "variables", label))
            if owner == old or "{{" in label or any(
                n.startswith(folder.rstrip("/") + "/") for n in (old, new) for folder in folders
            ):
                warnings.append({"path": owner, "line": symbol["line"], "before": label,
                                 "reason": "Variables are loaded by directory. Review the files included at the new location."})
        elif short in ("include_role", "import_role") and isinstance(args, dict):
            role = args.get("name")
            if not isinstance(role, str):
                continue
            for field, directory in (("vars_from", "vars"), ("defaults_from", "defaults"), ("handlers_from", "handlers")):
                entry = args.get(field)
                if not isinstance(entry, str):
                    continue
                roots = [p.rsplit("/tasks/", 1)[0] for p in _paths(owner, "role", role, "main")]
                bases = [posixpath.normpath(posixpath.join(base, directory, entry)) for base in roots]
                dynamic = any(mark in role + entry for mark in ("{{", "{%"))
                candidates = {name for base in bases for name in (base, base + ".yaml", base + ".yml")}
                if owner == old or dynamic or candidates.intersection((old, new)):
                    warnings.append({"path": owner, "line": symbol["line"],
                                     "reason": "Review the role's " + field + " entry at the new location."})
        elif short in ("script", "local_action") and owner == old:
            warnings.append({"path": owner, "line": symbol["line"], "reason": "Review relative paths used by this local action."})
    return warnings


def _display_source(name, text):
    try:
        return Redactor().source(mask_no_log(name, text)[0])
    except ValueError:
        return "[Protected source]\n"


def _analyze(root, sources, old, new):
    before = _Names(root, sources)
    after = _Names(root, (sources.keys() - {old}) | {new}, {old})
    results, rows, manual, blocked = {}, [], [], []
    for owner, text in sources.items():
        if not owner.lower().endswith((".yaml", ".yml")):
            if candidate(owner):
                continue
            if "{%" in text or "{{" in text:
                try:
                    permitted_text(owner, text)
                except ValueError:
                    manual.append({"path": owner, "line": 1, "reason": "A protected template was not scanned."})
                    continue
                manual.extend(lookup_warnings(owner, text, old, new))
                updated, refs, warnings, blockers = template_moves(owner, text, old, new, before, after)
                rows.extend(refs)
                manual.extend(warnings)
                blocked.extend(blockers)
                if updated != text or owner == old:
                    results[owner] = updated
            continue
        moved_owner = new if owner == old else owner
        try:
            document = parsed_source(owner, text)
            index = LiteralLinks(())
            index.names = before
            index.collect(owner, document)
        except (ValueError, RecursionError):
            manual.append({"path": owner, "line": 1, "reason": "Protected, unsupported or invalid YAML was not scanned."})
            continue
        manual.extend(_indirect_paths(document, index, owner, old, new))
        manual.extend(lookup_warnings(owner, text, old, new))
        edits, tree, expected = {}, None, []
        for edge in index.edges:
            kind, label = edge["kind"], edge["label"]
            if kind == "handler":
                continue
            field = str(edge["field"])
            if "." in field and not field.startswith(("ansible.builtin.", "ansible.legacy.")):
                if edge.get("target") == old or owner == old:
                    manual.append({"path": owner, "line": edge["line"], "reason": "Check the path used by the custom module " + field})
                continue
            row = {"path": owner, "line": edge["line"], "kind": kind, "before": label}
            if edge["status"] == "runtime":
                if owner != old and kind in ("role", "tasks", "variables", "playbook") and not old.lower().endswith((".yaml", ".yml")):
                    continue
                manual.append({**row, "reason": "This path is evaluated at runtime."})
                continue
            target = edge.get("target")
            if not target:
                if owner == old:
                    manual.append({**row, "reason": "The original target could not be resolved locally."})
                continue
            desired = new if target == old else target
            if _lookup(after, moved_owner, kind, label, edge.get("entry", "main")) == desired:
                continue
            try:
                if tree is None:
                    tree = yaml.compose(text, Loader=yaml.SafeLoader)
                arg, declared = _argument(tree, edge)
                if kind == "role":
                    if isinstance(arg, MappingNode) and "tasks_from" in _mapping(arg):
                        row["line"] = _mapping(arg)["tasks_from"].start_mark.line + 1
                    edit, replacement = _role_edit(text, arg, declared, label, moved_owner, desired, after, edge)
                else:
                    value = arg
                    if isinstance(arg, MappingNode):
                        value = _mapping(arg).get("src" if kind in ("template", "file") else "file")
                    if not isinstance(value, ScalarNode) or value.value != label:
                        raise ValueError("Review this YAML path manually before moving the file.")
                    row["line"] = value.start_mark.line + 1
                    replacement = _literal(moved_owner, kind, desired, after, label, owner, target)
                    if replacement is None:
                        raise ValueError("A different file would shadow this reference. Update the caller first.")
                    edit = _replace(text, value, replacement)
                span = edit[:2]
                if span in edits and edits[span] != edit[2]:
                    raise ValueError("One YAML scalar is shared by references with different targets.")
                edits[span] = edit[2]
                rows.append({**row, "after": replacement, "target": desired})
                expected.append((edge["trail"], edge["field"], kind, desired, row))
            except (ValueError, yaml.YAMLError, RecursionError) as exc:
                blocked.append({**row, "reason": str(exc)})
        if edits or owner == old:
            rewritten = text
            for (start, end), value in sorted(edits.items(), reverse=True):
                rewritten = rewritten[:start] + value + rewritten[end:]
            if edits:
                verified = LiteralLinks(())
                verified.names = after
                verified.collect(moved_owner, parsed_source(moved_owner, rewritten))
                destinations = {(tuple(e["trail"]), e["field"], e["kind"], e.get("target")) for e in verified.edges}
                for trail, key, kind, target, row in expected:
                    if (tuple(trail), key, kind, target) not in destinations:
                        blocked.append({**row, "reason": "The rewritten YAML could not be verified against its intended destination."})
            results[owner] = rewritten
    results.setdefault(old, sources[old])
    return results, rows, manual, blocked


def _implicit(name):
    parts = PurePosixPath(name).parts
    return (any(p in ("host_vars", "group_vars") for p in parts[:-1])
            or ("roles" in parts and len(parts) >= 3 and parts[-2] in ("defaults", "vars", "handlers", "meta")
                and parts[-1] in ("main.yml", "main.yaml")))


def move_file(root, data, *, apply=False):
    old, new = editable_source_name(data["from"]), editable_source_name(data["to"])
    inventory = candidate(old)
    if inventory != candidate(new):
        raise ValueError("Keep the file in its inventory, YAML or Jinja format when moving it.")
    if old == new:
        raise ValueError("Enter a different project-relative destination.")
    if (os.name == "nt" and old.casefold() == new.casefold()
            and posixpath.dirname(old) != posixpath.dirname(new)):
        raise ValueError("Change the file name here. Changing a folder's letter case requires renaming the folder.")
    if old.lower().endswith((".yaml", ".yml")) != new.lower().endswith((".yaml", ".yml")):
        raise ValueError("Keep the file in its YAML or Jinja format when moving it.")
    if _check_path(root, new).exists() and not case_alias(root, old, new):
        raise FileExistsError("A file or folder already uses the destination.")
    disk, skipped = project_files(root)
    if inventory:
        inventory_name(new)
        disk[old] = read_source(root, old)["text"]
    if old not in disk:
        raise ValueError("Choose a saved and editable project file.")
    permitted_text(old, disk[old])
    workspace = data.get("workspace", {})
    drafts = workspace.get("changes", {})
    if any(n != old and n.casefold() == new.casefold() for n in drafts):
        raise FileExistsError("An open draft already uses the destination.")
    for name in drafts:
        editable_source_name(name)
    saved, saved_rows, manual, blocked = _analyze(root, disk, old, new)
    changes, rows = saved, saved_rows
    if drafts:
        disk_blocked = blocked
        overlay = {**disk, **{n:t for n,t in drafts.items() if not candidate(n) or n == old}}
        changes, rows, draft_manual, blocked = _analyze(root, overlay, old, new)
        for name in set(saved) | {item["path"] for item in disk_blocked if item["path"] in drafts}:
            changes.setdefault(name, overlay[name])
        for item in saved_rows:
            if item not in rows:
                rows.append({**item, "diskOnly": True})
        manual = draft_manual
    touched = set(changes)
    for group in workspace.get("groups", []):
        if not isinstance(group, list) or set(group) - drafts.keys():
            raise ValueError("Invalid linked draft selection.")
        if touched.intersection(group):
            touched.update(group)
    for name in sorted(touched & drafts.keys()):
        if candidate(name) and name not in disk:
            try:
                disk[name] = read_source(root, name)["text"]
            except FileNotFoundError:
                pass
        if workspace.get("conflicts", {}).get(name):
            raise ValueError(name + " · " + workspace["conflicts"][name])
        if workspace.get("revisions", {}).get(name) != source_revision(disk.get(name)):
            raise FileExistsError(name + " changed on disk. Reconcile this draft before moving the file.")
        changes.setdefault(name, drafts[name])
        permitted_text(name, changes[name])
    if inventory:
        manual.append({"path":old,"line":1,"reason":"Check CI, external inventory sources and group_vars or host_vars beside the inventory's new location."})
        try:
            config = _read(_check_path(root, "ansible.cfg"))
        except FileNotFoundError:
            pass
        except (ValueError, OSError):
            manual.append({"path":"ansible.cfg","line":1,"reason":"The project inventory configuration could not be inspected."})
        else:
            updated, refs, problems = config_move(config, old, new)
            blocked.extend(problems)
            if refs:
                disk["ansible.cfg"] = config
                changes["ansible.cfg"] = updated
                rows.extend(refs)
    if _implicit(old) or _implicit(new):
        manual.append({"path": old, "line": 1, "reason": "This location can supply implicit inventory or role variables, handlers or metadata. Review its scope."})
    if any(re.fullmatch(r"tests/studio/[^/]+/(verify|inventory|vars)\.yml", n) for n in (old, new)):
        manual.append({"path": old, "line": 1, "reason": "Studio discovers regression cases by these file names. Review the case and its CI command after moving it."})
    if re.fullmatch(r"studio-loop-[a-fA-F0-9-]+\.ya?ml", PurePosixPath(old).name):
        manual.append({"path": old, "line": 1, "reason": "The canvas recognizes managed loop files by their generated path. Review the loop group after moving it."})
    manual.extend({**item, "line": 1} for item in skipped)
    originals = {name: disk.get(name) for name in changes}
    originals[new] = None
    changes[new] = changes.pop(old)
    # Keep protected task arguments out of reference labels and diff context.
    sources = {**disk, **drafts}
    visibility = {}
    for item in [*rows, *manual, *blocked]:
        name = item["path"]
        if name == "ansible.cfg" or "before" not in item or name not in sources:
            continue
        key = (name, bool(item.get("diskOnly")))
        if key not in visibility:
            body = disk[name] if key[1] else sources[name]
            original = body.splitlines()
            display = _display_source(name, body).splitlines()
            visibility[key] = {i for i, line in enumerate(original) if i >= len(display) or display[i] != line}
        if item["line"] - 1 in visibility[key]:
            for key in ("before", "after", "target"):
                if key in item:
                    item[key] = "[protected]"
    diffs = {}
    for dest, updated in changes.items():
        if dest == "ansible.cfg":
            diffs[dest] = "\n".join(f"Line {r['line']} · {old} → {new}" for r in rows if r["path"] == dest)
            continue
        source = old if dest == new else dest
        diffs[dest] = "".join(unified_diff(_display_source(source, disk.get(source) or "").splitlines(keepends=True),
                                _display_source(dest, updated).splitlines(keepends=True), "saved/" + source, "proposed/" + dest))[:120000]
    revision = sha256(json.dumps([old, new, changes, originals, rows, manual, blocked], sort_keys=True).encode()).hexdigest()
    result = {"from": old, "to": new, "revision": revision, "moves": {old: new},
              "paths": sorted(originals), "savedDrafts": sorted(touched & drafts.keys()),
              "references": rows, "manual": manual, "blocked": blocked, "diffs": diffs}
    if apply:
        if data.get("revision") != revision:
            raise FileExistsError("The files or their references changed. Preview the move again.")
        if blocked:
            raise ValueError("Update the unresolved callers before applying this move.")
        if manual and not data.get("reviewedManual"):
            raise ValueError("Review and acknowledge the paths that Studio could not verify.")
        commit_files(root, changes, originals, moves={old: new}, inventories=inventory)
    return result
