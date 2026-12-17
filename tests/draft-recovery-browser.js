'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');

module.exports = async function checkRecovery({folder, project, click, fill, visible, until, evaluate, cdp}) {
  const checkout = path.join(folder, 'Recovery project');
  await fs.mkdir(path.join(checkout,'vars'), {recursive:true});
  await fs.mkdir(path.join(checkout,'templates'));
  const book = '- hosts: localhost\n  tasks:\n    - name: Original play task\n      ansible.builtin.debug: {}\n';
  const theme = 'templates/theme.j2', original = 'old template\r\n';
  await fs.writeFile(path.join(checkout,'entry.yml'),book);
  await fs.writeFile(path.join(checkout,'vars','app.yml'),'port: 80\n');
  await fs.writeFile(path.join(checkout,theme),original);
  async function navigation(read, label) {
    await until(async()=>{
      try { return await read(); }
      catch(error) {
        if (/context.*destroyed|cannot find context|target navigated|execution context/i.test(error.message)) return false;
        throw error;
      }
    }, label);
  }
  async function reload() {
    const initial=await evaluate(()=>performance.timeOrigin);
    await cdp('Page.reload',{ignoreCache:true});
    await navigation(()=>evaluate(old=>performance.timeOrigin!==old && !!document.querySelector('#file-tree [aria-current=page]'),initial),
      'new document after reload');
  }
  async function switchTo(destination) {
    await evaluate(n => {projectPicker.choosePath(n); return true;}, destination);
    await navigation(()=>evaluate(p=>document.querySelector('#project-label')?.textContent===p &&
      !!document.querySelector('#file-tree [aria-current=page]'),path.basename(destination)), 'switch to '+destination);
  }
  async function open(path) {
    await fill('#tree-filter', path);
    await click('#file-tree [data-path="'+path+'"]');
    await until(()=>evaluate(n=>document.querySelector('#file-tree [aria-current=page]')?.dataset.path===n,path),'open '+path);
  }
  async function dialogButton(label) {
    await until(()=>evaluate(text=>{
      const b=[...document.querySelectorAll('#recovery-body button')].find(e=>e.textContent.startsWith(text));
      if(!b || b.disabled) return false;
      b.click();return true;
    },label),'recovery action '+label);
  }
  await switchTo(checkout);
  await fill('#task-name','Recovered play task');
  await evaluate(()=>projectUI.createVariable({source:'vars/app.yml',scope:'file',name:'region',value:'east'}));
  await open(theme); await fill('#explorer-source','Recovered template\n');
  await until(()=>evaluate(async()=>{const r=await api('recovery-list');return r.sessions.some(s=>s.paths.length===3);}),
    'server checkpoint of canvas, form and source');
  await fs.writeFile(path.join(checkout,theme),'External version\r\n');
  await reload();
  await visible('#recovery-open');await click('#recovery-open');
  await dialogButton('Review ');
  await visible('#recovery-body textarea');
  assert.match(await evaluate(()=>document.querySelector('#recovery-body').textContent),/Changed on disk/);
  const merged='#recovery-body [aria-label="Recovered text for templates/theme.j2"]';
  await fill(merged,'Merged external and recovered text\n');
  await fs.writeFile(path.join(checkout,theme),'A later external version\r\n');
  await dialogButton('Restore selected drafts'); await visible('#recovery-feedback');
  assert.match(await evaluate(()=>document.querySelector('#recovery-feedback').textContent),/changed while recovery/);
  await dialogButton('Review latest files');await visible(merged);
  await fill(merged,'Merged external and recovered text\n');
  await dialogButton('Restore selected drafts');
  try { await until(()=>evaluate(()=>!document.querySelector('#recovery-dialog').open),'restored checkpoint'); }
  catch(error) {
    throw Error(error.message+' · '+await evaluate(()=>document.querySelector('#recovery-feedback').textContent));
  }
  assert.equal(await fs.readFile(path.join(checkout,'entry.yml'),'utf8'),book);
  assert.equal(await fs.readFile(path.join(checkout,theme),'utf8'),'A later external version\r\n');
  assert.deepEqual(await evaluate(()=>pendingFiles().sort()),['entry.yml',theme,'vars/app.yml']);
  await open('entry.yml');await visible('#task-name');
  assert.equal(await evaluate(()=>document.querySelector('#task-name').value),'Recovered play task');
  await open('vars/app.yml');
  try { await visible('#data-file'); } catch(error) {
    throw Error(error.message+' · '+await evaluate(()=>JSON.stringify({view:projectUI.viewName(),source:projectExplorer.sourcePath,
      raw:sourceDrafts.names(),forms:projectUI.renameDrafts().map(d=>d.path),status:document.querySelector('#status').textContent})));
  }
  assert.equal(await evaluate(()=>projectUI.viewName()),'variables');
  assert.equal(await evaluate(()=>projectUI.renameDrafts().find(d=>d.path==='vars/app.yml').data.region),'east');
  await open(theme);await visible('#explorer-source');
  assert.equal(await evaluate(()=>document.querySelector('#explorer-source').value),'Merged external and recovered text\n');
  await evaluate(()=>{workbench.openTab('Files').then(()=>sourceDrafts.review());return true;});
  await visible('#work-body .work-check');
  await until(()=>evaluate(()=>{
    const b=[...document.querySelectorAll('#work-body button')].find(x=>x.textContent==='Save reviewed files');
    if(!b||b.disabled)return false;b.click();return true;
  }),'save restored sources');
  await until(async()=> (await fs.readFile(path.join(checkout,theme),'utf8'))==='Merged external and recovered text\r\n','save restored CRLF template');
  assert.match(await fs.readFile(path.join(checkout,'entry.yml'),'utf8'),/Recovered play task/);
  assert.match(await fs.readFile(path.join(checkout,'vars','app.yml'),'utf8'),/region: east/);
  await until(()=>evaluate(()=>!pendingFiles().length),'clean after saving');
  await click('#work-close');
  await until(()=>evaluate(async()=>!(await api('recovery-list')).sessions.length),'saved checkpoint cleared');
  await open(theme); await fill('#explorer-source','Last edit before reload\n');
  await reload();
  await until(()=>evaluate(async()=>{const {sessions}=await api('recovery-list');
    for(const s of sessions){const check=await api('recovery-inspect',s);
      if(check.entries['templates/theme.j2']?.text==='Last edit before reload\r\n')return true;}
    return false;}),'last text edit reached recovery on page exit');
  await visible('#recovery-open');await click('#recovery-open');await dialogButton('Review ');
  await dialogButton('Discard checkpoint');await dialogButton('Keep checkpoint');
  await visible('#recovery-body textarea');
  await dialogButton('Discard checkpoint');await dialogButton('Confirm discard');
  await until(()=>evaluate(async()=>!(await api('recovery-list')).sessions.length),'explicit checkpoint discard');
  await click('#recovery-dialog [data-close]');
  assert.equal(await fs.readFile(path.join(checkout,theme),'utf8'),'Merged external and recovered text\r\n');
  await switchTo(project);
  console.log('Passed draft recovery across reload, three editors, stale comparison, merged CRLF save and checkpoint cleanup.');
};
