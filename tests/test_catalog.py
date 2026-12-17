"""Offline catalog and static library import tests."""
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.project.catalog import Catalog


MODULE = '''
raise RuntimeError("The editor must never execute imported code")
DOCUMENTATION = """
module: widget
short_description: Manage widgets
extends_documentation_fragment:
  - demo.tools.shared
  - demo.tools.shared.extra
options:
  name:
    description: Widget name
  settings:
    type: dict
    suboptions:
      enabled:
        type: bool
        default: false
"""
module_args = dict(
    name=dict(type="str", required=True),
    count=dict(type="int", default=3, choices=[1, 2, 3]),
    password=dict(no_log=True, default="not-for-ui"),
)
module = AnsibleModule(argument_spec=module_args)
'''

FRAGMENT = '''
class ModuleDocFragment:
    DOCUMENTATION = """
    options:
      state:
        type: str
        choices: [present, absent]
    """
    EXTRA = """
    options:
      wait:
        type: bool
        default: true
    """
'''

INFO = {"namespace": "demo", "name": "tools", "version": "2.0.0", "dependencies": {"demo.base": ">=1.0.0"}}


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")
        return path

    def test_bundled_components(self):
        with patch.object(Catalog, "_discover"):
            catalog = Catalog(self.root)
        items = catalog.list()
        libraries = {lib["id"]: lib for lib in items["libraries"]}
        cp = libraries["check_point.mgmt"]
        self.assertTrue(cp["bundled"])
        self.assertFalse(cp["installed"])
        self.assertEqual(cp["version"], "7.1.0")
        self.assertEqual(cp["count"], 460)
        self.assertGreaterEqual(libraries["ansible.builtin"]["count"], 70)
        options = catalog.detail("check_point.mgmt.cp_mgmt_https_rule")["options"]
        self.assertIn("Inspect", options["action"]["choices"])
        self.assertIn("Log", options["track"]["choices"])
        self.assertEqual(options["source"]["type"], "list")
        self.assertTrue(options["name"]["required"])
        self.assertFalse(options["auto_publish_session"]["default"])
        self.assertTrue(options["wait_for_task"]["default"])
        self.assertEqual(options["wait_for_task_timeout"]["default"], 30)
        self.assertIn("absent", options["state"]["choices"])
        self.assertIn("interfaces", catalog.detail("check_point.mgmt.cp_mgmt_host")["options"])
        self.assertIn("task_id", catalog.detail("check_point.mgmt.cp_mgmt_task_facts")["options"])
        self.assertIn("wait_for_task", catalog.detail("check_point.mgmt.cp_mgmt_publish")["options"])
        self.assertEqual(catalog.detail("ping")["name"], "ansible.builtin.ping")
        for module in ("ansible.builtin.wait_for_connection", "ansible.builtin.known_hosts",
                       "ansible.posix.authorized_key", "community.crypto.openssh_keypair",
                       "community.crypto.openssh_cert", "ansible.builtin.user"):
            self.assertIn("SSH", catalog.detail(module)["groups"])
        self.assertTrue(catalog.detail("ansible.posix.authorized_key")["options"]["key"]["required"])
        self.assertTrue(catalog.detail("community.crypto.openssh_keypair")["options"]["path"]["required"])
        json.dumps([catalog.detail(item["name"]) for item in items["modules"]], allow_nan=False)

    def test_requirements_project_and_local_library(self):
        self.write("collections/requirements.yml", "collections:\n- name: demo.tools\n  version: '>=1.2'\n- demo.base\n")
        self.write("site.yml", "- hosts: all\n  tasks:\n    - demo.tools.widget:\n        names: [one, two]\n")
        self.write("library/local_task.py", "argument_spec=dict(value=dict(type='int',required=True))\n")
        catalog = Catalog(self.root)
        self.assertEqual(catalog.detail("local_task")["options"]["value"]["type"], "int")
        result = catalog.list()
        self.assertEqual(result["modules"][0]["name"], "demo.tools.widget")
        self.assertEqual(result["modules"][0]["source"], "project")
        self.assertEqual(catalog.detail("demo.tools.widget")["options"]["names"]["type"], "list")
        libraries = {lib["id"]: lib for lib in result["libraries"]}
        self.assertEqual(libraries["demo.tools"]["required"], ">=1.2")
        self.assertEqual(libraries["demo.base"]["required"], "*")
        self.assertTrue(libraries["demo.tools"]["missing"])
        self.write("tools/galaxy.yml", json.dumps(INFO))
        self.write("tools/plugins/modules/widget.py", MODULE)
        self.write("tools/plugins/doc_fragments/shared.py", FRAGMENT)
        self.assertEqual(catalog.add(str(self.root / "tools")), "demo.tools")
        lib = next(entry for entry in catalog.list()["libraries"] if entry["id"] == "demo.tools")
        self.assertEqual(lib["required"], ">=1.2")
        self.assertEqual(lib["version"], "2.0.0")
        self.assertFalse(lib["missing"])
        self.assertEqual(lib["dependencies"], ["demo.base"])
        self.assertEqual(lib["dependency_versions"], {"demo.base": ">=1.0.0"})
        self.check_widget(catalog)

    def check_widget(self, catalog):
        detail = catalog.detail("demo.tools.widget")
        self.assertEqual(detail["source"], "installed")
        self.assertEqual(detail["description"], "Manage widgets")
        options = detail["options"]
        self.assertTrue(options["name"]["required"])
        self.assertEqual(options["name"]["description"], "Widget name")
        self.assertEqual(options["count"]["choices"], [1, 2, 3])
        self.assertEqual(options["count"]["default"], 3)
        self.assertNotIn("default", options["password"])
        self.assertFalse(options["settings"]["suboptions"]["enabled"]["default"])
        self.assertTrue(options["wait"]["default"])
        self.assertEqual(options["state"]["choices"], ["present", "absent"])

    def test_galaxy_archive(self):
        archive = self.root / "demo-tools-2.0.0.tar.gz"
        with tarfile.open(archive, "w:gz") as stream:
            for name, body in {
                "MANIFEST.json": json.dumps({"collection_info": INFO}),
                "plugins/modules/widget.py": MODULE,
                "plugins/doc_fragments/shared.py": FRAGMENT,
                "plugins/modules/../../bad.py": "raise AssertionError()",
            }.items():
                member = tarfile.TarInfo(name)
                member.size = len(body.encode())
                stream.addfile(member, io.BytesIO(body.encode()))
        catalog = Catalog(self.root)
        self.assertEqual(catalog.add(str(archive)), "demo.tools")
        self.check_widget(catalog)
        self.assertFalse((self.root / "bad.py").exists())
        with self.assertRaises(ValueError):
            catalog.detail("demo.tools.bad")

    def test_discovery_and_override(self):
        root = self.root / "vendor"
        prefix = "vendor/ansible_collections/demo/tools"
        self.write(f"{prefix}/MANIFEST.json", json.dumps({"collection_info": INFO}))
        self.write(f"{prefix}/plugins/modules/widget.py", MODULE)
        self.write(f"{prefix}/plugins/doc_fragments/shared.py", FRAGMENT)
        with patch.dict(os.environ, {"ANSIBLE_COLLECTIONS_PATH": str(root)}):
            catalog = Catalog(self.root)
        self.check_widget(catalog)
        self.write("other/galaxy.yml", "namespace: ansible\nname: posix\nversion: 9.0.0\n")
        self.write("other/plugins/modules/custom.py", MODULE)
        catalog.add(str(self.root / "other"))
        self.assertEqual(catalog.detail("ansible.posix.custom")["source"], "installed")
        with self.assertRaises(ValueError):
            catalog.detail("ansible.posix.authorized_key")

    def test_gaia_available_offline_and_overridable(self):
        with patch.object(Catalog, "_discover"):
            catalog = Catalog(self.root)
        items = catalog.list()
        gaia = next(lib for lib in items["libraries"] if lib["id"] == "check_point.gaia")
        self.assertTrue(gaia["bundled"])
        self.assertFalse(gaia["installed"])
        self.assertEqual(gaia["version"], "8.0.0")
        self.assertEqual(gaia["count"], 116)
        self.assertEqual(gaia["dependencies"], ["ansible.netcommon"])
        self.assertEqual(gaia["dependency_versions"], {"ansible.netcommon": "*"})
        for entry in items["modules"]:
            if entry["library"] == "check_point.gaia":
                self.assertEqual(entry["source"], "bundled")
                self.assertTrue(entry["description"])
                self.assertTrue(catalog.detail(entry["name"])["options"])
        hostname = catalog.detail("check_point.gaia.cp_gaia_hostname")["options"]
        self.assertTrue(hostname["name"]["required"])
        interface = catalog.detail("check_point.gaia.cp_gaia_physical_interface")["options"]
        self.assertEqual(interface["ipv4_mask_length"]["type"], "int")
        self.assertEqual(interface["dhcp"]["suboptions"]["enabled"]["type"], "bool")
        route = catalog.detail("check_point.gaia.cp_gaia_static_route")["options"]
        self.assertIn("gateway", route["type"]["choices"])
        self.assertIn("priority", route["next_hop"]["suboptions"])

        self.write("custom/galaxy.yml", "namespace: check_point\nname: gaia\nversion: 9.0.0\n")
        self.write("custom/plugins/modules/cp_gaia_hostname.py", MODULE)
        catalog.add(str(self.root / "custom"))
        self.assertEqual(catalog.detail("check_point.gaia.cp_gaia_hostname")["source"], "installed")
        self.assertEqual(catalog.libraries["check_point.gaia"]["dependency_versions"], {})
        self.assertEqual(catalog.detail("check_point.mgmt.cp_mgmt_host")["source"], "bundled")

    def test_system_lookup_preserves_bundled_schemas(self):
        self.write("requirements.yml", "collections:\n- name: check_point.mgmt\n  version: '>=6.0.0'\n- demo.tools\n")
        for library in ("check_point/mgmt", "demo/tools"):
            self.write(f"system/ansible_collections/{library}/plugins/modules/old.py", MODULE)
        with patch.object(sys, "path", [str(self.root / "system")]), patch.object(Path, "home", return_value=self.root):
            catalog = Catalog(self.root)
        self.assertEqual(catalog.detail("check_point.mgmt.cp_mgmt_https_rule")["source"], "bundled")
        self.assertEqual(catalog.detail("demo.tools.old")["source"], "installed")

    def test_invalid_collection_does_not_replace_catalog(self):
        catalog = Catalog(self.root)
        self.write("invalid/plugins/modules/demo.py", MODULE)
        for text in ("---\n", "bad: [", "collection_info: 34", "namespace: demo\nname: tools\ndependencies: [bad]"):
            self.write("invalid/galaxy.yml", text)
            with self.assertRaises(ValueError):
                catalog.add(str(self.root / "invalid"))
        with self.assertRaises(ValueError):
            catalog.add(str(self.write("index.zip", "invalid")))
        self.assertIn("msg", catalog.detail("ansible.builtin.debug")["options"])


if __name__ == "__main__":
    unittest.main()
