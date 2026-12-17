"""Resolve debugger stops against task locations in the saved project."""

from collections import Counter
import re

from studio.analysis.task_inputs import condition_inputs, task_inputs
from studio.execution.failure_details import hidden_watch, watch_preview
from studio.project.source_workspace import mask_no_log
from studio.variables.project_variables import Definitions
from studio.variables.variable_context import node_at


_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")


def breakpoint_tasks(project):
    definitions = Definitions(project)
    result, hidden = [], {}
    for symbol in definitions.graph.symbols:
        path, line = symbol["path"], symbol["line"]
        task = node_at(definitions.documents[path], symbol["trail"])
        action = symbol["module"].rsplit(".", 1)[-1]
        if not action or action in ("import_tasks", "import_role", "meta") or "block" in task:
            continue
        if path not in hidden:
            safe, masked = mask_no_log(path, definitions.texts[path])
            hidden[path] = {i for i, row in enumerate(safe.splitlines(), 1) if masked and row == "# Hidden by no_log"}
        private = line in hidden[path]
        conditions = []
        if not private:
            for i in range(len(symbol["trail"])+1):
                owner = node_at(definitions.documents[path], symbol["trail"][:i])
                if isinstance(owner, dict) and "when" in owner:
                    when = owner["when"]
                    conditions.extend(when if isinstance(when,list) else [when])
        names = condition_inputs(conditions)
        result.append(dict(path=path, line=line, column=task.lc.col + 1, trail=symbol["trail"],
                           name="Protected task" if private else symbol["name"], protected=private,
                           variables=[] if private else sorted(set(names).union(task_inputs(task))), conditions=names, revision=definitions.revisions[path]))
    counts = Counter((row["path"], row["line"]) for row in result)
    for row in result:
        row["uniqueLine"] = counts[row["path"], row["line"]] == 1
    return sorted(result, key=lambda row: (row["path"], row["line"], row["column"]))


def stored_watches(raw, stops, cleaner):
    allowed = {name for stop in stops for name in stop["watch"]}
    conditions = {name for stop in stops for name in stop.get("conditions", [])}
    result = []
    for item in raw[:32] if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or name not in allowed:
            continue
        allowed.remove(name)
        state = item.get("state")
        if hidden_watch(name) or state == "protected":
            result.append(dict(name=name, state="protected"))
        elif state == "undefined":
            result.append(dict(name=name, state="undefined"))
        elif state == "available":
            preview = watch_preview(item.get("value"), cleaner)
            if preview == "[protected]":
                result.append(dict(name=name, state="protected"))
            else:
                result.append(dict(name=name, state=state, value=preview))
        if result and result[-1]["name"] == name and name in conditions:
            result[-1]["condition"] = True
    return result


def validate_breakpoints(project, requested):
    if not isinstance(requested, list) or not 1 <= len(requested) <= 64:
        raise ValueError("Choose between one and 64 task breakpoints.")
    available = {(row["path"],row["line"],row["column"]):row for row in breakpoint_tasks(project)}
    result = []
    for entry in requested:
        if not isinstance(entry, dict):
            raise ValueError("Choose a saved task for each breakpoint.")
        key = entry.get("path"), entry.get("line"), entry.get("column")
        row = available.get(key)
        if not row or row["revision"] != entry.get("revision"):
            raise ValueError("A breakpoint source changed. Select the saved task again.")
        host = entry.get("host", "")
        if not isinstance(host, str) or len(host)>255 or re.search(r"[\x00-\x1f\x7f]", host):
            raise ValueError("Enter an inventory host name for the breakpoint.")
        names = entry.get("watch", row["variables"])
        if not isinstance(names,list) or len(names)>32 or any(not isinstance(n,str) or not _NAME.fullmatch(n) for n in names):
            raise ValueError("Choose up to 32 simple variable names to inspect.")
        result.append(dict(path=key[0], line=key[1], column=key[2], host=host, protected=row["protected"],
                           watch=[] if row["protected"] else list(dict.fromkeys(names)), conditions=row["conditions"],
                           revision=row["revision"], uniqueLine=row["uniqueLine"]))
    return result
