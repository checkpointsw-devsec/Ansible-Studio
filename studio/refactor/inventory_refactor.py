"""Preview literal inventory target references and matched variable-file moves."""

from difflib import unified_diff
from hashlib import sha256
import json
from pathlib import PurePosixPath
import re

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

from studio.project.project_data import _kind, _validated
from studio.analysis.reference_scan import _mapping, scan
from studio.refactor.rename_files import _current, commit_files, project_files
from studio.project.source_workspace import parsed_source, source_name


def inventory_keys(node):
    if isinstance(node, MappingNode):
        for key, group in node.value:
            if not isinstance(key, ScalarNode):
                continue
            yield "group", key
            fields = _mapping(group)
            hosts = fields.get("hosts")
            if isinstance(hosts, MappingNode):
                for host, _ in hosts.value:
                    yield "host", host
            yield from inventory_keys(fields.get("children"))


def replace_scalar(text, node, value):
    start, end = node.start_mark.index, node.end_mark.index
    if node.style in ("'", '"'):
        return start + 1, end - 1, value
    if node.style or text[start:end] != node.value:
        raise ValueError("This scalar uses a YAML anchor, tag or block style.")
    if not isinstance(yaml.safe_load(value), str):
        value = "'" + value + "'"
    return start, end, value


def preview(root, data, *, apply=False):
    inventory = source_name(data["inventory"])
    kind, old, new = data["kind"], data["old"], data["new"]
    if kind not in ("host", "group") or not all(
        isinstance(s, str) and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", s) for s in (old, new)
    ):
        raise ValueError(
            "Choose a literal host or group name using letters, digits, dots, underscores or hyphens."
        )
    if old.casefold() == new.casefold() or (kind == "group" and {old, new} & {"all", "ungrouped"}):
        raise ValueError("Choose distinct names and leave the built-in inventory groups in place.")
    sources, excluded = project_files(root)
    inventories, trees, documents = {}, {}, {}
    warnings = [{"path": row["path"], "line": 1, "reason": row["reason"]} for row in excluded]
    for name, text in sources.items():
        try:
            document = parsed_source(name, text)
            if name.lower().endswith((".yaml", ".yml")):
                tree = yaml.compose(text, Loader=yaml.SafeLoader)
                trees[name] = tree
                try:
                    file_kind = _kind(name)[1]
                except ValueError:
                    file_kind = None
                if file_kind == "inventory":
                    _validated(document, "inventory")
                    inventories[name] = list(inventory_keys(tree))
            documents[name] = document
        except (ValueError, yaml.YAMLError, RecursionError):
            warnings.append(dict(path=name, line=1, reason="Skipped protected, dynamic or invalid source."))
    definitions = inventories.get(inventory, [])
    if not any(k == kind and node.value == old for k, node in definitions):
        raise ValueError("The chosen name is absent from this static inventory.")
    if any(node.value == new for _, node in definitions):
        raise ValueError("The destination name already exists in this inventory.")
    duplicate = any(
        k == kind and node.value == old
        for name, keys in inventories.items()
        if name != inventory
        for k, node in keys
    )
    other_kind = any(k != kind and node.value == old for k, node in definitions)
    ambiguous = "Several inventories define this target. Review the intended inventory."
    changes, originals, moves, rows = {}, {}, {}, []
    folder = PurePosixPath(inventory).parent
    var_dir = kind + "_vars"
    owners = {
        PurePosixPath(n).parent
        for n, keys in inventories.items()
        if n != inventory and any(k == kind and node.value == old for k, node in keys)
    }

    def note(name, line, reason):
        warnings.append(dict(path=name, line=line, reason=reason))

    for name, document in documents.items():
        text = sources[name]
        edits = []

        def add(node, value, label):
            line = node.start_mark.line + 1
            try:
                edits.append(replace_scalar(text, node, value))
                rows.append(dict(path=name, line=line, context=label))
            except ValueError as exc:
                note(name, line, str(exc))

        if name == inventory:
            for k, node in definitions:
                if k == kind and node.value == old:
                    add(node, new, "Inventory " + kind)
        tree = trees.get(name)
        if isinstance(tree, SequenceNode):
            for play in tree.value:
                target = _mapping(play).get("hosts")
                for node in target.value if isinstance(target, SequenceNode) else [target]:
                    if not isinstance(node, ScalarNode):
                        continue
                    value = node.value
                    line = node.start_mark.line + 1
                    if re.search(r"[{}\[\]*?~]", value):
                        note(name, line, "Computed play target or inventory pattern. Review manually.")
                        continue
                    parts = re.split(r"([,:&!\s]+)", value)
                    if old in parts:
                        if duplicate or other_kind:
                            note(
                                name, line, ambiguous if duplicate else "A host and a group share this name."
                            )
                        else:
                            add(node, "".join(new if part == old else part for part in parts), "Play target")
        changed = text
        for start, end, replacement in sorted(set(edits), reverse=True):
            changed = changed[:start] + replacement + changed[end:]
        namespace = "hostvars" if kind == "host" else "groups"
        if namespace in changed:
            updated, found = scan(changed, [namespace, old], [namespace, new], template=name not in trees)
            for match in found:
                if duplicate or match.get("reason"):
                    note(name, match["line"], ambiguous if duplicate else match["reason"])
                else:
                    rows.append(dict(path=name, line=match["line"], context=namespace))
            if not duplicate:
                changed = updated
        target = name
        parts = list(PurePosixPath(name).parts)
        if var_dir in parts[:-1]:
            pos = parts.index(var_dir)
            owner = parts[pos + 1]
            single = pos + 2 == len(parts)
            if (PurePosixPath(owner).stem if single else owner) == old:
                parent = PurePosixPath(*parts[:pos])
                local = parent == folder and folder not in owners
                shared = parent == PurePosixPath(".")
                if (local and not shared) or (shared and not duplicate):
                    parts[pos + 1] = new + (PurePosixPath(owner).suffix if single else "")
                    target = source_name("/".join(parts))
                    _current(root, target, None)
                    moves[name] = target
                    originals[target] = None
                else:
                    note(
                        name,
                        1,
                        "Variable-file ownership depends on the selected inventory or playbook directory.",
                    )
        if target != name or changed != text:
            parsed_source(target, changed)
            changes[target] = changed
            originals[name] = text
    digest = sha256(json.dumps([changes, originals, moves, warnings], sort_keys=True).encode()).hexdigest()
    paths = sorted(changes.keys() | moves.keys())
    if apply:
        if data.get("revision") != digest:
            raise FileExistsError("The project changed. Preview the inventory rename again.")
        busy = set(data.get("pending", [])) & set(paths)
        if busy:
            raise FileExistsError("Save the affected drafts first: " + ", ".join(sorted(busy)))
        commit_files(root, changes, originals, moves=moves)
    diffs = {}
    renamed = {v: k for k, v in moves.items()}
    for name, value in changes.items():
        previous = renamed.get(name, name)
        diffs[name] = "".join(
            unified_diff(
                originals[previous].splitlines(keepends=True), value.splitlines(keepends=True), previous, name
            )
        )[:120000]
    return dict(revision=digest, paths=paths, moves=moves, references=rows, warnings=warnings, diffs=diffs)
