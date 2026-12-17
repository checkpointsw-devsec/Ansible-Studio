"""File operations behind the project sidebar."""
import os
import stat
import tempfile
import unittest
from pathlib import Path

from studio.project.explorer import ProjectExplorer


class ExplorerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.explorer = ProjectExplorer(self.root)

    def test_listing_includes_empty_folders_and_ordinary_file_names(self):
        for name in ("tasks", "empty", ".git", "node_modules"):
            (self.root / name).mkdir()
        for name in ("site.yml", "README.md", "vault.yml"):
            (self.root / name).touch()
        self.assertEqual(self.explorer.children("")["entries"], [
            {"name": "empty", "kind": "folder"}, {"name": "tasks", "kind": "folder"},
            {"name": "README.md", "kind": "other"}, {"name": "site.yml", "kind": "source"},
        ])
        self.assertEqual(self.explorer.children("empty"), {"entries": []})

    def test_creates_files_in_new_directories_and_never_replaces(self):
        self.explorer.create("roles/demo/tasks", "folder")
        name = "roles/demo/tasks/main.yml"
        self.explorer.create(name, "tasks")
        self.assertEqual((self.root / name).read_text(), "[]\n")
        with self.assertRaises(FileExistsError):
            self.explorer.create(name, "playbook")
        for path, kind in [("../outside.yml", "yaml"), ("/tmp/a", "folder"),
                           ("templates/a.yml", "template"), ("site.j2", "playbook"),
                           (".git/refs/main", "folder"), ("vault.yml", "yaml")]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.explorer.create(path, kind)

    def test_remove_compares_revision_and_undo_preserves_bytes_and_permissions(self):
        name = "tasks.yml"
        path = self.root / name
        raw = b"\xef\xbb\xbf# task list\r\n[]\r\n"
        path.write_bytes(raw)
        path.chmod(0o640)
        mode = stat.S_IMODE(path.stat().st_mode)
        original = self.explorer.preview(name)
        path.write_text("- debug: {}\n")
        with self.assertRaises(FileExistsError):
            self.explorer.remove(name, original["revision"])
        path.write_bytes(raw)
        removed = self.explorer.remove(name, original["revision"])
        self.assertFalse(path.exists())
        path.write_text("replacement")
        with self.assertRaises(FileExistsError):
            self.explorer.restore(removed["undo"])
        self.assertEqual(path.read_text(), "replacement")
        path.unlink()
        self.explorer.restore(removed["undo"])
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
        with self.assertRaises(ValueError):
            self.explorer.restore(removed["undo"])

    def test_protected_and_unmanaged_files_cannot_be_removed(self):
        for name, text in [("secret.yml", "$ANSIBLE_VAULT;1.1;AES256"), ("notes.txt", "notes")]:
            (self.root / name).write_text(text)
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.explorer.preview(name)
            with self.assertRaises(ValueError):
                self.explorer.remove(name, "")
            self.assertTrue((self.root / name).is_file())

    def test_directory_links_are_neither_listed_nor_followed(self):
        with tempfile.TemporaryDirectory() as external:
            try:
                os.symlink(external, self.root / "linked", target_is_directory=True)
            except OSError:
                self.skipTest("Symbolic link creation is unavailable")
            self.assertEqual(self.explorer.children("")["entries"], [])
            with self.assertRaises(ValueError):
                self.explorer.children("linked")
            with self.assertRaises(ValueError):
                self.explorer.create("linked/site.yml", "playbook")
            self.assertFalse((Path(external) / "site.yml").exists())
