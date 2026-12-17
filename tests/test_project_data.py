"""Temporary projects exercise the standalone variable and inventory editor."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from studio.project.project_data import ProjectData


class ProjectDataTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = ProjectData(self.root)

    def put(self, name, text="flag: true\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    def test_scoped_discovery(self):
        variables = ["group_vars/all/vars.yml", "host_vars/CMA.yaml", "inventories/prod/group_vars/site.yml",
                     "vars/objects.yml"]
        inventories = ["hosts.yml", "inventories/lab.yml", "inventory/prod/hosts.yaml"]
        for path in variables:
            self.put(path)
        for path in inventories:
            self.put(path, "all:\n  hosts:\n    CMA:\n")
        for path in ["site.yml", "roles/r/defaults/main.yml", "tasks/publish.yml", "vars/.hidden.yaml",
                     "collections/requirements.yml", "group_vars/all/vault.yml", "vars/secret-vault/foo.yml"]:
            self.put(path)
        self.assertEqual(self.project.list(), dict(variables=variables, inventory=inventories, warnings=[]))
        revisions = self.project.list(include_names=True)["inventory_revisions"]
        self.assertEqual(revisions, {path: self.project.open(path)["revision"] for path in inventories})
        self.put("hosts.yml", "all:\n  hosts:\n    new_host:\n")
        self.assertNotEqual(self.project.list(include_names=True)["inventory_revisions"]["hosts.yml"],
                            revisions["hosts.yml"])

    def test_preview_create_and_update(self):
        name = "group_vars/sales/config.yml"
        values = {"http_enabled": True, "port": 443, "notes": "line one\nline two\n",
                  "names": ["yes", "on", "no", "42"], "tag": None}
        preview = self.project.render(name, values, None)
        self.assertIsNone(preview["revision"])
        self.assertFalse((self.root / "group_vars").exists())
        created = self.project.save(name, values, None)
        self.assertEqual(created, self.project.open(name))
        self.assertEqual(created["data"], values)
        self.assertEqual(created["text"], preview["text"])
        self.assertTrue(created["revision"])
        with self.assertRaises(FileExistsError):
            self.project.save(name, {}, None)
        old = created["revision"]
        values["port"] = 8443
        preview = self.project.render(name, values, old)
        self.assertEqual(preview["revision"], old)
        self.assertEqual(self.project.open(name), created)
        updated = self.project.save(name, values, old)
        self.assertNotEqual(updated["revision"], old)
        self.assertEqual(updated["text"], preview["text"])
        self.assertEqual(updated["data"], values)

    def test_existing_format_preserved(self):
        text = ('\ufeff# Shared site names\r\n---\r\n# Shared variables\r\n'
                'resource_name_map:\r\n  branch_one:    "Alpha"\r\n  dc:            "Beta"\r\n'
                'loop_data:\r\n  - name: "{{ n.branch_one }}"\r\n    count: 2  # hosts\r\n')
        name = "group_vars/all/vars.yml"
        path = self.put(name, text)
        doc = self.project.open(name)
        self.assertEqual(self.project.save(name, doc["data"], doc["revision"])["text"], text)
        doc["data"]["resource_name_map"]["branch_one"] = "New"
        doc["data"]["loop_data"][0]["count"] = 3
        self.project.save(name, doc["data"], doc["revision"])
        self.assertEqual(path.read_bytes().decode(), text.replace('"Alpha"', '"New"').replace("count: 2", "count: 3"))

    def test_jinja_and_credentials(self):
        values = {"ansible_password": "", "ansible_checkpoint_use_api_key": True,
                  "ansible_api_key": "{{ vault_api_key }}", "ansible_ssh_pass": "{{ lookup('env', 'SSH_PASS') }}"}
        name = "vars/checkpoint.yml"
        original = self.project.save(name, values, None)
        self.assertEqual(original["data"], values)
        for key in ["ansible_password", "ansible_api_key", "password", "private_key", "secret", "auth_token"]:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "credentials"):
                self.project.save(name, {"nested": [{key: "sample-inline-value"}]}, original["revision"])
        self.assertEqual(self.project.open(name), original)

    def test_protected_files_and_unsupported_yaml(self):
        docs = {
            "vars/data.yml": "$ANSIBLE_VAULT;1.1;AES256\ndummy\n",
            "vars/duplicate.yml": "flag: 1\nflag: 2\n",
            "vars/unsafe.yml": "secret: plain-inline-value\n",
            "vars/sequence.yml": "- not: a mapping\n",
            "vars/tag.yml": "value: !example xyz\n",
            "vars/alias.yml": "values: &anchor [a, b]\nothers: *anchor\n",
            "inventories/dynamic.yml": "plugin: example.inventory\n",
        }
        for name, text in docs.items():
            self.put(name, text)
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.project.open(name)
        listing = self.project.list()
        self.assertEqual(listing["variables"], [])
        self.assertEqual(listing["inventory"], [])
        self.assertEqual(len(listing["warnings"]), len(docs))
        self.assertNotIn("plain-inline-value", str(listing["warnings"]))

    def test_static_inventory_multiple_memberships(self):
        name = "inventories/lab.yml"
        original = self.put(name, "---\nall:\n  hosts:\n    CMA:\n      ansible_host: 192.0.2.1\n"
                            "  children:\n    checkpoint_mgmt:\n      hosts:\n        CMA:\n")
        current = self.project.open(name)
        root = current["data"]["all"]
        root["hosts"]["backup"] = {"ansible_host": "192.0.2.2", "ansible_user": "{{ operator }}"}
        root["children"]["checkpoint_mgmt"]["hosts"]["backup"] = None
        root["children"]["monitoring"] = {"hosts": {"backup": {}}, "vars": {"enabled": True}}
        updated = self.project.save(name, current["data"], current["revision"])
        self.assertEqual(updated["data"], current["data"])
        self.assertIn("monitoring:", original.read_text())
        self.assertEqual(updated["kind"], "inventory")

    def test_invalid_inventory_rejected(self):
        samples = [{"all": []}, {"all": {"hosts": ["CMA"]}}, {"db": {"hosts": {"server": False}}},
                   {"all": {"vars": []}}, {"group": {"children": "db"}}, {"all": {"unexpected": True}},
                   {"all": {"children": {"all": None}}}, {"site": {"children": {"all": None}}},
                   {"sales": {"children": {"prod": {}}}, "prod": {"children": {"sales": None}}}]
        for i, data in enumerate(samples):
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.project.save("inventories/site.yml", data, None)
        self.assertFalse((self.root / "inventories").exists())

    def test_no_lost_updates(self):
        name = "host_vars/CMA.yml"
        path = self.put(name)
        old = self.project.open(name)
        path.write_text("external: true\n")
        with self.assertRaises(FileExistsError):
            self.project.save(name, {"change": True}, old["revision"])
        self.assertEqual(path.read_text(), "external: true\n")
        path.unlink()
        with self.assertRaises(FileExistsError):
            self.project.save(name, {"change": True}, old["revision"])
        self.assertFalse(path.exists())

    def test_unsafe_paths_rejected(self):
        for name in [None, "", "../vars/a.yml", "vars/../site.yml", "tasks/test.yml", "site.yml",
                     "vars/.hidden.yml", "vars/x.txt", "vars/a.txt:extra.yml", "vars/CON.yml",
                     "vars/all/vault.yml", "vars/./x.yml", "vars/dir. /x.yml", "vars//x.yml",
                     "C:\\vars\\x.yml", "\\\\server\\share\\vars\\x.yml", "/vars/x.yml"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.project.save(name, {}, None)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_no_symlink_traversal(self):
        outside = self.root / "not-vars"
        outside.mkdir()
        link = self.root / "vars"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            # Windows developer mode may disallow user-created symlinks.
            with patch.object(Path, "is_symlink", lambda path: path == link):
                with self.assertRaises(ValueError):
                    self.project.save("vars/elsewhere.yml", {}, None)
        else:
            with self.assertRaises(ValueError):
                self.project.save("vars/elsewhere.yml", {}, None)
        self.assertFalse((outside / "elsewhere.yml").exists())

    def test_preserve_spaced_comments_and_no_final_newline(self):
        text = '# configuration\n\n\n   \nfirst:           "ABC"   # alpha\nsecond:          "DEF"   # beta'
        name = "vars/notes.yml"
        self.put(name, text)
        current = self.project.open(name)
        current["data"]["second"] = "XYZ"
        result = self.project.save(name, current["data"], current["revision"])
        self.assertEqual(result["text"], text.replace("DEF", "XYZ"))
        current["data"]["third"] = "extra"
        result = self.project.save(name, current["data"], result["revision"])
        self.assertIn('first:           "ABC"   # alpha', result["text"])
        self.assertIn('second:          "XYZ"   # beta', result["text"])

    def test_sequence_removal_preserves_other_comments(self):
        name = "vars/objects.yml"
        self.put(name, 'servers:\n  - name: node1  # remove\n  - name: node2  # retain\n')
        current = self.project.open(name)
        current["data"]["servers"].pop(0)
        updated = self.project.save(name, current["data"], current["revision"])
        self.assertIn("node2  # retain", updated["text"])
        self.assertNotIn("# remove", updated["text"])
        current["data"]["servers"].insert(0, {"name": "new"})
        updated = self.project.save(name, current["data"], updated["revision"])
        self.assertIn("node2  # retain", updated["text"])

    def test_empty_files_keep_comments(self):
        for i, initial in enumerate(["", "# team settings\n", "---\n# team settings\n"]):
            file = f"vars/settings{i}.yaml"
            self.put(file, initial)
            current = self.project.open(file)
            self.assertEqual(current["data"], {})
            updated = self.project.save(file, {"key": "value"}, current["revision"])
            self.assertEqual(updated["data"], {"key": "value"})
            if initial:
                self.assertIn("# team settings", updated["text"])

    def test_stale_write_after_preview_does_not_replace_external_changes(self):
        from studio.project.project_data import _snapshot
        file = "vars/runtime.yml"
        path = self.put(file)
        current = self.project.open(file)
        calls = 0

        def inject_edit(*args):
            nonlocal calls
            calls += 1
            if calls == 3:
                path.write_bytes(b"edited_elsewhere: true\n")
            return _snapshot(*args)

        with patch("studio.project.project_data._snapshot", side_effect=inject_edit), self.assertRaises(FileExistsError):
            self.project.save(file, {"updated": True}, current["revision"])
        self.assertEqual(path.read_bytes(), b"edited_elsewhere: true\n")
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_numeric_type_guard_and_incompatible_values(self):
        values = [float("inf"), float("nan"), 2**53, {1: "not-string"}, {"": "empty"}]
        for i, value in enumerate(values):
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.project.render("vars/test.yml", {"key": value}, None)
        original = self.project.save("vars/test.yml", {"toggle": 1}, None)
        updated = self.project.save("vars/test.yml", {"toggle": True}, original["revision"])
        self.assertIs(updated["data"]["toggle"], True)


if __name__ == "__main__":
    unittest.main()
