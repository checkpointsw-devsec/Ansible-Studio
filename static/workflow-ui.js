'use strict';

const workflowUI=(()=>{
  let selected='',search='',page=1,nodePage=1,history=[];
  const {action,row}=workbench,{input}=executionUI;
  const redraw=()=>workbench.openTab('AWX');
  function open(id,remember=false){
    if(remember && selected) history.push(selected);
    selected=String(id);nodePage=1;return redraw();
  }
  async function draw(container,currentTab){
    const call=awxUI.call;
    if(!selected){
      const form=el('div','work-form'),query=input(form,'Find workflow runs',search);
      const id=input(form,'Workflow run ID','','number');
      form.append(action('Search workflow runs',()=>{search=query.value;page=1;return redraw();}),action('Open workflow run',()=>open(id.value)));
      container.append(form);
      const list=await call('workflows',{search,page});if(!currentTab()) return;
      for(const w of list.items) container.append(row('#'+w.id+' · '+w.name,[w.status,w.started].filter(Boolean).join(' · '),()=>open(w.id)));
      if(!list.items.length) container.append(el('p','','No matching workflow runs.'));
      if(page>1) container.append(action('Previous workflows',()=>{page--;return redraw();}));
      if(list.next) container.append(action('More workflows',()=>{page++;return redraw();}));
      return;
    }
    const bar=el('div','work-toolbar');
    bar.append(action('All workflow runs',()=>{selected='';history=[];return redraw();}),action('Refresh workflow',redraw));
    if(history.length) bar.append(action('Parent workflow',()=>open(history.pop())));
    container.append(bar);
    const info=await call('workflow',{id:selected,page:nodePage});if(!currentTab()) return;
    container.append(el('h3','','#'+info.id+' · '+info.name+' · '+info.status));
    if(info.inventory) container.append(awxUI.inventoryButton(info.inventory));
    if(info.revision) container.append(el('p','work-path',info.revision));
    for(const n of info.nodes){
      const panel=el('section','workflow-node');
      panel.append(el('h4','','Node '+n.id+' · '+n.template),el('p','',n.status+(n.identifier?' · '+n.identifier:'')));
      for(const [when,ids] of Object.entries(n.edges)) if(ids.length) panel.append(el('p','',when+' → '+ids.join(', ')));
      if(n.job){
        if(n.type==='job') panel.append(action('Open child job #'+n.job,()=>awxUI.openJob(n.job)));
        else if(n.type==='workflow_job') panel.append(action('Open nested workflow #'+n.job,()=>open(n.job,true)));
        else if(n.type) panel.append(action('Open '+n.type.replaceAll('_',' ')+' #'+n.job,async()=>{
          const child=await call('workflow-child',{id:n.job,type:n.type});extra.replaceChildren(el('p','',child.name+' · '+child.status));
          if(child.revision) extra.append(el('p','work-path',child.revision));
          if(child.inventory) extra.append(awxUI.inventoryButton(child.inventory));
          if(child.finished) extra.append(el('p','',child.finished));
        }));
      }
      const extra=el('div');panel.append(extra);container.append(panel);
    }
    if(!info.nodes.length) container.append(el('p','','This workflow has no visible nodes.'));
    if(nodePage>1) container.append(action('Previous nodes',()=>{nodePage--;return redraw();}));
    if(info.next) container.append(action('More nodes',()=>{nodePage++;return redraw();}));
  }
  return {draw,reset:()=>{selected=search='';page=nodePage=1;history=[];}};
})();
