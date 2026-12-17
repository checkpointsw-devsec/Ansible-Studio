"""Project-level review and explicit commit using isolated, disposable sources."""
import json
from pathlib import Path
import tempfile
import unittest

from studio.server import Studio
from studio.project.source_workspace import source_revision


class RenameTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.studio = Studio(self.root)

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    def snapshot(self):
        return {p.relative_to(self.root).as_posix():p.read_bytes() for p in self.root.rglob('*') if p.is_file()}

    def proposed(self, old, new, *, data=None, source='vars/common.yml', scope='variables'):
        draft = self.studio.project_data.open(source)
        if data is None:
            data = {new if k == old else k:v for k,v in draft['data'].items()}
        draft['data'] = data
        return dict(scope=scope, source=source, drafts=[draft], changes=[dict(
            old=[old] if isinstance(old, str) else old, new=[new] if isinstance(new, str) else new)])

    def preview(self, request):
        before = self.snapshot()
        result = self.studio.handle('rename-preview', request)
        self.assertEqual(self.snapshot(), before)
        return result

    def apply(self, request, report):
        return self.studio.handle('rename-apply', dict(request, revision=report['revision']))

    def test_project_rename_preserves_comments_and_skips_local_bindings(self):
        source = self.put('vars/common.yml', 'routers: [blue]\nrouters_backup: []\n')
        play = self.put('main.yml', '- hosts: all\r\n  tasks:\r\n  - debug: {var: routers}\r\n    when: routers | length > 0  # routers\r\n')
        included = self.put('roles/site/tasks/main.yml', '- debug: {msg: "{{ routers[0] }}"}\n')
        template = self.put('templates/network.j2', '{{ routers | length }} {{ routers_backup }}\n')
        local = self.put('other.yml', '- hosts: all\n  vars: {routers: []}\n  tasks:\n  - debug: {var: routers}\n')
        self.put('vars/vault.yml', '$ANSIBLE_VAULT;1.1;AES256\n')
        request = self.proposed('routers', 'gateways')
        preview = self.preview(request)
        self.assertEqual(preview['count'], 4, preview)
        self.assertTrue(any(hit.get('reason') for hit in preview['references'] if hit['path']=='other.yml'))
        self.assertTrue(any(hit['path']=='vars/vault.yml' for hit in preview['warnings']))
        self.apply(request, preview)
        self.assertEqual(self.studio.project_data.open('vars/common.yml')['data'],{'gateways':['blue'],'routers_backup':[]})
        self.assertIn(b'gateways | length > 0  # routers\r\n', play.read_bytes())
        self.assertIn('gateways[0]', included.read_text())
        self.assertIn('gateways | length', template.read_text())
        self.assertIn('routers_backup', template.read_text())
        self.assertIn('var: routers', local.read_text())
        self.assertNotIn('blue', json.dumps(preview))

    def test_keeps_key_comments_and_spacing(self):
        before = "\ufeff---\r\n# Project settings\r\n'routers':    [a, b]   # Keep me\r\nanother: false\r\n"
        path = self.put("vars/common.yml",before)
        req = self.proposed("routers","gateways")
        self.apply(req, self.preview(req))
        self.assertEqual(path.read_bytes(),before.replace("routers","gateways").encode())

    def test_scoped_play_only_rewrites_own_play_and_linked_includes(self):
        source = self.put('site.yml', '- hosts: all\n  vars: {routers: [blue]}\n  tasks:\n  - debug: {var: routers}\n  - include_tasks: tasks/read.yml\n- hosts: other\n  tasks:\n  - debug: {var: routers}\n')
        included = self.put('tasks/read.yml', '- debug: {var: routers}\n')
        other = self.put('roles/other/tasks/read.yml', '- debug: {var: routers}\n')
        doc = self.studio.docs.open('site.yml')
        doc['plays'][0]['vars'] = {'gateways':['blue']}
        request = dict(scope='play',source='site.yml',play=0,book=dict(path='site.yml',**doc),
                       changes=[dict(old=['routers'],new=['gateways'])])
        preview = self.preview(request)
        self.assertEqual(preview['count'],2,preview)
        self.apply(request,preview)
        self.assertEqual(source.read_text().count('var: routers'),1)
        self.assertIn('var: gateways', included.read_text())
        self.assertIn('var: routers', other.read_text())

    def test_task_canvas_renames_local_binding_from_an_adopted_source_draft(self):
        name = "tasks/shared.yml"
        before = "- name: Report\n  vars: {place: east}\n  debug: {var: place}\n"
        source = self.put(name, before)
        self.put("a.yml", "- hosts: all\n  tasks:\n    - import_tasks: tasks/shared.yml\n")
        draft = before.replace("name: Report", "name: Report from draft")
        model = self.studio.docs.open(name, task_list=True, draft=draft)
        model["plays"][0]["tasks"][0]["extras"]["vars"] = {"region":"east"}
        book = dict(path=name, text=draft, original=before, plays=model["plays"], originalCompanions={}, dirty=True)
        request = dict(scope="task", source=name, play=None, task=0, book=book,
                       changes=[dict(old=["place"], new=["region"])])
        result = self.preview(request)
        self.assertEqual(result["count"], 1, result)
        self.apply(request, result)
        self.assertIn("name: Report from draft", source.read_text())
        self.assertIn("var: region", source.read_text())
        self.assertNotIn("place", source.read_text())

    def test_group_item_does_not_follow_unrelated_global_rename(self):
        self.put("vars/common.yml", "site: home\n")
        self.put("site.yml", "- hosts: all\n  tasks:\n  - include_tasks: tasks/run.yml\n    loop: [a, b]\n    loop_control: {loop_var: site}\n")
        child = self.put("tasks/run.yml", "- debug: {var: site}\n")
        req = self.proposed("site", "location")
        result = self.preview(req)
        self.assertEqual(result["count"], 0)
        self.assertTrue(result["references"][0]["reason"])
        self.apply(req, result)
        self.assertIn("var: site",child.read_text())

    def test_renaming_group_item_updates_companion_in_one_transaction(self):
        name = "tasks/studio-loop-" + "0"*32 + ".yml"
        source = self.put("site.yml", "- hosts: all\n  tasks:\n  - ansible.builtin.include_tasks:\n      file: " + name +
                          "\n    loop: [a, b]\n    loop_control: {loop_var: site}\n    when: site is defined\n")
        child = self.put(name, "- debug: {var: site}\n")
        doc = self.studio.docs.open("site.yml")
        doc["plays"][0]["tasks"][0]["extras"]["loop_control"]["loop_var"] = "location"
        book = dict(path="site.yml",text=doc["text"],plays=doc["plays"],originalCompanions=doc["companions"])
        request = dict(scope="loop",source="site.yml",play=0,task=0,book=book,
                       changes=[dict(old=["site"],new=["location"])])
        result = self.preview(request)
        self.assertEqual(result["count"],2,result)
        self.apply(request,result)
        self.assertIn("var: location",child.read_text())
        self.assertIn("when: location is defined",source.read_text())

    def test_stale_review_refuses_all_writes(self):
        self.put('vars/common.yml', 'routers: [one]\n')
        self.put('main.yml', '- hosts: all\n  tasks:\n  - debug: {var: routers}\n')
        request = self.proposed('routers','gateways')
        preview = self.preview(request)
        self.put('tasks/new.yml','- debug: {var: routers}\n')
        before = self.snapshot()
        with self.assertRaises(FileExistsError):
            self.apply(request,preview)
        self.assertEqual(self.snapshot(),before)
        self.put('vars/common.yml','routers: [someone_else]\n')
        with self.assertRaises(FileExistsError):
            self.preview(request)

    def test_only_affected_drafts_are_included(self):
        self.put('vars/common.yml','routers: [one]\n')
        untouched = self.put('vars/other.yml', 'other: first\n')
        self.put('site.yml','- hosts: all\n  tasks:\n  - debug: {msg: original}\n')
        request = self.proposed('routers','gateways')
        second = self.studio.project_data.open('vars/other.yml')
        second.update(dirty=True, data={'other':'second'})
        request['drafts'].append(second)
        doc=self.studio.docs.open('site.yml')
        doc['plays'][0]['tasks'][0]['args']['msg']='{{ routers[0] }}'
        request['book']=dict(path='site.yml',dirty=True,**doc)
        preview = self.preview(request)
        self.assertEqual(preview['drafts'],['site.yml'])
        self.apply(request,preview)
        self.assertIn('gateways[0]', (self.root/'site.yml').read_text())
        self.assertEqual(untouched.read_text(),'other: first\n')

    def test_rename_uses_all_canvas_data_and_template_drafts(self):
        self.put("vars/common.yml", "routers: [blue]\n")
        original = "- hosts: all\n  tasks:\n    - debug: {msg: saved}\n"
        for name in ("first.yml", "second.yml"):
            self.put(name, original)
        self.put("templates/display.j2", "saved\n")
        self.put("vars/form.yml", "display: saved\n")
        self.put("vars/keep.yml", "untouched: saved\n")
        request = self.proposed("routers", "gateways")
        edits = {"first.yml": original.replace("msg: saved", 'msg: "{{ routers }}"'),
                 "second.yml": original.replace("msg: saved", "var: routers"),
                 "vars/form.yml": "display: '{{ routers }}'\n",
                 "templates/display.j2": "saved\n# draft\n{{ routers[0] }}\n",
                 "vars/keep.yml": "untouched: pending\n", "templates/new.j2": "{{ routers }}\n"}
        originals = {name: ((self.root / name).read_text() if (self.root / name).exists() else None) for name in edits}
        request["workspace"] = dict(changes=edits, revisions={n: source_revision(t) for n, t in originals.items()})
        report = self.preview(request)
        self.assertEqual(report["count"], 5)
        self.assertEqual(set(report["drafts"]), set(edits) - {"vars/keep.yml"})
        self.assertEqual(set(report["pending"]), set(edits))
        self.assertEqual(next(r["line"] for r in report["references"] if r["path"] == "templates/display.j2"), 3)
        self.apply(request, report)
        self.assertEqual((self.root / "templates/display.j2").read_text(), "saved\n# draft\n{{ gateways[0] }}\n")
        self.assertEqual((self.root / "templates/new.j2").read_text(), "{{ gateways }}\n")
        self.assertIn("{{ gateways }}", (self.root / "vars/form.yml").read_text())
        self.assertEqual((self.root / "vars/keep.yml").read_text(), "untouched: saved\n")

    def test_draft_changed_after_review_and_external_edit_abort_the_batch(self):
        self.put("vars/common.yml", "routers: []\n")
        template = self.put("example.j2", "base\n")
        request = self.proposed("routers", "gateways")
        workspace = {"changes": {"example.j2": "{{ routers }}\n"}, "revisions": {"example.j2": source_revision("base\n")}}
        request["workspace"] = workspace
        report = self.preview(request)
        workspace["changes"]["example.j2"] += "{{ routers }}\n"
        with self.assertRaisesRegex(FileExistsError, "changed"):
            self.apply(request, report)
        template.write_text("external\n")
        with self.assertRaisesRegex(FileExistsError, "changed on disk"):
            self.preview(request)
        self.assertEqual((self.root / "vars/common.yml").read_text(), "routers: []\n")

    def test_rename_preserves_linked_draft_groups_and_checks_invalid_forms(self):
        self.put("vars/common.yml", "routers: []\n")
        request = self.proposed("routers", "gateways")
        request["workspace"] = dict(changes={"tasks/extracted.yml": "- debug: {var: routers}\n",
                                            "site.yml": "- hosts: all\n  tasks:\n    - import_tasks: tasks/extracted.yml\n",
                                            "vars/separate.yml": "value: pending\n"},
                                   revisions={"tasks/extracted.yml": None, "site.yml": None, "vars/separate.yml": None},
                                   groups=[["site.yml", "tasks/extracted.yml"]],
                                   invalidForms={"vars/separate.yml": "Unrelated form."})
        result = self.preview(request)
        self.assertEqual(set(result["writes"]), {"site.yml", "tasks/extracted.yml", "vars/common.yml"})
        request["workspace"]["invalidForms"]["site.yml"] = "Missing task argument"
        with self.assertRaisesRegex(ValueError, "Missing task argument"):
            self.apply(request, result)
        self.assertFalse((self.root / "site.yml").exists())

    def test_rename_and_independent_raw_edit_on_the_same_definition_need_reconciliation(self):
        self.put("vars/common.yml", "routers: []\n")
        request = self.proposed("routers", "gateways")
        request["workspace"] = dict(changes={"vars/common.yml": "# my edit\nrouters: []\n"},
                                    revisions={"vars/common.yml": source_revision("routers: []\n")},
                                    rawBases={"vars/common.yml": source_revision("routers: []\n")})
        with self.assertRaisesRegex(ValueError, "overlapping"):
            self.preview(request)

    def test_nested_alias_and_inventory_rename(self):
        self.put('vars/common.yml','resource_name_map:\n  main: green\n')
        self.put('vars/checkpoint.yml','n: "{{ resource_name_map }}"\n')
        file=self.put('test.yml',"- hosts: all\n  tasks:\n    - debug: {msg: \"{{ n.main }} {{ resource_name_map['main'] }} {{ elsewhere.main }}\"}\n")
        request=self.proposed(['resource_name_map','main'],['resource_name_map','branch'],
                              data={'resource_name_map':{'branch':'green'}})
        preview=self.preview(request)
        self.assertEqual(preview['count'],2,preview)
        self.apply(request,preview)
        self.assertIn("{{ n.branch }} {{ resource_name_map['branch'] }} {{ elsewhere.main }}", file.read_text())
        self.put('inventories/example.yml','all:\n  vars:\n    color: blue\n')
        template=self.put('templates/site.j2','{{ color }}')
        request=self.proposed('color','paint',data={'all':{'vars':{'paint':'blue'}}},
                              source='inventories/example.yml',scope='groups')
        self.apply(request,self.preview(request))
        self.assertEqual(template.read_text(),'{{ paint }}')

