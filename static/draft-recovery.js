'use strict';

const draftRecovery = (() => {
  const id = crypto.randomUUID(), opener = $('#recovery-open'), dialog = $('#recovery-dialog');
  const body = $('#recovery-body'), feedback = $('#recovery-feedback');
  let ready = false, leaving = false, hasCopy = false, writing = false, other = [], signature = '', revision = 0;
  let timer, deadline, writes = Promise.resolve(), excluded = [], waiting = [], lastBackup = '', dialogTurn = 0, sequence = 0;

  function note(message = '') {
    const field = $('#recovery-note');
    field.textContent = message; field.hidden = !message;
  }
  function message(value = '') {
    feedback.textContent = value; feedback.hidden = !value;
  }
  function updateButton() {
    opener.hidden = !other.length && !hasCopy && !pendingFiles().length && !excluded.length;
    opener.textContent = other.length ? 'Recover drafts (' + other.length + ')' : 'Draft recovery';
    opener.title = lastBackup ? 'Last local checkpoint · ' + lastBackup : 'Review local copies of unsaved files';
  }
  async function list() {
    const result = await api('recovery-list');
    other = result.sessions.filter(session => session.id !== id);
    updateButton();
  }
  function stopTimers() { clearTimeout(timer); clearTimeout(deadline); timer = deadline = undefined; }
  async function storeModels(models, serialized, sequence) {
    if (new Blob([serialized]).size <= 8 * 1024 * 1024) return api('recovery-store', {id, sequence, models});
    let result, start = 0, part = 0;
    while (start < serialized.length) {
      let end = Math.min(start + 512 * 1024, serialized.length);
      const boundary = serialized.charCodeAt(end - 1);
      if (end < serialized.length && boundary >= 0xd800 && boundary <= 0xdbff) end--;
      result = await api('recovery-piece', {id, sequence, part:part++, text:serialized.slice(start,end), last:end===serialized.length});
      start = end;
    }
    return result;
  }
  function flush(force = false) {
    stopTimers();
    const turn = revision;
    const run = async () => {
      if (!ready || leaving || turn !== revision) return;
      const models = sourceDrafts.recoverySnapshot(), next = JSON.stringify(models);
      if ((!force && next === signature) || (!signature && !pendingFiles().length)) return;
      let result;
      writing = true;
      try { result = await storeModels(models, next, ++sequence); }
      finally { writing = false; }
      signature = next; excluded = result.excluded; waiting = result.waiting; hasCopy = !!result.paths.length;
      lastBackup = hasCopy ? new Date().toLocaleTimeString() : '';
      note([excluded.length ? 'Protected files excluded · ' + excluded.join(', ') : '',
        waiting.length ? 'Correct these edits to back them up · ' + waiting.join(', ') : ''].filter(Boolean).join(' / '));
      updateButton();
    };
    writes = writes.catch(() => {}).then(run);
    return writes;
  }
  function backgroundFlush() {
    flush().catch(error => {
      note('Draft recovery is waiting · ' + error.message);
      opener.hidden = false;
    });
  }
  function changed() {
    if (!ready || leaving) return;
    if (!pendingFiles().length && !hasCopy && !excluded.length && !waiting.length && !timer && !deadline && !writing) return;
    revision++;
    clearTimeout(timer);
    timer = setTimeout(backgroundFlush, 550);
    if (!deadline) deadline = setTimeout(backgroundFlush, 2500);
  }
  function action(label, fn, className = '', lock = false) {
    const button = el('button', className, label);
    button.type = 'button';
    button.onclick = async () => {
      if (dialog.inert) return;
      button.disabled = true; message();
      if (lock) dialog.inert = true;
      try { await fn(); } catch (error) { message(error.message); }
      finally { button.disabled = false; if (lock) dialog.inert = false; }
    };
    return button;
  }
  function actions(...buttons) { const row = el('div', 'actions'); row.append(...buttons); return row; }
  function when(session) { return new Date(session.changed).toLocaleString(); }
  async function showList() {
    const turn = ++dialogTurn;
    await list();
    if (turn !== dialogTurn || !dialog.open) return;
    message(); body.replaceChildren();
    if (hasCopy || pendingFiles().length) {
      body.append(el('strong', '', 'This tab'), el('span', 'work-muted', hasCopy ?
        'Local checkpoint saved at ' + lastBackup : 'Edits are waiting for a local checkpoint.'),
        action('Back up now', async () => { await flush(true); await showList(); }));
    }
    if (!other.length) {
      body.append(el('p', 'work-muted', 'No other checkpoints for this project.'));
      return;
    }
    body.append(el('p', 'work-muted', 'Review a checkpoint to bring unsaved files into this tab.'));
    for (const session of other) {
      const row = el('div', 'work-toolbar');
      row.append(action('Review ' + when(session), () => preview(session)), el('span', 'work-muted',
        session.paths.length + (session.paths.length === 1 ? ' file' : ' files')));
      body.append(row, el('small', 'work-path', session.paths.join(' · ')));
    }
  }
  async function preview(session) {
    const turn = ++dialogTurn;
    body.replaceChildren(el('p', 'work-muted', 'Reading checkpoint…'), action('Back', showList));
    const snapshot = await api('recovery-inspect', session);
    if (turn !== dialogTurn || !dialog.open) return;
    message(); body.replaceChildren(el('strong', '', 'Checkpoint · ' + when(session)));
    const selections = new Map(), families = new Map();
    for (const group of snapshot.groups) for (const path of group) families.set(path, group);
    const entries = Object.entries(snapshot.entries);
    for (const [path, entry] of entries) {
      const group = families.get(path) || [path];
      const unavailable = group.some(name => snapshot.entries[name].blocked || sourceDrafts.usesPath(name));
      const label = el('label', 'work-check'), check = el('input'); check.type = 'checkbox';
      check.value = path; check.disabled = unavailable; check.checked = !unavailable;
      label.append(check, document.createTextNode(path)); body.append(label);
      if (unavailable) {
        body.append(el('small', 'work-muted', 'This file or a linked file is protected or already has edits in this tab.'));
        selections.set(path, {check}); continue;
      }
      if (entry.lastValid) body.append(el('small', 'work-muted', 'Last recoverable version · later edits could not be rendered.'));
      const details = el('details'), summary = el('summary', '', entry.stale ? 'Changed on disk · compare versions' : 'Review recovered text');
      details.append(summary); details.open = entry.stale || !!entry.variants.length;
      if (entry.stale) {
        details.append(el('h3', '', 'Original at edit time'), el('pre', 'work-output', entry.original ?? '(File did not exist)'),
          el('h3', '', 'Now on disk'), el('pre', 'work-output', entry.latest ?? '(File does not exist)'));
      }
      const field = el('textarea'); field.value = entry.text; field.wrap = 'off'; field.spellcheck = false;
      field.setAttribute('aria-label', 'Recovered text for ' + path);
      if (entry.variants.length) {
        const choose = el('select'); choose.setAttribute('aria-label', 'Draft version for ' + path);
        choose.add(new Option('Source draft', ''));
        entry.variants.forEach((v, i) => choose.add(new Option('Edits from ' + v.owner, i)));
        choose.onchange = () => { field.value = choose.value === '' ? entry.text : entry.variants[Number(choose.value)].text; };
        details.append(choose);
      }
      details.append(field);
      if (entry.stale && entry.latest !== null) {
        details.append(actions(action('Use disk text', () => { field.value = entry.latest; field.focus(); }),
          action('Use recovered text', () => { field.value = entry.text; field.focus(); })));
      }
      body.append(details);
      if (group.length > 1) body.append(el('small', 'work-muted', 'Restored together · ' + group.join(', ')));
      selections.set(path, {check, field});
      check.onchange = () => { for (const member of group) selections.get(member).check.checked = check.checked; };
    }
    const restore = action('Restore selected drafts', async () => {
      const picked = [...selections].filter(([, value]) => value.check.checked);
      if (!picked.length) throw Error('Select at least one file to restore.');
      const latest = await api('recovery-inspect', {...session, editors:true}), restored = new Map();
      for (const [path, {field}] of picked) {
        const current = latest.entries[path], previous = snapshot.entries[path];
        if (current.blocked || current.diskRevision !== previous.diskRevision)
          throw Error(path + ' changed while recovery was open. Review the latest files before restoring.');
        const exact = [previous.text, ...previous.variants.map(item => item.text), current.latest].find(text =>
          text !== null && field.value === text.replace(/\r\n?/g, '\n'));
        const value = exact ?? field.value.replace(/\r?\n/g,
          (previous.text || current.latest || '').includes('\r\n') ? '\r\n' : '\n');
        if (value !== current.latest) restored.set(path, {text:value, latest:current.latest, mode:current.mode,
          editor:value === current.text ? current.editor : null});
      }
      sourceDrafts.recover(restored, snapshot.groups);
      let warning = '';
      try {
        await flush(true);
        const incomplete = restored.size && (signature !== JSON.stringify(sourceDrafts.recoverySnapshot()) ||
          [...restored.keys()].some(path => excluded.includes(path) || waiting.includes(path)));
        if (picked.length === entries.length && !incomplete) await api('recovery-forget', session);
        await list();
      } catch (error) { warning = 'Recovery storage · ' + error.message; }
      if (restored.size) {
        try {
          await workbench.refresh();
          await projectExplorer.openFile(restored.has(snapshot.active) ? snapshot.active : restored.keys().next().value);
        } catch (error) { warning += (warning ? ' / ' : '') + error.message; }
      }
      dialog.close();
      const outcome = restored.size ? 'Restored ' + restored.size + (restored.size === 1 ? ' draft' : ' drafts') :
        'Selected files already match their saved versions.';
      notify(outcome + (warning ? ' · ' + warning : ''), warning ? {error:true} : {success:true});
    }, 'primary', true);
    const discard = action('Discard checkpoint…', async () => {
      const confirm = action('Confirm discard', async () => {
        await api('recovery-forget', session); await showList();
      }, 'danger');
      body.replaceChildren(el('p', '', 'Discard this recovery copy for ' + session.paths.join(', ') + '?'),
        actions(action('Keep checkpoint', () => preview(session)), confirm));
    });
    body.append(actions(action('Back', showList), action('Review latest files', () => preview(session)), discard, restore));
  }
  async function open() {
    if ($('#workbench').open) $('#workbench').close();
    if (!dialog.open) dialog.showModal();
    await showList();
  }
  async function init() {
    ready = true; await list();
    if (other.length) notify('Unsaved work is available for this project.', {label:'Review', action:open});
    else setTimeout(() => { if (!leaving) list().catch(() => {}); }, 1000);
  }
  async function leave() {
    leaving = true; stopTimers(); revision++;
    try {
      await writes.catch(() => {});
      if (hasCopy || sequence) await api('recovery-store', {id, sequence:++sequence, entries:{}, groups:[]});
    } catch (error) { leaving = false; changed(); throw error; }
  }
  opener.onclick = () => open().catch(error => message(error.message));
  dialog.addEventListener('cancel', event => { if (dialog.inert) event.preventDefault(); });
  dialog.addEventListener('close', () => { dialogTurn++; });
  document.addEventListener('visibilitychange', () => { if (document.hidden && ready && pendingFiles().length) backgroundFlush(); });
  window.addEventListener('pagehide', () => {
    if (!ready || leaving || (!pendingFiles().length && !sequence)) return;
    const models = sourceDrafts.recoverySnapshot();
    if (JSON.stringify(models) === signature) return;
    const body = JSON.stringify({id, sequence:++sequence, models});
    if (new Blob([body]).size > 64 * 1024) return;
    fetch('/api/recovery-store', {method:'POST', keepalive:true, body, headers:{
      'Content-Type':'application/json', 'X-Studio-Token':$('meta[name=session]').content, 'X-Studio-Project':projectId
    }}).catch(() => {});
  });
  window.addEventListener('focus', () => { if (ready && !leaving) list().catch(() => {}); });
  return {init, changed, flush, leave, open};
})();
