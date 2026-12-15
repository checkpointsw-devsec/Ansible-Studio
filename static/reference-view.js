'use strict';

// Keep template delimiters in the document. The inspector edits plain text
// and maps visible selections back to the original source for the picker.
const referenceView=(()=>{
  const states=new WeakMap();
  function parse(source) {
    source=String(source??'');
    const parts=[];
    let text='', offset=0;
    for(const match of source.matchAll(/(\{\{-?\s*)([\s\S]*?)(\s*-?\}\})/g)) {
      if(!match[2]) continue;
      text+=source.slice(offset,match.index);
      const start=text.length;
      text+=match[2];
      parts.push({start,end:text.length,open:match[1],close:match[3]});
      offset=match.index+match[0].length;
    }
    text+=source.slice(offset);
    return {text,source,parts};
  }
  function plain(text) {return parse(text).text;}
  function position(state,index,end=false) {
    let count=index;
    for(const p of state.parts) {
      if(index>p.start || (index===p.start && !end)) count+=p.open.length;
      if(index>p.end || (index===p.end && !end)) count+=p.close.length;
    }
    return count;
  }
  function selection(input) {
    const state=states.get(input) || parse(input.value);
    const a=input.selectionStart??0,b=input.selectionEnd??a;
    let start=position(state,a), end=a===b?start:position(state,b,true);
    // When a selection extends beyond a variable, include the entire
    // reference, so replacing it cannot leave part of a delimiter behind.
    if(a!==b) {
      for(const p of state.parts) {
        if(b<=p.start || a>=p.end || (a>=p.start && b<=p.end)) continue;
        if(a>=p.start) start=position(state,p.start)-p.open.length;
        if(b<=p.end) end=position(state,p.end,true)+p.close.length;
      }
    }
    return {text:state.source,start,end};
  }
  function set(input,source) {
    if(!states.has(input)) {
      input.addEventListener('beforeinput',()=>{
        states.get(input).range=[input.selectionStart,input.selectionEnd];
      });
      input.addEventListener('input',()=>sync(input),true);
    }
    const state=parse(source);
    states.set(input,state);
    if(input.value!==state.text) input.value=state.text;
    input.classList.toggle('has-reference',!!state.parts.length);
    const unlink=input.closest('.field')?.querySelector('.unlink-variable');
    if(unlink) unlink.hidden=!state.parts.length;
  }
  function sync(input) {
    const old=states.get(input);
    if(!old) return;
    const range=old.range;
    delete old.range;
    const text=input.value;
    if(old.text===text) return;
    const caret=input.selectionStart;
    let a=0, b=old.text.length, c=text.length;
    // A selected reference replaced in full becomes literal text. Edits
    // inside one name and edits to neighboring text keep the binding.
    while(a<b && a<c && old.text[a]===text[a] && (!range || a<range[0])) a++;
    while(b>a && c>a && old.text[b-1]===text[c-1] && (!range || b>range[1])) {b--;c--;}
    let source='',offset=0;
    for(const p of old.parts) {
      let {start,end}=p;
      const whole=start===0 && end===old.text.length;
      const inside=a>=start && b<=end && (a>start || b<end);
      if(inside && (whole || (a<end && b>start))) {
        end+=c-b;
      } else if(start>=b) {
        start+=c-b;end+=c-b;
      } else if(end>a) continue;
      if(start>=end) continue;
      source+=text.slice(offset,start)+p.open+text.slice(start,end)+p.close;
      offset=end;
    }
    source+=text.slice(offset);
    set(input,source);
    if(text!==input.value && caret!=null) {
      const cursor=Math.max(0,caret+input.value.length-text.length);
      input.setSelectionRange(cursor,cursor);
    }
  }
  function raw(input) {
    sync(input);
    return states.get(input)?.source??input.value;
  }
  function replace(input,from,to,value) {
    const text=raw(input);
    const prefix=text.slice(0,from)+value;
    set(input,prefix+text.slice(to));
    const caret=plain(prefix).length;
    input.setSelectionRange(caret,caret);
  }
  return {set,raw,plain,selection,replace,parse};
})();
if(typeof module==='object' && module.exports) module.exports=referenceView;

