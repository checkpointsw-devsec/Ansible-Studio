"""Recognize static INI inventories without loading an inventory plugin."""
from pathlib import PurePosixPath
import os
import re
import stat

from studio.execution.failure_details import sensitive_watch_key
from studio.project.project_data import _check_path
from studio.refactor.rename_files import _read, _validate_part, _validate_text

_RESERVED = {"readme", "license", "licence", "copying", "makefile", "dockerfile", "containerfile",
             "changelog", "authors", "notice", "jenkinsfile", "rakefile", "gemfile", "procfile"}
_SETTING = re.compile(r"""(?<![\w.-])["']?([\w.-]+)["']?[ \t]*=[ \t]*""")
_REFERENCE = re.compile(r"""["']?\{\{\s*[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*\s*\}\}["']?(?=\s|$)""")
_KEY_PATHS = {"ansible_private_key_file", "ansible_ssh_private_key_file"}


def inventory_name(name):
    if not isinstance(name, str) or not name or "\\" in name:
        raise ValueError("Choose a project-relative inventory path with forward slashes.")
    for part in name.split("/"):
        _validate_part(part)
    path = PurePosixPath(name)
    if (path.suffix.lower() not in ("", ".ini") or path.name.casefold() in _RESERVED
            or any(part.lower() in {"group_vars", "host_vars", "vars"} for part in path.parts[:-1])):
        raise ValueError("Choose a static .ini or extensionless inventory.")
    return name


def candidate(name):
    return PurePosixPath(name).suffix.lower() in ("", ".ini")


def permitted_inventory(name, text, *, unfinished=False):
    from studio.execution.run_inventories import looks_like_inventory

    inventory_name(name)
    _validate_text(text)
    if re.search(r"-----BEGIN [^\n]*PRIVATE KEY|://[^\s/:@]+:[^\s/@]+@", text, re.I):
        raise ValueError("This inventory contains inline credentials.")
    for line in text.splitlines():
        for match in _SETTING.finditer(line):
            key = match[1].lower()
            value = line[match.end():].lstrip()
            if key in _KEY_PATHS or not value or value.startswith(("#", ";")) or _REFERENCE.match(value):
                continue
            if sensitive_watch_key(key) or key == "sshpass":
                raise ValueError("This inventory contains inline credentials.")
    if text.lstrip("\ufeff \r\n\t").startswith("#!"):
        raise ValueError("Executable inventory sources are excluded from editing.")
    if unfinished:
        return
    meaningful = any(line.strip() and not line.lstrip().startswith(("#", ";"))
                     for line in text.lstrip("\ufeff").splitlines())
    path = PurePosixPath(name)
    conventional = (path.suffix.lower() == ".ini" or path.name.lower() in {"hosts", "inventory"}
                    or any(p.lower() in {"inventory", "inventories"} for p in path.parts[:-1]))
    if (not meaningful and not conventional or meaningful and not looks_like_inventory(text, False, strict=True)):
        raise ValueError("This file is not a static INI inventory. Use host lines, [group], [group:children] or [group:vars].")


def check_inventory_file(root, name):
    """Exclude dynamic scripts and linked files even when their names resemble inventory."""
    path = _check_path(root, inventory_name(name))
    if path.exists():
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Choose a regular inventory file without links.")
        # DrvFS can synthesize execute bits on every ordinary Windows file.
        drvfs = os.name == "posix" and re.match(r"^/mnt/[a-z]/", str(path))
        if os.name == "posix" and not drvfs and info.st_mode & 0o111:
            raise ValueError("Executable inventory sources are excluded from editing.")
    return path


def editable_inventory(root, name):
    if not candidate(name):
        return False
    try:
        permitted_inventory(name, _read(check_inventory_file(root, name)))
        return True
    except (ValueError, OSError):
        return False
