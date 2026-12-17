'use strict';

const inventoryRefactor=(()=>{
  let selection={inventory:'',kind:'host',old:''};
  async function draw(container,currentTab){
    const panel=el('section');container.append(panel);
    panel.append(el('h3','','Rename an inventory target'));
    const index=await api('project-index');if(!currentTab()) return;
    if(!index.inventory.length){panel.append(el('p','','Add a static inventory to rename a host or group.'));return;}
    const form=el('div','work-form');
    const inv=executionUI.select(form,'Source inventory',index.inventory,selection.inventory);
    const kind=executionUI.select(form,'Target type',[['host','Host'],['group','Group']],selection.kind);
    const before=await api('project-open',{path:inv.value});if(!currentTab()) return;
    const model=new InventoryModel(before.data);
    const names=kind.value==='host'?model.hosts:model.groups.filter(n=>!['all','ungrouped'].includes(n));
    const old=executionUI.select(form,'Current target',names,selection.old);
    const next=executionUI.input(form,'New target name');
    const reset=()=>{selection={inventory:inv.value,kind:kind.value,old:old.value};return workbench.openTab('Refactor');};
    kind.onchange=inv.onchange=reset;
    const out=el('div');
    for(const node of [old,next]) node.addEventListener('input',()=>out.replaceChildren());
    const preview=workbench.action('Preview inventory rename',async()=>{
      const data={inventory:inv.value,kind:kind.value,old:old.value,new:next.value.trim()};
      const proposal=await api('inventory-rename-preview',data);
      out.replaceChildren(el('h4','','Review inventory changes'));
      for(const match of proposal.references) out.append(workbench.row(match.context,match.path+' · '+match.line,()=>workbench.navigate(match.path,match.line)));
      for(const [from,to] of Object.entries(proposal.moves)) out.append(el('p','work-path',from+' → '+to));
      for(const [name,diff] of Object.entries(proposal.diffs)) if(diff) out.append(el('h4','work-path',name),el('pre','work-output',diff));
      for(const item of proposal.warnings) out.append(el('p','',item.path+' · '+item.line+' · '+item.reason));
      const pending=Object.keys(await sourceDrafts.overlays()).filter(n=>proposal.paths.includes(n));
      if(pending.length) out.append(el('p','','Save affected drafts before applying · '+pending.join(', ')));
      const save=workbench.action('Apply reviewed inventory rename',async()=>{
        const result=await api('inventory-rename-apply',{...data,revision:proposal.revision,pending:Object.keys(await sourceDrafts.overlays())});
        await sourceDrafts.updated(result.paths,result.moves);await workbench.refresh();
        selection={inventory:data.inventory,kind:data.kind,old:data.new};
        await workbench.openTab('Refactor');workbench.message('Renamed '+data.old+' to '+data.new+'.');
      });save.disabled=!!pending.length;out.append(save);
    });preview.disabled=!names.length;form.append(preview);panel.append(form,out);
  }
  refactorUI.extend(draw);
  return {open:(inventory,kind,old)=>{selection={inventory,kind,old};return workbench.openTab('Refactor');}};
})();
