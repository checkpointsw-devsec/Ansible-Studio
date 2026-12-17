from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from studio.project.source_workspace import source_revision, workspace_index
from studio.refactor.file_move import move_file


class FileMoveTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    def text(self, name):
        return (self.root / name).read_bytes().decode()

    def move(self, old, new, **options):
        request = {"from": old, "to": new, **options}
        review = move_file(self.root, request)
        self.assertFalse(review["blocked"], review["blocked"])
        move_file(self.root, {**request, "revision": review["revision"], "reviewedManual": True}, apply=True)
        return review

    def test_incoming_and_outgoing_paths_keep_comments_bom_line_endings_and_mode(self):
        old, new = "tasks/shared.yml", "roles/app/tasks/util/renamed.yml"
        entry = "\ufeff- hosts: localhost\r\n  tasks:\r\n    - import_tasks: 'tasks/shared.yml'  # keep\r\n"
        self.put("site.yml", entry)
        self.put("nested/other.yml", "- hosts: all\n  tasks:\n    - block:\n        - include_tasks: {file: ../tasks/shared.yml}\n")
        original = self.put(old, "# A comment\r\n- import_tasks: child.yml\r\n- debug: {msg: 'tasks/shared.yml'}\r\n")
        self.put("tasks/child.yml", "- debug: {msg: child}\n")
        original.chmod(0o640)
        mode = original.stat().st_mode
        plan = self.move(old, new)
        self.assertFalse(original.exists())
        self.assertEqual(self.text("site.yml"), entry.replace("'tasks/shared.yml'", "'" + new + "'"))
        self.assertIn("../roles/app/tasks/util/renamed.yml", self.text("nested/other.yml"))
        self.assertIn("../../../../tasks/child.yml", self.text(new))
        self.assertIn("msg: 'tasks/shared.yml'", self.text(new))
        self.assertEqual((self.root / new).stat().st_mode, mode)
        self.assertEqual(len(plan["references"]), 3)
        links = workspace_index(self.root)["links"]
        self.assertFalse([link for link in links if link["status"] == "missing"])

    def test_draft_only_and_removed_disk_reference_save_only_relevant_edits(self):
        old, new = "tasks/a.yml", "tasks/b.yml"
        self.put(old, "- debug: {msg: original}\n")
        original = "- hosts: all\n  tasks:\n    - include_tasks: tasks/a.yml\n"
        blank = "- hosts: all\n  tasks: []\n"
        self.put("old-caller.yml", original)
        self.put("new-caller.yml", blank)
        self.put("unrelated.j2", "saved")
        workspace = {"changes": {"old-caller.yml": blank, "new-caller.yml": original,
                                  "unrelated.j2": "unsaved", "companion.j2": "linked"},
                     "revisions": {"old-caller.yml": source_revision(original), "new-caller.yml": source_revision(blank),
                                   "unrelated.j2": source_revision("saved"), "companion.j2": None},
                     "groups": [["new-caller.yml", "companion.j2"]]}
        plan = self.move(old,new,workspace=workspace)
        self.assertEqual(plan["savedDrafts"], ["companion.j2", "new-caller.yml", "old-caller.yml"])
        self.assertEqual(self.text("old-caller.yml"), blank)
        self.assertEqual(self.text("new-caller.yml"), original.replace(old,new))
        self.assertEqual(self.text("unrelated.j2"), "saved")
        self.assertEqual(self.text("companion.j2"), "linked")
        self.assertTrue(any(row.get("diskOnly") for row in plan["references"]))

    def test_recomputes_new_callers_and_refuses_unreviewed_runtime_paths(self):
        self.put("tasks/a.yml","[]\n")
        self.put("site.yml", "- hosts: all\n  tasks:\n    - include_tasks: 'tasks/{{ phase }}.yml'\n")
        request = {"from": "tasks/a.yml", "to": "tasks/b.yml"}
        review = move_file(self.root, request)
        self.assertEqual(review["manual"][0]["line"], 3)
        with self.assertRaises(ValueError):
            move_file(self.root, {**request, "revision": review["revision"]}, apply=True)
        self.put("new.yml", "- import_playbook: tasks/a.yml\n")
        with self.assertRaises(FileExistsError):
            move_file(self.root, {**request, "revision": review["revision"], "reviewedManual": True}, apply=True)
        self.assertTrue((self.root / "tasks/a.yml").exists())
        self.assertFalse((self.root / "tasks/b.yml").exists())

    def test_filename_case_only_rename_keeps_mode_and_updates_portable_spelling(self):
        old, new = "tasks/Shared.yml", "tasks/shared.yml"
        self.put(old, "- debug: {}\n")
        self.put("site.yml", "- hosts: all\n  tasks:\n    - include_tasks: tasks/Shared.yml\n")
        self.move(old, new)
        self.assertEqual([p.name for p in (self.root / "tasks").iterdir()], ["shared.yml"])
        self.assertIn("include_tasks: tasks/shared.yml", self.text("site.yml"))
        self.assertEqual(self.text(new), "- debug: {}\n")

    def test_role_entry_flow_and_block_callers_receive_tasks_from(self):
        old,new = "roles/demo/tasks/main.yml","roles/demo/tasks/setup.yml"
        self.put(old,"- debug: {msg: role}\n")
        self.put("site.yml","- hosts: all\n  tasks:\n    - include_role: {name: demo}\n    - import_role:\n        name: demo  # keep\n")
        self.move(old,new)
        self.assertEqual(self.text("site.yml").count("tasks_from: 'setup'"), 2)
        self.assertIn("name: demo  # keep", self.text("site.yml"))
        self.assertEqual({e["target"] for e in workspace_index(self.root)["links"]}, {new})

    def test_jinja_includes_yaml_template_arguments_and_literal_examples(self):
        old,new="templates/part.j2","templates/snippets/other.j2"
        self.put(old, "{{ name }}")
        master = "{# {% include 'part.j2' %} #}\r\n{% raw %}{% extends 'part.j2' %}{% endraw %}\r\n🍎 {%- include 'part.j2' -%}\r\n"
        self.put("templates/master.j2",master)
        self.put("site.yml","- hosts: all\n  tasks:\n    - template: {src: part.j2, dest: out}\n")
        self.move(old,new)
        self.assertEqual(self.text("templates/master.j2"), master.replace("{%- include 'part.j2'", "{%- include 'snippets/other.j2'"))
        self.assertIn("src: snippets/other.j2", self.text("site.yml"))

    def test_fallback_vars_files_and_directory_loads(self):
        old, new = "vars/region/eu.yml", "data/eu.yml"
        self.put(old, "zone: eu\n")
        caller = "- hosts: all\n  vars_files:\n    - ['missing.yml', 'vars/region/eu.yml']  # fallback\n  tasks:\n    - include_vars: {dir: vars/region}\n"
        self.put("site.yml", caller)
        plan = self.move(old, new)
        self.assertIn("['missing.yml', 'data/eu.yml']  # fallback", self.text("site.yml"))
        self.assertTrue(any("loaded by directory" in row["reason"] for row in plan["manual"]))

    def test_regression_case_conventions_and_diff_context(self):
        self.put("tests/studio/smoke/vars.yml", "greeting: hi\n")
        caller = "- hosts: localhost\n  vars_files: [tests/studio/smoke/vars.yml]\n  tasks:\n    - debug: {msg: private-marker}\n      no_log: true\n"
        self.put("site.yml", caller)
        plan = self.move("tests/studio/smoke/vars.yml", "vars/smoke.yml")
        self.assertTrue(any("regression cases" in row["reason"] for row in plan["manual"]))
        self.assertNotIn("private-marker", str(plan))
        self.assertIn("private-marker", self.text("site.yml"))

    def test_lookups_report_dynamic_and_matching_terms_without_parsing_raw_examples(self):
        old, new = "templates/one.j2", "templates/two.j2"
        self.put(old, "plain")
        self.put("show.j2", "{{ lookup('ansible.builtin.template', 'one.j2') }}\n"
                 "{% raw %}{{ lookup('file', 'one.j2') }}{% endraw %}\n"
                 "{{ query('fileglob', path_pattern) }}\n{{ lookup('file', 'irrelevant.txt') }}\n")
        plan = self.move(old, new)
        self.assertEqual([(row["path"], row["line"]) for row in plan["manual"]], [("show.j2", 1), ("show.j2", 3)])
        self.assertEqual(plan["references"], [])

    def test_named_role_variable_entry_requires_review(self):
        old = "roles/demo/vars/stage.yml"
        self.put(old, "zone: test\n")
        self.put("roles/demo/tasks/main.yml", "[]\n")
        self.put("site.yml", "- hosts: all\n  tasks:\n    - include_role: {name: demo, vars_from: stage}\n")
        review = move_file(self.root, {"from": old, "to": "roles/demo/vars/lab.yml"})
        self.assertTrue(any("vars_from" in row["reason"] and row["line"] == 3 for row in review["manual"]))

    def test_preview_identifies_reference_line_in_multiline_arguments(self):
        old = "vars/zone.yml"
        self.put(old, "zone: eu\n")
        self.put("site.yml", "- hosts: all\n  vars_files:\n    - vars/zone.yml\n  tasks:\n    - include_vars:\n        file: vars/zone.yml\n")
        plan = self.move(old, "shared/region.yml")
        self.assertEqual([row["line"] for row in plan["references"]], [3, 6])

    def test_existing_destination_stale_draft_and_implicit_role_prevent_overwrite(self):
        old = "roles/app/tasks/main.yml"
        self.put(old,"- debug: {}\n")
        self.put("site.yml","- hosts: all\n  roles: [app]\n")
        req = {"from":old, "to":"roles/app/tasks/changed.yml"}
        plan = move_file(self.root,req)
        self.assertTrue(plan["blocked"])
        with self.assertRaises(ValueError):
            move_file(self.root,{**req, "revision":plan["revision"]},apply=True)
        self.put(req["to"],"keep")
        with self.assertRaises(FileExistsError):
            move_file(self.root,req)
        self.assertEqual(self.text(req["to"]),"keep")
        req["to"]="roles/app/tasks/another.yml"
        req["workspace"]={"changes":{old:"- debug: {msg: new}\n"}, "revisions":{old:source_revision("old")}}
        with self.assertRaises(FileExistsError):
            move_file(self.root,req)

    def test_anchored_reference_is_flagged_and_rollback_preserves_originals(self):
        old,new="tasks/a.yml","tasks/moved.yml"
        self.put(old,"- debug: {}\n")
        self.put("site.yml","- hosts: all\n  vars: {file: &shared tasks/a.yml}\n  tasks:\n    - include_tasks: *shared\n")
        self.assertTrue(move_file(self.root,{"from":old,"to":new})["blocked"])
        caller="- hosts: all\n  tasks:\n    - include_tasks: tasks/a.yml\n"
        self.put("site.yml",caller)
        from studio.refactor import rename_files
        write=rename_files._write
        def fail(root,name,*args,**kwargs):
            if name==new: raise OSError("test interrupted move")
            return write(root,name,*args,**kwargs)
        with patch.object(rename_files,"_write",side_effect=fail), self.assertRaises(OSError):
            self.move(old,new)
        self.assertEqual(self.text("site.yml"),caller)
        self.assertEqual(self.text(old),"- debug: {}\n")
        self.assertFalse((self.root/new).exists())
