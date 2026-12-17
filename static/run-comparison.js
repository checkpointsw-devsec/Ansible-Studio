'use strict';

const runComparison=(()=>{
  let preferred='',openNext=false;
  const sessions=new WeakMap();
  function prefer(id){preferred=id;openNext=true;}
  function attach(parent,job,session,currentTab,call){
    if(!session)return;
    let byJob=sessions.get(session);if(!byJob){byJob=new Map();sessions.set(session,byJob);}
    const key=String(job.id);
    let state=byJob.get(key);
    if(!state){state={open:false,local:'',data:null,host:'',kind:'',pages:3};byJob.set(key,state);if(byJob.size>30)byJob.delete(byJob.keys().next().value);}
    if(openNext){if(state.local!==preferred)state.data=null;state.local=preferred;state.open=true;openNext=false;}
    const details=el('details','run-comparison');details.open=state.open;
    details.append(el('summary','','Compare with local run'));const body=el('div');details.append(body);parent.append(details);
    let revision=0,history=null;
    const live=turn=>turn===revision && currentTab() && details.isConnected && details.open;
    async function draw(){
      if(!details.open)return;
      const turn=++revision;body.replaceChildren(el('p','work-muted','Loading local runs…'));
      try{
        history=history || (await api('job-history')).jobs.filter(j=>j.kind==='playbook');
        if(!live(turn))return;
        body.replaceChildren();
        if(!history.length){body.append(el('p','work-muted','Run or check a saved playbook locally to compare its outcomes with this AWX job.'));return;}
        if(!history.some(j=>j.id===state.local)){state.data=null;state.local=history.find(j=>j.entry===job.playbook)?.id || history[0].id;}
        const form=el('div','work-form');
        const options=history.map(j=>[j.id,[j.entry || 'Playbook',j.inventory?.label,j.status,j.started?new Date(j.started*1000).toLocaleString():j.id.slice(0,8)].filter(Boolean).join(' · ')]);
        const select=executionUI.select(form,'Local run to compare',options,state.local);
        select.onchange=()=>{state.local=select.value;preferred=select.value;state.data=null;state.host=state.kind='';draw();};
        form.append(workbench.action(state.data?'Refresh run comparison':'Compare runs',()=>fetchResult(0)));body.append(form);
        if(state.data)results(body,state.data);
        if(state.focus){
          const field=[...body.querySelectorAll('[aria-label]')].find(e=>e.getAttribute('aria-label')===state.focus) || body.querySelector('.run-compare-status');
          field?.focus({preventScroll:true});state.focus='';
        }
        async function fetchResult(offset,extend=false){
          const focus=document.activeElement?.getAttribute('aria-label') || 'comparison result';
          const request=++revision,local=state.local,pages=extend?Math.min(25,state.pages+5):state.pages;
          const note=el('p','work-muted','Comparing host task outcomes…');note.setAttribute('role','status');body.append(note);
          try{
            const data=await call('compare-local',{id:job.id,local,pages,offset,host:state.host,kind:state.kind});
            if(!live(request) || state.local!==local)return;
            state.pages=pages;state.data=data;state.focus=focus;draw();
          }catch(error){if(live(request))note.textContent=error.message;}
        }
        function results(root,data){
          const labels={same:'Recorded task outcomes match',different:'Task outcomes differ',incomplete:'Comparison incomplete'};
          const summary=el('h3','run-compare-status',labels[data.state]);summary.setAttribute('role','status');summary.tabIndex=-1;root.append(summary);
          root.append(el('p','work-muted',data.matched+' matched outcomes · '+data.localCount+' local task results · '+data.awxCount+' AWX task results'));
          if(data.local.reason)root.append(el('p','work-muted',data.local.reason));
          if(data.awx.reason)root.append(el('p','work-muted',data.awx.reason));
          if(data.awx.more)root.append(workbench.action('Read more AWX events',()=>fetchResult(0,true)));
          if(!data.localCount && !data.awxCount)root.append(el('p','work-muted','Neither event stream contains a comparable host task outcome.'));
          if(data.first){const first=el('section','run-first-difference');first.append(el('h4','','First observed difference'));
            first.append(eventRow(data.first));root.append(first);}
          const meta=el('details','run-environments');meta.open=true;meta.append(el('summary','','Run inputs and revisions'));
          const table=el('table');const head=el('tr');for(const text of ['Input','Local run','AWX job'])head.append(el('th','',text));table.append(head);
          function line(label,a,b){
            const tr=el('tr');const th=el('th','',label);th.scope='row';tr.append(th,el('td','',a || 'Unavailable'),el('td','',b || 'Unavailable'));table.append(tr);
          }
          const a=data.local,b=data.awx;
          line('Entry playbook',a.entry,b.entry);line('Mode',a.mode,b.mode);line('Status',a.status,b.status);
          line('Git commit',a.revision,b.revision);if(b.intended)line('Reviewed commit',null,b.intended);
          line('Inventory',a.inventory,b.inventory);if(a.inventoryRevision)line('Inventory file SHA-256',a.inventoryRevision,null);
          line('Execution environment',a.environment,[b.environment,b.image && (b.image+(b.imageSource==='current configuration'?' (current configuration)':''))].filter(Boolean).join(' · '));
          if(a.core || b.core)line('Ansible Core',a.core,b.core);
          meta.append(table);
          if(a.dirty===true)meta.append(el('p','work-muted','The local checkout contained uncommitted changes when the run started.'));
          if(a.revision && b.revision){
            const same=a.revision===b.revision,short=a.revision.startsWith(b.revision) || b.revision.startsWith(a.revision);
            const description=same?'Both runs report the same Git commit.':short?
              'The reported commit prefixes match. One run recorded an abbreviated revision.':'The runs report different Git commits.';
            meta.append(el('p','work-muted',description));
          }
          if(a.status && b.status && a.status.replace('cancelled','canceled')!==b.status.replace('cancelled','canceled'))
            meta.append(el('p','work-muted','Overall job status differs · Local '+a.status+' · AWX '+b.status));
          root.append(meta);
          if(data.hostOutcomes){
            const hostBox=el('details','run-host-outcomes');hostBox.append(el('summary','','Outcomes by host ('+Object.keys(data.hostOutcomes).length+')'));
            const holder=el('div');hostBox.append(holder);root.append(hostBox);
            hostBox.ontoggle=()=>{
              if(!hostBox.open || holder.childElementCount)return;
              const all=Object.entries(data.hostOutcomes).sort(([a],[b])=>a.localeCompare(b));
              const search=el('input');search.type='search';search.placeholder='Filter hosts';search.setAttribute('aria-label','Filter host outcomes');
              const entries=el('div');if(all.length>40)holder.append(search);holder.append(entries);
              function show(max=40){
                entries.replaceChildren();const filtered=all.filter(([host])=>host.toLowerCase().includes(search.value.toLowerCase()));
                for(const [host,counts] of filtered.slice(0,max)){
                  const item=el('section','run-difference');item.append(el('strong','',host || 'Host unavailable'));
                  for(const [side,label] of [['local','Local'],['awx','AWX']]){
                    const tally=Object.entries(counts[side]).map(([kind,n])=>n+' '+kind).join(' · ');
                    item.append(el('span','work-muted',label+' · '+(tally || 'No observed tasks')));
                  }
                  entries.append(item);
                }
                if(filtered.length>max)entries.append(workbench.action('Show more hosts',()=>show(max+40)));
              }
              search.oninput=()=>show();show();
            };
          }
          if(!data.total)return;
          const filters=el('div','work-form');
          const h=executionUI.select(filters,'Comparison host filter',[['','All hosts'],...data.hosts],state.host);
          const k=executionUI.select(filters,'Difference filter',[['','All differences'],...Object.keys(data.counts)],state.kind);
          h.onchange=k.onchange=()=>{state.host=h.value;state.kind=k.value;fetchResult(0);};
          root.append(filters);
          const rows=el('div','run-differences');
          rows.append(el('h4','',data.filtered+' observed difference'+(data.filtered===1?'':'s')));root.append(rows);
          for(const row of data.differences)rows.append(eventRow(row));
          const nav=el('div','work-toolbar');
          if(data.offset>0)nav.append(workbench.action('Previous differences',()=>fetchResult(Math.max(0,data.offset-data.limit))));
          if(data.offset+data.differences.length<data.filtered)nav.append(workbench.action('Next differences',()=>fetchResult(data.offset+data.limit)));
          root.append(nav);
          function eventRow(change){
            const entry=change.local || change.awx,box=el('div','run-difference');
            box.append(el('strong','',[entry.host || 'Host unavailable',entry.task || 'Task name unavailable'].join(' · ')),
              el('span','work-muted',change.kind+(change.uncertain?' · unverified':'')+(entry.play?' · '+entry.play:'')));
            const sides=el('div','run-outcomes');box.append(sides);
            for(const [which,label] of [['local','Local'],['awx','AWX']]){
              const e=change[which],col=el('div');sides.append(col);
              col.append(el('strong','',label+' · '+(e?(e.unknownChanged?'ok or changed':e.outcome):'No observed result')));
              if(e?.hostPosition)col.append(el('small','work-muted','Host task '+e.hostPosition));
              if(e?.rc!=null)col.append(el('small','work-muted','Return code '+e.rc));
              if(e?.failureMessage)col.append(el('small','work-muted',e.failureMessage));
              if(!e?.path)continue;
              col.append(el('small','work-muted',e.path+' · line '+e.line));
              if(e.protected)continue;
              if(which==='local' && e.sourceRevisions?.length)col.append(workbench.action('Open local run source',()=>runSource.open(data.local.id,e)));
              if(which==='awx'){
                const actual=data.awx.revision;
                if(/^[a-f0-9]{40,64}$/i.test(actual || '') && !['new','pending','waiting'].includes(data.awx.status))
                  col.append(workbench.action('Open AWX revision',async()=>{
                    const source=await api('git-source',{ref:actual,path:e.path,repositoryPath:true});
                    if(!currentTab() || !box.isConnected)return;
                    const pane=el('div');box.append(pane);gitUI.revisionView(pane,source,e.line);
                  }));
                const link=awxRevisions.sourceLink(data.awx.reviewRun,e);if(link)col.append(link);
              }
            }
            return box;
          }
        }
      }catch(error){if(live(turn))body.replaceChildren(el('p','work-muted',error.message),workbench.action('Retry',draw));}
    }
    details.ontoggle=()=>{state.open=details.open;if(state.open)draw();else revision++;};
    if(state.open)draw();
  }
  return {prefer,attach,pending:()=>openNext};
})();