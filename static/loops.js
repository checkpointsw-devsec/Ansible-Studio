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
  // Paths are immutable task indices from the play root. Store paths in undo and tab state,
  // never object references, since a save or restore replaces the entire document.
  function* walk(list,indices=[],parents=[]) {
    for(const [index,item] of list.entries()) {
      const path=[...indices,index];
      yield {item,indices:path,parents};
      if(item.children) yield* walk(item.children,path,[...parents,item]);
    }
  }
  function ancestors(list,indices) {
    const groups=[];
    for(const index of indices) {
      const group=list?.[index];
      if(!group?.children) break;
      groups.push(group);
      list=group.children;
    }
    return groups;
  }
  function canGroup(list) {
    for(const {item} of walk(list)) {
      if(immovable(item)) throw Error('Select consecutive editable tasks without YAML anchors.');
      if(/^(?:ansible\.(?:builtin|legacy)\.)?meta$/.test(item.module))
        throw Error('Keep Ansible meta actions outside the loop.');
    }
  }
  function newFile() {return 'tasks/studio-loop-'+crypto.randomUUID()+'.yml';}

  // Keep the original YAML row as the source for comments and round-trip formatting.
  // A row can move several times before save. Only its first source matters.
  function relocate(task,source,destination) {
    const {id,fromTask,sourceFile,...copy}=task;
    const origin=fromTask==null?source:sourceFile;
    const row=fromTask??id;
    if(row!=null) {
      if(origin===destination) copy.id=row;
      else {
        copy.fromTask=row;
        if(origin) copy.sourceFile=origin;
      }
    }
    return copy;
  }
  function group(list,name,extras,source) {
    canGroup(list);
    const file=newFile();
    const children=list.map(t=>relocate(t,source,file));
    return {name,module:'ansible.builtin.include_tasks',args:{file},extras,children,childText:null};
  }
  function ungroup(parent,destination) {
    if(parent.children.some(immovable)) throw Error('Keep tasks using YAML anchors or advanced constructs in their original file.');
    return parent.children.map(t=>relocate(t,parent.args.file,destination));
  }
  function resetCopy(copy) {
    delete copy.id;
    delete copy.fromTask;
    delete copy.sourceFile;
    delete copy.fromGroup;
    delete copy.fromChild;
    if(copy.children) {
      copy.args.file=newFile();
      copy.childText=null;
      copy.children.forEach(resetCopy);
    }
  }
  function problem(item,parents=[]) {
    if(item.children && parents.length>=16) return 'Studio supports up to 16 nested loop groups.';
    if(item.children && !item.children.length) return 'Add at least one task to the loop.';
    if(item.children && !hasLoop(item)) return 'Choose a list for the loop.';
    if(hasLoop(item) && parents.some(parent=>alias(parent)===alias(item)))
      return 'Use different item names for the inner and outer loops. “'+alias(item)+'” is already in use.';
    if(item.extras?.loop!=null && Object.keys(item.extras).some(k=>k.startsWith('with_')))
      return 'Choose either loop or a with_ lookup for this task.';
    return '';
  }
  function suggestAlias(parents,children) {
    const used=new Set(parents.map(alias));
    for(const {item} of walk(children)) if(hasLoop(item)) used.add(alias(item));
    if(!used.has('item')) return 'item';
    let name='entry';
    for(let i=2;used.has(name);i++) name='entry_'+i;
    return name;
  }
  return {walk,ancestors,suggestAlias,hasLoop,alias,loopKey,immovable,parseItems,parseWhen,validVariableName,isReservedName,settings,canGroup,group,ungroup,resetCopy,problem};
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
    if(activeGroup()) {
      const names=activeGroups().map(loopModel.alias).join(' → ');
      $('#loop-count').textContent+=' Inside '+names+', use a different item name for the inner loop.';
    }
    $('#loop-name-box').hidden=single && !group;
    $('#loop-title').textContent=activeGroup()?(repeat?'Edit inner loop':'Add inner loop'):(repeat?'Edit loop':'Repeat tasks');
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
        alias.value=repeat?loopModel.alias(target):loopModel.suggestAlias(activeGroups(),list);
      }
      if(resetCondition) {
        const condition=target?.extras?.when;
        const text=Array.isArray(condition)?condition.join('\n'):String(condition??'');
        originalWhen=referenceView.plain(text);
        referenceView.set(when,originalWhen);
      }
      if(force || group || !single) name.value=group?target.name:'Repeat tasks';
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
    first.disabled=last.disabled=tasks().length===1;
    $('#loop-range').hidden=tasks().length===1;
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
      if([...loopModel.walk(list)].some(({item})=>invalid.get(item)?.size)) throw Error('Correct the highlighted task fields first.');
      if(base && !allowed(base)) throw Error('Choose a task that supports an Ansible loop.');
      const condition=when.value===originalWhen?base?.extras.when:loopModel.parseWhen(when.value);
      const extras=loopModel.settings(base,source(),alias.value.trim(),condition);
      const label=name.value.trim() || 'Repeat tasks';
      const changed=base?{...base,extras}:loopModel.group(list,label,extras,activeGroup()?.args.file);
      const enclosing=activeGroups();
      for(const {item,parents} of loopModel.walk([changed])) {
        const reason=loopModel.problem(item,[...enclosing,...parents]);
        if(reason) throw Error(reason);
      }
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
        const children=loopModel.ungroup(base,activeGroup()?.args.file);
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


  function enterAt(indices,index) {
    groupPath=indices;
    selected=index;
    editKey=null;
    variablePicker.invalidate();
    render();
    $('#scroll').scrollTop=0;
    const chosen=$('#steps .chosen');
    chosen?.scrollIntoView({block:'nearest'});
    chosen?.focus({preventScroll:true});
  }
  function goUp(level) {
    enterAt(groupPath.slice(0,level),groupPath[level]);
  }
  $('#leave-loop').onclick=()=>goUp(groupPath.length-1);

  function describe(item,protectedGroup=false) {
    const source=item.extras[loopModel.loopKey(item)];
    const hidden=protectedGroup || item.extras.no_log;
    const list=hidden?'Protected list':Array.isArray(source)?
      source.length+(source.length===1?' item':' items'):referenceView.plain(source);
    const conditions=[item.extras.when].flat().filter(v=>v!=null);
    const condition=!conditions.length?'':hidden?'Conditional':'When '+referenceView.plain(conditions.join(' and '));
    return {key:loopModel.alias(item),list,condition};
  }
  function summary(item) {
    const {key,list,condition}=describe(item,protectedContext());
    return 'For each '+key+' in '+list+(condition?' · '+condition:'');
  }

  // The three views (play, child preview and open group) share the same loop boundaries.
  function hint(item,protectedGroup) {
    const {key,list,condition}=describe(item,protectedGroup);
    const label=el('span','loop-hint');
    const text=el('span','loop-expression');
    text.append('For each ',el('code','loop-key',key),' in ',el('code','loop-list',list));
    if(condition) text.append(el('span','loop-condition',condition));
    label.append(icon('refresh'),text);
    return label;
  }
  function returnLine(item) {
    const end=el('span','loop-return','Next '+loopModel.alias(item));
    end.prepend(el('span','loop-arrow'));
    return end;
  }
  function setLevel(frame,level) {
    frame.dataset.level=level+1;
    frame.dataset.tone=['teal','violet','blue','amber'][level%4];
  }
  const protectedContext=()=>activeGroups().some(group=>group.extras.no_log);
  function sync() {
    edit.disabled=!allowed(task());
    edit.title=edit.disabled?'Select an editable task that supports loops':'Repeat one or more tasks with conditions';
    const groups=activeGroups(),group=groups.at(-1),scope=$('#loop-scope');
    scope.classList.toggle('loop-frame',!!group);
    $('#loop-trail').hidden=!group;
    const root=doc?.kind==='tasks'?'Task file':'Play';
    $('#leave-loop').textContent=groups.length>1?'← Up one loop':'← Back to '+root.toLowerCase();
    scope.querySelector(':scope > .loop-return')?.remove();
    $('#loop-trail-name').replaceChildren();
    $('#loop-ancestors')?.remove();
    if(group) {
      setLevel(scope,groups.length-1);
      if(groups.length>1) {
        const nav=el('nav','loop-ancestors');
        nav.id='loop-ancestors';
        nav.setAttribute('aria-label','Loop navigation');
        nav.append(button(root,null,()=>goUp(0)));
        groups.slice(0,-1).forEach((parent,index)=>{
          const jump=button(loopModel.alias(parent),null,()=>goUp(index+1));
          jump.title='Open '+(referenceView.plain(parent.name) || 'loop');
          nav.append(icon('next'),jump);
        });
        nav.append(icon('next'),el('strong','',loopModel.alias(group)));
        scope.before(nav);
      }
      $('#loop-trail-name').append(el('strong','',referenceView.plain(group.name) || 'Task loop'),hint(group,protectedContext()));
      scope.append(returnLine(group));
    }
  }

  function childList(item,indices,hidden) {
    const list=el('ol','loop-children');
    item.children.forEach((child,i)=>{
      const row=el('li');
      const name=referenceView.plain(child.name) || title(child.module);
      const link=button('',null,event=>{
        event.stopPropagation();
        enterAt(indices,i);
      });
      link.className='loop-child';
      link.title='Open task '+(i+1)+' · '+name;
      const label=el('span','loop-child-label');
      label.append(el('span','loop-number',String(i+1)),el('span','',name),icon('next'));
      link.append(label);
      if(child.children) {
        // Nest actual lists, never buttons, so a click opens only its own task.
        const frame=el('div','loop-frame loop-subgroup');
        setLevel(frame,indices.length);
        const heading=el('div','loop-heading');
        const openGroup=button('Edit tasks ('+child.children.length+')',null,event=>{
          event.stopPropagation();
          enterAt([...indices,i],0);
        });
        heading.append(hint(child,hidden),openGroup);
        frame.append(heading,link);
        // Keep deep playbooks usable in narrow desktop panes. Opening the group
        // shows the next levels with the same absolute nesting colors.
        if(indices.length-groupPath.length<4) {
          frame.append(childList(child,[...indices,i],hidden || child.extras.no_log));
        } else frame.append(el('small','loop-more','Open this group to see its tasks.'));
        frame.append(returnLine(child));
        row.append(frame);
      } else {
        if(loopModel.hasLoop(child)) {
          link.classList.add('loop-frame');
          setLevel(link,indices.length);
          link.prepend(hint(child,hidden));
          link.append(returnLine(child));
        }
        row.append(link);
      }
      list.append(row);
    });
    return list;
  }

  function decorate(item,card) {
    // Replace just the decoration on live keyword edits. Keep the step and its drag target intact.
    card.querySelectorAll(':scope > .loop-heading,:scope > .loop-children,:scope > .loop-return').forEach(node=>node.remove());
    const looped=loopModel.hasLoop(item) || !!item.children;
    card.classList.toggle('loop-frame',looped);
    if(!looped) return;
    const index=Number(card.dataset.index);
    const header=el('div','loop-heading');
    setLevel(card,groupPath.length);
    const hidden=protectedContext();
    header.append(hint(item,hidden));
    if(allowed(item)) {
      const change=button('Edit loop','edit',event=>{
        event.stopPropagation();
        if(selected!==index) choose(index);
        open();
      });
      change.setAttribute('aria-haspopup','dialog');
      header.append(change);
    }
    card.prepend(header);
    if(item.children) card.append(childList(item,[...groupPath,index],hidden || item.extras.no_log));
    card.append(returnLine(item));
  }
  function inspector(item,panel) {
    const box=el('div','loop-controls');
    const change=button('Edit loop',null,open);
    change.prepend(icon('refresh'));
    box.append(change);
    if(item.children) {
      const go=button('Edit tasks ('+item.children.length+')',null,()=>enterAt([...groupPath,selected],0));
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
    const groups=activeGroups();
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
    const before=[...(play.pre_tasks || [])];
    let level=play.tasks;
    groups.forEach((group,i)=>{
      before.push(...level.slice(0,groupPath[i]));
      level=group.children;
    });
    const prior=Array.from(loopModel.walk(before.concat(list.slice(0,position))),row=>row.item);
    // When the selected range starts at another task its definitions cannot be edited as the current task's.
    const focused=position===row?list[position]:{...list[position],readonly:true};
    return {play:{...play,pre_tasks:prior,tasks:[focused],outerLoops:groups,outerLoop:groups.at(-1),draft:dirty},selected:0};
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
