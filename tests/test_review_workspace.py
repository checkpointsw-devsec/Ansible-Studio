from base64 import b64encode
from hashlib import sha1
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from studio.integrations.review_workspace import ProviderTree
from studio.server import Studio
from test_remote_services import ServiceFixture


HEAD = "a" * 40
NEXT = "d" * 40
TREE = "b" * 40
PLAY = "- hosts: all\n  tasks:\n    - import_tasks: tasks/check.yml\n"
TASK = "- name: Inspect shared port\n  debug:\n    msg: '{{ missing_port }}'\n- template:\n    src: ../templates/site.j2\n    dest: /tmp/site\n"


def oid(raw):
    return sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


class ReviewWorkspaceTests(ServiceFixture):
    def setUp(self):
        super().setUp()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "site.yml").write_text("local draft on disk", encoding="utf-8")
        self.studio = Studio(self.folder)

    def prepare(self, service, head=HEAD, content=None):
        gitlab = service == "gitlab"
        target = "/api/v4/projects/team%2Fstudio" if gitlab else "/repos/team/studio"
        root = "/api/v4/projects/42" if gitlab else "/repos/author/fork"
        mr = target + ("/merge_requests/7" if gitlab else "/pulls/7")
        detail = dict(diff_refs={"head_sha": head}, source_project_id=42) if gitlab else dict(
            head=dict(sha=head, repo={"full_name": "author/fork"}))
        self.route("GET", mr, detail)
        sources = {"site.yml": PLAY, "tasks/check.yml": TASK, "templates/site.j2": "{{ missing_port }}\n",
                   "README.md": "complete unchanged documentation\n", ".env": "NEVER",
                   "protected.yml": "api_token: hard-coded-credential\n",
                   "binary.dat": b"\x00\xff", ".github/workflows/check.yml": "name: workflow\n"}
        sources.update(content or {})
        rows, blobs = [], {}
        for path, text in sources.items():
            raw = text if isinstance(text, bytes) else text.encode()
            digest = oid(raw)
            rows.append(dict(path=path, type="blob", mode="100644", sha=digest, id=digest, size=len(raw)))
            endpoint = root + ("/repository/blobs/" if gitlab else "/git/blobs/") + digest
            blobs[path] = endpoint
            self.route("GET", endpoint, dict(encoding="base64", content=b64encode(raw).decode(), sha=digest))
        rows.append(dict(path="linked.yml", type="blob", mode="120000", id=HEAD, sha=HEAD))
        if gitlab:
            self.route("GET", root + "/repository/tree", rows)
        else:
            self.route("GET", root + "/git/commits/" + head, dict(sha=head, tree={"sha": TREE}))
            self.route("GET", root + "/git/trees/" + TREE, dict(sha=TREE, tree=rows))
        return mr, blobs

    def request(self, operation, **kwargs):
        return self.studio.handle("remote-review", dict(connection=self.connection, operation=operation, **kwargs))

    def open(self, service="github", **kwargs):
        return self.request("open", service=service, project="team/studio", number=7, revision=HEAD, **kwargs)

    def exercise(self, service):
        self.prepare(service)
        first = self.open(service)
        self.assertIn("site.yml", first["index"]["playbooks"])
        self.assertIn(("site.yml", "tasks/check.yml"), [(e["source"], e.get("target")) for e in first["index"]["links"]])
        self.assertTrue(any(f["path"] == "tasks/check.yml" and f["line"] == 3 and "missing_port" in f["message"]
                            for f in first["index"]["problems"]))
        self.assertIn(".github/workflows/check.yml", first["files"])
        self.assertNotIn(".env", first["files"])
        self.assertNotIn("linked.yml", first["files"])
        read = lambda path: self.request("source", id=first["id"], path=path)
        self.assertIn("complete unchanged", read("README.md")["text"])
        self.assertEqual(read("templates/site.j2")["revision"], HEAD)
        with self.assertRaisesRegex(ValueError, "Protected"):
            read("protected.yml")
        with self.assertRaisesRegex(ValueError, "Binary"):
            read("binary.dat")
        self.prepare(service, NEXT, {"tasks/check.yml": "- debug: {msg: updated}\n"})
        status = self.request("status", id=first["id"])
        self.assertEqual(status, dict(revision=HEAD, current=NEXT, changed=True))
        with self.assertRaisesRegex(FileExistsError, NEXT):
            self.open(service)
        second = self.request("open", service=service, project="team/studio", number=7, revision=NEXT)
        self.assertIn("updated", self.request("source", id=second["id"], path="tasks/check.yml")["text"])
        self.routes.clear()
        self.assertEqual(read("tasks/check.yml")["text"], TASK)
        self.assertEqual(read("README.md")["text"], "complete unchanged documentation\n")
        self.assertTrue(all(call[0] == "GET" for call in self.calls))
        self.assertEqual(list(self.folder.iterdir()), [self.folder / "site.yml"])
        self.assertEqual((self.folder / "site.yml").read_text(), "local draft on disk")

    def test_github_fork_head_and_unchanged_files(self):
        self.exercise("github")

    def test_gitlab_fork_head_and_unchanged_files(self):
        self.exercise("gitlab")

    def test_full_source_survives_patch_cutoff_bom_crlf_and_unicode(self):
        full = "\ufeff" + ("# a retained review line · α\r\n" * 10000) + "final line\r\n"
        for name in ("github", "gitlab"):
            with self.subTest(service=name):
                self.prepare(name, content={"large.py": full})
                view = self.open(name)
                content = self.request("source", id=view["id"], path="large.py")
                self.assertEqual(content["text"], full)
                self.assertGreater(len(content["text"]), 160000)

    def test_wrong_blob_id_and_oversized_file_are_withheld(self):
        _, blobs = self.prepare("github")
        self.route("GET", blobs["README.md"], dict(sha=NEXT, encoding="base64", content=""))
        view = self.open()
        with self.assertRaisesRegex(ValueError, "differs from"):
            self.request("source", id=view["id"], path="README.md")
        endpoint = "/repos/author/fork/git/trees/" + TREE
        rows = self.routes["GET", endpoint][1]["tree"]
        next(r for r in rows if r["path"] == "README.md")["size"] = 2 * 1024 * 1024 + 1
        view = self.open()
        before = len(self.calls)
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.request("source", id=view["id"], path="README.md")
        self.assertEqual(len(self.calls), before)

    def test_include_of_a_link_is_reported_as_protected(self):
        self.prepare("github", content={"site.yml": PLAY.replace("tasks/check.yml", "linked.yml")})
        view = self.open()
        edge = next(link for link in view["index"]["links"] if link["label"] == "linked.yml")
        self.assertEqual(edge["status"], "protected or unsupported")
        self.assertNotIn("target", edge)
        self.assertFalse(any("Missing tasks file" in f["message"] for f in view["index"]["problems"]))

    def test_bad_blob_wrong_connection_and_retry(self):
        _, blobs = self.prepare("github")
        original = self.routes["GET", blobs["tasks/check.yml"]]
        self.route("GET", blobs["tasks/check.yml"], {}, 503)
        view = self.open()
        self.assertTrue(view["partialScan"])
        self.routes["GET", blobs["tasks/check.yml"]] = original
        self.assertEqual(self.request("source", id=view["id"], path="tasks/check.yml")["text"], TASK)
        for connection in [dict(self.connection, token="other"), dict(self.connection, base="https://example.org")]:
            with self.assertRaisesRegex(ValueError, "Reconnect"):
                self.studio.handle("remote-review", dict(operation="source", id=view["id"], path="README.md", connection=connection))
        with self.assertRaisesRegex(ValueError, "Reconnect"):
            self.studio.handle("remote-review", dict(operation="source", id=view["id"], path="site.yml",
                                                   connection=dict(self.connection, token="other")))
        self.route("GET", blobs["README.md"], dict(encoding="base64", content=b64encode(b"tampered").decode()))
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.request("source", id=view["id"], path="README.md")

    def test_enterprise_and_self_managed_base_paths(self):
        base = self.connection["base"]
        for service, prefix in (("github", "/enterprise/api/v3"), ("gitlab", "/gitlab")):
            with self.subTest(service=service):
                self.prepare(service)
                for (method, path), result in list(self.routes.items()):
                    if path.startswith(("/repos/", "/api/")):
                        self.routes[method, prefix + path] = result
                self.connection["base"] = base + prefix
                before = len(self.calls)
                view = self.open(service)
                self.assertEqual(self.request("source", id=view["id"], path="README.md")["revision"], HEAD)
                calls = self.calls[before:]
                self.assertTrue(all(call[1].startswith(prefix + "/") for call in calls))
                self.assertTrue(all((call[3] == "Bearer fixture" if service == "github" else call[4] == "fixture") for call in calls))

    def test_gitlab_push_while_diff_refs_are_updating(self):
        mr, _ = self.prepare("gitlab")
        first = self.open("gitlab")
        self.route("GET", mr, dict(sha=NEXT, diff_refs={"head_sha": HEAD}, source_project_id=42))
        self.assertEqual(self.request("status", id=first["id"])["current"], NEXT)
        with self.assertRaisesRegex(FileExistsError, NEXT):
            self.open("gitlab")

    def test_gitlab_pages_are_pinned_to_same_revision(self):
        tree = ProviderTree("gitlab", self.connection, "team/studio")
        seen = []
        def page(path, query):
            seen.append((path, query))
            if query["page"] == 1:
                return [{"path": str(i)} for i in range(100)]
            return [{"path": "last.yml"}]
        with patch.object(tree.client, "request", side_effect=page):
            rows, partial = tree.tree("api/v4/projects/42", HEAD)
        self.assertFalse(partial)
        self.assertEqual(rows[-1]["path"], "last.yml")
        self.assertEqual([(q["ref"], q["page"]) for _, q in seen], [(HEAD, 1), (HEAD, 2)])

    def test_partial_tree_does_not_report_absent_file_as_confirmed_missing(self):
        self.prepare("github")
        path = "/repos/author/fork/git/trees/" + TREE
        rows = [r for r in self.routes["GET", path][1]["tree"] if r["path"] == "site.yml"]
        with patch.object(ProviderTree, "tree", return_value=(rows, True)):
            view = self.open()
        self.assertTrue(view["partialTree"])
        link = next(e for e in view["index"]["links"] if e["label"] == "tasks/check.yml")
        self.assertEqual(link["status"], "unverified in partial tree")
        self.assertFalse(any("Missing tasks file" in p["message"] for p in view["index"]["problems"]))

    def test_github_truncated_tree_walks_exact_subtrees(self):
        provider = ProviderTree("github", self.connection, "team/studio")
        child = "c" * 40
        root = "repos/author/fork/git/"
        tree = root + "trees/" + TREE
        def respond(path, query=None):
            if path == root + "commits/" + HEAD:
                return dict(sha=HEAD, tree={"sha": TREE})
            if path == tree and query:
                return dict(sha=TREE, truncated=True)
            if path == tree:
                return dict(sha=TREE, tree=[dict(path="tasks", type="tree", sha=child)])
            self.assertEqual(path, root + "trees/" + child)
            return dict(sha=child, tree=[dict(path="nested.yml", type="blob", sha=HEAD)])
        with patch.object(provider.client, "request", side_effect=respond):
            rows, partial = provider.tree("repos/author/fork", HEAD)
        self.assertFalse(partial)
        self.assertEqual(rows[-1]["path"], "tasks/nested.yml")

    def test_duplicate_blobs_get_one_download_and_count_each_parse(self):
        _, blobs = self.prepare("github", content={f"duplicates/copy{i}.yml": PLAY for i in range(20)})
        with patch("studio.integrations.review_workspace._MAX_BYTES", len(PLAY.encode()) * 4):
            snapshot = self.open()
        self.assertTrue(snapshot["partialScan"])
        self.assertLessEqual(len(snapshot["index"]["files"]), 4)
        self.assertEqual(sum(call[1] == blobs["site.yml"] for call in self.calls), 1)
        self.assertTrue(any(e.get("target") == "tasks/check.yml" for e in snapshot["index"]["links"]))
        # Files outside the initial scan still open at the same blob.
        self.assertEqual(self.request("source", id=snapshot["id"], path="duplicates/copy19.yml")["text"], PLAY)

    def test_rate_limit_stops_new_batches_and_keeps_paths_browsable(self):
        _, blobs = self.prepare("github", content={f"more/{i}.yml": f"key: {i}\n" for i in range(10)})
        original = self.routes["GET", blobs["tasks/check.yml"]]
        self.route("GET", blobs["tasks/check.yml"], {}, 429)
        view = self.open(focusPath="tasks/check.yml")
        self.assertTrue(view["partialScan"])
        self.assertLessEqual(len([c for c in self.calls if "/blobs/" in c[1]]), 4)
        self.assertTrue(any("Provider paused" in item["reason"] for item in view["index"]["excluded"]))
        self.routes["GET", blobs["tasks/check.yml"]] = original
        self.assertEqual(self.request("source", id=view["id"], path="more/9.yml")["text"], "key: 9\n")

    def test_file_selected_from_patch_is_included_first_on_limited_connection(self):
        self.prepare("github")
        with patch("studio.integrations.review_workspace._MAX_SCAN_FILES", 1):
            snapshot = self.open(focusPath="tasks/check.yml")
        self.assertIn("tasks/check.yml", snapshot["index"]["files"])
        self.assertTrue(snapshot["partialScan"])

    def test_changed_tree_id_rejected(self):
        self.prepare("github")
        self.route("GET", "/repos/author/fork/git/trees/" + TREE, dict(sha=NEXT, tree=[]))
        with self.assertRaisesRegex(ValueError, "different reviewed tree"):
            self.open()

    def test_limits_and_expired_snapshots(self):
        self.prepare("github")
        with patch("studio.integrations.review_workspace._MAX_SCAN_FILES", 1), patch("studio.integrations.review_workspace._MAX_SNAPSHOTS", 1):
            first = self.open()
            self.assertTrue(first["partialScan"])
            self.assertEqual(self.request("source", id=first["id"], path="tasks/check.yml")["text"], TASK)
            self.open()
            with self.assertRaisesRegex(ValueError, "expired"):
                self.request("source", id=first["id"], path="site.yml")
