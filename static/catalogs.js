'use strict';
(() => {
  const dialog = $('#catalog-dialog'), form = $('#catalog-form');
  const source = $('#catalog-source'), url = $('#catalog-url'), file = $('#catalog-file');
  const checkPoint = 'https://docs.ansible.com/projects/ansible/latest/collections/check_point/mgmt/index.html';
  const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('studio-module-catalogs') : null;
  let rows = [], revision = null, preview = null, request = null, loading = 0, saving = false;

  function message(text = '', error = false) {
    const node = $('#catalog-status');
    node.textContent = text;
    node.hidden = !text;
    node.classList.toggle('error', error);
  }
  function invalidatePreview() {
    request?.abort();
    request = null;
    preview = null;
    $('#catalog-result').hidden = true;
    $('#catalog-preview').disabled = false;
    message();
  }
  function updateSource() {
    invalidatePreview();
    const online = source.value === 'url';
    $('#catalog-url-fields').hidden = !online;
    $('#catalog-file-fields').hidden = online;
    url.disabled = !online;
    file.disabled = online;
    file.required = !online;
  }
  function listView() {
    invalidatePreview();
    $('#catalog-manage').hidden = false;
    $('#catalog-import').hidden = true;
  }
  function addView() {
    if (saving) return;
    form.reset();
    updateSource();
    $('#catalog-manage').hidden = true;
    $('#catalog-import').hidden = false;
    url.focus();
  }
  function useCatalog(data) {
    if (!data.modules || data.catalogRevision < catalogRevision) return;
    setCatalog(data, $('#filter').value, $('#search').value);
    if (doc) {
      renderFlow();
      if ($('#settings').contains(document.activeElement)) {
        const panel = $('#settings');
        function left() {
          if (!panel.contains(document.activeElement)) {
            panel.removeEventListener('focusout', defer);
            inspect();
          }
        }
        function defer() { queueMicrotask(left); }
        panel.addEventListener('focusout', defer);
      } else inspect();
    }
  }
  async function synchronize() {
    if (catalogRevision === null) return;
    const data = await api('catalog-sync', {revision: catalogRevision});
    if (data.modules) useCatalog(data);
  }
  function moduleCount(count) { return count.toLocaleString() + (count === 1 ? ' module' : ' modules'); }

  function renderRows() {
    const active = $('#catalog-active'), inactive = $('#catalog-inactive');
    active.replaceChildren();
    inactive.replaceChildren();
    for (const row of rows) {
      const item = el('li', 'catalog-row'), info = el('div', 'catalog-info');
      item.dataset.catalog = row.id;
      info.append(el('strong', '', row.id), el('small', '', [row.version, moduleCount(row.count), row.origin].join(' · ')));
      const installed = libraries.find(lib => lib.id === row.id && lib.installed);
      if (installed) info.append(el('small', '', 'This project uses a local library' +
        (installed.version ? ' at version ' + installed.version : '') + '.'));
      const actions = el('div', 'catalog-row-actions');
      item.append(info, actions);
      function action(operation, label) {
        const control = button(label, null, () => {
          if (saving) return;
          const restoring = operation === 'restore';
          const note = restoring ? 'Use bundled version ' + row.bundledVersion + '?' :
            row.bundledVersion ? 'Remove this catalog from Studio? The bundled version can be restored.' :
            'Remove this catalog from Studio? Import the source again to recover it.';
          const question = el('div', 'catalog-confirmation');
          const cancel = button('Cancel', null, () => { question.remove(); actions.hidden = false; control.focus(); });
          const apply = button(restoring ? 'Restore catalog' : 'Remove catalog', null, () =>
            change(operation, {id: row.id, revision}, row.id));
          apply.className = restoring ? 'primary' : 'danger';
          question.append(el('p', '', note), cancel, apply);
          actions.hidden = true;
          item.append(question);
          cancel.focus();
        });
        control.dataset.operation = operation;
        control.setAttribute('aria-label', label + ' ' + row.id);
        actions.append(control);
      }
      if (row.active) action('remove', 'Remove');
      if (row.bundledVersion && (!row.active || row.origin === 'Imported')) action('restore', 'Restore ' + row.bundledVersion);
      (row.active ? active : inactive).append(item);
    }
    $('#catalog-available').hidden = !inactive.children.length;
    if (!active.children.length) active.append(el('li', 'muted', 'No active catalogs.'));
  }
  async function readList() {
    const sequence = ++loading;
    const data = await api('catalog-list');
    if (!dialog.open || sequence !== loading) return;
    if (data.catalogRevision !== catalogRevision) await synchronize();
    if (!dialog.open || sequence !== loading) return;
    revision = data.catalogRevision;
    rows = data.catalogs;
    renderRows();
  }
  async function open() {
    listView();
    dialog.showModal();
    $('#catalog-manage').inert = true;
    message('Loading catalogs…');
    try { await readList(); message(); }
    catch (error) { message(error.message, true); }
    finally { $('#catalog-manage').inert = saving; }
  }
  async function change(operation, payload, id) {
    if (saving) return;
    const replacing = operation === 'import' && rows.some(row => row.id === id && row.active);
    saving = true;
    $('#catalog-manage').inert = $('#catalog-import').inert = true;
    message('Saving catalog changes…');
    try {
      const data = await api('catalog-' + operation, payload);
      useCatalog(data);
      channel?.postMessage(data.catalogRevision);
      revision = data.catalogRevision;
      rows = data.catalogs;
      listView();
      renderRows();
      const verb = {import:replacing ? 'Replaced' : 'Added', restore:'Restored', remove:'Removed'}[operation];
      message(verb + ' ' + id + '.');
    } catch (error) {
      invalidatePreview();
      try { await readList(); } catch { /* Keep the original operation error visible. */ }
      message(error.message, true);
    } finally {
      saving = false;
      $('#catalog-manage').inert = $('#catalog-import').inert = false;
      if (dialog.open) ($('#catalog-import').hidden ? $('#catalog-add') : $('#catalog-preview')).focus();
    }
  }

  form.onsubmit = async event => {
    event.preventDefault();
    invalidatePreview();
    const controller = new AbortController();
    request = controller;
    $('#catalog-preview').disabled = true;
    message(source.value === 'url' ? 'Reading the documented Galaxy release…' : 'Reading catalog JSON…');
    try {
      let input;
      if (source.value === 'url') input = {url: url.value.trim()};
      else {
        const selected = file.files[0];
        if (!selected || selected.size > 8 * 1024 * 1024) throw Error('Choose a catalog JSON file up to 8 MB.');
        let document;
        try { document = JSON.parse((await selected.text()).replace(/^\uFEFF/, '')); }
        catch { throw Error('This file does not contain valid JSON.'); }
        input = {document};
      }
      const result = await api('catalog-preview', input, controller.signal);
      if (controller.signal.aborted || !dialog.open) return;
      if (result.revision !== revision) await readList();
      if (controller.signal.aborted || !dialog.open) return;
      if (result.revision !== revision) throw Error('The active catalogs changed. Preview the source again.');
      preview = result;
      const previous = rows.find(row => row.active && row.id === result.id);
      $('#catalog-result-name').textContent = result.id;
      $('#catalog-result-details').textContent = 'Version ' + result.version + ' · ' + moduleCount(result.count) +
        (previous ? ' · Replaces active version ' + previous.version : '');
      $('#catalog-result-examples').textContent = 'Modules include ' + result.examples.join(', ') + '.';
      $('#catalog-result').hidden = false;
      $('#catalog-confirm').textContent = previous ? 'Replace catalog' : 'Add catalog';
      message();
      $('#catalog-confirm').focus();
    } catch (error) {
      if (!controller.signal.aborted) message(error.message, true);
    } finally {
      if (request === controller) { request = null; $('#catalog-preview').disabled = false; }
    }
  };
  $('#catalog-confirm').onclick = () => { if (preview) change('import', {token: preview.token}, preview.id); };
  $('#manage-catalogs').onclick = $('#component-catalogs').onclick = open;
  $('#catalog-add').onclick = addView;
  $('#catalog-back').onclick = () => { listView(); $('#catalog-add').focus(); };
  $('#catalog-example').onclick = () => { url.value = checkPoint; invalidatePreview(); url.focus(); };
  source.onchange = updateSource;
  url.oninput = file.onchange = invalidatePreview;
  dialog.addEventListener('close', () => { ++loading; invalidatePreview(); });
  $('#library-dialog').addEventListener('close', () => channel?.postMessage(catalogRevision));
  if (channel) channel.onmessage = async event => {
    if (event.data === catalogRevision) return;
    try {
      await synchronize();
      if (dialog.open && !saving) {
        invalidatePreview();
        await readList();
        message($('#catalog-import').hidden ? 'The catalog list was updated in another window.' :
          'The catalog list changed in another window. Preview your source again.');
      }
    } catch (error) { if (dialog.open) message(error.message, true); }
  };
  window.addEventListener('focus', () => { if (!dialog.open) synchronize().catch(() => {}); });
})();
