"""Read, preview and atomically update local Ansible variables and static inventories."""
import hashlib
import io
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import threading

from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.error import YAMLError

from studio.project.documents import _MAX_BYTES, _SECRET, _load, _same, _styled, _yaml


_VARIABLE_DIRS = {"vars", "group_vars", "host_vars"}
_INVENTORY_DIRS = {"inventory", "inventories"}
_ROOT_INVENTORY = {"hosts.yml", "hosts.yaml", "inventory.yml", "inventory.yaml"}
_LOCK = threading.Lock()
_DEVICE = re.compile(r"(?:CON|AUX|PRN|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.I)
_REFERENCE = re.compile(r"\{\{.+\}\}", re.S)
_HEADER = re.compile(r"(?:[ \t]*(?:#[^\n]*)?\n)*---[ \t]*(?:#[^\n]*)?\n")
_CONFLICT = "The file changed on disk. Reopen it before saving."


def _kind(path):
    if not isinstance(path, str):
        raise ValueError("Choose a relative YAML file in this project.")
    name = path.replace("\\", "/")
    parts = name.lower().split("/")
    for part in parts:
        if (not part or part.startswith(".") or part.endswith((".", " ")) or "vault" in part
                or re.search(r'[<>:"|?*\x00-\x1f]', part) or _DEVICE.match(part)):
            raise ValueError("Choose a local path without hidden, vault or reserved names.")
    if not parts[-1].endswith((".yaml", ".yml")):
        raise ValueError("Choose a .yml or .yaml file.")
    if len(parts) == 1 and parts[0] in _ROOT_INVENTORY:
        return name, "inventory"
    if len(parts) > 1:
        if parts[0] in _VARIABLE_DIRS:
            return name, "variables"
        if parts[0] in _INVENTORY_DIRS:
            if _VARIABLE_DIRS.intersection(parts[1:-1]):
                return name, "variables"
            return name, "inventory"
    raise ValueError("Choose a file under vars, group_vars, host_vars, inventory or inventories.")


def _check_path(root, name, create=False):
    """Check each directory, including Windows junctions, before accessing children."""
    path = root
    for part in name.split("/"):
        path = path / part
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)() or path.resolve() != path:
            raise ValueError("This path contains a symbolic link or junction.")
        if path != root / name:
            if create:
                path.mkdir(exist_ok=True)
            if path.exists() and not path.is_dir():
                raise ValueError("Expected a project directory.")
    return path


def _snapshot(path, name):
    if not path.exists():
        return None, None
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or info.st_size > _MAX_BYTES:
        raise ValueError("Choose a regular, unlinked YAML file of at most 2 MB.")
    raw = path.read_bytes()
    revision = hashlib.sha256(name.encode() + b"\0" + raw).hexdigest()
    return raw.decode("utf-8"), revision


def _plain(value, depth=0, budget=None):
    """Only expose data we can round-trip through a browser without silently losing type or precision."""
    if budget is None:
        budget = [100000]
    budget[0] -= 1
    if depth > 64 or budget[0] < 0:
        raise ValueError("Too many nested or repeated values.")
    if (getattr(getattr(value, "anchor", None), "value", None)
            or getattr(getattr(value, "tag", None), "value", None)
            or getattr(value, "_yaml_merge", None)):
        raise ValueError("Edit YAML anchors, tags and merges in the source file.")
    if isinstance(value, dict):
        result = {}
        for key, child in value.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("Use nonempty text keys.")
            if _SECRET.search(key) and child is not None and child != "":
                switch = isinstance(child, bool) and re.search(r"(?:^|_)(?:use|enable)_", key, re.I)
                if not switch and not (isinstance(child, str) and _REFERENCE.fullmatch(child.strip())):
                    raise ValueError("Use a variable reference for credentials. Store secrets separately in a vault.")
            result[str(key)] = _plain(child, depth + 1, budget)
        return result
    if isinstance(value, list):
        return [_plain(item, depth + 1, budget) for item in value]
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return str(value)
    if isinstance(value, int) and abs(value) <= 2**53 - 1:
        return int(value)
    if isinstance(value, float) and math.isfinite(value):
        return float(value)
    raise ValueError("Quote dates, large numbers and other special values as text.")


def _inventory(data):
    """Check static Ansible group definitions and references, including cross-branch cycles."""
    graph = {}

    def visit(name, group):
        if any(c.isspace() for c in name):
            raise ValueError("Group names cannot contain whitespace.")
        if group is None:
            group = {}
        if not isinstance(group, dict) or set(group) - {"hosts", "children", "vars"}:
            raise ValueError("Each inventory group must be a mapping with hosts, children or vars.")
        for field in ("hosts", "vars", "children"):
            section = group.get(field)
            if section is not None and not isinstance(section, dict):
                raise ValueError(f"Inventory {field} must be a mapping.")
        for alias, values in (group.get("hosts") or {}).items():
            if any(c.isspace() for c in alias):
                raise ValueError("Host names cannot contain whitespace.")
            if values is not None and not isinstance(values, dict):
                raise ValueError("Each host needs a mapping of variables or a blank value.")
        children = group.get("children") or {}
        if "all" in children:
            raise ValueError("The all group is already the parent of every inventory group.")
        graph.setdefault(name, set()).update(children)
        for child, value in children.items():
            visit(child, value)

    for name, group in data.items():
        visit(name, group)
    # A name may be defined at the top level and referenced by any number of parents.
    parents = dict.fromkeys(graph, 0)
    for children in graph.values():
        for child in children:
            parents[child] += 1
    roots = [name for name, count in parents.items() if not count]
    while roots:
        name = roots.pop()
        del parents[name]
        for child in graph[name]:
            parents[child] -= 1
            if not parents[child]:
                roots.append(child)
    if parents:
        raise ValueError("An inventory group cannot contain itself through a child group.")


def _validated(value, kind):
    if not isinstance(value, dict):
        raise ValueError("Expected a YAML mapping.")
    data = _plain(value)
    if kind == "inventory" and "plugin" in data:
        raise ValueError("Dynamic inventories must be edited in the source file.")
    if kind == "inventory":
        _inventory(data)
    return data


def _empty(text):
    return all(not row.strip() or row.lstrip().startswith("#")
               or re.fullmatch(r"(?:---|\.\.\.)[ \t]*(?:#.*)?", row)
               for row in text.lstrip("\ufeff").splitlines())


def _parse(text, kind):
    document = _load(text)
    if document is None and _empty(text):
        document = CommentedMap()
    return document, _validated(document, kind)


def _apply(old, value):
    """Retain round-trip nodes for unchanged values and update nested mappings in place."""
    if isinstance(old, dict) and isinstance(value, dict):
        for key in list(old):
            if key not in value:
                del old[key]
        for key, child in value.items():
            old[key] = _apply(old.get(key), child)
        return old
    if isinstance(old, list) and isinstance(value, list):
        # Keep comments attached to unchanged records after an insertion or deletion.
        end = min(len(old), len(value))
        if len(old) != len(value):
            suffix = 0
            while suffix < end and _same(old[-suffix - 1], value[-suffix - 1]):
                suffix += 1
            end -= suffix
            while len(old) > len(value):
                old.pop(end)
            for i in range(end, len(value) - suffix):
                old.insert(i, _styled(value[i]))
        for index in range(end):
            old[index] = _apply(old[index], value[index])
        return old
    if _same(old, value):
        return old
    return _styled(value)


def _patch_scalars(original, output):
    """For same-shape edits, splice only changed single-line scalars into the original bytes."""
    changes = []

    def compare(before, after):
        if before.id != after.id:
            return False
        if before.id == "scalar":
            if before.tag == after.tag and before.value == after.value:
                return True
            for node in (before, after):
                if node.start_mark.line != node.end_mark.line or node.start_mark.index == node.end_mark.index:
                    return False
            changes.append((before.start_mark.index, before.end_mark.index,
                            output[after.start_mark.index:after.end_mark.index]))
            return True
        if len(before.value) != len(after.value):
            return False
        for first, second in zip(before.value, after.value):
            if before.id == "mapping":
                if first[0].value != second[0].value:
                    return False
                first, second = first[1], second[1]
            if not compare(first, second):
                return False
        return True

    if not original:
        return None
    before, after = _yaml().compose(original), _yaml().compose(output)
    if before is None or after is None or not compare(before, after):
        return None
    parts, offset = [], 0
    for start, end, replacement in changes:
        parts.extend((original[offset:start], replacement))
        offset = end
    return "".join(parts) + original[offset:]


def _positions(document, path=()):
    """Locate block mappings whose key and value start on the same line."""
    if isinstance(document, dict):
        for key, value in document.items():
            pos = (document.lc.data or {}).get(key)
            child = path + (key,)
            if pos and pos[0] == pos[2] and not document.fa.flow_style():
                yield child, (pos[0], pos[3])
            yield from _positions(value, child)
    elif isinstance(document, list):
        for i, value in enumerate(document):
            yield from _positions(value, path + (i,))


def _align(original, result, positions, updated):
    """Keep the original colon-to-value spacing for deliberately aligned variable tables."""
    before, after = original.splitlines(keepends=True), result.splitlines(keepends=True)
    for path, (line, col) in _positions(updated):
        if path not in positions:
            continue
        old_line, old_col = positions[path]
        if old_col <= col or old_line >= len(before) or line >= len(after):
            continue
        left, right = before[old_line], after[line]
        if left[:old_col].rstrip(" ") == right[:col].rstrip(" ") and right[:col].endswith(": "):
            # Reuse the rest of an unchanged line, including inline comment alignment.
            old_value, _, old_note = left[old_col:].rstrip().partition(" #")
            new_value, _, new_note = right[col:].rstrip().partition(" #")
            if old_value.rstrip() == new_value.rstrip() and old_note == new_note:
                after[line] = left.rstrip("\r\n") + right[len(right.rstrip("\r\n")):]
            else:
                after[line] = left[:old_col] + right[col:]
    return "".join(after)


def _dump(document, original, data, kind):
    positions = dict(_positions(document))
    parser = _yaml()
    text = original.replace("\r\n", "\n").removeprefix("\ufeff")
    # Keep comments that precede an explicit document start marker.
    match = _HEADER.match(text)
    prefix = match.group() if match else ""
    if not document and text.strip() and _empty(text):
        prefix = re.sub(r"(?m)^\.\.\.[ \t]*", "", text).rstrip("\n") + "\n"
    parser.explicit_start = not original
    parser.explicit_end = bool(re.search(r"(?m)^\.\.\.[ \t]*$", text))
    output = io.StringIO()
    try:
        parser.dump(_apply(document, data), output)
    except (ValueError, YAMLError, RecursionError):
        raise ValueError("Could not represent these values as YAML.") from None
    result = prefix + output.getvalue()
    if original.startswith("\ufeff"):
        result = "\ufeff" + result
    if "\r\n" in original:
        result = result.replace("\n", "\r\n")
    updated, checked = _parse(result, kind)
    aligned = _patch_scalars(original, result)
    if aligned is None:
        aligned = _align(original, result, positions, updated)
    if aligned != result:
        result = aligned
        _, checked = _parse(result, kind)
    if not _same(data, checked):
        raise ValueError("The edited values did not survive YAML conversion.")
    return result


class ProjectData:
    def __init__(self, project):
        self.project = Path(project).resolve(strict=True)

    def list(self, *, include_names=False):
        found = {"variables": [], "inventory": [], "warnings": []}
        variable_names = {}
        inventory_revisions = {}
        for folder, dirs, names in os.walk(self.project):
            root = Path(folder)
            dirs[:] = [d for d in dirs if not d.startswith(".") and "vault" not in d.lower()
                       and (root != self.project or d.lower() in _VARIABLE_DIRS | _INVENTORY_DIRS)
                       and not (root / d).is_symlink() and (root / d).resolve() == root / d]
            for filename in names:
                if not filename.lower().endswith((".yml", ".yaml")) or "vault" in filename.lower():
                    continue
                path = (root / filename).relative_to(self.project).as_posix()
                try:
                    _, kind = _kind(path)
                except ValueError:
                    continue
                try:
                    document = self.open(path)
                except (ValueError, OSError):
                    found["warnings"].append(f"Skipped protected, invalid or unsupported file: {path}")
                else:
                    found[kind].append(path)
                    if include_names and kind == "inventory":
                        inventory_revisions[path] = document["revision"]
                    if include_names and kind == "variables":
                        variable_names[path] = sorted(
                            key for key in document["data"]
                            if re.fullmatch(r"[a-zA-Z_]\w*", key) and not _SECRET.search(key)
                        )
        for group in found.values():
            group.sort()
        if include_names:
            found["variable_names"] = variable_names
            found["inventory_revisions"] = inventory_revisions
        return found

    def open(self, path):
        name, kind = _kind(path)
        text, revision = _snapshot(_check_path(self.project, name), name)
        if text is None:
            raise ValueError("That file does not exist in this project.")
        _, data = _parse(text, kind)
        return dict(path=name, kind=kind, data=data, revision=revision, text=text)

    def recovered(self, path, original, text):
        name, kind = _kind(path)
        disk, revision = _snapshot(_check_path(self.project, name), name)
        if disk != original:
            raise FileExistsError(_CONFLICT)
        _, values = _parse(text, kind)
        if self.render_draft(name, values, disk, revision)["text"] != text:
            return None
        return dict(path=name, kind=kind, data=values, revision=revision, text=disk or "")

    def render(self, path, data, revision):
        name, kind = _kind(path)
        text, actual = _snapshot(_check_path(self.project, name), name)
        if actual != revision:
            raise FileExistsError(_CONFLICT)
        return self.render_draft(name, data, text, revision)

    def render_draft(self, path, data, text, revision):
        name, kind = _kind(path)
        values = _validated(data, kind)
        document, old = _parse(text or "", kind)
        if text is None or not _same(old, values):
            text = _dump(document, text or "", values, kind)
        return dict(path=name, kind=kind, data=values, revision=revision, text=text)

    def save(self, path, data, revision):
        with _LOCK:
            preview = self.render(path, data, revision)
            name, content = preview["path"], preview["text"]
            target = _check_path(self.project, name, create=True)
            original, actual = _snapshot(target, name)
            if revision != actual:
                raise FileExistsError(_CONFLICT)
            if content == original:
                return preview
            output = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
            temporary = Path(output.name)
            try:
                with output:
                    output.write(content.encode("utf-8"))
                if revision != _snapshot(_check_path(self.project, name), name)[1]:
                    raise FileExistsError(_CONFLICT)
                if original is not None:
                    temporary.chmod(stat.S_IMODE(target.stat().st_mode))
                    os.replace(temporary, target)
                elif os.name == "nt":
                    os.rename(temporary, target)
                else:
                    os.link(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
            return self.open(name)
