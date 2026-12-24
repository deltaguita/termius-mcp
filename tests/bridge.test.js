// Tests for bridge.js, run against a fake Termius (React fibers + xterm buffer) in a vm.
//   node --test tests/
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'bridge.js'), 'utf8');
const plain = x => JSON.parse(JSON.stringify(x));

// ---- fake xterm -----------------------------------------------------------
const cell = (chars, width = 1) => ({ getChars: () => chars, getWidth: () => width });
const row = (cells, isWrapped = false) => ({
  isWrapped,
  length: cells.length,
  getCell: i => cells[i],
  translateToString: (trim, start = 0, end = cells.length) => {
    // like xterm: a width-0 cell (right half of a wide char) adds nothing; a width-1 empty cell is a space
    const s = cells.slice(start, end).map(c => (c.getWidth() === 0 ? '' : c.getChars() || ' ')).join('');
    return trim ? s.replace(/\s+$/, '') : s;
  },
});
const text = (s, wrapped = false, pad = 0) =>
  row([...s].map(c => cell(c)).concat(Array.from({ length: pad }, () => cell(' '))), wrapped);

function fakeTerminal(rows, cursorY = rows.length - 1, cursorX = 0) {
  const inputs = [];
  return {
    inputs,
    cols: 80,
    element: { id: 'el' },
    buffer: { active: { baseY: 0, cursorY, cursorX, length: rows.length, getLine: i => rows[i] } },
    input: d => inputs.push(d),
  };
}

// ---- fake Termius renderer --------------------------------------------------
function load({ terminals = {}, sessions = [], mounted = [], withPool = true, state = {}, hostsList = null, buttons = [], tabs = [], workspaces = {}, strip = null, screen = [] } = {}) {
  const mediatorMap = new Map(
    Object.entries(terminals).map(([id, t]) => [id, { terminalApi: { id, terminal: t } }]));
  const stripFiber = strip ? { memoizedProps: { tabs, onCloseTab: strip } } : null;
  const screenFiber = screen.reduceRight((sibling, stateNode) => ({ memoizedProps: null, stateNode, sibling }), stripFiber);
  const listFiber = hostsList ? { memoizedProps: null, stateNode: hostsList, sibling: screenFiber } : screenFiber;
  const poolFiber = { memoizedProps: { singletons: { mediatorPool: { mediatorMap } } }, sibling: listFiber };
  const storeFiber = {
    memoizedProps: {
      store: {
        getState: () => ({
          entities: { hosts: [], visibleIdentities: [], sshKeys: [], hardwareKeys: [], knownHosts: [], ...state.entities },
          terminal: { all: Object.fromEntries(sessions.map(s => [s.id, s])), tabs },
          workspace: { all: workspaces },
        }),
      },
    },
    child: withPool ? poolFiber : listFiber,
  };
  const root = { '__reactContainer$x': { memoizedProps: null, child: storeFiber } };
  const mountedEls = new Set(mounted.map(id => terminals[id].element));
  const document = {
    getElementById: id => (id === 'root' ? root : null),
    querySelectorAll: sel => (sel === 'button' ? buttons : []),
    contains: el => mountedEls.has(el),
  };
  // Map is shared with the sandbox: bridge.js does `instanceof Map`, which fails across realms.
  const ctx = vm.createContext({ window: {}, document, Node: class {}, Map, console,
    setTimeout, clearTimeout, setInterval, clearInterval });
  vm.runInContext(SOURCE, ctx);
  return ctx.window.__kc;
}

const SESSION = (id, extra = {}) => ({ id, title: 'T-' + id, connectionProtocol: 'local',
  connectionEstablished: true, isActive: false, ...extra });

// ---- secrets never leave the renderer ----------------------------------------
test('hosts() returns whitelisted fields only', () => {
  const kc = load({ state: { entities: { hosts: [{
    label: 'web-1', address: '10.0.0.5', os_name: 'linux', group: { label: 'prod' },
    tags: [{ label: 'cookie', secret: 'TAG-SECRET' }, 'plain', null],
    password: 'HOST-SECRET', privateKey: 'HOST-KEY',
    ssh_config: { port: 22, identity: { label: 'deploy', username: 'deploy',
      password: 'IDENT-SECRET', ssh_key: { label: 'k1', private_key: 'PEM-SECRET' } } },
    connectionPath: [{}, {}],
  }] } } });
  const out = JSON.stringify(kc.hosts());
  for (const s of ['HOST-SECRET', 'HOST-KEY', 'IDENT-SECRET', 'PEM-SECRET', 'TAG-SECRET']) assert.ok(!out.includes(s), s);
  assert.deepEqual(plain(kc.hosts()[0]), { label: 'web-1', address: '10.0.0.5', port: 22, group: 'prod',
    username: 'deploy', identity: 'deploy', auth: 'key', jump_hosts: 1, os: 'linux', tags: ['cookie', 'plain'] });
});

test('keychain() reports whether a password exists, never the password or key material', () => {
  const kc = load({ state: { entities: {
    visibleIdentities: [{ label: 'i1', username: 'u', password: 'IDENT-SECRET', ssh_key: { label: 'k1', private_key: 'PEM-SECRET' } }],
    sshKeys: [{ label: 'k1', private_key: 'PEM-SECRET', passphrase: 'PASS-SECRET' }],
    hardwareKeys: [{ label: 'yubi', pin: '1234' }],
    knownHosts: [{ hostnames: 'h', key: 'ssh-ed25519 AAAAKEYBODY' }],
  } } });
  const k = kc.keychain();
  const out = JSON.stringify(k);
  for (const s of ['IDENT-SECRET', 'PEM-SECRET', 'PASS-SECRET', '1234', 'AAAAKEYBODY']) assert.ok(!out.includes(s), s);
  assert.equal(k.identities[0].has_password, true);
  assert.equal(k.known_hosts[0].key_type, 'ssh-ed25519');
});

test('sessions() does not expose host credentials', () => {
  const t = fakeTerminal([text('$ ')]);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a', { host: { label: 'h', address: '1.2.3.4', password: 'SECRET' } })] });
  assert.ok(!JSON.stringify(kc.sessions()).includes('SECRET'));
});

// ---- finding terminals ------------------------------------------------------------
test('a tab that is not mounted in the DOM is still reachable through the mediator pool', () => {
  const t = fakeTerminal([text('hello')]);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a')], mounted: [] });
  const s = kc.sessions()[0];
  assert.deepEqual([s.rendered, s.mounted, s.via], [true, false, 'pool']);
  assert.deepEqual(plain(kc.read('a').lines), ['hello']);
  kc.input('a', 'ls');
  assert.deepEqual(t.inputs, ['ls']);
});

test('mounted tabs are reported as mounted', () => {
  const t = fakeTerminal([text('x')]);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a')], mounted: ['a'] });
  assert.equal(kc.sessions()[0].mounted, true);
});

test('unknown tab: read/scrollback/input all throw and nothing is typed', () => {
  const t = fakeTerminal([text('x')]);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a')] });
  for (const f of [() => kc.read('zzz'), () => kc.scrollback('zzz'), () => kc.input('zzz', 'rm')])
    assert.throws(f, /terminal not found/);
  assert.deepEqual(t.inputs, []);
});

test('input goes to the requested tab only', () => {
  const a = fakeTerminal([text('a')]), b = fakeTerminal([text('b')]);
  const kc = load({ terminals: { a, b }, sessions: [SESSION('a'), SESSION('b')] });
  kc.input('b', 'x');
  assert.deepEqual([a.inputs, b.inputs], [[], ['x']]);
});

test('a pool entry whose id does not match the requested id is not used', () => {
  const t = fakeTerminal([text('x')]);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a'), SESSION('b')] });
  // pool maps "a" -> terminalApi{id:"a"}; "b" is absent, so no cross-tab delivery
  assert.throws(() => kc.input('b', 'x'), /terminal not found/);
  assert.deepEqual(t.inputs, []);
});

test('no pool and nothing mounted: terminals are unreachable, not guessed', () => {
  const t = fakeTerminal([text('x')]);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a')], withPool: false });
  assert.equal(kc.sessions()[0].rendered, false);
  assert.throws(() => kc.input('a', 'x'), /terminal not found/);
});

// ---- reading rows --------------------------------------------------------------------
test('soft-wrapped rows are joined and keep real interior spaces', () => {
  const t = fakeTerminal([text('foo ', false), text('bar', true)]);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a')] });
  assert.deepEqual(plain(kc.read('a').lines), ['foo bar']);
});

test('the blank cell left when a wide char did not fit is dropped; the wide char is kept', () => {
  const r1 = row([cell('a'), cell('b'), cell('')]);                  // skipped cell at the row end
  const r2 = row([cell('中', 2), cell('', 0), cell('c')], true);     // wide char starts the next row
  const kc = load({ terminals: { a: fakeTerminal([r1, r2]) }, sessions: [SESSION('a')] });
  assert.deepEqual(plain(kc.read('a').lines), ['ab中c']);
});

test('the second half of a wide char (width 0, empty) is not mistaken for a skipped cell', () => {
  const r1 = row([cell('中', 2), cell('', 0)]);
  const r2 = row([cell('文', 2), cell('', 0)], true);
  const kc = load({ terminals: { a: fakeTerminal([r1, r2]) }, sessions: [SESSION('a')] });
  assert.deepEqual(plain(kc.read('a').lines), ['中文']);
});

test('read(id, from) starts at the given row and reports the cursor line', () => {
  const t = fakeTerminal([text('old'), text('$ ls'), text('out'), text('$ ')], 3);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a')] });
  const r = kc.read('a', 2);
  assert.deepEqual(plain(r.lines), ['out', '$']);   // trailing space trimmed
  assert.equal(r.prompt_row, 3);
  assert.equal(r.prompt_line, '$');
  assert.equal(r.cursor_row, 3);
});

test('read(id, from) never starts in the middle of a wrapped line', () => {
  const t = fakeTerminal([text('abc'), text('def', true), text('$ ')], 2);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a')] });
  assert.deepEqual(plain(kc.read('a', 1).lines), ['abcdef', '$']);
});

test('read() reports the text before the cursor, so a prompt can be told from output ending in %', () => {
  // "me@box % " with the cursor after the trailing space (col 9), padded to the row width
  const prompt = text('me@box % ', false, 20);
  const kc = load({ terminals: { a: fakeTerminal([prompt], 0, 9) }, sessions: [SESSION('a')] });
  const r = kc.read('a');
  assert.equal(r.before_cursor, 'me@box % ');
  assert.equal(r.cursor_x, 9);
  assert.equal(r.prompt_line, 'me@box %');      // trimmed; only before_cursor shows the space
});

test('read() before_cursor has no trailing space for a progress line', () => {
  const progress = text('Downloading... 45%', false, 20);
  const kc = load({ terminals: { a: fakeTerminal([progress], 0, 18) }, sessions: [SESSION('a')] });
  assert.equal(kc.read('a').before_cursor, 'Downloading... 45%');
});

test('before_cursor ignores text to the right of the cursor', () => {
  const line = text('me@box % ls', false, 5);
  const kc = load({ terminals: { a: fakeTerminal([line], 0, 9) }, sessions: [SESSION('a')] });
  assert.equal(kc.read('a').before_cursor, 'me@box % ');
});

// ---- connectHost --------------------------------------------------------------
let nextLocalId = 1;
const HOST = (label, extra = {}) => ({ local_id: nextLocalId++, label, address: '10.0.0.' + label.length, ssh_config: { port: 22 }, ...extra });
// The redux copy (state.entities.hosts) is plain data; the Hosts list holds the app's own
// Host instances. Model that: live copies are distinct objects with the same local_id.
function withList(hosts, liveHosts) {
  const calls = [];
  const live = liveHosts || hosts.map(h => ({ ...h, isLive: true }));
  const hostsList = { connectToHostsImpl: arg => calls.push(arg), props: { hosts: live } };
  return { calls, live, kc: load({ hostsList, state: { entities: { hosts } } }) };
}

test('connectHost opens the saved host in a tab of this window, never a new window', () => {
  const h = HOST('web-1', { identity_secret: 'PW-SECRET' });
  const { calls, live, kc } = withList([h, HOST('db-1')]);
  const r = plain(kc.connectHost('WEB-1', false));
  assert.equal(calls.length, 1);
  assert.equal(calls[0].hosts.length, 1);
  assert.equal(calls[0].hosts[0], live[0]); // the app's live instance, not the redux copy
  assert.equal(calls[0].newWindow, false);
  assert.equal(r.label, 'web-1');
  assert.ok(!JSON.stringify(r).includes('PW-SECRET'));
});

test('connectHost dryRun resolves the host and calls nothing', () => {
  const { calls, kc } = withList([HOST('web-1')]);
  assert.equal(kc.connectHost('web-1', true).dry_run, true);
  assert.equal(calls.length, 0);
});

test('connectHost refuses unknown, empty and duplicate labels without connecting', () => {
  const { calls, kc } = withList([HOST('web-1'), HOST('web-1'), HOST('db-1')]);
  assert.throws(() => kc.connectHost('10.0.0.9', false), /no saved host/);
  assert.throws(() => kc.connectHost('  ', false), /empty/);
  assert.throws(() => kc.connectHost('web-1', false), /2 saved hosts/);
  assert.equal(calls.length, 0);
});

test('connectHost refuses when the Hosts list has no live entry for the host', () => {
  const { calls, kc } = withList([HOST('web-1')], []);
  assert.throws(() => kc.connectHost('web-1', false), /0 live entries/);
  assert.throws(() => kc.connectHost('web-1', true), /0 live entries/);
  assert.equal(calls.length, 0);
});

test('connectHost fails clearly when the hosts list is not mounted', () => {
  const kc = load({ state: { entities: { hosts: [HOST('web-1')] } } });
  assert.throws(() => kc.connectHost('web-1', false), /hosts list not found/);
});


// ---- answerHostKey ------------------------------------------------------------
// A prompt = a container holding the message and three buttons, like Termius' DOM.
function prompt(address, { fp = 'YYDEmmEzEunsZXdgoxhAOVGGwCqfIEaLNmr1zsIhu+A', head = 'The authenticity of %A can not be established.' } = {}) {
  const pressed = [];
  const box = { textContent: '', parentElement: null, _b: [] };
  const mk = name => { const b = { textContent: name, parentElement: box, click: () => pressed.push(name) }; return b; };
  box._b = ['Close', 'Continue', 'Add and continue'].map(mk);
  box.querySelectorAll = () => box._b;
  box.textContent = `Are you sure you want to connect?${head.replace('%A', address)}RSA fingerprint is SHA256:${fp}Do you want to add it to the list of known hosts?CloseContinueAdd and continue`;
  return { box, pressed, buttons: box._b };
}

test('answerHostKey presses "Add and continue" for the prompt naming the address and returns the fingerprint', () => {
  const p = prompt('10.0.0.1');
  const kc = load({ buttons: p.buttons });
  const r = plain(kc.answerHostKey('10.0.0.1', 'add'));
  assert.deepEqual(p.pressed, ['Add and continue']);
  assert.equal(r.fingerprint, 'SHA256:YYDEmmEzEunsZXdgoxhAOVGGwCqfIEaLNmr1zsIhu+A');
});

test('answerHostKey "once" presses Continue, an unknown mode presses nothing', () => {
  const p = prompt('10.0.0.1');
  const kc = load({ buttons: p.buttons });
  kc.answerHostKey('10.0.0.1', 'once');
  assert.deepEqual(p.pressed, ['Continue']);
  assert.throws(() => kc.answerHostKey('10.0.0.1', 'always'), /unknown host-key mode/);
  assert.deepEqual(p.pressed, ['Continue']);
});

test('answerHostKey "ask" returns the fingerprint and presses nothing', () => {
  const p = prompt('10.0.0.1');
  const kc = load({ buttons: p.buttons });
  const r = plain(kc.answerHostKey('10.0.0.1', 'ask'));
  assert.deepEqual(p.pressed, []);
  assert.equal(r.pressed, null);
  assert.equal(r.fingerprint, 'SHA256:YYDEmmEzEunsZXdgoxhAOVGGwCqfIEaLNmr1zsIhu+A');
});

test('answerHostKey ignores a prompt for another address and returns null', () => {
  const p = prompt('10.0.0.9');
  const kc = load({ buttons: p.buttons });
  assert.equal(kc.answerHostKey('10.0.0.1', 'add'), null);
  assert.deepEqual(p.pressed, []);
});

test('answerHostKey never answers a changed-key warning', () => {
  const p = prompt('10.0.0.1', { head: 'WARNING: REMOTE HOST IDENTIFICATION FOR %A HAS CHANGED!' });
  const kc = load({ buttons: p.buttons });
  assert.equal(kc.answerHostKey('10.0.0.1', 'add'), null);
  assert.deepEqual(p.pressed, []);
});

test('answerHostKey refuses when two prompts name the same address', () => {
  const a = prompt('10.0.0.1'), b = prompt('10.0.0.1');
  const kc = load({ buttons: [...a.buttons, ...b.buttons] });
  assert.throws(() => kc.answerHostKey('10.0.0.1', 'add'), /2 host-key prompts/);
  assert.deepEqual([...a.pressed, ...b.pressed], []);
});

test('answerHostKey with only the other prompt present answers just that one', () => {
  const a = prompt('10.0.0.1'), b = prompt('10.0.0.2');
  const kc = load({ buttons: [...a.buttons, ...b.buttons] });
  kc.answerHostKey('10.0.0.2', 'add');
  assert.deepEqual(a.pressed, []);
  assert.deepEqual(b.pressed, ['Add and continue']);
});

// ---- closeTab ------------------------------------------------------------------
test('closeTab passes the tab id, not the session id, to the tab strip', () => {
  const closed = [];
  const kc = load({ tabs: [{ id: 'tab-1', terminalId: 'a' }, { id: 'tab-2', terminalId: 'b' }], strip: t => closed.push(t) });
  assert.deepEqual(plain(kc.closeTab('b')), { id: 'b' });
  assert.deepEqual(closed, ['tab-2']);
});

test('closeTab refuses an unknown session and one inside a split view', () => {
  const closed = [];
  const tabs = [{ id: 'tab-1', terminalId: 'a' }];
  const kc = load({ tabs, strip: t => closed.push(t), workspaces: { w: { panes: ['tab-1', 'tab-9'] } } });
  assert.throws(() => kc.closeTab('zzz'), /0 Termius tabs/);
  assert.throws(() => kc.closeTab('a'), /split view/);
  assert.throws(() => load({ tabs }).closeTab('a'), /tab strip not found/);
  assert.deepEqual(closed, []);
});

// ---- typeHostPassword: types the secret, never returns it --------------------
const PW_HOST = { local_id: 'h1', label: 'web-1', address: '10.0.0.5',
  ssh_config: { identity: { label: 'sre-wells', username: 'sre-wells', password: 'VAULT-SECRET' } } };

test('typeHostPassword types the saved password into the tab and returns no secret', () => {
  const t = fakeTerminal([text('[sudo] kcsudo-abc:')]);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a', { host: PW_HOST })],
    state: { entities: { hosts: [PW_HOST] } } });
  const out = kc.typeHostPassword('a');
  assert.deepEqual(t.inputs, ['VAULT-SECRET\r']);           // typed inside the renderer
  assert.ok(!JSON.stringify(out).includes('VAULT-SECRET')); // not in the result
  assert.equal(out.identity, 'sre-wells');
  assert.ok(!('chars' in out) && !('length' in out));       // not even its length
});

test('typeHostPassword falls back to the Hosts entity when the session copy has no config', () => {
  const t = fakeTerminal([text('kcsudo-abc:')]);
  const bare = { local_id: 'h1', label: 'web-1', address: '10.0.0.5' };
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a', { host: bare })],
    state: { entities: { hosts: [PW_HOST] } } });
  kc.typeHostPassword('a');
  assert.deepEqual(t.inputs, ['VAULT-SECRET\r']);
});

test('typeHostPassword refuses a key-only host instead of typing something wrong', () => {
  const keyOnly = { local_id: 'h2', label: 'k-1', address: '10.0.0.6',
    ssh_config: { identity: { label: 'keyguy', ssh_key: { label: 'k1' } } } };
  const t = fakeTerminal([text('kcsudo-abc:')]);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a', { host: keyOnly })],
    state: { entities: { hosts: [keyOnly] } } });
  assert.throws(() => kc.typeHostPassword('a'), /no password saved/);
  assert.deepEqual(t.inputs, []);
});

test('typeHostPassword never takes the password of a twin host record', () => {
  // Two saved hosts, same label and address, different records: one logs in with a key,
  // the other is a root account with a password. The key-only tab must get neither.
  const keyOnly = { local_id: 'h3', label: 'db', address: '10.0.0.9',
    ssh_config: { identity: { label: 'deploy', ssh_key: { label: 'k1' } } } };
  const twin = { local_id: 'h4', label: 'db', address: '10.0.0.9',
    ssh_config: { identity: { label: 'root-admin', password: 'ROOT-SECRET' } } };
  const t = fakeTerminal([text('kcsudo-abc')]);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a', { host: keyOnly })],
    state: { entities: { hosts: [keyOnly, twin] } } });
  assert.throws(() => kc.typeHostPassword('a'), /no password saved/);
  assert.deepEqual(t.inputs, []);
});

test('typeHostPassword will not borrow an identity from a twin host record', () => {
  // The dangerous shape of the fallback: the session's own copy carries no ssh_config at
  // all, and a different saved host happens to share its label and address. Matching on
  // anything but local_id hands this tab the other host's root password.
  const bare = { local_id: 'h5', label: 'db', address: '10.0.0.9' };
  const twin = { local_id: 'h6', label: 'db', address: '10.0.0.9',
    ssh_config: { identity: { label: 'root-admin', password: 'ROOT-SECRET' } } };
  const t = fakeTerminal([text('kcsudo-abc')]);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a', { host: bare })],
    state: { entities: { hosts: [bare, twin] } } });
  assert.throws(() => kc.typeHostPassword('a'), /no identity/);
  assert.deepEqual(t.inputs, []);
});

test('typeHostPassword refuses a local tab with no saved host', () => {
  const t = fakeTerminal([text('$ ')]);
  const kc = load({ terminals: { a: t }, sessions: [SESSION('a')] });
  assert.throws(() => kc.typeHostPassword('a'), /no saved host/);
  assert.deepEqual(t.inputs, []);
});

test('typeHostPassword refuses an unknown session', () => {
  const kc = load({ terminals: {}, sessions: [] });
  assert.throws(() => kc.typeHostPassword('zz'), /no such session/);
});

// ---- SFTP --------------------------------------------------------------------
// The remote side as Termius shows it: bare-string rejections, attributes on getters, a
// rename that never replaces, and calls that never settle once the connection is gone.
const { Readable, Writable } = require('node:stream');
function remoteFs(files, opts = {}) {
  const attrs = f => ({ size: f.data.length, mode: f.mode, isDirectory: () => !!f.dir, isFile: () => !f.dir });
  const hangs = () => new Promise(() => {});
  const c = {
    files, opts, log: [],
    getAttrs: async p => { if (opts.dropped) return hangs(); if (!files[p]) throw 'No such file'; return attrs(files[files[p].link || p]); },
    realpath: async p => (files[p] && files[p].link) || p,
    rename: async (a, b) => {
      c.log.push(`rename ${a} ${b}`);
      if (opts.failRename && opts.failRename(a, b)) throw 'Failure';
      if (files[b]) throw 'Failure';
      files[b] = files[a]; delete files[a];
    },
    unlink: async p => { if (!files[p]) throw 'No such file'; delete files[p]; },
    chmod: async (p, m) => { files[p].mode = m; },
    createReadStream: p => Readable.from([files[p].data]),
    createWriteStream: (p, { mode }) => {
      if (opts.denied) { const w = new Writable({ write() {} }); w.close = () => {}; setTimeout(() => w.emit('error', 'Permission denied'), 1); return w; }
      files[p] = { data: Buffer.alloc(0), mode };
      const w = new Writable({ write(d, e, cb) { if (opts.stall) return; if (!opts.lossy) files[p].data = Buffer.concat([files[p].data, d]); cb(); } });
      w.close = () => w.destroy();
      return w;
    },
  };
  return c;
}
function sftp(files, opts = {}, pane = {}) {
  const remote = remoteFs(files, opts);
  const local = remoteFs({ '/l': { data: Buffer.from('new data'), mode: 0o600 } });
  const closed = [];
  const right = { props: { sftpContainerId: 'right', host: { label: 'web-1', address: '10.0.0.5', password: 'HOST-SECRET' } },
    state: { connectedHostName: 'web-1' }, session: { client: remote }, getSftpContainerChangedFiles: () => [],
    handleCloseConnection: () => closed.push('right'), ...pane };
  const panel = { sftpSessionLeft: null, tempLoaderSession: { client: local } };
  const kc = load({ screen: [panel, right] });
  const go = async (o = {}) => {
    kc.sftpStart({ token: 't', side: 'right', label: 'web-1', dir: 'put', local: '/l', remote: '/r', size: 8, mode: null,
      overwrite: false, maxBytes: 100, idleMs: 300, ...o });
    if (o.cancel) kc.sftpCancel('t');
    for (;;) { const j = plain(kc.sftpJob('t')); if (j.state !== 'running') return j; await new Promise(r => setTimeout(r, 10)); }
  };
  return { kc, remote, local, closed, go, right };
}

test('sftp put writes beside the target and renames; nothing else is left', async () => {
  const s = sftp({});
  const j = await s.go({ mode: 0o755 });
  assert.equal(j.state, 'done', j.error);
  assert.deepEqual(Object.keys(s.remote.files), ['/r']);
  assert.equal(String(s.remote.files['/r'].data), 'new data');
  assert.equal(s.remote.files['/r'].mode, 0o755);
  assert.deepEqual(s.remote.log, ['rename /r.kc-t.part /r']);
  assert.equal(plain(s.kc.sftpJob('t')).state, 'lost');           // reported once, then forgotten
});

test('sftp put refuses an existing file, and replaces it through a symlink when told to', async () => {
  const s = sftp({ '/r': { data: Buffer.from('x'), mode: 0o777, link: '/real' }, '/real': { data: Buffer.from('old'), mode: 0o640 } });
  assert.match((await s.go()).error, /already exists/);
  assert.equal(String(s.remote.files['/real'].data), 'old');
  const j = await s.go({ overwrite: true });
  assert.ok(j.state === 'done' && j.replaced && j.path === '/real', j.error);
  assert.equal(String(s.remote.files['/real'].data), 'new data');
  assert.equal(s.remote.files['/real'].mode, 0o640);              // the old file's mode
  assert.deepEqual(Object.keys(s.remote.files), ['/r', '/real']);
});

test('a failed swap puts the old file back', async () => {
  const s = sftp({ '/r': { data: Buffer.from('old'), mode: 0o600 } }, { failRename: a => a.endsWith('.part') });
  const j = await s.go({ overwrite: true });
  assert.ok(j.state === 'failed' && j.previous === null);
  assert.deepEqual(Object.keys(s.remote.files), ['/r']);
  assert.equal(String(s.remote.files['/r'].data), 'old');
});

test('if the old file cannot be put back either, its new name is reported', async () => {
  const s = sftp({ '/r': { data: Buffer.from('old'), mode: 0o600 } }, { failRename: (a, b) => b === '/r' });
  const j = await s.go({ overwrite: true });
  assert.equal(j.previous, '/r.kc-t.old');
  assert.equal(String(s.remote.files['/r.kc-t.old'].data), 'old');
});

test('denied, stalled, short, cancelled and dropped uploads fail and leave no part file', async () => {
  for (const [opts, o, why] of [[{ denied: true }, {}, /Permission denied/], [{ stall: true }, {}, /no data moved/],
    [{ lossy: true }, {}, /0 of 8 bytes/], [{}, { cancel: true }, /cancelled/], [{ dropped: true }, {}, /no answer in 0\.3s/]]) {
    const s = sftp({}, opts);
    const j = await s.go(o);
    assert.equal(j.state, 'failed');
    assert.match(j.error, why);
    assert.deepEqual([Object.keys(s.remote.files), j.left], [[], []]);
  }
});

test('sftp get checks what it is about to read', async () => {
  const s = sftp({ '/r': { data: Buffer.from('remote'), mode: 0o600 }, '/d': { data: Buffer.alloc(0), dir: true } });
  assert.equal((await s.go({ dir: 'get', local: '/out' })).bytes, 6);
  assert.equal(String(s.local.files['/out'].data), 'remote');
  assert.match((await s.go({ dir: 'get', maxBytes: 5 })).error, /over max_bytes/);
  assert.match((await s.go({ dir: 'get', remote: '/none' })).error, /no such file/);
  assert.match((await s.go({ dir: 'get', remote: '/d' })).error, /is a directory/);
});

test('panes: only whitelisted fields, only an empty one is filled, only the named one is closed', () => {
  const s = sftp({});
  assert.ok(!JSON.stringify(s.kc.sftpPanes()).includes('HOST-SECRET'));
  assert.equal(s.kc.sftpPanes()[0].connected, true);
  assert.throws(() => s.kc.sftpOpen('web-1'), /both SFTP panes are in use/);
  assert.throws(() => s.kc.sftpClose('right', 'db-1'), /no longer holds/);
  s.kc.sftpClose('right', 'web-1');
  assert.deepEqual(s.closed, ['right']);
  const edited = sftp({}, {}, { getSftpContainerChangedFiles: () => [1] });
  assert.throws(() => edited.kc.sftpClose('right', 'web-1'), /unsaved/);
  const gone = sftp({}, {}, { session: null });
  assert.equal(gone.kc.sftpPanes()[0].connected, false);
  assert.throws(() => gone.kc.sftpStart({ side: 'right', label: 'web-1' }), /has dropped/);
});
