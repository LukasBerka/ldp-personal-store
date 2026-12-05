#!/usr/bin/env bash
# Assemble the static GitHub Pages demo: the test console plus a pod that runs in the
# visitor's browser (Pyodide), pre-loaded with the thesis use-case data.
#
# Usage: pages_demo/build.sh [OUT_DIR]        (default: _site/)
# Needs: uv, curl, openssl, bash.
#
# The seed data is produced by the real pod and the unchanged test_data/seed.sh: a pod
# is started with the demo's base URI, seeded over HTTPS, stopped, and its storage
# directory is zipped. The browser pod later boots from exactly that directory.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HERE="$ROOT/pages_demo"
OUT="${1:-$ROOT/_site}"

# The pod's virtual origin. .example is reserved (RFC 2606), so no real host can answer
# it; in the browser, requests to it never leave the page.
POD_HOST="pod.example"
POD_ORIGIN="https://$POD_HOST"
ADMIN_TOKEN="demo-owner-token"
PYODIDE_VERSION="314.0.8"
PORT=8443
# Pure-Python packages installed from PyPI at the versions uv.lock pins. pydantic stays
# whatever Pyodide ships, because it must match Pyodide's compiled pydantic-core.
PINNED=(fastapi starlette rdflib httpx pydantic-settings pyparsing python-dotenv)

WORK="$(mktemp -d)"
POD_PID=""
cleanup() {
  if [ -n "$POD_PID" ]; then kill "$POD_PID" 2>/dev/null || true; wait "$POD_PID" 2>/dev/null || true; fi
  rm -rf "$WORK"
}
trap cleanup EXIT

py() { uv run --project "$ROOT" python "$@"; }

echo "==> seeding a real pod at $POD_ORIGIN"
# MSYS2_ARG_CONV_EXCL matters only under Git Bash on Windows, which would otherwise
# rewrite /CN=... into a filesystem path.
MSYS2_ARG_CONV_EXCL='/CN=' openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
  -subj "/CN=$POD_HOST" -keyout "$WORK/key.pem" -out "$WORK/cert.pem" 2>/dev/null

# seed.sh calls plain curl; a curlrc points the demo hostname at the local pod.
printf 'connect-to = %s:443:127.0.0.1:%s\ninsecure\n' "$POD_HOST" "$PORT" > "$WORK/.curlrc"
cp "$WORK/.curlrc" "$WORK/_curlrc"
export CURL_HOME="$WORK"

(
  cd "$ROOT"
  LDP_ADMIN_TOKEN="$ADMIN_TOKEN" LDP_BASE_URI="$POD_ORIGIN/" LDP_STORAGE_ROOT="$WORK/data" \
  LDP_PORT="$PORT" LDP_TLS_MODE=required \
  LDP_SSL_KEYFILE="$WORK/key.pem" LDP_SSL_CERTFILE="$WORK/cert.pem" \
    exec uv run python -m ldp_personal_store.main
) > "$WORK/pod.log" 2>&1 &
POD_PID=$!

for _ in $(seq 60); do
  curl -fsS -o /dev/null "$POD_ORIGIN/health" 2>/dev/null && break
  sleep 1
done
curl -fsS -o /dev/null "$POD_ORIGIN/health" || { cat "$WORK/pod.log" >&2; exit 1; }

# A copy, so the run never overwrites a developer's own test_data/tokens.env.
cp -r "$ROOT/test_data" "$WORK/test_data"
ADMIN="$ADMIN_TOKEN" BASE="$POD_ORIGIN" bash "$WORK/test_data/seed.sh" > /dev/null

kill "$POD_PID"; wait "$POD_PID" 2>/dev/null || true; POD_PID=""
unset CURL_HOME

echo "==> assembling $OUT"
rm -rf "$OUT"
mkdir -p "$OUT/demo"
cp -r "$ROOT/testing_client/." "$OUT/"
rm -f "$OUT/README.md"
cp "$HERE/loader.js" "$HERE/pod-worker.js" "$HERE/bridge.py" "$OUT/demo/"

py - "$ROOT" "$WORK/data" "$OUT/demo" <<'PY'
import sys, zipfile
from pathlib import Path

root, data, out = map(Path, sys.argv[1:])

def pack(target: Path, base: Path, dirs: list[Path]) -> None:
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for d in dirs:
            for f in sorted(d.rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts:
                    z.write(f, f.relative_to(base).as_posix())

pack(out / "app.zip", root, [root / p for p in ("ldp_common", "ldp_personal_store", "ldp_view_engine")])
pack(out / "seed.zip", data.parent, [data])
PY

# shellcheck disable=SC1091
. "$WORK/test_data/tokens.env"
SEED_VERSION="$(py -c "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest()[:16])" "$OUT/demo/seed.zip")"

packages=""
for name in "${PINNED[@]}"; do
  version="$(awk -v n="$name" '$0 == "name = \"" n "\"" { getline; gsub(/version = |"/, ""); print; exit }' "$ROOT/uv.lock")"
  [ -n "$version" ] || { echo "ERROR: $name not found in uv.lock" >&2; exit 1; }
  packages+="\"$name==$version\", "
done

cat > "$OUT/demo/config.js" <<JS
window.LDP_DEMO = {
  podOrigin: "$POD_ORIGIN",
  adminToken: "$ADMIN_TOKEN",
  seedVersion: "$SEED_VERSION",
  pyodideVersion: "$PYODIDE_VERSION",
  packages: [${packages%, }],
  consumers: [
    { label: "UC1 colleague — schedule, schedule-window", token: "$COLLEAGUE_TOKEN" },
    { label: "UC2 family — album", token: "$FAMILY_TOKEN" },
    { label: "UC3 classmate — lecture-notes", token: "$CLASSMATE_TOKEN" },
    { label: "UC4 household — shopping-list", token: "$HOUSEHOLD_TOKEN" },
    { label: "UC5 review group — reading-list", token: "$REVIEW_GROUP_TOKEN" },
    { label: "Single-use — shopping-list (1 retrieval)", token: "$SINGLE_USE_TOKEN" },
  ],
};
JS

# The console itself is published unchanged apart from these two tags, which must run
# before its own scripts read localStorage.
py - "$OUT/index.html" <<'PY'
import sys
from pathlib import Path

page = Path(sys.argv[1])
html = page.read_text(encoding="utf-8")
tags = '<script src="demo/config.js"></script>\n  <script src="demo/loader.js"></script>\n  '
marker = '<link rel="stylesheet"'
assert html.count(marker) == 1, "index.html layout changed; update the injection point"
page.write_text(html.replace(marker, tags + marker), encoding="utf-8")
PY

echo "==> done: $OUT (seed $SEED_VERSION)"
