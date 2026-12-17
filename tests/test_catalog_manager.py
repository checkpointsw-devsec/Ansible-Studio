"""Catalog preferences, release imports, and their effect on active Studio projects."""
from contextlib import ExitStack
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from studio.project.catalog import Catalog
from studio.project.catalog_store import CatalogStore, validated_bundle
from studio.project.online_catalog import _allowed, from_documentation
from studio.server import Studio

DOCS = "https://docs.ansible.com/projects/ansible/latest/collections/demo/tools/index.html"
GALAXY = "https://galaxy.ansible.com"
EXAMPLE = {"id": "demo.tools", "version": "2.0.0", "modules": {"widget": {
    "description": "Widget settings", "options": {
        "settings": {"type": "dict", "suboptions": {"name": {"type": "str", "required": True}}},
        "passphrase": {"no_log": True, "default": "private-default"},
    }
}}}


def archive(version="2.0.0"):
    metadata = dict(namespace="demo", name="tools", version=version)
    files = {
        "MANIFEST.json": json.dumps({"collection_info": metadata}),
        "plugins/modules/widget.py": (
            "raise RuntimeError('Imported module code executed')\n"
            "DOCUMENTATION = '''short_description: A widget\nextends_documentation_fragment: demo.tools.shared\n"
            "options:\n  size:\n    type: int\n    required: true\n'''\n"),
        "plugins/doc_fragments/shared.py": (
            "class ModuleDocFragment:\n    DOCUMENTATION = '''options:\n  state:\n    choices: [new, old]\n'''\n"),
        "plugins/modules/windows.ps1": "throw 'must not run'",
        "plugins/modules/windows.yml": "short_description: A Windows module\noptions:\n  validate:\n    type: bool\n",
        "plugins/modules/../../unrelated.py": "raise AssertionError()",
    }
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as stream:
        for path, data in files.items():
            body = data.encode()
            item = tarfile.TarInfo(path)
            item.size = len(body)
            stream.addfile(item, io.BytesIO(body))
    return out.getvalue()


def release(payload):
    return {"version": "2.0.0", "download_url": GALAXY + "/artifacts/demo-tools-2.0.0.tar.gz",
            "artifact": {"size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}}


class CatalogManagerTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.config = self.root / "preferences"
        stack.enter_context(patch.dict(os.environ, {"ANSIBLE_EDITOR_CONFIG_DIR": str(self.config)}))
        stack.enter_context(patch.object(Catalog, "_discover"))
        project = self.root / "site"
        project.mkdir()
        self.studio = Studio(project)

    def test_archive_replaces_shared_json_and_survives_source_removal(self):
        with patch("studio.project.catalog_store.ROOT", self.root), patch("studio.project.catalog.ROOT", self.root):
            project = self.studio.project
            other = Studio(self.root)
            source = self.root / "demo-tools.tar.gz"
            target = self.root / "catalogs/demo.tools.json"
            source.write_bytes(archive("1.0.0"))
            self.studio.handle("add", {"path": str(source)})
            self.assertEqual(json.loads(target.read_text())["version"], "1.0.0")
            source.write_bytes(archive())
            self.studio.handle("add", {"path": str(source)})
            saved = target.read_bytes()
            self.assertEqual(json.loads(saved)["version"], "2.0.0")
            self.assertFalse(self.studio.paths)
            source.write_bytes(b"invalid archive")
            with self.assertRaises(ValueError):
                self.studio.handle("add", {"path": str(source)})
            self.assertEqual(target.read_bytes(), saved)
            source.unlink()
            for session in (other, Studio(project)):
                self.assertEqual(session.handle("start", {})["libraries"][0]["version"], "2.0.0")
                self.assertTrue(session.handle("detail", {"name":"demo.tools.widget"})["options"]["size"]["required"])
            self.assertFalse(self.studio.catalog_store.snapshot()[2])

    def test_preview_commit_share_restart_remove(self):
        project2 = self.root / "second"
        project2.mkdir()
        other = Studio(project2)
        with self.assertRaisesRegex(ValueError, "Unknown module"):
            other.handle("detail", {"name": "demo.tools.widget"})
        preview = self.studio.handle("catalog-preview", {"document": EXAMPLE})
        self.assertEqual(preview["count"], 1)
        self.assertFalse(self.config.exists())
        update = self.studio.handle("catalog-import", {"token": preview["token"]})
        self.assertEqual(update["catalogRevision"], 1)
        self.assertEqual([m["source"] for m in update["modules"] if m["library"] == "demo.tools"], ["catalog"])
        for session in (other, Studio(project2)):
            options = session.handle("detail", {"name": "demo.tools.widget"})["options"]
            self.assertTrue(options["settings"]["suboptions"]["name"]["required"])
            self.assertNotIn("default", options["passphrase"])
            self.assertEqual(session.handle("catalog-sync", {"revision": 1}), {"catalogRevision": 1})
        self.assertFalse(list(project2.iterdir()))
        other.handle("catalog-remove", {"id": "demo.tools", "revision": 1})
        self.assertFalse(any(row["id"] == "demo.tools" for row in self.studio.handle("catalog-list", {})["catalogs"]))
        with self.assertRaisesRegex(ValueError, "Unknown module"):
            self.studio.handle("detail", {"name": "demo.tools.widget"})
        self.assertFalse(list(self.studio.project.iterdir()))

    def test_hide_replace_restore_bundled_preserves_project_library(self):
        studio = self.studio
        name = "check_point.mgmt"
        lookup = {"name": name + ".cp_mgmt_access_layers"}
        self.assertEqual(studio.handle("detail", lookup)["source"], "bundled")
        current = studio.handle("catalog-list", {})
        original = next(row for row in current["catalogs"] if row["id"] == name)
        removed = studio.handle("catalog-remove", {"id": name, "revision": current["catalogRevision"]})
        self.assertFalse(next(row for row in removed["catalogs"] if row["id"] == name)["active"])
        with self.assertRaisesRegex(ValueError, "Unknown module"):
            studio.handle("detail", lookup)
        imported = studio.handle("catalog-preview", {"document": dict(EXAMPLE, id=name)})
        changed = studio.handle("catalog-import", {"token": imported["token"]})
        self.assertEqual(studio.handle("detail", {"name": name + ".widget"})["source"], "catalog")
        local = self.root / "vendor"
        (local / "plugins/modules").mkdir(parents=True)
        (local / "galaxy.yml").write_text("namespace: check_point\nname: mgmt\nversion: 9.0.0\n")
        (local / "plugins/modules/own.py").write_text("argument_spec = dict(target=dict(required=True))\n")
        studio.handle("add", {"path": str(local)})
        restored = studio.handle("catalog-restore", {"id": name, "revision": changed["catalogRevision"]})
        self.assertEqual(next(row for row in restored["catalogs"] if row["id"] == name), original)
        self.assertEqual(studio.handle("detail", {"name": name + ".own"})["source"], "installed")
        refresh = studio.handle("refresh", {"forget": name})
        self.assertEqual(refresh["catalogRevision"], restored["catalogRevision"])
        self.assertIn("name", studio.handle("detail", lookup)["options"]["config"]["suboptions"])

    def test_stale_preview_and_removal_cannot_overwrite_another_window(self):
        store = self.studio.catalog_store
        first = store.preview({"document": EXAMPLE})
        second = store.preview({"document": dict(EXAMPLE, version="3.0")})
        store.change("import", {"token": first["token"]})
        with self.assertRaises(FileExistsError):
            store.change("import", {"token": second["token"]})
        with self.assertRaises(FileExistsError):
            CatalogStore(self.config).change("remove", {"id": "demo.tools", "revision": 0})
        self.assertEqual(store.revision(), 1)
        self.assertEqual(next(b["version"] for b in store.snapshot()[1] if b["id"] == "demo.tools"), "2.0.0")

    def test_invalid_uploads_have_no_effect(self):
        bad_options = deepcopy(EXAMPLE)
        bad_options["modules"]["widget"]["options"]["settings"]["required"] = "false"
        for doc in ({}, dict(EXAMPLE, modules=[]), dict(EXAMPLE, modules={"demo.tools.widget": {}}),
                    dict(EXAMPLE, dependencies=[]), dict(EXAMPLE, version=True), bad_options):
            with self.subTest(doc=doc), self.assertRaises(ValueError):
                self.studio.handle("catalog-preview", {"document": doc})
        for payload in ({}, {"url": DOCS, "document": EXAMPLE}):
            with self.assertRaises(ValueError):
                self.studio.handle("catalog-preview", payload)
        with self.assertRaisesRegex(ValueError, "expired"):
            self.studio.handle("catalog-import", {"token": "expired"})
        self.assertFalse(self.config.exists())

    def test_documented_release_normalizes_static_options_and_formats(self):
        payload = archive()
        record = release(payload)
        with patch("studio.project.online_catalog._fetch", side_effect=[
                b"<p>Collection version <b>2.0.0</b></p>", json.dumps(record).encode(), payload]) as fetch:
            doc, _ = validated_bundle(from_documentation(DOCS + "#plugins"))
        self.assertEqual(fetch.call_args_list[0].args[0], DOCS)
        self.assertTrue(fetch.call_args_list[1].args[0].endswith("/demo/tools/versions/2.0.0/"))
        self.assertEqual(fetch.call_args_list[2].args[0], record["download_url"])
        self.assertTrue(fetch.call_args_list[2].kwargs["artifact"])
        self.assertEqual(doc["archive_sha256"], record["artifact"]["sha256"])
        self.assertEqual(set(doc["modules"]), {"widget", "windows"})
        options = doc["modules"]["widget"]["options"]
        self.assertTrue(options["size"]["required"])
        self.assertEqual(options["state"]["choices"], ["new", "old"])
        self.assertEqual(doc["modules"]["windows"]["options"]["validate"]["type"], "bool")

    def test_bad_locations_and_mismatching_releases(self):
        for url in (DOCS.replace("docs.ansible.com", "example.org"), DOCS.replace("https:", "http:"),
                    DOCS.replace("demo/tools/index.html", "demo/tools/widget_module.html"),
                    DOCS.replace("docs.ansible.com", "user@docs.ansible.com"), DOCS + "?redirect=yes"):
            with self.subTest(url=url), patch("studio.project.online_catalog._fetch") as fetch, self.assertRaises(ValueError):
                from_documentation(url)
            fetch.assert_not_called()
        self.assertFalse(_allowed("https://example.s3.amazonaws.com/package", "galaxy.ansible.com", True))
        self.assertTrue(_allowed("https://ansible-galaxy-ng.s3.dualstack.us-east-1.amazonaws.com/package",
                                 "galaxy.ansible.com", True))
        for mode, pattern in (("checksum", "SHA-256"), ("manifest", "manifest"), ("version", "matching release")):
            payload = archive("1.0" if mode == "manifest" else "2.0.0")
            record = release(payload)
            if mode == "checksum":
                record["artifact"]["sha256"] = "0"*64
            if mode == "version":
                record["version"] = "3.0"
            with self.subTest(mode=mode), patch("studio.project.online_catalog._fetch", side_effect=[
                    b"<p>Collection version 2.0.0</p>", json.dumps(record).encode(), payload]), self.assertRaisesRegex(ValueError, pattern):
                self.studio.handle("catalog-preview", {"url": DOCS})
        self.assertFalse(self.config.exists())
