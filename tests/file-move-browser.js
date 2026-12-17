'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');

module.exports=async function checkFileMove({folder,project,click,fill,visible,until,evaluate,cdp}){
  const checkout=path.join(folder,'Move project'),old='tasks/shared.yml',dest='shared/renamed.yml';
  await fs.mkdir(path.join(checkout,'tasks'),{recursive:true});
  const caller='- hosts: localhost\n  tasks:\n    - name: Call shared\n      import_tasks: tasks/shared.yml  # keep\n';
  const shared='- name: Do work\r\n  import_tasks: child.yml\r\n';
  await fs.writeFile(path.join(checkout,'site.yml'),caller);
  await fs.writeFile(path.join(checkout,old),shared);
  await fs.writeFile(path.join(checkout,'tasks/child.yml'),'- debug: {}\n');
  await fs.writeFile(path.join(checkout,'tasks/dynamic.yml'),'- include_tasks: "{{ phase }}.yml"\n');
  await fs.writeFile(path.join(checkout,'elsewhere.j2'),'saved');
  async function pick(name){
    await fill('#tree-filter',name);await click('#file-tree [data-path="'+name+'"]');
    await until(()=>evaluate(n=>document.querySelector('#file-tree [aria-current=page]')?.dataset.path===n &&
      !document.querySelector('header').inert,name),'selected '+name);
  }
  await evaluate(n=>{projectPicker.choosePath(n);return true;},checkout);
  await until(()=>evaluate(()=>document.querySelector('#project-label')?.textContent==='Move project' &&
    !!document.querySelector('#file-tree [aria-current=page]')),'open move project');
  await fill('#task-name','Caller draft saved with move');
  await pick('elsewhere.j2');await fill('#explorer-source','keep this unsaved');
  await pick(old);await click('#tree-move');await visible('#move-dialog[open]');
  assert.equal(await evaluate(()=>{const e=document.querySelector('#move-destination');return e.value.slice(e.selectionStart,e.selectionEnd);}),
    'shared');
  await fill('#move-destination','site.yml');await click('#move-check');await visible('#move-error');
  assert.match(await evaluate(()=>document.querySelector('#move-error').textContent),/already uses/);
  await fill('#move-destination',dest);await click('#move-check');await visible('#move-preview details');
  assert.match(await evaluate(()=>document.querySelector('#move-preview').textContent),/Drafts saved with this move.*site.yml/s);
  assert.equal(await evaluate(()=>document.querySelector('#move-apply').disabled),true);
  await fs.writeFile(path.join(checkout,'added.yml'),caller);
  await click('#move-ack');await click('#move-apply');await visible('#move-error');
  assert.match(await evaluate(()=>document.querySelector('#move-error').textContent),/changed/);
  assert.equal(await fs.readFile(path.join(checkout,old),'utf8'),shared);
  await click('#move-check');await visible('#move-preview details');
  assert.match(await evaluate(()=>document.querySelector('#move-preview').textContent),/added.yml/);
  await click('#move-ack');await click('#move-apply');
  await until(()=>evaluate(n=>document.querySelector('#file-tree [aria-current=page]')?.dataset.path===n,dest),'selected moved file');
  assert.equal(await fs.readFile(path.join(checkout,dest),'utf8'),shared.replace('child.yml','../tasks/child.yml'));
  assert.equal(await fs.readFile(path.join(checkout,'site.yml'),'utf8'),caller.replace('Call shared','Caller draft saved with move').replace(old,dest));
  assert.equal(await fs.readFile(path.join(checkout,'added.yml'),'utf8'),caller.replace(old,dest));
  assert.equal(await fs.readFile(path.join(checkout,'elsewhere.j2'),'utf8'),'saved');
  assert.deepEqual(await evaluate(()=>pendingFiles()),['elsewhere.j2']);
  await evaluate(n=>document.querySelector('#file-tree [data-path="'+n+'"]').focus(),dest);
  for(const type of ['keyDown','keyUp'])await cdp('Input.dispatchKeyEvent',{type,key:'F2',code:'F2',windowsVirtualKeyCode:113});
  await visible('#move-dialog[open]');await click('#move-dialog [data-close]');
  // Focus an unopened file in the docked Explorer while its caller remains in the source editor.
  await evaluate(n=>projectExplorer.openSource(n),dest);
  await cdp('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:false});
  await evaluate(()=>projectExplorer.show('files'));await visible('#studio-layout > #project-sidebar .tree-row');
  await fill('#tree-filter','tasks/child.yml');
  await evaluate(()=>document.querySelector('#file-tree [data-path="tasks/child.yml"]').focus());
  for(const type of ['keyDown','keyUp'])await cdp('Input.dispatchKeyEvent',{type,key:'F2',code:'F2',windowsVirtualKeyCode:113});
  await visible('#move-dialog[open]');
  assert.equal(await evaluate(()=>document.querySelector('#sidebar-toggle').getAttribute('aria-expanded')),'true');
  await fill('#move-destination','tasks/Child.yml');await click('#move-check');await visible('#move-preview details');
  await click('#move-ack');await click('#move-apply');
  await until(()=>evaluate(()=>document.querySelector('#explorer-source').value.includes('../tasks/Child.yml')),'active caller refreshed');
  assert.equal(await evaluate(()=>projectExplorer.sourcePath),dest);
  assert.deepEqual(await evaluate(()=>pendingFiles()),['elsewhere.j2']);
  assert.ok((await fs.readdir(path.join(checkout,'tasks'))).includes('Child.yml'));
  await cdp('Emulation.setDeviceMetricsOverride',{width:1440,height:900,deviceScaleFactor:1,mobile:false});
  await fill('#tree-filter',dest);
  await evaluate(n=>{document.querySelector('#explorer-source').setSelectionRange(4,8);
    document.querySelector('#file-tree [data-path="'+n+'"]').focus();},dest);
  for(const type of ['keyDown','keyUp'])await cdp('Input.dispatchKeyEvent',{type,key:'F2',code:'F2',windowsVirtualKeyCode:113});
  await visible('#move-dialog[open]');await fill('#move-destination','shared/configure.yml');
  await click('#move-check');await visible('#move-preview details');await click('#move-ack');await click('#move-apply');
  await until(()=>evaluate(()=>projectExplorer.sourcePath==='shared/configure.yml'),'renamed file still in source mode');
  assert.equal(await evaluate(()=>document.querySelector('#explorer-source').selectionStart),4);
  await evaluate(n=>{projectPicker.choosePath(n);return true;},project);
  await visible('#folder-discard');await click('#folder-discard');
  await until(()=>evaluate(n=>document.querySelector('#project-label')?.textContent===n &&
    !!document.querySelector('#file-tree [aria-current=page]'),path.basename(project)),'original project restored');
  console.log('Passed Explorer file move, stale preview, manual references, dirty caller and independent draft retention.');
};
