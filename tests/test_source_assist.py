from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from studio.analysis.source_assist import parameters, symbols, syntax
from unittest.mock import Mock


class SourceAssistanceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_yaml_column_jinja_physical_lines_and_duplicate_keys(self):
        for text in ("one: 1\none: 2\n", "a: [1,\nsecond: [\n"):
            result = syntax("vars/data.yml", text)["issues"]
            self.assertEqual(result[0]["kind"], "YAML")
            self.assertGreaterEqual(result[0]["line"], 2)
            self.assertGreaterEqual(result[0]["column"], 1)
        for style in (">", "|"):
            result = syntax("site.yml", "- debug:\r\n    msg: " + style + "\r\n      A heading\r\n      {{ app. }}\r\n")
            self.assertEqual([(i["kind"], i["line"]) for i in result["issues"]], [("Jinja", 4)])

    def test_template_and_conditions_are_parsed_offline(self):
        tpl = "{% raw %}{{ incomplete.{% endraw %}\n{# {{ ignored. }} #}\n{{ region. }}\n"
        self.assertEqual(syntax("templates/show.j2", tpl)["issues"][0]["line"], 3)
        data = '- debug: {msg: "{{ lookup(\'file\', \'missing.txt\') }}"}\n  when:\n    - (enabled and\n'
        self.assertEqual(syntax("tasks/a.yml", data)["issues"][0]["line"], 3)
        self.assertFalse(syntax("tasks/a.yml", '- debug: {msg: "{{ lookup(\'file\', \'missing.txt\') }}"}\n')["issues"])

    def test_protected_content_is_withheld(self):
        text = '- debug: {msg: "{{ private. }}"}\n  no_log: true\n- debug: {msg: "{{ invalid. }}"}\n'
        issues = syntax("site.yml", text)["issues"]
        self.assertEqual([x["line"] for x in issues], [3])
        self.assertNotIn("private", str(issues))
        self.assertEqual(syntax("site.yml", text)["hidden"], [[1,2]])
        self.assertTrue(syntax("vars/secure.yml", "$ANSIBLE_VAULT;1.1;AES256\n")["withheld"])

    def test_symbols_reflect_drafts_owners_nested_fields_and_runtime_assignments(self):
        self.put("vars/values.yml", "region: east\napp: {port: 80, protocol: http}\n")
        self.put("site.yml", "- hosts: localhost\n  vars: {region: west}\n  tasks:\n    - debug: {}\n      register: app_result\n    - set_fact: {app_number: 1}\n")
        req = {"path": "site.yml", "query": "region", "exact": True}
        rows = symbols(self.root, req)["items"]
        self.assertEqual([(r["path"],r["line"]) for r in rows], [("site.yml",2),("vars/values.yml",1)])
        req.update(query="app.p",exact=False,drafts={"vars/values.yml":"app: {port: 9000, private_key: dummy}\n"})
        items = symbols(self.root,req)["items"]
        self.assertFalse(any("private_key" in r["name"] for r in items))
        req["drafts"]={"vars/values.yml":"app: {port: 9000, policy: owner}\n"}
        self.assertEqual([r["name"] for r in symbols(self.root,req)["items"]], ["app.policy", "app.port"])
        req["query"]="app_"
        rows = symbols(self.root,req)["items"]
        self.assertEqual({r["name"] for r in rows}, {"app_result","app_number"})
        self.assertNotIn("9000",str(rows))

    def test_template_bindings_have_lexical_lifetimes_and_caller_labels(self):
        template = "{% set place = 'x' %}\n{% for region in zones %}\n{{ region }}\n{% endfor %}\n{{ place }}\n"
        self.put("templates/demo.j2", template)
        self.put("site.yml", "- hosts: all\n  vars: {place: remote, extra_name: 1}\n  tasks:\n    - template: {src: demo.j2, dest: out}\n")
        self.put("unused.yml", "- hosts: all\n  vars: {extra_name: 2}\n  tasks: []\n")
        req = {"path":"templates/demo.j2","line":3,"column":3,"exact":True,"query":"region"}
        self.assertEqual([(r["line"],r["visibility"]) for r in symbols(self.root,req)["items"]], [(2,"local")])
        req.update(line=5)
        self.assertEqual(symbols(self.root,req)["items"], [])
        req.update(query="extra_name")
        self.assertEqual([(r["path"],r["visibility"]) for r in symbols(self.root,req)["items"]],
                         [("site.yml","caller"),("unused.yml","project")])

    def test_loop_bindings_nested_definition_lines_and_unsafe_scalars(self):
        self.put("vars/values.yml", "app:\n  server:\n    port: 80\n")
        self.put("site.yml", "- hosts: all\n  vars_files: [vars/values.yml]\n  tasks:\n    - debug: {msg: '{{ peer }}'}\n      loop: [one]\n      loop_control: {loop_var: peer}\n")
        req={"path":"site.yml","line":4,"query":"peer","exact":True}
        self.assertEqual([(r["line"],r["visibility"]) for r in symbols(self.root,req)["items"]], [(6,"local")])
        req["query"]="app.server.port"
        self.assertEqual(symbols(self.root,req)["items"][0]["line"],3)
        self.assertEqual(syntax("vars/demo.yml","when: Thursday afternoon\nliteral: !unsafe '{{ unfinished.'\n")["issues"],[])
        self.assertEqual(syntax("site.yml","- debug:\n    msg: '{{ \"test\" | default(''abc'') }}'\n")["issues"],[])

    def test_documented_options_check_aliases_nested_args_and_dynamic_values(self):
        catalog=Mock()
        catalog.detail.return_value={"name":"demo.test.item","source":"installed","options":{
            "state":{"type":"str","choices":["ready","pending"],"aliases":["mode"]},
            "children":{"type":"list","suboptions":{"label":{"type":"str"}}}}}
        text="- demo.test.item:\n    mode: ready\n    typo: hi\n    children: [{bad: one}]\n  args:\n    state: wrong\n- demo.test.item: {state: '{{ state_var }}'}\n- demo.test.item: {private_field: dummy}\n  no_log: true\n"
        rows=parameters(catalog,"tasks/demo.yml",text)["issues"]
        self.assertEqual([r["line"] for r in rows],[3,4,6])
        self.assertNotIn("dummy",str(rows))
        self.assertNotIn("wrong",str(rows))
        catalog.detail.return_value["source"]="project"
        self.assertEqual(parameters(catalog,"tasks/demo.yml",text)["issues"],[])
        self.assertEqual(parameters(catalog,"tasks/demo.yml","not: [valid")["issues"],[])

    def test_no_log_parent_and_secret_values_are_excluded(self):
        self.put("tasks/private.yml", "- block:\n    - set_fact: {hidden_marker: 42}\n  no_log: true\n")
        self.put("vars/inputs.yml", "hidden_password: fixture\n")
        rows=symbols(self.root,{"path":"site.yml","query":"hidden_"})["items"]
        self.assertEqual(rows, [])
        self.assertIn("upper", [r["name"] for r in symbols(self.root,{"path":"file.j2","query":"upp","kind":"filter"})["items"]])
