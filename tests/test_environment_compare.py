"""Two environments must explain the same physical task using the same draft snapshot."""

import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from studio.variables.effective_values import effective
from studio.variables.environment_compare import compare_environments
from studio.variables.project_variables import Definitions


class EnvironmentComparisonTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.write("deploy.yml", "- hosts: web\n  gather_facts: false\n  tasks:\n    - import_tasks: tasks/read.yml\n")
        self.read = "- name: Report port\n  ansible.builtin.debug: {msg: 'STUDIO_PORT={{ service_port }}'}\n"
        self.write("tasks/read.yml", self.read)
        for env, port in (("lab", 8080), ("prod", 443)):
            self.write(f"inventories/{env}/hosts.yml",
                       "all:\n  children:\n    web:\n      hosts:\n        web01: {ansible_connection: local}\n"
                       "    other:\n      hosts:\n        worker: {ansible_connection: local}\n")
            self.write(f"inventories/{env}/group_vars/web.yml", f"# local to this inventory\nservice_port: {port}\n")
        meta = effective(self.root, {"playbook":"deploy.yml", "at":{"path":"tasks/read.yml", "line":2}})
        site = meta["consumer"]
        self.anchor = {key:site[key] for key in ("path","line","trail","name")}
        self.call = meta["callers"][0]["id"]

    def write(self, name, body):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    def query(self, left=None, right=None, **request):
        a = dict(inventory="inventories/lab/hosts.yml", host="web01", caller=self.call)
        b = dict(inventory="inventories/prod/hosts.yml", host="web01", caller=self.call)
        return compare_environments(self.root, dict({"name":"service_port","at":self.anchor,
                                    "left":dict(a, **(left or {})), "right":dict(b, **(right or {}))}, **request))

    def test_inventory_values_and_definition_location(self):
        data = self.query()
        self.assertEqual((data["values"], data["definitions"]), ("different","different"))
        self.assertEqual([data[s]["winner"]["value"] for s in ("left","right")], [8080,443])
        self.assertEqual((data["right"]["winner"]["path"],data["right"]["winner"]["line"]),
                         ("inventories/prod/group_vars/web.yml",2))
        self.assertEqual(data["left"]["consumer"]["id"],data["right"]["consumer"]["id"])
        self.assertEqual(data["right"]["hosts"], ["web01","worker"])

    def test_one_snapshot_including_unsaved_changes_never_writes_disk(self):
        path = "inventories/prod/group_vars/web.yml"
        before = (self.root / path).read_bytes()
        with patch("studio.variables.environment_compare.Definitions", wraps=Definitions) as factory:
            data = self.query(drafts={path:"service_port: 8080\n","templates/unrelated.j2":"still a draft"})
        self.assertEqual(factory.call_count,1)
        self.assertEqual((data["values"],data["definitions"]),("same","different"))
        self.assertEqual((self.root / path).read_bytes(),before)
        self.assertFalse((self.root / "templates/unrelated.j2").exists())

    def test_same_definition_and_semantic_types(self):
        self.write("deploy.yml", "- hosts: web\n  vars: {service_port: 80}\n  tasks:\n    - import_tasks: tasks/read.yml\n")
        match = self.query()
        self.assertEqual((match["values"],match["definitions"]),("same","same"))
        self.assertEqual(match["left"]["candidates"][1]["value"],8080)
        for first,second,expected in [(False,0,"different"),("0",0,"different"),(None,None,"same"),
                                     ({"a":1,"b":2},{"b":2,"a":1},"same"),([1,2],[2,1],"different")]:
            with self.subTest(first=first,second=second):
                data = self.query(left={"extra":{"service_port":first}},right={"extra":{"service_port":second}})
                self.assertEqual((data["values"],data["definitions"]),(expected,"launch"))

    def test_runtime_private_variables_and_non_target_host_are_independent(self):
        for opts,reason in [({"launchUnknown":True},"launch inputs"),({"host":"worker"},"does not target"),
                            ({"host":"missing"},"Select a host"),({"inventory":"absent.yml"},"static YAML")]:
            with self.subTest(opts=opts):
                view = self.query(right=opts)
                self.assertEqual(view["values"],"unknown")
                self.assertEqual(view["left"]["winner"]["value"],8080)
                self.assertIsNone(view["right"]["winner"])
                self.assertIn(reason," ".join(view["right"]["unknown"]))
        path = "inventories/prod/group_vars/web.yml"
        data = self.query(drafts={path:"service_port: '{{ runtime_choice }}'\n"})
        self.assertEqual(data["values"],"unknown")
        private = self.query(drafts={path:"service_port: {api_token: s3cr3t}\n"})
        self.assertEqual(private["values"],"unknown")
        self.assertNotIn("s3cr3t",json.dumps(private))
        hidden = self.query(drafts={"tasks/read.yml":self.read+"  no_log: true\n"})
        self.assertNotIn("8080",json.dumps(hidden))
        self.assertIsNone(hidden["left"]["winner"])

    def test_alternate_callers_and_missing_task(self):
        self.write("again.yml","- hosts: web\n  tasks:\n    - import_tasks: tasks/read.yml\n      vars: {service_port: 80}\n")
        multi = self.query(right={"caller":""})
        self.assertEqual(multi["values"],"unknown")
        self.assertEqual(len(multi["right"]["callers"]),2)
        alternate = next(item["id"] for item in multi["right"]["callers"] if item["playbook"]=="again.yml")
        paired = self.query(right={"caller":alternate})
        self.assertEqual(paired["right"]["winner"]["value"],80)
        self.assertEqual(paired["right"]["consumer"]["path"],paired["left"]["consumer"]["path"])
        for request in ({"right":{"caller":"old inclusion"}},{"drafts":{"tasks/read.yml":self.read.replace("Report port","New task")}}):
            stale = self.query(**request)
            self.assertIsNone(stale["right"]["winner"])
            self.assertEqual(stale["values"],"unknown")

    def test_mapping_fields_list_order_and_literal_key_names(self):
        left = {"addr.port":None,"zones":["east","west"],"tls":{"on":False},"count":1}
        right = {"addr.port":"443","zones":["east","south","west"],"tls":{"on":0},"count":1.0,"mode":"new"}
        view = self.query(left={"extra":{"service_port":left}},right={"extra":{"service_port":right}})
        fields = {tuple(row["path"]):(row["left"]["type"],row["right"]["type"]) for row in view["fields"]["rows"]}
        self.assertEqual(fields, {("addr.port",):("null","string"),("zones",1):("string","string"),
                                  ("zones",2):("absent","string"),("tls","on"):("boolean","integer"),
                                  ("count",):("integer","float"),("mode",):("absent","string")})
        self.assertFalse(view["fields"]["truncated"])
        many = self.query(left={"extra":{"service_port":{}}},right={"extra":{"service_port":{str(i):i for i in range(75)}}})
        self.assertTrue(many["fields"]["truncated"])
        self.assertEqual(len(many["fields"]["rows"]),60)

    def test_unavailable_variable_files_affect_only_the_relevant_environment(self):
        self.write("inventories/prod/group_vars/web.yml", "service_port: [\n")
        self.write("inventories/lab/host_vars/unrelated.yml", "broken: [\n")
        view = self.query()
        self.assertEqual(view["values"],"unknown")
        self.assertEqual(view["left"]["winner"]["value"],8080)
        self.assertTrue(any("prod/group_vars/web.yml" in reason for reason in view["right"]["unknown"]))
        self.write("deploy.yml", "- hosts: web\n  vars_files: [vars/missing.yml]\n  tasks:\n    - import_tasks: tasks/read.yml\n")
        view = self.query()
        self.assertTrue(any("referenced variable file is unavailable" in reason for reason in view["left"]["unknown"]))

    def test_preferred_host_follows_its_name_or_defaults_to_an_available_host(self):
        self.write("inventories/prod/hosts.yml","all:\n  children:\n    web:\n      hosts:\n        another: {}\n        web01: {}\n")
        self.assertEqual(self.query(right={"host":"","preferredHost":"web01"})["right"]["host"],"web01")
        self.assertEqual(self.query(right={"host":"","preferredHost":"stale"})["right"]["host"],"another")

    def test_exact_display_of_values_beyond_browser_integer_precision(self):
        precise=9007199254740993
        self.write("inventories/prod/group_vars/web.yml","service_port: "+str(precise)+"\n")
        result=self.query()
        self.assertEqual(result["right"]["display"],{"type":"integer","text":str(precise),"truncated":False})
        literal="x"*13000
        long=self.query(left={"extra":{"service_port":literal}})
        self.assertTrue(long["left"]["display"]["truncated"])
        self.assertLess(len(long["left"]["display"]["text"]),len(literal))
        self.assertNotIn(literal, json.dumps(long))
        self.assertTrue(long["left"]["winner"]["truncated"])

    def test_source_comments_relocate_the_same_task_and_include_occurrence(self):
        book=(self.root/"deploy.yml").read_text()
        result=self.query(drafts={"tasks/read.yml":"# new note\n"+self.read,"deploy.yml":"# another note\n"+book})
        self.assertEqual(result["at"]["line"],2)
        self.assertEqual(result["values"],"different")
        self.assertNotEqual(result["left"]["caller"],self.call)
        self.assertEqual(result["right"]["consumer"]["line"],2)

    def test_task_read_suggestions_respect_scope_and_no_log(self):
        self.write("tasks/read.yml","- name: Report port\n  debug: {var: service_port}\n  when: region == 'lab' and api_token is defined\n"
                                   "- name: Unrelated task\n  debug: {msg: '{{ other_input }}'}\n")
        view=self.query()
        self.assertEqual(view["right"]["taskNames"],["region","service_port"])
        self.assertNotIn("other_input",view["right"]["taskNames"])
        private=self.query(drafts={"tasks/read.yml":self.read+"  no_log: true\n"})
        self.assertEqual(private["left"]["taskNames"],[])

    def test_launch_text_preserves_integer_precision_and_float_types(self):
        result=self.query(left={"extraText":'{"service_port":9007199254740993}'},right={"extraText":'{"service_port":9007199254740992}'})
        self.assertEqual(result["values"],"different")
        self.assertEqual(result["left"]["display"]["text"],"9007199254740993")
        numeric=self.query(left={"extraText":'{"service_port":1.0}'},right={"extraText":'{"service_port":1}'})
        self.assertEqual([numeric[s]["display"]["type"] for s in ["left","right"]],["float","integer"])
        self.assertEqual(numeric["values"],"different")
        with self.assertRaisesRegex(ValueError,"finite"):
            self.query(left={"extraText":'{"service_port":1e999}'})

    def test_nonfinite_yaml_and_non_mapping_group_vars_are_indeterminate(self):
        path="inventories/prod/group_vars/web.yml"
        for text,reason in [("service_port: {upper: .inf}\n","finite JSON"),("- wrong document type\n","unavailable at")]:
            with self.subTest(text=text):
                self.write(path,text)
                result=self.query()
                json.dumps(result,allow_nan=False)
                self.assertEqual(result["values"],"unknown")
                self.assertIn(reason," ".join(result["right"]["unknown"]))

    def test_two_hosts_in_one_inventory_show_host_and_group_winners(self):
        inv="inventories/lab/hosts.yml"
        self.write(inv,"web:\n  hosts:\n    web01: {}\n    web02: {}\n")
        self.write("inventories/lab/host_vars/web02.yml","# One host override\nservice_port: 9090\n")
        view=self.query(right={"inventory":inv,"host":"web02"})
        self.assertEqual(view["values"],"different")
        self.assertEqual([view[k]["winner"]["scope"] for k in ("left","right")],["group file","host file"])
        self.assertEqual(view["right"]["candidates"][1]["value"],8080)
        self.assertEqual(view["right"]["winner"]["line"],2)

    def test_bad_launch_arguments_are_reported(self):
        for request in [{"right":{"extra":[]}},{"name":" "},{"at":{}},{"left":None,"name":42}]:
            with self.subTest(request=request),self.assertRaises(ValueError):
                self.query(**request)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "Needs a local Ansible control node")
    def test_both_reported_values_match_ansible(self):
        data = self.query()
        for side in ["left","right"]:
            selected = data[side]
            result = subprocess.run(["ansible-playbook","-i",selected["inventory"],"deploy.yml"],
                                    cwd=self.root, env={**os.environ,"ANSIBLE_HOME":str(self.root/".ansible"),"ANSIBLE_NOCOLOR":"1"},
                                    timeout=70, capture_output=True, text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("STUDIO_PORT="+str(selected["winner"]["value"]),result.stdout)
