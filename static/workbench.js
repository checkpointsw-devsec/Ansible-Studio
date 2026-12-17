'use strict';

const workbench=(()=>{
  const dialog=$('#workbench'), nav=$('#work-tabs'), body=$('#work-body'), feedback=$('#work-feedback');
  const pages=new Map(), history=[], canvasCallers=new Map();
  let index=null, location=null, tabName='', revision=0, readSequence=0, pendingScan=null;
  let filter='', launchNames=[];
  function message(value='') {feedback.textContent=value;feedback.hidden=!value;}
  function action(label,fn,cls='') {
    const node=el('button',cls,label);
    node.type='button';
    node.onclick=async()=>{
      node.disabled=true;
      try {await fn();}
      catch(error){message(error.message);}
      finally {node.disabled=false;}
    };
    return node;
  }
  const groups = new Map();
  for (const [title, names] of [
    ['Project', ['Files','Problems','Variables','Effective value','Refactor']],
    ['Execution', ['Run','Tests','AWX']],
    ['Version control', ['Git','GitLab','GitHub']]
  ]) {
    const group=el('div','tool-group');
    group.setAttribute('role','presentation');
    const label=el('span','tool-group-label',title);
    label.setAttribute('aria-hidden','true');
    group.append(label);nav.append(group);
    for(const name of names) groups.set(name,group);
  }
  function register(name,draw) {
    const tab=action(name,()=>openTab(name));
    tab.id='tool-tab-'+name.toLowerCase().replaceAll(' ','-');
    tab.setAttribute('role','tab');tab.setAttribute('aria-controls','work-body');
    tab.setAttribute('aria-selected','false');tab.tabIndex=-1;
    pages.set(name,{draw,tab});(groups.get(name) || nav).append(tab);
  }
  nav.addEventListener('keydown',event=>{
    const tabs=[...nav.querySelectorAll('[role=tab]')], at=tabs.indexOf(event.target);
    if(at<0) return;
    if(event.key==='Enter' || event.key===' ') {
      event.preventDefault();tabs[at].click();return;
    }
    const previous='ArrowUp', next='ArrowDown';
    let index;
    if(event.key===previous) index=(at+tabs.length-1)%tabs.length;
    else if(event.key===next) index=(at+1)%tabs.length;
    else if(event.key==='Home') index=0;
    else if(event.key==='End') index=tabs.length-1;
    else return;
    event.preventDefault();
    tabs[at].tabIndex=-1;tabs[index].tabIndex=0;tabs[index].focus();
  });
  async function openTab(name) {
    const turn=++revision;
    sourceSearch.cancel();
    if(!dialog.open) dialog.showModal();
    message();tabName=name;
    for(const [label,{tab}] of pages) {
      tab.setAttribute('aria-selected',String(label===name));
      tab.tabIndex=label===name?0:-1;
    }
    const selectedTab=pages.get(name).tab;
    body.setAttribute('aria-labelledby',selectedTab.id);
    selectedTab.scrollIntoView({block:'nearest',inline:'nearest'});
    body.replaceChildren();
    try {await pages.get(name).draw(body,()=>revision===turn && dialog.open);}
    catch(err){if(revision===turn) message(err.message);}
  }
  async function refresh() {
    const request=(async()=>api('workspace-index',{drafts:await sourceDrafts.overlays(true),launchNames}))();
    pendingScan=request;
    const result=await request;
    if(pendingScan!==request) return pendingScan;
    index=result;setTaskFiles(index.taskFiles);projectExplorer.indexChanged(index);
    if(location && !index.files.includes(location.path)) location=null;
    const count=$('#work-problem-count');count.hidden=!index.problems.length;
    count.textContent=index.problems.length+' issue'+(index.problems.length===1?'':'s');
    return index;
  }
  function revealColumn(field,line,hit) {
    if(field.scrollWidth<=field.clientWidth) return;
    const style=getComputedStyle(field),context=document.createElement('canvas').getContext('2d');
    context.font=style.fontSize+' '+style.fontFamily;
    const tabWidth=context.measureText(' ').width*(parseFloat(style.tabSize)||2);
    function width(text,start){
      let x=start;
      for(const [index,part] of text.split('\t').entries()){
        if(index) x=(Math.floor(x/tabWidth)+1)*tabWidth;
        x+=context.measureText(part).width;
      }
      return x;
    }
    const start=width(line.slice(0,hit.column),0),end=width(hit.match,start);
    const padding=parseFloat(style.paddingLeft)+parseFloat(style.paddingRight);
    if(start<field.scrollLeft || end>field.scrollLeft+field.clientWidth-padding)
      field.scrollLeft=Math.max(0,start-field.clientWidth/5);
  }
  function jump(line,hit=null,focus=true) {
    const field=$('#work-source');
    if(!field) return;
    const lines=field.value.split('\n'), n=Math.min(Math.max(1,line || 1),lines.length);
    let at=0;
    for(let i=0;i<n-1;i++) at+=lines[i].length+1;
    if(focus) field.focus({preventScroll:true});
    const exact=hit && !hit.stale && n===line && lines[n-1].slice(hit.column,hit.column+hit.match.length)===hit.match;
    if(exact){
      field.setSelectionRange(at+hit.column,at+hit.column+hit.match.length);
      revealColumn(field,lines[n-1],hit);
    }
    else if(hit){
      field.setSelectionRange(at,at);
      message('The source changed since this match was found. Select a refreshed search result.');
    }else field.setSelectionRange(at,at+lines[n-1].length);
    field.scrollTop=Math.max(0,(n-3)*(parseFloat(getComputedStyle(field).lineHeight)||20));
    if(exact && focus) field.scrollIntoView({block:'nearest',inline:'nearest',behavior:'instant'});
    if(location){location.line=n;location.hit=exact?hit:null;}
    $('#work-position').textContent='Line '+n;
  }
  function row(label,detail,fn) {
    const node=action(label,fn,'work-result');
    if(detail) node.append(el('small','',detail));return node;
  }
  async function navigate(name,line=1,remember=true,hit=null) {
    if(!name) return;
    if(remember && location && (location.path!==name || location.line!==line)) history.push({...location});
    location={path:name,line,hit};await openTab('Files');
  }
  function renderMatches(node,currentTab) {
    node.replaceChildren();
    const search=filter.toLowerCase();
    const names=index.files.filter(n=>n.toLowerCase().includes(search));
    const symbols=search?index.symbols.filter(s=>(s.name+' '+s.module).toLowerCase().includes(search)):[];
    const shortcuts=el('div'),pager=el('div'),content=el('div','work-content-matches');
    node.append(shortcuts,pager,content);
    let shown=0;
    function more(){
      const end=Math.min(names.length+symbols.length,shown+(search?12:100));
      for(;shown<end;shown++){
        if(shown<names.length){const name=names[shown];shortcuts.append(row(name,'',()=>navigate(name)));}
        else{const item=symbols[shown-names.length];shortcuts.append(row(item.name,item.path+' · '+item.line,()=>navigate(item.path,item.line)));}
      }
      pager.replaceChildren();
      if(shown<names.length+symbols.length) pager.append(action('More files and tasks',more));
    }
    more();
    sourceSearch.show(content,filter,index.files,currentTab,hit=>navigate(hit.path,hit.line,true,hit));
  }
  function links(panel) {
    const here=location.path;
    const outgoing=index.links.filter(l=>l.source===here), incoming=index.links.filter(l=>l.target===here);
    function group(title,rows,make) {
      if(!rows.length) return;
      panel.append(el('h3','',title));
      for(const entry of rows) panel.append(make(entry));
    }
    group('Opens from this file',outgoing,l=>{
      if(l.target) return row(l.label,l.kind+(l.status==='depends on caller'?' · depends on caller':'')+' · line '+l.line,()=>navigate(l.target,l.targetLine));
      const wrap=el('div','work-unresolved');
      wrap.append(row(l.label,l.status+' · line '+l.line,()=>jump(l.line)));
      for(const t of l.targets || []) wrap.append(row(t.path,'Line '+t.line,()=>navigate(t.path,t.line)));
      return wrap;
    });
    group('Called by',incoming,l=>row(l.source,'Line '+l.line+' · '+l.kind,()=>navigate(l.source,l.line)));
    if(index.taskFiles.includes(here) && !incoming.length) panel.append(el('p','work-muted','No literal callers found in this project.'));
    group('Tasks',index.symbols.filter(s=>s.path===here),s=>row(s.name,s.section+' · line '+s.line,()=>jump(s.line)));
  }
  async function drawFiles(container,currentTab) {
    const request=++readSequence;
    if(!index) await refresh();
    if(!currentTab()) return;
    if(!location && index.files.length) location={path:index.files.includes(path)?path:index.files[0],line:1};
    const layout=el('div','work-grid'), sidebar=el('div','work-sidebar'), editor=el('div','work-editor');
    const search=el('input');search.type='search';search.placeholder='Find files, tasks, modules, or text';search.maxLength=256;
    search.setAttribute('aria-label',search.placeholder);search.value=filter;
    const matches=el('div','work-list'),find=()=>renderMatches(matches,currentTab);
    search.oninput=()=>{filter=search.value;find();};
    sidebar.append(search,matches);find();
    const toolbar=el('div','work-toolbar');
    const back=action('Back',()=>{const last=history.pop();return navigate(last.path,last.line,false,last.hit);});back.disabled=!history.length;
    const newPath=el('input','work-new-path');newPath.placeholder='tasks/shared.yml';newPath.setAttribute('aria-label','New source path');
    const create=action('New file',async()=>{const name=await sourceDrafts.create(newPath.value.trim());await refresh();await navigate(name);});
    const review=action('Review and save',sourceDrafts.review);review.id='work-review';
    review.disabled=!pendingFiles().length;
    toolbar.append(back,action('Refresh',async()=>{await refresh();await openTab('Files');}),newPath,create,review,action('Draft recovery',()=>draftRecovery.open()));
    editor.append(toolbar);layout.append(sidebar,editor);container.append(layout);
    if(!location){editor.append(el('p','','No editable files in this project.'));return;}
    const name=location.path, hit=location.hit, buffer=await sourceDrafts.open(name);
    const stale=hit && await sourceDrafts.revision(buffer.text)!==hit.revision;
    if(request!==readSequence || !currentTab()) return;
    const heading=el('div','work-toolbar');
    heading.append(el('strong','work-path',name));const pos=el('span','work-muted');pos.id='work-position';heading.append(pos);
    const field=el('textarea','work-source');field.id='work-source';
    field.wrap='off';field.spellcheck=false;field.setAttribute('aria-label','Source for '+name);field.value=buffer.text;
    const comparison=el('div'),compare=action('Compare with disk',()=>gitUI.compareDraft(comparison,name));
    function sync(){
      const pending=pendingFiles().includes(name) || buffer.formPending;
      compare.disabled=!pending;
      undoButton.disabled=!buffer.undo.length;redoButton.disabled=!buffer.redo.length;
      review.disabled=!pendingFiles().length;
      heading.firstChild.textContent=name+(pending?' •':'');
    }
    function travel(from,to){sourceDrafts.travel(buffer,from,to);field.value=buffer.text;sourceAssist.changed(field);sync();if(filter) find();}
    const undoButton=action('Undo',()=>travel('undo','redo')),redoButton=action('Redo',()=>travel('redo','undo'));
    heading.append(undoButton,redoButton,action('Discard source draft',async()=>{
      if(sourceDrafts.names().includes(name) && !confirm('Discard source edits to '+sourceDrafts.linked(name).join(', ')+'?')) return;
      sourceDrafts.discard(name);await refresh();
      if(!index.files.includes(name)) location=null;
      await openTab('Files');
    }));
    field.onblur=()=>{buffer.group=null;};
    field.onbeforeinput=()=>{if(field.selectionStart!==field.selectionEnd) buffer.group=null;};
    field.oninput=e=>{sourceDrafts.change(buffer,field.value,e.inputType);sync();if(filter) find();};
    field.onkeydown=e=>{
      if(!(e.ctrlKey || e.metaKey)) return;
      if(e.key.toLowerCase()==='s'){e.preventDefault();sourceDrafts.review().catch(err=>message(err.message));}
      if(e.key.toLowerCase()==='z'){e.preventDefault();e.shiftKey?travel('redo','undo'):travel('undo','redo');}
    };
    sync();
    heading.append(compare);
    if(index.taskFiles.includes(name)) heading.append(action('Open task canvas',()=>taskCanvas(name)));
    if(index.symbols.some(s=>s.path===name)) heading.append(action('Explain value at this task',()=>{
      const line=field.value.slice(0,field.selectionStart).split('\n').length;
      return effectiveUI.at(name,line);
    }));
    editor.append(heading,field,comparison);
    sourceAssist.attach(field,name,(next,line)=>navigate(next,line));
    const relationships=el('div','work-links');editor.append(relationships);links(relationships);
    jump(location.line,stale?{...hit,stale:true}:hit,document.activeElement!==search);
  }
  async function canvasLocation() {
    await refresh();
    const group=activeGroup();
    const source=group?path.split('/').slice(0,-1).concat(group.args.file).join('/'):path;
    const play=group || doc.kind==='tasks'?null:active;
    const section=index.symbols.find(s=>s.path===source && s.play===play && (s.section==='tasks' && s.task===selected || play===null && s.trail.length===1 && s.trail[0]===selected));
    const target=index.links.find(l=>l.source===source && l.play===play &&
      (current()?.readonly?l.kind==='playbook':l.task===selected || play===null && l.trail.length===1 && l.trail[0]===selected) && l.target);
    return {source,section,target};
  }
  function callingBooks(name){
    const found=new Set(),seen=new Set([name]),pending=[name];
    while(pending.length){
      const target=pending.pop();
      for(const edge of index?.links || []) if(edge.target===target && ['role','tasks','playbook','handler'].includes(edge.kind)){
        if(index.playbooks.includes(edge.source)) found.add(edge.source);
        if(!seen.has(edge.source)){seen.add(edge.source);pending.push(edge.source);}
      }
    }
    const first=canvasCallers.get(name);return [...(found.delete(first)?[first]:[]),...[...found].sort()];
  }
  async function taskCanvas(name,caller){
    if(projectUI.active() && !await projectUI.navigate('playbooks')) return;
    if(await openFile(name,true)){
      if(caller) canvasCallers.set(name,index?.playbooks.includes(caller)?caller:canvasCallers.get(caller));
      if(dialog.open) dialog.close();
    }
  }
  async function includedCanvas(){
    const {source,target,section}=await canvasLocation();
    if(!target || !index.taskFiles.includes(target.target)){
      await navigate(source,section?.line || 1);message('This include has no local task file to open.');return;
    }
    return taskCanvas(target.target,source);
  }
  async function fromCanvas(onlyLink=false) {
    const {source,section,target}=await canvasLocation();
    return onlyLink && target?navigate(target.target,target.targetLine):navigate(source,section?.line || 1);
  }
  async function breakpointCanvas(){
    const {source,section}=await canvasLocation();
    if(!section)throw Error('Select a saved task before setting a breakpoint.');
    return taskBreakpoints.at(source,section.line,section.trail);
  }
  async function explainCanvas(){
    const {source,section}=await canvasLocation();
    if(!section) throw Error('Open the task source to choose the consuming line.');
    return effectiveUI.at(source,section.line,section.trail);
  }
  $('#work-open').onclick=()=>{index=null;return openTab('Files');};
  $('#work-close').onclick=()=>dialog.close();
  dialog.addEventListener('close',()=>{if(!dialog.open) sourceSearch.cancel();});
  register('Files',drawFiles);
  return {register,openTab,navigate,refresh,fromCanvas,includedCanvas,callingBooks,explainCanvas,breakpointCanvas,action,row,message,draftNames:sourceDrafts.names,checkCanvasSave:sourceDrafts.guard,
    get launchNames(){return [...launchNames];},
    async setLaunchNames(names){
      const previous=launchNames;launchNames=[...new Set(names)];
      try {return await refresh();} catch(err){launchNames=previous;throw err;}
    },
    get index(){return index;},get activeTab(){return tabName;},
    get body(){return body;},get sourcePath(){return location?.path;}};
})();
