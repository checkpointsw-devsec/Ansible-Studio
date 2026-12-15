'use strict';
// node tests/inventory-model.js
const {test} = require('node:test');
const assert = require('node:assert/strict');
const InventoryModel = require('../static/inventory-model');

function sample() {
  return {
    all:{
      hosts:{
        CMA:{ansible_host:'192.0.2.10', checkpoint_cloud_mgmt_id:'{{ domain_id }}'},
        MDS:{ansible_host:'192.0.2.11'}
      },
      children:{checkpoint_mgmt:{hosts:{CMA:null}}}
    }
  };
}

test('reads nested inventory without normalizing null membership entries', () => {
  const data = sample();
  const inv = new InventoryModel(data);
  assert.equal(inv.data, data);
  assert.deepEqual(inv.hosts, ['CMA','MDS']);
  assert.deepEqual(inv.groups, ['all','checkpoint_mgmt']);
  assert.deepEqual(inv.children('all'), ['checkpoint_mgmt']);
  assert.deepEqual(inv.members('all'), ['CMA','MDS']);
  assert.deepEqual(inv.members('checkpoint_mgmt'), ['CMA']);
  assert.deepEqual(inv.hostGroups('CMA'), ['all','checkpoint_mgmt']);
  assert.deepEqual(inv.hostVars('CMA'), sample().all.hosts.CMA);
  inv.hostVars('CMA').ansible_host = 'ignored';
  assert.deepEqual(data, sample());
  assert.equal(inv.validate(), true);
});

test('add and edit hosts, variables, memberships and children in place', () => {
  const data = sample();
  const inv = new InventoryModel(data);
  inv.addGroup('branch_servers');
  inv.setMembership('MDS','branch_servers',true);
  inv.addHost('branch_gateway','branch_servers');
  inv.setHostVars('branch_gateway',{ansible_host:'192.0.2.45'});
  inv.setGroupVars('branch_servers',{retry:3, enabled:false, rules:[{name:'example'}]});
  assert.deepEqual(data.all.children.branch_servers, {
    hosts:{MDS:null,branch_gateway:{ansible_host:'192.0.2.45'}},
    vars:{retry:3,enabled:false,rules:[{name:'example'}]}
  });
  assert.deepEqual(data.all.hosts, sample().all.hosts);
  assert.deepEqual(data.all.children.checkpoint_mgmt, sample().all.children.checkpoint_mgmt);
  inv.setHostVars('CMA',{ansible_host:'192.0.2.99'});
  assert.deepEqual(data.all.hosts.CMA,{ansible_host:'192.0.2.99'});
  assert.equal(data.all.children.checkpoint_mgmt.hosts.CMA,null);
  inv.setMembership('MDS','branch_servers',false);
  assert.deepEqual(inv.hostGroups('MDS'), ['all']);
  inv.setMembership('branch_gateway','branch_servers',false);
  assert.deepEqual(inv.hostGroups('branch_gateway'), ['all']);
  assert.equal(data.all.hosts.branch_gateway.ansible_host,'192.0.2.45');
});

test('updates repeated identifiers and drops only explicit removals', () => {
  const data = sample();
  const inv = new InventoryModel(data);
  inv.addGroup('sites');
  inv.setChild('sites','checkpoint_mgmt',true);
  inv.renameHost('CMA','CMA-1');
  inv.renameGroup('checkpoint_mgmt','management');
  assert.equal(data.all.hosts['CMA-1'].ansible_host,'192.0.2.10');
  assert.deepEqual(data.all.children.management.hosts,{'CMA-1':null});
  assert.deepEqual(data.all.children.sites.children,{management:null});
  assert.deepEqual(inv.hostGroups('CMA-1'),['all','management']);
  inv.removeHost('CMA-1');
  assert.deepEqual(inv.hosts,['MDS']);
  assert.deepEqual(inv.members('management'),[]);
});

test('editing merged variables preserves the original owning declarations', () => {
  const data = {
    east:{hosts:{server:{first:'east',both:1}},children:{lab:{vars:{x:'A'}}}},
    west:{hosts:{server:{second:'west',both:1}},children:{lab:null}},
    lab:{vars:{y:'B'}}
  };
  const inv = new InventoryModel(data);
  assert.deepEqual(inv.children('all'),['east','west']);
  assert.deepEqual(inv.hostVars('server'),{first:'east',both:1,second:'west'});
  assert.deepEqual(inv.groupVars('lab'),{x:'A',y:'B'});
  inv.setHostVars('server',{both:2, second:'changed'});
  inv.setGroupVars('lab',{x:'one',y:'two'});
  assert.deepEqual(data.east.hosts.server,{both:2});
  assert.deepEqual(data.west.hosts.server,{second:'changed',both:2});
  assert.deepEqual(data.east.children.lab.vars,{x:'one'});
  assert.deepEqual(data.lab.vars,{y:'two'});
  assert.equal(data.west.children.lab,null);
  inv.removeGroup('east');
  assert.deepEqual(inv.groupVars('lab'),{x:'one',y:'two'});
  assert.deepEqual(inv.hostVars('server'),{both:2,second:'changed'});
});

test('membership changes transfer host variable definitions without losing values', () => {
  const data = sample();
  const inv = new InventoryModel(data);
  inv.setMembership('CMA','all',false);
  assert.deepEqual(inv.hostGroups('CMA'),['checkpoint_mgmt']);
  assert.deepEqual(data.all.children.checkpoint_mgmt.hosts.CMA, sample().all.hosts.CMA);
  inv.setMembership('CMA','checkpoint_mgmt',false);
  assert.deepEqual(inv.hostGroups('CMA'),['all']);
  assert.deepEqual(data.all.hosts.CMA,sample().all.hosts.CMA);
  assert.throws(()=>inv.setMembership('CMA','all',false), /last membership/);
  assert.equal(inv.validate(),true);
});

test('removing a group promotes its members and child definitions to its parents', () => {
  const data = sample();
  const inv = new InventoryModel(data);
  inv.addHost('server.example.test','checkpoint_mgmt');
  inv.setHostVars('server.example.test',{ansible_port:2222});
  inv.addGroup('servers','checkpoint_mgmt');
  inv.addHost('web[01:10]','servers');
  inv.setGroupVars('servers',{ansible_connection:'ssh'});
  inv.addGroup('parent');
  inv.setChild('parent','checkpoint_mgmt',true);
  inv.removeGroup('checkpoint_mgmt');
  assert.ok(!inv.groups.includes('checkpoint_mgmt'));
  assert.ok(inv.members('all').includes('server.example.test'));
  assert.ok(inv.members('parent').includes('server.example.test'));
  assert.deepEqual(inv.hostVars('server.example.test'),{ansible_port:2222});
  assert.ok(inv.children('all').includes('servers'));
  assert.ok(inv.children('parent').includes('servers'));
  assert.deepEqual(inv.members('servers'),['web[01:10]']);
  assert.deepEqual(inv.groupVars('servers'),{ansible_connection:'ssh'});
});

test('moving an edge retains complete child definitions even with multiple references', () => {
  const data = {a:{children:{child:{hosts:{h:{x:1}},vars:{v:1},children:{b:null}}}},
    c:{children:{child:{hosts:{h:{y:2}},vars:{w:2},children:{b:{vars:{port:2}}}}}}};
  const inv = new InventoryModel(data);
  inv.setChild('a','child',false);
  assert.deepEqual(inv.children('a'),[]);
  assert.deepEqual(inv.children('c'),['child']);
  assert.deepEqual(inv.hostVars('h'),{x:1,y:2});
  assert.deepEqual(inv.groupVars('child'),{v:1,w:2});
  assert.deepEqual(inv.groupVars('b'),{port:2});
  inv.setChild('c','child',false);
  assert.ok(inv.children('all').includes('child'));
  assert.deepEqual(inv.children('child'),['b']);
  assert.deepEqual(inv.groupVars('b'),{port:2});
});

test('empty inventory initializes only the requested sections', () => {
  const data = {};
  const inv = new InventoryModel(data);
  assert.deepEqual(inv.groups,['all']);
  inv.setGroupVars('all',{common:'{{ inventory_hostname }}'});
  inv.addGroup('lab');
  inv.addHost('2001:db8::1','lab');
  assert.deepEqual(data,{all:{vars:{common:'{{ inventory_hostname }}'},children:{lab:{hosts:{'2001:db8::1':null}}}}});
  inv.removeGroup('lab');
  assert.deepEqual(data.all.hosts,{'2001:db8::1':null});
});

test('malformed sections, conflicting definitions and cycles are rejected', () => {
  for (const bad of [[], {all:{hosts:['server']}}, {plugin:'auto'}, {lab:{bad:null}}, {all:{vars:3}}])
    assert.throws(()=>new InventoryModel(bad));
  assert.throws(()=>new InventoryModel({a:{hosts:{h:{v:1}}},b:{hosts:{h:{v:2}}}}),/Conflicting/);
  assert.throws(()=>new InventoryModel({a:{vars:{x:2}},b:{children:{a:{vars:{x:1}}}}}),/Conflicting/);
  assert.throws(()=>new InventoryModel({a:{children:{b:null}},b:{children:{a:null}}}),/cycle/);
});

test('failed edits leave the inventory intact, including forbidden cycles and reserved names', () => {
  const data = sample();
  const inv = new InventoryModel(data);
  inv.addGroup('south','checkpoint_mgmt');
  const before = structuredClone(data);
  for (const action of [
    ()=>inv.renameHost('CMA','MDS'),
    ()=>inv.renameGroup('checkpoint_mgmt','south'),
    ()=>inv.renameGroup('all','root'),
    ()=>inv.removeGroup('all'),
    ()=>inv.addHost('blank host'),
    ()=>inv.addGroup(''),
    ()=>inv.addHost('CMA'),
    ()=>inv.setMembership('missing','south',true),
    ()=>inv.setChild('south','checkpoint_mgmt',true),
    ()=>inv.setChild('south','all',true),
    ()=>inv.setHostVars('CMA',[]),
    ()=>inv.setGroupVars('south',{'bad-key':1})
  ]) {
    assert.throws(action);
    assert.deepEqual(data,before);
  }
  assert.equal(inv.validate(),true);
});

test('names overlapping inherited JS keys do not alter prototypes', () => {
  const data = {};
  const inv = new InventoryModel(data);
  inv.addGroup('constructor');
  inv.addHost('__proto__','constructor');
  inv.setHostVars('__proto__',JSON.parse('{"__proto__":{"sample":true}}'));
  assert.equal(Object.prototype.sample,undefined);
  assert.equal(inv.hostVars('__proto__').__proto__.sample,true);
  inv.renameHost('__proto__','normal');
  assert.deepEqual(inv.hosts,['normal']);
});

