"""Select local inventory inputs without executing an inventory plugin during discovery."""

from pathlib import PurePosixPath
import re
import shlex

from studio.execution.failure_details import sensitive_watch_key
from studio.project.project_data import _check_path
from studio.refactor.rename_files import _read, _validate_part, source_entries
from studio.project.source_workspace import read_source, source_revision


_CONVENTIONAL = {"hosts", "inventory"}
_GROUP = re.compile(r"^\[([^\]\s:]+)(?::(vars|children))?\]\s*(?:[#;].*)?$")
_INI_ENV = {"ANSIBLE_INVENTORY_ENABLED": "ini", "ANSIBLE_INVENTORY_ANY_UNPARSED_IS_FAILED": "True",
            "ANSIBLE_INVENTORY_UNPARSED_FAILED": "True"}


def ini_path(name):
    if not isinstance(name, str) or not name or "\\" in name:
        raise ValueError("Choose a project-relative inventory path with forward slashes.")
    for part in name.split("/"):
        _validate_part(part)
    suffix = PurePosixPath(name).suffix.lower()
    if suffix and suffix != ".ini":
        raise ValueError("Choose a YAML or INI inventory in this project.")
    return name


def looks_like_inventory(text, conventional, *, strict=False):
    """Recognize host lists and group sections. Ansible parses the chosen file at launch."""
    body = text.lstrip("\ufeff")
    if body.lstrip().startswith("#!"):
        return False
    if conventional:
        return True
    group = None
    inspected = 0
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and not re.match(r"^\[[^]]+\]:\d+(?:\s|$)", line):
            section = _GROUP.fullmatch(line)
            if not section:
                return False
            group = section[2] or "hosts"
        elif group == "vars":
            if "=" not in line:
                return False
        else:
            # Standard INI settings use key=value or key = value at the start of a line.
            if re.match(r"[^\s=]+\s*=", line):
                return False
            try:
                fields = shlex.split(line, comments=True, posix=True)
            except ValueError:
                return False
            if strict and fields and not re.fullmatch(r"[\w.%:\[\]-]+", fields[0]):
                return False
            if not fields or any("=" not in field for field in fields[1:]):
                return False
        inspected += 1
        if not strict and inspected >= 128:
            break
    return bool(inspected)


def inventories(project, yaml_sources):
    names = set(yaml_sources)
    for name, path, _ in source_entries(project, extensions={".ini", ""}):
        if path is None:
            continue
        p = PurePosixPath(name)
        parents = {part.lower() for part in p.parts[:-1]}
        conventional = p.stem.lower() in _CONVENTIONAL or bool(parents & {"inventory", "inventories"})
        if parents & {"vars", "host_vars", "group_vars"} or (not p.suffix and not conventional):
            continue
        try:
            text = _read(_check_path(project, ini_path(name)))
        except (OSError, ValueError):
            continue
        if looks_like_inventory(text, conventional):
            names.add(name)
    return sorted(names, key=lambda n: (n.casefold(), n))


def _protected_values(text):
    """Provide known credential literals to the local callback's existing redactor."""
    found, in_vars = {}, False
    for line in text.lstrip("\ufeff").splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        header = _GROUP.fullmatch(line)
        if header:
            in_vars = header[2] == "vars"
            continue
        if not any(sensitive_watch_key(key) or key.lower() == "sshpass" for key in re.findall(r"(?:^|\s)([\w.-]+)\s*=", line)):
            continue
        if in_vars or re.match(r"^[\w.-]+\s*=", line):
            fields = [line]
        else:
            try:
                fields = shlex.split(line, comments=True)[1:]
            except ValueError:
                continue
        for field in fields:
            key, assignment, value = field.partition("=")
            key, value = key.strip(), value.strip()
            if assignment and value and (sensitive_watch_key(key) or key.lower() == "sshpass"):
                values = found.setdefault(key, set())
                values.add(value)
                if in_vars:
                    try:
                        unquoted = " ".join(shlex.split(value, comments=True))
                    except ValueError:
                        unquoted = ""
                    if unquoted:
                        values.add(unquoted)
    return {key: sorted(values) for key, values in found.items()}


def inventory_input(project, name, *, protected_inputs=None):
    if name == "":
        return dict(kind="configuration", path="", label="Project configuration")
    if name == "localhost,":
        return dict(kind="inline", path=name, label="Localhost")
    if not isinstance(name, str):
        raise ValueError("Choose an inventory in the current project.")
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in (".yml", ".yaml", ".j2", ".jinja", ".jinja2"):
        text = read_source(project, name)["text"]
        fmt = "YAML" if suffix in (".yml", ".yaml") else "Project source"
    else:
        name = ini_path(name)
        try:
            text = _read(_check_path(project, name))
        except FileNotFoundError:
            raise ValueError(f"Inventory {name} is missing from this project.") from None
        if text.lstrip("\ufeff \r\n\t").startswith("#!"):
            raise ValueError("Choose a static INI inventory file.")
        fmt = "INI"
        if protected_inputs is not None:
            protected_inputs.update(_protected_values(text))
    return dict(kind="file", path=name, label=name, format=fmt, revision=source_revision(text))


def _directory_selection(selection, project_directory):
    return selection and selection["kind"] == "file" and ("," in selection["path"] or "," in str(project_directory))


def _single_file_filter(name):
    exact_name = re.escape(PurePosixPath(name).name).replace(",", r"\x2c")
    return {"ANSIBLE_INVENTORY_IGNORE_REGEX": "^(?!" + exact_name + r"\Z)",
            "ANSIBLE_INVENTORY_IGNORE": ".studio-unused-inventory-extension"}


def inventory_argument(selection, project_directory):
    name = selection["path"]
    if _directory_selection(selection, project_directory):
        base = PurePosixPath(str(project_directory).replace("\\", "/"))
        name = str(base / PurePosixPath(name).parent)
    return "./" + name if name.startswith("-") else name


def lint_inventory(selection, project_directory):
    if selection["kind"] != "file":
        return {"ANSIBLE_INVENTORY": selection["path"]} if selection["path"] else {}
    path = PurePosixPath(project_directory.replace("\\", "/")) / selection["path"]
    if "," not in str(path):
        return {"ANSIBLE_INVENTORY": str(path)}
    # Ansible splits its default inventory setting at commas. Directory parsing
    # supplies the original file path and keeps sibling host_vars/group_vars.
    return {"ANSIBLE_INVENTORY": "${STUDIO_LINT_INVENTORY_DIR}",
            "STUDIO_LINT_INVENTORY_DIR": str(path.parent), **_single_file_filter(selection["path"])}


def inventory_environment(selection, project_directory=""):
    env = dict(_INI_ENV) if selection and selection.get("format") == "INI" else {}
    if _directory_selection(selection, project_directory):
        env.update(_single_file_filter(selection["path"]))
    return env
