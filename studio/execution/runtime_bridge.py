"""Run one explicitly requested tool inside its selected Linux/WSL runtime."""

import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import time


def main():
    cancel, tool, *args = sys.argv[1:]
    executable = shutil.which(tool)
    if not executable:
        print("Studio: install " + tool + " in the selected runtime.", flush=True)
        return 127
    posix = os.name == "posix"
    command = [executable, *args]
    if posix and tool == "ansible-playbook" and os.environ.get("STUDIO_CAPTURE_SOURCE") == "1":
        try:
            with open(executable, "rb") as stream:
                first = stream.readline(512).decode("ascii").strip()
            interpreter = shlex.split(first[2:]) if first.startswith("#!") else []
            if interpreter and any(Path(word).name.startswith("python") for word in interpreter):
                command = [*interpreter, "-B", str(Path(__file__).with_name("run_observer.py")), *command]
        except (OSError, UnicodeError, ValueError):
            pass
    if tool == "ansible-playbook" and os.environ.get("STUDIO_BREAKPOINT_FILE") and executable == command[0]:
        print("Studio cannot attach task breakpoints to this ansible-playbook launcher.", flush=True)
        return 2
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=posix)
    try:
        while child.poll() is None:
            if Path(cancel).exists():
                break
            time.sleep(0.15)
    finally:
        if child.poll() is None:
            if posix:
                os.killpg(child.pid, signal.SIGTERM)
            else:
                child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                if posix:
                    os.killpg(child.pid, signal.SIGKILL)
                else:
                    child.kill()
                child.wait()
    return child.returncode


if __name__ == "__main__":
    sys.exit(main())
