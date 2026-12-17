'use strict';

function installReviewProvider(spec) {
  const {service,initial,noun}=spec, {action,row}=workbench,{input}=executionUI;
  const state={project:'',number:'',page:1,files:1,threads:1,pipelines:1,search:'',head:'',origin:''};
  const redraw=()=>workbench.openTab(service);
  let expandedRevision='', expandedPaths=new Set();
  const workspace=makeReviewWorkspace(service,()=>({project:state.project,number:state.number}),redraw);
  const call=(op,data={})=>serviceConnections.call(service,spec.route,op,{project:state.project,number:state.number,...data});
  function pages(container,field,next,label){
    if(state[field]>1) container.append(action('Previous '+label,()=>{state[field]--;return redraw();}));
    if(next) container.append(action('More '+label,()=>{state[field]++;return redraw();}));
  }
  function selected(n){state.number=n;state.files=state.threads=state.pipelines=1;return redraw();}
  function patchView(container,file,review){
    const version=JSON.stringify([state.origin,state.project,state.number,review.revision]);
    if(version!==expandedRevision){expandedRevision=version;expandedPaths=new Set();}
    const details=el('details','review-file');details.append(el('summary','work-path',file.path));container.append(details);
    details.open=expandedPaths.has(file.path);
    details.ontoggle=()=>{
      if(!details.isConnected || version!==expandedRevision)return;
      if(details.open)expandedPaths.add(file.path);else expandedPaths.delete(file.path);
      if(!details.open || details.children.length>1) return;
      const diff=el('div','review-diff'),comment=el('div','work-form');
      details.append(diff,comment);
      if(review.revision) diff.append(action('Open full source at reviewed commit',()=>workspace.open(review.revision,file.path)));
      if(file.limited || !file.patch) diff.append(el('p','','The provider supplied a partial patch.'));
      let old=0,newLine=0,hunk=false;
      for(const line of file.patch.split('\n')){
        const match=line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
        if(match){old=Number(match[1]);newLine=Number(match[2]);hunk=true;}
        const ch=line[0],change=hunk && (ch==='+' || ch==='-');
        const number=ch==='-'?old:newLine;
        if(change){
          const side=ch==='-'?'old':'new';
          const hit=action(number+'  '+line,()=>{
            comment.replaceChildren();
            const body=input(comment,'Comment on '+file.path+' line '+number);
            comment.append(action('Post line comment',async()=>{
              await call('comment',{revision:review.revision,path:file.path,oldPath:file.oldPath,side,line:number,body:body.value});
              await redraw();
            }));body.focus();
          },ch==='+'?'review-added':'review-removed');
          diff.append(hit);
        } else diff.append(el('div','',line));
        if(hunk && !match && ch!=='\\'){if(ch!=='-') newLine++;if(ch!=='+')old++;}
      }
    };
  }
  function discussion(container,review,pager=()=>pages(container,'threads',review.nextThreads,'discussions')){
    container.append(el('h3','','Review discussions'));
    for(const thread of review.threads || []){
      if(!thread.notes.length) continue;
      const block=el('details');const first=thread.notes[0],pos=first.position;
      block.append(el('summary','',[(first.author || 'Reviewer'),pos?.new_path || pos?.old_path,pos?.new_line || pos?.old_line,first.resolved?'Resolved':''].filter(Boolean).join(' · ')));
      for(const n of thread.notes) block.append(el('p','review-note',(n.author || '')+' · '+n.body));
      const form=el('div','work-form'),reply=input(form,'Reply to discussion');
      form.append(action('Post reply',async()=>{await call('reply',{thread:thread.id,body:reply.value});await redraw();}));
      if(thread.notes.some(n=>n.resolvable)) form.append(action(first.resolved?'Reopen discussion':'Resolve discussion',async()=>{
        await call('resolve',{thread:thread.id,resolved:!first.resolved});await redraw();
      }));
      block.append(form);container.append(block);
    }
    pager();
  }
  async function draw(container,currentTab) {
    if(workspace.active) return workspace.draw(container,currentTab);
    const session=serviceConnections.connect(container,service,initial,redraw);
    if(!session){workspace.reset();state.origin='';state.number='';return;}
    if(state.origin && state.origin!==session.base){state.project='';state.number='';}
    state.origin=session.base;
    const projectForm=el('div','work-form'),project=input(projectForm,'Repository namespace/project',state.project);
    projectForm.append(action('Use checkout',async()=>{
      const git=await api('git-identity');
      if(!git.remoteKey) throw Error('The checkout has no recognized remote.');
      project.value=git.remoteKey.split('/').slice(1).join('/');state.head=git.branch;
    }),action('Open repository',()=>{state.project=project.value.trim();state.number='';state.page=1;return redraw();}));
    container.append(projectForm);
    if(!state.project) return;
    if(state.number){
      const review=await call('detail',{page:state.files,threadPage:state.threads,pipelinePage:state.pipelines,providerThreads:!!spec.discussions});
      if(!currentTab()) return;
      container.append(action('Back to requests',()=>selected('')),action('Refresh review',redraw),el('h2','',review.title),
        el('p','work-path',review.head+' → '+review.base+' · '+(review.revision || 'Revision pending')));
      if(review.url) container.append(serviceConnections.link('Open in '+service,review.url));
      workspace.controls(container,review);
      if(spec.actions) spec.actions(container,review,call,redraw,currentTab);
      container.append(el('h3','','Changed files'));
      for(const f of review.files) patchView(container,f,review);
      pages(container,'files',review.next,'files');
      if(spec.discussions) spec.discussions(container,review,call,redraw,currentTab,workspace,discussion,state.project);
      else discussion(container,review);
      spec.activity(container,review,call,(next)=>pages(container,'pipelines',next,service==='GitHub'?'checks':'pipelines'),workspace);
      return;
    }
    const form=el('div','work-form'),query=input(form,'Search open requests',state.search),number=input(form,'Open by number','','number');
    form.append(action('Search',()=>{state.search=query.value;state.page=1;return redraw();}),action('Open '+noun,()=>selected(number.value)));
    container.append(form);
    const list=await call('list',{page:state.page,search:state.search});
    if(!currentTab()) return;
    for(const item of list.items) container.append(row('#'+item.number+' '+item.title,[item.head,item.base].filter(Boolean).join(' → '),()=>selected(item.number)));
    pages(container,'page',list.next,'requests');
    const create=el('details');create.append(el('summary','','Create '+noun));
    const fields=el('div','work-form'),title=input(fields,'Title'),head=input(fields,'Source branch',state.head),
      base=input(fields,'Target branch','main'),description=input(fields,'Description');
    fields.append(action('Create '+noun,async()=>{
      const created=await call('create',{title:title.value,head:head.value,base:base.value,description:description.value});
      await selected(created.number);
    }));
    create.append(fields);container.append(create);
  }
  workbench.register(service,draw);
  return {open:selected};
}

installReviewProvider({service:'GitLab',initial:'https://gitlab.com',noun:'merge request',route:'remote-gitlab',actions:gitlabApprovalPanel,
  activity(container,review,call,pages,workspace){
    container.append(el('h3','','Merge request pipelines'));
    for(const p of review.pipelines){
      const panel=el('div');
      async function show(n){
        const result=await call('jobs',{id:p.id,page:n});panel.replaceChildren();
        for(const job of result.items){
          const output=el('div');
          panel.append(workbench.row(job.status+' · '+job.name,'Open job trace',async()=>{
            const trace=await call('trace',{id:job.id});output.replaceChildren(el('pre','work-output',trace.text));
            for(const name of trace.assertions || []) output.append(workbench.row('Open failed assertion',name+' @ '+p.sha.slice(0,12),async()=>{
              if(p.sha===review.revision) return workspace.open(p.sha,name,1,'name: Studio assertion');
              const source=await api('git-source',{ref:p.sha,path:name,repositoryPath:true});
              const line=source.text.split('\n').findIndex(v=>v.trim().endsWith('name: Studio assertion'))+1;
              const pane=el('div');output.prepend(pane);gitUI.revisionView(pane,source,line);
            }));
            if(trace.truncated)output.append(el('p','','Partial job trace.'));
          }),output);
          if(job.web_url) panel.append(serviceConnections.link('Job in GitLab',job.web_url));
        }
        if(n>1)panel.append(workbench.action('Previous jobs',()=>show(n-1)));
        if(result.next)panel.append(workbench.action('More jobs',()=>show(n+1)));
      }
      container.append(workbench.row('#'+p.id+' · '+p.status,p.sha,()=>show(1)),panel);
    }
    pages(review.nextPipelines);
  }});
