"""Exercise the editor on temporary project files only."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.project.documents import Documents


PLAYBOOK = """---
- name: Demo
  hosts: checkpoint_mgmt
  connection: httpapi
  gather_facts: false
  vars_files:
    - vars/network.yml
    - group_vars/all/vault.yml
  vars:
    retries_allowed: 3
  pre_tasks:
    - ansible.builtin.debug:
        msg: "starting"

  # One API call per object.
  tasks:
    - name: Create host
      check_point.mgmt.cp_mgmt_host:
        name: "{{ target.name }}"  # Keep the Jinja reference.
        color: black
        auto_publish_session: false
      loop: "{{ hosts_to_create }}"
      loop_control:
        loop_var: target
      register: written
    - name: Publish changes
      ansible.builtin.import_tasks: tasks/publish_policy.yml
  handlers:
    - name: Finished
      ansible.builtin.debug:
        msg: done
"""


def load(text):
    return YAML(typ="safe", pure=True).load(text)


class DocumentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.docs = Documents(self.root)
        (self.root / "example.yml").write_bytes(PLAYBOOK.encode())

    def test_lossless_noop_and_edit(self):
        data = self.docs.open("example.yml")
        # Browser edits use JSON values and fresh Python objects each time.
        plays = json.loads(json.dumps(data["plays"]))
        self.assertEqual(self.docs.render(data["text"], plays), data)
        self.assertEqual(plays[0]["connection"], "httpapi")
        plays[0]["tasks"][0]["args"]["color"] = "blue"
        actual = self.docs.render(data["text"], plays)
        self.assertEqual(actual["text"], PLAYBOOK.replace("color: black", "color: blue"))

    def test_preserve_free_form_actions_loop_and_block(self):
        text = PLAYBOOK + """- hosts: localhost
  tasks:
    - name: Submit
      block:
        - ansible.builtin.debug:
            msg: preparing
      rescue:
        - ansible.builtin.fail:
            msg: failed
"""
        data = self.docs.open("example.yml")
        (self.root / "two.yaml").write_bytes(text.encode())
        plays = self.docs.open("two.yaml")["plays"]
        self.assertTrue(plays[1]["tasks"][0]["readonly"])
        self.assertEqual(plays[0]["tasks"][1]["args"], "tasks/publish_policy.yml")
        plays[0]["tasks"].reverse()
        expected = load(text)
        expected[0]["tasks"].reverse()
        self.assertEqual(load(self.docs.render(text, plays)["text"]), expected)
        self.assertEqual(data["plays"][0]["tasks"][0]["extras"]["loop_control"], {"loop_var": "target"})

    def test_keep_preamble_footer_and_yaml_types(self):
        text = "# Owner\n" + PLAYBOOK + "...\n# end"
        data = self.docs.save("header.yml", text, None)
        args = data["plays"][0]["tasks"][0]["args"]
        args["color"] = "off"
        args["auto_publish_session"] = 0
        actual = self.docs.render(text, data["plays"])["text"]
        self.assertEqual(actual, text.replace("color: black", 'color: "off"')
                         .replace("auto_publish_session: false", "auto_publish_session: 0"))

    def test_new_play_and_scripts(self):
        bash = 'set -eu\n# Heading\nprintf "%s" "a: b"\n'
        python = 'import sys\nif sys.version_info.major == 3:\n    print("ok")'
        play = {
            "name": "Scripts", "hosts": "all", "connection": "ssh",
            "tasks": [
                {"name": "Bash", "module": "ansible.builtin.shell",
                 "args": {"cmd": bash, "executable": "/bin/bash"}},
                {"name": "Python", "module": "ansible.builtin.command",
                 "args": {"argv": ["python3", "-"], "stdin": python}},
            ]
        }
        created = self.docs.render("", [play])
        text = created["text"]
        self.assertIn("cmd: |\n", text)
        self.assertIn("stdin: |-\n", text)
        self.assertIn("connection: ssh", text)
        self.assertFalse(load(text)[0]["gather_facts"])
        self.docs.save("scripts.yml", text, None)
        reloaded = self.docs.open("scripts.yml")
        self.assertEqual(reloaded, created)
        tasks = reloaded["plays"][0]["tasks"]
        for before, after in zip(play["tasks"], tasks):
            self.assertEqual(before["args"], after["args"])
        tasks[1]["args"]["stdin"] += "\nprint('done')\n"
        edited = self.docs.render(text, reloaded["plays"])
        self.assertIn("stdin: |\n", edited["text"])
        self.assertEqual(edited["plays"][0]["tasks"][1]["args"], tasks[1]["args"])

    def test_connection_selection(self):
        current = self.docs.open("example.yml")
        for value in ("local", "default", "httpapi", "ssh"):
            current["plays"][0]["connection"] = value
            current = self.docs.render(current["text"], current["plays"])
            doc = load(current["text"])[0]
            self.assertEqual(current["plays"][0]["connection"], value)
            if value == "default":
                self.assertNotIn("connection", doc)
            else:
                self.assertEqual(doc["connection"], value)

    def test_edit_vars_files_and_keep_original_when_omitted(self):
        play = self.docs.open("example.yml")["plays"][0]
        self.assertEqual(play["vars"], {"retries_allowed": 3})
        self.assertEqual(play["vars_files"], ["vars/network.yml", "group_vars/all/vault.yml"])
        play["vars"].update(retries_allowed=5, region="{{ site }}")
        play["vars_files"].append("vars/custom.yml")
        rendered = self.docs.render(PLAYBOOK, [play])
        self.assertEqual(rendered["plays"][0], play)
        self.assertIn("region", rendered["variables"])
        saved = self.docs.save("example.yml", rendered["text"], PLAYBOOK)
        self.assertEqual(saved, self.docs.open("example.yml"))
        del play["vars"], play["vars_files"]
        self.assertEqual(self.docs.render(rendered["text"], [play]), rendered)
        play["name"] = "Updated"
        edited = self.docs.render(rendered["text"], [play])
        self.assertEqual(edited["text"], rendered["text"].replace("name: Demo", "name: Updated"))

    def test_new_files_and_variables_stay_above_the_next_heading(self):
        text = """- hosts: all
  vars_files:
    - vars/base.yml  # shared

  # Operations
  tasks: []
"""
        data = self.docs.save("headings.yml", text, None)
        play = data["plays"][0]
        play["vars_files"].append("vars/extra.yml")
        play["vars"] = {"attempts": 2}
        result = self.docs.render(text, [play])
        expected = text.replace("# shared", "# shared\n    - vars/extra.yml\n  vars:\n    attempts: 2")
        self.assertEqual(result["text"], expected)

    def test_new_play_vars_and_clear(self):
        play = {"hosts": "all", "tasks": [], "vars": {"ports": [80, 443]},
                "vars_files": ["vars/common.yml"]}
        created = self.docs.render("", [play])
        data = created["plays"][0]
        self.assertEqual(data["vars"], play["vars"])
        self.assertEqual(data["vars_files"], play["vars_files"])
        data.update(vars={}, vars_files=[])
        edited = self.docs.render(created["text"], [data])
        self.assertNotIn("vars", load(edited["text"])[0])
        self.assertNotIn("vars_files", load(edited["text"])[0])

    def test_invalid_vars_and_inline_secrets(self):
        for field, invalid in (("vars", ["list"]), ("vars", {"1bad": True}),
                               ("vars", {"ansible_password": "secret-value"}),
                               ("vars", {"nested": {"api_key": "secret-value"}}),
                               ("vars_files", "single.yml"), ("vars_files", [["default.yml"]]),
                               ("vars_files", [""])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.docs.render("", [{"hosts": "all", "tasks": [], field: invalid}])
        play = {"hosts": "all", "tasks": [], "vars": {"ansible_password": "{{ vault_password }}"}}
        result = self.docs.render("", [play])
        self.assertEqual(result["plays"][0]["vars"], play["vars"])
        self.assertNotIn("ansible_password", result["variables"])

    def test_readonly_yaml_vars(self):
        text = """---
- hosts: all
  vars:
    - region: west
  vars_files:
    - ["vars/{{ site }}.yml", vars/default.yml]
  tasks: []
"""
        data = self.docs.save("advanced.yml", text, None)
        play = data["plays"][0]
        self.assertTrue(play["vars_readonly"])
        self.assertTrue(play["vars_files_readonly"])
        play["hosts"] = "other"
        renamed = self.docs.render(text, [play])
        self.assertEqual(renamed["text"], text.replace("hosts: all", "hosts: other"))
        play["vars"] = {"overwritten": True}
        with self.assertRaises(ValueError):
            self.docs.render(text, [play])

    def test_picker_context_preserves_readonly_sources(self):
        text = """- hosts: all
  vars_files: settings.yml
  pre_tasks:
    - name: Test connection
      ansible.builtin.ping:
      register: connected
    - ansible.builtin.set_fact:
        retry_count: 0
  tasks:
    - name: Monitor
      ansible.builtin.debug:
        var: connected
"""
        data = self.docs.save("monitor.yml", text, None)
        play = data["plays"][0]
        self.assertEqual(play["readonly_files"], ["settings.yml"])
        self.assertTrue(play["vars_files_readonly"])
        first, second = play["pre_tasks"]
        self.assertEqual(first["extras"]["register"], "connected")
        self.assertEqual(first["name"], "Test connection")
        self.assertEqual(second["args"]["retry_count"], 0)
        play["tasks"][0]["name"] = "Display result"
        rendered = self.docs.render(text, [play], "monitor.yml")
        self.assertEqual(rendered["text"], text.replace("Monitor", "Display result"))

    def test_nested_playbook_variable_paths(self):
        (self.root / "sub/vars").mkdir(parents=True)
        (self.root / "vars").mkdir()
        (self.root / "sub/vars/site.yml").write_bytes(b"nested: private-value\n")
        (self.root / "vars/site.yml").write_bytes(b"not_used: private-value\n")
        (self.root / "vars/common.yml").write_bytes(b"shared: private-value\n")
        text = """- hosts: all
  vars_files: [vars/site.yml, ../vars/common.yml, ../../outside.yml]
  tasks: []
"""
        path = "sub/check.yml"
        saved = self.docs.save(path, text, None)
        self.assertEqual(saved["variables"], ["nested", "shared"])
        self.assertNotIn("private-value", json.dumps(saved))
        self.assertEqual(self.docs.open(path), saved)
        self.assertEqual(self.docs.render(text, saved["plays"], path), saved)

    def test_vars_are_names_only(self):
        (self.root / "vars").mkdir()
        (self.root / "vars/network.yml").write_text("hosts_to_create: [hidden-host]\n")
        vault = self.root / "group_vars/all/vault.yml"
        vault.parent.mkdir(parents=True)
        vault.write_text("hidden_variable: hidden-value\n")
        data = self.docs.open("example.yml")
        self.assertEqual(data["variables"], ["hosts_to_create", "retries_allowed", "written"])
        self.assertNotIn("hidden", json.dumps(data))
        self.assertEqual(self.docs.list(), ["example.yml"])
        with self.assertRaises(ValueError):
            self.docs.open("group_vars/all/vault.yml")

    def test_safe_paths_conflicts_and_crlf(self):
        for invalid in ("../escape.yml", "/escape.yml", "C:/escape.yml", "vars/network.yml",
                        "vault.yml", "demo.txt", ".git/config.yml"):
            with self.subTest(path=invalid), self.assertRaises(ValueError):
                self.docs.save(invalid, PLAYBOOK, None)
        original = PLAYBOOK.replace("\n", "\r\n")
        created = self.docs.save("copy.yml", original, None)
        created["plays"][0]["name"] = "Renamed"
        new = self.docs.render(original, created["plays"])["text"]
        self.assertEqual(new, original.replace("name: Demo", "name: Renamed"))
        self.docs.save("copy.yml", new, original)
        for previous in (None, original):
            with self.assertRaises(FileExistsError):
                self.docs.save("copy.yml", PLAYBOOK, previous)
        self.assertEqual((self.root / "copy.yml").read_bytes(), new.encode())

    def test_site_imports_and_duplicate_keys(self):
        text = "---\n- ansible.builtin.import_playbook: example.yml\n"
        data = self.docs.save("site.yml", text, None)
        self.assertTrue(data["plays"][0]["readonly"])
        self.assertEqual(self.docs.render(text, data["plays"])["text"], text)
        with self.assertRaises(ValueError):
            self.docs.save("duplicate.yml", "- hosts: one\n  hosts: two\n", None)
