'use strict';

const executionUI=(()=>{
  const settings={runtime:'',playbook:'',inventory:''};
  const jobs=new Map(),filters=new Map();
  function field(form,title,node) {
    const label=el('label','',title);label.append(node);form.append(label);return node;
  }
  function select(form,title,values,selected='') {
    const node=el('select');node.setAttribute('aria-label',title);
    for(const entry of values) {
      const [value,label]=Array.isArray(entry)?entry:[entry,entry];
      node.add(new Option(label,value,false,value===selected));
    }
    return field(form,title,node);
  }
  function input(form,title,value='',type='text') {
    const node=el('input');node.type=type;node.value=value;node.setAttribute('aria-label',title);
    return field(form,title,node);
  }
  function optionsForm(container,options) {
    const form=el('div','work-form');
    const rt=select(form,'Runtime',options.runtimes.map(n=>[n,n==='wsl'?'WSL (default distribution)':'Local PATH']),settings.runtime);
    const callers=doc?.kind==='tasks'?workbench.callingBooks(path).filter(p=>options.playbooks.includes(p)):[];
    const orphan=doc?.kind==='tasks' && !callers.length;
    const choices=[...(orphan?[['','Choose an entry playbook']]:[]),...callers,...options.playbooks.filter(p=>!callers.includes(p))];
    const book=select(form,'Saved entry playbook',choices,orphan?'':callers[0] || settings.playbook || path);
    const manual=':project-inventory:';
    const choicesByPath=['','localhost,',...options.inventories];
    const selected=choicesByPath.includes(settings.inventory)?settings.inventory:manual;
    const inv=select(form,'Inventory',[['','Project configuration'],['localhost,','Localhost'],...options.inventories,
      [manual,'Enter a project inventory path…']],selected);
    const custom=input(form,'Project inventory path',selected===manual?settings.inventory:'');
    custom.placeholder='inventories/lab/hosts';custom.parentElement.hidden=inv.value!==manual;
    const edit=workbench.action('Edit inventory',async()=>{
      const inventory=values().inventory, tab=workbench.activeTab;
      await projectExplorer.openInventory(inventory,tab);
    });
    edit.classList.add('inventory-edit');form.append(edit);
    function values(requireBook=false) {
      if(requireBook===true && !book.value) throw Error('Choose a saved entry playbook.');
      custom.parentElement.hidden=inv.value!==manual;
      const inventory=inv.value===manual?custom.value.trim():inv.value;
      if(requireBook===true && inv.value===manual && !inventory) throw Error('Enter the saved inventory path relative to the project.');
      edit.disabled=!inventory || inventory==='localhost,';
      Object.assign(settings,{runtime:rt.value,playbook:book.value,inventory});return {...settings};
    }
    edit.disabled=!settings.inventory || settings.inventory==='localhost,';
    custom.addEventListener('input',()=>values());form.onchange=values;container.append(form);
    const pending=pendingFiles();
    if(pending.length) container.append(el('p','', 'Unsaved inputs · '+pending.join(', ')));
    return {form,values};
  }
  const failures=new Set(['failed','unreachable','ignored','async_failed','item_on_failed']);
  function openFailures(node){
    return new Map([...node.querySelectorAll('details[data-failure-key]')].map(d=>[d.dataset.failureKey,d.open]));
  }
  function failureResult(node,entry,openSource,key,previous=new Map(),paused=false){
    if(!failures.has(entry.outcome) && !entry.failure) return false;
    const box=el('details','work-failure');box.dataset.failureKey=String(key);
    box.open=previous.get(String(key)) ?? paused;
    const name=entry.protected?'Protected task':entry.task || 'Task';
    const outcome=entry.outcome==='item_on_failed'?'failed loop item':entry.outcome==='async_failed'?'async task failed':entry.outcome;
    box.append(el('summary','',[outcome,entry.host,name].filter(Boolean).join(' · ')));
    function fields(parent,details){
      if(details.message) parent.append(el('h4','','Module message'),el('pre','work-output',details.message));
      if(details.messageTruncated) parent.append(el('p','work-muted','Message excerpt.'));
      if(Number.isInteger(details.rc)) parent.append(el('p','work-path','Return code · '+details.rc));
      if(details.stderr) parent.append(el('h4','','Standard error'),el('pre','work-output',details.stderr));
      if(details.stderrTruncated) parent.append(el('p','work-muted','Standard error excerpt · end of output.'));
    }
    if(entry.protected) box.append(el('p','','Output hidden by no_log.'));
    else{
      const details=entry.failure || {message:entry.message!==name?entry.message:'',rc:entry.rc};fields(box,details);
      if(details.items?.length){
        box.append(el('h4','',details.failedItems+' failed loop item'+(details.failedItems===1?'':'s')));
        for(const item of details.items){const part=el('details');part.append(el('summary','','Loop item '+item.index));fields(part,item);box.append(part);}
        if(details.failedItems>details.items.length) box.append(el('p','work-muted','Showing the first '+details.items.length+' failed items.'));
      }
      if(!entry.detailId && !details.message && details.rc==null && !details.stderr && !details.items?.length) box.append(el('p','','The module supplied no failure details.'));
    }
    if(entry.path && openSource) box.append(workbench.row('Open task source',entry.path+' · line '+(entry.line || 1),openSource));
    node.append(box);return box;
  }
  function result(node,entry,previous,paused=false,openSource){
    const follow=openSource || (()=>workbench.navigate(entry.path,entry.line));
    const key=entry.eventId ?? [entry.host,entry.path,entry.line,entry.outcome,entry.task].join('|');
    if(entry.outcome==='breakpoint'){taskBreakpoints.result(node,entry,follow,key,previous,paused);return;}
    if(failureResult(node,entry,follow,key,previous,paused)) return;
    const label=[entry.outcome || 'issue',entry.host,entry.task && entry.task!==entry.message?entry.task:'',entry.message,
      entry.checkMode!=null?'check_mode = '+entry.checkMode:''].filter(Boolean).join(' · ');
    if(entry.path) node.append(workbench.row(label,entry.path+' · line '+(entry.line || 1),follow));
    else node.append(el('p','',label));
  }
  const watchedStops=new Map();
  function pauseNotice(job){
    const state=watchedStops.get(job.id);if(!state)return;
    if(job.status!=='running'){state.close?.();watchedStops.delete(job.id);return;}
    if((job.pauseId || '')===state.token)return;
    state.close?.();state.close=null;state.token=job.pauseId || '';
    if(!state.token)return;
    const label=job.pauseKind==='breakpoint'?'Run paused before a task':'Run paused on failure';
    state.close=notify(label,{label:'Inspect pause',action:async()=>{
      jobs.set('playbook',job.id);await workbench.openTab('Run');
      const control=workbench.body.querySelector('.breakpoint-event[open]>summary,.work-failure[open]>summary');
      control?.scrollIntoView({block:'center'});control?.focus();
    }});
  }
  function monitorStops(id){
    const state={token:'',close:null,errors:0};watchedStops.set(id,state);
    async function poll(){
      if(watchedStops.get(id)!==state)return;
      const showing=workbench.activeTab==='Run' && $('#workbench').open && workbench.body.querySelector('[aria-label="Run history"]')?.value===id;
      if(!showing){
        try{pauseNotice(await api('job-pause',{id}));state.errors=0;}
        catch{if(++state.errors>=4){state.close?.();watchedStops.delete(id);return;}}
      }
      if(watchedStops.get(id)===state)setTimeout(poll,1600);
    }
    setTimeout(poll,1200);
  }
  function historyLabel(job) {
    return [job.kind==='targets'?'Target preview':'Playbook',job.status,job.inventory?.label,job.id.slice(0,8)].filter(Boolean).join(' · ');
  }
  async function watch(container,currentTab,id) {
    if(!currentTab()) return;
    try {
      const job=await api('job-status',{id});pauseNotice(job);
      if(!currentTab()) return;
      const selected=container.parentElement?.querySelector('[aria-label="Run history"]')?.selectedOptions[0];
      if(selected?.value===id) selected.textContent=historyLabel(job);
      const previous=openFailures(container);
      container.replaceChildren(el('h3','',job.kind+' · '+(job.pauseId?(job.pauseKind==='breakpoint'?'paused before task':'paused on failure'):job.status)));
      if(job.inventory){
        const inventory=el('p','work-path','Inventory · '+job.inventory.label+(job.inventory.format?' ('+job.inventory.format+')':''));
        inventory.dataset.jobInventory=job.inventory.path;container.append(inventory);
      }
      const follow=entry=>job.kind==='playbook'?runSource.open(id,entry):workbench.navigate(entry.path,entry.line);
      if(job.kind==='playbook')container.append(workbench.action('Compare with AWX job',()=>awxUI.compareLocal(id)));
      if(job.sourceRecord) container.append(el('p','work-path','Recorded source · '+job.sourceRecord.entry));
      if(job.coverage){
        const coverage=job.coverage;
        container.append(el('h4','',coverage.preview?'Target preview':'Play coverage'),el('p','',coverage.message));
        if(coverage.coveredHostCount) container.append(el('p','',
          'Hosts with entry and assertion coverage · '+coverage.coveredHosts.join(', ')+
          (coverage.coveredHostCount>coverage.coveredHosts.length?' …':'')));
        for(const play of coverage.plays){
          const details=el('details'), counts=[play.hostCount+(play.hostCount===1?' matched host':' matched hosts')];
          if(!coverage.preview) counts.push(play.executed+' executed', play.skipped+' skipped');
          if(play.unreachable) counts.push(play.unreachable+' unreachable');
          details.append(el('summary','',(play.verification?'Verification · ':'')+play.name+' · '+counts.join(' · ')));
          if(play.hosts.length) details.append(el('p','',play.hosts.join(', ')+(play.hostCount>play.hosts.length?' …':'')));
          if(play.path) details.append(workbench.row('Open play',play.path+' · '+play.line,()=>follow(play)));
          container.append(details);
        }
      }
      const stopped=job.pauseId && job.pauseKind==='breakpoint' && (job.events.find(e=>e.eventId===job.pauseEventId) || job.events.findLast(e=>e.outcome==='breakpoint'));
      if(stopped)taskBreakpoints.result(container,stopped,()=>follow(stopped),stopped.eventId,previous,true);
      if(job.breakpoints?.length && job.status!=='running'){
        const summary=el('details','breakpoint-counts');summary.dataset.failureKey='breakpoint-counts';summary.open=previous.get('breakpoint-counts') || false;
        summary.append(el('summary','','Breakpoints reached · '+job.breakpoints.filter(s=>s.hits>0).length+' of '+job.breakpoints.length));
        for(const s of job.breakpoints)summary.append(el('p','work-muted',s.path+' · line '+s.line+' · '+(s.host || 'All hosts')+' · '+(s.hits?s.hits+' hit'+(s.hits===1?'':'s'):'Not reached')));
        container.append(summary);
      }
      if(job.pauseId) container.append(workbench.action(job.pauseKind==='breakpoint'?'Continue task':'Continue after failure',()=>api('job-resume',{id,pauseId:job.pauseId})));
      if(job.status==='running') container.append(workbench.action('Cancel',async()=>{await api('job-cancel',{id});}));
      let events=job.events;
      if(job.kind==='playbook'){
        const f=filters.get(id) || {host:'',outcome:''};filters.set(id,f);
        const form=el('div','work-form');
        const host=select(form,'Filter host',[['','All hosts'],...[...new Set(events.map(e=>e.host).filter(Boolean))].sort()],f.host);
        const outcome=select(form,'Filter outcome',[['','All outcomes'],...[...new Set(events.map(e=>e.outcome))].sort()],f.outcome);
        const refresh=()=>{f.host=host.value;f.outcome=outcome.value;workbench.openTab('Run');};
        host.onchange=outcome.onchange=refresh;
        if(f.host) form.append(workbench.action('Rerun entry playbook for '+f.host,()=>runSource.rerun(id,f.host,async nextId=>{
          jobs.set('playbook',nextId);await workbench.openTab('Run');
        })));
        container.append(form);events=events.filter(e=>(!f.host || e.host===f.host) && (!f.outcome || e.outcome===f.outcome));
      }
      for(const entry of events.slice(-300)){
        if(entry===stopped)continue;
        result(container,entry,previous,!!job.pauseId && entry.outcome==='failed',()=>follow(entry));
        if(entry.protected) continue;
        for(const p of entry.producers || []) if(p.path) container.append(workbench.row('Reads '+p.name,p.task+' · '+p.path+' · '+p.line,()=>follow(p)));
        if(entry.arguments){
          const details=el('details');details.open=!!job.pauseId && entry.outcome==='failed';
          details.append(el('summary','','Task arguments'),el('pre','work-output',JSON.stringify(entry.arguments,null,2)));container.append(details);
        }
      }
      if(job.status==='running') setTimeout(()=>watch(container,currentTab,id),850);
    } catch(err){if(currentTab()) workbench.message(err.message);}
  }
  async function problems(container,currentTab,scanned=null) {
    const index=scanned || await workbench.refresh();
    if(!currentTab()) return;
    container.append(el('h3','','Project problems'));
    function finding(parent,entry){
      result(parent,entry);
      if(!entry.callers?.length) return;
      const details=el('details');details.append(el('summary','','Affected callers ('+entry.callers.length+')'));
      for(const caller of entry.callers){
        details.append(workbench.row(caller.path+' · line '+caller.line,'Calling play',()=>workbench.navigate(caller.path,caller.line)));
        for(const site of caller.via) details.append(workbench.row('Include at '+site.path+' · line '+site.line,'',()=>workbench.navigate(site.path,site.line)));
        for(const source of caller.definitions || []) details.append(workbench.row('Possible definition · '+caller.suggestion,source.path+' · line '+source.line,()=>workbench.navigate(source.path,source.line)));
      }
      parent.append(details);
    }
    for(const p of index.problems) finding(container,p);
    if(!index.problems.length) container.append(el('p','','No static problems found.'));
    if(index.excluded.length) {
      const details=el('details');details.append(el('summary','','Skipped sources ('+index.excluded.length+')'));
      for(const e of index.excluded) details.append(el('p','',e.path+' · '+e.reason));
      container.append(details);
    }
    const form=el('div','work-form'),names=input(form,'Variables supplied at launch',workbench.launchNames.join(', '));
    names.placeholder='region, release_version';
    form.append(workbench.action('Apply launch variable names',async()=>{
      const updated=await workbench.setLaunchNames(names.value.split(/[\s,]+/).filter(Boolean));
      if(currentTab()){workbench.message();container.replaceChildren();await problems(container,currentTab,updated);}
    }));container.append(form);
    if(index.runtimeInputs.length){
      const details=el('details');details.append(el('summary','','Runtime inputs ('+index.runtimeInputs.length+')'));
      for(const entry of index.runtimeInputs) finding(details,entry);
      container.append(details);
    }
    const options=await api('job-options');if(!currentTab()) return;
    container.append(el('h3','','Validate saved project'));
    const controls=optionsForm(container,options),output=el('div');
    const launch=workbench.action('Run syntax check and lint',async()=>{
      const launched=await api('workspace-validate',controls.values(true));jobs.set('validation',launched.id);
      await workbench.openTab('Problems');
    });launch.disabled=!options.playbooks.length;
    container.append(launch,output);
    const history=options.jobs.filter(j=>j.kind==='validation');
    const chosen=history.find(j=>j.id===jobs.get('validation')) || history[0];
    if(chosen) await watch(output,currentTab,chosen.id);
  }
  const runSettings={limit:'',tags:'',extra:'{}'};
  async function runs(container,currentTab) {
    const options=await api('job-options');
    if(!currentTab()) return;
    const controls=optionsForm(container,options),form=controls.form;
    const limit=input(form,'Host limit',runSettings.limit),tags=input(form,'Tags',runSettings.tags);
    const extra=el('textarea');extra.rows=2;extra.value=runSettings.extra;
    extra.setAttribute('aria-label','Extra variables (JSON)');field(form,'Extra variables (JSON)',extra);
    const toolbar=el('div','work-toolbar'),output=el('div');container.append(toolbar,output);
    async function launch(mode,debug=false,breakpoints=null){
      Object.assign(runSettings,{limit:limit.value,tags:tags.value,extra:extra.value});
      const data={...controls.values(true),limit:limit.value,tags:tags.value,extra:JSON.parse(extra.value || '{}'),mode,debug};
      if(breakpoints)data.breakpoints=breakpoints;
      const next=await api('job-launch',data);jobs.set('playbook',next.id);
      if(breakpoints?.length)monitorStops(next.id);
      await workbench.openTab('Run');
    }
    for(const [mode,label] of [['targets','Preview targets'],['check','Check'],['run','Run']]){
      const b=workbench.action(label,()=>launch(mode));b.disabled=!options.playbooks.length;toolbar.append(b);
    }
    toolbar.append(workbench.action('Debug and pause on failure',()=>launch('run',true)));
    const breakpointPanel=el('div');toolbar.after(breakpointPanel);taskBreakpoints.panel(breakpointPanel,launch,currentTab);
    const previous=options.jobs.filter(j=>j.kind==='playbook' || j.kind==='targets');
    if(previous.length){
      const chosen=(previous.find(j=>j.id===jobs.get('playbook')) || previous[0]).id;
      const chooser=select(toolbar,'Run history',previous.map(j=>[j.id,historyLabel(j)]),chosen);
      chooser.onchange=()=>{jobs.set('playbook',chooser.value);workbench.openTab('Run');};
      await watch(output,currentTab,chosen);
    }
  }
  workbench.register('Problems',problems);
  workbench.register('Run',runs);
  function moved(moves){if(moves[settings.inventory])settings.inventory=moves[settings.inventory];}
  return {field,select,input,optionsForm,result,failureResult,openFailures,watch,moved,showRun:id=>{jobs.set('playbook',id);return workbench.openTab('Run');}};
})();
