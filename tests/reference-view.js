'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const view=require('../static/reference-view.js');

class Control extends EventTarget {
  value='';
  classList={toggle:(_name,value)=>{this.linked=value;}};
  closest(){return null;}
  setSelectionRange(a,b){this.selectionStart=a;this.selectionEnd=b;}
  edit(a,b,text) {
    this.setSelectionRange(a,b);
    this.dispatchEvent(new Event('beforeinput'));
    this.value=this.value.slice(0,a)+text+this.value.slice(b);
    this.setSelectionRange(a+text.length,a+text.length);
    this.dispatchEvent(new Event('input'));
  }
}

test('round trip a plain value, a lookup, a filtered path and a compound field',()=>{
  const input=new Control();
  for(const [text,visible] of [
    ['standard_https_layer','standard_https_layer'],
    ['{{ standard_https_layer }}','standard_https_layer'],
    ["{{ pkg.layers['outbound-https-layer'].name }}","pkg.layers['outbound-https-layer'].name"],
    ['{{- isp.name | upper -}}','isp.name | upper'],
    ['{{a}} → {{  b  }}','a → b'],
    ['{{ a }}\n{{ b }}','a\nb'],
    ['{"name":"{{ host.name }}"}','{"name":"host.name"}']
  ]) {
    view.set(input,text);
    assert.equal(input.value,visible);
    assert.equal(input.linked,text!==visible);
    assert.equal(view.raw(input),text);
  }
});
test('editing a path preserves wrappers until the entire selection is replaced',()=>{
  const input=new Control();
  view.set(input,'{{ host }}');
  input.edit(4,4,'.address');
  assert.equal(view.raw(input),'{{ host.address }}');
  input.edit(0,0,'my_');
  assert.equal(view.raw(input),'{{ my_host.address }}');
  input.edit(0,input.value.length,'my literal value');
  assert.equal(view.raw(input),'my literal value');
  assert.equal(input.linked,false);
});
test('mixed text edits keep separate references and map picker selections to source positions',()=>{
  const input=new Control();
  view.set(input,'Create {{ host.name }} on {{ site }}');
  input.edit(0,6,'Update');
  assert.equal(view.raw(input),'Update {{ host.name }} on {{ site }}');
  const start=input.value.indexOf('site');
  input.setSelectionRange(start,start+4);
  const sel=view.selection(input);
  assert.equal(sel.text.slice(sel.start,sel.end),'site');
  view.replace(input,sel.start,sel.end,'location');
  assert.equal(input.value,'Update host.name on location');
  assert.equal(view.raw(input),'Update {{ host.name }} on {{ location }}');
  input.edit(7,16,'example');
  assert.equal(view.raw(input),'Update example on {{ location }}');
});
test('pasting an existing reference and switching to literal text do not double-wrap it',()=>{
  const input=new Control();
  view.set(input,'');
  input.edit(0,0,'{{ hosts[0].name }}');
  assert.equal(input.value,'hosts[0].name');
  assert.equal(view.raw(input),'{{ hosts[0].name }}');
  view.set(input,input.value);
  assert.equal(view.raw(input),'hosts[0].name');
  assert.equal(input.linked,false);
});


test('replacing a selection spanning references leaves no stray template syntax',()=>{
  const input=new Control();
  view.set(input,'{{ host }} in {{ region }}');
  input.setSelectionRange(2,input.value.length-2);
  const sel=view.selection(input);
  view.replace(input,sel.start,sel.end,'{{ location }}');
  assert.equal(input.value,'location');
  assert.equal(view.raw(input),'{{ location }}');
});
