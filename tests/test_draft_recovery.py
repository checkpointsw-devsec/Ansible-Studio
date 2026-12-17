from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from studio.project.documents import Documents
from studio.project.draft_recovery import DraftRecovery


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.db = self.root / "private" / "drafts.sqlite3"
        self.store = DraftRecovery(self.project, self.db)
        self.tab = "a" * 32

    def record(self, entries, groups=None, sequence=1, tab=None):
        return self.store.store({"id": tab or self.tab, "entries": entries, "groups": groups or [], "sequence": sequence})

    def test_restart_review_and_compare_creation_and_external_edits(self):
        original = "# before\r\nport: 80\r\n"
        (self.project / "vars.yml").write_bytes(original.encode())
        self.assertEqual(self.store.list()["sessions"], [])
        self.assertFalse(self.db.exists())
        self.record({"vars.yml": {"text": "port: 443\r\n", "original": original},
                     "fresh.j2": {"text": "Hello", "original": None}}, [["vars.yml", "fresh.j2"]])
        reopened = DraftRecovery(self.project, self.db)
        session, = reopened.list()["sessions"]
        checkpoint = reopened.inspect(session)
        self.assertEqual(checkpoint["entries"]["vars.yml"]["latest"], original)
        self.assertFalse(checkpoint["entries"]["fresh.j2"]["stale"])
        self.assertFalse((self.project / "fresh.j2").exists())
        (self.project / "vars.yml").write_text("port: 8080\n")
        self.assertTrue(reopened.inspect(session)["entries"]["vars.yml"]["stale"])
        self.assertEqual(checkpoint["groups"], [["vars.yml", "fresh.j2"]])
        self.assertEqual(list(self.project.iterdir()), [self.project / "vars.yml"])
        reopened.forget(session)
        self.assertEqual(reopened.list(), {"sessions": []})

    def test_protected_originals_drafts_and_groups_stay_out_of_storage(self):
        result = self.record({
            "keep.j2": {"text": "unrelated", "original": None},
            "play.yml": {"text": "- hosts: all\n  no_log: true\n", "original": ""},
            "linked.j2": {"text": "should stay with play", "original": None},
            "unsafe.j2": {"text": "clean", "original": "api_key=literal-value"},
        }, [["play.yml", "linked.j2"]])
        self.assertEqual(result["paths"], ["keep.j2"])
        self.assertEqual(set(result["excluded"]), {"play.yml", "linked.j2", "unsafe.j2"})
        data = self.db.read_bytes()
        self.assertNotIn(b"literal-value", data)
        self.assertNotIn(b"should stay with play", data)
        with self.assertRaises(ValueError):
            self.record({"../escape.yml": {"text": "", "original": None}})

    def test_different_tabs_late_writes_and_stale_review(self):
        entry = {"page.j2": {"text": "one", "original": ""}}
        self.record(entry)
        first, = self.store.list()["sessions"]
        entry["page.j2"]["text"] = "two"
        self.record(entry, sequence=3)
        self.record({"page.j2": {"text": "late", "original": ""}}, sequence=2)
        with self.assertRaises(FileExistsError):
            self.store.forget(first)
        self.record(entry, tab="b" * 32)
        self.record({}, sequence=4)
        self.record(entry, sequence=3)
        remaining, = self.store.list()["sessions"]
        self.assertEqual(remaining["id"], "b" * 32)

    def test_new_playbook_and_generated_loop_companion_recover_as_one_group(self):
        child = "tasks/studio-loop-68eef027-f8b9-40df-ad73-fbfec92cc2a4.yml"
        task = {"name": "Process items", "module": "ansible.builtin.include_tasks", "args": {"file": child},
                "extras": {"loop": ["east", "west"]}, "childText": None,
                "children": [{"name": "Report item", "module": "ansible.builtin.debug", "args": {"msg": "{{ item }}"}}]}
        name = "nested/entry.yml"
        models = {"canvases": [{"path": name, "original": None, "source": "",
                                "plays": [{"hosts": "localhost", "tasks": [task]}]}], "active": name}
        result = self.store.capture({"id": self.tab, "models": models})
        self.assertEqual(result["waiting"], [])
        checkpoint = self.store.inspect(self.store.list()["sessions"][0])
        self.assertEqual(checkpoint["groups"], [[name, "nested/" + child]])
        self.assertIn("Report item", checkpoint["entries"]["nested/" + child]["text"])
        self.assertEqual(checkpoint["active"], name)
        self.assertEqual(list(self.project.iterdir()), [])

    def test_interrupted_large_checkpoint_is_replaced_only_after_all_fragments(self):
        import json
        self.record({"a.j2": {"original": None, "text": "old"}})
        payload = json.dumps({"sources": [{"path": "b.j2", "original": None, "text": "new Ω"}]}, ensure_ascii=False)
        request = {"id": self.tab, "sequence": 2}
        self.store.piece(dict(request, part=0, text=payload[:25]))
        self.assertEqual(self.store.list()["sessions"][0]["paths"], ["a.j2"])
        with self.assertRaises(FileExistsError):
            self.store.piece(dict(request, part=2, text=""))
        self.store.piece(dict(request, part=1, text=payload[25:], last=True))
        session, = self.store.list()["sessions"]
        self.assertEqual(self.store.inspect(session)["entries"]["b.j2"]["text"], "new Ω")

    def test_unrenderable_group_keeps_last_valid_copy_while_other_edits_update(self):
        before = {"a.yml": {"text": "first: ok", "original": None},
                  "task.yml": {"text": "[]", "original": None}}
        self.record(before, [["a.yml", "task.yml"]])
        models = {"canvases": [{"path": "a.yml", "original": None, "source": "not a playbook",
                                "plays": [], "companions": {}}],
                  "sources": [{"path": "fresh.j2", "original": None, "text": "separate change"}]}
        result = self.store.capture({"id": self.tab, "models": models, "sequence": 2})
        self.assertIn("a.yml", result["waiting"])
        checkpoint = self.store.inspect(self.store.list()["sessions"][0])
        self.assertTrue(checkpoint["entries"]["a.yml"]["lastValid"])
        self.assertEqual(checkpoint["entries"]["task.yml"]["text"], "[]")
        self.assertEqual(checkpoint["entries"]["fresh.j2"]["text"], "separate change")
        self.assertEqual(checkpoint["groups"], [["a.yml", "task.yml"]])

    def test_competing_canvas_and_source_drafts_preserve_both_versions(self):
        name = "entry.yml"
        before = "- hosts: all\n  tasks:\n    - name: First\n      debug: {}\n"
        (self.project / name).write_text(before)
        plays = Documents(self.project).open(name)["plays"]
        plays[0]["tasks"][0]["name"] = "Canvas change"
        models = {"canvases": [{"path": name, "original": before, "source": before, "plays": plays}],
                  "sources": [{"path": name, "text": before.replace("First", "Source change"), "original": before}]}
        self.store.capture({"id": self.tab, "models": models})
        session, = self.store.list()["sessions"]
        data = self.store.inspect(session)["entries"][name]
        self.assertIn("Source change", data["text"])
        self.assertIn("Canvas change", data["variants"][0]["text"])
