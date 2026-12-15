# Playbook Studio

Playbook Studio is a local web editor for Ansible playbooks. Drag components into a play, fill in parameters, preview the YAML and save it to a project of your choice. The server listens on the loopback interface and has no playbook runner, SSH client or connection to AWX.

![Playbook Studio showing the component library, task canvas and task settings](docs/studio.png)

## Start on Windows

Clone the repository or download and extract the ZIP from GitHub. Open the extracted or cloned folder. The Windows launcher requires Python on your PATH and installs the editor dependencies on first use. You can try the included examples without installing Ansible or configuring an AWX instance.

- **Start-Studio.cmd** opens Studio with an **Open project** dialog. Navigate to the folder containing your playbooks, inventory and variables. Select **Open folder** to use it. **Cancel** leaves the included sample workspace open.
- To switch later, click **Open project** on the right of the navigation bar. Browse the subfolders, go up one level with the arrow, or paste a path and press **Go**. Windows also offers **Browse…** for the native folder picker.
- Before a switch, Studio lists any unsaved files. Cancel to keep editing, or explicitly discard those changes to open the other folder. Reloading the tab keeps its selected project while the local server is running. Other tabs keep their own project. **Recent** lists folders opened in this session.
- The launcher creates `.venv` and installs the packages from `requirements.txt` if needed. **Open-Project.cmd** is a shortcut to the same project selector. The in-browser folder selector works without Tk. The optional native Windows pickers use Tk.
- Keep the console window open. The browser opens automatically. If it does not, copy the complete session URL printed there. Keep that URL private. Press Ctrl+C in the console when finished.

To open a specific folder in PowerShell, run this from the Studio folder.

```powershell
.\Start-Studio.cmd --project "C:\projects\my-playbooks"
```

## Build a playbook

1. Use **+** beside the filename to create a playbook. Enter a relative YAML name and the hosts or inventory group. New plays start with fact gathering disabled.
2. Select **SSH** for a server play. For Check Point, choose **Check Point Management (HTTP API)** for a management server or **Check Point Gaia (HTTP API)** for a Gaia machine. The presets enable HTTPS with certificate validation and set `ansible_network_os` to `check_point.mgmt.checkpoint` or `check_point.gaia.checkpoint`, respectively. Use the play dropdown to add a second play when the connection or target should change.
3. Filter **Components**, then drag a module into position or click it to insert it after the selection. Hover below a task and choose **+** to insert there. **Add task** searches all components and appends a task. Drag steps to reorder them or use the arrow buttons.
4. Configure the selected task. **Add parameter** uses the module schema. Enter simple string lists one item per line. Structured fields accept JSON or a Jinja expression. The **Task keywords** menu adds `register`, `when`, `loop`, `delegate_to` and other task controls.
5. The pencil beside the play name edits hosts, connection, variables and variable file paths. Enter variable file paths one per line. Use **Variable** beside a field to choose a reference. A warning on a task indicates a possible reference to a result registered later in the same play.
6. **YAML** previews the full document and lets you copy or download it. **Save** or Ctrl+S writes the playbook. If the file changed on disk, download a copy and reopen the project to reconcile the edits.

The component groups start collapsed in this order.

1. Check Point Management
2. Check Point Gaia
3. SSH & remote access
4. ansible.builtin
5. ansible.posix
6. Custom scripts
7. API
8. Local

Expand a heading, search for a module or filter by library. Search and filters open matching groups. **Local** shows modules from the project’s `library/` directory and lets you add a folder of custom modules.

### Repeat tasks with conditions

Select a task on the canvas and click **Loop** in the toolbar. Leave **First task** and **Last task** on the same task to repeat just that task. For a sequence, choose the first and last tasks to include. Drag tasks into the desired order before grouping them.

![Setting the task range, list variable, item name and condition](docs/loop-picker.png)

1. Choose **A list variable** and use **Variable** to select a list such as `sites`. Alternatively, choose **A list I enter** and type one text item per line or a JSON array such as `[{"name":"HQ","enabled":true},{"name":"Branch","enabled":false}]`.
2. Give the current item a name, for example `site`.
3. Under **Run only when**, pick `site.enabled` or type the condition directly. Every nonempty line must be true. Use `or` for alternatives. Leave the field empty to run for every item.
4. Choose **Apply loop**. Use **Edit tasks** to open a group. Within those tasks use **Variable** to select fields such as `site.name`. You can add, remove and reorder tasks there. Choose **Back to play** to return.
5. Click **YAML** to inspect the generated files. The file selector switches between the main playbook and each included task list. **Copy YAML** and **Download .yml** act on the displayed file. **Save** writes all files for the playbook.

![A group of two tasks in the playbook](docs/loop-summary.png)

A single task gets Ansible loop keywords directly. A group uses [ansible.builtin.include_tasks](https://docs.ansible.com/projects/ansible/latest/collections/ansible/builtin/include_tasks_module.html). The [condition on the include](https://docs.ansible.com/projects/ansible/latest/playbook_guide/playbooks_conditionals.html#conditionals-with-includes) selects which items enter the group. Each matching item runs the steps in order, and individual tasks retain their own conditions. A task inside a group may have its own loop with a different item name. Studio supports one level of task groups.

**For AWX**, include the generated `tasks/studio-loop-…yml` files in the same project as the playbook. Keep the relative paths intact. Reopening the playbook loads its groups. Unrelated include files remain ordinary include tasks.

Use **Edit loop** to change the list and conditions. **Remove loop** on a single task keeps its condition. **Ungroup tasks** returns the tasks to the play and removes the group condition. After removing a loop or renaming an item, review all references to the previous item name. Saved task files are left on disk when ungrouped.

Open [05-conditional-loops.yml](workspace/05-conditional-loops.yml) for a localhost example. Run `python3 -B tests/test_loop_playbook.py -v` in Linux or WSL with Ansible installed to check both matching and skipped sites.

### REST API requests

Drag **API → REST API** into a play when a collection lacks an operation you need. Studio writes an [ansible.builtin.uri](https://docs.ansible.com/projects/ansible/latest/collections/ansible/builtin/uri_module.html) task. Requests run when Ansible or AWX runs the playbook. Editing, previewing and saving the task never sends the request.

![A POST request with a JSON body in Playbook Studio](docs/rest-block.png)

1. Select the method and protocol. Choose **Custom…** for another method such as `PROPFIND`. Enter a URL including any query string, or use **Variable** to link the full URL. New requests use HTTPS and validate the server certificate. For a private CA, add `ca_path` under **Connection & advanced options**. Leave validation enabled for production.
2. Open **Headers & authentication**. Add headers such as `Accept` or `X-chkp-sid`. Use a variable for a session ID, bearer token or password. Studio enables **Hide request and response in job logs** by default for Basic or Bearer authentication and common sensitive headers such as `Authorization`, `X-API-Key` and `X-chkp-sid`. Check this setting before saving. Also enable it on any other task handling secrets, including later tasks that use a sensitive response. Keep secret values in AWX credentials or a vault.
3. Choose **No body**, **JSON**, **Form URL encoded**, **Multipart form** or **Raw text / XML**. For JSON, type an object or array and select a value to replace it with a variable. For a body stored in a variable, choose **Replace value**. For a form, enter fields as a JSON object.
4. Set **Successful status codes** to what the endpoint accepts, for example `200, 201`. Enter a name such as `created_widget` in **Save response as**. Keep **Include response text** enabled if you need the response as text.
5. Check **Run on**. New requests in HTTP API plays default to the controller, which is the execution environment in AWX. Other plays default to the play hosts. The selected machine needs network access to the API. Select **Run once per host batch** for a single request per batch. Advanced settings include timeout, redirects, proxy, .netrc and additional module parameters.
6. In a later task, click **Variable** and search for `created_widget`. Choose `created_widget.status` for the HTTP code, `created_widget.content` for text or `created_widget.json` for parsed JSON. Use **Pick field** on the JSON row and enter a path such as `items[0].name`. The available fields depend on the response at runtime. Looped tasks collect responses in `created_widget.results`.

![Selecting a nested field from a registered JSON response](docs/rest-path.png)

#### Reuse a session ID in the next request

If the login endpoint returns JSON with a `sid` field, name the first response `login_response`. In the second REST task, open **Headers & authentication → Add header**. Enter `X-chkp-sid` as the name. Beside **Value**, choose **Variable**, search for `login_response.json`, click **Pick field**, enter `sid` and click **Insert field**. The second request now uses the session ID returned by the first at runtime. Follow the service's session cleanup requirements.

[Registered variables](https://docs.ansible.com/projects/ansible/latest/playbook_guide/playbooks_variables.html#registering-variables) belong to the current playbook run. Use the same AWX job for both requests. Separate workflow jobs do not inherit registered variables automatically.

The [REST example](workspace/04-rest-api.yml) expects a local test service. Run `python3 -B tests/test_rest_playbook.py -v` from the editor folder in Linux or WSL with Ansible installed. The tests start a temporary service on loopback and verify both healthy and unhealthy responses.

### Python and Bash tasks

Choose **Python script** or **Bash script** under **Custom scripts**. Paste code, load a file, or drop a `.py`, `.sh` or `.bash` file onto the canvas. Each block becomes one Ansible task at that position in the playbook. **Expand editor** gives you a larger workspace. The YAML contains the code, so AWX needs no separate script file.

![Python and Bash tasks in an HTTP API play](docs/script-tasks.png)

1. Choose **Run on**. SSH plays default to **Play hosts**. New script tasks in explicit HTTP API plays default to **Controller / AWX execution environment**. Use **Another host** to delegate to a Linux inventory host. Opening an existing playbook preserves its task settings.
2. Select **Run once per host batch** when the task should run once for each batch. By default a [delegated task](https://docs.ansible.com/projects/ansible/latest/playbook_guide/playbooks_delegation.html) runs for each play host, even when they all delegate to the same machine.
3. Enter a name such as `python_result` in **Save result as**. Later tasks can select `python_result.stdout`, `python_result.stderr` or `python_result.rc` in the variable picker. Looped tasks collect individual results in `python_result.results`.
4. Save the playbook and run it using Ansible or AWX. Python uses [ansible.builtin.command](https://docs.ansible.com/projects/ansible/latest/collections/ansible/builtin/command_module.html) with `python3 -` and the code on standard input. Bash uses [ansible.builtin.shell](https://docs.ansible.com/projects/ansible/latest/collections/ansible/builtin/shell_module.html) with `/bin/bash`. The interpreter and any imported packages must be available where the task runs.

Open [03-script-tasks.yml](workspace/03-script-tasks.yml) for an example that runs on localhost. Python prints a greeting, Bash reads it via the `MESSAGE` environment variable, and a debug task displays the result. Use **Add task keyword → environment** to pass data as environment variables and keep it separate from the script code.

## Variables, hosts and groups

Choose a project folder containing your playbooks, `inventories/`, `group_vars/`, `host_vars/` or `vars/`. The top navigation switches between four editors. The filename in the header identifies the current file. Use **+** beside the filename to create a new YAML file.

### Rename a variable and review its uses

In **Variables**, select a definition, click **Edit**, change its name and click **Apply**. The review groups references by file and shows line and column numbers, play and task positions, and the field where available. It also marks the definition, unsaved edits and matches that need a manual check. The scan does not run Ansible or evaluate templates.

![Reviewing references in a task list, a Jinja template and a playbook before saving](docs/rename-summary.png)

- **Cancel** returns to the edit form or restores the previous name in an inline field. No files are written.
- **Rename only** updates the definition in the current draft. References stay as they were. Use Undo or Save as usual.
- **Replace all & save** writes the definition and the listed matches. This also saves pending edits in affected files, including a playbook’s grouped task files. Other drafts remain open. The editor checks the files again and stops if the review is stale. Use the refresh button to scan again. If a draft conflicts with an external edit, reopen that file first.

The same review is available for variable keys under **Hosts** and **Groups**, nested mapping keys, names in **Play settings**, loop item names and existing registered results. For an inline registered result, press Enter or leave the field to review the change. Changing only a value does not prompt for a rename.

Studio scans project YAML and Jinja templates (`.yml`, `.yaml`, `.j2`, `.jinja`, `.jinja2`). It recognizes direct variable expressions, dot and bracket paths, and conditions such as `when`. For a play or task definition, it limits replacements to the relevant scope and statically linked files it can identify. An identical name in a different scope can refer to a different variable. Check the listed locations when the same name is defined for multiple inventory targets.

Dynamic names, indirect lookups and runtime overrides can require manual updates. The review marks ambiguous matches where detected. Vault content, hidden folders, linked paths and unsupported files are excluded. Review any external AWX variables separately.

### Choose a variable in a task

Click **Variable** beside a parameter or task keyword. Search by name, value, file, host or group. Type `subnet4` to find nested fields. Linked parameters show a plain name on a green background. Studio keeps the template syntax in YAML. Filter by **Scope** or **Value status**. Select a row or press Enter to use the first match. The arrow keys move between results.

![Search results showing values, empty text, host and overall scope, and definition files](docs/variable-picker.png)

- **Value** shows a preview, the size of a list or mapping, or a status such as **Empty**, **Protected** or **Runtime**. Zero and `false` count as set. Studio skips vault files and masks recognized credential fields.
- **Scope** distinguishes **Overall** (all hosts), **Group**, **Host**, **Play**, **Task** and **Loop**. Host and group entries show the owner. **Defined in** gives the project-relative path. When several definitions share a name, check the target and file before selecting. Ansible determines the effective value when it runs.
- **Include other targets and unloaded files** reveals definitions outside the current play. Selecting a name inserts a reference only. To load another variable file, use **Variables → Include in play**.
- **Replace reference** preserves surrounding text and filters. **Replace value** replaces the entire field. Studio adds the Jinja braces automatically and uses a bare variable in condition fields such as `when`.
- In the ISP example, `isp` is the loop variable for `checkpoint_isp_hosts`. Choosing `isp.interfaces[0].subnet4` links the field to the first interface address of each ISP. The [preview below the parameter](docs/variable-previews.png) shows sample addresses and the source file. Click it to look up that reference again.

Unsaved changes in Variables, Hosts and Groups appear as **Draft**. Use **Refresh definitions** to reread files changed outside Studio. Previews use local YAML, simple aliases and a sample of up to 128 loop items. Filters, lookups, dynamic inventory and AWX overrides can change the final value at runtime. Opening the picker runs no playbooks or Jinja code.

### Edit a variable without leaving the playbook

Click the preview below a linked field, then **Edit value** beside the definition. Check the owner and filename before applying. Selecting the name itself changes which variable the field uses.

![Edit a shared variable from the picker](docs/variable-edit.png)

- **Text** sets a fixed value. **Variable or expression** lets you update a lookup without typing braces. Numbers, booleans, nulls, lists and mappings have their own types.
- **Apply** changes the definition in its draft. Every task using the variable retains its reference. For play or task variables, use **Save** in Playbooks. For a separate file, save from Variables, Hosts or Groups. **Save file** in the modal writes that file directly, including any earlier unsaved edits to it.
- **Use text** beside a parameter removes the link from that field only and leaves the displayed text ready to replace.
- Protected values, registered results, loop samples and built-in runtime values are read-only. Edit the underlying list to change individual loop items.

### Variables

![Edit a nested resource name map](docs/variables.png)

1. Select the YAML file and a variable. **Add** in the sidebar creates a top-level variable. **Add field** and **Add item** work inside mappings and lists.
2. Open an item to edit its fields. For example, open `vars/objects.yml`, choose `checkpoint_network_objects`, then select a network and change its subnet or mask length. Use the breadcrumb to return to the list. **Add item** follows the existing list type when all items share it. **Duplicate item** opens a copy of a structured item so you can change its name and address.
3. Choose text for Jinja expressions and IP addresses. Numbers, booleans, nulls, lists and mappings retain their own YAML types. The code button beside a field copies its Jinja reference.
4. Choose **Include in play** for a file under `vars/`, review the proposed `vars_files` entry and click **Apply**. The play settings also provide a variable file selector. Group and host variable files follow Ansible inventory naming conventions.

For module parameters that accept a list of strings, enter one value per line. A single Jinja expression such as `{{ n.testDomain_object1 }}` is one item by default. The picker checks **Expression supplies the entire list** for known list variables. You can also set this option manually when an expression returns the full list. Existing whole-list expressions keep that setting.

### Hosts and groups

[View the host editor](docs/hosts.png)

- **Hosts** shows inventory aliases, connection addresses, inline host variables and direct group memberships. Select **Add** to create a host with an optional address. Use **Create variable file** for a separate `host_vars` file.
- **Groups** shows inline group variables, direct hosts and child groups. Membership changes in either view update the same inventory draft. The editor checks for circular group relationships.
- **Use as target** opens the current play settings for review. Choose **Apply** to update the play's host pattern. Saved targets also appear as suggestions when creating or editing a play.
- Renaming a host or group updates references **inside the selected inventory**. Check any matching playbook targets, Jinja references and external variable filenames separately. For variable keys, use **Replace all & save** in the rename review to update the listed references across files.

![Manage hosts, child groups and inventory variables](docs/groups.png)

### Saving and validation

A dot on a tab marks unsaved work. Drafts remain in the current browser page as you switch between editors. **YAML** previews the selected document. **Save** or Ctrl+S writes the selected document, including its grouped task files for playbooks. Hosts and Groups share the selected inventory file. A variable file, an inventory and a playbook each have separate Save actions. The curved arrows undo and redo changes. Use the reload arrow to discard a draft and reopen the saved file.

If another program updates a file, Studio refuses to overwrite the changed version. Review the changes before reloading. The editor accepts static YAML inventories in `inventories/`, `inventory/` or a root `hosts.yml` or `inventory.yml`, including the `.yaml` extension. Use your normal tools for INI inventories, dynamic inventory plugins, encrypted material, YAML anchors and custom tags. Studio does not sync an inventory to AWX or contact managed hosts.

## Libraries and project dependencies

**+ Library** accepts a local collection root with `galaxy.yml` or `MANIFEST.json`, a Galaxy `.tar.gz` archive, or a folder of custom module files. On Windows you can browse to the folder or archive. A WSL collection can also be opened through a path like `\\wsl.localhost\Ubuntu\home\user\.ansible\collections\ansible_collections\vendor\tools`.

The imported modules become selectable immediately. Studio reads documentation and static argument specifications without importing the plugin code. Dynamically generated options may be missing. Use **Other…** to supply an option manually. Prefer the actual collection version used by your project. The installed collection, if imported, replaces its bundled schema in the component list.

The offline catalog contains 116 [Check Point Gaia](https://github.com/CheckPointSW/CheckPointAnsibleGAIACollection) modules from `check_point.gaia` 8.0.0, 303 Check Point management modules from `check_point.mgmt` 6.0.0, 70 built-in modules, 14 `ansible.posix` modules and two OpenSSH modules from `community.crypto`. **SSH & remote access** groups connection checks, key management, file transfers and remote commands. Schema attribution is included in the catalog JSON files. See [catalogs/COPYING](catalogs/COPYING).

To add a Gaia task, expand **Check Point Gaia** under **Components** or select it in the library filter. For example, choose **Hostname** to configure `check_point.gaia.cp_gaia_hostname`. For AWX, make sure `check_point.gaia` and its dependency `ansible.netcommon` are available in the execution environment.

Use **Dependencies** to inspect detected collections, versions and referenced dependencies. Select a collection, optionally enter a version constraint, then choose **Add to requirements**. This explicit action writes independently of the playbook Save button. Existing pins are preserved. Studio prefers `collections/requirements.yml`, uses a compatible requirements mapping at the project root when available, or creates `collections/requirements.yml`. Refresh the module list or forget an imported path without deleting any source files.

- Imported paths are remembered per project under `~/.ansible-editor`. Override the directory with `ANSIBLE_EDITOR_CONFIG_DIR`.
- Availability in Studio only provides metadata. Ensure the corresponding collections, SSH tools, credentials and interpreter dependencies are available to Ansible or the AWX execution environment. Provide custom modules in your project or collection where Ansible can find them.
- Use AWX credentials, inventory or external vaults for secrets. The editor rejects common inline credential fields. This check cannot detect secrets embedded in arbitrary text or scripts.
- Review generated YAML before running it. The editor does not publish to Git, run a play, or automatically insert a Check Point publish task.

## Editing boundaries

Studio edits ordinary tasks in a play. It preserves sections such as handlers, roles and module defaults. Imported playbooks are opened separately. Compound tasks such as nested blocks retain their source and can be reordered as units. Edit their internals in a text editor. The Variables tab handles separate variable definitions. Encrypted playbooks, vault files and standalone task lists are excluded from the playbook selector.

New playbooks use existing project directories. New variable and inventory files can create missing directories under the supported project paths. Use UTF-8 YAML files up to 2 MB. Script imports are limited to 512 KB. YAML formatting may change on edit, especially for complex structures. For validation, run `ansible-playbook --syntax-check` with your project's inventory and actual collections before using the file in an AWX workflow.

## Linux and WSL

Use a separate Linux virtual environment when the Windows launcher already created `.venv`.

```bash
python3 -m venv .venv-linux
.venv-linux/bin/python -m pip install -r requirements.txt
.venv-linux/bin/python server.py --no-browser --port 0 --project /path/to/playbooks
```

Open the session URL in a browser with access to the local server. Omitting `--project` opens the project selection dialog over the sample workspace.

## Tests

From the editor directory in PowerShell, run the following. The browser tests require Node.js 22+ and Chrome or Edge. Set `CHROME_BIN` for a custom browser location.

```powershell
$env:PYTHON = (Resolve-Path .venv\Scripts\python.exe).Path
& $env:PYTHON -B -m unittest discover -s tests
node tests/inventory-model.js
node tests/variable-index.js
node tests/reference-view.js
node tests/rest.js
node tests/loops.js
node tests/browser.js
```

The tests use temporary project directories and leave the sample files intact.

