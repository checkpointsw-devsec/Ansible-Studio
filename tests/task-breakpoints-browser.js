'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');

module.exports=async function checkBreakpoints({folder,project,click,fill,choose,visible,until,evaluate,cdp,runtime}){
  const checkout=path.join(folder,'Task breakpoints'),file='tasks/write.yml', inventory='inventories/lab/hosts.yml';
  async function write(name,text){const p=path.join(checkout,name);await fs.mkdir(path.dirname(p),{recursive:true});await fs.writeFile(p,text);}
  await write('entry.yml','- hosts: web\n  gather_facts: false\n  vars: {enabled: true, region: west}\n  tasks:\n    - import_tasks: tasks/write.yml\n');
  const source='- name: Write host marker\n  ansible.builtin.copy:\n    content: "{{ region }}"\n    dest: "{{ playbook_dir }}/{{ inventory_hostname }}.txt"\n  when: enabled\n';
  await write(file,source);
  await write(inventory,'web:\n  hosts:\n    east: {ansible_connection: local}\n    west: {ansible_connection: local}\n');
  const field=s=>'[aria-label="'+s+'"]';
  const button=(text,scope='#work-body')=>until(()=>evaluate((t,s)=>{
    const b=[...document.querySelectorAll(s+' button')].find(x=>x.textContent===t && !x.disabled);
    if(!b)return false;b.click();return true;
  },text,scope),text);
  const phase=s=>until(()=>evaluate(t=>[...document.querySelectorAll('#work-body h3')].some(n=>n.textContent.includes(t)),s),s);
  await evaluate(n=>{projectPicker.choosePath(n);return true;},checkout);
  await until(()=>evaluate(()=>document.querySelector('#project-label')?.textContent==='Task breakpoints' && !document.querySelector('header').inert),'open breakpoint project');
  if(!runtime){
    await evaluate(()=>{
      const real=window.fetch,jobs=new Map();
      window.releaseBreakMock=()=>{window.fetch=real;};
      window.fetch=async (url,options)=>{
        const req=options?.body?JSON.parse(options.body):{};
        const response=v=>new Response(JSON.stringify(v),{headers:{'Content-Type':'application/json'}});
        if(url==='/api/job-options'){
          const data=await (await real(url,options)).json();data.jobs=[...jobs.values()].reverse();return response(data);
        }
        if(url==='/api/job-launch' && req.breakpoints?.length){
          const p=req.breakpoints[0],id='ui-break-'+jobs.size;
          if(p.host!=='west'||!p.watch.includes('enabled'))throw Error('Incorrect breakpoint selection');
          jobs.set(id,{id,kind:'playbook',status:'running',pauseKind:'breakpoint',pauseId:'ab'.repeat(16),
            inventory:{path:req.inventory,label:req.inventory},events:[{eventId:1,outcome:'breakpoint',task:'Write host marker',host:p.host,
            path:p.path,line:p.line,watch:[{name:'enabled',state:'available',value:true},{name:'region',state:'available',value:'west'},
            {name:'late_value',state:'undefined'},{name:'service_token',state:'protected'}]}]});
          return response({id});
        }
        const job=jobs.get(req.id);
        if(job && (url==='/api/job-status' || url==='/api/job-pause'))return response(job);
        if(job && (url==='/api/job-resume'||url==='/api/job-cancel')){
          job.pauseId=null;job.pauseKind=null;job.status=url.endsWith('cancel')?'cancelled':'successful';return response({});
        }
        return real(url,options);
      };
    });
  }
  try{
    await evaluate(p=>workbench.navigate(p,3),file);await visible('#work-source');await button('Breakpoint');
    await visible(field('Only pause for host'));
    assert.match(await evaluate(()=>document.querySelector('[aria-label="Watch variables"]').value),/enabled/);
    await fill(field('Only pause for host'),'west');await fill(field('Watch variables'),'enabled, region, late_value, service_token');
    await button('Update breakpoint');await until(()=>evaluate(()=>document.querySelector('.breakpoint-row')?.textContent.includes('west')),'save host filter');
    await choose(field('Inventory'),inventory);if(runtime)await choose(field('Runtime'),runtime);
    await button('Run with breakpoints');await visible('[aria-label="Run history"]');
    await evaluate(()=>workbench.openTab('Files'));await visible('#work-source');
    await until(()=>evaluate(()=>{const b=[...document.querySelectorAll('#toast button')].find(x=>x.textContent==='Inspect pause');if(!b)return false;b.click();return true;}),'inspect breakpoint notification from another tab');
    await phase('paused before task');await visible('.breakpoint-event[open]');
    assert.match(await evaluate(()=>document.querySelector('.breakpoint-watches').textContent),/enabled(?: · when)?true.*region"west".*late_valueUndefined.*service_tokenProtected/);
    if(runtime)assert.equal(await fs.stat(path.join(checkout,'west.txt')).then(()=>true,()=>false),false);
    await button('Continue task');await phase('successful');
    if(runtime)assert.equal(await fs.readFile(path.join(checkout,'west.txt'),'utf8'),'west');
    await button('Check with breakpoints');await phase('paused before task');await button('Cancel');await phase('cancelled');
    await write(file,'# review note\n'+source);
    await evaluate(()=>workbench.openTab('Run'));await visible('.breakpoint-row small');
    await until(()=>evaluate(()=>document.querySelector('.breakpoint-row').textContent.includes('Source changed')),'stale source shown');
    assert.equal(await evaluate(()=>[...document.querySelectorAll('.task-breakpoints button')].find(x=>x.textContent==='Run with breakpoints').disabled),true);
    await button('Edit','.breakpoint-list');await button('Update breakpoint');
    await until(()=>evaluate(()=>document.querySelector('.breakpoint-row').textContent.includes('line 2') && !document.querySelector('.breakpoint-row').textContent.includes('Source changed')),'refresh saved task');
    await cdp('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:false});
    assert.ok(await evaluate(()=>{const e=document.querySelector('#work-body');return e.scrollWidth<=e.clientWidth+1;}));
    await cdp('Emulation.setDeviceMetricsOverride',{width:1440,height:900,deviceScaleFactor:1,mobile:false});
    await button('Remove','.breakpoint-list');
    assert.match(await evaluate(()=>document.querySelector('.task-breakpoints>summary').textContent),/\(0\)/);
    await click('#work-close');
    await evaluate(p=>projectExplorer.openSource(p),file);await visible('#explorer-source');
    await evaluate(()=>{const n=document.querySelector('#explorer-source');n.focus();n.setSelectionRange(n.value.indexOf('content:'),n.value.indexOf('content:'));});
    for(const type of ['keyDown','keyUp'])await cdp('Input.dispatchKeyEvent',{type,key:'F9',code:'F9',windowsVirtualKeyCode:120});
    await visible('.breakpoint-row');assert.match(await evaluate(()=>document.querySelector('.breakpoint-row').textContent),/Write host marker.*line 2/);
    await button('Remove','.breakpoint-list');await click('#work-close');
    await evaluate(p=>projectExplorer.openFile(p,'playbooks'),file);await visible('#steps .step');await click('#steps .step');
    await button('Set task breakpoint','#settings');await visible('.breakpoint-row');
    assert.match(await evaluate(()=>document.querySelector('.breakpoint-row').textContent),/Write host marker/);
    await button('Remove','.breakpoint-list');await click('#work-close');
  }catch(error){
    const details=await evaluate(()=>({tool:workbench.activeTab,feedback:document.querySelector('#work-feedback')?.textContent,
      notices:document.querySelector('#toast')?.textContent,headings:[...document.querySelectorAll('#work-body h3')].map(e=>e.textContent)}));
    throw new Error(error.message+' '+JSON.stringify(details),{cause:error});
  }finally{
    if(runtime){
      await evaluate(async()=>{
        const {jobs}=await api('job-options');
        await Promise.all(jobs.filter(j=>j.status==='running').map(j=>api('job-cancel',{id:j.id})));
      });
      await until(()=>evaluate(async()=>!(await api('job-options')).jobs.some(j=>j.status==='running')),'finish temporary breakpoint jobs');
    }
    await evaluate(()=>{window.releaseBreakMock?.();delete window.releaseBreakMock;});
    await evaluate(n=>{projectPicker.choosePath(n);return true;},project);
    await until(()=>evaluate(n=>document.querySelector('#project-label')?.textContent===n && !!document.querySelector('#file-tree [aria-current=page]'),path.basename(project)),'restore initial checkout');
  }
  console.log('Passed task breakpoints from source, host watch values, Continue, Cancel, stale source and desktop controls'+(runtime?' with real Ansible.':'.'));
};