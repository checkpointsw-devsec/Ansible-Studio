'use strict';

// Static YAML inventories can define a group at the root and refer to it in several
// parents. Index every declaration so an edit keeps unrelated sections in place.
const InventoryModel = (() => {
  const has = (obj, key) => Object.hasOwn(obj, key);
  const mapping = obj => obj !== null && typeof obj === 'object' && !Array.isArray(obj) &&
    [Object.prototype, null].includes(Object.getPrototypeOf(obj));
  const clone = obj => structuredClone(obj);
  const own = (map, key, value) =>
    Object.defineProperty(map, key, {value, configurable:true, writable:true, enumerable:true});
  const put = (map, key, value) => {
    if (!has(map, key)) own(map, key, value);
    return map[key];
  };
  const requireMap = (value, label) => {
    if (!mapping(value)) throw new Error(label + ' must be a YAML mapping.');
    return value;
  };
  function checkName(name, kind) {
    if (typeof name !== 'string' || !name || /[\s,*?#\/\x00-\x1f]/.test(name))
      throw new Error('Enter one ' + kind + ' name without spaces, commas or wildcards.');
  }
  function same(a, b) {
    if (a === b) return true;
    if (Array.isArray(a) && Array.isArray(b))
      return a.length === b.length && a.every((v, i) => same(v, b[i]));
    return mapping(a) && mapping(b) && Object.keys(a).length === Object.keys(b).length &&
      Object.keys(a).every(k => has(b, k) && same(a[k], b[k]));
  }
  function replace(map, entries) {
    for (const key of Object.keys(map)) delete map[key];
    for (const [k,v] of entries) own(map, k, v);
  }
  function rename(map, before, after) {
    replace(map, Object.entries(map).map(([k,v]) => [k === before ? after : k,v]));
  }
  function mergeVars(target, vars, label) {
    if (vars === null || vars === undefined) return;
    for (const [key, value] of Object.entries(requireMap(vars, label + ' variables'))) {
      if (has(target, key) && !same(target[key], value))
        throw new Error('Conflicting values for ' + key + ' on ' + label + '. Reconcile its declarations in YAML.');
      put(target, key, value);
    }
  }
  function section(map, key) {
    if (put(map, key, null) === null) own(map, key, {});
    return map[key];
  }

  // When a link containing the definition is detached, move its contents to
  // a surviving declaration. Keep empty membership references as YAML null.
  function mergeGroup(map, name, value) {
    if (put(map, name, null) === null) {
      own(map, name, value);
      return;
    }
    if (!value) return;
    const target = map[name];
    for (const [kind, entries] of Object.entries(value)) {
      if (!entries) continue;
      const dest = section(target, kind);
      if (kind === 'vars') mergeVars(dest, entries, 'group ' + name);
      else for (const [key, data] of Object.entries(entries)) {
        if (kind === 'children') mergeGroup(dest, key, data);
        else if (data === null) put(dest, key, null);
        else mergeVars(section(dest, key), data, 'host ' + key);
      }
    }
  }

  class Index {
    constructor(data) {
      this.data = requireMap(data, 'The inventory');
      this.groups = new Map();
      this.hosts = new Map();
      this._group('all');
      this._visit(data, null, new Set());
      const done = new Set();
      const visiting = new Set();
      const visit = name => {
        if (visiting.has(name)) throw new Error('Group membership would create a cycle at ' + name + '.');
        if (done.has(name)) return;
        visiting.add(name);
        for (const child of this.group(name).children) visit(child);
        visiting.delete(name);
        done.add(name);
      };
      for (const name of this.groups.keys()) visit(name);
    }
    _group(name) {
      if (!this.groups.has(name)) this.groups.set(name, {
        name, refs:[], vars:{}, members:new Set(), children:new Set(), parents:new Set()
      });
      return this.groups.get(name);
    }
    _visit(map, parent, ancestors) {
      for (const [name, node] of Object.entries(map)) {
        checkName(name, 'group');
        if (parent && name === 'all') throw new Error('The all group cannot be a child.');
        if (ancestors.has(name)) throw new Error('Group membership would create a cycle at ' + name + '.');
        const group = this._group(name);
        group.refs.push({map, parent});
        if (parent) {
          this.group(parent).children.add(name);
          group.parents.add(parent);
        }
        if (node === null) continue;
        requireMap(node, 'Group ' + name);
        for (const k of Object.keys(node)) {
          if (!['vars','hosts','children'].includes(k))
            throw new Error('Unexpected field ' + k + ' in group ' + name + '. Use a static YAML inventory.');
        }
        mergeVars(group.vars, node.vars, 'group ' + name);
        const hosts = requireMap(node.hosts ?? {}, 'Hosts in ' + name);
        for (const [hostName, vars] of Object.entries(hosts)) {
          checkName(hostName, 'host');
          if (!this.hosts.has(hostName)) this.hosts.set(hostName, {
            name:hostName, vars:{}, refs:[], groups:new Set()
          });
          const host = this.hosts.get(hostName);
          host.refs.push({map:hosts, parent:name});
          mergeVars(host.vars, vars, 'host ' + hostName);
          host.groups.add(name);
          group.members.add(hostName);
        }
        if (node.children != null) {
          ancestors.add(name);
          this._visit(requireMap(node.children, 'Children of ' + name), name, ancestors);
          ancestors.delete(name);
        }
      }
    }
    group(name) {
      if (!this.groups.has(name)) throw new Error('Unknown group ' + name + '.');
      return this.groups.get(name);
    }
    host(name) {
      if (!this.hosts.has(name)) throw new Error('Unknown host ' + name + '.');
      return this.hosts.get(name);
    }
    freshName(name, kind) {
      checkName(name, kind);
      if (this.groups.has(name) || this.hosts.has(name) || name === 'ungrouped')
        throw new Error('The name ' + name + ' is already in use or reserved.');
    }
    part(name, kind) {
      const group = this.group(name);
      // Prefer existing declarations, especially a full top-level group
      // definition over a bare reference inside another group's children.
      const ref = group.refs.find(r => r.map[name]?.[kind] != null) ||
        group.refs.find(r => !r.parent) || group.refs.find(r => r.map[name] != null) || group.refs[0];
      return section(section(ref?.map || this.data, name), kind);
    }
    editVars(entry, values, group) {
      requireMap(values, 'Variables');
      const next = clone(values);
      for (const key of Object.keys(next)) {
        if (!has(entry.vars, key) && !/^[A-Za-z_][A-Za-z0-9_]*$/.test(key))
          throw new Error('Use letters, numbers and underscores for variable names.');
      }
      for (const {map} of entry.refs) {
        const original = group ? map[entry.name]?.vars : map[entry.name];
        if (!original) continue;
        for (const key of Object.keys(original)) {
          if (!has(next, key)) delete original[key];
          else own(original, key, next[key]);
        }
      }
      for (const [key, value] of Object.entries(next)) {
        if (has(entry.vars, key)) continue;
        const ref = entry.refs.find(r => r.parent === 'all' && r.map[entry.name] != null) ||
          entry.refs.find(r => r.map[entry.name] != null) || entry.refs[0];
        const dest = group ? this.part(entry.name, 'vars') : section(ref.map, entry.name);
        own(dest, key, value);
      }
    }
  }

  class InventoryModel {
    constructor(data) {
      this.data = data;
      this.validate();
    }
    validate() {
      this._index = new Index(this.data);
      return true;
    }
    _edit(action) {
      // Validate the final graph before making any change visible to the UI.
      const draft = clone(this.data);
      action(new Index(draft));
      new Index(draft);
      replace(this.data, Object.entries(draft));
      this.validate();
    }
    get groups() { return [...this._index.groups.keys()]; }
    get hosts() { return [...this._index.hosts.keys()]; }
    members(group) { return [...this._index.group(group).members]; }
    children(group) {
      const result = new Set(this._index.group(group).children);
      if (group === 'all') for (const item of this._index.groups.values()) {
        if (item.name !== 'all' && !item.parents.size) result.add(item.name);
      }
      return [...result];
    }
    hostGroups(host) { return [...this._index.host(host).groups]; }
    hostVars(host) { return clone(this._index.host(host).vars); }
    groupVars(group) { return clone(this._index.group(group).vars); }
    addHost(name, group='all') {
      this._edit(idx => {
        idx.freshName(name, 'host');
        own(idx.part(group, 'hosts'), name, null);
      });
    }
    addGroup(name, parent='all') {
      this._edit(idx => {
        idx.freshName(name, 'group');
        own(idx.part(parent, 'children'), name, null);
      });
    }
    renameHost(old, name) {
      this._edit(idx => {
        const host = idx.host(old);
        if (name === old) return;
        idx.freshName(name, 'host');
        for (const {map} of host.refs) rename(map, old, name);
      });
    }
    renameGroup(old, name) {
      this._edit(idx => {
        const group = idx.group(old);
        if (name === old) return;
        if (old === 'all') throw new Error('The all group cannot be renamed.');
        idx.freshName(name, 'group');
        for (const {map} of group.refs) rename(map, old, name);
      });
    }
    removeHost(name) {
      this._edit(idx => {
        for (const {map} of idx.host(name).refs) delete map[name];
      });
    }
    removeGroup(name) {
      this._edit(idx => {
        if (name === 'all') throw new Error('The all group cannot be removed.');
        const group = idx.group(name);
        const parents = group.parents.size ? [...group.parents] : ['all'];
        for (const {map} of group.refs) {
          const value = map[name];
          if (value) {
            // Promote members to the parent groups. Move nested definitions once.
            for (const kind of ['hosts','children']) {
              for (const [key, body] of Object.entries(value[kind] || {})) {
                for (const [i,parent] of parents.entries()) {
                  const part = idx.part(parent, kind);
                  if (i || body === null) put(part, key, null);
                  else if (kind === 'children') mergeGroup(part, key, body);
                  else mergeVars(section(part, key), body, 'host ' + key);
                }
              }
            }
          }
          delete map[name];
        }
      });
    }
    setMembership(host, group, checked) {
      this._edit(idx => {
        const entry = idx.host(host);
        idx.group(group);
        if (entry.groups.has(group) === checked) return;
        if (checked) {
          own(idx.part(group, 'hosts'), host, null);
          return;
        }
        const rest = entry.refs.filter(ref => ref.parent !== group);
        if (!rest.length && group === 'all')
          throw new Error('Assign another group before removing the last membership or delete the host.');
        const keep = rest.find(ref => ref.map[host] != null) || rest[0];
        const target = keep?.map || idx.part('all', 'hosts');
        put(target, host, null);
        for (const ref of entry.refs) {
          if (ref.parent !== group) continue;
          if (ref.map[host] !== null) mergeVars(section(target, host), ref.map[host], 'host ' + host);
          delete ref.map[host];
        }
      });
    }
    setChild(parent, child, checked) {
      this._edit(idx => {
        idx.group(parent);
        const group = idx.group(child);
        if (child === 'all') throw new Error('The all group cannot be a child.');
        if (parent === child) throw new Error('A group cannot be its own child.');
        if (checked) {
          if (!group.parents.has(parent)) own(idx.part(parent, 'children'), child, null);
          return;
        }
        if (parent === 'all' && (!group.parents.size || (group.parents.size === 1 && group.parents.has('all'))))
          throw new Error('Assign another parent before detaching a group from all.');
        const keep = group.refs.find(ref => ref.parent !== parent);
        const target = keep?.map || idx.data;
        for (const ref of group.refs) {
          if (ref.parent !== parent) continue;
          mergeGroup(target, child, ref.map[child]);
          delete ref.map[child];
        }
      });
    }
    setHostVars(name, values) {
      this._edit(idx => idx.editVars(idx.host(name), values, false));
    }
    setGroupVars(name, values) {
      this._edit(idx => idx.editVars(idx.group(name), values, true));
    }
  }
  return InventoryModel;
})();

if (typeof module === 'object' && module.exports) module.exports = InventoryModel;
else globalThis.InventoryModel = InventoryModel;
