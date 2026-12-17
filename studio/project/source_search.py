"""Literal line search over editable project sources and their current drafts."""

from collections import OrderedDict
import re
import stat
from threading import Lock
from time import monotonic

from studio.execution.failure_details import Redactor
from studio.project.project_data import _check_path
from studio.refactor.rename_files import _read, _validate_text
from studio.project.source_workspace import editable_source_name, mask_no_log, permitted_text, source_revision


PAGE_LINES = 60
BATCH_FILES = 48
BATCH_SECONDS = 0.45
EXCERPT_SIDE = 60


def editor_lines(text):
    # A textarea normalizes CRLF and CR to LF. Other Unicode separators stay in the line.
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def candidate_text(root, name, drafts):
    from studio.project.ini_source import candidate, check_inventory_file
    path = check_inventory_file(root, name) if candidate(name) else _check_path(root, name)
    if name not in drafts:
        return _read(path)
    if path.exists():
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise ValueError("Expected a regular file without links.")
    text = drafts[name]
    _validate_text(text)
    return text


def match_row(name, number, line, hit, draft, revision):
    start, end = hit.span()
    left, right = max(0, start - EXCERPT_SIDE), min(len(line), end + EXCERPT_SIDE)
    return dict(path=name, line=number, revision=revision, column=len(line[:start].encode("utf-16-le")) // 2, draft=draft,
                before=("…" if left else "") + line[left:start], match=hit.group(),
                after=line[end:right] + ("…" if right < len(line) else ""))


class SourceSearch:
    def __init__(self):
        self.access = OrderedDict()
        self.lock = Lock()

    def _withheld_lines(self, name, text, revision):
        """Cache matching permissions by content digest. No source text is retained."""
        key = name, revision
        with self.lock:
            if key in self.access:
                self.access.move_to_end(key)
                return self.access[key]
        try:
            permitted_text(name, text)
            safe = text
            if name.lower().endswith((".yaml", ".yml")) or re.search(r"\bno_log\s*:", text):
                safe, _ = mask_no_log(name, text)
            safe = Redactor().source(safe)
            if text == safe:
                hidden = frozenset()
            else:
                original, filtered = editor_lines(text), editor_lines(safe)
                hidden = (frozenset(i for i, (a, b) in enumerate(zip(original, filtered), 1) if a != b)
                          if len(original) == len(filtered) else None)
        except (ValueError, RecursionError):
            hidden = None
        with self.lock:
            if hidden is None or len(hidden) <= 1024:
                self.access[key] = hidden
                if len(self.access) > 256:
                    self.access.popitem(last=False)
        return hidden

    def find(self, root, data):
        query, paths = data.get("query"), data.get("paths")
        if (not isinstance(query, str) or not query.strip() or len(query) > 256
                or any(c in query for c in ("\r", "\n", "\x00"))):
            raise ValueError("Enter a single line of search text, up to 256 characters.")
        if not isinstance(paths, list) or len(paths) > BATCH_FILES:
            raise ValueError("Choose up to 48 project sources per search batch.")
        paths = [editable_source_name(name) for name in paths]
        drafts = data.get("drafts", {})
        if not isinstance(drafts, dict) or drafts.keys() - set(paths):
            raise ValueError("Each searched draft needs a selected source path.")
        cursor = data.get("cursor") or {}
        if not isinstance(cursor, dict):
            raise ValueError("Invalid source search position.")
        index, first = cursor.get("index", 0), cursor.get("line", 1)
        if type(index) is not int or type(first) is not int or not 0 <= index <= len(paths) or first < 1:
            raise ValueError("Invalid source search position.")
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        rows, deadline = [], monotonic() + BATCH_SECONDS
        next_page = None
        for position in range(index, len(paths)):
            name = paths[position]
            if position > index and monotonic() >= deadline:
                next_page = dict(index=position, line=1)
                break
            try:
                text = candidate_text(root, name, drafts)
                if not pattern.search(text):
                    continue
                revision = source_revision(text)
                hidden = self._withheld_lines(name, text, revision)
                if hidden is None:
                    continue
            except (OSError, ValueError):
                continue
            lines = editor_lines(text)
            for number in range(first if position == index else 1, len(lines) + 1):
                if number in hidden:
                    continue
                line = lines[number - 1]
                hit = pattern.search(line)
                if hit:
                    rows.append(match_row(name, number, line, hit, name in drafts, revision))
                    if len(rows) == PAGE_LINES:
                        if number < len(lines):
                            next_page = dict(index=position, line=number + 1)
                        elif position + 1 < len(paths):
                            next_page = dict(index=position + 1, line=1)
                        return dict(matches=rows, next=next_page)
        return dict(matches=rows, next=next_page)
