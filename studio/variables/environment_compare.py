"""Compare a variable at one source task across two independent launch contexts."""

import json

from studio.variables.effective_values import effective_from_definitions
from studio.variables.project_variables import Definitions


_ABSENT = object()


def _type(value):
    if value is _ABSENT:
        return "absent"
    types = ((dict, "mapping"), (list, "list"), (str, "string"), (bool, "boolean"),
             (int, "integer"), (float, "float"))
    for cls, label in types:
        if isinstance(value, cls):
            return label
    return "null"


def _literal(value, limit=12000):
    if value is _ABSENT:
        return {"type":"absent", "text":"Absent"}
    text = json.dumps(value, ensure_ascii=False, indent=2)
    return {"type":_type(value), "text":text if len(text) <= limit else text[:limit] + "…", "truncated":len(text) > limit}


def _differences(first, second, limit=60):
    rows = []
    def visit(path, a, b):
        if len(rows) > limit:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(a.keys() | b.keys()):
                visit(path + [key], a.get(key, _ABSENT), b.get(key, _ABSENT))
                if len(rows) > limit:
                    break
        elif isinstance(a, list) and isinstance(b, list):
            for i in range(max(len(a),len(b))):
                visit(path + [i], a[i] if i < len(a) else _ABSENT, b[i] if i < len(b) else _ABSENT)
                if len(rows) > limit:
                    break
        elif _type(a) != _type(b) or a != b:
            rows.append({"path":path, "left":_literal(a,240), "right":_literal(b,240)})
    if isinstance(first, (dict,list)) and _type(second) == _type(first):
        visit([], first, second)
    return dict(rows=rows[:limit], truncated=len(rows)>limit)


def _side(definitions, anchor, name, scenario):
    if not isinstance(scenario, dict):
        raise ValueError("Choose an inventory and host for each environment.")
    inputs = ("inventory", "host", "preferredHost", "caller", "launchUnknown", "extra", "extraText")
    query = {key: scenario[key] for key in inputs if key in scenario}
    view = effective_from_definitions(definitions, dict(query, at=anchor, name=name, relocateCaller=True))
    selected = view["consumer"]
    issues = []
    if not selected or any(selected[key] != anchor[key] for key in ("path", "trail", "name")):
        issues.append("The consuming task moved or changed. Select its current location.")
    if scenario.get("caller") and scenario["caller"] != view["caller"] and not view["callerRelocated"]:
        issues.append("The selected inclusion changed. Choose a current calling context.")
    if view["inventory"] not in view["inventories"]:
        issues.append("Select a readable static YAML inventory.")
    elif view["host"] not in view["hosts"]:
        issues.append("Select a host in this inventory.")
    candidates = [] if issues else view["candidates"]
    unknown = issues or view["unknown"]
    if not issues and not view["caller"] and len(view["callers"]) > 1:
        unknown = ["Choose an inclusion to identify the definition used at this call."]
        candidates = []
    winner = candidates[0] if candidates and view["resolved"] and not unknown else None
    return dict(inventory=view["inventory"], host=view["host"], hosts=view["hosts"], inventories=view["inventories"],
                caller=view["caller"], callers=view["callers"], consumer=selected if not issues else None,
                candidates=candidates, winner=winner, display=_literal(winner["value"]) if winner is not None else None,
                unknown=unknown, names=view["names"], taskNames=view["taskNames"] if not issues else [])


def _bound_previews(side):
    """Keep long values and rounded browser numbers out of the comparison response."""
    for candidate in side["candidates"]:
        if candidate.get("protected") or candidate.get("runtime") or candidate.get("unsupported"):
            continue
        preview = _literal(candidate["value"], 2000)
        candidate["preview"] = preview["text"]
        if preview["truncated"]:
            candidate.update(value=None, truncated=True)


def compare_environments(project, data):
    anchor, name = data.get("at"), data.get("name")
    if (not isinstance(anchor, dict) or not isinstance(anchor.get("path"), str)
            or not isinstance(anchor.get("trail"), list) or not isinstance(anchor.get("name"), str)):
        raise ValueError("Select the task where this variable is read.")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Choose a variable to compare.")
    definitions = Definitions(project, data.get("drafts"))
    anchor = {k: anchor.get(k) for k in ("path", "trail", "name", "line")}
    symbol = next((s for s in definitions.graph.symbols if s["path"] == anchor["path"] and
                   s["trail"] == anchor["trail"] and s["name"] == anchor["name"]), None)
    anchor["line"] = symbol["line"] if symbol else anchor["line"] or 1
    left = _side(definitions, anchor, name, data.get("left", {}))
    right = _side(definitions, anchor, name, data.get("right", {}))
    a, b = left["winner"], right["winner"]
    values = origins = "unknown"
    fields = dict(rows=[], truncated=False)
    if a is not None and b is not None:
        def canonical(value):
            return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        values = "same" if canonical(a["value"]) == canonical(b["value"]) else "different"
        if values == "different":
            fields = _differences(a["value"], b["value"])
        def origin(row):
            return (row["scope"], row["owner"], row["path"], row["line"])
        if a["scope"] == b["scope"] == "extra vars":
            origins = "launch"
        else:
            origins = "same" if origin(a) == origin(b) else "different"
    _bound_previews(left)
    _bound_previews(right)
    return dict(name=name, at=anchor, left=left, right=right, values=values, definitions=origins, fields=fields)
