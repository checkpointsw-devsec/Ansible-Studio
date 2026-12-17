"""Record per-play execution coverage. As a case script, run the checked-in Ansible test."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def run_case():
    parser = argparse.ArgumentParser(description="Run the saved Studio case and check entry coverage.")
    parser.add_argument("--check", action="store_true", help="run Ansible in check mode")
    parser.add_argument("--limit", help="limit the test inventory to this Ansible host pattern")
    parser.add_argument("--tags", help="run tasks matching these tags")
    options = parser.parse_args()
    folder = Path(__file__).resolve().parent
    case = folder.parent
    verify = case / "verify.yml"
    with tempfile.TemporaryDirectory(prefix="studio-coverage-") as directory:
        report = Path(directory) / "coverage.json"
        env = os.environ.copy()
        env.update(STUDIO_COVERAGE_REPORT=str(report), STUDIO_CASE_PLAYBOOK=str(verify))
        command = ["ansible-playbook", "-i", str(case / "inventory.yml"), "--extra-vars", "@" + str(case / "vars.yml")]
        if options.check:
            command.append("--check")
        if options.limit:
            command.append("--limit=" + options.limit)
        if options.tags:
            command.append("--tags=" + options.tags)
        command.extend(["--", str(verify)])
        try:
            code = subprocess.call(command, env=env)
        except FileNotFoundError:
            print("Install ansible-playbook in this runtime.", file=sys.stderr)
            return 127
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            print("Missing entry coverage. Ansible did not produce a complete play report.", file=sys.stderr)
            return code or 1
        for play in data["plays"]:
            hosts = "host" if play["hostCount"] == 1 else "hosts"
            print(f"{play['name']} · {play['hostCount']} matched {hosts} · "
                  f"{play['executed']} executed · {play['skipped']} skipped · {play['unreachable']} unreachable")
        print(data["message"])
        return code or int(data["state"] != "successful")


if __name__ == "__main__":
    sys.exit(run_case())


# The portable command can call an Ansible executable installed in a separate Python environment.
from ansible.plugins.callback import CallbackBase


DOCUMENTATION = """
name: studio_coverage
type: aggregate
short_description: Record the hosts and task results for each play
description: Compare observed entry tasks and verification assertions on the same hosts.
requirements:
  - Enable this callback when collecting play coverage.
"""


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "studio_coverage"
    CALLBACK_NEEDS_ENABLED = False

    def __init__(self):
        super().__init__()
        self.report = os.environ.get("STUDIO_COVERAGE_REPORT")
        case = os.environ.get("STUDIO_CASE_PLAYBOOK")
        self.verify = os.path.realpath(case) if case else None
        self.plays = {}
        self.current = None
        self.entry_hosts = set()
        self.asserted_hosts = set()

    def v2_playbook_on_play_start(self, play):
        if not self.report:
            return
        origin = re.match(r"^(.*?):(\d+)(?::\d+)?$", play.get_path() or "")
        path = origin[1] if origin else ""
        self.current = self.plays.setdefault(str(play._uuid), dict(
            name="Protected play" if play.no_log else str(play.get_name())[:300],
            path=path, line=int(origin[2]) if origin else 1, hosts=set(),
            executed=0, skipped=0, unreachable=0, verification=bool(path and os.path.realpath(path) == self.verify),
        ))
        inventory = play.get_variable_manager()._inventory
        self.current["hosts"].update(h.get_name() for h in inventory.get_hosts(play.hosts))

    def v2_playbook_on_no_hosts_matched(self):
        if self.current is not None:
            self.current["hosts"].clear()

    def record(self, result, outcome="executed"):
        if self.current is None:
            return
        host = result._host.get_name()
        self.current["hosts"].add(host)
        task = result._task
        action = str(task.action).split(".")[-1]
        # Ansible creates its fact-gathering task without a source record. A user-authored setup task counts.
        if getattr(task, "implicit", False) or (action == "gather_facts" and not task.get_ds()):
            return
        if action in ("include_tasks", "import_tasks", "include_role", "import_role"):
            return
        self.current[outcome] += 1
        if outcome != "executed":
            return
        if self.current["verification"]:
            if action == "assert":
                self.asserted_hosts.add(host)
        else:
            self.entry_hosts.add(host)

    def v2_runner_on_ok(self, result):
        self.record(result)

    def v2_runner_on_failed(self, result, ignore_errors=False):
        self.record(result)

    def v2_runner_on_unreachable(self, result):
        self.record(result, "unreachable")

    def v2_runner_on_skipped(self, result):
        self.record(result, "skipped")

    def v2_playbook_on_stats(self, stats):
        if not self.report:
            return
        plays = []
        for play in self.plays.values():
            hosts = sorted(play["hosts"])
            plays.append(dict(play, hosts=hosts[:200], hostCount=len(hosts)))
        state, message = "successful", "Entry tasks executed."
        covered_hosts = sorted(self.entry_hosts & self.asserted_hosts)
        if self.verify and not covered_hosts:
            state = "uncovered"
            message = "Missing entry coverage. No host ran both an entry task and a verification assertion."
        elif not any(p["hostCount"] for p in plays):
            state, message = "no targets", "No hosts matched any play. Check the inventory and host limit."
        elif not any(p["executed"] for p in plays):
            if any(p["unreachable"] for p in plays):
                state, message = "unreachable", "Every selected task attempt reported an unreachable host."
            elif any(p["skipped"] for p in plays):
                state, message = "skipped", "Hosts matched, and every observed task was skipped."
            else:
                state, message = "no tasks", "Hosts matched and there were no selected task results."
        elif self.verify:
            message = "Entry tasks and verification assertions ran on the same host."
        empty = sum(p["hostCount"] == 0 for p in plays)
        if 0 < empty < len(plays):
            message += f" {empty} of {len(plays)} plays matched zero hosts."
        result = dict(state=state, message=message, plays=plays)
        if self.verify:
            result.update(coveredHosts=covered_hosts[:200], coveredHostCount=len(covered_hosts))
        target = Path(self.report)
        pending = target.with_suffix(".pending")
        pending.write_text(json.dumps(result), encoding="utf-8")
        os.replace(pending, target)
