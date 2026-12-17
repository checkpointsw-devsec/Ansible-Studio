from unittest import TestCase
from unittest.mock import Mock, patch

from studio.project.source_workspace import index_sources


SHARED = """- name: Print port
  ansible.builtin.debug:
    msg: |-
      Select a port
      {{ servcie_port }}
  notify:
    - Restart web
    - Reload cache
"""
PLAY = """- hosts: all
  vars: {service_port: 443}
  tasks:
    - import_tasks: tasks/shared.yml
  handlers:
    - name: Reload
      listen: Reload cache
      debug: {msg: ok}
"""


class OfflineProblemsTests(TestCase):
    def index(self, sources=None, launch=()):
        files = {"blue.yml": PLAY, "green.yml": PLAY, "tasks/shared.yml": SHARED}
        files.update(sources or {})
        return index_sources(files, [], launch)

    def test_edit_one_caller_and_mark_launch_without_project_writes(self):
        rows = self.index()["problems"]
        self.assertEqual([(r["name"], r["line"]) for r in rows], [("servcie_port", 5), ("Restart web", 7)])
        for row in rows:
            self.assertEqual({(c["path"], c["via"][0]["line"]) for c in row["callers"]},
                             {("blue.yml", 4), ("green.yml", 4)})
        self.assertIn("service_port", rows[0]["message"])
        edited = PLAY.replace("service_port: 443", "servcie_port: 443").replace("name: Reload", "name: Restart web")
        index = self.index({"blue.yml": edited})
        self.assertEqual([[c["path"] for c in row["callers"]] for row in index["problems"]], [["green.yml"], ["green.yml"]])
        link = next(e for e in index["links"] if e["label"] == "Restart web")
        self.assertEqual((link["target"], link["status"]), ("blue.yml", "depends on caller"))
        supplied = self.index({"blue.yml": edited}, ["servcie_port"])
        self.assertEqual([r["name"] for r in supplied["problems"]], ["Restart web"])
        self.assertEqual(supplied["runtimeInputs"][0]["callers"][0]["path"], "green.yml")

    def test_locals_guards_producers_and_unselected_handler(self):
        code = """- set_fact: {port: 80}
- debug: {msg: ok}
  register: outcome
- debug:
    msg: "{{ port }} {{ outcome.msg }} {{ opt | default(fallback) }} {{ ansible_os_family }} {{ item }}"
  loop: [a, b]
- debug: {var: optional.name}
  when: optional is defined and optional.enabled
- assert:
    that: [missing_flag, "outcome is defined"]
  notify: Restart web
"""
        unrelated = "- hosts: all\n  handlers:\n    - name: Restart web\n      debug: {msg: ok}\n"
        rows = self.index({"tasks/shared.yml": code, "other.yml": unrelated})["problems"]
        self.assertEqual([(r["name"], r["line"]) for r in rows], [("fallback", 5), ("missing_flag", 10), ("Restart web", 11)])

    def test_template_lines_lexical_scopes_and_secret_omission(self):
        code = """{% set label = 'Port' %}
{% for thing in things | default([]) %}
{{ loop.index }} {{ thing.name }} {{ label }} {{ needed }}
{% endfor %}
{% macro f(arg) %}{{ arg }}{% endmacro %}
{{ f(1) }} {# {{ ignored }} #}
{% if optional is defined %}{{ optional.name }}{% endif %}
{% raw %}{{ literal }}{% endraw %}
"""
        index = self.index({"tasks/shared.yml":"- template: {src: report.j2, dest: report}\n",
                            "templates/report.j2":code})
        self.assertEqual([(r["path"], r["name"], r["line"]) for r in index["problems"]],
                         [("templates/report.j2", "needed", 3)])
        hidden = self.index({"tasks/shared.yml":"- block:\n    - debug: {msg: '{{ hidden }}'}\n      notify: hidden\n  no_log: true\n"})
        self.assertFalse(hidden["problems"] or hidden["runtimeInputs"])

    def test_role_handler_selection_imported_handlers_and_external_roles(self):
        roles = PLAY.replace("  tasks:", "  roles: [web]\n  tasks:")
        rows = self.index({"blue.yml":roles, "roles/web/tasks/main.yml":"[]\n",
                           "roles/web/handlers/main.yml":"- import_tasks: ../../shared/handlers.yml\n",
                           "roles/shared/handlers.yml":"- name: Restart web\n  debug: {msg: ok}\n"})["problems"]
        missing = next(r for r in rows if r["kind"] == "handler")
        self.assertEqual([c["path"] for c in missing["callers"]], ["green.yml"])
        external = self.index({"blue.yml":PLAY.replace("  tasks:", "  roles: [vendor.external]\n  tasks:")})
        self.assertEqual({c["path"] for r in external["problems"] for c in r["callers"]}, {"green.yml"})

    def test_task_result_in_result_conditions_and_incomplete_prompt(self):
        play = "- hosts: all\n  vars_prompt: 1\n  tasks:\n    - command: echo ok\n      register: check\n      failed_when: check.rc or missing_flag\n      until: check.stdout\n"
        index = index_sources({"check.yml": play}, [])
        self.assertEqual([(r["name"], r["line"]) for r in index["problems"]], [("missing_flag", 6)])

    def test_prior_play_assignment_and_role_parameters(self):
        files = {
            "site.yml": "- import_playbook: init.yml\n- import_playbook: deploy.yml\n",
            "init.yml": "- hosts: all\n  tasks:\n    - set_fact: {port: 443}\n",
            "deploy.yml": "- hosts: all\n  roles:\n    - role: web\n      instance: blue\n",
            "roles/web/tasks/main.yml": '- debug: {msg: "{{ port }} {{ instance }}"}\n',
        }
        index = index_sources(files, [])
        self.assertEqual([(r["name"], [c["path"] for c in r["callers"]]) for r in index["problems"]],
                         [("port", ["deploy.yml"])])
        self.assertEqual([(r["name"], [c["path"] for c in r["callers"]]) for r in index["runtimeInputs"]],
                         [("port", ["site.yml"])])

    def test_role_qualified_handler_import_and_literal_data(self):
        files = {
            "site.yml": "- hosts: all\n  roles: [web]\n  tasks:\n    - debug: {msg: ok}\n      notify: 'web : Restart'\n",
            "roles/web/tasks/main.yml": "[]\n",
            "roles/web/handlers/main.yml": "- import_tasks: ../../../tasks/common.yml\n",
            "tasks/common.yml": "- name: Restart\n  debug: {msg: ok}\n",
            "vars/data.yml": "when: literal\nsettings:\n  debug: {var: literal}\nlabel: '{{ maybe | default(1) }}'\n",
        }
        index = index_sources(files, [])
        self.assertFalse(index["problems"] or index["runtimeInputs"])
        link = next(e for e in index["links"] if e["kind"] == "handler")
        self.assertEqual((link["target"], link["targetLine"]), ("tasks/common.yml", 1))

    def test_explicit_variable_lookups_and_defaults(self):
        code = """- debug:
    msg: |-
      {{ vars.servcie_port }} {{ vars['servcie_port'] }}
      {{ vars['optional'] | default(1) }} {{ vars.get('optional') }}
      {{ lookup('vars', 'deploy_target') }}
      {{ query('ansible.builtin.vars', 'opt', default='') }}
      {{ lookup('env', 'NAME') }} {{ vars[dynamic_key] }}
"""
        rows = self.index({"tasks/shared.yml": code})["problems"]
        self.assertEqual([(r["name"], r["line"]) for r in rows],
                         [("servcie_port", 3), ("deploy_target", 5), ("dynamic_key", 7)])

    def test_role_handler_and_default_values_keep_reachable_callers(self):
        blue = "- hosts: all\n  vars: {base_port: 80}\n  roles: [web]\n"
        files = {
            "blue.yml": blue,
            "green.yml": blue.replace("  vars: {base_port: 80}\n", ""),
            "roles/web/tasks/main.yml": "- debug: {msg: ok}\n  notify: Restart\n",
            "roles/web/defaults/main.yml": "port: '{{ base_port }}'\n",
            "roles/web/handlers/main.yml": "- name: Restart\n  debug: {msg: '{{ base_port }}'}\n",
        }
        rows = index_sources(files, [])["problems"]
        self.assertEqual([(r["path"], [c["path"] for c in r["callers"]]) for r in rows],
                         [("roles/web/defaults/main.yml", ["green.yml"]), ("roles/web/handlers/main.yml", ["green.yml"])])

    def test_unsafe_scalars_and_macro_language_extensions(self):
        files = {"site.yml": "- hosts: all\n  tasks:\n    - debug: {msg: !unsafe '{{ literal }}'}\n    - template: {src: main.j2, dest: report}\n",
                 "templates/main.j2": "{% set a = [] %}{% do a.append(required_item) %}\n{% for x in a %}{% break %}{% endfor %}"}
        rows = index_sources(files, [])["problems"]
        self.assertEqual([(r["name"], r["path"], r["line"]) for r in rows],
                         [("required_item", "templates/main.j2", 1)])

    def test_standalone_role_follows_its_handler_and_defaults(self):
        files = {
            "roles/web/tasks/main.yml": "- debug: {var: port}\n  notify: Restart\n",
            "roles/web/defaults/main.yml": "port: 443\n",
            "roles/web/handlers/main.yml": "- name: Restart\n  debug: {msg: ok}\n",
        }
        index = index_sources(files, [])
        self.assertFalse(index["problems"] or index["runtimeInputs"])
        self.assertEqual(index["links"][0]["target"], "roles/web/handlers/main.yml")

    def test_suggested_definition_belongs_to_the_affected_caller(self):
        rows = self.index({"green.yml": PLAY.replace("service_port", "unrelated")})["problems"]
        variable = next(r for r in rows if r["kind"] == "variable")
        self.assertNotIn("Did you mean", variable["message"])
        blue, green = variable["callers"]
        self.assertEqual((blue["suggestion"], blue["definitions"][0]["path"], blue["definitions"][0]["line"]),
                         ("service_port", "blue.yml", 2))
        self.assertNotIn("suggestion", green)

    def test_protected_caller_and_offline_filter(self):
        from studio.analysis.jinja_references import _ENV

        check = Mock(side_effect=AssertionError("A static scan invoked a template filter"))
        files = {
            "blue.yml": "- hosts: all\n  tasks:\n    - import_tasks: tasks/shared.yml\n      no_log: true\n",
            "green.yml": "- hosts: all\n  tasks:\n    - import_tasks: tasks/shared.yml\n",
            "tasks/shared.yml": "- template: {src: report.j2, dest: report}\n  notify: Restart\n",
            "templates/report.j2": "{{ 1 | fixture_filter }}\r\n{{ missing_port }}\r\n",
        }
        with patch.dict(_ENV.filters, {"fixture_filter": check}):
            index = index_sources(files, [])
        check.assert_not_called()
        self.assertEqual([(r["name"], r["line"], [c["path"] for c in r["callers"]]) for r in index["problems"]],
                         [("Restart", 2, ["green.yml"]), ("missing_port", 2, ["green.yml"])])

    def test_sequential_guards_and_jinja_if_bindings(self):
        files = {
            "site.yml": "- hosts: all\n  tasks:\n    - template: {src: main.j2, dest: report}\n      when: [optional is defined, optional.enabled]\n",
            "templates/main.j2": "{% if choice | default(false) %}{% set port = 80 %}{% else %}{% set port = 443 %}{% endif %}\n{{ port }} {{ needed }}",
        }
        index = index_sources(files, [])
        self.assertEqual([(r["name"], r["path"], r["line"]) for r in index["problems"]], [("needed", "templates/main.j2", 2)])

    def test_notification_alias_opens_the_task_that_uses_it(self):
        play = "- hosts: all\n  vars: {topics: &topics [Restart]}\n  tasks:\n    - debug: {msg: ok}\n      notify: *topics\n"
        issue, = index_sources({"site.yml": play}, [])["problems"]
        self.assertEqual((issue["kind"], issue["line"]), ("handler", 5))

    def test_launch_input_validation(self):
        for invalid in ("name", ["name: value"], [1], ["a"] * 257):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.index(launch=invalid)
