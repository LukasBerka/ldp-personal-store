# In-browser demo (GitHub Pages)

A static build of the test console with a **real pod running inside the visitor's
browser tab**: the unchanged `ldp_personal_store` / `ldp_view_engine` / `ldp_common`
packages on [Pyodide](https://pyodide.org) (CPython compiled to WebAssembly). The pod
starts out pre-loaded with the thesis use-case data from `test_data/`. Nothing in the app
or in `testing_client/` is modified for it; everything demo-specific lives in this folder.

## How it works

```
testing_client (unchanged) ── fetch("https://pod.example/…")
        │  loader.js routes requests for the pod's origin to a worker
        ▼
pod-worker.js ── Pyodide ── bridge.py ── httpx.ASGITransport ── ldp_personal_store.main:app
                                                                 │
                                       LDP_STORAGE_ROOT=/pod/data (IDBFS → IndexedDB)
```

- **`build.sh`** starts the real pod (HTTPS, base URI `https://pod.example/`) and runs the
  unchanged `test_data/seed.sh` against it. It zips the resulting storage directory
  (`seed.zip`) and the three packages (`app.zip`). It then copies the console and adds two
  `<script>` tags to the published copy of its `index.html`, and writes `demo/config.js`
  with the seed's tokens and the package versions pinned in `uv.lock`.
- **`loader.js`** runs before the console's scripts. It points the console at the demo
  pod (`localStorage`) and replaces `window.fetch` so that requests to `https://pod.example`
  go to the worker. It holds a Web Lock so only one tab runs the pod, and shows the
  boot screen, the demo's tokens and a *Reset demo* button.
- **`pod-worker.js`** loads Pyodide, installs the pure-Python dependencies, mounts the
  storage root on IDBFS and seeds it on a first visit. It saves to IndexedDB shortly
  after every request; reads count too, because a consumer retrieval also writes counters
  and the access log.
- **`bridge.py`** imports the app and runs its lifespan. It answers each request over the
  same `httpx.ASGITransport` the bundled engine already uses to reach storage. The only
  change it makes is running sync handlers inline, because a browser has no threads.

`.example` is a reserved TLD, so `https://pod.example` can never reach a real host;
requests to it never leave the page.

## Persistence

Each visitor gets a private pod, kept in their browser's IndexedDB across reloads until
they clear site data, press *Reset demo*, or a new deployment ships different seed data.
Every build mints fresh tokens, so every deployment re-seeds visitors' pods. Safari
deletes the data after 7 days without a visit.

## Build locally

```sh
bash pages_demo/build.sh _site          # needs uv, curl, openssl
python3 -m http.server 8000 --directory _site
```

Serve it over `http://localhost` or HTTPS: Web Locks and module workers need a secure
context, so opening `index.html` as a file does not work.

## Deployment

`.github/workflows/pages.yml` builds and deploys on pushes to `master` and `demo/pages`.
One-time repository setup: **Settings → Pages → Source: GitHub Actions**. To deploy from
`demo/pages`, also allow that branch under **Settings → Environments → github-pages →
Deployment branches**; by default only the default branch may deploy.
