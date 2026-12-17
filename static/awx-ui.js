'use strict';

const awxUI=(()=>{
  let template=null,job=null,search='',page=1,eventPage=1,update=null,connectionKey='',mode='templates';
  let review=null;
  const call=(op,values)=>serviceConnections.call('AWX','remote-awx',op,values);
  const {input,select}=executionUI,{action,row}=workbench;
  const terminal=new Set(['successful','failed','error','canceled','cancelled']);
  function inventoryButton(id){
    const panel=el('div');
    panel.append(action('Inventory #'+id,async()=>{
      const inventory=await call('inventory',{id});
      panel.replaceChildren(el('p','',inventory.name+' · '+(inventory.total_hosts ?? '—')+' hosts · '+(inventory.total_groups ?? '—')+' groups'));
    }));return panel;
  }
  const jobReads=new WeakMap();
  async function jobView(container,currentTab,id) {
    const page=eventPage,prior=jobReads.get(container);
    const session=serviceConnections.get('AWX');
    const cache=prior?.id===id && prior.session===session?prior.cache:new Map();
    const request={id,cache,session};jobReads.set(container,request);
    const data=await call('job',{id,page});
    if(!currentTab() || jobReads.get(container)!==request) return;
    const previous=executionUI.openFailures(container);
    container.replaceChildren(el('h3','',(data.name || 'Job')+' · '+data.status),el('p','work-path','Job '+data.id+' · '+(data.revision || 'Revision unavailable')));
    awxRevisions.record(container,data);
    runComparison.attach(container,data,session,()=>currentTab() && jobReads.get(container)===request,call);
    const bar=el('div','work-toolbar');
    bar.append(action('Refresh job',()=>jobView(container,currentTab,id)));
    if(!terminal.has(data.status)) bar.append(action('Cancel job',async()=>{await call('cancel',{id});await jobView(container,currentTab,id);}));
    if(eventPage>1) bar.append(action('Newer events',()=>{eventPage--;return jobView(container,currentTab,id);}));
    if(data.next) bar.append(action('Older events',()=>{eventPage++;return jobView(container,currentTab,id);}));
    container.append(bar);
    if(data.inventory) container.append(inventoryButton(data.inventory));
    if(data.eventsUnavailable) container.append(el('p','','AWX job events are unavailable to this account.'));
    for(const [index,summary] of data.events.entries()){
      const event=summary.detailId && cache.get(summary.detailId) || summary;
      const label=[event.outcome,event.host,event.task].filter(Boolean).join(' · ');
      const actual=data.reviewRun?data.reviewRun.actual:data.revision;
      const follow=event.path && actual?async()=>{
        const source=await api('git-source',{ref:actual,path:event.path,repositoryPath:true});
        const pane=el('div');container.prepend(pane);gitUI.revisionView(pane,source,event.line);
      }:null;
      const providerLink=awxRevisions.sourceLink(data.reviewRun,event);
      const key=id+'-'+(event.eventId ?? (page+'-'+index));
      const box=executionUI.failureResult(container,event,follow,key,previous);
      if(box){
        if(providerLink) box.append(providerLink);
        if(event.detailId) box.append(action('Load AWX event details',async()=>{
          const detail=await call('job-event',{id,event:event.detailId});
          if(!currentTab() || jobReads.get(container)!==request) return;
          if(cache.size>=100) cache.delete(cache.keys().next().value);
          cache.set(event.detailId,detail);await jobView(container,currentTab,id);
        }));
        continue;
      }
      if(follow) container.append(row(label,event.path+' · '+event.line,follow));
      else container.append(el('p','',label));
      if(providerLink) container.append(providerLink);
    }
    if(data.reviewRun && !terminal.has(data.status)){
      const refresh=()=>{
        if(!currentTab() || jobReads.get(container)!==request)return;
        if(container.querySelector('.run-comparison[open]')){setTimeout(refresh,3000);return;}
        jobView(container,currentTab,id).catch(err=>{if(currentTab() && jobReads.get(container)?.id===id)workbench.message(err.message);});
      };
      setTimeout(refresh,3000);
    }
  }
  function prompts(box,info,reviewed=false){
    const getters=[];
    for(const spec of info.survey){
      const title=spec.question_name || spec.variable,type=spec.type;
      const choices=Array.isArray(spec.choices)?spec.choices:String(spec.choices || '').split('\n').filter(Boolean);
      let node;
      if(type==='multiplechoice') node=select(box,title,[['',''],...choices],spec.default || '');
      else if(type==='multiselect'){
        node=select(box,title,choices);node.multiple=true;
        const defaults=Array.isArray(spec.default)?spec.default:String(spec.default || '').split('\n');
        for(const opt of node.options) opt.selected=defaults.includes(opt.value);
      }else node=input(box,title,spec.default ?? '',type==='password'?'password':['integer','float'].includes(type)?'number':'text');
      if(type==='float') node.step='any';
      node.required=!!spec.required;node.dataset.awxPrompt='survey/'+spec.variable;
      getters.push((p,extra)=>{
        if(!node.reportValidity()) throw Error('Complete '+title+'.');
        if(!node.value) return;
        extra[spec.variable]=type==='multiselect'?[...node.selectedOptions].map(o=>o.value):
          ['integer','float'].includes(type)?Number(node.value):node.value;
      });
    }
    for(const name of info.prompts){
      if(reviewed && name==='scm_branch') continue;
      const title={credentials:'Credential IDs',instance_groups:'Instance group IDs',labels:'Label IDs',
        inventory:'Inventory ID',execution_environment:'Execution environment ID'}[name] || name.replaceAll('_',' ');
      const multiple=['credentials','instance_groups','labels'].includes(name);
      const numeric=['inventory','execution_environment','forks','timeout','verbosity','job_slice_count'].includes(name);
      const options=name==='job_type'?['check','run']:name==='diff_mode'?[['true','On'],['false','Off']]:null;
      const node=options?select(box,title,[['','Template default'],...options]):input(box,title+(multiple?' (comma separated)':''),'',numeric?'number':'text');
      node.dataset.awxPrompt='override/'+name;
      getters.push(p=>{
        if(!node.value) return;
        if(multiple){
          const ids=node.value.split(',').map(v=>v.trim());
          if(!ids.every(v=>/^[1-9]\d*$/.test(v))) throw Error('Enter numeric '+title.toLowerCase()+'.');
          p[name]=ids.map(Number);
        }else p[name]=numeric?Number(node.value):name==='diff_mode'?node.value==='true':node.value;
      });
    }
    let raw;
    if(info.extra || info.needed.length){raw=input(box,'Extra variables (JSON)');raw.dataset.awxPrompt='extra_vars';}
    for(const n of info.passwords){
      const node=input(box,n,'','password');node.dataset.awxPrompt='credential/'+n;getters.push(p=>{if(node.value)(p.credential_passwords ||= {})[n]=node.value;});
    }
    return ()=>{
      const p={},extra=raw?.value?JSON.parse(raw.value):{};
      if(!extra || Array.isArray(extra) || typeof extra!=='object') throw Error('Enter a JSON object for extra variables.');
      for(const getter of getters) getter(p,extra);
      if(Object.keys(extra).length)p.extra_vars=extra;
      return p;
    };
  }
  async function refreshInputs(container,redraw,session,selected){
    const previous=new Map([...container.querySelectorAll('[data-awx-prompt]')].map(n=>[n.dataset.awxPrompt,n]));
    await redraw();
    if(workbench.activeTab!=='AWX' || mode!=='templates' || template!==selected || serviceConnections.get('AWX')!==session) return;
    for(const node of container.querySelectorAll('[data-awx-prompt]')){
      const old=previous.get(node.dataset.awxPrompt);
      if(!old || node.type!==old.type) continue;
      if(node.multiple){
        const values=new Set([...old.selectedOptions].map(o=>o.value));
        for(const opt of node.options) opt.selected=values.has(opt.value);
      }else if(!node.options || [...node.options].some(o=>o.value===old.value)) node.value=old.value;
    }
  }
  async function draw(container,currentTab){
    const redraw=()=>workbench.openTab('AWX'),session=serviceConnections.connect(container,'AWX','',redraw);
    if(review && (!session || mode==='templates')) awxRevisions.intent(container,review,()=>{review=null;return redraw();});
    if(!session){template=job=update=null;mode=runComparison.pending()?'jobs':'templates';workflowUI.reset();connectionKey='';return;}
    if(connectionKey!==session.base){template=job=update=null;page=1;workflowUI.reset();connectionKey=session.base;}
    const tabs=el('div','work-toolbar');
    for(const [key,label] of [['templates','Job templates'],['jobs','Jobs'],['workflows','Workflow runs']]){
      const btn=action(label,()=>{mode=key;return redraw();});btn.setAttribute('aria-pressed',String(mode===key));tabs.append(btn);
    }
    container.append(tabs);
    if(mode==='workflows') return workflowUI.draw(container,currentTab);
    if(mode==='jobs') return jobsView(container,currentTab);
    const filters=el('div','work-form'),q=input(filters,'Find job templates',search);
    filters.append(action('Search',()=>{search=q.value;page=1;template=null;return redraw();}));container.append(filters);
    const list=await call('templates',{search,page});if(!currentTab()) return;
    const menu=select(filters,'Job template',[['','Choose a template'],...list.items.map(t=>[String(t.id),t.name])],String(template || ''));
    menu.onchange=()=>{template=menu.value || null;update=null;redraw();};
    if(page>1) filters.append(action('Previous templates',()=>{page--;return redraw();}));
    if(list.next) filters.append(action('More templates',()=>{page++;return redraw();}));
    if(template){
      const [info,git]=await Promise.all([call('template',{id:template,...(review?{review}:{})}),api('git-identity').catch(()=>({repository:false}))]);
      if(!currentTab()) return;
      container.append(el('h3','',info.name),el('p','',info.playbook+' · Inventory '+(info.inventory || 'prompted')+' · Execution environment '+(info.environment || 'controller default')));
      const rev=info.project.scm_revision;
      container.append(el('p','work-path','AWX project '+(info.project.name || '')+' · '+(info.branch || 'default branch')+' · '+(rev || 'no synced revision')));
      if(git.repository){
        container.append(el('p','work-path','Local '+(git.branch || 'detached')+' · '+git.head+' · '+git.files.length+' changed files · '+pendingFiles().length+' unsaved drafts'));
        if(info.project.repository && git.remoteKey===info.project.repository)
          container.append(el('p','',git.upstream?git.ahead+' unpushed commits · last fetched upstream '+git.upstreamHead+
            (rev && rev!==git.upstreamHead?' · AWX has a different synced revision':''):'No tracking branch configured.'));
        else container.append(el('p','','Verify the checkout and AWX source repository before comparing revisions.'));
      }
      const selected=template,refresh=()=>refreshInputs(container,redraw,session,selected);
      if(info.comparison) awxRevisions.comparison(container,info.comparison,refresh);
      if(info.project.id && info.project.scm_type && info.project.canSync) container.append(action('Sync AWX project',async()=>{
        const next=await call('sync',{id:info.project.id,...(info.comparison?{template,review,fingerprint:info.comparison.fingerprint}:{})});if(!currentTab()) return;update=next.id;await refresh();
      }));
      if(update){
        const sync=await call('sync-status',{id:update});
        if(!currentTab()) return;
        container.append(el('p','','Project update '+update+' · '+sync.status+(sync.scm_revision?' · '+sync.scm_revision:'')),action('Refresh sync',refresh));
      }
      if(!info.canLaunch){container.append(el('p','','This account has read-only access to the template.'));return;}
      const form=el('div','work-form');
      const revisions=info.comparison?awxRevisions.controls(form,info.comparison):()=>({});
      const inputs=prompts(form,info,!!info.comparison);container.append(form);
      form.append(action('Launch AWX job',async()=>{
        const next=await call('launch',{id:template,...revisions(),inputs:inputs()});
        if(!currentTab() || serviceConnections.get('AWX')!==session) return;
        job=next.id;eventPage=1;mode='jobs';await redraw();
        const notes=[next.storageWarning,next.ignored.length?'AWX ignored these inputs · '+next.ignored.join(', '):''].filter(Boolean);
        if(notes.length) workbench.message(notes.join(' '));
      }));
    }
  }
  async function jobsView(container,currentTab){
    const redraw=()=>workbench.openTab('AWX');
    const lookup=el('div','work-form'),id=input(lookup,'Existing job ID',job || '','number');
    lookup.append(action('Open job',()=>{job=id.value;eventPage=1;return redraw();}));container.append(lookup);
    if(job){const out=el('div');container.append(out);await jobView(out,currentTab,job);}
  }
  workbench.register('AWX',draw);
  return {call,jobView,inventoryButton,fromReview:intent=>{review=intent;mode='templates';update=null;return workbench.openTab('AWX');},compareLocal:id=>{runComparison.prefer(id);mode='jobs';eventPage=1;return workbench.openTab('AWX');},openJob:id=>{mode='jobs';job=id;eventPage=1;return workbench.openTab('AWX');}};
})();
