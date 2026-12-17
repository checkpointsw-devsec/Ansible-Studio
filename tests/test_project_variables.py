from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from studio.variables.project_variables import Definitions
from studio.project.source_workspace import save_sources


class ProjectVariableTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name, text in {
            "vars/shared.yml": "# header\nservice_port: 80\nother_port: 81\n",
            "plays/a.yml": ("- hosts: all\n  vars: {env: lab}\n  vars_files: [../vars/shared.yml]\n  tasks:\n"
                            "    - debug: {var: service_port}\n    - import_tasks: ../tasks/info.yml\n"
                            "    - template: {src: ../templates/a.j2, dest: /tmp/studio-example}\n"),
            "tasks/info.yml": "- debug: {msg: '{{ service_port }}'}\n",
            "templates/a.j2": "{{ service_port }}\n",
            "roles/web/defaults/main.yml": "# role\nlabel: web\n",
        }.items():
            f = self.root / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(text.encode())

    def put(self, name, text):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))

    def removal(self, defs, path, name, trail=None):
        record = next(r for r in defs.records if r["name"] == name and defs.owners[r["owner"]]["path"] == path
                      and (trail is None or defs.owners[r["owner"]]["trail"] == trail))
        owner = defs.owners[record["owner"]]
        request = dict(owner=owner["id"], revision=owner["revision"], name=name, operation="remove")
        report = defs.find(request)[0]
        request["review"] = report["revision"]
        return request, report

    def test_unrelated_playbook_is_not_a_replacement(self):
        self.put("app.yml", "- hosts: all\n  vars: {old_port: 80, local_port: 443}\n"
                 "  tasks:\n    - debug: {msg: '{{ old_port }}'}\n")
        self.put("other.yml", "- hosts: all\n  vars: {admin_port: 8443}\n")
        defs = Definitions(self.root)
        request, choices = self.removal(defs, "app.yml", "old_port")
        self.assertEqual(choices["replacements"], [dict(name="local_port", uses=1)])
        with self.assertRaisesRegex(ValueError, "no verified uses"):
            defs.change(dict(request, replacement="admin_port"))
        result = defs.change(dict(request, replacement="local_port"))
        self.assertNotIn("old_port", result["changes"]["app.yml"])
        self.assertIn("{{ local_port }}", result["changes"]["app.yml"])
        row = defs.find(request, "local_port")[0]["references"][0]
        self.assertEqual(row["callers"][0]["sources"][0]["path"], "app.yml")

    def test_shared_source_requires_a_replacement_in_each_caller(self):
        self.put("vars/ports.yml", "old_port: 80\n")
        self.put("tasks/port.yml", "- debug: {var: old_port}\n")
        shared = "- hosts: all\n  vars_files: [vars/ports.yml]\n"
        self.put("first.yml", shared + "  vars: {new_port: 443}\n  tasks:\n"
                 "    - debug: {var: old_port}\n    - import_tasks: tasks/port.yml\n")
        second = shared + "  tasks:\n    - import_tasks: tasks/port.yml\n"
        self.put("second.yml", second)
        defs = Definitions(self.root)
        request, _ = self.removal(defs, "vars/ports.yml", "old_port")
        report, changes = defs.find(request, "new_port")
        self.assertEqual((report["eligible"], report["remaining"]), (1, 1))
        hit = next(r for r in report["references"] if r["path"] == "tasks/port.yml")
        callers = {c["path"]: c for c in hit["callers"]}
        self.assertEqual(callers["first.yml"]["sources"][0]["path"], "first.yml")
        self.assertIn("No reachable", callers["second.yml"]["reason"])
        self.assertEqual(set(changes), {"first.yml"})
        with self.assertRaisesRegex(ValueError, "Keep the definition"):
            defs.change(dict(request, replacement="new_port"))
        partial = defs.change(dict(request, replacement="new_port", keepDefinition=True))
        self.assertTrue(partial["keptDefinition"])
        self.assertEqual(set(partial["changes"]), {"first.yml"})
        defs = Definitions(self.root, {"second.yml": second.replace("  tasks:", "  vars: {new_port: 8443}\n  tasks:")})
        request, _ = self.removal(defs, "vars/ports.yml", "old_port")
        complete = defs.change(dict(request, replacement="new_port"))
        self.assertEqual(set(complete["changes"]), {"vars/ports.yml", "first.yml", "tasks/port.yml"})

    def test_nested_blocks_and_recursive_replacement(self):
        self.put("blocks.yml", "- hosts: all\n  vars:\n    old_port: 80\n    derived_port: '{{ old_port }}'\n"
                 "  tasks:\n    - block:\n        - debug: {var: old_port}\n      vars: {block_port: 81}\n"
                 "    - debug: {var: old_port}\n")
        defs = Definitions(self.root)
        request, _ = self.removal(defs, "blocks.yml", "old_port")
        block, changed = defs.find(request, "block_port")
        self.assertEqual((block["eligible"], block["remaining"]), (1, 2))
        self.assertEqual(changed["blocks.yml"].count("var: block_port"), 1)
        derived, changes = defs.find(request, "derived_port")
        self.assertEqual((derived["eligible"], derived["remaining"]), (2, 1))
        self.assertIn("derived_port: '{{ old_port }}'", changes["blocks.yml"])
        reason = next(r["reason"] for r in derived["references"] if r.get("reason"))
        self.assertIn("own definition", reason)

    def test_role_parameters_and_defaults_flow_to_templates(self):
        self.put("role-caller.yml", "- hosts: all\n  vars: {old_label: original}\n  roles:\n"
                 "    - role: profile\n      vars: {role_label: configured}\n")
        self.put("roles/profile/tasks/main.yml", "- template: {src: banner.j2, dest: /tmp/studio-banner}\n")
        self.put("roles/profile/defaults/main.yml", "fallback_label: local\n")
        self.put("roles/profile/defaults/unused.yml", "unused_label: other\n")
        self.put("roles/profile/templates/banner.j2", "{{ old_label }}\n")
        defs = Definitions(self.root)
        request, report = self.removal(defs, "role-caller.yml", "old_label")
        choices = {r["name"] for r in report["replacements"]}
        self.assertTrue({"fallback_label", "role_label"} <= choices)
        self.assertNotIn("unused_label", choices)
        detail, edits = defs.find(request, "role_label")
        self.assertEqual(next(iter(edits.values())), "{{ role_label }}\n")
        self.assertEqual(detail["references"][0]["callers"][0]["sources"][0]["scope"], "role parameters")

    def test_include_loop_and_prior_fact_are_runtime_bindings(self):
        self.put("writer.yml", "- hosts: all\n  vars: {old_alias: base, desired: static}\n"
                 "  tasks:\n    - debug: {var: old_alias}\n"
                 "    - include_tasks: tasks/read-alias.yml\n      loop: [one]\n      loop_control: {loop_var: old_alias}\n"
                 "    - block:\n        - set_fact: {desired: changed}\n"
                 "    - import_tasks: tasks/after-write.yml\n")
        for file in ("read-alias", "after-write"):
            self.put("tasks/" + file + ".yml", "- debug: {var: old_alias}\n")
        defs = Definitions(self.root)
        request, _ = self.removal(defs, "writer.yml", "old_alias")
        report, changes = defs.find(request, "desired")
        self.assertEqual((report["eligible"], report["remaining"]), (1, 2))
        self.assertEqual(set(changes), {"writer.yml"})
        for hit in report["references"]:
            if hit["path"].startswith("tasks/"):
                self.assertIn("runtime", hit["reason"])

    def test_play_roles_and_free_form_facts_can_shadow_the_replacement(self):
        self.put("role-writes.yml", "- hosts: all\n  vars: {old_alias: base, desired: static}\n"
                 "  pre_tasks:\n    - debug: {var: old_alias}\n  roles: [writer, reader]\n"
                 "  tasks:\n    - debug: {var: old_alias}\n")
        self.put("roles/writer/tasks/main.yml", "- set_fact: desired=configured\n")
        self.put("roles/reader/tasks/main.yml", "- debug: {var: old_alias}\n")
        defs = Definitions(self.root)
        request, _ = self.removal(defs, "role-writes.yml", "old_alias")
        report, changes = defs.find(request, "desired")
        self.assertEqual((report["eligible"], report["remaining"]), (1, 2))
        self.assertIn("pre_tasks:\n    - debug: {var: desired}", changes["role-writes.yml"])
        self.assertNotIn("roles/reader/tasks/main.yml", changes)

    def test_import_only_caller_and_dynamic_include_report(self):
        self.put("leaf.yml", "- hosts: all\n  vars: {old_name: a, direct_name: b}\n"
                 "  tasks:\n    - debug: {var: old_name}\n")
        self.put("entry.yml", "- import_playbook: leaf.yml\n  vars: {from_entry: supplied}\n")
        defs = Definitions(self.root)
        request, report = self.removal(defs, "leaf.yml", "old_name")
        self.assertNotIn("from_entry", {r["name"] for r in report["replacements"]})
        self.assertIn("from_entry", report["conditional"])
        check = defs.find(request, "from_entry")[0]["references"][0]
        self.assertEqual({c["path"] for c in check["callers"]}, {"entry.yml", "leaf.yml"})
        self.assertTrue(check["reason"])
        self.put("tasks/dynamic.yml", "- debug: {var: old_name}\n")
        self.put("a-dynamic.yml", "- hosts: all\n  tasks:\n    - include_tasks: 'tasks/{{ selected }}.yml'\n")
        self.put("leaf.yml", "- hosts: all\n  vars: {old_name: a, direct_name: b}\n"
                 "  tasks:\n    - debug: {var: old_name}\n    - import_tasks: tasks/dynamic.yml\n")
        defs = Definitions(self.root)
        request, _ = self.removal(defs, "leaf.yml", "old_name")
        check = defs.find(request, "direct_name")[0]
        row = next(r for r in check["references"] if r["path"] == "tasks/dynamic.yml")
        self.assertTrue(row["reason"])
        self.assertTrue(any("runtime" in c.get("reason", "") for c in row["callers"]))

    def test_transitive_expression_dependency_keeps_the_original(self):
        self.put("expression.yml", "- hosts: all\n  vars:\n    old_value: 80\n"
                 "    bridge: '{{ old_value }}'\n    destination: '{{ bridge }}'\n"
                 "  tasks:\n    - debug: {var: old_value}\n")
        defs = Definitions(self.root)
        request, _ = self.removal(defs, "expression.yml", "old_value")
        report, changes = defs.find(request, "destination")
        self.assertEqual((report["eligible"], report["remaining"]), (1, 1))
        self.assertIn("bridge: '{{ old_value }}'", changes["expression.yml"])
        self.assertIn("var: destination", changes["expression.yml"])

    def test_inventory_specific_replacement_cannot_break_another_inventory(self):
        self.put("deploy.yml", "- hosts: web01\n  tasks:\n    - debug: {var: old_port}\n")
        lab, prod = "inventories/lab/hosts.yml", "inventories/prod/hosts.yml"
        self.put(lab, "all:\n  hosts:\n    web01: {old_port: 80, lab_port: 443}\n")
        defs = Definitions(self.root)
        request, choices = self.removal(defs, lab, "old_port")
        self.assertIn("lab_port", {r["name"] for r in choices["replacements"]})
        self.assertEqual(defs.find(request, "lab_port")[0]["references"][0]["callers"][0]["inventory"], lab)
        self.put(prod, "all:\n  hosts:\n    web01: {old_port: 81, prod_port: 8443}\n")
        defs = Definitions(self.root)
        request, choices = self.removal(defs, lab, "old_port")
        self.assertIn("lab_port", choices["conditional"])
        self.assertNotIn("prod_port", choices["conditional"])
        check, changes = defs.find(request, "lab_port")
        self.assertEqual(changes, {})
        self.assertEqual({c["inventory"] for c in check["references"][0]["callers"]}, {lab, prod})
        with self.assertRaisesRegex(ValueError, "no verified uses"):
            defs.change(dict(request, replacement="lab_port", keepDefinition=True))

    def test_no_log_block_preserves_unreviewed_references(self):
        self.put("protected-task.yml", "- hosts: all\n  vars: {old_alias: base, desired: value}\n"
                 "  tasks:\n    - debug: {var: old_alias}\n    - block:\n"
                 "        - debug: {var: old_alias}\n      no_log: true\n")
        defs = Definitions(self.root)
        request, _ = self.removal(defs, "protected-task.yml", "old_alias")
        report, changes = defs.find(request, "desired")
        self.assertEqual((report["eligible"], report["remaining"]), (1, 1))
        self.assertEqual(changes["protected-task.yml"].count("var: old_alias"), 1)
        self.assertTrue(any("Protected" in r.get("reason", "") for r in report["references"]))

    def test_select_unopened_playbook_and_role_defaults(self):
        defs = Definitions(self.root)
        for scope, name in (("role defaults", "label"), ("play", "env")):
            own = next(o for o in defs.owners.values() if o["scope"] == scope)
            change = defs.change(
                dict(owner=own["id"], revision=own["revision"], name=name, value="updated", operation="edit")
            )
            self.assertIn("updated", change["changes"][own["path"]])
        own = next(o for o in defs.owners.values() if o["scope"] == "task" and o["path"] == "plays/a.yml")
        change = defs.change(
            dict(owner=own["id"], revision=own["revision"], name="limit_count", value=3, operation="add")
        )
        self.assertIn("limit_count: 3", change["changes"][own["path"]])

    def test_staged_removal_replacement_and_stale_review(self):
        defs = Definitions(self.root)
        own = next(o for o in defs.owners.values() if o["path"] == "vars/shared.yml")
        request = dict(
            owner=own["id"],
            revision=own["revision"],
            name="service_port",
            operation="remove",
            replacement="other_port",
        )
        report, _ = defs.find(request)
        self.assertEqual(
            {r["path"] for r in report["references"]}, {"plays/a.yml", "tasks/info.yml", "templates/a.j2"}
        )
        request["review"] = report["revision"]
        result = defs.change(request)
        self.assertEqual(
            set(result["changes"]), {"vars/shared.yml", "plays/a.yml", "tasks/info.yml", "templates/a.j2"}
        )
        self.assertIn("# header", result["changes"]["vars/shared.yml"])
        stale = Definitions(self.root, {"templates/a.j2": "another {{ service_port }}\n"})
        with self.assertRaisesRegex(ValueError, "changed"):
            stale.change(request)
        save_sources(self.root, result["changes"], result["before"], save=True)
        self.assertEqual((self.root / "templates/a.j2").read_text(), "{{ other_port }}\n")

    def test_same_name_in_another_scope_is_reported_for_manual_review(self):
        defs = Definitions(self.root, {"host_vars/web.yml": "service_port: 8080\n"})
        own = next(o for o in defs.owners.values() if o["path"] == "vars/shared.yml")
        report, updates = defs.find({"name": "service_port", "owner": own["id"]}, "other_port")
        self.assertEqual(len(report["definitions"]), 2)
        self.assertTrue(all(r.get("reason") for r in report["references"]))
        self.assertEqual(updates, {})
