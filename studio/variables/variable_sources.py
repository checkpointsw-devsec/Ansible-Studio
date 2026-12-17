"""Static variable definitions for the picker. Never evaluate Jinja or run inventory plugins."""
from collections import defaultdict
import os
import posixpath
import re

from studio.project.project_data import ProjectData, _check_path, _kind, _parse, _snapshot, _validated


_MASK = "\u2022" * 6
_SECRET_NAME = re.compile(
    r"(?:^|[^a-z0-9])(?:vault|pass(?:word|wd|phrase|code)?|credentials?|tokens?|secrets?|"
    r"(?:api|private|access|secret|signing)[_-]?key)(?:$|[^a-z0-9])", re.I
)


def _protected(key, value):
    name = re.sub(r"([a-z])([A-Z])", r"\1_\2", key).lower()
    if isinstance(value, bool) and re.search(r"(?:^|_)(?:use|enable)_", name):
        return False
    if _SECRET_NAME.search(name):
        return True
    if isinstance(value, str):
        if "{{" in value or "{%" in value:
            return bool(_SECRET_NAME.search(value))
        return bool(re.search(r"-----BEGIN [^\n]*PRIVATE KEY|://[^/\s@]+:[^/\s@]+@", value))
    return False


def _mask(value):
    if isinstance(value, dict):
        return {key: _MASK if _protected(key, child) else _mask(child)
                for key, child in value.items()}
    if isinstance(value, list):
        return [_mask(child) for child in value]
    return _MASK if _protected("", value) else value


def _file_scope(path, explicit, play):
    parts = path.split("/")
    for i, folder in enumerate(parts[:-1]):
        if folder.lower() not in ("group_vars", "host_vars"):
            continue
        owner = parts[i + 1]
        if i + 2 == len(parts):
            owner = posixpath.splitext(owner)[0]
        if folder.lower() == "host_vars":
            return "host", owner
        return ("overall" if owner == "all" else "group"), owner
    if explicit:
        return "play", str(play.get("name") or play.get("hosts") or "Current play")
    return "file", ""


def _included(playbook, play):
    """Resolve literal include names relative to the playbook, never to the server cwd."""
    folder = posixpath.dirname((playbook or "").replace("\\", "/"))
    entries = play.get("vars_files") or []
    if isinstance(entries, str):
        entries = [entries]
    if not isinstance(entries, list):
        return
    for item in entries:
        if not isinstance(item, str) or any(t in item for t in (":", "{{", "{%")):
            continue
        name = posixpath.normpath(posixpath.join(folder, item.replace("\\", "/")))
        try:
            # Validate every component as a variables path without changing editable roots.
            # Only the actual relative name is used for lookups or filesystem reads.
            _kind("vars/" + name)
        except ValueError:
            continue
        yield name


class _Inventory:
    def __init__(self):
        self.parents = defaultdict(set)
        self.members = defaultdict(set)
        self.hosts = set()
        self.blocks = []

    def add(self, source, groups, parent=None, trail=()):
        for name, node in groups.items():
            group = node or {}
            location = (*trail, name)
            if parent:
                self.parents[name].add(parent)
            hosts = group.get("hosts") or {}
            self.members[name].update(hosts)
            self.hosts.update(hosts)
            if group.get("vars"):
                scope = "overall" if name == "all" else "group"
                self.blocks.append((source, scope, name, group["vars"], (*location, "vars")))
            for alias, values in hosts.items():
                if values:
                    self.blocks.append((source, "host", alias, values, (*location, "hosts", alias)))
            self.add(source, group.get("children") or {}, name, (*location, "children"))

    def match(self, pattern):
        """Actual host limits and dynamic patterns require Ansible. Keep uncertain results unknown."""
        fields = pattern if isinstance(pattern, list) else [pattern]
        targets = {part.strip() for field in fields if isinstance(field, str)
                   for part in re.split(r"[:,]", field) if part.strip()}
        simple = (all(isinstance(field, str) and "::" not in field for field in fields)
                  and all(re.fullmatch(r"[\w.-]+|\*", target) for target in targets))
        everyone = simple and bool(targets & {"all", "*"})
        unknown = not targets or not simple
        for group, hosts in self.members.items():
            # Walk upward from each group. Multiple inventory files may reference the same group.
            ancestors = set()
            pending = list(self.parents[group])
            while pending:
                ancestor = pending.pop()
                if ancestor not in ancestors:
                    ancestors.add(ancestor)
                    pending.extend(self.parents[ancestor])
            for ancestor in ancestors:
                self.members[ancestor].update(hosts)
        selected = set()
        for target in targets:
            if target in self.hosts:
                selected.add(target)
            elif target in self.members:
                selected.update(self.members[target])
            else:
                unknown = True

        def applies(scope, owner):
            if scope == "file":
                return False
            if scope in ("overall", "play") or everyone:
                return True
            if not simple:
                return None
            if owner in targets:
                return True
            if scope == "host" and owner in selected:
                return True
            if scope == "group" and selected.intersection(self.members.get(owner, ())):
                return True
            return None if unknown else False
        return applies


class VariableSources:
    def __init__(self, project):
        self.files = ProjectData(project)

    def collect(self, playbook, play, drafts=None):
        if not isinstance(play, dict) or not isinstance(playbook, str):
            raise ValueError("Choose a playbook and a play.")
        if drafts is not None and not isinstance(drafts, dict):
            raise ValueError("Expected project drafts keyed by file name.")
        index = self.files.list()
        warnings = index["warnings"]
        sources = {os.path.normcase(name): name for kind in ("inventory", "variables")
                   for name in index[kind]}
        includes = {os.path.normcase(path): path for path in _included(playbook, play)}
        extra = {}
        for key, path in includes.items():
            if key in sources:
                continue
            try:
                _kind(path)
            except ValueError:
                pass
            else:
                continue  # Managed files that failed validation remain excluded.
            try:
                # Read only requested YAML mappings (for example env/common.yml).
                # These never become new ProjectData edit targets.
                text, _ = _snapshot(_check_path(self.files.project, path), path)
                if text is not None:
                    _, extra[key] = _parse(text, "variables")
                    sources[key] = path
            except (OSError, ValueError):
                warnings.append(f"Skipped protected, invalid or unsupported file: {path}")

        pending = {}
        for filename, data in (drafts or {}).items():
            try:
                if not isinstance(filename, str):
                    raise ValueError("Draft names must be strings.")
                key = os.path.normcase(filename.replace("\\", "/"))
                path, kind = (sources[key], "variables") if key in extra else _kind(filename)
                sources[key] = path
                pending[key] = _validated(data, kind)
            except (ValueError, TypeError):
                if isinstance(filename, str):
                    sources.pop(os.path.normcase(filename.replace("\\", "/")), None)
                warnings.append("Skipped an unsupported or protected draft.")

        inventory = _Inventory()
        blocks = []
        revisions = {}
        # Keep distinct definitions, including multiple owners of the same name.
        for key in dict.fromkeys([k for k in sources if k not in includes] + list(includes)):
            if key not in sources:
                continue
            path = sources[key]
            try:
                if key in extra:
                    kind, data = "variables", pending.get(key, extra[key])
                else:
                    _, kind = _kind(path)
                    if key in pending:
                        # The open draft owns the revision of the file it was based on.
                        data = pending[key]
                    else:
                        document = self.files.open(path)
                        data = document["data"]
                        revisions[key] = document["revision"]
            except (ValueError, OSError):
                warnings.append(f"Could not read {path}.")
                continue
            if kind == "inventory":
                inventory.add(path, data)
            else:
                scope, owner = _file_scope(path, key in includes, play)
                blocks.append((path, scope, owner, data, ()))

        matches = inventory.match(play.get("hosts"))
        records = []
        for source, scope, owner, values, trail in inventory.blocks + blocks:
            path_key = os.path.normcase(source)
            explicit = path_key in includes
            applies = explicit or matches(scope, owner)
            for name, value in values.items():
                if not re.fullmatch(r"[a-zA-Z_]\w*", name):
                    continue
                secret = _protected(name, value)
                record = {"name": name, "source": source, "scope": scope, "owner": owner,
                          "value": None if secret else _mask(value), "applicable": applies,
                          "draft": path_key in pending, "explicit": explicit}
                if secret:
                    record.update(secret=True, has_value=value is not None and value != "")
                elif path_key not in extra:
                    # Use raw YAML keys, including every inventory group on the way to a host.
                    record.update(edit_path=[*trail, name], revision=revisions.get(path_key))
                records.append(record)
        return {"records": records, "warnings": warnings}

