'use strict';
const assert = require('node:assert/strict');
const http = require('node:http');
const {createHash} = require('node:crypto');

module.exports = async function checkReviewWorkspace({click, fill, visible, until, evaluate, cdp}) {
  const shaA = 'a'.repeat(40), shaB = 'b'.repeat(40), base='c'.repeat(40), tip='d'.repeat(40);
  const target = 'team/demo', pathLocal = 'templates/review-workspace-unsaved.j2';
  const localText = 'Uncommitted template {{ local_input }}\n';
  const sources = new Map(), blobs = new Map(), calls = [];
  let head = shaA;
  for (const sha of [shaA, shaB, base]) {
    const texts = {'entry.yml': '- hosts: all\n  tasks:\n    - import_tasks: tasks/shared.yml\n',
      'tasks/shared.yml': "- name: Inspect reviewed input\n  debug:\n    msg: '{{ missing_port }}'\n- template:\n    src: ../templates/site.j2\n    dest: /tmp/site\n",
      'templates/site.j2': sha === shaA ? 'Reviewed template A\n' : 'Reviewed template B\n',
      'README.md': 'Unchanged documentation at '+sha+'\n',
      'tests/studio/port/verify.yml': '- hosts: all\n  tasks:\n    - name: Studio assertion\n      assert: {that: true}\n'};
    texts['tests/studio/port/verify.yml']+='- import_playbook: ../../../entry.yml\n';
    if(sha===base)texts['tasks/shared.yml']=texts['tasks/shared.yml'].replace('missing_port','old_port');
    sources.set(sha,Object.entries(texts).map(([path,text])=>{
      const raw=Buffer.from(text), oid=createHash('sha1').update('blob '+raw.length+'\0').update(raw).digest('hex');
      blobs.set(oid,raw);
      return {path,type:'blob',mode:'100644',sha:oid,id:oid,size:raw.length};
    }));
  }
  const server = http.createServer((req,res)=>{
    const u=new URL(req.url,'http://127.0.0.1'), p=decodeURIComponent(u.pathname);calls.push([req.method,p]);
    let value,code=200;
    if(p==='/repos/team/demo/pulls/7') value={number:7,title:'Review fork',head:{sha:head,ref:'feature',repo:{full_name:'contributor/fork'}},base:{ref:'main',sha:tip}};
    else if(p==='/api/v4/projects/team/demo/merge_requests/7') value={iid:7,title:'Review fork',source_branch:'feature',target_branch:'main',source_project_id:42,diff_refs:{head_sha:head,base_sha:base,start_sha:tip}};
    else if(p==='/repos/team/demo/compare/'+tip+'...'+shaA || p==='/repos/team/demo/compare/'+tip+'...'+shaB)
      value={base_commit:{sha:tip},merge_base_commit:{sha:base},files:[]};
    else if(p.endsWith('/pulls/7/files')) value=[{filename:'entry.yml'}];
    else if(p.endsWith('/merge_requests/7/diffs')) value=[{old_path:'entry.yml',new_path:'entry.yml',too_large:true}];
    else if(p.endsWith('/check-runs')) value={check_runs:[{id:12,name:'Shared check',conclusion:'failure',head_sha:head}]};
    else if(p.endsWith('/check-runs/12/annotations')) value=[{title:'Shared check failed',path:'tasks/shared.yml',start_line:3}];
    else if(p.endsWith('/merge_requests/7/pipelines')) value=[{id:21,status:'failed',sha:head}];
    else if(p.endsWith('/pipelines/21/jobs')) value=[{id:88,name:'Regression',status:'failed'}];
    else if(p.endsWith('/jobs/88/trace')) value='STUDIO_ASSERT tests/studio/port/verify.yml';
    else if(p.endsWith('/status')) value={statuses:[]};
    else if(/\/(pulls|merge_requests|comments|reviews|pipelines|discussions)$/.test(p)) value=[];
    else if(p.includes('/git/commits/')) {const sha=p.split('/').pop();value={sha,tree:{sha}};}
    else if(p.includes('/git/trees/')) {const sha=p.split('/').pop();value={tree:sources.get(sha),sha};}
    else if(p==='/api/v4/projects/42/repository/tree' || p==='/api/v4/projects/team/demo/repository/tree') value=sources.get(u.searchParams.get('ref'));
    else if(p.includes('/blobs/')) {const sha=p.split('/').pop();value={sha,encoding:'base64',content:blobs.get(sha).toString('base64')};}
    else {code=404;value={};}
    res.writeHead(code,{'Content-Type':'application/json'});res.end(JSON.stringify(value));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const serviceUrl='http://127.0.0.1:'+server.address().port;
  const button=(title,partial=false)=>until(()=>evaluate((name,part)=>{
    const b=[...document.querySelectorAll('#work-body button')].find(x=>!x.disabled &&
      (part?x.textContent.startsWith(name):x.textContent===name));
    if(!b) return false;b.click();return true;
  },title,partial),title);
  const field=s=>'[aria-label="'+s+'"]';
  const reviewed=path=>field('Reviewed source for '+path);
  try {
    await click('#work-open');await visible('#work-source');
    await fill(field('New source path'),pathLocal);await button('New file');
    await visible(field('Source for '+pathLocal));await fill('#work-source',localText);
    for(const service of ['GitHub','GitLab']){
      head=shaA;await evaluate(s=>workbench.openTab(s),service);
      await fill(field('Service URL'),serviceUrl);await fill(field('Access token'),'fixture');await button('Connect');
      await fill(field('Repository namespace/project'),target);await button('Open repository');
      await fill(field('Open by number'),'7');await button(service==='GitHub'?'Open pull request':'Open merge request');
      await visible('.review-file summary');await click('.review-file summary');
      await button('Open full source at reviewed commit');await visible(reviewed('entry.yml'));
      assert.equal(await evaluate(s=>document.querySelector(s).readOnly,reviewed('entry.yml')),true);
      await until(()=>evaluate(()=>{
        const b=[...document.querySelectorAll('.work-links button')].find(b=>b.textContent.includes('tasks/shared.yml'));
        if(!b)return false;b.click();return true;
      }),'unchanged include');
      await visible(reviewed('tasks/shared.yml'));
      await until(()=>evaluate(()=>{
        const b=[...document.querySelectorAll('.work-links button')].find(b=>b.textContent.includes('templates/site.j2'));
        if(!b)return false;b.click();return true;
      }),'unchanged template');
      await visible(reviewed('templates/site.j2'));
      assert.equal(await evaluate(s=>document.querySelector(s).value,reviewed('templates/site.j2')),'Reviewed template A\n');
      await button('Review problems (',true);
      await until(()=>evaluate(()=>{
        const b=[...document.querySelectorAll('#work-body button')].find(b=>b.textContent.includes('missing_port'));
        if(!b)return false;b.click();return true;
      }),'open missing variable at reviewed line');
      await visible(reviewed('tasks/shared.yml'));
      assert.match(await evaluate(s=>{const f=document.querySelector(s);return f.value.slice(f.selectionStart,f.selectionEnd);},reviewed('tasks/shared.yml')),/missing_port/);
      await button('Change impact');await visible('#impact-focus');
      assert.match(await evaluate(()=>document.querySelector('.impact-findings').textContent),/Introduced \(1\).*missing_port.*Resolved \(1\).*old_port/s);
      assert.equal(await evaluate(()=>document.querySelector('.impact-revisions code').textContent),base);
      await evaluate(()=>{const s=document.querySelector('#impact-focus');s.value='tasks/shared.yml';s.dispatchEvent(new Event('change'));});
      await until(()=>evaluate(()=>document.querySelector('.impact-callers').textContent.includes('Regression case · tasks/shared.yml')),'affected regression case');
      await click('[data-impact-files] summary');
      await click('[data-change-path="tasks/shared.yml"] button:last-child');
      await visible('.impact-source-pair textarea[aria-label^="Impact head"]');
      await visible('.impact-source-pair textarea[aria-label^="Impact base"]');
      assert.deepEqual(await evaluate(()=>[...document.querySelectorAll('.impact-source-pair textarea')].map(f=>[f.readOnly,f.value.includes('old_port'),f.value.includes('missing_port')])),[[true,true,false],[true,false,true]]);
      if(service==='GitHub'){
        await cdp('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:false});
        await until(()=>evaluate(()=>document.documentElement.scrollWidth>=1120 && getComputedStyle(document.querySelector('.impact-source-pair')).gridTemplateColumns.split(' ').length===2),'side-by-side comparison at a narrow window width');
        await cdp('Emulation.setDeviceMetricsOverride',{width:1440,height:900,deviceScaleFactor:1,mobile:false});
      }
      await button('Back one location');await visible('#impact-focus');
      assert.equal(await evaluate(()=>document.querySelector('#impact-focus').value),'tasks/shared.yml');
      await button('No reachable definition · old_port',true);await visible(field('Impact base source for tasks/shared.yml'));
      assert.match(await evaluate(()=>{const f=document.querySelector('[aria-label^="Impact base source"]');return f.value.slice(f.selectionStart,f.selectionEnd);}),/old_port/);
      await button('Back one location');await visible('#impact-focus');
      await button('No reachable definition · missing_port',true);await visible(field('Impact head source for tasks/shared.yml'));
      assert.match(await evaluate(()=>{const f=document.querySelector('[aria-label^="Impact head source"]');return f.value.slice(f.selectionStart,f.selectionEnd);}),/missing_port/);
      await button('Reviewed files');await visible(reviewed('tasks/shared.yml'));
      await button('Return to checkout');await visible(field('Source for '+pathLocal));
      assert.equal(await evaluate(()=>document.querySelector('#work-source').value),localText);
      await evaluate(s=>workbench.openTab(s),service);await button('Resume reviewed workspace');await visible(reviewed('tasks/shared.yml'));
      head=shaB;await button('Check request head');
      await until(()=>evaluate((a,b)=>{const t=document.querySelector('#work-body').textContent;return t.includes(a)&&t.includes(b);},shaA,shaB),'old and updated revisions');
      await button('Open updated revision');
      await until(()=>evaluate(sha=>[...document.querySelectorAll('#work-body p')].some(p=>p.textContent==='Read-only reviewed commit · '+sha),shaB),'updated source workspace');
      await visible(reviewed('tasks/shared.yml'));await button('templates/site.j2');
      await visible(reviewed('templates/site.j2'));
      assert.equal(await evaluate(s=>document.querySelector(s).value,reviewed('templates/site.j2')),'Reviewed template B\n');
      await button('Back to request');await button('Change impact');await visible('#impact-focus');
      assert.equal(await evaluate(()=>document.querySelector('.impact-revisions code:last-child').textContent),shaB);
      await button('Back to request');
      if(service==='GitHub'){
        await button('Failure locations');await button('Shared check failed',true);
        await visible(reviewed('tasks/shared.yml'));
        await evaluate(async sha=>{
          for(let i=0;i<4;i++) await api('remote-review',{operation:'open',service:'github',connection:serviceConnections.get('GitHub'),project:'team/demo',number:7,revision:sha});
        },shaB);
        await button('Reviewed files');await button('Reopen reviewed commit');await visible(reviewed('tasks/shared.yml'));
        assert.match(await evaluate(s=>{const f=document.querySelector(s);return f.value.slice(f.selectionStart,f.selectionEnd);},reviewed('tasks/shared.yml')),/missing_port/);
      } else {
        await button('#21 · failed',true);await button('failed · Regression',true);await button('Open failed assertion',true);
        await visible(reviewed('tests/studio/port/verify.yml'));
        assert.match(await evaluate(s=>{const f=document.querySelector(s);return f.value.slice(f.selectionStart,f.selectionEnd);},reviewed('tests/studio/port/verify.yml')),/name: Studio assertion/);
      }
      await button('Return to checkout');await visible(field('Source for '+pathLocal));
      assert.equal(await evaluate(()=>document.querySelector('#work-source').value),localText);
    }
    assert.ok(calls.every(([method])=>method==='GET'),'Provider reads must leave both repositories unchanged');
    await evaluate(n=>sourceDrafts.discard(n),pathLocal);await click('#work-close');
    console.log('Passed both fork review workspaces, unchanged includes and templates, finding locations, head changes and checkout draft isolation.');
  } finally {await new Promise(resolve=>server.close(resolve));}
};
