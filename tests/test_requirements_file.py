"""Requirements edits operate exclusively on temporary projects."""

import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.project.requirements_file import Requirements


NETWORK = {"name": "ansible.netcommon", "version": ">=6.0.0,<8.0.0"}
GENERAL = {"name": "community.general", "version": ""}


class RequirementsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.req = Requirements(self.root)
        self.path = self.root / "collections/requirements.yml"

    def test_create_and_repeat(self):
        self.assertEqual(self.req.read(), {"path": "collections/requirements.yml",
                                           "original": None, "entries": []})
        created = self.req.add(None, [NETWORK, NETWORK, GENERAL])
        self.assertEqual(created["entries"], [NETWORK, GENERAL])
        self.assertEqual(created["original"], self.path.read_bytes().decode())
        self.assertEqual(self.req.add(created["original"], [NETWORK]), created)
        self.assertEqual(self.req.read(), created)

    def test_append_and_preserve_pins_comments_roles_sources(self):
        original = """---
# These roles run in AWX.
roles:
  - name: vendor.role
    version: 1.0.0
collections:
  - name: ansible.netcommon  # pinned by our team
    version: "6.1.0"
    source: https://galaxy.example/
  - check_point.mgmt
  - name: https://example.com/team/collection.git
    type: git
""".replace("\n", "\r\n")
        path = self.root / "requirements.yml"
        path.write_bytes(original.encode())
        current = self.req.read()
        self.assertEqual(current["path"], "requirements.yml")
        self.assertEqual(current["original"], original)
        result = self.req.add(original, [NETWORK, GENERAL])
        self.assertEqual(result["entries"], [
            {"name": "ansible.netcommon", "version": "6.1.0"},
            {"name": "check_point.mgmt", "version": ""}, GENERAL])
        self.assertEqual(result["original"], original + "  - name: community.general\r\n")
        self.assertFalse(self.path.exists())

    def test_root_roles_list_is_untouched(self):
        path = self.root / "requirements.yml"
        path.write_bytes(b"- src: example.role\n")
        result = self.req.add(None, [NETWORK])
        self.assertEqual(result["path"], "collections/requirements.yml")
        self.assertEqual(path.read_bytes(), b"- src: example.role\n")
        self.assertTrue(self.path.is_file())

    def test_conflict(self):
        original = self.req.add(None, [NETWORK])["original"]
        edited = original + "# External edit\n"
        self.path.write_bytes(edited.encode())
        for stale in (None, original):
            with self.assertRaises(FileExistsError):
                self.req.add(stale, [GENERAL])
        self.assertEqual(self.path.read_bytes(), edited.encode())

    def test_invalid_requests_are_atomic(self):
        for entry in ({"name": "../bad"}, {"name": "bad"}, {"name": "bad.foo.cmd"},
                      {"name": "ansible.builtin"}, {"name": "a.b", "version": "latest"},
                      {"name": "a.b", "version": ">=1.0.0\nsource: nope"},
                      {"name": "a.b", "version": "2.0.0,"}, {"name": "a.b", "version": "1.02.0"}):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                self.req.add(None, [GENERAL, entry])
            self.assertFalse(self.path.exists())

    def test_invalid_yaml_vault_and_credentials(self):
        self.path.parent.mkdir()
        for original in ("collections: [", "collections: hello\n", "$ANSIBLE_VAULT;1.1;AES256",
                         "collections:\n  - name: https://user:key@example.com/repo.git\n"):
            self.path.write_bytes(original.encode())
            with self.assertRaises(ValueError):
                self.req.read()
            self.assertEqual(self.path.read_bytes(), original.encode())

    def test_roles_mapping_and_both_files(self):
        path = self.root / "requirements.yml"
        path.write_bytes(b"roles: [vendor.role]\n")
        original = self.req.read()["original"]
        result = self.req.add(original, [GENERAL])
        self.assertEqual(YAML(typ="safe", pure=True).load(result["original"])["roles"], ["vendor.role"])
        self.path.parent.mkdir()
        self.path.write_bytes(b"collections: []\n")
        self.assertEqual(self.req.read()["entries"], [])
        self.assertEqual(self.req.read()["path"], "collections/requirements.yml")

    def test_preserve_header_and_reject_shared_role_list(self):
        self.path.parent.mkdir()
        text = "# Project dependencies\n---\n# Local metadata\ncollections: []\n"
        self.path.write_bytes(text.encode())
        self.assertTrue(self.req.add(text, [GENERAL])["original"].startswith(text.split("collections")[0]))
        text = "roles: &deps\n  - vendor.role\ncollections: *deps\n"
        self.path.write_bytes(text.encode())
        with self.assertRaises(ValueError):
            self.req.add(text, [GENERAL])
        self.assertEqual(self.path.read_bytes(), text.encode())

    def test_symlink(self):
        self.path.parent.mkdir()
        actual = self.root / "other.yml"
        actual.write_bytes(b"collections: []\n")
        try:
            self.path.symlink_to(actual)
        except OSError:
            # Standard Windows accounts often lack symlink creation privileges.
            with patch.object(Path, "is_symlink", return_value=True), self.assertRaises(ValueError):
                self.req.add(None, [NETWORK])
            return
        with self.assertRaises(ValueError):
            self.req.add("collections: []\n", [NETWORK])
        self.assertEqual(actual.read_bytes(), b"collections: []\n")
