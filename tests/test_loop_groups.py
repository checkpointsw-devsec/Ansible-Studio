"""Round-trip and conflict tests for task groups, in isolated project folders."""
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ruamel.yaml import YAML
from studio.server import Studio


FILE = "tasks/studio-loop-68eef027-f8b9-40df-ad73-fbfec92cc2a4.yml"
SECOND = "tasks/studio-loop-7dd21e1ea6684369ba6dd453e55781bf.yml"


def load(text):
    return YAML(typ="safe", pure=True).load(text)


def group(name=FILE):
    return {
        "name": "Process enabled servers",
        "module": "ansible.builtin.include_tasks",
        "args": {"file": name},
        "extras": {"loop": "{{ servers }}", "when": "server.enabled", "loop_control": {"loop_var": "server"}},
        "children": [
            {"name": "Start", "module": "ansible.builtin.debug", "args": {"msg": "start {{ server.name }}"}},
            {"name": "Finish", "module": "ansible.builtin.debug", "args": {"msg": "finish {{ server.name }}"}},
        ],
        "childText": None,
    }


class LoopGroupTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.base = self.root / "sub"
        self.base.mkdir()
        with patch.dict(os.environ, ANSIBLE_EDITOR_CONFIG_DIR=str(self.root / ".config")):
            self.api = Studio(self.root)
        self.path = "sub/servers.yml"
        self.parent = self.root / self.path
        self.child = self.base / FILE
        self.play = {"hosts": "localhost", "connection": "local", "tasks": [group()],
                     "vars": {"servers": [{"name": "a", "enabled": True}, {"name": "b", "enabled": False}]}}
        self.data = {"path": self.path, "text": "", "original": None, "plays": [self.play]}

    def open(self):
        data = self.api.handle("open", {"path": self.path})
        self.data = {"path": self.path, "text": data["text"], "plays": data["plays"],
                     "original": data["text"], "originalCompanions": data["companions"]}
        self.play = data["plays"][0]
        return self.play["tasks"]

    def save(self):
        return self.api.handle("save", self.data)

    def test_preview_then_save_reopen_and_edit_only_child_file(self):
        preview = self.api.handle("render", self.data)
        self.assertEqual(list(self.base.iterdir()), [])
        task = load(preview["text"])[0]["tasks"][0]
        self.assertEqual(set(task), {"name", "ansible.builtin.include_tasks", "loop", "loop_control", "when"})
        self.assertEqual(task["ansible.builtin.include_tasks"]["file"], FILE)
        self.assertEqual(task["when"], "server.enabled")
        self.assertEqual(task["loop_control"], {"loop_var": "server"})
        child = load(preview["companions"][FILE])
        self.assertEqual([x["name"] for x in child], ["Start", "Finish"])
        self.assertEqual(self.save()["files"], [self.path])
        self.assertEqual(self.child.read_bytes().decode(), preview["companions"][FILE])
        wrapped, = self.open()
        self.assertEqual(wrapped["childText"], preview["companions"][FILE])
        self.assertEqual([e["id"] for e in wrapped["children"]], [0, 1])
        self.assertEqual(self.api.handle("render", self.data), preview)
        wrapped["children"].reverse()
        wrapped["children"][0]["args"]["msg"] = "Processed {{ server.name }}"
        self.save()
        self.assertEqual(self.parent.read_bytes().decode(), preview["text"])
        first = self.open()[0]["children"][0]
        self.assertEqual(first["name"], "Finish")
        self.assertEqual(first["args"]["msg"], "Processed {{ server.name }}")

    def test_preserve_comments_during_wrap_and_unwrap(self):
        self.parent.write_text("""---
- hosts: localhost
  tasks:
    - name: First
      ansible.builtin.debug:
        msg: 'one'  # keep me
    - name: Second
      ansible.builtin.debug:
        msg: two
""")
        tasks = self.open()
        parent = group()
        parent["children"] = list(tasks)
        for row in parent["children"]:
            row["fromTask"] = row.pop("id")
        tasks[:] = [parent]
        self.save()
        self.assertIn("'one'", self.child.read_text())
        self.assertIn("# keep me", self.child.read_text())
        tasks = self.open()
        parent, = tasks
        for row in parent["children"]:
            row.update(fromChild=row.pop("id"), fromGroup=parent["id"])
        tasks[:] = parent["children"]
        unwrapped = self.save()
        self.assertEqual(unwrapped["companions"], {})
        self.assertIn("# keep me", unwrapped["text"])
        self.assertTrue(self.child.exists())
        self.assertEqual([x["name"] for x in self.open()], ["First", "Second"])

    def test_move_between_groups_before_saving_and_noop_is_exact(self):
        self.save()
        # Real-world task files can have CRLF, inline comments and no terminal newline.
        text = self.child.read_text().replace("name: Start", "name: Start   # retained").strip()
        self.child.write_bytes(text.replace("\n", "\r\n").encode())
        before = self.child.read_bytes()
        parent_before = self.parent.read_bytes()
        tasks = self.open()
        noop = self.api.handle("render", self.data)
        self.assertEqual(noop["companions"][FILE].encode(), before)
        self.save()
        self.assertEqual(self.parent.read_bytes(), parent_before)
        self.assertEqual(self.child.read_bytes(), before)
        original, = tasks
        replacement = group(SECOND)
        replacement["children"] = original["children"]
        for child in replacement["children"]:
            child.update(fromGroup=original["id"], fromChild=child.pop("id"))
        tasks[:] = [replacement]
        result = self.save()
        self.assertEqual(list(result["companions"]), [SECOND])
        self.assertIn("# retained", result["companions"][SECOND])
        self.assertEqual(self.child.read_bytes(), before)
        self.assertEqual(len(self.open()[0]["children"]), 2)

    def test_stale_group_cannot_be_unwrapped(self):
        self.save()
        old_parent = self.parent.read_bytes()
        tasks = self.open()
        parent, = tasks
        for row in parent["children"]:
            row.update(fromChild=row.pop("id"), fromGroup=parent["id"])
        tasks[:] = parent["children"]
        self.child.write_text("# external edit")
        with self.assertRaises(FileExistsError):
            self.save()
        self.assertEqual(self.parent.read_bytes(), old_parent)

    def test_ordinary_includes_stay_ordinary(self):
        self.play["tasks"] = [{"module": "ansible.builtin.include_tasks", "args": {"file": "tasks/external.yml"}}]
        self.assertEqual(self.save()["companions"], {})
        self.assertNotIn("children", self.open()[0])

    def test_conflict_is_checked_before_any_writes(self):
        self.play["tasks"].append(group(SECOND))
        self.save()
        tasks = self.open()
        old_parent, old_child = self.parent.read_bytes(), self.child.read_bytes()
        self.play["name"] = "Changed name"
        tasks[0]["children"].reverse()
        (self.base / SECOND).write_text("# external edit\n")
        with self.assertRaises(FileExistsError):
            self.save()
        self.assertEqual(self.parent.read_bytes(), old_parent)
        self.assertEqual(self.child.read_bytes(), old_child)
        self.assertEqual((self.base / SECOND).read_text(), "# external edit\n")

    def test_parent_conflict_leaves_children_intact(self):
        self.save()
        tasks = self.open()
        old_child = self.child.read_bytes()
        self.parent.write_text("# external edit")
        tasks[0]["children"].reverse()
        with self.assertRaises(FileExistsError):
            self.save()
        self.assertEqual(self.child.read_bytes(), old_child)

    def test_preexisting_file_and_path_escapes(self):
        self.child.parent.mkdir()
        self.child.write_text("# do not overwrite")
        with self.assertRaises(FileExistsError):
            self.save()
        self.assertEqual(self.child.read_text(), "# do not overwrite")
        for path in ("../" + FILE, FILE.replace("/", "\\"), "tasks/user.yml", "tasks/../../outside.yml"):
            self.play["tasks"] = [group(path)]
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.save()
        self.assertFalse(self.parent.exists())

    def test_symlinked_directory_rejected(self):
        try:
            self.child.parent.symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest("Cannot create symbolic links here.")
        with self.assertRaises(ValueError):
            self.save()
        self.assertFalse((self.root / self.child.name).exists())

    def test_rollback_new_and_edited_files_on_failure(self):
        self.save()
        tasks = self.open()
        before = self.child.read_bytes()
        tasks[0]["children"].reverse()
        tasks.append(group(SECOND))
        write = self.api.docs._write

        def failed_write(path, name, previous, content):
            if name is None:
                raise OSError("parent unavailable")
            write(path, name, previous, content)

        with patch.object(self.api.docs, "_write", side_effect=failed_write), self.assertRaises(OSError):
            self.save()
        self.assertEqual(self.child.read_bytes(), before)
        self.assertFalse((self.base / SECOND).exists())

    def test_group_integrity_and_task_guards(self):
        for children in ([], [group(SECOND)], [{"module": "debug", "args": {"password": "unprotected"}}]):
            self.play["tasks"][0]["children"] = children
            with self.subTest(children=children), self.assertRaises(ValueError):
                self.save()
        self.play["tasks"] = [group(), group()]
        with self.assertRaises(ValueError):
            self.save()
        self.assertFalse(self.parent.exists())

    def test_advanced_yaml_is_not_movable(self):
        self.parent.write_text("""- hosts: localhost
  tasks:
    - name: One
      ansible.builtin.debug: &data
        msg: hello
    - name: Two
      ansible.builtin.debug: *data
""")
        tasks = self.open()
        self.assertTrue(all(task.get("movable") is False for task in tasks))
        original = deepcopy(tasks[0])
        original["fromTask"] = original.pop("id")
        tasks[0] = group()
        tasks[0]["children"] = [original]
        with self.assertRaisesRegex(ValueError, "advanced YAML"):
            self.save()


if __name__ == "__main__":
    unittest.main()

