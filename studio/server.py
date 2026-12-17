"""Loopback Ansible project editor with opt-in local execution and remote service connections."""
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

from studio.paths import ROOT
from studio.project.catalog import Catalog
from studio.project.catalog_store import CatalogStore
from studio.project.documents import Documents
from studio.project.project_data import ProjectData
from studio.variables.variable_sources import VariableSources
from studio.project.requirements_file import Requirements

PROJECT = ROOT / "workspace"


class Studio:
    def __init__(self, project):
        self.project = project.resolve(strict=True)
        self.docs = Documents(self.project)
        self.project_data = ProjectData(self.project)
        self.token = secrets.token_hex(32)
        self.lock = threading.Lock()
        self.file_lock = threading.RLock()
        key = hashlib.sha256(os.fsencode(self.project)).hexdigest()[:20]
        self.config = Path(os.environ.get("ANSIBLE_EDITOR_CONFIG_DIR", Path.home() / ".ansible-editor")) / (key + ".json")
        self.catalog_store = CatalogStore(self.config.parent)
        self.catalog_revision = None
        self.paths = {}
        self.config_warnings = []
        from studio.project.source_search import SourceSearch
        self.source_search = SourceSearch()
        from studio.project.draft_recovery import DraftRecovery
        self.recovery = DraftRecovery(self.project, self.config.with_suffix(".drafts.sqlite3"))
        from studio.project.explorer import ProjectExplorer
        self.explorer = ProjectExplorer(self.project)
        from studio.integrations.review_workspace import ReviewWorkspaces
        self.review_workspaces = ReviewWorkspaces()
        from studio.integrations.awx_revisions import AWXRunRecords
        self.awx_runs = AWXRunRecords(self.config.with_suffix(".awx-runs.sqlite3"))
        from studio.integrations.incoming_git import IncomingGit
        self.incoming_git = IncomingGit(self.project)
        if self.config.is_file():
            try:
                self.paths = json.loads(self.config.read_text(encoding="utf-8"))
                if not isinstance(self.paths, dict) or not all(isinstance(v, str) for v in self.paths.values()):
                    raise ValueError("Invalid local library list.")
            except (ValueError, OSError):
                self.paths = {}
                self.config_warnings.append("Could not read the local library list.")
        self.sync_catalog()

    def sync_catalog(self, *, force=False):
        if not force and self.catalog_revision == self.catalog_store.revision():
            return
        revision, bundles, imported, rows = self.catalog_store.snapshot()
        catalog = Catalog(self.project, bundles=bundles, imported=imported)
        warnings = list(self.config_warnings)
        # Old versions remembered archive paths. A persisted archive supersedes those links.
        persisted = {row["id"] for row in rows if row["archiveInstalled"]}
        for library, path in list(self.paths.items()):
            if library in persisted and path.lower().endswith((".tar.gz", ".tgz")):
                del self.paths[library]
                continue
            try:
                catalog.add(path)
            except (ValueError, OSError) as exc:
                warnings.append(f"{library}: {exc}")
        self.catalog, self.catalog_revision, self.catalog_rows, self.warnings = catalog, revision, rows, warnings

    def catalog_data(self):
        return dict(catalogRevision=self.catalog_revision, **self.catalog.list())

    def remember(self):
        self.config.parent.mkdir(exist_ok=True, mode=0o700)
        tmp = self.config.with_suffix("." + self.token[:10] + ".tmp")
        tmp.write_text(json.dumps(self.paths, indent=2), encoding="utf-8")
        tmp.replace(self.config)

    def handle(self, route, data):
        if route == "catalog-preview":
            return self.catalog_store.preview(data)
        if route in ("catalog-import", "catalog-remove", "catalog-restore"):
            name = self.catalog_store.change(route.removeprefix("catalog-"), data)
            self.sync_catalog(force=True)
            return dict(id=name, catalogs=self.catalog_rows, **self.catalog_data())
        if route in ("start", "add", "detail", "source-parameters", "catalog-list", "catalog-sync"):
            self.sync_catalog()
        if route == "catalog-list":
            return dict(catalogRevision=self.catalog_revision, catalogs=self.catalog_rows)
        if route == "catalog-sync":
            if data.get("revision") == self.catalog_revision:
                return dict(catalogRevision=self.catalog_revision)
            return self.catalog_data()
        if route == "recovery-list":
            return self.recovery.list()
        if route == "recovery-piece":
            return self.recovery.piece(data)
        if route == "recovery-store":
            return self.recovery.capture(data) if "models" in data else self.recovery.store(data)
        if route == "recovery-inspect":
            return self.recovery.inspect(data)
        if route == "recovery-forget":
            return self.recovery.forget(data)
        if route == "explorer-list":
            return self.explorer.children(data.get("path", ""))
        if route == "explorer-create":
            return self.explorer.create(data["path"], data["kind"])
        if route in ("explorer-move-preview", "explorer-move"):
            from studio.refactor.file_move import move_file
            return move_file(self.project, data, apply=route == "explorer-move")
        if route == "explorer-removal":
            return self.explorer.preview(data["path"])
        if route == "explorer-remove":
            return self.explorer.remove(data["path"], data["revision"])
        if route == "explorer-restore":
            return self.explorer.restore(data["undo"])
        if route == "remote-review":
            return self.review_workspaces.handle(data)
        if route == "remote-github":
            from studio.integrations.github_review import github_request
            return github_request(data)
        if route == "remote-gitlab":
            from studio.integrations.gitlab_review import gitlab_request
            return gitlab_request(data)
        if route == "remote-awx":
            if data.get("operation") == "compare-local":
                from studio.integrations.run_comparison import compare_job
                return compare_job(self.project, data, self.awx_runs)
            from studio.integrations.awx_tools import awx_request
            return awx_request(data, self.awx_runs)
        if route == "git-incoming":
            if data.get("operation") == "apply":
                with self.file_lock:
                    return self.incoming_git.handle(data)
            return self.incoming_git.handle(data)
        if route.startswith("git-"):
            from studio.integrations.git_project import GitProject
            git = GitProject(self.project)
            if route == "git-identity":
                return git.identity()
            if route == "git-state":
                return git.state()
            if route == "git-diff":
                return git.changes(data)
            if route == "git-staged":
                return git.staged()
            if route == "git-source":
                return git.revision_source(data["ref"], data["path"], repository_path=data.get("repositoryPath", False))
            if route == "git-action":
                return git.action(data)
            raise ValueError("Unknown Git operation.")
        if route.startswith("case-"):
            from studio.execution.regression_cases import case_info, case_paths, propose, saved_cases, upgrade
            if route == "case-list":
                return {"cases": [case_info(self.project, n) for n in saved_cases(self.project)]}
            if route in ("case-upgrade-preview", "case-upgrade-save"):
                return upgrade(self.project, data, save=route == "case-upgrade-save")
            if route in ("case-preview", "case-save"):
                return propose(self.project, data, save=route == "case-save")
            if route == "case-run":
                from studio.execution.playbook_runs import run_playbook
                from studio.execution.runtime_jobs import start_job
                inputs = dict(**case_paths(data["name"]), mode="run", runtime=data["runtime"])
                return start_job(self.project, inputs, "playbook", run_playbook)
            raise ValueError("Unknown regression case operation.")
        if route in ("inventory-rename-preview", "inventory-rename-apply"):
            from studio.refactor.inventory_refactor import preview
            return preview(self.project, data, apply=route == "inventory-rename-apply")
        if route == "workspace-extract":
            from studio.refactor.task_refactor import extract
            return extract(self.project,data)
        if route in ("source-syntax", "source-symbols", "source-parameters"):
            from studio.analysis.source_assist import parameters, symbols, syntax
            if route == "source-syntax":
                return syntax(data["path"], data["text"])
            if route == "source-parameters":
                return parameters(self.catalog, data["path"], data["text"])
            return symbols(self.project, data)
        if route == "workspace-effective-compare":
            from studio.variables.environment_compare import compare_environments
            return compare_environments(self.project, data)
        if route == "workspace-effective":
            from studio.variables.effective_values import effective
            return effective(self.project, data)
        if route in ("workspace-definitions", "workspace-uses", "workspace-variable-change"):
            from studio.variables.project_variables import variable_request
            return variable_request(self.project, route, data)
        if route.startswith("job-") or route == "workspace-validate":
            from studio.execution.runtime_jobs import get_job, job_list, runtime_options, start_job, validate_project
            if route == "job-history":
                return {"jobs": job_list(self.project)}
            if route == "job-breakpoint-options":
                from studio.execution.breakpoints import breakpoint_tasks
                return {"tasks": breakpoint_tasks(self.project)}
            if route == "job-launch":
                from studio.execution.playbook_runs import run_playbook
                kind = "targets" if data.get("mode") == "targets" else "playbook"
                return start_job(self.project, data, kind, run_playbook)
            if route == "job-options":
                from studio.execution.run_inventories import inventories
                return {"runtimes": runtime_options(), "playbooks": self.docs.list(),
                        "inventories": inventories(self.project, self.project_data.list()["inventory"]), "jobs": job_list(self.project)}
            if route == "workspace-validate":
                return start_job(self.project, data, "validation", validate_project)
            job = get_job(self.project, data["id"])
            if route == "job-pause":
                with job.lock:
                    return {"id": job.id, "status": job.status, "pauseId": job.pause_id if job.status == "running" else None,
                            "pauseKind": job.pause_kind if job.status == "running" else None}
            if route == "job-source":
                if not job.sources:
                    raise ValueError("This job has no recorded source.")
                return job.sources.source(data["path"], data["revision"])
            if route in ("job-rerun", "job-rerun-preview"):
                from studio.execution.playbook_runs import run_playbook
                import re
                host=data.get("host","")
                if not job.inputs or not re.fullmatch(r"[\w.-]+",host) or not any(e.get("host")==host for e in job.snapshot()["events"]):
                    raise ValueError("Select a host from this run.")
                inputs = dict(job.inputs, limit=host)
                inputs.pop("sourceFingerprint", None)
                inputs.pop("sourcePaths", None)
                if job.sources:
                    plan = job.sources.plan()
                    if route == "job-rerun-preview":
                        return plan
                    if data.get("fingerprint") and data["fingerprint"] != plan["fingerprint"]:
                        raise ValueError("Saved rerun sources changed. Preview the rerun again.")
                    inputs.update(sourceFingerprint=plan["fingerprint"], sourcePaths=plan["paths"])
                elif route == "job-rerun-preview":
                    raise ValueError("The original run has no saved source record.")
                return start_job(self.project, inputs, "playbook", run_playbook)
            if route == "job-resume":
                job.resume(data["pauseId"])
            elif route == "job-cancel":
                job.cancel()
            elif route != "job-status":
                raise ValueError("Unknown job operation.")
            return job.snapshot()
        if route == "workspace-compare":
            from studio.project.source_workspace import compare_source
            return compare_source(self.project, data["path"], data.get("original"), data["draft"],
                                  basis=data.get("basis"), form=data.get("form"), forms=data.get("forms"))
        if route == "project-draft-render":
            return self.project_data.render_draft(data["path"], data["data"], data.get("original"), data.get("revision"))
        if route == "workspace-new":
            from studio.project.source_workspace import new_source
            return new_source(self.project, data["path"])
        if route in ("workspace-preview", "workspace-save"):
            from studio.project.source_workspace import save_sources
            return save_sources(self.project, data["changes"], data.get("originals"), revisions=data.get("revisions"),
                                save=route == "workspace-save")
        if route == "workspace-search":
            return self.source_search.find(self.project, data)
        if route in ("workspace-index", "workspace-source"):
            from studio.project.source_workspace import read_source, workspace_index
            if route == "workspace-source":
                return read_source(self.project, data["path"])
            return workspace_index(self.project, data.get("drafts"), data.get("launchNames", []))
        if route in ("rename-preview", "rename-apply"):
            from studio.refactor.rename_project import review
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
                        warnings=self.warnings, can_pick=os.name == "nt", **self.catalog_data())
        if route == "browse":
            kind = data.get("kind")
            if kind not in ("directory", "archive", "project") or os.name != "nt":
                raise ValueError("Paste the path to a local collection or Galaxy archive.")
            # Tk needs its own GUI thread. The dialog process returns only the chosen local path.
            picked = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("chooser.py")), kind],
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
            if Path(path).is_file() and Path(path).suffix.lower() != ".py":
                library = self.catalog_store.install_archive(path)
                if self.paths.pop(library, None) is not None:
                    self.remember()
                self.sync_catalog(force=True)
                return dict(id=library, savedCatalog=True, **self.catalog_data())
            library = self.catalog.add(path)
            self.paths[path if library == "local" else library] = path
            self.remember()
            return dict(id=library, **self.catalog_data())
        if route == "refresh":
            # Forgetting a path affects only Studio's project preferences.
            if "forget" in data:
                if data["forget"] not in self.paths:
                    raise ValueError("Library path is no longer registered.")
                del self.paths[data["forget"]]
                self.remember()
            self.sync_catalog(force=True)
            return dict(warnings=self.warnings, **self.catalog_data())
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
            return self.docs.open(data["path"], task_list=data.get("kind") == "tasks", draft=data.get("text"))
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
        studio = self.load(project)
        with studio.file_lock:
            result = studio.handle(route, data)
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
            "/variable-manager.js": "variable-manager.js", "/catalogs.js": "catalogs.js", "/catalogs.css": "catalogs.css",
            "/reference-view.js": "reference-view.js", "/scripts.js": "scripts.js",
            "/rest.js": "rest.js", "/rest.css": "rest.css",
            "/loops.js": "loops.js", "/loops.css": "loops.css",
            "/rename.js": "rename.js", "/rename.css": "rename.css",
            "/workbench.js": "workbench.js", "/workbench.css": "workbench.css", "/source-search.js": "source-search.js",
            "/source-drafts.js": "source-drafts.js", "/execution.js": "execution.js", "/run-source.js": "run-source.js",
            "/explorer.js": "explorer.js", "/explorer.css": "explorer.css", "/file-tabs.js": "file-tabs.js",
            "/draft-recovery.js": "draft-recovery.js", "/move-file.js": "move-file.js", "/source-assist.js": "source-assist.js", "/source-colors.js": "source-colors.js",
            "/incoming-git.js": "incoming-git.js",
            "/project-variables.js": "project-variables.js", "/git-ui.js": "git-ui.js", "/effective-values.js": "effective-values.js",
            "/environment-compare.js": "environment-compare.js", "/task-breakpoints.js": "task-breakpoints.js", "/run-comparison.js": "run-comparison.js",
            "/connections.js": "connections.js", "/awx-ui.js": "awx-ui.js", "/awx-revisions.js": "awx-revisions.js", "/workflow-ui.js": "workflow-ui.js",
            "/review-workspace.js": "review-workspace.js", "/review-impact.js": "review-impact.js",
            "/github-threads.js": "github-threads.js",
            "/gitlab-approvals.js": "gitlab-approvals.js",
            "/reviews-ui.js": "reviews-ui.js", "/github-ui.js": "github-ui.js", "/refactor-ui.js": "refactor-ui.js",
            "/inventory-refactor.js": "inventory-refactor.js", "/regression-ui.js": "regression-ui.js",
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
            key = self.headers.get("X-Studio-Project", "")
            route = urlsplit(self.path).path.removeprefix("/api/")
            if route.startswith(("git-", "remote-")) or route in ("workspace-search", "catalog-preview"):
                with app.lock:
                    if key not in app.paths:
                        raise ValueError("Reopen the selected project.")
                    studio = app.load(app.paths[key])
                remote_read = route == "remote-gitlab" and data.get("operation") in ("approval-status", "approval-head", "reviewer-search")
                if route in ("workspace-search", "catalog-preview") or remote_read:
                    result = studio.handle(route, data)
                else:
                    with studio.lock:
                        result = studio.handle(route, data)
            else:
                with app.lock:
                    result = app.handle(key, route, data)
            self.send(200, result)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except FileExistsError as exc:
            self.send(409, {"error": str(exc)})
        except (KeyError, ValueError, OSError, TypeError, AttributeError) as exc:
            self.send(400, {"error": str(exc)})
        except Exception as exc:
            self.send(500, {"error": f"Unable to process request ({type(exc).__name__})."})


def main():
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


if __name__ == "__main__":
    main()
