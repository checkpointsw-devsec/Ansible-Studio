'use strict';

const githubThreadViews=new WeakMap();

function githubReviewThreads(container,review,call,redraw,currentTab,workspace,legacy,project){
  const session=serviceConnections.get('GitHub'),key=project+'#'+review.number;
  let view=githubThreadViews.get(session);
  if(!view || view.key!==key){
    view={key,open:false,expanded:new Set(),drafts:new Map(),pending:new Set(),filter:'all'};
    githubThreadViews.set(session,view);
  }
  const {action}=workbench,box=el('details','github-threads'),summary=el('summary','','Review threads'),panel=el('div');
  box.open=view.open;box.append(summary,panel);container.append(box);
  const threads=new Map();
  let activeRevision='',next=null,total=null,loaded=false,request=0,loading=false;
  let pageError='',scan=0,scanning=false,partial=false;
  const live=()=>box.open && box.isConnected && currentTab() && box.closest('dialog')?.open;
  function location(path,start,end){
    if(!end) return path || 'File location unavailable';
    return (path || 'File')+' · '+(start && start!==end?'lines '+start+'–'+end:'line '+end);
  }
  function area(side){return side==='LEFT'?'old side':side==='RIGHT'?'new side':'';}
  function addLink(parent,label,url){
    if(!url) return;
    try{parent.append(serviceConnections.link(label,url));}catch{/* The source location remains readable. */}
  }
  function addNote(list,n){list.append(el('p','review-note',(n.author || 'Reviewer')+' · '+n.body));}
  function mergeNotes(thread,incoming){
    const unique=new Map(thread.notes.map(n=>[n.id,n]));
    for(const n of incoming) unique.set(n.id,n);
    thread.notes=[...unique.values()];
  }
  function updateAction(label,id,update){
    return action(label,async()=>{
      if(view.pending.has(id))throw Error('An update to this conversation is already in progress.');
      view.pending.add(id);
      try{await update();}finally{view.pending.delete(id);}
    });
  }
  function showThread(thread){
    const block=el('details','github-thread'),reading=activeRevision,first=thread.notes[0];
    const state=thread.resolved===true?'Resolved':thread.resolved===false?'Outstanding':'State unavailable';
    const current=thread.line || !thread.originalLine?location(thread.path,thread.startLine,thread.line):
      'Originally '+location(thread.originalPath,thread.originalStart,thread.originalLine);
    block.dataset.thread=thread.id;block.open=view.expanded.has(thread.id);
    block.append(el('summary','',[state,thread.outdated?'Outdated':'',first?.author,current].filter(Boolean).join(' · ')));
    block.ontoggle=()=>{
      if(!block.isConnected)return;
      if(block.open)view.expanded.add(thread.id);else view.expanded.delete(thread.id);
    };
    if(thread.resolver) block.append(el('p','','Resolved by @'+thread.resolver));
    const old=el('div','github-original');
    const original=location(thread.originalPath,thread.originalStart,thread.originalLine);
    let sides=area(thread.side);
    if(thread.startSide && thread.startSide!==thread.side) sides=area(thread.startSide)+' → '+sides;
    old.append(el('p','work-path',['Original location',original,sides,thread.originalRevision].filter(Boolean).join(' · ')));
    if(thread.hunk){const context=el('details');context.append(el('summary','','Original diff'),el('pre','work-output',thread.hunk));old.append(context);}
    addLink(old,'Original comment on GitHub',thread.commentUrl);addLink(old,'Original commit',thread.commitUrl);
    if(thread.side==='RIGHT' && thread.originalPath && thread.originalRevision){
      const sourcePane=el('div');
      old.append(action('Open original source',async()=>{
        const source=await call('threadSource',{thread:thread.id,path:thread.originalPath,originalRevision:thread.originalRevision});
        if(live() && sourcePane.isConnected)gitUI.revisionView(sourcePane,source,source.startLine || source.line,source.line);
      }),sourcePane);
    }
    block.append(old);
    if(!thread.outdated && reading===review.revision && thread.side==='RIGHT' && thread.path && (thread.line || thread.fileLevel))
      block.append(action('Open reviewed source',()=>workspace.open(reading,thread.path,thread.line || 1)));
    const messages=el('div');
    for(const n of thread.notes) addNote(messages,n);
    if(thread.nextNotes)messages.append(action('More replies',async()=>{
      const cursor=thread.nextNotes,result=await call('threadNotes',{thread:thread.id,revision:reading,cursor});
      if(!live() || threads.get(thread.id)!==thread || reading!==activeRevision) return;
      if(result.next===cursor) throw Error('GitHub repeated the reply cursor. Refresh the conversations.');
      mergeNotes(thread,result.notes);thread.nextNotes=result.next;render();
    }));
    block.append(messages);
    if(reading===review.revision){
      const params={thread:thread.id,revision:reading};
      const controls=el('div','work-form');
      if(thread.canReply){
        const field=executionUI.input(controls,'Reply to thread',view.drafts.get(thread.id) || '');
        field.oninput=()=>{if(field.value)view.drafts.set(thread.id,field.value);else view.drafts.delete(thread.id);};
        controls.append(updateAction('Post thread reply',thread.id,async()=>{
          const body=field.value;let result;
          try{result=await call('threadReply',{...params,body});}
          catch(error){if(live())await load();throw error;}
          if(view.drafts.get(thread.id)===body)view.drafts.delete(thread.id);
          if(!live()){loaded=false;return;}
          if(result.revision!==reading || threads.get(thread.id)!==thread) return load();
          mergeNotes(thread,[result.note]);render();
        }));
      }
      if(thread.resolved===true?thread.canReopen:thread.resolved===false && thread.canResolve){
        controls.append(updateAction(thread.resolved?'Reopen thread':'Resolve thread',thread.id,async()=>{
          let result;
          try{result=await call('threadState',{...params,resolved:!thread.resolved});}
          catch(error){if(live())await load();throw error;}
          if(!live()){loaded=false;return;}
          if(result.revision!==reading || threads.get(thread.id)!==thread) return load();
          Object.assign(thread,result);render();
        }));
      }
      if(controls.children.length)block.append(controls);
    }
    return block;
  }
  function render(){
    const items=[...threads.values()],open=items.filter(t=>t.resolved===false).length;
    const incomplete=next || (Number.isInteger(total) && items.length<total);
    const count=open+' outstanding'+(incomplete?' among '+items.length+' loaded':'')+' · '+(total ?? items.length)+' total';
    summary.textContent='Review threads · '+count;
    const countLine=el('p','',count);countLine.setAttribute('role','status');
    panel.replaceChildren(countLine,action('Refresh threads',()=>{stopScan();return load();}));
    if(partial)panel.append(el('p','','GitHub withheld some comment or author details on the loaded pages.'));
    if(pageError)panel.append(el('p','','Additional threads could not be loaded. '+pageError));
    if(activeRevision!==review.revision){
      panel.append(el('p','work-path','Updated GitHub revision · '+activeRevision),action('Review updated pull request',redraw));
    }
    const form=el('div','work-form'),filter=executionUI.select(form,'Show review threads',[
      ['all','All threads'],['open','Outstanding'],['outdated','Outdated'],['resolved','Resolved']
    ],view.filter);
    filter.value=view.filter;filter.onchange=()=>{stopScan();view.filter=filter.value;render();};panel.append(form);
    const matches=items.filter(t=>view.filter==='all' || (view.filter==='open' && t.resolved===false) ||
      (view.filter==='resolved' && t.resolved===true) || (view.filter==='outdated' && t.outdated));
    for(const thread of matches)panel.append(showThread(thread));
    if(!matches.length)panel.append(el('p','',items.length?'No matching threads on the loaded pages.':'No review threads.'));
    if(scanning)panel.append(action('Stop loading threads',()=>{stopScan();render();}));
    else if(next){
      panel.append(action('More threads',()=>load(next)));
      if(view.filter!=='all')panel.append(action('Search remaining thread pages',loadRemaining));
    }
  }
  function stopScan(){scan++;scanning=false;}
  async function loadRemaining(){
    const turn=++scan,seen=new Set();scanning=true;render();
    try{
      while(live() && turn===scan && next && !seen.has(next)){
        seen.add(next);
        if(!await load(next))return;
      }
      if(turn===scan && seen.has(next))pageError='GitHub repeated a thread page. Refresh the conversations.';
    }finally{
      if(turn===scan){scanning=false;if(live())render();}
    }
  }
  async function fallback(page=1){
    const serial=request,old=await call('legacyThreads',{page});
    if(!live() || serial!==request)return;
    const reading=el('div','github-legacy');
    panel.querySelector('.github-legacy')?.remove();panel.append(reading);
    legacy(reading,old,()=>{
      if(page>1)reading.append(action('Previous comment page',()=>fallback(page-1)));
      if(old.nextThreads)reading.append(action('More comments',()=>fallback(page+1)));
    });
    if(!old.threads.length)reading.append(el('p','','No line comments on this page.'));
  }
  async function load(cursor=null){
    const serial=++request;loading=true;
    if(!loaded)panel.replaceChildren(el('p','','Loading review threads…'));
    try{
      const data=await call('threads',{cursor,revision:cursor?activeRevision:review.revision});
      if(!live() || serial!==request)return;
      if(cursor && cursor===data.next)throw Error('GitHub repeated the thread cursor.');
      if(!cursor)threads.clear();
      partial=!!data.partial || (!!cursor && partial);
      for(const thread of data.threads)threads.set(thread.id,thread);
      activeRevision=data.revision;next=data.next;total=data.total;loaded=true;pageError='';render();return true;
    }catch(error){
      if(!live() || serial!==request)return;
      if(cursor && loaded){pageError=error.message;render();return false;}
      loaded=false;activeRevision='';next=null;threads.clear();summary.textContent='Review threads · State unavailable';
      panel.replaceChildren(el('p','','Review thread state unavailable. '+error.message),action('Retry threads',()=>load()),
        action('Read line comments',()=>fallback()));
    }finally{if(serial===request)loading=false;}
  }
  box.ontoggle=()=>{
    view.open=box.open;
    if(!box.open){request++;loading=false;stopScan();}
    else if(!loading){if(loaded)render();else load();}
  };
  if(box.open)load();
}
