import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from studio.execution.runtime_jobs import Job, syntax_problem, validate_project


class ValidationTests(unittest.TestCase):
    def test_target_preview_lists_each_play_and_caps_displayed_hostnames(self):
        from studio.execution.playbook_runs import target_preview

        with TemporaryDirectory() as folder:
            job = Job(Path(folder), "native", "targets")

            def command(tool, args, *, on_line):
                self.assertEqual(args, ["-i", "lab.yml", "--list-hosts", "--", "site.yml"])
                on_line("  play #1 (workers): Batch update\tTAGS: []")
                on_line("    hosts (201):")
                for n in range(201):
                    on_line("      worker-" + str(n))
                on_line("  play #2 (managers): Control\tTAGS: []")
                on_line("    hosts (0):")
                return 0, ""

            with patch.object(job, "command", side_effect=command):
                self.assertTrue(target_preview(job, "site.yml", ["-i", "lab.yml"]))
            first, second = job.snapshot()["coverage"]["plays"]
            self.assertEqual((first["hostCount"], len(first["hosts"])), (201, 200))
            self.assertEqual((second["name"], second["hosts"]), ("Control", []))

    def test_callback_boundary_keeps_only_safe_failure_fields(self):
        from studio.execution.playbook_runs import run_playbook
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "site.yml").write_text("- hosts: localhost\n")
            job = Job(root, "native", "playbook")
            job.directory = root
            common = dict(outcome="failed",host="localhost",task="failed task",path="site.yml",line=4)
            rows = [
                dict(common, stdout="never-show-stdout", rc="opaque-secret", failure=dict(message="token=never-show-token",
                     rc=0, stderr="end of stderr", stdout="never-show-stdout", stderrTruncated=True)),
                dict(common, arguments={"private":"never-show-hidden"}, failure=dict(message="never-show-hidden",
                     items=[dict(protected=True, message="never-show-hidden", rc=9)])),
            ]
            def command(_, args, *, on_line, environment):
                for row in rows:
                    on_line("STUDIO_EVENT " + json.dumps(row))
                return 1, ""
            with patch.object(job, "command", side_effect=command):
                self.assertFalse(run_playbook(job, dict(playbook="site.yml", inventory="localhost,", mode="run")))
            stored = job.snapshot()["events"]
            self.assertEqual(stored[0]["failure"]["rc"], 0)
            self.assertTrue(stored[0]["failure"]["stderrTruncated"])
            self.assertTrue(stored[1]["protected"])
            self.assertNotIn("failure",stored[1])
            self.assertNotIn("arguments",stored[1])
            self.assertNotIn("never-show",json.dumps(stored))

    def test_collection_and_source_line(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            d = syntax_problem(
                root,
                "ERROR! couldn't resolve module/action 'vendor.tools.thing'\n"
                f"Origin: {root / 'build.yml'}:9:3",
                "native",
                "other.yml",
            )
            self.assertEqual((d["path"], d["line"]), ("build.yml", 9))
            self.assertIn("collection vendor.tools", d["message"])

    def test_real_arguments_and_machine_readable_lint_locations(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "site.yml").write_text("- hosts: localhost\n", encoding="utf-8")
            job = Job(root, "native", "validation")
            lint = '[{"check_name":"name[missing]","location":{"path":"site.yml","lines":{"begin":4}}}]'
            with patch.object(job, "command", side_effect=[(0, ""), (2, lint)]) as command:
                self.assertFalse(validate_project(job, {"playbook": "site.yml", "inventory": "localhost,"}))
            self.assertIn("--syntax-check", command.call_args_list[0].args[1])
            self.assertEqual(job.events[-1]["line"], 4)
            self.assertIn("name[missing]", job.events[-1]["message"])
