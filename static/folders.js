'use strict';

// Switching pages starts the new editor with clean drafts, history, variables and module caches.
const projectPicker=(()=>{
  const dialog=$('#project-dialog'), input=$('#project-path'), list=$('#folder-list');
  const error=$('#folder-error'), status=$('#folder-status');
  const open=$('#folder-open'), discard=$('#folder-discard');
  let config, directory, request=0, switching=false, leaving=false;

  function message(text='') {
    error.hidden=!text;
    error.textContent=text;
  }
  function loading(active) {
    dialog.setAttribute('aria-busy',String(active));
    $('#folder-browser').inert=active;
    open.disabled=active;
    discard.disabled=active;
    $('#folder-cancel').disabled=$('#folder-close').disabled=switching;
  }
  function confirmView(show) {
    $('#folder-confirm').hidden=!show;
    $('#folder-browser').hidden=show;
    open.hidden=show;
    discard.hidden=!show;
    message();
    if(show) $('#folder-cancel').focus();
  }
  function display(folder) {
    directory=folder;
    input.value=folder.path;
    input.title=folder.path;
    input.scrollTop=input.scrollHeight;
    $('#folder-up').disabled=!folder.parent;
    list.replaceChildren();
    for(const name of folder.folders) {
      const row=el('button','folder-row');
      row.dataset.folder=name;
      row.append(icon('folder'),el('span','folder-name',name),icon('next'));
      row.onclick=()=>go(name);
      list.append(row);
    }
    if(!folder.folders.length) list.append(el('p','muted','No subfolders. Choose Open folder to use this directory.'));
    list.scrollTop=0;
    status.textContent=(folder.current?'Current project · ':'')+
      folder.folders.length+' subfolder'+(folder.folders.length===1?'':'s')+' · '+
      folder.yaml_files+' YAML file'+(folder.yaml_files===1?'':'s')+' in this folder';
  }
  async function go(path,choose=false,native=false) {
    const sequence=++request;
    message();loading(true);
    let ok=false;
    try {
      if(native) {
        const picked=await api('browse',{kind:'project'});
        if(!picked.path || sequence!==request) return;
        path=picked.path;
      }
      const result=await api('folders',{path,base:directory?.path});
      if(sequence!==request) return;
      display(result);
      ok=true;
    } catch(err) {
      if(sequence===request) message(err.message);
    } finally {
      if(sequence===request) loading(false);
    }
    if(ok && choose) review();
  }
  function review() {
    if(!directory || input.value.trim()!==directory.path) return go(input.value,true);
    if(directory.current) {dialog.close();return;}
    const names=pendingFiles();
    if(!names.length) return activate();
    $('#folder-drafts').replaceChildren(...names.map(name=>el('li','',name)));
    $('#folder-destination').textContent='Selected folder · '+directory.path;
    confirmView(true);
  }
  async function activate() {
    if (switching || !directory) return;
    switching=true;message();loading(true);
    const button=discard.hidden?open:discard;
    const label=button.textContent;
    button.textContent='Opening…';
    try {
      const next=await api('open-folder',{path:directory.path});
      await draftRecovery.leave();
      leaving=true;
      location.replace(next.id?'/?project='+encodeURIComponent(next.id):'/');
    } catch(err) {
      leaving=switching=false;
      button.textContent=label;
      confirmView(false);loading(false);
      message(err.message);
    }
  }
  function show() {
    if(!config || dialog.open || busy) return;
    directory=null;
    list.replaceChildren();
    input.value=config.project_path;
    status.textContent='Reading folders…';
    confirmView(false);
    dialog.showModal();
    go(config.project_path).then(()=>{if(dialog.open && !directory) status.textContent='Choose an existing folder.';});
  }
  function options(selector,title,items) {
    const menu=$(selector);
    menu.hidden=!items?.length;
    menu.replaceChildren(new Option(title,''),...(items || []).map(p=>new Option(p,p)));
    menu.onchange=()=>{
      const path=menu.value;
      menu.value='';
      if(path) go(path);
    };
  }
  function init(data) {
    config=data;
    $('#project-label').title=data.project_path;
    $('#folder-current').onclick=()=>go(config.project_path);
    $('#folder-home').onclick=()=>go(config.home);
    $('#folder-sample').onclick=()=>go(config.sample);
    $('#folder-browse').hidden=!data.can_pick;
    $('#folder-browse').onclick=()=>go('',false,true);
    options('#folder-drives','Drives',data.drives);
    options('#folder-recent','Recent',data.recent);
    if (new URLSearchParams(location.search).has('choose')) {
      history.replaceState(null,'','/');
      show();
    }
  }
  $('#open-project').onclick=show;
  $('#folder-go').onclick=()=>go(input.value);
  input.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();go(input.value);}};
  $('#folder-up').onclick=()=>{if(directory?.parent) go(directory.parent);};
  $('#folder-cancel').onclick=$('#folder-close').onclick=()=>dialog.close();
  dialog.oncancel=e=>{if(switching) e.preventDefault();};
  dialog.onclose=()=>{request++;loading(false);};
  open.onclick=review;
  discard.onclick=activate;
  return {init,choosePath:async name=>{show();await go(name,true);},leaving:()=>leaving};
})();

