'use strict';

const sourceAssist = (() => {
  const editors = new WeakMap();
  const bare = /(?:^|\s)(?:when|until|failed_when|changed_when):\s*[^#]*$/;
  const taskFields = ['name','when','register','changed_when','failed_when','until','loop','loop_control','delegate_to','become','notify','tags','vars','no_log'];
  function keyLine(text) {
    const m = /^(\s*)(-\s+)?([\w.]+)\s*:(?:\s|$)/.exec(text);
    return m && {key:m[3], indent:m[1].length + (m[2]?.length || 0), dash:!!m[2]};
  }
  function sourceModule(key){
    const direct=resolveModule(key);
    if(direct || key.includes('.'))return direct;
    const matches=modules.filter(item=>item.library!=='studio' && item.name.split('.').at(-1)===key);
    return matches.length===1?matches[0]:null;
  }
  function context(field, path) {
    const text = field.value, caret = field.selectionStart;
    const before = text.slice(0, caret), lines = before.split('\n'), line = lines.pop();
    const prefix = line.match(/[\w.]*$/)[0], rest = text.slice(caret).match(/^[\w.]*/)[0];
    const start = caret - prefix.length, end = caret + rest.length;
    const segment = before.slice(-8192);
    const expression = Math.max(segment.lastIndexOf('{{'),segment.lastIndexOf('{%'));
    const jinja = expression > Math.max(segment.lastIndexOf('}}'),segment.lastIndexOf('%}'));
    const where = {path, text, caret, start, end, prefix, word:prefix+rest, line:lines.length+1, current:line};
    const yaml = /\.ya?ml$/i.test(path);
    if((yaml && /^\s*#/.test(line)) || segment.lastIndexOf('{#')>segment.lastIndexOf('#}'))return {...where,kind:'none'};
    if(jinja){
      const inRaw=segment.match(/{%[-+]?\s*(?:raw|endraw)\s*[-+]?%}/g)?.at(-1);
      const body=segment.slice(expression+2).replace(/\\.|'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"/g,'');
      if(inRaw && !inRaw.includes('endraw') || /['"]/.test(body))return {...where,kind:'none'};
    }
    if (jinja || (yaml && bare.test(line))) {
      return {...where, kind:/\|\s*[\w.]*$/.test(line) ? 'filter' : 'variable'};
    }
    if (!/\.ya?ml$/i.test(path) || /^\s*#/.test(line)) return {...where,kind:'none'};
    const currentKey = keyLine(line);
    const isValue = currentKey && line.indexOf(':') < line.length;
    const keyPart = !isValue && /^\s*(?:-\s+)?[\w.]*$/.test(line);
    if (!isValue && !keyPart) return {...where,kind:'none'};
    let level = (line.match(/^\s*(?:-\s+)?/) || [''])[0].length;
    const parents = [];
    for (let i=lines.length-1;i>=0;i--) {
      const row = lines[i];
      if (!row.trim() || /^\s*#/.test(row)) continue;
      const match = keyLine(row);
      const indent = match?.indent ?? row.search(/\S/);
      if (indent < level) {
        level = indent;
        if (match) parents.unshift(match.key);
        if (!level) break;
      }
    }
    const position = parents.findLastIndex(key=>sourceModule(key));
    const module=position<0?'':sourceModule(parents[position]).name, short=module.split('.').at(-1);
    if(parents.some(key=>['when','until','failed_when','changed_when'].includes(key)) ||
       (short==='debug' && currentKey?.key==='var') || (short==='assert' && (currentKey?.key==='that' || parents.includes('that'))))
      return {...where,kind:'variable'};
    if (position >= 0) return {...where,kind:isValue?'choice':'option',module,
      parents:parents.slice(position+1),key:currentKey?.key,indent:level};
    if (keyPart && (parents.some(k=>['tasks','pre_tasks','post_tasks','handlers','block','rescue','always'].includes(k))
        || /(?:^|\/)(?:tasks|handlers)\//.test(path) || /^\s*-\s+/.test(line))) return {...where,kind:'module'};
    return {...where,kind:'none'};
  }
  function goto(field, line, column=1, whole=true, focus=true) {
    const lines=field.value.split('\n'), n=Math.max(0,Math.min(lines.length-1,(line || 1)-1));
    let offset=0;
    for(let i=0;i<n;i++) offset+=lines[i].length+1;
    const start=offset+Math.min(lines[n].length,Math.max(0,column-1));
    if(focus)field.focus({preventScroll:true});
    field.setSelectionRange(start,whole?offset+lines[n].length:Math.min(start+1,offset+lines[n].length));
    field.scrollTop=Math.max(0,(n-2)*(parseFloat(getComputedStyle(field).lineHeight)||20));
    field.dispatchEvent(new Event('select'));
  }
  function makeButton(text, title, action) {
    const b=el('button','',text);b.type='button';b.title=title;b.onclick=action;return b;
  }
  function attach(field, path, visit) {
    const previous=editors.get(field);
    if(previous) {previous.reset(path,visit);return;}
    const layout=sourceColors.mount(field);
    const bar=el('div','assist-tools'), panel=el('div','assist-panel'), status=el('span','assist-state');
    const id=field.id+'-assist';
    panel.id=id;panel.hidden=true;layout.shell.after(bar,panel);
    field.setAttribute('aria-autocomplete','list');field.setAttribute('aria-controls',id);
    let name=path, navigate=visit, serial=0, syntaxTurn=0, timer, autoTimer, completionRequest;
    let suggestions=false, deliberate=false, choice=0, shown=[], last=null, lastSyntax=null;
    let checking=false, pendingSyntax=null, symbolCache=null;
    function close(){
      clearTimeout(autoTimer);completionRequest?.abort();completionRequest=null;
      serial++;suggestions=false;shown=[];last=null;panel.hidden=true;panel.replaceChildren();
      field.removeAttribute('aria-activedescendant');panel.removeAttribute('role');
    }
    function note(value){status.textContent=value;}
    function showResults(items, role, empty) {
      panel.replaceChildren();panel.hidden=false;panel.setAttribute('role',role==='suggestion'?'listbox':'group');
      panel.setAttribute('aria-label',role==='suggestion'?'Source completions':'Source locations');
      if(!items.length){panel.append(el('span','assist-empty',empty));return;}
      items.forEach((row,i)=>{
        const btn=makeButton(row.label,row.detail || row.label,()=>row.run());
        btn.className='assist-item';btn.id=id+'-'+i;
        if(row.detail) btn.append(el('small','',row.detail));
        if(role==='suggestion'){btn.setAttribute('role','option');btn.tabIndex=-1;btn.onmousedown=e=>e.preventDefault();}
        panel.append(btn);
      });
    }
    function select(i) {
      if(!shown.length) return;
      choice=(i+shown.length)%shown.length;
      [...panel.children].forEach((row,n)=>{row.setAttribute('aria-selected',String(n===choice));});
      field.setAttribute('aria-activedescendant',id+'-'+choice);
      const active=panel.children[choice];if(active.offsetTop<panel.scrollTop || active.offsetTop+active.offsetHeight>panel.scrollTop+panel.clientHeight)
        panel.scrollTop=active.offsetTop;
    }
    function insert(value) {
      if(!last || field.value!==last.text || field.selectionStart!==last.caret){close();return;}
      const {start,end}=last;
      field.focus({preventScroll:true});field.setRangeText(value,start,end,'end');
      close();field.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertReplacementText',data:value}));
    }
    async function suggest(explicit){
      completionRequest?.abort();
      const request=completionRequest=new AbortController(), loc=context(field,name), turn=++serial;
      deliberate=explicit;suggestions=true;shown=[];last=loc;
      let rows=[];
      if(loc.kind==='variable' || loc.kind==='filter') {
        const projectVars=loc.kind==='variable' && loc.prefix.startsWith('vars.');
        const query=projectVars?loc.prefix.slice(5):loc.prefix, base=query.slice(0,query.lastIndexOf('.')+1);
        const before=loc.text.slice(0,loc.start), after=loc.text.slice(loc.end);
        const cache=symbolCache;
        let response;
        if(cache && !cache.response.more && cache.kind===loc.kind && cache.before===before && cache.after===after &&
           cache.base===base && query.startsWith(cache.query)){
          response=cache.response;
        }else{
          response=await api('source-symbols',{path:name,query,kind:loc.kind,line:loc.line,column:loc.current.length,
            drafts:loc.kind==='filter'?{}:await sourceDrafts.overlays()},request.signal);
          if(turn===serial)symbolCache={query,base,before,after,kind:loc.kind,response};
        }
        rows=response.items.map(item=>{
          const value=(projectVars?'vars.':'')+item.name;
          return {label:value,detail:item.count>1?item.count+' definitions':item.kind+(item.path?' · '+item.path:''),value};
        });
      } else if(loc.kind==='module'){
        rows=modules.filter(item=>item.library!=='studio').map(item=>({label:item.name,detail:item.description,value:item.name}));
        rows.push(...taskFields.map(key=>({label:key,detail:'Task keyword',value:key})));
      } else if(loc.module) {
        const detail=await getDetails(loc.module);
        let options=detail.options || {};
        for(const parent of loc.parents) options=options[parent]?.suboptions || {};
        if(loc.kind==='option') rows=Object.entries(options).map(([key,spec])=>({label:key,detail:[spec.type,spec.required?'required':'',spec.description].filter(Boolean).join(' · '),value:key}));
        else {
          const spec=options[loc.key], choices=spec?.choices || (spec?.type==='bool'?[true,false]:[]);
          rows=choices.map(v=>({label:String(v),detail:loc.key+' · '+spec.type,value:typeof v==='string' && !/^[a-zA-Z_][\w.-]*$/.test(v)?JSON.stringify(v):String(v)}));
        }
      }
      if(turn!==serial || !field.isConnected || field.value!==loc.text || field.selectionStart!==loc.caret) return;
      const query=loc.prefix.toLowerCase(), isKey=loc.kind==='module'||loc.kind==='option';
      rows=rows.filter(r=>r.label.toLowerCase().startsWith(query) || (loc.kind==='module' && r.label.split('.').at(-1).toLowerCase().startsWith(query)));
      const suffix=isKey&&!/^\s*:/.test(field.value.slice(loc.end).split('\n')[0])?': ':'';
      shown=rows.slice(0,60).map(r=>({...r,run:()=>insert(r.value+suffix)}));
      if(!explicit && !shown.length){close();return;}
      showResults(shown,'suggestion',loc.kind==='none'?'Place the cursor on a task key, module argument, or Jinja expression.':'No matching suggestions.');
      if(shown.length) select(0);
    }
    function requestSuggestions(explicit=true){
      if(explicit)field.focus({preventScroll:true});
      suggest(explicit).catch(err=>{
        if(err.name!=='AbortError' && field.isConnected && suggestions){close();note(err.message);}
      });
    }
    function goToLine(){
      close();
      const form=el('form','assist-jump'),label=el('label','','Go to line'),input=el('input');
      input.id=id+'-line';label.htmlFor=input.id;input.inputMode='numeric';
      input.value=String(field.value.slice(0,field.selectionStart).split('\n').length);
      input.title='Line number or line:column';input.required=true;
      const button=el('button','','Go');button.type='submit';form.append(label,input,button);
      panel.hidden=false;panel.append(form);input.focus();input.select();
      input.oninput=()=>input.setCustomValidity('');
      form.onsubmit=e=>{
        e.preventDefault();const match=/^(\d+)(?::(\d+))?$/.exec(input.value.trim());
        const total=field.value.split('\n').length;
        if(!match || Number(match[1])<1 || Number(match[1])>total || (match[2] && Number(match[2])<1)){
          input.setCustomValidity('Choose a line from 1 to '+total+' and an optional column.');input.reportValidity();return;
        }
        close();goto(field,Number(match[1]),Number(match[2])||1,!match[2]);
      };
      form.onkeydown=e=>{
        if(e.key==='Enter' && e.target===input){e.preventDefault();form.requestSubmit();}
        if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close();field.focus();}
      };
    }
    async function definition(){
      close();
      const loc=context(field,name), turn=serial;
      const live=()=>turn===serial && field.isConnected && field.value===loc.text;
      let rows=[];
      if(loc.kind==='variable' && loc.word){
        const result=await api('source-symbols',{path:name,query:loc.word.replace(/^vars\./,''),exact:true,line:loc.line,column:loc.current.length,drafts:await sourceDrafts.overlays()});
        rows=result.items.filter(r=>r.path).map(r=>({path:r.path,line:r.line,label:r.name,visibility:r.visibility,
          detail:r.kind+(r.label?' · '+r.label:'')+' · '+({local:'Local binding',caller:'In calling scope',runtime:'Runtime assignment',project:'Elsewhere in project'}[r.visibility] || 'Project definition')}));
        const local=rows.filter(row=>row.visibility==='local');if(local.length) rows=local;
      } else {
        const index=await workbench.refresh();
        const line=loc.text.split('\n')[loc.line-1];
        const edges=index.links.filter(e=>e.source===name && (e.line===loc.line || (e.line<loc.line && loc.line-e.line<=3 && line.includes(e.label))));
        for(const e of edges) for(const t of e.targets || (e.target?[{path:e.target,line:e.targetLine || 1}]:[])) rows.push({...t,label:e.label,detail:e.kind});
      }
      if(!live()) return;
      const go=r=>{close();return navigate(r.path,r.line);};
      if(rows.length===1 && rows[0].visibility!=='project'){await go(rows[0]);return;}
      showResults(rows.map(r=>({label:r.path+' · line '+r.line,detail:r.detail,run:()=>go(r)})),'location','No project definition found at the cursor.');
    }
    function showIssues(issues){
      close();showResults(issues.map(row=>({label:'Line '+row.line+(row.column?' · '+row.column:'')+' · '+(row.kind || 'Project'),
        detail:row.message,run:()=>goto(field,row.line,row.column || 1,false)})),'location','No problems found in this file.');
    }
    function updateStatus(result){
      lastSyntax=result;layout.diagnostics(result.issues);
      note(result.withheld?'Protected source':result.issues.length? result.issues.length+' syntax '+(result.issues.length===1?'issue':'issues'):'Syntax OK');
      status.classList.toggle('has-issues',!!result.issues.length);
      stateButton.disabled=!result.issues.length;
    }
    async function checkFile(){
      close();const turn=serial, text=field.value, path=name;
      note('Checking file…');
      const [local,index,options]=await Promise.all([api('source-syntax',{path,text}),workbench.refresh(),api('source-parameters',{path,text})]);
      if(turn!==serial || field.value!==text || name!==path || !field.isConnected) return;
      updateStatus(local);
      if(local.withheld){showResults([],'location','Diagnostics are unavailable for protected source.');return;}
      const visible=row=>row.path===name && !(local.hidden || []).some(([a,b])=>row.line>=a && row.line<=b);
      const findings=index.problems.filter(x=>visible(x) && !x.message.startsWith('Invalid YAML'));
      const runtime=index.runtimeInputs.filter(visible).map(x=>({...x,kind:'Runtime input'}));
      const issues=[...local.issues,...options.issues,...findings];
      layout.diagnostics(issues);showIssues([...issues,...runtime]);
    }
    async function checkLatest(){
      if(checking || !pendingSyntax || !field.isConnected || field.closest('[hidden]'))return;
      const {turn,text,path}=pendingSyntax;pendingSyntax=null;checking=true;
      try{
        const result=await api('source-syntax',{path,text});
        if(turn===syntaxTurn && field.isConnected && text===field.value)updateStatus(result);
      }catch(error){if(turn===syntaxTurn)note(error.message);}
      finally{checking=false;if(pendingSyntax)checkLatest();}
    }
    function schedule(){
      clearTimeout(timer);pendingSyntax=null;layout.update(name);
      const turn=++syntaxTurn, text=field.value, path=name;
      lastSyntax=null;stateButton.disabled=true;
      if(!sourceDrafts.supportsAnalysis(name)){
        note('INI inventory');
        inventoryGroups=[];
        field.value.split('\n').forEach((line,i)=>{
          const heading=/^\s*\[([^\]]+)\]\s*(?:[#;].*)?$/.exec(line);
          if(heading)inventoryGroups.push([heading[1],i+1]);
        });
        groupFilter.hidden=inventoryGroups.length<=200;
        if(groupFilter.hidden)groupFilter.value='';
        showGroups();return;
      }
      note('Checking syntax…');
      timer=setTimeout(()=>{pendingSyntax={turn,text,path};checkLatest();},450);
    }
    const breakpoint=()=>taskBreakpoints.fromSource(name,field.value.slice(0,field.selectionStart).split('\n').length).catch(error=>note(error.message));
    const breakButton=makeButton('Breakpoint','Set a task breakpoint at the cursor (F9)',breakpoint);
    const syntaxButton=makeButton('Check file','Check this draft and its project references',()=>checkFile().catch(err=>note(err.message)));
    const stateButton=makeButton('','Show syntax diagnostics',()=>{if(lastSyntax)showIssues(lastSyntax.issues);});
    stateButton.className='assist-state';
    status.setAttribute('role','status');stateButton.append(status);stateButton.disabled=true;
    let inventoryGroups=[];
    const sections=el('select');sections.setAttribute('aria-label','Go to inventory group');
    const groupFilter=el('input');groupFilter.type='search';groupFilter.placeholder='Filter inventory groups';
    groupFilter.setAttribute('aria-label',groupFilter.placeholder);groupFilter.oninput=showGroups;
    function showGroups(){
      const selected=sections.value, query=groupFilter.value.trim().toLowerCase();
      const names=query?inventoryGroups.filter(([group])=>group.toLowerCase().includes(query)):inventoryGroups;
      const label=names.length>200?'First 200 of '+names.length+' groups':names.length?'Go to inventory group…':'No matching inventory groups';
      const choices=[new Option(label,'')];
      for(const [group,line] of names.slice(0,200))choices.push(new Option(group+' · line '+line,String(line)));
      sections.replaceChildren(...choices);sections.value=selected;sections.disabled=!names.length;
    }
    sections.onchange=()=>{if(sections.value)goto(field,Number(sections.value));sections.value='';};
    bar.append(makeButton('Suggest','Show completions (Ctrl+Space)',()=>requestSuggestions()),
      makeButton('Definition','Go to definition (F12)',()=>definition().catch(err=>note(err.message))),
      syntaxButton,breakButton,makeButton('Go to line','Go to a line or column (Ctrl+G)',goToLine),groupFilter,sections,stateButton);
    field.addEventListener('input',event=>{
      const again=suggestions, explicit=deliberate;close();schedule();
      if(!sourceDrafts.supportsAnalysis(name))return;
      if(again && explicit){requestSuggestions();return;}
      if(!event.isComposing && event.inputType==='insertText' && event.data?.length===1){
        autoTimer=setTimeout(()=>{
          if(document.activeElement!==field || field.selectionStart!==field.selectionEnd)return;
          const loc=context(field,name);
          if(loc.kind!=='none' && (loc.prefix.split('.').at(-1).length>=3 || loc.prefix.endsWith('.')))requestSuggestions(false);
        },350);
      }
    });
    field.addEventListener('click',()=>{if(suggestions)close();});
    field.addEventListener('keydown',e=>{
      if(e.isComposing)return;
      if(e.key==='F9' && !breakButton.hidden){e.preventDefault();breakpoint();return;}
      if((e.ctrlKey || e.metaKey) && e.key.toLowerCase()==='g'){e.preventDefault();goToLine();return;}
      if(!sourceDrafts.supportsAnalysis(name))return;
      if((e.ctrlKey || e.metaKey) && (e.code==='Space'||e.key===' ')){e.preventDefault();requestSuggestions();return;}
      if(e.key==='F12'){e.preventDefault();definition().catch(err=>note(err.message));return;}
      if(suggestions && shown.length && ['ArrowDown','ArrowUp','Enter','Tab'].includes(e.key) && !e.shiftKey){
        if(e.key==='ArrowDown'||e.key==='ArrowUp'){
          e.preventDefault();deliberate=true;select(choice+(e.key==='ArrowDown'?1:-1));return;
        }
        if(e.key==='Tab' || deliberate){e.preventDefault();shown[choice].run();return;}
        close();
      }
      if((e.ctrlKey || e.metaKey) && !e.altKey && ['[',']'].includes(e.key)){
        e.preventDefault();close();
        const value=field.value, a=field.selectionStart, b=field.selectionEnd;
        const start=a?value.lastIndexOf('\n',a-1)+1:0;
        const stop=value.indexOf('\n',Math.max(a,b-1)), end=stop<0?value.length:stop;
        const parts=value.slice(start,end).split('\n'), indent=e.key===']';
        const widths=parts.map(line=>indent?2:-(line.match(/^ {1,2}|^\t/)?.[0].length || 0));
        const result=parts.map((line,i)=>indent?'  '+line:line.slice(-widths[i])).join('\n');
        field.setRangeText(result,start,end,'end');
        const nextA=Math.max(start,a+widths[0]);
        field.setSelectionRange(nextA,Math.max(nextA,b+widths.reduce((sum,w)=>sum+w,0)));
        field.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertReplacementText'}));return;
      }
      if(e.key==='Escape' && !panel.hidden){e.preventDefault();e.stopPropagation();close();return;}
      if(!e.altKey&&!e.ctrlKey&&!e.metaKey&&e.key==='Enter'){
        const line=field.value.slice(0,field.selectionStart).split('\n').at(-1);
        let indent=line.match(/^\s*/)[0];
        if(/\.ya?ml$/i.test(name)){
          const key=keyLine(line);if(key?.dash)indent=' '.repeat(key.indent);
          if(/:\s*(?:#.*)?$/.test(line))indent+='  ';
        }
        if(indent){e.preventDefault();close();field.setRangeText('\n'+indent,field.selectionStart,field.selectionEnd,'end');
          field.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertLineBreak'}));}
      }
      if(suggestions && ['ArrowLeft','ArrowRight','Home','End'].includes(e.key))close();
    });
    function reset(next,visitNext){
      name=next;navigate=visitNext;symbolCache=null;close();
      const supported=sourceDrafts.supportsAnalysis(name);sections.hidden=supported;groupFilter.hidden=true;groupFilter.value='';
      for(const button of [bar.children[0],bar.children[1],syntaxButton])button.hidden=!supported;
      breakButton.hidden=!/\.ya?ml$/i.test(name);
      if(supported)field.setAttribute('aria-autocomplete','list');else field.removeAttribute('aria-autocomplete');
      schedule();
    }
    editors.set(field,{reset,changed:()=>{close();schedule();}});reset(path,visit);
  }
  return {attach,goto,context,changed:field=>editors.get(field)?.changed()};
})();
