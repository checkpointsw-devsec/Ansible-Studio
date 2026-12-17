from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import yaml

from studio.project.source_workspace import save_sources
from studio.refactor.task_refactor import extract


class TaskExtractionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "plays").mkdir()
        self.original = (
            "- hosts: localhost\n  tasks:\n    - debug: {msg: first}\n"
            "    # belongs with the extracted task\n    - name: middle  # inline\n"
            "      debug:\n        msg: |\n          - keep this dash\n"
            "      when: ready\n    - name: last\n      debug: {msg: last}"
        )
        (self.root / "plays/a.yml").write_bytes(self.original.replace("\n", "\r\n").encode())
        (self.root / "b.yml").write_text("- hosts: localhost\n  # caller note\n  tasks: []\n")
        self.request = dict(
            path="plays/a.yml",
            play=0,
            first=1,
            last=1,
            kind="tasks",
            destination="tasks/reusable.yml",
            also="b.yml",
        )

    def test_extract_keeps_text_order_comments_and_two_relative_callers(self):
        result = extract(self.root, self.request)
        changes = result["changes"]
        self.assertIn("# belongs with", changes["tasks/reusable.yml"])
        self.assertIn("# inline\r\n", changes["tasks/reusable.yml"])
        self.assertIn("when: ready", changes["tasks/reusable.yml"])
        self.assertIn("- keep this dash", changes["tasks/reusable.yml"])
        tasks = yaml.safe_load(changes["plays/a.yml"])[0]["tasks"]
        self.assertEqual(tasks[1], {"ansible.builtin.import_tasks": "../tasks/reusable.yml"})
        self.assertEqual(tasks[2]["name"], "last")
        self.assertIn("# caller note", changes["b.yml"])
        self.assertIn("tasks/reusable.yml", changes["b.yml"])
        self.assertFalse((self.root / "tasks").exists())
        save_sources(self.root, changes, result["before"], save=True)
        self.assertTrue((self.root / "tasks/reusable.yml").is_file())
        with self.assertRaises(FileExistsError):
            extract(self.root, self.request)

    def test_role_and_conflicting_destination_leave_callers_intact(self):
        result = extract(self.root, dict(self.request, kind="role", destination="common", last=2))
        target = "plays/roles/common/tasks/main.yml"
        self.assertIn(target, result["changes"])
        self.assertEqual(
            yaml.safe_load(result["changes"]["plays/a.yml"])[0]["tasks"][1],
            {"ansible.builtin.import_role": {"name": "common"}},
        )
        self.assertEqual(
            yaml.safe_load(result["changes"]["b.yml"])[0]["tasks"][-1],
            {"ansible.builtin.import_role": {"name": "./plays/roles/common"}},
        )
        file = self.root / target
        file.parent.mkdir(parents=True)
        file.write_text("[]\n")
        with self.assertRaises(FileExistsError):
            save_sources(self.root, result["changes"], result["before"], save=True)
        self.assertEqual((self.root / "plays/a.yml").read_text(), self.original)
