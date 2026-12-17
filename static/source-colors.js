'use strict';

const sourceColors=(()=>{
  // Styling only. The textarea remains responsible for input, selection, clipboard and accessibility.
  const tags=/({#[\s\S]*?#}|{{[\s\S]*?(?:}}|$)|{%[\s\S]*?(?:%}|$))/g;
  const yaml=/(?:^|(?<=\s))#[^\n]*|"(?:\\.|[^"\\])*"|'(?:''|[^'])*'|[\w.-]+(?=\s*:)|\b(?:true|false|null|yes|no|[-+]?\d+(?:\.\d+)?)\b/gi;
  function token(parent,text,kind){
    if(!text)return;
    if(kind){const span=document.createElement('span');span.className='assist-token-'+kind;span.textContent=text;parent.append(span);}
    else parent.append(document.createTextNode(text));
  }
  function expression(parent,text){
    if(text.startsWith('{#')){token(parent,text,'comment');return;}
    const end=/[}%]}$/.test(text)?text.length-2:text.length;
    token(parent,text.slice(0,2),'punctuation');token(parent,text.slice(2,end),'expression');token(parent,text.slice(end),'punctuation');
  }
  function paintIni(parent,line){
    if(/^\s*[#;]/.test(line)){token(parent,line,'comment');return;}
    if(/^\s*\[[^\]]+\]\s*(?:[#;].*)?$/.test(line)){token(parent,line,'key');return;}
    let start=0;
    for(const match of line.matchAll(/[\w.-]+(?=\s*=)/g)){
      token(parent,line.slice(start,match.index));token(parent,match[0],'key');start=match.index+match[0].length;
    }
    token(parent,line.slice(start));
  }
  function paintLine(parent,line,isYaml){
    let start=0;
    for(const part of line.matchAll(tags)){
      paintYaml(parent,line.slice(start,part.index),isYaml);
      expression(parent,part[0]);start=part.index+part[0].length;
    }
    paintYaml(parent,line.slice(start),isYaml);
  }
  function paintYaml(parent,text,enabled){
    if(!enabled){token(parent,text);return;}
    let start=0;
    for(const match of text.matchAll(yaml)){
      const term=match[0];token(parent,text.slice(start,match.index));
      const kind=term.startsWith('#')?'comment':/^["']/.test(term)?'string':
        /^\s*:/.test(text.slice(match.index+term.length))?'key':'value';
      token(parent,term,kind);start=match.index+term.length;
    }
    token(parent,text.slice(start));
  }
  function mount(field){
    const shell=el('div','assist-shell'),surface=el('div','assist-surface');
    const gutter=el('div','assist-gutter'),numbers=el('pre'),clip=el('div','assist-highlight'),paint=el('pre');
    clip.setAttribute('aria-hidden','true');gutter.setAttribute('aria-hidden','true');
    field.before(shell);gutter.append(numbers);clip.append(paint);surface.append(clip,field);shell.append(gutter,surface);
    let lines=[''],yamlMode=true,issues=new Map(),painted='',version=0,frame=0,composing=false;
    function draw(){
      frame=0;if(!field.isConnected || !field.clientHeight)return;
      const style=getComputedStyle(field), h=parseFloat(style.lineHeight)||20, pad=parseFloat(style.paddingTop)||0;
      const first=Math.max(0,Math.floor((field.scrollTop-pad)/h));
      const count=Math.ceil(field.clientHeight/h)+2;
      const top=pad+first*h-field.scrollTop, segment=lines.slice(first,first+count);
      numbers.style.lineHeight=h+'px';numbers.style.fontSize=style.fontSize;
      numbers.style.transform='translateY('+top+'px)';
      gutter.style.width=Math.max(3,String(lines.length).length+1.5)+'ch';
      const colored=!composing && !segment.some(line=>line.length>8000);
      surface.classList.toggle('uses-color',colored);clip.hidden=!colored;
      clip.style.left=field.clientLeft+'px';clip.style.top=field.clientTop+'px';
      clip.style.width=field.clientWidth+'px';clip.style.height=field.clientHeight+'px';
      paint.style.font=style.font;paint.style.lineHeight=style.lineHeight;
      paint.style.letterSpacing=style.letterSpacing;paint.style.tabSize=style.tabSize;
      paint.style.transform='translate('+(parseFloat(style.paddingLeft)-field.scrollLeft)+'px,'+top+'px)';
      const key=[version,first,count,colored].join('/');
      if(key===painted)return;painted=key;
      const labels=document.createDocumentFragment(),code=document.createDocumentFragment();
      segment.forEach((value,i)=>{
        const n=first+i+1, marker=el('span',issues.has(n)?'assist-line-issue':'',String(n));
        if(issues.has(n))marker.title=issues.get(n);labels.append(marker);
        if(colored){if(yamlMode==='ini')paintIni(code,value);else paintLine(code,value,yamlMode);}
        if(i+1<segment.length){labels.append('\n');if(colored)code.append('\n');}
      });
      numbers.replaceChildren(labels);paint.replaceChildren(code);
    }
    function later(){if(!frame)frame=requestAnimationFrame(draw);}
    field.addEventListener('scroll',later);
    field.addEventListener('compositionstart',()=>{composing=true;draw();});
    field.addEventListener('compositionend',()=>{composing=false;draw();});
    const sizing=new ResizeObserver(()=>{if(field.isConnected)later();else sizing.disconnect();});sizing.observe(field);
    return {shell,
      update(name){yamlMode=sourceDrafts.supportsAnalysis(name)?/\.ya?ml$/i.test(name):'ini';lines=field.value.split('\n');issues.clear();version++;draw();},
      diagnostics(rows){issues=new Map(rows.map(row=>[row.line,row.message]));version++;later();}
    };
  }
  return {mount};
})();
