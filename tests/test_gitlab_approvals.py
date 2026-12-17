import json
from threading import Barrier
from urllib.parse import parse_qs

from studio.integrations.gitlab_approvals import diff_identity
from studio.integrations.gitlab_review import gitlab_request
from test_remote_services import ServiceFixture


A, B = "a"*40, "b"*40
ALICE = dict(id=1, username="alice", name="Alice")
BOB = dict(id=2, username="bob", name="Bob")
CHEN = dict(id=3, username="chen", name="Chen")


class GitLabApprovalTests(ServiceFixture):
    def setUp(self):
        super().setUp()
        self.project="team/subgroup/demo"
        self.root="/api/v4/projects/team%2Fsubgroup%2Fdemo"
        self.here=self.root+"/merge_requests/8"
        self.mr=dict(iid=8, title="Deploy", state="opened", sha=A, diff_refs=dict(head_sha=A,base_sha="c"*40,start_sha="c"*40),
                     source_project_id=42,target_project_id=11,source_branch="feature",target_branch="main",reviewers=[ALICE.copy()])
        self.key=diff_identity(self.mr)
        self.summary=dict(approvals_required=2,approvals_left=1,approved=False,approved_by=[dict(user=ALICE),dict(user=CHEN)],
                          user_can_approve=True,user_has_approved=False)
        self.rules=[dict(name="Operations",rule_type="regular",approved=False,approvals_required=2,approved_by=[ALICE],
                         eligible_approvers=[ALICE,BOB],contains_hidden_groups=True),
                    dict(name="Code owners",rule_type="code_owner",approved=True,approvals_required=1,approved_by=[])]
        self.allowed=True
        self.route("GET",self.here,self.mr)
        for suffix in ("/diffs","/discussions","/pipelines"): self.route("GET",self.here+suffix,[])
        self.route("GET",self.here+"/approvals",self.summary)
        self.route("GET",self.here+"/approval_state",dict(rules=self.rules))
        def access(url,body):
            params=parse_qs(url.query)
            self.assertEqual(json.loads(params["variables"][0]),dict(project=self.project,number="8"))
            self.assertIn("updateMergeRequest",params["query"][0])
            return 200,dict(data=dict(project=dict(mergeRequest=dict(iid="8",userPermissions=dict(updateMergeRequest=self.allowed)))))
        self.route("GET","/api/graphql",access)
        self.route("GET",self.root+"/users",[BOB])
        def append(url,body):
            self.assertIn("mutation",body["query"])
            values=body["variables"]["input"]
            self.assertEqual(values,dict(projectPath=self.project,iid="8",reviewerUsernames=["bob"],operationMode="APPEND"))
            self.mr["reviewers"].append(BOB)
            return 200,dict(data=dict(mergeRequestSetReviewers=dict(errors=[],mergeRequest=dict(iid="8"))))
        self.route("POST","/api/graphql",append)
        self.route("POST",self.here+"/approve",dict(approved=True))

    def call(self,op,**kw):
        base=dict(project=self.project,number=8,connection=self.connection,operation=op,revision=A,diffIdentity=self.key)
        return gitlab_request(dict(base,**kw))

    def test_outstanding_rules_do_not_double_count_overlapping_or_optional_votes(self):
        info=self.call("detail")
        self.assertEqual(info["diffIdentity"],self.key)
        self.assertEqual(info["assignedReviewers"],[ALICE])
        status=self.call("approval-status")
        self.assertEqual((status["required"],status["remaining"]),(2,1))
        self.assertEqual(status["approvers"],[ALICE,CHEN])
        self.assertEqual([r["remaining"] for r in status["rules"]],[1,0])
        self.assertTrue(status["rules"][0]["hidden"])
        self.assertTrue(status["canAssign"] and status["canApprove"])
        self.assertTrue(all(c[3]=="Bearer fixture" and c[4] is None for c in self.calls if c[1]=="/api/graphql"))
        self.assertTrue(all(c[3] is None and c[4]=="fixture" for c in self.calls if c[1].startswith("/api/v4")))

    def test_search_pages_preserve_subgroup_and_assignments_append_to_fresh_roster(self):
        def members(url,body):
            args=parse_qs(url.query)
            self.assertEqual(args,dict(search=["Bo"],page=["2"],per_page=["25"]))
            return 200,[BOB,dict(id=98,username="blocked",state="blocked")]
        self.route("GET",self.root+"/users",members)
        self.assertEqual(self.call("reviewer-search",search="Bo",page=2)["items"],[BOB])
        self.mr["reviewers"].append(CHEN)
        reply=self.call("request-reviewer",username="bob",userId=2,search="Bo",page=2)
        self.assertTrue(reply["requested"])
        self.assertEqual(self.mr["reviewers"],[ALICE,CHEN,BOB])
        self.assertTrue(self.call("request-reviewer",username="bob",userId=2,search="Bo",page=2)["already"])
        self.assertEqual(len([c for c in self.calls if c[0]=="POST"]),1)

    def test_approval_is_at_the_displayed_sha_and_password_is_only_sent_when_required(self):
        self.assertTrue(self.call("approve",password="unused-fixture")["approved"])
        self.assertEqual(self.calls[-1][:3],("POST",self.here+"/approve",{"sha":A}))
        self.summary["require_password_to_approve"]=True
        with self.assertRaisesRegex(ValueError,"re-authentication"):
            self.call("approve")
        self.assertTrue(self.call("approve",password="fixture-pass")["approved"])
        self.assertEqual(self.calls[-1][2],{"sha":A,"approval_password":"fixture-pass"})
        self.route("POST",self.here+"/approve",{},401)
        with self.assertRaisesRegex(ValueError,"SAML"):
            self.call("approve",password="fixture-pass")

    def test_changed_head_or_target_diff_prevents_both_mutations(self):
        self.mr.update(sha=B,diff_refs=dict(head_sha=B,base_sha="c"*40))
        for op in ("approve","request-reviewer","approval-status"):
            self.assertTrue(self.call(op,username="bob")["changed"])
        self.mr.update(sha=A,diff_refs=dict(head_sha=A,base_sha=B))
        self.assertTrue(self.call("approve")["changed"])
        self.assertFalse(any(c[0]=="POST" for c in self.calls))

    def test_push_between_permissions_request_and_post_is_rejected_by_gitlab_sha_check(self):
        self.route("POST",self.here+"/approve",{},409)
        result=self.call("approve")
        self.assertTrue(result["changed"] and result["diffConflict"])
        self.assertEqual([c[2] for c in self.calls if c[0]=="POST"],[{"sha":A}])

    def test_approval_summary_changed_while_rules_were_loading_is_not_presented_as_current(self):
        def change_head(url,body):
            self.mr.update(sha=B,diff_refs=dict(head_sha=B))
            return 200,dict(rules=self.rules)
        self.route("GET",self.here+"/approval_state",change_head)
        status=self.call("approval-status")
        self.assertEqual((status["changed"],status["revision"]),(True,B))
        self.assertNotIn("remaining",status)

    def test_pending_diff_and_recalculation_block_approval_until_ready(self):
        for state in ("checking","approvals_syncing","preparing"):
            self.mr["detailed_merge_status"]=state
            self.assertTrue(self.call("approval-status")["preparing"])
            with self.assertRaisesRegex(ValueError,"preparing"):
                self.call("approve")
        self.mr.update(detailed_merge_status="mergeable",sha=B)
        self.assertTrue(self.call("approval-head")["preparing"])
        with self.assertRaisesRegex(ValueError,"preparing"): self.call("approve")
        self.assertFalse(any(c[0]=="POST" for c in self.calls))

    def test_community_edition_and_restricted_endpoints_do_not_imply_zero_outstanding(self):
        self.route("GET",self.here+"/approval_state",{},403)
        self.route("GET",self.here+"/approvals",dict(approved=True,approved_by=[{"user":BOB}],user_has_approved=True,user_can_approve=False))
        info=self.call("approval-status")
        self.assertIsNone(info["remaining"])
        self.assertTrue(info["approved"] and info["hasApproved"])
        self.assertFalse(info["rulesKnown"])
        self.assertTrue(self.call("approve")["already"])
        self.route("GET",self.here+"/approvals",{},404)
        info=self.call("approval-status")
        self.assertFalse(info["summaryKnown"] or info["canApprove"])
        self.assertEqual(info["reviewers"],[ALICE])
        self.assertFalse(any(c[0]=="POST" for c in self.calls))

    def test_denied_or_closed_requests_never_submit_mutations(self):
        self.allowed=False
        self.summary["user_can_approve"]=False
        info=self.call("approval-status")
        self.assertFalse(info["canAssign"] or info["canApprove"])
        with self.assertRaisesRegex(ValueError,"cannot change"): self.call("request-reviewer",username="bob")
        with self.assertRaisesRegex(ValueError,"permission"): self.call("approve")
        self.mr["state"]="merged"
        with self.assertRaisesRegex(ValueError,"read-only"): self.call("approve")
        self.mr["state"]="opened"
        with self.assertRaisesRegex(ValueError,"read-only"): self.call("request-reviewer",connection={"base":self.connection["base"]},username="bob")
        self.assertFalse(any(c[0]=="POST" for c in self.calls))

    def test_directory_restrictions_still_allow_a_known_username_and_missing_users_are_reported(self):
        self.route("GET","/api/graphql",{},405)
        self.route("GET",self.root+"/users",{},403)
        self.assertIsNone(self.call("approval-status")["canAssign"])
        self.assertTrue(self.call("request-reviewer",username="bob")["requested"])
        self.route("POST","/api/graphql",dict(data=dict(mergeRequestSetReviewers=dict(errors=["Unavailable"],mergeRequest=None))))
        with self.assertRaisesRegex(ValueError,"could not assign"):
            self.call("request-reviewer",username="missing")

    def test_unconfirmed_mutation_and_recycled_id_cannot_be_reported_as_success(self):
        self.route("GET",self.root+"/users",[dict(BOB,id=9)])
        with self.assertRaisesRegex(ValueError,"member changed"):
            self.call("request-reviewer",username="bob",userId=2)
        self.assertFalse(any(c[0]=="POST" for c in self.calls))
        self.route("POST","/api/graphql",dict(data=dict(mergeRequestSetReviewers=dict(errors=[],mergeRequest=dict(iid="8")))))
        response=self.call("request-reviewer",username="bob")
        self.assertFalse(response["requested"])
        self.assertIn("did not confirm",response["notice"])

    def test_optional_outages_keep_independent_approval_counts_and_rules_visible(self):
        self.route("GET", "/api/graphql", {}, 503)
        self.route("GET", self.here+"/approval_state", {}, 429)
        status = self.call("approval-status")
        self.assertEqual(status["remaining"], 1)
        self.assertTrue(status["canApprove"])
        self.assertEqual(len(status["warnings"]), 2)
        self.route("GET", self.here+"/approval_state", {"rules":self.rules})
        self.route("GET", self.here+"/approvals", {}, 500)
        status = self.call("approval-status")
        self.assertTrue(status["rulesKnown"])
        self.assertFalse(status["summaryKnown"] or status["canApprove"])

    def test_approval_permission_changes_before_mutation_are_checked_again(self):
        def close_after_check(url, body):
            self.mr["state"] = "closed"
            return 200, self.summary
        self.route("GET", self.here+"/approvals", close_after_check)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.call("approve")
        self.assertFalse(any(c[0]=="POST" for c in self.calls))

    def test_a_temporary_permission_query_failure_does_not_block_independent_member_lookup(self):
        self.route("GET", "/api/graphql", {}, 503)
        self.assertEqual(self.call("reviewer-search",search="Bob")["items"],[BOB])
        self.assertTrue(self.call("request-reviewer",username="bob")["requested"])
        self.assertEqual(len([c for c in self.calls if c[0]=="POST"]),1)

    def test_independent_status_reads_can_complete_together(self):
        barrier=Barrier(3, timeout=6)
        def read(payload):
            def callback(url, body):
                barrier.wait()
                return 200,payload
            return callback
        self.route("GET",self.here+"/approvals",read(self.summary))
        self.route("GET",self.here+"/approval_state",read({"rules":self.rules}))
        self.route("GET","/api/graphql",read({"data":{}}))
        result=self.call("approval-status")
        self.assertEqual(result["remaining"],1)
        self.assertTrue(result["rulesKnown"])
        self.assertIsNone(result["canAssign"])

    def test_graphql_approval_permission_supports_an_account_with_restricted_rest_summary(self):
        access=dict(data=dict(project=dict(mergeRequest=dict(iid="8",userPermissions=dict(canApprove=True,updateMergeRequest=False)))))
        self.route("GET", "/api/graphql", access)
        self.route("GET", self.here+"/approvals", {}, 403)
        status=self.call("approval-status")
        self.assertTrue(status["canApprove"])
        self.assertFalse(status["summaryKnown"] or status["canAssign"])
        self.assertTrue(self.call("approve")["approved"])
        self.assertEqual(self.calls[-1][2],{"sha":A})
        self.route("GET", self.here+"/approvals", dict(user_can_approve=False))
        self.assertFalse(self.call("approval-status")["canApprove"])
        with self.assertRaisesRegex(ValueError,"permission"):
            self.call("approve")

    def test_anonymous_and_incomplete_user_records(self):
        status=self.call("approval-status", connection={"base":self.connection["base"]})
        self.assertFalse(status["canApprove"] or status["canAssign"])
        self.rules[0]["approved_by"].append({"id":77,"username":None})
        self.assertIsNone(self.call("approval-status")["rules"][0]["remaining"])

    def test_summary_supplies_rule_names_when_detailed_rules_are_unavailable(self):
        self.route("GET",self.here+"/approval_state",{},404)
        self.summary["approval_rules_left"]=[dict(name="Audit",rule_type="regular")]
        info=self.call("approval-status")
        self.assertEqual(info["rules"][0]["name"],"Audit")
        self.assertIsNone(info["rules"][0]["required"])
        self.assertFalse(info["rulesKnown"])
