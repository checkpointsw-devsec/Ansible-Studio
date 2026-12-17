"""Integration checks with temporary project folders only."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from studio.server import Studio


class StudioTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        config = patch.dict(os.environ, ANSIBLE_EDITOR_CONFIG_DIR=str(self.root / "config"))
        config.start()
        self.addCleanup(config.stop)
        self.app = Studio(self.project)

    def test_import_survives_restart_and_forget_keeps_files(self):
        library = self.root / "imported"
        plugins = library / "plugins" / "modules"
        plugins.mkdir(parents=True)
        (library / "galaxy.yml").write_text("namespace: training\nname: blocks\nversion: 1.0.0\n")
        module = plugins / "notice.py"
        module.write_text("raise Exception('Never execute during import')\n")
        data = self.app.handle("add", {"path": str(library)})
        self.assertEqual(data["id"], "training.blocks")
        restarted = Studio(self.project)
        self.assertEqual(restarted.handle("detail", {"name": "training.blocks.notice"})["library"], data["id"])
        extra = plugins / "second.py"
        extra.write_text("DOCUMENTATION = 'module: second'\n")
        result = restarted.handle("refresh", {})
        self.assertIn("training.blocks.second", [m["name"] for m in result["modules"]])
        restarted.handle("refresh", {"forget": data["id"]})
        self.assertNotIn(data["id"], Studio(self.project).paths)
        self.assertTrue(extra.exists())
        self.assertTrue(module.exists())
        self.assertEqual(list(self.project.iterdir()), [])

    def test_requirements_revision_is_checked(self):
        initial = self.app.handle("requirements", {})
        entry = {"name": "check_point.mgmt", "version": ">=6.0.0"}
        request = {"revision": initial["revision"], "entries": [entry]}
        self.app.handle("declare", request)
        self.assertEqual(self.app.handle("requirements", {})["entries"], [entry])
        with self.assertRaises(FileExistsError):
            self.app.handle("declare", request)

    def test_inline_ssh_credentials(self):
        task = {"module": "community.crypto.openssh_keypair", "name": "Key",
                "args": {"path": "/tmp/example", "passphrase": "test-value"}}
        play = {"hosts": "test", "connection": "ssh", "tasks": [task]}
        request = {"path": "play.yml", "text": "", "plays": [play]}
        with self.assertRaisesRegex(ValueError, "credentials"):
            self.app.handle("render", request)
        task["args"]["passphrase"] = "{{ vault_passphrase }}"
        self.assertIn("vault_passphrase", self.app.handle("render", request)["text"])
        for key in ["ansible_ssh_pass", "ansible_become_pass", "ansible_pass", "ssh_key_passphrase"]:
            play["vars"] = {key: "test-value"}
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "credentials"):
                self.app.handle("render", request)
        self.assertFalse((self.project / "play.yml").exists())

    def test_multiplay_ssh_and_checkpoint(self):
        task = {"module": "ansible.builtin.shell",
                "args": {"executable": "/bin/bash", "cmd": "set -eu\nprintf 'sample'\n"}}
        plays = [
            {"hosts": "servers", "connection": "ssh", "tasks": [task]},
            {"hosts": "management", "connection": "httpapi",
             "vars": {"ansible_network_os": "check_point.mgmt.checkpoint"},
             "tasks": [{"module": "check_point.mgmt.cp_mgmt_package_facts", "args": {"name": "Standard"}}]},
        ]
        data = {"path": "two.yml", "text": "", "plays": plays, "original": None}
        preview = self.app.handle("render", data)
        self.assertFalse((self.project / data["path"]).exists())
        self.app.handle("save", data)
        opened = self.app.handle("open", {"path": data["path"]})
        self.assertEqual(opened["text"], preview["text"])
        self.assertEqual(opened["plays"][0]["tasks"][0]["args"], task["args"])
        self.assertEqual(opened["plays"][1]["vars"], plays[1]["vars"])


if __name__ == "__main__":
    unittest.main()
