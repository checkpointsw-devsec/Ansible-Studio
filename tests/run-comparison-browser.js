'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const http=require('node:http');
const {execFileSync}=require('node:child_process');

module.exports=async function checkRunComparison({folder,project,click,fill,choose,visible,until,evaluate,cdp,runtime}){
  const checkout=path.join(folder,'AWX run comparison'), file='tasks/check.yml';
  await fs.mkdir(path.join(checkout,'tasks'),{recursive:true});
  await fs.writeFile(path.join(checkout,'site.yml'),'- name: Deploy\n  hosts: localhost\n  gather_facts: false\n  tasks:\n    - import_tasks: tasks/check.yml\n');
  const original='- name: Prepare\n  debug: {msg: ready}\n- name: Configure service\n  debug: {msg: saved-version}\n  changed_when: true\n';
  await fs.writeFile(path.join(checkout,file),original);
  const git=(...args)=>execFileSync('git',args,{cwd:checkout,encoding:'utf8',windowsHide:true}).trim();
  git('init','-q');git('config','user.name','Studio Fixture');git('config','user.email','fixture@example.invalid');
  git('add','.');git('commit','-qm','AWX revision fixture');const sha=git('rev-parse','HEAD');
  await fs.writeFile(path.join(checkout,file),original.replace('saved-version','local-version'));
  let restricted=false;const calls=[];
  const job={id:74,status:'successful',scm_revision:sha,name:'Unity deploy',playbook:'site.yml',job_type:'run',inventory:5,
    summary_fields:{inventory:{name:'Prod cluster'},execution_environment:{name:'Production EE',image:'team/ansible:latest'}}};
  const ev=(n,task,event,line)=>({id:900+n,job:74,event:'runner_on_'+event,changed:false,counter:n,
    event_data:{task,play:'Deploy',host:'localhost',task_path:'/runner/project/'+file+':'+line,res:{}}});
  const events=[ev(1,'Prepare','ok',1),ev(2,'Configure service','skipped',3),ev(3,'Notify controller','ok',5)];
  const server=http.createServer((req,res)=>{
    const u=new URL(req.url,'http://127.0.0.1');calls.push([req.method,u.pathname]);let value,code=200;
    if(u.pathname==='/api/v2/jobs/74/')value=job;
    else if(u.pathname==='/api/v2/jobs/74/job_events/'){
      if(restricted){code=403;value={};}
      else value={results:u.searchParams.get('order_by')==='counter'?events:[...events].reverse(),next:null};
    }else if(u.pathname==='/api/v2/job_templates/')value={results:[],next:null};
    else{code=404;value={};}
    res.writeHead(code,{'Content-Type':'application/json'});res.end(JSON.stringify(value));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const field=s=>'[aria-label="'+s+'"]',press=(text,scope='#work-body')=>until(()=>evaluate((t,s)=>{
    const b=[...document.querySelectorAll(s+' button')].find(x=>x.textContent===t && !x.disabled);if(!b)return false;b.click();return true;
  },text,scope),text);
  try{
    await evaluate(n=>{projectPicker.choosePath(n);return true;},checkout);
    await until(()=>evaluate(()=>document.querySelector('#project-label')?.textContent==='AWX run comparison' && !document.querySelector('header').inert),'open AWX comparison project');
    if(!runtime){
      await evaluate((sha,file)=>{
        const local={id:'portable-run',kind:'playbook',status:'successful',started:1,entry:'site.yml',inventory:{label:'Localhost'},events:[]};
        const real=window.fetch;window.restoreCompareFixture=()=>{window.fetch=real;};
        const reply=v=>new Response(JSON.stringify(v),{headers:{'Content-Type':'application/json'}});
        window.fetch=async (url,options)=>{
          const args=options?.body?JSON.parse(options.body):{};
          if(url==='/api/job-options'){const v=await(await real(url,options)).json();v.jobs=[local];return reply(v);}
          if(url==='/api/job-history')return reply({jobs:[local]});
          if(url==='/api/job-status'&&args.id===local.id)return reply(local);
          if(url==='/api/remote-awx'&&args.operation==='compare-local'){
            if(args.local!==local.id||+args.id!==74)throw Error('Incorrect run pair');
            const a={outcome:'changed',path:file,line:3,task:'Configure service',host:'localhost',play:'Deploy'};
            const b={...a,outcome:'skipped'};
            const rows=[{kind:'Different outcome',local:a,awx:b},{kind:'Only observed in AWX',local:null,awx:{...b,task:'Notify controller',outcome:'ok'}}];
            const selected=args.kind?rows.filter(r=>r.kind===args.kind):rows;
            return reply({state:'different',first:rows[0],local:{...local,environment:'Native control node',revision:sha,dirty:true,inventory:'Localhost'},
              awx:{id:74,status:'successful',entry:'site.yml',environment:'Production EE',image:'team/ansible:latest',revision:sha,inventory:'Prod cluster'},
              localCount:2,awxCount:3,counts:{'Different outcome':1,'Only observed in AWX':1},matched:1,total:2,filtered:selected.length,
              differences:selected,hosts:['localhost'],hostOutcomes:{localhost:{local:{ok:1,changed:1},awx:{ok:2,skipped:1}}},offset:0,limit:60});
          }
          return real(url,options);
        };
      },sha,file);
    }
    await evaluate(()=>workbench.openTab('Run'));await visible(field('Inventory'));
    if(runtime){
      await choose(field('Runtime'),runtime);await choose(field('Inventory'),'localhost,');await press('Run');
      await until(()=>evaluate(()=>[...document.querySelectorAll('#work-body h3')].some(h=>h.textContent==='playbook · successful')),'complete real local run');
    }
    await press('Compare with AWX job');await visible('#work-body details summary');
    await evaluate(()=>{document.querySelector('#work-body details').open=true;});
    await fill(field('Service URL'),'http://127.0.0.1:'+server.address().port);await fill(field('Access token'),'fixture-user');
    await press('Connect');await fill(field('Existing job ID'),'74');await press('Open job');
    await visible('.run-comparison[open] [aria-label="Local run to compare"]');await press('Compare runs');
    await visible('.run-first-difference');
    assert.match(await evaluate(()=>document.querySelector('.run-first-difference').textContent),/localhost · Configure service.*Local · changed.*AWX · skipped/);
    const meta=await evaluate(()=>document.querySelector('.run-environments').textContent);
    for(const text of ['Prod cluster','Production EE','team/ansible:latest',sha,'uncommitted'])assert.ok(meta.includes(text),text);
    await evaluate(()=>{document.querySelector('.run-host-outcomes').open=true;});
    await visible('.run-host-outcomes .run-difference');
    const hosts=await evaluate(()=>document.querySelector('.run-host-outcomes').textContent);
    for(const text of ['localhost','changed','skipped'])assert.ok(hosts.includes(text),text);
    assert.equal(await evaluate(()=>document.querySelector('.run-host-outcomes .run-difference strong').textContent),'localhost');
    if(runtime){
      await press('Open local run source','.run-first-difference');await visible('.run-source-dialog textarea');
      assert.match(await evaluate(()=>document.querySelector('.run-source-dialog textarea').value),/local-version/);
      await press('Close','.run-source-dialog');
    }
    await press('Open AWX revision','.run-first-difference');await visible('.run-first-difference textarea');
    assert.match(await evaluate(()=>document.querySelector('.run-first-difference textarea').value),/saved-version/);
    await choose(field('Difference filter'),'Only observed in AWX');
    await until(()=>evaluate(()=>document.querySelector('.run-differences h4')?.textContent==='1 observed difference'),'filter run differences');
    assert.match(await evaluate(()=>document.querySelector('.run-differences').textContent),/Notify controller/);
    await cdp('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:false});
    assert.ok(await evaluate(()=>{const n=document.querySelector('#work-body');return n.scrollWidth<=n.clientWidth+1;}));
    await cdp('Emulation.setDeviceMetricsOverride',{width:1440,height:900,deviceScaleFactor:1,mobile:false});
    if(runtime){
      restricted=true;await press('Refresh run comparison');
      await until(()=>evaluate(()=>document.querySelector('.run-compare-status')?.textContent==='Comparison incomplete'),'unavailable AWX events');
      assert.match(await evaluate(()=>document.querySelector('.run-comparison').textContent),/unavailable to this account/);
    }
    assert.ok(calls.every(([method])=>method==='GET'));assert.equal(await fs.readFile(path.join(checkout,file),'utf8'),original.replace('saved-version','local-version'));
    await click('#work-close');
    console.log('Passed local-to-AWX run comparison, first per-host difference, revision sources, filters and desktop layout'+(runtime?' with real Ansible.':'.'));
  }finally{
    await evaluate(()=>{window.restoreCompareFixture?.();delete window.restoreCompareFixture;});
    if(await evaluate(()=>document.querySelector('#workbench').open))await click('#work-close');
    await evaluate(n=>{projectPicker.choosePath(n);return true;},project);
    await until(()=>evaluate(n=>document.querySelector('#project-label')?.textContent===n && !!document.querySelector('#file-tree [aria-current=page]'),path.basename(project)),'restore initial checkout');
    await new Promise(resolve=>server.close(resolve));
  }
};