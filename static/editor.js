'use strict';
// Dialog logic for inserting tasks, editing variables and working with source files.
function insertAt(index) {
  const dialog=$('#insert-dialog');
  const search=$('#insert-search');
  const list=$('#insert-list');
  $('#insert-title').textContent='Add task at position '+(index+1);
  function showResults() {
    list.replaceChildren();
    const q=search.value.trim().toLowerCase().split(/\s+/);
    const matches=modules.filter(m=>{
      const text=[title(m.name),m.name,m.description,checkPointLibraries[m.library],isSSH(m)?'ssh':''].join(' ').toLowerCase();
      return q.every(term=>text.includes(term));
    });
    for (const m of matches) {
      const row=el('button','component');
      row.dataset.insertModule=m.name;
      const body=el('div','item-name');
      body.append(el('strong','',title(m.name)),el('code','fqcn',m.library==='studio'?m.description:m.name));
      row.append(badge(m.name),body,icon('plus'));
      row.title=m.description;
      row.onclick=()=>{dialog.close();addModule(m.name,index);};
      list.append(row);
    }
    if (!matches.length) list.append(el('p','muted','No matching module. Try a different name or add its library.'));
    list.scrollTop=0;
  }
  search.value='';
  search.oninput=showResults;
  search.onkeydown=e=>{if(e.key==='Enter') list.querySelector('button')?.click();};
  showResults(); dialog.showModal(); search.focus();
}
function editScript(field,python) {
  const dialog=$('#script-dialog');
  const source=field.querySelector('textarea');
  const editor=$('#script-editor');
  $('#script-heading').textContent=python?'Edit Python script':'Edit Bash script';
  referenceView.set(editor,referenceView.raw(source));
  $('#apply-script').onclick=()=>{
    referenceView.set(source,referenceView.raw(editor));
    source.dispatchEvent(new Event('input'));
    dialog.close();
  };
  dialog.showModal();
  editor.focus(); editor.setSelectionRange(0,0);
}
function variableRow(name='',value='') {
  const row=el('div','row');
  const key=el('input');
  const multiline=typeof value==='string' && /[\r\n]/.test(value);
  const input=el(multiline?'textarea':'input');
  key.setAttribute('aria-label','Variable name');
  input.setAttribute('aria-label','Variable value');
  key.placeholder='Variable name'; input.placeholder='Value or JSON';
  key.value=name;
  row.originalName=name;
  const initial=typeof value==='string'?value:JSON.stringify(value);
  referenceView.set(input,initial);
  let edited=false;
  input.oninput=()=>{edited=true;};
  row.read=()=>{
    // Preserve strings that look like flags or numbers when left untouched.
    const source=referenceView.raw(input);
    const raw=source.trim();
    const val=!edited || source===initial ? value : valueOf(source,'raw');
    if (!/^[A-Za-z_]\w*$/.test(key.value.trim())) throw Error('Use letters, numbers and underscores for variable names.');
    if (raw && /(?:^|_)(password|passwd|passphrase|ssh_pass|ansible_pass|become_pass|api_key|private_key|secret|token)$/i.test(key.value.trim()) && !raw.startsWith('{{'))
      throw Error('Use a variable reference for credentials.');
    return [key.value.trim(),val];
  };
  row.append(key,input,button('Remove variable','close',()=>row.remove()));
  $('#play-values').append(row);
  return key;
}
function showVars(play) {
  $('#play-vars').open=false;
  $('#play-values').replaceChildren();
  $('#add-var').disabled=!!play.vars_readonly;
  if (play.vars_readonly) $('#play-values').append(el('p','muted','This play uses a complex variable format. Edit those values in the source file.'));
  else for (const [k,v] of Object.entries(play.vars || {})) variableRow(k,v);
  $('#var-files').disabled=!!play.vars_files_readonly;
  referenceView.set($('#var-files'),play.vars_files_readonly?'Complex include list preserved in source':(play.vars_files || []).join('\n'));
  projectUI.fileOptions();
}
function readVars(play) {
  const result={};
  if (!play.vars_readonly) {
    const rows=[...$('#play-values').children].map(row=>row.read());
    result.vars=Object.fromEntries(rows);
    if(Object.keys(result.vars).length!==rows.length) throw Error('Use a different name for each variable.');
  }
  if (!play.vars_files_readonly)
    result.vars_files=referenceView.raw($('#var-files')).split('\n').map(s=>s.trim()).filter(Boolean);
  return result;
}
const checkPointPresets={checkpoint:'check_point.mgmt',gaia:'check_point.gaia'};
function newProfile(play) {
  const library=checkPointPresets[play.connection];
  if (library) {
    play.connection='httpapi';
    play.vars={
      ansible_network_os:library+'.checkpoint',
      ansible_httpapi_use_ssl:true,
      ansible_httpapi_validate_certs:true
    };
  }
  return play;
}
function annotateOrder() {
  const list=tasks();
  const defined=new Map();
  list.forEach((t,i)=>{
    const key=t.extras.register;
    if (typeof key==='string' && /^\w+$/.test(key) && !defined.has(key)) defined.set(key,i);
  });
  const cards=$('#steps').querySelectorAll('.step');
  list.forEach((item,i)=>{
    const names=new Set();
    function scan(value,expression=false) {
      if (typeof value==='string') {
        const parts=expression?[value]:(value.match(/\{\{[\s\S]*?\}\}|\{%[\s\S]*?%\}/g) || []);
        for (const part of parts) {
          for (const name of part.match(/[A-Za-z_]\w*/g) || []) {
            if (defined.get(name)>i && !Object.hasOwn(current().vars || {},name)) names.add(name);
          }
        }
      } else if (value && typeof value==='object') {
        for (const v of Object.values(value)) scan(v,expression);
      }
    }
    scan(item.args);
    scan(item.extras);
    scan(item.extras.when,true);
    if (short(item.module)==='assert') scan(item.args?.that,true);
    const body=cards[i].querySelector('.step-body');
    body.querySelector('.task-warning')?.remove();
    if (names.size) body.append(el('div','task-warning','Registered later: '+[...names].join(', ')));
  });
}
$('#add-var').onclick=()=>variableRow().focus();
$('#new-connection').onchange=()=>{$('#preset-info').hidden=!checkPointPresets[$('#new-connection').value];};
$('#copy-yaml').onclick=async()=>{
  try {await navigator.clipboard.writeText($('#yaml').textContent);notify('Copied YAML');}
  catch {notify('Select the YAML to copy it manually.');}
};
$('#download').onclick=()=>{
  const text=$('#yaml').textContent;
  const a=el('a');
  a.href=URL.createObjectURL(new Blob([text],{type:'text/yaml;charset=utf-8'}));
  a.download=(projectUI.active()?projectUI.filename():$('#yaml-file').value || path).split('/').at(-1);
  a.click(); setTimeout(()=>URL.revokeObjectURL(a.href),1000);
};
document.querySelectorAll('[data-pick]').forEach(btn=>{
  btn.onclick=async()=>{
    btn.disabled=true;
    try {
      const result=await api('browse',{kind:btn.dataset.pick});
      if (result.path) $('#library-path').value=result.path;
    } catch (e) {report(e);}
    finally {btn.disabled=false;}
  };
});


// Importing files here is a text operation. Files stay local to the browser until preview or save.
const hasFiles=e=>Array.from(e.dataTransfer?.types || []).includes('Files');
document.addEventListener('dragover',e=>{
  if (!hasFiles(e)) return;
  e.preventDefault();
  e.dataTransfer.dropEffect=e.target.closest('#scroll,#script-body,#script-editor')?'copy':'none';
});
document.addEventListener('drop',async e=>{
  if (!hasFiles(e)) return;
  e.preventDefault();
  if (busy) return;
  const file=e.dataTransfer.files[0];
  const canvas=e.target.closest('#scroll');
  const field=e.target.closest('#script-body,#script-editor');
  if ((!canvas && !field) || !file) return;
  if (e.dataTransfer.files.length!==1 || !/\.(py|sh|bash)$/i.test(file.name) || file.size>512*1024)
    return notify('Drop a single .py, .sh or .bash file up to 512 KB.');
  const kind=/\.py$/i.test(file.name)?'studio.python':'studio.bash';
  if (field && kind!==scriptType(task())) return notify('Drop the script onto a matching block or the task canvas.');
  const index=slot(e), play=current(), old=task();
  try {
    const text=await file.text();
    if (!text.trim() || text.includes('\0')) return notify('Choose a nonempty text script.');
    if (busy || play!==current() || old!==task()) return;
    if (field) {
      if (field.value && !confirm('Replace the current script with '+file.name+'?')) return;
      referenceView.set(field,text);
      field.dispatchEvent(new Event('input'));
    } else addModule(kind,index,{text,name:file.name});
  } catch (error) {report(error);}
});

function libraryControls(container,imports) {
  async function refresh(forget) {
    const opener=$('#deps-dialog');
    try {
      const result=await api('refresh',forget?{forget}:{});
      setCatalog(result);
      if (doc) {renderFlow();inspect();}
      opener.close();
      notify(result.warnings?.length?result.warnings.join('\n'):forget?'Removed the library path from Studio.':'Refreshed component list.');
    } catch (e) {report(e);}
  }
  const header=el('div','row import-controls');
  header.append(el('strong','','Local libraries'),button('Refresh modules',null,()=>refresh()));
  container.append(header);
  for (const [id,path] of Object.entries(imports || {})) {
    const entry=el('div','row imported');
    entry.append(el('code','fqcn',path),button('Forget path','close',()=>{
      if (confirm('Forget this library in Studio? Files and requirements on disk will be kept.')) refresh(id);
    }));
    container.append(entry);
  }
  if (!Object.keys(imports || {}).length) container.append(el('small','help','No manually added library paths.'));
}

start().catch(err=>{setBusy(false);report(err);});
