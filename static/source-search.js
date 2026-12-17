'use strict';

const sourceSearch=(()=>{
  let controller=null,timer=null,previous='',wanted=60;
  function cancel(){
    clearTimeout(timer);
    controller?.abort();
    controller=null;
  }
  function show(panel,query,files,current,open){
    cancel();
    if(query!==previous){wanted=60;previous=query;}
    if(!query.trim()) return;
    const status=el('p','work-muted','Searching source…'),results=el('div'),footer=el('div');
    status.setAttribute('role','status');
    panel.append(status,results,footer);
    const request=new AbortController();controller=request;
    const active=()=>!request.signal.aborted && current() && panel.isConnected;
    timer=setTimeout(async()=>{
      if(!active()) return;
      try{
        const drafts=await sourceDrafts.overlays(true);
        if(!active()) return;
        const sizes=new Map(),skipped=new Set(),encoder=new TextEncoder();
        for(const [name,text] of Object.entries(drafts)){
          if(text.length>2*1024*1024 || encoder.encode(text).length>2*1024*1024){
            skipped.add(name);continue;
          }
          const size=encoder.encode(JSON.stringify(text)).length;
          if(size>12*1024*1024-65536) skipped.add(name);
          else sizes.set(name,size);
        }
        const names=[...new Set([workbench.sourcePath,...Object.keys(drafts).sort(),...files].filter(name=>name && !skipped.has(name)))];
        let offset=0,batch=[],overlays={},cursor=null;
        function takeBatch(){
          batch=[];overlays={};let bytes=0;
          while(offset<names.length && batch.length<48){
            const name=names[offset],draft=drafts[name];
            const size=sizes.get(name) || 0;
            if(batch.length && bytes+size>8*1024*1024) break;
            batch.push(name);offset++;bytes+=size;
            if(draft!==undefined) overlays[name]=draft;
          }
        }
        async function more(){
          footer.replaceChildren();
          try{
            while(active() && (cursor || offset<names.length)){
              if(!cursor) takeBatch();
              const data=await api('workspace-search',{query,paths:batch,drafts:overlays,cursor},request.signal);
              if(!active()) return;
              for(const hit of data.matches){
                const result=workbench.action(hit.path+' · '+hit.line+(hit.draft?' · draft':''),()=>open(hit),'work-result');
                result.dataset.sourceHit=hit.path;
                const excerpt=el('small','work-excerpt');
                excerpt.append(document.createTextNode(hit.before),el('mark','',hit.match),document.createTextNode(hit.after));
                result.append(excerpt);results.append(result);
              }
              cursor=data.next;
              if(results.childElementCount>=wanted && (cursor || offset<names.length)){
                footer.append(workbench.action('More matching lines',()=>{wanted=results.childElementCount+60;return more();}));
                break;
              }
              status.textContent='Searching source… '+(offset-batch.length+(cursor?.index ?? batch.length))+' of '+names.length+' files';
            }
            if(active()){
              const count=results.childElementCount;
              status.textContent=count?count+' matching source line'+(count===1?'':'s')+(footer.childElementCount?' shown':'')+'.':'No matching source lines.';
              if(skipped.size) status.append(' '+skipped.size+' oversized draft'+(skipped.size===1?' was':'s were')+' skipped.');
            }
          }catch(error){if(active()) status.textContent=error.message;}
        }
        await more();
      }catch(error){if(active()) status.textContent=error.message;}
    },200);
  }
  return {cancel,show};
})();
