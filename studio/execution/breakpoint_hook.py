"""Pause the selected Ansible controller before it queues a host's task."""

from collections import defaultdict
from functools import wraps
from importlib.util import module_from_spec, spec_from_file_location
import inspect
import json
import os
from pathlib import Path
import re
import time
import uuid


def install(filename, observed):
    from ansible.errors import AnsibleError
    from ansible.plugins.strategy import StrategyBase

    original = getattr(StrategyBase, "_queue_task", None)
    if original is None or list(inspect.signature(original).parameters)[1:4] != ["host","task","task_vars"]:
        raise AnsibleError("This Ansible strategy interface cannot pause before a host task.")
    spec = spec_from_file_location("studio_breakpoint_redaction", Path(__file__).with_name("failure_details.py"))
    diagnostics = module_from_spec(spec)
    spec.loader.exec_module(diagnostics)
    folder, root = Path(filename).parent, Path.cwd().resolve()
    stops = defaultdict(list)
    for entry in json.loads(Path(filename).read_text(encoding="utf-8")):
        stops[entry["path"],entry["line"]].append(entry)
    private = defaultdict(set)
    redaction = os.environ.get("STUDIO_FAILURE_INPUTS")
    launch = json.loads(Path(redaction).read_text(encoding="utf-8")) if redaction else {}
    @wraps(original)
    def queue(strategy, host, task, task_vars, *args, **kwargs):
        alias = host.get_name()
        action = str(getattr(task,"action","")).rsplit(".",1)[-1]
        args_map = getattr(task,"args",{}) or {}
        guarded = diagnostics.enabled(getattr(task,"no_log",False)) or diagnostics.enabled(task_vars.get("ansible_no_log"))
        if args:
            guarded = guarded or diagnostics.enabled(getattr(args[0], "no_log", False))
        if guarded:
            unsafe = private["*"] if getattr(task,"delegate_facts",False) else private[alias]
            if getattr(task,"register",None):
                unsafe.add(str(task.register))
            if action == "set_fact":
                for key in args_map:
                    unsafe.add(key if isinstance(key,str) and key.isidentifier() else "*")
            if action == "include_vars":
                unsafe.add(args_map.get("name") or "*")
        match = re.match(r"^(.*?):(\d+)(?::(\d+))?$", task.get_path() or "")
        if match:
            try:
                path = Path(match[1]).resolve().relative_to(root).as_posix()
            except (OSError,ValueError):
                path = ""
            line = int(match[2])
            candidates = [s for s in stops.get((path,line),()) if not s["host"] or s["host"]==alias]
            if candidates:
                pos = getattr(getattr(task,"_ds",None),"ansible_pos",None)
                column = pos[2] if pos and len(pos)>2 else int(match[3]) if match[3] else None
                if column is None and any(not s["uniqueLine"] for s in candidates):
                    raise AnsibleError("The controller cannot distinguish the tasks sharing this breakpoint line.")
                candidates = [s for s in candidates if column is None or column==s["column"]]
            if candidates:
                expected = candidates[0]["revision"]
                if {digest for name,digest in observed if name==path} != {expected}:
                    raise AnsibleError("The breakpoint source changed or could not be verified before dispatch.")
                guarded = guarded or any(s["protected"] for s in candidates)
                watches = []
                sensitive = {k:v for k,v in task_vars.items() if isinstance(k,str) and diagnostics.sensitive_watch_key(k)}
                private_names = private[alias] | private["*"]
                hidden_values = [task_vars[n] for n in private_names if n in task_vars]
                cleaner = diagnostics.Redactor(launch, sensitive, args_map, {"protected_token":hidden_values})
                if not guarded:
                    for key in dict.fromkeys(n for s in candidates for n in s["watch"]):
                        if diagnostics.hidden_watch(key) or any(t in private[h] for h in (alias,"*") for t in (key,"*")):
                            watches.append(dict(name=key,state="protected"))
                        elif key not in task_vars:
                            watches.append(dict(name=key,state="undefined"))
                        else:
                            watches.append(dict(name=key,state="available",value=diagnostics.watch_preview(task_vars[key],cleaner)))
                token = uuid.uuid4().hex
                event = dict(outcome="breakpoint",host=alias,path=path,line=line,protected=bool(guarded),
                             column=candidates[0]["column"], task="Protected task" if guarded else cleaner.excerpt(task.get_name(),500,2)[0],
                             message="Paused before dispatch",watch=watches,pauseId=token)
                print("STUDIO_EVENT " + json.dumps(event,ensure_ascii=True), flush=True)
                while folder.is_dir() and not (folder/"cancel").exists():
                    if (folder/("resume-"+token)).is_file():
                        break
                    time.sleep(0.12)
                if not folder.is_dir() or (folder/"cancel").exists():
                    raise AnsibleError("Run cancelled before the selected task.")
        return original(strategy, host, task, task_vars, *args, **kwargs)

    StrategyBase._queue_task = queue
    initializer = StrategyBase.__init__

    @wraps(initializer)
    def init(strategy, *args, **kwargs):
        if type(strategy)._queue_task is not queue:
            raise AnsibleError("This strategy uses a custom dispatch method. Choose linear or free for task breakpoints.")
        initializer(strategy, *args, **kwargs)
    StrategyBase.__init__ = init
