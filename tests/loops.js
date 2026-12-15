'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const model=require('../static/loops.js');
const debug=(id,extras={})=>({id,name:'Echo',module:'ansible.builtin.debug',args:{msg:'{{ device }}'},extras});

test('loop list inputs accept expressions, text lines and structured records',()=>{
  assert.equal(model.parseItems('variable','sites | default([])'),'{{ sites | default([]) }}');
  assert.equal(model.parseItems('variable','{{ sites }}'),'{{ sites }}');
  assert.deepEqual(model.parseItems('list','branch1\n\nbranch2'),['branch1','branch2']);
  assert.deepEqual(model.parseItems('list','[{"site":"a","active":false},3]'),[{site:'a',active:false},3]);
  for(const s of ['[1,','{"site":"a"}','']) assert.throws(()=>model.parseItems('list',s));
  assert.throws(()=>model.parseItems('variable','{{ x }} {{ y }}'));
});
test('loop conditions are plain expressions and multiple lines require all checks',()=>{
  assert.equal(model.parseWhen(''),undefined);
  assert.equal(model.parseWhen('device.active or override'),'device.active or override');
  assert.deepEqual(model.parseWhen('device.enabled\n device.ready\n'),['device.enabled','device.ready']);
  assert.throws(()=>model.parseWhen('{{ device.enabled }}'));
});
test('preserves task-specific options and validates aliases',()=>{
  const task=debug(0,{loop_control:{index_var:'idx',label:'{{ device.name }}'},with_items:['first'],register:'output'});
  const extra=model.settings(task,['a','b'],'device','device.enabled');
  assert.equal(extra.loop_control.index_var,'idx');
  assert.equal(extra.loop_control.loop_var,'device');
  assert.equal(extra.register,'output');
  assert.equal(extra.loop,undefined);
  assert.deepEqual(extra.with_items,['a','b']);
  assert.deepEqual(task.extras.with_items,['first']);
  for(const name of ['','9names','device-name','for','idx']) assert.throws(()=>model.settings(task,[],name));
  assert.throws(()=>model.settings(task,'{{ devices }}','devices'));
});
test('groups keep children in order and retain per-task conditions independently',()=>{
  const source=[debug(3,{when:'enabled'}),debug(4)];
  const parent=model.group(source,'Loop over sites',model.settings(null,['A','B'],'site','site.enabled'));
  assert.equal(parent.module,'ansible.builtin.include_tasks');
  assert.match(parent.args.file,/^tasks\/studio-loop-[a-f0-9-]+\.yml$/);
  assert.deepEqual(parent.children.map(t=>t.fromTask),[3,4]);
  assert.equal(parent.children[0].extras.when,'enabled');
  assert.equal(parent.extras.when,'site.enabled');
  assert.deepEqual(model.ungroup(parent),source);
  const copy=structuredClone(parent);model.resetCopy(copy);
  assert.notEqual(copy.args.file,parent.args.file);
  assert.equal(copy.children[0].fromTask,undefined);
  assert.throws(()=>model.group([parent,debug(8)],'Nested',{}));
  assert.throws(()=>model.group([{...debug(2),movable:false},debug(3)],'Anchored',{}));
});
test('saved child identities survive ungroup, and loop variables cannot collide',()=>{
  const group={id:5,children:[debug(2),debug(1)],extras:{loop:[1,2]}};
  assert.deepEqual(model.ungroup(group).map(t=>[t.fromGroup,t.fromChild]),[[5,2],[5,1]]);
  assert.ok(model.problem(debug(2,{loop:[3,4]}),group));
  assert.equal(model.problem(debug(2,{loop:[3],loop_control:{loop_var:'x'}}),group),'');
  assert.ok(model.problem(debug(2,{loop:['a'],with_items:['b']})));
});
