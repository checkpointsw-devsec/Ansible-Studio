'use strict';

installReviewProvider({service:'GitHub',initial:'https://api.github.com',noun:'pull request',route:'remote-github',discussions:githubReviewThreads,
  actions(container,review,call,redraw) {
    const details=el('details');details.append(el('summary','','Reviewers and decisions'));
    details.append(el('p','','Requested reviewers · '+(review.reviewers.join(', ') || 'None')));
    for(const entry of review.reviews) details.append(el('p','',entry.author+' · '+entry.state+' · '+(entry.revision || '')));
    const form=el('div','work-form');
    const users=executionUI.input(form,'Reviewer logins (comma separated)');
    form.append(workbench.action('Request reviewers',async()=>{
      await call('reviewers',{reviewers:users.value.split(',').map(s=>s.trim()).filter(Boolean)});await redraw();
    }));
    const decision=executionUI.select(form,'Review decision',[['COMMENT','Comment'],['APPROVE','Approve'],['REQUEST_CHANGES','Request changes']]);
    const body=executionUI.input(form,'Review comment');
    form.append(workbench.action('Submit review',async()=>{
      await call('review',{event:decision.value,body:body.value,revision:review.revision});await redraw();
    }));
    details.append(form);container.append(details);
  },
  activity(container,review,call,pages,workspace) {
    container.append(el('h3','','Checks for '+review.revision.slice(0,12)));
    if(review.required.length) container.append(el('p','','Required checks · '+review.required.join(', ')));
    else if(!review.requiredKnown) container.append(el('p','','Required-check settings are unavailable with this connection.'));
    for(const check of review.checks){
      const label=[check.status,check.name,check.required?'Required':'',check.revision.slice(0,12)].filter(Boolean).join(' · ');
      const line=el('div');line.append(check.url?serviceConnections.link(label,check.url):el('p','',label));container.append(line);
      if(check.id && ['failure','action_required','timed_out'].includes(check.status)){
        const locations=el('div');
        async function annotations(page){
          const result=await call('annotations',{id:check.id,page});locations.replaceChildren();
          for(const a of result.items) locations.append(workbench.row(a.title || a.message || 'Check annotation',a.path+' · '+a.start_line,async()=>{
            if(check.revision===review.revision) return workspace.open(check.revision,a.path,a.start_line);
            const source=await api('git-source',{ref:check.revision,path:a.path,repositoryPath:true});
            const pane=el('div');locations.prepend(pane);gitUI.revisionView(pane,source,a.start_line);
          }));
          if(!result.items.length) locations.append(el('p','','No line annotations for this check.'));
          if(page>1) locations.append(workbench.action('Previous annotations',()=>annotations(page-1)));
          if(result.next) locations.append(workbench.action('More annotations',()=>annotations(page+1)));
        }
        line.append(workbench.action('Failure locations',()=>annotations(1)),locations);
      }
    }
    if(!review.checks.length) container.append(el('p','','No check results for this revision.'));
    pages(review.nextPipelines);
  }});
