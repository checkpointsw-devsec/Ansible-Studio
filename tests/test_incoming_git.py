from pathlib import Path
import shutil
import tempfile
import subprocess
from unittest.mock import patch
import unittest

from studio.integrations.git_project import GitProject
from studio.integrations.incoming_git import IncomingGit


@unittest.skipUnless(shutil.which("git"), "Requires Git")
class IncomingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.root, self.peer = base / "checkout", base / "teammate"
        self.root.mkdir()
        self.git = GitProject(self.root)
        self.git.git("init", "-b", "main")
        self.git.git("config", "user.name", "Editor")
        self.git.git("config", "user.email", "editor@example.invalid")
        self.file = "tasks/shared.yml"
        self.write(self.root, self.file, "- debug: {msg: base}\n")
        self.write(self.root, "site.yml", "- hosts: all\n")
        self.commit(self.git, "Common starting point")
        self.base = self.git.commit_id("HEAD")
        remote = base / "upstream.git"
        self.git.git("init", "--bare", "-b", "main", str(remote))
        self.git.git("remote", "add", "origin", str(remote))
        self.git.git("push", "-u", "origin", "main")
        self.git.git("clone", str(remote), str(self.peer))
        self.teammate = GitProject(self.peer)
        self.teammate.git("config", "user.name", "Teammate")
        self.teammate.git("config", "user.email", "peer@example.invalid")
        self.sync = IncomingGit(self.root)

    def write(self, folder, path, text):
        output = folder / path
        output.parent.mkdir(exist_ok=True, parents=True)
        output.write_bytes(text.encode())

    def commit(self, repo, message):
        repo.git("add", "-A")
        repo.git("commit", "-m", message)

    def incoming(self, text="incoming", path=None):
        self.write(self.peer, path or self.file, "- debug: {msg: " + text + "}\n")
        self.commit(self.teammate, "Shared " + text)
        self.teammate.git("push", "origin", "main")
        self.git.git("fetch", "origin")
        return self.teammate.commit_id("HEAD")

    def diverge(self):
        self.write(self.root, self.file, "- debug: {msg: ours}\n")
        self.commit(self.git, "Local edit")
        self.incoming()
        return self.sync.handle({})

    def test_fast_forward_preview_guards_and_disjoint_draft(self):
        new = self.incoming()
        p = self.sync.handle(dict(drafts=[self.file]))
        self.assertEqual(p["relation"], "fast-forward")
        self.assertEqual([x["sha"] for x in p["incoming"]], [new])
        self.assertEqual(p["incoming"][0]["author"], "Teammate")
        self.assertRegex(p["incoming"][0]["date"], r"^\d{4}-\d{2}-\d{2}T")
        self.assertTrue(any("draft" in s for s in p["blockers"]))
        self.assertIn("+", self.sync.handle(dict(operation="compare", id=p["id"], path=self.file))["incoming"])
        with self.assertRaisesRegex(FileExistsError, "draft"):
            self.sync.handle(dict(operation="apply", id=p["id"], drafts=[self.file]))
        self.write(self.root, "scratch.txt", "untouched")
        out = self.sync.handle(dict(operation="apply", id=p["id"], drafts=["site.yml"]))
        self.assertEqual(out, dict(head=new, changed=[self.file], removed=[]))
        self.assertEqual((self.root / "scratch.txt").read_text(), "untouched")
        self.assertEqual(self.git.commit_id("HEAD"), new)
        self.assertEqual(self.sync.handle({})["relation"], "current")

    def test_conflict_compare_defer_custom_resolution_and_merge_parents(self):
        p = self.diverge()
        ours = self.git.commit_id("HEAD")
        self.assertEqual(p["relation"], "diverged")
        self.assertEqual(p["conflicts"], [self.file])
        self.assertTrue(any("CONFLICT" in m for m in p["messages"]))
        versions = self.sync.handle(dict(operation="compare", id=p["id"], path=self.file))["versions"]
        for key, word in (("ours", "ours"), ("theirs", "incoming"), ("base", "base"), ("merged", "<<<<<<<")):
            self.assertIn(word, versions[key]["text"])
        self.assertEqual(self.git.text("status", "--porcelain"), "")
        self.sync.handle(dict(operation="defer", id=p["id"]))
        self.assertEqual(self.git.commit_id("HEAD"), ours)
        p = self.sync.handle({})
        with self.assertRaisesRegex(ValueError, "every conflicting"):
            self.sync.handle(dict(operation="apply", id=p["id"]))
        result = self.sync.handle(dict(operation="apply", id=p["id"], message="Reviewed shared task",
                                       resolutions={self.file: {"choice": "custom", "text": "- debug: {msg: reviewed}\n"}}))
        self.assertEqual(self.git.text("log", "-1", "--format=%P").split(), [ours, p["source"]])
        self.assertEqual(self.git.text("log", "-1", "--format=%s"), "Reviewed shared task")
        self.assertEqual(result["changed"], [self.file])
        self.assertIn("reviewed", (self.root / self.file).read_text())
        self.assertEqual(self.git.text("status", "--porcelain"), "")
        self.assertEqual(self.git.text("worktree", "list", "--porcelain").count("worktree "), 1)

    def test_staged_untracked_and_ref_races_leave_checkout_untouched(self):
        self.incoming(path="roles/shared/tasks/main.yml")
        p = self.sync.handle({})
        self.write(self.root, "roles/shared/tasks/main.yml", "local untracked")
        with self.assertRaisesRegex(FileExistsError, "untracked"):
            self.sync.handle(dict(operation="apply", id=p["id"]))
        self.assertEqual((self.root / "roles/shared/tasks/main.yml").read_text(), "local untracked")
        (self.root / "roles/shared/tasks/main.yml").unlink()
        self.write(self.root, "site.yml", "- hosts: edited\n")
        self.git.git("add", "site.yml")
        stamp = self.git.staged()
        with self.assertRaisesRegex(FileExistsError, "tracked change"):
            self.sync.handle(dict(operation="apply", id=p["id"]))
        self.assertEqual(self.git.staged(), stamp)
        self.incoming("newer")
        with self.assertRaisesRegex(FileExistsError, "changed"):
            self.sync.handle(dict(operation="apply", id=p["id"]))
        self.assertEqual(self.git.commit_id("HEAD"), self.base)

    def test_more_ignored_overlap_and_deleted_resolution(self):
        ignored = "cache/derived.yml"
        self.incoming(path=ignored)
        (self.root / ".git/info/exclude").write_text("cache/\n")
        self.write(self.root, ignored, "keep ignored file\n")
        view = self.sync.handle({})
        self.assertTrue(any("ignored" in b and "cache" in b for b in view["blockers"]))
        with self.assertRaisesRegex(FileExistsError, "ignored"):
            self.sync.handle(dict(id=view["id"], operation="apply"))
        self.assertEqual((self.root / ignored).read_text(), "keep ignored file\n")
        (self.root / ignored).unlink()
        self.sync.handle(dict(id=view["id"], operation="apply"))
        self.write(self.root, self.file, "- debug: {msg: local}\n")
        self.commit(self.git, "Changed locally")
        self.teammate.git("rm", "--", self.file)
        self.commit(self.teammate, "Deleted shared task")
        self.teammate.git("push", "origin", "main")
        self.git.git("fetch", "origin")
        view = self.sync.handle({})
        compared = self.sync.handle(dict(operation="compare", id=view["id"], path=self.file))
        self.assertEqual(compared["versions"]["theirs"]["state"], "absent")
        applied = self.sync.handle(dict(operation="apply", id=view["id"], resolutions={self.file: {"choice": "theirs"}}))
        self.assertEqual(applied["removed"], [self.file])
        self.assertFalse((self.root / self.file).exists())

    def test_more_keep_two_sides_and_mask_protected_source(self):
        self.write(self.root, self.file, "- debug: {msg: local}\n")
        self.write(self.root, "site.yml", "- hosts: local\n")
        self.commit(self.git, "Local edits")
        self.write(self.peer, self.file, "- debug: {msg: peer}\n")
        self.write(self.peer, "site.yml", "- hosts: peer\n  vars:\n    api_token: fixture-value\n")
        self.commit(self.teammate, "Incoming edits")
        self.teammate.git("push", "origin", "main")
        self.git.git("fetch", "origin")
        view = self.sync.handle({})
        p = self.sync.handle(dict(operation="compare", id=view["id"], path="site.yml"))
        self.assertFalse(p["editable"])
        self.assertNotIn("fixture-value", str(p))
        self.sync.handle(dict(operation="apply", id=view["id"], resolutions={
            "site.yml": {"choice":"ours"}, self.file: {"choice":"theirs"}}))
        self.assertIn("local", (self.root / "site.yml").read_text())
        self.assertIn("peer", (self.root / self.file).read_text())
        self.assertEqual(self.git.text("status", "--porcelain"), "")

    def test_more_nested_project_uses_repo_paths_and_checks_branch_identity(self):
        self.write(self.peer, "site.yml", "- hosts: new\n")
        self.incoming()
        self.sync = IncomingGit(self.root / "tasks")
        preview = self.sync.handle(dict(drafts=["shared.yml"]))
        self.assertEqual({f["path"] for f in preview["files"]}, {"site.yml", self.file})
        self.assertTrue(any("draft" in s for s in preview["blockers"]))
        self.git.git("switch", "-c", "another")
        self.git.git("branch", "--set-upstream-to=origin/main", "another")
        self.git.action(dict(operation="fetch", remote="origin", head="outdated"))
        with self.assertRaisesRegex(FileExistsError, "changed"):
            self.sync.handle(dict(operation="apply", id=preview["id"]))
        self.git.git("switch", "main")
        result = self.sync.handle(dict(operation="apply", id=preview["id"]))
        self.assertEqual(result["changed"], ["shared.yml"])
        self.assertEqual((self.root / "site.yml").read_text().strip(), "- hosts: new")

    def test_older_git_preview_retains_merge_markers_without_touching_checkout(self):
        self.diverge()
        original = GitProject.git
        def older(repo, *args, **kwargs):
            if args[0] == "merge-tree":
                return subprocess.CompletedProcess(args, 129, b"", b"unknown option")
            return original(repo, *args, **kwargs)
        with patch.object(GitProject, "git", new=older):
            view = self.sync.handle({})
        self.assertEqual(view["conflicts"], [self.file])
        result = self.sync.handle(dict(operation="compare", id=view["id"], path=self.file))
        self.assertIn("<<<<<<<", result["versions"]["merged"]["text"])
        self.assertEqual(self.git.text("status", "--porcelain"), "")

    def test_edited_resolution_preserves_repository_crlf(self):
        self.write(self.root, ".gitattributes", self.file + " -text\n")
        self.write(self.root, self.file, "- debug: {msg: base}\r\n")
        self.commit(self.git, "Keep source line endings")
        self.git.git("push", "origin", "main")
        self.teammate.git("pull", "--ff-only")
        self.write(self.root, self.file, "- debug: {msg: local}\r\n")
        self.commit(self.git, "Local CRLF edit")
        self.write(self.peer, self.file, "- debug: {msg: peer}\r\n")
        self.commit(self.teammate, "Incoming CRLF edit")
        self.teammate.git("push", "origin", "main")
        self.git.git("fetch", "origin")
        view = self.sync.handle({})
        self.sync.handle(dict(operation="apply", id=view["id"], resolutions={
            self.file: {"choice": "custom", "text": "- debug: {msg: merged}\n# retained\n"}}))
        self.assertEqual(self.git.git("cat-file", "blob", "HEAD:" + self.file).stdout,
                         b"- debug: {msg: merged}\r\n# retained\r\n")

    def test_auto_merge_and_failing_commit_hook(self):
        self.write(self.root, "site.yml", "- hosts: local\n")
        self.commit(self.git, "Local hosts")
        self.incoming()
        p = self.sync.handle({})
        self.assertEqual(p["relation"], "diverged")
        self.assertFalse(p["conflicts"])
        original = self.git.commit_id("HEAD")
        hooks = self.root.parent / "hooks"
        hooks.mkdir()
        hook = hooks / "pre-commit"
        hook.write_bytes(b"#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.git.git("config", "core.hooksPath", str(hooks))
        with self.assertRaises(ValueError):
            self.sync.handle(dict(operation="apply", id=p["id"]))
        self.assertEqual(self.git.commit_id("HEAD"), original)
        self.assertEqual(self.git.text("status", "--porcelain"), "")
        hook.unlink()
        self.sync.handle(dict(operation="apply", id=p["id"]))
        self.assertIn("local", (self.root / "site.yml").read_text())
        self.assertIn("incoming", (self.root / self.file).read_text())
