'use strict';

const refactorUI=(()=>{
  let extraDraw=null;
  async function draw(container,currentTab){
    if(extraDraw) await extraDraw(container,currentTab);
    if(!currentTab()) return;
    container.append(el('h3','','Extract tasks'));
    const book=activeGroup()?path.split('/').slice(0,-1).concat(activeGroup().args.file).join('/'):path;
    const index=await workbench.refresh();if(!currentTab()) return;
    const playIndex=activeGroup() || doc.kind==='tasks'?null:active;
    const items=index.symbols.filter(s=>s.path===book && s.play===playIndex && (s.section==='tasks' || playIndex===null && s.trail.length===1) && s.task!=null);
    if(!items.length){container.append(el('p','','Select a play with tasks on the canvas.'));return;}
    container.append(el('p','work-path',book+' · '+(current().name || 'Current play')));
    const form=el('div','work-form');
    const choices=items.map(t=>[String(t.task),(t.task+1)+' · '+(t.name || t.module)]);
    const first=executionUI.select(form,'First task',choices,String(Math.max(0,selected)));
    const last=executionUI.select(form,'Last task',choices,String(Math.max(0,selected)));
    const kind=executionUI.select(form,'Extract into',[['tasks','Task file'],['role','Role']]);
    const dest=executionUI.input(form,'New project path or role name','tasks/shared.yml');
    kind.onchange=()=>{dest.value=kind.value==='role'?'shared_tasks':'tasks/shared.yml';};
    const also=executionUI.select(form,'Also include in',[['','Current caller only'],...index.playbooks.filter(n=>n!==path)]);
    const play=executionUI.input(form,'Play number in second playbook','1','number');play.min=1;play.disabled=true;
    also.onchange=()=>{play.disabled=!also.value;};
    form.append(workbench.action('Preview extraction',async()=>{
      const proposal=await api('workspace-extract',{path:book,play:playIndex,first:Number(first.value),last:Number(last.value),
        kind:kind.value,destination:dest.value.trim(),also:also.value,alsoPlay:Number(play.value)-1,drafts:await sourceDrafts.overlays()});
      await sourceDrafts.stage(proposal);await workbench.refresh();await sourceDrafts.review();
      if(proposal.warnings.length) workbench.message(proposal.warnings.join('\n'));
    }));container.append(form);
  }
  workbench.register('Refactor',draw);
  $('#extract-tasks').onclick=()=>workbench.openTab('Refactor');
  return {extend:fn=>{extraDraw=fn;}};
})();
