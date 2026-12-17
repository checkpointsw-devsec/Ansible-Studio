"""Read-only assistance for a draft. Jinja expressions are parsed without rendering them."""
import re

from jinja2 import TemplateSyntaxError
from ruamel.yaml.error import YAMLError
from ruamel.yaml.nodes import MappingNode, ScalarNode, SequenceNode

from studio.analysis.jinja_references import _ENV, _GLOBALS, VARIABLE_NAME
from studio.analysis.reference_scan import _source
from studio.project.documents import _yaml
from studio.project.source_workspace import SourceIndex, action_of, line_of, mask_no_log, parsed_source, permitted_text, source_name
from studio.variables.project_variables import Definitions, protected
from studio.variables.variable_context import CallerScopes, node_at

_CONDITIONS = {"when", "until", "changed_when", "failed_when"}


def syntax(name, text):
    name = source_name(name)
    issues = []
    try:
        document = parsed_source(name, text)
        safe, masked = mask_no_log(name, text)
    except (ValueError, RecursionError) as exc:
        if str(exc).startswith("Invalid YAML"):
            try:
                permitted_text(name, text)
                mask_no_log(name, text)
            except ValueError:
                return {"issues": [], "withheld": True}
            mark = re.search(r"line (\d+), column (\d+)", str(exc))
            return {"issues": [{"line": int(mark[1]) if mark else 1, "column": int(mark[2]) if mark else 1,
                                "kind": "YAML", "message": "Check YAML indentation, quoting and duplicate keys."}]}
        return {"issues": [], "withheld": True}

    hidden = []
    if masked:
        for i, value in enumerate(safe.splitlines(), 1):
            if value == "# Hidden by no_log":
                if hidden and hidden[-1][1] == i - 1:
                    hidden[-1][1] = i
                else:
                    hidden.append([i, i])

    def check(expression, line, bare=False):
        if not bare and not any(mark in expression for mark in ("{{", "{%", "{#")):
            return
        try:
            _ENV.parse("{{ " + expression + " }}" if bare and "{{" not in expression else expression)
        except TemplateSyntaxError as exc:
            issues.append({"line": line + (exc.lineno or 1) - 1, "column": 1, "kind": "Jinja",
                           "message": str(exc.message).splitlines()[0][:220]})
        except (RecursionError, ValueError, OverflowError):
            issues.append({"line": line, "column": 1, "kind": "Jinja", "message": "Expression is too complex to parse."})

    if name.lower().endswith((".yaml", ".yml")):
        if not any(mark in safe for mark in ("{{", "{%", "{#", *_CONDITIONS)):
            return {"issues": [], "hidden": hidden}
        # Use the original scalar spans for template errors so folded and literal blocks retain physical line numbers.
        graph = SourceIndex(())
        graph.collect(name, document)
        task_lines = {row["line"] for row in graph.symbols}
        try:
            root = _yaml().compose(safe)
        except (YAMLError, ValueError, RecursionError):
            return {"issues": [], "withheld": True}
        stack, seen = [(root, False)], set()
        while stack and len(issues) < 20:
            node, bare = stack.pop()
            if node is None or node.tag == "!unsafe" or (id(node), bare) in seen:
                continue
            seen.add((id(node), bare))
            if isinstance(node, MappingNode):
                for key, child in reversed(node.value):
                    if isinstance(key, ScalarNode) and not protected(str(key.value), ""):
                        stack.append((child, key.value in _CONDITIONS and node.start_mark.line + 1 in task_lines))
                        stack.append((key, False))
            elif isinstance(node, SequenceNode):
                stack.extend((child, bare) for child in reversed(node.value))
            elif isinstance(node, ScalarNode) and (node.tag.endswith(":str") or bare):
                source, _ = _source(safe, node)
                first = node.start_mark.line + 1 + int(node.style in ("|", ">"))
                check(source, first, bare)
    else:
        check(safe, 1)
    return {"issues": issues, "hidden": hidden}


def parameters(catalog, name, text):
    name = source_name(name)
    if not name.lower().endswith((".yaml", ".yml")):
        return {"issues": []}
    try:
        # Removing protected tasks first also covers a no_log inherited from a block or play.
        permitted_text(name, text)
        visible, _ = mask_no_log(name, text)
        document = parsed_source(name, visible)
    except (ValueError, RecursionError):
        return {"issues": []}
    graph = SourceIndex(())
    graph.collect(name, document)
    issues, details = [], {}

    def inspect(arguments, options, module, depth=0):
        if not isinstance(arguments, dict) or depth > 8:
            return
        aliases = {}
        for key, spec in options.items():
            names = spec.get("aliases") or []
            for alias in names if isinstance(names, list) else [names]:
                if isinstance(alias, str):
                    aliases[alias] = key
        arbitrary = "free_form" in options or module in ("ansible.builtin.set_fact", "ansible.builtin.add_host")
        for key, value in arguments.items():
            if len(issues) >= 80:
                return
            if not isinstance(key, str) or protected(key, value) or any(t in key for t in ("{{", "{%")):
                continue
            spec = options.get(aliases.get(key, key))
            at = line_of(arguments, key)
            if spec is None:
                if not arbitrary and not key.startswith("_") and key not in ("args", "free_form"):
                    issues.append({"line": at, "column": 1, "kind": "Module argument",
                                   "message": key + " is absent from the installed option metadata for " + module + "."})
                continue
            choices = spec.get("choices")
            samples = value if spec.get("type") == "list" and isinstance(value, list) else [value]
            if isinstance(choices, (list, tuple)) and choices and any(isinstance(v, (str, int, float, bool))
                               and "{{" not in str(v) and "{%" not in str(v)
                               and str(v).casefold() not in {str(c).casefold() for c in choices} for v in samples):
                labels = ", ".join(str(c) for c in choices[:12])
                issues.append({"line": at, "column": 1, "kind": "Module argument",
                               "message": "Documented choices for " + key + " in " + module + " include " + labels + "."})
            if spec.get("suboptions"):
                for entry in samples:
                    inspect(entry, spec["suboptions"], module, depth + 1)

    for symbol in graph.symbols:
        task = node_at(document, symbol["trail"])
        action = symbol["module"]
        if not action or not isinstance(task, dict):
            continue
        if action not in details:
            try:
                details[action] = catalog.detail(action)
            except (ValueError, OSError):
                details[action] = {}
        info = details[action]
        # Bundled summaries and schemas inferred from project uses can be partial.
        if info.get("source") == "installed" and info.get("options"):
            inspect(task.get(action), info["options"], info["name"])
            inspect(task.get("args"), info["options"], info["name"])
    return {"issues": issues}


def _trail_at(text, line):
    """Find the YAML address at a physical source line without following aliases out of their spans."""
    node = _yaml().compose(text)
    trail, seen = [], set()
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        children = ((key.value, value) for key, value in node.value if isinstance(key, ScalarNode)) if isinstance(node, MappingNode) else (
            enumerate(node.value) if isinstance(node, SequenceNode) else ())
        found = next(((key, child) for key, child in children if child.start_mark.line <= line - 1
                      <= child.end_mark.line - int(child.end_mark.column == 0)), None)
        if found is None:
            break
        key, node = found
        trail.append(key)
    return tuple(trail)


def _template_bindings(text, cursor_line, cursor_column):
    scopes = [("template", {})]
    statement = []
    in_block = False
    # Reading only the completed statements before the cursor also supports unfinished expressions.
    lines = text.splitlines(keepends=True)
    prefix = "".join(lines[:cursor_line - 1]) + (lines[cursor_line - 1][:cursor_column] if cursor_line <= len(lines) else "")
    try:
        for line, kind, value in _ENV.lex(prefix):
            if kind == "block_begin":
                statement, in_block = [], True
            elif in_block and kind == "block_end":
                in_block = False
                if not statement:
                    continue
                op, args = statement[0][1], statement[1:]
                if op in ("endfor", "endwith", "endmacro", "endblock", "endcall") and len(scopes) > 1:
                    if scopes[-1][0] == op[3:]:
                        scopes.pop()
                elif op == "else" and scopes[-1][0] == "for":
                    scopes[-1][1].clear()
                elif op in ("for", "with", "macro", "block", "call"):
                    if op == "macro" and args and args[0][0] == "name":
                        scopes[-1][1][args[0][1]] = args[0][2]
                    bound = {}
                    scopes.append((op, bound))
                    if op == "for":
                        for token, name, at in args:
                            if name == "in":
                                break
                            if token == "name":
                                bound[name] = at
                        bound["loop"] = statement[0][2]
                    elif op in ("with", "macro"):
                        for i, (token, name, at) in enumerate(args):
                            if token == "name" and ((op == "with" and i + 1 < len(args) and args[i+1][1] == "=")
                                                    or (op == "macro" and i and args[i-1][1] in ("(", ","))):
                                bound[name] = at
                elif op == "set":
                    for token, name, at in args:
                        if name in ("=", "|", "."):
                            break
                        if token == "name":
                            scopes[-1][1][name] = at
            elif in_block and kind != "whitespace":
                statement.append((kind, value, line))
    except (TemplateSyntaxError, RecursionError, ValueError):
        pass
    return {name: line for _, scope in scopes for name, line in scope.items()}


def symbols(project, data):
    """Offer project candidates with their owners. No definition values leave this endpoint."""
    owner = source_name(data["path"])
    query = str(data.get("query", ""))[:180]
    exact = bool(data.get("exact"))
    if data.get("kind") == "filter":
        names = sorted(key for key in _ENV.filters if key.startswith(query))
        return {"items": [{"name": key, "kind": "Jinja filter", "path": "", "line": 1} for key in names[:120]], "more": len(names) > 120}
    parts = query.split(".")
    if any(not VARIABLE_NAME.fullmatch(part) for part in parts[:-1]):
        return {"items": [], "more": False}
    scope = Definitions(project, data.get("drafts"))
    results = {}
    hidden = {}
    contexts, trail = [], ()
    line = max(1, int(data.get("line", 1)))
    text = scope.texts.get(owner, "")
    if owner in scope.documents:
        trail = _trail_at(text, line) if owner.lower().endswith((".yaml", ".yml")) else ()
        contexts = CallerScopes(scope).for_use(owner, trail)
    reachable = set().union(*(context.owners for context in contexts))
    runtime = set().union(*(context.runtime for context in contexts))

    def add(name, path="", line=1, kind="", label="", value=None, visibility="project"):
        if protected(name, value) or not VARIABLE_NAME.fullmatch(name):
            return
        if path:
            if path not in hidden:
                try:
                    visible, masked = mask_no_log(path, scope.texts[path])
                    hidden[path] = {i for i, v in enumerate(visible.splitlines(), 1) if masked and v == "# Hidden by no_log"}
                except ValueError:
                    hidden[path] = None
            if hidden[path] is None or line in hidden[path]:
                return
        if len(parts) > 1:
            if name != parts[0]:
                return
            for key in parts[1:-1]:
                value = value.get(key) if isinstance(value, dict) else None
            names = [key for key in value if isinstance(key, str) and VARIABLE_NAME.fullmatch(key) and not protected(key, value[key])] if isinstance(value, dict) else []
        else:
            names = [name]
        for identifier in names:
            if (identifier == parts[-1] if exact else identifier.casefold().startswith(parts[-1].casefold())):
                full = ".".join([*parts[:-1], identifier])
                at = line_of(value, identifier) if len(parts) > 1 and hasattr(value, "lc") else line
                key = (full, path, at)
                results[key] = {"name": full, "path": path, "line": at, "kind": kind, "label": label, "visibility": visibility}

    for record in scope.records:
        location = scope.owners[record["owner"]]
        values = node_at(scope.documents[location["path"]], location["trail"])
        raw = values.get(record["name"]) if isinstance(values, dict) else record["value"]
        add(record["name"], location["path"], record["line"], location["scope"], location["label"], raw,
            "caller" if record["owner"] in reachable else "project")
    if text and not owner.lower().endswith((".yaml", ".yml")):
        for identifier, at in _template_bindings(text, line, int(data.get("column", 0))).items():
            add(identifier, owner, at, "template binding", visibility="local")
    for item in scope.graph.symbols:
        path = item["path"]
        task = node_at(scope.documents[path], item["trail"])
        if not isinstance(task, dict) or task.get("no_log"):
            continue
        if path == owner and tuple(item["trail"]) == trail[:len(item["trail"])] and (
            "loop" in task or any(str(key).startswith("with_") for key in task)
        ):
            control = task.get("loop_control") or {}
            if isinstance(control, dict):
                loop_key = next((key for key in task if key == "loop" or str(key).startswith("with_")), "loop")
                for field, identifier in (("loop_var", control.get("loop_var", "item")), ("index_var", control.get("index_var"))):
                    if isinstance(identifier, str):
                        at = line_of(control, field) if field in control else line_of(task, loop_key)
                        add(identifier, path, at, "loop binding", item["name"], visibility="local")
        if isinstance(task.get("register"), str):
            add(task["register"], path, line_of(task, "register"), "registered result", item["name"],
                visibility="runtime" if task["register"] in runtime else "project")
        action = action_of(task)
        if action.rsplit(".", 1)[-1] == "set_fact" and isinstance(task.get(action), dict):
            for key, value in task[action].items():
                if isinstance(key, str) and key != "cacheable":
                    add(key, path, line_of(task[action], key), "set_fact", item["name"], value,
                        visibility="runtime" if key in runtime else "project")
    if not exact:
        for name in sorted(_GLOBALS):
            add(name, kind="Ansible / Jinja")
    ranked = sorted(results.values(), key=lambda row: ({"local": 0, "caller": 1, "runtime": 2, "project": 3}[row["visibility"]],
                                                       row["path"] != owner, not bool(row["path"]), row["name"], row["path"], row["line"]))
    if not exact:
        candidates = {}
        for item in ranked:
            if item["name"] not in candidates:
                candidates[item["name"]] = dict(item, count=0)
            candidates[item["name"]]["count"] += 1
        ranked = list(candidates.values())
    return {"items": ranked[:120], "more": len(ranked) > 120}
