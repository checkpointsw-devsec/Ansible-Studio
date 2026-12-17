'use strict';

(()=>{
  const {action,row}=workbench,{input,field,select}=executionUI;
  function textField(form,label,value){
    const box=el('textarea');box.value=value;box.rows=4;box.setAttribute('aria-label',label);
    return field(form,label,box);
  }
  async function draw(container,currentTab){
    const [saved,options]=await Promise.all([api('case-list'),api('job-options')]);
    if(!currentTab()) return;
    container.append(el('h3','','Regression cases'));
    const controls=el('div','work-form');
    const runtime=select(controls,'Case runtime',options.runtimes.map(r=>[r,r==='wsl'?'WSL (default distribution)':'Local PATH']));
    container.append(controls);
    const drafts=pendingFiles();
    if(drafts.length) container.append(el('p','','Cases run saved files. Pending edits · '+drafts.join(', ')));
    for(const entry of saved.cases){
      const section=el('details');section.append(el('summary','',entry.name));
      if(entry.portable) section.append(el('pre','work-output',entry.command));
      else {
        const upgrade=el('div');
        section.append(action('Add coverage to this case and CI',async()=>{
          const review=await api('case-upgrade-preview',{name:entry.name});
          upgrade.replaceChildren(el('pre','work-output',review.command));
          for(const note of review.warnings || []) upgrade.append(el('p','',note));
          for(const [name,diff] of Object.entries(review.diffs)) upgrade.append(el('h4','work-path',name),el('pre','work-output',diff));
          upgrade.append(action('Save reviewed upgrade',async()=>{
            if(Object.keys(review.diffs).some(n=>pendingFiles().includes(n))) throw Error('Save affected drafts before upgrading.');
            await api('case-upgrade-save',{name:entry.name,revision:review.revision});
            await workbench.refresh();await workbench.openTab('Tests');
          }));
        }),upgrade);
      }
      for(const [label,name] of [['Test inventory',entry.inventory],['Input variables',entry.vars_file],['Verification playbook',entry.playbook]])
        section.append(row(label,name,()=>workbench.navigate(name)));
      section.append(action('Run case',async()=>{
        const job=await api('case-run',{name:entry.name,runtime:runtime.value});await executionUI.showRun(job.id);
      }));container.append(section);
    }
    const add=el('details');add.open=!saved.cases.length;add.append(el('summary','','New regression case'));
    const form=el('div','work-form'),preview=el('div');
    const name=input(form,'Case name'),book=select(form,'Playbook under test',options.playbooks,path);
    const inv=textField(form,'Test inventory (YAML)','all:\n  hosts:\n    localhost:\n      ansible_connection: local\n');
    const extra=textField(form,'Input variables (JSON)','{}');
    const assertion=input(form,'Expected assertion');
    const version=input(form,'Ansible Core version for CI (optional)');
    const providers=new Map();
    for(const [key,label] of [['gitlab','Add GitLab CI job'],['github','Add GitHub Actions workflow']]){
      const box=el('input');box.type='checkbox';field(form,label,box);providers.set(key,box);
    }
    function values(){return {name:name.value.trim(),entry:book.value,inventoryText:inv.value,extra:JSON.parse(extra.value),
      assertion:assertion.value,version:version.value,providers:[...providers].filter(([,box])=>box.checked).map(([key])=>key)};}
    const review=action('Preview case files',async()=>{
      const data=values(),result=await api('case-preview',data);
      preview.replaceChildren(el('pre','work-output',result.command));
      for(const [n,diff] of Object.entries(result.diffs)) preview.append(el('h4','work-path',n),el('pre','work-output',diff));
      preview.append(action('Save reviewed case',async()=>{
        const selected=values();
        if(JSON.stringify(data)!==JSON.stringify(selected)) throw Error('Preview the changed inputs again.');
        const conflict=Object.keys(result.diffs).filter(n=>pendingFiles().includes(n));
        if(conflict.length) throw Error('Save affected drafts first · '+conflict.join(', '));
        await api('case-save',{...data,revision:result.revision});await refreshCanvasSources(Object.values(result.paths));
        await workbench.refresh();await workbench.openTab('Tests');workbench.message('Saved regression case '+data.name+'.');
      }));
    });review.disabled=!options.playbooks.length;
    form.addEventListener('input',()=>preview.replaceChildren());form.append(review);add.append(form,preview);container.append(add);
  }
  workbench.register('Tests',draw);
})();
