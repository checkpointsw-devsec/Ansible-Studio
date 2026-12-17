"""Browse a project and manage individual editor files."""

import os
import secrets
import stat

from studio.project.documents import _SAVE_LOCK
from studio.project.ini_source import editable_inventory, inventory_name
from studio.project.project_data import _LOCK as _DATA_LOCK, _check_path
from studio.project.requirements_file import _LOCK as _REQUIREMENTS_LOCK
from studio.project.source_workspace import read_source, source_name, source_revision
from studio.refactor.rename_files import _EXTENSIONS, _current, _root, _validate_part, _write, commit_files


STARTERS = {
    "playbook": "- name: New play\n  hosts: all\n  gather_facts: false\n  tasks: []\n",
    "tasks": "[]\n",
    "variables": "{}\n",
    "inventory": "all:\n  hosts: {}\n",
    "ini": "[all]\n",
    "yaml": "---\n",
    "template": "",
}


def directory_path(root, name):
    if not isinstance(name, str) or "\\" in name:
        raise ValueError("Enter a project-relative folder path using forward slashes.")
    if not name:
        return root
    for part in name.split("/"):
        _validate_part(part)
    return _check_path(root, name)


class ProjectExplorer:
    def __init__(self, project):
        self.project = _root(project)
        self.removed = {}

    def children(self, folder):
        directory = directory_path(self.project, folder)
        entries = []
        with os.scandir(directory) as children:
            for child in children:
                try:
                    _validate_part(child.name)
                    info = os.lstat(child.path)
                    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN
                            or child.is_symlink() or getattr(child, "is_junction", lambda: False)()
                            or getattr(info, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        kind = "folder"
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        suffix = os.path.splitext(child.name)[1].lower()
                        name = "/".join(filter(None, (folder, child.name)))
                        kind = "source" if suffix in _EXTENSIONS or editable_inventory(self.project, name) else "other"
                    else:
                        continue
                    entries.append({"name": child.name, "kind": kind})
                except (ValueError, OSError):
                    continue
        entries.sort(key=lambda entry: (entry["kind"] != "folder", entry["name"].casefold(), entry["name"]))
        return {"entries": entries}

    def create(self, name, kind):
        if kind == "folder":
            if not name:
                raise ValueError("Enter a folder name.")
            directory_path(self.project, name)
            target = _check_path(self.project, name, create=True)
            if target.exists():
                raise FileExistsError("A file or folder already uses that path.")
            target.mkdir()
        else:
            name = inventory_name(name) if kind == "ini" else source_name(name)
            if kind not in STARTERS:
                raise ValueError("Choose a file type.")
            yaml = name.lower().endswith((".yaml", ".yml"))
            if kind != "ini" and yaml == (kind == "template"):
                raise ValueError("Use .j2, .jinja or .jinja2 for a template and .yml or .yaml for YAML.")
            if _check_path(self.project, name).exists():
                raise FileExistsError("A file or folder already uses that path.")
            commit_files(self.project, {name: STARTERS[kind]}, {name: None}, inventories=kind == "ini")
        return {"path": name}

    def preview(self, name):
        source = read_source(self.project, name)
        return {"path": name, "revision": source_revision(source["text"])}

    def remove(self, name, revision):
        with _SAVE_LOCK, _DATA_LOCK, _REQUIREMENTS_LOCK:
            text = read_source(self.project, name)["text"]
            if source_revision(text) != revision:
                raise FileExistsError("This file changed on disk. Review it again before removing it.")
            target = _current(self.project, name, text)
            mode = stat.S_IMODE(target.stat().st_mode)
            ticket = secrets.token_urlsafe(18)
            target.unlink()
            self.removed[ticket] = (name, text, mode)
            if len(self.removed) > 8:
                del self.removed[next(iter(self.removed))]
        return {"path": name, "undo": ticket}

    def restore(self, ticket):
        with _SAVE_LOCK, _DATA_LOCK, _REQUIREMENTS_LOCK:
            if ticket not in self.removed:
                raise ValueError("This removal is no longer available to undo.")
            name, text, mode = self.removed[ticket]
            if _check_path(self.project, name).exists():
                raise FileExistsError("Another file now uses this path. Move it before restoring the original.")
            _write(self.project, name, None, text, mode=mode)
            del self.removed[ticket]
        return {"path": name}
