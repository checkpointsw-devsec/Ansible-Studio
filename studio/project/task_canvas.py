"""Identify editable Ansible task lists and keep leading task comments with their tasks."""
from pathlib import PurePosixPath

from ruamel.yaml import YAML
from ruamel.yaml.tokens import BlockEntryToken, BlockSequenceStartToken, FlowSequenceEndToken, FlowSequenceStartToken, ScalarToken


def task_directory(path):
    folders = {part.lower() for part in PurePosixPath(path or "").parts[:-1]}
    return bool(folders & {"tasks", "handlers"})


def allowed_path(path):
    parts = [part.lower() for part in PurePosixPath(path or "").parts[:-1]]
    data_folders = {"group_vars", "host_vars", "vars", "defaults", "plugins", "inventory", "inventories", "library", "venv"}
    for i, folder in enumerate(parts):
        if folder in {"tasks", "handlers"}:
            return True
        if folder == "roles":
            return len(parts) > i+2 and parts[i+2] in {"tasks", "handlers"}
        if folder in data_folders:
            return False
    return "collections" not in parts


def empty_source(text):
    return not any(isinstance(token, ScalarToken) for token in YAML(typ="rt").scan(text))


def fill_empty_list(text, body):
    """Preserve comments, markers, and newline style when the first task is inserted."""
    bom = text.startswith("\ufeff")
    raw = text.removeprefix("\ufeff").replace("\r\n", "\n")
    lines = raw.splitlines(keepends=True)
    tokens = list(YAML(typ="rt").scan(raw))
    opening = next((t for t in tokens if isinstance(t, FlowSequenceStartToken)), None)
    if opening:
        closing = next(t for t in tokens if isinstance(t, FlowSequenceEndToken))
        before = raw[:opening.start_mark.index]
        inner = raw[opening.end_mark.index:closing.start_mark.index]
        after = raw[closing.end_mark.index:]
        inline, _, suffix = after.partition("\n")
        comments = [line.lstrip() for line in (inner+"\n"+inline).splitlines() if line.lstrip().startswith("#")]
        prefix = before if before.endswith("\n") else before.rstrip()+("\n" if before.strip() else "")
        prefix += "".join(comment+"\n" for comment in comments)
    else:
        end = next((i for i, line in enumerate(lines) if line.startswith("...")), len(lines))
        prefix, suffix = "".join(lines[:end]), "".join(lines[end:])
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    rendered = prefix + body + suffix
    if not raw.endswith("\n"):
        rendered = rendered.removesuffix("\n")
    if "\r\n" in text:
        rendered = rendered.replace("\n", "\r\n")
    return ("\ufeff" if bom else "") + rendered


def dash_lines(text, count):
    if not count:
        return []
    tokens = YAML(typ="rt").scan(text)
    column, marks = None, []
    for token in tokens:
        if column is None:
            if isinstance(token, FlowSequenceStartToken):
                return []
            if isinstance(token, BlockSequenceStartToken):
                column = token.start_mark.column
        elif isinstance(token, BlockEntryToken) and token.start_mark.column == column:
            marks.append(token.start_mark.line)
    return marks if len(marks) == count else []


def separate_headings(text, count):
    """ruamel can attach a following task's comment to the previous task's last scalar."""
    lines = text.splitlines(keepends=True)
    headings, removed = {}, set()
    marks = dash_lines(text, count)
    for i, mark in enumerate(marks):
        column = len(lines[mark]) - len(lines[mark].lstrip(" \ufeff"))
        start = mark
        while start and lines[start-1].removeprefix("\ufeff").startswith(" " * column + "#"):
            start -= 1
        if start < mark:
            headings[i] = "".join(lines[start:mark]).removeprefix("\ufeff")
            removed.update(range(start, mark))
    footer = ""
    if marks:
        start = next((i for i in range(marks[-1]+1, len(lines)) if lines[i].startswith("...")), len(lines))
        end = start
        while start > marks[-1]+1 and (lines[start-1].startswith("#") or not lines[start-1].strip()):
            start -= 1
        if start < end and any(line.startswith("#") for line in lines[start:end]):
            footer = "".join(lines[start:end])
            removed.update(range(start, end))
    cleaned = "".join(line for i, line in enumerate(lines) if i not in removed)
    if text.startswith("\ufeff") and not cleaned.startswith("\ufeff"):
        cleaned = "\ufeff" + cleaned
    return cleaned, headings, footer


def restore_headings(text, headings, footer=""):
    if not any(headings) and not footer:
        return text
    bom = text.startswith("\ufeff")
    lines = text.removeprefix("\ufeff").splitlines(keepends=True)
    marks = dash_lines(text, len(headings))
    nl = "\r\n" if "\r\n" in text else "\n"
    if footer:
        at = next((i for i, line in enumerate(lines) if line.startswith("...")), len(lines))
        if at and not lines[at-1].endswith(("\r", "\n")):
            lines[at-1] += nl
        lines.insert(at, footer)
    for at, comment in reversed(list(zip(marks, headings))):
        if comment:
            lines.insert(at, comment if comment.endswith(("\n", "\r")) else comment+nl)
    return ("\ufeff" if bom else "") + "".join(lines)
