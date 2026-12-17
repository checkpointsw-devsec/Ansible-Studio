from pathlib import Path
import json
import os
import shutil
import subprocess
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from studio.execution.playbook_runs import run_playbook
from studio.execution.runtime_jobs import start_job, get_job, temporary_run_directory
from studio.integrations.remote_api import ResponseTooLarge, ServiceError
from studio.integrations.run_comparison import differences, compare_job


LOCAL_SHA="a"*40
AWX_SHA="b"*40
RUNTIME=os.environ.get("STUDIO_TEST_RUNTIME") or ("native" if os.name=="posix" and shutil.which("ansible-playbook") else "")


def row(task="Configure", host="web01", outcome="ok", path="tasks/shared.yml", line=4, play="Deploy", **more):
    return dict(task=task,host=host,outcome=outcome,path=path,line=line,play=play,protected=False,**more)


def remote(counter,name="Configure",host="web01",event="ok",line=4,**changes):
    raw=dict(id=counter+100,counter=counter,job=77,event="runner_on_"+event,changed=False,
             event_data=dict(task=name,play="Deploy",host=host,task_path=f"/runner/project/tasks/shared.yml:{line}",res={}))
    raw.update(changes)
    return raw


class Controller:
    base="https://controller.test"
    headers={"Authorization":"Bearer fixture-only-token"}
    def __init__(self,pages,**job):
        self.pages=pages
        self.job=dict(id=77,status="successful",scm_revision=AWX_SHA,playbook="site.yml",
                     summary_fields={"inventory":{"name":"Production"},"execution_environment":{"name":"Stable EE","image":"team/ee:3"}},
                     job_type="run")
        self.job.update(job)
        self.calls=[]
    def request(self,path,query=None):
        self.calls.append((path,query))
        if path=="api/v2/jobs/77/":
            return self.job
        if path!="api/v2/jobs/77/job_events/":
            raise AssertionError(path)
        page=query["page"]
        response=self.pages[page-1]
        if isinstance(response,Exception):
            raise response
        return {"results":response,"next":page<len(self.pages)}


class RunComparisonTests(unittest.TestCase):
    def compare(self, events, batches, *, job=None, archived=None, record=None, **request):
        snapshot=dict(status="successful",inventory={"label":"lab.yml","revision":"123"},events=events,runtimeInfo={"core":"2.16.3"})
        local=SimpleNamespace(kind="playbook",id="local",runtime="wsl",inputs={"mode":"check"},snapshot=lambda:snapshot,
                              sources=archived or SimpleNamespace(entry="site.yml",head=LOCAL_SHA,dirty=True))
        client=Controller(batches,**(job or {}))
        records=SimpleNamespace(observe=lambda base,j:record)
        with patch("studio.integrations.run_comparison.get_job",return_value=local):
            result=compare_job(Path("."),dict(local="local",id=77,**request),records,client)
        return result,client

    def test_orders_within_each_host_and_finds_first_divergent_outcome(self):
        local=[row("Prepare",host="a"),row("Prepare",host="b"),row("Apply",host="b",outcome="changed"),row("Apply",host="a",outcome="changed")]
        awx=[remote(1,"Prepare","b"),remote(2,"Prepare","a"),remote(3,"Apply","a",changed=True),remote(4,"Apply","b",event="skipped")]
        result,client=self.compare(local,[awx],record={"review":{"revision":LOCAL_SHA}})
        self.assertEqual((result["localCount"],result["awxCount"],result["matched"],result["total"]),(4,4,3,1))
        first=result["first"]
        self.assertEqual((first["local"]["host"],first["local"]["task"],first["awx"]["outcome"]),("b","Apply","skipped"))
        self.assertEqual(result["awx"]["image"],"team/ee:3")
        self.assertEqual(result["awx"]["intended"],LOCAL_SHA)
        self.assertTrue(result["local"]["dirty"])
        self.assertEqual(result["local"]["environment"],"WSL (default distribution)")
        self.assertEqual(client.calls[1][1]["order_by"],"counter")

    def test_role_display_prefix_and_plain_awx_task_share_an_identity(self):
        path = "collections/ansible_collections/team/app/roles/web/tasks/main.yml"
        local = row("team.app.web : Set owner", path=path, outcome="changed")
        awx = row("Set owner", path=path, outcome="ok")
        changes, same = differences([local], [awx])
        self.assertEqual((same, len(changes), changes[0]["kind"]), (0, 1, "Different outcome"))
        self.assertEqual(changes[0]["local"]["task"], "team.app.web : Set owner")
        ordinary = row("unrelated : Set owner", path=path, outcome="changed")
        self.assertEqual(differences([ordinary], [awx])[0][0]["kind"], "Different task at the same line")
        unidentified = [dict(ordinary, host="")]
        self.assertTrue(differences(unidentified, [dict(awx, host="")])[0][0]["uncertain"])

    def test_repeated_inclusions_and_line_shift_use_occurrence_order(self):
        a=[row("Shared",line=1),row("Shared",line=1,outcome="changed")]
        b=[row("Shared",line=10),row("Shared",line=10,outcome="skipped")]
        rows,same=differences(a,b)
        self.assertEqual((len(rows),same),(1,1))
        self.assertEqual(rows[0]["local"]["outcome"],"changed")
        pure,_=differences(a,[row("Replacement",line=1),a[1]])
        self.assertTrue(pure)

    def test_unique_missing_path_can_align_and_ambiguous_path_is_unverified(self):
        known=row(path="roles/app/tasks/validate.yml")
        anonymous=row(path="")
        self.assertEqual(differences([known],[anonymous]),([],1))
        changes,_=differences([known,row(path="tasks/validate.yml")],[anonymous])
        self.assertTrue(all(c["uncertain"] for c in changes))
        pref=row(path="tasks/shared.yml",repoPath="repo/sub/tasks/shared.yml")
        self.assertEqual(differences([pref],[row(path="repo/sub/tasks/shared.yml")]),([],1))

    def test_restricted_and_partial_calls_never_claim_that_outcomes_match(self):
        result,_=self.compare([row()],[ServiceError(403,"request event access")])
        self.assertEqual(result["state"],"incomplete")
        self.assertIsNone(result["first"])
        self.assertTrue(result["differences"][0]["uncertain"])
        result,_=self.compare([row(),row("Later")],[[remote(1)],[remote(2,"Later")]],pages=1)
        self.assertTrue(result["awx"]["more"])
        self.assertEqual(result["state"],"incomplete")
        complete,_=self.compare([row(),row("Later")],[[remote(1)],[remote(2,"Later")]],pages=2)
        self.assertEqual(complete["state"],"same")

    def test_reordered_tasks_are_paired_across_both_runs(self):
        both=[row("First",line=1),row("Second",line=3)]
        rows,same=differences(both,list(reversed(both)))
        self.assertEqual((len(rows),same),(1,1))
        self.assertEqual(rows[0]["kind"],"Different task order")
        self.assertNotEqual(rows[0]["local"]["hostPosition"],rows[0]["awx"]["hostPosition"])
        self.assertEqual(rows[0]["local"]["task"],rows[0]["awx"]["task"])

    def test_failure_messages_return_codes_and_host_counts(self):
        a=row(outcome="failed");a["failure"]={"rc":2,"message":"file missing"}
        b=remote(1,event="failed");b["event_data"]["res"]={"rc":8,"msg":"volume unavailable"}
        result,_=self.compare([a],[[b]])
        self.assertEqual(result["first"]["kind"],"Different failure detail")
        self.assertEqual(result["first"]["awx"]["rc"],8)
        self.assertEqual(result["hostOutcomes"]["web01"]["local"],{"failed":1})
        b["event_data"]["res"]={"rc":2,"msg":"file missing"}
        self.assertEqual(self.compare([a],[[b]])[0]["state"],"same")

    def test_missing_play_in_repeated_task_does_not_invent_a_divergence(self):
        local = [row(play="A"), row(play="B", outcome="changed")]
        other = [row(play="", outcome="changed"), row(play="A")]
        changes, same = differences(local, other)
        self.assertEqual(same, 0)
        self.assertTrue(all(change["uncertain"] for change in changes))
        # One unrelated event lacking a play does not discard the known context.
        known = [row(play="B", outcome="changed"), row(play="A"), row("Other", play="")]
        moved, _ = differences([*local, row("Other", play="")], known)
        self.assertEqual([change["kind"] for change in moved], ["Different task order"])

    def test_missing_host_and_lost_prefix_do_not_verify_a_difference(self):
        changes,_=differences([row(host="a")],[row(host="")])
        self.assertTrue(all(r["uncertain"] for r in changes))
        earlier=[row(),row()]
        changes,_=differences([row(outcome="failed")],earlier,partial_local=True,lost_prefix=True)
        self.assertTrue(all(r["uncertain"] for r in changes))

    def test_awx_processing_and_missing_summary_fields(self):
        from studio.integrations.run_comparison import read_awx
        class Assets(Controller):
            def request(self,path,query=None):
                if path.endswith("execution_environments/3/"):
                    return {"id":3,"name":"Linux EE","image":"team/controller:v2"}
                if path.endswith("inventories/9/"):
                    raise ServiceError(403,"obtain inventory access")
                return super().request(path,query)
        metadata,_=read_awx(Assets([[remote(1)]],summary_fields={},inventory=9,execution_environment=3,
                                    event_processing_finished=False,ansible_version="2.16.3"),"77",None,2)
        self.assertEqual(metadata["imageSource"],"current configuration")
        self.assertEqual((metadata["inventory"],metadata["environment"],metadata["core"]),("Inventory #9","Linux EE","2.16.3"))
        self.assertTrue(metadata["partial"])
        self.assertIn("processing",metadata["reason"])

    def test_oversized_pages_retry_without_losing_earlier_or_later_events(self):
        from studio.integrations.run_comparison import read_awx
        events=[remote(i) for i in range(1,212)]
        class Large(Controller):
            def request(self,path,query=None):
                if path.endswith("/job_events/"):
                    size,page=query["page_size"],query["page"]
                    chunk=events[(page-1)*size:page*size]
                    if any(e["counter"]==201 for e in chunk):
                        raise ResponseTooLarge("large")
                    return {"results":chunk,"next":page*size<len(events),"count":len(events)}
                return super().request(path,query)
        metadata,rows=read_awx(Large([]),"77",None,25)
        self.assertEqual([e["order"] for e in rows],[i for i in range(1,212) if i!=201])
        self.assertTrue(metadata["partial"])
        self.assertIn("response-size",metadata["reason"])

    def test_permission_rejects_mismatched_event_and_job_ids(self):
        with self.assertRaisesRegex(ValueError,"different job"):
            self.compare([],[],job={"id":123})
        with self.assertRaisesRegex(ValueError,"another job"):
            self.compare([],[[remote(1,job=2)]])

    def test_masking_and_unknown_change_information(self):
        hidden=remote(1,name="sensitive-title")
        hidden["event_data"]["res"]={"_ansible_no_log":True,"msg":"private-output"}
        result,_=self.compare([],[[hidden]])
        output=json.dumps(result)
        for marker in ["sensitive-title","private-output","fixture-only-token"]:
            self.assertNotIn(marker,output)
        self.assertEqual(result["first"]["awx"]["task"],"Protected task")
        uncertain=remote(1);del uncertain["changed"]
        result,_=self.compare([row(outcome="changed")],[[uncertain]])
        self.assertEqual(result["state"],"incomplete")
        self.assertEqual(result["counts"],{"Change status unavailable":1})

    def test_pagination_filters_deduplication_and_running_job(self):
        events=[remote(i,name="Task "+str(i),host="b" if i%2 else "a") for i in range(1,133)]
        result,_=self.compare([], [events[:70],[events[69],*events[70:]]],offset=60,host="b")
        self.assertEqual((result["total"],result["filtered"],result["offset"],len(result["differences"])),(132,66,60,6))
        self.assertEqual(result["hosts"],["a","b"])
        ongoing,_=self.compare([row()],[[remote(1)]],job={"status":"running"})
        self.assertEqual(ongoing["state"],"incomplete")
        self.assertIn("still running",ongoing["awx"]["reason"])

    @unittest.skipUnless(RUNTIME and shutil.which("git"),"Needs a local Ansible control node and Git")
    def test_real_run_records_runtime_dirty_checkout_and_original_source(self):
        with temporary_run_directory("studio-run-compare-") as root:
            git=lambda *args:subprocess.run(["git",*args],cwd=root,check=True,capture_output=True,text=True).stdout.strip()
            git("init","-q");git("config","user.name","Studio Fixture");git("config","user.email","fixture@example.invalid")
            book=root/"site.yml"
            book.write_text("- name: Deploy\n  hosts: localhost\n  gather_facts: false\n  tasks:\n    - name: Configure\n      debug: {msg: ready}\n      changed_when: true\n")
            git("add","site.yml");git("commit","-qm","fixture")
            sha=git("rev-parse","HEAD")
            book.write_text("# local edit\n"+book.read_text())
            data=dict(playbook="site.yml",inventory="localhost,",runtime=RUNTIME,mode="run")
            job=get_job(root,start_job(root,data,"playbook",run_playbook)["id"])
            end=time.monotonic()+70
            while job.snapshot()["status"]=="running" and time.monotonic()<end:
                time.sleep(.1)
            self.assertEqual(job.snapshot()["status"],"successful",job.events)
            obj=remote(1,host="localhost",event="skipped")
            obj["event_data"]["task_path"]="/runner/project/site.yml:5"
            result=compare_job(root,dict(local=job.id,id=77),None,Controller([[obj]],scm_revision=sha))
            self.assertEqual(result["local"]["revision"],sha)
            self.assertTrue(result["local"]["dirty"])
            self.assertTrue(result["local"]["core"])
            self.assertEqual(result["first"]["local"]["outcome"],"changed")
            self.assertTrue(result["first"]["local"]["sourceRevisions"])
