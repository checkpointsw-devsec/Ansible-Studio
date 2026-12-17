'use strict';

const reviewImpact=(()=>{
  function render(parent, data, openSource, compareSources, focus, live, selection){
    const {action,row}=workbench;
    function group(into,title,count,open=false){
      const section=el('details','impact-group');section.open=open;
      section.append(el('summary','',title+' ('+count+')'));into.append(section);return section;
    }
    function source(side,path,line,label){
      return action(label || (side==='base'?'Open base':'Open head'),()=>openSource(side,path,line || 1));
    }
    function chunks(into,items,draw,size=35){
      let shown=0;const more=action('Show more',()=>append());
      function append(){
        more.remove();
        for(const item of items.slice(shown,shown+size))draw(item);
        shown+=size;if(shown<items.length)into.append(more);
      }
      append();
    }
    const header=el('div','impact-revisions');
    header.append(el('div','','Comparison base'),el('code','',data.base),el('div','','Reviewed head'),el('code','',data.head));
    parent.append(header);
    if(Object.values(data.impact).some(side=>side.partialScan || side.partialTree))
      parent.append(el('p','work-muted','Coverage is partial. Unavailable source and runtime paths can hide additional findings and callers.'));
    const counts=data.findings, findings=el('section','impact-findings');
    findings.append(el('h3','','Findings'));parent.append(findings);
    for(const [key,title] of [['introduced','Introduced'],['resolved','Resolved'],['existing','Existing'],['unverified','Unverified']]){
      const items=counts[key],section=group(findings,title,items.length,!!items.length && ['introduced','resolved','unverified'].includes(key));
      if(!items.length)continue;
      chunks(section,items,entry=>{
        const item=entry.after || entry.before, side=entry.after?'head':'base';
        const record=el('div','impact-finding');section.append(record);
        record.append(row(item.message,item.path+' · line '+item.line+(item.task?' · '+item.task:'')+' · '+entry.lineChange,()=>openSource(side,item.path,item.line)));
        if(entry.reason)record.append(el('p','work-muted',entry.reason));
        if(entry.after && entry.before)record.append(source('base',entry.before.path,entry.before.line,'Base · line '+entry.before.line),
          action('Compare locations',()=>compareSources(entry.before,entry.after)));
        if(entry.callersAdded?.length || entry.callersRemoved?.length){
          const changed=el('details');changed.append(el('summary','','Changed callers'));
          for(const [key,which] of [['callersAdded','head'],['callersRemoved','base']])
            for(const caller of entry[key] || [])changed.append(source(which,caller.path,caller.line,which+' · '+caller.path+' · '+caller.line));
          record.append(changed);
        }
      });
    }
    const affected=el('section','impact-callers'), label=el('label','','Trace callers of'), choose=el('select');
    label.htmlFor=choose.id='impact-focus';
    const paths=data.changes.map(change=>change.after || change.before);
    const search=el('input');search.type='search';search.placeholder='Filter changed paths';search.setAttribute('aria-label',search.placeholder);
    function options(){
      const selected=selection.path || '',query=search.value.toLowerCase(), matches=paths.filter(path=>path.toLowerCase().includes(query));
      const shown=matches.slice(0,120);
      let remaining=matches.length-shown.length;
      if(selected && !shown.includes(selected) && paths.includes(selected)){
        shown.unshift(selected);
        if(matches.includes(selected))remaining--;
      }
      choose.replaceChildren(new Option('All changed files',''),...shown.map(path=>new Option(path,path)));
      if(remaining){
        const hint=new Option('Filter to see '+remaining+' more','');hint.disabled=true;choose.append(hint);
      }
      choose.value=selected;
    }
    options();search.oninput=options;
    affected.append(el('h3','','Affected playbooks and regression cases'),label,choose);
    if(paths.length>120)affected.append(search);
    const targets=el('div');affected.append(targets);parent.append(affected);
    function drawTargets(impact){
      targets.replaceChildren();
      for(const [side,title] of [['head','Reviewed head'],['base','Comparison base']]){
        const view=impact[side], qty=view.playbooks.length+view.cases.length;
        const section=group(targets,title,qty,side==='head' || !impact.head.playbooks.length && !impact.head.cases.length);
        if(!qty)section.append(el('p','work-muted','No static caller or Studio regression case found in the scanned sources.'));
        for(const [rows,noun] of [[view.playbooks,'Playbook'],[view.cases,'Regression case']]){
          chunks(section,rows,item=>{
            const lines=el('div','impact-caller');
            lines.append(row(item.case || item.path,noun+' · '+item.changed,()=>openSource(side,item.path,item.line)));
            if(item.chain.length>1){
              const trace=el('details');trace.append(el('summary','','Caller chain'));
              for(const step of item.chain)trace.append(source(side,step.path,step.line,step.path+' · '+step.line));
              lines.append(trace);
            }
            section.append(lines);
          });
        }
        if(view.possible.length){
          const possible=group(section,'Possible inventory callers',view.possible.length);
          chunks(possible,view.possible,i=>possible.append(row(i.path,i.changed+' · '+i.reason,()=>openSource(side,i.path,i.line))));
        }
        if(view.filteredPaths)section.append(el('p','work-muted',view.filteredPaths+' restricted path'+(view.filteredPaths===1?' was':'s were')+' omitted.'));
        if(view.partialTree)section.append(el('p','work-muted','The provider returned only part of this tree.'));
        if(view.excluded.length){
          const skipped=group(section,'Sources outside the scan',view.excluded.length);
          chunks(skipped,view.excluded,i=>skipped.append(el('p','work-muted',i.path+' · '+i.reason)));
        }
        if(view.uncertain.length){
          const unknown=group(section,'Runtime or implicit paths to review',view.uncertain.length);
          chunks(unknown,view.uncertain,i=>unknown.append(row(i.kind,i.path+' · '+i.line,()=>openSource(side,i.path,i.line))));
        }
      }
    }
    let turn=0;
    choose.onchange=async()=>{
      const next=++turn;selection.path=choose.value;
      if(!choose.value){drawTargets(data.impact);return;}
      targets.replaceChildren(el('p','work-muted','Tracing callers…'));
      try{
        const result=await focus(choose.value);
        if(next===turn && live())drawTargets(result.impact);
      }catch(error){if(next===turn && live())targets.textContent=error.message;}
    };
    if(selection.path && [...choose.options].some(o=>o.value===selection.path)){
      choose.value=selection.path;choose.onchange();
    }else drawTargets(data.impact);
    const files=group(parent,'Changed files',data.changes.length);files.dataset.impactFiles='true';
    chunks(files,data.changes,r=>{
      const item=el('div','work-toolbar');item.dataset.changePath=r.after || r.before;
      item.append(el('strong','work-path',r.kind+' · '+(r.before && r.after && r.before!==r.after?r.before+' → '+r.after:r.after||r.before)));
      if(r.before)item.append(source('base',r.before,1));if(r.after)item.append(source('head',r.after,1));
      if(r.before&&r.after)item.append(action('Compare file',()=>compareSources({path:r.before,line:1},{path:r.after,line:1})));
      files.append(item);
    });
  }
  return {render};
})();
