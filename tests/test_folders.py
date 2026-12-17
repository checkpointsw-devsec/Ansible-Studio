"""Folder picker and cross-tab isolation with local temporary projects."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from studio.server import ProjectSessions


class FolderSelectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        config = patch.dict(os.environ, ANSIBLE_EDITOR_CONFIG_DIR=str(base / "config"))
        config.start()
        self.addCleanup(config.stop)
        self.root = base / "projects"
        self.first = self.root / "Lab A"
        self.second = self.root / "Lab B"
        for project in [self.first, self.second]:
            project.mkdir(parents=True)
            (project / "play.yml").write_text(
                "- name: " + project.name + "\n  hosts: all\n  tasks: []\n", encoding="utf-8")
        self.sessions = ProjectSessions(self.first)

    @unittest.skipUnless(os.name == "nt", "Windows native folder picker")
    def test_browse_launches_the_bundled_picker(self):
        (self.root / "tkinter.py").write_text(
            "from unittest.mock import Mock\nTk = Mock\nfiledialog = Mock()\n"
            f"filedialog.askdirectory.return_value = {str(self.second)!r}\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, PYTHONPATH=str(self.root)):
            selected = self.sessions.handle("", "browse", {"kind": "project"})
        self.assertEqual(selected, {"path": str(self.second)})

    def test_folder_navigation_lists_only_directories(self):
        (self.root / ".internal").mkdir()
        (self.root / "notes.txt").write_text("notes", encoding="utf-8")
        initial = self.sessions.handle("", "folders", {})
        self.assertTrue(initial["current"])
        self.assertEqual(initial["yaml_files"], 1)
        up = self.sessions.handle("", "folders", {"path": initial["parent"]})
        self.assertEqual(up["folders"], ["Lab A", "Lab B"])
        selected = self.sessions.handle("", "folders", {"base": up["path"], "path": "Lab B"})
        self.assertEqual(selected["path"], str(self.second))
        self.assertFalse(selected["current"])
        self.assertEqual(self.sessions.handle("", "start", {})["project"], "Lab A")

    def test_cannot_switch_to_an_invalid_folder(self):
        for target in ["", " ", "missing", "play.yml"]:
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.sessions.handle("", "open-folder", {"path": target})
        self.assertEqual(self.sessions.paths, {"": self.first})
        with self.assertRaisesRegex(ValueError, "Unknown project"):
            self.sessions.handle("expired", "save", {})

    def test_separate_tabs_edit_identically_named_files_safely(self):
        original = (self.first / "play.yml").read_bytes()
        left = self.sessions.handle("", "open", {"path": "play.yml"})
        request = {"path": '"' + str(self.second) + '"'}
        second_id = self.sessions.handle("", "open-folder", request)["id"]
        self.assertTrue(second_id)
        self.assertEqual(self.sessions.handle("", "open-folder", request)["id"], second_id)
        right = self.sessions.handle(second_id, "open", {"path": "play.yml"})
        self.assertEqual(right["plays"][0]["name"], "Lab B")
        self.assertEqual(left["plays"][0]["name"], "Lab A")
        right["plays"][0]["name"] = "Updated in tab B"
        self.sessions.handle(second_id, "save", {
            "path": "play.yml", "original": right["text"], "text": right["text"], "plays": right["plays"]})
        self.assertEqual(original, (self.first / "play.yml").read_bytes())
        self.assertIn("Updated in tab B", (self.second / "play.yml").read_text(encoding="utf-8"))
        self.assertIn(str(self.first), self.sessions.handle(second_id, "start", {})["recent"])
        self.assertEqual(self.sessions.handle(second_id, "open-folder", {"path": str(self.first)})["id"], "")

    def test_empty_project_is_available_without_creating_files(self):
        empty = self.root / "new"
        empty.mkdir()
        key = self.sessions.handle("", "open-folder", {"path": str(empty)})["id"]
        self.assertEqual(self.sessions.handle(key, "start", {})["files"], [])
        self.assertFalse(list(empty.iterdir()))


if __name__ == "__main__":
    unittest.main()
