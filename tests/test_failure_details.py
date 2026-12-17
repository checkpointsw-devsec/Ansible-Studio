import json
import unittest

from studio.integrations.awx_tools import awx_request
from studio.execution.failure_details import Redactor, STDERR_LIMIT, STDERR_LINES, failure_details, protected_result
from test_remote_services import ServiceFixture


class DiagnosticsTests(unittest.TestCase):
    def details(self, data, *inputs):
        return failure_details(data, Redactor(data, *inputs))

    def test_selects_only_module_message_rc_and_stderr(self):
        data = dict(msg="could not read settings", rc="0", stderr_lines=["first", "last"],
                    stdout="private stdout", invocation={"module_args": {"other": "private invocation"}},
                    exception="private traceback")
        self.assertEqual(self.details(data), dict(message=data["msg"], rc=0, stderr="first\nlast"))
        self.assertNotIn("rc", self.details(dict(rc=True)))
        self.assertNotIn("rc", self.details(dict(rc="token-value")))
        self.assertEqual(self.details(dict(rc="3221225477"))["rc"],3221225477)
        self.assertEqual(self.details(dict(rc=-1, module_stderr="ssh unavailable"))["rc"], -1)

    def test_limits_keep_final_complete_lines_and_signal_clipping(self):
        result = self.details(dict(msg="M" * 8000, stderr="\n".join(f"{n}: line" for n in range(90))))
        self.assertTrue(result["messageTruncated"])
        self.assertTrue(result["stderrTruncated"])
        self.assertEqual(len(result["message"]), 2000)
        self.assertEqual(len(result["stderr"].splitlines()), STDERR_LINES)
        self.assertTrue(result["stderr"].endswith("89: line"))
        long = self.details(dict(stderr="Q" * 120000 + "\nlast error"))
        self.assertEqual(long["stderr"], "last error")
        self.assertLessEqual(len(long["stderr"]), STDERR_LIMIT)

    def test_redacts_sensitive_values_in_headers_flags_urls_and_plain_messages(self):
        data = dict(msg="Refused on https://alice:p4ss@example.invalid/store",
                    stderr="\n".join(["API_KEY='two words'", "Authorization: Bearer secret-token",
                                      "bad --password 'private space'", "X failed for inline-value",
                                      "API credential Bearer abc1234", "end: permission denied"]),
                    invocation={"module_args": {"headers": {"X-Key": "inline-value"}}})
        out = self.details(data)
        for marker in ["p4ss", "two words", "secret-token", "private space", "inline-value", "abc1234"]:
            self.assertNotIn(marker, json.dumps(out))
        self.assertIn("permission denied", out["stderr"])
        self.assertIn("example.invalid/store", out["message"])
        self.assertNotIn("plain-private", json.dumps(self.details(dict(msg="plain-private failed"), {"db_password":"plain-private"})))

    def test_numeric_and_braced_credentials_and_tagged_return_code(self):
        class TaggedInt(int):
            pass
        result = self.details(dict(msg="bad value 970053 or lit{{eral}}", rc=TaggedInt(2)),
                              {"credential_pin":970053, "access_token":"lit{{eral}}"})
        self.assertNotIn("970053",result["message"])
        self.assertNotIn("lit{{eral}}",result["message"])
        self.assertEqual(result["rc"],2)

    def test_censored_nested_result_hides_all_fields_and_its_parent(self):
        for hidden in [dict(_ansible_no_log=True), dict(censored="hidden detail"), dict(no_log="yes"),
                       dict(results=[dict(results=[dict(censored="hidden detail")])])]:
            result = dict(msg="hidden detail", stderr="hidden detail", rc=9, **hidden)
            self.assertTrue(protected_result(result))
            self.assertEqual(self.details(result), {})
        self.assertFalse(protected_result(dict(no_log="false")))
        self.assertTrue(protected_result({'msg':"The output has been hidden because no_log is set"}))

    def test_aggregate_loop_failures_only_return_numbered_examples(self):
        data = dict(msg="One or more items failed", results=[
            dict(failed=False, msg="private successful output"),
            *[dict(failed=True, item="private loop item", rc=i, stderr=f"error {i}") for i in range(8)]])
        out = self.details(data)
        self.assertEqual(out["failedItems"], 8)
        self.assertEqual([x["index"] for x in out["items"]], [2,3,4,5])
        self.assertNotIn("private", json.dumps(out))
        self.assertNotIn("item", out["items"][0])

    def test_structured_messages_keep_safe_fields_and_withhold_whole_secret_blocks(self):
        row = self.details(dict(msg={"error":"bad port", "api_key":"never", "reason":"retry after 3s"}))
        safe = json.loads(row["message"])
        self.assertEqual(safe, {"error":"bad port", "api_key":"[protected]", "reason":"retry after 3s"})
        lines = ["-----BEGIN OPENSSH PRIVATE KEY-----"] + ["private-bytes"] * 100
        self.assertEqual(self.details(dict(stderr_lines=lines))["stderr"], "[protected]")
        big = ["private-bytes"] * 20001
        self.assertEqual(self.details(dict(stderr_lines=big))["stderr"], "[Oversized output omitted]")

    def test_vault_key_multiline_secret_and_control_sequences(self):
        for value in ["-----BEGIN RSA PRIVATE KEY-----\nprivate bytes", "$ANSIBLE_VAULT;1.1\nprivate bytes",
                      "db_password: |\n  private bytes\nstack line"]:
            self.assertEqual(self.details(dict(stderr=value))["stderr"], "[protected]")
        for secret in ['password: "part one\npart two"', "token: 'part one\npart two'", "key data\n-----END PRIVATE KEY-----"]:
            self.assertEqual(self.details(dict(stderr=secret))["stderr"], "[protected]")
        out = self.details(dict(stderr="\x1b[31mservice failed\x1b[0m\x00"))
        self.assertEqual(out["stderr"], "service failed")


class AWXFailureTests(ServiceFixture):
    def test_failure_detail_is_bound_to_the_job_and_redacted_on_fetch(self):
        data = dict(id=83, job=12, event="runner_on_failed", event_data=dict(task="secret task", res={"censored":"private"}))
        self.route("GET", "/api/v2/job_events/83/", data)
        details = awx_request(dict(connection=self.connection,operation="job-event",id=12,event=83))
        self.assertTrue(details["protected"])
        self.assertNotIn("secret task",json.dumps(details))
        self.assertNotIn("failure",details)
        with self.assertRaisesRegex(ValueError,"does not belong"):
            awx_request(dict(connection=self.connection,operation="job-event",id=13,event=83))

    def test_awx_job_failure_fields_no_log_and_legacy_events(self):
        self.route("GET", "/api/v2/jobs/12/", dict(id=12,status="failed",scm_revision="reviewed"))
        rows = []
        def add(kind, result, **extra):
            data = dict(task="Apply config", task_path="/runner/project/tasks/shared.yml:12", host="web", res=result)
            rows.append(dict(id=len(rows)+1,event="runner_on_"+kind,event_data=dict(data, **extra)))
        add("failed", dict(msg="checksum mismatch", rc=23, stderr="line one\nlast failure\nAuthorization: Bearer do-not-print",
                           stdout="private stdout", invocation={"module_args":{"password":"private argument"}}))
        add("failed", dict(msg="private-no-log", rc=66, stderr="private-no-log"), no_log=True, task="private-no-log")
        add("failed", dict(msg="private-aggregate", results=[dict(censored="private-aggregate")]), task="private-aggregate")
        add("unreachable", dict(msg="SSH unavailable"))
        add("failed", dict(rc=0, stderr_lines=["ignored error"]), ignore_errors=True)
        add("ok", dict(msg="private successful output", stdout="private stdout"))
        rows.append(dict(id=80, event="runner_item_on_failed", event_data=dict(task="Loop task", res=dict(rc=3,stderr="loop error"))))
        self.route("GET", "/api/v2/jobs/12/job_events/", dict(results=rows))
        response=awx_request(dict(connection=self.connection,operation="job",id=12))
        events=response["events"]
        self.assertEqual(events[0]["failure"]["message"],"checksum mismatch")
        self.assertEqual(events[0]["failure"]["rc"],23)
        self.assertIn("last failure",events[0]["failure"]["stderr"])
        self.assertEqual((events[0]["path"],events[0]["line"]),("tasks/shared.yml",12))
        self.assertTrue(all(e["protected"] and "failure" not in e for e in events[1:3]))
        self.assertEqual(events[3]["failure"],{"message":"SSH unavailable"})
        self.assertEqual(events[4]["outcome"],"ignored")
        self.assertEqual(events[4]["failure"]["rc"],0)
        self.assertNotIn("failure",events[5])
        self.assertEqual((events[6]["outcome"],events[6]["failure"]["rc"]),("item_on_failed",3))
        for private in ["private stdout","private argument","do-not-print","private-no-log","private-aggregate","private successful output"]:
            self.assertNotIn(private,json.dumps(response))
