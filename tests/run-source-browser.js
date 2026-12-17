'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const crypto=require('node:crypto');

module.exports=async function checkRunSource({project,click,visible,until,evaluate,runtime}){
  const filename='studio-history-source.yml',file=path.join(project,filename);
  const original='- hosts: localhost\n  gather_facts: false\n  tasks:\n    - name: Recorded failure\n      fail: {msg: original}\n';
  const revision=crypto.createHash('sha256').update(original).digest('hex');
  const current='# Inserted above original task\n'+original;
  const digest=crypto.createHash('sha256').update(current).digest('hex');
  const button=(scope,title)=>until(()=>evaluate((s,t)=>{
    const node=[...document.querySelectorAll(s+' button')].find(b=>b.textContent.startsWith(t)&&!b.disabled);
    if(!node) return false;node.click();return true;
  },scope,title),title);
  let id;
  try{
    await fs.writeFile(file,original);
    if(runtime){
      id=await evaluate(async (playbook,rt)=>(await api('job-launch',{playbook,runtime:rt,inventory:'localhost,',mode:'run'})).id,filename,runtime);
      await until(()=>evaluate(async id=>(await api('job-status',{id})).status==='failed',id),'recorded failure');
    }else{
      id='run-source-fixture';
      await evaluate((id,path,revision,original,digest)=>{
        const originalFetch=window.fetch;window.restoreRunSource=()=>{window.fetch=originalFetch;};
        const event={eventId:1,outcome:'failed',host:'localhost',task:'Recorded failure',path,line:4,
          failure:{message:'original'},sourceStatus:'Read by Ansible',sourceRevisions:[revision]};
        window.fetch=async (url,opts)=>{
          const data=opts?.body?JSON.parse(opts.body):{};
          if(url==='/api/job-status' && data.id===id) return Response.json({id,status:'failed',kind:'playbook',events:[event],sourceRecord:{entry:path}});
          if(url==='/api/job-source' && data.id===id) return Response.json({path,revision,text:original,currentState:'changed',diff:'+# Inserted above original task'});
          if(url==='/api/job-rerun-preview' && data.id===id) return Response.json({entry:path,entryRevision:digest,changed:[path],compared:1,fingerprint:'fixture'});
          const res=await originalFetch(url,opts);
          if(url==='/api/job-options'){
            const options=await res.json();options.jobs.push({id,status:'failed',kind:'playbook'});return Response.json(options);
          }
          return res;
        };
      },id,filename,revision,original,digest);
    }
    await fs.writeFile(file,current);
    await evaluate(id=>{executionUI.showRun(id);},id);
    await until(()=>evaluate(()=>{const d=document.querySelector('.work-failure');if(!d)return false;d.open=true;return true;}),'failure link');
    await button('.work-failure','Open task source');
    const selector='textarea[aria-label="Recorded source for '+filename+'"]';await visible(selector);
    const saved=await evaluate(s=>{const n=document.querySelector(s);return {text:n.value,readonly:n.readOnly,line:n.value.slice(n.selectionStart,n.selectionEnd),meta:n.closest('dialog').textContent};},selector);
    assert.equal(saved.text,original);assert.equal(saved.readonly,true);assert.match(saved.line,/name: Recorded failure/);
    assert.ok(saved.meta.includes(revision));assert.ok(saved.meta.includes('Read by Ansible'));
    await evaluate(()=>{document.querySelector('.run-source-dialog details').open=true;});
    assert.match(await evaluate(()=>document.querySelector('.run-source-dialog details').textContent),/\+# Inserted above original task/);
    await button('.run-source-dialog','Close');
    await evaluate(()=>{const n=document.querySelector('[aria-label="Filter host"]');n.value='localhost';n.dispatchEvent(new Event('change'));});
    await button('#work-body','Rerun entry playbook for localhost');
    await visible('dialog[aria-label="Rerun current saved sources"]');
    const plan=await evaluate(()=>document.querySelector('.run-source-dialog').textContent);
    assert.ok(plan.includes(digest));assert.ok(plan.includes('Changed or unavailable since this run · '+filename));
    await button('.run-source-dialog','Close');
    if(!runtime){
      await evaluate((id,path,rev)=>{runSource.open(id,{path,line:4,sourceStatus:'Ansible read multiple revisions',sourceRevisions:[rev,'a'.repeat(64)]});},id,filename,revision);
      await visible('select[aria-label="Source revision read by Ansible"]');
      assert.equal(await evaluate(()=>!!document.querySelector('.run-source-dialog textarea')),false);
      await evaluate(rev=>{const s=document.querySelector('.run-source-dialog select');s.value=rev;s.dispatchEvent(new Event('change'));},revision);
      await visible(selector);
      await button('.run-source-dialog','Close');
    }
    await click('#work-close');
    console.log('Passed immutable historical source, highlighted original line, current comparison and rerun revision.');
  }finally{
    await fs.unlink(file).catch(()=>{});
    if(!runtime) await evaluate(()=>{window.restoreRunSource?.();delete window.restoreRunSource;});
  }
};
