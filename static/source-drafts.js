'use strict';

const sourceDrafts=(()=>{
  const buffers=new Map(), bundles=new Map();
  const linked=name=>[...(bundles.get(name) || [name])];
  function release(paths) {
    for(const n of paths) {buffers.delete(n);bundles.delete(n);}
    draftRecovery.changed();
  }
  const names=()=>[...buffers].filter(([,b])=>b.reconciled || b.created || b.text!==b.basis).map(([name])=>name);
  const sibling=(owner,name)=>owner.split('/').slice(0,-1).concat(name).join('/');
  async function structured() {
    const result=new Map();
    function add(name,entry) {
      const previous=result.get(name);
      const variants=new Map(previous?.variants);
      variants.set(entry.owner,entry.text);
      const multiple=previous?.multiple || (previous && (previous.original!==entry.original ||
        previous.text!==previous.original && entry.text!==entry.original && previous.text!==entry.text));
      const value=previous && entry.text===entry.original?previous:entry;
      result.set(name,{...value,variants,multiple,error:previous?.error || entry.conflict});
    }
    for(const [name,state] of pendingCanvas()) {
      const book=state.doc;
      try {
        const render=await api('render',{path:name,text:book.text,plays:book.plays,originalCompanions:book.companions || {}});
        add(name,{text:render.text,original:canvasOriginal(book),owner:name});
        for(const [child,text] of Object.entries(render.companions || {}))
          add(sibling(name,child),{text,original:book.companions?.[child] ?? null,owner:name});
      } catch(error) {
        add(name,{text:book.text,original:canvasOriginal(book),owner:name,conflict:name+' · '+error.message});
      }
    }
    for(const entry of projectUI.renameDrafts()){
      const original=projectUI.originalText(entry.path);
      try {
        const render=await api('project-draft-render',{...entry,original});
        add(entry.path,{original,text:render.text,owner:entry.path,conflict:projectUI.formError(entry.path)});
      } catch(error){
        add(entry.path,{original,text:original || '',owner:entry.path,conflict:entry.path+' · '+error.message});
      }
    }
    return result;
  }
  function variants(form) {
    return form?.multiple?[...form.variants].sort(([a],[b])=>a.localeCompare(b)).map(([owner,text])=>({owner,text})):[];
  }
  function sameVariants(left=[],right=[]) {
    return left.length===right.length && left.every((v,i)=>v.owner===right[i].owner && v.text===right[i].text);
  }
  async function snapshot() {
    const forms=await structured(), entries=new Map(), groups=new Map();
    const raw=new Set(names());
    for(const name of new Set([...forms.keys(),...raw])) {
      const form=forms.get(name), buffer=raw.has(name)?buffers.get(name):null, entry=buffer || form;
      const owner=form?.variants.has(name);
      if(!owner && !buffer && entry.original===entry.text) continue;
      const differentForms=form?.multiple && !sameVariants(variants(form),buffer?.acceptedForms);
      const differentSource=buffer && form && buffer.basis!==form.text;
      const conflict=form?.error || (differentForms?'Two forms have different edits to '+name+'. Review their changes first.':
        differentSource?name+' also changed in its form. Reconcile the two drafts before saving.':'');
      entries.set(name,{text:entry.text,original:entry.original,conflict,compare:differentForms || differentSource});
      for(const parent of form?.variants.keys() || []) {
        if(!groups.has(parent)) groups.set(parent,new Set([parent]));
        groups.get(parent).add(name);
      }
    }
    const families=new Map();
    for(const group of [...groups.values(),...new Set(bundles.values())]) {
      const family=new Set();
      for(const n of group) if(entries.has(n))
        for(const member of families.get(n) || [n]) family.add(member);
      for(const member of family) families.set(member,family);
    }
    function related(selected) {
      const result=new Set();
      for(const n of selected) if(!result.has(n))
        for(const member of families.get(n) || [n]) result.add(member);
      return [...result].sort();
    }
    return {entries,forms,raw,related};
  }
  function recoverySnapshot() {
    const canvases=pendingCanvas().map(([path,{doc}])=>({path,source:doc.text,original:canvasOriginal(doc),
      plays:doc.plays,companions:doc.companions || {}}));
    const forms=projectUI.renameDrafts().map(form=>({...form,original:projectUI.originalText(form.path)}));
    const sources=names().map(path=>{const b=buffers.get(path);return {path,original:b.original,text:b.text};});
    return {canvases,forms,sources,groups:[...new Set(bundles.values())].map(group=>[...group]),
      active:($('#workbench').open && workbench.activeTab==='Files' && workbench.sourcePath) ||
        projectExplorer.sourcePath || (projectUI.active()?projectUI.filename():path)};
  }
  function recover(entries,groups) {
    for(const [name] of entries)
      if(pendingFiles().includes(name) || pendingCanvas().some(([book,state])=>canvasPaths(book,state.doc).has(name)))
        throw Error('There is already an open draft for '+name+'. Review it first.');
    for(const [name,{latest,text,editor,mode}] of entries) {
      if(editor && (mode==='inventory' || mode==='variables')) {
        projectUI.recover(editor);
      } else if(editor && (mode==='tasks' || mode==='playbook')) {
        if(name===path) setDoc(name,editor,true);
        else canvasBuffers.set(name,{doc:editor,dirty:true,active:0,selected:editor.plays[0]?.tasks.length?0:-1,
          groupPath:[],undo:[],redo:[]});
      } else {
        const basis=latest ?? '';
        buffers.set(name,{original:latest,created:latest===null,reconciled:true,basis,text,undo:[],redo:[]});
      }
    }
    for(const group of groups) {
      const members=new Set(group.filter(name=>entries.has(name)));
      if(members.size>1) for(const name of members) bundles.set(name,members);
    }
    variablePicker.invalidate();
    projectExplorer.sync();
  }
  const supportsAnalysis=name=>/\.(?:ya?ml|j2|jinja2?)$/i.test(name);
  async function overlays(includeInventories=false) {
    const {entries}=await snapshot();
    return Object.fromEntries([...entries].filter(([name])=>includeInventories || supportsAnalysis(name)).map(([n,b])=>[n,b.text]));
  }
  async function open(name) {
    if(names().includes(name)) return buffers.get(name);
    const drafts=await structured();
    const staged=drafts.get(name);
    const source=staged || await api('workspace-source',{path:name});
    const old=buffers.get(name);
    const formPending=!!staged && (staged.text!==staged.original || !!staged.multiple);
    if(old && old.basis===source.text) {old.formPending=formPending;return old;}
    const buffer={original:staged?staged.original:source.text,text:source.text,basis:source.text,formPending,undo:[],redo:[]};
    buffers.set(name,buffer);return buffer;
  }
  async function canvasInput(name){
    const state=await snapshot(),entry=state.entries.get(name);
    if(entry?.conflict) throw Error(entry.conflict);
    return entry;
  }
  function adopt(name,entry){
    const buffer=buffers.get(name);
    if(!buffer || buffer.text!==entry.text) throw Error('The task draft changed while the canvas was opening.');
    buffer.basis=entry.text;buffer.created=false;buffer.reconciled=false;
  }
  async function create(name) {
    if(!name || buffers.has(name) || pendingFiles().includes(name)) throw Error('Choose a new project-relative source path.');
    const data=await api('workspace-new',{path:name});
    buffers.set(name,{...data,created:true,basis:'',undo:[],redo:[]});
    draftRecovery.changed();
    return name;
  }
  function change(buffer,value,group) {
    const time=Date.now();
    if(buffer.group!==group || time-(buffer.time || 0)>750 || !buffer.undo.length) {
      buffer.undo.push(buffer.text);if(buffer.undo.length>60) buffer.undo.shift();
    }
    buffer.group=group;buffer.time=time;buffer.redo=[];
    draftRecovery.changed();
    buffer.text=buffer.basis.includes('\r\n')?value.replace(/\r?\n/g,'\r\n'):value;
  }
  function travel(buffer,from,to) {
    if(!buffer[from].length) return;
    buffer[to].push(buffer.text);buffer.text=buffer[from].pop();buffer.group=null;
    draftRecovery.changed();
  }
  function canvasPaths(book,model) {
    const paths=new Set([book,...Object.keys(model.companions || {}).map(n=>sibling(book,n))]);
    for(const play of model.plays || []) for(const {item:task} of loopModel.walk(play.tasks || []))
      if(task.children && task.args?.file) paths.add(sibling(book,task.args.file));
    return paths;
  }
  function guard(book,model) {
    const paths=canvasPaths(book,model);
    for(const [owner,state] of pendingCanvas()) if(owner!==book){
      if([...canvasPaths(owner,state.doc)].some(n=>paths.has(n))) throw Error('Review and save the canvases that share this task file in Project tools.');
    }
    if([...paths].some(n=>linked(n).some(member=>!paths.has(member))) ||
       names().some(n=>linked(n).some(member=>paths.has(member))))
      throw Error('Use Review and save in Project tools to include the pending source edits.');
  }
  async function revision(text) {
    if(text===null) return null;
    const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(text));
    return Array.from(new Uint8Array(digest),n=>n.toString(16).padStart(2,'0')).join('');
  }
  async function prepare(selected,state,checkForms=true) {
    const picked=state.related(selected), changes=Object.create(null), revisions=Object.create(null);
    for(const n of picked) {
      const entry=state.entries.get(n);
      if(!entry) throw Error(n+' changed. Open the review again.');
      if(entry.conflict) throw Error(entry.conflict);
      changes[n]=entry.text;revisions[n]=await revision(entry.original);
    }
    if(checkForms) for(const [name,canvas] of pendingCanvas())
      if(picked.includes(name)) await validate(true,canvas.doc,false,name);
    return {changes,revisions};
  }
  async function moveWorkspace() {
    const state=await snapshot(), changes=Object.create(null), revisions=Object.create(null), conflicts=Object.create(null);
    const groups=[],seen=new Set();
    for(const [name,entry] of state.entries) {
      changes[name]=entry.text; revisions[name]=await revision(entry.original);
      if(entry.conflict) conflicts[name]=entry.conflict;
      if(!seen.has(name)) {
        const group=state.related([name]);group.forEach(n=>seen.add(n));
        if(group.length>1) groups.push(group);
      }
    }
    return {changes,revisions,groups,conflicts};
  }
  async function validateMove(selected) {
    for(const [name,canvas] of pendingCanvas()) if(selected.includes(name)) await validate(true,canvas.doc,false,name);
  }
  async function renameSnapshot() {
    const state=await snapshot(), selected=[...state.entries.keys()].filter(supportsAnalysis).sort();
    const payload=await prepare(selected,state,false);
    const groups=[],seen=new Set(),rawBases=Object.create(null),invalidForms=Object.create(null);
    for(const name of selected){
      if(!seen.has(name)){
        const members=state.related([name]);for(const n of members) seen.add(n);
        if(members.length>1) groups.push(members);
      }
      if(state.raw.has(name)) rawBases[name]=await revision(state.forms.get(name)?.text ?? buffers.get(name).basis);
    }
    for(const [name,canvas] of pendingCanvas()){
      try {await validate(true,canvas.doc,false,name);}
      catch(error){invalidForms[name]=error.message;}
    }
    return {...payload,groups,rawBases,invalidForms};
  }
  async function updated(paths,moves={},review={}) {
    release(paths);
    await refreshCanvasSources(paths);
    await projectUI.refreshRenamed(new Set(paths),{...review,moves});
    await projectExplorer.diskChanged(moves,review.removed || [],paths);
  }
  async function review(selectedName=null){
    const state=await snapshot(), choices=[...state.entries.keys()].sort();
    if(!choices.length) throw Error('There are no pending edits.');
    const box=workbench.body;box.replaceChildren(el('h2','','Review source changes'));
    const checks=choices.map(n=>{
      const label=el('label','work-check'),check=el('input');check.type='checkbox';check.checked=!selectedName || state.related([selectedName]).includes(n);check.value=n;
      label.append(check,document.createTextNode(n));
      const related=state.related([n]).filter(p=>p!==n);
      if(related.length) label.append(el('small','work-muted',' · saved with '+related.join(', ')));
      box.append(label);
      if(state.entries.get(n).compare){
        const panel=el('div');box.append(workbench.action('Compare edits to '+n,()=>gitUI.compareDraft(panel,n)),panel);
      }
      return check;
    });
    const footer=el('div','work-toolbar'),preview=el('div');box.append(footer,preview);
    let shown=null,sequence=0;
    const save=workbench.action('Save reviewed files',async()=>{
      const dialog=$('#workbench');
      dialog.inert=true;setBusy(true);
      try {
        const payload=await prepare(checks.filter(c=>c.checked).map(c=>c.value),await snapshot());
        if(JSON.stringify(payload)!==shown) throw Error('The review changed. Preview the selected files again.');
        const saved=await api('workspace-save',payload);
        await updated(saved.paths);await workbench.refresh();await workbench.openTab('Files');
        workbench.message('Saved '+saved.paths.join(', '));
      } finally {setBusy(false);dialog.inert=false;}
    });
    save.disabled=true;
    async function show() {
      const turn=++sequence,selected=checks.filter(c=>c.checked).map(c=>c.value);
      save.disabled=true;shown=null;preview.replaceChildren();
      if(!selected.length) return;
      let payload,result;
      try {
        payload=await prepare(selected,state);result=await api('workspace-preview',payload);
      } catch(error) {
        if(turn===sequence && preview.isConnected) workbench.message(error.message);
        return;
      }
      if(turn!==sequence || !preview.isConnected) return;
      workbench.message();
      for(const n of result.paths){
        preview.append(el('h3','work-path',n),el('pre','work-output',result.diffs[n] ||
          (payload.revisions[n]===null?'New empty file':'No text changes')));
        if(result.truncated?.includes(n)) preview.append(workbench.action('Open full draft of '+n,()=>workbench.navigate(n)));
      }
      shown=JSON.stringify(payload);save.disabled=false;
    }
    for(const c of checks) c.onchange=()=>{
      for(const other of checks) if(state.related([c.value]).includes(other.value)) other.checked=c.checked;
      show().catch(e=>workbench.message(e.message));
    };
    footer.append(save,workbench.action('Back to files',()=>workbench.openTab('Files')));
    await show();
  }
  async function stage(result) {
    const touched=Object.keys(result.changes), staged=[];
    const fresh=[];
    for(const n of touched) {
      if(result.before[n]===null){
        if(buffers.has(n)) throw Error(n+' already has a draft.');
        await api('workspace-new',{path:n});fresh.push(n);continue;
      }
      const current=await open(n);
      if(current.text!==result.before[n]) throw Error(n+' changed. Refresh the review.');
      staged.push([current,result.changes[n]]);
    }
    for(const n of fresh) buffers.set(n,{original:null,created:true,basis:'',text:result.changes[n],undo:[],redo:[]});
    for(const [b,value] of staged) {b.undo.push(b.text);b.redo=[];b.text=value;b.group=null;}
    const group=new Set(touched.flatMap(linked));
    if(group.size>1) for(const n of group) bundles.set(n,group);
    draftRecovery.changed();
    return touched;
  }
  async function comparison(name) {
    const b=await open(name), form=(await structured()).get(name);
    return {path:name,original:b.original,draft:b.text,basis:b.basis,form:form?.text,forms:variants(form)};
  }
  async function reconcile(compared,latest,value) {
    const current=await comparison(compared.path);
    if(current.draft!==compared.draft || current.form!==compared.form || !sameVariants(current.forms,compared.forms) ||
       current.original!==compared.original)
      throw Error('The draft changed. Compare it again before applying the reconciliation.');
    const b=buffers.get(compared.path);b.undo.push(b.text);b.original=latest;
    b.basis=compared.form ?? latest ?? '';b.acceptedForms=compared.forms;
    b.text=(latest || b.basis).includes('\r\n')?value.replace(/\r?\n/g,'\r\n'):value;
    b.reconciled=true;b.redo=[];b.group=null;
    draftRecovery.changed();
  }
  return {names,overlays,supportsAnalysis,recoverySnapshot,recover,open,canvasInput,adopt,create,change,travel,guard,review,updated,renameSnapshot,moveWorkspace,validateMove,stage,comparison,reconcile,revision,
    usesPath:name=>pendingFiles().includes(name) || pendingCanvas().some(([owner,state])=>canvasPaths(owner,state.doc).has(name)),
    pendingNames:async()=>[...(await snapshot()).entries.keys()],
    linked,canvasSaved:(name,model)=>release(canvasPaths(name,model)),discard:name=>release(linked(name)),get:name=>buffers.get(name)};
})();
