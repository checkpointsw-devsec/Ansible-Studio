'use strict';

const awxRevisions=(()=>{
  function label(review){
    return (review.provider==='github'?'GitHub':'GitLab')+' · '+review.project+' #'+review.number;
  }
  function intent(container,review,clear){
    const panel=el('section','work-review-revision');panel.dataset.awxIntent=review.revision;
    panel.append(el('h3','','Reviewed commit for launch'),el('p','',label(review)),
      el('p','work-path',review.revision),el('p','work-path','Review source · '+(review.repository || 'unconfirmed')),
      workbench.action('Clear reviewed commit',clear));container.append(panel);
  }
  function comparison(container,plan,refresh){
    const panel=el('section','work-review-revision');panel.dataset.awxComparison=plan.state;
    panel.append(el('h3','','AWX revision comparison'),el('p','',plan.reason),
      el('p','work-path','AWX repository · '+(plan.controllerRepository || 'unconfirmed')),
      el('p','work-path','Last synced commit · '+(plan.synced || 'unavailable')));
    if(plan.synced && plan.state==='unknown') panel.append(el('p','',
      plan.synced===plan.review.revision?'The last synced hash equals the reviewed hash.':'The last synced hash differs from the reviewed hash.'));
    if(plan.canSync && plan.state!=='matches') panel.append(el('p','work-muted','A project sync updates the configured AWX branch. Refresh the comparison after it finishes.'));
    if(plan.canSync && plan.syncPermission==='unknown') panel.append(el('p','work-muted','AWX will check project sync permission when you request an update.'));
    panel.append(workbench.action('Refresh revision comparison',refresh));container.append(panel);
  }
  function controls(form,plan){
    const choices=[['configured','Use the template configuration']];
    if(plan.canPin) choices.unshift(['pin','Request the reviewed commit by SHA']);
    const policy=executionUI.select(form,'Revision to launch',choices,choices[0][0]);
    const note=el('p','work-muted'),ack=el('input');ack.type='checkbox';
    const label=el('label','work-inline');label.append(ack,document.createTextNode('I accept that this job may run a different revision.'));
    form.append(note,label);
    const update=()=>{
      const pin=policy.value==='pin';label.hidden=pin || plan.state==='matches';ack.checked=false;
      note.textContent=pin?'AWX must be able to fetch the reviewed commit. The job reports the revision it actually ran.':
        'The job will use the revision selected by the controller.';
    };policy.onchange=update;update();
    return ()=>{
      if(!label.hidden && !ack.checked) throw Error('Acknowledge the revision difference or refresh the comparison.');
      return {review:plan.review,fingerprint:plan.fingerprint,revisionPolicy:policy.value,acknowledged:ack.checked};
    };
  }
  function record(container,data){
    const saved=data.reviewRun;
    if(!saved) return;
    const panel=el('section','work-review-revision'),actual=saved.actual || '',wanted=saved.review.revision;
    panel.dataset.awxActual=actual;
    const finished=['successful','failed','error','canceled','cancelled'].includes(data.status);
    panel.append(el('h4','','Review and job revisions'),el('p','',label(saved.review)),
      el('p','work-path','Intended commit · '+wanted),el('p','work-path','Actual job revision · '+(actual || saved.abbreviated || (finished?'unavailable':'awaiting controller'))),
      el('p','',actual?(actual===wanted?'The reported job revision matches the reviewed commit.':'The reported job revision differs from the reviewed commit.'):
        saved.abbreviated?'AWX supplied an abbreviated revision. The full commit is unconfirmed.':'AWX has not reported the job revision.'),
      el('p','work-muted',saved.policy==='pin'?'Requested the commit by SHA.':'Launched with the template configuration.'));
    if(saved.playbook) panel.append(el('p','work-path','Entry playbook · '+saved.playbook));
    if(saved.review.repository) panel.append(el('p','work-path','Reviewed repository · '+saved.review.repository));
    if(!actual && saved.queuedRevision) panel.append(el('p','work-path','AWX reported while queued · '+saved.queuedRevision));
    if(saved.ignoredPin) panel.append(el('p','','AWX ignored the requested source revision.'));
    container.append(panel);
  }
  function sourceLink(saved,event){
    if(!saved?.review?.web || saved.actual!==saved.review.revision || !event.path || event.protected) return null;
    const provider=saved.review.provider==='github'?'GitHub':'GitLab';
    const prefix=provider==='GitLab'?'/-/blob/':'/blob/';
    const url=saved.review.web+prefix+saved.actual+'/'+event.path.split('/').map(encodeURIComponent).join('/')+'#L'+(event.line || 1);
    return serviceConnections.link('Open recorded line in '+provider,url);
  }
  return {intent,comparison,controls,record,sourceLink};
})();
