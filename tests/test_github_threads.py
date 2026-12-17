from base64 import b64encode
from copy import deepcopy
from hashlib import sha1
import unittest

from studio.integrations.github_review import github_request
from test_remote_services import ServiceFixture


class GitHubThreadsTests(ServiceFixture):
    def setUp(self):
        super().setUp()
        self.head = "a" * 40
        self.original = "1" * 40
        self.pr_id = "PR_A"
        self.thread = {
            "id": "T_A", "path": "roles/web/tasks/new.yml", "line": 33, "startLine": 30,
            "originalStartLine": 7, "originalLine": 10, "diffSide": "RIGHT", "startDiffSide": "RIGHT",
            "isResolved": False, "isOutdated": True, "viewerCanResolve": True,
            "viewerCanUnresolve": False, "viewerCanReply": True, "subjectType": "LINE",
            "origin": {"nodes": [{"path": "roles/web/tasks/original.yml", "url": "https://github.com/team/demo/pull/7#discussion_r123",
                                  "originalCommit": {"oid": self.original, "url": "https://github.com/team/demo/commit/" + self.original},
                                  "diffHunk": "@@ -7,4 +7,4 @@\n- old task\n+ new task\n"}]},
            "comments": {"nodes": [{"id": "C1", "body": "Explain this task.", "author": {"login": "anna"}}],
                         "pageInfo": {"hasNextPage": True, "endCursor": "notes:1/="}},
            "pullRequest": {"id": self.pr_id},
        }
        self.mutations = []
        self.after_mutation = None
        self.response_filter = lambda value: value
        self.route("POST", "/graphql", self.endpoint)

    def endpoint(self, url, body):
        q, v = body["query"], body["variables"]
        pr = dict(id=self.pr_id, headRefOid=self.head)
        if "query StudioReviewThreads" in q:
            more = v.get("after") is None
            nodes = [self.thread] if more else [dict(self.thread, id="T_B", isResolved=True)]
            pr["reviewThreads"] = dict(nodes=nodes, totalCount=2, pageInfo=dict(hasNextPage=more, endCursor="threads:1/="))
            data = {"repository": {"pullRequest": pr}}
        elif "query StudioThreadContext" in q:
            node = deepcopy(self.thread) if v["thread"] == self.thread["id"] else None
            if node and "after" in v:
                node["comments"] = {"nodes": [{"id": "C2", "body": "More details.", "author": None}], "pageInfo": {}}
            data = {"repository": {"pullRequest": pr}, "node": node}
        elif "mutation StudioThreadReply" in q:
            self.mutations.append(v)
            data = {"addPullRequestReviewThreadReply": {"comment": dict(id="C3", body=v["body"], author={"login": "me"}, pullRequest=pr)}}
        else:
            self.mutations.append(v)
            state = "unresolveReviewThread" not in q
            self.thread.update(isResolved=state, viewerCanResolve=not state, viewerCanUnresolve=state,
                               resolvedBy={"login": "me"} if state else None)
            node = dict(self.thread, pullRequest=dict(pr, headRefOid=self.after_mutation or self.head))
            data = {("resolveReviewThread" if state else "unresolveReviewThread"): {"thread": node}}
        return 200, self.response_filter({"data": data})

    def req(self, op, **extra):
        data = dict(connection=self.connection, project="team/demo", number=7, operation=op, revision=self.head, thread="T_A")
        return github_request(dict(data, **extra))

    def test_paginated_threads_preserve_original_location_and_outdated_status(self):
        first = self.req("threads")
        t = first["threads"][0]
        self.assertEqual((t["originalPath"], t["originalStart"], t["originalLine"], t["originalRevision"]),
                         ("roles/web/tasks/original.yml", 7, 10, self.original))
        self.assertEqual((t["path"], t["startLine"], t["line"]), ("roles/web/tasks/new.yml", 30, 33))
        self.assertTrue(t["outdated"])
        self.assertFalse(t["resolved"])
        self.assertIn("old task", t["hunk"])
        self.assertTrue(t["commentUrl"].endswith("#discussion_r123"))
        self.assertEqual(first["total"], 2)
        second = self.req("threads", cursor=first["next"])
        self.assertIsNone(second["next"])
        self.assertTrue(second["threads"][0]["resolved"])
        self.assertEqual(self.calls[-1][2]["variables"], dict(after="threads:1/=", first=20, owner="team", repo="demo", number=7))

    def test_large_graphql_pages_retry_smaller_reads_at_the_same_cursor(self):
        def oversized(url, body):
            if body["variables"]["first"] > 5:
                return 200, b" " * (5 * 1024 * 1024 + 1)
            return self.endpoint(url, body)
        self.route("POST", "/graphql", oversized)
        info = self.req("threads", cursor="threads:1/=")
        self.assertEqual(info["threads"][0]["id"], "T_B")
        values = [call[2]["variables"] for call in self.calls]
        self.assertEqual([v["first"] for v in values], [20, 5])
        self.assertEqual({v["after"] for v in values}, {"threads:1/="})

    def test_new_head_can_be_read_but_old_pages_are_rejected(self):
        old = self.head
        self.head = "b" * 40
        self.assertEqual(self.req("threads", revision=old)["revision"], self.head)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.req("threads", revision=old, cursor="page")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.req("threadNotes", revision=old, cursor="page")

    def test_thread_notes_are_scoped_to_the_pull_request(self):
        self.assertEqual(self.req("threadNotes", cursor="notes:1/="),
                         dict(notes=[dict(id="C2", author="Reviewer", body="More details.")], next=None))
        self.thread["pullRequest"] = {"id": "PR_elsewhere"}
        with self.assertRaisesRegex(ValueError, "does not belong"):
            self.req("threadNotes", cursor="notes:1/=")

    def test_resolve_and_reopen_use_provider_permissions_and_confirm_state(self):
        result = self.req("threadState", resolved=True)
        self.assertEqual((result["resolved"], result["resolver"], result["canReopen"]), (True, "me", True))
        self.assertFalse(self.req("threadState", resolved=False)["resolved"])
        self.assertEqual(self.mutations, [{"thread": "T_A"}] * 2)
        self.assertTrue(all(c[3] == "Bearer fixture" and c[4] is None for c in self.calls))

    def test_concurrent_teammate_resolution_is_idempotent(self):
        self.thread.update(isResolved=True, viewerCanResolve=False)
        self.assertTrue(self.req("threadState", resolved=True)["resolved"])
        self.assertFalse(self.mutations)

    def test_stale_head_permission_and_wrong_pr_block_mutations(self):
        with self.assertRaisesRegex(ValueError, "changed"):
            self.req("threadState", revision="old", resolved=True)
        self.thread["viewerCanResolve"] = False
        with self.assertRaisesRegex(ValueError, "cannot change"):
            self.req("threadState", resolved=True)
        self.thread["pullRequest"] = {"id": "PR_B"}
        with self.assertRaisesRegex(ValueError, "does not belong"):
            self.req("threadState", resolved=True)
        self.assertFalse(self.mutations)

    def test_unknown_thread_and_invalid_state_do_not_write(self):
        with self.assertRaisesRegex(ValueError, "does not belong"):
            self.req("threadState", thread="other", resolved=True)
        with self.assertRaisesRegex(ValueError, "whether to resolve"):
            self.req("threadState", resolved="true")
        self.assertFalse(self.mutations)

    def test_push_during_mutation_returns_the_head_github_confirmed(self):
        self.after_mutation = "c" * 40
        self.assertEqual(self.req("threadState", resolved=True)["revision"], self.after_mutation)
        self.assertEqual(len(self.mutations), 1)

    def test_optional_comment_field_error_keeps_confirmed_state(self):
        path = ["repository", "pullRequest", "reviewThreads", "nodes", 0, "origin", "nodes", 0, "originalCommit"]
        self.response_filter = lambda value: dict(value, errors=[{"path": path, "message": "restricted"}])
        info = self.req("threads")
        self.assertTrue(info["partial"])
        self.assertEqual(info["threads"][0]["resolved"], False)
        path[5:] = ["isResolved"]
        with self.assertRaisesRegex(ValueError, "could not complete"):
            self.req("threads")

    def test_graphql_permission_error_and_partial_results(self):
        self.response_filter = lambda value: dict(value, errors=[{"message": "restricted"}])
        with self.assertRaisesRegex(ValueError, "could not complete"):
            self.req("threads")
        with self.assertRaisesRegex(ValueError, "could not complete"):
            self.req("threadState", resolved=True)
        self.assertFalse(self.mutations)

    def test_unconfirmed_mutation_is_not_shown_as_success(self):
        def omit_thread(value):
            if "resolveReviewThread" in value["data"]:
                value["data"]["resolveReviewThread"]["thread"] = None
            return value
        self.response_filter = omit_thread
        with self.assertRaisesRegex(ValueError, "did not confirm"):
            self.req("threadState", resolved=True)
        self.assertEqual(len(self.mutations), 1)

    def test_reply_uses_thread_identity_and_checks_permission(self):
        self.assertEqual(self.req("threadReply", body="Updated the role.")["note"]["body"], "Updated the role.")
        self.thread["viewerCanReply"] = False
        with self.assertRaisesRegex(ValueError, "cannot reply"):
            self.req("threadReply", body="Another reply")
        self.assertEqual(self.mutations, [{"thread": "T_A", "body": "Updated the role."}])

    def test_file_level_and_deleted_comment_locations(self):
        self.thread.update(line=None, startLine=None, subjectType="FILE", origin={"nodes": []}, originalLine=None, originalStartLine=None)
        t = self.req("threads")["threads"][0]
        self.assertTrue(t["fileLevel"])
        self.assertIsNone(t["originalRevision"])
        self.assertEqual(t["originalPath"], self.thread["path"])

    def test_protected_original_hunk_is_withheld(self):
        origin = self.thread["origin"]["nodes"][0]
        origin.update(path=".env", diffHunk="SECRET=example-sensitive-value")
        self.assertNotIn("sensitive-value", self.req("threads")["threads"][0]["hunk"])

    def test_no_log_hunks_hide_both_sides_while_false_is_visible(self):
        origin = self.thread["origin"]["nodes"][0]
        for setting in ["true", "'yes'", "{{ protected }}"]:
            origin["diffHunk"] = "+  no_log: " + setting + "\n+  debug: {msg: private-output}"
            self.assertNotIn("private-output", self.req("threads")["threads"][0]["hunk"])
        origin["diffHunk"] = "-  no_log: false\n+  debug: {msg: visible}"
        self.assertIn("visible", self.req("threads")["threads"][0]["hunk"])

    def original_blob(self, text):
        raw = text.encode("utf-8")
        oid = sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        origin = self.thread["origin"]["nodes"][0]
        commit = origin["originalCommit"]
        commit.update(repository={"nameWithOwner": "author/fork"}, file=dict(
            path=origin["path"], mode=0o100644, oid=oid, object={"byteSize": len(raw), "isBinary": False}))
        endpoint = "/repos/author/fork/git/blobs/" + oid
        self.route("GET", endpoint, dict(sha=oid, encoding="base64", content=b64encode(raw).decode()))
        return origin["path"], endpoint

    def test_original_source_opens_the_first_commit_even_after_push(self):
        path, endpoint = self.original_blob("# reviewed\n" * 8 + "- name: Original\n  debug: {msg: earlier}\n")
        self.head = "b" * 40
        result = self.req("threadSource", path=path, originalRevision=self.original, revision="old")
        self.assertIn("earlier", result["text"])
        self.assertEqual((result["path"], result["revision"], result["startLine"], result["line"]), (path, self.original, 7, 10))
        self.assertEqual(self.calls[-1][1], endpoint)

    def test_original_source_checks_anchor_owner_and_regular_file(self):
        path, _ = self.original_blob("- debug: {msg: old}\n")
        for extra in [dict(path="elsewhere.yml"), dict(originalRevision="d" * 40)]:
            with self.assertRaisesRegex(ValueError, "location changed"):
                self.req("threadSource", **dict(dict(path=path, originalRevision=self.original), **extra))
        self.thread["diffSide"] = "LEFT"
        with self.assertRaisesRegex(ValueError, "old side"):
            self.req("threadSource", path=path, originalRevision=self.original)
        self.thread["diffSide"] = "RIGHT"
        self.thread["origin"]["nodes"][0]["originalCommit"]["file"]["mode"] = 0o120000
        with self.assertRaisesRegex(ValueError, "regular file"):
            self.req("threadSource", path=path, originalRevision=self.original)
        self.thread["pullRequest"] = {"id": "other"}
        with self.assertRaisesRegex(ValueError, "does not belong"):
            self.req("threadSource", path=path, originalRevision=self.original)
        self.assertFalse(any(c[0] == "GET" for c in self.calls))

    def test_original_binary_large_and_protected_paths(self):
        path, _ = self.original_blob("- debug: {msg: old}\n")
        meta = self.thread["origin"]["nodes"][0]["originalCommit"]["file"]["object"]
        for size, binary in [(15, True), (2 * 1024 * 1024 + 1, False)]:
            meta.update(byteSize=size, isBinary=binary)
            with self.assertRaisesRegex(ValueError, "binary, too large"):
                self.req("threadSource", path=path, originalRevision=self.original)
        for name in [".env", "../vars.yml", "roles/vault.yml"]:
            with self.assertRaisesRegex(ValueError, "protected or invalid"):
                self.req("threadSource", path=name, originalRevision=self.original)
        self.assertFalse(any(c[0] == "GET" for c in self.calls))

    def test_original_range_must_exist_in_the_verified_file(self):
        path, _ = self.original_blob("# short source\n")
        with self.assertRaisesRegex(ValueError, "outside the verified file"):
            self.req("threadSource", path=path, originalRevision=self.original)

    def test_original_blob_integrity_and_no_log_mask(self):
        self.thread.update(originalStartLine=1, originalLine=4)
        path, endpoint = self.original_blob("- name: Hidden detail\n  no_log: true\n  debug: {msg: private-output}\n- debug: {msg: okay}\n")
        result = self.req("threadSource", path=path, originalRevision=self.original)
        self.assertNotIn("private-output", result["text"])
        self.assertIn("okay", result["text"])
        self.route("GET", endpoint, dict(encoding="base64", content=b64encode(b"wrong blob").decode()))
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.req("threadSource", path=path, originalRevision=self.original)

    def test_enterprise_under_a_subpath_keeps_host_and_token(self):
        self.connection["base"] += "/company/api/v3"
        self.route("POST", "/company/api/graphql", self.endpoint)
        self.req("threads")
        self.assertEqual(self.calls[-1][1], "/company/api/graphql")
        self.assertEqual(self.calls[-1][3], "Bearer fixture")

    def test_invalid_cursor_never_reaches_service(self):
        for cursor in ["\rsecond", "", "x" * 3000]:
            with self.assertRaisesRegex(ValueError, "cursor"):
                self.req("threads", cursor=cursor)
        self.assertFalse(self.calls)

    def test_rest_fallback_preserves_grouping_and_replies_without_state(self):
        self.route("GET", "/repos/team/demo/pulls/7/comments", [
            {"id": 12, "path": "tasks.yml", "original_line": 8, "body": "Original"},
            {"id": 13, "in_reply_to_id": 12, "body": "Reply"}])
        response = self.req("legacyThreads")
        self.assertEqual([(t["id"], len(t["notes"])) for t in response["threads"]], [(12, 2)])
        self.assertNotIn("resolved", response["threads"][0])


if __name__ == "__main__":
    unittest.main()
