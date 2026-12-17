from base64 import b64encode
from hashlib import sha1
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs

from studio.integrations.review_workspace import ReviewWorkspaces
from test_remote_services import ServiceFixture

HEAD, BASE, TIP, NEXT = [char * 40 for char in "abcdef"[:4]]
SITE = "- hosts: localhost\n  tasks:\n    - import_tasks: tasks/common.yml\n"
CASE = "- import_playbook: ../../../site.yml\n"
BEFORE = "- name: Permanent\n  debug: {msg: '{{ always_missing }}'}\n- name: Correction\n  debug: {msg: '{{ old_input }}'}\n"
AFTER = "# comment shifts lines\n" + BEFORE.replace("{{ old_input }}", "fixed") + "- name: New issue\n  debug: {msg: '{{ new_input }}'}\n"


def oid(raw):
    return sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


class ReviewImpactTests(ServiceFixture):
    def setUp(self):
        super().setUp()
        self.api = ReviewWorkspaces()

    def tree(self, service, root, revision, sources, *, partial=False):
        rows = []
        for name, text in sources.items():
            raw = text.encode()
            digest = oid(raw)
            rows.append(dict(path=name, id=digest, sha=digest, size=len(raw), mode="100644", type="blob"))
            self.route("GET", root + ("/git/blobs/" if service == "github" else "/repository/blobs/") + digest,
                       dict(encoding="base64", content=b64encode(raw).decode(), sha=digest))
        if service == "github":
            self.route("GET",root+"/git/commits/"+revision,{"sha":revision,"tree":{"sha":revision}})
            self.route("GET",root+"/git/trees/"+revision,{"sha":revision,"tree":rows,"truncated":False})
        else:
            def at_revision(url, data):
                return (200, rows) if parse_qs(url.query).get("ref") == [revision] else (404,{})
            self.route("GET",root+"/repository/tree",at_revision)

    def prepare(self, service, base=None, head=None):
        gitlab = service == "gitlab"
        root = "/api/v4/projects/team%2Fstudio" if gitlab else "/repos/team/studio"
        fork = "/api/v4/projects/42" if gitlab else "/repos/author/fork"
        pr = root + ("/merge_requests/7" if gitlab else "/pulls/7")
        detail = ({"source_project_id":42,"sha":HEAD,"diff_refs":{"head_sha":HEAD,"base_sha":BASE,"start_sha":TIP}} if gitlab else
                  {"head":{"sha":HEAD,"repo":{"full_name":"author/fork"}},"base":{"sha":TIP}})
        self.route("GET",pr,detail)
        shared = {"site.yml":SITE,"other.yml":SITE,"tests/studio/smoke/verify.yml":CASE,
                  "tests/studio/smoke/inventory.yml":"all: {hosts: {localhost: {}}}\n",
                  "unrelated.yml":"- hosts: other\n  tasks: []\n"}
        self.tree(service,root,BASE,base if base is not None else {**shared,"tasks/common.yml":BEFORE,"vars/old.yml":"setting: true\n"})
        self.tree(service,fork,HEAD,head if head is not None else {**shared,"tasks/common.yml":AFTER,"vars/renamed.yml":"setting: true\n"})
        if not gitlab:
            self.route("GET",root+"/compare/"+TIP+"..."+HEAD,{"base_commit":{"sha":TIP},"merge_base_commit":{"sha":BASE},"files":[]})
        return self.api.handle(dict(operation="open",service=service,connection=self.connection,project="team/studio",number=7,revision=HEAD))

    def op(self, view, operation, **kwargs):
        return self.api.handle(dict(operation=operation,id=view["id"],connection=self.connection,**kwargs))

    def exercise(self, service):
        head=self.prepare(service)
        report=self.op(head,"impact")
        self.assertEqual((report["base"],report["head"]),(BASE,HEAD))
        findings=report["findings"]
        self.assertEqual([x["after"]["name"] for x in findings["introduced"]],["new_input"])
        self.assertEqual([x["before"]["name"] for x in findings["resolved"]],["old_input"])
        keep=findings["existing"][0]
        self.assertEqual((keep["before"]["name"],keep["after"]["name"]),("always_missing","always_missing"))
        self.assertEqual(keep["after"]["line"],keep["before"]["line"]+1)
        self.assertIn({"kind":"renamed","before":"vars/old.yml","after":"vars/renamed.yml"},report["changes"])
        trace=self.op(head,"impact-focus",path="tasks/common.yml")["impact"]["head"]
        self.assertEqual({p["path"] for p in trace["playbooks"]},{"site.yml","other.yml"})
        case=trace["cases"][0]
        self.assertEqual(case["case"],"smoke")
        self.assertEqual([x["path"] for x in case["chain"]],["tests/studio/smoke/verify.yml","site.yml","tasks/common.yml"])
        with self.assertRaises(ValueError):
            self.op(head,"impact-focus",path="unrelated.yml")
        self.routes.clear()
        source=self.op(head,"impact-source",side="base",path="tasks/common.yml")
        self.assertEqual(source,{"revision":BASE,"path":"tasks/common.yml","text":BEFORE})
        self.assertEqual(self.op(head,"impact"),report)
        self.assertTrue(all(call[0]=="GET" for call in self.calls))

    def test_github_fork_uses_pinned_merge_base_and_not_target_branch_tip(self):
        self.exercise("github")
        self.assertFalse(any("/git/commits/"+TIP in call[1] for call in self.calls))

    def test_gitlab_uses_diff_base_in_target_and_head_tree_in_source_project(self):
        self.exercise("gitlab")

    def test_a_restricted_baseline_never_becomes_an_empty_clean_comparison(self):
        view=self.prepare("github")
        endpoint="/repos/team/studio/compare/"+TIP+"..."+HEAD
        self.route("GET",endpoint,{},403)
        with self.assertRaisesRegex(ValueError,"403"):
            self.op(view,"impact")
        self.assertEqual(self.op(view,"source",path="site.yml")["revision"],HEAD)
        self.route("GET",endpoint,{"base_commit":{"sha":TIP},"merge_base_commit":{"sha":BASE}})
        self.assertEqual(self.op(view,"impact")["base"],BASE)
        with self.assertRaisesRegex(ValueError,"Reconnect"):
            self.api.handle(dict(operation="impact",id=view["id"],connection={**self.connection,"token":"other-account"}))

    def test_versioned_gitlab_rename_with_edits_keeps_the_existing_diagnostic(self):
        old, new = "tasks/common.yml", "tasks/check.yml"
        before={"site.yml":SITE,old:BEFORE}
        after={"site.yml":SITE.replace(old,new),"extra.yml":SITE.replace(old,new),new:AFTER}
        view=self.prepare("gitlab",before,after)
        root="/api/v4/projects/team%2Fstudio/merge_requests/7/versions"
        pinned={"id":12,"base_commit_sha":BASE,"head_commit_sha":HEAD}
        self.route("GET",root,[{"id":99,"base_commit_sha":TIP,"head_commit_sha":NEXT},pinned])
        self.route("GET",root+"/12",{**pinned,"diffs":[{"old_path":old,"new_path":new,"renamed_file":True}]})
        report=self.op(view,"impact")
        self.assertIn({"kind":"renamed","before":old,"after":new},report["changes"])
        item=next(f for f in report["findings"]["existing"] if f["after"].get("name")=="always_missing")
        self.assertEqual((item["before"]["path"],item["after"]["path"]),(old,new))
        self.assertEqual([x["path"] for x in item["callersAdded"]],["extra.yml"])
        self.assertFalse(any(c[1].endswith("/99") for c in self.calls))

    def test_a_removed_caller_can_make_a_reference_runtime_dependent(self):
        view=self.prepare("github",{"site.yml":SITE,"tasks/common.yml":BEFORE},{"tasks/common.yml":BEFORE})
        report=self.op(view,"impact")
        self.assertFalse(report["findings"]["resolved"])
        self.assertEqual({r["before"]["name"] for r in report["findings"]["unverified"]},{"always_missing","old_input"})
        self.assertTrue(all("runtime input" in r["reason"] for r in report["findings"]["unverified"]))
        self.assertEqual(self.op(view,"impact-source",side="base",path="site.yml")["text"],SITE)

    def test_template_syntax_change_and_transitive_jinja_dependencies(self):
        site="- hosts: all\n  tasks:\n    - template: {src: master.j2, dest: out}\n"
        shared={"site.yml":site,"templates/master.j2":"{% include 'part.j2' %}\n","tests/studio/smoke/verify.yml":CASE}
        view=self.prepare("gitlab",{**shared,"templates/part.j2":"hello\n"},{**shared,"templates/part.j2":"{{ region. }}\n"})
        report=self.op(view,"impact")
        self.assertTrue(any(x["after"].get("kind")=="Jinja" for x in report["findings"]["introduced"]))
        trace=self.op(view,"impact-focus",path="templates/part.j2")["impact"]["head"]
        self.assertEqual([x["path"] for x in trace["cases"][0]["chain"]],
                         ["tests/studio/smoke/verify.yml","site.yml","templates/master.j2","templates/part.j2"])

    def test_github_fork_can_supply_the_pinned_comparison_metadata(self):
        view=self.prepare("github")
        route="/compare/"+TIP+"..."+HEAD
        self.route("GET","/repos/team/studio"+route,{},404)
        self.route("GET","/repos/author/fork"+route,{"base_commit":{"sha":TIP},"merge_base_commit":{"sha":BASE}})
        self.assertEqual(self.op(view,"impact")["base"],BASE)
        self.assertIn("/repos/team/studio/git/commits/"+BASE,[c[1] for c in self.calls])

    def test_selected_role_variables_follow_the_named_entry(self):
        shared={"site.yml":"- hosts: all\n  tasks:\n    - include_role: {name: demo, vars_from: prod}\n",
                "roles/demo/tasks/main.yml":"- debug: {}\n"}
        old,new="roles/demo/vars/main.yml","roles/demo/vars/prod.yml"
        view=self.prepare("gitlab",{**shared,old:"x: 1",new:"x: 1"},{**shared,old:"x: 2",new:"x: 2"})
        self.op(view,"impact")
        self.assertFalse(self.op(view,"impact-focus",path=old)["impact"]["head"]["playbooks"])
        self.assertEqual(self.op(view,"impact-focus",path=new)["impact"]["head"]["playbooks"][0]["path"],"site.yml")

    def test_unchanged_usage_detected_after_a_variable_is_removed(self):
        site="- hosts: localhost\n  vars_files: [vars/settings.yml]\n  tasks:\n    - debug: {msg: '{{ display_name }}'}\n"
        view=self.prepare("github",{"site.yml":site,"vars/settings.yml":"display_name: demo\n"},
                          {"site.yml":site,"vars/settings.yml":"region: east\n"})
        data=self.op(view,"impact")
        finding=next(row for row in data["findings"]["introduced"] if row["after"].get("name")=="display_name")
        self.assertEqual(finding["lineChange"],"Unchanged source line")
        self.assertEqual(data["impact"]["head"]["playbooks"][0]["changed"],"vars/settings.yml")

    def test_controller_file_and_directory_variable_changes_reach_the_entry(self):
        site="- hosts: all\n  tasks:\n    - copy: {src: config.txt, dest: out}\n    - include_vars: {dir: vars/region, extensions: [yml], ignore_files: [ignore.yml]}\n"
        sources={"site.yml":site,"files/config.txt":"A","vars/region/eu.yml":"x: 1","vars/region/ignore.yml":"x: 2"}
        revised={k:(v if k=="site.yml" else v+"\n") for k,v in sources.items()}
        view=self.prepare("github",sources,revised)
        self.op(view,"impact")
        for path in ("files/config.txt","vars/region/eu.yml"):
            self.assertEqual(self.op(view,"impact-focus",path=path)["impact"]["head"]["playbooks"][0]["path"],"site.yml")
        self.assertFalse(self.op(view,"impact-focus",path="vars/region/ignore.yml")["impact"]["head"]["playbooks"])

    def test_comparison_source_masks_no_log_but_keeps_line_numbers(self):
        shared={"site.yml":SITE,"tasks/common.yml":"- debug: {msg: secret-marker}\n  no_log: true\n- debug: {msg: public-marker}\n"}
        view=self.prepare("gitlab",shared,shared)
        self.op(view,"impact")
        for side in ("base","head"):
            text=self.op(view,"impact-source",side=side,path="tasks/common.yml")["text"]
            self.assertNotIn("secret-marker",text)
            self.assertIn("public-marker",text.splitlines()[2])

    def test_implicit_inventory_changes_surface_possible_callers(self):
        site="- hosts: web\n  tasks: []\n"
        view=self.prepare("gitlab",{"site.yml":site,"group_vars/web.yml":"port: 80"},
                          {"site.yml":site,"group_vars/web.yml":"port: 81"})
        impact=self.op(view,"impact")["impact"]["head"]
        self.assertFalse(impact["playbooks"])
        self.assertEqual([(r["path"],r["changed"]) for r in impact["possible"]],[("site.yml","group_vars/web.yml")])

    @skipUnless(shutil.which("git"), "requires Git")
    def test_diverged_target_and_review_with_real_git_objects(self):
        with TemporaryDirectory() as temp:
            checkout=Path(temp)
            def git(*args):
                return subprocess.check_output(["git","-C",str(checkout),"-c","user.name=Studio tests","-c","user.email=tests@localhost",
                                                "-c","commit.gpgsign=false","-c","core.autocrlf=false",*args],
                                               stderr=subprocess.DEVNULL).decode().strip()
            def put(path,text):
                target=checkout/path
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_bytes(text.encode())
            git("init","-b","main")
            put("site.yml",SITE);put("tasks/common.yml",BEFORE);git("add",".");git("commit","-m","Shared baseline")
            ancestor=git("rev-parse","HEAD")
            git("switch","-c","feature")
            put("tasks/common.yml",AFTER);git("add",".");git("commit","-m","Reviewed task")
            reviewed=git("rev-parse","HEAD")
            git("switch","main")
            put("target-only.yml","- hosts: all\n  tasks:\n    - debug: {msg: '{{ issue_on_target }}'}\n")
            git("add",".");git("commit","-m","Independent target change")
            tip=git("rev-parse","HEAD")
            root,fork="/repos/team/studio","/repos/author/fork"
            self.route("GET",root+"/pulls/7",{"head":{"sha":reviewed,"repo":{"full_name":"author/fork"}},"base":{"sha":tip}})
            self.route("GET",root+"/compare/"+tip+"..."+reviewed,{"base_commit":{"sha":tip},"merge_base_commit":{"sha":git("merge-base",tip,reviewed)}})
            for repository,revision in ((root,ancestor),(fork,reviewed)):
                tree=git("rev-parse",revision+"^{tree}");rows=[]
                self.route("GET",repository+"/git/commits/"+revision,{"sha":revision,"tree":{"sha":tree}})
                for entry in git("ls-tree","-r",revision).splitlines():
                    meta,name=entry.split("\t",1);mode,kind,blob=meta.split()
                    raw=subprocess.check_output(["git","-C",str(checkout),"cat-file","blob",blob])
                    rows.append({"mode":mode,"type":kind,"sha":blob,"size":len(raw),"path":name})
                    self.route("GET",repository+"/git/blobs/"+blob,{"sha":blob,"encoding":"base64","content":b64encode(raw).decode()})
                self.route("GET",repository+"/git/trees/"+tree,{"sha":tree,"tree":rows,"truncated":False})
            view=self.api.handle({"operation":"open","connection":self.connection,"service":"github","project":"team/studio","number":7,"revision":reviewed})
            report=self.op(view,"impact")
            self.assertEqual(report["base"],ancestor)
            self.assertEqual(report["changes"],[{"kind":"modified","before":"tasks/common.yml","after":"tasks/common.yml"}])
            self.assertEqual([x["after"]["name"] for x in report["findings"]["introduced"]],["new_input"])
            self.assertNotIn("issue_on_target",str(report))
            self.assertEqual(git("rev-parse","HEAD"),tip)
            self.assertEqual(git("status","--porcelain"),"")

    def test_partial_tree_is_explicit_and_refresh_retries_the_pinned_base(self):
        from studio.integrations.review_workspace import ProviderTree
        view=self.prepare("github",{"site.yml":SITE},{"site.yml":SITE,"tasks/common.yml":AFTER})
        original=ProviderTree.tree
        def incomplete(provider, root, revision):
            rows, partial=original(provider,root,revision)
            return rows, partial or revision==BASE
        with patch.object(ProviderTree,"tree",incomplete):
            data=self.op(view,"impact")
        self.assertEqual(data["changes"][0]["kind"],"unverified")
        self.assertTrue(data["impact"]["base"]["partialTree"])
        self.assertTrue(data["findings"]["unverified"])
        refreshed=self.op(view,"impact-refresh")
        self.assertFalse(refreshed["impact"]["base"]["partialTree"])
        self.assertEqual(refreshed["changes"][0]["kind"],"added")
        self.assertEqual(refreshed["head"],HEAD)

    def test_unscanned_side_classified_unverified_and_no_log_rows_hidden(self):
        hidden="- include_tasks: private-marker.yml\n  no_log: true\n"
        view=self.prepare("gitlab",{"site.yml":SITE,"tasks/common.yml":"api_token: sample-credential\n"},
                          {"site.yml":SITE,"tasks/common.yml":AFTER+hidden})
        report=self.op(view,"impact")
        self.assertTrue(report["impact"]["base"]["partialScan"])
        self.assertFalse(report["findings"]["introduced"])
        self.assertTrue(report["findings"]["unverified"])
        self.assertNotIn("private-marker",str(report["findings"]))
        self.assertNotIn("sample-credential",str(report))
