'use strict';
const assert = require('node:assert/strict');

module.exports = async function catalogs({click, choose, fill, visible, until, evaluate, cdp}) {
  const close = '#catalog-dialog [data-close]';
  const custom = 'studio_test.tools', bundled = 'check_point.mgmt';
  const entry = name => '#catalog-active [data-catalog="' + name + '"]';
  const inactive = name => '#catalog-inactive [data-catalog="' + name + '"]';
  const text = sel => evaluate(s => document.querySelector(s)?.textContent, sel);
  async function upload(content) {
    await evaluate(value => {
      const field = document.querySelector('#catalog-file');
      const transfer = new DataTransfer();
      transfer.items.add(new File([value], 'catalog.json', {type: 'application/json'}));
      field.files = transfer.files;
      field.dispatchEvent(new Event('change', {bubbles:true}));
    }, content);
  }

  await click('#manage-catalogs'); await visible(entry(bundled));
  assert.match(await text(entry(bundled)), /7\.1\.0.*460 modules.*Bundled/);
  await click('#catalog-add'); await click('#catalog-example');
  assert.match(await evaluate(() => document.querySelector('#catalog-url').value), /collections\/check_point\/mgmt\/index\.html$/);
  await fill('#catalog-url', 'https://example.org/collections/demo/tools/index.html');
  await click('#catalog-preview');
  await until(() => evaluate(() => document.querySelector('#catalog-status').classList.contains('error')), 'unsupported source feedback');
  await choose('#catalog-source', 'file');
  await upload('{'); await click('#catalog-preview');
  await until(async () => (await text('#catalog-status')).includes('valid JSON'), 'file parse feedback');
  const body = {id:custom, version:'1.2.3', modules:{example_task:{description:'Local catalog example',
    options:{label:{type:'str', required:true, description:'Example label'}}}}};
  await upload(JSON.stringify(body)); await click('#catalog-preview'); await visible('#catalog-result');
  assert.equal(await text('#catalog-result-name'), custom);
  assert.match(await text('#catalog-result-details'), /1\.2\.3.*1 module/);
  assert.equal(await text('#catalog-confirm'), 'Add catalog');
  await click('#catalog-confirm'); await visible(entry(custom)); await click(close);
  await click('#tab-components'); await choose('#filter',custom);
  await visible('#modules [data-module="studio_test.tools.example_task"]');
  assert.equal(await evaluate(async () => (await getDetails('studio_test.tools.example_task')).options.label.required),true);

  await click('#component-catalogs'); await visible(entry(custom));
  await click('#catalog-add'); await choose('#catalog-source','file');
  await upload(JSON.stringify({...body,version:'2.0.0'})); await click('#catalog-preview'); await visible('#catalog-result');
  assert.equal(await text('#catalog-confirm'),'Replace catalog');
  assert.match(await text('#catalog-result-details'),/Replaces active version 1\.2\.3/);
  await evaluate(async () => {
    const current = await api('catalog-list');
    const changed = await api('catalog-remove', {id:'community.crypto', revision:current.catalogRevision});
    const sender = new BroadcastChannel('studio-module-catalogs');
    sender.postMessage(changed.catalogRevision);
    sender.close();
  });
  await until(async () => (await text('#catalog-status')).includes('another window'), 'catalog change notification');
  assert.equal(await evaluate(() => document.querySelector('#catalog-file').files[0].name), 'catalog.json');
  assert.equal(await evaluate(() => document.querySelector('#catalog-result').hidden), true);
  await click('#catalog-preview'); await visible('#catalog-result');
  await click('#catalog-confirm');
  await until(async () => (await text(entry(custom)))?.includes('2.0.0'), 'replacement release in active list');
  await click(entry(custom)+' [data-operation=remove]');
  await click(entry(custom)+' .catalog-confirmation button:first-of-type');
  assert.match(await text(entry(custom)),/2\.0\.0/);
  await click(entry(custom)+' [data-operation=remove]');
  await click(entry(custom)+' .catalog-confirmation .danger');
  await until(() => evaluate(id => !document.querySelector('[data-catalog="'+id+'"]') &&
    ![...document.querySelector('#filter').options].some(opt=>opt.value===id),custom), 'removed catalog and filter');
  await click(entry(bundled)+' [data-operation=remove]'); await click(entry(bundled)+' .catalog-confirmation .danger');
  await visible(inactive(bundled));
  await click(inactive(bundled)+' [data-operation=restore]'); await click(inactive(bundled)+' .catalog-confirmation .primary');
  await visible(entry(bundled));
  await click(inactive('community.crypto')+' [data-operation=restore]');
  await click(inactive('community.crypto')+' .catalog-confirmation .primary'); await visible(entry('community.crypto'));
  await cdp('Input.dispatchKeyEvent',{type:'keyDown',key:'Escape',code:'Escape',windowsVirtualKeyCode:27});
  await cdp('Input.dispatchKeyEvent',{type:'keyUp',key:'Escape',code:'Escape',windowsVirtualKeyCode:27});
  await until(() => evaluate(() => !document.querySelector('#catalog-dialog').open), 'Escape closes catalog manager');
  assert.equal(await evaluate(() => document.activeElement.id), 'component-catalogs');
  await click('#tab-files');
  console.log('Passed catalog file preview, import, replacement, cancellation, removal, bundled restore, validation and palette refresh.');
};
