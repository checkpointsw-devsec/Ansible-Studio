from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from studio.project.documents import Documents, _load
from studio.project.source_workspace import workspace_index


SOURCE = """# Shared by blue and green
---
# Check the configured port
- name: Check port
  ansible.builtin.debug:
    msg: "{{ port }}"  # port note
# Read local state
- name: Read state
  ansible.builtin.debug: {msg: ready}  # state note
# End of shared operations
...
"""


class SharedTaskCanvasTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.docs = Documents(self.root)
        self.path = "tasks/check.yml"
        self.put(self.path, SOURCE)
        self.caller = "- hosts: all\n  tasks:\n    - import_tasks: tasks/check.yml\n"
        for name in ("blue.yml", "green.yml"):
            self.put(name, self.caller)

    def put(self, name, text):
        location = self.root / name
        location.parent.mkdir(parents=True, exist_ok=True)
        location.write_bytes(text.encode())

    def test_move_add_edit_preview_and_reopen_from_other_caller(self):
        data = self.docs.open(self.path)
        self.assertEqual(data["kind"], "tasks")
        self.assertEqual(self.docs.render(SOURCE, data["plays"], self.path)["text"], SOURCE)
        tasks = data["plays"][0]["tasks"]
        tasks.reverse()
        tasks[0]["args"]["msg"] = "online"
        tasks.append(dict(name="Ping node", module="ansible.builtin.ping", args={}, extras={}))
        rendered = self.docs.render(SOURCE, data["plays"], self.path)
        text = rendered["text"]
        self.assertEqual([x["name"] for x in _load(text)], ["Read state", "Check port", "Ping node"])
        self.assertLess(text.index("# Read local state"), text.index("name: Read state"))
        self.assertLess(text.index("name: Read state"), text.index("# Check the configured port"))
        self.assertLess(text.index("# Check the configured port"), text.index("name: Check port"))
        self.assertLess(text.index("name: Ping node"), text.index("# End of shared operations"))
        for comment in ("port note", "state note", "Shared by blue and green"):
            self.assertEqual(text.count(comment), 1)
        self.assertEqual(rendered["companions"], {})
        self.assertEqual((self.root / self.path).read_bytes().decode(), SOURCE)
        self.docs.save(self.path, text, SOURCE, edits=data["plays"])
        self.assertEqual(self.docs.open(self.path), rendered)
        self.assertEqual(self.docs.list(), ["blue.yml", "green.yml"])
        for book in self.docs.list():
            self.assertEqual((self.root / book).read_text(), self.caller)

    def test_empty_last_task_bom_crlf_and_external_changes(self):
        original = "\ufeff" + SOURCE.replace("\n", "\r\n")
        self.put(self.path, original)
        model = self.docs.open(self.path)
        tasks = model["plays"][0]["tasks"]
        tasks.reverse()
        changed = self.docs.render(original, model["plays"], self.path)["text"]
        self.assertTrue(changed.startswith("\ufeff"))
        self.assertNotIn("\n", changed.replace("\r\n", ""))
        self.put(self.path, original + "# edited by teammate\r\n")
        with self.assertRaises(FileExistsError):
            self.docs.save(self.path, changed, original, edits=model["plays"])
        tasks.clear()
        removed = self.docs.render(original, model["plays"], self.path)
        self.assertEqual(_load(removed["text"]), [])
        self.put(self.path, "[]\n")
        self.assertEqual(self.docs.open(self.path)["plays"][0]["tasks"], [])

    def test_discovery_uses_literal_links_and_excludes_metadata_and_variables(self):
        self.put("custom.yml", "- vendor_task: {state: online}\n")
        self.put("green.yml", "- hosts: all\n  tasks:\n    - import_tasks: custom.yml\n")
        self.put("requirements.yml", "- src: organization.role\n  version: main\n")
        self.put("vars/input.yml", "- debug: {msg: data}\n")
        self.put("roles/demo/handlers/main.yml", "- name: Restart\n  debug: {msg: ready}\n")
        index = workspace_index(self.root)
        self.assertEqual(index["taskFiles"], ["custom.yml", "roles/demo/handlers/main.yml", self.path])
        data = self.docs.open("custom.yml", task_list=True)
        self.assertEqual(data["plays"][0]["tasks"][0]["module"], "vendor_task")
        for blocked in ("vars/input.yml", "blue.yml"):
            with self.assertRaises(ValueError):
                self.docs.open(blocked, task_list=True)

    def test_new_task_source_draft_can_be_previewed_and_saved_in_new_directories(self):
        path = "new/team/tasks/setup.yml"
        draft = "- name: First\n  debug: {msg: ok}\n"
        model = self.docs.open(path, task_list=True, draft=draft)
        model["plays"][0]["tasks"].append(dict(name="Ping", module="ping", args={}, extras={}))
        rendered = self.docs.render(draft, model["plays"], path)
        self.assertFalse((self.root / "new").exists())
        self.docs.save(path, rendered["text"], None, edits=model["plays"])
        self.assertEqual(self.docs.open(path)["text"], rendered["text"])
        with self.assertRaises(FileExistsError):
            self.docs.save(path, rendered["text"], None, edits=model["plays"])

    def test_protected_task_sources_are_excluded_from_both_editors(self):
        for text in ("- debug: {msg: 'https://user:credential@host/path'}\n", "- debug: {msg: '$ANSIBLE_VAULT;1.1;AES256'}\n"):
            self.put(self.path, text)
            with self.assertRaises(ValueError):
                self.docs.open(self.path, task_list=True)
            self.assertNotIn(self.path, workspace_index(self.root)["taskFiles"])

    def test_first_task_keeps_empty_file_comments_markers_and_newlines(self):
        for text, notes in (("# header only\n", ["# header only"]),
                            ("\ufeff---\r\n# header\r\n...\r\n# end", ["# header", "# end"]),
                            ("# file header\n[] # empty list\n# footer\n", ["# file header", "# empty list", "# footer"])):
            with self.subTest(text=text):
                self.put(self.path, text)
                model = self.docs.open(self.path)
                model["plays"][0]["tasks"].append(dict(name="First", module="debug", args={}, extras={}))
                rendered = self.docs.render(text, model["plays"], self.path)["text"]
                self.assertEqual(_load(rendered), [{"name":"First", "debug":{}}])
                for note in notes:
                    self.assertEqual(rendered.count(note), 1)
                self.assertEqual(rendered.startswith("\ufeff"), text.startswith("\ufeff"))
                self.assertEqual(rendered.endswith("\n"), text.endswith("\n"))
        self.put(self.path, "null\n")
        self.assertNotIn(self.path, workspace_index(self.root)["taskFiles"])
        with self.assertRaises(ValueError):
            self.docs.open(self.path, task_list=True)

    def test_generated_loop_round_trip_from_shared_canvas_keeps_each_heading(self):
        model = self.docs.open(self.path)
        play = model["plays"][0]
        children = []
        for original in play["tasks"]:
            child = dict(original)
            child["fromTask"] = child.pop("id")
            children.append(child)
        relative = "tasks/studio-loop-" + "a"*32 + ".yml"
        group = dict(name="Loop", module="ansible.builtin.include_tasks", args={"file": relative},
                     extras={"loop":["first"]}, children=children, childText=None)
        play["tasks"] = [group]
        rendered = self.docs.render(SOURCE, [play], self.path)
        companion = rendered["companions"][relative]
        self.assertIn("# Check the configured port\n- name: Check port", companion)
        self.assertIn("# Read local state\n- name: Read state", companion)
        self.docs.save(self.path, rendered["text"], SOURCE, companions=rendered["companions"], edits=[play])
        reopened = self.docs.open(self.path)
        selected = reopened["plays"][0]
        group = selected["tasks"][0]
        group["children"].reverse()
        changed = self.docs.render(reopened["text"], [selected], self.path, reopened["companions"])
        self.assertIn("# Read local state\n- name: Read state", changed["companions"][relative])
        restored = []
        for child in group["children"]:
            row = dict(child, fromGroup=0)
            row["fromChild"] = row.pop("id")
            restored.append(row)
        selected["tasks"] = restored
        unfolded = self.docs.render(reopened["text"], [selected], self.path, reopened["companions"])["text"]
        self.assertIn("# Read local state\n- name: Read state", unfolded)
        self.assertIn("# Check the configured port\n- name: Check port", unfolded)
        self.assertEqual([t["name"] for t in _load(unfolded)], ["Read state","Check port"])

    def test_nested_task_directory_and_literal_text_are_preserved(self):
        path = "roles/web/tasks/vars/inspect.yml"
        before = "# File header\n\n# Script heading\n- name: Script\n  shell: |-\n    # script comment\n    echo '- name: literal'\n# Next heading\n- debug: {msg: ok}\n"
        self.put(path, before)
        self.put("roles/web/meta/tasks.yml", "- debug: {msg: metadata}\n")
        self.assertIn(path, workspace_index(self.root)["taskFiles"])
        model = self.docs.open(path)
        model["plays"][0]["tasks"].reverse()
        changed = self.docs.render(before, model["plays"], path)["text"]
        self.assertTrue(changed.startswith("# File header\n\n# Next heading\n"))
        self.assertIn("# Script heading\n- name: Script", changed)
        self.assertEqual(_load(changed)[1]["shell"], _load(before)[0]["shell"])
        self.assertNotIn("roles/web/meta/tasks.yml", workspace_index(self.root)["taskFiles"])

    def test_advanced_blocks_survive_reordering_and_cannot_become_plays(self):
        text = "- block:\n    - debug: {msg: keep}\n  rescue:\n    - debug: {msg: recover}\n- debug: {msg: end}\n"
        self.put(self.path, text)
        data = self.docs.open(self.path)
        self.assertTrue(data["plays"][0]["tasks"][0]["readonly"])
        data["plays"][0]["tasks"].reverse()
        self.assertEqual(_load(self.docs.render(text, data["plays"], self.path)["text"]), list(reversed(_load(text))))
        invalid = deepcopy(data["plays"])
        invalid[0]["hosts"] = "all"
        with self.assertRaises(ValueError):
            self.docs.render(text, invalid, self.path)
