'use strict';

// A range of tasks becomes one dynamic include, evaluated once per matching item.
const loopModel=(()=>{
  const identifier=/^[A-Za-z_][A-Za-z_0-9]*$/;
  const reserved=new Set('False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield'.split(' '));
  const isReservedName=name=>reserved.has(name);
  const validVariableName=name=>typeof name==='string' && identifier.test(name) && !isReservedName(name);
  const hasLoop=task=>task?.extras?.loop!=null || task?.extras?.with_items!=null;
  const alias=task=>task?.extras?.loop_control?.loop_var || 'item';
  const loopKey=task=>task?.extras?.with_items!=null?'with_items':'loop';
  const immovable=task=>task.readonly || task.movable===false;
  function parseItems(source,text) {
    const value=text.trim();
    if(source==='variable') {
      const expression=value.replace(/^\{\{\s*([\s\S]*?)\s*\}\}$/,'$1').trim();
      if(!expression || /\{\{|\}\}|\{%|%\}/.test(expression)) throw Error('Choose a list variable or enter one expression.');
      return '{{ '+expression+' }}';
    }
    if(!value) throw Error('Enter at least one item or choose a list variable.');
    if(value.startsWith('[') || value.startsWith('{')) {
      let list;
      try {list=JSON.parse(value);} catch {throw Error('Check the JSON array. Use double quotes around text and keys.');}
      if(!Array.isArray(list)) throw Error('Use an array of objects enclosed in square brackets.');
      return list;
    }
    return value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
  }
  function parseWhen(source) {
    const lines=source.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
    if(lines.some(s=>/\{\{|\}\}|\{%|%\}/.test(s))) throw Error('Enter conditions without template braces.');
    return lines.length>1?lines:lines[0];
  }
  function settings(task,items,name,when) {
    if(!validVariableName(name)) throw Error('Use a valid item name, e.g. device or site_name.');
    if(typeof items==='string' && items.slice(2,-2).trim()===name)
      throw Error('Give the current item a different name from the list variable.');
    const extra={...task?.extras};
    const control={...extra.loop_control};
    if(control.index_var===name) throw Error('Choose an item name different from the loop index.');
    if(name!=='item' || control.loop_var!=null) control.loop_var=name;
    if(Object.keys(control).length) extra.loop_control=control;
    extra[loopKey(task)]=items;
    if(when===undefined) delete extra.when;
    else extra.when=when;
    return extra;
  }
  function canGroup(list) {
    if(list.some(t=>t.children || immovable(t))) throw Error('Select consecutive editable tasks without existing groups or YAML anchors.');
    if(list.some(t=>/^(?:ansible\.(?:builtin|legacy)\.)?meta$/.test(t.module)))
      throw Error('Keep Ansible meta actions outside the loop.');
  }
  function newFile() {return 'tasks/studio-loop-'+crypto.randomUUID()+'.yml';}
  function group(list,name,extras) {
    canGroup(list);
    const children=list.map(t=>{
      const {id,...copy}=t;
      if(id!=null) copy.fromTask=id;
      return copy;
    });
    return {name,module:'ansible.builtin.include_tasks',args:{file:newFile()},extras,children,childText:null};
  }
  function ungroup(parent) {
    if(parent.children.some(immovable)) throw Error('Keep tasks using YAML anchors or advanced constructs in their original file.');
    return parent.children.map(t=>{
      const {id,fromTask,...copy}=t;
      if(fromTask!=null) copy.id=fromTask;
      else if(parent.id!=null && id!=null) {
        copy.fromGroup=parent.id;copy.fromChild=id;
      }
      return copy;
    });
  }
  function resetCopy(copy) {
    delete copy.id;
    delete copy.fromTask;
    delete copy.fromGroup;
    delete copy.fromChild;
    if(copy.children) {
      copy.args.file=newFile();
      copy.childText=null;
      copy.children.forEach(resetCopy);
    }
  }
  function problem(item,parent) {
    if(item.children && !item.children.length) return 'Add at least one task to the loop.';
    if(item.children && !hasLoop(item)) return 'Choose a list for the loop.';
    if(parent && hasLoop(item) && alias(item)===alias(parent))
      return 'Use different item names for the inner and outer loops.';
    if(item.extras?.loop!=null && Object.keys(item.extras).some(k=>k.startsWith('with_')))
      return 'Choose either loop or a with_ lookup for this task.';
    return '';
  }
  return {hasLoop,alias,loopKey,immovable,parseItems,parseWhen,validVariableName,isReservedName,settings,canGroup,group,ungroup,resetCopy,problem};
})();
if(typeof module==='object' && module.exports) module.exports=loopModel;


const loopUI=typeof document==='undefined'?null:(()=>{
  const dialog=$('#loop-dialog'), first=$('#loop-first'), last=$('#loop-last');
  const mode=$('#loop-source'), variable=$('#loop-variable'), values=$('#loop-values');
  const alias=$('#loop-alias'), when=$('#loop-when'), name=$('#loop-name');
  const error=$('#loop-error'), edit=$('#loop');
  let base=null, originalWhen='', lastRange='';
  const range=()=>tasks().slice(Number(first.value),Number(last.value)+1);
  function source() {return loopModel.parseItems(mode.value,mode.value==='list'?referenceView.raw(values):variable.value);}
  function showError(reason) {
    error.textContent=reason;
    error.hidden=!reason;
    if(reason) error.scrollIntoView({block:'nearest'});
  }
  function changeSource() {
    $('#loop-list-box').hidden=mode.value!=='list';
    $('#loop-variable-box').hidden=mode.value!=='variable';
    showError('');
    example();
  }
  function example() {
    const key=alias.value.trim() || 'item';
    when.placeholder=key+' is defined and '+key+' != "skip"';
    $('#loop-example').textContent='Use '+key+' in task fields with Variable. For objects, choose a field such as '+key+'.name.';
  }
  function allowed(item) {
    if(!item || item.readonly) return false;
    if(/^(?:ansible\.(?:builtin|legacy)\.)?(?:import_tasks|import_role|meta)$/.test(item.module)) return false;
    return !Object.keys(item.extras).some(k=>k.startsWith('with_') && k!=='with_items') &&
      (item.extras.loop_control==null || isMap(item.extras.loop_control));
  }
  function refreshRange(force=false) {
    const list=range(), single=list.length===1;
    const key=single?'single-'+first.value:'multi';
    const target=single?list[0]:null;
    const group=target?.children;
    const count=group?.length || list.length;
    const repeat=loopModel.hasLoop(target);
    $('#loop-count').textContent=group || !single?
      'Run '+count+' tasks in order for each matching item. Save writes the playbook and a task file in tasks/.':
      'Repeat the selected task once per matching item. Choose a wider range to repeat several tasks together.';
    $('#loop-name-box').hidden=single && !group;
    $('#loop-title').textContent=repeat?'Edit loop':'Repeat tasks';
    $('#loop-remove').hidden=!repeat && !group;
    const removal=$('#loop-removal-note');
    removal.hidden=!repeat && !group;
    removal.textContent=group?
      'Ungrouping removes the group condition and leaves the saved task file in place. Review item references before running the play.':
      'Removing the loop keeps the task condition. Update any item references before running the play.';
    $('#loop-remove').textContent=group?'Ungroup tasks':'Remove loop';
    if(force || lastRange!==key) {
      const reset=force || repeat || loopModel.hasLoop(base);
      const resetCondition=reset || base?.extras.when!=null || target?.extras.when!=null;
      base=target;
      if(reset) {
        const input=target?.extras?.[loopModel.loopKey(target)];
        mode.value=Array.isArray(input)?'list':'variable';
        referenceView.set(variable,typeof input==='string'?referenceView.plain(input):'');
        referenceView.set(values,Array.isArray(input)?JSON.stringify(input,null,2):'');
        alias.value=repeat?loopModel.alias(target):activeGroup() && loopModel.alias(activeGroup())==='item'?'entry':'item';
      }
      if(resetCondition) {
        const condition=target?.extras?.when;
        const text=Array.isArray(condition)?condition.join('\n'):String(condition??'');
        originalWhen=referenceView.plain(text);
        referenceView.set(when,originalWhen);
      }
      if(force || group) name.value=group?target.name:'Repeat tasks';
      lastRange=key;
    }
    changeSource();
  }
  function open() {
    if(!allowed(task())) return;
    first.replaceChildren();last.replaceChildren();
    tasks().forEach((t,index)=>{
      const label=(index+1)+'. '+(referenceView.plain(t.name) || title(t.module));
      first.add(new Option(label,index));last.add(new Option(label,index));
    });
    first.value=last.value=String(selected);
    first.disabled=last.disabled=!!task().children || !!activeGroup() || tasks().length===1;
    $('#loop-range').hidden=!!task().children;
    refreshRange(true);
    dialog.showModal();
    dialog.scrollTop=0;
  }
  first.onchange=()=>{
    if(+last.value<+first.value) last.value=first.value;
    refreshRange();
  };
  last.onchange=()=>{
    if(+first.value>+last.value) first.value=last.value;
    refreshRange();
  };
  variablePicker.bind($('#loop-variable-row'),variable,{label:'List variable',kind:'extras',key:'loop',expression:true,type:'list'});
  variablePicker.bind($('#loop-when-row'),when,{label:'Condition',kind:'extras',key:'when',expression:true,type:'str'});
  mode.onchange=changeSource;
  alias.oninput=example;
  edit.onclick=open;
  function finish(index) {
    selected=index;
    dialog.close();
    variablePicker.invalidate();
    render();
    $('#steps .chosen')?.scrollIntoView({block:'nearest'});
  }
  $('#loop-apply').onclick=async()=>{
    try {
      const list=range(), start=+first.value;
      if(list.some(t=>invalid.get(t)?.size)) throw Error('Correct the highlighted task fields first.');
      if(base && !allowed(base)) throw Error('Choose a task that supports an Ansible loop.');
      const condition=when.value===originalWhen?base?.extras.when:loopModel.parseWhen(when.value);
      const extras=loopModel.settings(base,source(),alias.value.trim(),condition);
      const children=base?.children || (!base?list:[]);
      const label=name.value.trim() || 'Repeat tasks';
      const changed=base?{...base,extras}:loopModel.group(list,label,extras);
      const reason=loopModel.problem(changed,activeGroup()) ||
        children.map(child=>loopModel.problem(child,changed)).find(Boolean);
      if(reason) throw Error(reason);
      if(changed.children) changed.name=label;
      if(base && loopModel.hasLoop(base) && loopModel.alias(base)!==loopModel.alias(changed)) {
        const rename={old:[loopModel.alias(base)],new:[loopModel.alias(changed)]};
        const action=await renameUI.inTask('loop',[rename],changed,start);
        if(action==='cancel') return;
        if(action==='saved') {dialog.close();return;}
      }
      track();
      tasks().splice(start,list.length,changed);
      finish(start);
    } catch(err) {showError(err.message);}
  };
  $('#loop-remove').onclick=()=>{
    try {
      const start=+first.value;
      if(!base) return;
      if(base.children) {
        const children=loopModel.ungroup(base);
        track();
        tasks().splice(start,1,...children);
      } else {
        track();
        delete base.extras[loopModel.loopKey(base)];
        delete base.extras.loop_control;
      }
      finish(Math.min(start,tasks().length-1));
    } catch(err) {showError(err.message);}
  };
  dialog.onclose=()=>{
    if(dialog.open) return;
    base=null;lastRange='';
    variablePicker.refresh();
  };


  function enter() {
    groupIndex=selected;
    selected=tasks().length?0:-1;
    navigate();
  }
  function navigate() {
    editKey=null;
    variablePicker.invalidate();

    render();
    $('#scroll').scrollTop=0;
    $('#steps .chosen')?.scrollIntoView({block:'nearest'});
  }
  $('#leave-loop').onclick=()=>{
    selected=groupIndex;groupIndex=-1;
    navigate();
  };
  function summary(item) {
    const source=item.extras[loopModel.loopKey(item)];
    const list=Array.isArray(source)?source.length+(source.length===1?' item':' items'):referenceView.plain(source);
    const conditions=[item.extras.when].flat().filter(v=>v!=null);
    const show=item.extras.no_log?'Protected list':list;
    return 'For each '+loopModel.alias(item)+' in '+show+
      (!conditions.length?'':item.extras.no_log?' · Conditional':' · When '+referenceView.plain(conditions.join(' and ')));
  }
  function sync() {
    edit.disabled=!allowed(task());
    edit.title=edit.disabled?'Select an editable task that supports loops':'Repeat one or more tasks with conditions';
    $('#loop-trail').hidden=!activeGroup();
    $('#leave-loop').textContent=doc?.kind==='tasks'?'← Back to task file':'← Back to play';
    if(activeGroup()) $('#loop-trail-name').textContent=summary(activeGroup());
  }
  function decorate(item,card,body) {
    body.querySelector('.loop-hint')?.remove();
    body.querySelector('.loop-children')?.remove();
    if(!loopModel.hasLoop(item) && !item.children) return;
    const hint=el('span','loop-hint',summary(item));
    hint.prepend(icon('refresh'));
    hint.title=hint.textContent;
    body.append(hint);
    if(item.children) {
      card.classList.add('loop-group');
      const list=el('ol','loop-children');
      for(const child of item.children) list.append(el('li','',referenceView.plain(child.name) || title(child.module)));
      body.append(list);
    }
  }
  function inspector(item,panel) {
    const box=el('div','loop-controls');
    const change=button('Edit loop',null,open);
    change.prepend(icon('refresh'));
    box.append(change);
    if(item.children) {
      const go=button('Edit tasks ('+item.children.length+')',null,enter);
      go.id='open-loop';go.className='primary';go.append(icon('next'));
      box.append(go);
    }
    panel.append(box);
    if(item.children) {
      panel.append(el('p','loop-description',summary(item)),
        el('small','help','This group runs its tasks in order for each matching item. Studio saves the included tasks in '+item.args.file+'.'));
      const extra=el('details','rest-section');
      const includeKeywords=Object.fromEntries(['vars','tags','run_once','no_log','register','ignore_errors'].map(key=>[key,keywords[key]]));
      extra.append(el('summary','','Task keywords'),optionFields(item,'extras',includeKeywords,['loop','loop_control','when','with_items']));
      panel.append(extra);
      variablePicker.refresh();
    }
  }
  function context(play,row) {
    const parent=activeGroup();
    let list=tasks();
    let position=row;
    if(dialog.open) {
      position=+first.value;
      const preview=base || {name:name.value,extras:{}};
      const extras={...preview.extras,loop_control:{...preview.extras.loop_control,loop_var:alias.value.trim() || 'item'}};
      try { extras.loop=source(); } catch {extras.loop=[];}
      list=list.slice();
      list[position]={...preview,extras};
    }
    const before=[...(play.pre_tasks || []),...(parent?play.tasks.slice(0,groupIndex):[])];
    const prior=before.concat(list.slice(0,position)).flatMap(t=>t.children?[t,...t.children]:[t]);
    // When the selected range starts at another task its definitions cannot be edited as the current task's.
    const focused=position===row?list[position]:{...list[position],readonly:true};
    return {play:{...play,pre_tasks:prior,tasks:[focused],outerLoop:parent,draft:dirty},selected:0};
  }
  function preview(data) {
    const selector=$('#yaml-file');
    const entries=[[path,data.text],...Object.entries(data.companions || {})];
    selector.replaceChildren(...entries.map(([key])=>new Option(key,key)));
    selector.hidden=entries.length===1;
    selector.onchange=()=>{$('#yaml').textContent=entries[selector.selectedIndex][1];};
    selector.onchange();
  }
  return {sync,decorate,inspector,context,preview,allowed};
})();
