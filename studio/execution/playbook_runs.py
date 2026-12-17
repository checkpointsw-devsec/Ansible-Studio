"""Build a playbook invocation from saved project files and explicit inputs."""

import json
import re

from studio.paths import CALLBACK_DIR
from studio.execution.failure_details import FAILURES, Redactor, enabled, protected_result, return_code, stored_failure
from studio.execution.run_sources import RunSources
from studio.project.source_workspace import read_source
from studio.execution.runtime_jobs import input_files, location, runtime_path, syntax_problem


_EMPTY_LIMIT = re.compile(
    r"(?:ERROR!|\[ERROR\]:)\s*Specified inventory, host pattern and/or --limit leaves us with no hosts to target",
    re.IGNORECASE,
)


def no_targets(job, playbook, *, preview=False, case=False):
    message = "The selected inventory and host limit matched zero hosts."
    with job.lock:
        job.coverage = dict(plays=[], preview=preview, state="no targets", message=message)
    if case:
        job.add(outcome="error", path=playbook, line=1, message="Missing entry coverage. " + message)
        return False
    return "no targets"


def target_preview(job, playbook, args):
    plays, current, reading_hosts = [], None, False

    def collect(line):
        nonlocal current, reading_hosts
        title = re.match(r"^\s*play #\d+ \((.*)\):\s*(.*?)\s+TAGS:", line)
        count = re.match(r"^\s*hosts \((\d+)\):\s*$", line)
        if title:
            current = dict(name=title[2] or title[1], hosts=[], hostCount=0)
            plays.append(current)
            reading_hosts = False
        elif current is not None and count:
            current["hostCount"] = int(count[1])
            reading_hosts = True
        elif reading_hosts and line.startswith("      ") and line.strip():
            if len(current["hosts"]) < min(200, current["hostCount"]):
                current["hosts"].append(line.strip())

    code, output = job.command("ansible-playbook", [*args, "--list-hosts", "--", playbook], on_line=collect)
    if code:
        if _EMPTY_LIMIT.search(output):
            return no_targets(job, playbook, preview=True)
        job.add(**syntax_problem(job.project, output, job.runtime, playbook, job.inventory))
        return False
    if not plays:
        job.add(outcome="error", message="Ansible returned no recognizable play target list.")
        return False
    with job.lock:
        job.coverage = dict(
            plays=plays, preview=True,
            message="Hosts matched before execution. Runtime inventory changes appear in the run result.",
        )
    return True if any(p["hostCount"] for p in plays) else "no targets"


def run_playbook(job, data):
    inventory_secrets = {}
    playbook, args = input_files(job.project, data, job=job, protected_inputs=inventory_secrets)
    mode = data.get("mode", "check")
    if mode not in ("run", "check", "targets") or not playbook:
        raise ValueError("Choose a saved playbook and a run mode.")
    if mode == "check":
        args.append("--check")
    for option in ("limit", "tags"):
        value = data.get(option, "")
        if not isinstance(value, str) or re.search(r"[\x00-\x1f]", value):
            raise ValueError("Enter a host limit or tags on one line.")
        if value:
            args.append("--" + option + "=" + value)
    extra = data.get("extra", {})
    if not isinstance(extra, dict):
        raise ValueError("Extra variables must be a JSON object.")
    if data.get("vars_file"):
        read_source(job.project, data["vars_file"])
        args.extend(["--extra-vars", "@" + data["vars_file"]])
    def private_input(name, values):
        file = job.directory / name
        file.write_text(json.dumps(values), encoding="utf-8")
        file.chmod(0o600)
        return runtime_path(file, job.runtime)

    extra_file = private_input("extra.json", extra) if extra else ""
    if extra_file:
        args.extend(["--extra-vars", "@" + extra_file])
    job.inputs = dict(data)
    if mode == "targets":
        return target_preview(job, playbook, args)
    cleaner = Redactor(extra, inventory_secrets)
    redaction_file = private_input("redact.json", [extra, inventory_secrets]) if inventory_secrets else extra_file
    archive = RunSources(job.project, playbook, cleaner, inventory=job.inventory)
    if data.get("sourceFingerprint"):
        _, _, fingerprint = archive.manifest(data.get("sourcePaths", [playbook]))
        if fingerprint != data["sourceFingerprint"]:
            raise ValueError("Saved rerun sources changed. Preview the rerun again.")
    with job.lock:
        job.sources = archive
    report = job.directory / "coverage.json"
    case = re.fullmatch(r"tests/studio/[a-z][a-z0-9_-]{0,62}/verify\.yml", playbook)
    env = {
        "STUDIO_CAPTURE_SOURCE": "1",
        "ANSIBLE_STDOUT_CALLBACK": "studio_events",
        "STUDIO_COVERAGE_REPORT": runtime_path(report, job.runtime),
        "STUDIO_FAILURE_INPUTS": redaction_file,
        "STUDIO_CASE_PLAYBOOK": runtime_path(job.project / playbook, job.runtime) if case else "",
        "ANSIBLE_CALLBACK_PLUGINS": runtime_path(CALLBACK_DIR, job.runtime),
    }
    from studio.execution.breakpoints import stored_watches, validate_breakpoints
    stops = validate_breakpoints(job.project, data["breakpoints"]) if data.get("breakpoints") else []
    env["STUDIO_BREAKPOINT_FILE"] = private_input("breakpoints.json", stops) if stops else ""
    with job.lock:
        job.breakpoints = [dict(path=s["path"],line=s["line"],column=s["column"],host=s["host"],hits=0) for s in stops]
    producers = {}
    if data.get("debug"):
        env["STUDIO_DEBUG_DIRECTORY"] = runtime_path(job.directory, job.runtime)
    else:
        env["STUDIO_DEBUG_DIRECTORY"] = ""

    def event(line):
        if line.startswith("STUDIO_RUNTIME "):
            try:
                version = json.loads(line[len("STUDIO_RUNTIME "):]).get("core", "")
                if isinstance(version, str) and re.fullmatch(r"[\w.+-]{1,60}", version):
                    with job.lock:
                        job.runtime_info["core"] = version
            except (ValueError, AttributeError):
                pass
            return
        if line.startswith("STUDIO_SOURCE "):
            try:
                name, digest = json.loads(line[len("STUDIO_SOURCE "):])
                archive.observe(name, digest)
            except (TypeError, ValueError):
                pass
            return
        if not line.startswith("STUDIO_EVENT "):
            return
        try:
            row = json.loads(line[len("STUDIO_EVENT ") :])
            row["path"] = location(job.project, row.get("path"), job.runtime)
            pause = row.pop("pauseId", None)
            is_break = row.get("outcome") == "breakpoint"
            if is_break:
                matching = [i for i,s in enumerate(stops) if (s["path"],s["line"],s["column"]) ==
                            (row.get("path"),row.get("line"),row.get("column")) and (not s["host"] or s["host"]==row.get("host"))]
                if not matching or not isinstance(pause,str) or not re.fullmatch(r"[0-9a-f]{32}",pause):
                    return
                selected = [stops[i] for i in matching]
                row["protected"] = enabled(row.get("protected")) or any(s["protected"] for s in selected)
                row["watch"] = stored_watches(row.get("watch"), selected, cleaner) if not row["protected"] else []
                with job.lock:
                    for i in matching:
                        job.breakpoints[i]["hits"] += 1
            else:
                row.pop("watch", None)
            paused = (is_break or data.get("debug") and row.get("outcome") == "failed") and isinstance(pause,str) and re.fullmatch(r"[0-9a-f]{32}", pause)
            failure = row.get("failure")
            child_results = failure.get("items") if isinstance(failure, dict) else None
            if enabled(row.get("protected")) or protected_result(row, failure, {"results": child_results}):
                row = {k: row[k] for k in ("outcome", "host", "path", "line", "protected") if k in row}
                row.update(protected=True, task="Protected task", message="Output hidden by no_log.")
                archive.protect_event(row.get("path"), row.get("line"))
            else:
                row = {k: row[k] for k in ("outcome", "host", "path", "line", "protected", "task", "message", "register", "play",
                                            "rc", "checkMode", "arguments", "uses", "watch") if k in row}
                for key in ("task", "message", "play"):
                    if key in row:
                        row[key] = cleaner.excerpt(row[key])[0]
                rc = return_code(row.pop("rc", None))
                if rc is not None:
                    row["rc"] = rc
                if row.get("outcome") in FAILURES:
                    if not isinstance(failure, dict):
                        failure = dict(message=row.get("message") if row.get("message") != row.get("task") else None, rc=rc)
                    row["failure"] = stored_failure(failure, cleaner)
                host = row.get("host")
                row["producers"] = [
                    dict(name=name, **producers[host, name])
                    for name in row.pop("uses", [])
                    if (host, name) in producers
                ]
                row.update(archive.reference(row.get("path")))
                if row.get("register"):
                    producers[host, row["register"]] = {k: row.get(k) for k in ("path", "line", "task", "sourceRevisions", "sourceStatus")}
            with job.lock:
                job.add(**row)
                if paused:
                    job.pause_id = pause
                    job.pause_kind = "breakpoint" if is_break else "failure"
                    job.pause_event = job.event_number
        except (ValueError, KeyError, TypeError):
            return

    code, output = job.command("ansible-playbook", [*args, "--", playbook], on_line=event, environment=env)
    coverage = None
    if report.is_file():
        coverage = json.loads(report.read_text(encoding="utf-8"))
        for play in coverage["plays"]:
            play["path"] = location(job.project, play["path"], job.runtime)
            play.update(archive.reference(play["path"]))
        with job.lock:
            job.coverage = coverage
    if code and not coverage and not job.cancelled.is_set() and _EMPTY_LIMIT.search(output):
        return no_targets(job, playbook, case=bool(case))
    if (
        code
        and not job.cancelled.is_set()
        and not any(e["outcome"] in ("failed", "unreachable") for e in job.events)
    ):
        issue = syntax_problem(job.project, output, job.runtime, playbook, job.inventory)
        job.add(**issue, **archive.reference(issue["path"]))
    if code or job.cancelled.is_set():
        return False
    if not coverage:
        job.add(outcome="error", message="Ansible did not produce play coverage. Check the callback configuration.")
        return False
    if coverage["state"] == "uncovered":
        job.add(outcome="error", path=playbook, line=1, message=coverage["message"], **archive.reference(playbook))
        return False
    return True if coverage["state"] == "successful" else coverage["state"]
