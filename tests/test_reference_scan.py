"""Static reference edits should leave all unrelated source bytes alone."""
import json
import unittest

import yaml
from studio.analysis.reference_scan import scan


class SourceReferences(unittest.TestCase):
    def test_exact_tokens_and_template_boundaries(self):
        text = """# {{ old }}
old: '{{ old }}'  # {{ old }}
old_text: old
others: "{{ old2 }} {{ other.old }} {{ old.name }} {{ x | old }} {{ x is old }}"
literal: "{{ 'old' }} {{ other['old'] }} {{ old | default('old') }}"
"""
        expected = text.replace("old: '{{ old }}'", "old: '{{ fresh }}'").replace(
            "{{ old.name }}", "{{ fresh.name }}").replace("{{ old |", "{{ fresh |")
        output, hits = scan(text, ["old"], ["fresh"])
        self.assertEqual(output, expected)
        self.assertEqual(len(hits), 3)
        self.assertEqual((hits[0]["line"], hits[0]["column"]), (2, 10))
        self.assertTrue(all("reason" not in hit for hit in hits))

    def test_dot_brackets_and_numbers(self):
        text = r"""a: "{{ n.key }} / {{ n['key'] }} / {{ n[\"key\"] }} / {{ n.key_more }}"
b: '{{ n[''key''].id }} {{ n.key }}'
c: "{{ n[0].key }} / {{ n[1]['key'] }}"
"""
        result, matches = scan(text, ["n", "key"], ["n", "new-key"])
        data = yaml.safe_load(result)
        self.assertEqual(data["a"], """{{ n['new-key'] }} / {{ n['new-key'] }} / {{ n["new-key"] }} / {{ n.key_more }}""")
        self.assertEqual(data["b"], """{{ n['new-key'].id }} {{ n["new-key"] }}""")
        self.assertEqual(len(matches), 5)
        result, hits = scan(text, ["n", 0, "key"], ["n", 0, "items"])
        self.assertEqual(result, text.replace("n[0].key", "n[0]['items']"))
        self.assertEqual(len(hits), 1)

    def test_comments_block_scalar_multiline_and_crlf(self):
        text = """\ufeff---
- hosts: all
  tasks:
    - ansible.builtin.debug:
        msg: |- # {{ old }}
          {{ old }}
          {{ old | default('}}') }} {{ old }}
      when: >
        old is defined
        and old.enabled
""".replace("\n", "\r\n")
        output, matches = scan(text, ["old"], ["fresh"])
        self.assertEqual(output, text.replace("old", "fresh").replace("# {{ fresh }}", "# {{ old }}"))
        self.assertEqual([m["line"] for m in matches], [6, 7, 7, 9, 10])
        self.assertEqual(matches[0]["play"], 0)
        self.assertEqual(matches[0]["task"], 0)

    def test_task_expressions_and_handlers(self):
        text = """- hosts: all
  pre_tasks:
    - debug: {var: old.label}
  tasks:
    - block:
        - ansible.builtin.assert:
            that: [old, "old.enabled", "user == 'old'"]
          when: old is defined
      rescue:
        - debug: {msg: "{{ old }}"}
      always:
        - debug: {var: old}
    - debug: {msg: old}
      until: old.ok
      failed_when: old.failed
      changed_when: not old.changed
      loop_control:
        label: "{{ old.name }}"
        break_when: ["old is defined"]
  handlers:
    - debug: {var: old}
"""
        result, matches = scan(text, ["old"], ["fresh"])
        self.assertEqual(result.count("fresh"), 12)
        self.assertIn("msg: old", result)
        self.assertIn("user == 'old'", result)
        self.assertEqual(matches[-1]["section"], "handlers")
        self.assertEqual(len(matches), 12)

    def test_shadowed_locals_and_destination(self):
        text = """- hosts: all
  vars: {old: first}
  tasks:
    - debug: {var: old}
    - debug: {var: old}
      vars: {old: local}
    - debug: {var: old}
      vars: {fresh: second}
    - debug: {var: old}
      loop: "{{ old }}"
      loop_control: {loop_var: old}
- hosts: others
  tasks:
    - debug: {var: old}
"""
        result, hits = scan(text, ["old"], ["fresh"])
        self.assertEqual(result.count("var: fresh"), 1)
        self.assertEqual(sum("reason" in item for item in hits), 5)
        scoped, hits = scan(text, ["old"], ["fresh"], play=0)
        self.assertEqual(scoped.count("var: fresh"), 1)
        self.assertIn('loop: "{{ fresh }}"', scoped)
        self.assertEqual(sum("reason" in item for item in hits), 3)
        loop, hits = scan(text, ["old"], ["fresh"], play=0, task=3, origin="loop")
        self.assertEqual(loop, text.replace("var: old}\n      loop:", "var: fresh}\n      loop:"))
        self.assertEqual(len(hits), 1)
        local, hits = scan(text, ["old"], ["fresh"], play=0, task=1, origin="task")
        self.assertIn("var: fresh}\n      vars: {old:", local)
        self.assertEqual(len(hits), 1)

    def test_register_scope_and_reassignment(self):
        text = """- debug: {var: old}
- debug: {msg: "{{ old }}"}
  register: old
  until: old is succeeded
- debug: {var: old}
- set_fact: {old: new-definition}
- debug: {var: old}
"""
        output, hits = scan(text, ["old"], ["fresh"], task=1, origin="register")
        self.assertIn("until: fresh is succeeded", output)
        self.assertEqual(output.count("var: fresh"), 1)
        self.assertIn("register: old", output)
        self.assertEqual([h["task"] for h in hits], [1, 2, 4])
        self.assertIn("reason", hits[-1])
        output, _ = scan(text, ["old"], ["fresh"])
        self.assertIn("until: old is succeeded", output)
        self.assertIn('msg: "{{ fresh }}"', output)

    def test_template_raw_comments_and_bindings(self):
        source = """old {# {{ old }} #} {% raw %}{{ old }}{% endraw %}
{% if old %}{{ old.name }}{% endif %}
{% for old in old %}{{ old }}{% endfor %}
{{ old }} {% set old = old %}{{ old }}
"""
        expected = source.replace("if old", "if fresh").replace("old.name", "fresh.name").replace(
            "in old", "in fresh").replace("{{ old }} {% set old = old", "{{ fresh }} {% set old = fresh")
        result, matches = scan(source, ["old"], ["fresh"], template=True)
        self.assertEqual(result, expected)
        self.assertEqual(sum("reason" in h for h in matches), 2)

    def test_rewrite_links_but_keep_sensitive_text_out_of_reports(self):
        text = """- name: Confidential task label
  debug: {msg: "{{ old }}"}
  no_log: true
- ansible.builtin.uri:
    headers: {Authorization: "Bearer {{ old }}"}
    url_password: "{{ old }}"
- debug: {msg: "{{ hostvars[host].old }} {{ lookup('vars', 'old') }}"}
"""
        result, matches = scan(text, ["old"], ["fresh"])
        self.assertEqual(result, text.replace("{{ old }}", "{{ fresh }}"))
        self.assertEqual(len(matches), 5)
        self.assertEqual(sum("reason" in row for row in matches), 2)
        self.assertNotIn("Confidential", json.dumps(matches))
        self.assertNotIn("Bearer", json.dumps(matches))

    def test_protected_references_and_vaults(self):
        text = """- ansible.builtin.uri:
    url_password: "{{ api_password }}"
    headers:
      Authorization: "Bearer {{ api_password }}"
      X-Example: "api_password"
  no_log: true
"""
        result, hits = scan(text, ["api_password"], ["service_password"])
        self.assertEqual(result, text.replace("{{ api_password }}", "{{ service_password }}"))
        self.assertEqual(len(hits), 2)
        self.assertNotIn("password", json.dumps(hits))
        for marker in ("!vault", "$ANSIBLE_VAULT", "ENC[AES256_GCM,"):
            with self.assertRaisesRegex(ValueError, "Encrypted"):
                scan(marker + text, ["api_password"], ["service_password"])

    def test_inventory_and_dynamic_names(self):
        text = """all:
  vars:
    old: x
    depends: "{{ old }}"
  hosts:
    demo:
      ansible_host: "{{ vars['old'] }}"
"""
        result, matches = scan(text, ["old"], ["fresh"])
        self.assertEqual(len(matches), 2)
        self.assertEqual(result, text.replace("{{ old }}", "{{ fresh }}").replace("['old']", "['fresh']"))
        self.assertEqual(scan(text, ["old"], ["old"]), (text, matches))

    def test_numeric_dot_paths_and_flow_condition_quoting(self):
        text = """- hosts: all
  tasks:
    - assert: {that: [data.0.enabled]}
      when: old
"""
        changed, hits = scan(text, ["data", 0, "enabled"], ["data", 0, "enabled-now"])
        self.assertEqual(len(hits), 1)
        self.assertEqual(yaml.safe_load(changed)[0]["tasks"][0]["assert"]["that"], ["data.0['enabled-now']"])
        changed, _ = scan(text, ["old"], ["yes"])
        self.assertEqual(yaml.safe_load(changed)[0]["tasks"][0]["when"], "yes")

    def test_lookup_and_assignment_boundaries(self):
        text = """- ansible.builtin.debug:
    msg: "{{ old | old }} {{ other is not old }} {{ f(old=old) }}"
- library.tools.debug:
    var: old
"""
        changed, hits = scan(text, ["old"], ["fresh"])
        self.assertEqual(len(hits), 2)
        self.assertEqual(changed, text.replace("old |", "fresh |").replace("old=old", "old=fresh"))

    def test_register_reaches_post_tasks_and_handlers(self):
        text = """- hosts: all
  pre_tasks:
    - debug: {var: old}
  tasks:
    - command: date
      register: old
  post_tasks:
    - debug: {var: old}
  handlers:
    - debug: {var: old}
"""
        result, hits = scan(text, ["old"], ["fresh"], play=0, task=0, origin="register")
        self.assertEqual([hit["section"] for hit in hits], ["post_tasks", "handlers"])
        self.assertEqual(result.count("var: fresh"), 2)
        self.assertIn("register: old", result)

    def test_anchor_does_not_change_other_play(self):
        text = """- &shared
  hosts: all
  tasks:
    - debug: {var: old}
- *shared
"""
        result, hits = scan(text, ["old"], ["fresh"], play=0)
        self.assertEqual(result, text)
        self.assertIn("reason", hits[0])

    def test_malformed_yaml_rejected_safely(self):
        with self.assertRaisesRegex(ValueError, "YAML"):
            scan("unclosed: [", ["old"], ["fresh"])

