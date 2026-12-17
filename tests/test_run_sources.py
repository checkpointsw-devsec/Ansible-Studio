from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from studio.execution.run_sources import RunSources, display_source
from studio.project.source_workspace import source_revision


class RunSourceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.book = self.root / "site.yml"
        self.original = "\ufeff- hosts: localhost\r\n  tasks:\r\n    - debug: {msg: first}\r\n"
        self.book.write_bytes(self.original.encode())

    def test_exact_bytes_and_current_diff_after_checkout_change_or_deletion(self):
        record = RunSources(self.root, self.book.name)
        first = source_revision(self.original)
        self.assertIn("unverified", record.reference(self.book.name)["sourceStatus"])
        record.observe(self.book.name, first)
        self.book.write_bytes(("# new checkout\r\n" + self.original.lstrip("\ufeff")).encode())
        saved = record.source(self.book.name, first)
        self.assertEqual(saved["text"], self.original)
        self.assertEqual(saved["currentState"], "changed")
        self.assertIn("+# new checkout", saved["diff"])
        self.assertEqual(record.reference(self.book.name)["sourceStatus"], "Read by Ansible")
        plan = record.plan()
        self.assertEqual(plan["changed"], [self.book.name])
        self.assertEqual(record.manifest(plan["paths"])[2], plan["fingerprint"])
        self.book.unlink()
        self.assertNotEqual(record.manifest(plan["paths"])[2], plan["fingerprint"])
        self.assertEqual(record.source(self.book.name, first)["currentState"], "deleted")

    def test_line_ending_only_comparison_and_oversized_diff(self):
        record = RunSources(self.root, self.book.name)
        revision = record.launch[self.book.name]
        self.book.write_bytes(self.original.replace("\r\n", "\n").encode())
        self.assertIn("line endings", record.source(self.book.name, revision)["note"])
        self.book.write_bytes(("#" + "x"*140000 + "\n" + self.original).encode())
        result = record.source(self.book.name, revision)
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["diff"]), 120000)

    def test_changed_during_run_keeps_versions_and_declines_unknown_bytes(self):
        record = RunSources(self.root, self.book.name)
        first = source_revision(self.original)
        record.observe(self.book.name, first)
        changed = "- hosts: all\n"
        self.book.write_bytes(changed.encode())
        second = source_revision(changed)
        record.observe(self.book.name, second)
        self.assertEqual(record.reference(self.book.name)["sourceRevisions"], [first, second])
        self.assertEqual(record.source(self.book.name, second)["text"], changed)
        unknown = "f"*64
        record.observe(self.book.name, unknown)
        with self.assertRaisesRegex(ValueError, "unavailable"):
            record.source(self.book.name, unknown)
        self.assertEqual(record.source(self.book.name, first)["text"], self.original)

    def test_protected_lines_scopes_newlines_and_changed_secrets(self):
        text = ("- hosts: all\r\n  tasks:\r\n    - name: private marker\r\n      debug: {msg: private}\r\n"
                "      no_log: '{{ hide }}'\r\n    - name: Failure\r\n      fail: {msg: visible}\r\n")
        shown, hidden = display_source("site.yml", text)
        self.assertTrue(hidden)
        self.assertNotIn("private", shown)
        self.assertEqual(shown.splitlines()[5:], text.splitlines()[5:])
        self.assertEqual(shown.count("\r\n"), text.count("\r\n"))
        self.book.write_bytes(text.encode())
        record = RunSources(self.root, self.book.name)
        self.book.write_text("api_token: anothersecret\n")
        saved = record.source(self.book.name, source_revision(text))
        self.assertIn("protected", saved["currentState"])
        self.assertFalse(saved["diff"])
        self.assertNotIn("anothersecret", str(saved))
        self.assertNotIn("private", str(saved))

    def test_rejects_protected_source_links_unobserved_revision_and_paths(self):
        (self.root / "vault.yml").write_text("value: hidden")
        (self.root / "credential.yml").write_text("client_secret: hidden")
        (self.root / "encrypted.yml").write_text("$ANSIBLE_VAULT;1.1")
        record = RunSources(self.root, self.book.name)
        self.assertEqual(set(record.launch), {self.book.name})
        for name in ["../other.yml", "vault.yml", ".git/config", "/etc/test.yml", "credential.yml"]:
            record.observe(name, "f"*64)
            with self.assertRaises(ValueError):
                record.source(name, "f"*64)
        self.assertEqual(record.reference("outside.yml")["sourceRevisions"], [])

    def test_source_redacts_actual_input_values_and_headers_across_saved_and_current_files(self):
        from studio.execution.failure_details import Redactor

        raw = "- debug: {msg: 'token that appeared here is sensitive-input'}\r\n# Bearer header-value\r\n"
        self.book.write_bytes(raw.encode())
        record = RunSources(self.root, self.book.name, Redactor({"api_token": "sensitive-input"}))
        revision = record.launch[self.book.name]
        self.book.write_bytes((raw + "# repeat sensitive-input on current branch\r\n").encode())
        shown = record.source(self.book.name, revision)
        self.assertTrue(shown["redacted"])
        self.assertEqual(shown["text"].count("\r\n"), 2)
        self.assertNotIn("sensitive-input", str(shown))
        self.assertNotIn("header-value", str(shown))
        self.assertIn("[protected]", shown["diff"])

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    def test_uncommitted_working_copy_has_its_own_revision_after_branch_switch(self):
        from studio.integrations.git_project import GitProject
        git = GitProject(self.root)
        git.git("init", "-b", "main")
        git.git("add", "site.yml")
        git.git("-c", "user.name=Studio", "-c", "user.email=studio@example.invalid", "commit", "-m", "Initial")
        original_commit = git.text("rev-parse", "HEAD")
        git.git("switch", "-c", "other")
        self.book.write_bytes(b"- hosts: other\n")
        git.git("add", "site.yml")
        git.git("-c", "user.name=Studio", "-c", "user.email=studio@example.invalid", "commit", "-m", "Other entry")
        git.git("switch", "main")
        uncommitted = self.original + "# saved but uncommitted\r\n"
        self.book.write_bytes(uncommitted.encode())
        record = RunSources(self.root, self.book.name)
        revision = record.launch[self.book.name]
        self.assertEqual(record.head, original_commit)
        record.observe(self.book.name, revision)
        # Discard only the synthetic edit in this disposable repository so Git can switch.
        git.git("restore", "site.yml")
        git.git("switch", "other")
        shown = record.source(self.book.name, revision)
        self.assertEqual(shown["text"], uncommitted)
        self.assertIn("+- hosts: other", shown["diff"])
        self.assertNotEqual(record.plan()["gitHead"], shown["gitHead"])

    def test_inherited_no_log_withholds_a_file_but_literal_no_log_preserves_other_tasks(self):
        record = RunSources(self.root, self.book.name)
        revision = record.launch[self.book.name]
        record.observe(self.book.name, revision)
        record.protect_event(self.book.name, 3)
        with self.assertRaisesRegex(ValueError, "no_log"):
            record.source(self.book.name, revision)
        self.assertFalse(record.reference(self.book.name)["sourceRevisions"])
        self.assertFalse(record.current(self.book.name)[1])
        plan = record.plan()
        self.assertFalse(plan["entryRevision"])
        fresh = RunSources(self.root, self.book.name)
        self.assertEqual(fresh.manifest(plan["paths"])[2], plan["fingerprint"])
        explicit = self.original + "      no_log: true\r\n    - debug: {msg: public}\r\n"
        self.book.write_bytes(explicit.encode())
        record = RunSources(self.root, self.book.name)
        record.protect_event(self.book.name, 3)
        self.assertIn("public", record.source(self.book.name, source_revision(explicit))["text"])

    def test_observed_include_can_displace_an_unused_baseline_within_budget(self):
        first = self.root / "a.yml"
        first.write_text("a: first\n")
        with patch("studio.execution.run_sources.MAX_FILES", 2):
            record = RunSources(self.root, self.book.name)
            newer = self.root / "z.yml"
            raw = "- debug: {msg: newer}\n"
            newer.write_bytes(raw.encode())
            record.observe(newer.name, source_revision(raw))
            self.assertIn("newer", record.source(newer.name, source_revision(raw))["text"])
            self.assertNotIn(first.name, record.launch)
            self.assertIn(self.book.name, record.launch)
            self.assertEqual(len(record.versions), 2)

    def test_discloses_truncation_if_the_same_file_changes_many_times(self):
        record = RunSources(self.root, self.book.name)
        for i in range(18):
            raw = "- debug: {msg: revision%d}\n" % i
            self.book.write_bytes(raw.encode())
            record.observe(self.book.name, source_revision(raw))
        result = record.reference(self.book.name)
        self.assertIn("first 16", result["sourceStatus"])
        self.assertEqual(len(result["sourceRevisions"]), 16)
        with self.assertRaises(ValueError):
            record.source(self.book.name, {})
        with self.assertRaises(ValueError):
            record.manifest([["invalid"]])

    def test_short_launch_budget_still_captures_the_files_actually_read(self):
        raw = "- debug: {msg: deferred}\n"
        (self.root / "deferred.yml").write_bytes(raw.encode())
        with patch("studio.execution.run_sources.PREPARE_SECONDS", 0):
            record = RunSources(self.root, self.book.name)
        self.assertEqual(list(record.launch), [self.book.name])
        revision = source_revision(raw)
        record.observe("deferred.yml", revision)
        self.assertEqual(record.source("deferred.yml", revision)["text"], raw)

    def test_limits_keep_entry_first(self):
        for name in ("a.yml", "b.yml"):
            (self.root / name).write_text("- hosts: all\n")
        with patch("studio.execution.run_sources.MAX_FILES", 1):
            record = RunSources(self.root, self.book.name)
        self.assertEqual(list(record.launch), [self.book.name])
        self.assertEqual(len(record.versions), 1)
