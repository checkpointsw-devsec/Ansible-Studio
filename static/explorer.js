'use strict';

const projectExplorer = (() => {
  const layout = $('#studio-layout');
  const tree = $('#file-tree'), search = $('#tree-filter'), sourceField = $('#explorer-source');
  const folders = new Map(), pendingReads = new Map(), expanded = new Set(['']);
  const excluded = new Map(), issues = new Map(), limits = new Map();
  const pageSize = 100;
  let ready = false, collapsed = false, panel = 'files', selectedPath = '', selectedKind = 'folder';
  let activePath = '', sourcePath = '', sourceBuffer = null, fileIndex = null, fileListKey = '', reviewName = '';
  let focusedPath = '', lastDrafts = '', opening = false, removal = null, frame = 0;
  let selectionIntent = 0;
  let generation = 0, sourceRequest = 0, removalRequest = 0;
  let pressedPointer = null, paintAfterPress = false;
  const basename = name => name.split('/').at(-1);
  const parentOf = name => name.split('/').slice(0, -1).join('/');
  const join = (folder, name) => folder ? folder + '/' + name : name;
  const canvasHasFile = () => dirty || files.includes(path) || taskFiles.includes(path) || canvasOriginal(doc || {});
  const currentFile = () => sourcePath || (projectUI.active() ? projectUI.filename() : canvasHasFile() ? path : '') || '';
  const isPending = name => pendingFiles().includes(name);

  function message(value = '') {
    $('#tree-message').textContent = value;
    $('#tree-message').hidden = !value;
  }
  function showError(error) {
    message(error.message);
    notify(error.message, {error:true});
  }
  function layoutSidebar() {
    layout.classList.toggle('explorer-hidden', collapsed);
    $('#sidebar-toggle').setAttribute('aria-expanded', String(!collapsed));
  }
  const preferenceKey = 'studio-explorer-' + projectId;
  function rememberLayout() {
    try { sessionStorage.setItem(preferenceKey, JSON.stringify({panel, collapsed, expanded:[...expanded].slice(0, 100)})); }
    catch { /* The explorer also works with browser storage disabled. */ }
  }
  function selectPanel(name) {
    panel = name;
    $('#tree-panel').hidden = name !== 'files';
    $('#library').hidden = name !== 'components';
    for (const id of ['files', 'components']) {
      const tab = $('#tab-' + id);
      tab.setAttribute('aria-selected', String(id === name));
      tab.tabIndex = id === name ? 0 : -1;
    }
  }
  function show(name = 'files') {
    selectPanel(name);
    collapsed = false;
    layoutSidebar(); rememberLayout();
  }
  function hide() {
    collapsed = true;
    layoutSidebar(); rememberLayout();
    $('#sidebar-toggle').focus();
  }
  function paintSoon() {
    if (!frame) frame = requestAnimationFrame(() => { frame = 0; paint(); });
  }
  async function loadFolder(folder) {
    if (folders.has(folder)) return;
    if (pendingReads.has(folder)) return pendingReads.get(folder);
    const turn = generation;
    const request = api('explorer-list', {path:folder}).then(result => {
      if (turn === generation) folders.set(folder, result.entries);
    }).catch(error => {
      if (turn === generation) message(error.message);
    }).finally(() => {
      if (turn === generation) { pendingReads.delete(folder); paintSoon(); }
    });
    pendingReads.set(folder, request);
    return request;
  }
  function diskFolder(name) {
    return !name || folders.get(parentOf(name))?.some(entry => entry.kind === 'folder' && entry.name === basename(name));
  }
  async function refreshFolders() {
    const turn = ++generation;
    folders.clear(); pendingReads.clear();
    await loadFolder('');
    const levels = new Map();
    for (const name of expanded) {
      if (!name) continue;
      const depth = name.split('/').length;
      if (!levels.has(depth)) levels.set(depth, []);
      levels.get(depth).push(name);
    }
    for (const depth of [...levels.keys()].sort((a,b) => a-b)) {
      if (turn !== generation) return;
      await Promise.all(levels.get(depth).filter(diskFolder).map(loadFolder));
    }
    paintSoon();
  }
  async function loadAncestors(names) {
    for (const name of names) if (diskFolder(name)) await loadFolder(name);
  }
  function childrenOf(folder, drafts) {
    const children = new Map((folders.get(folder) || []).map(entry => [entry.name, entry.kind]));
    const prefix = folder ? folder + '/' : '';
    for (const draft of drafts) {
      if (!draft.startsWith(prefix)) continue;
      const parts = draft.slice(prefix.length).split('/');
      if (!children.has(parts[0])) children.set(parts[0], parts.length > 1 ? 'folder' : 'source');
    }
    return [...children].sort(([a,x],[b,y]) => Number(y === 'folder') - Number(x === 'folder') || a.localeCompare(b));
  }
  function reveal(name, focus = false) {
    if (!name) return;
    expanded.add('');
    const ancestors = [''];
    let folder = '';
    for (const part of name.split('/').slice(0, -1)) {
      folder = join(folder, part);
      expanded.add(folder); ancestors.push(folder);
    }
    selectedPath = focusedPath = name;
    selectedKind = 'source';
    loadAncestors(ancestors).then(() => {
      if (selectedPath !== name || panel !== 'files') return;
      let parent = '';
      const drafts = new Set(pendingFiles());
      for (const part of name.split('/')) {
        const at = childrenOf(parent, drafts).findIndex(([label]) => label === part);
        if (at >= (limits.get(parent) || pageSize)) limits.set(parent, (Math.floor(at/pageSize) + 1) * pageSize);
        parent = join(parent, part);
      }
      paint();
      const row = [...tree.children].find(node => node.dataset.path === name);
      row?.scrollIntoView({block:'nearest'});
      if (focus) row?.focus();
    });
  }
  function rowFor(name, kind, level, label, parentLabel, drafts) {
    const row = el('button', 'tree-row');
    row.type = 'button'; row.dataset.path = name; row.dataset.kind = kind;
    row.setAttribute('role', 'treeitem');
    row.setAttribute('aria-level', level);
    row.setAttribute('aria-label', name);
    row.setAttribute('aria-selected', String(name === selectedPath));
    if (name === activePath) row.setAttribute('aria-current', 'page');
    row.tabIndex = -1;
    row.style.paddingInlineStart = (10 + (level - 1) * 15) + 'px';
    if (kind === 'folder') {
      row.setAttribute('aria-expanded', String(expanded.has(name)));
      row.append(icon(expanded.has(name) ? 'down' : 'next'), icon('folder'));
    } else {
      row.append(el('span', 'tree-indent'), icon(kind === 'protected' ? 'lock' : kind === 'other' ? 'file' : /\.j(inja2?|2)$/i.test(name) ? 'code' : 'file'));
    }
    const text = el('span', 'tree-name', label);
    if (parentLabel) text.append(el('small', '', parentLabel));
    row.append(text);
    const count = issues.get(name) || 0;
    const issueLabel = count ? count + (count === 1 ? ' issue' : ' issues') : '';
    row.title = [name, excluded.get(name), issueLabel].filter(Boolean).join(' · ');
    if (count) {
      const badge = el('span', 'tree-issues', count);
      badge.setAttribute('aria-hidden', 'true'); row.append(badge);
    }
    const labelParts = [name, issueLabel];
    if (drafts.has(name)) {
      const mark = el('span', 'tree-draft');
      mark.setAttribute('aria-label', 'Unsaved changes'); row.append(mark);
      labelParts.push('unsaved changes');
    }
    row.setAttribute('aria-label', labelParts.filter(Boolean).join(', '));
    row.onclick = () => activate(name, kind).catch(showError);
    return row;
  }
  // A background index update must leave the pressed row in the DOM until its click fires.
  tree.addEventListener('pointerdown', event => {
    if (event.button === 0 && event.target.closest('button')) pressedPointer = event.pointerId;
  });
  function releaseRow(event) {
    if (pressedPointer === null || (event.type !== 'blur' && event.pointerId !== pressedPointer)) return;
    pressedPointer = null;
    if (paintAfterPress) { paintAfterPress = false; paintSoon(); }
  }
  window.addEventListener('pointerup', releaseRow, true);
  window.addEventListener('pointercancel', releaseRow, true);
  window.addEventListener('blur', releaseRow);
  function paint() {
    if (!ready) return;
    if (pressedPointer !== null) { paintAfterPress = true; return; }
    const hadFocus = tree.contains(document.activeElement);
    const rows = document.createDocumentFragment(), drafts = new Set(pendingFiles());
    const query = search.value.trim().toLowerCase();
    function page(items, key, level, draw) {
      const shown = limits.get(key) || pageSize;
      for (const item of items.slice(0, shown)) draw(item);
      if (items.length <= shown) return;
      const count = Math.min(pageSize, items.length - shown);
      const more = el('button', 'tree-row tree-more', 'Show ' + count + ' more');
      more.type = 'button'; more.tabIndex = -1; more.dataset.path = key + '/:more';
      more.setAttribute('role', 'treeitem'); more.setAttribute('aria-level', level);
      more.style.paddingInlineStart = (20 + level * 15) + 'px';
      more.onclick = () => {
        limits.set(key, shown + pageSize);
        const firstNew = items[shown];
        focusedPath = Array.isArray(firstNew) ? join(key, firstNew[0]) : firstNew;
        paint();
      };
      rows.append(more);
    }
    function branch(folder, depth) {
      const sorted = childrenOf(folder, drafts);
      page(sorted, folder, depth, ([label, kind]) => {
        const name = join(folder, label);
        const displayKind = kind === 'source' && excluded.has(name) ? 'protected' : kind;
        rows.append(rowFor(name, displayKind, depth, label, '', drafts));
        if (kind === 'folder' && expanded.has(name)) branch(name, depth + 1);
      });
      if (!sorted.length) {
        const note = el('div', 'tree-empty', pendingReads.has(folder) ? 'Loading…' : folder ? 'Empty folder' : 'No project files yet.');
        note.style.paddingInlineStart = (18 + depth * 15) + 'px'; rows.append(note);
      }
    }
    if (query) {
      const names = new Set([...(fileIndex?.files || []), ...drafts]);
      for (const [folder, entries] of folders)
        for (const entry of entries) if (entry.kind === 'source' && !excluded.has(join(folder, entry.name))) names.add(join(folder, entry.name));
      const matches = [...names].filter(name => name.toLowerCase().includes(query)).sort();
      page(matches, ':search', 1, name => rows.append(rowFor(name, 'source', 1, basename(name), parentOf(name), drafts)));
      if (!matches.length) rows.append(el('p', 'tree-empty', fileIndex ? 'No matching files.' : 'Reading project files…'));
    } else if (expanded.has('')) branch('', 1);
    tree.replaceChildren(rows);
    const buttons = [...tree.querySelectorAll('button')];
    const current = buttons.find(row => row.dataset.path === focusedPath)
      || buttons.find(row => row.dataset.path === activePath) || buttons[0];
    if (current) { current.tabIndex = 0; if (hadFocus) current.focus({preventScroll:true}); }
    $('#tree-root').setAttribute('aria-expanded', String(expanded.has('')));
    $('#tree-root').classList.toggle('root-selected', selectedKind === 'folder' && !selectedPath);
    const selected = selectedPath || $('#project-label').textContent;
    $('#tree-selection-label').textContent = selectedKind === 'folder' ? 'Create in' : 'Selected file';
    $('#tree-selection-path').textContent = selected;
    $('#tree-selection-path').title = selected;
    const editable = selectedKind === 'source' && !!selectedPath && !excluded.has(selectedPath);
    $('#tree-remove').disabled = !editable;
    $('#tree-move').disabled = !editable || !!sourceDrafts.get(selectedPath)?.created;
    $('#tree-source').disabled = !editable;
    $('#tree-locate').disabled = !activePath;
  }
  function indexChanged(index) {
    const hadIndex = fileIndex !== null;
    fileIndex = index;
    excluded.clear(); issues.clear();
    for (const entry of index.excluded) excluded.set(entry.path, entry.reason);
    for (const entry of index.problems) issues.set(entry.path, (issues.get(entry.path) || 0) + 1);
    const key = index.files.join('\n');
    if (key !== fileListKey) {
      fileListKey = key;
      if (ready && hadIndex) refreshFolders().catch(showError);
    }
    paintSoon();
  }
  async function toggleFolder(name) {
    selectedPath = focusedPath = name; selectedKind = 'folder';
    if (expanded.has(name)) expanded.delete(name);
    else { expanded.add(name); if (diskFolder(name)) await loadFolder(name); }
    rememberLayout(); paint();
  }
  function sync() {
    if (!ready) return;
    draftRecovery.changed();
    const name = currentFile(), drafts = pendingFiles().sort().join('\n');
    editorTabs.update(name, sourcePath ? 'source' : projectUI.viewName(), pendingFiles());
    if (sourcePath) {
      const area = projectUI.fileView(name), canvas = taskFiles.includes(name) || files.includes(name) || canvasBuffers.has(name);
      const structured = $('#source-structured');
      structured.hidden = !area && !canvas;
      structured.textContent = area === 'variables' ? 'Open variable file' : area ? 'Open inventory' : 'Open canvas';
      structured.disabled = sourceDrafts.names().includes(name) && !taskFiles.includes(name);
      structured.title = structured.disabled ? 'Review and save the source to open its form' : structured.textContent;
      for (const tab of document.querySelectorAll('#sections [data-view]')) tab.setAttribute('aria-pressed', 'false');
      $('#status').textContent = isPending(sourcePath) ? 'Unsaved changes' : 'Saved';
      $('#status').title = sourcePath;
      $('#save').disabled = busy || !isPending(sourcePath);
      $('#source-undo').disabled = !sourceBuffer?.undo.length;
      $('#source-redo').disabled = !sourceBuffer?.redo.length;
    }
    if (!sourcePath && !projectUI.active() && doc && !canvasHasFile() && !busy) $('#status').textContent = 'New playbook';
    $('#status').dataset.dirty = String(!!name && isPending(name));
    const canvas = !sourcePath && !projectUI.active();
    const empty = canvas && !name && !files.length && !taskFiles.length;
    $('#empty-project').hidden = !empty; $('#flow').hidden = empty;
    $('main').classList.toggle('empty-canvas', empty);
    $('#tab-components').disabled = !canvas;
    $('#tab-components').title = canvas ? 'Browse task components' : 'Open a playbook or task canvas to browse components';
    if (!canvas && panel === 'components') selectPanel('files');
    if (name !== activePath) {
      activePath = name;
      if (name) reveal(name);
      else { selectedPath = focusedPath = ''; selectedKind = 'folder'; }
      paintSoon();
    }
    if (lastDrafts !== drafts) { lastDrafts = drafts; paintSoon(); }
  }
  function rememberSourcePosition() {
    if(sourceBuffer) sourceBuffer.position={start:sourceField.selectionStart,end:sourceField.selectionEnd,
      top:sourceField.scrollTop,left:sourceField.scrollLeft};
  }
  function exitSource() {
    rememberSourcePosition();
    const wasOpen = !!sourcePath;
    sourceRequest++;
    sourcePath = ''; sourceBuffer = null;
    delete document.body.dataset.source;
    $('#source-pane').hidden = true; $('#source-file').hidden = true;
    $('#save-label').textContent = 'Save';
    if (wasOpen && doc) updateStatus();
  }
  function position() {
    const before = sourceField.value.slice(0, sourceField.selectionStart);
    const line = before.split('\n').length, column = before.length - before.lastIndexOf('\n');
    $('#source-position').textContent = 'Ln ' + line + ', Col ' + column;
  }
  let inventoryReturn=null;
  async function openInventory(name, tab) {
    await openSource(name,false);
    if(sourcePath!==name)return;
    inventoryReturn={name,tab};reveal(name);paint();
    const back=$('#source-inventory-back');back.textContent='Back to '+tab;back.hidden=false;
    $('#workbench').close();sourceField.focus();
  }
  $('#source-inventory-back').onclick=()=>workbench.openTab(inventoryReturn.tab);
  async function openSource(name, focus = true) {
    if (!name || !projectUI.canLeave()) return;
    const turn = ++sourceRequest, buffer = await sourceDrafts.open(name);
    if (turn !== sourceRequest) return;
    const switching=sourcePath!==name;
    if(inventoryReturn?.name!==name){inventoryReturn=null;$('#source-inventory-back').hidden=true;}
    if(switching) rememberSourcePosition();
    sourcePath = name; sourceBuffer = buffer;
    document.body.dataset.source = 'true';
    $('#source-pane').hidden = false; $('#source-file').hidden = false;
    $('#source-filename').textContent = name; $('#source-file').title = name;
    $('#save-label').textContent = 'Review & save';
    $('#source-format').textContent = /\.ya?ml$/i.test(name) ? 'YAML' : sourceDrafts.supportsAnalysis(name) ? 'Jinja template' : 'INI inventory';
    sourceField.setAttribute('aria-label', 'Edit source for ' + name);
    if (sourceField.value !== buffer.text.replace(/\r\n/g, '\n') || switching) sourceField.value = buffer.text;
    if(switching){
      const previous=buffer.position;
      sourceField.setSelectionRange(previous?.start || 0,previous?.end || 0);
      sourceField.scrollTop=previous?.top || 0;sourceField.scrollLeft=previous?.left || 0;
    }
    selectPanel('files'); sync(); position();
    sourceAssist.attach(sourceField,name,async (next,line)=>{
      await openSource(next,false);sourceAssist.goto(sourceField,line);
    });
    if (focus) sourceField.focus();
  }
  async function reviewSource() {
    if (!sourcePath) return;
    await workbench.openTab('Files');
    await sourceDrafts.review(sourcePath);
  }
  function travel(from, to) {
    if (!sourceBuffer) return;
    sourceDrafts.travel(sourceBuffer, from, to); sourceField.value = sourceBuffer.text;
    sourceAssist.changed(sourceField); sync(); position(); sourceField.focus();
  }
  async function activate(name, kind, preferred = '') {
    selectionIntent++;message();
    if (kind === 'folder') return toggleFolder(name);
    if (opening || busy) return;
    selectedPath = focusedPath = name; selectedKind = kind; paint();
    if (kind === 'protected') { message(excluded.get(name) || 'Protected file.'); return; }
    if (kind === 'other') { message('Studio lists this file by name. Select YAML, a Jinja template or a static INI inventory to edit its source.'); return; }
    opening = true;
    try {
      const dataView = ['hosts','groups','variables'].includes(preferred) ? preferred : projectUI.fileView(name);
      if (sourceDrafts.names().includes(name)) await openSource(name);
      else if (dataView) {
        await projectUI.navigate(dataView, name);
      } else if (files.includes(name) || taskFiles.includes(name) || fileIndex?.playbooks.includes(name)
                 || canvasBuffers.has(name) || (name === path && dirty)) {
        if (projectUI.active() && !await projectUI.navigate('playbooks')) return;
        await openFile(name, taskFiles.includes(name));
      } else await openSource(name);
      if (search.value && currentFile() === name) { search.value = ''; reveal(name); }
      sync();
    } finally { opening = false; }
  }
  const defaults = {playbook:'site.yml', tasks:'main.yml', variables:'vars.yml', inventory:'hosts.yml',
    ini:'hosts.ini', template:'config.j2', yaml:'config.yml', folder:'new-folder'};
  let creationFolder = '', suggestion = '';
  function suggestName() {
    const kind = $('#explorer-new-kind').value, input = $('#explorer-new-path');
    const suggestedFolder = creationFolder || ({tasks:'tasks', variables:'vars', inventory:'inventories', ini:'inventories', template:'templates'}[kind] || '');
    const next = join(suggestedFolder, defaults[kind]);
    if (!input.value || input.value === suggestion) input.value = next;
    suggestion = next;
    const help = {
      playbook:'Use a .yml or .yaml path. Missing folders are created.',
      tasks:'Place an empty list in tasks/ or roles/<role>/tasks/ to open it on the canvas.',
      variables:'Use vars/, group_vars/ or host_vars/ to open this file in the variable editor.',
      inventory:'Use inventories/, inventory/ or hosts.yml to open this file in the inventory editor.',
      ini:'Use a .ini or extensionless path for a static host list and group variables.',
      template:'Use a .j2, .jinja or .jinja2 path. Missing folders are created.',
      yaml:'Use a .yml or .yaml path. Missing folders are created.',
      folder:'Use a slash to create nested folders.'
    };
    $('#explorer-path-hint').textContent = help[kind];
    $('#explorer-create').textContent = kind === 'folder' ? 'Create folder' : 'Create file';
  }
  function newFile() {
    selectionIntent++;
    creationFolder = selectedKind === 'folder' ? selectedPath : parentOf(selectedPath);
    const kinds = {tasks:'tasks', handlers:'tasks', vars:'variables', group_vars:'variables', host_vars:'variables',
      inventories:'inventory', inventory:'inventory', templates:'template'};
    const folderKind = creationFolder.split('/').reverse().find(part => Object.hasOwn(kinds, part));
    $('#explorer-new-kind').value = kinds[folderKind] || 'playbook';
    $('#explorer-new-path').value = ''; $('#explorer-new-error').hidden = true;
    $('#explorer-create').disabled = false;
    suggestName(); $('#explorer-new').showModal();
    const input = $('#explorer-new-path'); input.focus();
    input.setSelectionRange(input.value.lastIndexOf('/') + 1, input.value.length);
  }
  function inlineError(id, error) {
    const node = $(id); node.textContent = error.message; node.hidden = false;
  }
  async function refreshFiles(names, removed = []) {
    await sourceDrafts.updated(names, {}, {removed});
    await workbench.refresh();
    sync();
  }
  async function create(event) {
    event.preventDefault();
    const dialog = $('#explorer-new'), submit = $('#explorer-create');
    if (submit.disabled) return;
    const name = $('#explorer-new-path').value.trim(), kind = $('#explorer-new-kind').value;
    submit.disabled = true; dialog.inert = true; $('#explorer-new-error').hidden = true;
    try {
      if (sourceDrafts.usesPath(name)) throw Error('A draft already uses this path. Choose another name.');
      await api('explorer-create', {path:name, kind});
      dialog.close(); search.value = ''; notify('Created ' + name, {success:true});
      if (kind === 'folder') {
        reveal(name); selectedKind = 'folder'; expanded.add(name);
        await refreshFolders();
      } else {
        await refreshFiles([name]); await activate(name, 'source');
      }
    } catch (error) {
      if (dialog.open) inlineError('#explorer-new-error', error); else showError(error);
    } finally { submit.disabled = false; dialog.inert = false; }
  }
  async function previewRemoval(name = selectedPath) {
    const turn = ++removalRequest, dialog = $('#explorer-removal');
    if (!name) return;
    $('#removal-recheck').hidden = true; $('#removal-review').hidden = true;
    removal = null; $('#removal-apply').disabled = true;
    $('#removal-path').textContent = name; $('#removal-references').replaceChildren(); $('#removal-error').hidden = true;
    $('#removal-summary').textContent = 'Checking the file and its references…';
    if (!dialog.open) dialog.showModal();
    $('#removal-cancel').focus();
    try {
      const drafts = await sourceDrafts.pendingNames();
      if (!dialog.open || turn !== removalRequest) return;
      if (sourceDrafts.usesPath(name) || drafts.includes(name)) {
        reviewName = drafts.includes(name) ? name : '';
        $('#removal-review').hidden = false;
        throw Error('This file has unsaved changes or belongs to an edited playbook. Review those edits before removing it.');
      }
      const draftScan = workbench.refresh();
      const savedScan = drafts.length ? api('workspace-index') : draftScan;
      const [preview, saved, edited] = await Promise.all([api('explorer-removal', {path:name}), savedScan, draftScan]);
      if (!dialog.open || turn !== removalRequest) return;
      function references(index) {
        return new Set(index.links.filter(link => link.target === name || link.targets?.some(t => t.path === name))
          .map(link => link.source + ' · line ' + link.line));
      }
      const onDisk = references(saved), inDrafts = references(edited);
      const locations = [...new Set([...onDisk, ...inDrafts])].sort();
      $('#removal-summary').textContent = locations.length ? 'These references point to this file. You can undo removal in this session.'
        : 'No direct references found in saved sources or open drafts. You can undo removal in this session.';
      $('#removal-references').replaceChildren(...locations.map(label =>
        el('li', '', label + (!onDisk.has(label) ? ' (draft)' : !inDrafts.has(label) ? ' (on disk)' : ''))));
      removal = preview; $('#removal-apply').disabled = false;
    } catch (error) {
      if (dialog.open && turn === removalRequest) { $('#removal-summary').textContent = ''; inlineError('#removal-error', error); }
    }
  }
  async function remove() {
    if (!removal) return;
    const {path:name, revision} = removal, dialog = $('#explorer-removal');
    $('#removal-apply').disabled = true; dialog.inert = true;
    try {
      if (sourceDrafts.usesPath(name)) throw Error('The file has an unsaved draft. Review removal again.');
      const result = await api('explorer-remove', {path:name, revision});
      removal = null; dialog.close();
      if (sourcePath === name) exitSource();
      notify('Removed ' + name, {success:true, label:'Undo', action:async () => {
        if (sourceDrafts.usesPath(name)) throw Error('A draft uses this path. Save or discard it before restoring.');
        const intent=++selectionIntent;
        await api('explorer-restore', {undo:result.undo});
        notify('Restored ' + name, {success:true});
        await refreshFiles([name]);if(intent===selectionIntent)reveal(name);
      }});
      selectedPath = focusedPath = parentOf(name); selectedKind = 'folder';
      await refreshFiles([name], [name]);
    } catch (error) {
      if (dialog.open) { inlineError('#removal-error', error); $('#removal-recheck').hidden = false; }
      else showError(error);
    } finally { dialog.inert = false; }
  }
  function treeKeys(event) {
    const rows = [...tree.querySelectorAll('[role=treeitem]')], row = event.target.closest('.tree-row');
    if (!row) return;
    const at = rows.indexOf(row), name = row.dataset.path, folder = row.dataset.kind === 'folder';
    let target;
    switch (event.key) {
      case 'F2':
        if (row.dataset.kind === 'source' && !excluded.has(name)) {
          if (sourceDrafts.get(name)?.created) message('Save this new file before moving it.');
          else fileMove.open(name);
        }
        break;
      case 'ArrowDown': target = rows[Math.min(at + 1, rows.length - 1)]; break;
      case 'ArrowUp': target = rows[Math.max(at - 1, 0)]; break;
      case 'Home': target = rows[0]; break;
      case 'End': target = rows.at(-1); break;
      case 'ArrowRight':
        if (folder && !expanded.has(name)) toggleFolder(name);
        else if (folder && parentOf(rows[at + 1]?.dataset.path || '') === name) target = rows[at + 1];
        break;
      case 'ArrowLeft':
        if (folder && expanded.has(name)) toggleFolder(name);
        else target = rows.find(item => item.dataset.path === parentOf(name)) || $('#tree-root');
        break;
      default: return;
    }
    event.preventDefault();
    if (target) { row.tabIndex = -1; target.tabIndex = 0; focusedPath = target.dataset.path || ''; target.focus(); }
  }
  function init() {
    try {
      const saved = JSON.parse(sessionStorage.getItem(preferenceKey) || '{}');
      collapsed = saved.collapsed === true;
      if (saved.panel === 'components' && !projectUI.active()) selectPanel('components');
      if (Array.isArray(saved.expanded)) for (const name of saved.expanded.slice(0,100)) {
        if (typeof name === 'string') expanded.add(name);
      }
    } catch { /* Start with Files when saved preferences are unavailable. */ }
    ready = true; layoutSidebar(); sync(); refreshFolders().catch(showError); paintSoon();
  }
  $('#sidebar-toggle').onclick = () => collapsed ? show(panel) : hide();
  $('#explorer-close').onclick = hide;
  for (const name of ['files', 'components']) {
    const tab = $('#tab-' + name);
    tab.onclick = () => { selectPanel(name); rememberLayout(); };
    tab.onkeydown = event => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      const next = event.key === 'Home' ? 'files' : event.key === 'End' ? 'components' : name === 'files' ? 'components' : 'files';
      if ($('#tab-' + next).disabled) return;
      event.preventDefault(); selectPanel(next); rememberLayout(); $('#tab-' + next).focus();
    };
  }
  tree.onkeydown = treeKeys;
  search.oninput = () => { limits.delete(':search'); message(); paint(); };
  search.onkeydown = event => {
    const first = tree.querySelector('[role=treeitem]');
    if (event.key === 'ArrowDown') { event.preventDefault(); first?.focus(); }
    else if (event.key === 'Enter' && search.value.trim()) { event.preventDefault(); first?.click(); }
    else if (event.key === 'Escape' && search.value) {
      event.preventDefault(); event.stopPropagation(); search.value = ''; paint();
    }
  };
  if (/Mac|iPhone|iPad/.test(navigator.platform)) $('#file-shortcut').textContent = '⌘ P';
  window.addEventListener('keydown', event => {
    if (!(event.ctrlKey || event.metaKey) || event.altKey || event.key.toLowerCase() !== 'p' || busy) return;
    if (document.querySelector('dialog[open]')) return;
    event.preventDefault(); show('files'); search.focus(); search.select();
  });
  $('#tree-root').onclick = () => { search.value = ''; message(); toggleFolder(''); };
  $('#tree-locate').onclick = () => { search.value = ''; message(); reveal(activePath, true); };
  $('#tree-refresh').onclick = async () => {
    const control = $('#tree-refresh'); control.disabled = true; tree.setAttribute('aria-busy', 'true');
    try { message(); await workbench.refresh(); await refreshFolders(); notify('Project files refreshed'); }
    catch (error) { showError(error); }
    finally { control.disabled = false; tree.removeAttribute('aria-busy'); }
  };
  $('#tree-add').onclick = newFile;
  $('#tree-source').onclick = () => openSource(selectedPath).catch(showError);
  $('#tree-remove').onclick = () => previewRemoval().catch(showError);
  $('#explorer-new-kind').onchange = suggestName;
  $('#explorer-new-form').onsubmit = create;
  $('#removal-apply').onclick = remove;
  $('#removal-review').onclick = async () => {
    $('#explorer-removal').close();
    try { await workbench.openTab('Files'); await sourceDrafts.review(reviewName); }
    catch (error) { workbench.message(error.message); }
  };
  $('#removal-recheck').onclick = () => previewRemoval($('#removal-path').textContent).catch(showError);
  for (const dialog of [$('#explorer-removal'), $('#explorer-new')]) {
    dialog.addEventListener('cancel', event => { if (dialog.inert) event.preventDefault(); });
  }
  $('#source-structured').onclick = async () => {
    const name = sourcePath, area = projectUI.fileView(name);
    if (area) { await projectUI.navigate(area, name); return; }
    if (projectUI.active() && !await projectUI.navigate('playbooks')) return;
    await openFile(name, taskFiles.includes(name));
  };
  $('#source-tools').onclick = () => workbench.navigate(sourcePath);
  $('#source-undo').onclick = () => travel('undo', 'redo');
  $('#source-redo').onclick = () => travel('redo', 'undo');
  sourceField.oninput = event => { sourceDrafts.change(sourceBuffer, sourceField.value, event.inputType); sync(); position(); };
  sourceField.onblur = () => { if (sourceBuffer) sourceBuffer.group = null; };
  sourceField.onselect = position; sourceField.onkeyup = position; sourceField.onclick = position;
  sourceField.onkeydown = event => {
    if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== 'z') return;
    event.preventDefault(); event.stopPropagation();
    if (event.shiftKey) travel('redo', 'undo'); else travel('undo', 'redo');
  };
  $('#quick-run').onclick = () => workbench.openTab('Run');
  $('#work-problem-count').onclick = () => workbench.openTab('Problems');
  $('#workbench').addEventListener('close', () => {
    if (sourcePath) openSource(sourcePath, false).catch(showError);
    else sync();
  });
  async function diskChanged(moves = {}, removed = [], touched = []) {
    editorTabs.changed(moves, removed);
    executionUI.moved(moves);
    if(inventoryReturn && moves[inventoryReturn.name])inventoryReturn.name=moves[inventoryReturn.name];
    const next = moves[sourcePath] || (touched.includes(sourcePath) && !removed.includes(sourcePath) ? sourcePath : '');
    if (next) {
      const start = sourceField.selectionStart, end = sourceField.selectionEnd;
      const top = sourceField.scrollTop, left = sourceField.scrollLeft;
      await openSource(next, false);
      if (sourcePath === next) {
        sourceField.setSelectionRange(start, end);
        sourceField.scrollTop = top; sourceField.scrollLeft = left; position();
      }
    } else if (removed.includes(sourcePath)) exitSource();
    if (ready) refreshFolders().catch(showError);
  }
  return {init, sync, show, exitSource, indexChanged, reviewSource, diskChanged, openSource, openInventory, currentFile,
    openFile:(name, mode)=>activate(name, 'source', mode), get sourcePath() {return sourcePath;}};
})();
