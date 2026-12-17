'use strict';
const $ = selector => document.querySelector(selector);
const el = (tag, cls, label) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (label != null) node.textContent = label;
  return node;
};
const paths = {
  info:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0z M12 11v6 M12 7v.4',
  more:'M5 12h.2M12 12h.2M19 12h.2', lock:'M5 10h14v11H5z M8 10V7a4 4 0 0 1 8 0v3',
  panel:'M3 4h18v16H3z M9 4v16', locate:'M12 3v3m0 12v3M3 12h3m12 0h3 M18 12a6 6 0 1 1-12 0 6 6 0 1 1 12 0z', alert:'M12 3 2 21h20z M12 9v5m0 3v.2',
  folder:'M3 5a1 1 0 0 1 1-1h5l2 3h9a1 1 0 0 1 1 1v11H3z M3 10h18',
  braces:'M9 4H7a2 2 0 0 0-2 2v4l-2 2 2 2v4a2 2 0 0 0 2 2h2 M15 4h2a2 2 0 0 1 2 2v4l2 2-2 2v4a2 2 0 0 1-2 2h-2',
  group:'M3 16h6v5H3z M15 16h6v5h-6z M9 3h6v5H9z M12 8v4H6v4 M12 12h6v4',
  refresh:'M20 11a8 8 0 1 0-1.6 6M20 4v7h-7',
  next:'m9 6 6 6-6 6',
  layers: 'M12 3 2 8l10 5 10-5z M2 12l10 5 10-5 M2 16l10 5 10-5',
  file: 'M6 3h8l5 5v13H6z M14 3v6h5 M9 13h7 M9 17h5',
  plus: 'M12 5v14 M5 12h14', close:'M6 6l12 12M18 6 6 18',
  save:'M4 3h13l4 4v14H4z M8 3v6h8V3 M8 21v-8h9v8',
  code:'M7 6l-6 6 6 6 M17 6l6 6-6 6 M14 3l-4 18',
  search:'M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0z M16 16l5 5',
  edit:'M4 16 17 3l4 4L8 20l-5 1z M14 6l4 4',
  undo:'M9 5l-6 6 6 6 M4 11h10q7 0 7 8',
  redo:'M15 5l6 6-6 6 M20 11H10q-7 0-7 8',
  grid:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  settings:'M3 7h3m5 0h10 M3 17h10m5 0h3 M6 4h5v6H6z M13 14h5v6h-5z',
  up:'M6 15l6-6 6 6',down:'M6 9l6 6 6-6',
  copy:'M8 8h12v13H8z M16 5V3H4v13h1',
  trash:'M3 6h18 M9 6V3h6v3 M6 6l1 15h10l1-15 M10 10v7m4-7v7',
  server:'M3 4h18v6H3z M3 14h18v6H3z M6 7h2 M6 17h2',
  terminal:'M3 4h18v16H3z M7 9l3 3-3 3 M13 15h4',
  check:'M21 12a9 9 0 1 1-9-9q3 0 5 1.5 M8 11l4 4 9-10',
  chat:'M3 4h18v13H9l-5 4v-4H3z M7 9h10m-10 4h6',
  shield:'M12 2l8 3v6q0 7-8 11-8-4-8-11V5z M8 11l3 3 5-6',
  key:'M13 9a5 5 0 1 1 2 4L8 20H3v-4l8-8 M17 7h.1',
  clock:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v5l4 2',
  link:'M10 14a5 5 0 0 1 0-7l3-3a5 5 0 0 1 7 7l-2 2 M14 10a5 5 0 0 1 0 7l-3 3a5 5 0 0 1-7-7l2-2',
  play:'M6 3l14 9-14 9z', arrow:'M12 4v15m-4-4 4 4 4-4',
};
function icon(key) {
  const span = el('span','icon');
  span.setAttribute('aria-hidden','true');
  span.innerHTML = `<svg viewBox="0 0 24 24"><path d="${paths[key] || paths.grid}"/></svg>`;
  return span;
}
document.querySelectorAll('[data-icon]').forEach(node => node.append(icon(node.dataset.icon)));
function button(label, key, fn) {
  const b = el('button', key ? 'icon-btn' : '', key ? null : label);
  if (key) { b.append(icon(key)); b.title = label; b.setAttribute('aria-label', label); }
  b.onclick = fn;
  return b;
}
function placeNotifications() {
  const toast = $('#toast');
  const dialog = document.activeElement?.closest('dialog[open]') || [...document.querySelectorAll('dialog[open]')].at(-1);
  const parent = dialog || document.body;
  if (toast.parentElement !== parent) parent.append(toast);
}
function notify(msg, options={}) {
  placeNotifications();
  const toast=$('#toast'), item=el('div','studio-notice'), message=el('span','notice-text',msg);
  item.dataset.tone=options.error?'error':options.success?'success':'info';
  message.setAttribute('role',options.error?'alert':'status');
  item.append(icon(options.error?'alert':options.success?'check':'info'),message);
  function close(){item.remove();toast.hidden=!toast.children.length;}
  if(options.action){
    const undo=el('button','notice-action',options.label || 'Undo');
    undo.onclick=async()=>{
      undo.disabled=true;
      try {await options.action();close();}
      catch(error){message.setAttribute('role','alert');message.textContent=msg+' · '+error.message;item.dataset.tone='error';undo.disabled=false;}
    };
    item.append(undo);
    const earlier=toast.querySelectorAll('.studio-notice:has(.notice-action)');
    if(earlier.length>=8) earlier[0].remove();
  }else{
    for(const old of toast.querySelectorAll('.studio-notice:not(:has(.notice-action))')) old.remove();
  }
  item.append(button('Dismiss notification','close',close));
  toast.append(item);toast.hidden=false;
  if(!options.action) setTimeout(close,options.error?12000:6000);
  return close;
}
document.addEventListener('close',()=>{if(!$('#toast').hidden) placeNotifications();},true);
function report(err) {
  notify(err.message,{error:true});
  $('#status').textContent = err.message;
  $('#status').title = err.message;
}
const projectId=new URLSearchParams(location.search).get('project') || '';
async function api(route, data = {}, signal) {
  const response = await fetch('/api/' + route, {
    method:'POST', headers:{'Content-Type':'application/json','X-Studio-Token':$('meta[name=session]').content,'X-Studio-Project':projectId},
    body:JSON.stringify(data),signal
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}
const shortcuts = [
  {name:'studio.python', library:'studio', description:'Embed Python code in an Ansible command task'},
  {name:'studio.bash', library:'studio', description:'Embed Bash code in an Ansible shell task'},
  {name:'studio.rest', library:'studio', description:'Send an HTTP or HTTPS request with ansible.builtin.uri and register the response'},
];
const checkPointLibraries = {'check_point.mgmt':'Check Point Management','check_point.gaia':'Check Point Gaia'};
const sshModules = ['wait_for_connection','ping','known_hosts','authorized_key','openssh_keypair','openssh_cert','command','script','raw','copy','shell','synchronize'];
const labels = {
  'studio.rest':'REST API', 'studio.python':'Python script', 'studio.bash':'Bash script', wait_for_connection:'Wait for connection',
  ping:'Ping host', debug:'Debug message',setup:'Gather facts',assert:'Assert condition',known_hosts:'Known hosts',
  authorized_key:'Authorized key', openssh_keypair:'SSH key pair',openssh_cert:'SSH certificate',
  command:'Run command',shell:'Run shell',script:'Run script file',copy:'Copy file',set_fact:'Set fact',
  file:'Manage file',template:'Render template',service:'Manage service',uri:'HTTP request'
};
const short = name => name.split('.').at(-1);
function title(name) {
  const key = short(name);
  return labels[name] || labels[key] || key.replace(/^cp_(?:mgmt|gaia)_/,'').replaceAll('_',' ').replace(/^./, c => c.toUpperCase()).replace(/\b(https|http|vpn|ssh|dns|tcp|udp|api|nat|ntp|dhcp|vlan|snmp|bgp|ospf|rip|grub)\b/gi,m => m.toUpperCase());
}
function badge(name) {
  let [glyph, color] = ['grid','blue'];
  const key = short(name);
  if (name.startsWith('check_point.')) [glyph,color]=['shield','rose'];
  else if (name==='studio.rest' || key==='uri') [glyph,color]=['link','cyan'];
  else if (name==='studio.python') [glyph,color]=['code','violet'];
  else if (['command','bash','shell','raw','script'].includes(key)) [glyph,color]=['terminal','green'];
  else if (key.includes('key') || key==='known_hosts') [glyph,color]=['key','amber'];
  else if (key==='wait_for_connection' || key==='wait_for' || key==='pause') [glyph,color]=['clock','blue'];
  else if (key==='assert' || key==='ping') [glyph,color]=['check','green'];
  else if (key==='debug') [glyph,color]=['chat','amber'];
  else if (key==='setup' || key==='service') [glyph,color]=['server','cyan'];
  else if (/file|template|copy|import|include/.test(key)) [glyph,color]=['file','violet'];
  const b=el('span','badge '+color);
  b.append(icon(glyph));
  return b;
}
let libraries=[], modules=[], files=[], taskFiles=[], doc, path='', active=0, selected=0, dirty=false, busy=false;
let undo=[], redo=[], editKey=null, drop=null, version=0;
const canvasBuffers=new Map();
const canvasOriginal=model=>Object.hasOwn(model,'original')?model.original:model.text || null;
function filePicker(){
  const picker=$('#file'), known=new Set(), playbooks=document.createElement('optgroup'), shared=document.createElement('optgroup');
  playbooks.label='Playbooks';shared.label='Task files';
  for(const name of [...files,...taskFiles,...canvasBuffers.keys(),path]){
    if(!name || known.has(name)) continue;
    known.add(name);
    const isShared=taskFiles.includes(name) || (name===path?doc:canvasBuffers.get(name)?.doc)?.kind==='tasks';
    const placeholder=name===path && name==='untitled.yml' && !dirty && !doc?.text && !files.length && !taskFiles.length;
    (isShared?shared:playbooks).append(new Option(placeholder?'No playbook open':name,name,false,name===path));
  }
  picker.replaceChildren(...[playbooks,shared].filter(group=>group.children.length));picker.value=path;
}
function setTaskFiles(names){taskFiles=names || [];if(doc) filePicker();}
function canvasState() {
  return {doc,dirty,active,selected,groupIndex,undo,redo};
}
function retainCanvas() {
  if(doc && (dirty || undo.length || redo.length)) canvasBuffers.set(path,canvasState());
}
function pendingCanvas() {
  const states=new Map(canvasBuffers);
  if(doc) states.set(path,canvasState());
  return [...states].filter(([,state])=>state.dirty);
}
function pendingFiles() {
  return [...new Set([...pendingCanvas().map(([name])=>name),...projectUI.unsavedFiles(),...workbench.draftNames()])];
}
async function refreshCanvasSources(changed) {
  const touched=new Set(changed);
  const affected=(name,model)=>touched.has(name) || Object.keys(model?.companions || {}).some(n=>
    touched.has(name.split('/').slice(0,-1).concat(n).join('/')));
  for(const [name,state] of canvasBuffers) if(affected(name,state.doc)) canvasBuffers.delete(name);
  files=(await api('start')).files;
  if(!doc || !affected(path,doc)){filePicker();return;}
  let saved=null;
  if(files.includes(path)) saved=await api('open',{path});
  else if(doc.kind==='tasks'){
    try {saved=await api('open',{path,kind:'tasks'});}
    catch { /* A source edit or rename can change which canvas owns this path. */ }
  }
  if(!saved) {
    const disk=await api('workspace-index',{drafts:{}});
    setTaskFiles(disk.taskFiles);
    if(taskFiles.includes(path)) saved=await api('open',{path,kind:'tasks'});
  }
  if(saved) {
    const play=Math.min(active,saved.plays.length-1);
    const outer=saved.plays[play]?.tasks || [];
    const nested=groupIndex>=0 && Array.isArray(outer[groupIndex]?.children)?groupIndex:-1;
    const items=nested<0?outer:outer[nested].children;
    setDoc(path,saved,false,{active:play,groupIndex:nested,selected:Math.min(selected,items.length-1),dirty:false,undo:[],redo:[]});
  }
  else {
    const next=files[0] || taskFiles[0],retained=canvasBuffers.get(next);
    if(next) setDoc(next,retained?.doc || await api('open',{path:next,kind:taskFiles.includes(next)?'tasks':undefined}),false,retained);
    else setDoc('untitled.yml',{text:'',variables:[],plays:[{name:'New play',hosts:'all',tasks:[]}]});
  }
}
const details=new Map();
const current = () => doc?.plays[active];
let groupIndex=-1;
const activeGroup = () => current()?.tasks[groupIndex];
const tasks = () => activeGroup()?.children || current()?.tasks || [];
const task = () => tasks()[selected];
function resolveModule(name) {
  return modules.find(m=>m.name===name) || modules.find(m=>m.name==='ansible.builtin.'+name);
}
function isSSH(m) {
  return m.groups?.includes('SSH') || (['ansible.builtin','ansible.posix','community.crypto'].includes(m.library) && sshModules.includes(short(m.name)));
}
// Keep the sidebar and its filter in the same order. Imported collections follow.
const componentGroups={
  ...checkPointLibraries,
  ssh:'SSH & remote access',
  'ansible.builtin':'ansible.builtin',
  'ansible.posix':'ansible.posix',
  studio:'Custom scripts',
  api:'API',
  local:'Local'
};
let catalogRevision=null;
function setCatalog(data, filter='', search='') {
  catalogRevision=data.catalogRevision ?? catalogRevision;
  modules=[...shortcuts,...data.modules];
  libraries=data.libraries;
  details.clear();
  const select=$('#filter');
  select.replaceChildren(new Option('All libraries',''));
  const available=new Set(libraries.map(lib=>lib.id));
  for (const key of new Set([...Object.keys(componentGroups),...available])) {
    if (!key.includes('.') || available.has(key)) select.add(new Option(componentGroups[key] || key,key));
  }
  select.value=Array.from(select.options).some(option=>option.value===filter)?filter:'';
  $('#search').value=search;
  renderLibrary();
}
function renderLibrary() {
  const search=$('#search').value.trim().toLowerCase();
  const filter=$('#filter').value;
  const container=$('#modules');
  container.replaceChildren();
  const groups=new Map();
  for (const m of modules) {
    // An explicit collection filter includes its SSH modules, too.
    const group=m.name==='studio.rest'?'api':isSSH(m) && (!filter || filter==='ssh')?'ssh':m.library;
    if (filter && group!==filter) continue;
    if (search && ![m.name,m.description,title(m.name),group,componentGroups[group]].join(' ').toLowerCase().includes(search)) continue;
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push(m);
  }
  if (!search && (!filter || filter==='local') && !groups.has('local')) groups.set('local',[]);
  if (!groups.size) container.append(el('p','muted','No matching modules. Try another library or search term.'));
  for (const name of new Set([...Object.keys(componentGroups),...groups.keys()])) {
    const list=groups.get(name);
    if (!list) continue;
    const section=el('details','group');
    section.dataset.library=name;
    section.open=!!filter || !!search;
    const summary=el('summary','',componentGroups[name] || name);
    summary.title=name;
    summary.append(el('span','total',list.length));
    section.append(summary);
    const addItems=()=>{
      if (!section.open || section.childElementCount>1) return;
      if (!list.length) {
        section.append(el('p','muted','Add a folder of custom Ansible modules or place them in the project’s library/ folder.'),
          button('Add local modules',null,()=>$('#add-library').click()));
      }
      for (const m of list) {
        const b=el('button','component');
        b.dataset.module=m.name;
        b.draggable=true;
        b.title=m.name+' — '+m.description;
        b.append(badge(m.name),el('span','item-name',title(m.name)),icon('plus'));
        b.onclick=()=>addModule(m.name,selected+1);
        b.ondragstart=e=>startDrag(e,{module:m.name});
        b.ondragend=clearDrag;
        section.append(b);
      }
    };
    section.ontoggle=addItems;
    if(section.open) addItems();
    container.append(section);
  }
}
function snapshot() {
  return {plays:structuredClone(doc.plays),active,selected,groupIndex,dirty};
}
function track(key=null) {
  if (!key || key!==editKey) {
    undo.push(snapshot());
    if (undo.length>60) undo.shift();
    redo=[];
  }
  editKey=key;
  dirty=true;
  updateStatus();
}
function restore(from,to) {
  if (!from.length) return;
  to.push(snapshot());
  const state=from.pop();
  doc.plays=state.plays;
  ({active,selected,groupIndex,dirty}=state);
  editKey=null;
  render();
}
function updateStatus() {
  if (projectUI.active()) return projectUI.status();
  projectUI.markTabs();
  $('#status').textContent=dirty ? 'Unsaved changes' : 'Saved';
  $('#status').title=path;
  $('#undo').disabled=!undo.length;
  $('#redo').disabled=!redo.length;
  $('#save').disabled=!dirty || busy;
  projectExplorer.sync();
}
function setDoc(filename,data,isNew=false,retained=null) {
  path=filename;
  doc=data;
  if(doc.kind==='tasks' && !Object.hasOwn(doc,'original')) doc.original=doc.text;
  variablePicker.invalidate();
  active=0;
  groupIndex=-1;
  selected=tasks().length ? 0 : -1;
  undo=[]; redo=[]; editKey=null;
  dirty=isNew;
  if(retained) ({active,selected,groupIndex,undo,redo,dirty}=retained);
  canvasBuffers.delete(filename);
  filePicker();
  $('#scroll').scrollTop=0;
  render();
}
function render() {
  const play=current();
  $('#play').replaceChildren(...doc.plays.map((p,i)=>new Option(referenceView.plain(p.name) || 'Play '+(i+1),i)));
  const shared=doc.kind==='tasks';
  $('#play').hidden=shared;$('#play-settings').hidden=shared;$('#canvas-callers').hidden=!shared;
  if(!shared) $('#play').add(new Option('+ Add another play…','new'));
  $('#play').value=active;
  $('#play-settings').disabled=!!play.readonly;
  $('#hosts').textContent=shared?(path.split('/').includes('handlers')?'Handler task file':'Shared task file'):[referenceView.plain(Array.isArray(play.hosts)?play.hosts.join(', '):play.hosts),play.connection && play.connection!=='default' ? play.connection.toUpperCase() : 'Inventory'].filter(Boolean).join('   ·   ');
  $('#hosts').prepend(icon(shared?'file':'server'));
  $('#count').textContent=tasks().length+(tasks().length===1?' task':' tasks');
  $('#insert').hidden=!!play.readonly;
  renderFlow();
  updateStatus();
  return inspect();
}
function choose(index,focus=false) {
  selected=index;
  editKey=null;
  renderFlow();
  inspect();
  if (focus) {
    $('#steps .chosen')?.scrollIntoView({block:'nearest'});
  }
}
function addModule(name,index,source=null) {
  if (!current() || current().readonly) return notify('Open an editable play before adding a task.');
  const item={name:title(name),module:name,args:{},extras:{}};
  if (name==='studio.rest' || name==='ansible.builtin.uri') restAPI.create(item);
  else if (name==='studio.python' || name==='studio.bash') createScriptTask(item,name,source);
  else if (['ansible.builtin.raw','ansible.builtin.meta'].includes(name)) item.args='';
  track();
  tasks().splice(index,0,item);
  choose(index,true);
  $('#task-name')?.select();
}
function move(from,index) {
  if (index<0 || index>=tasks().length || from===index) return;
  track();
  tasks().splice(index,0,tasks().splice(from,1)[0]);
  choose(index);
  $('#steps .chosen')?.scrollIntoView({block:'nearest'});
}
function perform(action,index) {
  if (action==='up' || action==='down') return move(index,index+(action==='up'?-1:1));
  if (action==='copy') {
    const copy=structuredClone(tasks()[index]);
    loopModel.resetCopy(copy);
    copy.name=(copy.name || title(copy.module))+' copy';
    if (restAPI.isTask(copy) && copy.extras.register) copy.extras.register=restAPI.resultName();
    track();
    tasks().splice(index+1,0,copy);
    choose(index+1,true);
  } else if (action==='trash') {
    track();
    tasks().splice(index,1);
    choose(Math.min(index,tasks().length-1));
  }
}
function startDrag(e,value) {
  drop=value;
  e.dataTransfer.effectAllowed=value.module?'copy':'move';
  e.dataTransfer.setData('text/plain',value.module || String(value.from));
  document.body.classList.add('dragging');
}
function clearDrag() {
  drop=null;
  document.body.classList.remove('dragging');
  document.querySelectorAll('.drop-target').forEach(n=>n.classList.remove('drop-target'));
}
function slot(e) {
  return [...document.querySelectorAll('.step')].filter(n=>{
    const rect=n.getBoundingClientRect();
    return e.clientY>rect.top+rect.height/2;
  }).length;
}
function renderFlow() {
  const steps=$('#steps');
  steps.replaceChildren();
  loopUI.sync();
  $('#extract-tasks').disabled=!tasks().length || !!current()?.readonly;
  $('#insert-label').textContent=tasks().length?'Add task':'Add first task';
  $('#count').textContent=tasks().length+(tasks().length===1?' task':' tasks');
  if (current().readonly) {
    const notice=el('div','notice','This entry imports another playbook. ');
    notice.append(workbench.action('Follow import',()=>workbench.fromCanvas(true)));
    steps.append(notice);
  }
  tasks().forEach((item,i)=>{
    const kind=scriptType(item);
    const card=el('article','step'+(i===selected?' chosen':''));
    card.tabIndex=0;
    card.draggable=true;
    card.dataset.index=i;
    card.ondragstart=e=>startDrag(e,{from:i});
    card.ondragend=clearDrag;
    card.onclick=()=>choose(i,true);
    card.onkeydown=e=>{if(e.target===card && e.key==='Enter') choose(i,true);};
    const body=el('div','step-body');
    body.append(el('strong','task-label',referenceView.plain(item.name) || title(item.module)),el('code','fqcn',kind?scriptCaption(item):restAPI.isTask(item)?restAPI.caption(item):item.module));
    loopUI.decorate(item,card,body);
    const grip=el('span','grip','⠿');
    const actions=el('div','tools');
    for (const [action,label] of [['up','Move up'],['down','Move down'],['copy','Duplicate'],['trash','Delete']]) {
      if((item.readonly || item.children?.some(loopModel.immovable)) && action==='copy') continue;
      const b=button(label,action,e=>{e.stopPropagation();perform(action,i);});
      b.dataset.action=action;
      b.disabled=(action==='up' && i===0) || (action==='down' && i===tasks().length-1);
      actions.append(b);
    }
    card.append(grip,badge(kind || item.module),body,actions);
    if(activeGroup() && tasks().length===1) actions.querySelector('[data-action="trash"]').disabled=true;
    const insert=button('Insert task below','plus',e=>{e.stopPropagation();insertAt(i+1);});
    insert.classList.add('between');
    card.append(insert);
    steps.append(card);
  });
  annotateOrder();
  renderDeps();
}


const invalid = new WeakMap();
const isMap = v => v!==null && typeof v==='object' && !Array.isArray(v);
const present = value => value !== undefined && value !== null && value !== '';
const fieldId = (kind,key)=>kind+'-'+key;
const keywords = {
  register:{type:'str',description:'Save the task result under this variable name.'},
  when:{type:'str',description:'Conditional expression, for example disk.stdout | int > 100.'},
  loop:{type:'list'}, changed_when:{type:'raw'}, failed_when:{type:'raw'}, delegate_to:{type:'str'},
  become:{type:'bool'}, become_user:{type:'str'}, no_log:{type:'bool'}, ignore_errors:{type:'bool'},
  notify:{type:'list'}, run_once:{type:'bool'}, environment:{type:'dict'}, vars:{type:'dict'},
  tags:{type:'list'}, until:{type:'str'}, retries:{type:'int'}, delay:{type:'int'}, args:{type:'dict'}
};
function updateName(item) {
  const card=$('#steps .chosen .task-label');
  if (card) card.textContent=referenceView.plain(item.name) || title(item.module);
}
function getDetails(name) {
  if (!details.has(name)) {
    const request=api('detail',{name}).catch(error=>{
      if (details.get(name)===request) details.delete(name);
      throw error;
    });
    details.set(name,request);
  }
  return details.get(name);
}
function valueOf(raw,type) {
  const text=raw.trim();
  if (text.startsWith('{{') || text.startsWith('{%')) return raw;
  if (!text) return raw;
  if (type==='list' || type==='dict') {
    const obj=JSON.parse(text);
    if (type==='list'?!Array.isArray(obj):!isMap(obj)) throw Error('Wrong value type');
    return obj;
  }
  if (type==='bool' && ['true','false'].includes(text)) return text==='true';
  if (type==='int' || type==='float') {
    const n=Number(text);
    if (!Number.isFinite(n) || type==='int' && !Number.isSafeInteger(n)) throw Error('Expected a number');
    return n;
  }
  if (type==='raw') {try {return JSON.parse(text);} catch {return raw;}}
  return raw;
}
function makeField(item,kind,key,spec={},options={}) {
  const id=fieldId(kind,key);
  const object=kind==='root'?item:item[kind];
  const value=object?.[key];
  const type=Array.isArray(value)?'list':isMap(value)?'dict':spec.type ||
    (typeof value==='boolean'?'bool':typeof value==='number'?'float':'str');
  const lines=type==='list' && spec.elements==='str' &&
    (!Array.isArray(value) || value.every(v=>typeof v==='string' && !v.includes('\n')));
  const json=!lines && (type==='list' || type==='dict');
  const choices=spec.choices || (type==='bool' ? [true,false] : []);
  const field=el('div','field');
  const row=el('div','row');
  const name=el('label','',options.label || key);
  name.htmlFor=options.id || id;
  row.append(name);
  if (spec.required) row.append(el('span','required','*'));
  if (!options.label) row.append(el('span','type',type));
  row.append(el('div','spacer'));
  const long=options.script || json || lines || typeof value==='string' && value.includes('\n');
  const input=el(long?'textarea':'input');
  input.id=name.htmlFor;
  if (kind==='args') input.dataset.param=key;
  input.spellcheck=false;
  if (json) input.dataset.json='true';
  if (long) input.rows=options.script?13:Math.min(10,Math.max(3,JSON.stringify(value,null,2)?.split('\n').length || 3));
  if (options.script) input.className='script';
  if (choices.length && !long) {
    const list=el('datalist');
    list.id='choices-'+id;
    for (const choice of choices) list.append(new Option(String(choice),String(choice)));
    input.setAttribute('list',list.id);
    field.append(list);
  }
  referenceView.set(input,invalid.get(item)?.get(id) ?? (lines && Array.isArray(value)?value.join('\n'):typeof value==='object' && value!==null ? JSON.stringify(value,null,2):value??''));
  input.placeholder=options.placeholder || (lines?'One item per line':json ? type==='list'?'["one", "two"]':'{"key": "value"}' :
    spec.default!=null?'Default: '+spec.default:choices.length?choices.join(' / '):'');
  const help=el('small','help');
  const wholeList=el('input');
  wholeList.type='checkbox';
  wholeList.checked=lines && typeof value==='string';
  const asExpression=el('label','whole-list');
  asExpression.append(wholeList,el('span','','Expression supplies the entire list'));
  const showMode=()=>{asExpression.hidden=!lines || !/^\{\{[^\n]*\}\}$/.test(referenceView.raw(input).trim());};
  showMode();
  wholeList.onchange=()=>{editKey=null;input.dispatchEvent(new Event('input'));};
  const hint=lines?'One item per line. Use the whole-list option for a variable containing the entire list.':json?'Use a JSON '+(type==='list'?'array':'object')+' or choose a variable.':'';
  const nested=Object.keys(spec.suboptions || {});
  const desc=[spec.description,hint,nested.length?'Fields: '+nested.join(', '):''].filter(Boolean).join(' ');
  const error=()=>type==='int' || type==='float'?'Enter a valid number or a variable.':hint || 'Use a listed value or a variable.';
  function refreshHelp() {
    const bad=invalid.get(item)?.has(id);
    input.setCustomValidity(bad?error():'');
    help.textContent=bad?error():desc;
    help.classList.toggle('error',!!bad);
    help.hidden=!help.textContent;
  }
  input.oninput=()=>{
    track(input);
    try {
      const source=referenceView.raw(input);
      const raw=source.trim();
      let converted;
      showMode();
      if (lines && !raw.startsWith('[') && (asExpression.hidden || !wholeList.checked)) {
        converted=raw.split('\n').map(s=>s.trim()).filter(Boolean);
      } else converted=valueOf(source,type);
      if (json && !raw) converted=type==='dict'?{}:[];
      if (choices.length && !long && raw && !raw.includes('{{') && !choices.some(c=>String(c)===raw)) throw Error('Choose a listed value.');
      if (options.suggest && !raw) {
        delete item[kind]?.[key];
        invalid.get(item)?.delete(id);
        refreshHelp(); return;
      }
      if (kind!=='root' && item[kind]==null) item[kind]={};
      const target=kind==='root'?item:item[kind];
      Object.defineProperty(target,key,{value:converted,writable:true,configurable:true,enumerable:true});
      invalid.get(item)?.delete(id);
      if (key==='name' && kind==='root') updateName(item);
      else {
        if(kind==='extras' && ['when','loop','loop_control','with_items','no_log'].includes(key) && item===task()) {
          const card=$('#steps .chosen');
          if(card) loopUI.decorate(item,card,card.querySelector('.step-body'));
        }
        annotateOrder();
      }
    } catch {
      if (!invalid.has(item)) invalid.set(item,new Map());
      invalid.get(item).set(id,referenceView.raw(input));
    }
    refreshHelp();
  };
  if(kind==='extras' && (key==='register' || key==='vars')) renameUI.watch(input,item,key==='vars'?'task':'register');
  if (kind!=='extras' || key!=='register') {
    const expression=(kind==='extras' && ['when','until','failed_when','changed_when'].includes(key)) ||
      (kind==='args' && ((short(item.module)==='assert' && key==='that') ||
                        (short(item.module)==='debug' && key==='var')));
    variablePicker.bind(row,input,{kind,key,type,lines,wholeList,expression,
      label:options.label || key,script:!!options.script});
  }
  if (options.remove) {
    row.append(button('Remove '+key,'close',()=>{
      track(); delete object[key]; invalid.get(item)?.delete(id); renderFlow(); inspect();
    }));
  }
  refreshHelp();
  field.append(row,input);
  if (input.dataset.pickable) {
    const binding=el('div','var-binding');
    binding.dataset.bindingFor=input.id;
    binding.hidden=true;
    field.append(binding);
  }
  if (!long && choices.length>0 && choices.length<=4) {
    const presets=el('div','presets');
    for (const value of choices) {
      presets.append(button(String(value),null,()=>{
        referenceView.set(input,value);
        input.dispatchEvent(new Event('input'));
        input.focus();
      }));
    }
    field.append(presets);
  }
  if (lines) field.append(asExpression);
  field.append(help);
  return field;
}
const suggestions={
  'ansible.builtin.debug':['msg'],
  'ansible.builtin.command':['cmd'],
  'ansible.builtin.shell':['cmd'],
  'ansible.builtin.script':['cmd'],
  'ansible.builtin.wait_for_connection':['timeout'],
  'ansible.builtin.copy':['src'],
  'ansible.builtin.template':['src'],
  'ansible.builtin.known_hosts':['key','state'],
  'check_point.gaia.cp_gaia_dns':['primary','secondary','suffix'],
  'check_point.gaia.cp_gaia_ntp':['enabled','servers'],
  'check_point.gaia.cp_gaia_physical_interface':['enabled','ipv4_address','ipv4_mask_length'],
  'check_point.gaia.cp_gaia_vlan_interface':['state','enabled','ipv4_address','ipv4_mask_length'],
  'check_point.gaia.cp_gaia_static_route':['state','next_hop'],
  'check_point.mgmt.cp_mgmt_https_rule':['layer','position','source','destination','action','track'],
  'check_point.mgmt.cp_mgmt_https_section':['layer','position'],
  'check_point.mgmt.cp_mgmt_access_rule':['layer','position','source','destination','service','action'],
  'check_point.mgmt.cp_mgmt_access_section':['layer','position'],
  'check_point.mgmt.cp_mgmt_package_facts':['name'],
  'check_point.mgmt.cp_mgmt_publish':['wait_for_task','wait_for_task_timeout']
};
function optionFields(item,kind,available,skip=[]) {
  const group=el('div','options');
  const values=item[kind] || {};
  const visible=new Set([...Object.keys(values),...Object.keys(available).filter(k=>available[k].required)]);
  const hints=kind==='args' && item.id==null?suggestions[item.module] || []:[];
  for (const key of hints) if (Object.hasOwn(available,key)) visible.add(key);
  for (const key of visible) {
    if (skip.includes(key)) continue;
    const spec=available[key] || {};
    group.append(makeField(item,kind,key,spec,{remove:!spec.required && !hints.includes(key),suggest:!spec.required && hints.includes(key)}));
  }
  const chooser=el('div','row picker');
  const select=el('select');
  const what=kind==='args'?'parameter':'task keyword';
  select.setAttribute('aria-label','Add '+what);
  select.add(new Option('Add '+what+'…',''));
  for (const k of Object.keys(available).sort()) {
    if (!visible.has(k) && !skip.includes(k)) select.add(new Option(k,k));
  }
  select.add(new Option('Other…','+'));
  select.onchange=()=>{
    let key=select.value;
    if (key==='+') key=prompt('Enter the '+what+' name')?.trim();
    select.value='';
    if (!key) return;
    if (!/^[\w][\w.-]*$/.test(key) || key in values || visible.has(key) || skip.includes(key)) return notify('Choose a new, valid name.');
    track();
    item[kind] ??= {};
    const opt=available[key] || {};
    item[kind][key]=opt.default ?? (opt.type==='list'?[]:opt.type==='dict'?{}:opt.type==='bool'?false:'');
    inspect().then(()=>document.getElementById(fieldId(kind,key))?.focus());
  };
  chooser.append(select); group.append(chooser);
  return group;
}
async function inspect() {
  const seq=++version;
  const panel=$('#settings'), item=task();
  panel.replaceChildren();
  if (!item) {
    panel.append(el('p','muted',current()?.readonly?'Open the referenced playbook to edit its tasks.':'Select a component or drop it onto the canvas to configure a task.'));
    return;
  }
  const module=resolveModule(item.module);
  const kind=scriptType(item);
  const rest=restAPI.isTask(item);
  const meta=el('div','module-label');
  const text=el('div');
  text.append(el('strong','',item.children?'Task loop':rest?'REST API':title(kind || item.module)),el('code','fqcn',item.module));
  meta.append(badge(kind || item.module),text);
  panel.append(meta);
  const follow=/\b(?:include_tasks|import_tasks|include_role|import_role|template|include_vars)$/.test(item.module);
  if(doc.text && item.id!=null)
    panel.append(workbench.action(follow?'Follow source':'View source',()=>workbench.fromCanvas(follow)));
  if(/\b(?:include_tasks|import_tasks|include_role|import_role)$/.test(item.module))
    panel.append(workbench.action('Open task canvas',workbench.includedCanvas));
  panel.append(workbench.action('Explain variable value',workbench.explainCanvas));
  if(doc.text && item.id!=null)panel.append(workbench.action('Set task breakpoint',()=>workbench.breakpointCanvas().catch(err=>notify(err.message,{error:true}))));
  if (item.readonly) {
    panel.append(el('p','notice','This compound task can be reordered. Edit its contents in the source file.'),el('pre','',referenceView.plain(JSON.stringify(item.args,null,2))));
    return;
  }
  panel.append(makeField(item,'root','name',{}, {id:'task-name',label:'Task name'}));
  if ((item.children || loopModel.hasLoop(item)) && loopUI.allowed(item)) loopUI.inspector(item,panel);
  if (item.children) return;
  if (kind) panel.append(scriptSettings(item),scriptFields(item,kind),scriptResult(item,kind));
  let schema={};
  if (module) {
    try { schema=await getDetails(module.name); }
    catch (err) { if (seq===version) notify(err.message,{error:true}); }
  }
  if (seq!==version) return;
  if (!module) panel.append(el('p','notice','Module metadata unavailable. Add the collection to see its options.'));
  const cpLabel=checkPointLibraries[module?.library];
  if (cpLabel && !item.extras.delegate_to) {
    const os=current().vars?.ansible_network_os;
    if (current().connection==='ssh')
      panel.append(el('p','notice','For '+cpLabel+', use HTTP API in play settings or configure it in inventory.'));
    else if (Object.keys(checkPointLibraries).some(id=>id!==module.library && os===id+'.checkpoint'))
      panel.append(el('p','notice','This play uses '+os+'. For '+cpLabel+', use a separate play with ansible_network_os set to '+module.library+'.checkpoint.'));
  }
  if (rest) {
    panel.append(restAPI.settings(item,schema.options || {}));
    variablePicker.refresh();
    return;
  }
  if (!kind && schema.description) panel.append(el('p','description',schema.description));
  const options=schema.options || {};
  if (typeof item.args==='string') {
    panel.append(makeField(item,'root','args',{}, {label:'Free-form arguments'}));
  } else {
    const skip=kind==='studio.python'?['argv','stdin','cmd','free_form']:kind?['cmd','executable','free_form']:['free_form'];
    panel.append(el('h3','',kind?'Execution options':'Module parameters'),optionFields(item,'args',options,skip));
  }
  panel.append(el('h3','','Task keywords'),optionFields(item,'extras',keywords,kind?scriptKeywords:[]));
  variablePicker.refresh();
}


function usedLibraries() {
  const found=new Set();
  for (const play of doc.plays) {
    if (['httpapi','ansible.netcommon.httpapi','network_cli','ansible.netcommon.network_cli'].includes(play.connection))
      found.add('ansible.netcommon');
    for (const id of Object.keys(checkPointLibraries)) {
      if (play.vars?.ansible_network_os===id+'.checkpoint') found.add(id);
    }
    for (const t of play.tasks.flatMap(t=>t.children || [t])) {
      const library=resolveModule(t.module)?.library || t.module.split('.').slice(0,-1).join('.');
      if (library && library!=='ansible.builtin' && library!=='local') found.add(library);
    }
  }
  return found;
}
function renderDeps() {
  const used=usedLibraries();
  $('#dep-count').textContent=used.size;
  $('#dependencies').title='External collections in this playbook: '+(Array.from(used).join(', ') || 'none');
}
async function dependencies() {
  const dialog=$('#deps-dialog');
  const list=$('#dep-list');
  $('#declare')?.remove();
  list.replaceChildren(el('p','muted','Reading project requirements…'));
  dialog.showModal();
  try {
    const data=await api('requirements');
    const declared=new Map(data.entries.map(row=>[row.name,row.version || '*']));
    const used=usedLibraries();
    const available=new Map(libraries.map(row=>[row.id,row]));
    const all=new Set([...used,...declared.keys(),...available.keys()]);
    const requiredBy=new Map();
    for (const id of all) {
      for (const name of available.get(id)?.dependencies || []) {
        all.add(name);
        if (!requiredBy.has(name)) requiredBy.set(name,[]);
        requiredBy.get(name).push(id+' '+(available.get(id).dependency_versions?.[name] || ''));
      }
    }
    const additions=[];
    list.replaceChildren(el('p','','Project file · '+data.path),el('p','muted',
      'Select collections to declare for this project. Bundled schemas enable editing only. Check your AWX execution environment before running.'));
    const apply=button('Add to requirements',null,async()=>{
      const entries=additions.filter(row=>row.check.checked).map(row=>({name:row.id,version:row.ver.value.trim()}));
      if (!entries.length) return;
      apply.disabled=true;
      try {
        await api('declare',{revision:data.revision,entries});
        dialog.close();
        notify('Added '+entries.length+' collection(s) to '+data.path);
      } catch(err) { report(err); apply.disabled=false; }
    });
    apply.id='declare';
    apply.className='primary';
    apply.disabled=true;
    for (const id of all) {
      const lib=available.get(id);
      const row=el('div','dep-row');
      const heading=el('div','row');
      const detail=el('div','dep-info');
      const parts=[used.has(id)?'Used in this playbook':'',
        lib?.bundled?'Bundled schema':lib?.catalog?'Imported catalog':id==='ansible.netcommon' && !lib?.count?'Connection plugin':lib?.missing || !lib?'No local schema':'Local',
        lib?.version,lib?.count?lib.count+' modules':'',declared.has(id)?'Declared '+declared.get(id):''];
      if (!declared.has(id) && /^[a-z0-9_]+\.[a-z0-9_]+$/.test(id) && id!=='ansible.builtin') {
        const check=el('input'); check.type='checkbox'; check.setAttribute('aria-label','Declare '+id);
        const ver=el('input'); ver.placeholder='Any version'; ver.setAttribute('aria-label',id+' version');
        ver.disabled=true;
        additions.push({id,check,ver});
        check.onchange=()=>{ver.disabled=!check.checked;apply.disabled=!additions.some(r=>r.check.checked);};
        heading.append(check,el('strong','',id),ver);
      } else heading.append(el('strong','',id));
      detail.append(heading,el('small','help',parts.filter(Boolean).join(' · ')));
      if (requiredBy.has(id)) detail.append(el('small','help','Required by '+requiredBy.get(id).join(', ')));
      if (lib?.count) detail.append(button('Browse modules',null,()=>{
        $('#filter').value=id; $('#search').value=''; renderLibrary(); dialog.close(); projectExplorer.show('components');
      }));
      row.append(detail);
      list.append(row);
    }
    libraryControls(list,data.imports);
    $('#dep-add').after(apply);
  } catch(err) { list.replaceChildren(el('p','error',err.message)); }
}
function setBusy(value) {
  busy=value;
  document.body.setAttribute('aria-busy',String(value));
  $('main').inert=value;
  $('header').inert=value;
  $('#sections').inert=value;
  $('#project-data').inert=value;
  $('#project-sidebar').inert=value;
  $('#source-pane').inert=value;
  $('#inspector').inert=value;
  $('#document-tabs').inert=value;
  if(doc) updateStatus();
}
async function openFile(filename,asTask=taskFiles.includes(filename)) {
  if (busy) return false;
  if (filename===path && dirty && !workbench.draftNames().includes(filename)) {projectExplorer.exitSource();updateStatus();return true;}
  if (!asTask && workbench.draftNames().includes(filename)) {
    $('#file').value=path;await workbench.navigate(filename);return false;
  }
  setBusy(true);
  $('#status').textContent='Opening…';
  try {
    const raw=asTask && workbench.draftNames().includes(filename)?await sourceDrafts.canvasInput(filename):null;
    const stored=raw?null:canvasBuffers.get(filename);
    const data=stored?.doc || await api('open',{path:filename,kind:asTask?'tasks':undefined,text:raw?.text});
    if(raw){data.original=raw.original;sourceDrafts.adopt(filename,raw);}
    retainCanvas();
    projectExplorer.exitSource();
    setDoc(filename,data,!!raw,stored);return true;
  }
  catch(err) {
    $('#file').value=path;report(err);
    if($('#workbench').open) workbench.message(err.message);
    return false;
  }
  finally { setBusy(false); }
}
async function validate(saving,model=doc,reveal=true,filename=path) {
  for (const [i,play] of model.plays.entries()) {
    for (const [outer,root] of play.tasks.entries()) {
      const group=[root,...(root.children || [])];
      for(const [offset,item] of group.entries()) {
        if(item.readonly) continue;
        function fail(msg) {
          if(reveal){
            active=i; groupIndex=offset?outer:-1; selected=offset?offset-1:outer; render();
            $('#steps .chosen')?.scrollIntoView({block:'nearest'});
          }
          throw Error((reveal?'':filename+' · ')+(item.name || item.module)+': '+msg);
        }
        const issue=loopModel.problem(item,offset?root:null);
        if(issue) fail(issue);
        if (invalid.get(item)?.size) fail('Correct the highlighted value before continuing.');
        if (restAPI.isTask(item)) {
          const problem=restAPI.validate(item);
          if(problem) fail(problem);
        }
        if (!saving || item.children) continue;
        const kind=scriptType(item);
        if (kind && !(kind==='studio.python'?item.args.stdin:item.args.cmd).trim()) fail('Enter the script body.');
        if (kind && scriptResultError(item)) fail(scriptResultError(item));
        if (kind && scriptTarget(item)==='delegate' && !String(item.extras.delegate_to??'').trim())
          fail('Choose a host for the script or change Run on.');
        if (item.id!=null) continue;
        if (typeof item.args==='string') {
          if (!item.args.trim()) fail('Enter module arguments.');
          continue;
        }
        if (['ansible.builtin.command','ansible.builtin.script','ansible.builtin.shell'].includes(item.module) &&
            !item.args?.cmd?.trim() && !item.args?.argv?.length && !item.extras?.args?.cmd)
          fail('Enter a command, script path or argument list.');
        const m=resolveModule(item.module);
        if(!m || kind) continue;
        const schema=await getDetails(m.name);
        const missing=Object.entries(schema.options).filter(([k,s])=>s.required && k!=='free_form' &&
          !present(item.args?.[k]) && !present(item.extras?.args?.[k])).map(([k])=>k);
        if(missing.length) fail('Enter required parameters: '+missing.join(', '));
      }
    }
  }
}
async function output(save) {
  if (busy || !doc || (save && !dirty)) return;
  setBusy(true);
  $('#status').textContent=save?'Saving…':'Preparing YAML…';
  try {
    await validate(save);
    if(save) workbench.checkCanvasSave(path,doc);
    const data=await api(save?'save':'render',{text:doc.text,plays:doc.plays,path,original:canvasOriginal(doc),originalCompanions:doc.companions || {}});
    if (save) {
      files=data.files;
      sourceDrafts.canvasSaved(path,data);
      const prev=[active,selected,groupIndex];
      setDoc(path,data);
      [active,selected,groupIndex]=prev;
      render();
      $('#steps .chosen')?.scrollIntoView({block:'nearest'});
      projectExplorer.diskChanged();
      notify('Saved '+path,{success:true});
    } else {
      loopUI.preview(data);
      $('#yaml-dialog').showModal();
    }
  } catch (err) { report(err); }
  finally { setBusy(false); }
}
function resetLibrary(filter='') {
  $('#search').value=''; $('#filter').value=filter; renderLibrary();
  $('#modules').scrollTop=0;
}
function showNew(append=false) {
  $('#new-file').hidden=append;
  $('#new-heading').textContent=append?'Add another play':'New playbook';
  $('#preset-info').hidden=true;
  $('#filename').value=''; $('#new-title').value='';
  $('#new-hosts').value='all'; $('#new-connection').value='ssh';
  $('#new-dialog').showModal();
  $(append ? '#new-title' : '#filename').focus();
}
function create() {
  let name=$('#filename').value.trim().replaceAll('\\','/');
  const hosts=$('#new-hosts').value.trim();
  if ($('#new-file').hidden) {
    if (!hosts) return notify('Enter inventory hosts.');
    track();
    doc.plays.push(newProfile({name:$('#new-title').value.trim() || 'Play '+(doc.plays.length+1),hosts,
      connection:$('#new-connection').value || 'default',tasks:[]}));
    active=doc.plays.length-1; groupIndex=-1; selected=-1;
    $('#new-dialog').close();
    render(); return;
  }
  if (!name || !hosts) return notify('Enter a filename and inventory hosts.');
  if (!/\.ya?ml$/i.test(name)) name+='.yml';
  if (/^[./]|[:<>|?*"]|\/\./.test(name) || files.includes(name) || taskFiles.includes(name) || pendingFiles().includes(name)) return notify('Choose a new relative YAML path inside the project.');
  const play={name:$('#new-title').value.trim() || name.replace(/\.ya?ml$/i,''),
    hosts, connection:$('#new-connection').value || 'default',tasks:[]};
  $('#new-dialog').close();
  retainCanvas();
  resetLibrary(); setDoc(name,{text:'',plays:[newProfile(play)],variables:[]},true);
}
function editPlay() {
  const play=current();
  referenceView.set($('#play-title'),play.name || '');
  referenceView.set($('#play-hosts'),Array.isArray(play.hosts)?play.hosts.join(', '):play.hosts);
  const connection=$('#play-connection');
  const key=play.connection==='default'?'':play.connection;
  if (key && !Array.from(connection.options).some(o=>o.value===key)) connection.add(new Option(key,key));
  connection.value=key || '';
  showVars(play);
  $('#play-dialog').showModal();
}
async function updatePlay() {
  const hosts=referenceView.raw($('#play-hosts')).trim();
  if (!hosts) return notify('Enter a host pattern or inventory group.');
  const play=current();
  let updates;
  try {updates=readVars(play);} catch (err) {return notify(err.message);}
  updates.name=referenceView.raw($('#play-title')).trim();
  updates.hosts=Array.isArray(play.hosts)?hosts.split(',').map(s=>s.trim()).filter(Boolean):hosts;
  updates.connection=$('#play-connection').value || 'default';
  const changes=[];
  if(!play.vars_readonly) for(const row of $('#play-values').children) {
    const old=row.originalName, name=row.read()[0];
    if(old && old!==name) changes.push({old:[old],new:[name]});
  }
  if(changes.length) {
    const proposed=structuredClone(doc.plays);
    Object.assign(proposed[active],updates);
    const action=await renameUI.review({scope:'play',changes,proposed,owner:referenceView.plain(updates.name)});
    if(action==='cancel') return;
    if(action==='saved') {$('#play-dialog').close();return;}
  }
  track(); Object.assign(play,updates);
  $('#play-dialog').close(); render();
}
async function addLibrary() {
  const btn=$('#import-library');
  btn.disabled=true; btn.textContent='Reading…';
  try {
    const data=await api('add',{path:$('#library-path').value});
    setCatalog(data,data.id); $('#modules').scrollTop=0;
    $('#library-dialog').close(); $('#library-path').value='';
    projectExplorer.show('components');
    if(doc) {renderFlow();inspect();}
    if (data.savedCatalog) {
      notify('Saved catalogs/' + data.id + '.json for all projects.', {success:true});
    } else notify('Added '+data.id+' to the component list.',{success:true});
  } catch(err) {report(err);}
  finally { btn.disabled=false; btn.textContent='Add library'; }
}
$('#scroll').ondragover=e=>{
  if (!drop || current()?.readonly) return;
  e.preventDefault();
  e.dataTransfer.dropEffect=drop.module?'copy':'move';
  const i=slot(e);
  const target=$('#steps').children[i] || $('#insert');
  document.querySelectorAll('.drop-target').forEach(n=>{if(n!==target) n.classList.remove('drop-target');});
  target.classList.add('drop-target');
};
$('#scroll').ondrop=e=>{
  if (!drop || current()?.readonly) return;
  e.preventDefault();
  const i=slot(e), {module,from}=drop;
  clearDrag();
  if (module) addModule(module,i);
  else move(from,i-(from<i?1:0));
};
$('#file').onchange=e=>openFile(e.target.value);
$('#play').onchange=e=>{if(e.target.value==='new') {e.target.value=active;return showNew(true);}
  active=Number(e.target.value);groupIndex=-1;selected=tasks().length?0:-1;render();$('#scroll').scrollTop=0;};
$('#play-settings').onclick=editPlay;
$('#canvas-callers').onclick=()=>workbench.fromCanvas();
$('#update-play').onclick=updatePlay;
$('#empty-new-playbook').onclick=$('#new').onclick=()=>showNew();
$('#create').onclick=create;
$('#undo').onclick=()=>restore(undo,redo);
$('#redo').onclick=()=>restore(redo,undo);
$('#preview').onclick=()=>projectUI.active()?projectUI.output(false):output(false);
$('#save').onclick=()=>projectExplorer.sourcePath?projectExplorer.reviewSource().catch(report):projectUI.active()?projectUI.output(true):output(true);
$('#search').oninput=renderLibrary;
$('#filter').onchange=()=>resetLibrary($('#filter').value);
$('#insert').onclick=()=>insertAt(tasks().length);
$('#add-library').onclick=()=>$('#library-dialog').showModal();
$('#import-library').onclick=addLibrary;
$('#library-path').onkeydown=e=>{if(e.key==='Enter' && !$('#import-library').disabled) addLibrary();};
$('#dependencies').onclick=dependencies;
$('#dep-add').onclick=()=>{$('#deps-dialog').close();$('#library-dialog').showModal();};
document.querySelectorAll('[data-close]').forEach(node=>node.onclick=()=>node.closest('dialog').close());
window.addEventListener('keydown',e=>{
  if (busy || document.querySelector('dialog[open]')) return;
  if(e.ctrlKey || e.metaKey) {
    const key=e.key.toLowerCase();
    if (key==='s') {
      e.preventDefault();
      if(e.target.matches('#extras-register,#extras-vars')) e.target.blur();
      if(!document.querySelector('dialog[open]')) $('#save').click();
    }
    if (key==='z' && !e.target.matches('input,textarea')) {
      e.preventDefault();
      if(projectExplorer.sourcePath) $(e.shiftKey?'#source-redo':'#source-undo').click();
      else if(projectUI.active()) $(e.shiftKey?'#data-redo':'#data-undo').click();
      else if (e.shiftKey) restore(redo,undo); else restore(undo,redo);
    }
  }
});
window.addEventListener('beforeunload',event=>{
  if (!projectPicker.leaving() && pendingFiles().length) {event.preventDefault();event.returnValue=true;}
});
async function start() {
  $('#insert').title='Click to insert a component or drop a .py or .sh file on the canvas';
  setBusy(true);
  const data=await api('start');
  $('.browse-row').hidden=!data.can_pick;
  files=data.files;
  setCatalog(data);
  document.title=data.project+' · Playbook Studio';
  $('#file').title='Project: '+data.project;
  await projectUI.init(data.project);
  setBusy(false);
  if (files.length) await openFile(files[0]);
  else if((await workbench.refresh()).taskFiles.length) await openFile(taskFiles[0],true);
  else {
    setDoc('untitled.yml',{text:'',variables:[],plays:[{name:'New play',hosts:'all',connection:'ssh',tasks:[]}]});
  }
  projectExplorer.init(data);
  if (data.warnings.length) notify(data.warnings.join('\n'));
  projectPicker.init(data);
  draftRecovery.init().catch(err=>notify(err.message,{error:true}));
  workbench.refresh().catch(err=>{ $('#work-open').title=err.message; });
}
