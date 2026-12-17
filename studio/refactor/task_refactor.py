"""Preview extraction of a contiguous task range, retaining YAML source and comments."""

from copy import deepcopy
import posixpath
import re

import yaml
from ruamel.yaml.comments import CommentedSeq

from studio.project.documents import _dump, _plain, _same, _simple
from studio.refactor.rename_files import project_files
from studio.project.source_workspace import new_source, parsed_source, source_name


def _node(mapping, key):
    return next((value for name, value in mapping.value if getattr(name, "value", None) == key), None)


def _literal(s):
    return "'" + s.replace("'", "''") + "'"


def _splice(text, sequence, first, last, statement):
    """Use actual YAML dash tokens so block scalar text cannot look like another task."""
    if sequence.flow_style:
        return None
    marks = [
        t.start_mark.line
        for t in yaml.scan(text, Loader=yaml.SafeLoader)
        if isinstance(t, yaml.tokens.BlockEntryToken)
        and t.start_mark.column == sequence.start_mark.column
        and sequence.start_mark.index <= t.start_mark.index < sequence.end_mark.index
    ]
    if len(marks) != len(sequence.value):
        return None
    lines = text.splitlines(keepends=True)
    indent = " " * sequence.start_mark.column
    starts = []
    for i, mark in enumerate(marks):
        lower = marks[i - 1] + 1 if i else 0
        while mark > lower:
            prev = lines[mark - 1]
            if prev.strip() and not (prev.startswith(indent) and prev.lstrip().startswith("#")):
                break
            mark -= 1
        starts.append(mark)
    start = starts[first]
    end = (
        starts[last + 1]
        if last + 1 < len(starts)
        else min(
            len(lines),
            sequence.end_mark.line
            + int(sequence.end_mark.index >= len(text) and bool(lines) and not text.endswith(("\n", "\r"))),
        )
    )
    while (
        end > marks[last] + 1
        and lines[end - 1].lstrip().startswith("#")
        and not lines[end - 1].startswith(indent)
    ):
        end -= 1
    nl = "\r\n" if "\r\n" in text else "\n"
    child = "".join(line[len(indent) :] if line.startswith(indent) else line for line in lines[start:end])
    replacement = indent + "- " + statement + (nl if end < len(lines) or text.endswith("\n") else "")
    return "".join(lines[:start]) + replacement + "".join(lines[end:]), child


def extract(project, data):
    name = source_name(data["path"])
    sources, _ = project_files(project)
    sources.update({source_name(k): v for k, v in (data.get("drafts") or {}).items()})
    if name not in sources:
        raise ValueError("Open a playbook or task list.")
    text = sources[name]
    document = parsed_source(name, text)
    pi = data.get("play")
    if not isinstance(document, list) or (
        pi is not None and (type(pi) is not int or not 0 <= pi < len(document))
    ):
        raise ValueError("Select an existing play or task list.")
    tasks = document if pi is None else document[pi].get("tasks", [])
    first, last = data["first"], data["last"]
    if (
        not isinstance(tasks, list)
        or not all(type(v) is int for v in (first, last))
        or not 0 <= first <= last < len(tasks)
    ):
        raise ValueError("Choose a contiguous range of tasks.")
    if not all(_simple(t) for t in tasks[first : last + 1]):
        raise ValueError("This selection contains YAML anchors or tags that may depend on the caller.")
    base = posixpath.dirname(name)
    if data["kind"] == "role":
        role = data["destination"]
        if not isinstance(role, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", role):
            raise ValueError("Use lowercase letters, digits and underscores for the role name.")
        directory = posixpath.join(base, "roles", role)
        target = posixpath.join(directory, "tasks", "main.yml")

        def include(owner):
            reference = role
            if posixpath.dirname(owner) != base:
                reference = posixpath.relpath(directory, posixpath.dirname(owner) or ".")
                if not reference.startswith("."):
                    reference = "./" + reference
            return {
                "ansible.builtin.import_role": {"name": reference}
            }, "ansible.builtin.import_role: {name: " + _literal(reference) + "}"

    elif data["kind"] == "tasks":
        target = source_name(data["destination"])
        if not target.lower().endswith((".yaml", ".yml")):
            raise ValueError("Choose a YAML task file.")

        def include(owner):
            rel = posixpath.relpath(target, posixpath.dirname(owner) or ".")
            return {"ansible.builtin.import_tasks": rel}, "ansible.builtin.import_tasks: " + _literal(rel)

    else:
        raise ValueError("Choose task file or role.")
    if target in sources:
        raise FileExistsError("Choose a new task file or role entry point.")
    new_source(project, target)
    item, statement = include(name)
    tree = yaml.compose(text, Loader=yaml.SafeLoader)
    seq = tree if pi is None else _node(tree.value[pi], "tasks")
    rendered = _splice(text, seq, first, last, statement) if isinstance(seq, yaml.SequenceNode) else None
    chosen = tasks[first : last + 1]
    expected = _plain(document)
    selected = expected if pi is None else expected[pi]["tasks"]
    selected[first : last + 1] = [item]
    if rendered:
        parent, child = rendered
        try:
            if not _same(_plain(parsed_source(name, parent)), expected) or not _same(
                _plain(parsed_source(target, child)), _plain(chosen)
            ):
                rendered = None
        except ValueError:
            rendered = None
    if not rendered:
        child_nodes = CommentedSeq(deepcopy(t) for t in chosen)
        for i in range(first, last + 1):
            if i in tasks.ca.items:
                child_nodes.ca.items[i - first] = deepcopy(tasks.ca.items[i])
        child = _dump(child_nodes, "")
        del tasks[first : last + 1]
        tasks.insert(first, item)
        parent = _dump(document, text)
    changes = {name: parent, target: child}
    before = {name: text, target: None}
    warnings = []
    if any(
        re.search(r"\b(?:src|include_tasks|import_tasks|include_vars|role_path|playbook_dir)\b", line)
        for line in child.splitlines()
    ):
        warnings.append("Review relative paths inside the extracted tasks from their new directory.")
    second = data.get("also")
    if second:
        second = source_name(second)
        if second in (name, target) or second not in sources:
            raise ValueError("Choose another existing playbook.")
        additional = parsed_source(second, sources[second])
        index = data.get("alsoPlay", 0)
        if (
            not isinstance(additional, list)
            or type(index) is not int
            or not 0 <= index < len(additional)
            or "hosts" not in additional[index]
        ):
            raise ValueError("Choose a play with hosts in the second playbook.")
        additional[index].setdefault("tasks", CommentedSeq()).append(include(second)[0])
        changes[second] = _dump(additional, sources[second])
        before[second] = sources[second]
    return {"changes": changes, "before": before, "warnings": warnings}
