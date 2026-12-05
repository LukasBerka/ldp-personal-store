/* pod-worker.js — runs the pod off the main thread: Pyodide, the unchanged app, and its
 * storage directory kept in IndexedDB so a visitor's changes survive reloads.
 *
 * Protocol (postMessage):
 *   in : {type:'boot', config} · {type:'request', id, method, url, headers, body} · {type:'flush'}
 *   out: {type:'status', text} · {type:'ready'} · {type:'error', message}
 *        {type:'response', id, status, statusText, headers, body} | {type:'response', id, error}
 */

const MOUNT = '/pod';                 // IDBFS mount; also the name of its IndexedDB database
const DATA = MOUNT + '/data';         // LDP_STORAGE_ROOT (seed.zip unpacks to data/…)
const MARKER = MOUNT + '/seed-version';
const APP = '/home/pyodide/app';      // app source: re-fetched each boot, never persisted
const PERSIST_DELAY_MS = 250;

let pyodide = null;
let bridge = null;
let markReady, markFailed;
const ready = new Promise((resolve, reject) => { markReady = resolve; markFailed = reject; });
ready.catch(() => {});

self.onmessage = ({ data: msg }) => {
  if (msg.type === 'boot') boot(msg.config);
  else if (msg.type === 'request') serve(msg);
  else if (msg.type === 'flush') persistNow();
};

const status = (text) => self.postMessage({ type: 'status', text });
const asset = (name) => fetch(new URL(name, self.location.href)).then((r) => {
  if (!r.ok) throw new Error(`${name}: HTTP ${r.status}`);
  return r;
});

async function boot(cfg) {
  try {
    status('Downloading the Python runtime…');
    const { loadPyodide } = await import(`https://cdn.jsdelivr.net/pyodide/v${cfg.pyodideVersion}/full/pyodide.mjs`);
    pyodide = await loadPyodide();

    status('Installing packages…');
    await pyodide.loadPackage(['micropip', 'pydantic']);
    await pyodide.pyimport('micropip').install(pyodide.toPy(cfg.packages));

    status('Loading the pod source…');
    const [appZip, bridgeSrc] = await Promise.all([
      asset('app.zip').then((r) => r.arrayBuffer()),
      asset('bridge.py').then((r) => r.text()),
    ]);
    pyodide.FS.mkdirTree(APP);
    pyodide.unpackArchive(appZip, 'zip', { extractDir: APP });
    pyodide.FS.writeFile(APP + '/demo_bridge.py', bridgeSrc);
    pyodide.runPython(`import os, sys; sys.path.insert(0, ${JSON.stringify(APP)}); os.chdir(${JSON.stringify(APP)})`);

    status('Opening your saved pod…');
    await openStorage(cfg.seedVersion);

    status('Starting the pod…');
    bridge = pyodide.pyimport('demo_bridge');
    await bridge.start(pyodide.toPy({
      LDP_ADMIN_TOKEN: cfg.adminToken,
      LDP_BASE_URI: cfg.podOrigin + '/',
      LDP_STORAGE_ROOT: DATA,
    }));
    // Startup itself writes (the admin and engine token records); keep those too.
    persistNow();
    markReady();
    self.postMessage({ type: 'ready' });
  } catch (e) {
    markFailed(e);
    self.postMessage({ type: 'error', message: String(e && e.message || e) });
  }
}

// IndexedDB holds the visitor's pod between visits. It is (re)seeded on the first visit
// and whenever a new deployment ships different seed data, so the tokens the page offers
// always exist in the pod it is talking to.
async function openStorage(seedVersion) {
  const FS = pyodide.FS;
  FS.mkdirTree(MOUNT);
  FS.mount(FS.filesystems.IDBFS, {}, MOUNT);
  await syncfs(true);

  let current = null;
  try { current = FS.readFile(MARKER, { encoding: 'utf8' }); } catch { /* first visit */ }
  if (current === seedVersion) return;

  status('Loading the demo data…');
  const seedZip = await asset('seed.zip').then((r) => r.arrayBuffer());
  pyodide.runPython(`import shutil; shutil.rmtree(${JSON.stringify(DATA)}, ignore_errors=True)`);
  pyodide.unpackArchive(seedZip, 'zip', { extractDir: MOUNT });
  FS.writeFile(MARKER, seedVersion);
  await queueSync();
}

async function serve({ id, method, url, headers, body }) {
  try {
    await ready;
    const result = await bridge.handle(method, url, headers, body ? new Uint8Array(body) : null);
    const [status, statusText, pairs, content] = result.toJs();
    result.destroy();
    const bytes = content.slice();   // own copy, so its buffer can be transferred
    self.postMessage(
      { type: 'response', id, status, statusText, headers: pairs, body: bytes.buffer },
      [bytes.buffer],
    );
  } catch (e) {
    self.postMessage({ type: 'response', id, error: String(e && e.message || e) });
  }
  // Reads write too: a consumer retrieval bumps counters and appends to the access log.
  schedulePersist();
}

// ---- persistence: IDBFS keeps files in memory; syncfs(false) copies changes to IndexedDB.
// syncfs calls must never overlap, so they run strictly one after another.
let syncChain = Promise.resolve();
let persistTimer = null;

function syncfs(populate) {
  return new Promise((resolve, reject) =>
    pyodide.FS.syncfs(populate, (err) => (err ? reject(err) : resolve())));
}

function queueSync() {
  syncChain = syncChain.then(() => syncfs(false)).catch((e) => console.warn('demo pod: save failed', e));
  return syncChain;
}

function schedulePersist() {
  clearTimeout(persistTimer);
  persistTimer = setTimeout(() => { persistTimer = null; queueSync(); }, PERSIST_DELAY_MS);
}

function persistNow() {
  if (!pyodide || !bridge) return;
  clearTimeout(persistTimer);
  persistTimer = null;
  queueSync();
}
