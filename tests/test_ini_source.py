from pathlib import Path
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

from studio.project.draft_recovery import DraftRecovery
from studio.project.explorer import ProjectExplorer
from studio.project.source_search import SourceSearch
from studio.project.source_workspace import compare_source, new_source, read_source, save_sources, source_name, source_revision, workspace_index

LAB = "\ufeff# lab\r\n[app]\r\nlab01 ansible_connection=local\r\n[app:vars]\r\nport=8000\r\n"


class IniSourceTests(unittest.TestCase):
    def setUp(self):
        scope = tempfile.TemporaryDirectory()
        self.addCleanup(scope.cleanup)
        self.root = Path(scope.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.explorer = ProjectExplorer(self.project)

    def put(self, name, text):
        target = self.project / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode())
        return target

    def test_revision_diff_save_and_external_change(self):
        target = self.put("inventories/lab/hosts", LAB)
        name = "inventories/lab/hosts"
        self.assertEqual(read_source(self.project, name)["text"], LAB)
        draft = LAB.replace("lab01", "lab02")
        self.assertIn("+lab02", compare_source(self.project, name, LAB, draft)["draftDiff"])
        revisions = {name: source_revision(LAB)}
        save_sources(self.project, {name: draft}, revisions=revisions, save=False)
        self.assertEqual(target.read_bytes(), LAB.encode())
        save_sources(self.project, {name: draft}, revisions=revisions, save=True)
        self.assertEqual(target.read_bytes(), draft.encode())
        with self.assertRaises(FileExistsError):
            save_sources(self.project, {name: LAB}, revisions=revisions, save=True)
        self.assertEqual(target.read_bytes(), draft.encode())

    def test_create_and_remove_undo(self):
        for name in ("inventories/dev.ini", "team-targets"):
            self.explorer.create(name, "ini")
            self.assertEqual(self.project.joinpath(name).read_text(), "[all]\n")
            with self.assertRaises(FileExistsError):
                self.explorer.create(name, "ini")
            record = self.explorer.preview(name)
            undo = self.explorer.remove(name, record["revision"])
            self.assertFalse((self.project / name).exists())
            self.explorer.restore(undo["undo"])
            self.assertTrue((self.project / name).is_file())
        self.assertEqual(new_source(self.project, "inventories/new")["text"], "[all]\n")
        with self.assertRaises(ValueError):
            self.explorer.create("site.yml", "ini")

    def test_only_inventory_candidates_in_tree_and_index(self):
        for name, body in {"hosts.ini":"[all]\nnode\n","targets":"[all]\nsecond\n",
                           "service.ini":"[service]\ninterval=30\n","README":"project",
                           "Makefile":"all:\n\techo files\n","inventory-script":"#!/usr/bin/env python\nprint(0)\n",
                           "group_vars/web":"some_yaml: pg\n"}.items():
            self.put(name,body)
        self.put("play.yml", "- hosts: all\n  tasks: []\n")
        tree = {e["name"]: e["kind"] for e in self.explorer.children("")["entries"]}
        self.assertEqual({n for n, kind in tree.items() if kind == "source"}, {"hosts.ini","targets","play.yml"})
        overlay = {"draft.ini":"[lab]\nnew01\n","targets":"[all]\nnew02\n"}
        index = workspace_index(self.project, overlay)
        self.assertEqual(set(index["files"]), {"play.yml","draft.ini","targets","hosts.ini"})
        self.assertFalse(any(row["path"] in overlay for row in index["symbols"]+index["problems"]))
        with self.assertRaises(ValueError):
            source_name("hosts.ini")

    def test_disallow_link_or_noninventory_overwrite_and_invalid_content(self):
        conf = self.put("app.ini", "[defaults]\nthreads = 3\n")
        with self.assertRaises(ValueError):
            read_source(self.project, "app.ini")
        with self.assertRaises(ValueError):
            save_sources(self.project, {"app.ini": "[all]\nnode\n"}, {"app.ini": conf.read_text()}, save=True)
        existing = self.put("lab.ini", "[all]\nnode\n")
        linked = self.project / "linked.ini"
        os.link(existing, linked)
        with self.assertRaises(ValueError):
            read_source(self.project, "linked.ini")
        linked.unlink()
        for bad in ("[malformed\n","#!/bin/sh\nexit 0\n","[app]\nnode\n"*130+"bogus = flag\n"):
            with self.assertRaises(ValueError):
                save_sources(self.project, {"lab.ini": bad}, {"lab.ini": existing.read_text()}, save=True)
        self.assertEqual(existing.read_text(), "[all]\nnode\n")

    def test_sensitive_assignments_excluded_from_open_search_and_recovery(self):
        for key in ("ansible_ssh_pass","ansible_become_pass","access_token","sshpass"):
            name = "secret-hosts.ini"
            original = "[web]\nnode\n"
            private = "[web]\nnode "+key+"=fixture-secret example=ok\n"
            self.put(name, private)
            with self.assertRaisesRegex(ValueError, "credentials"):
                read_source(self.project, name)
            with self.assertRaises(ValueError):
                save_sources(self.project, {name: original}, {name: private}, save=True)
            self.assertEqual(SourceSearch().find(self.project, {"paths":[name],"query":"fixture-secret"})["matches"], [])
            db = DraftRecovery(self.project, self.root/"drafts.sqlite")
            capture = db.capture({"id":"b"*32,"sequence":1,"models":{"sources":[{"path":name,"original":original,"text":private}]}})
            self.assertIn(name, capture["excluded"])
            self.assertEqual(db.list()["sessions"], [])
        self.put("public.ini","[lab]\nlab01 ansible_ssh_private_key_file=~/.ssh/lab\n")
        self.assertIn("lab01", read_source(self.project, "public.ini")["text"])

    def test_move_updates_config_and_copy_reference_without_exposing_other_settings(self):
        from studio.refactor.file_move import move_file
        old, new = "inventories/qa.ini", "environments/qa/hosts"
        self.put(old, LAB)
        config = "# controller\r\n[defaults]\r\ninventory = elsewhere.ini, ./inventories/qa.ini  ; choose by region\r\nother = fixture-private\r\n"
        self.put("ansible.cfg", config)
        self.put("copy.yml", "- hosts: all\n  tasks:\n    - name: Copy seed\n      copy: {src: inventories/qa.ini, dest: /tmp/seed}\n")
        request = {"from":old, "to":new}
        preview = move_file(self.project, request)
        self.assertIn("ansible.cfg", preview["paths"])
        self.assertIn("copy.yml", preview["paths"])
        self.assertNotIn("fixture-private", str(preview))
        with self.assertRaisesRegex(ValueError, "acknowledge"):
            move_file(self.project,{**request,"revision":preview["revision"]},apply=True)
        move_file(self.project, {**request,"revision":preview["revision"],"reviewedManual":True},apply=True)
        self.assertFalse((self.project / old).exists())
        self.assertEqual((self.project / new).read_bytes(), LAB.encode())
        self.assertEqual((self.project / "ansible.cfg").read_bytes(),config.replace(old,new).encode())
        self.assertIn(new,(self.project / "copy.yml").read_text())

    def test_unrelated_ini_draft_does_not_block_yaml_move(self):
        from studio.refactor.file_move import move_file
        self.put("main.yml","---\n")
        self.put("hosts.ini","[app]\nsaved\n")
        workspace = {"changes":{"hosts.ini":"[app]\nedited\n"},"revisions":{"hosts.ini":"stale-for-unrelated-file"}}
        request = {"from":"main.yml","to":"renamed.yml","workspace":workspace}
        preview = move_file(self.project,request)
        move_file(self.project,{**request,"revision":preview["revision"],"reviewedManual":True},apply=True)
        self.assertEqual((self.project/"hosts.ini").read_text(),"[app]\nsaved\n")
        self.assertEqual(preview["savedDrafts"],[])

    def test_incomplete_group_edit_can_be_compared_and_recovered_before_save(self):
        name = "inventory.ini"
        self.put(name, LAB)
        draft = LAB + "[next"
        self.assertIn("+[next",compare_source(self.project,name,LAB,draft)["draftDiff"])
        db = DraftRecovery(self.project,self.root/"drafts.sqlite")
        session = {"id":"e"*32,"sequence":1,"models":{"sources":[{"path":name,"original":LAB,"text":draft}]}}
        db.capture(session)
        info = db.list()["sessions"][0]
        self.assertEqual(db.inspect(info)["entries"][name]["text"],draft)
        with self.assertRaises(ValueError):
            save_sources(self.project,{name:draft},{name:LAB},save=True)
        session["models"]["sources"][0]["text"] += "\nnode ansible_become_pass=private"
        self.assertIn(name,db.capture({**session,"sequence":2})["excluded"])
        self.assertEqual(db.list()["sessions"],[])

    def test_search_drafts_and_recovery(self):
        name = "lab.ini"
        self.put(name, LAB)
        draft = LAB.replace("lab01", "edited01")
        result = SourceSearch().find(self.project, {"query":"edited01","paths":[name],"drafts":{name:draft}})
        self.assertEqual([(r["line"], r["draft"]) for r in result["matches"]], [(3,True)])
        db = DraftRecovery(self.project, self.root / "drafts.sqlite")
        db.capture({"id":"c"*32,"sequence":1,"models":{"sources":[{"path":name,"original":LAB,"text":draft}]}})
        self.assertIn(name, db.list()["sessions"][0]["paths"])
        self.assertEqual(read_source(self.project, name)["text"], LAB)

    @unittest.skipUnless(os.name=="posix", "POSIX file modes")
    def test_real_posix_executable_rejected_and_saved_mode_preserved(self):
        target = self.put("hosts", "[all]\nnode\n")
        target.chmod(0o750)
        with self.assertRaisesRegex(ValueError,"Executable"):
            read_source(self.project,"hosts")
        target.chmod(0o640)
        save_sources(self.project,{"hosts":"[all]\nnew01\n"},{"hosts":target.read_text()},save=True)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode),0o640)

    @unittest.skipUnless(shutil.which("ansible-inventory"), "Needs a local Ansible control node")
    def test_real_inventory_parser_uses_edited_group_host_and_value(self):
        import json
        name="environments/lab/hosts"
        before="[web]\nfirst ansible_connection=local\n[web:vars]\nport=80\n[service:children]\nweb\n"
        path=self.put(name,before)
        command=["ansible-inventory","-i",str(path),"--list"]
        def inventory():
            return json.loads(subprocess.run(command,cwd=self.project,check=True,text=True,capture_output=True).stdout)
        self.assertEqual(inventory()["web"]["hosts"],["first"])
        save_sources(self.project,{name:before.replace("first","second").replace("80","8080")},{name:before},save=True)
        parsed=inventory()
        self.assertEqual(parsed["web"]["hosts"],["second"])
        self.assertEqual(str(parsed["_meta"]["hostvars"]["second"]["port"]),"8080")
        self.assertIn("web",parsed["service"]["children"])
