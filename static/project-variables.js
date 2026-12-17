'use strict';

const projectVariables=(()=>{
  let selection=null, requested=null, query='', adding=false;
  async function draw(container,currentTab) {
    const data=await api('workspace-definitions',{drafts:await sourceDrafts.overlays()});
    if(!currentTab()) return;
    const owners=new Map(data.owners.map(o=>[o.id,o]));
    if(requested){
      const o=data.owners.find(o=>o.path===requested.path && JSON.stringify(o.trail)===JSON.stringify(requested.trail));
      selection=o?{owner:o.id,name:requested.name}:null;adding=false;
    }
    const grid=el('div','work-grid'),side=el('div','work-sidebar'),detail=el('div','work-editor');
    container.append(grid);grid.append(side,detail);
    const search=el('input');search.type='search';search.placeholder='Find a variable, owner, or file';search.value=query;
    search.setAttribute('aria-label',search.placeholder);
    const rows=el('div','work-list');
    side.append(search,workbench.action('New variable',()=>{adding=true;selection=null;show();}),rows);
    function list(){
      rows.replaceChildren();
      for(const r of data.records.filter(r=>{
        const o=owners.get(r.owner);return (r.name+' '+o.path+' '+o.label).toLowerCase().includes(query.toLowerCase());
      }).slice(0,400)){
        const o=owners.get(r.owner);
        rows.append(workbench.row(r.name,o.path+' · '+o.label,()=>{adding=false;selection=r;show();}));
      }
    }
    search.oninput=()=>{query=search.value;list();};list();
    async function stage(payload){
      const result=await api('workspace-variable-change',{...payload,drafts:await sourceDrafts.overlays()});
      const names=await sourceDrafts.stage(result);
      if(names.length){await workbench.refresh();await sourceDrafts.review();}
      else workbench.message('The value is already set.');
    }
    function show(){
      detail.replaceChildren();
      const record=data.records.find(r=>r.owner===selection?.owner && r.name===selection?.name);
      if(!record && !adding){detail.append(el('p','','Select a definition to edit its value or find its uses.'));return;}
      if(!data.owners.length){detail.append(el('p','','Create a playbook or variable file under Files to add a definition.'));return;}
      const own=owners.get(record?.owner) || data.owners[0];
      detail.append(el('h2','',record?.name || 'New variable'));
      const form=el('div','work-form');
      const target=executionUI.select(form,'Define in',data.owners.map(o=>[o.id,o.path+' · '+o.scope+' · '+o.label]),own.id);
      target.disabled=!adding;
      const name=executionUI.input(form,'Variable name',record?.name || '');name.readOnly=!adding;
      detail.append(form);
      const mode=executionUI.select(form,'Value format',['Text','JSON'],record && typeof record.value!=='string'?'JSON':'Text');
      const value=el('textarea','work-value');value.rows=4;value.setAttribute('aria-label','Variable value');
      value.value=record?(record.editable?(typeof record.value==='string'?record.value:JSON.stringify(record.value,null,2)):'Protected or read-only'):'';
      value.disabled=!!record && !record.editable;detail.append(value);
      const actions=el('div','work-toolbar'),impact=el('div');detail.append(actions,impact);
      const apply=workbench.action(adding?'Add to draft':'Review value change',async()=>{
        const o=owners.get(target.value);
        await stage({operation:adding?'add':'edit',owner:o.id,revision:o.revision,name:name.value.trim(),
          value:mode.value==='Text'?value.value:JSON.parse(value.value)});
      });
      apply.disabled=value.disabled;actions.append(apply);
      if(!record) return;
      actions.append(workbench.action('Open source',()=>workbench.navigate(own.path,record.line)));
      async function uses(removing){
        const report=await api('workspace-uses',{owner:own.id,name:record.name,drafts:await sourceDrafts.overlays()});
        impact.replaceChildren(el('h3','','Uses of '+record.name));
        const locations=el('div');impact.append(locations);
        function showReferences(plan,replacement=''){
          locations.replaceChildren();
          for(const hit of plan.references){
            locations.append(workbench.row(hit.path+' · '+hit.line,hit.reason || hit.context || 'Direct reference',()=>workbench.navigate(hit.path,hit.line)));
            if(!removing || !hit.callers?.length) continue;
            const context=el('details');context.append(el('summary','','Calling scopes ('+hit.callers.length+')'));
            for(const caller of hit.callers){
              const inventory=caller.inventory?' · '+caller.inventory:'';
              context.append(workbench.row(caller.path+' · line '+caller.line+inventory,caller.reason || 'Calling play',()=>workbench.navigate(caller.path,caller.line)));
              for(const site of caller.via) context.append(workbench.row('Included from '+site.path+' · '+site.line,'Open caller',()=>workbench.navigate(site.path,site.line)));
              for(const source of caller.sources) context.append(workbench.row(replacement+' in '+source.path+' · '+source.line,
                source.scope+' · '+source.label,()=>workbench.navigate(source.path,source.line)));
            }
            locations.append(context);
          }
          if(!plan.references.length) locations.append(el('p','','No literal uses found in the scanned sources.'));
        }
        showReferences(report);
        for(const r of report.definitions.filter(d=>d.owner!==record.owner)){
          const o=owners.get(r.owner);impact.append(workbench.row('Also defined in '+o.path,o.label,()=>workbench.navigate(o.path,r.line)));
        }
        if(report.skipped.length) impact.append(el('p','',report.skipped.length+' protected or unsupported sources were skipped.'));
        if(!removing) return;
        const controls=el('div','work-form');impact.append(controls);
        const replacements=report.replacements.map(r=>[r.name,r.name+' · '+r.uses+' verified '+(r.uses===1?'use':'uses')]);
        const conditional=report.conditional.map(n=>[n,n+' · inspect calling scopes']);
        const replace=executionUI.select(controls,'Replacement for unambiguous uses',[['','Remove definition only'],...replacements,...conditional]);
        const status=el('p');let plan=report,sequence=0;
        const submit=workbench.action('Review removal',()=>stage({operation:'remove',owner:own.id,name:record.name,
          revision:own.revision,review:plan.revision,replacement:replace.value,keepDefinition:!!replace.value && plan.remaining>0}));
        async function previewReplacement(){
          const current=++sequence, name=replace.value;submit.disabled=true;
          status.textContent=name?'Checking each caller…':'';
          const next=name?await api('workspace-uses',{owner:own.id,name:record.name,replacement:name,drafts:await sourceDrafts.overlays()}):report;
          if(current!==sequence || !controls.isConnected) return;
          plan=next;showReferences(plan,name);
          submit.textContent=name && plan.remaining?'Review verified replacements and keep definition':'Review removal';
          status.textContent=name?plan.eligible+' verified '+(plan.eligible===1?'use':'uses')+' · '+plan.remaining+' for manual review':
            replacements.length?'':'No replacement has a reachable definition for an editable use.';
          submit.disabled=!!name && !plan.eligible;
        }
        replace.onchange=()=>previewReplacement().catch(e=>workbench.message(e.message));
        if(!replacements.length) status.textContent='No replacement has a reachable definition for an editable use.';
        controls.append(status,submit);
        controls.append(workbench.action('Cancel removal',()=>impact.replaceChildren()));
      }
      actions.append(workbench.action('Find uses',()=>uses(false)),workbench.action('Explain for host',()=>effectiveUI.open(record.name)));
      if(record.editable) actions.append(workbench.action('Remove variable…',()=>uses(true)));
      if(requested?.remove) uses(true).catch(e=>workbench.message(e.message));
      requested=null;
    }
    show();
  }
  async function open(path,trail,name,remove=false) {
    requested=name?{path,trail,name,remove}:null;
    $('#variables-dialog').close();
    await workbench.openTab('Variables');
  }
  workbench.register('Variables',draw);
  $('#var-project').onclick=()=>open();
  return {open};
})();
