"""Exercise file moves through the installed Ansible loader with a disposable localhost project."""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from studio.refactor.file_move import move_file


@unittest.skipUnless(shutil.which("ansible-playbook"), "Needs a local Ansible control node")
class AnsibleFileMoveTest(unittest.TestCase):
    def test_imports_variables_roles_and_templates_render_the_same_after_moves(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            def write(name, text):
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            write("site.yml", "- hosts: localhost\n  gather_facts: false\n  vars_files: [vars/settings.yml]\n  tasks:\n"
                              "    - import_tasks: tasks/shared.yml\n    - include_role: {name: demo}\n")
            write("tasks/shared.yml", "- import_tasks: child.yml\n")
            write("tasks/child.yml", "- template:\n    src: master.j2\n    dest: '{{ playbook_dir }}/rendered.txt'\n")
            write("vars/settings.yml", "label: Same result\n")
            write("templates/master.j2", "{% include 'part.j2' %}\n")
            write("templates/part.j2", "{{ label }}\n")
            write("roles/demo/tasks/main.yml", "- assert: {that: [\"label == 'Same result'\"]}\n")
            env = {**os.environ, "ANSIBLE_HOME": str(Path(tmp) / "ansible"), "ANSIBLE_NOCOLOR":"1"}
            def run():
                result = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", "site.yml"],
                                        cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, timeout=70)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertEqual((root / "rendered.txt").read_text().strip(), "Same result")
            run()
            for old, new in (("tasks/shared.yml", "roles/app/tasks/util/renamed.yml"),
                             ("roles/demo/tasks/main.yml", "roles/demo/tasks/setup.yml"),
                             ("vars/settings.yml", "vars/environments/lab.yml"),
                             ("templates/part.j2", "templates/snippets/other.j2")):
                req = {"from":old, "to":new}
                plan = move_file(root, req)
                self.assertFalse(plan["blocked"], plan)
                move_file(root, {**req, "revision":plan["revision"], "reviewedManual":True}, apply=True)
            (root / "rendered.txt").unlink()
            run()
