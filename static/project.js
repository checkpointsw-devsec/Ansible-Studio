'use strict';

// Project files share the playbook header, but retain their own drafts and undo history.
const projectUI=(()=>{
  let view='playbooks', file, index={variables:[],inventory:[],warnings:[]}, lastEdit=null;
  const lastPath={variables:'',inventory:''};
  const drafts=new Map(), targets=new Set(['all']), inventoryChoices=new Map();
  const kind=()=>view==='variables'?'variables':'inventory';
  const active=()=>view!=='playbooks';
  const single=()=>({variables:'variable',hosts:'host',groups:'group'})[view];
  const cap=v=>v.charAt(0).toUpperCase()+v.slice(1);
  const own=(obj,k)=>Object.hasOwn(obj,k);
  const type=v=>Array.isArray(v)?'array':v===null?'null':typeof v;
  const types={array:'list',object:'mapping',string:'text',number:'number',boolean:'boolean',null:'null'};
  const count=v=>Object.keys(v).length;
  const folder=v=>Array.isArray(v) || isMap(v);
  const fieldLabel=(v,k)=>Array.isArray(v)?'Item '+(Number(k)+1):referenceView.plain(String(k));
  const nav=()=>file?.navigation[view];
  const key=()=>nav()?.key;
  const inventory=()=>new InventoryModel(file.data);
  const recordKeys=()=>!file?[]:view==='variables'?Object.keys(file.data):inventory()[view];
  const selectedData=()=>{
    if (key()==null) return;
    if (view==='variables') return file.data[key()];
    return view==='hosts'?inventory().hostVars(key()):inventory().groupVars(key());
  };
  const walk=(root,trail)=>trail.reduce((node,k)=>node?.[k],root);
  const define=(obj,k,v)=>Object.defineProperty(obj,k,{enumerable:true,configurable:true,writable:true,value:v});
  const pending=()=>[...drafts.values()].some(d=>d.dirty);
  const paths=()=>[...new Set([...index[kind()],...[...drafts.values()].filter(d=>d.kind===kind()).map(d=>d.path)])];
  function markTabs() {
    for (const tab of document.querySelectorAll('#sections [data-view]')) {
      const area=tab.dataset.view;
      tab.setAttribute('aria-pressed',String(area===view));
      const modified=area==='playbooks'?dirty:[...drafts.values()].some(d=>d.dirty &&
        d.kind===(area==='variables'?'variables':'inventory'));
      tab.classList.toggle('has-draft',modified);
    }
  }
  function status() {
    markTabs();
    $('#status').textContent=!file?'No file':file.dirty?'Unsaved changes':'Saved';
    $('#status').title=file?.path || '';
    $('#save').disabled=!file?.dirty || busy;
    $('#preview').disabled=!file || busy;
    $('#data-undo').disabled=!file?.undo.length;
    $('#data-redo').disabled=!file?.redo.length;
    $('#data-revert').disabled=!file;
    projectExplorer.sync();
    for(const opt of $('#data-file').options) {
      if(opt.value) opt.textContent=opt.value+(drafts.get(opt.value)?.dirty?'  •':'');
    }
  }
  function showError(err) {
    notify(err?.message || String(err),{error:true});
  }
  function variableContext() {
    if (view==='hosts' || view==='groups')
      return {scope:single(),owner:key() ?? '',source:file?.path || ''};
    if (view==='variables') return {scope:'file',source:file?.path || ''};
    return {};
  }
  async function variableLocations() {
    index=await api('project-index');
    const variables=new Set(index.variables), paths=new Set(index.inventory);
    for (const draft of drafts.values()) {
      if (draft.dirty) (draft.kind==='inventory'?paths:variables).add(draft.path);
    }
    const inventories=[], warnings=[...index.warnings];
    for(const path of inventoryChoices.keys()) if(!paths.has(path)) inventoryChoices.delete(path);
    for(const path of paths) {
      try {
        const draft=drafts.get(path);
        const cached=inventoryChoices.get(path);
        if (cached && !draft?.dirty && cached.revision===index.inventory_revisions?.[path]) {
          inventories.push(cached);
          continue;
        }
        const source=draft?.dirty?draft:await api('project-open',{path});
        const model=new InventoryModel(source.data);
        const choices={path,hosts:model.hosts,groups:model.groups,revision:source.revision};
        inventories.push(choices);
        if(!draft?.dirty) inventoryChoices.set(path,choices);
      } catch(err) {warnings.push(path+' — '+err.message);}
    }
    return {variables:[...variables],inventories,warnings};
  }
  async function reloadIndex() {
    const {inventories,warnings}=await variableLocations();
    index.warnings=warnings;
    targets.clear();targets.add('all');
    for (const inventory of inventories)
      for (const name of [...inventory.groups,...inventory.hosts]) targets.add(name);
    $('#inventory-targets').replaceChildren(...[...targets].map(value=>new Option(value,value)));
    $('#play-hosts').title=$('#new-hosts').title='Choose an inventory target or type a host pattern.';
  }
  async function init(project) {
    $('#project-label').textContent=project;
    try {await reloadIndex();} catch(err) {showError(err);}
  }

  function relativeFile(filename) {
    const source=path.split('/').slice(0,-1), target=filename.split('/');
    while(source.length && source[0]===target[0]) {source.shift();target.shift();}
    return [...source.map(()=>'..'),...target].join('/');
  }
  function fileOptions() {
    const picker=$('#var-select');
    const used=new Set($('#var-files').value.split('\n').map(s=>s.trim().replace(/^\.\//,'')));
    picker.replaceChildren(new Option('Add a project variable file…',''));
    for (const filename of index.variables) {
      const rel=relativeFile(filename);
      if(!used.has(rel)) picker.add(new Option(filename,rel));
    }
    picker.disabled=$('#var-files').disabled || picker.options.length===1;
  }
  function linkFile(value) {
    const node=$('#var-files');
    const before=referenceView.raw(node).trim();
    if (!before.split('\n').includes(value)) referenceView.set(node,[before,value].filter(Boolean).join('\n'));
    fileOptions();
  }
  $('#var-select').onchange=e=>{if(e.target.value) linkFile(e.target.value);};
  $('#var-files').oninput=fileOptions;
  function playLink(aside) {
    const vars=view==='variables', play=current();
    if(!file || !play || play.readonly || !key()) return;
    if(vars && (!file.path.startsWith('vars/') || play.vars_files_readonly)) return;
    const target=vars?relativeFile(file.path):key();
    const linked=vars?(play.vars_files || []).includes(target):
      (Array.isArray(play.hosts)?play.hosts:[play.hosts]).includes(target);
    const section=el('section','relation-list');
    section.append(el('h3','','Current play'),el('strong','play-link-title',referenceView.plain(play.name || path)));
    const action=button(linked?'Review play settings':vars?'Include in play':'Use as target',null,async()=>{
      await navigate('playbooks');
      if(active()) return;
      editPlay();
      if(vars) {
        $('#play-vars').open=true;
        if(!linked) linkFile(target);
      } else if(!linked) referenceView.set($('#play-hosts'),target);
    });
    action.id='play-link';action.prepend(icon(linked?'edit':'link'));section.append(action);
    section.append(el('p','data-note',linked?'Already referenced by this play.':
      'Review the selection in Play settings before applying it.'));
    aside.append(section);
  }
  function jinjaRef(field) {
    let container=selectedData();
    let result=key();
    const pathKeys=nav().trail.slice();
    if(field!=null) pathKeys.push(field);
    for(const k of pathKeys) {
      result+='['+(Array.isArray(container)?String(k):JSON.stringify(k))+']';
      container=container?.[k];
    }
    return '{{ '+result+' }}';
  }
  async function copyReference(value) {
    try {await navigator.clipboard.writeText(value);notify('Copied variable reference.');}
    catch {window.prompt('Copy the reference',value);}
  }

  function renameDrafts(proposal) {
    const items=[...drafts.values()].filter(d=>d.dirty && d.path!==proposal?.path)
      .map(d=>({path:d.path,data:d.data,revision:d.revision,dirty:true}));
    if(proposal) items.push(proposal);
    return items;
  }
  async function refreshRenamed(modified,body) {
    // Drop only changed snapshots. Unrelated unsaved drafts keep their undo history.
    for(const name of modified) {
      const previous=drafts.get(name);
      if(!previous) continue;
      if(body.removed?.includes(name)){
        drafts.delete(name);
        if(lastPath[previous.kind]===name) lastPath[previous.kind]='';
        if(file===previous) file=null;
        continue;
      }
      const destination=body.moves?.[name] || name;
      const updated=remember(await api('project-open',{path:destination}));
      if(destination!==name){
        drafts.delete(name);
        if(lastPath[updated.kind]===name) lastPath[updated.kind]=destination;
      }
      updated.navigation=previous.navigation;
      if(previous===file) {
        file=updated;
        if(body.source===name && body.scope==='variables' && body.changes[0].old.length===1)
          file.navigation.variables={key:body.changes[0].new[0],trail:[]};
      }
    }
    lastEdit=null;
    await reloadIndex();
    if(active() && !file) await navigate(view);
    else if(active()) render();
    variablePicker.invalidate();
    if(task()) variablePicker.refresh();
  }
  function reviewRecord(top,existing,name,update) {
    const data=structuredClone(file.data);
    const old=[];
    if(top) update(data);
    else {
      const model=view==='variables'?null:new InventoryModel(data);
      const root=model?(view==='hosts'?model.hostVars(key()):model.groupVars(key())):data[key()];
      if(!model) old.push(key());
      let node=root;
      for(const field of nav().trail) {
        old.push(Array.isArray(node)?Number(field):field);
        node=node[field];
      }
      update(node);
      if(view==='hosts') model.setHostVars(key(),root);
      if(view==='groups') model.setGroupVars(key(),root);
    }
    const change={old:[...old,existing],new:[...old,name]};
    return renameUI.review({scope:view,changes:[change],source:file.path,owner:view==='variables'?'':key(),
      draft:{path:file.path,revision:file.revision,data,dirty:file.dirty}});
  }

  function variableDrafts() {
    return Object.fromEntries([...drafts.values()].filter(d=>d.dirty).map(d=>[d.path,d.data]));
  }
  const hasVariableDraft=name=>drafts.get(name)?.dirty===true;

  // Change only an existing definition. An inventory path includes the declaring
  // group and host; it must never be reconstructed from a displayed reference.
  function replaceVariable(data,edit,value) {
    if(!Array.isArray(edit?.path) || !edit.path.length)
      throw Error('Choose an editable variable definition.');
    let parent, field, current=data;
    for(const k of edit.path) {
      const safe=Array.isArray(current)?Number.isSafeInteger(k) && k>=0:
        isMap(current) && typeof k==='string' && !['__proto__','prototype','constructor'].includes(k);
      if(!safe || !own(current,k)) throw Error('This definition moved. Reload the variable list and try again.');
      parent=current; field=k; current=current[k];
    }
    if(!buildVariableIndex.canEditValue(String(field),current) ||
       !buildVariableIndex.canEditValue(String(field),value))
      throw Error('Protected or unsupported values cannot be edited here.');
    if(JSON.stringify(current)!==JSON.stringify(edit.value))
      throw Error('The value changed. Reload the variable list and try again.');
    define(parent,field,structuredClone(value));
  }

  async function changeVariableFile(name,{save,newFile=false,selection},update) {
    if(busy || (active() && !valid())) throw Error('Finish the current edit before changing a variable.');
    setBusy(true);
    try {
      const previous=drafts.get(name);
      if(newFile && previous) throw Error('A file with that name is already open. Choose the existing file.');
      const source=newFile?await api('project-preview',{path:name,data:{},revision:null}):
        previous?.dirty?previous:await api('project-open',{path:name});
      // Work on a copy until the server has validated both the YAML and the
      // revision. A stale picker or failed save must leave prior drafts intact.
      const data=structuredClone(source.data);
      if(update(data,source)===false && !save) return;
      if(source.kind==='inventory') new InventoryModel(data);
      if(save) sourceDrafts.guard(source.path,{});
      const result=await api(save?'project-save':'project-preview',
        {path:source.path,data,revision:source.revision});
      const draft=save?remember(result):(previous?.dirty?previous:remember(source));
      if(previous) draft.navigation=previous.navigation;
      if(!save) {
        recordEdit(draft,snapshot(draft));
        draft.data=result.data;
      }
      if(selection) draft.navigation[selection.view]={key:selection.key,trail:[]};
      if(file?.path===name || (!file && active() && kind()===draft.kind)) file=draft;
      if(!file || file===draft || file.kind!==draft.kind) lastPath[draft.kind]=draft.path;
      lastEdit=null;
      if(save && source.revision==null) {
        try {await reloadIndex();} catch(err) {showError(err);}
      }
      if(active()) render();
    } finally {setBusy(false);}
  }
  function editVariableFile(name,edit,value,save=false) {
    if(edit?.kind!=='file') throw Error('Choose an editable file variable.');
    return changeVariableFile(name,{save},(data,source)=>{
      if(edit.revision!=null && edit.revision!==source.revision)
        throw Error('The file changed on disk. Reload the variable list and try again.');
      replaceVariable(data,edit,value);
      return JSON.stringify(edit.value)!==JSON.stringify(value);
    });
  }
  function createVariable({source,scope,owner,name,value,save=false,newFile=false}) {
    const targetView={file:'variables',host:'hosts',group:'groups'}[scope];
    if(!targetView || !source) throw Error('Choose where to store the variable.');
    const selection={view:targetView,key:scope==='file'?name:owner};
    return changeVariableFile(source,{save,newFile,selection},(data,document)=>{
      if(document.kind!==(scope==='file'?'variables':'inventory'))
        throw Error('Choose a file that matches the selected scope.');
      const model=scope==='file'?null:new InventoryModel(data);
      const values=model?(scope==='host'?model.hostVars(owner):model.groupVars(owner)):data;
      const location=scope==='file'?source:scope+' '+owner+' in '+source;
      applyName(name,null,values,true,location);
      define(values,name,value);
      if(scope==='host') model.setHostVars(owner,values);
      if(scope==='group') model.setGroupVars(owner,values);
    });
  }
  function valid() {
    const invalid=$('#data-detail :invalid');
    if (!invalid) return true;
    invalid.reportValidity();return false;
  }
  function remember(data) {
    const draft={...data,dirty:data.revision==null,undo:[],redo:[],navigation:{}};
    for (const area of ['hosts','groups','variables']) draft.navigation[area]={key:null,trail:[]};
    drafts.set(data.path,draft);
    return draft;
  }
  async function navigate(area,target,selectKey) {
    if(busy || (active() && !valid())) return false;
    setBusy(true);
    lastEdit=null;
    try {
      if (area==='playbooks') {
        projectExplorer.exitSource();
        view=area; file=null;
        $('main').hidden=false; $('#play-files').hidden=false;
        $('#data-files').hidden=true; $('#project-data').hidden=true;
        $('#preview').disabled=false;

        variablePicker.invalidate();
        if (doc && task()) variablePicker.refresh();
        return true;
      }
      const bucket=area==='variables'?'variables':'inventory';
      const name=target || lastPath[bucket] || index[bucket][0];
      let next=null;
      if(name) {
        next=drafts.get(name);
        if (!next || (!next.dirty && next!==file)) {
          const content=await api('project-open',{path:name});
          if (content.kind==='inventory') new InventoryModel(content.data).validate();
          const prior=next?.navigation;
          next=remember(content);
          if(prior) next.navigation=prior;
        }
      }
      projectExplorer.exitSource();
      view=area; file=next; lastPath[bucket]=name || '';
      if (selectKey && file) file.navigation[area]={key:selectKey,trail:[]};
      $('#record-filter').value='';
      $('main').hidden=true; $('#play-files').hidden=true;
      $('#data-files').hidden=false; $('#project-data').hidden=false;
      render(true);
      return true;
    } catch (e) {
      if(file) $('#data-file').value=file.path;
      showError(e);
      return false;
    } finally {setBusy(false);}
  }
  async function openDefinition(row) {
    const source=row.source, edit=row.edit;
    if(edit?.kind!=='file') return false;
    const variableFile=edit.rootIndex===0;
    const area=variableFile?'variables':row.scope==='host'?'hosts':'groups';
    const root=edit.path.slice(edit.rootIndex || 0);
    const record=variableFile?root[0]:row.owner;
    if(!await navigate(area,source,record)) return false;
    if(view!==area || file?.path!==source || key()!==record)
      throw Error('This definition moved. Refresh the list and try again.');
    const trail=variableFile?root.slice(1):root;
    // Open a selected collection directly. For a scalar, show its containing
    // mapping or list and focus the value in the normal source editor.
    const value=walk(selectedData(),trail);
    if(value===undefined) throw Error('This definition moved. Refresh the list and try again.');
    nav().trail=folder(value)?trail:trail.slice(0,-1);
    render(true);
    if(!folder(value)) {
      const field=trail.length?Array.from(document.querySelectorAll('#data-detail .data-value'))
        .find(node=>node.dataset.key===String(trail.at(-1))):$('#root-value');
      requestAnimationFrame(()=>field?.focus());
    }
    return true;
  }
  function selectRecord(name) {
    if (!valid()) return;
    file.navigation[view]={key:name,trail:[]};
    lastEdit=null; render(true);
  }
  function snapshot(target=file) {
    return {data:structuredClone(target.data),navigation:structuredClone(target.navigation),dirty:target.dirty};
  }
  function recordEdit(target,before) {
    if(before) {
      target.undo.push(before);
      if(target.undo.length>60) target.undo.shift();
    }
    target.redo=[]; target.dirty=true;
  }
  function change(fn,control=null) {
    const before=!control || lastEdit!==control?snapshot():null;
    try {
      fn();
      recordEdit(file,before); lastEdit=control;
      if(!control) render(); else status();
      return true;
    } catch(err) {
      if(before) Object.assign(file,before);
      showError(err); return false;
    }
  }
  function travel(from,to) {
    if (!file?.[from].length) return;
    file[to].push(snapshot()); Object.assign(file,file[from].pop());
    lastEdit=null;render();
  }
  function updateRoot(fn,control=null) {
    return change(()=>{
      const root=selectedData();
      const p=nav().trail, parent=walk(root,p.slice(0,-1));
      const value=fn(walk(root,p));
      if (view==='variables') {
        if (p.length) define(parent,p.at(-1),value);
        else define(file.data,key(),value);
      } else {
        const map=inventory();
        if (p.length) define(parent,p.at(-1),value);
        if (view==='hosts') map.setHostVars(key(),p.length?root:value);
        else map.setGroupVars(key(),p.length?root:value);
      }
    },control);
  }
  async function output(save) {
    if (busy || !file || !valid() || (save && !file.dirty)) return;
    setBusy(true);
    $('#status').textContent=save?'Saving…':'Preparing YAML…';
    try {
      if (file.kind==='inventory') inventory().validate();
      if(save) sourceDrafts.guard(file.path,{});
      const payload={path:file.path,data:file.data,revision:file.revision};
      const response=await api(save?'project-save':'project-preview',payload);
      if(!save) {
        $('#yaml-file').hidden=true;
        $('#yaml').textContent=response.text;
        $('#yaml-dialog').showModal(); return;
      }
      const previous=file.navigation;
      file=remember(response); file.navigation=previous; lastEdit=null;
      try {await reloadIndex();} catch(err) {showError(err);}
      render(); projectExplorer.diskChanged(); notify('Saved '+file.path,{success:true});
    } catch(e) {showError(e);}
    finally {setBusy(false);}
  }
  function showNewFile(prefill='') {
    $('#data-file-dialog').dataset.target=view;
    const vars=view==='variables';
    $('#new-data-heading').textContent=vars?'New variables file':'New inventory';
    $('#data-filename').value=prefill || (vars?'vars/settings.yml':'inventories/hosts.yml');
    $('#new-data-hint').textContent=vars?
      'Use vars/, group_vars/ or host_vars/. For example, group_vars/web/vars.yml defines values for the web group.':
      'Choose a static YAML inventory under inventories/ or inventory/.';
    $('#data-file-dialog').showModal();
    $('#data-filename').select();
  }
  $('#data-file-form').onsubmit=async e=>{
    e.preventDefault();
    let name=$('#data-filename').value.trim().replaceAll('\\','/');
    if(!name) return notify('Choose a file name.');
    if(!/\.ya?ml$/i.test(name)) name+='.yml';
    if (drafts.has(name)) return notify('That file is already open. Choose a new name.');
    const area=$('#data-file-dialog').dataset.target;
    const expected=area==='variables'?'variables':'inventory';
    const btn=$('#data-create');btn.disabled=true;
    try {
      const response=await api('project-preview',{path:name,revision:null,data:expected==='inventory'?{all:{hosts:{},children:{}}}:{}});
      if (response.kind!==expected) throw Error('Use a folder for the selected file type.');
      remember({...response,revision:null});
      $('#data-file-dialog').close();
      await navigate(area,response.path);
    } catch(err) {showError(err);}
    finally {btn.disabled=false;}
  };
  $('#data-revert').onclick=async()=>{
    if (!file || (file.dirty && !confirm('Discard changes to '+file.path+' and reload from disk?'))) return;
    const previous=file;
    try {
      if(file.revision==null) {
        drafts.delete(file.path); lastPath[kind()]=''; file=null;
        await navigate(view,paths()[0]); return;
      }
      setBusy(true);
      const content=await api('project-open',{path:file.path});
      file=remember(content);file.navigation=previous.navigation;
      lastEdit=null; render(true);
    } catch(err) {showError(err);}
    finally {setBusy(false);}
  };


  function applyName(name,original,container,top,location) {
    if (!name || ['__proto__','prototype','constructor'].includes(name)) throw Error('Enter a valid name.');
    if (top && !/^[a-zA-Z_]\w*$/.test(name)) throw Error('Use letters, numbers and underscores for variable names.');
    if (original!==name && own(container,name)) throw Error(location?
      location+' already defines '+name+'. Select its definition in Manage variables to edit it.':'That name is already in use.');
  }
  function typedValue(original) {
    const t=$('#record-value-type').value, input=$('#record-value').value;
    if (t==='number') {
      if (!input.trim() || !Number.isFinite(Number(input))) throw Error('Enter a number.');
      return Number(input);
    }
    if (t==='boolean') return $('#record-flag').value==='true';
    if (t==='null') return null;
    if (t==='object' || t==='array') return type(original)===t?original:t==='object'?{}:[];
    return referenceView.raw($('#record-value'));
  }
  function formType() {
    const t=$('#record-value-type').value;
    $('#record-bool').hidden=t!=='boolean';
    $('#record-input').hidden=!['string','number'].includes(t);
    $('#record-value').rows=t==='number'?1:3;
  }
  $('#record-value-type').onchange=formType;
  function showForm(top,existing=null) {
    if(!valid()) return;
    if(existing===null && (top && view==='variables' || !top && view!=='variables' && !nav()?.trail.length))
      return variableManager.create(variableContext());
    if(!file) return;
    const entity=top && view!=='variables';
    const current=top?file.data:walk(selectedData(),nav().trail);
    const list=Array.isArray(current);
    const rename=existing!=null;
    const likeList=list && !rename && current.length && current.every(item=>type(item)===type(current[0]));
    const suggested=likeList?type(current[0]):'string';
    const newIndex=list?String(current.length):null;
    const old=rename && !entity?current[existing]:undefined;
    const what=top?single():list?'item':(!nav().trail.length && view!=='variables')?'variable':'field';
    const isHost=view==='hosts';
    $('#record-heading').textContent=(rename?(entity?'Rename ':'Edit '):'Add ')+what;
    $('#record-apply').textContent=rename?'Apply':'Add';
    $('#record-label').hidden=list;
    $('#record-name').value=rename?existing:'';
    $('#record-name').placeholder=entity?(isHost?'web01':'web_servers'):what==='variable'?'variable_name':'Name';
    $('#record-kind').hidden=entity;
    $('#record-value-type').disabled=rename && folder(old);
    $('#record-value-type').value=rename && !entity?type(old):suggested;
    referenceView.set($('#record-value'),rename && !entity && !folder(old) && old!=null?String(old):'');
    $('#record-flag').value=old===false?'false':'true';
    formType();
    referenceView.set($('#record-address'),'');
    $('#record-location').hidden=!entity || rename;
    $('#record-ip').hidden=!entity || !isHost || rename;
    if (entity && !rename) {
      $('#parent-label').textContent=isHost?'Group':'Parent group';
      const options=inventory().groups;
      $('#record-parent').replaceChildren(...options.map(value=>new Option(value,value)));
      $('#record-parent').value='all';
    }
    $('#record-help').textContent=entity?
      (rename?'This updates references in this inventory only. Check playbook targets and matching variable file names separately.':
        isHost?'Use an inventory alias as the name and a connection address if needed.':'The new group can contain hosts, variables and child groups.'):
      suggested==='object'?'Add a blank mapping, or cancel and duplicate an existing item to reuse its fields.':
      'Keep passwords and API keys in a separate vault.';
    $('#record-form').onsubmit=async e=>{
      e.preventDefault();
      const name=$('#record-name').value.trim(),parent=$('#record-parent').value;
      let success=false,openNew=false;
      try {
        if (entity) {
          success=change(()=>{
            const model=inventory();
            if (isHost) {
              if (rename) model.renameHost(existing,name);
              else {
                model.addHost(name,parent);
                const address=referenceView.raw($('#record-address')).trim();
                if (address) model.setHostVars(name,{ansible_host:address});
              }
            } else if (rename) model.renameGroup(existing,name);
            else model.addGroup(name,parent);
            file.navigation[view]={key:name,trail:[]};
          });
        } else {
          if (!list) applyName(name,existing,current,top || (view!=='variables' && !nav().trail.length));
          const value=typedValue(old);
          openNew=!rename && folder(value);
          function update(map) {
            if (list) {
              if (rename) map[existing]=value;
              else map.push(value);
            } else {
              if (rename && existing!==name) delete map[existing];
              define(map,name,value);
            }
            return map;
          }
          if(rename && !list && existing!==name) {
            const decision=await reviewRecord(top,existing,name,update);
            if(decision==='cancel') return;
            if(decision==='saved') success=true;
          }
          if(!success && top) success=change(()=>{
            update(file.data);
            file.navigation[view]={key:name,trail:[]};
          });
          else if(!success) success=updateRoot(update);
        }
      } catch(err) {showError(err);}
      if(success) {
        $('#record-dialog').close();
        if(top) {
          $('#record-filter').value='';render(true);
          $('#record-list [aria-pressed=true]')?.scrollIntoView({block:'nearest'});
        } else if (openNew) rowAction('open',list?newIndex:name);
        else if (!rename) $('#data-detail .data-row:last-child')?.scrollIntoView({block:'nearest'});
      }
    };
    $('#record-dialog').showModal();
    if(!list) $('#record-name').select();
  }
  function removeRecord() {
    const name=key();
    if(view==='variables') return projectVariables.open(file.path,[],name,true);
    const warning='Only this inventory changes. Review matching playbooks and variable files separately.'+
      (view==='groups'?' The parent group will keep the member hosts and child groups.':'');
    if (!confirm('Remove '+single()+' “'+name+'”? '+warning)) return;
    change(()=>{
      if (view==='hosts') inventory().removeHost(name);
      else if (view==='groups') inventory().removeGroup(name);
      else delete file.data[name];
      file.navigation[view]={key:null,trail:[]};
    });
  }
  function rowAction(action,k) {
    if (!valid()) return;
    if (action==='edit') return showForm(false,k);
    if (action==='open') {
      nav().trail.push(k);lastEdit=null;render(true);return;
    }
    if(action==='remove' && !confirm('Remove '+fieldLabel(walk(selectedData(),nav().trail),k)+' and its value?')) return;
    const changed=updateRoot(obj=>{
      if (action==='remove') {
        if(Array.isArray(obj)) obj.splice(Number(k),1);
        else delete obj[k];
      } else if (action==='copy') {
        obj.splice(Number(k)+1,0,structuredClone(obj[k]));
      } else {
        const to=Number(k)+(action==='up'?-1:1);
        if(to>=0 && to<obj.length) obj.splice(to,0,obj.splice(Number(k),1)[0]);
      }
      return obj;
    });
    if(changed && action==='copy') {
      const copy=String(Number(k)+1);
      const obj=walk(selectedData(),nav().trail);
      if(folder(obj[copy])) rowAction('open',copy);
    }
  }
  function textField(v,k,root=false) {
    const t=type(v);
    const multiline=t==='string' && (v.length>54 || v.includes('\n'));
    const control=el(t==='boolean'?'select':multiline?'textarea':'input','data-value');
    const label=root?referenceView.plain(key()):fieldLabel(walk(selectedData(),nav().trail),k);
    control.setAttribute('aria-label',label);
    if(root) control.id='root-value';
    else control.dataset.key=k;
    if (t==='boolean') control.append(new Option('true','true'),new Option('false','false'));
    if (t==='number') {control.type='number';control.step='any';control.required=true;}
    if (t==='null') {control.placeholder='Null · edit to choose a type';control.disabled=true;}
    if (multiline) control.rows=Math.min(9,Math.max(2,v.split('\n').length));
    control.spellcheck=false;
    if(t==='string') referenceView.set(control,v);
    else control.value=v??'';
    control.oninput=()=>{
      if (t==='number' && !control.validity.valid) return;
      const val=t==='boolean'?control.value==='true':t==='number'?Number(control.value):referenceView.raw(control);
      control.setCustomValidity('');
      if (!updateRoot(obj=>{
        if(root) return val;
        define(obj,k,val);return obj;
      },control)) control.setCustomValidity('Correct the value or undo this change.');
    };
    control.onblur=()=>{lastEdit=null; if(view==='hosts' && k==='ansible_host') listRecords();};
    return control;
  }
  function detailRow(value,k,obj) {
    const row=el('div','data-row');
    const list=Array.isArray(obj);
    const name=fieldLabel(obj,k);
    const info=el('div','key-info');
    info.append(el('strong','',name),el('small','',types[type(value)]));
    row.append(info);
    if(folder(value)) {
      const open=el('button','open-node');
      open.dataset.open=k;
      const title=typeof value.name==='string'?value.name:
        typeof value.ansible_host==='string'?value.ansible_host:Array.isArray(value)?'List':'Mapping';
      open.append(el('span','node-title',referenceView.plain(title)),el('span','total',count(value)),icon('next'));
      open.onclick=()=>rowAction('open',k);row.append(open);
    } else row.append(textField(value,k));
    const actions=el('div','field-actions');
    const action=(what,glyph,title,disabled=false)=>{
      const b=button(title,glyph,()=>rowAction(what,k));
      b.disabled=disabled;actions.append(b);
    };
    if(list) {
      action('up','up','Move up',Number(k)===0);
      action('down','down','Move down',Number(k)===obj.length-1);
      action('copy','copy','Duplicate item');
    }
    if (!list && view==='variables') {
      const copy=button('Copy variable reference','code',()=>copyReference(jinjaRef(k)));
      actions.append(copy);
    }
    if(!list || !folder(value)) action('edit','edit','Edit field or type');
    action('remove','trash','Remove '+name);
    row.append(actions);
    return row;
  }
  function details() {
    const panel=$('#data-detail');
    panel.replaceChildren();
    const obj=walk(selectedData(),nav().trail);
    if (!folder(obj)) {
      const scalar=el('div','single-field');
      const label=el('label','','Value · '+types[type(obj)]);
      label.htmlFor='root-value'; scalar.append(label,textField(obj,null,true));
      panel.append(scalar);
      return;
    }
    const list=Array.isArray(obj);
    const term=el('input');term.type='search';term.placeholder='Filter names or values…';
    term.setAttribute('aria-label','Filter values');
    const controls=el('div','row data-tools');
    const title=view!=='variables' && !nav().trail.length?'Variables':list?'Items':'Fields';
    const add=button(list?'Add item':title==='Variables'?'Add variable':'Add field',null,()=>showForm(false));
    add.id='entry-add';add.prepend(icon('plus'));
    controls.append(el('h3','',title+' · '+count(obj)));
    if(count(obj)>5) controls.append(term);
    controls.append(add);
    panel.append(controls);
    const rows=el('div','data-rows');
    function listValues() {
      const q=term.value.trim().toLowerCase();
      rows.replaceChildren();
      for(const [k,v] of Object.entries(obj)) {
        if(q && ![k,JSON.stringify(v)].join(' ').toLowerCase().includes(q)) continue;
        rows.append(detailRow(v,k,obj));
      }
      if (!rows.childElementCount) rows.append(el('p','no-values',q?'No matching entries.':'No entries yet. Use '+add.textContent+' to start.'));
    }
    term.oninput=listValues;listValues();panel.append(rows);
  }


  function listRecords() {
    const list=$('#record-list');
    const names=recordKeys();
    const q=$('#record-filter').value.trim().toLowerCase();
    const model=file && view!=='variables'?inventory():null;
    list.replaceChildren();
    for(const name of names) {
      let label;
      if(view==='variables') {
        const v=file.data[name];
        label=folder(v)?count(v)+(Array.isArray(v)?' items':' fields'):types[type(v)];
      } else if(view==='hosts') label=model.hostVars(name).ansible_host || 'Inventory hostname';
      else label=model.members(name).length+' direct hosts · '+model.children(name).length+' subgroups';
      if (q && !(name+' '+label).toLowerCase().includes(q)) continue;
      const b=el('button','record');
      b.dataset.record=name;
      b.setAttribute('aria-pressed',String(name===key()));
      const copy=el('div','record-copy');
      copy.append(el('strong','',referenceView.plain(name)),el('small','',referenceView.plain(String(label))));
      b.append(icon(view==='hosts'?'server':view==='groups'?'group':'braces'),copy);
      b.onclick=()=>selectRecord(name);
      list.append(b);
    }
    if(!list.childElementCount) list.append(el('p','no-values',q?'No matching names.':'No '+view+' yet.'));
    $('#record-footer').textContent=names.length+' '+(names.length===1?single():view)+' in this file';
  }
  function renderHeader() {
    const node=$('#data-heading'), crumb=$('#data-breadcrumbs');
    node.replaceChildren();crumb.replaceChildren();
    crumb.append(el('span','current-file',file?.path || cap(view)));
    if(key()==null) return;
    if(nav().trail.length) {
      crumb.replaceChildren();
      const hierarchy=[referenceView.plain(key())];
      let current=selectedData();
      for(const k of nav().trail) {hierarchy.push(fieldLabel(current,k));current=current[k];}
      hierarchy.forEach((v,i)=>{
        if(i) crumb.append(icon('next'));
        const b=button(v,null,()=>{
          if(valid()) {nav().trail=nav().trail.slice(0,i);render(true);}
        });
        b.title=v;crumb.append(b);
      });
      const back=button('Back one level','undo',()=>{
        if(valid()) {nav().trail.pop();render(true);}
      });
      const text=el('div','name-block');
      text.append(el('small','',referenceView.plain(key())),el('h2','',hierarchy.at(-1)));
      node.append(back,text);
    } else {
      const text=el('div','name-block');
      text.append(el('small','',cap(single())),el('h2','',referenceView.plain(key())));
      node.append(text);
      if (view!=='groups' || key()!=='all') {
        const rename=button(view==='variables'?'Edit':'Rename',null,()=>showForm(true,key()));
        rename.prepend(icon('edit'));rename.id='rename-record';
        node.append(rename);
        if(view==='hosts' || view==='groups') node.append(button('Rename across project',null,()=>inventoryRefactor.open(file.path,single(),key())));
        const del=button('Delete '+single(),'trash',removeRecord);del.id='delete-record';node.append(del);
      }
    }
  }
  function choices(title,names,checked,attr,fn) {
    const box=el('section','relation-list');
    const header=el('div','row');
    header.append(el('h3','',title),el('span','total',checked.length));box.append(header);
    if(!names.length) box.append(el('p','muted','None available.'));
    for (const name of names) {
      const row=el('label','check-line');
      const check=el('input');check.type='checkbox';check.checked=checked.includes(name);
      check.dataset[attr]=name;
      check.onchange=()=>{
        if(!valid() || !change(()=>fn(inventory(),name,check.checked))) check.checked=!check.checked;
      };
      row.append(check,el('span','',name));box.append(row);
    }
    return box;
  }
  function goFile(name) {
    const b=button(name,null,()=>navigate('variables',name));
    b.className='file-shortcut';b.prepend(icon('file'));b.title=name;
    b.setAttribute('aria-current',String(file?.path===name));return b;
  }
  function relationships() {
    const aside=$('#relationships');
    aside.replaceChildren();
    if(index.warnings?.length) {
      const warnings=el('details','index-warnings');
      warnings.append(el('summary','','Files requiring attention'));
      for(const msg of index.warnings) warnings.append(el('p','muted',msg));
      aside.append(warnings);
    }
    if(view==='variables') {
      aside.append(el('h2','','Variable files'));
      for(const name of paths()) aside.append(goFile(name));
      if(key()!=null) {
        const box=el('section','relation-list');
        const expression=jinjaRef();
        const copy=button('Copy reference',null,()=>copyReference(expression));
        copy.prepend(icon('copy'));
        box.append(el('h3','','Variable reference'),el('code','jinja',referenceView.plain(expression)),copy);
        aside.append(box);
      }
      playLink(aside);
      aside.append(el('p','data-note','Group and host variables follow inventory names. Load other variable files in Play settings. Keep secrets in a separate vault.'));
      return;
    }
    if(!file || key()==null) {
      aside.append(el('h2','','Inventory'),el('p','data-note','Create or select a '+single()+' to manage group membership.'));
      return;
    }
    const model=inventory();
    const name=key();
    aside.append(el('h2','','Membership'));
    if(view==='groups') {
      aside.append(choices('Direct hosts',model.hosts,model.members(name),'member',(m,h,on)=>m.setMembership(h,name,on)));
      const candidates=model.groups.filter(g=>g!==name && g!=='all');
      if(candidates.length) aside.append(choices('Child groups',candidates,model.children(name),'child',(m,g,on)=>m.setChild(name,g,on)));
    } else {
      aside.append(choices('Direct groups',model.groups,model.hostGroups(name),'group',(m,g,on)=>m.setMembership(name,g,on)));
    }
    aside.append(el('p','data-note','Checkboxes show direct membership. All hosts also belong to all through Ansible’s inventory hierarchy.'));
    const box=el('section','relation-list');
    box.append(el('h3','','External variables'));
    const stem=(view==='hosts'?'host_vars/':'group_vars/')+name;
    const matches=[...new Set([...index.variables,...drafts.keys()])].filter(name=>{
      const p=name.replace(/^(inventories|inventory)\//,'');
      return p.startsWith(stem+'/') || p===stem+'.yml' || p===stem+'.yaml';
    });
    for(const p of matches) box.append(goFile(p));
    if(!matches.length) {
      const newFile=button('Create variable file',null,()=>{
        if (!valid()) return;
        $('#new-data-heading').textContent='New variables file';
        $('#data-filename').value=stem+'/vars.yml';
        $('#new-data-hint').textContent='This file has its own Save action. Review its name if you rename the '+single()+'.';
        $('#data-file-dialog').dataset.target='variables';
        $('#data-file-dialog').showModal();
      });
      newFile.prepend(icon('plus'));box.append(newFile);
    }
    aside.append(box);playLink(aside);
  }
  function render(top=false) {
    const scroll=$('#data-scroll');
    const y=scroll.scrollTop,side=$('#relationships').scrollTop;
    const options=paths();
    $('#data-file').replaceChildren(...(options.length?options.map(p=>new Option(p,p)):[new Option('No files yet','')]));
    $('#data-file').value=file?.path || '';
    $('#data-file').disabled=!options.length;
    $('#record-type').textContent=cap(view);
    if(file) {
      const names=recordKeys();
      if(!names.includes(key())) file.navigation[view]={key:names[0]??null,trail:[]};
      if(nav().trail.length && !folder(walk(selectedData(),nav().trail))) nav().trail=[];
    }
    listRecords();renderHeader();relationships();
    if(key()==null) {
      const empty=el('div','empty-data');
      const addRecord=file || view==='variables';
      const action=button(addRecord?'Add '+single():'New inventory',null,
        ()=>addRecord?showForm(true):showNewFile());
      action.className='primary';action.prepend(icon('plus'));
      empty.append(icon(view==='variables'?'braces':'server'),
        el('h2','',addRecord?'Add your first '+single():'Create a static inventory'),
        el('p','muted',file?'Changes stay in this draft until you save.':'Choose a YAML path inside your project.'),action);
      $('#data-detail').replaceChildren(empty);
    } else details();
    scroll.scrollTop=top?0:y;$('#relationships').scrollTop=top?0:side;
    status();
  }
  $('#record-filter').oninput=listRecords;
  $('#record-add').onclick=()=>file || view==='variables'?showForm(true):showNewFile();
  $('#manage-variables').onclick=()=>{if(!active() || valid()) variablePicker.manage();};
  $('#data-file').onchange=e=>navigate(view,e.target.value);
  $('#new-data').onclick=()=>showNewFile();
  $('#data-undo').onclick=()=>travel('undo','redo');
  $('#data-redo').onclick=()=>travel('redo','undo');
  for(const tab of document.querySelectorAll('#sections [data-view]')) tab.onclick=()=>navigate(tab.dataset.view);
  function recover(model) {
    const previous=drafts.get(model.path), restored=remember(model);
    restored.dirty=true;
    if(file && file===previous) {file=restored;render();}
  }
  const unsavedFiles=()=>[...drafts.values()].filter(d=>d.dirty).map(d=>d.path);
  function fileView(name) {
    if(index.variables.includes(name) || drafts.get(name)?.kind==='variables') return 'variables';
    if(index.inventory.includes(name) || drafts.get(name)?.kind==='inventory') return view==='groups'?'groups':'hosts';
    return '';
  }
  return {active,init,status,output,pending,unsavedFiles,recover,viewName:()=>view,markTabs,variableDrafts,renameDrafts,refreshRenamed,fileView,
    canLeave:()=>!active() || valid(),
    refreshExternal:async()=>{drafts.clear();file=null;lastPath.variables='';lastPath.inventory='';
      await reloadIndex();if(active()) await navigate(view);},
    formError:name=>file?.path===name && $('#data-detail :invalid')?'Correct the highlighted value in '+name+'.':'',
    originalText:name=>drafts.get(name)?.revision?drafts.get(name).text:null,
    replaceVariable,editVariableFile,createVariable,variableContext,variableLocations,hasVariableDraft,relativeFile,fileOptions,navigate,openDefinition,filename:()=>file?.path};
})();
