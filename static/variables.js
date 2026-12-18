'use strict';

// Source definitions are collected once per play. Local edits and loop samples are
// indexed separately so that changing a task doesn't scan the project on every keypress.
const variablePicker=(()=>{
  const dialog=$('#variables-dialog'), search=$('#var-search'), list=$('#variable-list');
  const scope=$('#var-scope'), status=$('#var-status'), others=$('#var-others'), mode=$('#var-mode');
  const controls=new WeakMap();
  const inlineOwners=new WeakMap();
  const feedback=$('#var-feedback');
  const scopes={loop:'Loop',task:'Task',play:'Play',host:'Host',group:'Group',overall:'Overall',
    registered:'Registered',builtin:'Built-in',file:'File'};
  const states={set:'Set',empty:'Empty',partial:'Varies',expression:'Expression',runtime:'Runtime',masked:'Protected'};
  const refPattern=/\{\{\s*([a-zA-Z_]\w*(?:(?:\.[a-zA-Z_]\w*)|(?:\[\s*(?:\d+|'[^']*'|"[^"]*")\s*\]))*)\s*([^{}]*?)\s*\}\}/g;
  const canonical=name=>name.replace(/\[\s*['"]([a-zA-Z_]\w*)['"]\s*\]/g,'.$1').replaceAll('"',"'");
  const formatted=name=>'{{ '+name+' }}';
  let sourceKey='', pending, activeIndex, timer, request=0, focus, managing=false, choices=[], limit=120;
  const sequence=['loop','task','registered','play','host','group','overall','builtin','file'];
  const isLoop=row=>row.scope==='loop';
  const scopeName=r=>scopes[r.scope] || r.scope;
  const owner=r=>r.owner && (managing || !['overall','builtin','loop','play'].includes(r.scope))?referenceView.plain(r.owner):'';
  const sourceName=r=>r.source || 'Ansible';
  const readable=r=>managing?'':r.scope==='file'?'File not loaded':r.applicable===false?'Other target':r.applicable===null?'Target uncertain':'';
  function references(text,expression=false) {
    // Match only paths. Never attempt to run filters, tests or a template.
    if(expression && !text.includes('{{') && text.trim() && !text.trim().startsWith('[')) {
      const prefix=text.match(/^\s*(?:not\s+)?/)[0];
      const match=formatted(text.slice(prefix.length)).matchAll(refPattern).next().value;
      if(!match || match[2].startsWith('(')) return [];
      return [{name:match[1],rest:prefix.trim() || match[2],token:text.slice(prefix.length),start:prefix.length,end:text.length}];
    }
    return [...text.matchAll(refPattern)].filter(m=>!m[2].startsWith('('))
      .map(m=>({name:m[1],rest:m[2],token:m[0],start:m.index,end:m.index+m[0].length}));
  }
  function invalidate() {
    clearTimeout(timer);
    pending=null;sourceKey='';activeIndex=null;request++;
  }
  function playbookOwners() {
    const owners=[];
    for(const [index,play] of (doc?.plays || []).entries()) {
      const label=play.taskFile?path:'Play '+(index+1)+(play.name?' · '+referenceView.plain(play.name):'');
      if(!play.taskFile) owners.push({scope:'play',label,play,editable:!play.readonly && !play.vars_readonly});
      function visit(items,prefix='',editable=true,protectedGroup=false,parent=null) {
        for(const [i,item] of (items || []).entries()) {
          const position=prefix+(i+1);
          const secret=protectedGroup || !!item.extras?.no_log;
          const canEdit=editable && !item.readonly && !secret;
          const owner=label+' · Task '+position+(item.name && !secret?' · '+referenceView.plain(item.name):'');
          owners.push({scope:'task',label:owner,play,task:item,parent,editable:canEdit,secret});
          if(item.children) visit(item.children,position+'.',canEdit,secret,item);
        }
      }
      visit(play.tasks,'',!play.readonly);
    }
    return owners;
  }
  function playbookDefinitions() {
    const records=[];
    for(const entry of playbookOwners()) {
      const {scope,label:owner,editable,secret}=entry;
      const values=entry.task?entry.task.extras?.vars:entry.play.vars;
      if(!isMap(values)) continue;
      // Edit descriptors may be inspected or logged. Keep the full play/task,
      // including unrelated protected values, outside the displayed index.
      const location={scope,owner};
      inlineOwners.set(location,entry);
      for(const [name,value] of Object.entries(values)) {
        records.push({name,value,source:path,scope,owner,inlineOwner:location,inline:editable,secret,draft:dirty});
      }
    }
    return records;
  }
  async function getIndex() {
    const play=current(), row=selected;
    if(!task() && !managing) return null;
    const context={name:play?.name,hosts:play?.hosts,vars_files:play?.readonly_files || play?.vars_files || []};
    const token=JSON.stringify([path,context]);
    if(sourceKey!==token || !pending) {
      sourceKey=token;
      pending=api('variable-sources',{path,play:context,drafts:projectUI.variableDrafts()})
        .catch(err=>({records:[],warnings:[err.message]}));
    }
    const p=pending;
    const result=await p;
    if(p!==pending || play!==current() || selected!==row) return null;
    const {records}=result, warnings=[...(result.warnings || [])];
    // A project-wide list includes unrelated plays and targets. Show their stored
    // expressions without resolving them against a different play's definitions.
    const rows=managing?
      buildVariableIndex({records:[...playbookDefinitions(),...records],path,management:true,
        onLimit:()=>warnings.push('Preview limit reached. Some definitions or nested fields are available only in the source editor.')}):
      buildVariableIndex({records,path,...loopUI.context(play,row)});
    const byName=new Map();
    for(const entry of rows) {
      const key=canonical(entry.name);
      if(!byName.has(key)) byName.set(key,[]);
      byName.get(key).push(entry);
    }
    return {rows,byName,warnings};
  }
  function info(entry) {
    const note=[entry.note,readable(entry),entry.draft?'Unsaved draft':''].filter(Boolean).join(' · ');
    return [entry.name,entry.preview,scopeName(entry),owner(entry),sourceName(entry),note].filter(Boolean).join('\n');
  }
  function drawBinding(input) {
    const options=controls.get(input);
    const box=input.closest('.field')?.querySelector('.var-binding');
    if(!box || !options) return;
    box.replaceChildren();box.hidden=true;
    if(!activeIndex) return;
    const source=referenceView.raw(input);
    const values=references(source,options.expression);
    const seen=new Set();
    for(const ref of values) {
      const token=canonical(ref.name);
      if(seen.has(token)) continue;
      seen.add(token);
      // A fact or registered result can have a known owner but unknown child keys.
      const root=token.match(/^\w+/)[0];
      const direct=activeIndex.byName.get(token);
      const all=direct || (activeIndex.byName.get(root) || []).map(parent=>({
        ...parent,name:ref.name,status:parent.status==='masked'?'masked':'runtime',
        preview:parent.status==='masked'?'Hidden':'No local value · check at runtime'
      }));
      const rows=all.filter(r=>r.applicable!==false);
      const item=rows[0] || all[0];
      if(!item && options.expression && !source.includes('{{')) continue;
      const link=el('button','var-inspect');
      const editable=direct && rows.length===1 && item.edit;
      link.onclick=()=>{
        if(open(input,ref.name,direct?ref.name:root) && editable) editDefinition(item,link);
      };
      const title=values.length>1 || ref.rest || ref.token!==source.trim()?ref.name+' · ':'';
      if(!item) {
        link.append(el('span','state-dot runtime'),el('span','bound-preview',title+'No local definition · check at runtime'));
      } else {
        const many=rows.length>1;
        const body=el('span','bound-body');
        if(many) body.append(el('span','bound-preview',title+rows.length+' definitions · depends on target'));
        for(const entry of (many?rows.slice(0,2):[item])) {
          const where=[scopeName(entry),owner(entry),sourceName(entry),readable(entry),entry.draft?'Draft':''].filter(Boolean).join(' · ');
          if(!many) body.append(el('span','bound-preview',title+entry.preview));
          body.append(el('span','bound-source',(many?entry.preview+' · ':'')+where));
        }
        if(rows.length>2) body.append(el('span','bound-source','View all definitions'));
        link.append(el('span','state-dot '+(many?'partial':item.status)),body);
        link.title=(editable?'Edit value\n':'')+(many?rows:[item]).map(info).join('\n\n');
      }
      link.append(icon('next'));
      box.append(link);
      if(seen.size===3) break;
    }
    box.hidden=!box.childElementCount;
  }
  async function refresh() {
    const serial=++request;
    clearTimeout(timer);
    try {
      const result=await getIndex();
      if(serial!==request || !result) return;
      activeIndex=result;
      if(!managing) document.querySelectorAll('#settings [data-pickable]').forEach(drawBinding);
      if(dialog.open) populate();
    } catch(err) {
      if(serial===request && dialog.open) {
        list.replaceChildren();
        choices=[];
        $('#var-count').textContent='Definitions unavailable';
        $('#var-warnings').textContent=err.message;
        $('#var-warnings').hidden=false;
      }
    }
  }
  function bind(row,input,options) {
    input.dataset.pickable='true';
    controls.set(input,options);
    const toggle=button('Variable',null,()=>open(input));
    toggle.className='pick-variable';
    toggle.prepend(icon('link'));
    toggle.title='Choose a variable for '+options.label;
    toggle.dataset.pickFor=input.id;
    toggle.setAttribute('aria-haspopup','dialog');
    toggle.setAttribute('aria-label',toggle.title);
    const unlink=button('Use text',null,()=>{
      referenceView.set(input,input.value);
      editKey=null;
      input.dispatchEvent(new Event('input',{bubbles:true}));
      input.focus();input.select();
    });
    unlink.className='unlink-variable';
    unlink.title='Keep the displayed text and remove the variable link';
    unlink.hidden=!input.classList.contains('has-reference');
    row.append(unlink,toggle);
    input.addEventListener('input',()=>{
      if(options.kind==='extras' && ['vars','loop','loop_control','with_items','no_log'].includes(options.key)) {
        clearTimeout(timer); timer=setTimeout(refresh,160);
      }
      drawBinding(input);
    });
  }
  function fieldTarget(input,options,match) {
    const {start,end,text}=referenceView.selection(input);
    const refs=references(text,options.expression);
    // Keep filters and surrounding text when changing a reference inside a longer field.
    let at=match?refs.find(r=>r.name===match):refs.find(r=>start>=r.start && end<=r.end);
    if(!at && start===end && refs.length===1 && !options.script) at=refs[0];
    const whole=at && text.trim()===at.token.trim();
    const insert=!!text && !whole && (options.script || options.kind==='root' && options.key==='name' ||
      !!at || (start!==end && end-start<text.length) || (options.lines && text.includes('\n')));
    return {input,options,start,end,text,at,replace:!insert};
  }
  function open(input,match,query=match) {
    if(!input.isConnected || dialog.open || busy) return;
    managing=false;
    const options=controls.get(input);
    focus=fieldTarget(input,options,match);
    mode.value=focus.replace?'replace':'insert';
    mode.hidden=!focus.text;
    mode.options[1].text=focus.at?'Replace reference':focus.start!==focus.end?'Replace selection':'Insert at cursor';
    if(focus.at?.rest) mode.value='insert';
    $('#var-context').textContent=options.label+' · '+(referenceView.plain(current().name) || path);
    $('#var-help').textContent=options.expression?
      'Choose a name to use in this condition. Edit value changes the definition.':
      'Choose a name to link this field. Edit value changes the definition wherever it’s used.';
    openList(query);
    return true;
  }
  function manage() {
    if(dialog.open || busy) return;
    managing=true;focus=null;
    mode.hidden=true;
    $('#var-context').textContent=path?'Variable files, inventories and '+path:'Variable files and inventories';
    $('#var-help').textContent='Select a variable to edit its value. Search or filter to see nested fields.';
    invalidate();
    openList();
  }
  function openList(query) {
    $('#var-project').hidden=!managing;
    feedback.hidden=true;
    $('#var-new').hidden=false;
    $('#var-title').textContent=managing?'Manage variables':'Choose a variable';
    search.value=query || '';
    scope.value='';status.value='';others.checked=managing;
    $('#var-others-label').hidden=true;
    for(const option of scope.options) option.hidden=managing && ['builtin','registered','loop'].includes(option.value);
    list.replaceChildren(el('p','muted','Reading variable definitions…'));
    $('#var-count').textContent='Loading…';
    $('#var-warnings').hidden=true;
    choices=[];
    dialog.showModal();
    search.focus();search.select();
    refresh();
  }
  $('#var-new').onclick=()=>{
    const query=search.value.trim();
    const allowTask=focus?.options.kind!=='extras' || focus.options.key!=='vars';
    feedback.hidden=true;
    variableManager.create({name:/^[a-zA-Z_]\w*$/.test(query)?query:'',useInField:!managing,allowTask,onApply:row=>{
      if(focus && !managing) {
        insert(row);
      } else {
        search.value=row.name;status.value='';scope.value='';
        const destination=[scopes[row.scope],row.owner,row.source].filter(Boolean).join(' · ');
        feedback.textContent=(row.saved?'Saved '+row.name:'Added '+row.name+' to draft')+' · '+destination;
        feedback.hidden=false;
      }
    }});
  };

  function insert(row) {
    if(!focus) return;
    const {input,options,start,end,text,at}=focus;
    const whole=mode.value==='replace';
    const name=options.expression?row.name:formatted(row.name);
    let from=whole?0:start, to=whole?text.length:end, value=name;
    if(whole) {
      if(options.lines) options.wholeList.checked=row.type==='list' && !options.expression;
      if(input.dataset.json && options.type==='list' &&
        (options.expression || (options.key!=='loop' && ['number','string','boolean'].includes(row.type)))) {
        value=JSON.stringify([name],null,2);
      }
    } else if(at) {
      from=at.start;to=at.end;
      // Preserve the rest of the original expression, including whitespace and filters.
      value=at.token.replace(at.name,()=>row.name);
    } else if(options.lines && start===end && !options.wholeList.checked) {
      if(start>0 && text[start-1]!=='\n') value='\n'+value;
      if(end<text.length && text[end]!=='\n') value+='\n';
    } else if(input.dataset.json && /^[\s]*[\[{]/.test(text)) {
      // A reference inside a JSON object or list must be a string.
      const inString=(text.slice(0,start).replace(/\\./g,'').match(/"/g)||[]).length%2;
      value=inString?JSON.stringify(name).slice(1,-1):JSON.stringify(name);
    }
    referenceView.replace(input,from,to,value);
    editKey=null;
    input.dispatchEvent(new Event('input',{bubbles:true}));
    dialog.close();
    input.focus();
  }

  const pathForm=$('#var-json-path'), pathKey=$('#var-json-key'), pathError=$('#var-json-error');
  let pathRoot;
  function clearPath() {
    pathRoot=null;
    pathForm.hidden=true;
    pathError.hidden=true;
  }
  function choosePath(row) {
    pathRoot=row;
    $('#var-json-parent').textContent=row.name;
    pathKey.value='';
    pathForm.hidden=false;
    pathError.hidden=true;
    pathKey.focus();
  }
  $('#var-json-cancel').onclick=()=>{clearPath();search.focus();};
  pathForm.onsubmit=e=>{
    e.preventDefault();
    if(!pathRoot) return;
    try {
      const name=pathRoot.name+restAPI.jsonSuffix(pathKey.value);
      insert({...pathRoot,name,type:'unknown'});
    } catch(err) {
      pathError.textContent=err.message;
      pathError.hidden=false;
      pathKey.focus();
    }
  };
  function playbookLocation(edit) {
    const owner=inlineOwners.get(edit.owner);
    const playIndex=doc.plays.indexOf(owner.play);
    if(playIndex!==-1) {
      if(!owner.task) return {owner,playIndex,groups:[],taskIndex:owner.play.tasks.length?0:-1};
      for(const {item,indices} of loopModel.walk(owner.play.tasks)) {
        if(item===owner.task) return {owner,playIndex,groups:indices.slice(0,-1),taskIndex:indices.at(-1)};
      }
    }
    throw Error('This definition moved. Refresh the list and try again.');
  }
  async function openDefinition(row) {
    if(busy) return;
    try {
      if(row.edit.kind==='file') {
        if(await projectUI.openDefinition(row)) dialog.close();
        return;
      }
      const {owner,playIndex,groups,taskIndex}=playbookLocation(row.edit);
      if(!await projectUI.navigate('playbooks')) return;
      active=playIndex;groupPath=groups;selected=taskIndex;editKey=null;
      dialog.close();
      const inspector=render();
      const name=row.edit.path[0];
      if(row.edit.kind==='play') {
        editPlay();
        $('#play-vars').open=true;
        const definition=[...$('#play-values').children].find(item=>item.originalName===name);
        definition?.querySelector('input')?.focus();
      } else {
        await inspector;
        if(task()!==owner.task || projectUI.active()) return;

        const input=$('#extras-vars');
        if(input) {
          for(let container=input.parentElement;container;container=container.parentElement)
            if(container.tagName==='DETAILS') container.open=true;
          input.focus();
          const key=JSON.stringify(name);
          const at=input.value.indexOf('\n  '+key+':');
          if(at>=0) input.setSelectionRange(at+3,at+3+key.length);
        }
      }
    } catch(err) {
      if(dialog.open) {feedback.textContent=err.message;feedback.hidden=false;}
      else notify(err.message);
    }
  }
  function resultButton(row) {
    const b=el('button','var-result');
    Object.assign(b.dataset,{variable:row.name,scope:row.scope,status:row.status});
    b.title=info(row);
    const label=el('span','var-label');
    label.append(el('span','var-name',row.name));
    const meta=[row.type==='unknown'?'':row.type,readable(row),row.draft?'Draft':''].filter(Boolean).join(' · ');
    if(meta) label.append(el('span','var-detail',meta));
    const value=el('span','var-value');
    const state=el('span','var-state '+row.status,states[row.status]);
    state.prepend(el('span','state-dot '+row.status));
    value.append(el('span','var-preview',row.preview),state);
    const target=el('span','var-scope');
    target.append(el('span','var-badge '+row.scope,scopeName(row)));
    if(owner(row)) target.append(el('span','var-owner',owner(row)));
    const source=el('span','var-source');
    source.append(el('span','var-file',sourceName(row)));
    if(row.note) source.append(el('span','var-note',row.note));
    b.append(label,value,target,source);
    if(managing) {
      b.disabled=!row.edit;
      b.onclick=()=>editDefinition(row,b);
    } else b.onclick=()=>insert(row);
    const line=el('div','var-item');
    line.append(b);
    if(row.jsonPath && !managing) {
      const pick=button('Pick field',null,()=>choosePath(row));
      pick.className='edit-variable';
      pick.dataset.jsonField=row.name;
      pick.setAttribute('aria-label','Pick JSON field from '+row.name);
      pick.prepend(icon('plus'));
      line.append(pick);
    } else if(row.edit) {
      const edit=managing?button('Open definition',null,()=>openDefinition(row)):
        button('Edit value',null,()=>editDefinition(row,edit));
      edit.className='edit-variable';
      edit.prepend(icon(managing?'file':'edit'));
      edit.dataset[managing?'openDefinition':'editVariable']=row.name;
      edit.setAttribute('aria-label',(managing?'Open definition of ':'Edit value of ')+row.name+' in '+sourceName(row));
      line.append(edit);
    } else {
      const reason=isLoop(row)?'Loop sample':row.status==='masked'?'Protected':
        row.status==='runtime'?'Runtime':'Read only';
      line.append(el('span','var-fixed',reason));
    }
    return line;
  }

  function showRows() {
    const count=Math.min(limit,choices.length);
    const fragment=document.createDocumentFragment();
    for(let i=list.querySelectorAll('.var-result').length;i<count;i++) {
      fragment.append(resultButton(choices[i]));
    }
    if(!count) fragment.append(el('p','var-empty',search.value || scope.value || status.value?
      'No matches. Change your filters or choose New variable.':'No variables yet. Choose New variable to add one.'));
    if(count<choices.length) {
      const more=button('Show more variables',null,()=>{
        more.remove();
        limit+=120;showRows();
        list.children[count]?.querySelector('button')?.focus();
      });
      more.className='var-more';
      fragment.append(more);
    }
    list.append(fragment);
  }
  function filter() {
    if(!activeIndex || !dialog.open) return;
    clearPath();
    const query=canonical(search.value.replace(/{{|}}/g,'').trim()).toLowerCase();
    const words=query.split(/\s+/);
    const target=focus?.at && canonical(focus.at.name);
    const listField=focus?.options.type==='list';
    const rank=row=>{
      const name=canonical(row.name);
      if(name===target) return -100;
      if(query && name.toLowerCase()===query) return -90;
      let rank=!managing && row.applicable===false?100:0;
      if(query && !name.toLowerCase().startsWith(query)) rank+=name.toLowerCase().includes(query)?40:80;
      if(listField && row.type==='list') rank-=10;
      if(!isLoop(row) && name.includes('.')) rank+=10;
      if(!isLoop(row) && name.includes('[')) rank+=20;
      return rank+sequence.indexOf(row.scope);
    };
    const filtered=[];
    const topLevel=managing && !query && !scope.value && !status.value;
    for(const row of activeIndex.rows) {
      if(managing && ['builtin','registered','loop'].includes(row.scope)) continue;
      if(topLevel && !/^\w+$/.test(row.name)) continue;
      // Enclosing loop variables are bound before evaluating this task's iterable.
      if(isLoop(row) && !row.enclosingLoop && focus?.options.kind==='extras' &&
         ['loop','with_items'].includes(focus.options.key)) continue;
      if((!others.checked && row.applicable===false) || (scope.value && row.scope!==scope.value) ||
         (status.value && row.status!==status.value)) continue;
      if(query) {
        const haystack=canonical(info(row)).toLowerCase();
        if(!words.every(w=>haystack.includes(w))) continue;
      }
      filtered.push({row,rank:rank(row)});
    }
    choices=filtered.sort((a,b)=>a.rank-b.rank).map(entry=>entry.row);
    $('#var-count').textContent=choices.length+(choices.length===1?' definition':' definitions');
    limit=120;
    list.replaceChildren();list.scrollTop=0;showRows();
  }
  function populate() {
    const warnings=$('#var-warnings');
    warnings.textContent=(activeIndex.warnings || []).join(' ');
    warnings.hidden=!warnings.textContent;
    $('#var-others-label').hidden=managing || !activeIndex.rows.some(row=>row.applicable===false);
    filter();
  }
  scope.add(new Option('All scopes',''));
  for(const [key,title] of Object.entries(scopes)) scope.add(new Option(title,key));
  status.add(new Option('All values',''));
  for(const [key,title] of Object.entries(states)) status.add(new Option(title,key));
  search.oninput=filter;
  scope.onchange=status.onchange=others.onchange=filter;
  $('#var-refresh').onclick=()=>{
    invalidate();
    list.replaceChildren();choices=[];
    $('#var-count').textContent='Loading…';
    refresh();
  };
  search.onkeydown=e=>{
    if(!choices.length) return;
    if(e.key==='ArrowDown' || e.key==='Enter') {
      e.preventDefault();
      const first=list.querySelector('.var-result:enabled');
      if(e.key==='Enter') first?.click();
      else first?.focus();
    }
  };
  list.onkeydown=e=>{
    if(e.key!=='ArrowDown' && e.key!=='ArrowUp') return;
    e.preventDefault();
    const current=e.target.closest('.var-item') || e.target;
    const direction=e.key==='ArrowDown'?'nextElementSibling':'previousElementSibling';
    let next=current[direction];
    while(next?.querySelector('.var-result:disabled')) next=next[direction];
    if(next) (next.querySelector('.var-result') || next).focus();
    else if(e.key==='ArrowUp') search.focus();
  };
  const form=$('#var-value-editor'), type=$('#var-edit-type'), field=$('#var-edit-value');
  const flag=$('#var-edit-bool'), error=$('#var-edit-error'), saveFile=$('#var-save-file');
  let editing=null, saving=false;
  function valueType(value) {
    if(value===null) return 'null';
    if(Array.isArray(value)) return 'list';
    if(typeof value==='object') return 'mapping';
    if(typeof value==='string') {
      const parts=referenceView.parse(value.trim());
      if(parts.parts.length===1 && parts.parts[0].start===0 && parts.parts[0].end===parts.text.length) return 'expression';
    }
    return typeof value;
  }
  function showEditorType() {
    const kind=type.value;
    const value=editing.row.edit.value;
    const original=valueType(value);
    const same=kind===original;
    error.hidden=true;
    flag.hidden=kind!=='boolean';
    field.hidden=['null','boolean'].includes(kind);
    $('#var-edit-label').hidden=kind==='null';
    $('#var-edit-label').htmlFor=kind==='boolean'?flag.id:field.id;
    $('#var-edit-label').textContent=kind==='expression'?'Variable name or expression':'Value';
    const complex=kind==='mapping' || kind==='list';
    field.rows=complex?9:kind==='number'?1:3;
    field.classList.toggle('code-value',complex || kind==='expression');
    const hint={
      string:'Enter a fixed text value. Leave it blank for an empty string.',
      expression:'Enter the expression directly. To use a fixed value instead, choose Text.',
      number:'Enter a number. Zero is a valid value.',
      boolean:'Choose true or false.',
      null:'This sets the value to null and keeps the variable defined.',
      list:'Enter a JSON array. To edit a single entry, choose it in the variable list.',
      mapping:'Enter a JSON object. To edit a single entry, choose it in the variable list.'
    };
    $('#var-edit-help').textContent=hint[kind];
    const draft=editing.inputs.get(kind);
    flag.value=draft??(value===true?'true':'false');
    const initial=complex?JSON.stringify(same?value:kind==='list'?[]:{},null,2):
      same?String(value):'';
    referenceView.set(field,draft??(kind==='expression'?referenceView.plain(initial).trim():initial));
    editing.kind=kind;
  }
  type.onchange=()=>{
    const last=editing.kind;
    editing.inputs.set(last,last==='boolean'?flag.value:referenceView.raw(field));
    showEditorType();
  };
  function editDefinition(row,trigger) {
    if(!row.edit || saving) return;
    editing={row,trigger,inputs:new Map()};
    const file=row.edit.kind==='file';
    $('#var-title').textContent='Edit variable value';
    $('#var-new').hidden=true;
    $('#var-edit-name').textContent=row.name;
    $('#var-edit-source').textContent=[scopeName(row),owner(row),sourceName(row)].filter(Boolean).join(' · ');
    const effect=$('#var-edit-effect');
    effect.textContent=file?
      'Apply updates the file draft for all uses of this definition. Save file writes '+row.source+
        (projectUI.hasVariableDraft(row.source)?', including its other unsaved changes.':'.'):
      'Apply updates the '+row.edit.kind+' definition for all its uses. Save the playbook to write '+row.source+'.';
    saveFile.hidden=!file;
    type.value=valueType(row.edit.value);
    form.hidden=false;
    dialog.classList.add('editing-value');
    showEditorType();
    (field.hidden?flag.hidden?type:flag:field).focus();
  }
  function exitEdit() {
    if(!editing) return;
    const trigger=editing.trigger;
    editing=null;
    form.hidden=true;
    referenceView.set(field,'');
    dialog.classList.remove('editing-value');
    $('#var-new').hidden=false;
    $('#var-title').textContent=managing?'Manage variables':'Choose a variable';
    if(dialog.open) (trigger.isConnected?trigger:search).focus();
  }
  function readValue(kind,source,booleanValue,old) {
    const text=source.trim();
    switch(kind) {
      case 'null': return null;
      case 'boolean': return booleanValue==='true';
      case 'number': {
        if(!/^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(text) || !Number.isFinite(Number(text)))
          throw Error('Enter a valid number.');
        return Number(text);
      }
      case 'expression': {
        const name=referenceView.plain(text).trim();
        if(!name || /\{\{|\}\}|\{%|%\}/.test(name)) throw Error('Enter one variable name or expression.');
        if(valueType(old)==='expression' && referenceView.plain(old).trim()===name) return old;
        return formatted(name);
      }
      case 'list':
      case 'mapping': {
        let value;
        try {value=JSON.parse(source);} catch {throw Error('Check the JSON syntax and try again.');}
        if(valueType(value)!==kind) throw Error(kind==='list'?'Enter a JSON array.':'Enter a JSON object.');
        return value;
      }
      default:return source;
    }
  }
  function editLocal(edit,value) {
    const location=edit.owner && playbookLocation(edit).owner;
    const owner=edit.kind==='play'?(location?.play || current()):(location?.task || task());
    const target=edit.kind==='play'?owner:owner.extras;
    if(edit.kind==='task' && invalid.get(owner)?.has('extras-vars'))
      throw Error('Correct the task variables field before editing a definition.');
    const vars=structuredClone(target.vars);
    projectUI.replaceVariable(vars,edit,value);
    track();
    target.vars=vars;
    if(edit.kind==='task' && owner===task()) {
      const area=$('#extras-vars');
      if(area) {
        referenceView.set(area,JSON.stringify(vars,null,2));
        if(focus?.input===area) {
          focus=fieldTarget(area,focus.options);
          mode.value=focus.replace?'replace':'insert';
        }
      }
    }
    renderDeps();
    annotateOrder();
  }
  async function commitDefinition(save) {
    if(!editing || saving) return;
    const row=editing.row, edit=row.edit;
    error.hidden=true;
    try {
      const value=readValue(type.value,referenceView.raw(field),flag.value,edit.value);
      saving=true;form.inert=true;
      dialog.querySelector('[data-close]').disabled=true;
      if(edit.kind==='file') await projectUI.editVariableFile(row.source,edit,value,save);
      else if(JSON.stringify(edit.value)!==JSON.stringify(value)) editLocal(edit,value);
      invalidate();
      // Keep the edited definition in view even after a value-based search.
      search.value=row.name;status.value='';
      await refresh();
      exitEdit();
      feedback.textContent=save?'Saved '+row.source:
        (edit.kind==='file'?'File draft updated':'Playbook draft updated')+' · '+row.source;
      feedback.hidden=false;
    } catch(err) {
      error.textContent=err.message;
      error.hidden=false;
    } finally {
      saving=false;form.inert=false;
      dialog.querySelector('[data-close]').disabled=false;
    }
  }
  form.onsubmit=e=>{e.preventDefault();commitDefinition(false);};
  saveFile.onclick=()=>commitDefinition(true);
  $('#var-edit-cancel').onclick=exitEdit;
  dialog.oncancel=e=>{
    if(editing) {
      e.preventDefault();
      if(!saving) exitEdit();
    }
  };
  dialog.onclose=()=>{
    // A close event from the previous field can arrive after the next picker opens.
    if(dialog.open) return;
    const wasManaging=managing;
    clearPath();exitEdit();focus=null;managing=false;choices=[];list.replaceChildren();
    if(wasManaging) {
      activeIndex=null;
      refresh();
    }
  };
  return {invalidate,refresh,bind,manage,readValue,playbookOwners};
})();
