'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');

module.exports=async function checkIniInventories({project,click,visible,until,evaluate,runtime}){
  const prefix='studio-inventory-fixture', book=prefix+'.yml', lab=prefix+'-lab.ini', prod=prefix+'-prod.ini';
  const custom=prefix+'-hosts', files=[book,lab,prod,custom];
  const button=async title=>until(()=>evaluate(t=>{
    const button=[...document.querySelectorAll('#work-body button')].find(b=>b.textContent===t&&!b.disabled);
    if(!button)return false;button.click();return true;
  },title),title);
  const select=async (label,value)=>evaluate((l,v)=>{
    const node=document.querySelector('[aria-label="'+l+'"]');
    if(!node || ![...node.options].some(o=>o.value===v)) throw Error('Missing option '+v);
    node.value=v;node.dispatchEvent(new Event('change',{bubbles:true}));
  },label,value);
  try{
    await fs.writeFile(path.join(project,book),'- name: Inventory check\n  hosts: workers\n  gather_facts: false\n  tasks:\n    - name: Show selected host\n      ansible.builtin.debug: {msg: "{{ inventory_hostname }}"}\n');
    for(const [name,host] of [[lab,'lab01'],[prod,'prod01'],[custom,'custom01']])
      await fs.writeFile(path.join(project,name),'[workers]\n'+host+' ansible_connection=local\n');
    if(!runtime){
      await evaluate((lab,prod,custom)=>{
        const original=window.fetch,jobs=new Map();window.restoreInventory=()=>{window.fetch=original;};
        window.fetch=async (url,options)=>{
          const data=options?.body?JSON.parse(options.body):{};
          if(url==='/api/job-launch'||url==='/api/workspace-validate'){
            const host={[lab]:'lab01',[prod]:'prod01',[custom]:'custom01'}[data.inventory];
            if(!host) throw Error('Unexpected inventory '+data.inventory);
            const id='ini-browser-'+jobs.size,validation=url.endsWith('validate'),preview=data.mode==='targets'||validation;
            const coverage={preview,message:'Matched inventory hosts.',plays:[{name:'Inventory check',hosts:[host],hostCount:1,executed:1,skipped:0}]};
            jobs.set(id,{id,kind:validation?'validation':preview?'targets':'playbook',status:'successful',coverage,events:[],
              inventory:{label:data.inventory,path:data.inventory,format:'INI'}});return Response.json({id});
          }
          if(url==='/api/job-status' && jobs.has(data.id)) return Response.json(jobs.get(data.id));
          const response=await original(url,options);
          if(url==='/api/job-options'){
            const result=await response.json();result.jobs.unshift(...[...jobs.values()].reverse());return Response.json(result);
          }
          return response;
        };
      },lab,prod,custom);
    }
    await evaluate(()=>{workbench.openTab('Run');});await visible('[aria-label="Inventory"]');
    const paths=await evaluate(()=>[...document.querySelector('[aria-label="Inventory"]').options].map(o=>o.value));
    assert.ok(paths.includes(lab)&&paths.includes(prod));assert.ok(!paths.includes(custom));
    for(const [tab,inv,host,action] of [['Run',lab,'lab01','Preview targets'],['Run',prod,'prod01','Check'],
      ['Run',lab,'lab01','Run'],['Problems',prod,'prod01','Run syntax check and lint'],['Run',custom,'custom01','Preview targets']]){
      await evaluate(tab=>{workbench.openTab(tab);},tab);await visible('[aria-label="Inventory"]');
      await select('Saved entry playbook',book);
      if(runtime) await select('Runtime',runtime);
      if(inv===custom){
        await select('Inventory',':project-inventory:');await visible('[aria-label="Project inventory path"]');
        await evaluate(name=>{const n=document.querySelector('[aria-label="Project inventory path"]');n.value=name;n.dispatchEvent(new Event('change',{bubbles:true}));},custom);
      }else await select('Inventory',inv);
      await button(action);
      await until(()=>evaluate((name,alias)=>{
        const n=[...document.querySelectorAll('[data-job-inventory]')].find(x=>x.dataset.jobInventory===name);
        const box=n?.parentElement;
        if(!box || box.querySelector('h3')?.textContent.endsWith('running')) return false;
        const play=[...box.querySelectorAll('details')].find(x=>x.querySelector('summary')?.textContent.includes('matched host') && x.textContent.includes(alias));
        if(!play)return false;play.open=true;return true;
      },inv,host),action+' used '+inv+' and matched '+host);
      if(tab==='Run') assert.ok(await evaluate(n=>document.querySelector('[aria-label="Run history"]').selectedOptions[0].textContent.includes(n),inv));
    }
    await select('Inventory','');
    if(!runtime) await evaluate(()=>{window.restoreInventory();delete window.restoreInventory;});
    await click('#work-close');
    console.log('Passed INI discovery, validation, target preview, check, run, recorded selection and manual project inventory paths.');
  }finally{
    await Promise.all(files.map(name=>fs.unlink(path.join(project,name)).catch(()=>{})));
    if(!runtime) await evaluate(()=>{window.restoreInventory?.();delete window.restoreInventory;});
  }
};
