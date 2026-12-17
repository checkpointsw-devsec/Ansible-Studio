from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from studio.variables.effective_values import effective


class EffectiveValuesTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.put("deploy.yml", "- hosts: web\n  roles: [web]\n  tasks:\n    - debug: {var: service_port}\n")
        self.put("roles/web/tasks/main.yml", "- debug: {msg: ok}\n")
        self.put("roles/web/defaults/main.yml", "service_port: 80\n")
        for env, port in (("lab", 8080), ("prod", 443)):
            self.put(
                f"inventories/{env}/hosts.yml",
                "all:\n  children:\n    web:\n      hosts:\n        web01: {}\n",
            )
            self.put(f"inventories/{env}/group_vars/web.yml", f"service_port: {port}\n")

    def put(self, name, text):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode())

    def query(self, env="lab", **args):
        return effective(
            self.root,
            dict(
                name="service_port",
                inventory=f"inventories/{env}/hosts.yml",
                host="web01",
                playbook="deploy.yml",
                **args,
            ),
        )

    def test_block_assignment_is_effective_only_after_the_producer(self):
        self.put("deploy.yml", "- hosts: web\n  vars: {service_port: 80}\n  tasks:\n"
                 "    - name: Before\n      debug: {var: service_port}\n"
                 "    - name: Configure\n      block:\n"
                 "        - name: Set port\n          set_fact: {service_port: 443}\n"
                 "        - name: Inside\n          debug: {var: service_port}\n"
                 "    - name: After\n      debug: {var: service_port}\n")
        meta = self.query()
        sites = {s["name"]: s for s in meta["sites"]}
        for task, expected in (("Before", 80), ("Set port", 80), ("Inside", 443), ("After", 443)):
            view = self.query(site=sites[task]["id"])
            self.assertTrue(view["resolved"], view["unknown"])
            self.assertEqual(view["candidates"][0]["value"], expected)
            if expected == 443:
                self.assertEqual((view["candidates"][0]["path"], view["candidates"][0]["line"]), ("deploy.yml", 9))

    def test_conditional_and_replaced_fact_have_distinct_paths(self):
        self.put("deploy.yml", "- hosts: web\n  vars: {service_port: 80}\n  tasks:\n"
                 "    - block:\n        - set_fact: {service_port: 443}\n      when: tls_enabled\n"
                 "    - name: Conditional consumer\n      debug: {var: service_port}\n"
                 "    - set_fact: {service_port: 8443}\n    - set_fact: {service_port: 9999}\n      when: false\n"
                 "    - name: Final consumer\n      debug: {var: service_port}\n")
        middle = self.query(task=1)
        self.assertFalse(middle["resolved"])
        self.assertTrue(any("when" in r for r in middle["unknown"]))
        self.assertEqual([r["value"] for r in middle["candidates"] if r["possible"]], [443, 80])
        end = self.query(task=4)
        self.assertTrue(end["resolved"], end["unknown"])
        self.assertEqual([r["value"] for r in end["candidates"] if r["possible"]], [8443])

    def test_shared_consumer_exposes_both_callers_and_source_locations(self):
        self.put("tasks/producer.yml", "- name: Choose port\n  set_fact: {service_port: 443}\n")
        self.put("tasks/read.yml", "- name: Report port\n  debug: {var: service_port}\n")
        self.put("deploy.yml", "- hosts: web\n  tasks:\n    - import_tasks: tasks/producer.yml\n    - import_tasks: tasks/read.yml\n")
        self.put("other.yml", "- hosts: web\n  vars: {service_port: 80}\n  tasks:\n    - include_tasks: tasks/read.yml\n")
        result = self.query(at={"path": "tasks/read.yml", "line": 2})
        self.assertFalse(result["resolved"])
        self.assertEqual({r["playbook"]:r["candidates"][0]["value"] for r in result["alternatives"]},
                         {"deploy.yml": 443, "other.yml": 80})
        selected = next(c for c in result["callers"] if c["playbook"] == "deploy.yml")
        precise = self.query(at={"path":"tasks/read.yml","line":2}, caller=selected["id"])
        self.assertTrue(precise["resolved"])
        self.assertEqual((precise["candidates"][0]["path"], precise["candidates"][0]["line"]), ("tasks/producer.yml", 2))
        self.assertEqual(precise["consumer"]["via"], [dict(path="deploy.yml", line=4)])

    def test_registered_output_dynamic_include_and_protection(self):
        self.put("deploy.yml", "- hosts: web\n  vars: {service_port: 80}\n  tasks:\n"
                 "    - debug: {msg: ready}\n      register: service_port\n    - debug: {var: service_port}\n"
                 "    - include_tasks: '{{ selected }}.yml'\n    - debug: {var: service_port}\n"
                 "    - block:\n        - set_fact: {service_port: private_fixture_value}\n      no_log: true\n"
                 "    - debug: {var: service_port}\n")
        registered = self.query(task=1)
        self.assertFalse(registered["resolved"])
        self.assertEqual(registered["candidates"][0]["scope"], "register")
        self.assertTrue(registered["candidates"][0]["runtime"])
        dynamic = self.query(task=3)
        self.assertTrue(any("include" in r.lower() for r in dynamic["unknown"]))
        private = self.query(task=5)
        self.assertFalse(private["resolved"])
        self.assertTrue(private["candidates"][0]["protected"])
        self.assertNotIn("private_fixture_value", str(private))
        self.assertTrue(self.query(task=5, extra={"service_port": 9000})["resolved"])

    def test_preceding_plays_include_vars_and_nested_local_values(self):
        self.put("vars/ports.yml", "service_port: 8081\n")
        self.put("deploy.yml", "- hosts: web\n  tasks:\n    - include_vars: vars/ports.yml\n"
                 "- hosts: web\n  tasks:\n    - block:\n        - debug: {var: service_port}\n"
                 "          vars: {service_port: 82}\n      vars: {service_port: 81}\n")
        view = self.query(play=1, at={"path":"deploy.yml","line":7})
        self.assertTrue(view["resolved"], view["unknown"])
        self.assertEqual([(r["scope"],r["value"]) for r in view["candidates"]][:3],
                         [("include_vars",8081),("task",82),("block vars",81)])

    def test_import_only_entry_and_repeated_includes_have_separate_occurrences(self):
        self.put("tasks/read.yml", "- name: Read current port\n  debug: {var: service_port}\n")
        self.put("tasks/assign.yml", "- set_fact: {service_port: 9443}\n")
        self.put("deploy.yml", "- hosts: web\n  vars: {service_port: 80}\n  tasks:\n"
                 "    - import_tasks: tasks/read.yml\n    - block:\n        - set_fact: {service_port: 443}\n"
                 "    - import_tasks: tasks/read.yml\n    - include_tasks: tasks/read.yml\n      vars: {service_port: 8443}\n"
                 "    - import_tasks: tasks/read.yml\n      vars: {service_port: 7443}\n"
                 "    - import_tasks: tasks/assign.yml\n    - import_tasks: tasks/read.yml\n")
        self.put("entry.yml", "- import_playbook: deploy.yml\n  vars: {service_port: 9090}\n")
        args = dict(name="service_port", host="web01", inventory="inventories/lab/hosts.yml")
        comparison = effective(self.root, dict(args, at={"path":"tasks/read.yml","line":2}))
        results = {}
        for call in comparison["alternatives"]:
            self.assertTrue(call["resolved"],call["unknown"])
            results.setdefault(call["playbook"], []).append(call["candidates"][0]["value"])
        self.assertEqual(results, {"deploy.yml":[80,443,8443,443,9443], "entry.yml":[9090,443,8443,443,9443]})
        selected = effective(self.root, dict(args, playbook="entry.yml"))
        self.assertIn("entry.yml",selected["playbooks"])
        self.assertEqual(selected["plays"][0]["path"],"deploy.yml")

    def test_skipped_registered_output_and_free_form_assignments(self):
        self.put("deploy.yml", "- hosts: web\n  vars: {service_port: 80}\n  tasks:\n"
                 "    - set_fact: other_name=value\n    - debug: {var: service_port}\n"
                 "    - debug: {msg: ignored}\n      when: false\n      register: service_port\n"
                 "    - debug: {var: service_port}\n")
        self.assertTrue(self.query(task=1)["resolved"])
        result = self.query(task=3)
        self.assertFalse(result["resolved"])
        self.assertEqual(result["candidates"][0]["scope"],"register")

    def test_loop_aliases_are_local_to_the_dynamic_include(self):
        self.put("deploy.yml", "- hosts: web\n  vars: {service_port: 80}\n  tasks:\n"
                 "    - include_tasks: tasks/inner.yml\n      loop: [443, 8443]\n"
                 "      loop_control: {loop_var: service_port}\n    - debug: {var: service_port}\n")
        self.put("tasks/inner.yml","- name: Per iteration\n  debug: {var: service_port}\n")
        inside = self.query(at={"path":"tasks/inner.yml","line":2})
        self.assertFalse(inside["resolved"])
        self.assertEqual(inside["candidates"][0]["scope"],"loop variable")
        outside = self.query(task=1)
        self.assertTrue(outside["resolved"])
        self.assertEqual(outside["candidates"][0]["value"],80)

    def test_notified_role_handler_can_change_value_before_post_tasks(self):
        self.put("deploy.yml", "- hosts: web\n  vars: {service_port: 80}\n  roles: [web]\n"
                 "  post_tasks:\n    - name: After handlers\n      debug: {var: service_port}\n")
        self.put("roles/web/tasks/main.yml", "- debug: {msg: ready}\n  changed_when: detected\n  notify: use TLS\n")
        self.put("roles/web/handlers/main.yml","- name: Set TLS port\n  listen: use TLS\n  set_fact: {service_port: 443}\n"
                 "- name: Never requested\n  set_fact: {service_port: 9999}\n")
        result = self.query(at={"path":"deploy.yml","line":6})
        self.assertFalse(result["resolved"])
        self.assertEqual([r["value"] for r in result["candidates"] if r["possible"]],[443,80])
        self.assertIn("roles/web/handlers/main.yml",{r["path"] for r in result["candidates"]})

    def test_apply_conditions_and_vars_on_dynamic_include(self):
        self.put("deploy.yml", "- hosts: web\n  vars: {service_port: 80}\n  tasks:\n"
                 "    - include_tasks:\n        file: tasks/tls.yml\n        apply:\n"
                 "          vars: {port_label: configured}\n          when: tls_enabled\n"
                 "    - debug: {var: service_port}\n")
        self.put("tasks/tls.yml", "- debug: {var: port_label}\n- set_fact: {service_port: 443}\n")
        view = self.query(task=1)
        self.assertFalse(view["resolved"])
        self.assertEqual([r["value"] for r in view["candidates"] if r["possible"]],[443,80])
        label = effective(self.root, dict(name="port_label",host="web01",inventory="inventories/lab/hosts.yml",
                                          at={"path":"tasks/tls.yml","line":1}))
        self.assertEqual(label["candidates"][0]["value"],"configured")

    def test_stale_site_and_unreachable_consumer_are_identified(self):
        self.put("deploy.yml", "- hosts: web\n  tasks:\n    - name: Old consumer\n      debug: {var: service_port}\n")
        old_site = self.query()["site"]
        self.put("deploy.yml", "- hosts: web\n  tasks:\n    - name: New consumer\n      debug: {var: service_port}\n      when: false\n")
        stale = self.query(site=old_site)
        self.assertTrue(stale["missingSite"])
        self.assertIsNone(stale["consumer"])
        current = self.query(extra={"service_port": 42})
        self.assertFalse(current["resolved"])
        self.assertTrue(any("consuming task is skipped" in r for r in current["unknown"]))

    def test_effective_value_inside_protected_block_hides_all_values(self):
        self.put("deploy.yml","- hosts: web\n  vars: {service_port: confidential_fixture}\n  tasks:\n"
                 "    - block:\n        - debug: {var: service_port}\n      no_log: true\n")
        view = self.query(at={"path":"deploy.yml","line":5})
        self.assertTrue(view["consumer"]["protected"])
        self.assertFalse(view["resolved"])
        self.assertTrue(all(c["value"] is None for c in view["candidates"]))
        self.assertNotIn("confidential_fixture",str(view))

    def test_two_call_sites_on_one_yaml_line_have_distinct_ids(self):
        self.put("deploy.yml","- hosts: web\n  tasks: [{include_tasks: tasks/read.yml, vars: {service_port: 80}}, "
                 "{include_tasks: tasks/read.yml, vars: {service_port: 443}}]\n")
        self.put("tasks/read.yml","- debug: {var: service_port}\n")
        shared = self.query(at={"path":"tasks/read.yml","line":1})
        self.assertEqual(len({c["id"] for c in shared["callers"]}),2)
        for option, expected in zip(shared["callers"],(80,443)):
            selected = self.query(at={"path":"tasks/read.yml","line":1},caller=option["id"])
            self.assertTrue(selected["resolved"])
            self.assertEqual(selected["candidates"][0]["value"],expected)

    def test_equal_known_values_across_callers_are_resolved(self):
        for caller in ("deploy.yml","second.yml"):
            self.put(caller,"- hosts: web\n  vars: {service_port: 443}\n  tasks:\n    - import_tasks: tasks/read.yml\n")
        self.put("tasks/read.yml","- debug: {var: service_port}\n")
        both = self.query(at={"path":"tasks/read.yml","line":1})
        self.assertTrue(both["resolved"])
        self.assertIn("2 calling contexts",both["agreement"])
        self.assertEqual(len(both["alternatives"]),2)

    def test_inventory_isolation_and_precedence(self):
        for env, port in (("lab", 8080), ("prod", 443)):
            view = self.query(env)
            self.assertTrue(view["resolved"])
            self.assertEqual([x["value"] for x in view["candidates"]], [port, 80])
        self.put("inventories/lab/host_vars/web01.yml", "service_port: 8443\n")
        self.assertEqual(self.query()["candidates"][0]["value"], 8443)
        self.assertEqual(self.query(extra={"service_port": 1234})["candidates"][0]["scope"], "extra vars")
        self.assertEqual(self.query("prod")["candidates"][0]["value"], 443)

    def test_unloaded_role_files_and_invalid_inventory_are_excluded(self):
        self.put("inventories/broken.yml", "all: {vars: invalid}\n")
        self.put("roles/web/defaults/unused.yml", "service_port: 9000\n")
        result = self.query()
        self.assertNotIn("inventories/broken.yml", result["inventories"])
        unavailable = self.query(launchUnknown=True)
        self.assertFalse(unavailable["resolved"])
        self.assertTrue(any("launch inputs" in reason for reason in unavailable["unknown"]))
        self.assertEqual([x["value"] for x in result["candidates"]], [8080, 80])

    def test_task_override_runtime_and_drafts(self):
        draft = "- hosts: web\n  tasks:\n    - set_fact: {service_port: 9000}\n    - debug: {var: service_port}\n      vars: {service_port: 7000}\n"
        view = self.query(drafts={"deploy.yml": draft}, task=1)
        self.assertTrue(view["resolved"], view["unknown"])
        self.assertEqual([(r["scope"], r["value"]) for r in view["candidates"]][:2],
                         [("set_fact", 9000), ("task", 7000)])
        self.assertTrue(
            self.query(drafts={"deploy.yml": draft}, task=1, extra={"service_port": 12})["resolved"]
        )
