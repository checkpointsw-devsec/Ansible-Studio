'use strict';

// Renames are proposed on copies of the drafts. Keep the underlying editor
// open and untouched until the user chooses the scope of the operation.
const renameUI=(()=>{
  const dialog=$('#rename-dialog'), list=$('#rename-results'), summary=$('#rename-summary');
  const message=$('#rename-message'), effect=$('#rename-effect'), names=$('#rename-names');
  const all=$('#rename-all'), only=$('#rename-only'), cancel=$('#rename-cancel');
  const close=$('#rename-close'), refresh=$('#rename-refresh');
  const labels={variables:'Variables',hosts:'Host',groups:'Group',play:'Play',register:'Registered result',loop:'Loop item',task:'Task'};
  const plural=(n,unit)=>n+' '+unit+(n===1?'':'s');
  const readable=keys=>keys.map((k,i)=>typeof k==='number'?'['+k+']':
    /^[A-Za-z_]\w*$/.test(k)?(i?'.':'')+k:'['+JSON.stringify(k)+']').join('');
  const sibling=name=>path.includes('/')?path.slice(0,path.lastIndexOf('/')+1)+name:name;
  let pending=null;
  function showReport(data) {
    list.replaceChildren();
    const groups=new Map();
    function file(name) {
      if(!groups.has(name)) groups.set(name,[]);
      return groups.get(name);
    }
    for(const row of data.references) file(row.path).push(row);
    for(const name of data.writes) file(name);
    for(const warning of data.warnings) file(warning.path).push(warning);
    const skipped=data.references.length-data.count;
    summary.textContent=plural(data.count,'reference')+' to update in '+plural(new Set(
      data.references.filter(row=>!row.reason).map(row=>row.path)).size,'file')+(skipped?' · '+skipped+' for review':'');
    const fragment=document.createDocumentFragment();
    for(const [name,rows] of groups) {
      const header=el('div','rename-file');
      header.append(icon('file'),el('span','',name),el('div','spacer'));
      if(name===pending.body.source) header.append(el('span','rename-flag','Definition'));
      if(data.drafts.includes(name)) header.append(el('span','rename-flag caution','Unsaved edits'));
      if(!data.writes.includes(name)) header.append(el('span','rename-flag caution','Unchanged'));
      fragment.append(header);
      for(const row of rows) {
        const line=el('div','rename-location');
        if(row.line) line.append(el('span','line','Line '+row.line+(row.column?' · Col '+row.column:'')));
        if(row.context) line.append(el('span','location',row.context));
        if(row.old && (pending.body.changes.length>1 || row.old.length>1))
          line.append(el('code','',readable(row.old)));
        if(row.reason) line.append(el('span','skipped',row.reason));
        fragment.append(line);
      }
    }
    if(!data.references.length) fragment.prepend(el('p','','No matching references found in the scanned files.'));
    list.append(fragment);
    const separate=(data.pending || []).filter(name=>!data.writes.includes(name));
    if(separate.length){
      const other=el('details');other.append(el('summary','','Other pending drafts scanned ('+separate.length+')'));
      for(const name of separate) other.append(el('div','rename-file',name));
      list.append(other);
    }
    list.scrollTop=0;
    message.hidden=!data.warnings.length && !data.drafts.length && !skipped;
    message.textContent=[
      data.drafts.length?'Saving also writes pending edits in the files marked “Unsaved edits”.':'',
      skipped || data.warnings.length?'Review the flagged locations. Skipped references will stay unchanged.':''
    ].filter(Boolean).join(' ');
    effect.replaceChildren(el('strong','',data.count?
      'Replace all listed matches and save '+plural(data.writes.length,'file')+'?':
      'Save the new name in '+plural(data.writes.length,'file')+'?'),
      el('small','','Rename only keeps the definition in your draft and leaves references unchanged. Dynamic lookups may need manual updates.'));
    all.textContent=data.count?'Replace all & save':'Rename & save';
    all.disabled=!data.writes.length;
    refresh.disabled=false;
  }
  async function loadReview() {
    const current=pending;
    if(!current || current.saving) return;
    current.revision=null;
    refresh.disabled=all.disabled=true;
    message.hidden=true;
    summary.textContent='Checking project references…';
    list.replaceChildren(el('p','','Scanning YAML files, included tasks and Jinja templates.'));
    effect.replaceChildren();
    try {
      const workspace=await sourceDrafts.renameSnapshot();
      const data=await api('rename-preview',{...current.body,workspace});
      if(pending!==current) return;
      current.revision=data.revision;
      showReport(data);
    } catch(err) {
      if(pending!==current) return;
      summary.textContent='Could not complete the review';
      list.replaceChildren(el('p','',err.message));
      effect.textContent='Rename only changes the draft and leaves references unchanged.';
      refresh.disabled=false;
    }
  }
  function finish(mode) {
    const done=pending;
    if(!done || done.saving) return;
    pending=null;
    dialog.close();
    done.resolve(mode);
  }
  cancel.onclick=close.onclick=()=>finish('cancel');
  dialog.oncancel=e=>{e.preventDefault();finish('cancel');};
  only.onclick=()=>finish('only');
  refresh.onclick=loadReview;
  all.onclick=async()=>{
    const item=pending;
    if(!item?.revision || item.saving) return;
    item.saving=true;
    for(const b of [cancel,close,all,only,refresh]) b.disabled=true;
    summary.textContent='Verifying and saving changes…';
    let result;
    try {
      const workspace=await sourceDrafts.renameSnapshot();
      result=await api('rename-apply',{...item.body,workspace,revision:item.revision});
    } catch(err) {
      message.hidden=false;
      message.textContent=err.message;
      summary.textContent='Review the project again before saving';
    } finally {
      for(const b of [cancel,close,only,refresh]) b.disabled=false;
      item.saving=false;
    }
    if(!result) return;
    item.saving=true;
    dialog.inert=true;
    setBusy(true);
    let note='Updated '+plural(result.count,'reference')+' and saved '+plural(result.writes.length,'file')+'.';
    try {
      await sourceDrafts.updated(result.reviewed || result.writes,{},item.body);
    } catch(err) {
      note='Files saved. Reopen the project to reload them. '+err.message;
    } finally {
      setBusy(false);
      dialog.inert=false;
      item.saving=false;
      finish('saved');
      // Let the parent form finish closing before positioning the toast.
      setTimeout(()=>notify(note),0);
    }
  };


  function review({scope,source,owner,changes,proposed,draft,index}) {
    if(pending) return Promise.resolve('cancel');
    const body={scope,source,changes,drafts:draft?[draft]:[]};
    if(owner) body.owner=owner;
    if(proposed) {
      body.book={path,plays:proposed,text:doc.text,original:canvasOriginal(doc),originalCompanions:doc.companions || {},dirty,
        invalid:doc.plays.some(p=>[...loopModel.walk(p.tasks)].some(({item})=>invalid.get(item)?.size))};
    }
    if(proposed) {
      const inner=scope!=='play' && activeGroup();
      body.source=inner?sibling(inner.args.file):path;
      body.play=inner || doc.kind==='tasks'?null:active;
      if(scope!=='play') body.task=index??selected;
    }
    names.replaceChildren();
    for(const {old,new:next} of changes) {
      const pair=el('div','rename-pair');
      pair.append(el('code','',readable(old)),icon('next'),el('code','',readable(next)));
      names.append(pair);
    }
    $('#rename-source').textContent=[labels[scope],owner,body.source].filter(Boolean).join(' · ');
    dialog.showModal();
    cancel.focus();
    return new Promise(resolve=>{
      pending={body:structuredClone(body),resolve,saving:false};
      loadReview();
    });
  }
  function inTask(scope,changes,changed,index=selected) {
    const proposed=structuredClone(doc.plays);
    const rows=loopModel.ancestors(proposed[active].tasks,groupPath).at(-1)?.children || proposed[active].tasks;
    rows[index]=changed;
    return review({scope,proposed,changes,index,owner:referenceView.plain(changed.name)});
  }
  function watch(input,item,scope) {
    const read=()=>scope==='register'?item.extras.register:item.extras.vars;
    let initial, wasDirty, previous;
    input.addEventListener('focus',()=>{
      initial=structuredClone(read());
      wasDirty=dirty;
      previous=undo.at(-1);
    });
    input.addEventListener('keydown',event=>{
      if(event.key==='Enter' && scope==='register') {
        event.preventDefault();
        input.blur();
      }
    });
    input.addEventListener('change',async()=>{
      if(!initial || task()!==item || pending || invalid.get(item)?.size) return;
      const after=read();
      let old=initial, next=after;
      if(scope==='task') {
        if(!isMap(initial) || !isMap(after)) return;
        const removed=Object.keys(initial).filter(key=>!Object.hasOwn(after,key));
        const added=Object.keys(after).filter(key=>!Object.hasOwn(initial,key));
        if(added.length!==1 || removed.length!==1) return;
        [old]=removed;[next]=added;
      }
      if(!old || !next || old===next || !/^[A-Za-z_]\w*$/.test(next)) return;
      // Naming a fresh REST task's generated result for the first time.
      if(item.id==null && scope==='register' && /^api_response(?:_\d+)?$/.test(old) &&
        !JSON.stringify(doc.plays).includes(old)) return;
      const result=await inTask(scope,[{old:[old],new:[next]}],item);
      if(result==='cancel') {
        item.extras[scope==='register'?'register':'vars']=initial;
        if(!wasDirty && undo.at(-1)!==previous) {
          undo.pop();dirty=false;
        }
        editKey=null;
        render();
      }
    });
  }
  return {review,inTask,watch};
})();
