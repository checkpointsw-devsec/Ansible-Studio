import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from studio.integrations.awx_revisions import AWXRunRecords
from studio.integrations.remote_api import repository_key
from studio.server import Studio
from test_remote_services import ServiceFixture


A, B, C = "a"*40, "b"*40, "c"*40


class ReviewLaunchTests(ServiceFixture):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        env = patch.dict(os.environ, ANSIBLE_EDITOR_CONFIG_DIR=str(self.root/"config"))
        env.start()
        self.addCleanup(env.stop)
        self.studio = Studio(self.root)
        self.intent = dict(provider="gitlab", project="team/project", number="8", revision=B,
                           repository="git.example/author/fork", providerBase="https://git.example")
        self.project = dict(id=5, name="Service", scm_type="git", scm_url="git@git.example:author/fork.git",
                            scm_revision=A, scm_branch="main", allow_override=True, scm_update_on_launch=False,
                            status="successful", summary_fields={"user_capabilities":{"start":True}})
        self.template = dict(id=7, name="Inspect", project=5, playbook="site.yml",
                             ask_scm_branch_on_launch=True, ask_variables_on_launch=True,
                             summary_fields={"user_capabilities":{"start":True}})
        self.route("GET", "/api/v2/projects/5/", self.project)
        self.route("GET", "/api/v2/job_templates/7/", self.template)
        self.route("GET", "/api/v2/job_templates/7/launch/", {})
        self.route("POST", "/api/v2/job_templates/7/launch/", dict(job=19))
        self.job=dict(id=19, project=5, job_template=7, name="Run", status="running", scm_revision="")
        self.route("GET", "/api/v2/jobs/19/", self.job)
        self.route("GET", "/api/v2/jobs/19/job_events/", dict(results=[]))

    def awx(self, op, id=7, **data):
        return self.studio.handle("remote-awx", dict(connection=self.connection, operation=op, id=id, **data))

    def plan(self):
        return self.awx("template", review=self.intent)["comparison"]

    def launch(self, plan, policy, **values):
        return self.awx("launch", review=self.intent, fingerprint=plan["fingerprint"], revisionPolicy=policy, **values)

    def test_mismatch_requires_acknowledgement_and_tracks_controller_actual_across_restart(self):
        plan = self.plan()
        self.assertEqual((plan["state"], plan["synced"], plan["canSync"], plan["canPin"]), ("differs", A, True, True))
        with self.assertRaisesRegex(ValueError, "Acknowledge"):
            self.launch(plan, "configured")
        self.assertFalse(any(c[0]=="POST" for c in self.calls))
        self.launch(plan, "configured", acknowledged=True, inputs={"extra_vars":{"fixture_token":"private-survey-answer"}})
        self.assertEqual(self.calls[-1][2], {"extra_vars":{"fixture_token":"private-survey-answer"}})
        self.assertEqual(self.awx("job",19)["reviewRun"]["actual"], "")
        self.job.update(scm_revision=C, status="successful")
        result = self.awx("job",19)["reviewRun"]
        self.assertEqual((result["review"]["revision"], result["actual"], result["synced"]), (B,C,A))
        self.studio=Studio(self.root)
        self.assertEqual(self.awx("job",19)["reviewRun"],result)
        self.assertNotIn(b"private-survey-answer", self.studio.awx_runs.path.read_bytes())
        self.assertIsNone(self.studio.awx_runs.get("https://other.invalid", 19))
        self.job["job_template"] = 70
        self.assertIsNone(self.awx("job",19)["reviewRun"])

    def test_pin_sends_only_permitted_sha_and_reports_ignored_override(self):
        self.route("POST","/api/v2/job_templates/7/launch/",dict(job=19,ignored_fields={"scm_branch":B}))
        result=self.launch(self.plan(),"pin")
        self.assertEqual(self.calls[-1][2],{"scm_branch":B})
        self.assertTrue(result["reviewRun"]["ignoredPin"])
        self.job["scm_revision"]=A
        self.assertEqual(self.awx("job",19)["reviewRun"]["actual"],A)
        self.template["ask_scm_branch_on_launch"]=False
        plan=self.plan()
        self.assertFalse(plan["canPin"])
        with self.assertRaisesRegex(ValueError,"available"):
            self.launch(plan,"pin")

    def test_sync_and_stale_preflight_never_issue_unreviewed_launch(self):
        plan=self.plan()
        self.route("POST","/api/v2/projects/5/update/",dict(id=11,status="pending"))
        self.route("GET","/api/v2/project_updates/11/",dict(id=11,status="successful",scm_revision=B))
        self.assertEqual(self.awx("sync",5)["id"],11)
        self.assertEqual(self.awx("sync-status",11)["scm_revision"],B)
        self.project["scm_revision"]=B
        with self.assertRaisesRegex(ValueError,"changed"):
            self.launch(plan,"configured",acknowledged=True)
        self.assertFalse(any(c[0]=="POST" and c[1].endswith("/launch/") for c in self.calls))
        new=self.plan()
        self.assertEqual(new["state"],"matches")
        self.launch(new,"configured")
        self.assertEqual(self.calls[-1][2],{})

    def test_unknown_wrong_repository_overrides_and_update_on_launch(self):
        self.project.update(scm_revision=B,scm_update_on_launch=True)
        self.assertEqual(self.plan()["state"],"unknown")
        self.project.update(scm_update_on_launch=False)
        self.template["scm_branch"]="experiment"
        self.assertEqual(self.plan()["state"],"unknown")
        self.template["scm_branch"]=""
        for source, expected in [("repo.example/author/fork","different"),("","unknown")]:
            self.intent["repository"]=source
            plan=self.plan()
            self.assertEqual((plan["state"],plan["repositoryState"],plan["canPin"]),("unknown",expected,False))
            with self.assertRaisesRegex(ValueError,"Acknowledge"):
                self.launch(plan,"configured")
        self.intent["repository"]="git.example/author/fork"
        self.project["scm_revision"]=""
        self.assertEqual(self.plan()["state"],"unknown")
        with self.assertRaisesRegex(ValueError,"revision"):
            self.launch(self.plan(),"pin",inputs={"scm_branch":"different"})

    def test_pending_revision_and_restricted_events_still_show_authorized_job_metadata(self):
        self.route("POST","/api/v2/job_templates/7/launch/",dict(job=19,status="pending",scm_revision=A))
        started=self.launch(self.plan(),"pin")
        self.assertEqual((started["reviewRun"]["actual"],started["reviewRun"]["queuedRevision"]),("",A))
        self.job.update(status="waiting",scm_revision=A)
        self.route("GET","/api/v2/jobs/19/job_events/",{},403)
        waiting=self.awx("job",19)
        self.assertTrue(waiting["eventsUnavailable"])
        self.assertEqual(waiting["reviewRun"]["actual"],"")
        self.job.update(status="running",scm_revision=B[:12])
        self.assertEqual(self.awx("job",19)["reviewRun"]["abbreviated"],B[:12])
        self.job.update(status="successful",scm_revision=B)
        self.assertEqual(self.awx("job",19)["reviewRun"]["actual"],B)
        self.route("GET","/api/v2/jobs/19/",{},403)
        with self.assertRaisesRegex(ValueError,"403"):
            self.awx("job",19)

    def test_delayed_poll_cannot_overwrite_a_terminal_revision(self):
        self.launch(self.plan(),"pin")
        self.job.update(status="running",scm_revision=A)
        first=dict(self.awx("job",19)["reviewRun"])
        self.job.update(status="successful",scm_revision=B)
        done=self.awx("job",19)["reviewRun"]
        self.assertTrue(done["finalRevision"])
        self.job.update(status="running",scm_revision=C)
        self.assertEqual(self.awx("job",19)["reviewRun"]["actual"],B)
        other=AWXRunRecords(self.studio.awx_runs.path)
        other.save(self.connection["base"],19,first)
        self.assertEqual(first["actual"],B)
        self.assertEqual(other.get(self.connection["base"],19)["actual"],B)

    def test_reviewed_sync_rechecks_project_and_permissions_before_post(self):
        plan=self.plan()
        self.project["summary_fields"]["user_capabilities"]["start"]=False
        with self.assertRaisesRegex(ValueError,"changed"):
            self.awx("sync",5,template=7,review=self.intent,fingerprint=plan["fingerprint"])
        self.assertFalse(any(c[0]=="POST" for c in self.calls))

    def test_restricted_project_allows_an_explicit_unconfirmed_template_launch(self):
        self.route("GET", "/api/v2/projects/5/", {}, 403)
        plan=self.plan()
        self.assertEqual((plan["state"],plan["canPin"],plan["canSync"]), ("unknown", False, False))
        with self.assertRaisesRegex(ValueError, "Acknowledge"):
            self.launch(plan, "configured")
        self.launch(plan, "configured", acknowledged=True)
        self.job.update(status="successful",scm_revision=B)
        self.assertEqual(self.awx("job",19)["reviewRun"]["actual"],B)

    def test_changed_entry_or_controller_prevents_a_stale_launch(self):
        from studio.integrations.awx_revisions import comparison
        info=self.awx("template")
        self.assertNotEqual(comparison(info,self.intent,"https://one.invalid")["fingerprint"],
                            comparison(info,self.intent,"https://two.invalid")["fingerprint"])
        plan=self.plan()
        self.template["playbook"]="another.yml"
        with self.assertRaisesRegex(ValueError,"changed"):
            self.launch(plan,"pin")
        self.assertFalse(any(c[0]=="POST" for c in self.calls))

    def test_full_length_revisions_are_compared_without_prefix_matching(self):
        full = "aB" * 32
        self.intent["revision"] = full
        self.project["scm_revision"] = full.lower()
        plan = self.plan()
        self.assertEqual(plan["state"], "matches")
        self.launch(plan, "pin")
        self.assertEqual(self.calls[-1][2]["scm_branch"], full.lower())
        self.job.update(status="running", scm_revision=full[:40])
        self.assertNotEqual(self.awx("job",19)["reviewRun"]["actual"], full.lower())
        self.job.update(status="successful", scm_revision=full)
        record=self.awx("job",19)["reviewRun"]
        self.assertEqual(record["actual"], record["review"]["revision"])

    def test_readonly_and_invalid_revisions(self):
        self.template["summary_fields"]["user_capabilities"]["start"]=False
        info=self.awx("template", review=self.intent)
        self.assertFalse(info["canLaunch"])
        with self.assertRaisesRegex(ValueError,"read-only"):
            self.launch(info["comparison"],"pin")
        self.intent["revision"]="HEAD"
        with self.assertRaisesRegex(ValueError,"reviewed"):
            self.plan()
        self.assertFalse(any(c[0]=="POST" for c in self.calls))

    def test_storage_failure_keeps_successful_job_and_session_record(self):
        parent=self.root/"file"
        parent.write_text("fixture")
        self.studio.awx_runs=AWXRunRecords(parent/"invalid.sqlite")
        result=self.launch(self.plan(),"pin")
        self.assertEqual(result["id"],19)
        self.assertIn("session",result["storageWarning"])
        self.assertEqual(self.awx("job",19)["reviewRun"]["review"]["revision"],B)
        self.assertEqual(len([c for c in self.calls if c[0]=="POST"]),1)

    def test_provider_handoffs_use_fork_identities_and_never_send_provider_tokens_to_awx(self):
        github="/repos/team/project/pulls/8"
        self.route("GET",github,{"head":{"sha":B,"repo":{"full_name":"author/fork","clone_url":"https://git.example/author/fork.git"}}})
        self.route("GET","/api/v4/projects/team%2Fproject/merge_requests/8",dict(sha=B,source_project_id=42))
        self.route("GET","/api/v4/projects/42",dict(http_url_to_repo="https://git.example/author/fork.git"))
        for provider in ("github","gitlab"):
            data=dict(operation="awx-intent",service=provider,connection=dict(self.connection,token="provider-only"),
                      project="team/project",number=8,revision=B)
            result=self.studio.handle("remote-review",data)
            self.assertEqual(result["repository"],"git.example/author/fork")
            self.assertEqual(result["provider"],provider)
            self.assertNotIn("provider-only",json.dumps(result))
            self.intent=result
            self.assertEqual(self.plan()["repositoryState"],"same")
            with self.assertRaisesRegex(FileExistsError,"moved"):
                self.studio.handle("remote-review",dict(data,revision=A))
        self.assertTrue(all(c[3]=="Bearer fixture" and c[4] is None for c in self.calls if c[1].startswith("/api/v2/")))
        self.assertEqual(repository_key("https://[broken/org/repo"),"")
        self.assertNotEqual(repository_key("https://git.example:8443/org/repo"),repository_key("https://git.example/org/repo"))
        self.assertEqual(repository_key("ssh://git@git.example:22/org/repo.git"),"git.example/org/repo")

    def test_provider_confirmed_ssh_alias_matches_a_self_hosted_awx_checkout(self):
        mr="/api/v4/projects/team%2Fproject/merge_requests/8"
        self.route("GET",mr,dict(sha=B,source_project_id=42))
        self.route("GET","/api/v4/projects/42",dict(web_url="https://git.example/author/fork",
                   http_url_to_repo="https://git.example/author/fork.git", ssh_url_to_repo="ssh://git@code.example:2222/author/fork.git"))
        self.intent=self.studio.handle("remote-review",dict(operation="awx-intent",service="gitlab",connection=self.connection,
                              project="team/project",number=8,revision=B))
        self.project["scm_url"]="ssh://git@code.example:2222/author/fork.git"
        self.assertEqual(self.plan()["repositoryState"],"same")
        self.assertTrue(self.plan()["canPin"])
        self.assertEqual(self.intent["web"],"https://git.example/author/fork")
        self.project["scm_url"]="ssh://git@code.example:2022/author/fork.git"
        self.assertEqual(self.plan()["repositoryState"],"different")

    def test_frozen_workspace_preserves_old_intent_after_provider_push(self):
        pr="/repos/team/project/pulls/8"
        head=dict(sha=B,repo={"full_name":"author/fork","clone_url":"https://git.example/author/fork.git"})
        self.route("GET",pr,dict(head=head))
        self.route("GET","/repos/author/fork/git/commits/"+B,dict(sha=B,tree={"sha":A}))
        self.route("GET","/repos/author/fork/git/trees/"+A,dict(tree=[],truncated=False))
        base=dict(connection=self.connection,service="github",project="team/project",number=8)
        opened=self.studio.handle("remote-review",dict(base,operation="open",revision=B))
        head["sha"]=C
        intent=self.studio.handle("remote-review",dict(base,operation="awx-intent",id=opened["id"]))
        self.assertEqual(intent["revision"],B)
        with self.assertRaisesRegex(ValueError,"Reconnect"):
            self.studio.handle("remote-review",dict(base,connection=dict(self.connection,token="another"),operation="awx-intent",id=opened["id"]))
