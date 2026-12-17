'use strict';

const runSource=(()=>{
  function dialog(title) {
    const box=el('dialog','run-source-dialog'),heading=el('h2','',title);
    box.setAttribute('aria-label',title);
    const close=workbench.action('Close',()=>box.close());
    const header=el('div','row');header.append(heading,close);box.append(header);
    box.addEventListener('close',()=>box.remove(),{once:true});
    document.body.append(box);box.showModal();
    return box;
  }
  async function open(id,entry) {
    const box=dialog('Run source'),line=entry.line || 1;
    box.append(el('h3','',entry.path+' · line '+line));
    const restricted=entry.protected || entry.sourceStatus==='Source hidden by no_log';
    const status=el('p','',restricted?'Source hidden by no_log.':entry.sourceStatus || 'Source unavailable');
    box.append(status);
    if(restricted) return;
    const versions=entry.sourceRevisions || [];
    const detail=el('section');box.append(detail);
    async function show(revision){
      detail.replaceChildren();
      try{
        const data=await api('job-source',{id,path:entry.path,revision});
        if(!box.open || (choose && choose.value!==revision)) return;
        detail.append(el('p','work-path','SHA-256 · '+data.revision));
        if(data.gitHead) detail.append(el('p','work-path','Checkout commit at launch · '+data.gitHead));
        if(data.redacted) detail.append(el('p','work-muted','Protected content is hidden. Line numbers match the recorded file.'));
        const source=el('textarea','work-source');source.readOnly=true;
        source.rows=16;source.spellcheck=false;source.wrap='off';source.setAttribute('aria-label','Recorded source for '+entry.path);source.value=data.text;
        detail.append(source);
        const lines=source.value.split('\n'),offset=lines.slice(0,line-1).reduce((n,s)=>n+s.length+1,0);
        source.focus();source.setSelectionRange(offset,offset+(lines[line-1]?.length || 0));
        source.scrollTop=Math.max(0,(line-4)*(parseFloat(getComputedStyle(source).lineHeight) || 20));
        const compare=el('details');compare.append(el('summary','','Compare with current saved source · '+data.currentState));
        if(data.note) compare.append(el('p','',data.note));
        if(data.diff) compare.append(el('pre','work-output',data.diff));
        if(data.truncated) compare.append(el('p','','Diff excerpt.'));
        detail.append(compare);
      }catch(err){detail.append(el('p','',err.message));}
    }
    let choose=null;
    if(versions.length>1){
      choose=el('select');choose.setAttribute('aria-label','Source revision read by Ansible');
      choose.add(new Option('Choose a revision read for this path',''));
      for(const revision of versions) choose.add(new Option(revision,revision));
      box.insertBefore(choose,detail);choose.onchange=()=>choose.value?show(choose.value):detail.replaceChildren();
    }
    if(versions.length===1) await show(versions[0]);
    if(box.open) box.append(workbench.action('Open current checkout source',()=>{box.close();return workbench.navigate(entry.path,line);}));
  }
  async function rerun(id,host,launched) {
    const plan=await api('job-rerun-preview',{id,host}),box=dialog('Rerun current saved sources');
    box.append(el('p','','Run '+plan.entry+' for '+host+' using the current saved project.'),
      el('p','work-path','Entry SHA-256 · '+(plan.entryRevision || 'unavailable')));
    if(plan.inventory) box.append(el('p','work-path','Inventory · '+plan.inventory+' · '+(plan.inventoryRevision || 'unavailable')));
    if(plan.gitHead) box.append(el('p','work-path','Current checkout commit · '+plan.gitHead));
    box.append(el('p','',plan.changed.length?'Changed or unavailable since this run · '+plan.changed.join(', '):
      'The '+plan.compared+' compared source files match this run.'));
    const message=el('p','');
    const start=workbench.action('Run current saved sources',async()=>{
      start.disabled=true;
      try{
        const next=await api('job-rerun',{id,host,fingerprint:plan.fingerprint});box.close();await launched(next.id);
      }catch(err){message.textContent=err.message;start.disabled=false;}
    });
    if(plan.inventory && !plan.inventoryRevision){start.disabled=true;message.textContent='The selected inventory is unavailable.';}
    box.append(start,message);
  }
  return {open,rerun};
})();
