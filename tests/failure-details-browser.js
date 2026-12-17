'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const http=require('node:http');

module.exports=async function checkFailureDetails({project,click,fill,visible,until,evaluate,runtime}){
  const button=title=>until(()=>evaluate(t=>{
    const b=[...document.querySelectorAll('#work-body button')].find(x=>x.textContent===t&&!x.disabled);
    if(!b)return false;b.click();return true;
  },title),title);
  const expand=title=>until(()=>evaluate(t=>{
    const b=[...document.querySelectorAll('details.work-failure')].find(x=>x.querySelector('summary').textContent.includes(t));
    if(!b)return false;b.open=true;return true;
  },title),title);
  const contents=title=>evaluate(t=>[...document.querySelectorAll('.work-failure')].find(x=>x.querySelector('summary').textContent.includes(t))?.textContent,title);
  const actual='studio-ui-failure-details.yml', local=runtime?actual:'objects.yml';
  const file=path.join(project,actual);
  const callbackEvents=[
    {eventId:1,outcome:'ignored',host:'localhost',task:'Protected task',protected:true,path:local,line:3},
    {eventId:2,outcome:'failed',host:'localhost',task:'Visible failure',path:local,line:7,
      failure:{message:'non-zero return code',rc:23,stderr:'final example error',stderrTruncated:true}}];
  if(runtime){
    await fs.writeFile(file,"- hosts: localhost\n  gather_facts: false\n  connection: local\n  tasks:\n"+
      "    - name: private-ui-marker\n      fail: {msg: private-ui-marker}\n      no_log: true\n      ignore_errors: true\n"+
      "    - name: Visible failure\n      command:\n        argv:\n          - python3\n          - -c\n          - |\n"+
      "            import sys\n            print('previous\\n' * 40, file=sys.stderr)\n            print('final example error', file=sys.stderr)\n            sys.exit(23)\n");
  } else {
    await evaluate(events=>{
      const original=window.fetch;window.restoreFailureFetch=()=>{window.fetch=original;};
      window.failurePolls=0;
      window.fetch=async (url,options)=>{
        if(url==='/api/job-status' && JSON.parse(options.body).id==='failure-browser'){
          window.failurePolls++;
          return Response.json({id:'failure-browser',kind:'playbook',status:window.failurePolls<3?'running':'failed',events});
        }
        const res=await original(url,options);
        if(url==='/api/job-options'){
          const data=await res.json();data.jobs.push({id:'failure-browser',kind:'playbook',status:'running'});return Response.json(data);
        }
        return res;
      };
    },callbackEvents);
  }
  let jobReads=0;
  const server=http.createServer((req,res)=>{
    const p=new URL(req.url,'http://127.0.0.1').pathname;
    if(p==='/api/v2/jobs/12/') jobReads++;
    const routes={'/api/v2/job_templates/':{results:[]},'/api/v2/jobs/12/':{id:12,name:'Fixture job '+jobReads,status:'failed',scm_revision:'abc'},
      '/api/v2/job_events/83/':{id:83,job:12,event:'runner_on_failed',event_data:{host:'app',task:'Fetched detail',res:{msg:'Full module result',rc:11}}},
      '/api/v2/jobs/12/job_events/':{results:[
        {id:81,event:'runner_on_failed',event_data:{host:'web',task:'Version check',task_path:'/runner/project/tasks/check.yml:9',
          res:{msg:'Version mismatch',rc:17,stderr:'package unavailable\nAuthorization: Bearer private-ui-marker',stdout:'private-ui-marker'}}},
        {id:82,event:'runner_on_failed',event_data:{host:'db',task:'private-ui-marker',res:{censored:'private-ui-marker',rc:99,stderr:'private-ui-marker'}}},
        {id:83,event:'runner_on_failed',event_data:{host:'app',task:'private-ui-marker'}}]}};
    res.writeHead(routes[p]?200:404,{'Content-Type':'application/json'});res.end(JSON.stringify(routes[p]||{}));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  try{
    await evaluate(async (name,rt)=>{
      const id=rt?(await api('job-launch',{playbook:name,runtime:rt,inventory:'localhost,',mode:'run'})).id:'failure-browser';
      executionUI.showRun(id);
    },local,runtime||'');
    await expand('Visible failure');await expand('Protected task');
    if(!runtime){
      await until(()=>evaluate(()=>window.failurePolls>=3),'local result refresh');
      assert.ok(await evaluate(()=>[...document.querySelectorAll('.work-failure')].every(d=>d.open)));
    }
    const reason=await contents('Visible failure');
    assert.match(reason,/non-zero return code/);assert.match(reason,/Return code · 23/);
    assert.match(reason,/final example error/);assert.match(reason,/Standard error excerpt/);
    assert.match(await contents('Protected task'),/Output hidden by no_log/);
    assert.doesNotMatch(await contents('Protected task'),/Return code|Standard error/);
    assert.doesNotMatch(await evaluate(()=>document.querySelector('#work-body').textContent),/private-ui-marker/);
    await evaluate(()=>{workbench.openTab('AWX');});
    await fill('[aria-label="Service URL"]','http://127.0.0.1:'+server.address().port);
    await fill('[aria-label="Access token"]','mock-access');await button('Connect');
    await until(()=>evaluate(()=>[...document.querySelectorAll('#work-body button')].some(b=>b.textContent==='Jobs')),'AWX connected');
    await evaluate(()=>{awxUI.openJob(12);});
    await expand('Version check');await expand('Protected task');
    const remote=await contents('Version check');
    for(const text of ['Version mismatch','Return code · 17','package unavailable','tasks/check.yml','line 9'])
      assert.ok(remote.includes(text),text);
    await expand('Task failure');await button('Load AWX event details');
    await until(()=>evaluate(()=>[...document.querySelectorAll('details.work-failure[open]')].some(x=>x.textContent.includes('Full module result'))),'full event details');
    const nextRead=jobReads+1;await button('Refresh job');
    await until(()=>evaluate(n=>document.querySelector('#work-body').textContent.includes('Fixture job '+n) &&
      [...document.querySelectorAll('.work-failure')].length===3 && [...document.querySelectorAll('.work-failure')].every(x=>x.open),nextRead),'refreshed AWX failure state');
    assert.doesNotMatch(await evaluate(()=>document.querySelector('#work-body').textContent),/private-ui-marker/);
    await button('Disconnect');await click('#work-close');
    console.log('Passed local and AWX failure details, return codes, protected output, source metadata and expansion through refresh.');
  }finally{
    await new Promise(resolve=>server.close(resolve));
    if(runtime) await fs.unlink(file);
    else await evaluate(()=>{window.restoreFailureFetch();delete window.restoreFailureFetch;});
  }
};
