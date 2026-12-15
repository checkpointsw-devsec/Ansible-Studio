"""Run with python3 tests/test_loop_playbook.py -v on Linux or WSL with ansible-playbook installed."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


WORKSPACE = Path(__file__).resolve().parents[1] / "workspace"
PLAYBOOK = "05-conditional-loops.yml"
TASK_FILE = "tasks/studio-loop-f596d800-9201-409a-98df-a9fef1380ba8.yml"
ANSIBLE = shutil.which("ansible-playbook")


@unittest.skipUnless(os.name == "posix" and ANSIBLE, "Requires ansible-playbook on Linux or WSL")
class ConditionalLoopsTest(unittest.TestCase):
    def run_example(self, sites=None):
        # Isolate the two example files from inventory, plugins and user configuration.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tasks").mkdir()
            for name in (PLAYBOOK, TASK_FILE):
                shutil.copyfile(WORKSPACE / name, root / name)
            config = root / "ansible.cfg"
            config.write_text("[defaults]\n", encoding="utf-8")
            env = {
                "HOME": str(root),
                "PATH": os.environ["PATH"],
                "LANG": "C.UTF-8",
                "ANSIBLE_CONFIG": str(config),
                "ANSIBLE_NOCOLOR": "1",
            }
            command = [ANSIBLE, "-i", "localhost,", PLAYBOOK]
            if sites is not None:
                command.extend(["--extra-vars", json.dumps({"sites": sites})])
            result = subprocess.run(
                command, cwd=root, env=env, text=True, timeout=60,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            self.assertEqual(result.returncode, 0, result.stdout)
            return result.stdout

    def test_single_and_grouped_loops_keep_enabled_sites_in_order(self):
        output = self.run_example()
        self.assertIn("Reported sites are Headquarters, Branch 2", output)

    def test_no_enabled_sites_skips_both_loops(self):
        output = self.run_example([{"name": "Offline", "enabled": False}])
        self.assertIn("Reported sites are none", output)


if __name__ == "__main__":
    unittest.main()
