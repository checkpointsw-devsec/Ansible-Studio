"""Ansible stdout callback for Playbook Studio's explicit local runs."""

from functools import lru_cache
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import time
import uuid

from ansible.plugins.callback import CallbackBase

# Ansible loads callbacks outside the Studio package, including in the selected WSL distribution.
_spec = spec_from_file_location("studio_failure_details", Path(__file__).resolve().parents[1] / "failure_details.py")
diagnostics = module_from_spec(_spec)
_spec.loader.exec_module(diagnostics)

DOCUMENTATION = """
name: studio_events
type: stdout
short_description: Emit structured task events for Playbook Studio
description: Emit bounded task locations and outcomes from explicit local runs.
requirements:
  - Select as the stdout callback.
"""


def clean(value):
    return diagnostics.Redactor().excerpt(str(value))[0]


@lru_cache(maxsize=1)
def launch_inputs():
    path = os.environ.get("STUDIO_FAILURE_INPUTS")
    if path:
        with open(path, encoding="utf-8") as source:
            return json.load(source)
    return {}


def inspect_value(value, key="", depth=0, cleaner=None):
    if re.search(
        r"password|passwd|passphrase|secret|token|key|auth|header|stdin|environment", str(key), re.I
    ):
        return "[protected]"
    if depth >= 4:
        return "…"
    if isinstance(value, dict):
        return {str(k): inspect_value(v, k, depth + 1, cleaner) for k, v in list(value.items())[:30]}
    if isinstance(value, (list, tuple)):
        return [inspect_value(v, "", depth + 1, cleaner) for v in value[:30]]
    return cleaner.excerpt(str(value))[0] if cleaner else clean(value)


def used_names(value, depth=0):
    if depth > 16:
        return set()
    if isinstance(value, str):
        return set(re.findall(r"{{-?\s*([A-Za-z_]\w*)", value))
    items = value.values() if isinstance(value, dict) else value if isinstance(value, (list, tuple)) else []
    result = set()
    for item in items:
        result.update(used_names(item, depth + 1))
    return result


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "stdout"
    CALLBACK_NAME = "studio_events"

    def v2_playbook_on_play_start(self, play):
        self.studio_play = "" if diagnostics.enabled(play.no_log) else diagnostics.Redactor(launch_inputs()).excerpt(play.get_name(),300,2)[0]

    def record(self, result, outcome):
        task = result._task
        data = result._result
        protected = diagnostics.protected_result(data, {"no_log": getattr(task, "no_log", False)})
        source = task.get_path() or ""
        match = re.match(r"^(.*?):(\d+)(?::\d+)?$", source)
        event = {
            "outcome": outcome,
            "host": result._host.get_name(),
            "path": match[1] if match else source,
            "line": int(match[2]) if match else 1,
            "protected": protected,
        }
        if protected:
            event.update(task="Protected task", message="Output hidden by no_log.")
        else:
            cleaner = diagnostics.Redactor(launch_inputs(), task.args, data)
            title = cleaner.excerpt(task.get_name(), 500, 2)[0]
            msg = data.get("skip_reason") or data.get("msg")
            event.update(
                task=title, play=getattr(self,"studio_play",""),
                message=cleaner.excerpt(msg)[0] if msg is not None else title,
                register=str(getattr(task, "register", "") or ""),
            )
            check = getattr(task, "_ds", {}) or {}
            if "check_mode" in check:
                event["checkMode"] = cleaner.excerpt(str(check["check_mode"]))[0]
            rc = diagnostics.return_code(data.get("rc"))
            if rc is not None:
                event["rc"] = rc
            if outcome in diagnostics.FAILURES:
                event["failure"] = diagnostics.failure_details(data, cleaner)
                event["message"] = event["failure"].get("message") or title
        debug_dir = os.environ.get("STUDIO_DEBUG_DIRECTORY")
        if not protected:
            event["uses"] = sorted(used_names(getattr(task, "_ds", {}) or {}))
            if debug_dir:
                event["arguments"] = inspect_value(task.args, cleaner=cleaner)
        pause = uuid.uuid4().hex if debug_dir and outcome == "failed" else None
        if pause:
            event["pauseId"] = pause
        print("STUDIO_EVENT " + json.dumps(event, ensure_ascii=True), flush=True)
        if pause:
            folder = Path(debug_dir)
            while (
                folder.is_dir()
                and not (folder / "cancel").exists()
                and not (folder / ("resume-" + pause)).exists()
            ):
                time.sleep(0.15)

    def v2_runner_on_ok(self, result):
        self.record(result, "changed" if result._result.get("changed") else "ok")

    def v2_runner_on_failed(self, result, ignore_errors=False):
        self.record(result, "ignored" if ignore_errors else "failed")

    def v2_runner_on_async_failed(self, result):
        self.record(result, "failed")

    def v2_runner_on_unreachable(self, result):
        self.record(result, "unreachable")

    def v2_runner_on_skipped(self, result):
        self.record(result, "skipped")
