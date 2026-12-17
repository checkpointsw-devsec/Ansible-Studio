"""Static variable picker metadata on local temporary projects."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from studio.project.project_data import _snapshot
from studio.variables.variable_sources import VariableSources


class VariableSourcesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = VariableSources(self.root)
        self.inventory = "inventories/training.yml"
        self.put(self.inventory, """---
all:
  vars:
    region: Lab
  hosts:
    DemoA:
      ansible_host: 192.0.2.1
    DemoB:
      ansible_host: 192.0.2.2
  children:
    servers:
      vars:
        status: inherited
      children:
        web:
          hosts:
            DemoA:
          vars:
            status: online
    databases:
      hosts:
        DemoB:
""")
        self.play = {"name": "Training", "hosts": "servers",
                     "vars_files": ["./vars/hosts.yml", "group_vars/all/vars.yml"]}
        self.put("group_vars/all/vars.yml", """---
region: East
resource_name_map:
  gateway: Router A
  sample_ips: [192.0.2.1, 192.0.2.2]
""")
        self.put("group_vars/web.yml", "concurrency: 0\n")
        self.put("group_vars/databases/config.yml", "status: remote\n")
        self.put("host_vars/DemoB/config.yml", "status: offline\n")
        self.put("inventories/host_vars/DemoA.yaml", "port: 443\n")
        self.put("vars/hosts.yml", """---
n: "{{ resource_name_map }}"
empty: ""
flag: false
not_defined:
example_hosts:
  - name: "{{ n.gateway }}"
    interfaces: [{subnet4: 192.0.2.1}]
""")
        self.put("vars/other.yml", "environment: staging\n")

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf-8")

    def collect(self, playbook="play.yml", drafts=None):
        metadata = self.source.collect(playbook, self.play, drafts)
        self.assertEqual(metadata["warnings"], [])
        return {(r["name"], r["source"], r["owner"]): r for r in metadata["records"]}

    def test_inventory_and_nested_groups(self):
        records = self.collect()
        self.assertTrue(records["ansible_host", self.inventory, "DemoA"]["applicable"])
        self.assertFalse(records["ansible_host", self.inventory, "DemoB"]["applicable"])
        self.assertEqual(records["region", self.inventory, "all"]["scope"], "overall")
        self.assertEqual(records["status", self.inventory, "web"]["scope"], "group")
        self.assertTrue(records["status", self.inventory, "web"]["applicable"])
        self.assertEqual(records["status", self.inventory, "servers"]["value"], "inherited")
        self.assertEqual(records["status", self.inventory, "web"]["value"], "online")
        self.assertTrue(records["port", "inventories/host_vars/DemoA.yaml", "DemoA"]["applicable"])
        self.assertFalse(records["status", "host_vars/DemoB/config.yml", "DemoB"]["applicable"])
        self.assertFalse(records["status", "group_vars/databases/config.yml", "databases"]["applicable"])

    def test_edit_paths_use_exact_inventory_keys_and_snapshot_revision(self):
        self.put("inventory.yml", """---
office:
  children:
    web:
      hosts:
        DemoA:
          settings: {port: 80}
        DemoB:
          settings: {port: 8080}
    backup:
      hosts:
        DemoA:
          settings: {port: 443}
""")
        saved = self.source.collect("play.yml", self.play)["records"]
        documents = {}
        for record in saved:
            source = record["source"]
            if source not in documents:
                documents[source] = self.source.files.open(source)
            document = documents[source]
            self.assertEqual(record["revision"], document["revision"])
            value = document["data"]
            for key in record["edit_path"]:
                value = value[key]
            self.assertEqual(value, record["value"])

        paths = {r["value"]["port"]: r["edit_path"] for r in saved if r["name"] == "settings"}
        self.assertEqual(paths[80], ["office", "children", "web", "hosts", "DemoA", "settings"])
        self.assertEqual(paths[8080], ["office", "children", "web", "hosts", "DemoB", "settings"])
        self.assertEqual(paths[443], ["office", "children", "backup", "hosts", "DemoA", "settings"])
        records = self.collect()
        self.assertEqual(records["status", self.inventory, "web"]["edit_path"],
                         ["all", "children", "servers", "children", "web", "vars", "status"])
        self.assertEqual(records["region", self.inventory, "all"]["edit_path"], ["all", "vars", "region"])
        self.assertEqual(records["n", "vars/hosts.yml", "Training"]["edit_path"], ["n"])

    def test_explicit_and_unloaded_files(self):
        self.play["vars_files"] = ["../vars/hosts.yml", r"..\group_vars\databases\config.yml"]
        records = self.collect("jobs/play.yml")
        row = records["status", "group_vars/databases/config.yml", "databases"]
        self.assertTrue(row["explicit"] and row["applicable"])
        self.assertEqual(row["scope"], "group")
        included = records["n", "vars/hosts.yml", "Training"]
        self.assertTrue(included["applicable"] and included["explicit"])
        self.assertEqual(included["scope"], "play")
        self.assertEqual(included["value"], "{{ resource_name_map }}")
        external = records["environment", "vars/other.yml", ""]
        self.assertFalse(external["applicable"])
        self.assertEqual(external["scope"], "file")

    def test_typed_values_and_aliases_remain_unevaluated(self):
        records = self.collect()
        self.assertIs(records["flag", "vars/hosts.yml", "Training"]["value"], False)
        self.assertEqual(records["empty", "vars/hosts.yml", "Training"]["value"], "")
        self.assertIsNone(records["not_defined", "vars/hosts.yml", "Training"]["value"])
        self.assertIs(type(records["concurrency", "group_vars/web.yml", "web"]["value"]), int)
        self.assertEqual(records["concurrency", "group_vars/web.yml", "web"]["value"], 0)
        hosts = records["example_hosts", "vars/hosts.yml", "Training"]["value"]
        self.assertEqual(hosts[0]["name"], "{{ n.gateway }}")
        self.assertEqual(hosts[0]["interfaces"][0]["subnet4"], "192.0.2.1")

    def test_target_patterns_and_unknowns(self):
        for target in ["web", "DemoA", "web:databases", ["web", "DemoB"], "all"]:
            with self.subTest(target=target):
                self.play["hosts"] = target
                records = self.collect()
                self.assertTrue(records["status", self.inventory, "servers"]["applicable"])
        for target in ["{{ runtime_target }}", "web:!DemoA", "DemoA::DB", ["web", None]]:
            self.play["hosts"] = target
            records = self.collect()
            self.assertIsNone(records["ansible_host", self.inventory, "DemoA"]["applicable"])
            self.assertTrue(records["region", self.inventory, "all"]["applicable"])

    def test_drafts_replace_saved_definitions_and_include_new_files(self):
        drafts = {
            "group_vars/all/vars.yml": {"region": "Draft"},
            self.inventory: {"servers": {"hosts": {"DemoB": {"ansible_host": "192.0.2.9"}}}},
            "host_vars/DemoB/more.yml": {"new_flag": True},
        }
        records = self.collect(drafts=drafts)
        region = records["region", "group_vars/all/vars.yml", "all"]
        self.assertTrue(region["draft"])
        self.assertEqual(region["edit_path"], ["region"])
        self.assertIsNone(region["revision"])
        self.assertEqual(records["ansible_host", self.inventory, "DemoB"]["edit_path"],
                         ["servers", "hosts", "DemoB", "ansible_host"])
        self.assertEqual(records["new_flag", "host_vars/DemoB/more.yml", "DemoB"]["edit_path"], ["new_flag"])
        self.assertEqual(region["value"], "Draft")
        self.assertNotIn(("resource_name_map", "group_vars/all/vars.yml", "all"), records)
        self.assertTrue(records["status", "host_vars/DemoB/config.yml", "DemoB"]["applicable"])
        self.assertTrue(records["new_flag", "host_vars/DemoB/more.yml", "DemoB"]["draft"])
        self.assertEqual(self.collect()["region", "group_vars/all/vars.yml", "all"]["value"], "East")
        self.assertFalse((self.root / "host_vars/DemoB/more.yml").exists())

    def test_nested_masks_and_credential_switch(self):
        self.put("vars/secure.yml", """---
ansible_checkpoint_use_api_key: true
ansible_password: ''
ansible_api_key: "{{ vault_training_key }}"
credentials: {user: hidden-login}
container:
  - ssh_pass: "{{ vault_example_password }}"
    apiToken: hidden-token
    enable_metrics: false
""")
        self.play["vars_files"].append("vars/secure.yml")
        records = self.collect()
        sensitive = {r["name"]: r for r in records.values() if r["source"] == "vars/secure.yml"}
        self.assertTrue(sensitive["ansible_api_key"]["secret"])
        self.assertNotIn("edit_path", sensitive["ansible_api_key"])
        self.assertNotIn("edit_path", sensitive["ansible_password"])
        self.assertFalse(sensitive["ansible_password"]["has_value"])
        self.assertIs(sensitive["ansible_checkpoint_use_api_key"]["value"], True)
        self.assertEqual(sensitive["container"]["value"][0]["ssh_pass"], "\u2022" * 6)
        payload = json.dumps(sensitive)
        for marker in ["vault_example_password", "vault_training_key", "hidden-login", "hidden-token"]:
            self.assertNotIn(marker, payload)

    def test_explicit_project_mappings_are_read_only_and_relative(self):
        self.put("env/common.yml", "tier: staging\nflag: false\n")
        self.put("shared.yml", "policy: Standard\n")
        self.put("jobs/local.yaml", "site: Berlin\n")
        self.put("jobs/unlisted.yml", "internal_only: true\n")
        self.play["vars_files"] = ["../env/common.yml", r"..\shared.yml", "./local.yaml"]
        records = self.collect("jobs/deploy.yml")
        row = records["tier", "env/common.yml", "Training"]
        self.assertTrue(row["applicable"] and row["explicit"])
        self.assertEqual(row["scope"], "play")
        self.assertNotIn("edit_path", row)
        self.assertEqual(records["site", "jobs/local.yaml", "Training"]["value"], "Berlin")
        self.assertIn(("policy", "shared.yml", "Training"), records)
        self.assertFalse(any(key[0] == "internal_only" for key in records))
        updated = self.collect("jobs/deploy.yml", {"env/common.yml": {"tier": "draft"}})
        self.assertTrue(updated["tier", "env/common.yml", "Training"]["draft"])
        self.assertNotIn("edit_path", updated["tier", "env/common.yml", "Training"])
        self.assertEqual(updated["tier", "env/common.yml", "Training"]["value"], "draft")
        self.assertNotIn(("flag", "env/common.yml", "Training"), updated)
        invalid = self.source.collect("jobs/deploy.yml", self.play, {"env/common.yml": {"password": "no"}})
        self.assertFalse(any(r["source"] == "env/common.yml" for r in invalid["records"]))
        with self.assertRaises(ValueError):
            self.source.files.open("env/common.yml")
        self.assertEqual((self.root / "env/common.yml").read_text(), "tier: staging\nflag: false\n")

    def test_explicit_includes_reject_unsafe_paths_and_content(self):
        self.put("env/settings.yml", "login_secret: hidden-value\n")
        self.put("env/oversize.yaml", "oversize: " + ("x" * (2 * 1024 * 1024)))
        self.put("env/notes.txt", "notes: hidden-data\n")
        self.put("env/vault.yml", "vault_marker: hidden-data\n")
        self.put("env/secret.yml", "vault_marker: !vault hidden-data\n")
        self.put("env/not_a_mapping.yml", "- list item\n")
        self.put("env/.hidden.yml", "private: hidden-data\n")
        self.put("env/creds.yml", "credentials: {key: hidden-data}\n")
        self.play["vars_files"] = [
            "env/settings.yml", "env/oversize.yaml", "env/notes.txt", "env/vault.yml",
            "env/secret.yml", "env/not_a_mapping.yml", "env/.hidden.yml", "env/creds.yml",
            "../outside.yml", "{{ generated }}.yml", "C:/bad.yml", "/etc/bad.yml",
        ]
        with patch("studio.variables.variable_sources._snapshot", wraps=_snapshot) as snapshot:
            result = self.source.collect("deploy.yml", self.play)
        attempted = {call.args[1] for call in snapshot.call_args_list}
        self.assertEqual(attempted, {"env/settings.yml", "env/oversize.yaml", "env/secret.yml",
                                     "env/not_a_mapping.yml", "env/creds.yml"})
        records = [r for r in result["records"] if r["source"].startswith("env/")]
        self.assertEqual([r["name"] for r in records], ["credentials"])
        self.assertTrue(records[0]["secret"])
        self.assertNotIn("hidden-", json.dumps(result))

    def test_explicit_symlink_rejected_before_read(self):
        self.put("env/linked.yml", "marker: hidden-file\n")
        self.play["vars_files"] = ["env/linked.yml"]
        original = Path.is_symlink
        with patch.object(Path, "is_symlink", lambda p: p == self.root / "env" or original(p)):
            result = self.source.collect("deploy.yml", self.play)
        self.assertTrue(result["warnings"])
        self.assertNotIn("hidden-file", json.dumps(result))

    def test_bad_paths_vault_and_bad_drafts(self):
        self.put("group_vars/all/vault.yml", "marker: hidden-vault\n")
        self.put("outside.yml", "marker: hidden-file\n")
        self.play["vars_files"].extend(["group_vars/all/vault.yml", "../outside.yml"])
        result = self.source.collect("play.yml", self.play, {
            None: {"marker": "hidden-invalid"},
            "../outside.yml": {"secret": "hidden-one"},
            "vars/hosts.yml": {"password": "hidden-two"},
            "group_vars/all/vault.yml": {"marker": "hidden-three"},
        })
        self.assertTrue(result["warnings"])
        self.assertFalse(any(row["source"] == "vars/hosts.yml" for row in result["records"]))
        self.assertNotIn("hidden-", json.dumps(result))


if __name__ == "__main__":
    unittest.main()

