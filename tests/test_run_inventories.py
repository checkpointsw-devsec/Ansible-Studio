import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from studio.execution.run_inventories import inventories, inventory_environment, inventory_input, lint_inventory, looks_like_inventory
from studio.execution.runtime_jobs import Job, input_files, validate_project
from studio.execution.run_sources import RunSources
from studio.project.source_workspace import source_revision


class InventorySelectionTests(unittest.TestCase):
    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.root = Path(storage.name).resolve()
        self.put("site.yml", "- hosts: workers\n  tasks: []\n")

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(text.encode())
        return path

    def test_selects_two_ini_files_alongside_existing_yaml_options(self):
        self.put("lab.ini", "[workers]\nlab01 ansible_connection=local\n")
        self.put("environments/prod.INI", "[workers]\nprod[01:03] ansible_connection=local\n")
        self.put("inventory/hosts", "[workers:children]\nblue\n[blue]\nhost1\n")
        self.put("inventories/production", "[workers]\nprod01\n")
        self.put("inventories/group_vars/workers", "tier: production\n")
        self.put("inventory.yml", "all: {hosts: {db: {}}}\n")
        self.put("pytest.ini", "[pytest]\naddopts = -q\n")
        self.put(".hidden/test.ini", "[private]\nhost1\n")
        self.put("venv/library.ini", "wrong_host\n")
        self.put("encrypted.ini", "$ANSIBLE_VAULT;1.1")
        self.put("vault/storage.ini", "wrong_host\n")
        self.put("script.ini", "#!/bin/sh\nnot_an_inventory\n")
        self.assertEqual(inventories(self.root, ["inventory.yml"]), ["environments/prod.INI", "inventories/production", "inventory.yml", "inventory/hosts", "lab.ini"])
        for name in ("lab.ini", "environments/prod.INI", "inventory/hosts", "inventory.yml"):
            self.assertEqual(input_files(self.root, dict(playbook="site.yml", inventory=name)),
                             ("site.yml", ["-i", name]))

    def test_names_and_revisions_only_no_secrets_in_metadata(self):
        text = "[workers]\nnode ansible_password='private fixture' ansible_connection=local\n"
        self.put("lab.ini", text)
        secrets = {}
        selected = inventory_input(self.root, "lab.ini", protected_inputs=secrets)
        self.assertEqual(secrets, {"ansible_password": ["private fixture"]})
        self.assertEqual(selected, dict(kind="file", path="lab.ini", label="lab.ini", format="INI", revision=source_revision(text)))
        job = Job(self.root, "native", "playbook")
        input_files(self.root, dict(inventory="lab.ini"), job=job)
        self.assertNotIn("private fixture", json.dumps(job.snapshot()))
        self.put("groups.ini", "[workers:vars]\napi_token = 'group fixture'\nordinary = visible\n")
        group = {}
        inventory_input(self.root, "groups.ini", protected_inputs=group)
        self.assertEqual(set(group["api_token"]), {"group fixture", "'group fixture'"})
        self.assertNotIn("ordinary", group)
        self.put("groups.ini", "[workers:vars]\napi_token = 'quoted value' # a comment\n")
        inventory_input(self.root, "groups.ini", protected_inputs=group)
        self.assertIn("quoted value", group["api_token"])
        self.assertEqual(inventory_environment(selected)["ANSIBLE_INVENTORY_ENABLED"], "ini")
        for value in ("", "localhost,"):
            selected = inventory_input(self.root, value)
            self.assertFalse(inventory_environment(selected))
            self.assertEqual(selected["path"], value)

    def test_candidates_include_ranges_children_group_variables_and_unusual_manual_names(self):
        good = "[workers]\nhost[01:12] key='blue pool'\n[workers:vars]\nport=443\n[site:children]\nworkers\n"
        self.assertTrue(looks_like_inventory(good, False))
        self.assertTrue(looks_like_inventory("web1\nweb2\n", False))
        self.assertTrue(looks_like_inventory("[2001:db8::1]:2200 ansible_connection=local\n", False))
        self.assertFalse(looks_like_inventory("[settings]\nuser = example\n", False))
        self.assertTrue(looks_like_inventory("# empty\n", True))
        self.put("environments/acceptance", good)
        self.assertEqual(inventory_input(self.root, "environments/acceptance")["format"], "INI")
        self.put("-lab.ini", good)
        self.assertEqual(input_files(self.root, dict(inventory="-lab.ini"))[1], ["-i","./-lab.ini"])

    def test_rejects_escape_links_large_binary_encrypted_and_scripts(self):
        self.put("lab.ini", "alias\n")
        for name, text in [("binary.ini", "a\x00b"), ("vault.ini", "p: q"), ("huge.ini", "a"*(2*1024*1024+1)),
                           ("script.ini", "#!/bin/sh\n[workers]\nnode\n"), ("encrypted.ini","$ANSIBLE_VAULT;1.1")]:
            self.put(name, text)
            with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                inventory_input(self.root, name)
        for name in ("/etc/hosts", "../other.ini", "https://example.invalid/a.ini", ".git/config", "one\\two.ini", "C:/file.ini", {}):
            with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                inventory_input(self.root, name)
        if hasattr(os,"link"):
            os.link(self.root/"lab.ini", self.root/"linked.ini")
            with self.assertRaisesRegex(ValueError, "links"):
                inventory_input(self.root, "linked.ini")
        try:
            (self.root/"sym.ini").symlink_to(self.root/"lab.ini")
        except OSError:
            return
        with self.assertRaisesRegex(ValueError, "link"):
            inventory_input(self.root, "sym.ini")

    def test_validation_uses_selected_path_for_syntax_target_list_and_lint(self):
        self.put("lab.ini", "[workers]\nlab01\n")
        job = Job(self.root, "native", "validation")
        def command(tool, args, *, on_line=None, environment=None):
            if on_line:
                on_line("  play #1 (workers): Lab\tTAGS: []")
                on_line("    hosts (1):")
                on_line("      lab01")
            return (0, "[]" if tool == "ansible-lint" else "")
        with patch.object(job, "command", side_effect=command) as calls:
            self.assertTrue(validate_project(job, dict(playbook="site.yml", inventory="lab.ini")))
        self.assertEqual(calls.call_args_list[0].args[1], ["--syntax-check", "-i", "lab.ini", "--", "site.yml"])
        self.assertIn("--list-hosts", calls.call_args_list[1].args[1])
        self.assertEqual(calls.call_args_list[2].kwargs["environment"]["ANSIBLE_INVENTORY"], (self.root/"lab.ini").as_posix())
        self.assertEqual(job.snapshot()["coverage"]["plays"][0]["hosts"], ["lab01"])
        self.assertEqual(job.snapshot()["inventory"]["path"], "lab.ini")

    def test_lint_directory_filter_selects_a_literal_filename_even_with_commas_or_regex_characters(self):
        import re
        name = "lab, east (01).ini"
        self.put(name, "[workers]\nhost1\n")
        env = lint_inventory(inventory_input(self.root, name), self.root.as_posix())
        self.assertEqual(input_files(self.root, dict(inventory=name))[1], ["-i", self.root.as_posix()])
        self.assertNotIn(",", env["ANSIBLE_INVENTORY"])
        self.assertEqual(env["STUDIO_LINT_INVENTORY_DIR"], self.root.as_posix())
        pattern = re.compile(env["ANSIBLE_INVENTORY_IGNORE_REGEX"])
        self.assertIsNone(pattern.search(name))
        self.assertTrue(all(pattern.search(other) for other in ("prod.ini", "lab, east 01.ini", "inventories", name+".bak")))
        self.assertNotIn(",", pattern.pattern)

    def test_invalid_ini_reports_the_inventory_without_echoing_its_contents_or_running_lint(self):
        self.put("lab.ini", "[workers:oops]\nlocalhost\n")
        job = Job(self.root, "native", "validation")
        output = "Failed to parse /test/lab.ini:1: private-marker\nERROR! Completely failed to parse inventory source /test/lab.ini"
        with patch.object(job, "command", return_value=(1, output)) as command:
            self.assertFalse(validate_project(job, dict(playbook="site.yml", inventory="lab.ini")))
        self.assertEqual(command.call_count, 1)
        event = job.snapshot()["events"][0]
        self.assertEqual((event["inventoryPath"],event["line"],event["path"]), ("lab.ini",1,""))
        self.assertNotIn("private-marker", json.dumps(event))

    def test_inventory_changes_participate_in_rerun_revision_checks(self):
        self.put("lab.ini", "[workers]\nlab01\n")
        record = RunSources(self.root, "site.yml", inventory=inventory_input(self.root, "lab.ini"))
        before = record.plan()
        self.assertFalse(before["changed"])
        self.assertEqual(before["inventory"], "lab.ini")
        self.put("lab.ini", "[workers]\nlab02\n")
        after = record.plan()
        self.assertEqual(after["changed"], ["lab.ini"])
        self.assertNotEqual(before["fingerprint"], after["fingerprint"])
        self.assertEqual(record.manifest(after["paths"])[2], after["fingerprint"])
