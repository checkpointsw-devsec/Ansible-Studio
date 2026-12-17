'use strict';
const assert=require('node:assert/strict');
const http=require('node:http');

module.exports=async function checkReviewLaunch({click,fill,visible,until,evaluate}){
  const A='a'.repeat(40),B='b'.repeat(40),C='c'.repeat(40);
  const target='team/demo',fork='https://git.example/author/fork.git';
  let synced=A,auto=false,sequence=18,restricted=false;
  const jobs=new Map(),posts=[],credentials=[];
  const server=http.createServer(async(req,res)=>{
    const p=decodeURIComponent(new URL(req.url,'http://127.0.0.1').pathname);
    const chunks=[];for await(const chunk of req)chunks.push(chunk);
    const body=chunks.length?JSON.parse(Buffer.concat(chunks).toString()):null;
    credentials.push([p,req.headers.authorization,req.headers['private-token']]);
    let value,code=200;
    if(p==='/repos/team/demo/pulls/8') value={number:8,title:'Review deploy',head:{sha:B,ref:'feature',repo:{full_name:'author/fork',clone_url:fork}},base:{ref:'main'}};
    else if(p==='/api/v4/projects/team/demo/merge_requests/8') value={iid:8,title:'Review deploy',diff_refs:{head_sha:B},source_project_id:42,source_branch:'feature',target_branch:'main'};
    else if(p==='/api/v4/projects/42') value={http_url_to_repo:fork};
    else if(p.endsWith('/check-runs')) value={check_runs:[]};
    else if(p.endsWith('/status')) value={statuses:[]};
    else if(/\/(files|diffs|pulls|merge_requests|comments|reviews|pipelines|discussions)$/.test(p)) value=[];
    else if(p==='/api/v2/job_templates/') value={results:[{id:7,name:'Deploy',playbook:'site.yml'}]};
    else if(p==='/api/v2/job_templates/7/') value={id:7,name:'Deploy',project:5,playbook:'site.yml',ask_scm_branch_on_launch:true,ask_limit_on_launch:true,
      summary_fields:{user_capabilities:{start:!restricted}}};
    else if(p==='/api/v2/projects/5/'&&restricted){value={};code=403;}
    else if(p==='/api/v2/projects/5/') value={id:5,name:'Source project',scm_type:'git',scm_url:fork,scm_revision:synced,scm_branch:'main',
      allow_override:true,scm_update_on_launch:auto,status:'successful',summary_fields:{user_capabilities:{start:true}}};
    else if(p==='/api/v2/job_templates/7/launch/'&&req.method==='GET') value={};
    else if(p==='/api/v2/projects/5/update/' && req.method==='POST'){synced=B;value={id:11,status:'pending'};}
    else if(p==='/api/v2/project_updates/11/') value={id:11,status:'successful',scm_revision:B};
    else if(p==='/api/v2/job_templates/7/launch/' && req.method==='POST'){
      const id=++sequence;posts.push(body);jobs.set(id,{id,project:5,job_template:7,name:'Fixture deploy',status:'running',scm_revision:''});value={job:id};
    }else if(/\/api\/v2\/jobs\/\d+\/job_events\/$/.test(p)) value={results:[{id:91,event:'runner_on_failed',event_data:{host:'web',task:'Check version',task_path:'/runner/project/tasks/check.yml:4',res:{msg:'fixture'}}}]};
    else if(/\/api\/v2\/jobs\/\d+\/$/.test(p)) value=jobs.get(Number(p.split('/').at(-2)))||{};
    else{code=404;value={};}
    res.writeHead(code,{'Content-Type':'application/json'});res.end(JSON.stringify(value));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const base='http://127.0.0.1:'+server.address().port,field=s=>'[aria-label="'+s+'"]';
  const button=title=>until(()=>evaluate(t=>{
    const b=[...document.querySelectorAll('#work-body button')].find(x=>x.textContent===t&&!x.disabled);
    if(!b)return false;b.click();return true;
  },title),title);
  const choose=async(label,value)=>{await visible(field(label));return evaluate((l,v)=>{
    const n=document.querySelector('[aria-label="'+l+'"]');if(!n)throw Error(l);
    n.value=v;n.dispatchEvent(new Event('change',{bubbles:true}));
  },label,value);};
  async function connect(token){
    await visible('#work-body details summary');
    await evaluate(()=>{document.querySelector('#work-body details').open=true;});
    await fill(field('Service URL'),base);await fill(field('Access token'),token);await button('Connect');
  }
  async function review(service){
    await evaluate(s=>{workbench.openTab(s);},service);await connect(service+'-token');
    await fill(field('Repository namespace/project'),target);await button('Open repository');
    await fill(field('Open by number'),'8');await button(service==='GitHub'?'Open pull request':'Open merge request');
    await button('Use reviewed commit in AWX');
    await visible('[data-awx-intent="'+B+'"]');
  }
  async function waitText(selector,expected){
    await until(()=>evaluate((s,t)=>document.querySelector(s)?.textContent.includes(t),selector,expected),expected);
  }
  try{
    await review('GitLab');await connect('AWX-token');await visible(field('Job template'));await choose('Job template','7');
    await visible('[data-awx-comparison="differs"]');
    await waitText('[data-awx-comparison]',A);
    await choose('Revision to launch','configured');await button('Launch AWX job');
    await waitText('#work-feedback','Acknowledge');assert.equal(posts.length,0);
    await fill(field('limit'),'web');await button('Sync AWX project');await visible('[data-awx-comparison="matches"]');
    await choose('Revision to launch','configured');await button('Launch AWX job');
    await visible('[data-awx-actual=""]');assert.deepEqual(posts,[{limit:'web'}]);
    jobs.get(19).scm_revision=C;jobs.get(19).status='successful';await button('Refresh job');
    await visible('[data-awx-actual="'+C+'"]');
    await waitText('[data-awx-actual]','The reported job revision differs from the reviewed commit.');await waitText('[data-awx-actual]',B);
    auto=true;synced=A;
    await review('GitHub');await visible('[data-awx-comparison="unknown"]');
    await waitText('[data-awx-comparison]','checks for a project update');
    await choose('Revision to launch','pin');await button('Launch AWX job');
    await visible('[data-awx-actual=""]');assert.deepEqual(posts[1],{scm_branch:B});
    jobs.get(20).scm_revision=B;jobs.get(20).status='successful';
    await waitText('[data-awx-actual="'+B+'"]','The reported job revision matches the reviewed commit.');
    assert.equal(await evaluate(()=>[...document.querySelectorAll('.work-failure a')].find(a=>a.textContent==='Open recorded line in GitHub')?.href),'https://git.example/author/fork/blob/'+B+'/tasks/check.yml#L4');
    await evaluate(()=>{awxUI.openJob(19);});await waitText('[data-awx-actual="'+C+'"]','GitLab');
    assert.equal(await evaluate(()=>[...document.querySelectorAll('.work-failure a')].some(a=>a.textContent.startsWith('Open recorded line'))),false);
    assert.ok(credentials.filter(([p])=>p.startsWith('/api/v2/')).every(([,bearer,privateToken])=>bearer==='Bearer AWX-token'&&!privateToken));
    restricted=true;await button('Job templates');
    await visible('[data-awx-comparison="unknown"]');
    await waitText('#work-body','read-only access to the template');
    assert.equal(await evaluate(()=>[...document.querySelectorAll('#work-body button')].some(b=>['Launch AWX job','Sync AWX project'].includes(b.textContent))),false);
    await button('Clear reviewed commit');await button('Disconnect');
    for(const service of ['GitLab','GitHub']){
      await evaluate(s=>{workbench.openTab(s);},service);await button('Disconnect');
    }
    await click('#work-close');
    console.log('Passed both review-to-AWX handoffs, mismatch acknowledgement, sync, pin, delayed actual revision and historical job reopening.');
  }finally{await new Promise(resolve=>server.close(resolve));}
};
