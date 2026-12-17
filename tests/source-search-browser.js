'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');

module.exports=async function checkSourceSearch({project,click,fill,visible,until,evaluate,cdp}){
  const task='source-search-task.yml',template='source-search-template.j2',many='source-search-pages.jinja',
    fresh='templates/new-search-draft.j2',secret='source-search-protected.yml',long='source-search-long.j2';
  const query='router.[42].example',hidden='private.search.hostname';
  const original='- name: Contact service\n  debug:\n    msg: Route to '+query+'\n';
  const input='#workbench .work-sidebar input[type=search]',source=name=>'[aria-label="Source for '+name+'"]';
  const hit=name=>'[data-source-hit="'+name+'"]';
  const button=text=>until(()=>evaluate(t=>{
    const b=[...document.querySelectorAll('#work-body button')].find(e=>e.textContent===t&&!e.disabled);
    if(!b)return false;b.click();return true;
  },text),text);
  async function hits(number) {
    try {
      await until(()=>evaluate(n=>document.querySelectorAll('[data-source-hit]').length===n &&
        !document.querySelector('.work-content-matches [role=status]')?.textContent.startsWith('Searching'),number),number+' source lines');
    } catch (error) {
      const state=await evaluate(selector=>({
        query:document.querySelector(selector)?.value,focus:document.activeElement?.id,
        status:document.querySelector('.work-content-matches [role=status]')?.textContent,
        paths:[...document.querySelectorAll('[data-source-hit]')].map(e=>e.dataset.sourceHit)
      }),input);
      throw new Error(error.message+' '+JSON.stringify(state));
    }
  }
  const selected=()=>evaluate(()=>{const f=document.querySelector('#work-source');return f.value.slice(f.selectionStart,f.selectionEnd);});
  await Promise.all([fs.writeFile(path.join(project,task),original),
    fs.writeFile(path.join(project,template),'address=old-search-value\n'),
    fs.writeFile(path.join(project,many),'pageable_value\n'.repeat(77)),
    fs.writeFile(path.join(project,long),'word\t'.repeat(2500)+'horizontal.fixture\n'),
    fs.writeFile(path.join(project,secret),'- debug: {msg: '+hidden+'}\n  no_log: true\n')]);
  try{
    await click('#work-open');await visible('#work-source');await evaluate(name=>workbench.navigate(name),template);await visible(source(template));
    await fill('#work-source','first line\n🚀 hostname='+query.toUpperCase()+'\n');
    await fill(input,query);await hits(2);
    assert.deepEqual(await evaluate(()=>[...document.querySelectorAll('[data-source-hit] mark')].map(e=>e.textContent).sort()),
      [query,query.toUpperCase()].sort());
    assert.match(await evaluate(s=>document.querySelector(s).textContent,hit(template)),/2 · draft/);
    await click(hit(template));await visible(source(template));assert.equal(await selected(),query.toUpperCase());
    await fill('#work-source','replacement without the address\n');await hits(1);
    await button('Undo');await hits(2);await button('Redo');await hits(1);
    await fill('[aria-label="New source path"]',fresh);await button('New file');await visible(source(fresh));
    await fill('#work-source','{{ value }}\nnew hostname '+query+'\n');await hits(2);
    await click(hit(fresh));await visible(source(fresh));assert.equal(await selected(),query);
    assert.equal(await fs.readFile(path.join(project,template),'utf8'),'address=old-search-value\n');
    await assert.rejects(fs.stat(path.join(project,fresh)),{code:'ENOENT'});
    await fill(input,'old-search-value');await hits(0);
    await fill(input,hidden);await hits(0);
    await fill(input,'horizontal.fixture');await hits(1);await click(hit(long));await visible(source(long));
    assert.equal(await selected(),'horizontal.fixture');
    assert.ok(await evaluate(()=>{const e=document.querySelector('#work-source');return e.scrollLeft>0 && e.scrollLeft+e.clientWidth>=e.scrollWidth-15;}));
    await fill(input,'pageable_value');await hits(60);
    await button('More matching lines');await hits(77);
    assert.match(await evaluate(()=>[...document.querySelectorAll('[data-source-hit]')].at(-1).textContent),/77/);
    if(cdp){
      try{
        await cdp('Emulation.setDeviceMetricsOverride',{width:390,height:680,deviceScaleFactor:1,mobile:false});
        await click(hit(many)+':last-child');await visible(source(many));
        assert.equal(await selected(),'pageable_value');
        assert.ok(await evaluate(()=>{
          const f=document.querySelector('#work-source'),view=document.querySelector('#work-body').getBoundingClientRect();
          const style=getComputedStyle(f),height=parseFloat(style.lineHeight);
          const y=f.getBoundingClientRect().top+parseFloat(style.paddingTop)+76*height-f.scrollTop;
          return view.top<=y && y+height<=view.bottom;
        }));
      }finally{await cdp('Emulation.setDeviceMetricsOverride',{width:1440,height:900,deviceScaleFactor:1,mobile:false});}
    }

    // An earlier response is deliberately delivered after the next search has rendered.
    await evaluate(()=>{
      const previous=window.fetch;window.releaseOldSearch=null;
      window.fetch=async(url,options)=>{
        if(String(url).endsWith('/workspace-search')&&JSON.parse(options.body).query==='held search'){
          await new Promise(resolve=>{window.releaseOldSearch=resolve;});
          return new Response(JSON.stringify({matches:[{path:'obsolete.j2',line:9,column:0,match:'held search',before:'',after:''}],next:null}));
        }
        return previous(url,options);
      };window.restoreSearch=()=>{window.fetch=previous;};
    });
    await fill(input,'held search');await until(()=>evaluate(()=>!!window.releaseOldSearch),'delayed query started');
    await fill(input,query);await hits(2);await evaluate(()=>{window.releaseOldSearch();window.restoreSearch();});
    assert.equal(await evaluate(()=>!!document.querySelector('[data-source-hit="obsolete.j2"]')),false);
    await fs.writeFile(path.join(project,task),'# changed after search\n'+original);
    await click(hit(task));await visible(source(task));
    await until(()=>evaluate(()=>document.querySelector('#work-feedback').textContent.includes('source changed')),'stale line notice');
    assert.equal(await selected(),'');
    await hits(2);await click(hit(task));await visible(source(task));assert.equal(await selected(),query);
    assert.match(await evaluate(()=>document.querySelector('#work-position').textContent),/4/);
    await evaluate((name,q)=>sourceDrafts.change(sourceDrafts.get(name),'x'.repeat(2*1024*1024)+q,'insertText'),fresh,query);
    await fill(input,'Route to');await hits(1);
    assert.match(await evaluate(()=>document.querySelector('.work-content-matches [role=status]').textContent),/1 oversized draft was skipped/);
    await evaluate(selector=>{const el=document.querySelector(selector);el.value='';el.dispatchEvent(new Event('input',{bubbles:true}));},input);
    await evaluate((a,b)=>{sourceDrafts.discard(a);sourceDrafts.discard(b);},template,fresh);
    await click('#work-close');
    console.log('Passed source search across saved and unsaved content, exact Unicode selection, paging, protection, and stale queries and files.');
  }finally{await Promise.all([task,template,many,secret,long].map(name=>fs.unlink(path.join(project,name))));}
};
