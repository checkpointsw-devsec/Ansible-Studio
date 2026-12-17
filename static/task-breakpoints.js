'use strict';

const taskBreakpoints=(()=>{
  const storage='studio-task-breakpoints-v1:'+projectId;
  let points=[],expanded=false,pending=null,pauseFailures=false;
  try{const saved=JSON.parse(sessionStorage.getItem(storage) || '[]');if(Array.isArray(saved))points=saved;}catch{}
  function persist(){try{sessionStorage.setItem(storage,JSON.stringify(points));}catch{}}
  const address=s=>[s.path,s.line,s.column].join('|');
  async function at(path,line,trail){
    if(pendingFiles().includes(path))throw Error('Save this task before placing a breakpoint from its editor.');
    const {tasks}=await api('job-breakpoint-options');
    const exact=tasks.filter(s=>s.path===path && (trail?JSON.stringify(s.trail)===JSON.stringify(trail):s.line===line));
    if(exact.length!==1)throw Error('Choose a saved executable task. For a static import, open a task inside the imported file.');
    const s=exact[0];
    const existing=points.find(p=>address(p)===address(s));
    if(existing)pending=existing;
    else{
      pending={...s,host:'',watch:s.variables};points.push(pending);persist();
    }
    expanded=true;return workbench.openTab('Run');
  }
  function panel(container,launch,currentTab){
    const details=el('details','task-breakpoints'),heading=el('summary'),body=el('div');
    heading.textContent='Task breakpoints ('+points.length+')';details.append(heading,body);container.append(details);
    details.open=expanded;
    let tasks=null,edit=pending,selected=pending;pending=null;
    const valid=p=>tasks.some(s=>address(s)===address(p)&&s.revision===p.revision);
    function draw(){
      if(!currentTab())return;
      body.replaceChildren();heading.textContent='Task breakpoints ('+points.length+')';
      if(!tasks.length)body.append(el('p','work-muted','This project has no saved executable tasks.'));
      const list=el('div','breakpoint-list');body.append(list);
      for(const p of points){
        const row=el('div','work-toolbar breakpoint-row');list.append(row);
        const info=el('div');
        info.append(el('strong','',p.name),el('small','work-muted',p.path+' · line '+p.line+' · '+(p.host || 'All hosts')));
        if(!valid(p))info.append(el('small','work-muted','Source changed. Select the current task before launching.'));
        row.append(info,workbench.action('Edit',()=>{edit=p;selected=p;draw();}),workbench.action('Remove',()=>{
          points=points.filter(v=>v!==p);if(edit===p){edit=null;selected=null;}persist();draw();
        }));
      }
      if(tasks.length){
        const form=el('div','work-form');
        const paths=[...new Set(tasks.map(s=>s.path))],start=selected || tasks[0];
        const file=executionUI.select(form,'Breakpoint file',paths,paths.includes(start.path)?start.path:paths[0]);
        const task=executionUI.select(form,'Breakpoint task',[]),host=executionUI.input(form,'Only pause for host',edit?.host || '');
        host.placeholder='All hosts';
        const watch=executionUI.input(form,'Watch variables','');watch.placeholder='region, enabled';
        function selectLocation(preferred){
          const rows=tasks.filter(s=>s.path===file.value);
          task.replaceChildren(...rows.map(s=>new Option(s.name+' · line '+s.line,address(s))));
          let s=rows.find(v=>address(v)===address(preferred || {}) && (!preferred?.name || v.name===preferred.name));
          if(!s && preferred)s=rows.find(v=>v.path===preferred.path && v.name===preferred.name && JSON.stringify(v.trail)===JSON.stringify(preferred.trail));
          if(!s && edit && preferred){task.prepend(new Option('Choose the current task',''));task.value='';watch.value='';watch.disabled=true;return null;}
          s=s || rows[0];task.value=address(s);
          watch.value=(edit && preferred?edit.watch:s.variables).join(', ');watch.disabled=s.protected;
          return s;
        }
        let site=selectLocation(start);
        task.onchange=()=>{site=tasks.find(s=>address(s)===task.value);watch.value=(site?.variables || []).join(', ');watch.disabled=!site || site.protected;save.disabled=!site;};
        file.onchange=()=>{site=selectLocation();save.disabled=!site;};
        const save=workbench.action(edit?'Update breakpoint':'Add breakpoint',()=>{
          const names=[...new Set(watch.value.split(/[\s,]+/).filter(Boolean))];
          if(names.length>32 || names.some(n=>!/^[A-Za-z_][A-Za-z0-9_]{0,127}$/.test(n)))throw Error('Enter up to 32 simple variable names.');
          const p={...site,host:host.value.trim(),watch:site.protected?[]:names};
          if(points.some(v=>v!==edit&&address(v)===address(p)&&v.host===p.host))throw Error('This task already has a breakpoint for that host selection.');
          if(points.length>=64 && !edit)throw Error('This run supports up to 64 breakpoints.');
          if(edit)points.splice(points.indexOf(edit),1,p);else points.push(p);
          edit=null;selected=site;persist();draw();
        });
        save.disabled=!site;form.append(save);
        if(edit)form.append(workbench.action('Cancel edit',()=>{edit=null;selected=null;draw();}));
        body.append(form);
      }
      const actions=el('div','work-toolbar');
      const failure=el('input');failure.type='checkbox';failure.checked=pauseFailures;
      failure.onchange=()=>{pauseFailures=failure.checked;};
      const check=el('label');check.append(failure,document.createTextNode(' Also pause on failure'));actions.append(check);
      for(const [mode,label] of [['check','Check with breakpoints'],['run','Run with breakpoints']]){
        const go=workbench.action(label,()=>launch(mode,pauseFailures,points.map(p=>({...p}))));
        go.disabled=!points.length || !points.every(valid);actions.append(go);
      }
      body.append(actions);
    }
    let loading=false;
    async function open(){
      expanded=details.open;if(!expanded || loading)return;
      if(tasks){draw();return;}
      loading=true;body.replaceChildren(el('p','work-muted','Reading saved task locations…'));
      try{tasks=(await api('job-breakpoint-options')).tasks;if(currentTab())draw();}
      catch(error){if(currentTab())body.replaceChildren(el('p','work-muted',error.message),workbench.action('Retry',open));}
      finally{loading=false;}
    }
    details.ontoggle=open;if(expanded)open();
  }
  function result(node,entry,openSource,key,previous,paused){
    const box=el('details','work-failure breakpoint-event');box.dataset.failureKey=String(key);
    box.open=previous.get(String(key)) ?? paused;
    box.append(el('summary','','Before task · '+entry.host+' · '+(entry.protected?'Protected task':entry.task)));
    if(entry.path)box.append(workbench.row('Open recorded task',entry.path+' · line '+entry.line,openSource));
    if(entry.protected)box.append(el('p','work-muted','Variable inspection is hidden by no_log.'));
    else if(!entry.watch?.length)box.append(el('p','work-muted','No watch variables selected.'));
    else{
      const values=el('dl','breakpoint-watches');
      for(const w of entry.watch){
        const value=w.state==='protected'?'Protected':w.state==='undefined'?'Undefined at this task':JSON.stringify(w.value);
        const name=el('dt','',w.name);if(w.condition)name.append(el('small','work-muted',' · when'));
        values.append(name,el('dd','',value));
      }
      box.append(values);
    }
    node.append(box);
  }
  async function fromSource(path,line){
    if(pendingFiles().includes(path))throw Error('Save this task before placing a breakpoint from its editor.');
    const index=await workbench.refresh();
    const symbol=index.symbols.filter(s=>s.path===path && s.line<=line).sort((a,b)=>b.line-a.line || b.trail.length-a.trail.length)[0];
    if(!symbol)throw Error('Place the cursor inside a saved task.');
    return at(path,symbol.line,symbol.trail);
  }
  return {at,fromSource,panel,result};
})();