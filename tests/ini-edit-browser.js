'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');

module.exports=async function checkIniEditor({folder,project,click,fill,choose,visible,until,evaluate,cdp,runtime}){
  const checkout=path.join(folder,'Inventory editing');
  const name='inventories/qa.ini',manual='targets-west',orig='# QA inventory\r\n[web]\r\nqa01 ansible_connection=local\r\n[web:vars]\r\nport=80\r\n';
  const revised=orig.replace('qa01','qa02').replace('port=80','port=8080');
  await fs.mkdir(path.join(checkout,'inventories'),{recursive:true});
  await fs.writeFile(path.join(checkout,name),orig);
  await fs.writeFile(path.join(checkout,manual),'[west]\nwest01\n');
  await fs.writeFile(path.join(checkout,'app.ini'),'[application]\nsize=6\n');
  await fs.writeFile(path.join(checkout,'site.yml'),'- hosts: web\n  gather_facts: false\n  tasks:\n    - name: Show host\n      debug: {var: inventory_hostname}\n');
  const field=s=>'[aria-label="'+s+'"]',source='#explorer-source';
  const press=t=>until(()=>evaluate(t=>{
    const button=[...document.querySelectorAll('#work-body button')].find(e=>e.textContent===t && !e.disabled);
    if(!button)return false;button.click();return true;
  },t),t);
  try{
    await evaluate(n=>{projectPicker.choosePath(n);return true;},checkout);
    await until(()=>evaluate(()=>document.querySelector('#project-label').textContent==='Inventory editing' &&
      !!document.querySelector('#file-tree [aria-current=page]')),'open inventory fixture');
    assert.equal(await evaluate(()=>document.querySelector('.tree-row[data-path="app.ini"]').dataset.kind),'other');
    await evaluate(()=>workbench.openTab('Run'));await visible(field('Inventory'));
    await choose(field('Inventory'),'');assert.ok(await evaluate(()=>document.querySelector('.inventory-edit').disabled));
    await choose(field('Inventory'),name);await press('Edit inventory');
    await visible(field('Edit source for '+name));await visible('#source-inventory-back');
    assert.equal(await evaluate(()=>document.querySelector('#source-format').textContent),'INI inventory');
    assert.equal(await evaluate(()=>document.querySelector('#file-tree [aria-current=page]').dataset.path),name);
    const group='#source-pane '+field('Go to inventory group');
    await choose(group,'4');
    assert.equal(await evaluate(()=>{const n=document.querySelector('#explorer-source');return n.value.slice(n.selectionStart,n.selectionEnd);}),'[web:vars]');
    assert.ok(await evaluate(()=>[...document.querySelectorAll('#source-pane .assist-tools button')].find(n=>n.textContent==='Suggest').hidden));
    const many=Array.from({length:450},(_,i)=>'[region_'+i+']').join('\n');
    await fill(source,many);await visible('#source-pane '+field('Filter inventory groups'));
    assert.equal(await evaluate(s=>document.querySelector(s).options.length,group),201);
    await fill('#source-pane '+field('Filter inventory groups'),'region_449');await choose(group,'450');
    assert.equal(await evaluate(()=>{const n=document.querySelector('#explorer-source');return n.value.slice(n.selectionStart,n.selectionEnd);}),'[region_449]');
    await click('#source-undo');
    await fill(source,revised.replaceAll('\r\n','\n'));
    await click('#source-undo');assert.match(await evaluate(()=>document.querySelector('#explorer-source').value),/qa01/);
    await click('#source-redo');assert.match(await evaluate(()=>document.querySelector('#explorer-source').value),/qa02/);
    await click('#source-inventory-back');await visible(field('Inventory'));
    assert.equal(await evaluate(()=>document.querySelector('[aria-label="Inventory"]').value),name);
    assert.ok(await evaluate(()=>document.querySelector('#work-body').textContent.includes('Unsaved inputs')));
    assert.equal(await fs.readFile(path.join(checkout,name),'utf8'),orig);
    assert.ok(await evaluate(async n=>!(n in await sourceDrafts.overlays()) && n in await sourceDrafts.overlays(true),name));
    await press('Edit inventory');await visible(field('Edit source for '+name));await click('#save');
    await visible('#work-body .work-check');await press('Save reviewed files');
    await until(async()=>await fs.readFile(path.join(checkout,name),'utf8')===revised,'saved original CRLF and comments');
    await until(()=>evaluate(()=>document.querySelector('#work-feedback').textContent.includes('Saved ')),'finished source review');
    await click('#work-close');await click('#source-inventory-back');await visible(field('Inventory'));
    if(runtime){
      await choose(field('Runtime'),runtime);await choose(field('Saved entry playbook'),'site.yml');await press('Preview targets');
      await until(()=>evaluate(()=>[...document.querySelectorAll('#work-body details')].some(n=>
        n.querySelector('summary')?.textContent.includes('matched host') && n.textContent.includes('qa02'))),'Ansible matches the edited host');
    }
    await choose(field('Inventory'),':project-inventory:');await fill(field('Project inventory path'),manual);
    await press('Edit inventory');await visible(field('Edit source for '+manual));
    await cdp('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:false});
    assert.ok(await evaluate(()=>{const n=document.querySelector('#source-pane');return n.scrollWidth<=n.clientWidth+1;}));
    await click('#source-inventory-back');await visible(field('Inventory'));
    assert.equal(await evaluate(()=>document.querySelector('[aria-label="Project inventory path"]').value),manual);
    await cdp('Emulation.setDeviceMetricsOverride',{width:1440,height:900,deviceScaleFactor:1,mobile:false});
    await press('Edit inventory');
    await until(()=>evaluate(()=>!document.querySelector('#workbench').open),'Run dialog returned to the desktop editor');
    await visible(field('Edit source for '+manual));
    const tools=await evaluate(()=>({selected:document.querySelector('#tree-selection-path').textContent,
      disabled:document.querySelector('#tree-move').disabled,kind:document.querySelector('.tree-row[aria-current=page]')?.dataset.kind}));
    assert.equal(tools.selected,manual,JSON.stringify(tools));assert.equal(tools.disabled,false,JSON.stringify(tools));
    await click('#tree-move');await visible('#move-dialog[open]');await fill('#move-destination','targets-renamed');
    await click('#move-check');await visible('#move-acknowledge:not([hidden])');await click('#move-ack');await click('#move-apply');
    await visible(field('Edit source for targets-renamed'));await click('#source-inventory-back');await visible(field('Inventory'));
    assert.equal(await evaluate(()=>document.querySelector('[aria-label="Project inventory path"]').value),'targets-renamed');
    await click('#work-close');await click('#tree-add');await visible('#explorer-new[open]');
    await choose('#explorer-new-kind','ini');await fill('#explorer-new-path','inventories/new-hosts');await click('#explorer-create');
    await visible(field('Edit source for inventories/new-hosts'));
    assert.equal(await fs.readFile(path.join(checkout,'inventories/new-hosts'),'utf8'),'[all]\n');
    await click('#tree-remove');await visible('#removal-apply');await until(()=>evaluate(()=>!document.querySelector('#removal-apply').disabled),'inventory removal review');
    await click('#removal-apply');await until(async()=>!await fs.stat(path.join(checkout,'inventories/new-hosts')).catch(()=>null),'removed inventory');
    await visible('#toast .notice-action');await click('#toast .notice-action');
    await until(async()=>!!await fs.stat(path.join(checkout,'inventories/new-hosts')).catch(()=>null),'restored inventory');
    console.log('Passed INI editing from Run and Explorer, inventory groups, draft isolation, CRLF review/save, manual paths, create/remove/undo and desktop layout'+(runtime?' with real Ansible target preview.':'.'));
  }finally{
    await cdp('Emulation.setDeviceMetricsOverride',{width:1440,height:900,deviceScaleFactor:1,mobile:false});
    await evaluate(()=>{for(const n of sourceDrafts.names())sourceDrafts.discard(n);if(document.querySelector('#workbench').open)document.querySelector('#workbench').close();});
    await evaluate(n=>{projectPicker.choosePath(n);return true;},project);
    await until(()=>evaluate(n=>document.querySelector('#project-label')?.textContent===n && !!document.querySelector('#file-tree [aria-current=page]'),path.basename(project)),'restore initial checkout');
  }
};
