from contextlib import ExitStack
import json
import os
import shutil
import time
import unittest

from studio.execution.playbook_runs import run_playbook
from studio.execution.runtime_jobs import get_job, start_job, temporary_run_directory

RUNTIME = os.environ.get("STUDIO_TEST_RUNTIME") or (
    "native" if os.name == "posix" and shutil.which("ansible-playbook") else ""
)


@unittest.skipUnless(RUNTIME, "Requires a configured Ansible runtime")
class StudioRunTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.root = resources.enter_context(temporary_run_directory("studio-test-"))

    def launch(self, tasks, mode="run", **options):
        (self.root / "site.yml").write_bytes(
            ("- hosts: localhost\n  connection: local\n  gather_facts: false\n  tasks:\n" + tasks).encode()
        )
        data = dict(runtime=RUNTIME, playbook="site.yml", inventory="localhost,", mode=mode, **options)
        identifier = start_job(self.root, data, "playbook", run_playbook)["id"]
        return get_job(self.root, identifier)

    def wait(self, job):
        deadline = time.monotonic() + 70
        while job.status == "running" and time.monotonic() < deadline:
            time.sleep(0.15)
        if job.status == "running":
            job.cancel()
            self.fail("Ansible run timed out")
        return job.snapshot()

    def test_offline_findings_match_different_callers_of_one_task(self):
        from studio.project.source_workspace import workspace_index

        shared = self.root / "shared.yml"
        shared.write_text('- debug: {msg: "{{ servcie_port }}"}\n  changed_when: true\n  notify: Restart service\n')
        caller = "- hosts: localhost\n  gather_facts: false\n  tasks:\n    - import_tasks: shared.yml\n"
        (self.root / "blue.yml").write_text(caller.replace("  tasks:", "  vars: {servcie_port: 443}\n  tasks:"))
        (self.root / "green.yml").write_text(caller)
        issues = workspace_index(self.root)["problems"]
        self.assertEqual([(i["name"], {c["path"] for c in i["callers"]}) for i in issues],
                         [("servcie_port", {"green.yml"}), ("Restart service", {"blue.yml", "green.yml"})])

        def run(book):
            data = dict(runtime=RUNTIME, playbook=book, inventory="localhost,", mode="run")
            job = start_job(self.root, data, "playbook", run_playbook)
            return self.wait(get_job(self.root, job["id"]))

        blue, green = run("blue.yml"), run("green.yml")
        self.assertEqual((blue["status"], green["status"]), ("failed", "failed"))
        self.assertTrue(any("Restart service" in e.get("message", "") and "handler" in e["message"].lower()
                            for e in blue["events"]), blue["events"])
        self.assertTrue(any(e.get("outcome") == "failed" and e.get("path") == "shared.yml"
                            for e in green["events"]), green["events"])
        with (self.root / "blue.yml").open("a") as source:
            source.write("  handlers:\n    - name: Restart service\n      debug: {msg: handled}\n")
        self.assertEqual(run("blue.yml")["status"], "successful")
        issues = workspace_index(self.root)["problems"]
        self.assertEqual({c["path"] for i in issues for c in i["callers"]}, {"green.yml"})

    def test_task_canvas_sequence_is_executed_by_both_entry_playbooks(self):
        from studio.project.documents import Documents

        folder = self.root / "tasks"
        folder.mkdir()
        name = "tasks/check.yml"
        before = "# Set a host value\n- name: Set flag\n  set_fact: {ready: true}\n# Show progress\n- name: Report\n  debug: {msg: processing}\n"
        (self.root / name).write_bytes(before.encode())
        books = ("first.yml", "second.yml")
        for book in books:
            (self.root / book).write_text("- hosts: localhost\n  gather_facts: false\n  tasks:\n    - import_tasks: tasks/check.yml\n")
        docs = Documents(self.root)
        model = docs.open(name)
        tasks = model["plays"][0]["tasks"]
        tasks.reverse()
        tasks.append(dict(name="Verify flag", module="ansible.builtin.assert", args={"that": ["ready"]}, extras={}))
        update = docs.render(before, model["plays"], name)
        docs.save(name, update["text"], before, edits=model["plays"])
        for book in books:
            inputs = dict(runtime=RUNTIME, playbook=book, inventory="localhost,", mode="run")
            job = start_job(self.root, inputs, "playbook", run_playbook)
            result = self.wait(get_job(self.root, job["id"]))
            self.assertEqual(result["status"], "successful", result)
            self.assertEqual([e["task"] for e in result["events"] if e.get("path") == name],
                             ["Report", "Set flag", "Verify flag"])

    def test_failure_diagnostics_with_real_stderr_rc_and_no_log(self):
        tasks = (
            "    - name: private-task-marker\n"
            "      ansible.builtin.command:\n"
            "        argv: [python3, -c, \"import sys; sys.stderr.write('private-task-marker'); sys.exit(7)\"]\n"
            "      no_log: true\n      ignore_errors: true\n"
            "    - name: Visible failure\n      ansible.builtin.command:\n"
            "        argv:\n          - python3\n          - -c\n          - |\n"
            "            import sys\n            print('previous line\\n' * 40, file=sys.stderr)\n"
            "            print('authorization: Bearer visible-secret-marker', file=sys.stderr)\n"
            "            print('Final error on {{ login_password }}', file=sys.stderr)\n            sys.exit(23)\n"
        )
        result = self.wait(self.launch(tasks, extra={"login_password":"unlabelled-secret-marker"}))
        self.assertEqual(result["status"], "failed", result)
        failed = next(e for e in result["events"] if e["outcome"] == "failed")
        self.assertEqual(failed["failure"]["rc"], 23)
        self.assertIn("non-zero", failed["failure"]["message"])
        self.assertIn("Final error", failed["failure"]["stderr"])
        self.assertTrue(failed["failure"]["stderrTruncated"])
        self.assertEqual(failed["path"], "site.yml")
        ignored = next(e for e in result["events"] if e["outcome"] == "ignored")
        self.assertTrue(ignored["protected"])
        self.assertNotIn("failure", ignored)
        for marker in ("private-task-marker", "visible-secret-marker", "unlabelled-secret-marker"):
            self.assertNotIn(marker, json.dumps(result))

    def test_read_source_revisions_across_dynamic_include_and_saved_rerun(self):
        from studio.server import Studio
        from studio.project.source_workspace import source_revision

        jobs = Studio(self.root)
        filename = "generated.yml"
        shared = self.root / filename
        shared.write_text("- debug: {msg: before}\n")
        job = self.launch("    - name: Create new source\n      ansible.builtin.copy:\n"
                          "        dest: '{{ playbook_dir }}/generated.yml'\n        content: |\n"
                          "          - name: Generated failure\n            fail: {msg: recorded}\n"
                          "    - include_tasks: generated.yml\n")
        outcome = self.wait(job)
        self.assertEqual(outcome["status"], "failed", outcome)
        event = next(e for e in outcome["events"] if e["outcome"] == "failed")
        self.assertEqual(event["path"], filename)
        self.assertEqual(event["sourceStatus"], "Read by Ansible")
        original = shared.read_bytes().decode()
        revision, = event["sourceRevisions"]
        self.assertEqual(revision, source_revision(original))
        self.assertEqual(job.sources.reference("site.yml")["sourceStatus"], "Read by Ansible")
        shared.write_bytes(("# changed after run\n" + original).encode())
        data = jobs.handle("job-source", dict(id=job.id, path=filename, revision=revision))
        self.assertEqual(data["text"].splitlines()[event["line"]-1], "- name: Generated failure")
        self.assertIn("+# changed after run", data["diff"])
        rerun = dict(id=job.id, host="localhost")
        plan = jobs.handle("job-rerun-preview", rerun)
        self.assertIn(filename, plan["changed"])
        shared.write_bytes(("# changed again\n" + original).encode())
        with self.assertRaisesRegex(ValueError, "changed"):
            jobs.handle("job-rerun", dict(rerun, fingerprint=plan["fingerprint"]))
        plan = jobs.handle("job-rerun-preview", rerun)
        next_job = jobs.handle("job-rerun", dict(rerun, fingerprint=plan["fingerprint"]))
        actual = self.wait(get_job(self.root, next_job["id"]))
        self.assertEqual(actual["status"], "failed", actual)
        self.assertTrue(any(e.get("task") == "Generated failure" for e in actual["events"]))

    def test_check_and_failed_source_with_no_log(self):
        check = self.launch("    - debug: {msg: '{{ greeting }}'}\n", "check", extra={"greeting": "fixture"})
        self.assertEqual(self.wait(check)["status"], "successful", check.events)
        self.assertEqual(check.events[0]["host"], "localhost")
        failure = self.launch(
            "    - name: secret-marker\n      debug: {msg: secret-marker}\n      no_log: true\n"
            "    - name: Intentional failure\n      assert: {that: ['false']}\n"
        )
        result = self.wait(failure)
        self.assertEqual(result["status"], "failed", result)
        self.assertNotIn("secret-marker", json.dumps(result))
        event = next(e for e in result["events"] if e["outcome"] == "failed")
        self.assertEqual((event["host"], event["path"], event["line"]), ("localhost", "site.yml", 8))

    def test_debug_pause_inputs_trace_and_resume(self):
        job = self.launch(
            "    - name: Produce value\n      debug: {msg: ready}\n      register: earlier\n"
            "    - name: Read value\n      debug: {msg: '{{ earlier.msg }}'}\n"
            "    - name: Stop here\n      assert: {that: ['false']}\n",
            debug=True,
        )
        deadline = time.monotonic() + 50
        while not job.pause_id and job.status == "running" and time.monotonic() < deadline:
            time.sleep(0.15)
        try:
            self.assertTrue(job.pause_id, job.events)
            reader = next(e for e in job.events if e.get("task") == "Read value")
            self.assertEqual(reader["producers"][0]["name"], "earlier")
            self.assertEqual(reader["producers"][0]["path"], "site.yml")
            self.assertIn("arguments", job.events[-1])
            job.resume(job.pause_id)
            self.assertEqual(self.wait(job)["status"], "failed")
        finally:
            job.cancel()

    def test_extracted_role_runs_from_both_entry_directories(self):
        from studio.refactor.task_refactor import extract
        from studio.project.source_workspace import save_sources

        (self.root / "plays").mkdir()
        (self.root / "plays/first.yml").write_text(
            "- hosts: localhost\n  gather_facts: false\n  tasks:\n    - name: Shared test\n      debug: {msg: ok}\n"
        )
        (self.root / "second.yml").write_text("- hosts: localhost\n  gather_facts: false\n  tasks: []\n")
        change = extract(
            self.root,
            dict(
                path="plays/first.yml",
                play=0,
                first=0,
                last=0,
                kind="role",
                destination="common",
                also="second.yml",
            ),
        )
        save_sources(self.root, change["changes"], change["before"], save=True)
        for book in ("plays/first.yml", "second.yml"):
            inputs = dict(runtime=RUNTIME, mode="run", playbook=book, inventory="localhost,")
            job = get_job(self.root, start_job(self.root, inputs, "playbook", run_playbook)["id"])
            result = self.wait(job)
            self.assertEqual(result["status"], "successful", result)
            self.assertTrue(any("Shared test" in e.get("task", "") for e in result["events"]))

    def test_effective_values_match_actual_shared_task_at_each_occurrence(self):
        from studio.variables.effective_values import effective

        (self.root / "tasks").mkdir()
        (self.root / "inventories").mkdir()
        (self.root / "inventories/lab.yml").write_text("all:\n  hosts:\n    localhost: {ansible_connection: local}\n")
        (self.root / "tasks/read.yml").write_text("- name: Show port\n  debug: {msg: 'effective={{ service_port }}'}\n")
        (self.root / "deploy.yml").write_text(
            "- hosts: localhost\n  gather_facts: false\n  vars: {service_port: 80}\n  tasks:\n"
            "    - import_tasks: tasks/read.yml\n    - block:\n        - set_fact: {service_port: 443}\n"
            "    - import_tasks: tasks/read.yml\n    - include_tasks: tasks/read.yml\n      vars: {service_port: 8443}\n"
            "    - import_tasks: tasks/read.yml\n      vars: {service_port: 7443}\n")
        (self.root / "entry.yml").write_text("- import_playbook: deploy.yml\n  vars: {service_port: 9090}\n")
        report = effective(self.root, dict(name="service_port", host="localhost", inventory="inventories/lab.yml",
                                           at={"path":"tasks/read.yml","line":2}))
        for book in ("deploy.yml", "entry.yml"):
            inputs = dict(runtime=RUNTIME, mode="run", playbook=book, inventory="inventories/lab.yml")
            job = get_job(self.root, start_job(self.root, inputs, "playbook", run_playbook)["id"])
            actual = self.wait(job)
            self.assertEqual(actual["status"], "successful", actual)
            observed = [e["message"] for e in actual["events"] if e["path"] == "tasks/read.yml"]
            callers = [c for c in report["alternatives"] if c["playbook"] == book]
            self.assertEqual(len(callers), 4)
            self.assertTrue(all(c["resolved"] for c in callers))
            self.assertEqual(observed, ["effective="+str(c["candidates"][0]["value"]) for c in callers])

    def test_regression_case_failure_points_to_saved_ci_assertion(self):
        from studio.execution.regression_cases import case_paths, propose

        (self.root / "site.yml").write_text(
            "- hosts: all\n  gather_facts: false\n  tasks:\n    - set_fact: {actual: 8080}\n"
        )
        case = dict(
            name="port",
            entry="site.yml",
            inventoryText="all:\n  hosts:\n    localhost: {ansible_connection: local}\n",
            extra={"expected": 443},
            assertion="actual == expected",
        )
        preview = propose(self.root, case)
        propose(self.root, dict(case, revision=preview["revision"]), save=True)
        inputs = dict(runtime=RUNTIME, mode="run", **case_paths("port"))
        job = get_job(self.root, start_job(self.root, inputs, "playbook", run_playbook)["id"])
        result = self.wait(job)
        self.assertEqual(result["status"], "failed", result)
        failure = next(e for e in result["events"] if e["outcome"] == "failed")
        self.assertEqual(failure["path"], inputs["playbook"])
        self.assertIn(
            "name: Studio assertion",
            (self.root / failure["path"]).read_text().splitlines()[failure["line"] - 1],
        )

    def test_empty_targets_skips_and_preview(self):
        def run(mode, book, **options):
            (self.root / "site.yml").write_text(book, encoding="utf-8")
            data = dict(runtime=RUNTIME, playbook="site.yml", inventory="localhost,", mode=mode, **options)
            return self.wait(get_job(self.root, start_job(self.root, data, "playbook", run_playbook)["id"]))

        no_hosts = "- name: Workers\n  hosts: workers\n  gather_facts: false\n  tasks:\n    - debug: {msg: ok}\n"
        for mode in ("run", "targets"):
            outcome = run(mode, no_hosts)
            self.assertEqual(outcome["status"], "no targets", outcome)
            self.assertEqual(outcome["coverage"]["plays"][0]["hostCount"], 0)
        conditional = no_hosts.replace("workers", "localhost") + "      when: false\n"
        skipped = run("run", conditional)
        self.assertEqual(skipped["status"], "skipped", skipped)
        play = skipped["coverage"]["plays"][0]
        self.assertEqual((play["hosts"], play["executed"], play["skipped"]), (["localhost"], 0, 1))
        preview = run("targets", conditional)
        self.assertEqual(preview["coverage"]["plays"][0]["hosts"], ["localhost"])
        self.assertFalse(preview["events"])
        for mode in ("run", "targets"):
            limited = run(mode, conditional, limit="absent")
            self.assertEqual(limited["status"], "no targets", limited)
        facts_only = run("run", "- hosts: localhost\n  connection: local\n  gather_facts: true\n  tasks: []\n")
        self.assertEqual(facts_only["status"], "no tasks", facts_only)

    def test_host_rerun_rechecks_the_original_ini_inventory(self):
        from studio.server import Studio
        studio = Studio(self.root)
        (self.root/"site.yml").write_text("- hosts: workers\n  gather_facts: false\n  tasks:\n    - debug: {msg: '{{ stage }}'}\n")
        inventory = self.root/"lab.ini"
        contents = "[workers]\nlab01 ansible_connection=local\nlab02 ansible_connection=local\n[workers:vars]\nstage=old\n"
        inventory.write_text(contents)
        job_id = studio.handle("job-launch", dict(playbook="site.yml", runtime=RUNTIME, mode="check", inventory="lab.ini"))["id"]
        self.assertEqual(self.wait(get_job(self.root, job_id))["status"], "successful")
        request = dict(id=job_id, host="lab01")
        plan = studio.handle("job-rerun-preview", request)
        original_revision = plan["inventoryRevision"]
        inventory.write_text(contents.replace("stage=old", "stage=new"))
        self.assertEqual(studio.handle("job-status", dict(id=job_id))["inventory"]["revision"], original_revision)
        with self.assertRaisesRegex(ValueError, "changed"):
            studio.handle("job-rerun", dict(request, fingerprint=plan["fingerprint"]))
        plan = studio.handle("job-rerun-preview", request)
        self.assertEqual(plan["changed"], ["lab.ini"])
        rerun_id = studio.handle("job-rerun", dict(request, fingerprint=plan["fingerprint"]))["id"]
        result = self.wait(get_job(self.root, rerun_id))
        self.assertEqual(result["status"], "successful", result)
        self.assertEqual(result["inventory"]["path"], "lab.ini")
        self.assertNotEqual(result["inventory"]["revision"], original_revision)
        self.assertEqual(result["coverage"]["plays"][0]["hosts"], ["lab01"])
        self.assertEqual(result["events"][0]["message"], "new")

    def test_comma_inventory_paths_keep_the_original_group_vars_and_only_the_selected_hosts(self):
        from studio.execution.run_inventories import inventory_environment, inventory_input, lint_inventory
        from studio.execution.runtime_jobs import Job, runtime_path

        folder = self.root / "env, active"
        vars_folder = folder / "group_vars"
        vars_folder.mkdir(parents=True)
        (vars_folder / "workers.yml").write_text("stage: loaded-from-sibling-vars\n")
        name = "env, active/lab, east.ini"
        (self.root / name).write_text("[workers]\nlab01 ansible_connection=local\n")
        (folder / "prod.ini").write_text("[workers]\nprod01 ansible_connection=local\n")
        (self.root / "site.yml").write_text("- hosts: workers\n  gather_facts: false\n  tasks:\n    - debug: {msg: '{{ stage }}'}\n")
        data = dict(runtime=RUNTIME, playbook="site.yml", inventory=name, mode="check")
        job = get_job(self.root, start_job(self.root, data, "playbook", run_playbook)["id"])
        result = self.wait(job)
        self.assertEqual(result["status"], "successful", result)
        self.assertEqual(result["coverage"]["plays"][0]["hosts"], ["lab01"])
        self.assertTrue(any(e.get("message") == "loaded-from-sibling-vars" for e in result["events"]))
        # Test the environment inherited by child processes under ansible-lint.
        checker = Job(self.root, RUNTIME, "validation")
        selection = inventory_input(self.root, name)
        env = {**inventory_environment(selection, self.root), **lint_inventory(selection, runtime_path(self.root, RUNTIME))}
        with temporary_run_directory("studio-inventory-check-") as checker.directory:
            code, output = checker.command("ansible-inventory", ["--list"], environment=env)
        self.assertEqual(code, 0, output)
        self.assertIn("lab01", output)
        self.assertIn("loaded-from-sibling-vars", output)
        self.assertNotIn("prod01", output)

    def test_invalid_empty_and_credential_bearing_ini(self):
        (self.root / "site.yml").write_text("- hosts: workers\n  gather_facts: false\n  tasks:\n    - fail: {msg: '{{ ansible_password }}'}\n")
        inventory = self.root / "lab.ini"
        def run(mode):
            data = dict(runtime=RUNTIME, playbook="site.yml", inventory=inventory.name, mode=mode)
            return self.wait(get_job(self.root, start_job(self.root, data, mode, run_playbook)["id"]))
        inventory.write_text("[workers:bad]\nworker01\n")
        for mode in ("targets", "run"):
            result = run(mode)
            self.assertEqual(result["status"], "failed", result)
            self.assertEqual(result["events"][0]["category"], "inventory", result)
        inventory.write_text("# Empty inventory\n")
        self.assertEqual(run("targets")["status"], "no targets")
        inventory.write_text("[workers]\nworker01 ansible_connection=local ansible_password='private fixture'\n")
        result = run("run")
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result["events"][0]["failure"]["message"], "[protected]", result)
        self.assertNotIn("private fixture", json.dumps(result))

    def test_ini_inventory_choice_for_validation_targets_check_and_run(self):
        from studio.execution.runtime_jobs import validate_project
        from studio.server import Studio

        site = "- name: Selected inventory\n  hosts: workers\n  gather_facts: false\n  tasks:\n    - name: Report inventory\n      ansible.builtin.debug:\n        msg: '{{ inventory_hostname }} in {{ stage }}'\n"
        (self.root / "site.yml").write_text(site)
        (self.root / "ansible.cfg").write_text("[defaults]\ninventory = default.ini\n")
        (self.root / "default.ini").write_text("[workers]\nother ansible_connection=local\n")
        for stage in ("lab", "prod"):
            (self.root / (stage+".ini")).write_text("[workers]\n"+stage+"01 ansible_connection=local\n[workers:vars]\nstage="+stage+"\n")
        self.assertTrue({"lab.ini", "prod.ini"}.issubset(Studio(self.root).handle("job-options", {})["inventories"]))
        for stage in ("lab","prod"):
            for mode in ("targets","check","run","validation"):
                data = dict(runtime=RUNTIME, playbook="site.yml", inventory=stage+".ini", mode=mode)
                worker = validate_project if mode == "validation" else run_playbook
                job = get_job(self.root, start_job(self.root, data, mode, worker)["id"])
                result = self.wait(job)
                self.assertEqual(result["inventory"]["path"], stage+".ini")
                self.assertEqual(result["coverage"]["plays"][0]["hosts"], [stage+"01"], result)
                if mode == "validation":
                    self.assertTrue(any(e.get("message") == "Syntax check passed." for e in result["events"]), result)
                elif mode in ("check","run"):
                    self.assertEqual(result["status"], "successful", result)
                    self.assertTrue(any(e.get("message") == stage+"01 in "+stage for e in result["events"]), result)
                else:
                    self.assertEqual(result["status"], "successful", result)

    def test_serial_batches_and_templated_targets(self):
        (self.root / "inventory.yml").write_text(
            "workers:\n  hosts:\n    first: {ansible_connection: local}\n    second: {ansible_connection: local}\n"
        )
        (self.root / "site.yml").write_text(
            "- name: Workers by batch\n  hosts: '{{ targets }}'\n  serial: 1\n  gather_facts: false\n"
            "  tasks:\n    - debug: {msg: ok}\n      when: inventory_hostname == 'second'\n"
        )
        data = dict(runtime=RUNTIME, playbook="site.yml", inventory="inventory.yml", extra={"targets": "workers"})
        result = self.wait(get_job(self.root, start_job(self.root, data, "playbook", run_playbook)["id"]))
        self.assertEqual(result["status"], "successful", result)
        self.assertEqual(len(result["coverage"]["plays"]), 1, result)
        play = result["coverage"]["plays"][0]
        self.assertEqual((play["hosts"], play["executed"], play["skipped"]), (["first", "second"], 1, 1))

    def test_entry_coverage_in_studio_and_portable_ci(self):
        from studio.execution.regression_cases import case_paths, propose, runner_name
        from studio.execution.runtime_jobs import Job, runtime_path

        (self.root / "site.yml").write_text(
            "- hosts: workers\n  gather_facts: false\n  tasks:\n    - debug: {msg: exercised}\n"
        )
        case = dict(name="coverage", entry="site.yml", extra={"port": 443}, assertion="port == 443",
                    inventoryText="all:\n  hosts:\n    localhost: {ansible_connection: local}\n")
        proposal = propose(self.root, case)
        propose(self.root, dict(case, revision=proposal["revision"]), save=True)
        paths = case_paths("coverage")
        inputs = dict(runtime=RUNTIME, mode="run", **paths)
        for expected in ("failed", "successful"):
            if expected == "successful":
                (self.root / paths["inventory"]).write_text(
                    "all:\n  children:\n    workers:\n      hosts:\n        localhost: {ansible_connection: local}\n"
                )
            result = self.wait(get_job(self.root, start_job(self.root, inputs, "playbook", run_playbook)["id"]))
            self.assertEqual(result["status"], expected, result)
            entry, verification = result["coverage"]["plays"]
            self.assertEqual(entry["path"], "site.yml")
            self.assertEqual(entry["hostCount"], int(expected == "successful"))
            self.assertTrue(verification["verification"])
            self.assertEqual(verification["executed"], 1)
            self.assertEqual(result["coverage"]["coveredHosts"], ["localhost"] if expected == "successful" else [])
            runner = Job(self.root, RUNTIME, "case")
            with temporary_run_directory("studio-portable-") as runner.directory:
                code, output = runner.command("python3", [runtime_path(self.root / runner_name(paths), RUNTIME)])
            self.assertEqual(code == 0, expected == "successful", output)
            self.assertIn("entry coverage" if code else "same host", output)

    def test_ignored_unreachable_is_not_case_coverage(self):
        from studio.execution.regression_cases import case_paths, propose

        # The local action plugin supplies a genuine unreachable result without contacting a remote host.
        plugins = self.root / "action_plugins"
        plugins.mkdir()
        (plugins / "fixture_unreachable.py").write_text(
            "from ansible.plugins.action import ActionBase\n"
            "class ActionModule(ActionBase):\n"
            "    def run(self, tmp=None, task_vars=None):\n"
            "        return {'unreachable': True, 'msg': 'Fixture host unavailable'}\n"
        )
        (self.root / "site.yml").write_text(
            "- hosts: all\n  gather_facts: false\n  ignore_unreachable: true\n"
            "  tasks:\n    - fixture_unreachable: {}\n"
        )
        data = dict(name="unreachable", entry="site.yml",
                    inventoryText="all:\n  hosts:\n    localhost: {ansible_connection: local}\n",
                    assertion="true")
        review = propose(self.root, data)
        propose(self.root, dict(data, revision=review["revision"]), save=True)
        inputs = dict(runtime=RUNTIME, mode="run", **case_paths("unreachable"))
        result = self.wait(get_job(self.root, start_job(self.root, inputs, "playbook", run_playbook)["id"]))
        self.assertEqual(result["status"], "failed", result)
        entry = result["coverage"]["plays"][0]
        self.assertEqual((entry["executed"], entry["unreachable"]), (0, 1))
        self.assertEqual(result["coverage"]["coveredHosts"], [])

    def test_cancellation(self):
        job = self.launch(
            "    - debug: {msg: started}\n    - pause: {seconds: 40}\n    - debug: {msg: finished}\n"
        )
        deadline = time.monotonic() + 40
        while not job.events and job.status == "running" and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(job.events)
        job.cancel()
        self.assertEqual(self.wait(job)["status"], "cancelled")
        self.assertFalse(any(e.get("message") == "finished" for e in job.events))
