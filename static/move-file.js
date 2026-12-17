'use strict';

const fileMove = (() => {
  const dialog = $('#move-dialog'), destination = $('#move-destination'), output = $('#move-preview');
  const feedback = $('#move-error'), apply = $('#move-apply'), review = $('#move-check');
  let source = '', plan = null, turn = 0;
  function reset() {
    turn++; plan = null; apply.disabled = true; output.replaceChildren();
    feedback.hidden = true; $('#move-acknowledge').hidden = true; $('#move-ack').checked = false;
  }
  function error(problem) {
    feedback.textContent = problem.message; feedback.hidden = false;
  }
  function open(name) {
    if (!name || busy) return;
    reset(); source = name; $('#move-from').textContent = name;
    destination.value = name; review.disabled = false;
    dialog.showModal(); destination.focus();
    const slash = name.lastIndexOf('/') + 1, dot = name.lastIndexOf('.');
    destination.setSelectionRange(slash, dot > slash ? dot : name.length);
  }
  function section(title, rows, label) {
    if (!rows.length) return;
    const group = el('details'); group.open = true;
    group.append(el('summary', '', title + ' (' + rows.length + ')'));
    const list = el('ul');
    for (const row of rows) list.append(el('li', '', label(row)));
    group.append(list); output.append(group);
  }
  function canApply() {
    apply.disabled = !plan || !!plan.blocked.length || (plan.manual.length > 0 && !$('#move-ack').checked);
  }
  async function preview() {
    reset(); const request = turn, target = destination.value.trim();
    if (!target || target === source) { error(Error('Enter a different project-relative destination.')); return; }
    review.disabled = true; output.textContent = 'Checking project references…';
    try {
      const workspace = await sourceDrafts.moveWorkspace();
      const result = await api('explorer-move-preview', {from:source,to:target,workspace});
      if (request !== turn || !dialog.open) return;
      plan = result; output.replaceChildren(el('strong', 'work-path', source + ' → ' + target));
      section('References to update', result.references, row => row.path + ' · line ' + row.line + ' · ' +
        (row.diskOnly ? row.before + ' (replaced in the open draft)' : row.before + ' → ' + row.after));
      section('Drafts saved with this move', result.savedDrafts, name => name);
      section('Review manually', result.manual, row => row.path + ' · line ' + row.line + ' · ' + row.reason +
        (row.before ? ' · ' + row.before : ''));
      section('Update these callers first', result.blocked, row => row.path + ' · line ' + row.line + ' · ' + row.reason);
      if (!result.references.length && !result.blocked.length) output.append(el('p','work-muted','No literal references need changing.'));
      for (const [name, diff] of Object.entries(result.diffs)) if (diff) {
        const group = el('details'); group.append(el('summary','',name), el('pre','work-output',diff)); output.append(group);
      }
      $('#move-acknowledge').hidden = !result.manual.length; canApply();
    } catch (problem) { if (request === turn) { output.replaceChildren(); error(problem); } }
    finally { if (request === turn) review.disabled = false; }
  }
  async function move() {
    if (!plan || apply.disabled) return;
    const current = plan, active = projectExplorer.currentFile() === source;
    const wasSource = projectExplorer.sourcePath === source;
    dialog.inert = true;
    try {
      await sourceDrafts.validateMove(current.savedDrafts);
      const workspace = await sourceDrafts.moveWorkspace();
      const result = await api('explorer-move', {from:source,to:current.to,revision:current.revision,
        reviewedManual:$('#move-ack').checked,workspace});
      dialog.close(); reset();
      await sourceDrafts.updated(result.paths, result.moves, {removed:[result.from]});
      await workbench.refresh();
      if (active && !wasSource) await projectExplorer.openFile(result.to);
      else projectExplorer.sync();
      notify('Moved ' + result.from + ' → ' + result.to, {success:true});
    } catch (problem) {
      if (dialog.open) { reset(); review.disabled = false; error(problem); }
      else notify(problem.message, {error:true});
    } finally { dialog.inert = false; }
  }
  $('#tree-move').onclick = () => open($('#tree-selection-path').textContent);
  $('#move-form').onsubmit = event => { event.preventDefault(); preview(); };
  destination.oninput = () => {reset(); review.disabled = false;};
  $('#move-ack').onchange = canApply; apply.onclick = move;
  dialog.addEventListener('cancel', event => { if (dialog.inert) event.preventDefault(); });
  return {open};
})();
