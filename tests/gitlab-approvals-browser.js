'use strict';
const assert=require('node:assert/strict');
const http=require('node:http');

module.exports=async function checkGitLabApprovals({click,fill,visible,until,evaluate}){
  const A='a'.repeat(40),B='b'.repeat(40),C='c'.repeat(40),D='d'.repeat(40),project='team/subgroup/demo';
  const alice={id:1,username:'alice',name:'Alice'},bob={id:2,username:'bob',name:'Bob'},chen={id:3,username:'chen',name:'Chen'};
  const root='/gitlab/api/v4/projects/'+project,mr=root+'/merge_requests/8',mutations=[],approved=[],roster=[alice],auth=[];
  let head=A,canAssign=true,canApprove=true,voted=false,limited=false,remaining=1,reauth=false;
  const server=http.createServer(async(req,res)=>{
    const url=new URL(req.url,'http://fixture'),p=decodeURIComponent(url.pathname),parts=[];
    for await(const part of req) parts.push(part);
    const data=parts.length?JSON.parse(Buffer.concat(parts).toString()):null;
    auth.push([p,req.headers['private-token'],req.headers.authorization]);let value,code=200;
    if(p===root+'/merge_requests'||/\/(diffs|pipelines)$/.test(p)) value=[];
    else if(p===mr+'/discussions') value=[{id:'one',notes:[{id:1,body:'Review the rollout',author:{username:'alice'}}]}];
    else if(p===mr) value={iid:8,title:'Review rolling update',state:'opened',sha:head,source_branch:'feature',target_branch:'main',
      source_project_id:42,target_project_id:11,diff_refs:{head_sha:head,base_sha:A,start_sha:A},reviewers:roster};
    else if(p===mr+'/approvals') value=limited?{approved:false,user_can_approve:false,user_has_approved:false,approved_by:[]}:
      {approved:voted,approvals_required:2,approvals_left:remaining,user_can_approve:canApprove,user_has_approved:voted,require_password_to_approve:reauth,approved_by:voted?[{user:alice},{user:bob}]:[{user:alice}]};
    else if(p===mr+'/approval_state'){
      if(limited){code=403;value={};}
      else value={rules:[{name:'Operations',approvals_required:2,approved:voted,approved_by:voted?[alice,bob]:(remaining===1?[alice]:[]),
        eligible_approvers:[alice,bob],contains_hidden_groups:true}]};
    }else if(p===root+'/users'){
      const page=url.searchParams.get('page');
      value=page==='2'?[bob]:Array.from({length:25},(_,i)=>({id:100+i,name:'Project user '+i,username:'user'+i}));
    }else if(p==='/gitlab/api/graphql'&&req.method==='GET'){
      assert.deepEqual(JSON.parse(url.searchParams.get('variables')),{project,number:'8'});
      value={data:{project:{mergeRequest:{iid:'8',userPermissions:{updateMergeRequest:canAssign}}}}};
    }else if(p==='/gitlab/api/graphql'&&req.method==='POST'){
      mutations.push(data.variables.input);
      if(!canAssign){code=403;value={};}
      else{roster.push(bob);value={data:{mergeRequestSetReviewers:{mergeRequest:{iid:'8'},errors:[]}}};}
    }else if(p===mr+'/approve'&&req.method==='POST'){
      if(data.sha!==head){code=409;value={};}
      else{approved.push(data);voted=true;remaining=0;value={approved:true};}
    }else{value={};code=404;}
    res.writeHead(code,{'Content-Type':'application/json'});res.end(JSON.stringify(value));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const field=s=>'[aria-label="'+s+'"]',panel='.gitlab-approvals',base='http://127.0.0.1:'+server.address().port+'/gitlab';
  const button=text=>until(()=>evaluate(t=>{
    const b=[...document.querySelectorAll('#work-body button')].find(e=>(e.textContent===t || e.getAttribute('aria-label')===t)&&!e.disabled);if(!b)return false;b.click();return true;
  },text),text);
  const has=(selector,text)=>until(()=>evaluate((sel,t)=>document.querySelector(sel)?.textContent.includes(t),selector,text),text);
  const noApproval=()=>evaluate(()=>![...document.querySelectorAll('.gitlab-approvals button')].some(b=>b.textContent==='Approve displayed commit'));
  try{
    await evaluate(()=>{workbench.openTab('GitLab');});await visible('#work-body details summary');
    await evaluate(()=>{document.querySelector('#work-body details').open=true;});
    await fill(field('Service URL'),base);await fill(field('Access token'),'gitlab-fixture');await button('Connect');
    await fill(field('Repository namespace/project'),project);await button('Open repository');await fill(field('Open by number'),'8');await button('Open merge request');
    await has(panel,'Outstanding approvals · 1 of 2 required');await has(panel,'Assigned reviewers · @alice');
    await has('.gitlab-rule summary','Operations · Outstanding · 1 still needed');await click('.gitlab-rule summary');
    await has('.gitlab-rule','Eligible reviewers · @alice, @bob');
    await fill(field('Find a GitLab reviewer'),'workshop');await button('Find project members');await button('More project members');
    roster.push(chen);await button('Request review from @bob');await has(panel,'Assigned reviewers · @alice, @chen, @bob');
    assert.deepEqual(mutations,[{projectPath:project,iid:'8',reviewerUsernames:['bob'],operationMode:'APPEND'}]);
    head=B;remaining=2;
    await button('Approve displayed commit');await has('#work-feedback','merge request changed');
    await has(panel,'Commit for approval · '+B);assert.equal(approved.length,0);
    await button('Approve displayed commit');await has(panel,'You have approved this merge request.');
    assert.deepEqual(approved,[{sha:B}]);await has('.gitlab-rule summary','Operations · Satisfied');
    await evaluate(()=>{const reply=document.querySelector('[aria-label="Reply to discussion"]');reply.closest('details').open=true;});
    await fill(field('Reply to discussion'),'Unsent question about the previous diff');
    await evaluate(()=>{
      const previous=window.setTimeout;
      window.setTimeout=(fn,ms,...args)=>{
        const id=previous(fn,ms,...args);
        if(ms===15000) window.runNextGitLabCheck=()=>{clearTimeout(id);window.setTimeout=previous;return fn();};
        return id;
      };
    });
    head=C;voted=false;remaining=2;reauth=true;
    await has(panel,'Updated GitLab revision · '+C);await has(panel,'Outstanding approvals · 2');
    assert.equal(await noApproval(),true);
    assert.equal(await evaluate(()=>document.querySelector('[aria-label="Reply to discussion"]').value),'Unsent question about the previous diff');
    head=D;remaining=1;
    await until(()=>evaluate(()=>!!window.runNextGitLabCheck),'next GitLab head check');
    await evaluate(()=>window.runNextGitLabCheck());
    await has(panel,'Updated GitLab revision · '+D);await has(panel,'Outstanding approvals · 1');
    assert.equal(await noApproval(),true);
    await button('Review updated merge request');await has(panel,'Commit for approval · '+D);
    await fill(field('GitLab approval password'),'fixture-password');await button('Approve displayed commit');
    await has(panel,'You have approved this merge request.');assert.deepEqual(approved[1],{sha:D,approval_password:'fixture-password'});
    assert.equal(await evaluate(()=>document.querySelector('#work-body').textContent.includes('fixture-password')),false);
    await evaluate(()=>{
      const previous=window.setTimeout;
      window.setTimeout=(fn,ms,...args)=>{if(ms===15000){window.pendingGitLabPoll=fn;return 0;}return previous(fn,ms,...args);};
      window.restoreGitLabTimer=()=>{window.setTimeout=previous;};
    });
    limited=true;canAssign=false;canApprove=false;await button('Refresh reviewers and approvals');
    await has(panel,'Detailed approval rules are unavailable');await has(panel,'cannot approve');
    assert.equal(await noApproval(),true);
    assert.equal(await evaluate(()=>!!document.querySelector('[aria-label="Find a GitLab reviewer"]')),false);
    assert.ok(auth.every(([p,token,bearer])=>p.endsWith('/api/graphql')?bearer==='Bearer gitlab-fixture'&&!token:token==='gitlab-fixture'&&!bearer));
    await until(()=>evaluate(()=>!!window.pendingGitLabPoll),'GitLab poll scheduled');
    await click('#work-close');const before=auth.length;
    await evaluate(async()=>{window.restoreGitLabTimer();await window.pendingGitLabPoll();});
    assert.equal(auth.length,before,'Closing Project tools stops the GitLab head check');
    await evaluate(()=>{workbench.openTab('GitLab');});await button('Disconnect');await click('#work-close');
    console.log('Passed GitLab reviewer search, additive assignment, outstanding rules, stale and exact-SHA approvals, automatic head changes and restricted access.');
  }finally{await new Promise(resolve=>server.close(resolve));}
};
