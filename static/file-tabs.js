'use strict';

// Tabs describe open editors. The canvas, data forms and source editor own their drafts.
const editorTabs = (() => {
  const bar = $('#document-tabs'), editors = new Map();
  let active = '', dirtyNames = new Set(), signature = '';
  async function visit(name) {
    const mode = editors.get(name);
    if (mode === 'source') await projectExplorer.openSource(name);
    else await projectExplorer.openFile(name, mode);
  }
  async function close(name) {
    if (busy) return;
    if (name === active) {
      const names = [...editors.keys()], at = names.indexOf(name);
      const next = names[at + 1] || names[at - 1];
      if (!next) return;
      await visit(next);
      if (active === name) return;
    }
    editors.delete(name);
    render();
    if (dirtyNames.has(name)) notify('Tab closed. The unsaved draft is still in Files.');
    if (bar.hidden) $('#sidebar-toggle').focus();
    else bar.querySelector('[aria-selected=true]')?.focus();
  }
  function render() {
    bar.hidden = editors.size < 2;
    const identities = new Map();
    for (const name of editors.keys()) {
      const base = name.split('/').at(-1);
      identities.set(base, (identities.get(base) || 0) + 1);
    }
    const items = document.createDocumentFragment();
    for (const [name, mode] of editors) {
      const selected = name === active, base = name.split('/').at(-1);
      const wrap = el('div', 'document-tab');
      wrap.setAttribute('role', 'presentation');
      wrap.classList.toggle('current', selected);
      const tab = el('button', 'document-name');
      tab.type = 'button'; tab.dataset.path = name; tab.tabIndex = selected ? 0 : -1;
      tab.title = name; tab.setAttribute('role', 'tab');
      tab.setAttribute('aria-selected', String(selected));
      tab.setAttribute('aria-controls', 'editor-content');
      tab.setAttribute('aria-keyshortcuts', 'Delete');
      tab.setAttribute('aria-label', name + (dirtyNames.has(name) ? ', unsaved changes' : ''));
      if (selected) tab.id = 'current-document-tab';
      tab.append(icon(mode === 'source' ? 'code' : mode === 'variables' ? 'braces' : mode === 'hosts' || mode === 'groups' ? 'server' : 'file'));
      const label = identities.get(base) > 1 ? name : base;
      tab.append(el('span', 'document-label', label));
      if (dirtyNames.has(name)) tab.append(el('span', 'tree-draft'));
      tab.onclick = () => visit(name).catch(report);
      const dismiss = button('Close tab ' + name, 'close', () => close(name).catch(report));
      dismiss.tabIndex = -1;
      wrap.append(tab, dismiss); items.append(wrap);
    }
    const focused = bar.contains(document.activeElement) ? document.activeElement.closest('.document-tab')?.firstChild.dataset.path : '';
    bar.replaceChildren(items);
    const current = bar.querySelector('[aria-selected=true]');
    if (!bar.hidden && current) {
      $('#editor-content').setAttribute('role', 'tabpanel');
      $('#editor-content').setAttribute('aria-labelledby', current.id);
      if (focused) [...bar.querySelectorAll('[role=tab]')].find(t => t.dataset.path === focused)?.focus({preventScroll:true});
      current.scrollIntoView({block:'nearest',inline:'nearest'});
    } else {
      $('#editor-content').removeAttribute('role');
      $('#editor-content').removeAttribute('aria-labelledby');
    }
  }
  function update(name, mode, pending) {
    const dirty = [...pending].sort();
    const next = JSON.stringify([name,mode,dirty]);
    if (signature === next) return;
    signature = next; active = name; dirtyNames = new Set(dirty);
    if (name) editors.set(name, mode);
    render();
  }
  function changed(moves, removed) {
    for (const [from,to] of Object.entries(moves)) {
      if (editors.has(from)) { const mode=editors.get(from); editors.delete(from); editors.set(to,mode); }
    }
    for (const name of removed) editors.delete(name);
    if (removed.length || Object.keys(moves).length) { signature = ''; render(); }
  }
  bar.onkeydown = event => {
    const tabs = [...bar.querySelectorAll('[role=tab]')], at = tabs.indexOf(event.target);
    if (at < 0) return;
    const key = event.key;
    if (key === 'Delete') { event.preventDefault(); close(tabs[at].dataset.path).catch(report); return; }
    const next = key === 'Home' ? 0 : key === 'End' ? tabs.length-1 :
      key === 'ArrowLeft' ? (at+tabs.length-1)%tabs.length : key === 'ArrowRight' ? (at+1)%tabs.length : -1;
    if (next < 0) return;
    event.preventDefault(); tabs[at].tabIndex=-1; tabs[next].tabIndex=0; tabs[next].focus();
  };
  return {update, changed};
})();
