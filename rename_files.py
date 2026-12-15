"""Read and update the project sources used by variable rename previews."""
import os
from pathlib import Path
import re
import stat
import tempfile

from documents import _MAX_BYTES, _SAVE_LOCK
from project_data import _DEVICE, _LOCK as _DATA_LOCK, _check_path
from requirements_file import _LOCK as _REQUIREMENTS_LOCK


_EXTENSIONS = {".yml", ".yaml", ".j2", ".jinja", ".jinja2"}
_DEPENDENCIES = {"venv", "node_modules", "__pycache__", "site-packages", "ansible_collections"}
_BAD_PART = re.compile(r'[<>:"\\|?*\x00-\x1f]')
_ENCRYPTED = ("$ANSIBLE_VAULT", "!vault", "-----BEGIN PGP MESSAGE-----", "ENC[AES256_GCM,")


def _root(folder):
    root = Path(folder)
    if root.is_symlink() or getattr(root, "is_junction", lambda: False)() or not root.is_dir():
        raise ValueError("Choose a project directory without symbolic links or junctions.")
    return root.resolve(strict=True)


def _ignored(part):
    return part.startswith(".") or part.lower() in _DEPENDENCIES


def _validate_part(part):
    if (not part or _ignored(part) or _BAD_PART.search(part)
            or part.endswith((" ", ".")) or _DEVICE.match(part)):
        raise ValueError("Unsupported or reserved project path.")
    if "vault" in part.lower():
        raise ValueError("Vault files and directories are excluded.")


def _validate_text(text):
    if not isinstance(text, str) or "\x00" in text:
        raise ValueError("Expected UTF-8 text.")
    if len(text.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("File exceeds 2 MB.")
    if any(marker in text for marker in _ENCRYPTED):
        raise ValueError("Encrypted content is excluded.")


def _read(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise ValueError("Expected a regular file without links.")
    if info.st_size > _MAX_BYTES:
        raise ValueError("File exceeds 2 MB.")
    with path.open("rb") as file:
        raw = file.read(_MAX_BYTES + 1)
    try:
        # Keep any BOM and original line endings for byte-exact conflict checks.
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Invalid UTF-8 text.") from None
    _validate_text(text)
    return text


def project_files(root):
    """Return source text and path-only diagnostics. Never follow linked directories."""
    root = _root(root)
    files, skipped = {}, []
    folders = [root]
    while folders:
        folder = folders.pop()
        try:
            if folder != root:
                _check_path(root, folder.relative_to(root).as_posix())
            children = sorted(folder.iterdir())
        except (OSError, ValueError, RuntimeError):
            skipped.append({"path": folder.relative_to(root).as_posix(), "reason": "Cannot read directory."})
            continue
        for path in children:
            if _ignored(path.name):
                continue
            name = path.relative_to(root).as_posix()
            try:
                info = path.lstat()
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN:
                    continue
                if (stat.S_ISLNK(info.st_mode) or
                        getattr(info, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)):
                    raise ValueError("Symbolic links and junctions are excluded.")
                if stat.S_ISDIR(info.st_mode):
                    _validate_part(path.name)
                    folders.append(path)
                elif path.suffix.lower() in _EXTENSIONS:
                    _validate_part(path.name)
                    files[name] = _read(path)
            except ValueError as exc:
                skipped.append({"path": name, "reason": str(exc)})
            except OSError:
                skipped.append({"path": name, "reason": "Cannot read file."})
    return dict(sorted(files.items())), sorted(skipped, key=lambda row: row["path"])


def _current(root, name, previous):
    path = _check_path(root, name)
    try:
        actual = _read(path)
    except FileNotFoundError:
        actual = None
    if actual != previous:
        raise FileExistsError(f"{name} changed on disk. Preview the rename again.")
    return path


def _write(root, name, previous, text):
    target = _check_path(root, name, create=True)
    stream = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(text.encode("utf-8"))
        _current(root, name, previous)
        if previous is not None:
            temporary.chmod(stat.S_IMODE(target.stat().st_mode))
            os.replace(temporary, target)
        elif os.name == "nt":
            os.rename(temporary, target)  # Windows refuses existing destinations.
        else:
            os.link(temporary, target)  # Create without replacing a concurrent file.
    finally:
        temporary.unlink(missing_ok=True)


def commit_files(root, changes, originals):
    """Preflight every target, replace each file atomically and undo partial writes on failure."""
    root = _root(root)
    if not isinstance(changes, dict) or not isinstance(originals, dict) or changes.keys() - originals.keys():
        raise ValueError("Each change needs its original text or None for a new file.")
    names = set()
    for name, text in changes.items():
        if not isinstance(name, str) or Path(name).suffix.lower() not in _EXTENSIONS:
            raise ValueError("Choose a YAML or Jinja source file.")
        for part in name.split("/"):
            _validate_part(part)
        names.add(name.casefold())
        _validate_text(text)
    if len(names) != len(changes) or any(
        parent.as_posix() in names for name in names for parent in Path(name).parents
    ):
        raise ValueError("Conflicting paths in the rename.")

    # Coordinate with normal playbook, variable, inventory and requirements saves.
    with _SAVE_LOCK, _DATA_LOCK, _REQUIREMENTS_LOCK:
        for name in changes:
            _current(root, name, originals[name])
        written = []
        try:
            for name, text in changes.items():
                if text != originals[name]:
                    _write(root, name, originals[name], text)
                    written.append(name)
        except Exception:
            failed = []
            for name in reversed(written):
                try:
                    if originals[name] is None:
                        _current(root, name, changes[name]).unlink()
                    else:
                        _write(root, name, changes[name], originals[name])
                except (OSError, ValueError, RuntimeError):
                    failed.append(name)
            if failed:
                raise OSError("Could not restore these files. Check " + ", ".join(failed)) from None
            raise
