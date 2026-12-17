from pathlib import Path
import shutil
import tempfile
import unittest

from studio.integrations.git_project import GitProject, display_diff, remote_url


@unittest.skipUnless(shutil.which("git"), "Requires Git")
class GitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        self.root.mkdir()
        self.git = GitProject(self.root)
        self.git.git("init", "-b", "main")
        self.git.git("config", "user.name", "Studio Test")
        self.git.git("config", "user.email", "studio@example.invalid")
        (self.root / "site.yml").write_text("- hosts: localhost\n", encoding="utf-8")
        self.git.git("add", "--", "site.yml")
        self.git.git("commit", "-m", "Initial fixture")

    def change(self, op, **kwargs):
        return self.git.action(dict(head=self.git.text("rev-parse", "HEAD"), operation=op, **kwargs))

    def test_compare_stage_commit_fetch_and_push_to_temporary_remote(self):
        remote = self.root.parent / "remote.git"
        self.git.git("init", "--bare", str(remote))
        self.git.git("remote", "add", "origin", str(remote))
        self.change("branch", branch="feature")
        (self.root / "tasks").mkdir()
        (self.root / "tasks/shared.yml").write_text("- debug: {msg: ok}\n", encoding="utf-8")
        (self.root / "site.yml").write_text(
            "- hosts: localhost\n  tasks:\n    - import_tasks: tasks/shared.yml\n", encoding="utf-8"
        )
        names = ["site.yml", "tasks/shared.yml"]
        self.assertEqual(self.git.changes({"mode": "working"})["files"], names)
        self.assertIn("+", self.git.changes({"path": "tasks/shared.yml"})["diff"])
        self.change("stage", paths=names)
        preview = self.git.staged()
        self.assertEqual(preview["paths"], names)
        self.change("commit", message="Share tasks", revision=preview["revision"])
        self.assertEqual(self.git.changes({"mode": "branch", "base": "main"})["files"], names)
        self.change("push", remote="origin")
        self.change("fetch", remote="origin")
        self.assertEqual(self.git.state()["upstream"], "origin/feature")
        self.assertIn("debug", self.git.revision_source("HEAD", "tasks/shared.yml")["text"])
        self.change("switch", branch="main")

    def test_initial_working_diff_includes_staged_content(self):
        directory = self.root.parent / "new-project"
        directory.mkdir()
        repo = GitProject(directory)
        repo.git("init", "-b", "main")
        (directory / "first.yml").write_text("- hosts: all\n")
        repo.git("add", "--", "first.yml")
        comparison = repo.changes({"mode": "working", "path": "first.yml"})
        self.assertEqual(comparison["files"], ["first.yml"])
        self.assertIn("+- hosts: all", comparison["diff"])

    def test_nested_checkout_and_stale_or_outside_stage(self):
        (self.root / "sub").mkdir()
        (self.root / "sub/play.yml").write_text("- hosts: all\n", encoding="utf-8")
        sub = GitProject(self.root / "sub")
        self.assertEqual(sub.state()["files"][0]["path"], "play.yml")
        self.git.git("add", "--", "sub/play.yml")
        preview = self.git.staged()
        (self.root / "site.yml").write_text("- hosts: web\n", encoding="utf-8")
        self.git.git("add", "--", "site.yml")
        with self.assertRaises(FileExistsError):
            self.change("commit", message="stale", revision=preview["revision"])
        with self.assertRaisesRegex(ValueError, "outside"):
            sub.staged()
        self.git.git("commit", "-m", "Record project fixture")
        self.assertEqual(
            sub.revision_source("HEAD", "sub/play.yml", repository_path=True)["path"], "play.yml"
        )
        with self.assertRaisesRegex(ValueError, "root"):
            sub.revision_source("HEAD", "site.yml", repository_path=True)
        self.assertEqual(display_diff("vars.yml", "+password: example"), "Protected file. Contents withheld.")
        with self.assertRaises(ValueError):
            remote_url("ext::invalid")
