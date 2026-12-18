'use strict';
const assert = require('node:assert/strict');

module.exports = async function checkLoopVisuals({click, fill, choose, visible, until, evaluate, saveAndWait, cdp}) {
  const filename = 'loop-visuals.yml';
  const previous = await evaluate(() => document.querySelector('#file').value);
  const inner = '#steps .loop-children > li:nth-child(2) .loop-frame';
  const secondChild = '#steps .loop-children > li:nth-child(2) button.loop-child';
  const apply = async (alias, group = false) => {
    await click('#loop');
    if (group) {
      await choose('#loop-first', '0');
      await choose('#loop-last', '1');
    }
    await choose('#loop-source', 'list');
    await fill('#loop-values', 'east\nwest');
    await fill('#loop-alias', alias);
    await click('#loop-apply');
    await until(() => evaluate(() => !document.querySelector('#loop-dialog').open), 'applying ' + alias);
  };
  const checkPlay = async () => {
    await visible(inner);
    await visible(inner + ' .loop-return');
    const groups = await evaluate(() => [...document.querySelectorAll('#steps > .step.loop-frame')].map(step =>
      [...step.querySelectorAll('.loop-hint')].map(hint => hint.textContent)));
    assert.deepEqual(groups.map(group => group.length), [2, 1]);
    assert.match(groups[0][0], /region/);
    assert.match(groups[0][1], /zone/);
    assert.match(groups[1][0], /site/);
  };

  await click('#new');
  await fill('#filename', filename);
  await fill('#new-title', 'Nested loop canvas');
  await fill('#new-hosts', 'localhost');
  await choose('#new-connection', 'local');
  await click('#create');
  await click('#tab-components');
  await choose('#filter', 'ansible.builtin');
  for (const label of ['Start', 'Report', 'Finish']) {
    await click('[data-module="ansible.builtin.debug"]');
    await fill('#task-name', label);
    await fill('#args-msg', label);
  }
  await apply('site');
  await click('#steps .step:first-child .task-label');
  await apply('region', true);
  await click('#open-loop');
  await click('#steps .step:nth-child(2) .task-label');
  await apply('zone');
  await visible('#steps > .chosen.loop-frame');
  assert.match(await evaluate(() => document.querySelector('#loop-trail').textContent), /region/);
  await click('#leave-loop');
  await checkPlay();

  // Preview protection also covers the summaries shown inside a protected group.
  const protectedHints = await evaluate(() => {
    const group = structuredClone(current().tasks[0]);
    group.extras.no_log = true;
    group.children[1].extras.loop = '{{ private_list }}';
    group.children[1].extras.when = 'private_condition';
    const preview = document.createElement('article');
    loopUI.decorate(group, preview);
    return [...preview.querySelectorAll('.loop-hint')].map(hint => hint.textContent);
  });
  assert.equal(protectedHints.length, 2);
  for (const text of protectedHints) {
    assert.match(text, /Protected list/);
    assert.doesNotMatch(text, /private_/);
  }

  const saveAndReopen = async () => {
    await saveAndWait();
    await choose('#file', previous);
    await until(() => evaluate(() => !document.querySelector('header').inert &&
      !document.querySelector('#steps .loop-children .loop-frame')), 'switching playbooks');
    await choose('#file', filename);
  };
  await saveAndReopen();
  await checkPlay();
  const metrics = width => cdp('Emulation.setDeviceMetricsOverride', {
    width, height: 900, deviceScaleFactor: 1, mobile: false
  });
  try {
    await metrics(1280);
    assert.ok(await evaluate(() => [...document.querySelectorAll('#steps .loop-frame')].every(frame =>
      frame.scrollWidth <= frame.clientWidth + 1)), 'Loop contents fit the canvas');
    await click(secondChild);
    await visible('#leave-loop');
    assert.equal(await evaluate(() => document.querySelector('#task-name').value), 'Report');
    await click('#loop');
    await click('#loop-remove');
    await click('#leave-loop');
    assert.equal(await evaluate(s => document.querySelector(s) === null, inner), true);
    assert.equal(await evaluate(() => document.querySelectorAll('#steps .loop-frame').length), 2);
    await saveAndWait();
  } finally {
    await metrics(1440);
  }

  // Wrap the existing pair inside the outer loop, then drill down and return one level at a time.
  const nested = '#steps > .step:first-child ol.loop-children > li > .loop-frame';
  const nestedReport = nested + ' ol.loop-children > li:nth-child(2) button.loop-child';
  const checkPair = async () => {
    await visible('#leave-loop');
    assert.deepEqual(await evaluate(() => [...document.querySelectorAll('#steps > .step .task-label')]
      .map(label => label.textContent)), ['Start', 'Report']);
  };
  const checkInnerGroup = async () => {
    await visible('#leave-loop');
    await visible('#steps > .step:only-child.loop-frame.chosen');
    assert.match(await evaluate(() => document.querySelector('#steps .loop-hint').textContent), /district/);
  };
  await click('#steps > .step:first-child .loop-children > li:first-child button.loop-child');
  await checkPair();
  assert.ok(await evaluate(() => !document.querySelector('#loop').disabled));
  await apply('district', true);
  await checkInnerGroup();
  await click('#open-loop');
  await checkPair();
  await click('#loop');
  await click('button[data-pick-for="loop-variable"]');
  await visible('#variable-list button[data-variable="region"][data-scope="loop"]');
  await visible('#variable-list button[data-variable="district"][data-scope="loop"]');
  assert.equal(await evaluate(() => !!document.querySelector('#variable-list button[data-variable="item"][data-scope="loop"]')), false);
  await click('#variable-list button[data-variable="region"][data-scope="loop"]');
  await click('#loop-dialog [data-close]');
  await click('#leave-loop');
  await checkInnerGroup();
  await click('#leave-loop');
  await visible(nestedReport);
  assert.equal(await evaluate(() => document.querySelectorAll('#steps > .step.loop-frame').length), 2);

  await saveAndReopen();
  await visible(nestedReport);
  await click(nestedReport);
  await checkPair();
  assert.equal(await evaluate(() => document.querySelector('#task-name').value), 'Report');
  await click('#leave-loop');
  await checkInnerGroup();
  await click('#loop');
  await click('#loop-remove');
  await checkPair();
  await click('#leave-loop');
  await saveAndReopen();
  await visible(secondChild);
  assert.equal(await evaluate(() => document.querySelectorAll('#steps .loop-frame').length), 2);
  assert.equal(await evaluate(s => document.querySelector(s), nested), null);
  console.log('Passed sibling and nested loops, multi-task groups, saving, child navigation and ungrouping.');
};
