'use strict';

// Static hints for the editor. Resolve only literal data and simple variable paths.
// There is deliberately no template engine, Python evaluation or module execution.
const buildVariableIndex = (() => {
  const HIDDEN = '••••••';
  const IDENTIFIER = /^[A-Za-z_]\w*$/;
  const MAX_ROWS = 8000, MAX_VISITS = 24000, MAX_DEPTH = 10, MAX_ITEMS = 128;
  const METHODS = new Set(['get','items','keys','values','update','copy','clear','pop',
    'popitem','setdefault','fromkeys']);
  const has = (obj,key) => obj != null && Object.hasOwn(obj,key);
  const object = v => v !== null && typeof v === 'object';
  const type = v => v == null ? 'null' : Array.isArray(v) ? 'list' : object(v) ? 'mapping' : typeof v;
  const brief = (text,n=100) => {
    const s = String(text).replace(/\s+/g,' ').trim();
    return s.length > n ? s.slice(0,n-1)+'…' : s;
  };
  const PROTECTED = /(?:^|[^a-z0-9])(?:vault|pass(?:word|wd|phrase|code)?|credentials?|tokens?|secrets?|(?:api|private|access|secret|signing)[_-]?key)(?:$|[^a-z0-9])/i;
  const unsafeKey = key => ['__proto__','prototype','constructor'].includes(key);
  const CREDENTIAL_LITERAL=/-----BEGIN [^\n]*PRIVATE KEY|:\/\/[^/\s@]+:[^/\s@]+@/;
  function protectedName(name,value) {
    const key=String(name).replace(/([a-z])([A-Z])/g,'$1_$2');
    if (typeof value === 'boolean' && /(?:^|_)(?:use|enable)_/i.test(key)) return false;
    return PROTECTED.test(key);
  }
  function sensitive(name,value) {
    if (protectedName(name,value)) return true;
    if (typeof value==='string' && /\{[{%#]/.test(value) && PROTECTED.test(value)) return true;
    return typeof value==='string' && CREDENTIAL_LITERAL.test(value);
  }
  function validVariableValue(name,value,creating) {
    const seen=new Set();
    let remaining=MAX_VISITS;
    function valid(key,v,depth) {
      if (--remaining<0 || depth>64 || unsafeKey(key) || v===HIDDEN) return false;
      if(creating) {
        if(typeof v==='string' && CREDENTIAL_LITERAL.test(v)) return false;
        if(protectedName(key,v) && v!==null && v!=='' &&
          !(typeof v==='string' && /^\s*\{\{\s*[a-zA-Z_(](?:(?!\{\{|\}\})[\s\S])*\}\}\s*$/.test(v))) return false;
      } else if(sensitive(key,v)) return false;
      if (!object(v)) return v===null || typeof v==='string' || typeof v==='boolean' || Number.isFinite(v);
      if (seen.has(v)) return false;
      seen.add(v);
      for (const k of Object.keys(v)) if (!valid(k,v[k],depth+1)) return false;
      seen.delete(v);
      return true;
    }
    return valid(name,value,0);
  }
  // An existing protected value may be a masked preview. Only creation can use
  // an explicit credential reference without reading the original definition.
  const canEditValue=(name,value)=>validVariableValue(name,value,false);
  function field(key) {
    return IDENTIFIER.test(key) && !METHODS.has(key) && !key.startsWith('__')
      ? '.'+key : "['"+key.replace(/\\/g,'\\\\').replace(/'/g,"\\'")+"']";
  }
  function simplePath(text,allowSort=false) {
    if (typeof text !== 'string' || text.length>2048) return;
    const match = /^\s*\{\{\s*([A-Za-z_]\w*)(.*?)\}\}\s*$/s.exec(text);
    if (!match) return;
    let rest = match[2].trim();
    const keys = [];
    // Read literal bracket subscripts, never arbitrary expressions or function calls.
    while (rest && keys.length < MAX_DEPTH) {
      const part = /^(?:\.([A-Za-z_]\w*)|\[\s*(?:(\d+)|'([^'\\]*)'|"([^"\\]*)")\s*\])/.exec(rest);
      if (!part) break;
      // Dot access can resolve a mapping method instead of a key. Only bracket
      // notation is unambiguous for those names, and a list index must be numeric.
      if (part[1] && (METHODS.has(part[1]) || part[1].startsWith('__'))) return;
      keys.push(part[2]===undefined ? part[1] ?? part[3] ?? part[4] : Number(part[2]));
      rest = rest.slice(part[0].length).trim();
    }
    if (rest && !(allowSort && /^\|\s*sort(?:\(\s*attribute\s*=\s*(?:'[\w.]+'|"[\w.]+")\s*\))?$/.test(rest))) return;
    return {root:match[1], keys, sorted:!!rest};
  }
  function describe(value,protectedValue=false,hasValue=true) {
    if (protectedValue || value === HIDDEN) {
      return {type:'unknown',status:'masked',preview:hasValue?'Hidden':'Empty · protected'};
    }
    if (value === undefined) return {type:'unknown',status:'runtime',preview:'At runtime'};
    if (value === null) return {type:'null',status:'empty',preview:'Null'};
    if (typeof value === 'string') {
      if (!value.trim()) return {type:'string',status:'empty',preview:'Empty text'};
      if (/\{[{%#]/.test(value)) {
        return {type:'unknown',status:'expression',preview:'Computed at runtime'};
      }
    }
    if (object(value)) {
      const size=Array.isArray(value)?value.length:Object.keys(value).length;
      return {type:type(value),status:size?'set':'empty',
        preview:size+(Array.isArray(value)?' item':' field')+(size===1?'':'s')};
    }
    return {type:type(value),status:'set',preview:brief(value)};
  }
  // Only advertise Ansible's result fields. Never inspect a script body or
  // fabricate example values, JSON keys, or a first iteration of a dynamic loop.
  const commandFields={stdout:'string',stderr:'string',rc:'number',
    stdout_lines:'list',stderr_lines:'list',changed:'boolean'};
  // URI response headers are individual, normalized keys. There is no
  // general .headers object. JSON can be a mapping, list or scalar.
  const uriFields={status:'number',json:'unknown',content:'string',msg:'string',
    url:'string',elapsed:'number',redirected:'boolean',cookies:'mapping',
    cookies_string:'string',changed:'boolean'};
  const uriNotes={
    json:'Parsed JSON response, when available',
    content:'Enable return_content to include the response text',
    path:'Downloaded file path when dest is set',
    cookies:'Response cookies, when available',
    cookies_string:'Cookie header for later requests, when available'
  };
  const loopFields={results:'list',changed:'boolean'};
  const ancestors=play=>play.outerLoops ?? (play.outerLoop?[play.outerLoop]:[]);
  function playRecords(play,path,selected) {
    const items=[], task=play.tasks?.[selected];
    const add=(name,value,scope,owner,extra={})=>{
      if (IDENTIFIER.test(name)) items.push({name,value,source:path,scope,owner,
        applicable:true,draft:!!play.draft,...extra});
    };
    const vars=(values,scope,owner,extra)=>{
      if (!object(values) || Array.isArray(values)) return;
      for(const [name,value] of Object.entries(values)) add(name,value,scope,owner,extra);
    };
    vars(play.vars,'play',play.name || 'Current play',{inline:!play.readonly && !play.vars_readonly});
    const before=[...(play.pre_tasks || []),...(play.tasks || []).slice(0,selected)];
    for(const t of before) {
      const owner=t.name || t.module || 'Earlier task';
      const reg=t.extras?.register;
      if (typeof reg === 'string') {
        const protectedResult=!!t.extras.no_log || sensitive(reg);
        const info={note:'Registered by an earlier task',secret:protectedResult};
        const action=/^(?:ansible\.(?:builtin|legacy)\.)?(command|shell|uri)$/.exec(t.module)?.[1];
        // URI field names describe the public module interface, even for
        // no_log requests. No request URLs, headers or payloads are copied.
        if(action && (!protectedResult || action==='uri')) {
          const looped=Object.keys(t.extras).some(k=>k==='loop' || k.startsWith('with_'));
          if(looped) info.outputs=loopFields;
          else if(action==='uri') {
            info.outputs=t.args?.dest || t.extras.args?.dest?{...uriFields,path:'string'}:uriFields;
            info.outputNotes=uriNotes;
          } else info.outputs=commandFields;
        }
        add(reg,undefined,'registered',protectedResult?'Protected task':owner,info);
      }
      if (/^(?:ansible\.(?:builtin|legacy)\.)?set_fact$/.test(t.module) && object(t.args)) {
        const {cacheable,...facts}=t.args;
        vars(facts,'task',owner,{note:'Earlier set_fact · depends on task execution',secret:!!t.extras?.no_log});
      }
    }
    let protectedGroup=false;
    for (const group of ancestors(play)) {
      protectedGroup ||= !!group.extras?.no_log;
      vars(group.extras?.vars,'task',protectedGroup?'Protected task':group.name || 'Outer loop',
        {secret:protectedGroup});
    }
    if (task) {
      const secret=protectedGroup || !!task.extras?.no_log;
      vars(task.extras?.vars,'task',secret?'Protected task':task.name || 'Current task',
        {secret,inline:!play.readonly && !task.readonly});
    }
    return items;
  }
  function runtimeRows(records) {
    const available=new Set(records.filter(r=>r.applicable!==false).map(r=>r.name));
    return ['inventory_hostname','ansible_host','ansible_user','ansible_facts','group_names',
      'groups','hostvars','playbook_dir','ansible_play_hosts','omit'].filter(n=>!available.has(n))
      .map(name=>({name,source:'Ansible',scope:'builtin',owner:'Runtime',applicable:true}));
  }
  // Aggregate iteration samples without exposing a single value as the loop's constant.
  function summarize(samples,total) {
    if (samples.some(s=>s.status==='masked')) return describe(HIDDEN);
    const previews=[...new Set(samples.map(s=>s.preview))];
    const statuses=new Set(samples.map(s=>s.status));
    const types=new Set(samples.map(s=>s.type));
    const missing=samples.length<total;
    const result={
      type:types.size===1?samples[0].type:'unknown',
      status:missing || statuses.size>1?'partial':samples[0].status,
      preview:brief(previews.slice(0,3).join(' · ')+(previews.length>3?' …':''))
    };
    if (missing) result.preview+=' ('+samples.length+'/'+total+' present)';
    return result;
  }

  // Keep the address of the raw definition independent of its rendered Jinja name.
  function childOf(address,data,key) {
    if (!address) return;
    return {record:address.record,keys:[...address.keys,Array.isArray(data)?Number(key):key]};
  }
  function editTarget({record,keys},value,management) {
    const base=record.inline?[record.name]:record.edit_path;
    if (!Array.isArray(base) || !base.length) return;
    const path=[...base,...keys];
    if (path.some(unsafeKey) || !canEditValue(path.at(-1),value)) return;
    if (record.inline) {
      const target={kind:record.scope,path,value};
      if(record.inlineOwner) target.owner=record.inlineOwner;
      return target;
    }
    const target={kind:'file',path,value,revision:record.revision ?? null};
    if(management) target.rootIndex=base.length-1;
    return target;
  }

  function buildVariableIndex({records=[],path='Playbook',play={},selected=0,management=false,onLimit}={}) {
    const rows=[], roots=new Map();
    const definitions=[...playRecords(play,path,selected),...records];
    for(const rec of definitions) {
      if (rec.applicable===false || typeof rec.name!=='string' || !IDENTIFIER.test(rec.name)) continue;
      if (!roots.has(rec.name)) roots.set(rec.name,[]);
      roots.get(rec.name).push(rec);
    }
    // Never guess Ansible precedence across different inventories, hosts or task scopes.
    const loopSources=new Map();
    function resolve(value,allowSort=false,binding) {
      const seen=new Set(), links=[];
      let ambiguous=false, sorted=false, address, inherited;
      function follow(input) {
        const ref=!management && simplePath(input,allowSort);
        if (!ref || seen.has(ref.root) || seen.size>=MAX_DEPTH) return input;
        // An outer item varies per iteration. Resolve its path against each sample
        // only for loop sources, without ever creating an editable definition.
        if(allowSort && !binding && loopSources.has(ref.root)) {
          inherited=ref.root;
          return input;
        }
        const choices=binding?.name===ref.root?[binding]:roots.get(ref.root);
        if(!choices?.length) return input;
        if(choices.length!==1) {
          ambiguous=true;
          return choices.some(r=>r.secret)?HIDDEN:input;
        }
        seen.add(ref.root);
        sorted ||= ref.sorted;
        const rec=choices[0];
        if(rec!==binding) links.push(rec);
        if(rec.secret || sensitive(rec.name,rec.value)) return HIDDEN;
        address={record:rec,keys:[]};
        let v=rec.value;
        for(const k of ref.keys) {
          v=follow(v);
          if(v===HIDDEN || sensitive(k,v?.[k])) return HIDDEN;
          if (!object(v) || Array.isArray(v)!==(typeof k==='number') || !has(v,k)) return input;
          address=childOf(address,v,k);
          v=v[k];
        }
        return follow(v);
      }
      const result=follow(value);
      return {value:result,links,ambiguous,sorted,address,inherited};
    }
    function loopSource(loop) {
      const data=resolve(loop,true);
      if(!data.inherited) return data;
      const parent=loopSources.get(data.inherited);
      if(!Array.isArray(parent.value)) return parent;
      const items=[], links=new Set(parent.links);
      let partial=parent.partial || parent.value.length>MAX_ITEMS;
      for(const value of parent.value.slice(0,MAX_ITEMS)) {
        const part=resolve(loop,true,{name:data.inherited,value});
        if(part.value===HIDDEN) return {value:HIDDEN,links:[]};
        if(!Array.isArray(part.value)) {partial=true;continue;}
        for(const link of part.links) links.add(link);
        data.sorted ||= part.sorted;
        const space=MAX_ITEMS-items.length;
        partial ||= part.value.length>space;
        items.push(...part.value.slice(0,space));
      }
      return {...data,links:[...links],partial,value:items.length || !partial?items:undefined};
    }
    let visits=0, truncated=false;
    const deferredChildren=[];
    function full() {
      if(visits<MAX_VISITS && rows.length<MAX_ROWS) return false;
      truncated=true;
      return true;
    }
    function walk(name,value,hidden,visit,address,depth=0,parents=new Set()) {
      if(full()) return;
      visits++;
      if(depth>MAX_DEPTH || name.length>1024) {truncated=true;return;}
      const resolved=hidden?{value:HIDDEN,links:[]}:resolve(value);
      const data=resolved.value;
      // An alias edits its own expression. Its children belong to the referenced object.
      visit(name,resolved,address,value);
      if (!object(data) || parents.has(data)) return;
      function children() {
        parents.add(data);
        for(const k of Object.keys(data)) {
          if(full()) break;
          if(/[\r\n\x00]/.test(k)) continue;
          const child=name+(Array.isArray(data)?'['+k+']':field(k));
          walk(child,data[k],sensitive(k,data[k]),visit,childOf(resolved.address || address,data,k),depth+1,parents);
        }
        parents.delete(data);
      }
      // Reserve space for each root before expanding a large list or mapping.
      if(management && depth===0) deferredChildren.push(children);
      else children();
    }
    function row(name,r,description,notes=[]) {
      const result={name,source:r.source || path,scope:r.scope,owner:r.owner || '',
        applicable:r.applicable===undefined?true:r.applicable,...description};
      if(r.draft) result.draft=true;
      if(r.enclosingLoop) result.enclosingLoop=true;
      const note=[r.note,...notes].filter(Boolean).join(' · ');
      if (note) result.note=note;
      return result;
    }

    let protectedLoop=false;
    for(const task of [...ancestors(play),play.tasks?.[selected]]) {
      const extras=task?.extras || {};
      protectedLoop ||= !!extras.no_log;
      const loop=extras.loop ?? extras.with_items;
      if(loop==null) continue;
      const varName=extras.loop_control?.loop_var || 'item';
      const loopData=protectedLoop?{value:HIDDEN,links:[]}:loopSource(loop);
      loopSources.set(varName,loopData);
      const source=loopData.links.at(-1);
      const context={scope:'loop',enclosingLoop:task!==play.tasks?.[selected],owner:protectedLoop?'Protected task':task.name || 'Current task',source:source?.source || path,
        draft:!!play.draft || loopData.links.some(r=>r.draft),applicable:true};
      const notes=['Loop in '+path];
      if(source) notes.push('From '+source.name);
      if(loopData.sorted) notes.push('Sorted at runtime');
      if(loopData.ambiguous) notes.push('Multiple possible sources');
      if(loopData.partial) notes.push('Partial sample of nested lists');
      const items=loopData.value;
      if (IDENTIFIER.test(varName) && Array.isArray(items) && items.length) {
        const sampleCount=Math.min(MAX_ITEMS,items.length);
        const fields=new Map();
        for(const entry of items.slice(0,sampleCount)) {
          walk(varName,entry,sensitive(varName,entry),(name,resolved)=>{
            if (!fields.has(name)) fields.set(name,{samples:[],files:new Set(),draft:false});
            const group=fields.get(name);
            group.samples.push(describe(resolved.value));
            for(const r of resolved.links) {
              if (r.source && r.source!==context.source) group.files.add(r.source);
              group.draft ||= !!r.draft;
            }
          });
        }
        notes.push((sampleCount<items.length?'First '+sampleCount+' of ':'')+items.length+
          (items.length===1?' item':' items'));
        for(const [name,field] of fields) {
          const via=field.files.size?'Values via '+[...field.files].join(', '):'';
          rows.push(row(name,{...context,draft:context.draft||field.draft},
            summarize(field.samples,sampleCount),[...notes,via]));
          if(rows.length>=MAX_ROWS) break;
        }
      } else if (IDENTIFIER.test(varName)) {
        const preview=Array.isArray(items)?describe([]):describe(items===HIDDEN?HIDDEN:undefined);
        if(Array.isArray(items)) preview.preview='No loop items';
        rows.push(row(varName,context,preview,notes));
      }
      const indexVar=extras.loop_control?.index_var;
      if(typeof indexVar==='string' && IDENTIFIER.test(indexVar)) {
        rows.push(row(indexVar,context,{...describe(undefined),type:'number'},['Loop index in '+path]));
      }
    }

    for (const rec of management?definitions:[...definitions,...runtimeRows(definitions)]) {
      if(full()) break;
      if(typeof rec.name!=='string' || !IDENTIFIER.test(rec.name)) continue;
      const hidden=rec.secret || sensitive(rec.name,rec.value);
      walk(rec.name,rec.value,hidden,(name,resolved,address,raw)=>{
        const target=resolved.links.at(-1);
        const origin=address.record;
        const notes=[];
        if(origin!==rec) notes.push(rec.name+' defined in '+rec.source);
        if(target) notes.push('Value via '+resolved.links.map(r=>r.name+' in '+r.source).join(' → '));
        if((roots.get(rec.name)?.length || 0)>1 || resolved.ambiguous) notes.push('Multiple possible definitions');
        const info=describe(resolved.value,hidden,rec.has_value!==false);
        if(resolved.ambiguous && info.status!=='masked') {
          info.status='partial';info.preview='Depends on the target';
        }
        const result=row(name,{...origin,applicable:rec.applicable,
          draft:rec.draft || origin.draft || resolved.links.some(link=>link.draft)},info,notes);
        if (info.status!=='masked' && (rec.inline || rec.edit_path)) {
          const edit=editTarget(address,raw,management);
          if (edit) result.edit=edit;
        }
        rows.push(result);
      },{record:rec,keys:[]});
      if(rec.outputs) {
        for(const [key,type] of Object.entries(rec.outputs)) {
          if(rows.length>=MAX_ROWS) break;
          const output=row(rec.name+'.'+key,rec,{...describe(undefined,hidden),type},[rec.outputNotes?.[key]]);
          if(key==='json') output.jsonPath=true;
          rows.push(output);
        }
      }
    }
    for(const expand of deferredChildren) expand();
    if(truncated) onLimit?.();
    return rows;
  }
  buildVariableIndex.canEditValue=canEditValue;
  buildVariableIndex.canCreateValue=(name,value)=>validVariableValue(name,value,true);
  return buildVariableIndex;
})();

if (typeof module==='object' && module.exports) {
  module.exports=buildVariableIndex;
  module.exports.buildVariableIndex=buildVariableIndex;
} else globalThis.buildVariableIndex=buildVariableIndex;
