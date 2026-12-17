'use strict';

const effectiveUI=(()=>{
  let state={name:'',inventory:'',host:'',playbook:'',play:0,task:0,extra:{}};
  const sourceLabel=s=>s.path+' · line '+s.line;
  function callerLabel(c){
    const chain=c.location.via.map(sourceLabel);
    return c.playbook+' · play '+(c.play+1)+(chain.length?' · '+chain.join(' → '):'');
  }
  function candidates(container,result){
    for(const text of result.unknown) container.append(el('p','',text));
    for(const c of result.candidates){
      const value=c.protected?'Protected':c.unsupported?'Non-finite YAML number':c.runtime?'Value supplied at runtime':JSON.stringify(c.value);
      const label=value+' · '+c.scope+' · '+c.owner;
      const status=c.possible?(result.resolved?'Effective':'Possible value'):'Overridden';
      const detail=status+(c.path?' · '+sourceLabel(c):'');
      if(c.path) container.append(workbench.row(label,detail,()=>workbench.navigate(c.path,c.line)));
      else container.append(el('p','',label+' · '+detail));
    }
  }
  async function draw(container,currentTab) {
    if(environmentCompare.active())return environmentCompare.draw(container,currentTab);
    const data=await api('workspace-effective',{...state,drafts:await sourceDrafts.overlays()});
    if(!currentTab()) return;
    state.playbook=data.playbook;state.play=data.play;
    const form=el('div','work-form');
    function choice(label,key,values,current,reset=[]){
      const node=executionUI.select(form,label,values,String(current ?? ''));
      node.onchange=()=>{state[key]=node.value;for(const k of reset) delete state[k];workbench.openTab('Effective value');};
    }
    choice('Inventory','inventory',data.inventories,data.inventory,['host']);
    choice('Host','host',data.hosts,data.host);
    choice('Playbook','playbook',data.playbooks,data.playbook,['play','task','site','at','caller']);
    choice('Play','play',data.plays.map(p=>[String(p.index),p.name+(p.path!==data.playbook?' · '+p.path:'')]),data.play,['task','site','at','caller']);
    const tasks=data.sites.map(s=>[s.id,s.name+' · '+sourceLabel(s)+
      (s.via.length?' · via '+s.via.map(sourceLabel).join(' → '):'')]);
    if(data.missingSite) tasks.unshift(['','Select the current task']);
    choice('Task','site',tasks,data.site,['task','at','caller']);
    if(state.at && data.callers.length){
      choice('Calling context','caller',[['','Compare callers'],...data.callers.map(c=>[c.id,callerLabel(c)])],data.caller);
    }else if(data.consumer){
      form.append(workbench.action('Compare callers of this task',()=>at(data.consumer.path,data.consumer.line,data.consumer.trail)));
    }
    const suggestion=data.taskNames.length===1?data.taskNames[0]:'';
    const name=executionUI.input(form,'Variable',state.name || suggestion);name.setAttribute('list','effective-names');
    name.oninput=()=>{state.name=name.value;};
    const names=el('datalist');names.id='effective-names';for(const n of new Set([...data.taskNames,...data.names]))names.append(new Option(data.taskNames.includes(n)?n+' · used by this task':n,n));form.append(names);
    const known=executionUI.select(form,'Launch inputs',[['known','Known inputs'],['unknown','Unknown until launch']],state.launchUnknown?'unknown':'known');
    const extra=executionUI.input(form,'Launch extra vars (JSON)',state.extraText ?? JSON.stringify(state.extra));
    form.append(workbench.action('Explain value',()=>{state.name=name.value;state.launchUnknown=known.value==='unknown';state.extra=JSON.parse(extra.value || '{}');state.extraText=extra.value;return workbench.openTab('Effective value');}));
    const compare=workbench.action('Compare environments',()=>{
      const inputs=JSON.parse(extra.value || '{}');
      if(!inputs || Array.isArray(inputs) || typeof inputs!=='object')throw Error('Launch extra vars must be a JSON object.');
      state.name=name.value;state.extra=inputs;state.extraText=extra.value;state.launchUnknown=known.value==='unknown';
      return environmentCompare.open(data,state.name,state.extraText,state.launchUnknown);
    });
    compare.disabled=!data.consumer;compare.dataset.compareEnvironments='true';form.append(compare);
    container.append(form);
    if(data.truncated) container.append(el('p','','Task expansion reached its limit. Open a narrower entry playbook to inspect later tasks.'));
    if(!data.hosts.length){container.append(el('p','','Choose a static inventory containing hosts.'));return;}
    if(data.consumer) {
      const s=data.consumer;
      container.append(workbench.row(s.name,sourceLabel(s),()=>workbench.navigate(s.path,s.line)));
      for(const guard of s.guards) container.append(el('p','work-muted',guard));
    }
    if(!state.name) return;
    container.append(el('h3','',data.resolved?'Effective value for '+data.host:'Runtime context required'));
    if(data.agreement) container.append(el('p','',data.agreement));
    candidates(container,data);
    for(const result of data.alternatives || []){
      container.append(el('h4','',callerLabel(result)));
      candidates(container,result);
    }
  }
  function at(path,line,trail) {
    environmentCompare.reset();state.at={path,line,trail};delete state.caller;
    return workbench.openTab('Effective value');
  }
  workbench.register('Effective value',draw);
  return {at,open:name=>{environmentCompare.reset();state.name=name;return workbench.openTab('Effective value');}};
})();
