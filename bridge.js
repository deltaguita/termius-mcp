// Injected into the Termius primary renderer. Installs window.__kc.
// Every function returns WHITELISTED fields only: the Redux entities hold
// decrypted secrets (identity.password, private keys), so nothing is ever
// passed through wholesale.
(() => {

  const findStore = () => {
    const root = document.getElementById('root');
    const key = root && Object.keys(root).find(k => k.startsWith('__reactContainer'));
    if (!key) return null;
    const seen = new WeakSet();
    let queue = [root[key]], depth = 0;
    while (queue.length && depth < 80) {
      const next = [];
      for (const f of queue) {
        if (!f || typeof f !== 'object' || seen.has(f)) continue;
        seen.add(f);
        const p = f.memoizedProps;
        try {
          if (p && p.store && typeof p.store.getState === 'function') return p.store;
          if (p && p.value && p.value.store && typeof p.value.store.getState === 'function') return p.value.store;
        } catch (e) {}
        if (f.child) next.push(f.child);
        if (f.sibling) next.push(f.sibling);
      }
      queue = next; depth++;
    }
    return null;
  };

  // Locate the terminalApi object (owns the xterm Terminal) behind one .xterm element.
  const apiFromElement = el => {
    const seeds = [];
    let node = el;
    for (let up = 0; node && up < 10; up++, node = node.parentElement)
      for (const k of Object.keys(node)) if (k.startsWith('__react')) seeds.push(node[k]);
    const seen = new WeakSet();
    let queue = seeds, depth = 0;
    while (queue.length && depth < 12) {
      const next = [];
      for (const obj of queue) {
        if (!obj || typeof obj !== 'object' || obj instanceof Node || seen.has(obj)) continue;
        seen.add(obj);
        try {
          if (obj.terminal && obj.terminal.buffer && typeof obj.terminal.cols === 'number' && obj.id) return obj;
        } catch (e) {}
        let keys; try { keys = Object.keys(obj); } catch (e) { continue; }
        if (keys.length > 300) continue;
        for (const k of keys) {
          let v; try { v = obj[k]; } catch (e) { continue; }
          if (v && typeof v === 'object') next.push(v);
        }
      }
      queue = next; depth++;
    }
    return null;
  };

  // Termius' mediator pool holds one mediator per live terminal, keyed by session
  // id, whether or not its tab is mounted in the DOM. It is passed down as
  // props.singletons.mediatorPool a few fiber levels below the root.
  let pool = null;
  const findPool = () => {
    if (pool && pool.mediatorMap instanceof Map) return pool;
    const root = document.getElementById('root');
    const key = root && Object.keys(root).find(k => k.startsWith('__reactContainer'));
    if (!key) return null;
    const queue = [root[key]];
    for (let visited = 0; queue.length && visited < 20000; visited++) {
      const f = queue.shift();
      if (!f) continue;
      try {
        const mp = f.memoizedProps && f.memoizedProps.singletons
          && f.memoizedProps.singletons.mediatorPool;
        if (mp && mp.mediatorMap instanceof Map) return (pool = mp);
      } catch (e) {}
      if (f.child) queue.push(f.child);
      if (f.sibling) queue.push(f.sibling);
    }
    return null;
  };

  const usable = a => !!(a && a.terminal && a.terminal.buffer && typeof a.terminal.cols === 'number');

  const apiFromPool = id => {
    const p = findPool();
    if (!p) return null;
    let m = null;
    try { m = p.mediatorMap.get(id) || null; } catch (e) {}
    const a = m && m.terminalApi;
    return usable(a) && a.id === id ? a : null;
  };

  // Pool first (covers tabs that are not mounted); DOM scan as the fallback for
  // a Termius build where the pool is not where we expect it.
  const apis = new Map();
  const api = id => {
    const fromPool = apiFromPool(id);
    if (fromPool) return fromPool;
    const cached = apis.get(id);
    if (cached && cached.terminal && document.contains(cached.terminal.element)) return cached;
    for (const el of document.querySelectorAll('.xterm')) {
      const a = apiFromElement(el);
      if (a) apis.set(a.id, a);
    }
    return apis.get(id) || null;
  };

  let store = null;
  const state = () => {
    if (!store) store = findStore();
    if (!store) throw new Error('Termius state store not found');
    return store.getState();
  };

  // Join soft-wrapped rows back into one line. A row that continues on the next
  // keeps its trailing spaces (they are real text), except the single blank cell
  // xterm leaves when a double-width char did not fit at the end of the row.
  const logical = (b, start, end) => {
    const out = [];
    for (let i = start; i < end; i++) {
      const ln = b.getLine(i);
      if (!ln) { out.push(''); continue; }
      const next = i + 1 < end ? b.getLine(i + 1) : null;
      const cont = !!(next && next.isWrapped);
      let txt = ln.translateToString(!cont);
      const last = cont && ln.length ? ln.getCell(ln.length - 1) : null;
      // width 1 + no chars = the skipped cell; width 0 is the right half of a wide char.
      if (last && last.getWidth() === 1 && last.getChars() === ''
          && next.getCell(0) && next.getCell(0).getWidth() === 2) txt = txt.slice(0, -1);
      if (ln.isWrapped && out.length) out[out.length - 1] += txt;
      else out.push(txt);
    }
    return out;
  };

  const identityOf = cfg => (cfg && cfg.identity) || null;

  // The Hosts list component owns the code path behind "double-click a host":
  // connectToHostsImpl({hosts, protocol, newWindow, quick, connectionOrigin}) turns each
  // saved host into a connection and hands it to the app, which opens a tab. Calling
  // the live instance means the app's own logic picks identity, jump hosts and keys;
  // nothing secret is read or passed by us.
  // ---- SFTP ----
  // Termius' SFTP screen: one panel component with two panes. Both live only while that
  // screen has been opened once; `tempLoaderSession` is the app's own local-file session.
  const sftpScreen = () => {
    const root = document.getElementById('root');
    const key = root && Object.keys(root).find(k => k.startsWith('__reactContainer'));
    const queue = key ? [root[key]] : [];
    const out = { panel: null, panes: [] };
    for (let i = 0; i < queue.length && i < 90000; i++) {
      const f = queue[i];
      if (!f) continue;
      const n = f.stateNode;
      if (n && typeof n === 'object' && !(n instanceof Node)) {
        if ('tempLoaderSession' in n && 'sftpSessionLeft' in n) out.panel = n;
        if (n.props && n.props.sftpContainerId && typeof n.handleCloseConnection === 'function') out.panes.push(n);
      }
      if (f.child) queue.push(f.child);
      if (f.sibling) queue.push(f.sibling);
    }
    return out;
  };
  const sftpPane = (side, label) => {
    const hits = sftpScreen().panes.filter(c => c.props.sftpContainerId === side);
    const host = hits.length === 1 && hits[0].props.host;
    if (!host || host.label !== label) throw new Error(`the SFTP pane no longer holds ${JSON.stringify(label)}; nothing was done`);
    return hits[0];
  };
  // On window, not in this closure: another server version may re-inject the bridge while
  // a transfer runs, and its owner must still find it.
  const sftpJobs = () => (window.__kcSftpJobs = window.__kcSftpJobs || new Map());
  // The remote client rejects with bare strings ("No such file").
  const reason = e => String((e && e.message) || e || 'unknown error').slice(0, 300);
  // A call on a connection that has dropped never settles, so nothing is awaited unlimited.
  const within = (p, ms, what) => new Promise((ok, no) => {
    const t = setTimeout(() => no(new Error(`${what}: no answer in ${ms / 1000}s, the connection may have dropped`)), ms);
    Promise.resolve(p).then(v => { clearTimeout(t); ok(v); }, e => { clearTimeout(t); no(e); });
  });
  const sftpCopy = (job, r, w, cap) => new Promise((ok, no) => {
    let finished = false, over = false, last = Date.now();
    const end = (fn, v) => { if (!over) { over = true; clearInterval(timer); fn(v); } };
    const fail = e => {
      if (over) return;
      end(no, e);
      try { r.unpipe(w); } catch (_) { /* already gone */ }
      for (const s of [r, w]) { try { s.close(); } catch (_) { /* never opened */ } }
    };
    const timer = setInterval(() => {
      if (job.cancelled) fail(new Error('cancelled'));
      else if (Date.now() - last > job.idle) fail(new Error(`no data moved for ${job.idle / 1000}s, the connection may have dropped`));
    }, 100);
    r.on('data', d => {
      job.bytes += d.length;
      last = Date.now();
      if (cap && job.bytes > cap) fail(new Error(`the file grew past max_bytes (${cap}) while it was read`));
    });
    r.on('error', fail);
    w.on('error', fail);
    w.on('finish', () => { finished = true; });
    w.on('close', () => (finished ? end(ok) : fail(new Error('the file was closed before all of it was written'))));
    r.pipe(w);
  });
  const sftpRun = async (job, remote, local, o) => {
    const ask = (what, p) => {
      if (job.cancelled) throw new Error('cancelled');
      return within(p, job.idle, what);
    };
    const stat = async p => {
      try { return await ask('stat', remote.getAttrs(p)); }
      catch (e) { if (/no such file/i.test(reason(e))) return null; throw e; }
    };
    let path = o.remote;
    let old = await stat(path);
    if (old && old.isDirectory()) throw new Error(`${path} is a directory; give the full path of the file`);
    if (old && old.isFile && !old.isFile()) throw new Error(`${path} is not a regular file`);
    if (o.dir === 'get') {
      if (!old) throw new Error(`${path}: no such file`);
      if (old.size > o.maxBytes) throw new Error(`${path} is ${old.size} bytes, over max_bytes=${o.maxBytes}`);
      job.total = old.size;
      await sftpCopy(job, remote.createReadStream(path), local.createWriteStream(o.local, { mode: 0o600 }), o.maxBytes);
      if (job.bytes < old.size) throw new Error(`only ${job.bytes} of ${old.size} bytes arrived`);
      return;
    }
    if (old && !o.overwrite) throw new Error(`${path} already exists; nothing was changed. Pass overwrite=true to replace it`);
    // Through a symlink: replace the file it points at, not the link.
    if (old) path = await ask('realpath', remote.realpath(path));
    const part = `${path}.kc-${o.token}.part`;
    const mode = o.mode !== null ? o.mode : old ? old.mode & 0o7777 : null;
    job.left = [part];
    await sftpCopy(job, local.createReadStream(o.local), remote.createWriteStream(part, { mode: mode === null ? 0o644 : 0o600 }), 0);
    const got = await stat(part);
    if (!got || got.size !== job.total || job.bytes !== job.total) throw new Error(`the host has ${got ? got.size : 0} of ${job.total} bytes`);
    if (mode !== null) await ask('chmod', remote.chmod(part, mode));
    if (!old) {
      if (await stat(path)) throw new Error(`${path} appeared during the transfer; it was not touched`);
      await ask('rename', remote.rename(part, path));
    } else {
      // SFTP's rename does not replace a file, so the old one steps aside first.
      const aside = `${path}.kc-${o.token}.old`;
      job.previous = aside;
      await ask('rename', remote.rename(path, aside));
      try { await ask('rename', remote.rename(part, path)); }
      catch (e) {
        await within(remote.rename(aside, path), job.idle, 'restoring the old file');
        job.previous = null;
        throw e;
      }
      job.left = [aside];
      job.previous = null;
      job.placed = true;
      await ask('delete', remote.unlink(aside));
    }
    job.left = [];
    job.path = path;
    job.replaced = !!old;
  };

  const findHostsList = () => {
    const root = document.getElementById('root');
    const key = root && Object.keys(root).find(k => k.startsWith('__reactContainer'));
    if (!key) return null;
    const queue = [root[key]];
    for (let i = 0; i < queue.length && i < 60000; i++) {
      const f = queue[i];
      if (!f) continue;
      try {
        const n = f.stateNode;
        if (n && typeof n === 'object' && !(n instanceof Node)
            && typeof n.connectToHostsImpl === 'function') return n;
      } catch (e) {}
      if (f.child) queue.push(f.child);
      if (f.sibling) queue.push(f.sibling);
    }
    return null;
  };

  window.__kc = {
    version: 1,

    hosts() {
      return state().entities.hosts.map(h => {
        const cfg = h.ssh_config || {};
        const ident = identityOf(cfg);
        return {
          label: h.label || null,
          address: h.address || null,
          port: cfg.port || null,
          group: h.group ? h.group.label : null,
          username: ident ? ident.username || null : null,
          identity: ident ? ident.label || null : null,
          auth: ident ? (ident.ssh_key ? 'key' : ident.password ? 'password' : 'none') : 'none',
          jump_hosts: (h.connectionPath || []).length > 1 ? (h.connectionPath.length - 1) : 0,
          os: h.os_name || null,
          tags: (h.tags || []).map(t => (typeof t === 'string' ? t : t && t.label)).filter(t => typeof t === 'string'),
        };
      });
    },

    keychain() {
      const e = state().entities;
      const label = o => (o && o.label) || null;
      return {
        identities: (e.visibleIdentities || []).map(i => ({
          label: i.label || null,
          username: i.username || null,
          has_password: !!i.password,
          ssh_key: label(i.ssh_key),
        })),
        ssh_keys: (e.sshKeys || []).map(k => ({ label: label(k) })),
        hardware_keys: (e.hardwareKeys || []).map(k => ({ label: label(k) })),
        known_hosts: (e.knownHosts || []).map(k => ({
          hostnames: k.hostnames || null,
          key_type: k.key ? String(k.key).split(' ')[0] : null,
        })),
      };
    },

    sessions() {
      const t = state().terminal;
      return Object.values(t.all || {}).map(s => ({
        id: s.id,
        title: s.title || null,
        // Local tabs have no saved host; their tab title is the only name.
        name: (s.host && s.host.label) || s.title || s.id.slice(0, 8),
        protocol: s.connectionProtocol || null,
        host: s.host ? s.host.label || null : null,
        address: s.host ? s.host.address || null : null,
        connected: !!s.connectionEstablished,
        active: !!s.isActive,
        // reachable = we hold its xterm (pool or DOM); mounted = its tab is in the DOM now.
        rendered: !!api(s.id),
        via: apiFromPool(s.id) ? 'pool' : (api(s.id) ? 'dom' : null),
        mounted: (() => { const a = api(s.id); return !!(a && a.terminal.element
          && document.contains(a.terminal.element)); })(),
      }));
    },

    // Logical lines (soft-wrapped rows joined) from absolute row `from`
    // (default: top of the visible screen) to the end. `prompt_row` / `prompt_line`
    // are the logical line holding the cursor.
    read(id, from) {
      const a = api(id);
      if (!a) throw new Error('terminal not found in Termius (neither mediator pool nor DOM) — switch to its tab once');
      const b = a.terminal.buffer.active;
      let start = from == null ? b.baseY : Math.max(0, from);
      while (start > 0 && b.getLine(start) && b.getLine(start).isWrapped) start--;
      let pr = b.baseY + b.cursorY;
      while (pr > 0 && b.getLine(pr) && b.getLine(pr).isWrapped) pr--;
      // Text on the cursor row up to the cursor. A real shell prompt leaves the cursor
      // just after "<symbol> "; a program's progress line ("45%") does not.
      const curRow = b.getLine(b.baseY + b.cursorY);
      return {
        lines: logical(b, start, b.length),
        prompt_row: pr,
        prompt_line: logical(b, pr, b.length)[0] || '',
        cursor_row: b.baseY + b.cursorY,
        cursor_x: b.cursorX,
        before_cursor: curRow ? curRow.translateToString(false, 0, b.cursorX) : '',
        cols: a.terminal.cols,
      };
    },

    scrollback(id) {
      const a = api(id);
      if (!a) throw new Error('terminal not found in Termius (neither mediator pool nor DOM) — switch to its tab once');
      const b = a.terminal.buffer.active;
      return { lines: logical(b, 0, b.length) };
    },

    // Open a SAVED host (exact label, case-insensitive, must be unique) in a new tab of
    // this window. Never a free-form address and never a new window: a second main
    // window would be invisible to this bridge. dryRun resolves everything and connects
    // to nothing.
    connectHost(label, dryRun) {
      const want = String(label || '').trim().toLowerCase();
      if (!want) throw new Error('host label is empty');
      const hits = state().entities.hosts.filter(h => String(h.label || '').toLowerCase() === want);
      if (hits.length === 0) throw new Error(`no saved host is labelled ${JSON.stringify(label)} (see list_hosts)`);
      if (hits.length > 1) throw new Error(`${hits.length} saved hosts are labelled ${JSON.stringify(label)}; rename one in Termius`);
      const list = findHostsList();
      if (!list) throw new Error('Termius hosts list not found — open the Hosts screen once, then retry');
      const h = hits[0];
      // The redux copy is a plain object. The app's connect code calls getters that only
      // exist on its own Host instances (getHostProtocol reads host.actions[0]), so the
      // live instance that the Hosts list itself renders is what must be passed in.
      const live = ((list.props && list.props.hosts) || []).filter(x => x.local_id === h.local_id);
      if (live.length !== 1) throw new Error(`Hosts list holds ${live.length} live entries for ${JSON.stringify(h.label)}; nothing was opened`);
      if (!dryRun) {
        // connectionOrigin is analytics metadata; reuse a value the app itself sends.
        list.connectToHostsImpl({ hosts: [live[0]], newWindow: false, connectionOrigin: 'Edit Host Screen' });
      }
      return { label: h.label || null, address: h.address || null, dry_run: !!dryRun };
    },

    // Close the tab holding one session, through the tab strip's own onCloseTab: the same
    // path as clicking its x. Only a tab that holds exactly this terminal; one inside a
    // workspace (split view) would take other terminals down with it.
    closeTab(id) {
      const st = state();
      const tabs = (st.terminal.tabs || []).filter(t => t && t.terminalId === id);
      if (tabs.length !== 1) throw new Error(`${tabs.length} Termius tabs hold this session; nothing was closed`);
      const tabId = tabs[0].id;
      for (const w of Object.values((st.workspace && st.workspace.all) || {})) {
        const s = JSON.stringify(w) || '';
        if (s.includes(tabId) || s.includes(id)) throw new Error('this tab is part of a split view; close it in Termius');
      }
      const root = document.getElementById('root');
      const key = root && Object.keys(root).find(k => k.startsWith('__reactContainer'));
      const queue = key ? [root[key]] : [];
      for (let i = 0; i < queue.length && i < 60000; i++) {
        const f = queue[i];
        if (!f) continue;
        const p = f.memoizedProps;
        if (p && typeof p.onCloseTab === 'function' && Array.isArray(p.tabs) && p.tabs.some(t => t && t.id === tabId)) {
          p.onCloseTab(tabId);
          return { id };
        }
        if (f.child) queue.push(f.child);
        if (f.sibling) queue.push(f.sibling);
      }
      throw new Error('Termius tab strip not found; nothing was closed');
    },

    // What the two SFTP panes hold. `host` is null for an empty pane, 'localhost' for this
    // machine; `edited` counts remote files the human has open in an editor from there.
    sftpPanes() {
      return sftpScreen().panes.map(c => {
        const h = c.props.host;
        return {
          side: c.props.sftpContainerId,
          host: !h ? null : typeof h === 'string' ? h : h.label || null,
          address: h && typeof h === 'object' ? h.address || null : null,
          local: typeof h === 'string',
          connected: !!(c.session && c.state.connectedHostName),
          edited: typeof c.getSftpContainerChangedFiles === 'function' ? c.getSftpContainerChangedFiles().length : 0,
          error: c.state.connectionError ? reason(c.state.connectionError) : null,
        };
      });
    },

    // The hosts list's own "connect in SFTP": fills an EMPTY pane, never replaces one.
    sftpOpen(label) {
      const { panes } = sftpScreen();
      if (panes.length && panes.every(c => c.props.host)) throw new Error('both SFTP panes are in use; nothing was opened');
      const list = findHostsList();
      if (!list || typeof list.handleConnectInSftp !== 'function') throw new Error('unsupported Termius version: no SFTP connect on the hosts list');
      const live = ((list.props && list.props.hosts) || []).filter(h => h.label === label);
      if (live.length !== 1) throw new Error(`Hosts list holds ${live.length} live entries for ${JSON.stringify(label)}; nothing was opened`);
      list.handleConnectInSftp(live[0]);
      return true;
    },

    sftpClose(side, label) {
      const c = sftpPane(side, label);
      if (typeof c.getSftpContainerChangedFiles === 'function' && c.getSftpContainerChangedFiles().length) throw new Error('files opened from this pane have unsaved uploads');
      c.handleCloseConnection();
      return true;
    },

    // Starts a transfer and returns at once; sftpJob() reports on it. o = {token, side,
    // label, dir: 'put'|'get', local, remote, size, mode, overwrite, maxBytes, idleMs}
    sftpStart(o) {
      const { panel } = sftpScreen();
      const pane = sftpPane(o.side, o.label);
      const local = panel && panel.tempLoaderSession && panel.tempLoaderSession.client;
      const remote = pane.session && pane.session.client;
      if (!remote) throw new Error('the SFTP connection has dropped; nothing was transferred');
      for (const c of [local, remote]) {
        for (const f of ['getAttrs', 'createReadStream', 'createWriteStream', 'rename', 'unlink', 'realpath', 'chmod']) {
          if (!c || typeof c[f] !== 'function') throw new Error(`unsupported Termius version: SFTP client has no ${f}`);
        }
      }
      const job = { state: 'running', bytes: 0, total: o.size || 0, idle: o.idleMs || 30000, left: [], previous: null };
      sftpJobs().set(o.token, job);
      sftpRun(job, remote, local, o).then(() => { job.state = 'done'; }, async e => {
        job.error = reason(e);
        if (!job.placed) {
          for (const p of [...job.left]) {
            try { await within(remote.unlink(p), 5000, 'delete'); job.left = job.left.filter(x => x !== p); }
            catch (x) { if (/no such file/i.test(reason(x))) job.left = job.left.filter(y => y !== p); }
          }
        }
        job.state = 'failed';
      });
      return true;
    },

    sftpJob(token) {
      const j = sftpJobs().get(token);
      if (!j) return { state: 'lost' };
      if (j.state !== 'running') sftpJobs().delete(token);
      return { state: j.state, bytes: j.bytes, total: j.total, error: j.error || null, left: [...j.left],
        previous: j.previous, placed: !!j.placed, path: j.path || null, replaced: !!j.replaced };
    },

    sftpCancel(token) {
      const j = sftpJobs().get(token);
      if (j) j.cancelled = true;
      return !!j;
    },

    // First-time host-key prompt ("The authenticity of <address> can not be established").
    // Answers ONLY that prompt, and only when exactly one such prompt names `address`.
    // A changed-key warning is a different dialog with different text: never matched.
    // mode 'add' presses "Add and continue" (remembers the key, so a later change is
    // caught); 'once' presses "Continue". Returns null when no prompt names the address.
    answerHostKey(address, mode) {
      // 'ask' finds the prompt and reads its fingerprint, and presses nothing.
      const label = { add: 'Add and continue', once: 'Continue', ask: null }[mode];
      if (label === undefined) throw new Error(`unknown host-key mode ${JSON.stringify(mode)}`);
      const want = String(address || '').trim();
      if (!want) throw new Error('address is empty');
      const prompts = [];
      for (const b of document.querySelectorAll('button')) {
        if ((b.textContent || '').trim() !== 'Add and continue') continue;
        let n = b;
        for (let i = 0; i < 12 && n.parentElement; i++) {
          n = n.parentElement;
          if (/can not be established/i.test(n.textContent || '')) break;
        }
        const t = n.textContent || '';
        const m = /authenticity of (\S+) can not be established/i.exec(t);
        if (!m || m[1] !== want) continue;
        const btn = label === null ? [null] : [...n.querySelectorAll('button')].filter(x => (x.textContent || '').trim() === label);
        if (btn.length !== 1) throw new Error(`host-key prompt has ${btn.length} "${label}" buttons; nothing was pressed`);
        const fp = /SHA256:\s*([A-Za-z0-9+\/=]+?)\s*Do you want/i.exec(t);
        prompts.push({ btn: btn[0], fingerprint: fp ? 'SHA256:' + fp[1] : null });
      }
      if (prompts.length === 0) return null;
      if (prompts.length > 1) throw new Error(`${prompts.length} host-key prompts name ${want}; nothing was pressed (answer them in Termius)`);
      if (label !== null) prompts[0].btn.click();
      return { address: want, fingerprint: prompts[0].fingerprint, pressed: label };
    },

    // Type this session's host password into its own terminal, for a sudo prompt the
    // server put there. The password is read and typed HERE, inside the renderer: it is
    // not in the return value, so it never crosses the CDP wire, never reaches the MCP
    // process and cannot reach the model. Same secret Termius already types to log in.
    typeHostPassword(id) {
      const sess = (state().terminal.all || {})[id];
      if (!sess) throw new Error('no such session');
      const host = sess.host;
      if (!host) throw new Error('this tab has no saved host (local tab?), so there is no saved password');
      // The session's host copy may be a plain redux object without the config getters,
      // so fall back to the Hosts entity -- but only to THE SAME record, matched on
      // local_id. A second saved host sharing a label and address is a different entry
      // with its own identity, and typing that one's password at this host's prompt
      // sends one machine's credential to another.
      const cands = [host];
      try {
        if (host.local_id) {
          for (const h of state().entities.hosts) {
            if (h !== host && h.local_id === host.local_id) cands.push(h);
          }
        }
      } catch (e) {}
      // The first candidate that carries an identity settles it. Looking past it for one
      // that happens to have a password is how a key-only host gets handed somebody
      // else's: refuse instead, and let the human deal with it.
      let ident = null;
      for (const c of cands) {
        const i = identityOf(c && c.ssh_config);
        if (i) { ident = i; break; }
      }
      if (!ident) throw new Error('no identity is attached to this host in Termius');
      if (!ident.password) throw new Error('Termius has no password saved for identity '
        + JSON.stringify(ident.label || ident.username || null) + ' (key-only login?)');
      const a = api(id);
      if (!a) throw new Error('terminal not found in Termius (neither mediator pool nor DOM) — switch to its tab once');
      a.terminal.input(ident.password + '\r');
      // Deliberately no password, and no length, in the result.
      return { typed: true, identity: ident.label || null };
    },

    input(id, data) {
      const a = api(id);
      if (!a) throw new Error('terminal not found in Termius (neither mediator pool nor DOM) — switch to its tab once');
      a.terminal.input(data);
      return true;
    },
  };
  return true;
})()
