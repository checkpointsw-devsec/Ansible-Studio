'use strict';
// node --test tests/variable-index.js
const {test}=require('node:test');
const assert=require('node:assert/strict');
const build=require('../static/variable-index');

const path='operations/objects.yml';
const definition=(name,value,props={})=>({
  name,value,scope:'overall',owner:'all',source:'group_vars/all/vars.yml',applicable:true,...props
});
const one=(rows,name)=>{
  const found=rows.filter(r=>r.name===name);
  assert.equal(found.length,1,'Expected one row for '+name);
  return found[0];
};

test('shows values, types, sources and scopes without conflating false and zero with empty',()=>{
  const rows=build({path,play:{name:'Check',vars:{a:false,b:0,c:null,d:'',e:[],f:{},g:'Hello'}}});
  for (const [k,v] of [['a','false'],['b','0'],['g','Hello']]) {
    const row=one(rows,k);
    assert.equal(row.status,'set');
    assert.equal(row.preview,v);
    assert.equal(row.scope,'play');
    assert.equal(row.source,path);
    assert.equal(row.owner,'Check');
  }
  for(const name of ['c','d','e','f']) assert.equal(one(rows,name).status,'empty');
  assert.equal(one(rows,'e').type,'list');
  assert.equal(one(rows,'a').type,'boolean');
  assert.equal(one(rows,'b').type,'number');
  assert.equal(one(rows,'f').type,'mapping');
});

test('maps aliases to the originating file and uses Jinja-compatible keys',()=>{
  const rows=build({path,records:[
    definition('resource_name_map',{main:'Site', 'net-base':'Branch',items:['entry'], "a'b":'Quote'}),
    definition('n','{{ resource_name_map }}',{scope:'play',source:'vars/checkpoint.yml',draft:true}),
    definition('derived',"{{ n['net-base'] }}")
  ]});
  const alias=one(rows,"n['net-base']");
  assert.equal(alias.preview,'Branch');
  assert.equal(alias.scope,'overall');
  assert.equal(alias.source,'group_vars/all/vars.yml');
  assert.match(alias.note,/n defined in vars\/checkpoint.yml/);
  assert.equal(alias.draft,true);
  assert.equal(one(rows,'n.main').preview,'Site');
  assert.equal(one(rows,"n['items'][0]").preview,'entry');
  assert.equal(one(rows,"n['a\\'b']").preview,'Quote');
  assert.equal(one(rows,'derived').preview,'Branch');
  assert.equal(one(rows,'n').source,'vars/checkpoint.yml');
});

test('loop hints show multiple samples, nested interfaces, aliases and sparse keys',()=>{
  const records=[
    definition('resource_name_map',{isp1:'One',isp2:'Two'}),
    definition('n','{{ resource_name_map }}',{scope:'play',source:'vars/checkpoint.yml'}),
    definition('checkpoint_isp_hosts',[
      {name:'{{ n.isp1 }}',interfaces:[{subnet4:'192.0.2.11'},{subnet4:'192.0.2.12'}]},
      {name:'{{ n.isp2 }}',interfaces:[{subnet4:'192.0.2.21'}]}
    ],{scope:'play',source:'vars/objects.yml'})
  ];
  const extras={loop:'{{ checkpoint_isp_hosts }}',loop_control:{loop_var:'isp',index_var:'i'}};
  const rows=build({path,records,play:{tasks:[{name:'Create ISPs',extras}]}});
  const row=one(rows,'isp.interfaces[0].subnet4');
  assert.equal(row.scope,'loop');
  assert.equal(row.source,'vars/objects.yml');
  assert.equal(row.owner,'Create ISPs');
  assert.match(row.note,/operations\/objects.yml/);
  assert.match(row.preview,/192\.0\.2\.11.*192\.0\.2\.21/);
  assert.equal(row.status,'set');
  assert.match(one(rows,'isp.name').preview,/One.*Two/);
  assert.match(one(rows,'isp.name').note,/group_vars\/all\/vars.yml/);
  assert.equal(one(rows,'isp.interfaces').type,'list');
  assert.equal(one(rows,'isp.interfaces[1].subnet4').status,'partial');
  assert.equal(one(rows,'i').status,'runtime');
  assert.ok(!rows.some(r=>r.name==='item'));
});

test('supports an ordinary item loop, a sort filter, and a dynamic loop without executing it',()=>{
  const play={vars:{all_hosts:[{ip_version:6},{ip_version:4}]},tasks:[
    {extras:{loop:[{enabled:false}]}},
    {extras:{loop:"{{ all_hosts | sort(attribute='ip_version') }}",loop_control:{loop_var:'hostobj'}}},
    {extras:{loop:"{{ lookup('file', 'unknown') }}" }}
  ]};
  assert.equal(one(build({play,path}),'item.enabled').preview,'false');
  const ip=one(build({play,path,selected:1}),'hostobj.ip_version');
  assert.match(ip.note,/Sorted at runtime/);
  assert.match(ip.preview,/6/);
  assert.match(ip.preview,/4/);
  assert.equal(one(build({play,path,selected:2}),'item').status,'runtime');
});

test('samples nested loop lists across outer items, including aliases and inherited variables',()=>{
  const sites={name:'Sites',extras:{loop:'{{ sites }}',loop_control:{loop_var:'site',index_var:'site_idx'},
    vars:{category:'staging'}}};
  const services={name:'Services',extras:{loop:'{{ service_list }}',loop_control:{loop_var:'service'}}};
  const records=[definition('sites',[
    {name:'East',services:[{name:'HTTP',ports:[80,8080]}]},
    {name:'West',services:[{name:'HTTPS',ports:[443]}]}
  ],{draft:true})];
  const play={vars:{service_list:'{{ site.services }}'},outerLoops:[sites,services],outerLoop:services,
    tasks:[{extras:{with_items:"{{ service['ports'] }}",loop_control:{loop_var:'port'}}}]};
  const rows=build({path,play,records});
  assert.equal(one(rows,'site.name').preview,'East · West');
  assert.equal(one(rows,'site_idx').type,'number');
  assert.equal(one(rows,'service.name').preview,'HTTP · HTTPS');
  assert.equal(one(rows,'port').preview,'80 · 8080 · 443');
  assert.equal(one(rows,'port').draft,true);
  assert.equal(one(rows,'category').preview,'staging');
  for(const name of ['site.name','service','port','category']) assert.equal(one(rows,name).edit,undefined);
  const direct=build({path,records,play:{outerLoop:sites,tasks:[{extras:{loop:'{{ site.services }}'}}]}});
  assert.equal(one(direct,'site.services').enclosingLoop,true);
  assert.equal(one(direct,'item.name').enclosingLoop,undefined);
  assert.equal(one(direct,'item.name').preview,'HTTP · HTTPS');
  assert.equal(one(direct,'item.name').source,records[0].source);
});

test('keeps protected outer groups and their descendant loops out of previews',()=>{
  const outerLoops=[
    {name:'private-input',extras:{no_log:true,loop:['private-input'],loop_control:{loop_var:'site'},
      vars:{region:'private-input'}}},
    {name:'private-input',extras:{loop:[{name:'private-input'}],loop_control:{loop_var:'service'}}}
  ];
  const rows=build({path,play:{outerLoops,tasks:[
    {name:'private-input',extras:{loop:['private-input'],vars:{local:'private-input'}}}
  ]}});
  for(const name of ['site','service','item','region','local']) assert.equal(one(rows,name).status,'masked');
  assert.ok(!JSON.stringify(rows).includes('private-input'));
});

test('keeps nested samples bounded and unresolved paths at runtime',()=>{
  const hosts=Array.from({length:140},(_,i)=>({number:i}));
  const outerLoop={extras:{loop:[{hosts},{}],loop_control:{loop_var:'site'}}};
  const sample=source=>build({play:{outerLoop,tasks:[{extras:{loop:source}}]}});
  assert.match(one(sample('{{ site.hosts }}'),'item.number').note,/Partial sample/);
  assert.equal(one(sample('{{ site.unknown }}'),'item').status,'runtime');
  assert.equal(one(sample('{{ site.hosts | custom_filter }}'),'item').status,'runtime');
  assert.equal(one(sample('{{ site.password }}'),'item').status,'masked');
});

test('includes pre-task and earlier results, current task variables, and built-ins',()=>{
  const play={
    pre_tasks:[{name:'Preflight',extras:{register:'preflight'}}],
    tasks:[
      {name:'Read disk',extras:{register:'disk'}},
      {module:'ansible.builtin.set_fact',args:{ready:true,cacheable:true}},
      {name:'Check',extras:{vars:{retry:3},register:'later'}},
      {extras:{register:'future'}}
    ]
  };
  const rows=build({path,play,selected:2});
  assert.equal(one(rows,'preflight').scope,'registered');
  assert.equal(one(rows,'disk').status,'runtime');
  assert.equal(one(rows,'ready').preview,'true');
  assert.equal(one(rows,'retry').scope,'task');
  assert.equal(one(rows,'inventory_hostname').scope,'builtin');
  assert.ok(!rows.some(r=>['future','later','cacheable','item'].includes(r.name)));
});

test('suggests typed runtime outputs for earlier command and shell tasks only',()=>{
  const play={draft:true,pre_tasks:[
    {name:'Read state',module:'ansible.builtin.command',
      args:{argv:['python3','-'],stdin:'print("sample-data")'},extras:{register:'python_result'}}
  ],tasks:[
    {name:'Bash script',module:'ansible.builtin.shell',
      args:{cmd:'echo sample-data',executable:'/bin/bash'},extras:{register:'bash_result'}},
    {module:'command',extras:{register:'short_command'}},
    {module:'ansible.legacy.shell',extras:{register:'legacy_shell'}},
    {module:'other.tools.command',extras:{register:'custom'}},
    {module:'shell',extras:{register:'current'}},
    {module:'command',extras:{register:'later'}}
  ]};
  const rows=build({path,play,selected:4});
  for(const name of ['python_result','bash_result','short_command','legacy_shell']) {
    const parent=one(rows,name);
    for(const [key,type] of Object.entries({stdout:'string',stderr:'string',rc:'number',
      stdout_lines:'list',stderr_lines:'list',changed:'boolean'})) {
      const field=one(rows,name+'.'+key);
      assert.equal(field.type,type);
      assert.equal(field.status,'runtime');
      assert.equal(field.scope,'registered');
      assert.equal(field.source,path);
      assert.equal(field.owner,parent.owner);
      assert.equal(field.draft,true);
      assert.equal(field.edit,undefined);
    }
  }
  assert.ok(!rows.some(r=>/^(current|later)\b|^custom\./.test(r.name)));
  assert.ok(!JSON.stringify(rows).includes('sample-data'));
});

test('loop results expose aggregate fields without assuming an iteration or a top-level stdout',()=>{
  const play={tasks:[
    {module:'command',extras:{register:'hosts_report',loop:'{{ dynamic_hosts }}'}},
    {module:'shell',extras:{register:'files_report',with_items:[]}},
    {module:'shell',extras:{register:'mapping_report',with_dict:{a:42}}},
    {}
  ]};
  const rows=build({play,path,selected:3});
  for(const name of ['hosts_report','files_report','mapping_report']) {
    const list=one(rows,name+'.results');
    assert.equal(list.status,'runtime');
    assert.equal(list.type,'list');
    assert.equal(list.edit,undefined);
    assert.equal(one(rows,name+'.changed').type,'boolean');
    assert.deepEqual(rows.filter(r=>r.name.startsWith(name+'.')).map(r=>r.name).sort(),
      [name+'.changed',name+'.results']);
  }
});

test('withholds output suggestions and owner details for protected results',()=>{
  const play={tasks:[
    {name:'Protected job hidden-content',module:'shell',
      args:{cmd:'echo hidden-content'},extras:{register:'report',no_log:true}},
    {name:'Another hidden-content',module:'command',extras:{register:'api_token'}},
    {}
  ]};
  const rows=build({play,path,selected:2});
  for(const name of ['report','api_token']) {
    assert.equal(one(rows,name).status,'masked');
    assert.ok(!rows.some(r=>r.name.startsWith(name+'.')));
  }
  assert.ok(!JSON.stringify(rows).includes('hidden-content'));
});

test('URI registers expose typed response paths without reading payloads or inventing keys',()=>{
  const play={draft:true,pre_tasks:[
    {name:'Read inventory',module:'ansible.builtin.uri',extras:{register:'inventory_result'},
      args:{url:'https://example.invalid/sensitive-example',return_content:true,
        headers:{'X-Private':'sensitive-example'},body:{name:'sensitive-example'}}}
  ],tasks:[
    {module:'uri',extras:{register:'read_site'},args:{return_content:false}},
    {module:'ansible.legacy.uri',extras:{register:'download'},args:{dest:'sensitive-example'}},
    {module:'vendor.apis.uri',extras:{register:'third_party'}},
    {module:'uri',extras:{register:'active'}},
    {module:'uri',extras:{register:'later'}}
  ]};
  const rows=build({path,play,selected:3});
  const fields={status:'number',json:'unknown',content:'string',msg:'string',url:'string',
    elapsed:'number',redirected:'boolean',cookies:'mapping',cookies_string:'string',changed:'boolean'};
  for(const name of ['inventory_result','read_site','download']) {
    const parent=one(rows,name);
    for(const [key,type] of Object.entries(fields)) {
      const field=one(rows,name+'.'+key);
      assert.equal(field.type,type);
      assert.equal(field.status,'runtime');
      assert.equal(field.scope,'registered');
      assert.equal(field.source,path);
      assert.equal(field.owner,parent.owner);
      assert.equal(field.draft,true);
      assert.equal(field.edit,undefined);
      assert.equal(!!field.jsonPath,key==='json');
    }
  }
  assert.equal(one(rows,'download.path').type,'string');
  assert.match(one(rows,'read_site.content').note,/return_content/);
  assert.ok(!rows.some(r=>/^(active|later)\b|^third_party\.|\.(headers|stdout|rc)$|\.json[.[]/.test(r.name)));
  assert.ok(!rows.some(r=>r.name==='read_site.path'));
  assert.ok(!JSON.stringify(rows).includes('sensitive-example'));
});

test('protected URI results keep selectable names without values, payloads, or owner details',()=>{
  const play={tasks:[
    {name:'private-input',module:'uri',extras:{register:'response',no_log:true},
      args:{headers:{Authorization:'private-input'},url:'private-input'}},
    {name:'private-input',module:'ansible.builtin.uri',extras:{register:'api_token'}},
    {module:'uri',extras:{register:'batch',loop:'{{ destinations }}'}},
    {name:'private-input',module:'uri',extras:{register:'hidden_batch',with_items:['private-input'],no_log:true}},
    {}
  ]};
  const rows=build({path,play,selected:4});
  for(const name of ['response','api_token','hidden_batch']) {
    for(const row of rows.filter(r=>r.name===name || r.name.startsWith(name+'.'))) {
      assert.equal(row.status,'masked');
      assert.equal(row.owner,'Protected task');
      assert.equal(row.preview,'Hidden');
      assert.equal(row.edit,undefined);
    }
  }
  assert.equal(one(rows,'response.json').jsonPath,true);
  assert.equal(one(rows,'api_token.cookies_string').status,'masked');
  for(const name of ['batch','hidden_batch']) {
    assert.equal(one(rows,name+'.results').type,'list');
    assert.equal(one(rows,name+'.changed').type,'boolean');
    assert.ok(!rows.some(r=>r.name===name+'.json' || r.name.startsWith(name+'.results[')));
  }
  assert.ok(!JSON.stringify(rows).includes('private-input'));
});

test('keeps duplicate host definitions separate and never guesses alias precedence',()=>{
  const rows=build({path,records:[
    definition('address','192.0.2.10',{scope:'host',owner:'A',source:'inventory/lab.yml'}),
    definition('address','192.0.2.11',{scope:'host',owner:'B',source:'host_vars/B.yml'}),
    definition('address','192.0.2.99',{scope:'host',owner:'C',applicable:false}),
    definition('target','{{ address }}')
  ]});
  assert.equal(rows.filter(r=>r.name==='address').length,3);
  assert.equal(rows.find(r=>r.owner==='B').preview,'192.0.2.11');
  assert.equal(rows.find(r=>r.owner==='C').applicable,false);
  assert.equal(one(rows,'target').status,'partial');
  assert.ok(!one(rows,'target').preview.includes('192.0.2'));
});

test('protects credentials and nested aliases without exposing values through the result',()=>{
  const records=[
    definition('protected_value',null,{secret:true,has_value:false}),
    definition('settings',{access_token:'hidden-example',flag:'••••••'}),
    definition('connection','{{ settings.access_token }}'),
    definition('ansible_checkpoint_use_api_key',true),
    definition('values',[{password:'hidden-example'}])
  ];
  const play={vars:{ansible_password:'hidden-example'},tasks:[{extras:{loop:'{{ values }}'}}]};
  const rows=build({records,play});
  for(const name of ['protected_value','settings.access_token','settings.flag','connection','ansible_password','item.password']) {
    assert.equal(one(rows,name).status,'masked');
  }
  assert.equal(one(rows,'ansible_checkpoint_use_api_key').preview,'true');
  assert.ok(!JSON.stringify(rows).includes('hidden-example'));
});

test('bounds cycles and dynamic expressions, leaving original data untouched',()=>{
  const circular={value:1};
  circular.child=circular;
  const rows=build({records:[
    definition('left','{{ right }}'),definition('right','{{ left }}'),
    definition('unresolved','{{ lookup("env", "SAMPLE") }}'),definition('node',circular)
  ]});
  assert.equal(one(rows,'left').status,'expression');
  assert.equal(one(rows,'unresolved').status,'expression');
  assert.equal(one(rows,'node.value').preview,'1');
  assert.equal(circular.child,circular);
  assert.ok(rows.length<50);
});

test('masks camel-case inline credentials, credential URLs, and no_log task values',()=>{
  const play={vars:{clientSecret:'guard-me',privateKey:'guard-me',endpoint:'https://demo:guard-me@host/'},
    tasks:[{extras:{vars:{hiddenData:'guard-me'},no_log:true}}]};
  const rows=build({path,play});
  for(const name of ['clientSecret','privateKey','endpoint','hiddenData']) assert.equal(one(rows,name).status,'masked');
  assert.ok(!JSON.stringify(rows).includes('guard-me'));
});

test('distinguishes known, unknown and unrelated scopes without assuming inactive aliases',()=>{
  const records=[
    definition('service','first',{owner:'other',scope:'host',applicable:false}),
    definition('service','second',{owner:'web',scope:'host'}),
    definition('unknown','third',{scope:'group',owner:'external',applicable:null}),
    definition('name','{{ service }}')
  ];
  const rows=build({path,records});
  assert.equal(one(rows,'name').preview,'second');
  assert.equal(one(rows,'unknown').applicable,null);
  assert.equal(rows.find(r=>r.owner==='other').applicable,false);
});

test('play and task edits use exact raw fields, typed values and runtime expressions',()=>{
  const expression="{{ package['policy-layer'].name | default('Standard') }}";
  const play={vars:{standard_https_layer:expression, settings:{'a.b':[{active:false,amount:0}]}},
    tasks:[{extras:{vars:{local:['',null,{}]}}}]};
  const rows=build({path,play});
  const field=one(rows,'standard_https_layer');
  assert.equal(field.preview,'Computed at runtime');
  assert.deepEqual(field.edit,{kind:'play',path:['standard_https_layer'],value:expression});
  assert.deepEqual(one(rows,'settings').edit,{kind:'play',path:['settings'],value:play.vars.settings});
  assert.deepEqual(one(rows,"settings['a.b'][0].active").edit,
    {kind:'play',path:['settings','a.b',0,'active'],value:false});
  assert.deepEqual(one(rows,"settings['a.b'][0].amount").edit,
    {kind:'play',path:['settings','a.b',0,'amount'],value:0});
  assert.deepEqual(one(rows,'local').edit,{kind:'task',path:['local'],value:['',null,{}]});
  assert.deepEqual(one(rows,'local[0]').edit,{kind:'task',path:['local',0],value:''});
  assert.deepEqual(one(rows,'local[1]').edit,{kind:'task',path:['local',1],value:null});
});

test('file aliases edit their own expression while nested values use the resolved raw path',()=>{
  const source='vars/checkpoint.yml',revision='snapshot';
  const records=[
    definition('resource_name_map',{'net-base':'Branch',nested:"{{ settings['values'][0] }}"},
      {edit_path:['resource_name_map'],revision}),
    definition('n','{{ resource_name_map }}',{scope:'play',source,edit_path:['n'],revision:'other'}),
    definition('settings',{values:[{ports:[80,443]}]},
      {scope:'host',owner:'demo',source:'inventory.yml',edit_path:['all','hosts','demo','settings'],revision})
  ];
  const rows=build({path,records,play:{vars:{ports:'{{ n.nested.ports }}'}}});
  assert.equal(one(rows,'n').source,source);
  assert.deepEqual(one(rows,'n').edit,{kind:'file',path:['n'],value:'{{ resource_name_map }}',revision:'other'});
  assert.equal(one(rows,"n['net-base']").source,'group_vars/all/vars.yml');
  assert.deepEqual(one(rows,"n['net-base']").edit,
    {kind:'file',path:['resource_name_map','net-base'],value:'Branch',revision});
  assert.deepEqual(one(rows,'n.nested').edit,
    {kind:'file',path:['resource_name_map','nested'],value:"{{ settings['values'][0] }}",revision});
  for (const key of ['n.nested.ports[1]','ports[1]']) {
    assert.equal(one(rows,key).source,'inventory.yml');
    assert.deepEqual(one(rows,key).edit,
      {kind:'file',path:['all','hosts','demo','settings','values',0,'ports',1],value:443,revision});
  }
  assert.deepEqual(one(rows,'ports').edit,{kind:'play',path:['ports'],value:'{{ n.nested.ports }}'});
});

test('management indexes top-level definitions before expanding collections and reports truncation',()=>{
  const many=Object.fromEntries(Array.from({length:8100},(_,i)=>['field'+i,i]));
  let limited=false;
  const buildManagement=records=>build({path,records,management:true,onLimit:()=>{limited=true;}});
  const rows=buildManagement([definition('settings',many),definition('last_site','East')]);
  assert.equal(one(rows,'last_site').preview,'East');
  assert.equal(rows.length,8000);
  assert.equal(limited,true);
  limited=false;
  buildManagement([definition('settings',{name:'Small'})]);
  assert.equal(limited,false);
  const roots=buildManagement(Object.keys(many).map(name=>definition(name,'value')));
  assert.equal(roots.length,8000);
  assert.equal(limited,true);
});

test('management keeps separate owners and nested inventory paths without resolving across plays',()=>{
  const first={scope:'play',owner:'Play 1'}, second={scope:'task',owner:'Play 2 · Task 1'};
  const host={scope:'host',owner:'web',source:'inventory.yml',edit_path:['all','hosts','web','settings']};
  const records=[
    definition('site','{{ region }}',{...first,inline:true,inlineOwner:first}),
    definition('site','south',{...second,inline:true,inlineOwner:second}),
    definition('region','north',{...second,inline:true,inlineOwner:second}),
    definition('hidden','protected-sample',{...second,secret:true}),
    definition('settings',{ports:[80,443]},host)
  ];
  const rows=build({path,records,management:true});
  const sites=rows.filter(row=>row.name==='site');
  assert.equal(sites.length,2);
  assert.equal(sites[0].status,'expression');
  assert.equal(sites[0].edit.owner,first);
  assert.equal(sites[1].edit.owner,second);
  const edit=one(rows,'settings.ports[1]').edit;
  assert.deepEqual(edit.path.slice(edit.rootIndex),['settings','ports',1]);
  assert.equal(one(rows,'hidden').edit,undefined);
  assert.ok(!JSON.stringify(rows).includes('protected-sample'));
});

test('runtime, loop, readonly, protected and ambiguous targets never get an inferred edit path',()=>{
  const records=[
    definition('declared',{value:'external'},{source:'env/common.yml'}),
    definition('demo',{x:10},{scope:'host',owner:'A',edit_path:['A','vars','demo']}),
    definition('demo',{x:20},{scope:'host',owner:'B',edit_path:['B','vars','demo']}),
    definition('section',{private_key:'••••••',allowed:true},{edit_path:['section']})
  ];
  const play={vars:{alias:'{{ demo }}',config:[{apiToken:'private-sample',allowed:'ok'}]},
    tasks:[
      {module:'set_fact',args:{result:{value:1}},extras:{register:'done'}},
      {extras:{loop:[{foo:2}],loop_control:{index_var:'idx'},vars:{inline:'only'}},readonly:true}
    ]};
  const rows=build({path,play,records,selected:1});
  for (const name of ['declared','declared.value','result','result.value','done','inventory_hostname',
    'item','item.foo','idx','section','section.private_key','inline','config','config[0]','config[0].apiToken']) {
    assert.equal(one(rows,name).edit,undefined,name);
  }
  assert.equal(one(rows,'alias').status,'partial');
  assert.deepEqual(one(rows,'alias').edit,{kind:'play',path:['alias'],value:'{{ demo }}'});
  assert.ok(!rows.some(r=>r.name==='alias.x'));
  assert.equal(one(rows,'section.allowed').edit.value,true);
  assert.equal(one(rows,'config[0].allowed').edit.value,'ok');
  assert.ok(!JSON.stringify(rows).includes('private-sample'));
  assert.equal(one(build({play:{vars_readonly:true,vars:{x:1}}}),'x').edit,undefined);
});

test('does not infer edits through a method or a mismatched numeric key',()=>{
  const rows=build({play:{vars:{
    mapping:{'0':{foo:1},items:{foo:2}}, list:[{foo:3}],
    method:'{{ mapping.items }}',number:'{{ mapping[0] }}',text:"{{ list['0'] }}",
    valid:"{{ mapping['0'] }}"
  }}});
  for (const name of ['method','number','text']) {
    assert.equal(one(rows,name).status,'expression');
    assert.ok(!rows.some(r=>r.name===name+'.foo'));
  }
  assert.deepEqual(one(rows,'valid.foo').edit,{kind:'play',path:['mapping','0','foo'],value:1});
});

test('proposed edits reject protected, cyclic and unsafe structures',()=>{
  const cycle={};
  cycle.duplicate=cycle;
  const {canEditValue}=build;
  for (const value of [cycle,undefined,'••••••', [{password:'sample'}],{child:[{apiToken:null}]},
    {user:'{{ vault_user }}'}, {constructor:1}, 'https://user:sample@example.org/']) {
    assert.equal(canEditValue('config',value),false);
  }
  assert.equal(canEditValue('ansible_password',''),false);
  assert.ok(canEditValue('ansible_checkpoint_use_api_key',false));
  assert.ok(canEditValue('settings',[{foo:null,bar:'{{ my_object }}',count:0}]));
});

test('new credential variables accept references or empty values and keep existing masked values protected',()=>{
  const {canCreateValue,canEditValue}=build;
  for(const reference of ['{{ vault_password }}','',null]) {
    assert.equal(canCreateValue('ansible_password',reference),true);
    assert.equal(canEditValue('ansible_password',reference),false);
  }
  assert.equal(canCreateValue('ansible_password','example literal'),false);
  assert.equal(canCreateValue('settings',[{ansible_password:'example literal'}]),false);
  assert.equal(canCreateValue('settings',{constructor:1}),false);
  assert.equal(canCreateValue('__proto__','{{ vault_password }}'),false);
});

