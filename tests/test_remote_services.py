from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest
from urllib.parse import urlsplit

from studio.integrations.awx_tools import awx_request
from studio.integrations.gitlab_review import gitlab_request
from studio.integrations.github_review import github_request
from studio.integrations.remote_api import Remote, service_base


class ServiceFixture(unittest.TestCase):
    def setUp(self):
        self.routes = {}
        self.calls = []
        routes, calls = self.routes, self.calls

        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def handle_request(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                path = urlsplit(self.path).path
                body = json.loads(raw) if raw else None
                calls.append(
                    (
                        self.command,
                        path,
                        body,
                        self.headers.get("Authorization"),
                        self.headers.get("PRIVATE-TOKEN"),
                    )
                )
                code, result = routes.get((self.command, path), (404, {}))
                if callable(result):
                    code, result = result(urlsplit(self.path), body)
                payload = result if isinstance(result, bytes) else json.dumps(result).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = handle_request

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
        worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.connection = {"base": "http://127.0.0.1:" + str(self.server.server_port), "token": "fixture"}

    def route(self, method, path, result, status=200):
        self.routes[method, path] = (status, result)


class GitHubTests(ServiceFixture):
    def test_head_checks_reviews_and_line_comments(self):
        repo = "/repos/team/studio"
        pr = repo + "/pulls/7"
        self.route(
            "GET", pr, {"title": "Update", "head": {"sha": "abc", "ref": "feature"}, "base": {"ref": "main"}}
        )
        self.route("GET", pr + "/files", [{"filename": "site.yml", "patch": "@@ -1 +1 @@\n-old\n+new\n"}])
        self.route("GET", pr + "/comments", [])
        self.route("GET", pr + "/reviews", [])
        self.route(
            "GET",
            repo + "/commits/abc/check-runs",
            {
                "check_runs": [
                    {
                        "id": 9,
                        "name": "lint",
                        "conclusion": "failure",
                        "head_sha": "abc",
                        "app": {"id": 12},
                        "details_url": "https://github.com/team/studio/actions/runs/8/job/9",
                    }
                ]
            },
        )
        self.route("GET", repo + "/commits/abc/status", {"statuses": []})
        self.route(
            "GET",
            repo + "/check-runs/9/annotations",
            [{"path": "tests/studio/port/verify.yml", "start_line": 6, "annotation_level": "failure"}],
        )
        self.route(
            "GET",
            repo + "/rules/branches/main",
            [
                {
                    "type": "required_status_checks",
                    "parameters": {"required_status_checks": [{"context": "lint", "integration_id": 12}]},
                }
            ],
        )
        self.route("POST", repo + "/pulls", {"number": 7})
        for dest in ("/comments", "/requested_reviewers", "/reviews", "/comments/23/replies"):
            self.route("POST", pr + dest, {})

        def req(op, **kw):
            return github_request(
                dict(connection=self.connection, project="team/studio", number=7, operation=op, **kw)
            )

        self.assertEqual(req("create", title="Review", base="main", head="feature")["number"], 7)
        info = req("detail")
        self.assertTrue(info["checks"][0]["required"])
        self.assertEqual(info["checks"][0]["revision"], "abc")
        self.assertIn("/job/9", info["checks"][0]["url"])
        self.assertEqual(req("annotations", id=info["checks"][0]["id"])["items"][0]["start_line"], 6)
        args = dict(path="site.yml", side="old", line=1, body="Review fixture.")
        with self.assertRaisesRegex(ValueError, "changed"):
            req("comment", revision="outdated", **args)
        req("comment", revision="abc", **args)
        self.assertEqual(self.calls[-1][2]["side"], "LEFT")
        req("reviewers", reviewers=["developer"])
        self.assertEqual(self.calls[-1][2], {"reviewers": ["developer"]})
        req("reply", thread=23, body="Fixed.")
        req("review", revision="abc", event="REQUEST_CHANGES", body="Please update.")
        self.assertEqual(self.calls[-1][2]["commit_id"], "abc")


class GitLabTests(ServiceFixture):
    def test_merge_request_diff_discussion_and_job_trace(self):
        project = "/api/v4/projects/team%2Fstudio"
        mr = project + "/merge_requests/3"
        refs = {"base_sha": "base", "start_sha": "start", "head_sha": "head"}
        self.route("GET", mr, {"iid": 3, "title": "Edit task", "diff_refs": refs})
        self.route(
            "GET",
            mr + "/diffs",
            [{"old_path": "old.yml", "new_path": "new.yml", "diff": "@@ -1 +1 @@\n-old\n+new\n"}],
        )
        self.route(
            "GET",
            mr + "/discussions",
            [{"id": "abc", "notes": [{"id": 7, "body": "Review", "resolvable": True}]}],
        )
        self.route("GET", mr + "/pipelines", [{"id": 5, "sha": "head", "status": "failed"}])
        self.route("POST", mr + "/discussions", {})
        self.route("POST", mr + "/discussions/abc/notes", {})
        self.route("PUT", mr + "/discussions/abc", {})
        self.route("GET", project + "/pipelines/5/jobs", [{"id": 8, "name": "lint", "status": "failed"}])
        self.route(
            "GET",
            project + "/jobs/8/trace",
            b"lint fixture trace\nSTUDIO_ASSERT tests/studio/port/verify.yml",
        )
        self.route("POST", project + "/merge_requests", {"iid": 3, "web_url": "https://sample.invalid/mr/3"})

        def req(op, **kw):
            return gitlab_request(
                dict(connection=self.connection, project="team/studio", number=3, operation=op, **kw)
            )

        self.assertEqual(req("create", title="Review", head="feature", base="main")["number"], 3)
        info = req("detail")
        self.assertEqual(info["pipelines"][0]["sha"], "head")
        self.assertEqual(info["files"][0]["oldPath"], "old.yml")
        args = dict(path="new.yml", oldPath="old.yml", side="new", line=1, body="Review fixture")
        with self.assertRaisesRegex(ValueError, "changed"):
            req("comment", revision="old", **args)
        req("comment", revision="head", **args)
        self.assertEqual(self.calls[-1][2]["position"]["new_line"], 1)
        self.assertEqual(self.calls[-1][2]["position"]["start_sha"], "start")
        req("reply", thread="abc", body="Thanks")
        req("resolve", thread="abc", resolved=True)
        self.assertEqual(req("jobs", id=5)["items"][0]["status"], "failed")
        trace = req("trace", id=8)
        self.assertIn("lint fixture trace", trace["text"])
        self.assertEqual(trace["assertions"], ["tests/studio/port/verify.yml"])
        self.assertTrue(all(call[4] == "fixture" for call in self.calls))


class AwxTests(ServiceFixture):
    def test_workflow_nodes_edges_and_child_resource_types(self):
        base = "/api/v2"
        self.route(
            "GET", base + "/workflow_jobs/", {"results": [{"id": 7, "name": "Release", "status": "failed"}]}
        )
        self.route(
            "GET",
            base + "/workflow_jobs/7/",
            {"id": 7, "name": "Release", "status": "failed", "inventory": 3},
        )
        self.route(
            "GET",
            base + "/workflow_jobs/7/workflow_nodes/",
            {
                "next": "/next",
                "results": [
                    {
                        "id": 1,
                        "identifier": "first",
                        "job": 8,
                        "failure_nodes": [3],
                        "success_nodes": [2],
                        "summary_fields": {
                            "unified_job_template": {"name": "Deploy"},
                            "job": {"type": "job", "status": "failed"},
                        },
                    },
                    {
                        "id": 2,
                        "do_not_run": True,
                        "summary_fields": {"unified_job_template": {"name": "Promote"}},
                    },
                    {
                        "id": 3,
                        "job": 9,
                        "related": {"job": "/api/v2/workflow_jobs/9/"},
                        "summary_fields": {"job": {"status": "successful"}},
                    },
                    {
                        "id": 4,
                        "job": 10,
                        "summary_fields": {"job": {"type": "project_update", "status": "successful"}},
                    },
                ],
            },
        )
        self.route(
            "GET", base + "/project_updates/10/", {"id": 10, "status": "successful", "scm_revision": "actual"}
        )
        self.route("GET", base + "/inventories/3/", {"id": 3, "name": "Lab", "total_hosts": 1})

        def req(operation, **kw):
            return awx_request(dict(connection=self.connection, operation=operation, **kw))

        self.assertEqual(req("workflows")["items"][0]["id"], 7)
        info = req("workflow", id=7)
        self.assertTrue(info["next"])
        self.assertEqual(
            [n["status"] for n in info["nodes"]], ["failed", "skipped", "successful", "successful"]
        )
        self.assertEqual(info["nodes"][0]["edges"]["On failure"], [3])
        self.assertEqual(info["nodes"][2]["type"], "workflow_job")
        self.assertEqual(req("workflow-child", id=10, type="project_update")["revision"], "actual")
        self.assertEqual(req("inventory", id=3)["name"], "Lab")
        with self.assertRaises(ValueError):
            req("workflow-child", id=10, type="../../unexpected")

    def test_readonly_template_exposes_metadata_without_launching(self):
        path = "/api/v2/job_templates/4/"
        self.route(
            "GET",
            path,
            {"id": 4, "name": "Read only", "summary_fields": {"user_capabilities": {"start": False}}},
        )
        request = dict(connection=self.connection, id=4)
        self.assertFalse(awx_request(dict(request, operation="template"))["canLaunch"])
        with self.assertRaisesRegex(ValueError, "read-only"):
            awx_request(dict(request, operation="launch"))
        self.assertEqual([c[1] for c in self.calls], [path, path])
        self.route("GET", path, {"id": 4, "name": "Execute only", "project": 3,
                                 "summary_fields": {"project": {"name": "Restricted repository"}}})
        self.route("GET", path + "launch/", {})
        self.route("GET", "/api/v2/projects/3/", {}, 403)
        self.route("POST", path + "launch/", {"job": 5})
        info = awx_request(dict(request, operation="template"))
        self.assertTrue(info["canLaunch"])
        self.assertFalse(info["project"]["canSync"])
        self.assertEqual(awx_request(dict(request, operation="launch"))["id"], 5)

    def test_survey_sync_launch_and_private_job_events(self):
        base = "/api/v2"
        self.route(
            "GET",
            base + "/job_templates/1/",
            {
                "id": 1,
                "name": "Deploy",
                "project": 2,
                "survey_enabled": True,
                "ask_limit_on_launch": True,
                "summary_fields": {"inventory": {"name": "Lab"}},
            },
        )
        self.route("GET", base + "/job_templates/1/launch/", {"passwords_needed_to_start": []})
        self.route(
            "GET",
            base + "/job_templates/1/survey_spec/",
            {
                "spec": [
                    {"variable": "tier", "type": "text"},
                    {"variable": "key", "type": "password", "default": "hidden-marker"},
                ]
            },
        )
        self.route(
            "GET",
            base + "/projects/2/",
            {
                "id": 2,
                "name": "Source",
                "scm_url": "git@sample.invalid:team/repo.git",
                "scm_revision": "old",
                "scm_type": "git",
            },
        )
        self.route("POST", base + "/projects/2/update/", {"project_update": 6})
        self.route("POST", base + "/job_templates/1/launch/", {"job": 7})
        self.route("GET", base + "/jobs/7/", {"id": 7, "status": "failed", "scm_revision": "actual"})
        self.route(
            "GET",
            base + "/jobs/7/job_events/",
            {
                "results": [
                    {
                        "event": "runner_on_failed",
                        "event_data": {
                            "host": "localhost",
                            "task": "hidden-marker",
                            "task_path": "/runner/project/site.yml:8",
                            "res": {"censored": "hidden-marker"},
                        },
                    }
                ]
            },
        )

        def req(op, id, **rest):
            return awx_request(dict(connection=self.connection, operation=op, id=id, **rest))

        info = req("template", 1)
        self.assertNotIn("hidden-marker", json.dumps(info))
        self.assertEqual(info["project"]["repository"], "sample.invalid/team/repo")
        self.assertEqual(req("sync", 2)["id"], 6)
        self.assertEqual(req("launch", 1, inputs={"limit": "web", "extra_vars": {"tier": "test"}})["id"], 7)
        with self.assertRaises(ValueError):
            req("launch", 1, inputs={"inventory": 54})
        result = req("job", 7)
        self.assertEqual(result["revision"], "actual")
        self.assertEqual((result["events"][0]["path"], result["events"][0]["line"]), ("site.yml", 8))
        self.assertNotIn("hidden-marker", json.dumps(result))
        self.assertTrue(all(call[3] == "Bearer fixture" for call in self.calls))

    def test_secure_origin_and_errors(self):
        for url in ("http://example.org", "https://u:p@example.org/", "file:///tmp/no"):
            with self.assertRaises(ValueError):
                service_base(url)
        with self.assertRaisesRegex(ValueError, "404"):
            Remote(self.connection, "awx").request("api/v2/absent/")
