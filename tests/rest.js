'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {parseBody,parseStatus,jsonSuffix,urlError}=require('../static/rest.js');

test('JSON body keeps structure, references and primitive data types',()=>{
  const body={enabled:false,ids:[1,3],name:'{{ widget.name }}',optional:null};
  assert.deepEqual(parseBody(JSON.stringify(body),'json'),body);
  assert.deepEqual(parseBody('[1,2]','json'),[1,2]);
  assert.equal(parseBody('"hello"','json'),'"hello"');
  assert.equal(parseBody('{{ request_payload }}','json'),'{{ request_payload }}');
  assert.throws(()=>parseBody('{"foo":','json'),/valid JSON/);
});
test('form fields, repeated keys, multipart and raw text',()=>{
  const file={part:{filename:'/tmp/test',mime_type:'text/plain'}};
  assert.deepEqual(parseBody(JSON.stringify(file),'form-multipart'),file);
  assert.deepEqual(parseBody('[["a",1],["a",2]]','form-urlencoded'),[['a',1],['a',2]]);
  assert.throws(()=>parseBody('[]','form-multipart'));
  assert.throws(()=>parseBody('false','form-urlencoded'));
  assert.throws(()=>parseBody('[1,2]','form-urlencoded'));
  assert.equal(parseBody('<id>{{ id }}</id>\n','raw'),'<id>{{ id }}</id>\n');
});
test('HTTP success codes accept single codes, multiple codes and variable references',()=>{
  assert.deepEqual(parseStatus('204'),[204]);
  assert.deepEqual(parseStatus(' 200, 201, 202, 200 '),[200,201,202]);
  assert.deepEqual(parseStatus('[200,404]'),[200,404]);
  assert.equal(parseStatus('{{ ok_status }}'),'{{ ok_status }}');
  for(const entry of ['', '200,', '600','200.0','20','200 OK','200, xyz','099'])
    assert.throws(()=>parseStatus(entry),/status codes/);
});
test('JSON paths avoid dictionary methods and quote non-identifiers',()=>{
  assert.equal(jsonSuffix('data[0].name'),'.data[0].name');
  assert.equal(jsonSuffix('items[0].object-id'),"['items'][0]['object-id']");
  assert.equal(jsonSuffix('[0][1].values'),"[0][1]['values']");
  assert.equal(jsonSuffix('["field.name"]'),"['field.name']");
  for(const input of ['','foo..bar','[2]key','.foo.','foo.[]','items()','a | default(1)','__class__','[999999999999999999999]','foo }}','[key]'])
    assert.throws(()=>jsonSuffix(input),input);
});
test('REST URLs support query parameters and linked variables',()=>{
  for(const url of ['https://example.test?email=a:b@c', 'http://[::1]:8000/test',
    '{{ base_url }}/api/v1', 'https://api.{{ zone }}/v1', 'https://{{ api_host }}:{{ port }}/{{ resource }}?page=2'])
    assert.equal(urlError(url),'',url);
  for(const url of ['', 'https://','ftp://test', 'http://test:bad', 'https://example test','https://user:password@test','https://user@test','https://{{ user }}:{{ password }}@example.test'])
    assert.ok(urlError(url),url);
});
