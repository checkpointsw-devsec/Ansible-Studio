from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from studio.refactor.inventory_refactor import preview
from studio.refactor.rename_files import commit_files


class InventoryRefactorTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inventory = "inventories/lab/hosts.yml"
        self.put(self.inventory, "all:\n  children:\n    web:\n      hosts:\n        web01: {}  # keep\n")
        self.put(
            "deploy.yml",
            "- hosts: web01:!db\n  tasks:\n    - debug: {msg: \"{{ hostvars['web01'].port }}\"}\n",
        )
        self.put("templates/report.j2", "{{ hostvars.web01.port }} {{ hostvars[target].port }} {# web01 #}\n")
        self.put("host_vars/web01.yml", "# keep values\r\nport: 80\r\n")
        self.put("inventories/lab/host_vars/web01/network.yml", "label: web01\n")
        self.args = dict(inventory=self.inventory, kind="host", old="web01", new="web02")

    def put(self, name, value):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(value.encode())

    def test_preview_application_and_dynamic_references(self):
        review = preview(self.root, self.args)
        self.assertIn("host_vars/web01.yml", review["moves"])
        self.assertTrue(any("runtime" in row["reason"] for row in review["warnings"]))
        self.assertIn("web02:!db", review["diffs"]["deploy.yml"])
        self.assertIn("hostvars['web02']", review["diffs"]["deploy.yml"])
        self.assertTrue((self.root / "host_vars/web01.yml").exists())
        preview(self.root, dict(self.args, revision=review["revision"]), apply=True)
        self.assertFalse((self.root / "host_vars/web01.yml").exists())
        self.assertEqual((self.root / "host_vars/web02.yml").read_bytes(), b"# keep values\r\nport: 80\r\n")
        self.assertIn("web02: {}  # keep", (self.root / self.inventory).read_text())
        self.assertIn("hostvars.web02.port", (self.root / "templates/report.j2").read_text())
        self.assertEqual(
            (self.root / "inventories/lab/host_vars/web02/network.yml").read_text(), "label: web01\n"
        )

    def test_duplicate_environments_and_groups(self):
        self.put("inventories/prod/hosts.yml", (self.root / self.inventory).read_text())
        review = preview(self.root, self.args)
        self.assertNotIn("host_vars/web01.yml", review["moves"])
        self.assertNotIn("deploy.yml", review["paths"])
        self.assertTrue(any("Several inventories" in w["reason"] for w in review["warnings"]))
        self.put("groups.j2", "{{ groups.web }}")
        args = dict(self.args, kind="group", old="web", new="front")
        self.assertIn("web", preview(self.root, args)["diffs"][self.inventory])

    def test_conflict_pending_drafts_and_destination_collision(self):
        review = preview(self.root, self.args)
        with self.assertRaises(FileExistsError):
            preview(
                self.root, dict(self.args, revision=review["revision"], pending=["deploy.yml"]), apply=True
            )
        self.put("deploy.yml", "- hosts: web01\n")
        with self.assertRaisesRegex(FileExistsError, "changed"):
            preview(self.root, dict(self.args, revision=review["revision"]), apply=True)
        self.put("host_vars/web02.yml", "external: true\n")
        with self.assertRaises(FileExistsError):
            preview(self.root, self.args)
        self.assertTrue((self.root / "host_vars/web01.yml").exists())

    def test_failure_during_second_move_restores_sources_and_destinations(self):
        for name in ("a.yml", "b.yml"):
            self.put(name, name)
        original = Path.unlink

        def fail_second(path, *args, **kwargs):
            if path.name == "b.yml":
                raise OSError("fixture failure")
            return original(path, *args, **kwargs)

        with patch.object(Path, "unlink", fail_second), self.assertRaisesRegex(OSError, "fixture"):
            commit_files(
                self.root,
                {"x.yml": "a.yml", "y.yml": "b.yml"},
                {"a.yml": "a.yml", "x.yml": None, "b.yml": "b.yml", "y.yml": None},
                moves={"a.yml": "x.yml", "b.yml": "y.yml"},
            )
        for name in ("a.yml", "b.yml"):
            self.assertEqual((self.root / name).read_text(), name)
        self.assertFalse((self.root / "x.yml").exists())
        self.assertFalse((self.root / "y.yml").exists())
