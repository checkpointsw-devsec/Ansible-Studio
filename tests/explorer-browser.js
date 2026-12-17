'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');

module.exports = async function checkExplorer({folder, project, click, fill, choose, visible, until, evaluate, cdp}) {
  const checkout = path.join(folder, 'Explorer project');
  const book = 'site.yml', task = 'tasks/shared.yml', template = 'templates/banner.j2';
  const original = '- name: Shared check\r\n  ansible.builtin.debug:\r\n    msg: original\r\n';
  await fs.mkdir(path.join(checkout, 'tasks'), {recursive:true});
  await fs.mkdir(path.join(checkout, 'templates'));
  await fs.mkdir(path.join(checkout, 'vars'));
  await fs.writeFile(path.join(checkout, book),
    '- name: Site\n  hosts: localhost\n  gather_facts: false\n  tasks:\n    - name: Use shared tasks\n      ansible.builtin.import_tasks: tasks/shared.yml\n');
  await fs.writeFile(path.join(checkout, 'z-review.yml'), '- hosts: localhost\n  tasks:\n    - ansible.builtin.import_tasks: tasks/shared.yml\n');
  await fs.writeFile(path.join(checkout, task), original);
  await fs.writeFile(path.join(checkout, template), 'Hello {{ name }}\n');
  await fs.writeFile(path.join(checkout, 'vars/app.yml'), 'name: Studio\n');
  await fs.writeFile(path.join(checkout, 'README.md'), 'Project notes');
  await fs.mkdir(path.join(checkout, 'large'));
  await Promise.all(Array.from({length:104},(_,n)=>fs.writeFile(path.join(checkout, 'large', 'note-'+String(n).padStart(3,'0')+'.md'),'notes')));
  await fs.writeFile(path.join(checkout, 'large/z-last.j2'),'last template');
  await fs.writeFile(path.join(checkout, 'protected.yml'), '$ANSIBLE_VAULT;1.1;AES256\n');
  await fs.writeFile(path.join(checkout, 'tasks/missing.yml'), '- ansible.builtin.import_tasks: absent.yml\n');
  const row = name => '#file-tree [data-path="' + name + '"]';
  const entered = async name => until(() => evaluate(n => {
    const current = document.querySelector('#file-tree [aria-current=page]');
    return current?.dataset.path === n && !document.querySelector('header').inert;
  }, name), 'active project file ' + name);
  async function switchProject(destination) {
    await evaluate(name => { projectPicker.choosePath(name); return true; }, destination);
    await until(() => evaluate(name => document.querySelector('#project-label')?.textContent === name &&
      !!document.querySelector('#file-tree [role=treeitem]'), path.basename(destination)), 'project ' + destination);
  }
  async function pick(name) {
    await fill('#tree-filter', name);
    await click(row(name));
    await entered(name);
    await fill('#tree-filter', '');
  }
  async function removalReady(label) {
    try { await until(() => evaluate(() => document.querySelector('#explorer-removal').open && !document.querySelector('#removal-apply').disabled),label); }
    catch (error) {
      const status = await evaluate(() => [...document.querySelectorAll('#removal-path,#removal-summary,#removal-error')].map(e=>e.textContent).join(' · '));
      throw Error(error.message + ' · ' + status);
    }
  }
  async function key(code) {
    const keys = {ArrowRight:39, ArrowLeft:37, Home:36, Enter:13, Escape:27};
    for (const type of ['keyDown','keyUp']) await cdp('Input.dispatchKeyEvent', {type, key:code, code, windowsVirtualKeyCode:keys[code]});
  }
  await switchProject(checkout);
  await entered(book);
  // A background index refresh can finish between pointerdown and pointerup.
  await visible(row('large'));
  const large = await evaluate(selector => {
    const row = document.querySelector(selector);
    row.scrollIntoView({block:'center'});
    const r = row.getBoundingClientRect();
    return {x:r.left+r.width/2, y:r.top+r.height/2};
  }, row('large'));
  await cdp('Input.dispatchMouseEvent', {type:'mousePressed', ...large, button:'left', clickCount:1});
  await evaluate(async () => { await workbench.refresh(); await new Promise(requestAnimationFrame); return true; });
  await cdp('Input.dispatchMouseEvent', {type:'mouseReleased', ...large, button:'left', clickCount:1});
  await visible('#file-tree .tree-more');
  assert.equal(await evaluate(() => !!document.querySelector('[data-path="large/z-last.j2"]')), false);
  await click('#file-tree .tree-more'); await visible(row('large/z-last.j2'));
  await click(row('large'));
  await click(row('tasks'));
  await visible(row(task));
  await evaluate(s => document.querySelector(s).focus(), row('tasks'));
  await key('ArrowRight');
  assert.equal(await evaluate(() => document.activeElement.dataset.path), 'tasks/missing.yml');
  await key('ArrowLeft');
  assert.equal(await evaluate(() => document.activeElement.dataset.path), 'tasks');
  await visible(row('tasks/missing.yml') + ' .tree-issues');
  await click(row('protected.yml'));
  assert.equal(await evaluate(() => document.querySelector('#tree-remove').disabled), true);
  await click(row('README.md'));
  assert.equal(await evaluate(() => document.querySelector('#tree-remove').disabled), true);
  await click('#tree-locate');
  assert.equal(await evaluate(() => document.querySelector('#tree-selection-path').textContent), book);

  await pick('vars/app.yml');
  assert.equal(await evaluate(() => document.querySelector('#data-file').value), 'vars/app.yml');
  await pick(book);
  await visible('#task-name');
  await fill('#task-name', 'Unsaved caller name');
  await cdp('Input.dispatchKeyEvent', {type:'keyDown', key:'p', code:'KeyP', modifiers:2, windowsVirtualKeyCode:80});
  await cdp('Input.dispatchKeyEvent', {type:'keyUp', key:'p', code:'KeyP', windowsVirtualKeyCode:80});
  assert.equal(await evaluate(() => document.activeElement.id), 'tree-filter');
  await fill('#tree-filter', 'banner.j2'); await key('Enter'); await entered(template);
  await visible('#explorer-source');
  await fill('#explorer-source', 'Edited template\n');
  await click('#source-undo');
  assert.equal(await evaluate(() => document.querySelector('#explorer-source').value), 'Hello {{ name }}\n');
  await click('#source-redo');
  await evaluate(() => document.querySelector('#source-tools').focus());
  async function sourceHistory(redo) {
    for (const type of ['keyDown','keyUp']) await cdp('Input.dispatchKeyEvent', {
      type, key:redo ? 'Z' : 'z', code:'KeyZ', modifiers:redo ? 10 : 2, windowsVirtualKeyCode:90
    });
  }
  await sourceHistory(false);
  assert.equal(await evaluate(() => document.querySelector('#explorer-source').value), 'Hello {{ name }}\n');
  await sourceHistory(true);
  assert.equal(await evaluate(() => document.querySelector('#explorer-source').value), 'Edited template\n');
  await click('#tree-remove');
  await visible('#removal-error');
  assert.match(await evaluate(() => document.querySelector('#removal-error').textContent), /unsaved changes/);
  assert.equal(await evaluate(() => document.querySelector('#removal-apply').disabled), true);
  await click('#removal-cancel');
  await visible('#document-tabs');
  await click('#document-tabs [data-path="site.yml"]'); await entered(book);
  assert.equal(await evaluate(() => document.querySelector('#task-name').value), 'Unsaved caller name');
  await click('#document-tabs [aria-label="Close tab site.yml"]');
  await until(() => evaluate(() => !document.querySelector('#document-tabs [data-path="site.yml"]')), 'closed editor tab');
  await visible(row(book) + ' .tree-draft');
  await pick(book);
  assert.equal(await evaluate(() => document.querySelector('#task-name').value), 'Unsaved caller name');
  await click('#document-tabs [data-path="templates/banner.j2"]'); await entered(template);
  assert.equal(await evaluate(() => document.querySelector('#explorer-source').value), 'Edited template\n');
  await click('#save');
  await visible('#work-body .work-check');
  assert.deepEqual(await evaluate(() => [...document.querySelectorAll('#work-body .work-check input:checked')].map(e=>e.value)), [template]);
  await until(() => evaluate(() => {
    const b=[...document.querySelectorAll('#work-body button')].find(x=>x.textContent==='Save reviewed files');
    if(!b || b.disabled) return false; b.click();return true;
  }), 'save reviewed source');
  await until(async () => (await fs.readFile(path.join(checkout, template),'utf8')) === 'Edited template\n', 'saved template');
  await until(() => evaluate(() => document.querySelector('#work-feedback').textContent.includes('Saved ')), 'finished review');
  await click('#work-close');
  assert.ok(!(await fs.readFile(path.join(checkout,book),'utf8')).includes('Unsaved caller'));
  await visible(row(book) + ' .tree-draft');

  await click('#tree-remove'); await removalReady('saved template removal');
  await click('#removal-apply');
  await until(() => evaluate(n => !document.body.dataset.source && document.querySelector('#file').value === n &&
    !document.querySelector('#save').disabled && document.querySelector('#status').textContent === 'Unsaved changes', book),
    'removing the clean source returns to the unsaved playbook');
  await visible('#toast .notice-action'); await click('#toast .notice-action');
  await until(async () => {try{return await fs.readFile(path.join(checkout,template),'utf8') === 'Edited template\n';}catch{return false;}}, 'restored template');
  await visible(row(template));

  await click('#tree-add');
  await choose('#explorer-new-kind', 'folder');
  await fill('#explorer-new-path', 'roles/example/tasks');
  await click('#explorer-create');
  await visible(row('roles/example/tasks'));
  assert.ok((await fs.stat(path.join(checkout, 'roles/example/tasks'))).isDirectory());
  await click('#tree-add');
  assert.equal(await evaluate(() => document.querySelector('#explorer-new-kind').value), 'tasks');
  assert.equal(await evaluate(() => document.querySelector('#explorer-new-path').value), 'roles/example/tasks/main.yml');
  await click('#explorer-create');
  const created = 'roles/example/tasks/main.yml';
  await entered(created);
  assert.equal(await evaluate(() => document.querySelector('#file').value), created);
  assert.equal((await fs.readFile(path.join(checkout,created),'utf8')).trim(), '[]');
  await click('#tree-add');
  await fill('#explorer-new-path', created);
  await click('#explorer-create'); await visible('#explorer-new-error');
  assert.match(await evaluate(() => document.querySelector('#explorer-new-error').textContent), /already/);
  await click('#explorer-new [data-close]');

  await pick('z-review.yml'); await click('#tree-source'); await visible('#explorer-source');
  await fill('#explorer-source', '- hosts: localhost\n  tasks: []\n');
  await pick(task);
  await click('#tree-remove'); await visible('#removal-references li');
  assert.match(await evaluate(() => document.querySelector('#removal-references').textContent), /z-review\.yml[^()]*\(on disk\)/);
  assert.match(await evaluate(() => document.querySelector('#removal-references').textContent), /site\.yml/);
  await click('#removal-cancel');
  assert.equal(await fs.readFile(path.join(checkout,task),'utf8'), original);
  await click('#tree-remove');
  await removalReady('reviewed revision');
  const edited = original.replace('original', 'changed elsewhere');
  await fs.writeFile(path.join(checkout,task),edited);
  await click('#removal-apply'); await visible('#removal-error');
  assert.match(await evaluate(() => document.querySelector('#removal-error').textContent), /changed on disk/);
  await click('#removal-recheck');
  await removalReady('new revision');
  await click('#removal-apply'); await visible('#toast .notice-action');
  await until(async () => {try {await fs.stat(path.join(checkout,task));return false;}catch(e){return e.code==='ENOENT';}}, 'removed file');
  await until(() => evaluate(n => !document.querySelector('#file-tree [data-path="'+n+'"]'),task), 'removed tree row');
  await click('#toast .notice-action');
  await until(async () => {try{return (await fs.readFile(path.join(checkout,task),'utf8'))===edited;}catch{return false;}}, 'undo with exact new bytes');
  await visible(row(task));

  await click('#quick-run');
  await visible('#workbench[open]');
  assert.equal(await evaluate(() => document.querySelector('#work-tabs [aria-selected=true]').textContent), 'Run');
  await evaluate(() => document.querySelector('#tool-tab-run').focus());
  await key('Home');
  assert.equal(await evaluate(() => document.activeElement.textContent), 'Files');
  await key('Enter'); await visible('#work-source');
  await click('#work-close');
  await cdp('Emulation.setDeviceMetricsOverride', {width:390,height:844,deviceScaleFactor:1,mobile:false});
  assert.ok(await evaluate(() => document.documentElement.scrollWidth >= 1120 && innerWidth === 390));
  await click('#quick-run'); await visible('#tool-tab-run[aria-selected=true]');
  assert.equal(await evaluate(() => document.querySelector('#work-tabs').getAttribute('aria-orientation')), 'vertical');
  await click('#work-close');
  await click('#sidebar-toggle');
  assert.equal(await evaluate(() => document.querySelector('#sidebar-toggle').getAttribute('aria-expanded')), 'false');
  await click('#sidebar-toggle'); await visible('#studio-layout > #project-sidebar .tree-row');
  await click(row(book));
  await visible('main > #inspector #task-name');
  assert.equal(await evaluate(() => document.querySelector('#task-name').value), 'Unsaved caller name');
  assert.ok(await evaluate(() => document.querySelector('#project-sidebar').getBoundingClientRect().width > 0));
  await cdp('Emulation.setDeviceMetricsOverride', {width:1440,height:900,deviceScaleFactor:1,mobile:false});
  await visible(row(book));
  // Restore the original temporary checkout through the project picker's unsaved-work review.
  await evaluate(name => {projectPicker.choosePath(name);return true;}, project);
  await visible('#folder-discard'); await click('#folder-discard');
  await until(() => evaluate(name => document.querySelector('#project-label')?.textContent === name &&
    !!document.querySelector('#file-tree [aria-current=page]'), path.basename(project)), 'original project restored');
  console.log('Passed explorer navigation, nested creation, source and form drafts, selective save, removal preview, stale revision, undo and the docked desktop layout.');
};
