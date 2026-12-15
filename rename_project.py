"""Review variable references against project text and drafts before a checked save."""
import hashlib
import json
import keyword
import posixpath
import re

from documents import _load, _same, _yaml
from project_data import _kind
from reference_scan import scan
from rename_files import project_files, commit_files


_NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_ALIAS = re.compile(r"\s*\{\{\s*([A-Za-z_][A-Za-z_0-9]*)\s*\}\}\s*")
_TEMPLATES = (".j2", ".jinja", ".jinja2")
_GLOBAL = ("variables", "hosts", "groups")


def _names(changes):
    if not isinstance(changes, list) or not 1 <= len(changes) <= 100:
        raise ValueError("Choose between one and 100 variable names.")
    used = set()
    for change in changes:
        old, new = change["old"], change["new"]
        for parts in (old, new):
            if (not isinstance(parts, list) or not 1 <= len(parts) <= 64
                    or not isinstance(parts[0], str) or not _NAME.fullmatch(parts[0])
                    or not isinstance(parts[-1], str)
                    or not all((type(k) is int and k >= 0) or
                               (isinstance(k, str) and k and not re.search(r"[\x00-\x1f]", k))
                               for k in parts)):
                raise ValueError("Choose a valid variable path.")
        if keyword.iskeyword(new[0]) or new[0] in ("true", "false", "none"):
            raise ValueError("Choose a name that is not a reserved word.")
        if old[:-1] != new[:-1] or old == new:
            raise ValueError("Rename one key within its current mapping.")
        if tuple(old) in used or tuple(new) in used:
            raise ValueError("Rename overlapping variables in separate steps.")
        used.update((tuple(old), tuple(new)))
        yield old, new


def _relative(parent, name):
    return posixpath.normpath(posixpath.join(posixpath.dirname(parent), name))



def _preserve_definition(before, proposed, pairs):
    """For a pure rename keep the original layout, key order and inline comments."""
    if not before or before == proposed:
        return proposed
    names = {old[-1]: new[-1] for old, new in pairs}
    edits = []

    def compare(left, right):
        if left.id != right.id:
            return False
        if left.id == "scalar":
            if left.value == right.value and left.tag == right.tag:
                return True
            if names.get(left.value) != right.value or left.style in ("|", ">"):
                return False
            start, end = left.start_mark.index, left.end_mark.index
            if left.style == "'":
                value = "'" + right.value.replace("'", "''") + "'"
            elif left.style == '"' or not _NAME.fullmatch(right.value):
                value = json.dumps(right.value, ensure_ascii=False)
            else:
                value = right.value
            edits.append((start, end, value))
            return True
        if len(left.value) != len(right.value):
            return False
        if left.id == "sequence":
            return all(compare(a, b) for a, b in zip(left.value, right.value))
        fields = {k.value: (k, v) for k, v in right.value}
        for key, value in left.value:
            other = key.value if key.value in fields else names.get(key.value)
            if other not in fields:
                return False
            k, v = fields[other]
            if not compare(key, k) or not compare(value, v):
                return False
        return True

    try:
        # Use the same guarded readers as normal saves before reaching this point.
        a, b = _yaml().compose(before), _yaml().compose(proposed)
        if a is None or b is None or not compare(a, b) or not edits:
            return proposed
        result = before
        for start, end, replacement in sorted(edits, reverse=True):
            result = result[:start] + replacement + result[end:]
        if _same(_load(result), _load(proposed)):
            return result
    except (ValueError, RecursionError, TypeError):
        pass
    return proposed

def _sources(studio, request, disk):
    """Overlay the same serialized drafts as Studio's YAML preview, without saving."""
    sources = disk.copy()
    dirty = set()
    for draft in request.get("drafts", []):
        result = studio.project_data.render(draft["path"], draft["data"], draft["revision"])
        name = result["path"]
        revision = (hashlib.sha256(name.encode() + b"\0" + disk[name].encode()).hexdigest()
                    if name in disk else None)
        if revision != draft["revision"]:
            raise FileExistsError(f"Reopen {name} before renaming.")
        sources[name] = result["text"]
        if draft.get("dirty"):
            dirty.add(name)
    book = request.get("book")
    bundle = set()
    if book:
        path = book["path"]
        studio.docs._path(path)
        originals = book.get("originalCompanions", {})
        if disk.get(path) != (book["text"] or None):
            raise FileExistsError(f"Reopen {path} before renaming.")
        for name, old in originals.items():
            studio.docs._companion(path, name)
            if disk.get(_relative(path, name)) != old:
                raise FileExistsError(f"Reopen {path}. An included task file changed on disk.")
        result = studio.docs.render(book["text"], book["plays"], path, originals)
        sources[path] = result["text"]
        bundle.add(path)
        for name, text in result["companions"].items():
            target = _relative(path, name)
            if name not in originals and target in disk:
                raise FileExistsError(f"{target} already exists.")
            sources[target] = text
            bundle.add(target)
        if book.get("dirty"):
            dirty.update(p for p in bundle if sources[p] != disk.get(p))
    return sources, bundle, dirty


def _linked(files, source, scope, play, task):
    """Only follow literal links present in this project. Never resolve a template."""
    linked = {source}
    pending = []
    root = _load(files[source])
    if play is not None:
        root = root[play]
    if scope in ("loop", "task", "register"):
        tasks = root["tasks"] if isinstance(root, dict) else root
        root = tasks[task:] if scope == "register" else tasks[task]
    pending.append((source, root))
    seen = set()
    while pending:
        owner, value = pending.pop()
        if not isinstance(value, (list, dict)) or id(value) in seen:
            continue
        seen.add(id(value))
        if isinstance(value, list):
            pending.extend((owner, part) for part in value)
            continue
        for key, child in value.items():
            if isinstance(child, (dict, list)):
                pending.append((owner, child))
            module = str(key).split(".")[-1]
            if module not in ("include_tasks", "import_tasks", "include_vars", "vars_files", "template"):
                continue
            for candidate in child if isinstance(child, list) else [child]:
                if isinstance(candidate, dict):
                    candidate = candidate.get("src" if module == "template" else "file")
                if not isinstance(candidate, str) or "{{" in candidate:
                    continue
                choices = [_relative(owner, candidate), _relative(source, candidate)]
                if module == "template":
                    choices.insert(0, _relative(source, "templates/" + candidate))
                target = next((name for name in choices if name in files), None)
                if target and target not in linked:
                    linked.add(target)
                    if not target.lower().endswith(_TEMPLATES):
                        try:
                            pending.append((target, _load(files[target])))
                        except ValueError:
                            pass
    return linked



def _shadowed_includes(files, pairs):
    """Task lists inherit bindings from their caller, including a group's loop item."""
    names = {path[0] for pair in pairs for path in pair}
    excluded = set()
    for owner, text in files.items():
        if owner.lower().endswith(_TEMPLATES) or not any(token in text for token in
                ("include_tasks", "import_tasks", "template:")):
            continue
        if not any(name in text or name == "item" for name in names):
            continue
        try:
            root = _load(text)
        except ValueError:
            continue
        if not isinstance(root, list):
            continue
        pending = [(root, False)]
        seen = set()
        while pending:
            row, shadow = pending.pop()
            if not isinstance(row, (dict, list)) or (id(row), shadow) in seen:
                continue
            seen.add((id(row), shadow))
            if isinstance(row, list):
                pending.extend((child, shadow) for child in row)
                continue
            variables = row.get("vars")
            if isinstance(variables, dict) and names.intersection(variables):
                shadow = True
            if "loop" in row or any(str(k).startswith("with_") for k in row):
                control = row.get("loop_control") or {}
                if isinstance(control, dict) and any(str(control.get(k, default)) in names
                        for k, default in (("loop_var", "item"), ("index_var", ""))):
                    shadow = True
            for key, value in row.items():
                if key in ("tasks", "pre_tasks", "post_tasks", "handlers", "block", "rescue", "always"):
                    pending.append((value, shadow))
                module = str(key).split(".")[-1]
                if not shadow or module not in ("include_tasks", "import_tasks", "template"):
                    continue
                target = value.get("src" if module == "template" else "file") if isinstance(value, dict) else value
                if isinstance(target, str):
                    excluded.add(_relative(owner, target))
                    if module == "template":
                        excluded.add(_relative(owner, "templates/" + target))
    return excluded

def _aliases(files, pairs, warnings):
    """Expand unambiguous aliases for nested keys such as n.site and names.site."""
    relevant = {old[0] for old, _ in pairs if len(old) > 1}
    names = {p[0] for pair in pairs for p in pair}
    aliases = {}
    locations = {}
    for path, text in files.items():
        try:
            if _kind(path)[1] != "variables":
                continue
            values = _load(text)
        except ValueError:
            continue
        if not isinstance(values, dict):
            continue
        for key, value in values.items():
            if key in names:
                locations.setdefault(key, []).append(path)
            if relevant and isinstance(key, str) and _NAME.fullmatch(key):
                match = _ALIAS.fullmatch(value) if isinstance(value, str) else None
                aliases.setdefault(key, set()).add(match[1] if match else None)
    for old, new in pairs:
        if len(old) == 1:
            for name in (old[0], new[0]):
                for item in locations.get(name, []):
                    warnings.append({"path": item, "reason": "Also defines " + name + ". Check variable precedence."})
        yield old, new
        if len(old) > 1:
            for alias, targets in aliases.items():
                if targets == {old[0]} and alias != old[0]:
                    yield [alias, *old[1:]], [alias, *new[1:]]


def review(studio, request, *, save=False):
    """Both operations rescan. A stale digest can never authorize a different edit."""
    source = request["source"]
    scope = request["scope"]
    pairs = list(_names(request["changes"]))
    if scope not in (*_GLOBAL, "play", "register", "loop", "task"):
        raise ValueError("Choose the scope of the variable.")
    disk, warnings = project_files(studio.project)
    files, bundle, dirty = _sources(studio, request, disk)
    if source not in files:
        raise ValueError("Choose a variable definition inside the project.")
    files[source] = _preserve_definition(disk.get(source), files[source], pairs)
    play = request.get("play")
    task = request.get("task")
    if scope in _GLOBAL:
        if not any(d["path"] == source for d in request.get("drafts", [])):
            raise ValueError("The variable definition is missing.")
        pairs = list(_aliases(files, pairs, warnings))
        allowed = files.keys() - _shadowed_includes(files, pairs)
        warnings = [warning for warning in warnings
                    if warning["path"] != source or not warning["reason"].startswith("Also defines ")]
    else:
        if source not in bundle:
            raise ValueError("The task or play definition is missing.")
        allowed = _linked(files, source, scope, play, task)
    refs, rewritten = [], {}
    for path in sorted(files):
        text = files[path]
        if not any(old[0] in text for old, _ in pairs):
            continue
        template = path.lower().endswith(_TEMPLATES)
        options = {}
        if scope not in _GLOBAL and path == source:
            options["play"] = play
            if scope != "play":
                options.update(task=task, origin=scope)
        rows = []
        try:
            for old, new in pairs:
                if old[0] not in text:
                    continue
                text, hits = scan(text, old, new, template=template, **options)
                for hit in hits:
                    row = dict(hit, path=path, old=old, new=new)
                    if path not in allowed:
                        row["reason"] = ("The including task may define this name locally." if scope in _GLOBAL
                                         else "Outside this scope or no static include found.")
                    rows.append(row)
        except (ValueError, RecursionError):
            warnings.append({"path": path, "reason": "Could not safely parse this file."})
            continue
        refs.extend(rows)
        if path in allowed and text != files[path]:
            rewritten[path] = text
    # A changed playbook and its task lists form one document. Never flush
    # other open drafts just because the user reviewed a project rename.
    changed = set(rewritten) | {source}
    if changed.intersection(bundle):
        changed.update(bundle)
        if request.get("book", {}).get("invalid"):
            raise ValueError("Correct the highlighted task fields before saving a project rename.")
    updates = {name: rewritten.get(name, files[name]) for name in sorted(changed)
               if rewritten.get(name, files[name]) != disk.get(name)}
    originals = {name: disk.get(name) for name in updates}
    refs.sort(key=lambda hit: (hit["path"], hit["line"], hit.get("column", 0)))
    warnings.sort(key=lambda item: (item["path"], item["reason"]))
    report = {"references": refs, "warnings": warnings, "writes": list(updates),
              "drafts": sorted(dirty.intersection(updates)), "count": sum(not row.get("reason") for row in refs)}
    digest = hashlib.sha256(json.dumps([report, originals, updates], sort_keys=True).encode()).hexdigest()
    if not save:
        return dict(report, revision=digest)
    if request.get("revision") != digest:
        raise FileExistsError("Project references changed. Refresh the review before saving.")
    commit_files(studio.project, updates, originals)
    return {"writes": list(updates), "count": report["count"]}

