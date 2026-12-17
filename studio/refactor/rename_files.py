"""Read and update the project sources used by variable rename previews."""
import os
from pathlib import Path
import re
import stat
import tempfile

from studio.paths import CALLBACK_DIR
from studio.project.documents import _MAX_BYTES, _SAVE_LOCK
from studio.project.project_data import _DEVICE, _LOCK as _DATA_LOCK, _check_path
from studio.project.requirements_file import _LOCK as _REQUIREMENTS_LOCK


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


def source_entries(root, *, extensions=_EXTENSIONS):
    """Yield candidate paths and exclusion reasons without loading file contents."""
    root = _root(root)
    folders = [root]
    while folders:
        folder = folders.pop()
        try:
            if folder != root:
                _check_path(root, folder.relative_to(root).as_posix())
            children = sorted(folder.iterdir())
        except (OSError, ValueError, RuntimeError):
            yield folder.relative_to(root).as_posix(), None, "Cannot read directory."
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
                elif path.suffix.lower() in extensions:
                    _validate_part(path.name)
                    yield name, path, ""
            except ValueError as exc:
                yield name, None, str(exc)
            except OSError:
                yield name, None, "Cannot read file."


def project_files(root, *, inventory_paths=None):
    """Return source text and path-only diagnostics. Never follow linked directories."""
    files, skipped = {}, []
    extensions = _EXTENSIONS if inventory_paths is None else _EXTENSIONS | {".ini", ""}
    for name, path, reason in source_entries(root, extensions=extensions):
        if path is not None:
            if inventory_paths is not None and path.suffix.lower() not in _EXTENSIONS:
                from studio.project.ini_source import editable_inventory
                if editable_inventory(Path(root), name):
                    inventory_paths.add(name)
                continue
            try:
                files[name] = _read(path)
                continue
            except ValueError as exc:
                reason = str(exc)
            except OSError:
                reason = "Cannot read file."
        skipped.append({"path": name, "reason": reason})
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


def _write(root, name, previous, text, *, mode=None):
    target = _check_path(root, name, create=True)
    stream = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(text.encode("utf-8"))
        if mode is not None:
            temporary.chmod(mode)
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


def coverage_script():
    return (CALLBACK_DIR / "studio_coverage.py").read_text(encoding="utf-8")


def case_alias(root, old, new):
    """True when the destination is another spelling of this one directory entry."""
    if old == new or old.casefold() != new.casefold() or old.rpartition("/")[0] != new.rpartition("/")[0]:
        return False
    source, destination = _check_path(root, old), _check_path(root, new)
    return (destination.exists() and source.exists() and source.samefile(destination)
            and destination.name not in os.listdir(destination.parent))


def commit_files(root, changes, originals, *, moves=None, ci=False, inventories=False):
    """Preflight every target, replace each file atomically and undo partial writes on failure."""
    root = _root(root)
    if not isinstance(changes, dict) or not isinstance(originals, dict) or changes.keys() - originals.keys():
        raise ValueError("Each change needs its original text or None for a new file.")
    moves = moves or {}
    if (set(moves) & set(changes) or not set(moves.values()) <= changes.keys()
            or len(set(moves.values())) != len(moves) or any(originals.get(n) is None for n in moves)
            or any(originals.get(dest) is not None for dest in moves.values())):
        raise ValueError("A move needs a saved source and a new destination.")
    names = set()
    targets = {**{name: originals[name] for name in moves}, **changes}
    for name, text in targets.items():
        if not isinstance(name, str):
            raise ValueError("Choose a project-relative source path.")
        runner = ci and re.fullmatch(r"tests/studio/[a-z][a-z0-9_-]{0,62}/callback_plugins/studio_coverage\.py", name)
        if runner:
            if text != coverage_script():
                raise ValueError("The case runner must match the bundled coverage script.")
        elif name == "ansible.cfg" and inventories and len(moves) == 1 and originals.get(name) is not None:
            from studio.project.ini_source import inventory_name
            from studio.refactor.inventory_move import config_move
            old, new = next(iter(moves.items()))
            expected, refs, blocked = config_move(originals[name], inventory_name(old), inventory_name(new))
            if blocked or not refs or text != expected:
                raise ValueError("The inventory setting changed. Preview the move again.")
        elif Path(name).suffix.lower() not in _EXTENSIONS:
            if not inventories:
                raise ValueError("Choose a YAML or Jinja source file.")
            from studio.project.ini_source import check_inventory_file, permitted_inventory
            check_inventory_file(root, name)
            permitted_inventory(name, text)
            if originals.get(name) is not None:
                permitted_inventory(name, originals[name])
        ci_file = ci and (name == ".gitlab-ci.yml" or re.fullmatch(r"\.github/workflows/studio-[a-z][a-z0-9_-]{0,62}\.yml", name))
        if not ci_file:
            for part in name.split("/"):
                _validate_part(part)
        names.add(name.casefold())
        _validate_text(text)
    case_pairs = {new: old for old, new in moves.items() if old != new and old.casefold() == new.casefold()
                  and old.rpartition("/")[0] == new.rpartition("/")[0]}
    if len(names) != len(targets) - len(case_pairs) or any(
        parent.as_posix() in names for name in names for parent in Path(name).parents
    ):
        raise ValueError("Conflicting paths in the rename.")

    # Coordinate with normal playbook, variable, inventory and requirements saves.
    with _SAVE_LOCK, _DATA_LOCK, _REQUIREMENTS_LOCK:
        aliases = {new: old for new, old in case_pairs.items() if case_alias(root, old, new)}
        for name in targets:
            _current(root, name, originals[aliases.get(name, name)])
        written, removed, recased = [], [], []
        try:
            for name, text in changes.items():
                current = aliases.get(name, name)
                if text != originals[current]:
                    _write(root, current, originals[current], text)
                    written.append((current, name))
            for old, new in moves.items():
                if new in aliases:
                    source = _current(root, old, changes[new])
                    if not case_alias(root, old, new):
                        raise FileExistsError(f"{new} changed before the case rename.")
                    source.rename(_check_path(root, new))
                    recased.append((old, new))
                    continue
                source = _current(root, old, originals[old])
                mode = stat.S_IMODE(source.stat().st_mode)
                _current(root, new, changes[new]).chmod(mode)
                source.unlink()
                removed.append((old, mode))
        except Exception:
            failed = []
            for old, new in reversed(recased):
                try:
                    if not case_alias(root, new, old):
                        raise FileExistsError(old)
                    _current(root, new, changes[new]).rename(_check_path(root, old))
                except (OSError, ValueError, RuntimeError):
                    failed.append(new)
            for name, mode in reversed(removed):
                try:
                    _write(root, name, None, originals[name])
                    _current(root, name, originals[name]).chmod(mode)
                except (OSError, ValueError, RuntimeError):
                    failed.append(name)
            for name, proposed in reversed(written):
                try:
                    if originals[name] is None:
                        _current(root, name, changes[proposed]).unlink()
                    else:
                        _write(root, name, changes[proposed], originals[name])
                except (OSError, ValueError, RuntimeError):
                    failed.append(name)
            if failed:
                raise OSError("Could not restore these files. Check " + ", ".join(failed)) from None
            raise
