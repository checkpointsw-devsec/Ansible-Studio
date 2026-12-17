from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from studio.server import ProjectSessions, Studio
from studio.project.source_search import PAGE_LINES, SourceSearch


class SourceSearchTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.search = SourceSearch()

    def put(self, name, text):
        target = self.root/name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))

    def run_search(self, query, paths, drafts=None, cursor=None):
        return self.search.find(self.root, dict(query=query, paths=paths, drafts=drafts or {}, cursor=cursor))

    def test_api_finds_literal_values_conditions_and_draft_only_templates(self):
        self.put("tasks/check.yml", "- debug:\n    msg: Route to Edge.[1].example\n  when: hostname == 'edge.[1].example'\n")
        self.put("template.j2", "old host\n")
        data = dict(query="edge.[1].example", paths=["tasks/check.yml", "template.j2", "templates/new.jinja"],
                    drafts={"template.j2":"first\nsecond=edge.[1].example\n", "templates/new.jinja":"EDGE.[1].EXAMPLE\n"})
        app=Studio(self.root)
        results=app.handle("workspace-search", data)["matches"]
        self.assertEqual([(r["path"],r["line"],r["draft"]) for r in results],
                         [("tasks/check.yml",2,False),("tasks/check.yml",3,False),("template.j2",2,True),("templates/new.jinja",1,True)])
        self.assertEqual(results[0]["match"], "Edge.[1].example")
        self.assertIn("Route to ", results[0]["before"])
        self.assertFalse(app.handle("workspace-search", dict(data, query="old host"))["matches"])
        self.assertEqual((self.root/"template.j2").read_text(), "old host\n")
        self.assertFalse((self.root/"templates").exists())

    def test_line_and_utf16_columns_match_browser_with_crlf_cr_astral_and_unicode_separator(self):
        self.put("source.j2", "\ufeffinitial\r\nsecond\r🚀\u2028😀 host here\n")
        row=self.run_search("Host", ["source.j2"])["matches"][0]
        self.assertEqual((row["line"], row["column"], row["match"]),(3,6,"host"))

    def test_excerpts_are_bounded_on_both_sides_and_markup_is_plain_data(self):
        self.put("code.jinja2", "z"*1000+"<script>"+"b"*1000)
        row=self.run_search("<script>", ["code.jinja2"])["matches"][0]
        self.assertEqual((row["column"],row["before"],row["after"]),(1000,"…"+"z"*60,"b"*60+"…"))

    def test_pages_continue_in_one_file_then_across_a_batch_without_duplicates(self):
        self.put("a.j2","here\n"*(PAGE_LINES+3))
        self.put("b.j2","here")
        results=[];cursor=None
        while True:
            page=self.run_search("here", ["a.j2","b.j2"], cursor=cursor)
            results.extend((row["path"],row["line"]) for row in page["matches"])
            cursor=page["next"]
            if not cursor: break
        self.assertEqual(results,[("a.j2",i) for i in range(1,PAGE_LINES+4)]+[("b.j2",1)])

    def test_time_limited_batch_advances_after_nonmatching_file(self):
        self.put("a.yml","value: other\n")
        self.put("b.yml","value: here\n")
        with patch("studio.project.source_search.BATCH_SECONDS",0):
            first=self.run_search("here",["a.yml","b.yml"])
            second=self.run_search("here",["a.yml","b.yml"],cursor=first["next"])
        self.assertEqual(first,dict(matches=[],next=dict(index=1,line=1)))
        self.assertEqual(second["matches"][0]["path"],"b.yml")
        self.assertIsNone(second["next"])

    def test_censored_credentials_and_no_log_siblings_never_appear_in_results(self):
        self.put("tasks.yml","- block:\n    - debug: {msg: privatefixture}\n  no_log: true\n- debug: {msg: publicfixture}\n")
        self.put("creds.yml","password: privatefixture\nregular: publicfixture\n")
        self.put("broken.yml","invalid: [\npassword: privatefixture\n")
        self.put("url.j2","https://user:privatefixture@site.test/publicfixture")
        self.put("header.j2","Authorization: Bearer privatefixture\npublicfixture\n")
        self.put("vaulted.j2","privatefixture")
        self.put("secret.j2","$ANSIBLE_VAULT;1.1;AES256\nprivatefixture")
        files=["tasks.yml","creds.yml","broken.yml","url.j2","header.j2","secret.j2"]
        private=self.run_search("privatefixture",files)
        self.assertEqual(private["matches"],[])
        data=self.run_search("fixture",files)
        self.assertNotIn("privatefixture",json.dumps(data))
        self.assertEqual([(r["path"],r["line"]) for r in data["matches"]],[("tasks.yml",4),("header.j2",2)])
        self.assertFalse(self.run_search("Hidden by no_log",files)["matches"])
        self.assertFalse(self.run_search("privatefixture",["new.yml"],{"new.yml":"key: other\n# $ANSIBLE_VAULT\nprivatefixture"})["matches"])

    def test_malformed_nonsensitive_yaml_and_restored_draft_are_searchable(self):
        self.put("bad.yml","oops: [\n# public term\n")
        self.assertEqual(self.run_search("public",["bad.yml"])["matches"][0]["line"],2)
        original=self.run_search("public",["bad.yml"])
        self.assertFalse(self.run_search("public",["bad.yml"],{"bad.yml":"- no_log: true\n  debug: {msg: public}\n"})["matches"])
        self.assertEqual(self.run_search("public",["bad.yml"]),original)

    def test_template_comment_can_mention_no_log_without_hiding_ordinary_code(self):
        self.put("normal.j2","{# no_log controls Ansible output #}\nendpoint = web.local\n")
        self.put("generated.yml.j2","- name: web.local\n  no_log: true\n")
        rows=self.run_search("web.local",["normal.j2","generated.yml.j2"])["matches"]
        self.assertEqual([(r["path"],r["line"]) for r in rows],[("normal.j2",2)])

    def test_exact_digest_invalidates_cached_permissions_on_disk_and_in_drafts(self):
        self.put("task.yml","- debug: {msg: lookup}\n  no_log: false\n")
        self.assertTrue(self.run_search("lookup",["task.yml"])["matches"])
        self.put("task.yml","- debug: {msg: lookup}\n  no_log: true\n")
        self.assertFalse(self.run_search("lookup",["task.yml"])["matches"])
        self.assertTrue(self.run_search("lookup",["task.yml"],{"task.yml":"- debug: {msg: lookup}\n"})["matches"])

    def test_open_project_and_tab_drafts_are_isolated_for_same_named_files(self):
        for folder in ("one", "two"):
            self.put(folder+"/config.j2","address="+folder+".example\n")
        sessions=ProjectSessions(self.root/"one")
        second=sessions.handle("","open-folder",dict(path=str(self.root/"two")))["id"]
        request=dict(paths=["config.j2"], query="example")
        left=sessions.handle("","workspace-search",request)["matches"][0]
        right=sessions.handle(second,"workspace-search",dict(request,drafts={"config.j2":"address=draft.example"}))["matches"][0]
        reopened=sessions.handle(second,"workspace-search",request)["matches"][0]
        self.assertEqual((left["before"],right["before"],reopened["before"]),("address=one.","address=draft.","address=two."))
        self.assertEqual((left["draft"],right["draft"],reopened["draft"]),(False,True,False))

    def test_concurrent_tab_queries_keep_visibility_bound_to_the_exact_draft(self):
        def read(number):
            hidden = number % 2 == 0
            text = "- debug: {msg: concurrent-host}\n  no_log: "+str(hidden).lower()+"\n"
            rows = self.run_search("concurrent-host",["task.yml"],{"task.yml":text})["matches"]
            return bool(rows)
        with ThreadPoolExecutor(max_workers=8) as pool:
            result = list(pool.map(read, range(40)))
        self.assertEqual(result,[n % 2 == 1 for n in range(40)])

    def test_links_and_hardlinks_are_excluded_even_with_a_supplied_draft(self):
        self.put("normal.j2","fixture")
        os.link(self.root/"normal.j2",self.root/"hard.j2")
        self.assertFalse(self.run_search("fixture",["hard.j2"],{"hard.j2":"fixture"})["matches"])
        try:
            (self.root/"sym.j2").symlink_to(self.root/"normal.j2")
        except OSError:
            return
        self.assertFalse(self.run_search("fixture",["sym.j2"])["matches"])

    def test_invalid_queries_bounds_paths_and_other_file_drafts(self):
        for query in ("", " ", "a\nb", "a"*257, None):
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.run_search(query,["task.yml"])
        for paths in (["../other.yml"],["vault.yml"],[".hidden/foo.j2"],["file.cfg"],["x.yml"]*49):
            with self.assertRaises(ValueError):
                self.run_search("find",paths)
        for cursor in ({"index":-1},{"index":2},{"line":0},{"line":True}):
            with self.assertRaises(ValueError):
                self.run_search("find",["a.yml"],cursor=cursor)
        with self.assertRaises(ValueError):
            self.run_search("find",["a.yml"],{"outside.yml":"value"})
        self.assertEqual(self.run_search("find",[])["matches"],[])
