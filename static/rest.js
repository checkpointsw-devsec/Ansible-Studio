'use strict';

// The form edits native ansible.builtin.uri arguments. No Studio data goes into YAML.
const restAPI=(()=>{
  const isMap=value=>value!==null && typeof value==='object' && !Array.isArray(value);
  const methods=['GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS','TRACE','CONNECT'];
  const standard=['url','method','validate_certs','body','body_format','headers','status_code',
    'return_content','timeout','follow_redirects','use_proxy','use_netrc','force_basic_auth',
    'url_username','url_password','user','password'];
  const isTask=item=>/^(?:ansible\.(?:builtin|legacy)\.)?uri$/.test(item.module) && isMap(item.args);
  const isReference=text=>typeof text==='string' && /^\s*\{\{[\s\S]+\}\}\s*$/.test(text);
  const supportedPath=/^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*|\[(?:\d+|'[^']+'|"[^"]+")\])*$/;
  function resultName() {
    const play=current();
    const used=new Set([...Object.keys(play.vars || {}),...(play.pre_tasks || []),...play.tasks.flatMap(t=>t.children?[t,...t.children]:[t])]
      .map(t=>typeof t==='string'?t:t.extras?.register));
    let name='api_response';
    for(let i=2;used.has(name);i++) name='api_response_'+i;
    return name;
  }
  function create(item) {
    item.name='REST API';
    item.module='ansible.builtin.uri';
    item.args={url:'https://',method:'GET',validate_certs:true,return_content:true,
      status_code:[200],timeout:30,follow_redirects:'none',use_netrc:false};
    item.extras.register=resultName();
    if(networkPlay(current())) item.extras.delegate_to='localhost';
  }
  function caption(item) {
    return referenceView.plain(item.args.method || 'GET')+' · '+scriptCaption(item);
  }
  function updateCard(item) {
    const label=$('#steps .chosen .fqcn');
    if(label && item===task()) label.textContent=caption(item);
  }
  function section(title,open=false) {
    const node=el('details','rest-section');
    node.open=open;
    node.append(el('summary','',title));
    return node;
  }
  function select(id,title,value,options,change) {
    const box=el('div','field rest-field'), label=el('label','',title), input=el('select');
    label.htmlFor=input.id=id;
    for(const entry of options) {
      const [key,name]=Array.isArray(entry)?entry:[entry,entry];
      input.add(new Option(name,key));
    }
    if(!Array.from(input.options).some(opt=>opt.value===value))
      input.add(new Option(referenceView.plain(value),value));
    input.value=value;
    input.onchange=()=>change(input.value);
    box.append(label,input);
    return box;
  }
  function check(item,key,title,def=false,object=item.args) {
    if(object[key]!=null && typeof object[key]!=='boolean')
      return makeField(item,object===item.args?'args':'extras',key,{type:'bool'},{label:title});
    const label=el('label','rest-check'), input=el('input');
    input.type='checkbox';input.id=(object===item.args?'args':'extras')+'-'+key;
    input.checked=object[key]??def;
    input.onchange=()=>{track();object[key]=input.checked;};
    label.append(input,el('span','',title));
    return label;
  }
  function argument(item,key,title,def,values) {
    return select('args-'+key,title,item.args[key]??def,values,value=>{
      track();item.args[key]=value;updateCard(item);
    });
  }
  function field(item,key,title,initial,write,options={}) {
    const box=el('div','field rest-field'), row=el('div','row'), label=el('label','',title);
    const input=el(options.lines?'textarea':'input');
    label.htmlFor=input.id='args-'+key;
    input.spellcheck=false;input.placeholder=options.placeholder || '';
    if(options.lines) input.rows=options.lines;
    if(options.json) input.dataset.json='true';
    const problem=el('small','help error');
    const invalids=invalid.get(item);
    referenceView.set(input,invalids?.get(input.id)??initial);
    row.append(label,el('div','spacer'));
    const binding=el('div','var-binding');
    binding.hidden=true;binding.dataset.bindingFor=input.id;
    function process() {
      try {
        write(referenceView.raw(input));
        invalid.get(item)?.delete(input.id);
        problem.textContent='';input.setCustomValidity('');
      } catch(err) {
        if(!invalid.has(item)) invalid.set(item,new Map());
        invalid.get(item).set(input.id,referenceView.raw(input));
        problem.textContent=err.message;input.setCustomValidity(err.message);
      }
      problem.hidden=!problem.textContent;
    }
    input.oninput=()=>{track(input);process();};
    variablePicker.bind(row,input,{kind:'args',key,label:title,type:'str'});
    box.append(row,input,binding,problem);
    if(invalids?.has(input.id)) process();
    else problem.hidden=true;
    return box;
  }
  function parseStatus(source) {
    const value=source.trim();
    if(isReference(value)) return value;
    const codes=value.replace(/^\[(.*)\]$/,'$1').split(',').map(s=>s.trim());
    if(!codes.every(c=>/^[1-5]\d\d$/.test(c))) throw Error('Use HTTP status codes separated by commas, e.g. 200, 201.');
    return [...new Set(codes.map(Number))];
  }
  function parseBody(source,format) {
    if(format==='raw' || isReference(source)) return source;
    let value;
    try {value=JSON.parse(source);} catch {throw Error('Use valid JSON, or choose a variable for the entire body.');}
    if(format==='form-multipart' && !isMap(value)) throw Error('Multipart fields must be a JSON object.');
    if(format==='form-urlencoded' && !isMap(value) &&
       !(Array.isArray(value) && value.every(pair=>Array.isArray(pair) && pair.length===2)))
      throw Error('Enter form fields as a JSON object or a list of name/value pairs.');
    // Pre-encoded JSON scalar text must stay serialized for uri.
    return format==='json' && !isMap(value) && !Array.isArray(value)?source:value;
  }
  function request(item) {
    const a=item.args, box=el('div','rest-request');
    const bar=el('div','rest-pair');
    const currentMethod=a.method??'GET';
    const custom=!methods.includes(currentMethod);
    const method=select('args-method','Method',custom?'custom':currentMethod,[...methods,['custom','Custom…']],value=>{
      track();
      a.method=value==='custom'?'':value;
      updateCard(item);
      if(custom || value==='custom') inspect().then(()=>$('#args-custom-method')?.focus());
    });
    const getScheme=value=>/^http:\/\//i.test(value)?'http':/^https:\/\//i.test(value)?'https':'';
    const scheme=select('rest-protocol','Protocol',getScheme(a.url)||(!a.url?'https':'auto'),
      [['https','HTTPS'],['http','HTTP'],['auto','From URL']],value=>{
        const text=referenceView.raw(input);
        const next=value==='auto'?text:(value+'://'+text.replace(/^https?:\/\//i,''));
        if(next!==text) {
          referenceView.set(input,next);editKey=null;input.dispatchEvent(new Event('input'));
        } else synchronize();
      });
    const protocol=scheme.querySelector('select');
    const url=field(item,'url','URL',a.url??'',source=>{
      const value=source.trim(), explicit=getScheme(value);
      if(explicit) protocol.value=explicit;
      else if(value.startsWith('{{')) protocol.value='auto';
      a.url=explicit || !value || protocol.value==='auto' || value.includes('://')?
        value:protocol.value+'://'+value;
      synchronize();
    },{placeholder:'https://api.example.com/v1/items?limit=10'});
    const input=url.querySelector('#args-url');
    input.onblur=()=>{if(a.url && !invalid.get(item)?.has(input.id)) referenceView.set(input,a.url);};
    const verify=check(item,'validate_certs','Validate server certificate',true);
    const checkbox=verify.querySelector('input[type="checkbox"]');
    const warning=el('div','notice');
    function synchronize() {
      const http=getScheme(a.url)==='http' || (!a.url && protocol.value==='http');
      if(checkbox) checkbox.disabled=http;
      warning.hidden=!http && (!checkbox || checkbox.checked);
      warning.textContent=http?'HTTP sends data without encryption. Use HTTPS for credentials.':
        'Server certificate verification is disabled for this request.';
    }
    checkbox?.addEventListener('change',synchronize);
    synchronize();
    bar.append(method,scheme);
    box.append(bar);
    if(custom) box.append(field(item,'custom-method','Custom HTTP method',currentMethod,source=>{
      a.method=source.trim();updateCard(item);
    },{placeholder:'e.g. PROPFIND'}));
    box.append(url,verify,warning);
    return box;
  }

  function body(item) {
    const a=item.args;
    const format=a.body_format??(a.body!=null?'raw':'none');
    const box=el('div','rest-body');
    const choice=select('args-body_format','Request body',format,[
      ['none','No body'],['json','JSON'],['form-urlencoded','Form URL encoded'],
      ['form-multipart','Multipart form'],['raw','Raw text / XML']
    ],value=>{
      track();
      if(value==='none') {
        delete a.body;delete a.body_format;
        invalid.get(item)?.delete('args-body');
      } else {
        a.body_format=value;
        if(a.body==null) a.body=value==='raw'?'':{};
        else if(value==='raw' && typeof a.body!=='string') a.body=JSON.stringify(a.body,null,2);
        else if(value!=='raw' && typeof a.body==='string') {
          try {a.body=parseBody(a.body,value);}
          catch {
            if(!invalid.has(item)) invalid.set(item,new Map());
            invalid.get(item).set('args-body',a.body);
          }
        }
      }
      inspect();
    });
    box.append(choice);
    if(format!=='none') {
      const raw=format==='raw' || isReference(format);
      const text=typeof a.body==='string'?a.body:JSON.stringify(a.body??{},null,2);
      box.append(field(item,'body',raw?'Body':'Body · JSON',text,source=>{
        a.body=parseBody(source,raw?'raw':format);
      },{lines:6,json:!raw,placeholder:raw?'Request content':'{"name":"example"}'}));
      if(!raw) box.append(el('small','help','Choose a variable for the body or select a value in the JSON to replace it.'));
    }
    return box;
  }
  function authMode(a) {
    if(a.url_username!=null || a.url_password!=null || a.user!=null || a.password!=null || a.force_basic_auth) return 'basic';
    if(typeof a.headers?.Authorization==='string' && /^Bearer (?:\{\{.*\}\})?$/.test(a.headers.Authorization)) return 'bearer';
    return 'none';
  }
  function credential(item,key,title,initial,write) {
    const box=field(item,key,title,initial,source=>{
      const name=source.trim();
      if(!name) {write('');return;}
      if(!isReference(name) && !supportedPath.test(name))
        throw Error('Choose a variable or enter its name. Store credentials in AWX or a vault.');
      write(isReference(name)?name:'{{ '+name+' }}');
    },{placeholder:'Choose a variable or enter its name'});
    box.append(el('small','help','Variable name only. The secret stays in your inventory, vault or AWX.'));
    return box;
  }
  const sensitiveHeader=/^(?:(?:proxy-)?authorization|cookie|x-chkp-sid|(?:x-)?(?:api[-_]?key|auth[-_]?token|access[-_]?token))$/i;
  function headers(item,mode) {
    const a=item.args;
    const box=el('div','rest-headers');
    if(a.headers!=null && !isMap(a.headers)) {
      box.append(makeField(item,'args','headers',{type:'dict'},{label:'Headers',remove:true}));
      return box;
    }
    const pairs=Object.entries(a.headers||{}).filter(([key])=>mode!=='bearer' || key!=='Authorization');
    const rows=el('div','rest-pairs');
    const update=()=>{
      const values={};
      const seen=new Set();
      if(mode==='bearer') {
        values.Authorization=a.headers.Authorization;
        seen.add('authorization');
      }
      for(const pair of pairs) {
        const [name,value]=pair;
        if(!name && !value) continue;
        if(!name || /[\s:\r\n]/.test(name)) throw Error('Use a header name without spaces or colons.');
        if(seen.has(name.toLowerCase())) throw Error('Use each header name only once.');
        if(typeof value==='string' && /[\r\n]/.test(value)) throw Error('Use a single line for the header value.');
        seen.add(name.toLowerCase());
        Object.defineProperty(values,name,{value,enumerable:true,writable:true,configurable:true});
      }
      if(seen.size) a.headers=values;
      else delete a.headers;
    };
    const error=el('small','help error');
    const advice=el('small','help','Link session IDs, API keys and tokens to variables. Values typed directly here are saved in the playbook.');
    const protectedHeader=()=>pairs.some(([key])=>sensitiveHeader.test(key));
    advice.hidden=!protectedHeader();
    function apply() {
      advice.hidden=!protectedHeader();
      if(!advice.hidden && item.extras.no_log==null) {
        const hide=box.closest('details')?.querySelector('#extras-no_log');
        if(hide?.type==='checkbox') {
          item.extras.no_log=true;
          hide.checked=true;
        }
      }
      try {
        update();
        invalid.get(item)?.delete('rest-headers');
        error.textContent='';
      } catch(err) {
        if(!invalid.has(item)) invalid.set(item,new Map());
        invalid.get(item).set('rest-headers',structuredClone(pairs));
        error.textContent=err.message;
      }
    }
    const unsaved=invalid.get(item)?.get('rest-headers');
    if(unsaved) pairs.splice(0,pairs.length,...structuredClone(unsaved));
    const draw=()=>{
      rows.replaceChildren();
      pairs.forEach((pair,index)=>{
        const line=el('div','rest-header');
        const key=el('input');
        key.setAttribute('aria-label','Header name '+(index+1));
        key.placeholder='Header name';key.value=pair[0];
        key.oninput=()=>{track(key);pair[0]=key.value.trim();apply();};
        const remove=button('Remove header','trash',()=>{
          track();pairs.splice(index,1);apply();draw();
        });
        const top=el('div','row');
        top.append(key,remove);
        const value=field(item,'header-'+index,'Value',pair[1],source=>{
          pair[1]=source;apply();
        },{placeholder:'Text or variable'});
        line.append(top,value);
        rows.append(line);
      });
      if(unsaved) apply();
      variablePicker.refresh();
    };
    const add=button('Add header',null,()=>{
      pairs.push(['','']);draw();rows.lastElementChild.querySelector('input').focus();
    });
    add.id='rest-add-header';add.prepend(icon('plus'));
    if(pairs.length) draw();
    box.append(rows,error,advice,add);
    return box;
  }
  function authentication(item) {
    const a=item.args, mode=authMode(a);
    const group=section('Headers & authentication',mode!=='none' || !!a.headers || invalid.get(item)?.has('rest-headers'));
    const options=[['none','None / custom headers'],['basic','Basic or Digest']];
    const hasHeader=Object.keys(a.headers||{}).some(k=>k.toLowerCase()==='authorization');
    if(mode==='bearer' || (!hasHeader && (a.headers==null || isMap(a.headers)))) options.push(['bearer','Bearer token']);
    const picker=select('rest-auth','Authentication',mode,options,next=>{
      track();
      if(mode==='basic') {
        for(const key of ['url_username','url_password','user','password','force_basic_auth']) {
          delete a[key];invalid.get(item)?.delete('args-'+key);
        }
      } else if(mode==='bearer') {
        delete a.headers.Authorization;
        if(!Object.keys(a.headers).length) delete a.headers;
        invalid.get(item)?.delete('args-bearer');
      }
      if(next==='basic') Object.assign(a,{url_username:'',url_password:'',force_basic_auth:true});
      if(next==='bearer') a.headers={...a.headers,Authorization:'Bearer {{ api_token }}'};
      if(next!=='none' && item.extras.no_log==null) item.extras.no_log=true;
      inspect();
    });
    group.append(picker);
    if(mode==='basic') {
      const user=a.user!=null?'user':'url_username';
      const password=a.password!=null?'password':'url_password';
      group.append(makeField(item,'args',user,{}, {label:'Username',suggest:true}),
        credential(item,password,'Password variable',a[password]??'',value=>{a[password]=value;}),
        check(item,'force_basic_auth','Send Basic credentials on the first request'));
    }
    if(mode==='bearer') {
      group.append(credential(item,'bearer','Token variable',a.headers.Authorization.slice(7),value=>{
        a.headers.Authorization='Bearer '+value;
      }));
    }
    group.append(headers(item,mode),check(item,'no_log','Hide request and response in job logs',false,item.extras));
    return group;
  }

  function response(item) {
    const box=el('div','rest-response');
    const result=makeField(item,'extras','register',{},{
      label:'Save response as',placeholder:'e.g. api_response',suggest:true
    });
    const input=result.querySelector('#extras-register');
    const hint=el('small','help');
    const refresh=()=>{
      const name=input.value.trim();
      const error=scriptResultError(item);
      hint.classList.toggle('error',!!error);
      hint.textContent=error || (!name?'Give the response a name to use it in another task.':
        Object.keys(item.extras).some(k=>k==='loop' || k.startsWith('with_'))?
        'Use '+name+'.results in later tasks.':
        'Later tasks can use '+name+'.status, '+name+'.json and '+name+'.content.');
      input.setCustomValidity(error);
    };
    input.addEventListener('input',refresh);
    refresh();
    result.append(hint);
    const codes=item.args.status_code??[200];
    const status=field(item,'status_code','Successful status codes',
      Array.isArray(codes)?codes.join(', '):codes,value=>{item.args.status_code=parseStatus(value);},
      {placeholder:'200, 201, 204'});
    box.append(result,status,check(item,'return_content','Include response text'));
    return box;
  }
  function settings(item,schema) {
    const ui=el('div','rest-settings');
    const advanced=section('Connection & advanced options',Object.keys(item.args).some(key=>!standard.includes(key)));
    const target=scriptSettings(item);
    const timeout=makeField(item,'args','timeout',{type:'int',default:30},
      {label:'Timeout (seconds)',placeholder:'30',suggest:true});
    const redirects=argument(item,'follow_redirects','Follow redirects','safe',[
      ['none','Never'],['safe','Safe methods only'],['all','All methods'],['urllib2','Standard library policy']
    ]);
    advanced.append(timeout,redirects,check(item,'use_proxy','Use proxy settings',true),
      check(item,'use_netrc','Use credentials from .netrc',true),
      el('small','help','Add ca_path for a private CA or client_cert and client_key for mutual TLS.'),
      optionFields(item,'args',schema,standard));
    const extra=section('Task keywords',Object.keys(item.extras).some(k=>![...scriptKeywords,'no_log'].includes(k)));
    extra.append(optionFields(item,'extras',keywords,[...scriptKeywords,'no_log']));
    ui.append(request(item),authentication(item),body(item),
      el('h3','','Response'),response(item),target,advanced,extra);
    const fields=invalid.get(item);
    for(const input of ui.querySelectorAll('input,textarea')) {
      const parent=input.closest('details');
      if(parent && fields?.has(input.id)) parent.open=true;
    }
    return ui;
  }
  function urlError(source) {
    const url=String(source??'').trim();
    const message='Enter a complete HTTP or HTTPS URL, or link a URL variable.';
    if(url.startsWith('{{') && url.includes('}}')) return '';
    const sample=url.replace(/\{\{[\s\S]*?\}\}/g,'80');
    if(!/^https?:\/\/[^/\s?#]+/i.test(sample) || /[\s\\]/.test(sample)) return message;
    if(/^https?:\/\/[^/?#]*@/i.test(sample))
      return 'Remove credentials from the URL and use the authentication fields.';
    // A templated suffix or partial IP address cannot be parsed until Ansible renders it.
    if(sample===url) {
      try {new URL(url);} catch {return message;}
    }
    return '';
  }
  function validate(item) {
    const a=item.args;
    const problem=urlError(a.url??item.extras.args?.url);
    if(problem) return problem;
    if(a.method!=null && !isReference(a.method) && !/^[!#$%&'*+.^_\x60|~0-9A-Za-z-]+$/.test(a.method))
      return 'Enter an HTTP method without spaces, or choose a variable.';
    if(a.src!=null && a.body!=null) return 'Choose either a request body or a source file.';
    if(typeof a.timeout==='number' && a.timeout<=0) return 'Enter a positive timeout in seconds.';
    if(a.url_username==='' || a.user==='') return 'Enter a username or choose a username variable.';
    if(a.url_password==='' || a.password==='') return 'Choose a password variable.';
    if(a.headers?.Authorization==='Bearer ') return 'Choose a token variable.';
    if(scriptTarget(item)==='delegate' && !String(item.extras.delegate_to??'').trim())
      return 'Enter a host for the request or change Run on.';
    return scriptResultError(item);
  }
  // Parse only object keys and array indices. Methods like "items" need
  // bracket notation to avoid resolving to a dictionary method in Jinja.
  function jsonSuffix(input) {
    let path=input.trim().replace(/^\./,'');
    if(!path || path.length>512) throw Error('Enter a JSON field, e.g. data[0].name.');
    let suffix='';
    while(path) {
      const match=/^(?:\[([0-9]+)\]|\['([^'\\{}\r\n]+)'\]|\["([^"\\{}\r\n]+)"\]|([A-Za-z_][\w-]*))/.exec(path);
      if(!match) throw Error('Use field names, dots and array indices, e.g. items[0].name.');
      const key=match[2]??match[3]??match[4];
      if(key===undefined) {
        const index=Number(match[1]);
        if(!Number.isSafeInteger(index)) throw Error('Use a smaller array index.');
        suffix+='['+index+']';
      }
      else if(key.startsWith('__')) throw Error('Choose a data field.');
      else if(match[4] && !key.includes('-') &&
              !/^(?:items|get|keys|values|update|copy|clear|pop|popitem|setdefault|fromkeys)$/.test(key))
        suffix+='.'+key;
      else suffix+="['"+key.replace(/'/g,"\\'")+"']";
      path=path.slice(match[0].length);
      if(path.startsWith('.')) {
        path=path.slice(1);
        if(!path || path.startsWith('[')) throw Error('Enter a field name after the dot.');
      } else if(path && !path.startsWith('[')) throw Error('Separate field names with a dot.');
    }
    return suffix;
  }
  return {isTask,create,caption,resultName,settings,validate,parseBody,parseStatus,jsonSuffix,urlError};
})();
if(typeof module==='object' && module.exports) module.exports=restAPI;
