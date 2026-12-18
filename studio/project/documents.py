"""Round-trip editing of playbooks. No Ansible plugins or Jinja expressions run here."""

from copy import deepcopy
import io
import keyword
import os
import re
import stat
import tempfile
import threading
from pathlib import Path

from studio.project.task_canvas import allowed_path, empty_source, fill_empty_list, restore_headings, separate_headings, task_directory

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.emitter import RoundTripEmitter
from ruamel.yaml.error import CommentMark, YAMLError
from ruamel.yaml.tokens import CommentToken
from ruamel.yaml.scalarstring import DoubleQuotedScalarString, LiteralScalarString


_MAX_BYTES = 2 * 1024 * 1024
_RESERVED = {
    "group_vars", "host_vars", "vars", "roles", "tasks", "handlers", "defaults",
    "collections", "plugins", "inventory", "inventories", "library", "venv",
}
_IMPORTS = ("import_playbook", "ansible.builtin.import_playbook")
_KEYWORDS = set("""
    name args any_errors_fatal async become become_exe become_flags become_method
    become_user changed_when check_mode collections connection debugger delay
    delegate_facts delegate_to diff environment failed_when ignore_errors
    ignore_unreachable listen loop loop_control module_defaults no_log notify
    poll port register remote_user retries run_once tags throttle timeout until
    vars when
""".split())
_MODULE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*")
_SECRET = re.compile(r"(?:^|_)(?:password|passwd|passphrase|ssh_pass|ansible_pass|become_pass|api_key|private_key|secret|token)$", re.I)
_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PLAY_VARS = ("vars", "vars_files")
_SAVE_LOCK = threading.Lock()


class _PlaybookEmitter(RoundTripEmitter):
    """Align root plays at column zero while indenting nested task and argument lists."""

    def expect_block_sequence_item(self, first=False):
        if len(self.indents) != 1:
            return super().expect_block_sequence_item(first)
        offset, width = self.sequence_dash_offset, self.best_sequence_indent
        self.sequence_dash_offset, self.best_sequence_indent = 0, 2
        try:
            super().expect_block_sequence_item(first)
        finally:
            self.sequence_dash_offset, self.best_sequence_indent = offset, width


def _yaml():
    parser = YAML(typ="rt")
    parser.Emitter = _PlaybookEmitter
    parser.preserve_quotes = True
    parser.indent(mapping=2, sequence=4, offset=2)
    parser.width = 4096
    return parser


def _load(text):
    if not isinstance(text, str) or len(text.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("Choose a YAML document up to 2 MB.")
    if "$ANSIBLE_VAULT" in text or "!vault" in text:
        raise ValueError("Keep encrypted values in a separate vault file.")
    try:
        return _yaml().load(text.replace("\r\n", "\n"))
    except (YAMLError, RecursionError, ValueError) as error:
        mark = getattr(error, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise ValueError(f"Invalid YAML{where}. Check indentation and duplicate keys.") from None


def _plain(value, depth=0, budget=None):
    """Make JSON-safe copies and reject recursive or excessively expanded aliases."""
    if budget is None:
        budget = [100000]
    budget[0] -= 1
    if depth > 64 or budget[0] < 0:
        raise ValueError("This playbook has too many nested or repeated values.")
    if isinstance(value, dict):
        result = {}
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError("The editor requires string keys in playbooks.")
            if _SECRET.search(key) and child and not str(child).strip().startswith("{{"):
                raise ValueError("Move inline credentials into a separate variables file before editing.")
            result[key] = _plain(child, depth + 1, budget)
        return result
    if isinstance(value, list):
        return [_plain(item, depth + 1, budget) for item in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    return str(value)


def _task(index, task):
    if not isinstance(task, dict):
        raise ValueError("Expected a mapping for each task.")
    actions = [key for key in task if key not in _KEYWORDS and not key.startswith("with_")]
    module = actions[0] if actions else "action"
    result = {
        "id": index, "name": task.get("name", ""), "module": module,
        "args": task.get(module), "extras": {key: item for key, item in task.items()
                                             if key not in ("name", module)},
    }
    if len(actions) != 1 or module in ("block", "action", "local_action", "rescue", "always"):
        result["readonly"] = True
    return result


def _simple(value):
    """JSON loses YAML tags, anchors, merges and non-JSON scalar types."""
    if getattr(getattr(value, "anchor", None), "value", None) or getattr(getattr(value, "tag", None), "value", None):
        return False
    if isinstance(value, dict):
        return not getattr(value, "_yaml_merge", None) and all(_simple(v) for v in value.values())
    if isinstance(value, list):
        return all(_simple(v) for v in value)
    return value is None or isinstance(value, (str, bool, int, float))


def _editable(field, value):
    if field == "vars":
        return isinstance(value, dict) and all(
            isinstance(k, str) and _VARIABLE.fullmatch(k) and not keyword.iskeyword(k)
            for k in value
        ) and _simple(value)
    return isinstance(value, list) and all(
        isinstance(path, str) and path.strip() and "\x00" not in path for path in value
    ) and _simple(value)


def _play(index, play, raw):
    if not isinstance(play, dict):
        raise ValueError("Expected an Ansible playbook.")
    for key in _IMPORTS:
        if key in play:
            return {"id": index, "name": play.get("name") or str(play[key]),
                    "hosts": "", "tasks": [], "readonly": True}
    if not play.get("hosts") or not isinstance(play.get("tasks") or [], list):
        raise ValueError("Each play needs hosts and a valid task list.")
    result = {"id": index, "name": play.get("name", ""), "hosts": play["hosts"],
              "connection": play.get("connection", "default"),
              "tasks": [_task(i, task) for i, task in enumerate(play.get("tasks") or [])]}
    _mark_advanced(result["tasks"], raw.get("tasks") or [])
    # Read-only context for the picker. Editing tasks never rewrites pre_tasks.
    before = []
    for i, task in enumerate(play.get("pre_tasks") or []):
        if not isinstance(task, dict):
            continue
        model = _task(i, task)
        if isinstance(task.get("register"), str) or model["module"] in (
                "set_fact", "ansible.builtin.set_fact", "ansible.legacy.set_fact"):
            before.append(model)
    if before:
        result["pre_tasks"] = before
    for field in _PLAY_VARS:
        default = {} if field == "vars" else []
        if field in raw and not _editable(field, raw[field]):
            result[field + "_readonly"] = True
            result[field] = default
            if field == "vars_files" and isinstance(play[field], str):
                result["readonly_files"] = [play[field]]
        else:
            result[field] = play.get(field, default)
    return result


def task_file(path, document, linked=False):
    if not allowed_path(path) or not isinstance(document, list):
        return False
    located = task_directory(path) or linked
    strong = False
    for row in document:
        if not isinstance(row, dict) or any(k in row for k in ("hosts", *_IMPORTS)):
            return False
        actions = [k for k in row if isinstance(k, str) and k not in _KEYWORDS and not k.startswith("with_")]
        if not actions or any(not _MODULE.fullmatch(k) for k in actions):
            return False
        action = actions[0]
        if len(actions) > 1 and not {"block", "rescue", "always"}.issuperset(actions):
            return False
        if "." in action or action in ("debug", "command", "shell", "copy", "template", "assert", "block",
                                        "include_tasks", "import_tasks", "include_role", "import_role", "set_fact"):
            strong = True
    return located or strong


def task_model(path, document):
    tasks = [_task(i, row) for i, row in enumerate(_plain(document))]
    return [dict(id=0, name=Path(path or "Tasks").name, taskFile=True,
                 vars_readonly=True, vars_files_readonly=True, tasks=_mark_advanced(tasks, document))]


def _model(document):
    if not isinstance(document, list) or not document:
        raise ValueError("Expected a nonempty YAML list of Ansible plays.")
    return [_play(i, item, document[i]) for i, item in enumerate(_plain(document))]


def _same(a, b):
    # YAML booleans and integers compare equal in Python, but differ in module arguments.
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[key], value) for key, value in b.items())
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def _styled(value):
    """Use literal scalars for editing script bodies without quoting their newlines."""
    if isinstance(value, str):
        if "\n" in value:
            return LiteralScalarString(value.replace("\r\n", "\n"))
        # Ansible can interpret these YAML 1.1 scalar spellings as booleans.
        if value.lower() in ("yes", "no", "on", "off"):
            return DoubleQuotedScalarString(value)
    if isinstance(value, dict):
        return {key: _styled(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_styled(child) for child in value]
    return value


def _update(mapping, values):
    """Keep scalar style, order and comments on existing keys where possible."""
    for key in list(mapping):
        if key not in values:
            del mapping[key]
    for key, value in values.items():
        if key not in mapping:
            mapping[key] = _styled(value)
        elif isinstance(mapping[key], dict) and isinstance(value, dict):
            _update(mapping[key], value)
        elif not _same(_plain(mapping[key]), value):
            mapping[key] = _styled(value)


def _ordered(old, edits, change, moved=None):
    if not isinstance(edits, list):
        raise ValueError("Expected a list of plays or tasks.")
    used = set()
    result = CommentedSeq()
    for edit in edits:
        if not isinstance(edit, dict):
            raise ValueError("Expected a play or task mapping.")
        index = edit.get("id")
        if moved and id(edit) in moved:
            item, comment = moved[id(edit)]
            if comment:
                result.ca.items[len(result)] = comment
        elif index is None:
            item = CommentedMap()
        else:
            if type(index) is not int or index in used or not 0 <= index < len(old):
                raise ValueError("An edit refers to a stale or repeated item. Reopen the playbook.")
            used.add(index)
            item = old[index]
            if index in old.ca.items:
                result.ca.items[len(result)] = old.ca.items[index]
        change(item, edit)
        result.append(item)
    if old:
        result.ca.comment = old.ca.comment
        result.ca.end = old.ca.end
    return result


def _change_task(task, edit, *, nested=False):
    if task and _task(edit.get("id"), task).get("readonly"):
        return
    module = edit.get("module", "")
    if not isinstance(module, str) or not _MODULE.fullmatch(module) or module in _KEYWORDS:
        raise ValueError("Choose a valid Ansible module.")
    extras = edit.get("extras", {})
    if not isinstance(extras, dict) or any(
        key == "name" or (key not in _KEYWORDS and not key.startswith("with_")) for key in extras
    ):
        raise ValueError("Invalid task keyword or multiple module actions.")
    args = edit.get("args", {})
    if not isinstance(args, (dict, str, type(None))):
        raise ValueError("Module arguments must be a mapping or a free-form string.")
    if nested and _loop_file(edit):
        # All generated files live together. Ansible resolves nested includes
        # relative to the file containing the include, not the root playbook.
        args = dict(args, file=args["file"].split("/")[-1])
    values = {}
    if edit.get("name") or "name" in task:
        values["name"] = edit.get("name", "")
    values[module] = args
    values.update(extras)
    _update(task, values)


def _keep_heading(play, field):
    """ruamel attaches the next section's heading to the final variable or file."""
    values = play[field]
    keys = list(play)
    after = keys.index(field) + 1
    if not values or after == len(keys):
        return
    key, slot = (len(values) - 1, 0) if isinstance(values, list) else (list(values)[-1], 2)
    comments = values.ca.items.get(key)
    if not comments or not comments[slot]:
        return
    token = comments[slot]
    inline, _, heading = token.value.partition("\n")
    if not heading or any(line.strip() and not line.startswith("  #") for line in heading.splitlines()):
        return
    if inline:
        token.value = inline + "\n"
    else:
        comments[slot] = None
    target = play.ca.items.setdefault(keys[after], [None] * 4)
    target[1] = [CommentToken(heading, CommentMark(0))] + (target[1] or [])


def _change_variables(play, edit):
    moved_headings = False
    for field in _PLAY_VARS:
        if field not in edit:
            continue
        value = edit[field]
        if not _editable(field, value):
            if field == "vars":
                raise ValueError("Use a mapping of valid Ansible variable names and values.")
            raise ValueError("Use a list of non-empty file names for vars_files.")
        _plain(value)  # Apply the inline credential guard before emitting any YAML.
        if field in play and not _editable(field, play[field]):
            if value:
                raise ValueError(f"The existing {field} uses advanced YAML and is read-only.")
            continue
        if (field not in play and not value) or _same(_plain(play.get(field)), value):
            continue
        if not moved_headings:
            for current in _PLAY_VARS:
                if current in play and _editable(current, play[current]):
                    _keep_heading(play, current)
            moved_headings = True
        if not value:
            play.pop(field, None)
        elif field not in play:
            before = next((i for i, key in enumerate(play)
                           if key in ("pre_tasks", "roles", "tasks", "handlers")), len(play))
            play.insert(before, field, _styled(value))
        elif field == "vars":
            _update(play[field], value)
        else:
            files = play[field]
            for i, path in enumerate(value):
                if i == len(files):
                    files.append(_styled(path))
                elif files[i] != path:
                    files[i] = _styled(path)
            del files[len(value):]


def _change_play(play, edit, moved=None, moved_headings=None):
    if any(key in play for key in _IMPORTS):
        return
    if not edit.get("hosts"):
        raise ValueError("Enter a host or inventory group for every play.")
    new = not play
    if (edit.get("name") or "name" in play) and play.get("name") != edit.get("name", ""):
        play["name"] = edit.get("name", "")
    if play.get("hosts") != edit["hosts"]:
        play["hosts"] = _styled(edit["hosts"])
    if new:
        play["gather_facts"] = False
    current = play.get("connection", "default")
    connection = edit.get("connection", current)
    if current != connection:
        if connection in ("", "default", None):
            play.pop("connection", None)
        elif connection in ("ssh", "httpapi", "local"):
            play["connection"] = connection
        else:
            raise ValueError("Choose default, ssh, httpapi, or local for the connection.")
    _change_variables(play, edit)
    if edit.get("tasks") or play.get("tasks") or new:
        play["tasks"] = _ordered(play.get("tasks") or [], edit["tasks"], _change_task, moved)
        # Task-file headings travel separately from the rows when ungrouped.
        # Attach them at the indentation of the destination play's task list.
        for index, row in enumerate(edit["tasks"]):
            heading = (moved_headings or {}).get(id(row))
            if heading:
                comments = play["tasks"].ca.items.setdefault(index, [None] * 4)
                tokens = [CommentToken(line + "\n", CommentMark(4)) for line in heading.splitlines()]
                comments[1] = tokens + (comments[1] or [])


def _dump(updated, text):
    output = io.StringIO()
    parser = _yaml()
    normalized = text.removeprefix("\ufeff").replace("\r\n", "\n")
    # Round-trip mode drops comments before the document marker and after its end.
    header = re.match(r"(?:[ \t]*(?:#[^\n]*)?\n)*(?=---(?:[ \t]|\n))", normalized)
    footer = re.search(r"(?m)^\.\.\.[ \t]*(?:#.*)?(?:\n[ \t]*(?:#.*)?)*\Z", normalized)
    parser.explicit_start = not text or header is not None
    parser.dump(updated, output)
    rendered = (header.group() if header else "") + output.getvalue()
    if footer:
        rendered += footer.group()
    elif text and not text.endswith("\n"):
        rendered = rendered.removesuffix("\n")
    if "\r\n" in text:
        rendered = rendered.replace("\n", "\r\n")
    if text.startswith("\ufeff"):
        rendered = "\ufeff" + rendered
    return rendered


# Only Studio-generated, local include files are expanded. Arbitrary includes
# can use roles, dynamic paths or shared files and remain ordinary tasks.
_LOOP_NAME = re.compile(
    r"tasks/studio-loop-(?:[0-9a-f]{32}|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\.yml", re.I | re.ASCII
)
_MAX_LOOP_DEPTH = 16


def _loop_file(task):
    args = task.get("args")
    if task.get("module") == "ansible.builtin.include_tasks" and isinstance(args, dict):
        name = args.get("file")
        if isinstance(name, str) and _LOOP_NAME.fullmatch(name):
            return name
    return None


def _loop_tasks(plays):
    """Yield parents before descendants, including children attached by the reader."""
    names = set()

    def walk(tasks, depth):
        for task in tasks:
            if not isinstance(task, dict):
                raise ValueError("Expected a mapping for each task.")
            name = _loop_file(task)
            if name:
                if depth > _MAX_LOOP_DEPTH:
                    raise ValueError(f"Use at most {_MAX_LOOP_DEPTH} nested loop groups.")
                if name.lower() in names:
                    raise ValueError("Each loop group must have its own task file.")
                names.add(name.lower())
                yield name, task
                if "children" in task:
                    if not isinstance(task["children"], list) or not task["children"]:
                        raise ValueError("A loop group must have at least one task.")
                    yield from walk(task["children"], depth + 1)
            elif "children" in task or "childText" in task:
                raise ValueError("Invalid loop group file. Recreate this loop in the editor.")

    for play in plays:
        yield from walk(play.get("tasks", []), 1)


def _mark_advanced(tasks, raw):
    # Moving into or out of a separate YAML document cannot preserve aliases.
    for task, source in zip(tasks, raw):
        if not _simple(source):
            task["movable"] = False
    return tasks


def _child_tasks(document):
    if not isinstance(document, list) or not document:
        raise ValueError("A loop group must have at least one task.")
    tasks = [_task(i, row) for i, row in enumerate(_plain(document))]
    for row in tasks:
        # Normalize sibling includes to their project companion key in memory.
        # Reject the old ambiguous form rather than opening a different file.
        if _loop_file(row):
            raise ValueError("Use the sibling file name for a nested loop group.")
        if row.get("module") == "ansible.builtin.include_tasks" and isinstance(row.get("args"), dict):
            name = row["args"].get("file")
            if isinstance(name, str) and _LOOP_NAME.fullmatch("tasks/" + name):
                row["args"]["file"] = "tasks/" + name
    return _mark_advanced(tasks, document)


def _moved_sources(original, plays, originals, headings=None):
    """Retain scalar styles and comments when a task crosses a file boundary."""
    sources, moved_headings, loaded = {}, {}, {}

    def member(seq, index):
        if type(index) is not int or not 0 <= index < len(seq):
            raise ValueError("A moved task no longer exists. Reopen the playbook.")
        return seq[index]

    def move(task, seq, index, comments):
        source = member(seq, index)
        if task.get("id") is not None or not _simple(source) or _task(index, source).get("readonly"):
            raise ValueError("This task uses advanced YAML. Move it in a text editor.")
        sources[id(task)] = (deepcopy(source), deepcopy(seq.ca.items.get(index)))
        moved_headings[id(task)] = comments.get(index, "")

    def capture(play, task):
        if "fromGroup" in task or "fromChild" in task:
            rows = member(original, play.get("id")).get("tasks") or []
            group = member(rows, task.get("fromGroup"))
            name = _loop_file(_task(0, group))
            index = task.get("fromChild")
        elif "sourceFile" in task:
            name, index = task["sourceFile"], task.get("fromTask")
        elif "fromTask" in task:
            rows = member(original, play.get("id")).get("tasks") or []
            move(task, rows, task["fromTask"], headings or {})
            return
        else:
            return
        if not isinstance(name, str) or not _LOOP_NAME.fullmatch(name) or name not in originals:
            raise ValueError("The original loop file is missing. Reopen the playbook.")
        if name not in loaded:
            text = originals[name]
            sequence = _load(text)
            _child_tasks(sequence)
            cleaned, comments, _ = separate_headings(text, len(sequence))
            loaded[name] = (_load(cleaned) if cleaned != text else sequence, comments)
        sequence, comments = loaded[name]
        move(task, sequence, index, comments)

    for play in plays:
        for task in play.get("tasks", []):
            capture(play, task)
        for _, group in _loop_tasks([play]):
            for child in group.get("children") or []:
                if isinstance(child, dict):
                    capture(play, child)
    return sources, moved_headings


def _rows_only(tasks):
    """Compare just the YAML in this file, ignoring descendant edits."""
    return [{k: v for k, v in task.items() if k not in ("children", "childText")}
            if "children" in task else task for task in tasks]


def _render_children(plays, moved, moved_headings):
    companions = {}
    for name, task in _loop_tasks(plays):
        if "children" not in task:
            continue
        edits = task["children"]
        if not isinstance(edits, list) or not edits:
            raise ValueError("A loop group must have at least one task.")
        text = task.get("childText")
        original = _load(text) if text is not None else []
        if text is not None and _same(_child_tasks(original), _rows_only(edits)):
            companions[name] = text
        else:
            cleaned, headings, footer = separate_headings(text or "", len(original))
            if cleaned != (text or ""):
                original = _load(cleaned)
            ordered = _ordered(original, edits, lambda row, edit: _change_task(row, edit, nested=True), moved)
            comments = [moved_headings.get(id(t), headings.get(t.get("id"), "")) for t in edits]
            companions[name] = restore_headings(_dump(ordered, cleaned), comments, footer)
    return companions


class Documents:
    def __init__(self, project):
        self.project = Path(project).resolve(strict=True)

    def _path(self, name, *, variables=False, task_list=False, draft=False):
        if not isinstance(name, str) or not name or "\x00" in name:
            raise ValueError("Enter a relative YAML file name.")
        relative = Path(name.replace("\\", "/"))
        if relative.anchor or ":" in name or relative.suffix.lower() not in (".yaml", ".yml"):
            raise ValueError("Choose a .yml or .yaml file inside the project.")
        if task_list:
            from studio.project.source_workspace import source_name
            source_name(name.replace("\\", "/"))
            if not allowed_path(relative.as_posix()):
                raise ValueError("Choose a project task file outside variable and inventory folders.")
        for part in relative.parts:
            if (part.startswith(".") or "vault" in part.lower() or
                    (not variables and not task_list and part.lower() in _RESERVED)):
                raise ValueError("Choose a playbook outside hidden, variable and vault folders.")
        target = self.project / relative
        if (not target.is_relative_to(self.project) or target.resolve() != target or
                (not draft and not target.parent.is_dir()) or (task_list and target.exists() and target.stat().st_nlink > 1)):
            raise ValueError("Choose an existing project folder without symbolic links.")
        return target

    def list(self):
        names = []
        for folder, dirs, files in os.walk(self.project):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in _RESERVED
                       and (Path(folder) / d).resolve() == Path(folder) / d]
            for file in files:
                if not file.lower().endswith((".yml", ".yaml")):
                    continue
                relative = (Path(folder) / file).relative_to(self.project).as_posix()
                try:
                    _model(_load(self._read(self._path(relative))))
                except (ValueError, OSError):
                    continue
                names.append(relative)
        return sorted(names)

    @staticmethod
    def _read(path):
        if not path.is_file() or path.stat().st_size > _MAX_BYTES:
            raise ValueError("Choose an existing YAML file up to 2 MB.")
        return path.read_bytes().decode("utf-8")

    def _variables(self, document, path):
        folder = self._path(path, draft=True).parent if path else self.project
        names = set()
        for play in document:
            sources = [play.get("vars") or {}]
            files = play.get("vars_files") or []
            for file in (files if isinstance(files, list) else [files]):
                if not isinstance(file, str) or "{{" in file or "{%" in file:
                    continue
                try:
                    relative = Path(file.replace("\\", "/"))
                    if relative.anchor or ":" in file:
                        continue
                    absolute = Path(os.path.normpath(folder / relative))
                    name = absolute.relative_to(self.project).as_posix()
                    source = self._path(name, variables=True)
                    sources.append(_load(self._read(source)))
                except (ValueError, OSError):
                    continue  # Dynamic paths, vault files and external variables stay private.
            for source in sources:
                if not isinstance(source, dict):
                    continue
                names.update(key for key in source if isinstance(key, str) and not _SECRET.search(key))
                resources = source.get("resource_name_map")
                if isinstance(resources, dict):
                    for key in resources:
                        if isinstance(key, str) and not _SECRET.search(key):
                            names.add(f"n.{key}" if key.isidentifier() else f"n[{key!r}]")
            for task in (play.get("pre_tasks") or []) + (play.get("tasks") or []):
                if isinstance(task, dict) and isinstance(task.get("register"), str):
                    names.add(task["register"])
        return sorted(names)

    def _companion(self, path, name):
        if not _LOOP_NAME.fullmatch(name):
            raise ValueError("Invalid loop file path.")
        base = self._path(path, task_list=task_directory(path), draft=True).parent if path else self.project
        target = base / name
        if (target.parent.is_symlink() or target.is_symlink() or target.resolve() != target
                or (target.parent.exists() and not target.parent.is_dir())):
            raise ValueError("Keep loop files in a tasks folder without symbolic links.")
        return target

    def _describe(self, text, path, edited=None, *, task_list=False):
        document = _load(text)
        if document is None and (task_list or task_directory(path)) and empty_source(text):
            document = CommentedSeq()
        shared = task_file(path, document, linked=task_list)
        if task_list and not shared:
            raise ValueError("A task canvas needs a YAML list of Ansible tasks.")
        plays = task_model(path, document) if shared else _model(document)
        if shared:
            from studio.project.source_workspace import protect_source
            protect_source(text)
        companions = {}
        for name, task in _loop_tasks(plays):
            target = self._companion(path, name)
            source = edited[name] if edited is not None and name in edited else self._read(target)
            if shared:
                protect_source(source)
            task["children"] = _child_tasks(_load(source))
            task["childText"] = companions[name] = source
        if edited and edited.keys() - companions.keys():
            raise ValueError("A loop file has no matching include task.")
        if shared:
            variables = sorted({t["extras"]["register"] for t in plays[0]["tasks"]
                                if isinstance(t["extras"].get("register"), str) and not _SECRET.search(t["extras"]["register"])})
            return dict(text=text, plays=plays, variables=variables, companions=companions, kind="tasks")
        return {"text": text, "plays": plays, "variables": self._variables(document, path),
                "companions": companions}

    def recovered(self, path, original, text, task_list):
        self._path(path, task_list=task_list, draft=True)
        document = self._describe(text, path, task_list=task_list)
        if document["companions"]:
            return None
        return {**document, "original": original}

    def open(self, path, *, task_list=False, draft=None):
        target = self._path(path, task_list=task_list or task_directory(path), draft=draft is not None)
        if draft is not None and not task_list:
            raise ValueError("Choose a task canvas for this source draft.")
        return self._describe(self._read(target) if draft is None else draft, path, task_list=task_list)

    def _render_tasks(self, text, plays, path, originals):
        if (len(plays) != 1 or not isinstance(plays[0].get("tasks"), list) or
                any(plays[0].get(k) for k in ("hosts", "vars", "vars_files"))):
            raise ValueError("A task file contains one list of tasks. Set play options in its caller.")
        original = _load(text)
        if original is None and empty_source(text):
            original = CommentedSeq()
        if not task_file(path, original, linked=True):
            raise ValueError("Open a YAML list of Ansible tasks.")
        current = task_model(path, original)[0]["tasks"]
        if _same(current, plays[0]["tasks"]):
            return self._describe(text, path, task_list=True)
        cleaned, headings, footer = separate_headings(text, len(original))
        if cleaned != text:
            original = _load(cleaned)
        moved, moved_headings = _moved_sources([{"tasks": original}], plays, originals, headings)
        companions = _render_children(plays, moved, moved_headings)
        edits = plays[0]["tasks"]
        if _same(current, _rows_only(edits)):
            return self._describe(text, path, companions, task_list=True)
        updated = _ordered(original, edits, _change_task, moved)
        if not original and text:
            rendered = fill_empty_list(text, _dump(updated, "# tasks\n"))
        else:
            if original and original.fa.flow_style():
                updated.fa.set_flow_style()
            comments = [moved_headings.get(id(t), headings.get(t.get("id"), "")) for t in edits]
            rendered = restore_headings(_dump(updated, cleaned), comments, footer)
        return self._describe(rendered, path, companions, task_list=True)

    def render(self, text, plays, path=None, original_companions=None):
        if isinstance(plays, list) and plays and isinstance(plays[0], dict) and plays[0].get("taskFile") is True:
            return self._render_tasks(text, plays, path, original_companions or {})
        original = _load(text) if text else []
        moved, moved_headings = _moved_sources(original, plays, original_companions or {})
        companions = _render_children(plays, moved, moved_headings)
        if text:
            current = _model(original)
            if isinstance(plays, list):
                # Older clients omit these optional fields. Keep their unedited YAML verbatim.
                for old, edit in zip(current, plays):
                    if isinstance(edit, dict):
                        for field in _PLAY_VARS:
                            if field not in edit:
                                old.pop(field, None)
                                old.pop(field + "_readonly", None)
            if _same(current, [dict(p, tasks=_rows_only(p.get("tasks", []))) for p in plays]):
                return self._describe(text, path, companions)
        updated = _ordered(original, plays, lambda play, edit: _change_play(play, edit, moved, moved_headings))
        return self._describe(_dump(updated, text), path, companions)

    def _check(self, path, name, previous):
        target = self._companion(path, name) if name else self._path(path, task_list=task_directory(path))
        if previous is None:
            if target.exists():
                raise FileExistsError(f"{name or path} already exists. Choose a new file.")
        elif not target.is_file() or self._read(target) != previous:
            raise FileExistsError(f"{name or path} changed on disk. Reopen the playbook.")
        return target

    def _write(self, path, name, previous, content):
        target = self._check(path, name, previous)
        if name:
            target.parent.mkdir(exist_ok=True)
            self._check(path, name, previous)
        output = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
        temporary = Path(output.name)
        try:
            with output:
                output.write(content.encode("utf-8"))
            self._check(path, name, previous)
            if previous is not None:
                temporary.chmod(stat.S_IMODE(target.stat().st_mode))
                os.replace(temporary, target)
            elif os.name == "nt":
                os.rename(temporary, target)  # On Windows rename refuses existing destinations.
            else:
                os.link(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    def save(self, path, text, original, *, companions=None, original_companions=None, edits=None):
        shared = bool(edits and edits[0].get("taskFile")) or task_file(path, _load(text))
        self._path(path, task_list=shared, draft=shared and original is None)
        result = self._describe(text, path, companions, task_list=shared)
        old = _load(original) if original is not None else None
        old_plays = task_model(path, old or []) if shared else (_model(old) if old is not None else [])
        previous = dict(original_companions or {})
        edited_groups = dict(_loop_tasks(edits or []))
        old_names = set()
        # Only trust descendants reachable from the original playbook. Follow
        # its snapshots even when the edited tree has unwrapped a whole branch.
        for name, task in _loop_tasks(old_plays):
            old_names.add(name)
            if "children" in edited_groups.get(name, {}):
                before = edited_groups[name].get("childText")
                if not isinstance(before, str) or before != previous.setdefault(name, before):
                    raise FileExistsError("The original loop file changed. Reopen the playbook.")
            if name in previous:
                task["children"] = _child_tasks(_load(previous[name]))
        if previous.keys() - old_names:
            raise ValueError("A task file does not belong to this playbook.")
        updates = dict(companions or {})
        if old_names.intersection(updates) - previous.keys():
            raise FileExistsError("The original loop file is missing. Reopen the playbook.")
        # Check all sources, including a group being unwrapped, before any write.
        # Save includes first so the main document never refers to a missing file.
        previous[None] = original
        updates[None] = text
        if shared:
            from studio.refactor.rename_files import commit_files
            parent = Path(path).parent
            def relative(name):
                if name is None:
                    return path
                self._companion(path, name)
                return (parent / name).as_posix()
            changes = {relative(n): updates.get(n, previous.get(n)) for n in previous.keys() | updates.keys()}
            originals = {relative(n): previous.get(n) for n in previous.keys() | updates.keys()}
            commit_files(self.project, changes, originals)
            return result
        with _SAVE_LOCK:
            for name in previous.keys() | updates.keys():
                self._check(path, name, previous.get(name))
            written = []
            try:
                for name, content in updates.items():
                    before = previous.get(name)
                    if before != content:
                        self._write(path, name, before, content)
                        written.append(name)
            except Exception:
                for name in reversed(written):
                    # Only undo our own writes, leaving concurrent changes intact.
                    try:
                        if previous.get(name) is None:
                            self._check(path, name, updates[name]).unlink()
                        else:
                            self._write(path, name, updates[name], previous[name])
                    except (OSError, ValueError):
                        raise OSError("Some loop files could not be restored. Check them before retrying.") from None
                raise
        return result
