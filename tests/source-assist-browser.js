'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');

module.exports=async function checkSourceAssistance({folder,project,click,fill,visible,until,evaluate,cdp}){
  const checkout=path.join(folder,'Source assistance');
  const template='templates/site.j2',site='site.yml';
  await fs.mkdir(path.join(checkout,'templates'),{recursive:true});
  await fs.mkdir(path.join(checkout,'vars'),{recursive:true});
  const original='- hosts: localhost\n  vars_files: [vars/east.yml, vars/west.yml]\n  tasks:\n    - name: Show region\n      ansible.builtin.debug:\n        msg: "{{ deploy_region }}"\n';
  await fs.writeFile(path.join(checkout,site),original);
  const collection=path.join(checkout,'collections','ansible_collections','studio','sample');
  await fs.mkdir(path.join(collection,'plugins','modules'),{recursive:true});
  await fs.writeFile(path.join(collection,'galaxy.yml'),'namespace: studio\nname: sample\nversion: 1.0.0\n');
  await fs.writeFile(path.join(collection,'plugins','modules','configure.py'),
    'DOCUMENTATION = """\nmodule: configure\nshort_description: Configure item\noptions:\n  state:\n    type: str\n    choices: [ready, pending]\n  config:\n    type: dict\n    suboptions:\n      region: {type: str}\n"""\n');
  await fs.writeFile(path.join(checkout,'vars/east.yml'),'# east\ndeploy_region: East\n');
  await fs.writeFile(path.join(checkout,'vars/west.yml'),'# west\n# labels\ndeploy_region: West\n');
  await fs.writeFile(path.join(checkout,template),'{{ deploy_region }}\n');
  await evaluate(n=>{projectPicker.choosePath(n);return true;},checkout);
  await until(()=>evaluate(()=>document.querySelector('#project-label')?.textContent==='Source assistance' && !document.querySelector('header').inert),'open source fixture');
  await evaluate(n=>projectExplorer.openSource(n),site);
  const source='#explorer-source', pane='#source-pane', tools=pane+' .assist-tools', list=source+'-assist';
  async function key(key,code,vk,modifiers=0) {
    for(const type of ['keyDown','keyUp'])await cdp('Input.dispatchKeyEvent',{type,key,code,windowsVirtualKeyCode:vk,modifiers});
  }
  async function caret(field,token){
    await evaluate((id,part)=>{const f=document.querySelector(id),at=f.value.indexOf(part);
      if(at<0) throw Error('Missing caret target '+part);f.focus();f.setSelectionRange(at+part.length,at+part.length);},field,token);
  }
  await caret(source,'- hosts');await key('g','KeyG',71,2);await visible(list+'-line');
  await fill(list+'-line','6:9');await key('Enter','Enter',13);
  assert.equal(await evaluate(s=>{const f=document.querySelector(s);return f.value.slice(f.selectionStart,f.selectionEnd);},source),'m');
  await fill(source,original.replace('ansible.builtin.debug:', 'ansible.builtin.deb'));
  await caret(source,'ansible.builtin.deb');await key(' ','Space',32,2);
  await visible(list+' [role=option]');
  assert.match(await evaluate(s=>document.querySelector(s+' [aria-selected=true]').textContent,list),/ansible\.builtin\.debug/);
  await key('Enter','Enter',13);
  assert.match(await evaluate(s=>document.querySelector(s).value,source),/ansible\.builtin\.debug: /);
  await fill(source,original.replace('msg: "{{ deploy_region }}"','ms'));
  await caret(source,'        ms');await key(' ','Space',32,2);await visible(list+' [role=option]');
  assert.match(await evaluate(s=>document.querySelector(s).textContent,list),/msg/);
  await key('Tab','Tab',9);assert.match(await evaluate(s=>document.querySelector(s).value,source),/        msg: /);
  await key('z','KeyZ',90,2);assert.match(await evaluate(s=>document.querySelector(s).value,source),/        ms\n$/);
  await fill(source,original.replace('deploy_region }}','deploy_r }}'));await caret(source,'{{ deploy_r');
  await click(tools+' button[title^="Show completions"]');await visible(list+' [role=option]');
  assert.match(await evaluate(s=>document.querySelector(s).textContent,list),/deploy_region.*2 definitions/);
  await key('Enter','Enter',13);
  assert.equal(await evaluate(s=>document.querySelector(s).value,source),original);
  await caret(source,'{{ deploy_region');await key('F12','F12',123);await visible(list+' button');
  assert.match(await evaluate(s=>document.querySelector(s).textContent,list),/vars\/east.yml.*line 2.*vars\/west.yml.*line 3/);
  await click(list+' button:nth-child(2)');
  await until(()=>evaluate(()=>projectExplorer.sourcePath==='vars/west.yml'),'open selected variable definition');
  assert.equal(await evaluate(s=>{const f=document.querySelector(s);return f.value.slice(f.selectionStart,f.selectionEnd);},source),'deploy_region: West');
  await evaluate(n=>projectExplorer.openSource(n),site);
  await fill(source,'- hosts: all\n  tasks:\n    - studio.sample.configure:\n        state: pen\n        config:\n          reg\n');
  await caret(source,'state: pen');await key(' ','Space',32,2);await visible(list+' [role=option]');
  assert.match(await evaluate(s=>document.querySelector(s).textContent,list),/pending/);await key('Enter','Enter',13);
  await caret(source,'          reg');await key(' ','Space',32,2);await visible(list+' [role=option]');await key('Enter','Enter',13);
  assert.match(await evaluate(s=>document.querySelector(s).value,source),/config:\n          region: /);
  // Typing a prefix offers a completion, while an ordinary Enter still inserts an indented line.
  await fill(source,'- hosts: all\n  tasks:\n    - studio.sample.configure:\n        state: pe');await caret(source,'state: pe');
  await cdp('Input.insertText',{text:'n'});await visible(list+' [role=option]');
  assert.match(await evaluate(s=>document.querySelector(s).textContent,list),/pending/);
  await key('Enter','Enter',13);assert.match(await evaluate(s=>document.querySelector(s).value,source),/state: pen\n        $/);
  await fill(source,'- debug:\n    msg: value\n');await evaluate(s=>{const f=document.querySelector(s);f.focus();f.setSelectionRange(0,f.value.length);},source);
  await key(']','BracketRight',221,2);assert.equal(await evaluate(s=>document.querySelector(s).value,source),'  - debug:\n      msg: value\n');
  await key('[','BracketLeft',219,2);assert.equal(await evaluate(s=>document.querySelector(s).value,source),'- debug:\n    msg: value\n');
  await fill(source,'- hosts: all\n  tasks:\n    - studio.sample.configure: {state: unknown}\n');
  await click(tools+' button[title^="Check this"]');await visible(list+' button');
  assert.match(await evaluate(s=>document.querySelector(s).textContent,list),/Documented choices.*ready, pending/);
  const colored=await evaluate(()=>{const f=document.querySelector('#explorer-source'),pre=document.querySelector('#source-pane .assist-highlight pre');
    return [f.value,pre.textContent,getComputedStyle(pre).backgroundColor,!!pre.querySelector('.assist-token-key')];});
  assert.equal(colored[0],colored[1]);assert.equal(colored[2],'rgba(0, 0, 0, 0)');assert.equal(colored[3],true);
  await cdp('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:false});
  await until(()=>evaluate(()=>document.documentElement.scrollWidth>=1120 && document.querySelector('#explorer-source').clientWidth>390),'desktop source editor at a narrow window width');
  await cdp('Emulation.setDeviceMetricsOverride',{width:1440,height:900,deviceScaleFactor:1,mobile:false});
  // A slow suggestion request for a previous file must never repaint the editor that replaced it.
  await fill(source,original.replace('deploy_region }}','late_pref }}'));await caret(source,'{{ late_pref');
  await evaluate(()=>{const original=window.fetch;window.__assistFetch=original;
    window.fetch=async (url,args)=>{if(String(url).endsWith('/source-symbols')){
      window.__assistWaiting=true;await new Promise(r=>setTimeout(r,450));
    }return original(url,args);};});
  await key(' ','Space',32,2);await until(()=>evaluate(()=>window.__assistWaiting),'pending symbol request');
  await evaluate(n=>projectExplorer.openSource(n),template);
  await new Promise(r=>setTimeout(r,500));
  assert.equal(await evaluate(()=>document.querySelector('#explorer-source-assist').hidden),true);
  await evaluate(()=>{window.fetch=window.__assistFetch;delete window.__assistFetch;delete window.__assistWaiting;});
  // The dialog owns its own source field, with the same completion and draft history.
  await evaluate(n=>workbench.navigate(n),template);await visible('#work-source');
  await fill('#work-source','{{ deploy_reg | upp }}');await caret('#work-source','| upp');
  await key(' ','Space',32,2);await visible('#work-source-assist [role=option]');
  await key('Enter','Enter',13);
  assert.equal(await evaluate(()=>document.querySelector('#work-source').value),'{{ deploy_reg | upper }}');
  await fill('#work-source','Heading\n{{ deploy_region. }}\n');
  await until(()=>evaluate(()=>document.querySelector('.work-editor .assist-state').textContent.includes('1 syntax issue')),'Jinja diagnostics');
  await click('.work-editor button.assist-state');await click('#work-source-assist button');
  assert.equal(await evaluate(()=>{const f=document.querySelector('#work-source');return f.value.slice(0,f.selectionStart).split('\n').length;}),2);
  await fill('#work-source','{{ missing_source_setting }}\n');
  await click('.work-editor .assist-tools button[title^="Check this"]');await visible('#work-source-assist button');
  assert.match(await evaluate(()=>document.querySelector('#work-source-assist').textContent),/missing_source_setting/i);
  assert.equal(await fs.readFile(path.join(checkout,template),'utf8'),'{{ deploy_region }}\n');
  await click('#work-close');
  await evaluate(n=>{projectPicker.choosePath(n);return true;},project);
  await visible('#folder-discard');await click('#folder-discard');
  await until(()=>evaluate(n=>document.querySelector('#project-label')?.textContent===n && !!document.querySelector('#file-tree [aria-current=page]'),path.basename(project)),'restore initial checkout');
  console.log('Passed both source editors: module, argument, filter and variable completions, undo, multiple definitions and live line diagnostics.');
};
