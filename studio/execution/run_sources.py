"""Read-only, bounded project sources retained with a local Ansible run."""

from difflib import unified_diff
from hashlib import sha256
import json
import re
import threading
import time

from studio.execution.failure_details import Redactor
from studio.integrations.git_project import GitProject, protected_content
from studio.project.project_data import _check_path
from studio.refactor.rename_files import _read, source_entries
from studio.execution.run_inventories import inventory_input
from studio.project.source_workspace import mask_no_log, permitted_text, source_name, source_revision


MAX_FILES = 400
MAX_BYTES = 8 * 1024 * 1024
PREPARE_SECONDS = 2.0


def git_head(root):
    if any((folder / ".git").exists() for folder in (root, *root.parents)):
        try:
            head = GitProject(root).text("rev-parse", "--verify", "HEAD", check=False)
            return head if re.fullmatch(r"[a-f0-9]{40,64}", head) else ""
        except (ValueError, OSError):
            pass
    return ""


def display_source(name, text, cleaner=None):
    text, hidden = mask_no_log(name, text)
    if protected_content(name, text):
        raise ValueError("Protected source.")
    permitted_text(name, text)
    safe = (cleaner or Redactor()).source(text)
    return safe, hidden or text != safe


class RunSources:
    def __init__(self, project, entry, cleaner=None, *, inventory=None):
        self.project, self.entry = project, entry
        self.inventory = inventory if inventory and inventory.get("kind") == "file" else None
        self.lock = threading.RLock()
        self.cleaner = cleaner or Redactor()
        self.head = git_head(project)
        self.dirty = None
        self.repo_prefix = ""
        if self.head:
            try:
                repository = GitProject(project)
                self.repo_prefix = repository.text("rev-parse", "--show-prefix")
                status = repository.git("status", "--porcelain=v1", "--untracked-files=normal", check=False)
                self.dirty = bool(status.stdout) if status.returncode == 0 else None
            except (OSError, ValueError):
                pass
        self.launch, self.observed, self.versions = {}, {}, {}
        self.size = 0
        self.withheld, self.overflow = set(), set()
        self.capture_launch(entry)
        deadline = time.monotonic() + PREPARE_SECONDS
        for name, path, _ in source_entries(project):
            if len(self.launch) >= MAX_FILES or self.size >= MAX_BYTES or time.monotonic() >= deadline:
                break
            if path is not None and name != entry:
                self.capture_launch(name)

    def capture_launch(self, name):
        try:
            revision = self.keep(name, _read(_check_path(self.project, source_name(name))))
        except (ValueError, OSError):
            return
        if revision:
            self.launch[name] = revision

    def keep(self, name, raw, *, observed=False):
        if name in self.withheld:
            return ""
        revision = source_revision(raw)
        if (name, revision) in self.versions:
            return revision
        try:
            display, hidden = display_source(name, raw, self.cleaner)
        except ValueError:
            return ""
        size = len(display.encode("utf-8"))
        if size > MAX_BYTES:
            return ""
        # A dynamically included file takes precedence over an unused launch copy.
        while len(self.versions) >= MAX_FILES or self.size + size > MAX_BYTES:
            unused = next((p for p in reversed(self.launch) if p != self.entry and p not in self.observed and p not in self.withheld), None)
            if not observed or unused is None:
                return ""
            old, _ = self.versions.pop((unused, self.launch.pop(unused)))
            self.size -= len(old.encode("utf-8"))
        self.versions[name, revision] = (display, hidden)
        self.size += size
        return revision

    def observe(self, name, revision):
        try:
            name = source_name(name)
        except ValueError:
            return
        if not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{64}", revision):
            return
        with self.lock:
            if name not in self.observed and len(self.observed) >= MAX_FILES:
                return
            revisions = self.observed.setdefault(name, [])
            if revision in revisions:
                return
            if len(revisions) >= 16:
                self.overflow.add(name)
                return
            revisions.append(revision)
            if (name, revision) not in self.versions:
                try:
                    raw = _read(_check_path(self.project, name))
                    if source_revision(raw) == revision:
                        self.keep(name, raw, observed=True)
                except (ValueError, OSError):
                    pass

    def protect_event(self, name, line):
        """Inherited no_log may originate outside the task's own file."""
        if not isinstance(line, int) or line < 1:
            return
        with self.lock:
            revisions = self.observed.get(name) or [self.launch.get(name)]
            try:
                source_name(name)
            except ValueError:
                return
            for revision in revisions:
                version = self.versions.get((name, revision))
                lines = version[0].splitlines() if version and version[1] else []
                if line <= len(lines) and lines[line - 1] == "# Hidden by no_log":
                    continue
                self.withheld.add(name)
                for key in [key for key in self.versions if key[0] == name]:
                    text, _ = self.versions.pop(key)
                    self.size -= len(text.encode("utf-8"))
                return

    def reference(self, name):
        with self.lock:
            if name in self.withheld:
                return dict(sourceRevisions=[], sourceStatus="Source hidden by no_log")
            seen = self.observed.get(name, [])
            if name in self.overflow:
                return dict(sourceRevisions=list(seen), sourceStatus="Ansible read more revisions · first 16 listed")
            if seen:
                return dict(sourceRevisions=list(seen), sourceStatus="Read by Ansible" if len(seen) == 1
                            else "Ansible read multiple revisions")
            if name in self.launch:
                return dict(sourceRevisions=[self.launch[name]], sourceStatus="Saved at launch · load unverified")
            return dict(sourceRevisions=[], sourceStatus="Source unavailable")

    def current(self, name):
        if name in self.withheld:
            return "", "", "protected or unavailable"
        try:
            raw = _read(_check_path(self.project, source_name(name)))
            display, _ = display_source(name, raw, self.cleaner)
            return source_revision(raw), display, "available"
        except FileNotFoundError:
            return "", "", "deleted"
        except (OSError, ValueError):
            return "", "", "protected or unavailable"

    def source(self, name, revision):
        name = source_name(name)
        if not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{64}", revision):
            raise ValueError("Choose a recorded source revision.")
        with self.lock:
            if name in self.withheld:
                raise ValueError("This source is hidden by no_log.")
            version = self.versions.get((name, revision))
            if version is None:
                raise ValueError("This source revision was unavailable for capture.")
            original, redacted = version
        current, display, state = self.current(name)
        if state == "available":
            state = "identical" if current == revision else "changed"
        pieces, size, truncated, note = [], 0, False, ""
        if state in ("changed", "deleted"):
            for line in unified_diff(original.splitlines(), display.splitlines(),
                                     "run/" + name, "current/" + name, lineterm=""):
                item = ("\n" if pieces else "") + line
                remaining = 120000 - size
                pieces.append(item[:remaining])
                size += len(item)
                if size > 120000:
                    truncated = True
                    break
            if state == "changed" and not pieces:
                note = ("Visible source matches after redaction." if original == display else
                        "Only line endings or the final newline changed.")
        with self.lock:
            if name in self.withheld:
                raise ValueError("This source is hidden by no_log.")
        return dict(path=name, revision=revision, text=original, redacted=redacted, gitHead=self.head,
                    currentState=state, currentRevision=current, diff="".join(pieces), truncated=truncated, note=note)

    def manifest(self, names):
        if not isinstance(names, list) or not 1 <= len(names) <= MAX_FILES + 2:
            raise ValueError("Choose the source paths from a rerun preview.")
        current = {}
        for name in names:
            selected_inventory = self.inventory and name == self.inventory["path"]
            if not selected_inventory:
                source_name(name)
            try:
                current[name] = (inventory_input(self.project, name)["revision"] if selected_inventory
                                 else source_revision(_read(_check_path(self.project, name))))
            except (OSError, ValueError):
                current[name] = ""
        head = git_head(self.project)
        fingerprint = sha256(json.dumps([head, current], sort_keys=True).encode()).hexdigest()
        return head, current, fingerprint

    def plan(self):
        with self.lock:
            names = sorted({self.entry, *self.observed})
            expected = {name: list(self.observed.get(name, [])) or [self.launch.get(name)] for name in names}
            if self.inventory and self.inventory["path"] not in self.observed:
                expected[self.inventory["path"]] = [self.inventory["revision"]]
                names = sorted(expected)
        head, current, fingerprint = self.manifest(names)
        visible_entry = self.current(self.entry)[0]
        if visible_entry and visible_entry != current[self.entry]:
            raise ValueError("The saved entry changed during preview. Preview the rerun again.")
        inventory_path = self.inventory["path"] if self.inventory else ""
        return dict(fingerprint=fingerprint, entry=self.entry, entryRevision=visible_entry, gitHead=head,
                    changed=[name for name in names if expected[name] != [current[name]]],
                    compared=len(names), paths=names, inventory=inventory_path,
                    inventoryRevision=current.get(inventory_path, ""))
