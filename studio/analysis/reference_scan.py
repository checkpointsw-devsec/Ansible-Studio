"""Static reference search. Parse structure, then splice only matched variable tokens.

This module never executes templates, imports Ansible plugins or reads project files.
"""
from bisect import bisect_right
import re

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode


_NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_TOKEN = re.compile(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|\w+|==|!=|>=|<=|\S""", re.S)
_START = re.compile(r"{[{%#]")
_RAW_END = re.compile(r"{%[-+]?\s*endraw\s*[-+]?%}")
_METHODS = frozenset("items keys values pop clear update copy get setdefault popitem fromkeys".split())
_FIELDS = frozenset("""
    name hosts msg var that loop with_items loop_control label when until failed_when changed_when
    break_when vars vars_files args src dest command cmd stdin argv body url headers register
    source destination path file tags environment become delegate_to notify value content
""".split())
_ACTIONS = {"debug", "assert", "set_fact", "include_vars"}
_AFTER = {"until", "failed_when", "changed_when"}
_BRANCHES = {"block", "rescue", "always"}
_SECTIONS = ("pre_tasks", "tasks", "post_tasks", "handlers")
_SHADOW = "A local definition can change which variable this name refers to."
_PRIVATE = "Protected field. Review the reference in the source file."
_DYNAMIC = "The key or scope is resolved at runtime."
_LITERAL = "This name is accessed indirectly. Review the lookup manually."
_TEMPLATE = "A local template binding uses this name."


def _mapping(node):
    if not isinstance(node, MappingNode):
        return {}
    return {k.value: v for k, v in node.value if isinstance(k, ScalarNode)}


def _value(node):
    return node.value if isinstance(node, ScalarNode) else ""


def _compose(text):
    # compose creates representation nodes only. No YAML constructors are used.
    try:
        return yaml.compose(text, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError, ValueError):
        raise ValueError("Check YAML syntax before editing references.") from None


def _source(text, node):
    """Match logical Jinja quotes while retaining offsets into the original YAML."""
    start, end = node.start_mark.index, node.end_mark.index
    if node.style in ("|", ">"):
        # A block scalar's first line can include a comment.
        split = text.find("\n", start, end)
        start = end if split < 0 else split + 1
    if node.style not in ("'", '"'):
        return text[start:end], range(start, end + 1)
    start, end = text.find(node.style, start, end) + 1, end - 1
    decoded, positions = [], []
    while start < end:
        positions.append(start)
        if node.style == "'" and text.startswith("''", start):
            start += 1
        elif node.style == '"' and text[start] == "\\" and start + 1 < end:
            start += 1
            if text[start] not in '"\\/':
                decoded.append(" ")
                start += 1
                continue
        decoded.append(text[start])
        start += 1
    return "".join(decoded), positions + [end]


def _fragments(text, bare):
    """Yield template expression/statement tokens, respecting strings, comments and raw blocks."""
    if bare and not _START.match(text.lstrip()):
        tokens = list(_TOKEN.finditer(text))
        if not any(t[0] in ("'", '"') for t in tokens):
            yield False, tokens
        return
    cursor = 0
    while match := _START.search(text, cursor):
        opener = match[0]
        if opener == "{#":
            end = text.find("#}", match.end())
            if end < 0:
                return
            cursor = end + 2
            continue
        statement = opener == "{%"
        closer = "%}" if statement else "}}"
        depth = 0
        tokens = []
        for tok in _TOKEN.finditer(text, match.end()):
            if depth == 0 and text.startswith(closer, tok.start()):
                cursor = tok.start() + 2
                break
            if tok[0] in ("'", '"'):
                return
            if tok[0] in ("{", "[", "("):
                depth += 1
            elif tok[0] in ("}", "]", ")"):
                depth -= 1
            tokens.append(tok)
        else:
            return
        if statement and tokens and tokens[0][0] in ("-", "+"):
            tokens.pop(0)
        if statement and tokens and tokens[0][0] == "raw":
            end = _RAW_END.search(text, cursor)
            if not end:
                return
            cursor = end.end()
            continue
        yield statement, tokens


def _part(words, i):
    """Parse one static attribute or literal subscript. Return its key and token span."""
    if i+1 < len(words) and words[i] == ".":
        key = words[i+1]
        if _NAME.fullmatch(key):
            return key, i+1, i+2
        if key.isascii() and key.isdigit() and len(key) < 20:
            return int(key), i+1, i+2
    if i+2 < len(words) and words[i] == "[" and words[i+2] == "]":
        key = words[i+1]
        if key.isascii() and key.isdigit() and len(key) < 20:
            return int(key), i+1, i+3
        if key[0] in ("'", '"') and key[-1] == key[0] and "\\" not in key:
            return key[1:-1], i+1, i+3
    return None


def _candidate(words, i, old):
    """Locate the leaf token of a path. Never match an arbitrary object's attribute."""
    word = words[i]
    after = words[i+1] if i+1 < len(words) else None
    before = words[i-1] if i else None
    if before in (".", "|", "is") or after == "=" or (before == "not" and i > 1 and words[i-2] == "is"):
        return
    reason = None
    if word == old[0]:
        leaf, cursor = i, i+1
        if after == "(":
            reason = _DYNAMIC
    elif word in ("vars", "hostvars"):
        cursor = i+1
        if word == "hostvars":
            host = _part(words, cursor)
            if host:
                cursor = host[2]
            elif cursor+2 < len(words) and words[cursor] == "[" and words[cursor+2] == "]":
                cursor += 3
            else:
                return
            reason = _DYNAMIC
        root = _part(words, cursor)
        if not root or root[0] != old[0]:
            return
        _, leaf, cursor = root
    elif (word in ("lookup", "query", "q") and after == "(" and i+4 < len(words)
          and words[i+2].strip("'\"") in ("vars", "ansible.builtin.vars")
          and words[i+3] == "," and words[i+4][1:-1] == old[0]):
        return i+4, _LITERAL
    else:
        return
    for target in old[1:]:
        part = _part(words, cursor)
        if not part:
            if cursor < len(words) and words[cursor] == "[":
                return leaf, _DYNAMIC
            return
        key, leaf, cursor = part
        if key != target:
            if key == "get" and cursor+1 < len(words) and words[cursor] == "(" and words[cursor+1][1:-1] == target:
                return cursor+1, _LITERAL
            return
        if key in _METHODS and words[leaf-1] == ".":
            reason = _DYNAMIC
    return leaf, reason


def _replacement(tokens, leaf, value, style):
    token = tokens[leaf]
    start, end = token.span()
    if token[0][0] in ("'", '"'):
        quote = token[0][0]
        start += 1
        end -= 1
        value = value.replace("\\", "\\\\").replace(quote, "\\" + quote)
    elif leaf and tokens[leaf-1][0] == "." and (
            not _NAME.fullmatch(value) or value in _METHODS or value.startswith("__")):
        start = tokens[leaf-1].start()
        quote = '"' if style == "'" else "'"
        value = "[" + quote + value.replace("\\", "\\\\").replace(quote, "\\" + quote) + quote + "]"
    if style == "'":
        value = value.replace("'", "''")
    elif style == '"':
        value = value.replace("\\", "\\\\").replace('"', '\\"')
    return start, end, value



class _Scanner:
    def __init__(self, source, old, new, play, task, origin, inspect):
        self.text = source
        self.old = old
        self.new = new
        self.names = {old[0], new[0]}
        self.play_filter = play
        self.task_filter = task
        self.origin = origin
        self.lines = [0] + [m.end() for m in re.finditer(r"\r\n?|\n", source)]
        self.edits = []
        self.rows = []
        self.visited = set()
        self.location = {}
        self.address = ()
        self.inspect = inspect

    def record(self, tokens, i, leaf, offsets, style, label, reason):
        offset = offsets[tokens[i].start()]
        line = bisect_right(self.lines, offset)
        match = dict(self.location, line=line, column=offset-self.lines[line-1]+1,
                     context=label)
        if reason:
            match["reason"] = reason
        if self.inspect:
            self.inspect(match, self.address)
        if not match.get("reason") and self.old != self.new:
            start, end, value = _replacement(tokens, leaf, self.new[-1], style)
            self.edits.append((offsets[start], offsets[end], value))
        self.rows.append(match)
        if len(self.rows) > 20000:
            raise ValueError("Too many references in one file.")

    def expressions(self, source, offsets, label, reason, style=None, bare=False):
        if self.old[0] not in source:
            return
        bindings = [False]
        for statement, tokens in _fragments(source, bare):
            if not tokens:
                continue
            words = [token[0] for token in tokens]
            command = words[0] if statement else ""
            if command in ("endfor", "endwith", "endmacro", "endcall"):
                if len(bindings) > 1:
                    bindings.pop()
                continue
            # Inspect the iterable or assignment before installing a local binding.
            start = 1 if statement else 0
            bind = False
            if command in ("for", "set", "macro", "with", "call", "from", "import"):
                delimiter = "in" if command == "for" else "="
                prefix = words.index(delimiter) if delimiter in words else len(words)
                bind = bool(self.names.intersection(words[1:prefix]))
                start = prefix+1
                if command in ("macro", "from", "import"):
                    bind = bool(self.names.intersection(words[1:]))
                    start = len(words)
            loop_test = words.index("if", start) if bind and command == "for" and "if" in words[start:] else len(words)
            for i in range(start, len(words)):
                hit = _candidate(words, i, self.old)
                if hit:
                    leaf, issue = hit
                    problem = reason or (_TEMPLATE if bindings[-1] or i > loop_test else None) or issue
                    self.record(tokens, i, leaf, offsets, style, label, problem)
            if command in ("for", "with", "macro", "call"):
                bindings.append(bindings[-1] or bind)
            elif bind:
                bindings[-1] = True

    def guard(self, node, reason):
        if node is None or id(node) in self.visited:
            return False, reason
        self.visited.add(id(node))
        if len(self.visited) > 100000:
            raise ValueError("Too many YAML nodes.")
        start = node.start_mark.index
        if self.text[start:start+1] in ("&", "!") or "<<" in _mapping(node):
            reason = reason or "YAML alias, merge or tag. Review in the source file."
        return True, reason

    def walk(self, node, label, reason=None, *, action=None, bare=False, flow=False, trail=()):
        previous, self.address = self.address, trail
        try:
            self.walk_value(node, label, reason, action, bare, flow)
        finally:
            self.address = previous

    def walk_value(self, node, label, reason, action, bare, flow):
        visit, reason = self.guard(node, reason)
        if not visit:
            return
        if isinstance(node, ScalarNode):
            if self.old[0] not in node.value:
                return
            if re.search(r"://[^/\s@]+:[^/\s@]+@|-----BEGIN [^\n]*PRIVATE KEY", node.value):
                reason = _PRIVATE
            source, offsets = _source(self.text, node)
            if node.style == '"' and re.search(r"\\[xuU]", self.text[node.start_mark.index:node.end_mark.index]):
                reason = reason or "Escaped YAML characters. Review the expression manually."
            first = len(self.edits)
            self.expressions(source, offsets, label, reason, node.style, bare)
            if node.style is None and len(self.edits) > first:
                # A formerly plain condition can become a YAML boolean or a flow
                # collection when moving from dot to bracket syntax.
                changed = self.edits[first:]
                quote = any(" #" in value or ": " in value or (flow and "[" in value)
                            for _, _, value in changed)
                if quote or self.new[-1].lower() in {"yes", "no", "on", "off", "true", "false", "null"}:
                    start, end = offsets[0], offsets[-1]
                    scalar = source
                    for a, b, value in reversed(changed):
                        scalar = scalar[:a-start] + value + scalar[b-start:]
                    if quote or scalar == self.new[-1]:
                        if "\n" in scalar or "\r" in scalar:
                            raise ValueError("Quote this multiline expression before renaming.")
                        self.edits[first:] = [(start, end, "'" + scalar.replace("'", "''") + "'")]
        elif isinstance(node, SequenceNode):
            for index, item in enumerate(node.value):
                self.walk(item, label, reason, action=action, bare=bare, flow=node.flow_style, trail=(*self.address, index))
        else:
            for field, value in _mapping(node).items():
                is_condition = (action, field) in (("debug", "var"), ("assert", "that"),
                                                   ("loop_control", "break_when"))
                field_label = label + " · " + field if field in _FIELDS and len(label) < 70 else label
                self.walk(value, field_label, reason, bare=is_condition, flow=node.flow_style, trail=(*self.address, field))

    def defines(self, mapping):
        if isinstance(mapping, SequenceNode):
            return any(self.names.intersection(_mapping(item)) for item in mapping.value)
        return bool(self.names.intersection(_mapping(mapping)))

    def tasks(self, node, section, label, inherited=None, nested=False, trail=()):
        visit, inherited = self.guard(node, inherited)
        if not visit or not isinstance(node, SequenceNode):
            return inherited
        start = self.task_filter if not nested else None
        if start is not None and section != "tasks":
            if self.origin != "register" or section == "pre_tasks":
                return inherited
            start = None
        for index, row in enumerate(node.value):
            if start is not None and (index < start or (index > start and self.origin != "register")):
                continue
            visit, issue = self.guard(row, inherited)
            if not visit:
                continue
            if not nested:
                self.location.update(task=index, section=section)
            desc = (label + " · " if label else "") + {
                "handlers": "Handler", "pre_tasks": "Pre-task", "post_tasks": "Post-task"
            }.get(section, "Task") + f" {index+1}"
            if not isinstance(row, MappingNode):
                # Top-level YAML sequences may also be lists of variable values.
                self.visited.discard(id(row))
                self.walk(row, desc, issue, flow=node.flow_style, trail=(*trail, index))
                continue
            fields = _mapping(row)
            target = index == start and start is not None
            if not self.inspect and not (target and self.origin == "task") and self.defines(fields.get("vars")):
                issue = issue or _SHADOW
            loops = {k for k in fields if k == "loop" or k.startswith("with_")}
            control = _mapping(fields.get("loop_control"))
            aliases = {_value(control.get("loop_var")) or "item", _value(control.get("index_var"))}
            if _value(control.get("extended")).lower() in ("true", "yes", "on"):
                aliases.add("ansible_loop")
            local = issue
            if loops and self.names.intersection(aliases) and not (target and self.origin == "loop"):
                local = local or _SHADOW
            output = _value(fields.get("register")) in self.names
            action = next((k.split(".")[-1] for k in fields if k.split(".")[-1] in _ACTIONS and
                           ("." not in k or k.startswith(("ansible.legacy.", "ansible.builtin.")))), None)
            for key, value in fields.items():
                if key == "register":
                    continue
                if target and self.origin == "register" and key not in _AFTER:
                    continue
                if target and self.origin == "loop" and key in loops:
                    continue
                reason = issue if key in loops else local
                if key in _AFTER and output and not (target and self.origin == "register"):
                    reason = reason or _SHADOW
                if key in _BRANCHES:
                    inner = self.tasks(value, key, desc, reason, nested=True, trail=(*trail, index, key))
                    if inner and inner != reason:
                        inherited = inherited or _SHADOW
                    continue
                module = key.removeprefix("ansible.builtin.").removeprefix("ansible.legacy.")
                if key == "args":
                    module = action
                if module == "set_fact" and self.defines(value):
                    inherited = inherited or _SHADOW
                if module == "include_vars" and _value(_mapping(value).get("name")) in self.names:
                    inherited = inherited or _SHADOW
                field_label = desc + " · " + key if key in _FIELDS else desc
                self.walk(value, field_label, reason,
                          action=module, bare=key in _AFTER or key == "when", flow=row.flow_style, trail=(*trail, index, key))
            if output and not (target and self.origin == "register"):
                inherited = inherited or _SHADOW
        return inherited

    def document(self, root):
        if root is None:
            return
        is_list = isinstance(root, SequenceNode)
        if is_list and any(set(_mapping(p)).intersection({"hosts", "import_playbook",
                                                           "ansible.builtin.import_playbook"}) for p in root.value):
            for index, play in enumerate(root.value):
                if self.play_filter is not None and index != self.play_filter:
                    continue
                visit, shared = self.guard(play, None)
                if not visit:
                    continue
                self.location = {"play": index}
                label = f"Play {index+1}"
                fields = _mapping(play)
                shadow = not self.inspect and self.defines(fields.get("vars"))
                prompts = fields.get("vars_prompt")
                if isinstance(prompts, SequenceNode):
                    shadow |= any(_value(_mapping(p).get("name")) in self.names for p in prompts.value)
                reason = shared or (_SHADOW if shadow and self.play_filter is None and self.task_filter is None else None)
                if self.task_filter is None:
                    for key, value in fields.items():
                        if key not in _SECTIONS:
                            self.walk(value, label + (" · " + key if key in _FIELDS else ""),
                                      reason, bare=key == "when", flow=play.flow_style, trail=(index, key))
                for section in _SECTIONS:
                    reason = self.tasks(fields.get(section), section, label, reason, trail=(index, section))
        elif self.play_filter is None:
            if is_list:
                self.tasks(root, "tasks", "")
            elif self.task_filter is None:
                self.walk(root, "Variables")

    def finish(self):
        chunks, cursor = [], 0
        for start, end, value in sorted(self.edits):
            if start < cursor:
                raise ValueError("Overlapping variable references. Review this file manually.")
            chunks.extend((self.text[cursor:start], value))
            cursor = end
        chunks.append(self.text[cursor:])
        rows = sorted(self.rows, key=lambda match: (match["line"], match["column"]))
        return "".join(chunks), rows


def scan(text, old, new, *, template=False, play=None, task=None, origin=None, inspect=None):
    """Return updated source and 1-based occurrence locations. A reason means no edit.

    play and task are zero-based. With neither supplied, local definitions shadow
    project-level variables. A scoped task origin can be task, loop or register.
    """
    if not isinstance(text, str) or len(text.encode("utf-8")) > 2 * 1024 * 1024:
        raise ValueError("Scan a UTF-8 file of at most 2 MB.")
    if any(marker in text for marker in ("$ANSIBLE_VAULT", "!vault", "-----BEGIN PGP MESSAGE-----", "ENC[AES256_GCM,")):
        raise ValueError("Encrypted content is excluded.")
    if not old or not new or tuple(old[:-1]) != tuple(new[:-1]):
        raise ValueError("A rename can only change the final variable name.")
    for parts in (old, new):
        if (not isinstance(parts, (list, tuple)) or not isinstance(parts[0], str)
                or not _NAME.fullmatch(parts[0]) or not isinstance(parts[-1], str)
                or not parts[-1] or re.search(r"[\x00-\x1f{}]", parts[-1])):
            raise ValueError("Use a valid variable path.")
    if task is not None and origin not in ("task", "loop", "register"):
        raise ValueError("Choose a task variable, a loop or a registered result.")
    scanner = _Scanner(text, old, new, play, task, origin, inspect)
    if template:
        scanner.expressions(text, range(len(text)+1), "Template", None)
    else:
        scanner.document(_compose(text))
    result, matches = scanner.finish()
    if not template and result != text:
        _compose(result)
    return result, matches

