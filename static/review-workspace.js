'use strict';

function makeReviewWorkspace(service, request, redraw){
  const {action,row}=workbench;
  let snapshot=null, currentHead='', active=false, mode='files', location=null, history=[], filter='', limit=100, sequence=0;
  let ownerSession=null, ownerProject='', ownerNumber='', comparison=null;
  const impactSelection={path:''};
  function matches(){
    const review=request();
    return snapshot && ownerSession===serviceConnections.get(service) &&
      ownerProject===review.project && ownerNumber===String(review.number);
  }
  function call(operation,data={}){
    return api('remote-review',{operation,service:service.toLowerCase(),connection:serviceConnections.get(service),...data});
  }
  async function open(revision,path,line=1,matchLine='',force=false,initialMode='files'){
    const turn=++sequence, review={...request()}, session=serviceConnections.get(service);
    if(force || !matches() || snapshot.revision!==revision){
      workbench.message('Loading source at '+revision+'…');
      const next=await call('open',{...review,revision,focusPath:path});
      if(turn!==sequence || session!==serviceConnections.get(service) ||
         review.project!==request().project || String(review.number)!==String(request().number)) return;
      snapshot=next;currentHead=revision;ownerSession=session;ownerProject=review.project;ownerNumber=String(review.number);
      history=[];filter='';limit=100;comparison=null;impactSelection.path='';
      location={path:next.index.playbooks[0] || next.index.files[0] || next.files[0],line:1};
    }
    if(path) location={path,line,matchLine};
    active=true;mode=initialMode;
    if(workbench.activeTab===service) await redraw();
  }
  function awxButton(parent,revision,id){
    if(!/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(revision || '')) return;
    parent.append(action('Use reviewed commit in AWX',async()=>{
      const session=serviceConnections.get(service), review={...request()};
      const intent=await call('awx-intent',id?{id}:{...review,revision});
      if(session===serviceConnections.get(service) && workbench.activeTab===service &&
        review.project===request().project && String(review.number)===String(request().number)) await awxUI.fromReview(intent);
    }));
  }
  function controls(parent,review){
    awxButton(parent,review.revision);
    if(review.revision)parent.append(action('Change impact',()=>open(review.revision,null,1,'',false,'impact')));
    if(matches()){
      currentHead=review.revision;
      if(currentHead!==snapshot.revision) parent.append(el('p','work-path','Open workspace · '+snapshot.revision));
      parent.append(action('Resume reviewed workspace',()=>{active=true;return redraw();}));
    }
    if(review.revision && (!matches() || snapshot.revision!==review.revision))
      parent.append(action('Open reviewed workspace',()=>open(review.revision)));
  }
  async function navigate(path,line=1,remember=true){
    if(remember && location && (mode!=='files' || location.path!==path || location.line!==line))
      history.push({mode,location:{...location}});
    mode='files';location={path,line};await redraw();
  }
  function problems(parent){
    const idx=snapshot.index;
    parent.append(el('h3','','Problems at reviewed commit'));
    if(!idx.problems.length) parent.append(el('p','',snapshot.partialScan?'No findings in the scanned sources.':'No static problems found.'));
    function finding(panel,p){
      panel.append(row(p.message,p.path+' · line '+p.line,()=>navigate(p.path,p.line)));
      if(p.callers?.length){
        const callers=el('details');callers.append(el('summary','','Affected callers ('+p.callers.length+')'));
        for(const caller of p.callers){
          callers.append(row(caller.path,'Calling play · line '+caller.line,()=>navigate(caller.path,caller.line)));
          for(const site of caller.via) callers.append(row('Include at '+site.path,'Line '+site.line,()=>navigate(site.path,site.line)));
        }
        panel.append(callers);
      }
    }
    for(const p of idx.problems) finding(parent,p);
    if(idx.runtimeInputs.length){
      const runtime=el('details');runtime.append(el('summary','','Runtime inputs ('+idx.runtimeInputs.length+')'));
      for(const p of idx.runtimeInputs) finding(runtime,p);parent.append(runtime);
    }
    if(idx.excluded.length){
      const excluded=el('details');excluded.append(el('summary','','Skipped sources ('+idx.excluded.length+')'));
      for(const f of idx.excluded) excluded.append(el('p','',f.path+' · '+f.reason));
      parent.append(excluded);
    }
  }
  function relationships(panel,path){
    const outgoing=snapshot.index.links.filter(e=>e.source===path),incoming=snapshot.index.links.filter(e=>e.target===path);
    if(outgoing.length) panel.append(el('h3','','Opens from this file'));
    for(const e of outgoing){
      if(e.target) panel.append(row(e.label,e.kind+' · line '+e.line,()=>navigate(e.target,e.targetLine)));
      else {
        panel.append(row(e.label,e.status+' · line '+e.line,()=>navigate(path,e.line)));
        for(const t of e.targets || []) panel.append(row(t.path,'Line '+t.line,()=>navigate(t.path,t.line)));
      }
    }
    if(incoming.length) panel.append(el('h3','','Called by'));
    for(const e of incoming) panel.append(row(e.source,'Line '+e.line,()=>navigate(e.source,e.line)));
    const tasks=snapshot.index.symbols.filter(s=>s.path===path);
    if(tasks.length) panel.append(el('h3','','Tasks'));
    for(const s of tasks) panel.append(row(s.name,'Line '+s.line,()=>navigate(path,s.line)));
  }
  async function files(parent,currentTab){
    const layout=el('div','work-grid'),list=el('aside','work-sidebar'),pane=el('div','work-editor');
    const search=el('input');search.type='search';search.placeholder='Find reviewed file';search.setAttribute('aria-label',search.placeholder);
    search.value=filter;const hits=el('div','work-list');
    function show(){
      const entries=snapshot.files.filter(p=>p.toLowerCase().includes(filter.toLowerCase()));
      hits.replaceChildren(...entries.slice(0,limit).map(p=>row(p,'',()=>navigate(p))));
      if(entries.length>limit) hits.append(action('Show more files',()=>{limit+=100;show();}));
      if(!entries.length) hits.append(el('p','','No matching files.'));
    }
    search.oninput=()=>{filter=search.value;limit=100;show();};show();list.append(search,hits);
    layout.append(list,pane);parent.append(layout);
    if(!location?.path){pane.append(el('p','','No readable files at this revision.'));return;}
    const {path,line}=location;
    pane.append(el('strong','work-path',path));
    if(!snapshot.files.includes(path)){
      pane.append(el('p','','This path is absent from the reviewed commit.'));return;
    }
    let source;
    try{source=await call('source',{id:snapshot.id,path});}
    catch(error){
      if(currentTab()){
        pane.append(el('p','',error.message));
        if(error.message.includes('workspace expired')) pane.append(action('Reopen reviewed commit',()=>open(snapshot.revision,path,line,'',true)));
      }
      return;
    }
    if(!currentTab()) return;
    const field=el('textarea','work-source');field.readOnly=true;field.spellcheck=false;field.wrap='off';
    field.setAttribute('aria-label','Reviewed source for '+path);field.value=source.text;
    const lines=field.value.split('\n');
    const found=location.matchLine?lines.findIndex(text=>text.trim().endsWith(location.matchLine))+1:0;
    const n=Math.max(1,Math.min(lines.length,found || line || 1));
    const offset=lines.slice(0,n-1).reduce((a,s)=>a+s.length+1,0);
    pane.append(el('p','work-muted','Line '+n),field);
    field.focus({preventScroll:true});field.setSelectionRange(offset,offset+lines[n-1].length);field.scrollTop=Math.max(0,(n-3)*(parseFloat(getComputedStyle(field).lineHeight)||20));
    const links=el('div','work-links');pane.append(links);relationships(links,path);
  }
  async function drawImpact(parent,currentTab){
    const owner=snapshot;
    if(!comparison){
      const progress=el('p','work-muted','Comparing the reviewed head with its merge base…');parent.append(progress);
      try{
        const result=await call('impact',{id:owner.id});
        if(!currentTab() || owner!==snapshot)return;
        comparison=result;progress.remove();
      }catch(error){
        if(!currentTab() || owner!==snapshot)return;
        progress.textContent=error.message;parent.append(action('Retry comparison',()=>redraw()));return;
      }
    }
    if(Object.values(comparison.impact).some(s=>s.partialScan || s.partialTree)){
      parent.append(action('Refresh comparison',async()=>{
        const result=await call('impact-refresh',{id:owner.id});
        if(currentTab() && owner===snapshot){comparison=result;await redraw();}
      }));
    }
    reviewImpact.render(parent,comparison,(side,path,line)=>{
      history.push({mode,location:{...location}});mode='impact-source';location={path,line,side};return redraw();
    },(base,head)=>{
      history.push({mode,location:{...location}});mode='impact-compare';location={path:head.path,line:head.line,base,head};return redraw();
    },name=>call('impact-focus',{id:owner.id,path:name}),currentTab,impactSelection);
  }
  async function impactSource(parent,currentTab,side,site,focus){
    const {path,line}=site;
    parent.append(el('h3','',(side==='base'?'Comparison base':'Reviewed head')+' · '+path),
      el('code','work-path',side==='base'?comparison.base:comparison.head));
    let data;
    try{data=await call('impact-source',{id:snapshot.id,path,side});}
    catch(error){if(currentTab())parent.append(el('p','work-muted',error.message));return;}
    if(!currentTab())return;
    const field=el('textarea','work-source');field.readOnly=true;field.spellcheck=false;field.wrap='off';
    field.setAttribute('aria-label','Impact '+side+' source for '+path);field.value=data.text;
    parent.append(el('p','work-muted','Line '+line),field);sourceAssist.goto(field,line,1,true,focus);
  }
  async function compareSources(parent,currentTab){
    const layout=el('div','impact-source-pair'), base=el('section'), head=el('section');
    layout.append(base,head);parent.append(layout);
    await Promise.all([impactSource(base,currentTab,'base',location.base,false),impactSource(head,currentTab,'head',location.head,false)]);
  }
  async function draw(parent,currentTab){
    const heading=el('h2','',service+' · '+snapshot.project+' #'+snapshot.number);
    parent.append(heading,el('p','work-path','Read-only reviewed commit · '+snapshot.revision));
    const bar=el('div','work-toolbar');parent.append(bar);
    awxButton(bar,snapshot.revision,snapshot.id);
    bar.append(action('Back to request',()=>{sequence++;active=false;return redraw();}),
      action('Return to checkout',()=>{sequence++;active=false;return workbench.openTab('Files');}),
      action('Check request head',async()=>{const current=await call('status',{id:snapshot.id});currentHead=current.current;if(currentTab()) await redraw();}));
    parent.append(el('p','work-path','Last known request head · '+currentHead));
    if(currentHead!==snapshot.revision) parent.append(action('Open updated revision',()=>open(currentHead,location?.path)));
    if(snapshot.partialTree) parent.append(el('p','','The provider tree exceeded the workspace limit. The file list is partial.'));
    if(snapshot.partialScan) parent.append(el('p','','Some source was unavailable for static analysis. See skipped sources in Review problems.'),
      action('Refresh static analysis',()=>open(snapshot.revision,location?.path,location?.line,'',true)));
    const tabs=el('div','work-toolbar'),back=action('Back one location',()=>{
      const previous=history.pop();mode=previous.mode;location=previous.location;return redraw();
    });
    back.disabled=!history.length;
    tabs.append(back,action('Change impact',()=>{mode='impact';return redraw();}),action('Reviewed files',()=>{
        if(!snapshot.files.includes(location?.path))location={path:snapshot.index.playbooks[0] || snapshot.files[0],line:1};
        mode='files';return redraw();}),
      action('Review problems ('+snapshot.index.problems.length+')',()=>{mode='problems';return redraw();}));parent.append(tabs);
    if(mode==='impact')await drawImpact(parent,currentTab);
    else if(mode==='impact-source')await impactSource(parent,currentTab,location.side,location,true);
    else if(mode==='impact-compare')await compareSources(parent,currentTab);
    else if(mode==='problems')problems(parent);else await files(parent,currentTab);
  }
  return {open,controls,draw,get active(){return active && matches();},
    reset(){sequence++;active=false;snapshot=null;ownerSession=null;history=[];comparison=null;}};
}
