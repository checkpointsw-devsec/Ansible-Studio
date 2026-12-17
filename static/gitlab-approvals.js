'use strict';

function gitlabApprovalPanel(container,review,call,redraw,currentTab){
  const {action}=workbench, panel=el('section','gitlab-approvals');
  const account=serviceConnections.get('GitLab');
  panel.dataset.gitlabProject=review.project;panel.dataset.gitlabNumber=String(review.number);
  container.append(panel);
  const scope={project:review.project,number:review.number,revision:review.revision,diffIdentity:review.diffIdentity};
  const live=()=>currentTab() && panel.isConnected && serviceConnections.get('GitLab')===account;
  async function request(operation,data={}){
    try{return await call(operation,{...scope,...data});}
    catch(error){if(!live()) return {};throw error;}
  }
  const names=people=>people.map(p=>'@'+p.username).join(', ');
  let read=0;
  function header(){
    panel.replaceChildren(el('h3','','Reviewers and approvals'));
    panel.dataset.approvalRevision=review.revision || '';
  }
  async function updated(reply){
    if(!live() || !reply.changed) return false;
    await redraw();
    const active=document.querySelector('#work-body .gitlab-approvals');
    if(active?.dataset.gitlabProject===scope.project && active.dataset.gitlabNumber===String(scope.number) && serviceConnections.get('GitLab')===account)
      workbench.message(reply.diffConflict?'GitLab rejected this SHA for the changed diff. Review it in GitLab or wait for a new source commit.':
        'The merge request changed. Review the updated diff and approvals before taking action.');
    return true;
  }
  function assignment(info){
    if(!info.opened || info.canAssign===false) return;
    const search=el('div','work-form'),field=executionUI.input(search,'Find a GitLab reviewer'),results=el('div','gitlab-members');
    let query='',generation=0;
    async function assign(username,extra={}){
      const answer=await request('request-reviewer',{username,...extra});
      if(!live() || await updated(answer)) return;
      await load();
      if(answer.notice && live()) workbench.message(answer.notice);
    }
    async function members(page){
      const turn=++generation,lookup=query;
      results.replaceChildren(el('p','work-muted','Searching project members…'));
      let reply;
      try{reply=await request('reviewer-search',{search:lookup,page});}
      catch(error){if(live() && turn===generation) results.replaceChildren(el('p','work-muted',error.message));return;}
      if(!live() || !results.isConnected || turn!==generation || await updated(reply)) return;
      results.replaceChildren();
      for(const person of reply.items){
        const assigned=info.reviewers.some(u=>u.id===person.id);
        const label=(person.name?person.name+' · ':'')+'@'+person.username;
        if(assigned){results.append(el('p','work-muted',label+' · assigned'));continue;}
        const title='Request review from @'+person.username;
        const entry=workbench.row(title,person.name,()=>assign(person.username,{userId:person.id,search:lookup,page}));
        entry.setAttribute('aria-label',title);results.append(entry);
      }
      if(!reply.items.length) results.append(el('p','','No matching project members.'));
      if(page>1) results.append(action('Previous project members',()=>members(page-1)));
      if(reply.next) results.append(action('More project members',()=>members(page+1)));
    }
    const find=action('Find project members',()=>{query=field.value.trim();return members(1);});
    field.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();find.click();}};
    search.append(find,action('Request by exact username',()=>assign(field.value.trim().replace(/^@/,''))));panel.append(search,results);
    if(info.canAssign==null) panel.append(el('p','work-muted','GitLab will check reviewer assignment permission when you request a review.'));
  }
  function rules(info){
    for(const rule of info.rules){
      let state=rule.required===0?'Optional':rule.approved===true?'Satisfied':rule.approved===false || !info.rulesKnown?'Outstanding':'Status unavailable';
      if(rule.remaining!=null && rule.remaining>0) state+=' · '+rule.remaining+' still needed';
      const box=el('details','gitlab-rule');box.append(el('summary','',rule.name+' · '+state));
      if(rule.kind) box.append(el('p','work-muted','Rule type · '+rule.kind.replaceAll('_',' ')));
      if(rule.required!=null) box.append(el('p','','Required approvals · '+rule.required));
      if(rule.approvers.length) box.append(el('p','','Counted approvals · '+names(rule.approvers)));
      if(rule.eligible.length) box.append(el('p','','Eligible reviewers · '+names(rule.eligible)+(rule.moreEligible?' and '+rule.moreEligible+' more':'')));
      if(rule.hidden) box.append(el('p','work-muted','GitLab concealed one or more eligible groups.'));
      panel.append(box);
    }
    if(!info.rulesKnown) panel.append(el('p','work-muted','Detailed approval rules are unavailable with this connection.'));
    else if(!info.rules.length) panel.append(el('p','work-muted','No approval rules apply.'));
  }
  function totals(info){
    if(info.remaining!=null) panel.append(el('p','','Outstanding approvals · '+info.remaining+(info.required!=null?' of '+info.required+' required':'')));
    else if(typeof info.approved==='boolean') panel.append(el('p','','GitLab approval status · '+(info.approved?'Approved':'Awaiting approval')));
    if(info.approvers.length) panel.append(el('p','','Approved by · '+names(info.approvers)));
    if(!info.summaryKnown) panel.append(el('p','work-muted','Approval status is unavailable with this connection.'));
    rules(info);
  }
  async function showUpdated(turn,head,attempt=0){
    if(!live() || turn!==read) return;
    header();panel.dataset.approvalRevision=head.revision;
    panel.append(el('p','work-path','Open diff · '+review.revision),
      el('p','work-path','Updated GitLab revision · '+head.revision),action('Review updated merge request',redraw));
    if(head.revision===review.revision) panel.append(el('p','','GitLab updated the comparison for this commit.'));
    const context={revision:head.revision,diffIdentity:head.diffIdentity};
    const next=await request('approval-status',context);
    if(!live() || turn!==read) return;
    if(next.changed){
      if(attempt===0) return showUpdated(turn,next,1);
      panel.append(el('p','','GitLab is updating the approval status.'));
      setTimeout(()=>{if(live() && turn===read) load();},15000);
      return;
    }
    panel.append(el('p','','Assigned reviewers · '+(names(next.reviewers) || (next.reviewersKnown?'None':'unavailable'))));
    if(next.preparing) panel.append(el('p','','GitLab is updating the approval status.'));
    else totals(next);
    for(const notice of next.warnings || []) panel.append(el('p','work-muted',notice));
    watch(turn,next,context);
  }
  function watch(turn,info,observed){
    if(!info.opened) return;
    setTimeout(async()=>{
      if(!live() || turn!==read) return;
      if(document.hidden){watch(turn,info,observed);return;}
      try{
        const head=await request('approval-head',observed);
        if(!live() || turn!==read) return;
        if(head.changed) await showUpdated(turn,head);
        else if(head.preparing!==info.preparing || head.opened!==info.opened){
          if(observed) await showUpdated(turn,observed);else await load();
        }else watch(turn,info,observed);
      }catch(error){if(live() && turn===read) panel.append(el('p','work-muted',error.message));}
    },15000);
  }
  async function load(){
    const turn=++read;
    header();
    const assigned=review.assignedReviewers || [];
    panel.append(el('p','','Assigned reviewers · '+(names(assigned) || (review.reviewersKnown?'None':'unavailable'))),
      el('p','work-muted','Loading approval status…'));
    let info;
    try{info=await request('approval-status');}
    catch(error){
      if(live() && turn===read){
        panel.lastChild.remove();panel.append(el('p','',error.message),action('Retry approval status',load));
      }
      return;
    }
    if(!live() || turn!==read) return;
    if(info.changed){
      try{await showUpdated(turn,info);}catch(error){if(live()) panel.append(el('p','work-muted',error.message));}
      return;
    }
    header();
    panel.append(el('p','','Assigned reviewers · '+(names(info.reviewers) || (info.reviewersKnown?'None':'unavailable'))),
      action('Refresh reviewers and approvals',load));
    if(info.preparing){
      panel.append(el('p','','GitLab is preparing the diff or recalculating its approvals.'));
    }else{
      totals(info);
      if(info.hasApproved) panel.append(el('p','','You have approved this merge request.'));
      else if(info.opened && info.canApprove){
        const form=el('div','work-form');
        const password=info.needsPassword?executionUI.input(form,'GitLab approval password','','password'):null;
        if(password) password.autocomplete='current-password';
        const button=action('Approve displayed commit',async()=>{
          const values=password?{password:password.value}:{};
          if(password) password.value='';
          const answer=await request('approve',values);
          if(!live() || await updated(answer)) return;
          await load();
        });
        form.append(button);panel.append(el('p','work-path','Commit for approval · '+review.revision),form);
      }else if(info.opened && info.canApprove===false) panel.append(el('p','work-muted','This account cannot approve the displayed commit.'));
      else if(info.opened && info.summaryKnown) panel.append(el('p','work-muted','GitLab did not report approval permission for this account.'));
    }
    for(const notice of info.warnings || []) panel.append(el('p','work-muted',notice));
    assignment(info);watch(turn,info);
  }
  load();
}
