"""Locate literal Jinja template dependencies without evaluating template expressions."""
from ast import literal_eval
import json
from pathlib import PurePosixPath
import posixpath
import fnmatch

from jinja2 import Environment, TemplateSyntaxError, nodes


def _roots(owner):
    parts = PurePosixPath(owner).parts
    roots = [posixpath.dirname(owner)]
    if "templates" in parts[:-1]:
        last = max(i for i, part in enumerate(parts[:-1]) if part == "templates")
        roots.append("/".join(parts[:last + 1]))
    return list(dict.fromkeys([*roots, "templates", ""]))


def _targets(owner, label, names):
    paths = (posixpath.normpath(posixpath.join(base, label)) for base in _roots(owner))
    return list(dict.fromkeys(path for path in paths if path in names))


def _tokens(text):
    # Jinja's lexer normalizes line endings. Map its token offsets to the original bytes' character positions.
    normalized, positions, i = [], [], 0
    while i < len(text):
        positions.append(i)
        if text[i] == "\r":
            normalized.append("\n")
            i += 2 if text[i:i + 2] == "\r\n" else 1
        else:
            normalized.append(text[i])
            i += 1
    positions.append(i)
    normalized = "".join(normalized)
    cursor, statement = 0, None
    for line, kind, value in Environment(keep_trailing_newline=True).lex(normalized):
        at = normalized.find(value, cursor)
        if at < 0:
            raise ValueError("A template token could not be located in the original text.")
        cursor = at + len(value)
        if kind == "block_begin":
            statement = []
        elif kind == "block_end" and statement is not None:
            if statement and statement[0][1] in ("include", "extends", "import", "from"):
                yield statement
            statement = None
        elif statement is not None and kind != "whitespace":
            statement.append((kind, value, line, positions[at], positions[cursor]))


def template_dependencies(owner, text, names):
    """Literal include candidates for a read-only impact graph. Empty targets need runtime resolution."""
    try:
        for statement in _tokens(text):
            args = statement[1:]
            stop = next((i for i,t in enumerate(args) if t[0] == "name" and t[1] in ("ignore","with","without","as","import")), len(args))
            expr = args[:stop]
            if len(expr) == 1 and expr[0][0] == "string":
                t = expr[0]
                yield t[2], _targets(owner, literal_eval(t[1]), names)
            elif statement[0][1] == "include" and expr and expr[0][1] == "[" and expr[-1][1] == "]" and all(
                    t[0] == "string" or t[1] in ("[", "]", ",") for t in expr):
                for t in expr:
                    if t[0] == "string":
                        yield t[2], _targets(owner, literal_eval(t[1]), names)
            else:
                yield statement[0][2], []
    except (TemplateSyntaxError, ValueError, SyntaxError):
        yield 1, []


def lookup_warnings(owner, text, old, new):
    """Controller lookups can use a caller's search path, so show relevant calls for review."""
    if not any(token in text for token in ("lookup", "query", "q(")):
        return []
    try:
        expressions = Environment().parse(text)
    except (TemplateSyntaxError, RecursionError):
        return []
    result = []
    for call in expressions.find_all(nodes.Call):
        if not isinstance(call.node, nodes.Name) or call.node.name not in ("lookup", "query", "q"):
            continue
        if not call.args or not isinstance(call.args[0], nodes.Const):
            continue
        plugin = str(call.args[0].value).rsplit(".", 1)[-1]
        if plugin not in ("file", "template", "first_found", "fileglob"):
            continue
        args = call.args[1:]
        names = [posixpath.basename(str(arg.value)) for arg in args if isinstance(arg, nodes.Const)]
        dynamic = not args or len(names) != len(args)
        relevant = any(fnmatch.fnmatchcase(posixpath.basename(path), pattern) for path in (old, new) for pattern in names)
        if owner == old or dynamic or relevant:
            result.append({"path": owner, "line": call.lineno,
                           "reason": "Review the " + plugin + " lookup. Its search path depends on the calling play or role."})
    return result


def template_moves(owner, text, old, new, before, after):
    moved = new if old == owner else owner
    edits, rows, manual, blocked = [], [], [], []
    try:
        for statement in _tokens(text):
            command = statement[0][1]
            args = statement[1:]
            if not args:
                continue
            row = {"path": owner, "line": args[0][2], "kind": "Jinja " + command}
            stop = next((i for i, token in enumerate(args) if token[0] == "name" and token[1] in
                         ("ignore", "with", "without", "as", "import")), len(args))
            expr = args[:stop]
            strings = [v for v in expr if v[0] == "string"]
            indexed = (command == "include" and expr and expr[0][1] == "[" and expr[-1][1] == "]"
                       and all(v[0] == "string" or v[1] in ("[", "]", ",") for v in expr))
            if not strings or not (indexed or len(expr) == 1):
                manual.append({**row, "reason": "The Jinja template path is evaluated at runtime."})
                continue
            for _, quoted, line, start, end in strings:
                label = literal_eval(quoted)
                targets = _targets(owner, label, before)
                site = {**row, "line": line, "before": label}
                if len(targets) != 1:
                    if owner == old or old in targets:
                        manual.append({**site, "reason": "The template search path has multiple or unknown targets."})
                    continue
                desired = new if targets[0] == old else targets[0]
                if _targets(moved, label, after) == [desired]:
                    continue
                proposals = [posixpath.relpath(desired, base or ".") for base in _roots(moved)]
                value = next((v for v in sorted(set(proposals), key=lambda v: (v.count("/"), len(v), v))
                              if ".." not in v.split("/") and _targets(moved, v, after) == [desired]), None)
                if value is None:
                    blocked.append({**site, "reason": "No unambiguous Jinja loader path reaches the moved template."})
                    continue
                spelling = (json.dumps(value, ensure_ascii=False) if quoted.startswith('"') else
                            "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'")
                edits.append((start, end, spelling))
                rows.append({**site, "after": value, "target": desired})
    except (TemplateSyntaxError, ValueError, SyntaxError):
        manual.append({"path": owner, "line": 1, "reason": "The template's dependency expressions could not be parsed."})
        return text, [], manual, []
    for start, end, new_value in reversed(edits):
        text = text[:start] + new_value + text[end:]
    return text, rows, manual, blocked
