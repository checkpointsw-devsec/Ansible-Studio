'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');

module.exports=async function checkEnvironmentCompare({folder,project,click,fill,choose,visible,until,evaluate,cdp}){
  const checkout=path.join(folder,'Environment comparison');
  const prod='inventories/prod/group_vars/web.yml', lab='inventories/lab/hosts.yml';
  async function write(name,text){
    const target=path.join(checkout,name);await fs.mkdir(path.dirname(target),{recursive:true});await fs.writeFile(target,text);
  }
  await write('entry.yml','- hosts: web\n  gather_facts: false\n  tasks:\n    - import_tasks: tasks/read.yml\n    - import_tasks: tasks/read.yml\n      vars: {service_port: 9090}\n');
  await write('tasks/read.yml','- name: Report port\n  ansible.builtin.debug: {var: service_port}\n');
  await write('templates/local.j2','Ungrouped work\n');
  for(const [env,port] of [['lab',8080],['prod',443]]){
    await write('inventories/'+env+'/hosts.yml','all:\n  children:\n    web:\n      hosts:\n        web01: {}\n        web02: {}\n    other:\n      hosts:\n        worker: {}\n');
    await write('inventories/'+env+'/group_vars/web.yml','# Port\nservice_port: '+port+'\n');
  }
  await write('inventories/lab/host_vars/web02.yml','service_port: 8181\n');
  const field=s=>'[aria-label="'+s+'"]', values='.environment-result pre[data-effective-value]';
  const button=text=>until(()=>evaluate(t=>{
    const b=[...document.querySelectorAll('#work-body button')].find(x=>x.textContent===t && !x.disabled);
    if(!b)return false;b.click();return true;
  },text),text);
  const state=(summary,expected)=>until(()=>evaluate((s,vals,sel)=>{
    const text=document.querySelector('.environment-summary')?.textContent;
    const values=[...document.querySelectorAll(sel)].map(n=>n.textContent);
    return text?.includes(s) && JSON.stringify(values)===JSON.stringify(vals);
  },summary,expected,values),summary+' '+expected);
  await evaluate(n=>{projectPicker.choosePath(n);return true;},checkout);
  await until(()=>evaluate(()=>document.querySelector('#project-label')?.textContent==='Environment comparison' && !document.querySelector('header').inert),'open comparison project');
  await evaluate(()=>workbench.navigate('templates/local.j2',1));await visible('#work-source');
  await fill('#work-source','Other pending work\n');
  await evaluate(()=>effectiveUI.at('tasks/read.yml',1,[0]));await visible(field('Variable'));
  await choose(field('Inventory'),lab);await visible(field('Variable'));await choose(field('Host'),'web01');await visible(field('Variable'));
  assert.equal(await evaluate(()=>document.querySelector('[aria-label=Variable]').value),'service_port');
  await button('Compare environments');
  await state('Different winning definitions',['8080','443']);
  assert.equal(await evaluate(()=>document.querySelector('[aria-label="Comparison host"]').value),'web01');
  const right=field('Comparison environment');
  await choose(field('Comparison inventory'),lab);await state('Same winning definition',['8080','8080']);
  await choose(field('Comparison host'),'web02');await state('Different winning definitions',['8080','8181']);
  await choose(field('Comparison host'),'web01');await state('Same winning definition',['8080','8080']);
  await choose(field('Comparison inventory'),'inventories/prod/hosts.yml');await state('Different winning definitions',['8080','443']);
  await click(right+' .environment-result button');await visible('#work-source');
  assert.equal(await evaluate(()=>document.querySelector('#work-source').getAttribute('aria-label')),'Source for '+prod);
  assert.equal(await evaluate(()=>{const n=document.querySelector('#work-source');return n.value.slice(0,n.selectionStart).split('\n').length;}),2);
  await fill('#work-source','# Port\nservice_port: 8080\n');await evaluate(()=>workbench.openTab('Effective value'));
  await state('Same effective value · Different winning definitions',['8080','8080']);
  await click(right+' .environment-settings summary');
  await fill(field('Comparison launch extra vars (JSON)'),'{bad');await button('Compare values');
  await until(()=>evaluate(()=>document.querySelector('#work-feedback')?.textContent.includes('Comparison launch extra vars must be valid JSON')),'invalid launch object');
  assert.equal(await evaluate(()=>document.querySelectorAll('.environment-result:not([hidden])').length),0);
  await fill(field('Comparison launch extra vars (JSON)'),'{"service_port":false}');await button('Compare values');
  await state('Different effective values',['8080','false']);
  assert.equal(await evaluate(s=>document.querySelector(s+' [data-effective-value]').dataset.effectiveValue,right),'boolean');
  await choose(field('Comparison host'),'worker');await state('undetermined',['8080']);
  assert.match(await evaluate(s=>document.querySelector(s).textContent,right),/does not target/);
  await choose(field('Comparison host'),'web01');await state('Different effective values',['8080','false']);
  await choose(field('Comparison launch inputs'),'unknown');await state('undetermined',['8080']);
  assert.match(await evaluate(s=>document.querySelector(s).textContent,right),/launch inputs are unavailable/i);
  await choose(field('Comparison launch inputs'),'known');await state('Different effective values',['8080','false']);
  await fill(field('Comparison launch extra vars (JSON)'),'{}');await button('Compare values');await state('Same effective value',['8080','8080']);
  const other=await evaluate(()=>document.querySelector('[aria-label="Comparison calling context"]').options[1].value);
  await choose(field('Comparison calling context'),other);await state('Different effective values',['8080','9090']);
  await click(right+' .environment-result details summary');assert.match(await evaluate(s=>document.querySelector(s+' .environment-result details').textContent,right),/group_vars\/web.yml/);
  await click(field('Baseline environment')+' .environment-settings summary');
  await fill(field('Baseline launch extra vars (JSON)'),'{"service_port":{"port":80,"toggles":[false],"path.name":"old"}}');
  await fill(field('Comparison launch extra vars (JSON)'),'{"service_port":{"port":443,"toggles":[0],"path.name":"new"}}');
  await button('Compare values');await visible('.environment-fields summary');await click('.environment-fields summary');
  assert.deepEqual(await evaluate(()=>[...document.querySelectorAll('.environment-field>code')].map(n=>n.textContent)),['["path.name"]','port','toggles[0]']);
  await cdp('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:false});
  assert.equal(await evaluate(()=>{
    const [a,b]=[...document.querySelectorAll('.environment-card')].map(e=>e.getBoundingClientRect());
    return b.left>=a.right && a.top===b.top && document.documentElement.scrollWidth>=1120;
  }),true);
  await cdp('Emulation.setDeviceMetricsOverride',{width:1440,height:900,deviceScaleFactor:1,mobile:false});
  await fill(field('Baseline launch extra vars (JSON)'),'{"service_port":9007199254740993}');
  await fill(field('Comparison launch extra vars (JSON)'),'{"service_port":9007199254740992}');await button('Compare values');
  await state('Different effective values',['9007199254740993','9007199254740992']);
  await evaluate(()=>{
    const real=window.fetch;let release;
    const pending=new Promise(done=>{release=done;});
    window.comparisonRace={release,restore:()=>{window.fetch=real;}};
    window.fetch=async (url,options)=>{
      const response=await real(url,options);
      if(url==='/api/workspace-effective-compare'){window.comparisonRace.ready=true;await pending;}
      return response;
    };
    workbench.openTab('Effective value');return true;
  });
  await until(()=>evaluate(()=>window.comparisonRace?.ready),'delay comparison response');
  await fill(field('Variable to compare'),'other_variable');
  await evaluate(()=>{window.comparisonRace.release();window.comparisonRace.restore();delete window.comparisonRace;});
  await until(()=>evaluate(()=>document.querySelector('.environment-summary')?.textContent.includes('Inputs changed')&&
    !document.querySelector('.environment-result:not([hidden])')),'in-flight results are hidden for changed input');
  await button('Back to single environment');await visible(field('Variable'));
  assert.equal(await evaluate(()=>document.activeElement?.dataset.compareEnvironments),'true');
  assert.equal(await evaluate(()=>document.querySelector('[aria-label=Variable]').value),'service_port');
  assert.equal(await fs.readFile(path.join(checkout,prod),'utf8'),'# Port\nservice_port: 443\n');
  assert.equal(await fs.readFile(path.join(checkout,'templates/local.j2'),'utf8'),'Ungrouped work\n');
  await click('#work-close');await evaluate(n=>{projectPicker.choosePath(n);return true;},project);
  await visible('#folder-discard');await click('#folder-discard');
  await until(()=>evaluate(n=>document.querySelector('#project-label')?.textContent===n && !!document.querySelector('#file-tree [aria-current=page]'),path.basename(project)),'restore initial checkout');
  console.log('Passed same-task environment comparison, independent hosts, launch inputs, repeated includes, source links, drafts and side-by-side results.');
};