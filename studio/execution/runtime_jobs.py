"""Explicit background tool invocations with per-project results and cancellation."""

import atexit
from collections import OrderedDict
from contextlib import contextmanager
import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from studio.execution.run_inventories import inventory_argument, inventory_environment, inventory_input, lint_inventory
from studio.project.source_workspace import read_source

_REGISTRY = {}
_LOCK = threading.Lock()
_BRIDGE = Path(__file__).with_name("runtime_bridge.py").resolve()


def runtime_options():
    runtimes = ["native"]
    if os.name == "nt" and shutil.which("wsl.exe"):
        runtimes.insert(0, "wsl")
    return runtimes


def runtime_path(path, runtime):
    value = str(Path(path).resolve())
    if runtime != "wsl":
        return value
    p = PureWindowsPath(value)
    if p.drive.lower().startswith(("\\\\wsl.localhost\\", "\\\\wsl$\\")):
        return "/" + "/".join(p.parts[1:])
    if len(p.drive) == 2 and p.drive[1] == ":":
        return "/mnt/" + p.drive[0].lower() + "/" + "/".join(p.parts[1:])
    raise ValueError("WSL needs a project and temp directory accessible to its distribution.")


def location(root, filename, runtime):
    if not isinstance(filename, str):
        return ""
    name = filename.strip().replace("\\", "/")
    for base in (str(root).replace("\\", "/"), runtime_path(root, runtime)):
        if name.casefold().startswith(base.rstrip("/").casefold() + "/"):
            name = name[len(base.rstrip("/")) + 1 :]
            break
    if not name or Path(name).is_absolute() or ":" in name or ".." in Path(name).parts:
        return ""
    return name.removeprefix("./")


class Job:
    def __init__(self, project, runtime, kind):
        if runtime not in runtime_options():
            raise ValueError("Select an available runtime.")
        self.project, self.runtime, self.kind = project, runtime, kind
        self.id = secrets.token_hex(12)
        self.lock = threading.RLock()
        self.status = "running"
        self.events = []
        self.event_number = 0
        self.coverage = None
        self.inventory = None
        self.cancelled = threading.Event()
        self.directory = None
        self.started = time.time()
        self.pause_id = None
        self.pause_kind = None
        self.pause_event = None
        self.breakpoints = []
        self.runtime_info = {}
        self.inputs = None
        self.sources = None

    def add(self, **event):
        with self.lock:
            self.event_number += 1
            event["eventId"] = self.event_number
            self.events.append(event)
            if len(self.events) > 5000:
                del self.events[:100]

    def snapshot(self):
        with self.lock:
            return dict(
                id=self.id,
                status=self.status,
                kind=self.kind,
                events=list(self.events),
                coverage=self.coverage,
                inventory=self.inventory,
                sourceRecord=dict(entry=self.sources.entry, gitHead=self.sources.head) if self.sources else None,
                started=self.started,
                pauseId=self.pause_id if self.status == "running" else None,
                pauseKind=self.pause_kind if self.pause_id and self.status == "running" else None,
                pauseEventId=self.pause_event if self.pause_id and self.status == "running" else None,
                breakpoints=[dict(s) for s in self.breakpoints], runtimeInfo=dict(self.runtime_info),
            )

    def resume(self, pause_id):
        with self.lock:
            if (
                not self.directory
                or not self.pause_id
                or pause_id != self.pause_id
                or not re.fullmatch(r"[a-f0-9]{32}", pause_id)
            ):
                raise ValueError("This run is no longer paused.")
            (self.directory / ("resume-" + pause_id)).touch()
            self.pause_id = None

    def cancel(self):
        with self.lock:
            self.cancelled.set()
            if self.directory and self.directory.is_dir():
                (self.directory / "cancel").touch()

    def command(self, tool, args, *, on_line=None, environment=None):
        if self.cancelled.is_set():
            return 130, ""
        marker = runtime_path(self.directory / "cancel", self.runtime)
        helper = runtime_path(_BRIDGE, self.runtime)
        cmd = [sys.executable, "-B", helper, marker, tool, *args]
        env = os.environ.copy()
        context = dict(ANSIBLE_NOCOLOR="1", PY_COLORS="0", PYTHONUNBUFFERED="1", **(environment or {}))
        if tool in ("ansible-playbook", "ansible-lint"):
            context.update(inventory_environment(self.inventory, self.project))
        if self.runtime == "wsl":
            cmd = [
                "wsl.exe",
                "--cd",
                str(self.project),
                "--exec",
                "env",
                *[k + "=" + str(v) for k, v in context.items()],
                "python3",
                "-B",
                helper,
                marker,
                tool,
                *args,
            ]
        else:
            env.update(context)
        retained, size = [], 0
        with subprocess.Popen(
            cmd,
            cwd=self.project,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            for line in process.stdout:
                if on_line:
                    on_line(line.rstrip("\r\n"))
                if not line.startswith(("STUDIO_SOURCE ", "STUDIO_RUNTIME ")) and size < 2 * 1024 * 1024:
                    retained.append(line)
                    size += len(line)
            return process.wait(), "".join(retained)


@contextmanager
def temporary_run_directory(prefix):
    storage = tempfile.TemporaryDirectory(prefix=prefix)
    try:
        yield Path(storage.name)
    finally:
        # WSL may briefly retain the Windows directory handle after its process exits.
        for attempt in range(10):
            try:
                storage.cleanup()
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32) or attempt == 9:
                    raise
                time.sleep(0.12 * (attempt + 1))


def start_job(project, data, kind, worker):
    job = Job(project, data.get("runtime", runtime_options()[0]), kind)
    with _LOCK:
        jobs = _REGISTRY.setdefault(project, OrderedDict())
        if sum(j.status == "running" for j in jobs.values()) >= 4:
            raise ValueError("Four jobs are already running in this project.")
        while len(jobs) >= 20:
            done = next((key for key, old in jobs.items() if old.status != "running"), None)
            if done is None:
                break
            del jobs[done]
        jobs[job.id] = job

    def execute():
        ok = False
        try:
            with temporary_run_directory("studio-run-") as directory:
                with job.lock:
                    job.directory = Path(directory)
                    if job.cancelled.is_set():
                        (job.directory / "cancel").touch()
                ok = worker(job, data)
                with job.lock:
                    job.directory = None
        except (OSError, ValueError, RuntimeError) as exc:
            job.add(outcome="error", message=str(exc))
        finally:
            with job.lock:
                job.directory = None
                if job.cancelled.is_set():
                    job.status = "cancelled"
                elif isinstance(ok, str):
                    job.status = ok
                else:
                    job.status = "successful" if ok else "failed"

    threading.Thread(target=execute, daemon=True).start()
    return {"id": job.id}


def get_job(project, identifier):
    with _LOCK:
        job = _REGISTRY.get(project, {}).get(identifier)
    if not job:
        raise ValueError("This job is no longer available for the selected project.")
    return job


def job_list(project):
    with _LOCK:
        return [
            {"id":j.id, "status":j.status, "kind":j.kind, "inventory":j.inventory, "started":j.started,
             "entry":j.sources.entry if j.sources else (j.inputs or {}).get("playbook", "")}
            for j in reversed(_REGISTRY.get(project, {}).values())
        ]


@atexit.register
def stop_jobs():
    with _LOCK:
        for jobs in _REGISTRY.values():
            for job in jobs.values():
                if job.status == "running":
                    job.cancel()


def input_files(project, data, *, job=None, protected_inputs=None):
    inventory = data.get("inventory", "")
    selected = inventory_input(project, inventory, protected_inputs=protected_inputs)
    if job is not None:
        with job.lock:
            job.inventory = selected
    name = data.get("playbook", "")
    if name:
        read_source(project, name)
    directory = runtime_path(project, job.runtime) if job else str(project)
    argument = inventory_argument(selected, directory)
    return name, (["-i", argument] if argument else [])


def syntax_problem(root, output, runtime, playbook, inventory=None):
    from studio.execution.failure_details import Redactor
    output = "\n".join(s for s in output.splitlines() if not s.startswith("STUDIO_EVENT "))
    if inventory and inventory.get("format") == "INI" and re.search(
        r"(?i)completely failed to parse inventory source|no inventory was parsed", output
    ):
        name = inventory["path"]
        mark = re.search(re.escape(name) + r":(\d+)(?::|\b)", output.replace("\\", "/"), re.I)
        line = int(mark[1]) if mark else None
        where = f" at line {line}" if line else ""
        return dict(outcome="error", category="inventory", inventoryPath=name, path="", line=line or 1,
                    message=f"Ansible could not parse {name}{where}. Check the INI host entries and group sections.")
    missing = re.search(
        r"(?:couldn't resolve module/action|unable to find collection)\s+['\"]?([\w.]+)", output, re.I
    )
    mark = re.search(r"(?im)^\s*Origin:\s*(.+?):(\d+):(\d+)", output) or re.search(
        r"(?i)in ['\"]([^'\"]+)['\"]:\s*line (\d+), column (\d+)", output
    )
    summary = next(
        (
            s.strip()[:500]
            for s in output.splitlines()
            if re.search(r"error|couldn.t resolve|not found|Studio:|not installed", s, re.I)
        ),
        "Syntax check failed.",
    )
    if missing and len(missing[1].split(".")) >= 3:
        summary = (
            "Module "
            + missing[1]
            + " unavailable. Check collection "
            + ".".join(missing[1].split(".")[:2])
            + " in this runtime."
        )
    return dict(
        outcome="error",
        path=(location(root, mark[1], runtime) if mark else "") or playbook,
        line=int(mark[2]) if mark else 1,
        message=Redactor().excerpt(summary, 500)[0],
    )


def validate_project(job, data):
    playbook, inventory = input_files(job.project, data, job=job)
    if not playbook:
        raise ValueError("Choose an entry playbook for the syntax check.")
    code, output = job.command("ansible-playbook", ["--syntax-check", *inventory, "--", playbook])
    if code:
        issue = syntax_problem(job.project, output, job.runtime, playbook, job.inventory)
        job.add(**issue)
        if issue.get("category") == "inventory":
            return False
    else:
        job.add(outcome="ok", path=playbook, line=1, message="Syntax check passed.")
    if job.cancelled.is_set():
        return False
    targets = True
    if not code and job.inventory.get("format") == "INI":
        from studio.execution.playbook_runs import target_preview
        targets = target_preview(job, playbook, inventory)
    if job.cancelled.is_set():
        return False
    lint, report = job.command(
        "ansible-lint",
        ["--offline", "--nocolor", "-f", "json", "."],
        environment=lint_inventory(job.inventory, runtime_path(job.project, job.runtime)),
    )
    try:
        start = re.search(r"(?m)^\s*\[\s*(?:\{|\])", report)
        messages = json.JSONDecoder().raw_decode(report[start.start() :].lstrip())[0] if start else []
        if not isinstance(messages, list):
            raise ValueError()
    except (ValueError, TypeError):
        messages = []
    for item in messages:
        loc = item.get("location") or {}
        lines = loc.get("lines") or {}
        line = lines.get("begin") or (loc.get("positions") or {}).get("begin", {}).get("line") or 1
        job.add(
            outcome=item.get("severity", "warning"),
            path=location(job.project, loc.get("path"), job.runtime),
            line=line,
            message=str(item.get("check_name", "lint")) + " · " + str(item.get("description", ""))[:500],
        )
    if lint and not messages:
        job.add(**syntax_problem(job.project, report, job.runtime, playbook, job.inventory))
    elif not messages:
        job.add(outcome="ok", message="Ansible Lint passed.")
    return targets if code == lint == 0 else False
