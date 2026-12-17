'use strict';

const gitUI=(()=>{
  let mode='working',base='',chosen='',latest=null;
  const {input,select}=executionUI,{action,row}=workbench;
  function revisionView(container,source,line,endLine=line){
    container.replaceChildren(el('strong','work-path',source.path+' @ '+source.revision.slice(0,12)));
    const field=el('textarea','work-source');field.readOnly=true;field.wrap='off';field.value=source.text;
    field.setAttribute('aria-label','Committed source');container.append(field);
    const lines=field.value.split('\n'),n=Math.max(0,Math.min(lines.length-1,(line || 1)-1));
    const at=lines.slice(0,n).reduce((sum,s)=>sum+s.length+1,0);field.focus();
    const last=Math.max(n,Math.min(lines.length-1,(endLine || line || 1)-1));
    const length=lines.slice(n,last+1).join('\n').length;
    field.setSelectionRange(at,at+length);field.scrollTop=Math.max(0,n-2)*20;
  }
  async function compareDraft(container,name){
    const draft=await sourceDrafts.comparison(name);
    const comparison=await api('workspace-compare',draft);
    container.replaceChildren(el('h3','','External changes'),el('pre','work-output',comparison.diskDiff || 'Disk matches original'),
      el('h3','','Your draft'),el('pre','work-output',comparison.draftDiff || 'No draft changes'));
    if(comparison.formDiff) container.append(el('h3','','Changes in the form since the source draft opened'),
      el('pre','work-output',comparison.formDiff));
    for(const version of comparison.formDiffs || []) container.append(el('h3','','Form in '+version.owner),
      el('pre','work-output',version.diff || 'Matches the original source'));
    const merged=el('textarea','work-source');merged.value=draft.draft;merged.setAttribute('aria-label','Reconciled source');
    container.append(merged,action('Use reconciled draft',async()=>{
      await sourceDrafts.reconcile(draft,comparison.latest,merged.value);
      await sourceDrafts.review();
    }));
  }
  async function draw(container,currentTab) {
    const state=await api('git-state');latest=state;
    if(!currentTab()) return;
    if(state.repository) container.append(el('strong','work-path',(state.branch || 'Detached HEAD')+' · '+(state.head.slice(0,12)||'Initial commit')+
      (state.upstream?' · '+state.upstream+' · '+state.ahead+' ahead, '+state.behind+' behind':'')));
    const clone=el('details');clone.open=!state.repository;clone.append(el('summary','','Clone a repository'));
    const cloneForm=el('div','work-form'),url=input(cloneForm,'Repository URL'),dest=input(cloneForm,'New destination folder');
    cloneForm.append(action('Clone',async()=>{
      const next=await api('git-action',{operation:'clone',url:url.value,destination:dest.value});
      $('#workbench').close();await projectPicker.choosePath(next.destination);
    }));clone.append(cloneForm);container.append(clone);
    const pending=pendingFiles(),conflicts=el('div');
    if(pending.length){
      container.append(el('h3','','Unsaved drafts'));
      for(const name of pending) container.append(row(name,'Compare with disk',()=>compareDraft(conflicts,name)));
      container.append(conflicts);
    }
    if(!state.repository){container.append(el('p','',state.available===false?'Install Git to use repository operations.':'This project is outside a Git working tree.'));return;}
    const operations=el('div','work-form');
    const remote=select(operations,'Remote',state.remotes);
    const branch=input(operations,'Branch name');
    async function change(operation,more={}){
      const response=await api('git-action',{operation,head:state.head,...more});
      if(['fetch','switch','branch','commit'].includes(operation)) incomingGit.clear();
      if(operation==='switch'){
        await refreshCanvasSources([...new Set([path,...files,...(workbench.index?.files || [])])]);
        await projectUI.refreshExternal();await workbench.refresh();
      }
      await workbench.openTab('Git');return response;
    }
    operations.append(action('Refresh Git',()=>{incomingGit.clear();return workbench.openTab('Git');}),
      action('Fetch',()=>change('fetch',{remote:remote.value})),
      action('Create branch',()=>change('branch',{branch:branch.value})),
      action('Switch branch',()=>{
        if(pendingFiles().length) throw Error('Save or discard open drafts before switching their branch.');
        return change('switch',{branch:branch.value});
      }),action('Push current branch',()=>change('push',{remote:remote.value})));
    const incoming=el('div');container.append(operations,incoming);
    await incomingGit.draw(incoming,state,currentTab);
    if(!currentTab()) return;
    const listing=el('div','work-form'),selectMode=select(listing,'Compare',[
      ['working','Working tree vs HEAD'],['staged','Staged changes'],['branch','Branch vs base']],mode);
    const baseRef=input(listing,'Base branch or commit',base || state.upstream || 'HEAD');
    const diffFiles=el('div'),detail=el('pre','work-output');
    async function diff(){
      mode=selectMode.value;base=baseRef.value;
      const result=await api('git-diff',{mode,base,path:chosen});
      diffFiles.replaceChildren();
      for(const name of result.files) diffFiles.append(row(name,'View diff',async()=>{chosen=name;await diff();}));
      if(!result.files.length) diffFiles.append(el('p','','No changes in this comparison.'));
      detail.textContent=result.diff || '';detail.hidden=!result.diff;
    }
    listing.append(action('Compare',diff));selectMode.onchange=()=>diff().catch(e=>workbench.message(e.message));
    container.append(listing,diffFiles,detail);
    const staged=el('div'),checks=[];container.append(el('h3','','Working tree'),staged);
    for(const f of state.files){
      const label=el('label','work-check'),check=el('input');check.type='checkbox';check.value=f.path;checks.push(check);
      label.append(check,document.createTextNode(f.index+f.work+'  '+f.path));staged.append(label);
    }
    const toolbar=el('div','work-toolbar');
    toolbar.append(action('Stage selected files',()=>change('stage',{paths:checks.filter(c=>c.checked).map(c=>c.value)})));
    const commitPanel=el('div');
    toolbar.append(action('Review staged commit',async()=>{
      const preview=await api('git-staged');commitPanel.replaceChildren();
      if(!preview.paths.length) throw Error('Stage at least one file.');
      commitPanel.append(el('h3','','Review staged files'));
      const content=el('pre','work-output');content.hidden=true;
      for(const name of preview.paths) commitPanel.append(row(name,'View staged diff',async()=>{
        const result=await api('git-diff',{mode:'staged',path:name});
        content.textContent=result.diff || 'Empty diff';content.hidden=false;
      }));
      commitPanel.append(content);
      const form=el('div','work-form'),message=input(form,'Commit message');
      form.append(action('Commit staged files',()=>change('commit',{message:message.value,revision:preview.revision})));
      commitPanel.append(form);
    }));
    container.append(toolbar,commitPanel);await diff();
  }
  workbench.register('Git',draw);
  return {revisionView,compareDraft,get state(){return latest;}};
})();
