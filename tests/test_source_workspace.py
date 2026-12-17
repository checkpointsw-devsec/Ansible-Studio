from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from studio.project.source_workspace import compare_source, new_source, read_source, save_sources, source_revision, workspace_index


class WorkspaceNavigationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def put(self, name, text):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))

    def test_shared_tasks_roles_handlers_templates_and_unresolved_links(self):
        self.put("site.yml", "- import_playbook: plays/a.yml\n- import_playbook: plays/b.yml\n")
        self.put(
            "plays/a.yml", "- hosts: all\n  roles: [web]\n  tasks:\n    - import_tasks: ../tasks/shared.yml\n"
        )
        self.put("plays/b.yml", "- hosts: all\n  tasks:\n    - include_tasks: ../tasks/shared.yml\n")
        self.put(
            "tasks/shared.yml",
            "- name: Report\n  debug: {msg: ok}\n- include_tasks: '{{ mode }}.yml'\n- import_tasks: missing.yml\n",
        )
        self.put(
            "roles/web/tasks/main.yml",
            "- name: Configure\n  template: {src: site.j2, dest: /tmp/test}\n  notify: Restart\n",
        )
        self.put("roles/web/handlers/main.yml", "- name: Restart\n  debug: {msg: ok}\n")
        self.put("roles/web/templates/site.j2", "{{ value }}\n")
        result = workspace_index(self.root)
        links = result["links"]
        callers = {e["source"] for e in links if e.get("target") == "tasks/shared.yml"}
        self.assertEqual(callers, {"plays/a.yml", "plays/b.yml"})
        for target in (
            "plays/a.yml",
            "roles/web/tasks/main.yml",
            "roles/web/handlers/main.yml",
            "roles/web/templates/site.j2",
        ):
            self.assertTrue(any(e.get("target") == target for e in links), target)
        self.assertEqual(
            {e["status"] for e in links if e["source"] == "tasks/shared.yml"}, {"runtime", "missing"}
        )
        self.assertTrue(any(s["name"] == "Report" and s["line"] == 1 for s in result["symbols"]))

    def test_source_bundle_preview_conflict_and_nested_file_creation(self):
        self.put("a.yml", "- hosts: all\n")
        original = {"a.yml": "- hosts: all\n", "tasks/nested/shared.yml": None}
        changes = {
            "a.yml": "- hosts: all\n  tasks:\n    - import_tasks: tasks/nested/shared.yml\n",
            "tasks/nested/shared.yml": "# keep comment\n- debug: {msg: ok}\n",
        }
        new_source(self.root, "tasks/nested/shared.yml")
        review = save_sources(self.root, changes, original)
        self.assertIn("+    - import_tasks:", review["diffs"]["a.yml"])
        self.assertFalse((self.root / "tasks").exists())
        self.put("a.yml", "- hosts: other\n")
        with self.assertRaises(FileExistsError):
            save_sources(self.root, changes, original, save=True)
        self.assertFalse((self.root / "tasks").exists())
        original["a.yml"] = "- hosts: other\n"
        save_sources(self.root, changes, original, save=True)
        self.assertEqual(
            read_source(self.root, "tasks/nested/shared.yml")["text"], changes["tasks/nested/shared.yml"]
        )

    def test_shared_baselines_distinguish_new_empty_crlf_and_unicode_sources(self):
        initial = "\ufeff# Grüße\r\n"
        self.put("existing.j2", initial)
        changes = {"empty.j2": "", "existing.j2": initial + "{{ name }}\r\n"}
        revisions = {"empty.j2": None, "existing.j2": source_revision(initial)}
        result = save_sources(self.root, changes, revisions=revisions)
        self.assertIn("+{{ name }}", result["diffs"]["existing.j2"])
        self.put("empty.j2", "")
        with self.assertRaisesRegex(FileExistsError, "empty.j2"):
            save_sources(self.root, changes, revisions=revisions, save=True)
        self.assertEqual(read_source(self.root, "existing.j2")["text"], initial)
        revisions["empty.j2"] = source_revision("")
        save_sources(self.root, changes, revisions=revisions, save=True)
        self.assertEqual(read_source(self.root, "existing.j2")["text"], changes["existing.j2"])

    def test_compare_form_after_raw_draft_began(self):
        self.put("vars/labels.yml", "label: external\n")
        result = compare_source(self.root, "vars/labels.yml", "label: first\n", "label: raw\n",
                                basis="label: first form\n", form="label: second form\n")
        self.assertIn("+label: second form", result["formDiff"])
        self.assertIn("-label: first form", result["formDiff"])
        self.assertIn("+label: external", result["diskDiff"])
        self.assertIn("+label: raw", result["draftDiff"])

    def test_links_and_protected_content_stay_within_the_project(self):
        self.put("vars/vault.yml", "$ANSIBLE_VAULT;1.1;AES256\n")
        self.put("vars/local.yml", "password: fixture-only\n")
        self.put("bad.yml", "- hosts: all\n  hosts: local\n")
        index = workspace_index(self.root)
        self.assertEqual(index["files"], ["bad.yml"])
        self.assertEqual(index["problems"][0]["line"], 2)
        self.assertEqual(read_source(self.root, "bad.yml")["text"], "- hosts: all\n  hosts: local\n")
        for name in ("../bad.yml", ".git/config.yml", "vars/vault.yml", "vars/local.yml"):
            with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                read_source(self.root, name)
