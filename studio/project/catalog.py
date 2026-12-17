"""Index Ansible modules locally. Never import or execute a collection's Python code."""
import ast
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tarfile

import yaml

from studio.paths import ROOT


MODULE = re.compile(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*")
MAX_FILE = 2 * 1024 * 1024
MAX_ARCHIVE = 64 * 1024 * 1024
LIBRARY = "local"
BUILTIN = "ansible.builtin"
MANIFESTS = ("MANIFEST.json", "galaxy.yml", "galaxy.yaml")
SSH = {
    "ansible.builtin." + key for key in (
        "command", "copy", "fetch", "known_hosts", "lineinfile", "ping", "raw", "script",
        "service", "shell", "template", "user", "wait_for", "wait_for_connection",
    )
} | {
    "ansible.posix.authorized_key", "ansible.posix.synchronize",
    "community.crypto.openssh_keypair", "community.crypto.openssh_cert",
}


def _bundles():
    """Schemas are available even if the user's only Ansible installation is in AWX."""
    directory = ROOT / "catalogs"
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(directory.glob("*.json"))]


def _text(value):
    if isinstance(value, list):
        return " ".join(str(item) for item in value)
    return str(value or "")


def _mapping(data):
    try:
        value = yaml.safe_load(data)
    except (yaml.YAMLError, RecursionError) as error:
        raise ValueError("Invalid collection or module YAML.") from error
    return value if isinstance(value, dict) else {}


def _read(source):
    if isinstance(source, bytes):
        return source.decode("utf-8-sig", "replace")
    if source.is_symlink() or not source.is_file() or source.stat().st_size > MAX_FILE:
        raise ValueError(f"Expected a regular module file up to 2 MB: {source.name}")
    return source.read_text(encoding="utf-8-sig", errors="replace")


def _literal(node, names):
    # Local library modules often declare argument_spec using dict() instead of YAML.
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
        return {arg.arg: _literal(arg.value, names) for arg in node.keywords if arg.arg}
    if isinstance(node, ast.Dict):
        return {k.value: _literal(v, names) for k, v in zip(node.keys, node.values)
                if isinstance(k, ast.Constant) and isinstance(k.value, str)}
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_literal(v, names) for v in node.elts]
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, bool, int, float)):
        return node.value
    return None


class _YamlDocumentation(bytes):
    """YAML documentation paired with a PowerShell module in a collection archive."""


def _documentation(source, section="DOCUMENTATION"):
    text = _read(source)
    if isinstance(source, _YamlDocumentation) or not isinstance(source, bytes) and source.suffix in (".yml", ".yaml"):
        return _mapping(text)
    try:
        tree = ast.parse(text)
    except (SyntaxError, RecursionError):
        return {}
    doc, names = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
            if key == section and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                try:
                    doc = _mapping(node.value.value)
                except ValueError:
                    pass  # Some modules have invalid doc YAML but a usable argument_spec.
            elif isinstance(node.value, (ast.Dict, ast.Call, ast.List, ast.Tuple)):
                names[key] = _literal(node.value, names)
        if isinstance(node, ast.keyword) and node.arg == "argument_spec":
            spec = _literal(node.value, names)
            if isinstance(spec, dict):
                names["argument_spec"] = spec
    spec = names.get("argument_spec")
    options = dict(spec) if isinstance(spec, dict) else {}
    if isinstance(doc.get("options"), dict):
        for key, value in doc["options"].items():
            if isinstance(value, dict):
                for alias in value.get("aliases", []) if isinstance(value.get("aliases"), list) else []:
                    if isinstance(alias, str) and alias not in doc["options"]:
                        options.pop(alias, None)
                original = options.get(key)
                options[key] = {**original, **value} if isinstance(original, dict) else value
    doc["options"] = options
    doc.setdefault("short_description", (ast.get_docstring(tree) or "").split("\n")[0])
    return doc


def _options(options, depth=0):
    result = {}
    if depth > 8 or not isinstance(options, dict):
        return result
    for name, value in options.items():
        if not isinstance(name, str) or name.startswith("_") or not isinstance(value, dict):
            continue
        option = {"type": str(value.get("type") or "str"), "required": bool(value.get("required")),
                  "description": _text(value.get("description"))}
        for key in ("default", "choices", "elements", "aliases"):
            if key in value and value[key] is not None and not (key == "default" and value.get("no_log")):
                try:
                    json.dumps(value[key], allow_nan=False)
                except (ValueError, TypeError, RecursionError):
                    continue
                option[key] = value[key]
        nested = value.get("suboptions") or value.get("options")
        if nested:
            option["suboptions"] = _options(nested, depth + 1)
        result[name] = option
    return result


def _archive(path):
    """Index a Galaxy archive in memory. Never unpack files into the project."""
    files = {}
    size = 0
    try:
        with tarfile.open(name=None if hasattr(path, "read") else path,
                          fileobj=path if hasattr(path, "read") else None, mode="r|*") as archive:
            for index, member in enumerate(archive):
                size += member.size
                if size > MAX_ARCHIVE or index > 20000:
                    raise ValueError("Choose an extracted collection directory for large archives.")
                name = PurePosixPath(member.name)
                if not member.isfile() or name.is_absolute() or ".." in name.parts:
                    continue
                if str(name) not in MANIFESTS and not (
                        name.parts[:2] in (("plugins", "modules"), ("plugins", "doc_fragments"))
                        and name.suffix in (".py", ".yml", ".yaml", ".ps1")):
                    continue
                if name.suffix == ".ps1":
                    files[str(name)] = None  # Only the matching YAML documentation is needed.
                elif member.size <= MAX_FILE:
                    files[str(name)] = archive.extractfile(member).read()
    except (tarfile.TarError, EOFError) as error:
        raise ValueError("Expected a Galaxy collection archive.") from error
    return files


def archive_collection(source):
    files = _archive(source)
    manifest = next((files[f] for f in MANIFESTS if f in files), None)
    if not manifest:
        raise ValueError("This archive has no Galaxy collection manifest.")
    metadata = _mapping(_read(manifest))
    modules, fragments = {}, {}
    for name, data in files.items():
        path = PurePosixPath(name)
        if path.parts[:2] not in (("plugins", "modules"), ("plugins", "doc_fragments")):
            continue
        key = ".".join(path.with_suffix("").parts[2:])
        if not MODULE.fullmatch(key) or path.stem.startswith("_"):
            continue
        if path.suffix == ".py":
            (modules if path.parts[1] == "modules" else fragments)[key] = data
        elif path.suffix in (".yaml", ".yml") and path.parts[1] == "modules" and str(path.with_suffix(".ps1")) in files:
            modules[key] = _YamlDocumentation(data)
    return metadata, modules, fragments


def archive_bundle(payload):
    """Build portable editor metadata without loading any plugin as executable code."""
    manifest, modules, fragments = archive_collection(io.BytesIO(payload))
    info = manifest.get("collection_info", manifest)
    if not isinstance(info, dict):
        raise ValueError("Invalid collection manifest.")
    name = f"{info.get('namespace', '')}.{info.get('name', '')}"
    if not _collection_id(name) or not modules:
        raise ValueError("Expected a collection name and modules in the Galaxy archive.")
    shared = {}
    schemas = {}
    for key, source in sorted(modules.items()):
        schemas[key] = module_schema(source, name, {name: fragments}, key.replace("_", " "), shared)
    # These two enumerations are quoted in the module help instead of the argument spec.
    if name == "check_point.mgmt" and "cp_mgmt_https_rule" in schemas:
        options = schemas["cp_mgmt_https_rule"]["options"]
        for field in ("action", "track"):
            option = options.get(field)
            if option and "choices" not in option:
                labels = re.findall(r'"([^"]+)"', option["description"])
                if labels:
                    option["choices"] = list(dict.fromkeys(labels))
    return dict(id=name, version=info.get("version"), repository=info.get("repository") or "",
                license=info.get("license") or [], authors=info.get("authors") or [],
                dependencies=info.get("dependencies") or {},
                attribution="Module documentation, argument specifications and documentation fragments from the Galaxy collection.",
                archive_sha256=hashlib.sha256(payload).hexdigest(), modules=schemas)


def _folder(path, recursive=True):
    """Use directory entry metadata to avoid a remote stat per file over a WSL share."""
    files = {}
    if not path.is_dir() or path.is_symlink():
        return files
    pending = [path]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.name.startswith(("_", ".")) or entry.is_symlink():
                    continue
                p = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    if recursive and not (hasattr(p, "is_junction") and p.is_junction()):
                        pending.append(p)
                    continue
                if "." in p.stem or not entry.is_file(follow_symlinks=False):
                    continue
                if p.suffix != ".py" and not (p.suffix in (".yml", ".yaml") and p.with_suffix(".ps1").is_file()):
                    continue
                key = ".".join(p.relative_to(path).with_suffix("").parts)
                if MODULE.fullmatch(key):
                    files[key] = p
    return files


def _project_modules(project):
    """Offer known parameters from existing tasks when the AWX collection is remote."""
    found = {}

    def visit(value, seen):
        if id(value) in seen:
            return
        seen.add(id(value))
        if isinstance(value, list):
            for item in value:
                visit(item, seen)
        elif isinstance(value, dict):
            for key, args in value.items():
                if key in ("tasks", "handlers", "pre_tasks", "post_tasks", "block", "rescue", "always", "module_defaults"):
                    visit(args, seen)
                elif isinstance(key, str) and key.count(".") >= 2 and MODULE.fullmatch(key):
                    if key == "ansible.builtin.import_playbook":
                        continue
                    options = found.setdefault(key, {})
                    if isinstance(args, dict):
                        for field, sample in args.items():
                            kind = {bool: "bool", list: "list", int: "int", dict: "dict"}.get(type(sample), "str")
                            options.setdefault(field, {"type": kind})
    for folder in (project, project / "tasks"):
        for path in folder.glob("*.y*ml"):
            if path.name in ("vault.yml", "vault.yaml"):
                continue
            try:
                visit(yaml.safe_load(_read(path)), set())
            except (OSError, ValueError, RecursionError, yaml.YAMLError):
                continue
    return found


def _owner(name):
    return ".".join(name.split(".")[:2]) if name.count(".") >= 2 else LIBRARY


def _collection_id(name):
    return isinstance(name, str) and name.count(".") == 1 and MODULE.fullmatch(name)


class Catalog:
    def __init__(self, project, *, bundles=None, imported=()):
        self.project = Path(project)
        self.sources = {}
        self.fragments = {}
        self.libraries = {}
        self.used = _project_modules(self.project)
        for bundle in (_bundles() if bundles is None else bundles):
            name = bundle["id"]
            deps = bundle.get("dependencies", {})
            self._record(name).update(missing=False, bundled=name not in imported, catalog=name in imported, version=bundle["version"],
                                      dependencies=list(deps), dependency_versions=dict(deps))
            self.sources.update({name + "." + key: item for key, item in bundle["modules"].items()})
        for name in self.used:
            self._record(_owner(name))
        for folder in (self.project / "collections", self.project):
            for filename in ("requirements.yml", "requirements.yaml"):
                path = folder / filename
                if path.is_file():
                    try:
                        entries = _mapping(_read(path)).get("collections")
                    except (ValueError, OSError):
                        continue
                    for entry in entries if isinstance(entries, list) else []:
                        item = entry if isinstance(entry, dict) else {"name": entry}
                        name = item.get("name")
                        if _collection_id(name):
                            self._record(name)["required"] = str(item.get("version") or "*")
        self._discover()

    def _record(self, name):
        return self.libraries.setdefault(name, {
            "id": name, "version": "", "required": "", "missing": True, "bundled": False,
            "installed": False, "dependencies": [], "dependency_versions": {}, "count": 0,
        })

    def _discover(self):
        if (self.project / "library").is_dir():
            self._try_add(self.project / "library")
        configured = os.environ.get("ANSIBLE_COLLECTIONS_PATH") or os.environ.get("ANSIBLE_COLLECTIONS_PATHS", "")
        roots = [self.project / "collections"]
        roots.extend(Path(p).expanduser() for p in configured.split(os.pathsep) if p)
        roots.append(Path.home() / ".ansible/collections")
        # System packages fill gaps only. An older global install must not override a
        # bundled schema. Project, environment and explicitly added paths take precedence.
        system = [Path("/usr/share/ansible/collections")] + [Path(p) for p in sys.path if p]
        for root in roots + system:
            base = root if root.name == "ansible_collections" else root / "ansible_collections"
            if not base.is_dir():
                continue
            candidates = base.glob("*/*") if root in roots else [
                base.joinpath(*name.split(".")) for name, lib in self.libraries.items()
                if lib["missing"]]
            for folder in candidates:
                name = folder.parent.name + "." + folder.name
                if (folder / "plugins/modules").is_dir() and not self.libraries.get(name, {}).get("installed"):
                    self._try_add(folder)

    def _try_add(self, folder):
        try:
            self.add(str(folder))
        except (OSError, ValueError):
            pass

    def add(self, path):
        folder = Path(path).expanduser()
        if not str(path).strip() or not (folder.is_dir() or folder.is_file()):
            raise ValueError("Choose an existing collection, Galaxy archive or library directory.")
        modules, fragments = {}, {}
        library, metadata = LIBRARY, None
        if folder.is_dir():
            if folder.name == "modules" and folder.parent.name == "plugins":
                folder = folder.parent.parent
            manifest = next((folder / f for f in MANIFESTS if (folder / f).is_file()), None)
            if manifest or (folder / "plugins/modules").is_dir():
                if manifest:
                    metadata = _mapping(_read(manifest))
                else:
                    metadata = {"namespace": folder.parent.name, "name": folder.name}
                modules = _folder(folder / "plugins/modules")
                fragments = _folder(folder / "plugins/doc_fragments")
            else:
                modules = _folder(folder, recursive=False)
        elif folder.suffix == ".py":
            if folder.is_symlink() or "." in folder.stem or not MODULE.fullmatch(folder.stem):
                raise ValueError("Choose a regular Python module with a valid name.")
            modules[folder.stem] = folder
        else:
            metadata, modules, fragments = archive_collection(folder)
        if not modules:
            raise ValueError("No Ansible modules found. Select a collection root or a library folder.")
        if metadata is not None:
            metadata = metadata.get("collection_info", metadata)
            if isinstance(metadata, dict):
                library = f"{metadata.get('namespace', '')}.{metadata.get('name', '')}"
            if not _collection_id(library):
                raise ValueError("Expected the collection namespace and name in galaxy.yml or MANIFEST.json.")
        else:
            metadata = {}
        deps = metadata.get("dependencies", {})
        if not isinstance(deps, dict) or not all(_collection_id(k) for k in deps):
            raise ValueError("Expected collection dependencies keyed by namespace.collection.")
        prefix = "" if library == LIBRARY else library + "."
        if prefix:
            for old in [name for name in self.sources if name.startswith(prefix)]:
                del self.sources[old]
        self._record(library).update(version=str(metadata.get("version") or ""), installed=True,
                                     bundled=False, catalog=False, missing=False, dependencies=list(deps),
                                     dependency_versions={k: str(v) for k, v in deps.items()})
        self.fragments[library] = fragments
        self.sources.update({prefix + key: source for key, source in modules.items()})
        return library

    def _summary(self, name):
        source = self.sources.get(name)
        if isinstance(source, dict):
            origin = "catalog" if self.libraries[_owner(name)].get("catalog") else "bundled"
            desc = source["description"]
        elif source is not None:
            origin = "installed"
            desc = name.split(".")[-1].replace("_", " ").capitalize()
        elif name in self.used:
            origin, desc = "project", "Parameters inferred from existing project tasks"
        else:
            raise ValueError("Unknown module. Add its library first.")
        return {"name": name, "description": desc, "library": _owner(name),
                "source": origin, "groups": ["SSH"] if name in SSH else []}

    def list(self):
        libraries = {name: dict(lib, count=0) for name, lib in self.libraries.items()}
        modules = []
        for name in sorted(self.sources.keys() | self.used.keys(), key=lambda key: (key not in self.used, key)):
            item = self._summary(name)
            libraries[item["library"]]["count"] += 1
            modules.append(item)
        return {"libraries": list(libraries.values()), "modules": modules}

    def detail(self, name):
        if "." not in name and name not in self.sources and BUILTIN + "." + name in self.sources:
            name = BUILTIN + "." + name
        item = self._summary(name)
        if item["source"] in ("bundled", "catalog"):
            return dict(item, options=self.sources[name]["options"])
        if item["source"] == "project":
            return dict(item, options=_options(self.used[name]))
        return dict(item, **module_schema(self.sources[name], item["library"], self.fragments, item["description"]))


def module_schema(source, owner, fragments, fallback, cache=None):
    doc = _documentation(source)
    options = {}
    parts = doc.get("extends_documentation_fragment") or []
    for part in (parts if isinstance(parts, list) else [parts]):
        if not isinstance(part, str):
            continue
        collection = owner
        if part.count(".") >= 2:
            collection, part = ".".join(part.split(".")[:2]), ".".join(part.split(".")[2:])
        fragment, _, section = part.partition(".")
        src = fragments.get(collection, {}).get(fragment)
        if src:
            key = (collection, fragment, section)
            if cache is not None and key in cache:
                shared = cache[key]
            else:
                shared = _documentation(src, section.upper() or "DOCUMENTATION").get("options")
                if cache is not None:
                    cache[key] = shared
            if isinstance(shared, dict):
                options.update(shared)
    if isinstance(doc.get("options"), dict):
        options.update(doc["options"])
    desc = _text(doc.get("short_description") or doc.get("description"))
    schema = dict(description=desc or fallback, options=_options(options))
    if doc.get("author"):
        schema["authors"] = _text(doc["author"])
    return schema
