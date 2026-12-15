"""Run with python3 tests/test_rest_playbook.py -v on Linux or WSL with ansible-playbook installed."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest


EXAMPLE = Path(__file__).resolve().parents[1] / "workspace" / "04-rest-api.yml"
ANSIBLE = shutil.which("ansible-playbook")


class StatusHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append((self.path, self.headers.get("Accept"), "Authorization" in self.headers))
        if self.path != "/api/status":
            self.send_error(404)
            return
        body = json.dumps(self.server.payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@unittest.skipUnless(os.name == "posix" and ANSIBLE, "Requires ansible-playbook on Linux or WSL")
class RestPlaybookTest(unittest.TestCase):
    def run_example(self, status):
        # Copy only this example. Do not load workspace inventory, group_vars,
        # project plugins, credentials or Ansible settings from the user's home.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(EXAMPLE, root / EXAMPLE.name)
            config = root / "ansible.cfg"
            config.write_text("[defaults]\n", encoding="utf-8")
            env = {
                "HOME": str(root),
                "PATH": os.environ["PATH"],
                "LANG": "C.UTF-8",
                "ANSIBLE_CONFIG": str(config),
                "ANSIBLE_NOCOLOR": "1",
            }
            with ThreadingHTTPServer(("127.0.0.1", 0), StatusHandler) as server:
                service = "demo-" + secrets.token_hex(4)
                server.payload = {"service": service, "status": status}
                server.requests = []
                thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
                thread.start()
                try:
                    variables = {"rest_demo_port": server.server_port, "ansible_python_interpreter": sys.executable}
                    result = subprocess.run(
                        [ANSIBLE, "-i", "localhost,", EXAMPLE.name, "--extra-vars", json.dumps(variables)],
                        cwd=root, env=env, text=True, timeout=60, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    )
                finally:
                    server.shutdown()
                    thread.join()
                self.assertEqual(server.requests, [("/api/status", "application/json", False)], result.stdout)
                return result, service

    def test_reads_json_status(self):
        result, service = self.run_example("ok")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"{service} reports ok", result.stdout)

    def test_unhealthy_response_fails_the_play(self):
        result, _ = self.run_example("degraded")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("The demo service did not report a healthy status.", result.stdout)


if __name__ == "__main__":
    unittest.main()
