'use strict';
const assert=require('node:assert/strict');
const http=require('node:http');
const {createHash}=require('node:crypto');

module.exports=async function checkGitHubThreads({click,fill,visible,until,evaluate}){
  const A='a'.repeat(40),B='b'.repeat(40),O='c'.repeat(40),prefix='/enterprise',repo=prefix+'/api/v3/repos/team/demo';
  let head=A,resolved=false,limited=false,denied=false;
  const mutations=[],requests=[],replies=[];
  let holdReply=true,releaseReply;
  const replyGate=new Promise(resolve=>{releaseReply=resolve;});
  const raw=Buffer.from(Array.from({length:14},(_,i)=>'# original line '+(i+1)).join('\r\n')+'\r\n');
  const oid=createHash('sha1').update('blob '+raw.length+'\0').update(raw).digest('hex');
  const message=(id,body)=>({id,body,author:{login:'sam'}});
  const page=(cursor=null)=>({hasNextPage:!!cursor,endCursor:cursor});
  const pr=()=>({id:'PR7',headRefOid:head});
  function thread(id){
    const first=id==='first',active=first && head===A;
    return {id,path:first?'roles/api/tasks/main.yml':'vars/defaults.yml',line:first?(active?12:30):null,
      startLine:first?(active?10:28):null,originalLine:first?12:4,originalStartLine:first?10:null,
      diffSide:first?'RIGHT':'LEFT',startDiffSide:first?'RIGHT':null,isResolved:first?resolved:true,
      isOutdated:!active,subjectType:'LINE',resolvedBy:(first?resolved:true)?{login:'sam'}:null,
      viewerCanResolve:first && !denied && !resolved,viewerCanUnresolve:first && !denied && resolved,viewerCanReply:first && !denied,
      pullRequest:pr(),origin:{nodes:[{path:first?'roles/api/tasks/main.yml':'vars/old.yml',url:'https://github.com/team/demo/pull/7#discussion_r'+(first?3:4),
        originalCommit:{oid:O,url:'https://github.com/team/demo/commit/'+O},diffHunk:'@@ -4,3 +4,3 @@\n- old task context\n+ revised task context'}]},
      comments:{nodes:first?[message('one','Please explain the include.'),...replies]:[message('two','Removed variable.')],pageInfo:page(first?'notes-cursor':null)}};
  }
  const server=http.createServer(async(req,res)=>{
    const u=new URL(req.url,'http://fixture'),p=u.pathname,parts=[];for await(const part of req)parts.push(part);
    const data=parts.length?JSON.parse(Buffer.concat(parts).toString()):null;let value,code=200;
    requests.push([p,req.headers.authorization]);
    if(p===prefix+'/api/graphql'){
      const q=data.query,v=data.variables;
      if(limited)value={errors:[{message:'Access restricted'}]};
      else if(q.includes('query StudioReviewThreads')) value={data:{repository:{pullRequest:{...pr(),reviewThreads:{
        nodes:v.after?[thread('second')]:[thread('first')],totalCount:2,pageInfo:page(v.after?null:'threads-cursor')}}}}};
      else if(q.includes('query StudioThreadContext')){
        const t=thread(v.thread);
        if(v.path){
          const c=t.origin.nodes[0].originalCommit;
          c.repository={nameWithOwner:'author/fork'};c.file={path:v.path,mode:0o100644,oid,object:{byteSize:raw.length,isBinary:false}};
        }
        if(v.after)t.comments={nodes:[message('late','A later reply')],pageInfo:page()};
        value={data:{repository:{pullRequest:pr()},node:t}};
      }else if(q.includes('mutation StudioThreadReply')){
        const c=message('added',v.body);mutations.push(['reply',v.thread,v.body]);
        if(holdReply){holdReply=false;await replyGate;}
        replies.push(c);
        value={data:{addPullRequestReviewThreadReply:{comment:{...c,pullRequest:pr()}}}};
      }else if(q.includes('mutation StudioThreadState')){
        resolved=!q.includes('unresolveReviewThread');mutations.push([resolved?'resolve':'reopen',v.thread]);
        value={data:{[resolved?'resolveReviewThread':'unresolveReviewThread']:{thread:thread(v.thread)}}};
      }else{code=400;value={};}
    }else if(p===prefix+'/api/v3/repos/author/fork/git/blobs/'+oid)value={sha:oid,encoding:'base64',content:raw.toString('base64')};
    else if(p===repo+'/pulls/7')value={number:7,title:'Review API role',head:{sha:head,ref:'feature'},base:{ref:'main'}};
    else if(p.endsWith('/pulls/7/comments'))value=[{id:23,user:{login:'lee'},body:'Fallback comment',path:'roles/api/tasks/main.yml',original_line:12}];
    else if(p.endsWith('/check-runs'))value={check_runs:[]};
    else if(p.endsWith('/status'))value={statuses:[]};
    else if(/\/(files|reviews|pulls)$/.test(p))value=[];
    else{code=404;value={};}
    res.writeHead(code,{'Content-Type':'application/json'});res.end(JSON.stringify(value));
  });
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const service='http://127.0.0.1:'+server.address().port+prefix+'/api/v3',f=t=>'[aria-label="'+t+'"]';
  const panel='.github-threads',first='[data-thread="first"]',second='[data-thread="second"]';
  const has=(sel,title)=>until(()=>evaluate((s,t)=>document.querySelector(s)?.textContent.includes(t),sel,title),title);
  const button=(title,scope='#work-body')=>until(()=>evaluate((t,s)=>{
    const b=[...document.querySelectorAll(s+' button')].find(x=>x.textContent===t&&!x.disabled);
    if(!b)return false;b.click();return true;
  },title,scope),title);
  const filter=async value=>evaluate(v=>{const s=document.querySelector('[aria-label="Show review threads"]');
    s.value=v;s.dispatchEvent(new Event('change'));},value);
  try{
    await evaluate(()=>{workbench.openTab('GitHub');});await visible('#work-body details summary');
    await evaluate(()=>{document.querySelector('#work-body details').open=true;});
    await fill(f('Service URL'),service);await fill(f('Access token'),'github-fixture');await button('Connect');
    await fill(f('Repository namespace/project'),'team/demo');await button('Open repository');await fill(f('Open by number'),'7');await button('Open pull request');
    await visible(panel+' > summary');await click(panel+' > summary');await has(panel,'1 outstanding among 1 loaded · 2 total');
    await button('More threads',panel);await has(panel,'1 outstanding · 2 total');
    await click(second+' > summary');await has(second,'Resolved · Outdated');await has(second,'vars/old.yml · line 4 · old side · '+O);
    await click(second+' .github-original details summary');await has(second+' pre','old task context');
    assert.equal(await evaluate(s=>document.querySelector(s+' .github-original a').hash,second),'#discussion_r4');
    await filter('open');assert.equal(await evaluate(s=>!!document.querySelector(s),second),false);
    await click(first+' > summary');await button('More replies',first);await has(first,'A later reply');
    await fill(first+' '+f('Reply to thread'),'Reviewed the include.');await button('Post thread reply',first);
    await until(()=>!holdReply,'reply reached GitHub');await filter('resolved');await filter('open');
    await button('Post thread reply',first);await has('#work-feedback','already in progress');
    releaseReply();await has(first,'Reviewed the include.');
    await button('Resolve thread',first);await has(panel,'0 outstanding · 2 total');await filter('resolved');
    await has(first,'Resolved by @sam');await button('Reopen thread',first);await filter('all');await has(first+' > summary','Outstanding');
    await fill(first+' '+f('Reply to thread'),'Question before the push');
    head=B;await button('Resolve thread',first);await has(panel,'Updated GitHub revision · '+B);
    await has(first,'Original location · roles/api/tasks/main.yml · lines 10–12 · new side · '+O);
    await has(first+' > summary','Outdated');await has(first+' > summary','lines 28–30');
    assert.equal(await evaluate(s=>[...document.querySelectorAll(s+' button')].some(b=>b.textContent==='Resolve thread'),first),false);
    await button('Review updated pull request',panel);await visible(first+' '+f('Reply to thread'));
    assert.equal(await evaluate(s=>document.querySelector(s).value,first+' '+f('Reply to thread')),'Question before the push');
    await has(first+' > summary','lines 28–30');await has(first+' .github-original','lines 10–12');
    await button('Open original source',first);const original=first+' textarea[aria-label="Committed source"]';
    await visible(original);
    assert.equal(await evaluate(s=>{const f=document.querySelector(s);return f.value.slice(f.selectionStart,f.selectionEnd);},original),
      '# original line 10\n# original line 11\n# original line 12');
    assert.equal(await evaluate(s=>document.querySelector(s).readOnly,original),true);
    denied=true;await button('Refresh threads',panel);await until(()=>evaluate(s=>!document.querySelector(s+' [aria-label="Reply to thread"]'),first),'reader permissions');
    assert.equal(await evaluate(s=>[...document.querySelectorAll(s+' button')].some(b=>b.textContent==='Resolve thread'),first),false);
    await filter('resolved');await button('Search remaining thread pages',panel);await has(second+' > summary','Resolved');
    await filter('all');limited=true;await button('Refresh threads',panel);await has(panel,'Review thread state unavailable');await button('Read line comments',panel);await has(panel,'Fallback comment');
    assert.deepEqual(mutations,[['reply','first','Reviewed the include.'],['resolve','first'],['reopen','first']]);
    assert.ok(requests.every(([,token])=>token==='Bearer github-fixture'));
    await button('Disconnect');await click('#work-close');
    console.log('Passed GitHub thread filters, original multiline locations, pagination, replies, resolve/reopen, stale head, permissions and fallback.');
  }finally{releaseReply();await new Promise(r=>server.close(r));}
};
