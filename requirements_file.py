"""Add Galaxy collections to a project's requirements without installing anything."""

import io
import os
import re
import stat
import tempfile
import threading
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import YAMLError
from ruamel.yaml.scalarstring import DoubleQuotedScalarString


_LOCK = threading.Lock()
_NAME = re.compile(r"[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*")
_NUMBER = r"(?:0|[1-9][0-9]*)"
_PRE = rf"(?:{_NUMBER}|[0-9a-zA-Z-]*[a-zA-Z-][0-9a-zA-Z-]*)"
_CONSTRAINT = re.compile(
    rf"(?:[=!<>]=|[<>])?{_NUMBER}\.{_NUMBER}\.{_NUMBER}"
    rf"(?:-{_PRE}(?:\.{_PRE})*)?(?:\+[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*)?"
)


def _entry(item):
    if not isinstance(item, dict):
        raise ValueError("Expected collection names and versions.")
    name, version = item.get("name"), item.get("version", "")
    if (not isinstance(name, str) or not _NAME.fullmatch(name)
            or name in ("ansible.builtin", "ansible.legacy")):
        raise ValueError("Use a Galaxy collection name such as community.general.")
    if not isinstance(version, str) or len(version) > 256:
        raise ValueError("Invalid collection version.")
    parts = [part.strip() for part in version.split(",")]
    if version not in ("", "*") and not all(_CONSTRAINT.fullmatch(part) for part in parts):
        raise ValueError("Use a version like 2.0.0, >=2.0.0,<3.0.0 or leave it blank.")
    result = CommentedMap(name=name)
    if version:
        result["version"] = DoubleQuotedScalarString(",".join(parts))
    return result


def _entries(document):
    entries = []
    items = document.get("collections")
    if items is not None and not isinstance(items, list):
        raise ValueError("Expected collections to be a YAML list.")
    for item in items or []:
        if isinstance(item, str):
            name, _, version = item.partition(":")
        elif isinstance(item, dict):
            name, version = item.get("name"), item.get("version")
        else:
            raise ValueError("Expected each collection to be a name or mapping.")
        if isinstance(name, str) and _NAME.fullmatch(name):
            entries.append({"name": name, "version": str(version or "")})
    return entries


def _yaml():
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 4096
    return yaml


def _parse(text):
    if ("$ANSIBLE_VAULT" in text or "!vault" in text or
            re.search(r"://[^\s/]+@|(?im:^\s*(?:password|token|api_key)\s*:)", text)):
        raise ValueError("Move inline credentials out of the requirements file before editing.")
    try:
        return _yaml().load(text.replace("\r\n", "\n"))
    except (YAMLError, ValueError, RecursionError):
        raise ValueError("Check YAML syntax and duplicate keys in the requirements file.") from None


def _render(original, document):
    yaml = _yaml()
    normalized = original.replace("\r\n", "\n").removeprefix("\ufeff")
    # ruamel drops the comments that precede an explicit document marker.
    header = re.match(r"(?:[ \t]*(?:#[^\n]*)?\n)*---[ \t]*(?:#[^\n]*)?\n", normalized)
    yaml.explicit_start = not header and normalized.startswith("---")
    output = io.StringIO()
    yaml.dump(document, output)
    text = output.getvalue()
    if normalized and _parse(original) is None:
        text = normalized.rstrip("\n") + "\n" + text
    elif header:
        text = header.group() + text
    if original.startswith("\ufeff"):
        text = "\ufeff" + text
    return text.replace("\n", "\r\n") if "\r\n" in original else text


class Requirements:
    def __init__(self, project):
        self.project = Path(project).resolve(strict=True)

    def _snapshot(self):
        default = self.project / "collections" / "requirements.yml"
        for path in (default, self.project / "requirements.yml"):
            if path.resolve() != path or path.is_symlink() or path.parent.is_symlink():
                raise ValueError("Requirements paths cannot contain symbolic links.")
            if not path.exists():
                continue
            if not path.is_file() or path.stat().st_size > 1024 * 1024:
                raise ValueError("Choose a requirements file up to 1 MB.")
            text = path.read_bytes().decode("utf-8")
            document = _parse(text)
            if path != default and (not isinstance(document, dict) or
                                    not {"roles", "collections"}.intersection(document)):
                continue  # Do not edit an unrelated root file or a legacy roles list.
            if document is None:
                document = CommentedMap()
            if not isinstance(document, dict):
                raise ValueError("Expected a mapping in collections/requirements.yml.")
            return path, text, document
        return default, None, CommentedMap()

    def read(self):
        path, text, document = self._snapshot()
        return {"path": path.relative_to(self.project).as_posix(), "original": text,
                "entries": _entries(document)}

    def add(self, original, entries):
        if not isinstance(entries, list):
            raise ValueError("Expected a list of collection requirements.")
        with _LOCK:
            path, text, document = self._snapshot()
            if original != text:
                raise FileExistsError("Requirements changed on disk. Reload the project.")
            known = {item["name"] for item in _entries(document)}
            additions = []
            for item in entries:
                entry = _entry(item)
                if entry["name"] not in known:
                    additions.append(entry)
                    known.add(entry["name"])
            if not additions:
                return self.read()
            if document.get("collections") is None:
                document["collections"] = CommentedSeq()
            if document["collections"] is document.get("roles"):
                raise ValueError("Give roles and collections separate YAML lists before editing.")
            document["collections"].extend(additions)
            content = _render(text or "", document)
            if len(content.encode()) > 1024 * 1024 or _parse(content) != document:
                raise ValueError("Could not preserve the requirements file safely.")
            path.parent.mkdir(exist_ok=True)
            if path.resolve() != path:
                raise ValueError("The requirements path changed. Reload the project.")
            output = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
            temporary = Path(output.name)
            try:
                with output:
                    output.write(content.encode())
                if self._snapshot()[:2] != (path, text):
                    raise FileExistsError("Requirements changed on disk. Reload the project.")
                if text is not None:
                    temporary.chmod(stat.S_IMODE(path.stat().st_mode))
                    os.replace(temporary, path)
                elif os.name == "nt":
                    os.rename(temporary, path)
                else:
                    os.link(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
            return self.read()
