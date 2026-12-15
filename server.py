"""Local-only Ansible playbook editor. No playbooks or collection code are executed."""
import argparse
import hashlib
from functools import lru_cache
import json
import mimetypes
import os
from pathlib import Path
import secrets
import threading
import subprocess
import sys
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
import webbrowser

from catalog import Catalog
from documents import Documents
from project_data import ProjectData
from variable_sources import VariableSources
from requirements_file import Requirements

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT / "workspace"


class Studio:
    def __init__(self, project):
        self.project = project.resolve(strict=True)
        self.docs = Documents(self.project)
        self.project_data = ProjectData(self.project)
        self.catalog = Catalog(self.project)
        self.token = secrets.token_hex(32)
        self.lock = threading.Lock()
        key = hashlib.sha256(os.fsencode(self.project)).hexdigest()[:20]
        self.config = Path(os.environ.get("ANSIBLE_EDITOR_CONFIG_DIR", Path.home() / ".ansible-editor")) / (key + ".json")
        self.paths = {}
        self.warnings = []
        if self.config.is_file():
            try:
                self.paths = json.loads(self.config.read_text(encoding="utf-8"))
                if not isinstance(self.paths, dict) or not all(isinstance(v, str) for v in self.paths.values()):
                    raise ValueError("Invalid local library list.")
            except (ValueError, OSError):
                self.paths = {}
                self.warnings.append("Could not read the local library list.")
        self.load_paths()

    def load_paths(self):
        for library, path in self.paths.items():
            try:
                self.catalog.add(path)
            except (ValueError, OSError) as exc:
                self.warnings.append(f"{library}: {exc}")

    def remember(self):
        self.config.parent.mkdir(exist_ok=True, mode=0o700)
        tmp = self.config.with_suffix("." + self.token[:10] + ".tmp")
        tmp.write_text(json.dumps(self.paths, indent=2), encoding="utf-8")
        tmp.replace(self.config)

    def handle(self, route, data):
        if route in ("rename-preview", "rename-apply"):
            from rename_project import review
            return review(self, data, save=route == "rename-apply")
        if route == "variable-sources":
            return VariableSources(self.project).collect(data["path"], data["play"], data.get("drafts"))
        if route == "project-index":
            return self.project_data.list(include_names=True)
        if route == "project-open":
            return self.project_data.open(data["path"])
        if route in ("project-preview", "project-save"):
            write = self.project_data.save if route == "project-save" else self.project_data.render
            return write(data["path"], data["data"], data["revision"])
        if route == "start":
            return dict(project=self.project.name, files=self.docs.list(),
                        warnings=self.warnings, can_pick=os.name == "nt", **self.catalog.list())
        if route == "browse":
            kind = data.get("kind")
            if kind not in ("directory", "archive", "project") or os.name != "nt":
                raise ValueError("Paste the path to a local collection or Galaxy archive.")
            # Tk needs its own GUI thread. The dialog process returns only the chosen local path.
            picked = subprocess.run([sys.executable, "-B", str(ROOT / "chooser.py"), kind],
                                    capture_output=True, timeout=300, cwd=ROOT, check=False)
            if picked.returncode:
                raise ValueError("Folder picker unavailable. Paste a library path instead.")
            return {"path": json.loads(picked.stdout)}
        if route == "detail":
            return self.catalog.detail(data["name"])
        if route == "add":
            path = data["path"].strip().strip('"')
            if not path:
                raise ValueError("Enter a collection folder or archive path.")
            path = str(Path(path).expanduser().resolve(strict=True))
            library = self.catalog.add(path)
            self.paths[path if library == "local" else library] = path
            self.remember()
            return dict(id=library, **self.catalog.list())
        if route == "refresh":
            # Forgetting a path affects only Studio's project preferences.
            if "forget" in data:
                if data["forget"] not in self.paths:
                    raise ValueError("Library path is no longer registered.")
                del self.paths[data["forget"]]
                self.remember()
            self.warnings = []
            self.catalog = Catalog(self.project)
            self.load_paths()
            return dict(warnings=self.warnings, **self.catalog.list())
        if route in ("requirements", "declare"):
            requirements = Requirements(self.project)
            current = requirements.read()
            original = current.pop("original")
            revision = hashlib.sha256(json.dumps([current["path"], original]).encode()).hexdigest()
            if route == "requirements":
                return dict(revision=revision, imports=self.paths, **current)
            if revision != data["revision"]:
                raise FileExistsError("Requirements changed. Reopen Dependencies before adding collections.")
            return {"path": requirements.add(original, data["entries"])["path"]}
        if route == "open":
            return self.docs.open(data["path"])
        if route in ("render", "save"):
            originals = data.get("originalCompanions")
            doc = self.docs.render(data["text"], data["plays"], data.get("path"), originals)
            if route == "render":
                return doc
            saved = self.docs.save(data["path"], doc["text"], data["original"],
                                   companions=doc["companions"], original_companions=originals,
                                   edits=data["plays"])
            return dict(files=self.docs.list(), **saved)
        raise ValueError("Unknown request")


class ProjectSessions:
    """Keep the editor in each tab bound to the project it opened."""

    def __init__(self, project):
        self.lock = threading.Lock()
        self.token = secrets.token_hex(32)
        self.paths = {"": Path(project).resolve(strict=True)}
        self.load = lru_cache(maxsize=3)(Studio)

    @staticmethod
    def _folder(text, base):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Choose a folder or enter a path.")
        name = text.strip().strip('"')
        if not name or "\x00" in name:
            raise ValueError("Enter a valid folder path.")
        try:
            path = (base / Path(name).expanduser()).resolve(strict=True)
            if not path.is_dir():
                raise ValueError("Choose a folder instead of an individual file.")
            with os.scandir(path):
                pass
            return path
        except (OSError, RuntimeError) as exc:
            raise ValueError("Cannot open that folder. Check the path and read permissions.") from exc

    def _listing(self, folder, project):
        names = []
        yaml_files = 0
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.startswith((".", "$")):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        names.append(entry.name)
                    elif entry.name.lower().endswith((".yaml", ".yml")):
                        yaml_files += 1
                except OSError:
                    continue
        return dict(path=str(folder), parent=str(folder.parent) if folder.parent != folder else None,
                    folders=sorted(names, key=str.casefold), yaml_files=yaml_files,
                    current=folder == project)

    def handle(self, key, route, data):
        if key not in self.paths:
            raise ValueError("Unknown project. Open the current Studio session URL.")
        project = self.paths[key]
        if route in ("folders", "open-folder"):
            base = self._folder(data["base"], project) if data.get("base") else project
            folder = self._folder(data.get("path", str(project)), base)
            if route == "folders":
                return self._listing(folder, project)
            if folder == project:
                return {"id": key}
            # Construct the new project first. A failed selection leaves all other tabs untouched.
            self.load(folder)
            match = next((name for name, value in self.paths.items() if value == folder), None)
            if match is None:
                match = secrets.token_hex(16)
                self.paths[match] = folder
            return {"id": match}
        result = self.load(project).handle(route, data)
        if route == "start":
            result.update(project=project.name or str(project), project_path=str(project),
                          home=str(Path.home()), sample=str(PROJECT),
                          drives=os.listdrives() if hasattr(os, "listdrives") else [],
                          recent=[str(p) for p in reversed(self.paths.values())
                                  if p != project and p != PROJECT][:5])
        return result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # The initial request contains a session token.

    def send(self, code, body, mime="application/json", headers=None):
        if mime == "application/json":
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        cookies = SimpleCookie(self.headers.get("Cookie", ""))
        session = cookies.get(f"studio_{self.server.server_port}")
        return session and secrets.compare_digest(session.value, self.server.app.token)

    def do_GET(self):
        if self.headers.get("Host") != self.server.address:
            return self.send(403, {"error": "Invalid host"})
        url = urlsplit(self.path)
        token = self.server.app.token
        if url.path == "/" and parse_qs(url.query).get("token") == [token]:
            start_page = "/?choose=1" if self.server.choose else "/"
            return self.send(303, {}, headers={"Location": start_page, "Set-Cookie":
                             f"studio_{self.server.server_port}={token}; HttpOnly; SameSite=Strict; Path=/"})
        if not self.authorized():
            return self.send(401, "Open the session URL printed by server.py.", "text/plain")
        filename = {
            "/": "index.html", "/app.js": "app.js", "/editor.js": "editor.js",
            "/style.css": "style.css", "/inventory-model.js": "inventory-model.js",
            "/project.js": "project.js", "/project.css": "project.css",
            "/folders.js": "folders.js", "/folders.css": "folders.css",
            "/variables.js": "variables.js", "/variables.css": "variables.css",
            "/variable-index.js": "variable-index.js",
            "/reference-view.js": "reference-view.js", "/scripts.js": "scripts.js",
            "/rest.js": "rest.js", "/rest.css": "rest.css",
            "/loops.js": "loops.js", "/loops.css": "loops.css",
            "/rename.js": "rename.js", "/rename.css": "rename.css",
        }.get(url.path)
        if not filename:
            return self.send(404, {})
        page = (ROOT / "static" / filename).read_text(encoding="utf-8")
        if filename == "index.html":
            page = page.replace("SESSION_TOKEN", token)
        self.send(200, page, "text/javascript" if filename.endswith(".js") else mimetypes.guess_type(filename)[0])

    def do_POST(self):
        app = self.server.app
        if (self.headers.get("Host") != self.server.address or
                self.headers.get("Origin") != "http://" + self.server.address or
                not self.authorized() or self.headers.get("X-Studio-Token") != app.token):
            return self.send(403, {"error": "Open the current editor URL printed by server.py."})
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 12 * 1024 * 1024:
                raise ValueError("Expected a request of up to 12 MB.")
            data = json.loads(self.rfile.read(size))
            with app.lock:
                result = app.handle(self.headers.get("X-Studio-Project", ""),
                                    urlsplit(self.path).path.removeprefix("/api/"), data)
            self.send(200, result)
        except FileExistsError as exc:
            self.send(409, {"error": str(exc)})
        except (KeyError, ValueError, OSError, TypeError, AttributeError) as exc:
            self.send(400, {"error": str(exc)})
        except Exception as exc:
            self.send(500, {"error": f"Unable to process request ({type(exc).__name__})."})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, help="Open this folder directly")
    parser.add_argument("--choose", action="store_true", help="Show the folder selector in the browser at startup")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    show_picker = args.choose or args.project is None
    if args.project is None:
        args.project = PROJECT
    if not args.project.is_dir():
        parser.error("Choose an existing playbook directory.")
    print("Project", args.project.resolve(), flush=True)
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as http:
        http.app = ProjectSessions(args.project)
        http.choose = show_picker
        http.address = f"127.0.0.1:{http.server_port}"
        url = f"http://{http.address}/?token={http.app.token}"
        print(url, flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
