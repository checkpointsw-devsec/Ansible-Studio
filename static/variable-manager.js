'use strict';

const variableManager=(()=>{
  const dialog=$('#variable-manager'), form=$('#manager-form');
  const scope=$('#manager-scope'), target=$('#manager-target'), filename=$('#manager-path');
  const type=$('#manager-type'), field=$('#manager-value'), flag=$('#manager-bool');
  const nameInput=$('#manager-name'), error=$('#manager-error'), warnings=$('#manager-warnings');
  const apply=$('#manager-apply'), save=$('#manager-save');
  const include=$('#manager-include'), includeLabel=$('#manager-include-label');
  let session, locations, destinations=[], saving=false;

  function choices(kind) {
    if(kind==='play' || kind==='task') {
      if(kind==='task' && session.allowTask===false) return [];
      const currentOwner=kind==='play'?current():task();
      return session.owners.filter(entry=>entry.scope===kind && entry.editable &&
        (!session.useInField || (entry.task || entry.play)===currentOwner) &&
        (entry.task?.extras?.vars==null || isMap(entry.task.extras.vars)))
        .map(entry=>({owner:entry.task || entry.play,label:entry.label,source:path}));
    }
    if(kind==='file') return [
      ...locations.variables.map(source=>({label:source,source})),
      {label:'New variable file…',newFile:true}
    ];
    const key=kind==='host'?'hosts':'groups';
    return locations.inventories.flatMap(inventory=>inventory[key].map(owner=>({
      label:owner+' · '+inventory.path,owner,source:inventory.path
    })));
  }

  function sourcePath(entry) {
    if(!entry.newFile) return entry.source;
    const name=filename.value.trim().replaceAll('\\','/');
    return !name || /\.ya?ml$/i.test(name)?name:name+'.yml';
  }

  // Compare literal vars_files entries relative to the playbook, including ./ and ../.
  function included(play,source) {
    return (play.readonly_files || play.vars_files || []).some(ref=>{
      if(typeof ref!=='string' || /^(?:[\\/]|\w:)|\{[{%]/.test(ref)) return false;
      const parts=path.split('/').slice(0,-1);
      for(const part of ref.replaceAll('\\','/').split('/')) {
        if(part==='..') {
          if(!parts.length) return false;
          parts.pop();
        } else if(part && part!=='.') parts.push(part);
      }
      return parts.join('/')===source;
    });
  }

  function describe() {
    const entry=destinations[target.selectedIndex];
    const kind=scope.value, isLocal=kind==='play' || kind==='task';
    includeLabel.hidden=true;
    filename.hidden=$('#manager-path-label').hidden=!entry?.newFile;
    filename.required=!!entry?.newFile;
    apply.disabled=save.disabled=!entry || !!entry.placeholder;
    save.hidden=isLocal;
    if(apply.disabled) {
      $('#manager-location').textContent=destinations.length>1?'Choose the destination for this variable.':
        'This destination is unavailable. Select another under Define in.';
      return;
    }
    const source=sourcePath(entry);
    save.textContent=session.useInField?'Save file and use':'Save file';
    const note=[];
    if(isLocal) note.push(entry.label+' · '+source+'. Save the playbook to write this draft.');
    else {
      const ownerFile=kind==='file' && /(?:^|\/)(host|group)_vars\/([^/]+)(\/|$)/i.exec(source);
      if(ownerFile) {
        const owner=ownerFile[3]?ownerFile[2]:ownerFile[2].replace(/\.ya?ml$/i,'');
        note.push(ownerFile[1].toLowerCase()==='group' && owner==='all'?'Defines variables for all inventory hosts.':
          'Defines variables for '+ownerFile[1].toLowerCase()+' '+owner+'.');
      } else if(kind==='file' && /(?:^|\/)vars\//i.test(source)) {
        const play=current();
        if(play && included(play,source)) note.push('This play already includes the file.');
        else if(play && !play.readonly && !play.vars_files_readonly) {
          includeLabel.hidden=false;
          note.push(include.checked?'Save the playbook to write its vars_files entry.':
            'The play needs to load this file to use its variables.');
        } else note.push(play?'Edit vars_files in the playbook source to load this file.':'Include this file through vars_files in the play that uses it.');
      } else if(kind==='host' || kind==='group')
        note.push('Applies to '+(kind==='host'?'host ':'group ')+entry.owner+' in this inventory.');
      if(source && projectUI.hasVariableDraft(source))
        note.push('Save file also writes the other pending edits in '+source+'.');
      else note.push('Add to draft lets you review the file before saving.');
    }
    $('#manager-location').textContent=note.join(' ');
  }

  async function changeScope() {
    const kind=scope.value, local=kind==='play' || kind==='task';
    const context=session;
    if(!local && !locations) {
      destinations=[];
      target.replaceChildren();
      target.hidden=$('#manager-target-label').hidden=true;
      filename.hidden=$('#manager-path-label').hidden=true;
      includeLabel.hidden=true;
      save.hidden=true;
      apply.disabled=true;
      $('#manager-location').textContent='Reading available destinations…';
      context.pending ||= projectUI.variableLocations().catch(err=>({variables:[],inventories:[],warnings:[err.message]}));
      const result=await context.pending;
      if(!dialog.open || session!==context) return;
      locations=result;
      if(result.variables.includes(filename.value)) filename.value='';
      for(const option of scope.options) option.disabled=!choices(option.value).length;
      warnings.textContent=result.warnings.join(' ');
      warnings.hidden=!warnings.textContent;
      if(kind!==scope.value) return;
    }
    destinations=choices(kind);
    const activeOwner=kind==='play'?current():task();
    if(local && destinations.length && !destinations.some(entry=>entry.owner===activeOwner))
      destinations.unshift({placeholder:true,label:'Choose a '+kind+'…'});
    if(kind==='host' || kind==='group')
      destinations.unshift({placeholder:true,label:kind==='host'?'Choose a host…':'Choose a group…'});
    target.replaceChildren(...destinations.map((entry,i)=>new Option(entry.label,String(i))));
    if(destinations[0]?.placeholder) target.options[0].disabled=true;
    let preferred=local?destinations.findIndex(entry=>!entry.placeholder && entry.owner===activeOwner):
      destinations.findIndex(entry=>entry.source && entry.source===context.source &&
      (!(kind==='host' || kind==='group') || entry.owner===context.owner));
    if(kind==='file' && preferred<0) {
      const play=current();
      if(play) preferred=destinations.findIndex(entry=>entry.source && included(play,entry.source));
      if(preferred<0) preferred=destinations.findIndex(entry=>entry.source && /^group_vars\/all(?:\.ya?ml|\/[^/]+\.ya?ml)$/i.test(entry.source));
    }
    target.selectedIndex=Math.max(0,preferred);
    target.hidden=$('#manager-target-label').hidden=local && destinations.length<=1;
    $('#manager-target-label').textContent={file:'Variable file',host:'Host and inventory',group:'Group and inventory',play:'Play',task:'Task'}[kind];
    error.hidden=true;
    describe();
  }

  function changeType() {
    const kind=type.value, bool=kind==='boolean';
    const previous=session.valueType;
    if(kind!==previous) {
      if(previous) session.inputs.set(previous,field.value);
      const source=previous==='string' && field.value?field.value:undefined;
      field.value=session.inputs.get(kind) ?? source ?? ({list:'[]',mapping:'{}'}[kind] || '');
      session.valueType=kind;
    }
    field.hidden=kind==='null' || bool;
    flag.hidden=!bool;
    const label=$('#manager-value-label');
    label.hidden=kind==='null';
    label.htmlFor=bool?flag.id:field.id;
    label.textContent={list:'Value (one text item per line or a JSON array)',mapping:'Value (JSON object)',expression:'Variable name or expression'}[kind] || 'Value';
    field.placeholder={list:'["east", "west"]',mapping:'{"region": "east"}',number:'42',expression:'inventory_hostname'}[kind] || '';
    error.hidden=true;
  }

  async function create(options={}) {
    if(busy || dialog.open) return;
    const request={...projectUI.variableContext(),...options,inputs:new Map(),owners:variablePicker.playbookOwners()};
    session=request;
    locations=null;
    form.reset();
    nameInput.value=options.name || '';
    filename.value='vars/settings.yml';
    include.checked=!!request.useInField;
    includeLabel.hidden=true;
    changeType();
    saving=false;
    error.hidden=warnings.hidden=filename.hidden=$('#manager-path-label').hidden=true;
    target.replaceChildren();
    target.hidden=$('#manager-target-label').hidden=save.hidden=true;
    for(const option of scope.options) {
      option.disabled=['play','task'].includes(option.value) && !choices(option.value).length;
      if(option.value==='play') option.textContent=request.useInField?'Current play':'Play';
      if(option.value==='task') option.textContent=request.useInField?'Selected task':'Task';
    }
    scope.value=request.scope || (choices('play').length?'play':'file');
    apply.textContent=request.useInField?'Add and use':'Add to draft';
    $('#manager-location').textContent='Reading available destinations…';
    dialog.showModal();
    nameInput.focus();
    nameInput.select();
    await changeScope();
  }

  function addInline(kind,entry,name,value) {
    const owner=entry.owner;
    const available=variablePicker.playbookOwners().some(e=>e.editable && e.scope===kind && (e.task || e.play)===owner);
    if(!available || path!==entry.source) throw Error('The destination changed. Open New variable again.');
    if(kind==='task' && invalid.get(owner)?.has('extras-vars'))
      throw Error('Correct the task variables field before adding a variable.');
    const vars=kind==='play'?owner.vars:owner.extras?.vars;
    if(Object.hasOwn(vars || {},name)) throw Error('This '+kind+' already defines '+name+'. Choose another name or edit the existing definition.');
    track();
    const next={...vars,[name]:value};
    if(kind==='play') owner.vars=next;
    else {
      owner.extras ||= {};
      owner.extras.vars=next;
      const input=owner===task() && $('#extras-vars');
      if(input) referenceView.set(input,JSON.stringify(next,null,2));
    }
    renderDeps();
    annotateOrder();
  }

  async function submit(write) {
    if(saving || apply.disabled || !form.reportValidity()) return;
    const name=nameInput.value.trim(), kind=scope.value, entry=destinations[target.selectedIndex];
    let value, source;
    try {
      if(!loopModel.validVariableName(name)) throw Error(loopModel.isReservedName(name)?
        name+' is a reserved word. Choose another variable name.':
        'Start the name with a letter or underscore, then use letters, numbers or underscores.');
      value=type.value==='list'?loopModel.parseItems('list',field.value.trim() || '[]'):
        variablePicker.readValue(type.value,field.value,flag.value);
      if(!buildVariableIndex.canCreateValue(name,value))
        throw Error('Use a variable reference for credentials. Choose supported values and avoid reserved keys such as __proto__.');
      saving=true; form.inert=true;
      $('#manager-close').disabled=true;
      error.hidden=true;
      source=sourcePath(entry);
      if(kind==='play' || kind==='task') addInline(kind,entry,name,value);
      else {
        if(!source) throw Error('Enter a project-relative variable file path.');
        const play=current(), link=!includeLabel.hidden && include.checked;
        await projectUI.createVariable({source,scope:kind,owner:entry.owner,name,value,save:write,newFile:!!entry.newFile});
        if(link && !included(play,source)) {
          track();
          play.vars_files=[...(play.vars_files || []),projectUI.relativeFile(source)];
        }
      }
    } catch(err) {
      error.textContent=err.message;
      error.hidden=false;
      return;
    } finally { saving=false; form.inert=false; $('#manager-close').disabled=false; }
    const callback=session.onApply;
    const result={name,type:type.value,scope:kind,source,saved:write,
      owner:kind==='play' || kind==='task'?entry.label:entry.owner || ''};
    dialog.close();
    variablePicker.invalidate();
    if(callback) await callback(result);
    else notify((write?'Saved ':'Added '+name+' to the draft for ')+source);
    if(kind==='task' && entry.owner===task() && !projectUI.active()) inspect();
    variablePicker.refresh();
  }

  scope.onchange=changeScope;
  target.onchange=filename.oninput=include.onchange=describe;
  type.onchange=changeType;
  form.onsubmit=e=>{e.preventDefault();submit(false);};
  save.onclick=()=>submit(true);
  $('#manager-close').onclick=$('#manager-cancel').onclick=()=>dialog.close();
  dialog.addEventListener('cancel',e=>{if(saving) e.preventDefault();});
  dialog.addEventListener('close',()=>{
    if(dialog.open) return;
    session=null; locations=null; destinations=[];
    form.reset();
  });
  return {create};
})();
