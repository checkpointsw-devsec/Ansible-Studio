from pathlib import Path
import json
import os
import shutil
import time
from tempfile import TemporaryDirectory
import unittest

from studio.execution.breakpoints import breakpoint_tasks, stored_watches, validate_breakpoints
from studio.execution.failure_details import Redactor
from studio.execution.playbook_runs import run_playbook
from studio.execution.runtime_jobs import start_job, get_job, temporary_run_directory


RUNTIME = os.environ.get("STUDIO_TEST_RUNTIME") or ("native" if os.name=="posix" and shutil.which("ansible-playbook") else "")


class BreakpointOptionsTests(unittest.TestCase):
    def test_selects_saved_dispatchable_tasks_and_protects_private_blocks(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"tasks.yml").write_text("- name: Show state\n  debug: {var: region}\n  when: ready\n")
            (root/"site.yml").write_text("- hosts: all\n  tasks:\n    - import_tasks: tasks.yml\n    - block:\n"
                                         "        - name: private-label\n          debug: {var: internal_marker}\n      no_log: true\n")
            rows=breakpoint_tasks(root)
            self.assertEqual(len(rows),2)
            self.assertNotIn("private-label",json.dumps(rows))
            self.assertNotIn("internal_marker",json.dumps(rows))
            public=next(r for r in rows if r["path"]=="tasks.yml")
            self.assertEqual(public["variables"],["ready","region"])
            self.assertEqual(validate_breakpoints(root,[dict(public,host="web",watch=["ready","ready"])])[0]["watch"],["ready"])
            with self.assertRaisesRegex(ValueError,"simple variable"):
                validate_breakpoints(root,[dict(public,watch=["x + y"])])
            (root/"tasks.yml").write_text("# shifted\n- name: Show state\n  debug: {var: region}\n")
            with self.assertRaisesRegex(ValueError,"source changed"):
                validate_breakpoints(root,[public])


    def test_watch_storage_masks_credentials_and_limits_unselected_names(self):
        names=["safe","ansible_become_pass","auth","hostvars","flag"]
        raw=[dict(name=k,state="available",value="inside") for k in names+["unasked"]]
        raw[0]["value"]={"headers":{"X-Key":"private"},"word":"harmless","inner":["inside"]}
        rows=stored_watches(raw,[{"watch":names,"conditions":["flag"]}],Redactor({"password":"inside"}))
        parsed={row["name"]:row for row in rows}
        self.assertEqual(set(parsed),set(names))
        self.assertTrue(parsed["flag"]["condition"])
        self.assertEqual(parsed["ansible_become_pass"]["state"],"protected")
        self.assertNotIn("inside",json.dumps(rows))
        self.assertNotIn("private",json.dumps(rows))

    def test_when_suggestions_include_optional_and_magic_values_in_inherited_conditions(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"site.yml").write_text("- hosts: all\n  tasks:\n    - block:\n        - name: Conditional\n"
                 "          debug: {var: region}\n          when: inventory_hostname == 'west'\n      when: flag is defined\n")
            row=breakpoint_tasks(root)[0]
            self.assertEqual(row["conditions"],["flag","inventory_hostname"])
            self.assertEqual(row["variables"],["flag","inventory_hostname","region"])


@unittest.skipUnless(RUNTIME,"Needs a configured Ansible control node")
class TaskBreakpointRuns(unittest.TestCase):
    def setUp(self):
        folder=temporary_run_directory("studio-breakpoint-test-")
        self.root=folder.__enter__()
        self.addCleanup(folder.__exit__,None,None,None)
        self.root.joinpath("hosts.yml").write_text("web:\n  hosts:\n    east: {ansible_connection: local}\n"
                                                 "    west: {ansible_connection: local}\n")
        self.sources("- name: Write marker\n  ansible.builtin.copy:\n    content: '{{ region }}'\n"
                     "    dest: '{{ playbook_dir }}/{{ inventory_hostname }}.txt'\n  when: enabled\n")

    def sources(self, task, strategy="linear", before=""):
        self.root.joinpath("site.yml").write_text("- hosts: web\n  gather_facts: false\n  strategy: "+strategy+
            "\n  vars: {enabled: true, region: west, api_token: '{{ external_token }}'}\n  tasks:\n"+before+
            "    - import_tasks: tasks.yml\n")
        self.root.joinpath("tasks.yml").write_text(task)

    def launch(self, host="west", **kwargs):
        row=next(r for r in breakpoint_tasks(self.root) if r["path"]=="tasks.yml")
        opts=dict(runtime=RUNTIME,mode="run",playbook="site.yml",inventory="hosts.yml",
                  breakpoints=[dict(row,host=host,watch=["enabled","region","unbound_test","api_token","private_result"])],
                  extra={"external_token":"test-private-literal"},**kwargs)
        job=get_job(self.root,start_job(self.root,opts,"playbook",run_playbook)["id"])
        def cleanup():
            if job.snapshot()["status"]=="running":
                job.cancel();self.wait(job,False)
        self.addCleanup(cleanup)
        return job

    def wait(self, job, pause=True):
        end=time.monotonic()+70
        while time.monotonic()<end:
            value=job.snapshot()
            if value["status"]!="running" or pause and value["pauseId"] and any(e["outcome"]=="breakpoint" for e in value["events"]):
                return value
            time.sleep(.08)
        self.fail("Timed out waiting for breakpoint job: "+str(job.snapshot()))

    def test_host_pauses_before_writing_then_continues(self):
        job=self.launch()
        snapshot=self.wait(job)
        self.assertEqual(snapshot["pauseKind"],"breakpoint",snapshot)
        self.assertFalse((self.root/"west.txt").exists())
        event=next(e for e in snapshot["events"] if e["outcome"]=="breakpoint")
        self.assertEqual((event["host"],event["path"],event["line"]),("west","tasks.yml",1))
        watch={v["name"]:v for v in event["watch"]}
        self.assertIs(watch["enabled"]["value"],True)
        self.assertEqual(watch["region"]["value"],"west")
        self.assertEqual(watch["unbound_test"]["state"],"undefined")
        self.assertEqual(watch["api_token"]["state"],"protected")
        with self.assertRaises(ValueError):
            job.resume("0"*32)
        job.resume(snapshot["pauseId"])
        final=self.wait(job,False)
        self.assertEqual(final["status"],"successful",final)
        self.assertEqual((self.root/"west.txt").read_text(),"west")
        self.assertNotIn("test-private-literal",json.dumps(final))

    def test_free_strategy_cancel_and_no_log_producer(self):
        self.sources("- name: Write marker\n  copy: {content: yes, dest: '{{ playbook_dir }}/{{ inventory_hostname }}.txt'}\n",
                     "free","    - set_fact: {private_result: hidden-from-watches}\n      no_log: true\n")
        job=self.launch()
        value=self.wait(job)
        self.assertEqual(value["pauseKind"],"breakpoint",value)
        event=next(e for e in value["events"] if e["outcome"]=="breakpoint")
        self.assertEqual(next(w for w in event["watch"] if w["name"]=="private_result")["state"],"protected")
        self.assertNotIn("hidden-from-watches",json.dumps(value))
        job.cancel()
        self.assertEqual(self.wait(job,False)["status"],"cancelled")
        self.assertFalse((self.root/"west.txt").exists())

    def test_each_inclusion_gets_its_own_pause_and_failure_still_pauses(self):
        self.root.joinpath("site.yml").write_text("- hosts: web\n  gather_facts: false\n  tasks:\n"
                                                 "    - import_tasks: tasks.yml\n    - import_tasks: tasks.yml\n"
                                                 "    - name: Intentional failure\n      fail: {msg: expected}\n")
        self.root.joinpath("tasks.yml").write_text("- name: Show host\n  debug: {var: inventory_hostname}\n")
        job=self.launch(limit="west",debug=True)
        first=self.wait(job)
        self.assertEqual(first["pauseKind"],"breakpoint",first)
        job.resume(first["pauseId"])
        second=self.wait(job)
        self.assertEqual(second["pauseKind"],"breakpoint",second)
        self.assertNotEqual(second["pauseId"],first["pauseId"])
        with self.assertRaises(ValueError):
            job.resume(first["pauseId"])
        job.resume(second["pauseId"])
        failed=self.wait(job)
        self.assertEqual(failed["pauseKind"],"failure",failed)
        job.resume(failed["pauseId"])
        final=self.wait(job,False)
        self.assertEqual(final["status"],"failed")
        self.assertEqual(final["breakpoints"][0]["hits"],2)
        self.assertEqual(len([v for v in final["events"] if v["outcome"]=="breakpoint"]),2)

    def test_limit_can_leave_a_breakpoint_unreached(self):
        job=self.launch(limit="east")
        end=self.wait(job)
        self.assertEqual(end["status"],"successful",end)
        self.assertEqual(end["breakpoints"][0]["hits"],0)
        self.assertFalse((self.root/"west.txt").exists())

    def test_distinguishes_two_flow_tasks_on_the_same_source_line(self):
        self.sources("[{name: First, debug: {msg: first}}, {name: Second, debug: {msg: second}}]\n")
        rows=[s for s in breakpoint_tasks(self.root) if s["path"]=="tasks.yml"]
        self.assertEqual([s["line"] for s in rows],[1,1])
        self.assertNotEqual(rows[0]["column"],rows[1]["column"])
        opts=dict(runtime=RUNTIME,mode="run",playbook="site.yml",inventory="hosts.yml",limit="east",
                  breakpoints=[dict(rows[1],host="east")])
        job=get_job(self.root,start_job(self.root,opts,"playbook",run_playbook)["id"])
        try:
            paused=self.wait(job)
            self.assertEqual(paused["pauseKind"],"breakpoint",paused)
            self.assertEqual([(e["task"],e["outcome"]) for e in paused["events"]],[("First","ok"),("Second","breakpoint")])
            job.resume(paused["pauseId"])
            self.assertEqual(self.wait(job,False)["status"],"successful")
        finally:
            job.cancel()

    def test_dynamic_source_changed_during_a_pause_is_never_dispatched(self):
        self.sources("- name: Original\n  copy: {content: ready, dest: '{{ playbook_dir }}/forbidden.txt'}\n")
        self.root.joinpath("site.yml").write_text("- hosts: web\n  gather_facts: false\n  tasks:\n"
                    "    - name: Before include\n      debug: {msg: ready}\n    - include_tasks: tasks.yml\n")
        rows=[s for s in breakpoint_tasks(self.root) if s["name"] in ("Before include","Original")]
        opts=dict(runtime=RUNTIME,mode="run",playbook="site.yml",inventory="hosts.yml",limit="east",breakpoints=rows)
        job=get_job(self.root,start_job(self.root,opts,"playbook",run_playbook)["id"])
        try:
            paused=self.wait(job)
            self.assertEqual(paused["pauseKind"],"breakpoint",paused)
            task=self.root/"tasks.yml"
            task.write_text("# shifted after launch\n"+task.read_text())
            job.resume(paused["pauseId"])
            final=self.wait(job,False)
            self.assertEqual(final["status"],"failed",final)
            self.assertFalse((self.root/"forbidden.txt").exists())
            self.assertTrue(any("changed" in str(e).lower() for e in final["events"]),final)
        finally:
            job.cancel()

    def test_protected_task_pause_has_no_names_or_values(self):
        self.sources("- name: private-task-name\n  debug: {msg: private-output-marker}\n  no_log: true\n")
        job=self.launch(host="east")
        value=self.wait(job)
        self.assertEqual(value["pauseKind"],"breakpoint",value)
        event=next(e for e in value["events"] if e["outcome"]=="breakpoint")
        self.assertTrue(event["protected"])
        self.assertNotIn("watch",event)
        self.assertNotIn("private-task-name",json.dumps(value))
        job.resume(value["pauseId"])
        self.assertEqual(self.wait(job,False)["status"],"successful")
