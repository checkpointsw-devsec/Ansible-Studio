// Run with Node 22+, Python and Chrome/Chromium. Only a temporary project is edited.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const { existsSync } = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn, execFileSync } = require('node:child_process');
const { once } = require('node:events');
const { setTimeout: delay } = require('node:timers/promises');

async function until(read, description) {
  const deadline = Date.now() + 30000;
  while (Date.now() < deadline) {
    const result = await read();
    if (result) return result;
    await delay(100);
  }
  throw new Error('Timed out waiting for ' + description);
}

async function fixtures(folder) {
  const project = path.join(folder, 'project');
  const collection = path.join(folder, 'ansible_collections', 'workshop', 'demo');
  const modules = path.join(collection, 'plugins', 'modules');
  await fs.mkdir(project);
  await fs.mkdir(modules, { recursive: true });
  await fs.mkdir(path.join(project, 'group_vars', 'all'), { recursive: true });
  await fs.mkdir(path.join(project, 'vars'));
  await fs.mkdir(path.join(project, 'inventories'));
  await fs.writeFile(path.join(project, 'group_vars', 'all', 'vars.yml'), `---
# Shared workshop settings
workshop_site: Berlin
workshop_retries: 3
workshop_enabled: true
workshop_optional: ""
workshop_offset: 0
workshop_disabled: false
resource_name_map:
  net_branch1_v4_AI: Branch network
  testDomain_object1: Workshop domain
`);
  await fs.writeFile(path.join(project, 'vars', 'objects.yml'), `---
checkpoint_host_objects:
  - name: First node
    ipv4_address: 192.0.2.21
  - name: "{{ resource_name_map.testDomain_object1 }}"
    ipv4_address: 192.0.2.22
checkpoint_isp_hosts:
  - name: First ISP
    interfaces:
      - {name: eth0, subnet4: 192.0.2.51}
      - {name: eth1, subnet4: 192.0.2.52}
  - name: Second ISP
    interfaces:
      - {name: eth0, subnet4: 192.0.2.61}
      - {name: eth1, subnet4: 192.0.2.62}
`);
  await fs.writeFile(path.join(project, 'inventories', 'lab.yml'), `---
all:
  hosts:
    CMA:
      ansible_host: 192.0.2.31
      checkpoint_cloud_mgmt_id: workshop
    MDS:
      ansible_host: 192.0.2.32
  children:
    checkpoint_mgmt:
      hosts:
        CMA:
`);
  await fs.mkdir(path.join(project, 'host_vars'));
  await fs.writeFile(path.join(project, 'host_vars', 'CMA.yml'), 'node_location: West\n');
  await fs.writeFile(path.join(project, 'group_vars', 'checkpoint_mgmt.yml'), 'service_tier: Staging\n');
  await fs.writeFile(path.join(project, 'vars', 'checkpoint.yml'), 'n: "{{ resource_name_map }}"\n');
  await fs.writeFile(path.join(project, 'variable-picker.yml'), `---
- name: Variable picker workshop
  hosts: checkpoint_mgmt
  gather_facts: false
  connection: httpapi
  vars:
    standard_https_layer: "{{ site_result.ansible_facts.package['name'] }}"
  vars_files:
    - group_vars/all/vars.yml
    - vars/checkpoint.yml
    - vars/objects.yml
  pre_tasks:
    - name: Read site
      ansible.builtin.debug:
        msg: "{{ workshop_site }}"
      register: site_result
  tasks:
    - name: Configure ISP hosts
      check_point.mgmt.cp_mgmt_host:
        name: "{{ isp.name | upper }}"
        comments: "{{ workshop_site }}"
        color: "{{ standard_https_layer }}"
        ip_address: "{{ isp.interfaces[0].subnet4 }}"
        interfaces: "{{ isp.interfaces }}"
      loop: "{{ checkpoint_isp_hosts }}"
      changed_when: not workshop_disabled
      failed_when: site_result.failed
      loop_control:
        loop_var: isp
        label: "{{ isp.name }}"
`);
  const playbook = path.join(project, 'objects.yml');
  const original = `---
- name: Workshop
  hosts: localhost
  gather_facts: false
  vars_files:
    - group_vars/all/vars.yml
    - vars/objects.yml
  vars:
    workshop_notes: |
      First line

      Last line
  tasks:
    - name: Original task
      ansible.builtin.debug:
        msg: Keep this message
      when: inventory_hostname == 'localhost'
`;
  await fs.writeFile(playbook, original);
  const nested = path.join(project, 'workflows');
  await fs.mkdir(nested);
  await fs.writeFile(path.join(nested, 'managed.yml'), `---
- name: Manage definitions
  hosts: all
  gather_facts: false
  tasks:
    - name: Show message
      ansible.builtin.debug:
        msg: First play
- name: Other play
  hosts: all
  tasks:
    - name: Show status
      vars:
        status_label: Staged
      ansible.builtin.debug:
        msg: "{{ status_label }}"
`);
  await fs.writeFile(path.join(collection, 'galaxy.yml'),
    'namespace: workshop\nname: demo\nversion: 1.0.0\n');
  await fs.writeFile(path.join(modules, 'greeting.py'), `DOCUMENTATION = r"""
module: greeting
short_description: Show a greeting
options:
  message:
    type: str
    description: Text of the greeting
    required: true
"""
raise RuntimeError("Discovery must only read metadata")
`);
  return { project, collection, playbook, original };
}

async function run() {
  const chrome = [
    process.env.CHROME_BIN,
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/usr/bin/chromium', '/usr/bin/chromium-browser', '/usr/bin/google-chrome'
  ].find(exe => exe && existsSync(exe));
  assert.ok(chrome, 'Set CHROME_BIN to your Chrome or Chromium executable.');
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'ansible-editor-test-'));
  const profile = path.join(folder, 'browser');
  const children = [];
  let socket;
  let evaluate;
  let launchError;
  function launch(exe, args, env = process.env, cwd = path.join(__dirname, '..')) {
    const child = spawn(exe, args, {
      cwd, env, windowsHide: true, stdio: ['ignore', 'pipe', 'ignore']
    });
    children.push(child);
    child.on('error', error => { launchError = error; });
    return child;
  }
  try {
    const { project, collection, playbook, original } = await fixtures(folder);
    const python = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
    const executable = /[\\/]/.test(python) ? path.resolve(__dirname, '..', python) : python;
    const server = launch(executable, ['-B', '-u', path.join(__dirname, '..', 'server.py'), '--no-browser', '--port', '0', '--project', project],
      { ...process.env, ANSIBLE_EDITOR_CONFIG_DIR: path.join(folder, 'config') }, folder);
    let output = '';
    server.stdout.on('data', data => { output += data.toString(); });
    const url = await until(() => {
      if (launchError) throw launchError;
      if (server.exitCode !== null) throw new Error('Editor server exited before starting');
      return output.match(/http:\/\/127\.0\.0\.1:\d+\/\S+(?=\s)/)?.[0];
    }, 'editor server');
    const session = new URL(url);
    const page = await fetch(session.origin);
    assert.equal(page.status, 401, 'Editor page requires an authenticated session');
    await page.body.cancel();
    const noToken = await fetch(session.origin + '/api/start', {
      method: 'POST', body: '{}',
      headers: { Origin: session.origin, Cookie: 'studio_' + session.port + '=' + session.searchParams.get('token'),
        'Content-Type': 'application/json' }
    });
    assert.equal(noToken.status, 403, 'A cookie alone must not grant access to the project API');
    await noToken.body.cancel();

    const browser = launch(chrome, ['--headless', '--disable-gpu', '--no-proxy-server', '--no-first-run',
      '--disable-background-networking', '--no-default-browser-check', '--remote-debugging-port=0',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1',
      '--user-data-dir=' + profile, 'about:blank']);
    const portFile = path.join(profile, 'DevToolsActivePort');
    const port = await until(async () => {
      if (launchError) throw launchError;
      if (browser.exitCode !== null) throw new Error('Browser exited before starting');
      return existsSync(portFile) && (await fs.readFile(portFile, 'utf8')).split('\n')[0];
    }, 'Chrome');
    const pages = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json();
    socket = new WebSocket(pages.find(p => p.type === 'page' && p.url === 'about:blank').webSocketDebuggerUrl);
    await once(socket, 'open', { signal: AbortSignal.timeout(10000) });
    const exceptions = [];
    let id = 0;
    function cdp(method, params = {}) {
      return new Promise((resolve, reject) => {
        const requestId = ++id;
        const timer = setTimeout(() => {
          socket.removeEventListener('message', reply);
          reject(new Error('Browser timed out during ' + method));
        }, 15000);
        function reply(event) {
          const response = JSON.parse(event.data);
          if (response.id !== requestId) return;
          socket.removeEventListener('message', reply);
          clearTimeout(timer);
          if (response.error) reject(new Error(response.error.message));
          else resolve(response.result);
        }
        socket.addEventListener('message', reply);
        socket.send(JSON.stringify({ id: requestId, method, params }));
      });
    }
    socket.addEventListener('message', event => {
      const { method, params } = JSON.parse(event.data);
      if (method === 'Runtime.exceptionThrown') exceptions.push(params.exceptionDetails.exception?.description);
      if (method === 'Page.javascriptDialogOpening') {
        cdp('Page.handleJavaScriptDialog', { accept: true }).catch(err => exceptions.push(err.message));
      }
    });
    evaluate = async (fn, ...args) => {
      const expression = '(' + fn.toString() + ')(...' + JSON.stringify(args) + ')';
      const result = await cdp('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
      if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description);
      return result.result.value;
    };
    const visible = selector => until(() => evaluate(s => {
      const node = document.querySelector(s);
      return !!node?.getClientRects().length && !node.closest('[inert]');
    }, selector), selector);
    async function center(selector) {
      await visible(selector);
      return evaluate(s => {
        const el = document.querySelector(s);
        el.scrollIntoView({ block: 'center', behavior: 'instant' });
        const rect = el.getBoundingClientRect();
        return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
      }, selector);
    }
    async function click(selector) {
      const point = await center(selector);
      for (const type of ['mousePressed', 'mouseReleased']) {
        await cdp('Input.dispatchMouseEvent', { type, ...point, button: 'left', clickCount: 1 });
      }
    }
    async function saveAndWait() {
      await click('#save');
      // The filesystem write completes before the server returns the updated file list.
      await until(() => evaluate(() => !document.querySelector('header').inert &&
        document.querySelector('#save').disabled && document.querySelector('#status').textContent === 'Saved'),
        'finished saving and unlocked the editor');
    }
    async function drag(source, target) {
      const a = await center(source);
      const b = await center(target);
      const mouse = (type, pos, buttons) => cdp('Input.dispatchMouseEvent',
        { type, ...pos, button: 'left', buttons, clickCount: 1 });
      await mouse('mouseMoved', a, 0);
      await mouse('mousePressed', a, 1);
      for (let i = 1; i <= 12; i++) {
        await mouse('mouseMoved', { x: a.x + (b.x - a.x) * i / 12, y: a.y + (b.y - a.y) * i / 12 }, 1);
      }
      await mouse('mouseMoved', b, 1);
      await mouse('mouseReleased', b, 0);
    }
    async function choose(selector, value) {
      await visible(selector);
      await evaluate((s, v) => {
        const menu = document.querySelector(s);
        menu.value = v;
        if (menu.value !== v) throw new Error('Missing option ' + v + ' in ' + s);
        menu.dispatchEvent(new Event('change', { bubbles: true }));
      }, selector, value);
    }
    async function fill(selector, value) {
      await visible(selector);
      await evaluate(s => { const el = document.querySelector(s); el.focus(); el.select(); }, selector);
      await cdp('Input.insertText', { text: value });
    }
    function parseYaml(yaml) {
      return JSON.parse(execFileSync(python, ['-B', '-c',
        'from ruamel.yaml import YAML\nimport sys, json\nprint(json.dumps(YAML(typ="safe").load(sys.stdin)))'
      ], { input: yaml, encoding: 'utf8', windowsHide: true }));
    }
    await cdp('Runtime.enable');
    await cdp('Page.enable');
    await cdp('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
    await cdp('Page.navigate', { url });
    await visible('#steps .step');
    await require('./catalogs-browser')({click,choose,fill,visible,until,evaluate,cdp});
    await require('./draft-recovery-browser')({folder,project,click,fill,visible,until,evaluate,cdp});
    await require('./file-move-browser')({folder,project,click,fill,visible,until,evaluate,cdp});
    await require('./source-assist-browser')({folder,project,click,fill,visible,until,evaluate,cdp});
    await require('./run-comparison-browser')({folder,project,click,fill,choose,visible,until,evaluate,cdp});
    await require('./task-breakpoints-browser')({folder,project,click,fill,choose,visible,until,evaluate,cdp});
    await require('./environment-compare-browser')({folder,project,click,fill,choose,visible,until,evaluate,cdp});
    await require('./explorer-browser')({folder,project,click,fill,choose,visible,until,evaluate,cdp});
    await require('./review-workspace-browser')({click, fill, visible, until, evaluate, cdp});
    await require('./incoming-git-browser')({folder,project,click,fill,choose,visible,until,evaluate});
    await require('./failure-details-browser')({project,click,fill,visible,until,evaluate});
    await require('./run-source-browser')({project,click,visible,until,evaluate});
    await require('./ini-edit-browser')({folder,project,click,fill,choose,visible,until,evaluate,cdp});
    await require('./ini-inventory-browser')({project,click,visible,until,evaluate});
    await require('./awx-revisions-browser')({click,fill,visible,until,evaluate});
    await require('./source-search-browser')({project,click,fill,visible,until,evaluate,cdp});
    await require('./gitlab-approvals-browser')({click,fill,visible,until,evaluate});
    await require('./github-threads-browser')({click,fill,visible,until,evaluate});
    assert.equal(await evaluate(() => document.querySelector('#file').value), 'objects.yml');
    async function checkComponentGroups() {
      const expected = [
        ['check_point.mgmt', 'Check Point Management'], ['check_point.gaia', 'Check Point Gaia'],
        ['ssh', 'SSH & remote access'], ['ansible.builtin', 'ansible.builtin'],
        ['ansible.posix', 'ansible.posix'], ['studio', 'Custom scripts'], ['api', 'API'], ['local', 'Local']
      ];
      const groups = await evaluate(() => [...document.querySelectorAll('#modules details.group')].map(group =>
        [group.dataset.library, group.querySelector('summary').firstChild.textContent.trim()]));
      assert.deepEqual(groups.slice(0, expected.length), expected);
      assert.deepEqual(await evaluate(() => [...document.querySelector('#filter').options].slice(1, 9)
        .map(option => [option.value, option.text])), expected);
      assert.equal(await evaluate(() => document.querySelectorAll('#modules details[open]').length), 0);
      await click('#modules [data-library="studio"] summary');
      await visible('#modules [data-library="studio"] [data-module="studio.python"]');
      await visible('#modules [data-library="studio"] [data-module="studio.bash"]');
      assert.equal(await evaluate(() => document.querySelectorAll('#modules [data-library="studio"] .component').length), 2);
      await click('#modules [data-library="studio"] summary');
      await fill('#search', 'studio.rest');
      await visible('#modules details[open][data-library="api"] [data-module="studio.rest"]');
      await choose('#filter', 'ansible.posix');
      await visible('#modules details[open][data-library="ansible.posix"] [data-module="ansible.posix.authorized_key"]');
      await choose('#filter', '');
      assert.equal(await evaluate(() => document.querySelectorAll('#modules details[open]').length), 0);
    }
    await click('#tab-components');
    await checkComponentGroups();
    console.log('Passed component ordering, collapsed defaults, group toggles, search and filters.');
    await click('#add-library');
    await fill('#library-path', collection);
    await click('#import-library');
    await until(() => evaluate(() => !document.querySelector('#library-path')?.getClientRects().length), 'library import');
    await fill('#search', 'greeting');
    await click('[data-module="workshop.demo.greeting"]');
    await fill('[data-param="message"]', 'Hello: workshop');
    await fill('#task-name', 'Greet the class');
    await click('#steps .step + .step [data-action="up"]');
    const notes = 'First line\n\nLast line\n';
    await click('#play-settings');
    await click('#play-vars summary');
    assert.equal(await evaluate(() => document.querySelector('#play-values textarea').value), notes);
    await click('#update-play');
    await click('#preview');
    const workshop = await until(() => evaluate(() => {
      const yaml = document.querySelector('#yaml')?.textContent;
      return yaml?.includes('Hello: workshop') && yaml;
    }), 'YAML preview');
    assert.equal(parseYaml(workshop)[0].vars.workshop_notes, notes, 'Applying settings preserves blank and trailing lines');
    assert.equal(await fs.readFile(playbook, 'utf8'), original, 'Preview must not edit the file');
    await click('#close-preview');
    await saveAndWait();
    const saved = await until(async () => {
      const yaml = await fs.readFile(playbook, 'utf8');
      return yaml.includes('workshop.demo.greeting') && yaml;
    }, 'playbook saved');
    assert.match(saved, /Hello: workshop/);
    assert.equal(parseYaml(saved)[0].vars.workshop_notes, notes);
    assert.match(saved, /when: inventory_hostname == 'localhost'/);
    assert.match(saved, /Keep this message/);
    assert.match(saved, /Greet the class[\s\S]*Original task/);
    await evaluate(() => { window.beforeReload = true; });
    await cdp('Page.reload');
    await until(() => evaluate(() => !window.beforeReload && document.readyState === 'complete' &&
      document.querySelector('#steps .step')?.textContent.includes('Greet the class')), 'saved task reopened');
    assert.equal(await evaluate(() => document.querySelectorAll('#steps .step').length), 2);
    const requirements = path.join(project, 'collections', 'requirements.yml');
    assert.equal(existsSync(requirements), false, 'Importing a library must not declare it automatically');
    await click('#dependencies');
    const declare = '.dep-row input[type="checkbox"][aria-label="Declare workshop.demo"]';
    await visible(declare);
    assert.match(await evaluate(s => document.querySelector(s).closest('.dep-row').textContent, declare),
      /Used in this playbook/);
    await click(declare);
    await fill('.dep-row input[aria-label="workshop.demo version"]', '>=1.0.0');
    await click('#declare');
    await until(() => evaluate(() => !document.querySelector('#deps-dialog').open), 'dependency declaration');
    assert.deepEqual(parseYaml(await fs.readFile(requirements, 'utf8')), {
      collections: [{ name: 'workshop.demo', version: '>=1.0.0' }]
    });
    await click('#dependencies');
    await until(() => evaluate(() => [...document.querySelectorAll('.dep-row')].some(row =>
      row.querySelector('strong')?.textContent === 'workshop.demo' &&
      row.textContent.includes('Declared >=1.0.0') && !row.querySelector('input[type="checkbox"]'))),
      'declared library listed without a duplicate checkbox');
    await click('#deps-dialog [data-close]');
    console.log('Passed session checks and project dependency declaration.');

    async function previewTasks() {
      await click('#preview');
      await visible('#yaml-dialog[open] #yaml');
      const [play] = parseYaml(await evaluate(() => document.querySelector('#yaml').textContent));
      await click('#close-preview');
      return play.tasks;
    }
    async function checkScriptTarget(expected) {
      await visible('#script-target');
      assert.equal(await evaluate(() => document.querySelector('#script-target').value), expected);
    }

    // Create a second playbook using only the stock script components. Parse the
    // generated YAML without executing it, then edit the saved tasks through the UI.
    const pythonBody = 'name = "workshop"\nprint("Hello:", name)';
    const bashBody = 'set -eu\necho "Hello from Bash"';
    const scripts = path.join(project, 'scripts.yml');
    await click('#new');
    await fill('#filename', 'scripts.yml');
    await fill('#new-title', 'Run workshop scripts');
    await fill('#new-hosts', 'linux_hosts');
    assert.equal(await evaluate(() => document.querySelector('#new-connection').value), 'ssh');
    await click('#create');
    await until(() => evaluate(() => !document.querySelector('#new-dialog').open), 'new SSH playbook');
    await choose('#filter', 'studio');
    await click('[data-module="studio.python"]');
    await fill('#script-body', pythonBody);
    await checkScriptTarget('hosts');
    await choose('#script-target', 'controller');
    assert.equal((await previewTasks())[0].delegate_to, 'localhost');
    await choose('#script-target', 'hosts');
    await click('[data-module="studio.bash"]');
    await until(() => evaluate(value => document.querySelector('#script-body')?.value !== value, pythonBody), 'Bash task');
    await fill('#script-body', bashBody);
    await checkScriptTarget('hosts');
    await click('#preview');
    const preview = await until(() => evaluate(() => {
      const yaml = document.querySelector('#yaml')?.textContent;
      return yaml?.includes('Hello from Bash') && yaml;
    }), 'script preview');
    const [play] = parseYaml(preview);
    assert.equal(play.name, 'Run workshop scripts');
    assert.equal(play.hosts, 'linux_hosts');
    assert.equal(play.connection, 'ssh');
    assert.equal(play.tasks.length, 2);
    for (const task of play.tasks) assert.ok(!('delegate_to' in task), 'SSH scripts run on the play hosts');
    const command = play.tasks[0]['ansible.builtin.command'];
    assert.deepEqual(command.argv, ['python3', '-']);
    assert.equal(command.stdin.trimEnd(), pythonBody);
    const shell = play.tasks[1]['ansible.builtin.shell'];
    assert.equal(shell.executable, '/bin/bash');
    assert.equal(shell.cmd.trimEnd(), bashBody);
    await click('#close-preview');
    await saveAndWait();
    await until(async () => existsSync(scripts) && (await fs.readFile(scripts, 'utf8')).trim() === preview.trim(),
      'saved script playbook matches preview');
    assert.equal(await fs.readFile(playbook, 'utf8'), saved, 'Creating a new playbook must preserve the existing one');
    await evaluate(() => { window.beforeReload = true; });
    await cdp('Page.reload');
    await until(() => evaluate(() => !window.beforeReload && document.querySelector('#steps .step') &&
      [...document.querySelector('#file').options].some(o => o.value === 'scripts.yml')), 'saved file list');
    await choose('#file', 'scripts.yml');
    await until(() => evaluate(() => document.querySelector('#hosts')?.textContent.includes('linux_hosts')), 'reopened SSH play');
    await click('#steps .step');
    await until(() => evaluate(value => document.querySelector('#script-body')?.value.trimEnd() === value, pythonBody), 'reopened Python code');
    await click('#steps .step + .step');
    await until(() => evaluate(value => document.querySelector('#script-body')?.value.trimEnd() === value, bashBody), 'reopened Bash code');
    console.log('Passed library import, task editing, reordering, preview, save, reopen, SSH, Python and Bash.');

    async function checkScriptSettings() {
      const filename = 'scripts-httpapi.yml';
      const once = () => evaluate(() => document.querySelector('#script-once').checked);
      const register = () => evaluate(() => document.querySelector('#extras-register').value);
      await click('#new');
      await fill('#filename', filename);
      await fill('#new-title', 'Scripts for the management API');
      await fill('#new-hosts', 'checkpoint_mgmt');
      await choose('#new-connection', 'checkpoint');
      await click('#create');
      await choose('#filter', 'studio');
      await click('[data-module="studio.python"]');
      await fill('#script-body', pythonBody);
      await checkScriptTarget('controller');
      assert.deepEqual(await evaluate(() => [...document.querySelector('#script-target').options]
        .map(option => option.value).sort()), ['controller', 'delegate', 'hosts']);
      if (!(await once())) await click('#script-once');
      await fill('#extras-register', 'python_result');

      await click('[data-module="studio.bash"]');
      await fill('#script-body', bashBody);
      await checkScriptTarget('controller');
      await fill('#extras-register', 'bash_result');
      if (!(await once())) await click('#script-once');
      const controllers = await previewTasks();
      assert.equal(controllers.length, 2);
      for (const task of controllers) {
        assert.equal(task.delegate_to, 'localhost');
        assert.equal(task.run_once, true);
      }
      await click('#script-once');
      await choose('#script-target', 'hosts');
      const [pythonTask, bashTask] = await previewTasks();
      assert.equal(pythonTask.delegate_to, 'localhost');
      assert.ok(!('delegate_to' in bashTask), 'Switching to hosts removes delegation');
      assert.equal(bashTask.run_once ?? false, false);

      await choose('#script-target', 'delegate');
      await fill('#extras-delegate_to', 'script_runner');
      const expected = await previewTasks();
      assert.equal(expected[0]['ansible.builtin.command'].stdin.trimEnd(), pythonBody);
      assert.equal(expected[0].register, 'python_result');
      assert.equal(expected[0].run_once, true);
      assert.equal(expected[1]['ansible.builtin.shell'].cmd.trimEnd(), bashBody);
      assert.equal(expected[1].register, 'bash_result');
      assert.equal(expected[1].delegate_to, 'script_runner');
      await saveAndWait();
      const [savedPlay] = parseYaml(await fs.readFile(path.join(project, filename), 'utf8'));
      assert.equal(savedPlay.connection, 'httpapi');
      assert.deepEqual(savedPlay.tasks, expected);

      await choose('#file', 'scripts.yml');
      await until(() => evaluate(() => document.querySelector('#hosts')?.textContent.includes('linux_hosts')),
        'switched back to the SSH play');
      await choose('#file', filename);
      await until(() => evaluate(() => document.querySelector('#extras-register')?.value === 'python_result'),
        'reopened HTTP API scripts');
      await checkScriptTarget('controller');
      assert.equal(await once(), true);
      await click('#steps .step + .step');
      await checkScriptTarget('delegate');
      assert.equal(await evaluate(() => document.querySelector('#extras-delegate_to').value), 'script_runner');
      assert.equal(await register(), 'bash_result');
      assert.equal(await once(), false);
    }
    await checkScriptSettings();
    console.log('Passed script targets, run_once, register, saved YAML and reopening delegated scripts.');

    async function checkRestTask() {
      const filename = 'rest-workshop.yml';
      const url = 'https://api.example.test/v1/widgets';
      const body = { name: 'Workshop widget', enabled: true, count: 2 };
      const revealSettings = () => evaluate(() => {
        for (const section of document.querySelectorAll('#settings details')) section.open = true;
      });
      const value = selector => evaluate(s => document.querySelector(s).value, selector);
      const validates = () => evaluate(() => document.querySelector('#args-validate_certs').checked);
      await click('#new');
      await fill('#filename', filename);
      await fill('#new-title', 'Workshop REST requests');
      await fill('#new-hosts', 'checkpoint_mgmt');
      await choose('#new-connection', 'checkpoint');
      await click('#create');
      await choose('#filter', 'api');
      await click('[data-module="studio.rest"]');
      await visible('#rest-protocol');
      await revealSettings();
      assert.equal(await value('select#args-method'), 'GET');
      assert.equal(await value('select#rest-protocol'), 'https');
      assert.equal(await validates(), true);
      await fill('#args-url', url);
      await choose('#rest-protocol', 'http');
      assert.equal((await previewTasks())[0]['ansible.builtin.uri'].url, url.replace('https:', 'http:'));
      await choose('#rest-protocol', 'https');
      await choose('#args-method', 'POST');
      await revealSettings();
      await click('#args-validate_certs');
      await choose('#args-body_format', 'json');
      await revealSettings();
      await fill('#args-body', JSON.stringify(body));
      await fill('#args-status_code', '200, 201');
      await fill('#extras-register', 'created_widget');
      await choose('#rest-auth', 'bearer');
      await revealSettings();
      await fill('#args-bearer', 'workshop_api_token');
      await click('#rest-add-header');
      await fill('input[aria-label="Header name 1"]', 'X-Workshop');
      await fill('#args-header-0', 'widgets');

      await choose('#filter', 'ansible.builtin');
      await click('[data-module="ansible.builtin.debug"]');
      await click('button[data-pick-for="args-msg"]');
      await fill('#var-search', 'created_widget.status');
      await click('#variable-list button[data-variable="created_widget.status"][data-scope="registered"]');
      await click('[data-module="ansible.builtin.debug"]');
      await fill('#task-name', 'Read first widget name');
      await click('button[data-pick-for="args-msg"]');
      await fill('#var-search', 'created_widget.json');
      await click('button[data-json-field="created_widget.json"]');
      await fill('#var-json-key', 'items[0].name');
      await click('#var-json-path button[type="submit"]');

      await choose('#filter', 'api');
      await click('[data-module="studio.rest"]');
      await visible('#rest-protocol');
      await fill('#args-url', 'https://api.example.test/v1/details');
      await choose('#args-method', 'custom');
      await visible('#args-custom-method');
      await fill('#args-custom-method', 'PROPFIND');
      await revealSettings();
      await click('#rest-add-header');
      await fill('input[aria-label="Header name 1"]', 'X-chkp-sid');
      await click('button[data-pick-for="args-header-0"]');
      await fill('#var-search', 'created_widget.json');
      await click('button[data-json-field="created_widget.json"]');
      await fill('#var-json-key', 'sid');
      await click('#var-json-path button[type="submit"]');
      const tasks = await previewTasks();
      assert.equal(tasks.length, 4);
      const [request, debug, widget, followUp] = tasks;
      assert.equal(followUp['ansible.builtin.uri'].method, 'PROPFIND');
      assert.equal(followUp['ansible.builtin.uri'].headers['X-chkp-sid'], '{{ created_widget.json.sid }}');
      assert.equal(followUp.register, 'api_response');
      assert.equal(followUp.no_log, true);
      const uri = request['ansible.builtin.uri'];
      assert.equal(uri.url, url);
      assert.equal(uri.method, 'POST');
      assert.equal(uri.validate_certs, false);
      assert.equal(uri.body_format, 'json');
      assert.deepEqual(uri.body, body);
      assert.deepEqual(uri.status_code, [200, 201]);
      assert.equal(uri.return_content, true);
      assert.equal(request.delegate_to, 'localhost');
      assert.equal(request.register, 'created_widget');
      assert.equal(request.no_log, true);
      assert.equal(uri.headers.Authorization, 'Bearer {{ workshop_api_token }}');
      assert.equal(uri.headers['X-Workshop'], 'widgets');
      assert.equal(debug['ansible.builtin.debug'].msg, '{{ created_widget.status }}');
      assert.equal(widget['ansible.builtin.debug'].msg, "{{ created_widget.json['items'][0].name }}");
      await saveAndWait();
      const [savedPlay] = parseYaml(await fs.readFile(path.join(project, filename), 'utf8'));
      assert.equal(savedPlay.connection, 'httpapi');
      assert.deepEqual(savedPlay.tasks, tasks);

      await choose('#file', 'scripts.yml');
      await until(() => evaluate(() => document.querySelector('#hosts')?.textContent.includes('linux_hosts')),
        'switched away from the REST play');
      await choose('#file', filename);
      await visible('#rest-protocol');
      await revealSettings();
      assert.equal(await value('#rest-protocol'), 'https');
      assert.equal(await value('#args-method'), 'POST');
      assert.equal(await validates(), false);
      assert.equal(await value('#extras-register'), 'created_widget');
      assert.equal(await value('#rest-auth'), 'bearer');
      assert.equal(await value('#args-bearer'), 'workshop_api_token');
      assert.equal(await value('#args-header-0'), 'widgets');
      assert.deepEqual(await previewTasks(), tasks, 'Reopening preserves request settings and response references');
    }
    await checkRestTask();
    console.log('Passed REST request settings, registered response selection and saved YAML round-trip.');

    async function checkConditionalLoops() {
      const filename = 'workshop-loops.yml';
      const devices = ['gateway-a', 'skip', 'gateway-b'];
      const condition = "device != 'skip'";
      const debug = 'ansible.builtin.debug';
      async function applyLoop(group) {
        await click('#loop');
        await visible('#loop-dialog[open]');
        if (group) {
          await choose('#loop-first', '0');
          await choose('#loop-last', '1');
        }
        await choose('#loop-source', 'list');
        await fill('#loop-values', JSON.stringify(devices));
        await fill('#loop-alias', 'device');
        await fill('#loop-when', condition);
        await click('#loop-apply');
        await until(() => evaluate(() => !document.querySelector('#loop-dialog').open), 'loop applied');
      }
      function checkKeywords(task) {
        assert.deepEqual(task.loop, devices);
        assert.equal(task.loop_control.loop_var, 'device');
        assert.equal(task.when, condition);
      }
      await click('#new');
      await fill('#filename', filename);
      await fill('#new-title', 'Process each gateway');
      await fill('#new-hosts', 'localhost');
      await choose('#new-connection', 'local');
      await click('#create');
      await choose('#filter', 'ansible.builtin');
      for (const message of ['Begin', 'Finish']) {
        await click('[data-module="ansible.builtin.debug"]');
        await fill('#task-name', message);
        await fill('#args-msg', message);
      }

      // The selected task alone should receive ordinary loop keywords.
      await applyLoop(false);
      const single = await previewTasks();
      assert.equal(single.length, 2);
      assert.equal(single[0].loop, undefined);
      assert.equal(single[1][debug].msg, 'Finish');
      checkKeywords(single[1]);
      await click('#loop');
      await click('#loop-remove');
      const tasks = await previewTasks();
      assert.equal(tasks[1].loop, undefined);
      assert.equal(tasks[1].loop_control, undefined);
      assert.equal(tasks[1].when, condition, 'Removing a loop must not silently drop a condition');
      await click('button[aria-label="Remove when"]');
      delete tasks[1].when;

      // Link a play variable, then immediately choose a nested field for the condition.
      await click('#play-settings');
      await click('#play-vars summary');
      await click('#add-var');
      await fill('#play-values [aria-label="Variable name"]', 'gateways');
      await fill('#play-values [aria-label="Variable value"]', JSON.stringify([{name:'branch', enabled:true}]));
      await click('#update-play');
      await click('#loop');
      await choose('#loop-first', '0');
      await choose('#loop-last', '1');
      await fill('#loop-alias', 'gateway');
      await click('button[data-pick-for="loop-variable"]');
      await fill('#var-search', 'gateways');
      await click('#variable-list button[data-variable="gateways"][data-scope="play"]');
      await click('button[data-pick-for="loop-when"]');
      await fill('#var-search', 'gateway.enabled');
      await click('#variable-list button[data-variable="gateway.enabled"][data-scope="loop"]');
      assert.equal(await evaluate(() => document.querySelector('#loop-when').value), 'gateway.enabled');
      await fill('#loop-when', 'gateway.enabled\ngateway.name is defined');
      await click('#loop-apply');
      const [linked] = await previewTasks();
      assert.equal(linked.loop, '{{ gateways }}');
      assert.deepEqual(linked.when, ['gateway.enabled','gateway.name is defined']);
      await click('#loop');
      await click('#loop-remove');
      assert.equal((await previewTasks()).length, 2);
      await click('#undo');
      await visible('#open-loop');
      await click('#redo');
      assert.equal((await previewTasks()).length, 2);

      // Each iteration of the include runs both tasks in order.
      await applyLoop(true);
      const grouped = await previewTasks();
      assert.equal(grouped.length, 1);
      const [include] = grouped;
      checkKeywords(include);
      const file = include['ansible.builtin.include_tasks'].file;
      assert.match(file, /^tasks\/studio-loop-[a-f0-9-]+\.yml$/i);
      const companion = path.join(project, file);
      await click('#preview');
      await visible('#yaml-dialog[open] #yaml-file');
      await choose('#yaml-file', file);
      assert.deepEqual(parseYaml(await evaluate(() => document.querySelector('#yaml').textContent)), tasks);
      await click('#close-preview');
      assert.equal(existsSync(companion), false, 'Preview must not create companion files');
      await saveAndWait();
      assert.deepEqual(parseYaml(await fs.readFile(path.join(project, filename), 'utf8'))[0].tasks, grouped);
      assert.deepEqual(parseYaml(await fs.readFile(companion, 'utf8')), tasks);

      await choose('#file', 'scripts.yml');
      await until(() => evaluate(() => document.querySelector('#hosts')?.textContent.includes('linux_hosts')),
        'switched away from the grouped loop');
      await choose('#file', filename);
      await visible('#open-loop');
      assert.deepEqual(await previewTasks(), grouped, 'Reopening preserves the group and its condition');
      await click('#open-loop');
      assert.deepEqual(await evaluate(() => [...document.querySelectorAll('#steps .task-label')].map(n => n.textContent)),
        ['Begin', 'Finish']);
      await click('#steps .step:first-child');
      await click('button[data-pick-for="args-msg"]');
      await fill('#var-search', 'device');
      await click('#variable-list button[data-variable="device"][data-scope="loop"]');
      assert.equal(await evaluate(() => document.querySelector('#args-msg').value), 'device');
      await click('#leave-loop');
      await saveAndWait();
      tasks[0][debug].msg = '{{ device }}';
      assert.deepEqual(parseYaml(await fs.readFile(companion, 'utf8')), tasks);
      assert.deepEqual(parseYaml(await fs.readFile(path.join(project, filename), 'utf8'))[0].tasks, grouped);
    }
    await checkConditionalLoops();
    console.log('Passed conditional loops for one task and saved multi-task groups, including the loop variable picker.');

    await require('./loop-visuals-browser')({click,fill,choose,visible,until,evaluate,saveAndWait,cdp});

    async function checkBundledModules() {
      const file = path.join(project, 'gateway.yml');
      await click('#new');
      await fill('#filename', 'gateway.yml');
      await fill('#new-title', 'Workshop inventory');
      await fill('#new-hosts', 'management');
      await click('#create');
      await until(() => evaluate(() => document.querySelector('#file').value === 'gateway.yml'), 'new gateway playbook');
      await choose('#filter', 'ssh');
      await visible('[data-module="ansible.posix.authorized_key"]');
      await drag('[data-module="ansible.builtin.known_hosts"]', '#scroll');
      await until(() => evaluate(() => document.querySelector('#steps .fqcn')?.textContent ===
        'ansible.builtin.known_hosts'), 'SSH task dropped on canvas');
      await click('#undo');
      await until(() => evaluate(() => !document.querySelector('#steps .step')), 'undo SSH task');

      await click('#play-settings');
      await choose('#play-connection', 'httpapi');
      await click('#update-play');
      await choose('#filter', 'check_point.mgmt');
      await click('[data-module="check_point.mgmt.cp_mgmt_host"]');
      await fill('#args-name[data-param="name"]', 'workshop-gateway');
      await choose('select[aria-label="Add parameter"]', 'ipv4_address');
      await fill('[data-param="ipv4_address"]', '192.0.2.10');
      await click('#preview');
      const yaml = await until(() => evaluate(() => {
        const text = document.querySelector('#yaml')?.textContent;
        return text?.includes('workshop-gateway') && text;
      }), 'Check Point preview');
      const [play] = parseYaml(yaml);
      assert.equal(play.connection, 'httpapi');
      assert.equal(play.hosts, 'management');
      assert.equal(play.tasks.length, 1);
      const host = play.tasks[0]['check_point.mgmt.cp_mgmt_host'];
      assert.equal(host.name, 'workshop-gateway');
      assert.equal(host.ipv4_address, '192.0.2.10');
      await click('#close-preview');
      await saveAndWait();
      await until(async () => existsSync(file) && (await fs.readFile(file, 'utf8')).trim() === yaml.trim(),
        'saved Check Point playbook matches preview');
    }
    await checkBundledModules();
    console.log('Passed SSH filtering, native drag and drop, undo, HTTP API settings and Check Point host editing.');

    async function checkInspectionRule() {
      const filename = 'inspection.yml';
      const file = path.join(project, filename);
      const module = 'check_point.mgmt.cp_mgmt_https_rule';
      const rule = {
        name: 'Inspect workshop traffic', source: ['Branch A', 'Branch B'],
        destination: ['Workshop site'], action: 'Inspect', track: 'Log'
      };
      await click('#new');
      await fill('#filename', filename);
      await fill('#new-title', 'Workshop HTTPS');
      await fill('#new-hosts', 'management');
      await choose('#new-connection', 'checkpoint');
      await click('#create');
      await click('#insert');
      await fill('#insert-search', 'cp_mgmt_https_rule');
      const result = '#insert-list [data-insert-module="' + module + '"]';
      await visible(result);
      assert.equal(await evaluate(s => document.querySelector(s + ' code.fqcn').textContent, result), module);
      await click(result);
      for (const [key, value] of Object.entries(rule)) {
        const selector = (Array.isArray(value) ? 'textarea' : 'input') + '[data-param="' + key + '"]';
        await fill(selector, Array.isArray(value) ? value.join('\n') : value);
      }
      async function previewRule() {
        await click('#preview');
        await visible('#yaml-dialog[open] #yaml');
        const text = await evaluate(() => document.querySelector('#yaml').textContent);
        await click('#close-preview');
        return text;
      }
      const expression = '{{ workshop_site }}';
      const wholeList = '#args-source ~ .whole-list input';
      await fill('#args-source', expression);
      await visible(wholeList);
      assert.equal(await evaluate(s => document.querySelector(s).checked, wholeList), false);
      assert.deepEqual(parseYaml(await previewRule())[0].tasks[0][module].source, [expression]);
      await click(wholeList);
      assert.equal(parseYaml(await previewRule())[0].tasks[0][module].source, expression);
      await click(wholeList);
      await fill('#args-source', rule.source.join('\n'));
      const yaml = await previewRule();
      const [play] = parseYaml(yaml);
      assert.equal(play.connection, 'httpapi');
      assert.equal(play.vars.ansible_network_os, 'check_point.mgmt.checkpoint');
      assert.equal(play.tasks.length, 1);
      assert.deepEqual(play.tasks[0][module], rule);
      await saveAndWait();
      await until(async () => existsSync(file) && (await fs.readFile(file, 'utf8')).trim() === yaml.trim(),
        'saved HTTPS rule matches preview');

      await evaluate(() => { window.beforeReload = true; });
      await cdp('Page.reload');
      await until(() => evaluate(name => !window.beforeReload && document.querySelector('#steps .step') &&
        [...document.querySelector('#file').options].some(o => o.value === name), filename), 'saved inspection file list');
      await choose('#file', filename);
      await until(() => evaluate(name => document.querySelector('#steps .fqcn')?.textContent === name &&
        !!document.querySelector('#args-track'), module), 'reopened inspection rule');
      for (const [key, value] of Object.entries(rule)) {
        assert.equal(await evaluate(k => document.querySelector('#args-' + k).value, key),
          Array.isArray(value) ? value.join('\n') : value);
      }
    }
    await checkInspectionRule();
    console.log('Passed multiline variables, Check Point preset, insert search and HTTPS lists with Jinja expressions.');

    async function checkGaiaCollection() {
      const module = 'check_point.gaia.cp_gaia_hostname';
      await click('#new');
      await fill('#filename', 'workshop-gaia.yml');
      await fill('#new-title', 'Workshop Gaia');
      await fill('#new-hosts', 'gaia_gateways');
      await choose('#new-connection', 'gaia');
      await click('#create');
      await choose('#filter', 'check_point.gaia');
      await click('[data-module="' + module + '"]');
      await fill('#args-name[data-param="name"]', 'workshop-gaia');
      assert.equal(await evaluate(() => document.querySelector('#steps .fqcn').textContent), module);
      await click('#preview');
      await visible('#yaml-dialog[open] #yaml');
      const [play] = parseYaml(await evaluate(() => document.querySelector('#yaml').textContent));
      assert.equal(play.hosts, 'gaia_gateways');
      assert.equal(play.connection, 'httpapi');
      assert.equal(play.vars.ansible_network_os, 'check_point.gaia.checkpoint');
      assert.equal(play.vars.ansible_httpapi_use_ssl, true);
      assert.equal(play.vars.ansible_httpapi_validate_certs, true);
      assert.equal(play.tasks.length, 1);
      assert.equal(play.tasks[0][module].name, 'workshop-gaia');
      await click('#close-preview');
      await click('#dependencies');
      const declareGaia = '.dep-row input[aria-label="Declare check_point.gaia"]';
      await visible(declareGaia);
      assert.match(await evaluate(s => document.querySelector(s).closest('.dep-row').textContent, declareGaia),
        /Used in this playbook/);
      await click('#deps-dialog [data-close]');
      await saveAndWait();
    }
    await checkGaiaCollection();
    console.log('Passed default Gaia collection, HTTP API preset, hostname task and dependency tracking.');

    async function checkBinding(id, ...expected) {
      const selector = '[data-binding-for="' + id + '"]';
      await until(() => evaluate((s, parts) => {
        const node = document.querySelector(s);
        return node?.getClientRects().length && parts.every(part => node.textContent.includes(part));
      }, selector, expected), id + ' preview: ' + expected.join(', '));
    }

    async function checkVariablePicker() {
      const file = 'variable-picker.yml';
      const originalSource = await fs.readFile(path.join(project, file), 'utf8');
      await choose('#file', file);
      await until(() => evaluate(() => document.querySelector('#args-ip_address')?.value ===
        'isp.interfaces[0].subnet4' && !document.querySelector('header').inert), 'looping host task');
      const sharedFile = 'group_vars/all/vars.yml';
      await checkBinding('args-ip_address', '192.0.2.51', 'Loop', 'vars/objects.yml');
      await checkBinding('args-comments', 'Berlin', 'Overall', sharedFile);
      await checkBinding('extras-changed_when', 'false', sharedFile);
      await checkBinding('extras-failed_when', 'check at runtime', 'Registered', 'Read site', file);
      await click('button[data-pick-for="args-ip_address"]');
      await visible('#variables-dialog[open] #var-search');

      async function checkRow(name, scope, source, value, status = 'set') {
        await choose('#var-scope', scope);
        await fill('#var-search', name);
        const selector = '#variable-list button[data-variable="' + name + '"][data-scope="' + scope + '"]';
        await visible(selector);
        const entry = await evaluate(s => {
          const row = document.querySelector(s);
          return {
            name: row.querySelector('.var-name').textContent.trim(),
            value: row.querySelector('.var-value').textContent,
            scope: row.querySelector('.var-scope').textContent,
            source: row.querySelector('.var-source').textContent,
            status: row.dataset.status
          };
        }, selector);
        assert.equal(entry.name, name, 'The picker shows the variable path without Jinja delimiters');
        assert.equal(entry.status, status, name);
        assert.ok(entry.scope.toLowerCase().includes(scope), 'Visible scope for ' + name);
        assert.ok(entry.source.includes(source), 'Visible definition file for ' + name);
        if (value !== null) assert.ok(entry.value.includes(value), 'Visible value for ' + name);
        return selector;
      }
      await checkRow('workshop_site', 'overall', sharedFile, 'Berlin');
      await checkRow('workshop_optional', 'overall', sharedFile, null, 'empty');
      await checkRow('workshop_offset', 'overall', sharedFile, '0');
      await checkRow('workshop_disabled', 'overall', sharedFile, 'false');
      await checkRow('n.net_branch1_v4_AI', 'overall', sharedFile, 'Branch network');
      await checkRow('node_location', 'host', 'host_vars/CMA.yml', 'West');
      await checkRow('service_tier', 'group', 'group_vars/checkpoint_mgmt.yml', 'Staging');
      await checkRow('checkpoint_cloud_mgmt_id', 'host', 'inventories/lab.yml', 'workshop');
      await checkRow('isp.name', 'loop', 'vars/objects.yml', 'First ISP');
      const selectedRow = await checkRow('isp.interfaces[1].subnet4', 'loop', 'vars/objects.yml', '192.0.2.52');
      await click(selectedRow);
      await until(() => evaluate(() => !document.querySelector('#variables-dialog').open), 'picker closed');
      assert.equal(await evaluate(() => document.querySelector('#args-ip_address').value), 'isp.interfaces[1].subnet4',
        'The field shows the chosen path without Jinja delimiters');
      await checkBinding('args-ip_address', '192.0.2.52', 'vars/objects.yml');
      await click('button[data-pick-for="args-name"]');
      await click(await checkRow('node_location', 'host', 'host_vars/CMA.yml', 'West'));
      await choose('select[aria-label="Add task keyword"]', 'when');
      await click('button[data-pick-for="extras-when"]');
      await click(await checkRow('workshop_disabled', 'overall', sharedFile, 'false'));
      assert.equal(await evaluate(() => document.querySelector('#extras-when').value), 'workshop_disabled');
      await checkBinding('extras-when', 'false', sharedFile);
      await click('#preview');
      await visible('#yaml-dialog[open] #yaml');
      const [play] = parseYaml(await evaluate(() => document.querySelector('#yaml').textContent));
      const [task] = play.tasks;
      assert.equal(task['check_point.mgmt.cp_mgmt_host'].ip_address, '{{ isp.interfaces[1].subnet4 }}');
      assert.equal(task['check_point.mgmt.cp_mgmt_host'].name, '{{ node_location | upper }}',
        'Changing the reference must preserve its filter');
      assert.equal(task.when, 'workshop_disabled', 'Conditions use bare expressions');
      assert.equal(task.loop, '{{ checkpoint_isp_hosts }}');
      assert.equal(task.loop_control.loop_var, 'isp');
      await click('#close-preview');
      // Undo the condition, keyword, filtered name and IP address changes.
      for (let i = 0; i < 4; i++) await click('#undo');
      await visible('#args-ip_address');
      assert.equal(await evaluate(() => document.querySelector('#args-ip_address').value),
        'isp.interfaces[0].subnet4');

      async function editDefinition(field, name, value, action = '#var-apply') {
        const originalBinding = await evaluate(id => document.getElementById(id).value, field);
        await click('button[data-pick-for="' + field + '"]');
        await fill('#var-search', name);
        await click('button[data-edit-variable="' + name + '"]');
        await choose('#var-edit-type', 'string');
        await fill('#var-edit-value', value);
        await click(action);
        await until(() => evaluate(() => document.querySelector('#variables-dialog').open &&
          !document.querySelector('#var-edit-value')?.getClientRects().length), 'applied edit to ' + name);
        await click('#variables-dialog [data-close]');
        assert.equal(await evaluate(id => document.getElementById(id).value, field), originalBinding,
          'An edit changes the definition and keeps the bound field');
      }
      async function previewLayer() {
        await click('#preview');
        await visible('#yaml-dialog[open] #yaml');
        const [play] = parseYaml(await evaluate(() => document.querySelector('#yaml').textContent));
        await click('#close-preview');
        assert.equal(play.tasks[0]['check_point.mgmt.cp_mgmt_host'].color, '{{ standard_https_layer }}');
        return play.vars.standard_https_layer;
      }
      await editDefinition('args-color', 'standard_https_layer', 'blue');
      await checkBinding('args-color', 'blue', file);
      assert.equal(await previewLayer(), 'blue');
      await click('#undo');
      await visible('#args-color');
      assert.equal(await previewLayer(), "{{ site_result.ansible_facts.package['name'] }}");

      // Saving a host variable from another field's picker must not select it for that field.
      await editDefinition('args-ip_address', 'node_location', 'East', '#var-save-file');
      assert.deepEqual(parseYaml(await fs.readFile(path.join(project, 'host_vars', 'CMA.yml'), 'utf8')),
        { node_location: 'East' });
      await checkBinding('args-ip_address', '192.0.2.51', 'Loop', 'vars/objects.yml');

      const sharedSource = await fs.readFile(path.join(project, sharedFile), 'utf8');
      await editDefinition('args-comments', 'workshop_site', 'Munich');
      await checkBinding('args-comments', 'Munich', sharedFile, 'Draft');
      await click('#nav-variables');
      await visible('#data-file');
      if (await evaluate(() => document.querySelector('#data-file').value) !== sharedFile) {
        await choose('#data-file', sharedFile);
      }
      await click('[data-record="workshop_site"]');
      assert.equal(await evaluate(() => document.querySelector('#root-value').value), 'Munich');
      await click('#data-undo');
      await click('#nav-playbooks');
      await checkBinding('args-comments', 'Berlin', sharedFile);
      assert.equal(await fs.readFile(path.join(project, sharedFile), 'utf8'), sharedSource);
      assert.equal(await fs.readFile(path.join(project, file), 'utf8'), originalSource);
      console.log('Passed plain variable names, scopes, previews, Jinja output, inline definition edits and undo.');
    }
    await checkVariablePicker();

    async function checkProjectData() {
      const sharedFile = 'group_vars/all/vars.yml';
      const objectsFile = 'vars/objects.yml';
      const inventoryFile = 'inventories/lab.yml';
      const readText = file => fs.readFile(path.join(project, file), 'utf8');
      const readYaml = async file => parseYaml(await readText(file));
      const field = key => 'input[data-key="' + key + '"]';
      const record = key => '[data-record="' + key + '"]';

      async function openRecord(view, file, key) {
        await click('#nav-' + view);
        await until(() => evaluate(filename => {
          const menu = document.querySelector('#data-file');
          return menu && !menu.disabled && !menu.closest('[inert]') &&
            [...menu.options].some(o => o.value === filename);
        }, file), file + ' in the file selector');
        if (await evaluate(() => document.querySelector('#data-file').value) !== file) {
          await choose('#data-file', file);
        }
        await click(record(key));
      }
      async function checkValue(selector, expected) {
        await visible(selector);
        assert.equal(await evaluate(s => document.querySelector(s).value, selector), expected, selector);
      }
      async function addRecord(name, address, parent) {
        await click('#record-add');
        await fill('#record-name', name);
        if (address) await fill('#record-address', address);
        if (parent) await choose('#record-parent', parent);
        await click('#record-apply');
        await until(() => evaluate(() => !document.querySelector('#record-dialog').open), 'created ' + name);
        await click(record(name));
      }

      const shared = await readYaml(sharedFile);
      const objects = await readYaml(objectsFile);
      await openRecord('variables', sharedFile, 'resource_name_map');
      shared.resource_name_map.testDomain_object1 = 'Updated workshop domain';
      await fill(field('testDomain_object1'), shared.resource_name_map.testDomain_object1);
      await click(record('workshop_site'));
      shared.workshop_site = 'Frankfurt';
      await fill('#root-value', shared.workshop_site);
      await click('#data-undo');
      await checkValue('#root-value', 'Berlin');
      await click('#data-redo');
      await checkValue('#root-value', shared.workshop_site);
      await click('#nav-playbooks');
      await checkBinding('args-comments', shared.workshop_site, sharedFile, 'Draft');
      await openRecord('variables', sharedFile, 'workshop_site');
      await checkValue('#root-value', shared.workshop_site);
      await click('#preview');
      const yaml = await until(() => evaluate(() => {
        const text = document.querySelector('#yaml')?.textContent;
        return text?.includes('Frankfurt') && text;
      }), 'variable preview');
      assert.deepEqual(parseYaml(yaml), shared);
      assert.equal((await readYaml(sharedFile)).workshop_site, 'Berlin', 'Preview must not write variables');
      await click('#close-preview');
      await saveAndWait();
      assert.deepEqual(await readYaml(sharedFile), shared);
      assert.match(await readText(sharedFile), /# Shared workshop settings/);

      await openRecord('variables', objectsFile, 'checkpoint_host_objects');
      await click('[data-open="0"]');
      objects.checkpoint_host_objects[0].ipv4_address = '192.0.2.45';
      await fill(field('ipv4_address'), objects.checkpoint_host_objects[0].ipv4_address);
      await saveAndWait();
      assert.deepEqual(await readYaml(objectsFile), objects);
      assert.equal(await readText('objects.yml'), saved, 'The same filename in vars must not overwrite the playbook');

      await openRecord('groups', inventoryFile, 'checkpoint_mgmt');
      const member = host => 'input[data-member="' + host + '"]';
      const group = name => 'input[data-group="' + name + '"]';
      const checked = selector => evaluate(s => !!document.querySelector(s)?.checked, selector);
      await visible(member('CMA'));
      assert.ok(await checked(member('CMA')), 'Recognize a null host reference in the group');
      await addRecord('branch_servers');
      await click(member('MDS'));
      await saveAndWait();
      const inventory = await readYaml(inventoryFile);
      assert.ok(Object.hasOwn(inventory.all.children.branch_servers.hosts, 'MDS'));

      await openRecord('hosts', inventoryFile, 'CMA');
      await checkValue(field('ansible_host'), '192.0.2.31');
      await fill(field('ansible_host'), '192.0.2.33');
      await addRecord('branch_gateway', '192.0.2.41', 'branch_servers');
      assert.ok(await checked(group('branch_servers')));
      await click(group('checkpoint_mgmt'));
      await saveAndWait();
      const updated = (await readYaml(inventoryFile)).all;
      assert.deepEqual(updated.hosts.CMA, { ansible_host: '192.0.2.33', checkpoint_cloud_mgmt_id: 'workshop' });
      assert.equal(updated.hosts.MDS.ansible_host, '192.0.2.32');
      assert.equal(updated.children.branch_servers.hosts.branch_gateway.ansible_host, '192.0.2.41');
      assert.deepEqual(Object.keys(updated.children.branch_servers.hosts).sort(), ['MDS', 'branch_gateway']);
      assert.deepEqual(Object.keys(updated.children.checkpoint_mgmt.hosts).sort(), ['CMA', 'branch_gateway']);

      const hostFile = 'host_vars/branch_gateway.yml';
      await click('#nav-variables');
      await click('#new-data');
      await fill('#data-filename', hostFile);
      await click('#data-create');
      await until(() => evaluate(filename => !document.querySelector('#data-file-dialog').open &&
        document.querySelector('#data-file').value === filename, hostFile), 'opened new host variables file');
      await click('#record-add');
      await fill('#manager-name', 'ansible_port');
      await choose('#manager-type', 'number');
      await fill('#manager-value', '2222');
      await click('#manager-apply:not(:disabled)');
      await visible(record('ansible_port'));
      assert.equal(existsSync(path.join(project, hostFile)), false, 'A draft does not create its file');
      await saveAndWait();
      assert.deepEqual(await readYaml(hostFile), { ansible_port: 2222 });

      await evaluate(() => { window.beforeReload = true; });
      await cdp('Page.reload');
      await until(() => evaluate(() => !window.beforeReload && document.readyState === 'complete' &&
        document.querySelector('#nav-variables') && !document.querySelector('header').inert), 'data workspace reloaded');
      await openRecord('variables', sharedFile, 'resource_name_map');
      await checkValue(field('testDomain_object1'), shared.resource_name_map.testDomain_object1);
      await openRecord('variables', objectsFile, 'checkpoint_host_objects');
      await click('[data-open="0"]');
      await checkValue(field('ipv4_address'), objects.checkpoint_host_objects[0].ipv4_address);
      await openRecord('variables', hostFile, 'ansible_port');
      await checkValue('#root-value', '2222');
      await openRecord('hosts', inventoryFile, 'branch_gateway');
      await checkValue(field('ansible_host'), '192.0.2.41');
      assert.ok(await checked(group('branch_servers')) && await checked(group('checkpoint_mgmt')));
      await openRecord('groups', inventoryFile, 'branch_servers');
      const currentPath = await evaluate(() => document.querySelector('#file').value);
      const originalPlay = await readText(currentPath);
      await click('#play-link');
      await checkValue('#play-dialog[open] #play-hosts', 'branch_servers');
      await until(() => evaluate(() => {
        const values = [...document.querySelectorAll('#inventory-targets option')].map(o => o.value);
        return ['branch_servers', 'branch_gateway', 'checkpoint_mgmt', 'CMA'].every(name => values.includes(name));
      }), 'saved hosts and groups in play target suggestions');
      await click('#play-dialog [data-close]');
      await visible('#play-settings');
      assert.ok(await evaluate(() => document.querySelector('#save').disabled), 'Cancel leaves the playbook clean');
      await click('#play-settings');
      await checkValue('#play-dialog[open] #play-hosts', parseYaml(originalPlay)[0].hosts);
      await click('#play-dialog [data-close]');
      assert.equal(await readText(currentPath), originalPlay, 'Reviewing a target must not edit the playbook');
      console.log('Passed variable maps, object lists, host and group editing, membership, reload and target review.');
    }
    await checkProjectData();

    async function checkVariableRename() {
      const variables = 'vars/rename.yml', play = 'zz-rename.yml', included = 'tasks/rename-check.yml';
      const original = {
        [variables]: '---\nwidget_names: [alpha, beta]\nwidget_names_backup: [gamma]\n',
        [play]: [
          '---',
          '- name: Rename workshop',
          '  hosts: localhost',
          '  gather_facts: false',
          '  vars_files: [vars/rename.yml]',
          '  tasks:',
          '    - name: Show first widget',
          '      ansible.builtin.debug:',
          '        msg: "{{ widget_names | first }}"',
          '      when: widget_names | length > 0',
          '    - name: Show backup',
          '      ansible.builtin.debug:',
          '        msg: "{{ widget_names_backup | first }}"',
          '    # Keep widget_names and {{ widget_names }} in this comment',
          '    - ansible.builtin.include_tasks: tasks/rename-check.yml',
          ''
        ].join('\n'),
        [included]: [
          '---',
          '- name: Use each widget',
          '  ansible.builtin.debug:',
          '    msg: "{{ item }}"',
          '  loop: "{{ widget_names }}"',
          ''
        ].join('\n')
      };
      const read = name => fs.readFile(path.join(project, name), 'utf8');
      async function checkOriginal() {
        for (const [file, text] of Object.entries(original))
          assert.equal(await read(file), text, 'No changes on disk to ' + file);
      }
      // Introduce these files only after earlier tests have checked the project defaults.
      await fs.mkdir(path.join(project, 'tasks'), { recursive: true });
      for (const [file, text] of Object.entries(original)) await fs.writeFile(path.join(project, file), text);
      await evaluate(() => { window.beforeReload = true; });
      await cdp('Page.reload');
      await until(() => evaluate(name => !window.beforeReload && !document.querySelector('header')?.inert &&
        [...(document.querySelector('#file')?.options || [])].some(o => o.value === name), play), 'rename fixtures loaded');
      await click('#nav-variables');
      await choose('#data-file', variables);

      async function editName() {
        await click('[data-record="widget_names"]');
        await click('#rename-record');
        await fill('#record-name', 'catalog_names');
      }
      async function review() {
        await click('#record-apply');
        await visible('#rename-dialog[open] #rename-results');
        const references = await until(() => evaluate(name => {
          const content = document.querySelector('#rename-results').innerText;
          if(document.querySelector('#rename-summary').textContent==='Could not complete the review') throw Error(content);
          return content.includes(name) && content;
        }, play), 'reference review for ' + play);
        assert.match(references, /(?:^|\D)9(?:\D|$)/, 'Show the line of the Jinja reference');
        assert.match(references, /(?:^|\D)10(?:\D|$)/, 'Show the line of the condition');
        assert.ok(references.includes(included), 'Review included tasks alongside the playbook');
      }

      await editName();
      await review();
      await click('#rename-cancel');
      await visible('#record-dialog[open] #record-name');
      assert.equal(await evaluate(() => document.querySelector('#record-name').value), 'catalog_names');
      await checkOriginal();

      await review();
      await click('#rename-only');
      await visible('[data-record="catalog_names"]');
      assert.equal(await evaluate(() => document.querySelector('#save').disabled), false);
      assert.equal(await evaluate(() => !!document.querySelector('[data-record="widget_names"]')), false);
      await checkOriginal();
      await click('#data-undo');
      await visible('[data-record="widget_names"]');
      assert.equal(await evaluate(() => document.querySelector('#save').disabled), true);
      await checkOriginal();

      await editName();
      await review();
      await click('#rename-all');
      await until(() => evaluate(() => !document.querySelector('#rename-dialog').open &&
        !document.querySelector('#record-dialog').open && !document.querySelector('header').inert &&
        document.querySelector('#save').disabled && !!document.querySelector('[data-record="catalog_names"]')),
        'saved renamed variable and references');
      assert.deepEqual(parseYaml(await read(variables)), { catalog_names: ['alpha', 'beta'], widget_names_backup: ['gamma'] });
      const updated = await read(play);
      const [message, backup] = parseYaml(updated)[0].tasks;
      assert.equal(message['ansible.builtin.debug'].msg, '{{ catalog_names | first }}');
      assert.equal(message.when, 'catalog_names | length > 0');
      assert.equal(backup['ansible.builtin.debug'].msg, '{{ widget_names_backup | first }}');
      assert.ok(updated.includes('# Keep widget_names and {{ widget_names }} in this comment'));
      assert.equal(parseYaml(await read(included))[0].loop, '{{ catalog_names }}');
      await click('#nav-playbooks');
      await choose('#file', play);
      await until(() => evaluate(() => document.querySelector('#args-msg')?.value === 'catalog_names | first' &&
        document.querySelector('#extras-when')?.value === 'catalog_names | length > 0'), 'renamed playbook expressions');
      console.log('Passed reference review, cancel, draft-only rename and undo, project rename and reopening.');
    }
    await checkVariableRename();

    async function checkManagedVariables() {
      const name = 'deployment_stage';
      const playFile = 'workflows/managed.yml';
      const inventoryFile = 'inventories/lab.yml';
      const readText = file => fs.readFile(path.join(project, file), 'utf8');
      const readYaml = async file => parseYaml(await readText(file));
      const originalPlay = await readText(playFile);
      const dialogOpen = id => evaluate(key => document.getElementById(key).open, id);

      async function start(scope, target) {
        await click('#var-new');
        await fill('#manager-name', name);
        await choose('#manager-scope:not(:disabled)', scope);
        if (target) {
          const value = await until(() => evaluate(label => [...document.querySelector('#manager-target').options]
            .find(option => option.textContent.includes(label))?.value, target), 'destination ' + target);
          await choose('#manager-target', value);
        }
      }
      async function finish(action) {
        await click(action);
        await until(async () => !(await dialogOpen('variable-manager')), 'created variable');
        await visible('#variables-dialog[open] #var-search');
      }

      await choose('#file', playFile);
      await until(() => evaluate(() => document.querySelector('#args-msg')?.value === 'First play'),
        'nested playbook loaded');
      await click('#manage-variables');
      await fill('#var-search', 'status_label');
      await click('#variable-list .var-result[data-variable="status_label"]');
      await fill('#var-edit-value', 'Ready');
      await click('#var-apply');
      await until(() => evaluate(() => document.querySelector('#var-value-editor').hidden), 'edited task in other play');
      await start('play');
      await choose('#manager-type', 'number');
      await fill('#manager-value', '0');
      await finish('#manager-apply');
      assert.equal(await readText(playFile), originalPlay, 'Creating a play variable updates its draft');
      await start('task', 'Show status');
      await fill('#manager-name', 'supported_sites');
      await choose('#manager-type', 'list');
      await fill('#manager-value', 'East\nWest');
      await finish('#manager-apply');

      await start('host', 'CMA');
      await fill('#manager-value', 'host-only');
      await finish('#manager-save');
      await start('group', 'checkpoint_mgmt');
      await fill('#manager-value', 'group-only');
      await finish('#manager-save');
      const inventory = (await readYaml(inventoryFile)).all;
      assert.equal(inventory.hosts.CMA[name], 'host-only');
      assert.equal(inventory.children.checkpoint_mgmt.vars[name], 'group-only');
      assert.equal(inventory.hosts.MDS[name], undefined);
      assert.equal(await readText(playFile), originalPlay, 'Saving inventory preserves an unrelated play draft');

      await start('host', 'CMA');
      await fill('#manager-value', 'would overwrite');
      await click('#manager-save');
      await visible('#manager-error');
      assert.equal((await readYaml(inventoryFile)).all.hosts.CMA[name], 'host-only');
      await click('#manager-close');
      await fill('#var-search', name);
      await until(() => evaluate(key => document.querySelectorAll('#variable-list .var-result[data-variable="' + key + '"]').length === 3,
        name), 'three independently editable definitions');
      await click('#variables-dialog [data-close]');
      await saveAndWait();
      const plays = await readYaml(playFile);
      assert.equal(plays[0].vars[name], 0);
      assert.deepEqual(plays[1].tasks[0].vars, { status_label: 'Ready', supported_sites: ['East','West'] });
      assert.equal(plays[0].tasks[0].vars, undefined, 'Changes to another play’s task preserve the selected task');

      // Start on a data tab and edit the host version while the same name exists elsewhere.
      await click('#nav-groups');
      await click('#manage-variables');
      await fill('#var-search', name);
      await choose('#var-scope', 'host');
      await click('#variable-list .var-result[data-variable="' + name + '"]');
      await fill('#var-edit-value', 'updated-host');
      await click('#var-save-file');
      await until(() => evaluate(() => document.querySelector('#var-value-editor').hidden), 'saved host edit');
      await click('[data-open-definition="' + name + '"]');
      await until(() => evaluate(key => !document.querySelector('#variables-dialog').open &&
        document.querySelector('#data-file').value === 'inventories/lab.yml' &&
        document.activeElement?.dataset.key === key && document.activeElement.value === 'updated-host', name),
        'host definition opened at its exact inventory value');
      const updated = (await readYaml(inventoryFile)).all;
      assert.equal(updated.hosts.CMA[name], 'updated-host');
      assert.equal(updated.children.checkpoint_mgmt.vars[name], 'group-only');
      assert.equal((await readYaml(playFile))[0].vars[name], 0);
      await click('#nav-playbooks');
      await click('button[data-pick-for="args-msg"]');
      const variableFile = 'vars/settings.yml';
      await start('file', 'New variable file');
      assert.equal(await evaluate(() => document.querySelector('#manager-path').value), variableFile);
      await visible('#manager-include');
      assert.ok(await evaluate(() => document.querySelector('#manager-include').checked),
        'New vars file is included in the play when creating from a field');
      await fill('#manager-name', 'custom_message');
      await fill('#manager-value', 'Host message');
      await click('#manager-save');
      await until(() => evaluate(() => !document.querySelector('#variables-dialog').open &&
        document.querySelector('#args-msg').value.includes('custom_message')), 'new variable inserted in task field');
      assert.equal((await readYaml(variableFile)).custom_message, 'Host message');
      assert.ok(!(await readText(playFile)).includes('custom_message'), 'Saving a definition keeps the binding in the playbook draft');
      await saveAndWait();
      const [play] = await readYaml(playFile);
      assert.deepEqual(play.vars_files, ['../vars/settings.yml']);
      assert.equal(play.tasks[0]['ansible.builtin.debug'].msg, '{{ custom_message }}');
      await click('button[data-pick-for="args-msg"]');
      await start('file', 'New variable file');
      assert.equal(await evaluate(() => document.querySelector('#manager-path').value), '',
        'Creating another file requires a new path when the default already exists');
      const existing = await evaluate(file => [...document.querySelector('#manager-target').options]
        .find(option => option.textContent === file).value, variableFile);
      await choose('#manager-target', existing);
      await fill('#manager-name', 'other_message');
      await fill('#manager-value', 'Shared');
      await click('#manager-save');
      await until(() => evaluate(() => document.querySelector('#args-msg').value === 'other_message'), 'second binding');
      await saveAndWait();
      assert.deepEqual((await readYaml(playFile))[0].vars_files, ['../vars/settings.yml']);
      console.log('Passed play, task, host, group and file variable creation, draft isolation, duplicate checks, data-tab editing and task binding.');
    }
    await checkManagedVariables();

    await fs.writeFile(path.join(project,'shared-review.yml'),'- hosts: localhost\n  tasks:\n    - import_tasks: tasks/review.yml\n');
    await fs.mkdir(path.join(project,'tasks'),{recursive:true});
    await fs.writeFile(path.join(project,'tasks','review.yml'),'- name: Review navigation fixture\n  debug: {msg: ok}\n');
    await click('#work-open');
    await visible('#work-source');
    await fill('#workbench input[type=search]','Review navigation fixture');
    await click('#workbench .work-list .work-result');
    await until(()=>evaluate(()=>document.querySelector('.work-path')?.textContent==='tasks/review.yml'),'shared task source');
    await until(()=>evaluate(()=>[...document.querySelectorAll('.work-links button')].some(b=>b.textContent.includes('shared-review.yml'))),'incoming playbook link');
    const editedSource='# keep this comment\n- name: Review navigation fixture\n  debug: {msg: updated}\n';
    await fill('#work-source',editedSource);
    await evaluate(()=>workbench.navigate('shared-review.yml'));
    await evaluate(()=>workbench.navigate('tasks/review.yml'));
    assert.equal(await evaluate(()=>document.querySelector('#work-source').value),editedSource);
    await click('#work-review');
    await visible('.work-output');
    await evaluate(()=>[...document.querySelectorAll('#work-body button')].find(b=>b.textContent==='Save reviewed files').click());
    await until(async()=> (await fs.readFile(path.join(project,'tasks','review.yml'),'utf8'))===editedSource,'saved reviewed source draft');
    await visible('#work-source');
    await evaluate(()=>workbench.navigate('tasks/review.yml'));
    const external='# Colleague edit\n'+editedSource,draft=editedSource+'# My draft\n';
    await fill('#work-source',draft);
    await fs.writeFile(path.join(project,'tasks/review.yml'),external);
    await evaluate(()=>[...document.querySelectorAll('#work-body button')].find(b=>b.textContent==='Compare with disk').onclick());
    await visible('[aria-label="Reconciled source"]');
    assert.match(await evaluate(()=>document.querySelector('#work-body').textContent),/Colleague edit/);
    const resolved=external+'# My draft\n';
    await fill('[aria-label="Reconciled source"]',resolved);
    await evaluate(()=>[...document.querySelectorAll('#work-body button')].find(b=>b.textContent==='Use reconciled draft').onclick());
    await evaluate(()=>[...document.querySelectorAll('#work-body button')].find(b=>b.textContent==='Save reviewed files').onclick());
    assert.equal(await fs.readFile(path.join(project,'tasks/review.yml'),'utf8'),resolved);
    await click('#work-close');
    console.log('Passed shared task navigation, draft retention, external edit reconciliation and reviewed source save.');

    async function checkSharedTaskCanvas(){
      const sharedFile='tasks/shared-canvas.yml',first='canvas-blue.yml',second='canvas-green.yml';
      const source='---\n# First task heading\n- name: First shared task\n  ansible.builtin.debug: {msg: first}  # first inline\n# Second task heading\n- name: Second shared task\n  ansible.builtin.debug: {msg: second}  # second inline\n';
      const entry='- hosts: all\n  gather_facts: false\n  tasks:\n    - name: Call shared tasks\n      ansible.builtin.import_tasks: '+sharedFile+'\n';
      await fs.mkdir(path.join(project,'tasks'),{recursive:true});
      await fs.writeFile(path.join(project,sharedFile),source);
      for(const name of [first,second])await fs.writeFile(path.join(project,name),entry);
      async function from(name){
        await evaluate(n=>openFile(n),name);
        await until(()=>evaluate(()=>[...document.querySelectorAll('#settings button')].some(b=>b.textContent==='Open task canvas')),'include canvas action');
        await evaluate(()=>[...document.querySelectorAll('#settings button')].find(b=>b.textContent==='Open task canvas').onclick());
        await until(()=>evaluate(n=>path===n&&!busy,sharedFile),'shared task canvas');
      }
      await from(first);
      assert.equal(await evaluate(()=>document.querySelector('#play-settings').hidden),true);
      assert.equal(await evaluate(()=>document.querySelector('#play').hidden),true);
      await click('#steps .step:nth-child(2)');
      await click('#steps .step + .step [data-action="up"]');
      await click('#insert');await fill('#insert-search','ansible.builtin.ping');
      await click('#insert-list [data-insert-module="ansible.builtin.ping"]');await visible('#task-name');
      await fill('#task-name','Ping from shared task file');
      await click('#preview');await visible('#yaml-dialog[open]');
      const preview=await evaluate(()=>document.querySelector('#yaml').textContent);
      assert.deepEqual(parseYaml(preview).map(t=>t.name),['Second shared task','First shared task','Ping from shared task file']);
      assert(preview.indexOf('# Second task heading')<preview.indexOf('name: Second shared task'));
      assert(preview.indexOf('name: Second shared task')<preview.indexOf('# First task heading'));
      assert.equal(await fs.readFile(path.join(project,sharedFile),'utf8'),source);
      await click('#close-preview');
      await from(second);
      assert.deepEqual(await evaluate(()=>tasks().map(t=>t.name)),['Second shared task','First shared task','Ping from shared task file']);
      await evaluate(()=>workbench.openTab('Run'));await visible('[aria-label="Saved entry playbook"]');
      assert.equal(await evaluate(()=>document.querySelector('[aria-label="Saved entry playbook"]').value),second);
      assert(!(await evaluate(()=>[...document.querySelector('[aria-label="Saved entry playbook"]').options].map(o=>o.value))).includes(sharedFile));
      await click('#work-close');
      await click('#canvas-callers');await visible('#work-source');
      assert(await evaluate(n=>[...document.querySelectorAll('.work-links button')].some(b=>b.textContent.includes(n)),first));
      assert(await evaluate(n=>[...document.querySelectorAll('.work-links button')].some(b=>b.textContent.includes(n)),second));
      await click('#work-review');await visible('.work-output');
      assert.deepEqual(await evaluate(()=>[...document.querySelectorAll('#work-body .work-check input')].map(e=>e.value)),[sharedFile]);
      await evaluate(()=>[...document.querySelectorAll('#work-body button')].find(b=>b.textContent==='Save reviewed files').onclick());
      assert.equal(await fs.readFile(path.join(project,sharedFile),'utf8'),preview);
      for(const name of [first,second])assert.equal(await fs.readFile(path.join(project,name),'utf8'),entry);
      await click('#work-close');
      await from(first);
      assert.equal(await evaluate(()=>dirty),false);
      assert.deepEqual(await evaluate(()=>tasks().map(t=>t.name)),['Second shared task','First shared task','Ping from shared task file']);
      console.log('Passed ordinary shared task canvas from two callers, comment-aware reorder, module insert, one-file preview and save.');
    }
    await checkSharedTaskCanvas();

    async function checkDeveloperWorkbench(){
      const previous=await evaluate(()=>path);
      const book='authoring-fixture.yml',dest='tasks/browser-shared.yml';
      await fs.writeFile(path.join(project,book),'- hosts: all\n  gather_facts: false\n  tasks:\n    # extracted comment\n    - name: Read browser variable\n      debug: {msg: "{{ browser_workbench_port }}"}\n    - name: Report task\n      debug: {msg: done}\n');
      await fs.writeFile(path.join(project,'second-entry.yml'),'- hosts: all\n  tasks: []\n');
      await fs.writeFile(path.join(project,'problem-fixture.yml'),'- hosts: all\n  tasks:\n    - import_tasks: tasks/browser-missing.yml\n');
      await fs.writeFile(path.join(project,'inventories/workbench.yml'),'all:\n  hosts:\n    ui_test_node: {browser_workbench_port: 8080}\n');
      await fs.writeFile(path.join(project,'host_vars/ui_test_node.yml'),'note: fixture\n');
      async function tab(name){await evaluate(n=>workbench.openTab(n),name);}
      async function press(label){
        await evaluate(async name=>{
          const button=[...document.querySelectorAll('#work-body button')].find(b=>b.textContent===name && !b.disabled);
          if(!button) throw Error('Missing enabled control '+name);
          await button.onclick();
        },label);
      }
      const body=()=>evaluate(()=>document.querySelector('#work-body').textContent);
      const field=label=>'#work-body [aria-label="'+label+'"]';
      await evaluate(n=>openFile(n),book);
      await tab('Problems');
      assert.match(await body(),/browser-missing/);
      const offlineTask='tasks/offline-diagnostics.yml',offlineBook='offline-caller-a.yml',otherBook='offline-caller-b.yml';
      const offlineSource='- debug:\n    msg: "{{ servcie_port }}"\n  notify: Missing offline handler\n';
      const caller='- hosts: all\n  vars: {service_port: 443}\n  tasks:\n    - import_tasks: '+offlineTask+'\n';
      await fs.mkdir(path.join(project,'tasks'),{recursive:true});
      await fs.writeFile(path.join(project,offlineTask),offlineSource);
      for(const name of [offlineBook,otherBook]) await fs.writeFile(path.join(project,name),caller);
      await tab('Problems');
      const issues=()=>evaluate(name=>workbench.index.problems.filter(p=>p.path===name),offlineTask);
      assert.deepEqual((await issues()).map(p=>[p.line,p.callers.length]),[[2,2],[3,2]]);
      async function followCaller(prefix,expected,line){
        await evaluate(async ({prefix,expected})=>{
          const issue=[...document.querySelectorAll('#work-body .work-result')].find(b=>b.textContent.includes('No reachable definition · servcie_port'));
          const callers=issue.nextElementSibling;callers.open=true;
          const link=[...callers.querySelectorAll('button')].find(b=>b.textContent.startsWith(prefix)&&b.textContent.includes(expected));
          if(!link)throw Error('Missing caller location '+prefix);await link.onclick();
        },{prefix,expected});
        assert.equal(await evaluate(()=>workbench.sourcePath),expected);
        assert.equal(await evaluate(()=>document.querySelector('#work-position').textContent),'Line '+line);
        await tab('Problems');
      }
      await followCaller('Possible definition · service_port',otherBook,2);
      await followCaller('Include at '+otherBook,otherBook,4);
      await evaluate(()=>[...document.querySelectorAll('#work-body .work-result')].find(b=>b.textContent.includes('No reachable definition · servcie_port')).onclick());
      assert.equal(await evaluate(()=>document.querySelector('#work-position').textContent),'Line 2');
      await evaluate(n=>workbench.navigate(n),offlineBook);
      await fill('#work-source',caller.replace('service_port:','servcie_port:'));
      await tab('Problems');
      assert.deepEqual((await issues())[0].callers.map(c=>c.path),[otherBook]);
      await fill(field('Variables supplied at launch'),'servcie_port');
      await press('Apply launch variable names');
      assert.deepEqual((await issues()).map(p=>p.kind),['handler']);
      assert.equal(await evaluate(()=>workbench.index.runtimeInputs.find(p=>p.name==='servcie_port').callers[0].path),otherBook);
      await evaluate(()=>{const e=document.querySelector('[aria-label="Variables supplied at launch"]');e.value='';});
      await press('Apply launch variable names');
      assert.deepEqual((await issues()).map(p=>p.line),[2,3]);
      await evaluate(n=>sourceDrafts.discard(n),offlineBook);
      assert.equal(await fs.readFile(path.join(project,offlineBook),'utf8'),caller);
      await tab('Variables');
      await fill('#work-body input[type=search]','browser_workbench_port');
      await click('#work-body .work-list button');
      await press('Find uses');
      assert.match(await body(),/authoring-fixture\.yml/);
      await tab('Effective value');
      await choose(field('Inventory'),'inventories/workbench.yml');
      await visible(field('Variable'));
      await choose(field('Playbook'),book);
      await visible(field('Variable'));
      await fill(field('Variable'),'browser_workbench_port');
      await press('Explain value');
      assert.match(await body(),/8080/);
      await choose(field('Launch inputs'),'unknown');await press('Explain value');
      assert.match(await body(),/Final launch inputs are unavailable/);

      await tab('Refactor');
      await choose(field('Last task'),'1');
      await fill(field('New project path or role name'),dest);
      await choose(field('Also include in'),'second-entry.yml');
      await press('Preview extraction');
      assert.match(await body(),/Review source changes/);
      const grouped=await evaluate(()=>{
        const first=document.querySelector('#work-body input[type=checkbox]');
        first.click();
        return [...document.querySelectorAll('#work-body input[type=checkbox]')].every(c=>!c.checked);
      });
      assert.equal(grouped,true,'caller edits and extracted file form one save selection');
      await evaluate(()=>document.querySelector('#work-body input[type=checkbox]').click());
      await until(()=>evaluate(()=>[...document.querySelectorAll('#work-body button')].some(b=>b.textContent==='Save reviewed files' && !b.disabled)), 'updated bundle preview');
      await press('Save reviewed files');
      assert.match(await fs.readFile(path.join(project,dest),'utf8'),/# extracted comment/);
      assert.match(await fs.readFile(path.join(project,'second-entry.yml'),'utf8'),/browser-shared/);

      await tab('Refactor');
      await choose(field('Source inventory'),'inventories/workbench.yml');
      await visible(field('Current target'));
      await fill(field('New target name'),'ui_test_node_new');
      await press('Preview inventory rename');
      assert.match(await body(),/host_vars\/ui_test_node_new.yml/);
      await press('Apply reviewed inventory rename');
      assert.equal(existsSync(path.join(project,'host_vars/ui_test_node.yml')),false);
      assert.equal(existsSync(path.join(project,'host_vars/ui_test_node_new.yml')),true);

      await tab('Tests');
      await fill(field('Case name'),'browser-case');
      await choose(field('Playbook under test'),book);
      await fill(field('Expected assertion'),'inventory_hostname is defined');
      await press('Preview case files');
      assert.match(await body(),/python3 tests\/studio\/browser-case\/callback_plugins\/studio_coverage\.py/);
      await press('Save reviewed case');
      assert.match(await body(),/browser-case/);
      assert.equal(existsSync(path.join(project,'tests/studio/browser-case/verify.yml')),true);
      assert.equal(existsSync(path.join(project,'tests/studio/browser-case/callback_plugins/studio_coverage.py')),true);
      await tab('Run');assert.match(await body(),/Host limit/);
      await tab('Git');assert.match(await body(),/Clone a repository/);

      const service=require('node:http').createServer((req,res)=>{
        const pathname=new URL(req.url,'http://localhost').pathname;
        const routes={
          '/api/v2/job_templates/':{results:[]},
          '/api/v2/workflow_jobs/':{results:[{id:7,name:'Browser workflow',status:'failed'}]},
          '/api/v2/workflow_jobs/7/':{id:7,name:'Browser workflow',status:'failed',inventory:3},
          '/api/v2/workflow_jobs/7/workflow_nodes/':{results:[{id:1,job:8,summary_fields:{unified_job_template:{name:'Example template'},job:{type:'job',status:'failed'}}},{id:2,do_not_run:true}]},
          '/api/v2/jobs/8/':{id:8,name:'Child fixture',status:'failed',inventory:3,scm_revision:'reviewed-child-sha'},
          '/api/v2/jobs/8/job_events/':{results:[]},
          '/api/v2/inventories/3/':{id:3,name:'Fixture inventory',total_hosts:1,total_groups:1},
          '/api/v4/projects/team%2Fstudio/merge_requests':[{iid:1,title:'Browser merge request'}],
          '/repos/team/studio/pulls':[{number:2,title:'Browser pull request'}]
        };
        res.writeHead(routes[pathname]?200:404,{'Content-Type':'application/json'});res.end(JSON.stringify(routes[pathname] || {}));
      });
      await new Promise(resolve=>service.listen(0,'127.0.0.1',resolve));
      try {
        for(const provider of ['AWX','GitLab','GitHub']){
          await tab(provider);
          await fill(field('Service URL'),'http://127.0.0.1:'+service.address().port);
          await fill(field('Access token'),'fixture');
          await press('Connect');
          if(provider==='AWX'){
            await press('Workflow runs');await fill(field('Workflow run ID'),'7');await press('Open workflow run');
            assert.match(await body(),/skipped/);await press('Open child job #8');
            assert.match(await body(),/reviewed-child-sha/);await press('Inventory #3');
            assert.match(await body(),/Fixture inventory/);
          }else{
            await fill(field('Repository namespace/project'),'team/studio');await press('Open repository');
            assert.match(await body(),provider==='GitLab'?/Browser merge request/:/Browser pull request/);
          }
        }
      }finally{await new Promise(resolve=>service.close(resolve));}
      await click('#work-close');await evaluate(n=>openFile(n),previous);
      console.log('Passed project diagnostics, variables, effective values, atomic task extraction, inventory moves, regression CI cases, Git and provider navigation.');
    }
    await checkDeveloperWorkbench();

    async function checkMultiEditorDrafts() {
      const first='z-draft-one.yml', second='z-draft-two.yml', variables='vars/release.yml', template='draft-display.j2';
      const previous=await evaluate(()=>path);
      const play='- hosts: localhost\n  gather_facts: false\n  tasks:\n    - name: Saved task\n      ansible.builtin.debug: {msg: saved}\n';
      const original={[first]:play,[second]:play,[variables]:'rollout_label: stable\n',[template]:'saved template\n'};
      const read=name=>fs.readFile(path.join(project,name),'utf8');
      for(const [name,text] of Object.entries(original)) await fs.writeFile(path.join(project,name),text);
      await evaluate(()=>{window.beforeReload=true;});
      await cdp('Page.reload');
      await until(()=>evaluate(n=>!window.beforeReload && [...(document.querySelector('#file')?.options || [])].some(o=>o.value===n),second),'draft fixture discovery');
      async function editCanvas(name,title){
        await choose('#file',name);
        await until(()=>evaluate(n=>path===n && !busy && document.querySelector('#task-name')?.value==='Saved task',name),'open '+name);
        await fill('#task-name',title);
      }
      async function press(label){
        await until(()=>evaluate(t=>{
          const button=[...document.querySelectorAll('#work-body button')].find(x=>x.textContent===t && !x.disabled);
          if(!button) return false;
          button.click();return true;
        },label),label);
      }
      async function review(){
        await visible('#work-review:not(:disabled)');await click('#work-review');await visible('#work-body .work-output');
        return evaluate(()=>[...document.querySelectorAll('#work-body .work-check input')].map(e=>e.value).sort());
      }
      async function rename(){
        await click('[data-record="rollout_label"]');await click('#rename-record');await fill('#record-name','release_label');
        await click('#record-apply');await visible('#rename-all:not(:disabled)');
        await until(()=>evaluate(n=>document.querySelector('#rename-results').innerText.includes(n),template),'draft-only reference');
        const row=await evaluate(n=>{
          const heading=[...document.querySelectorAll('#rename-results .rename-file')].find(e=>e.textContent.includes(n));
          return [heading.textContent,heading.nextElementSibling.textContent];
        },template);
        assert.match(row[0],/Unsaved edits/);assert.match(row[1],/Line 4/);
      }
      await editCanvas(first,'Edited {{ rollout_label }}');await editCanvas(second,'Second canvas edit');
      await click('#work-open');assert.deepEqual(await review(),[first,second]);
      await press('Back to files');await visible('#work-source');await click('#work-close');
      await click('#nav-variables');await choose('#data-file',variables);
      await click('[data-record="rollout_label"]');await fill('#root-value','ready');
      await click('#work-open');await evaluate(n=>workbench.navigate(n),template);
      await fill('#work-source','saved template\n# my edit\n\n{{ rollout_label }}\n');
      const searchBox='#workbench .work-sidebar input[type=search]';
      for(const [needle,expected] of [['Second canvas edit',second],['rollout_label: ready',variables]]){
        await fill(searchBox,needle);
        const result='[data-source-hit="'+expected+'"]';
        await visible(result);await click(result);
        await visible('[aria-label="Source for '+expected+'"]');
        assert.equal(await evaluate(()=>{const f=document.querySelector('#work-source');return f.value.slice(f.selectionStart,f.selectionEnd);}),needle);
      }
      await evaluate(selector=>{const f=document.querySelector(selector);f.value='';f.dispatchEvent(new Event('input',{bubbles:true}));},searchBox);
      assert.deepEqual(await review(),Object.keys(original).sort());
      await press('Back to files');await visible('#work-source');await click('#work-close');
      await rename();await click('#rename-cancel');await visible('#record-dialog[open]');await click('#record-dialog [data-close]');
      for(const [name,text] of Object.entries(original)) assert.equal(await read(name),text);
      await click('#work-open');await review();
      await evaluate(n=>{for(const e of document.querySelectorAll('#work-body .work-check input')) if(e.value!==n) e.click();},second);
      await until(()=>evaluate(n=>document.querySelectorAll('#work-body .work-output').length===1 &&
        document.querySelector('#work-body h3')?.textContent===n,second),'selected playbook diff');
      await press('Save reviewed files');await visible('#work-source');
      assert.match(await read(second),/Second canvas edit/);
      for(const name of [first,variables,template]) assert.equal(await read(name),original[name]);
      assert.deepEqual((await evaluate(()=>pendingFiles())).sort(),[first,variables,template].sort());
      await click('#work-close');await rename();await click('#rename-all');
      await until(()=>evaluate(()=>!document.querySelector('#rename-dialog').open && !document.querySelector('#record-dialog').open && !busy),'completed rename');
      assert.match(await read(first),/Edited \{\{ release_label \}\}/);
      assert.match(await read(template),/\{\{ release_label \}\}/);
      assert.deepEqual(parseYaml(await read(variables)),{release_label:'ready'});
      assert.deepEqual(await evaluate(()=>pendingFiles()),[]);
      await click('#nav-playbooks');await evaluate(n=>openFile(n),previous);
      console.log('Passed multi-editor save selection, review cancellation, and rename using a draft-only reference.');
    }
    await checkMultiEditorDrafts();

    async function checkProjectFolders() {
      const secondName = 'Second project';
      const second = path.join(folder, secondName);
      await fs.mkdir(second);
      await fs.writeFile(path.join(second, 'other.yml'),
        '---\n- name: Second workshop\n  hosts: all\n  tasks:\n' +
        '    - name: Second project task\n      ansible.builtin.debug:\n        msg: Welcome\n');

      async function snapshot() {
        const files = {};
        for (const relative of (await fs.readdir(project, { recursive: true })).sort()) {
          const file = path.join(project, relative);
          const stat = await fs.stat(file);
          files[relative] = stat.isDirectory() ? null : [stat.mtimeMs, await fs.readFile(file, 'utf8')];
        }
        return files;
      }
      const original = await snapshot();
      const enterSecond = async () => {
        await click('[data-folder="Second project"]');
        await until(() => evaluate(name => document.querySelector('#project-path').value.endsWith(name) &&
          !document.querySelector('#folder-open').disabled, secondName), 'navigated to the second project');
      };
      const confirmDraft = async () => {
        await until(() => evaluate(() => !document.querySelector('#folder-browser').inert &&
          !document.querySelector('#folder-open').disabled), 'finished loading selected folder');
        await click('#folder-open');
        await visible('#folder-confirm');
        await visible('#folder-discard');
      };

      // An invalid path should leave the picker open. Navigate by path, then up and back by name.
      const current = await evaluate(() => document.querySelector('#file').value);
      const oldTask = await evaluate(() => document.querySelector('#task-name').value);
      await fill('#task-name', 'Unsaved first project task');
      await click('#open-project');
      await fill('#project-path', path.join(folder, 'not-a-directory'));
      await click('#folder-go');
      await until(() => evaluate(() => document.querySelector('#project-dialog').open &&
        document.querySelector('#folder-error').textContent.trim().length > 0), 'invalid project path feedback');
      await fill('#project-path', second);
      await click('#folder-go');
      await until(() => evaluate(() => !document.querySelector('#folder-error').textContent.trim() &&
        !document.querySelector('#folder-up').disabled), 'valid project directory');
      await click('#folder-up');
      await enterSecond();
      await confirmDraft();
      await click('#folder-cancel');
      await until(() => evaluate(() => !document.querySelector('#project-dialog').open), 'cancelled switch');
      assert.deepEqual(await evaluate(() => [document.querySelector('#file').value,
        document.querySelector('#task-name').value, document.querySelector('#save').disabled]),
        [current, 'Unsaved first project task', false]);
      await click('#undo');
      assert.equal(await evaluate(() => document.querySelector('#task-name').value), oldTask);
      assert.ok(await evaluate(() => document.querySelector('#save').disabled));

      // A data draft on its own must also prevent switching until the user confirms.
      await click('#nav-variables');
      await choose('#data-file', 'group_vars/all/vars.yml');
      await click('[data-record="workshop_site"]');
      await fill('#root-value', 'Unsaved variable');
      await click('#open-project');
      await fill('#project-path', folder);
      await click('#folder-go');
      await enterSecond();
      await confirmDraft();
      await click('#folder-discard');
      const secondReady = () => until(() => evaluate(name => !window.beforeReload &&
        document.readyState === 'complete' && !document.querySelector('header').inert &&
        document.querySelector('#project-label').textContent.trim() === name &&
        document.querySelector('#file').value === 'other.yml' &&
        document.querySelector('#file').options.length === 1 &&
        document.querySelector('#task-name')?.value === 'Second project task', secondName),
        'second project selected and loaded');
      await secondReady();
      await evaluate(() => { window.beforeReload = true; });
      await cdp('Page.reload');
      await secondReady();
      assert.deepEqual(await snapshot(), original, 'Switching projects must leave the first project intact');
      console.log('Passed invalid paths, parent and child navigation, cancel, discard, project switch and reload.');
    }
    await checkProjectFolders();
    async function checkEmptyProjectVariables() {
      const empty = path.join(folder, 'Empty project');
      await fs.mkdir(empty);
      await click('#open-project');
      await fill('#project-path', empty);
      await click('#folder-go');
      await until(() => evaluate(location => document.querySelector('#project-path').value === location &&
        !document.querySelector('#folder-open').disabled && !document.querySelector('#folder-browser').inert, empty),
        'empty project directory');
      await click('#folder-open');
      await until(() => evaluate(() => document.querySelector('#project-label')?.textContent.trim() === 'Empty project'),
        'empty project loaded');
      await click('#manage-variables');
      await click('#var-new');
      await fill('#manager-name', 'supported_sites');
      await choose('#manager-scope:not(:disabled)', 'file');
      const location = 'group_vars/all/vars.yml';
      await fill('#manager-path', location);
      await choose('#manager-type', 'list');
      await fill('#manager-value', '["East","West"]');
      await click('#manager-save');
      const variableFile = path.join(empty, location);
      await until(() => existsSync(variableFile), 'first variable file saved in empty project');
      assert.deepEqual(parseYaml(await fs.readFile(variableFile, 'utf8')), { supported_sites: ['East', 'West'] });
      assert.deepEqual(await fs.readdir(empty), ['group_vars'], 'A variable definition does not create an inventory or playbook');
      console.log('Passed first variable creation in a project without inventory or playbooks.');
    }
    await checkEmptyProjectVariables();
    assert.deepEqual(exceptions, []);
  } catch (error) {
    if (evaluate && socket?.readyState === WebSocket.OPEN) {
      console.error(await evaluate(() => [document.querySelector('#status')?.textContent,
        document.querySelector('#toast')?.textContent].join(' ')).catch(() => ''));
    }
    throw error;
  } finally {
    socket?.close();
    await Promise.allSettled(children.map(async child => {
      if (!child.pid || child.exitCode !== null || child.signalCode !== null) return;
      const closed = once(child, 'close', { signal: AbortSignal.timeout(5000) });
      child.kill();
      await closed;
    }));
    await fs.rm(folder, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
