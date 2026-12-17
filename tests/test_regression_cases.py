from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import yaml

from studio.execution.regression_cases import assertion_locations, case_info, case_paths, propose, runner_name, saved_cases, upgrade
from studio.refactor.rename_files import commit_files


class RegressionCaseTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "site.yml").write_text("- hosts: all\n  gather_facts: false\n  tasks: []\n")
        self.request = dict(
            name="web-port",
            entry="site.yml",
            inventoryText="all:\n  hosts:\n    localhost: {ansible_connection: local}\n",
            extra={"port": 8080},
            assertion="port == 8080",
            providers=["gitlab", "github"],
        )

    def test_both_providers_run_same_case_and_existing_pipeline_survives(self):
        existing = "# existing CI\nstages: [verify]\nold: {stage: verify, script: echo}\n...\n"
        (self.root / ".gitlab-ci.yml").write_text(existing)
        review = propose(self.root, self.request)
        self.assertFalse((self.root / "tests").exists())
        propose(self.root, dict(self.request, revision=review["revision"]), save=True)
        self.assertEqual(saved_cases(self.root), ["web-port"])
        paths = case_paths("web-port")
        verify = yaml.safe_load((self.root / paths["playbook"]).read_text())
        self.assertEqual(verify[0]["import_playbook"], "../../../site.yml")
        check = verify[1]["tasks"][0]["ansible.builtin.assert"]
        self.assertEqual(check["that"], ["port == 8080"])
        self.assertEqual(assertion_locations(check["fail_msg"]), [paths["playbook"]])
        raw = (self.root / ".gitlab-ci.yml").read_text()
        self.assertTrue(raw.startswith(existing.split("...")[0]))
        gitlab = yaml.safe_load(raw)["studio-web-port"]
        self.assertEqual(gitlab["stage"], "verify")
        self.assertEqual(gitlab["script"], [review["command"]])
        github = yaml.safe_load((self.root / ".github/workflows/studio-web-port.yml").read_text())
        self.assertIn("pull_request", github["on"])
        jobs = github["jobs"]["regression"]["steps"]
        self.assertTrue(any(review["command"] in step.get("run", "") for step in jobs))
        self.assertIn("::error file=", jobs[-1]["run"])

    def test_upgrade_older_pipeline_and_review_fixed_runner(self):
        paths = case_paths("old")
        for path in paths.values():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("[]\n" if path == paths["playbook"] else "{}\n")
        old = f"ansible-playbook -i {paths['inventory']} --extra-vars @{paths['vars_file']} -- {paths['playbook']}"
        gitlab = self.root / ".gitlab-ci.yml"
        original_lab = "# pipeline settings\nstudio-old:\n  script:\n    - " + old + "\nother: {script: [echo keep]}\n"
        gitlab.write_text(original_lab)
        github = self.root / ".github/workflows/studio-old.yml"
        github.parent.mkdir(parents=True)
        github.write_text(yaml.safe_dump({"jobs": {"regression": {"steps": [
            {"name": "Run regression case", "run": old + " | tee job.log"}
        ]}}}))
        self.assertFalse(case_info(self.root, "old")["portable"])
        result = upgrade(self.root, {"name": "old"})
        self.assertIn(runner_name(paths), result["diffs"])
        upgrade(self.root, dict(name="old", revision=result["revision"]), save=True)
        self.assertTrue(case_info(self.root, "old")["portable"])
        self.assertIn(result["command"], yaml.safe_load(gitlab.read_text())["studio-old"]["script"])
        self.assertEqual(gitlab.read_text(), original_lab.replace(old, result["command"]))
        self.assertIn(result["command"], github.read_text())
        with self.assertRaisesRegex(ValueError, "bundled coverage"):
            commit_files(self.root, {runner_name(paths): "arbitrary script"}, {runner_name(paths): None}, ci=True)

    def test_custom_legacy_ci_command_is_flagged_for_review(self):
        paths = case_paths("custom")
        for path in paths.values():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("{}\n")
        original = "studio-custom: {script: ['run-project-tests --case custom']}\n"
        pipeline = self.root / ".gitlab-ci.yml"
        pipeline.write_text(original)
        review = upgrade(self.root, {"name": "custom"})
        self.assertNotIn(".gitlab-ci.yml", review["diffs"])
        self.assertIn("custom case command", review["warnings"][0])
        self.assertEqual(pipeline.read_text(), original)
        pipeline.write_text("invalid: [\n")
        review = upgrade(self.root, {"name": "custom"})
        self.assertIn("Could not inspect", review["warnings"][0])
        self.assertEqual(list(review["diffs"]), [runner_name(paths)])

    def test_collision_stale_ci_and_empty_inventory(self):
        review = propose(self.root, self.request)
        (self.root / ".gitlab-ci.yml").write_text("new-job: {script: echo}\n")
        with self.assertRaises(FileExistsError):
            propose(self.root, dict(self.request, revision=review["revision"]), save=True)
        self.assertFalse((self.root / "tests").exists())
        with self.assertRaisesRegex(ValueError, "host"):
            propose(self.root, dict(self.request, inventoryText="all: {}\n"))
        for name in ("../../outside", ".private", "Case A"):
            with self.assertRaises(ValueError):
                case_paths(name)
        with self.assertRaises(ValueError):
            commit_files(self.root, {".github/secrets.yml": "a: b"}, {".github/secrets.yml": None}, ci=True)
