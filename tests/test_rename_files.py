"""Exercise project-wide rename scans and transactions inside temporary folders."""
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.refactor.rename_files import commit_files, project_files


class RenameFilesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "project"
        self.root.mkdir()

    def put(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)
        return path

    def test_scans_playbooks_includes_roles_variables_and_templates(self):
        expected = {
            "site.yml": "\ufeff---\r\n- hosts: all\r\n",
            "tasks/nested.yaml": "- debug: {}\n",
            "roles/example/tasks/main.yml": "- debug: {}\n",
            "group_vars/web/config.YML": "key: value",
            "host_vars/site.yml": "",
            "templates/a.j2": "{{ key }}\r\n",
            "roles/example/templates/b.jinja": "{{ key }}",
            "templates/c.jinja2": "{{ key }}",
        }
        for name, value in expected.items():
            self.put(name, value)
        for name in (".git/a.yml", ".hidden.yml", ".venv/a.yaml", "venv/a.yml",
                     "node_modules/a.j2", "collections/ansible_collections/v/c/site.yml", "notes.txt"):
            self.put(name, "ignored")
        self.assertEqual(project_files(self.root), (expected, []))

    def test_skipped_file_diagnostics_are_redacted(self):
        bad = {
            "group_vars/all/vault.yml": "private-value",
            "inline.yml": "v: !vault |\n  private-value",
            "protected.yaml": "$ANSIBLE_VAULT;1.1;AES256\nprivate-value",
            "bad.jinja": b"private-value\xff",
            "binary.yml": "private-value\x00",
            "large.j2": "x" * (2 * 1024 * 1024 + 1),
        }
        for name, text in bad.items():
            self.put(name, text)
        files, skipped = project_files(self.root)
        self.assertFalse(files)
        self.assertEqual({row["path"] for row in skipped}, set(bad))
        self.assertTrue(all(set(row) == {"path", "reason"} and row["reason"] for row in skipped))
        self.assertNotIn("private-value", repr(skipped))

    def test_symbolic_links_and_linked_parents_never_cross_the_project(self):
        outside = self.root.parent / "outside.yml"
        outside.write_bytes(b"untouched")
        try:
            (self.root / "file.yml").symlink_to(outside)
            (self.root / "linked").symlink_to(self.root.parent, target_is_directory=True)
            (self.root / "broken.yml").symlink_to(self.root.parent / "missing.yml")
        except OSError:
            self.skipTest("Symbolic link creation is unavailable")
        files, skipped = project_files(self.root)
        self.assertEqual(files, {})
        self.assertEqual({r["path"] for r in skipped}, {"file.yml", "linked", "broken.yml"})
        for name in ("file.yml", "linked/outside.yml", "broken.yml"):
            with self.assertRaises(ValueError):
                commit_files(self.root, {name: "new"}, {name: None})
        self.assertEqual(outside.read_bytes(), b"untouched")

    @unittest.skipUnless(os.name == "nt", "Windows junctions only")
    def test_junction_directory_is_never_followed(self):
        import _winapi

        outside = self.root.parent / "other-project"
        outside.mkdir()
        (outside / "data.yml").write_bytes(b"untouched")
        try:
            _winapi.CreateJunction(str(outside), str(self.root / "linked"))
        except (AttributeError, OSError):
            self.skipTest("Junction creation is unavailable")
        files, skipped = project_files(self.root)
        self.assertEqual(files, {})
        self.assertEqual([r["path"] for r in skipped], ["linked"])
        with self.assertRaises(ValueError):
            commit_files(self.root, {"linked/data.yml": "new"}, {"linked/data.yml": "untouched"})
        self.assertEqual((outside / "data.yml").read_bytes(), b"untouched")

    def test_rollback_leaves_external_edits_and_still_restores_other_files(self):
        self.put("a.yml", "one")
        edited = self.put("b.yml", "two")
        self.put("c.yml", "three")
        originals = {"a.yml": "one", "b.yml": "two", "c.yml": "three"}
        replace = os.replace

        def edit_and_fail(source, target):
            if target.name == "c.yml":
                edited.write_bytes(b"external")
                raise OSError("test failure")
            replace(source, target)

        with patch("studio.refactor.rename_files.os.replace", side_effect=edit_and_fail):
            with self.assertRaisesRegex(OSError, "b.yml"):
                commit_files(self.root, dict.fromkeys(originals, "renamed"), originals)
        self.assertEqual(project_files(self.root), ({**originals, "b.yml": "external"}, []))

    def test_hardlinked_file_is_excluded(self):
        target = self.put("a.yml", "original")
        try:
            os.link(target, self.root.parent / "outside.yml")
        except OSError:
            self.skipTest("Hard links are unavailable")
        files, skipped = project_files(self.root)
        self.assertEqual(files, {})
        self.assertEqual(skipped[0]["path"], "a.yml")
        with self.assertRaises(ValueError):
            commit_files(self.root, {"a.yml": "new"}, {"a.yml": "original"})
        self.assertEqual(target.read_bytes(), b"original")

    def test_unsafe_names_and_collisions_are_rejected_before_writes(self):
        for name in ("../outside.yml", "group_vars/../vars.yml", "/outside.yml", r"C:\site.yml",
                     "site.yml:stream.yml", "CON.yml", "bad./file.yml", ".env.yml", "root//a.yaml",
                     "vars/vault.yml", "venv/test.yml", "file.py", "tasks/main.yml/"):
            with self.subTest(path=name), self.assertRaises(ValueError):
                commit_files(self.root, {name: "text"}, {name: None})
        for names in (("Main.yml", "main.yml"), ("a.yml", "a.yml/child.yml")):
            with self.assertRaises(ValueError):
                commit_files(self.root, dict.fromkeys(names, "text"), dict.fromkeys(names))
        with self.assertRaises(ValueError):
            commit_files(self.root, {"new.yml": "text"}, {})
        with self.assertRaises(ValueError):
            commit_files(self.root, {"new.yml": "!vault"}, {"new.yml": None})
        self.assertFalse(list(self.root.iterdir()))

    def test_update_and_create_preserve_bytes_and_permissions(self):
        before = "\ufeffold: value\r\n"
        path = self.put("vars/input.yml", before)
        path.chmod(0o640)
        mode = stat.S_IMODE(path.stat().st_mode)
        after = {"vars/input.yml": "\ufeffnew: value\r\n", "a/b/task.j2": "{{ new }}\r\n"}
        commit_files(self.root, after, {"vars/input.yml": before, "a/b/task.j2": None})
        self.assertEqual(project_files(self.root), (after, []))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)

    def test_stale_changed_deleted_or_new_file_blocks_the_whole_transaction(self):
        first = self.put("one.yml", "first")
        self.put("two.yml", "external")
        for name, previous in (("two.yml", "old"), ("two.yml", None), ("gone.yml", "old")):
            with self.assertRaises(FileExistsError):
                commit_files(self.root, {"one.yml": "modified", name: "new"},
                             {"one.yml": "first", name: previous})
            self.assertEqual(first.read_bytes(), b"first")

    def test_concurrent_edit_after_preflight_is_preserved(self):
        target = self.put("a.yml", "old")
        temporary = tempfile.NamedTemporaryFile

        def concurrent_edit(**kwargs):
            target.write_bytes(b"external")
            return temporary(**kwargs)

        with patch("studio.refactor.rename_files.tempfile.NamedTemporaryFile", side_effect=concurrent_edit):
            with self.assertRaises(FileExistsError):
                commit_files(self.root, {"a.yml": "new"}, {"a.yml": "old"})
        self.assertEqual(target.read_bytes(), b"external")
        self.assertEqual(list(self.root.iterdir()), [target])

    def test_failed_replace_restores_updates_and_removes_new_files(self):
        self.put("a.yml", "one")
        self.put("b.yml", "two")
        originals = {"a.yml": "one", "created.yml": None, "b.yml": "two"}
        replace = os.replace

        def fail_second(source, target):
            if target.name == "b.yml":
                raise OSError("test failure")
            replace(source, target)

        with patch("studio.refactor.rename_files.os.replace", side_effect=fail_second):
            with self.assertRaisesRegex(OSError, "test failure"):
                commit_files(self.root, dict.fromkeys(originals, "new"), originals)
        self.assertEqual(project_files(self.root), ({"a.yml": "one", "b.yml": "two"}, []))
        self.assertEqual({p.name for p in self.root.iterdir()}, {"a.yml", "b.yml"})


if __name__ == "__main__":
    unittest.main()
