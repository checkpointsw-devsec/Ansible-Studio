'use strict';

const incomingGit=(()=>{
  const {action,row}=workbench,{input,select}=executionUI;
  let plan=null, choices=new Map(), requested='', message='', opened='';
  function clear(){plan=null;choices=new Map();opened='';message='';}
  function call(operation,data={}){return api('git-incoming',{operation,...data});}
  function version(parent,label,source){
    const part=el('details');part.append(el('summary','',label+' · '+source.state));
    if(source.state==='text'){
      const field=el('textarea','work-source');field.readOnly=true;field.wrap='off';field.value=source.text;
      field.setAttribute('aria-label',label+' source');part.append(field);
    }
    parent.append(part);
  }
  async function draw(parent,state,currentTab){
    if(plan && (plan.branch!==state.branch || plan.head!==state.head)) clear();
    const panel=el('section');parent.replaceChildren(panel);
    panel.append(el('h3','','Incoming commits'));
    const controls=el('div','work-form');
    const ref=input(controls,'Incoming branch or commit',requested);
    ref.placeholder=state.upstream || 'origin/main';
    controls.append(action('Preview incoming commits',async()=>{
      const reference=ref.value.trim(),drafts=await sourceDrafts.pendingNames();
      workbench.message('Comparing commits with '+(reference || state.upstream || 'the tracking branch')+'…');
      const next=await call('preview',{reference,drafts});
      if(!currentTab()) return;
      workbench.message();clear();requested=reference;plan=next;await draw(parent,{...state,branch:next.branch,head:next.head},currentTab);
    }));panel.append(controls);
    if(!plan) return;
    const review=plan;
    const titles={'fast-forward':'Fast-forward available',diverged:'Branches have diverged',ahead:'Local branch is ahead',current:'Already up to date'};
    panel.append(el('strong','',titles[review.relation]),el('p','work-path',review.branch+' · '+review.head),
      el('p','work-path',review.reference+' · '+review.source));
    if(review.relation==='diverged') panel.append(el('p','work-path','Change comparison base · '+review.base));
    if(review.prefix) panel.append(el('p','work-path','Open folder · '+review.prefix+' · Update applies to the whole branch.'));
    function history(title,items,more){
      if(!items.length) return;
      const box=el('details');box.open=title==='Incoming history';
      box.append(el('summary','',title+' ('+items.length+(more?'+':'')+')'));
      for(const entry of items) box.append(el('p','work-path',[entry.sha.slice(0,12),entry.subject,entry.author,entry.date?.slice(0,10)].filter(Boolean).join(' · ')));
      panel.append(box);
    }
    history('Incoming history',review.incoming,review.moreIncoming);history('Local history',review.local,review.moreLocal);
    for(const note of [...review.messages,...review.blockers]) panel.append(el('p','work-note',note));
    const list=el('div','work-list'),details=el('div'),count=el('p','work-muted');
    const search=el('input');search.type='search';search.placeholder='Find affected file';search.setAttribute('aria-label',search.placeholder);
    let limit=100;
    if(review.files.length){
      panel.append(el('h4','','Affected repository files'));
      if(review.files.length>20) panel.append(search);
      panel.append(list,details);
    }
    if(review.conflicts.length) panel.append(count);
    const applyForm=el('div','work-form');
    const commitMessage=review.relation==='diverged'?input(applyForm,'Merge commit message',message || ('Merge '+review.reference+' into '+review.branch)):null;
    if(commitMessage) commitMessage.oninput=()=>{message=commitMessage.value;};
    const apply=action(review.relation==='fast-forward'?'Fast-forward branch':'Merge reviewed changes',async()=>{
      const modal=$('#workbench'),preventClose=event=>event.preventDefault();
      modal.addEventListener('cancel',preventClose);modal.inert=true;modal.setAttribute('aria-busy','true');
      workbench.message(review.relation==='fast-forward'?'Updating the branch…':'Preparing the reviewed merge…');
      try{
        const drafts=await sourceDrafts.pendingNames();
        const result=await call('apply',{id:review.id,drafts,resolutions:Object.fromEntries(choices),message:commitMessage?.value || ''});
        clear();
        let note='Branch updated to '+result.head+'.';
        try{
          const pending=new Set(await sourceDrafts.pendingNames());
          const reload=result.changed.filter(name=>!pending.has(name));
          await workbench.refresh();await sourceDrafts.updated(reload,{}, {removed:result.removed});
          if(reload.length!==result.changed.length) note+=' New drafts were kept. Compare them with disk in Git.';
        } catch(error){note+=' Editor refresh needs attention. '+error.message;}
        await workbench.openTab('Git');workbench.message(note);
      } finally {modal.inert=false;modal.removeAttribute('aria-busy');modal.removeEventListener('cancel',preventClose);}
    });
    function update(){
      apply.disabled=!!review.blockers.length || review.conflicts.some(p=>!choices.has(p));
      count.textContent=choices.size+' of '+review.conflicts.length+' conflicts resolved';
      list.replaceChildren();
      const files=review.files.filter(f=>f.path.toLowerCase().includes(search.value.toLowerCase()));
      for(const file of files.slice(0,limit)){
        const choice=choices.get(file.path);
        const status=[review.prefix && !file.path.startsWith(review.prefix)?'Outside open folder':'',file.incoming?'Incoming '+file.incoming:'',file.local?'Local '+file.local:'',
          file.conflict?(choice?'Resolution · '+choice.choice:'Conflict · choose a resolution'):''].filter(Boolean).join(' · ');
        list.append(row(file.path,status,()=>inspect(file.path)));
      }
      if(files.length>limit) list.append(action('Show more affected files',()=>{limit+=100;update();}));
      if(!files.length && review.files.length) list.append(el('p','','No matching files.'));
    }
    search.oninput=()=>{limit=100;update();};
    async function inspect(name){
      opened=name;
      const result=await call('compare',{id:review.id,path:name});
      if(!currentTab() || opened!==name) return;
      details.replaceChildren(el('h4','work-path',name));
      for(const [label,diff] of [['Incoming changes',result.incoming],['Local changes',result.local]]){
        if(!diff) continue;
        const box=el('details');box.open=!result.versions;
        box.append(el('summary','',label),el('pre','work-output',diff));details.append(box);
      }
      if(!result.versions) return;
      const v=result.versions;
      version(details,'Common ancestor',v.base);version(details,'Local',v.ours);version(details,'Incoming',v.theirs);
      if(v.merged?.state==='text') version(details,'Git merge result',v.merged);
      const form=el('div','work-form'),items=[['','Choose a resolution'],
        ['ours',v.ours.state==='absent'?'Use local deletion':'Keep local version'],
        ['theirs',v.theirs.state==='absent'?'Use incoming deletion':'Take incoming version']];
      if(result.editable) items.push(['custom','Edit resolved text']);
      const saved=choices.get(name),menu=select(form,'Resolution for '+name,items,saved?.choice || '');
      const editor=el('textarea','work-source');editor.wrap='off';editor.spellcheck=false;editor.setAttribute('aria-label','Resolved source for '+name);
      editor.value=saved?.text ?? v.merged?.text ?? v.ours.text ?? v.theirs.text;
      function choose(){
        editor.hidden=menu.value!=='custom';
        if(!menu.value) choices.delete(name);
        else choices.set(name,menu.value==='custom'?{choice:'custom',text:editor.value}:{choice:menu.value});
        update();
      }
      menu.onchange=choose;
      editor.oninput=()=>{if(menu.value==='custom') choices.set(name,{choice:'custom',text:editor.value});};
      editor.hidden=menu.value!=='custom';details.append(form,editor);
    }
    update();
    if(['diverged','fast-forward'].includes(review.relation)) applyForm.append(apply);
    applyForm.append(action('Defer update',async()=>{await call('defer',{id:review.id});clear();await draw(parent,state,currentTab);}));
    panel.append(applyForm);
    if(opened) await inspect(opened);
  }
  return {draw,clear};
})();
