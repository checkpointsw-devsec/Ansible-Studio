'use strict';

// Script blocks are standard Ansible tasks. Studio never runs imported code.
const scriptKeywords=['delegate_to','run_once','register'];
function networkPlay(play) {
  const connection=play.vars?.ansible_connection || play.connection;
  return /^(?:ansible\.netcommon\.)?(?:httpapi|network_cli|netconf)$/.test(connection) ||
    ((!connection || connection==='default') &&
      Object.keys(checkPointLibraries).some(name=>play.vars?.ansible_network_os===name+'.checkpoint'));
}
function createScriptTask(item,kind,source) {
  if(kind==='studio.python') {
    item.module='ansible.builtin.command';
    item.args={argv:['python3','-'],stdin:source?.text??'print("Hello from Python")\n'};
  } else {
    item.module='ansible.builtin.shell';
    item.args={executable:'/bin/bash',cmd:source?.text??'set -euo pipefail\necho "Hello from Bash"\n'};
  }
  if(source) item.name='Run '+source.name;
  if(networkPlay(current())) item.extras.delegate_to='localhost';
}
function scriptTarget(item) {
  if(!Object.hasOwn(item.extras,'delegate_to')) return 'hosts';
  return item.extras.delegate_to==='localhost'?'controller':'delegate';
}
function scriptCaption(item) {
  const target=scriptTarget(item);
  const where=target==='controller'?'Controller':target==='hosts'?'Play hosts':
    referenceView.plain(item.extras.delegate_to) || 'Choose a host';
  return item.module+' · '+where+(item.extras.run_once===true?' · Once per batch':'');
}
function updateScriptCaption(item) {
  const card=$('#steps .chosen .fqcn');
  if(item===task() && card) card.textContent=restAPI.isTask(item)?restAPI.caption(item):scriptCaption(item);
}
function scriptSettings(item) {
  const group=el('div','script-settings');
  const label=el('label','','Run on');
  label.htmlFor='script-target';
  const select=el('select');
  select.id=label.htmlFor;
  select.add(new Option('Play hosts','hosts'));
  select.add(new Option('Controller / AWX execution environment','controller'));
  select.add(new Option('Another host','delegate'));
  select.value=scriptTarget(item);
  select.onchange=()=>{
    track();
    if(select.value==='hosts') delete item.extras.delegate_to;
    else item.extras.delegate_to=select.value==='controller'?'localhost':'';
    updateScriptCaption(item);
    inspect();
    document.getElementById(select.value==='delegate'?'extras-delegate_to':'script-target')?.focus();
  };
  group.append(label,select);
  if(select.value==='delegate') {
    const field=makeField(item,'extras','delegate_to',{required:true},
      {label:'Delegate to',placeholder:'Inventory host or address'});
    const input=field.querySelector('#extras-delegate_to');
    input.setAttribute('list','inventory-targets');
    input.addEventListener('input',()=>updateScriptCaption(item));
    group.append(field);
  } else if(select.value==='hosts' && networkPlay(current())) {
    group.append(el('div','notice','This connection cannot run local programs. Choose the controller or delegate to a Linux host.'));
  }
  if(item.extras.run_once!=null && typeof item.extras.run_once!=='boolean') {
    group.append(makeField(item,'extras','run_once',keywords.run_once,{label:'Run once per batch'}));
  } else {
    const once=el('input');
    once.id='script-once';once.type='checkbox';
    once.checked=item.extras.run_once===true;
    once.onchange=()=>{
      track();
      item.extras.run_once=once.checked;
      updateScriptCaption(item);
    };
    const check=el('label','script-once');
    check.append(once,el('span','','Run once per host batch'));
    group.append(check);
  }
  if(select.value!=='hosts') group.append(el('small','help','Delegated tasks run for each play host unless you select Run once.'));
  return group;
}
function scriptResult(item,kind) {
  const field=makeField(item,'extras','register',{},{
    label:'Save result as',placeholder:kind==='studio.python'?'Optional, e.g. python_result':'Optional, e.g. bash_result',
    suggest:true
  });
  const input=field.querySelector('#extras-register');
  const hint=el('small','help');
  const refresh=()=>{
    const name=input.value.trim();
    const problem=scriptResultError(item);
    hint.classList.toggle('error',!!problem);
    hint.textContent=problem || (!name?'Give the result a name to use its output in later tasks.':
      (item.extras.loop!=null || item.extras.with_items!=null)?'Later tasks can use '+name+'.results.':
      'Later tasks can use '+name+'.stdout, '+name+'.stderr and '+name+'.rc.');
    input.setCustomValidity(problem);
  };
  input.addEventListener('input',refresh);
  refresh();
  field.append(hint);
  return field;
}
function scriptResultError(item) {
  const key=item.extras.register;
  if(key!=null && !/^[A-Za-z_][A-Za-z0-9_]*$/.test(key))
    return 'Use a result name beginning with a letter or underscore, followed by letters, digits or underscores.';
  return '';
}

function scriptType(task) {
  const a = task.args;
  if (!/^(?:ansible\.(?:legacy|builtin)\.)?(?:command|shell)$/.test(task.module)) return '';
  if (short(task.module)==='command' && Array.isArray(a?.argv) && a.argv.length===2 &&
      a.argv[1]==='-' && /(?:^|\/)python3?$/.test(a.argv[0]) && typeof a.stdin==='string') return 'studio.python';
  if (short(task.module)==='shell' && a?.executable==='/bin/bash' && typeof a.cmd==='string') return 'studio.bash';
  return '';
}

function scriptFields(item,kind) {
  const python=kind==='studio.python';
  const field=makeField(item,'args',python?'stdin':'cmd',{required:true},
    {id:'script-body',script:true,label:python?'Python source':'Bash source'});
  const input=el('input');
  field.querySelector('textarea').title='Paste source code or drop a script file here';
  input.type='file'; input.accept=python?'.py':'.sh,.bash';
  input.hidden=true;
  const load=button('Load '+(python?'.py':'.sh')+' file',null,()=>input.click());
  input.onchange=async()=>{
    try {
      const file=input.files[0];
      if (!file) return;
      if (file.size>512*1024) return notify('Choose a script smaller than 512 KB.');
      const text=await file.text();
      if (item!==task() || !text.trim() || text.includes('\0')) return notify('Choose a text script.');
      const area=field.querySelector('textarea');
      referenceView.set(area,text);
      area.dispatchEvent(new Event('input'));
    } catch(err) { report(err); }
    finally { input.value=''; }
  };
  field.append(input,load,button('Expand editor',null,()=>editScript(field,python)),el('small','help','Ansible runs this code with '+(python?item.args.argv[0]:'/bin/bash')+'. The code is embedded in the task.'));
  return field;
}
