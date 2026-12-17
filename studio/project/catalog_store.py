"""User-wide offline catalog overrides, with the shipped catalogs as defaults."""
from collections import OrderedDict
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
from threading import Lock
from time import monotonic

from studio.paths import ROOT
from studio.project.catalog import MAX_ARCHIVE, MODULE, _bundles, _collection_id, _options, archive_bundle

MAX_CATALOG = 8 * 1024 * 1024


def _check_options(options, depth=0):
    if not isinstance(options, dict) or depth > 8:
        raise ValueError("Catalog options must be mappings with at most eight nested levels.")
    for key, option in options.items():
        if not isinstance(key, str) or not key or not isinstance(option, dict):
            raise ValueError("Each option needs a name and a parameter schema.")
        if "required" in option and type(option["required"]) is not bool:
            raise ValueError(f"The required flag for {key} must be true or false.")
        if "choices" in option and not isinstance(option["choices"], list):
            raise ValueError(f"The choices for {key} must be a list.")
        for field in ("suboptions", "options"):
            if field in option:
                _check_options(option[field], depth + 1)


def validated_bundle(data):
    if not isinstance(data, dict) or not _collection_id(data.get("id")):
        raise ValueError("The catalog JSON needs an id such as check_point.mgmt.")
    version, modules = data.get("version"), data.get("modules")
    if not isinstance(version, str) or not version.strip() or len(version) > 100:
        raise ValueError("The catalog needs a version string.")
    if not isinstance(modules, dict) or not 1 <= len(modules) <= 20000:
        raise ValueError("The catalog needs a modules mapping containing 1 to 20,000 modules.")
    deps = data.get("dependencies", {})
    if not isinstance(deps, dict) or any(not _collection_id(k) or not isinstance(v, str) for k,v in deps.items()):
        raise ValueError("Catalog dependencies must map collection names to version constraints.")
    result = {k: data[k] for k in ("repository", "license", "authors", "attribution", "copyright_notices",
                                     "documentation", "archive_sha256") if k in data}
    result.update(id=data["id"], version=version.strip(), dependencies=deps, modules={})
    for name, item in modules.items():
        if (not isinstance(name, str) or not MODULE.fullmatch(name) or name.startswith(data["id"] + ".")
                or not isinstance(item, dict)):
            raise ValueError("Use module names relative to the collection in the modules mapping.")
        options = item.get("options", {})
        _check_options(options)
        description = item.get("description", "")
        if not isinstance(description, str):
            raise ValueError(f"The description for {name} must be text.")
        module = dict(description=description or name.replace("_", " "), options=_options(options))
        if "authors" in item:
            module["authors"] = item["authors"]
        result["modules"][name] = module
    try:
        body = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        size = len(body.encode("utf-8"))
    except (ValueError, TypeError, RecursionError):
        raise ValueError("The catalog must contain finite, JSON-compatible values.") from None
    if size > MAX_CATALOG:
        raise ValueError("The catalog exceeds 8 MB.")
    return result, body


class CatalogStore:
    def __init__(self, directory):
        self.path = Path(directory) / "module-catalogs.sqlite3"
        self.previews = OrderedDict()
        self.lock = Lock()

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        db = sqlite3.connect(self.path, timeout=8)
        if db.execute("PRAGMA user_version").fetchone()[0] == 1:
            return db
        db.execute("CREATE TABLE IF NOT EXISTS catalog_state (key INTEGER PRIMARY KEY, revision INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS catalogs (id TEXT PRIMARY KEY, document TEXT)")
        db.execute("INSERT OR IGNORE INTO catalog_state VALUES(1,0)")
        db.execute("PRAGMA user_version = 1")
        db.commit()
        return db

    @staticmethod
    def _revision(db):
        return db.execute("SELECT revision FROM catalog_state WHERE key=1").fetchone()[0]

    def revision(self):
        if not self.path.is_file():
            return 0
        with closing(self._connect()) as db:
            return self._revision(db)

    def snapshot(self):
        shipped = {item["id"]:item for item in _bundles()}
        active, imported = dict(shipped), set()
        revision, overrides = 0, []
        if self.path.is_file():
            with closing(self._connect()) as db:
                db.execute("BEGIN")
                revision = self._revision(db)
                overrides = db.execute("SELECT id, document FROM catalogs").fetchall()
        for name, document in overrides:
            if document is None:
                active.pop(name, None)
            else:
                active[name] = json.loads(document)
                imported.add(name)
        rows = []
        for name in sorted(shipped.keys() | active.keys()):
            bundle = active[name] if name in active else shipped[name]
            rows.append(dict(id=name, version=bundle["version"], count=len(bundle["modules"]), active=name in active,
                             archiveInstalled=bool(shipped.get(name, {}).get("archive_sha256")),
                             origin="Imported" if name in imported else "Bundled",
                             bundledVersion=shipped[name]["version"] if name in shipped else None))
        return revision, list(active.values()), imported, rows

    def install_archive(self, path):
        """Replace the shared JSON only after the whole collection passes validation."""
        with Path(path).open("rb") as stream:
            payload = stream.read(MAX_ARCHIVE + 1)
        if len(payload) > MAX_ARCHIVE:
            raise ValueError("The collection archive exceeds 64 MB.")
        bundle, _ = validated_bundle(archive_bundle(payload))
        name = bundle["id"]
        directory = ROOT / "catalogs"
        directory.mkdir(exist_ok=True)
        target = directory / (name + ".json")
        if target.is_symlink():
            raise ValueError("Choose a regular catalog destination.")
        # Keep the existing catalog format, one module per line for readable updates.
        modules = bundle.pop("modules")
        header = {"id": name, "version": bundle["version"], **bundle}
        handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                             dir=directory, suffix=".tmp", delete=False)
        staged = Path(handle.name)
        try:
            with handle:
                handle.write(json.dumps(header, indent=2, ensure_ascii=False)[:-2])
                handle.write(',\n  "modules": {\n')
                for i, (key, schema) in enumerate(modules.items()):
                    if i:
                        handle.write(",\n")
                    handle.write("    " + json.dumps(key) + ": " + json.dumps(schema, ensure_ascii=False))
                handle.write("\n  }\n}\n")
                handle.flush()
                os.fsync(handle.fileno())
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM catalogs WHERE id=?", (name,))
                db.execute("UPDATE catalog_state SET revision=revision+1 WHERE key=1")
                staged.replace(target)
        finally:
            staged.unlink(missing_ok=True)
        return name

    def preview(self, data):
        revision = self.revision()
        if ("url" in data) == ("document" in data):
            raise ValueError("Select one catalog JSON file or enter an Ansible collection documentation URL.")
        if "url" in data:
            from studio.project.online_catalog import from_documentation
            document = from_documentation(data["url"])
        else:
            document = data["document"]
        catalog, body = validated_bundle(document)
        token = secrets.token_urlsafe(24)
        with self.lock:
            while self.previews and (len(self.previews) >= 4 or next(iter(self.previews.values()))[0] < monotonic()-900):
                self.previews.popitem(last=False)
            self.previews[token] = (monotonic(), revision, catalog["id"], body)
        return dict(token=token, revision=revision, id=catalog["id"], version=catalog["version"],
                    count=len(catalog["modules"]), examples=sorted(catalog["modules"])[:4],
                    documentation=document.get("documentation") if "url" in data else None)

    def change(self, operation, data):
        if operation == "import":
            with self.lock:
                preview = self.previews.get(data.get("token"))
            if not preview or preview[0] < monotonic()-900:
                raise ValueError("This catalog preview expired. Preview the source again.")
            _, expected, name, document = preview
        else:
            expected, name = data.get("revision"), data.get("id")
            if not _collection_id(name) or operation not in {"remove","restore"}:
                raise ValueError("Choose a catalog to remove or restore.")
        builtin = any(b["id"] == name for b in _bundles())
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if type(expected) is not int or expected != self._revision(db):
                raise FileExistsError("The catalog list changed. Refresh the dialog and review your change again.")
            existing = db.execute("SELECT document IS NOT NULL FROM catalogs WHERE id=?", (name,)).fetchone()
            if operation == "import":
                db.execute("INSERT OR REPLACE INTO catalogs VALUES(?,?)", (name, document))
            elif operation == "restore":
                if not builtin or existing is None:
                    raise ValueError("There is no bundled catalog to restore for this collection.")
                db.execute("DELETE FROM catalogs WHERE id=?", (name,))
            elif existing == (0,) or not builtin and existing is None:
                raise ValueError("This catalog has already been removed.")
            elif builtin:
                db.execute("INSERT OR REPLACE INTO catalogs VALUES(?,NULL)", (name,))
            else:
                db.execute("DELETE FROM catalogs WHERE id=?", (name,))
            db.execute("UPDATE catalog_state SET revision=revision+1 WHERE key=1")
        if operation == "import":
            with self.lock:
                self.previews.pop(data["token"], None)
        return name
