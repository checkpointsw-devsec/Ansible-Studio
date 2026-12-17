'use strict';

const environmentCompare=(()=>{
  let model=null, restoreFocus='';
  const labels={left:'Baseline',right:'Comparison'};
  function open(data,name,extraText,unknown){
    if(!name.trim())throw Error('Enter the variable to compare.');
    if(!data.consumer)throw Error('Select the task where this variable is read.');
    const {path,line,trail,name:taskName}=data.consumer;
    const caller=data.caller || JSON.stringify([data.playbook,data.play,data.site]);
    const baseline={inventory:data.inventory,host:data.host,caller,extraText,launchUnknown:unknown};
    const other=data.inventories.find(p=>p!==data.inventory) || data.inventory;
    restoreFocus='Variable to compare';
    model={at:{path,line,trail,name:taskName},name:name.trim(),left:baseline,right:{...baseline,inventory:other,host:'',preferredHost:data.host}};
    return workbench.openTab('Effective value');
  }
  function options(side){
    let extra;
    try{extra=JSON.parse(model[side].extraText || '{}');}
    catch{throw Error(labels[side]+' launch extra vars must be valid JSON.');}
    if(!extra || Array.isArray(extra) || typeof extra!=='object')throw Error(labels[side]+' launch extra vars must be a JSON object.');
    const {inventory,host,preferredHost,caller,launchUnknown}=model[side];
    return {inventory,host,preferredHost,caller,launchUnknown,extraText:model[side].extraText};
  }
  function callerLabel(c){
    const chain=c.location.via.map(h=>h.path+' · '+h.line);
    return c.playbook+' · play '+(c.play+1)+(chain.length?' · via '+chain.join(' → '):'');
  }
  function origin(parent,c){
    const label=c.scope+' · '+c.owner;
    if(c.path)parent.append(workbench.row(label,c.path+' · line '+c.line,()=>workbench.navigate(c.path,c.line)));
    else parent.append(el('p','work-muted',label));
  }
  function result(parent,view){
    const {winner}=view;
    if(winner){
      const {type,text,truncated}=view.display, value=el('pre','environment-value',text);
      value.dataset.effectiveValue=type;
      parent.append(el('h4','','Effective value · '+type),value);
      if(truncated)parent.append(el('p','work-muted','Showing the first 12,000 characters. Open the definition for the full value.'));
      origin(parent,winner);
    }else{
      parent.append(el('h4','','Value undetermined'));
      for(const reason of view.unknown)parent.append(el('p','work-muted',reason));
    }
    const others=winner?view.candidates.slice(1):view.candidates;
    for(const guard of view.consumer?.guards || [])parent.append(el('p','work-muted',guard));
    if(!others.length)return;
    const details=el('details');details.append(el('summary','',(winner?'Overridden definitions':'Candidate definitions')+' ('+others.length+')'));
    for(const c of others){
      const item=el('div','environment-candidate');origin(item,c);
      const value=c.protected?'Protected':c.unsupported?'Non-finite YAML number':c.runtime?'Value supplied at runtime':c.preview;
      item.append(el('pre','environment-value',(c.possible && !winner?'Possible · ':'')+value));
      if(c.truncated)item.append(el('p','work-muted','Showing the first 2,000 characters.'));
      details.append(item);
    }
    parent.append(details);
  }
  function changedFields(parent,fields){
    if(!fields.rows.length)return;
    const details=el('details','environment-fields');
    details.append(el('summary','','Changed fields ('+fields.rows.length+(fields.truncated?'+':'')+')'));
    for(const row of fields.rows){
      const path=row.path.map((part,i)=>typeof part==='number'?'['+part+']':/^[A-Za-z_][A-Za-z0-9_]*$/.test(part)?(i?'.':'')+part:'['+JSON.stringify(part)+']').join('');
      const box=el('div','environment-field');box.append(el('code','',path));
      for(const side of ['left','right']){
        const value=row[side];box.append(el('span','work-muted',labels[side]+' · '+value.type),el('pre','environment-value',value.text));
      }
      details.append(box);
    }
    if(fields.truncated)details.append(el('p','work-muted','Showing the first '+fields.rows.length+' fields. Open either definition to inspect the full value.'));
    parent.append(details);
  }
  async function draw(parent,currentTab){
    const current=model, {at}=current;
    const top=el('div','work-toolbar');
    const back=workbench.action('Back to single environment',async()=>{
      model=null;await workbench.openTab('Effective value');document.querySelector('[data-compare-environments]')?.focus();
    });
    top.classList.add('environment-heading');top.append(el('h3','','Compare environments'),back);parent.append(top);
    const location=workbench.row(at.name,at.path+' · line '+at.line,()=>workbench.navigate(current.at.path,current.at.line));
    parent.append(location);
    const form=el('form','work-form');
    const variable=executionUI.input(form,'Variable to compare',current.name);
    const list=el('datalist');list.id='environment-names';variable.setAttribute('list',list.id);form.append(list);
    const compare=el('button','','Compare values');compare.type='submit';form.append(compare);parent.append(form);
    const summary=el('p','environment-summary','Comparing environments…');summary.setAttribute('role','status');parent.append(summary);
    const outline=el('div');parent.append(outline);
    const columns=el('div','environment-columns');parent.append(columns);
    let response=current.last;
    function dirty(){
      const message='Inputs changed. Compare values to update the results.';
      if(summary.textContent!==message)summary.textContent=message;
      for(const output of columns.querySelectorAll('.environment-result'))output.hidden=true;
      outline.replaceChildren();
    }
    variable.oninput=()=>{current.name=variable.value;dirty();};
    function refresh(focus=''){
      try{
        options('left');options('right');
        if(!current.name.trim())throw Error('Enter the variable to compare.');
      }catch(error){workbench.message(error.message);return;}
      restoreFocus=focus;return workbench.openTab('Effective value');
    }
    form.onsubmit=event=>{event.preventDefault();refresh('Variable to compare');};
    function show(){
      const choices=response || {left:{inventories:[],hosts:[],callers:[],names:[],taskNames:[]},right:{inventories:[],hosts:[],callers:[],names:[],taskNames:[]}};
      columns.replaceChildren();
      const taskNames=new Set([...choices.left.taskNames,...choices.right.taskNames]);
      const names=new Set([...taskNames,...[...choices.left.names,...choices.right.names].sort()]);
      list.replaceChildren(...[...names].map(n=>new Option(taskNames.has(n)?n+' · used by this task':n,n)));
      for(const side of ['left','right']){
        const entry=current[side], view=choices[side], title=labels[side], section=el('section','environment-card');
        section.setAttribute('aria-label',title+' environment');section.append(el('h4','',title+' environment'));columns.append(section);
        const controls=el('div','environment-controls');section.append(controls);
        const advanced=el('details','environment-settings'), extraControls=el('div','environment-controls');
        advanced.open=!!entry.advanced;advanced.ontoggle=()=>{entry.advanced=advanced.open;};
        advanced.append(el('summary','','Calling context and launch inputs'),extraControls);
        function caption(node,label){node.parentElement.firstChild.nodeValue=label;return node;}
        function choice(label,key,values,selected,onchange,into=controls){
          const full=title+' '+label,node=caption(executionUI.select(into,full,values,selected),label[0].toUpperCase()+label.slice(1));
          node.onchange=()=>{entry[key]=node.value;onchange?.();dirty();refresh(full);};return node;
        }
        const invs=view.inventories.includes(entry.inventory)?view.inventories:[...(entry.inventory?[[entry.inventory,entry.inventory+' (unavailable)']]:[]),...view.inventories];
        choice('inventory','inventory',invs,entry.inventory,()=>{entry.preferredHost=entry.host;entry.host='';});
        const hosts=[...view.hosts];if(entry.host && !hosts.includes(entry.host))hosts.unshift([entry.host,entry.host+' (unavailable)']);
        choice('host','host',hosts,entry.host || view.host);
        if(view.callers.length || entry.caller){
          const callers=view.callers.map(c=>[c.id,callerLabel(c)]);
          if(!callers.some(([id])=>id===entry.caller))callers.unshift(['','Choose a calling context']);
          choice('calling context','caller',callers,entry.caller,null,extraControls);
        }
        const known=caption(executionUI.select(extraControls,title+' launch inputs',[['known','Known inputs'],['unknown','Unknown until launch']],entry.launchUnknown?'unknown':'known'),'Launch inputs');
        known.onchange=()=>{entry.launchUnknown=known.value==='unknown';dirty();refresh(title+' launch inputs');};
        const extra=caption(executionUI.input(extraControls,title+' launch extra vars (JSON)',entry.extraText),'Launch extra vars (JSON)');
        extra.oninput=()=>{entry.extraText=extra.value;dirty();};
        extra.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();refresh(title+' launch extra vars (JSON)');}};
        const output=el('div','environment-result');section.append(output,advanced);
        if(response) result(output,view);
      }
    }
    function focusControl(){
      if(restoreFocus){const field=[...parent.querySelectorAll('[aria-label]')].find(n=>n.getAttribute('aria-label')===restoreFocus);field?.focus();restoreFocus='';}
    }
    const requestedName=current.name.trim();
    try{
      const data=await api('workspace-effective-compare',{name:requestedName,at,left:options('left'),right:options('right'),drafts:await sourceDrafts.overlays()});
      if(!currentTab() || current!==model)return;
      response=current.last=data;
      if(data.at.line!==at.line){
        current.at=data.at;location.replaceWith(workbench.row(data.at.name,data.at.path+' · line '+data.at.line,()=>workbench.navigate(data.at.path,data.at.line)));
      }
      for(const side of ['left','right']){
        if(!current[side].host)current[side].host=data[side].host;
        if(data[side].caller)current[side].caller=data[side].caller;
        if(!current[side].caller && data[side].callers.length===1)current[side].caller=data[side].callers[0].id;
      }
      show();changedFields(outline,data.fields);focusControl();
      const values={same:'Same effective value',different:'Different effective values',unknown:'Value comparison undetermined'};
      const origins={same:'Same winning definition',different:'Different winning definitions',launch:'Both values come from launch inputs'};
      summary.textContent=values[data.values]+(origins[data.definitions]?' · '+origins[data.definitions]:'');
      if(current.name.trim()!==requestedName)dirty();
    }catch(error){
      if(!currentTab() || current!==model)return;
      show();dirty();summary.textContent=error.message;focusControl();
    }
  }
  return {open,draw,active:()=>!!model,reset:()=>{model=null;restoreFocus='';}};
})();