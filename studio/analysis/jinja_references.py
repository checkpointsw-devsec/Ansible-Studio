"""Extract free Ansible variable reads from Jinja syntax without compiling templates."""
from functools import lru_cache
import re

from jinja2 import Environment, TemplateSyntaxError, nodes


_ENV = Environment(extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"])
_GLOBALS = set(_ENV.globals) | set("""
    lookup query q now undef omit inventory_hostname inventory_hostname_short inventory_dir
    inventory_file groups group_names hostvars vars play_hosts playbook_dir role_path
    role_name role_names environment template_host template_path template_fullpath
    template_mtime template_destpath template_run_date self super
""".split())
VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def binding_names(target):
    if isinstance(target, nodes.Name):
        return {target.name}
    return {name.name for name in target.find_all(nodes.Name) if name.ctx != "load"}


def variable_key(node):
    if isinstance(node, (nodes.Getattr, nodes.Getitem)) and isinstance(node.node, nodes.Name) and node.node.name == "vars":
        if isinstance(node, nodes.Getattr):
            return node.attr if not hasattr(dict, node.attr) else None
        if isinstance(node.arg, nodes.Const) and isinstance(node.arg.value, str) and VARIABLE_NAME.fullmatch(node.arg.value):
            return node.arg.value
    return None


def root_name(node):
    while isinstance(node, (nodes.Getattr, nodes.Getitem)):
        key = variable_key(node)
        if key:
            return key
        node = node.node
    return node.name if isinstance(node, nodes.Name) else ""


def guards(node, truth=True):
    if isinstance(node, nodes.Not):
        return guards(node.node, not truth)
    if isinstance(node, nodes.Test) and node.name == ("defined" if truth else "undefined"):
        return {root_name(node.node)}
    if isinstance(node, nodes.And if truth else nodes.Or):
        return guards(node.left, truth) | guards(node.right, truth)
    return set()


def parse_expressions(text, bare=False):
    if not bare and "{{" not in text and "{%" not in text:
        return (), frozenset()
    try:
        tree = _ENV.parse("{{ " + text + " }}" if bare and "{{" not in text else text)
    except (TemplateSyntaxError, RecursionError, ValueError, OverflowError):
        return (), frozenset()
    found = []

    def statements(items, locals_):
        for item in items:
            visit(item, locals_)

    def visit(node, locals_):
        key = variable_key(node)
        if key:
            if key not in locals_ and not key.startswith("ansible_"):
                found.append((key, node.lineno))
        elif isinstance(node, nodes.Call) and isinstance(node.node, nodes.Name) and node.node.name in ("lookup", "query", "q"):
            if (node.args and isinstance(node.args[0], nodes.Const) and node.args[0].value in ("vars", "ansible.builtin.vars")
                    and not any(option.key == "default" for option in node.kwargs)):
                for arg in node.args[1:]:
                    if isinstance(arg, nodes.Const) and isinstance(arg.value, str) and VARIABLE_NAME.fullmatch(arg.value):
                        if arg.value not in locals_ and not arg.value.startswith("ansible_"):
                            found.append((arg.value, arg.lineno))
            statements(node.iter_child_nodes(), locals_)
        elif isinstance(node, nodes.Name):
            if node.ctx == "load" and node.name not in locals_ and not node.name.startswith("ansible_"):
                found.append((node.name, node.lineno))
        elif isinstance(node, (nodes.Filter, nodes.Test)) and node.name in (
            ("default", "d", "ansible.builtin.default") if isinstance(node, nodes.Filter) else ("defined", "undefined")
        ):
            visit(node.node, locals_ | {root_name(node.node)})
            for child in list(node.iter_child_nodes())[1:]:
                visit(child, locals_)
        elif isinstance(node, (nodes.And, nodes.Or)):
            visit(node.left, locals_)
            visit(node.right, locals_ | guards(node.left, isinstance(node, nodes.And)))
        elif isinstance(node, nodes.CondExpr):
            visit(node.test, locals_)
            visit(node.expr1, locals_ | guards(node.test))
            if node.expr2:
                visit(node.expr2, locals_ | guards(node.test, False))
        elif isinstance(node, nodes.If):
            defined = set()
            for branch in [node, *node.elif_]:
                visit(branch.test, locals_)
                entering = locals_ | guards(branch.test)
                scoped = set(entering)
                statements(branch.body, scoped)
                defined.update(scoped - entering)
            entering = locals_ | guards(node.test, False)
            scoped = set(entering)
            statements(node.else_, scoped)
            locals_.update(defined | (scoped - entering))
        elif isinstance(node, nodes.For):
            visit(node.iter, locals_)
            scoped = locals_ | binding_names(node.target) | {"loop"}
            if node.test:
                visit(node.test, scoped)
            statements(node.body, scoped)
            statements(node.else_, set(locals_))
        elif isinstance(node, nodes.Macro):
            statements(node.defaults, locals_)
            locals_.add(node.name)
            statements(node.body, locals_ | {n.name for n in node.args} | {"caller", "kwargs", "varargs"})
        elif isinstance(node, nodes.With):
            statements(node.values, locals_)
            statements(node.body, locals_.union(*(binding_names(t) for t in node.targets)))
        elif isinstance(node, (nodes.Assign, nodes.AssignBlock)):
            if isinstance(node, nodes.Assign):
                visit(node.node, locals_)
            else:
                statements(node.body, set(locals_))
            locals_.update(binding_names(node.target))
        elif isinstance(node, (nodes.Import, nodes.FromImport)):
            visit(node.template, locals_)
            locals_.update([node.target] if isinstance(node, nodes.Import) else
                           [n if isinstance(n, str) else n[1] for n in node.names])
        elif isinstance(node, nodes.CallBlock):
            visit(node.call, locals_)
            statements(node.defaults, locals_)
            statements(node.body, locals_ | {n.name for n in node.args})
        else:
            statements(node.iter_child_nodes(), set(locals_) if isinstance(node, (nodes.Block, nodes.Scope)) else locals_)

    try:
        visit(tree, set(_GLOBALS))
        top = tree.body[0] if len(tree.body) == 1 else None
        guard = guards(top.nodes[0]) if isinstance(top, nodes.Output) and len(top.nodes) == 1 else set()
    except RecursionError:
        return (), frozenset()
    return tuple(dict.fromkeys(found)), frozenset(guard)


_cached_expressions = lru_cache(maxsize=1024)(parse_expressions)


def expressions(text, bare=False):
    parser = _cached_expressions if len(text) <= 2048 else parse_expressions
    return parser(text, bare)
