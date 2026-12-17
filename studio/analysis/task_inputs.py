"""Find variable reads in one task without evaluating a Jinja expression."""

from jinja2 import TemplateSyntaxError, nodes
from studio.analysis.jinja_references import _ENV, expressions
from studio.project.source_workspace import action_of
from studio.variables.variable_sources import _protected


def condition_inputs(conditions):
    """Include optional and magic variables from when clauses, including definedness checks."""
    result = set()
    for condition in conditions:
        if not isinstance(condition,str):
            continue
        try:
            tree = _ENV.parse(condition if "{{" in condition else "{{ " + condition + " }}")
            for node in tree.find_all(nodes.Name):
                if node.ctx == "load" and node.name not in _ENV.globals and node.name not in ("lookup","query","q") and not _protected(node.name,""):
                    result.add(node.name)
        except (TemplateSyntaxError,ValueError,RecursionError):
            continue
    return sorted(result)


def task_inputs(task):
    if not isinstance(task, dict) or task.get("no_log"):
        return []
    action = action_of(task)
    module = action.rsplit(".", 1)[-1]
    result = set()
    seen = set()

    def visit(value, bare=False, arguments=False):
        if isinstance(value, str):
            result.update(name for name, _ in expressions(value, bare)[0] if not _protected(name, ""))
        elif isinstance(value, (dict,list)) and id(value) not in seen:
            seen.add(id(value))
            if isinstance(value, list):
                for child in value:
                    visit(child, bare)
            else:
                for key, child in value.items():
                    if not _protected(str(key), ""):
                        visit(child, bare or arguments and (module,key) in (("debug","var"),("assert","that")))
            seen.remove(id(value))

    for key, child in task.items():
        if key in ("block","rescue","always","register","listen") or _protected(str(key), ""):
            continue
        visit(child, key in ("when","until","failed_when","changed_when"), key in (action,"args"))
    return sorted(result)
