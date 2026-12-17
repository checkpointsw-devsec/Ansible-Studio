'use strict';
const fs=require('node:fs/promises');
const path=require('node:path');
const assert=require('node:assert/strict');
const {execFileSync}=require('node:child_process');

module.exports=async function checkIncomingGit({folder,project,click,fill,choose,visible,until,evaluate}){
  const root=path.join(folder,'Incoming checkout'),peer=path.join(folder,'Incoming teammate'),remote=path.join(folder,'incoming.git');
  const shared='tasks/shared.yml',note='notes.j2';
  const git=(cwd,...args)=>execFileSync('git',['-c','core.hooksPath='+ (process.platform==='win32'?'NUL':'/dev/null'),...args],
    {cwd,encoding:'utf8',windowsHide:true,stdio:['ignore','pipe','pipe']}).trim();
  const configure=cwd=>{git(cwd,'config','user.name','Studio fixture');git(cwd,'config','user.email','studio@example.invalid');};
  const save=(cwd,title)=>{git(cwd,'add','-A');git(cwd,'commit','-m',title);};
  const write=(cwd,name,value)=>fs.writeFile(path.join(cwd,name),value);
  async function waitGit(read,description){
    const deadline=Date.now()+100000;
    while(Date.now()<deadline){if(await read()) return;await new Promise(resolve=>setTimeout(resolve,150));}
    throw Error('Timed out waiting for '+description);
  }
  const target=(text,part=false)=>waitGit(()=>evaluate((title,partial)=>{
    const b=[...document.querySelectorAll('#work-body button')].find(x=>!x.disabled &&
      (partial?x.textContent.startsWith(title):x.textContent===title));
    if(!b)return false;b.click();return true;
  },text,part),text);
  async function waitText(title){
    try{await waitGit(()=>evaluate(t=>document.querySelector('#work-body')?.textContent.includes(t),title),title);}
    catch(error){throw Error(error.message+' · '+await evaluate(()=>[document.querySelector('#work-feedback')?.textContent,document.querySelector('#work-body')?.innerText.slice(0,600)].join(' ')));}
  }
  async function openConflict(){
    await target('Preview incoming commits');await waitText('Branches have diverged');await target(shared,true);
    await waitText('Resolution for '+shared);
  }
  const label=s=>'[aria-label="'+s+'"]';
  const projectReady=async(cwd,file)=>{
    await evaluate(n=>{projectPicker.choosePath(n);return true;},cwd);
    await until(()=>evaluate((name,entry)=>document.querySelector('#project-label')?.textContent.trim()===name &&
      document.querySelector('#file')?.value===entry && !document.querySelector('header').inert,path.basename(cwd),file),'opened '+cwd);
  };
  await fs.mkdir(path.join(root,'tasks'),{recursive:true});
  await write(root,'site.yml','- hosts: all\n  tasks:\n    - import_tasks: tasks/shared.yml\n');
  await write(root,shared,'- debug: {msg: base}\n');await write(root,note,'untouched disk\n');
  git(root,'init','-b','main');configure(root);save(root,'Start fixture');
  git(root,'init','--bare','-b','main',remote);git(root,'remote','add','origin',remote);git(root,'push','-u','origin','main');
  git(root,'clone',remote,peer);configure(peer);
  await write(peer,shared,'- debug: {msg: first}\n');save(peer,'First incoming task');git(peer,'push','origin','main');
  const initialFile=await evaluate(()=>document.querySelector('#file').value);
  await projectReady(root,'site.yml');
  await click('#work-open');await visible('#work-source');await evaluate(n=>workbench.navigate(n),note);
  await visible(label('Source for '+note));await fill('#work-source','keep this unsaved draft\n');
  await evaluate(()=>{workbench.openTab('Git');return true;});await target('Fetch');await waitText('1 behind');
  await target('Preview incoming commits');await waitText('First incoming task');
  await target(shared,true);await waitText('+');await target('Fast-forward branch');
  await waitGit(()=>fs.readFile(path.join(root,shared),'utf8').then(t=>t.includes('first')),'fast-forwarded task');
  await waitGit(()=>evaluate(()=>document.querySelector('#work-feedback').textContent.includes('Branch updated')),'refreshed checkout');
  assert.equal(git(root,'rev-parse','HEAD'),git(peer,'rev-parse','HEAD'));
  await write(root,shared,'- debug: {msg: local}\n');save(root,'Local shared task');
  await write(peer,shared,'- debug: {msg: peer}\n');save(peer,'Teammate shared task');git(peer,'push','origin','main');
  await target('Fetch');await waitText('1 ahead, 1 behind');
  const ours=git(root,'rev-parse','HEAD'),theirs=git(peer,'rev-parse','HEAD');
  await openConflict();await visible(label('Resolution for '+shared));
  assert.match(await evaluate(s=>document.querySelector(s).value,label('Local source')),/local/);
  assert.match(await evaluate(s=>document.querySelector(s).value,label('Incoming source')),/peer/);
  await target('Defer update');
  await until(()=>evaluate(()=>!document.querySelector('#work-body').textContent.includes('Branches have diverged')),'deferred review');
  assert.equal(git(root,'rev-parse','HEAD'),ours);assert.equal(git(root,'status','--porcelain'),'');
  await openConflict();await choose(label('Resolution for '+shared),'custom');
  await fill(label('Resolved source for '+shared),'- debug: {msg: combined}\n');
  await fill(label('Merge commit message'),'Reviewed shared task');
  await target('Merge reviewed changes');
  await waitGit(()=>fs.readFile(path.join(root,shared),'utf8').then(t=>t.includes('combined')),'merged chosen text');
  await waitGit(()=>evaluate(()=>document.querySelector('#work-feedback').textContent.includes('Branch updated')),'finished merge');
  assert.equal(git(root,'log','-1','--format=%P'),ours+' '+theirs);
  assert.equal(git(root,'status','--porcelain'),'');
  await evaluate(()=>{workbench.openTab('Files');return true;});await visible(label('Source for '+note));
  assert.equal(await evaluate(()=>document.querySelector('#work-source').value),'keep this unsaved draft\n');
  assert.equal(await fs.readFile(path.join(root,note),'utf8'),'untouched disk\n');
  await evaluate(n=>sourceDrafts.discard(n),note);await click('#work-close');
  await projectReady(project,initialFile);
  console.log('Passed incoming fetch, preview, fast-forward, divergence, conflict comparison, defer and merged source with an unrelated draft retained.');
};
