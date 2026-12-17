"""Observe hashes returned by the selected Ansible runtime's project file loader."""

import hashlib
import json
import os
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import runpy
import sys


def install(expected=None):
    try:
        from ansible.parsing.dataloader import DataLoader
        original = DataLoader._get_file_contents
    except (ImportError, AttributeError):
        return
    root, seen = Path.cwd(), set()

    def observed(loader, filename, *args, **kwargs):
        result = original(loader, filename, *args, **kwargs)
        try:
            content, show = result
            path = Path(loader.path_dwim(filename))
            if show and path.suffix.lower() in (".yaml", ".yml", ".j2", ".jinja", ".jinja2"):
                name = path.relative_to(root).as_posix()
                if len(content) <= 2 * 1024 * 1024 and all(not p.startswith(".") and "vault" not in p.lower()
                                                            for p in Path(name).parts):
                    digest = hashlib.sha256(content).hexdigest()
                    if expected and name in expected and digest != expected[name]:
                        raise RuntimeError("The saved breakpoint source changed before Ansible loaded it: " + name)
                    if (name, digest) not in seen and (len(seen) < 1000 or expected and name in expected):
                        seen.add((name, digest))
                        print("STUDIO_SOURCE " + json.dumps([name, digest]), flush=True)
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return result

    DataLoader._get_file_contents = observed
    return seen


if __name__ == "__main__":
    sys.argv = sys.argv[1:]
    sys.path[0] = str(Path(sys.argv[0]).resolve().parent)
    config = os.environ.get("STUDIO_BREAKPOINT_FILE")
    expected = {s["path"]:s["revision"] for s in json.loads(Path(config).read_text(encoding="utf-8"))} if config else {}
    observed = install(expected)
    if config:
        if observed is None:
            sys.exit("Studio cannot verify breakpoint source with this Ansible loader.")
        spec = spec_from_file_location("studio_breakpoint_hook", Path(__file__).with_name("breakpoint_hook.py"))
        hook = module_from_spec(spec)
        spec.loader.exec_module(hook)
        hook.install(config, observed)
    from ansible.release import __version__
    print("STUDIO_RUNTIME " + json.dumps({"core": __version__}), flush=True)
    runpy.run_path(sys.argv[0], run_name="__main__")
