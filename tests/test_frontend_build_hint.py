"""An open tab learns that the server now ships another frontend.

2026-12-01: a tab left open across an update kept running the old JS. The
bell got the new embedding offer from the server, but the old
notifications.js knew none of its buttons and showed it without any. The
server now names its frontend build on every /api answer
(``x-curatarr-build``, FrontendBuildMiddleware); api() keeps the first build
it sees and offers a reload once when a later answer names another, as the
*arr apps do.

    python tests/test_frontend_build_hint.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from src.middleware import FrontendBuildMiddleware, frontend_build_id

ROOT = Path(__file__).resolve().parents[1]

# ── the build id follows the files, not the clock ────────────────────────────
with tempfile.TemporaryDirectory() as d:
    base = Path(d)
    (base / "js").mkdir()
    (base / "js" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (base / "index.html").write_text("<html></html>", encoding="utf-8")
    a = frontend_build_id(base)
    check("the same files give the same build", frontend_build_id(base) == a and len(a) == 12)
    (base / "js" / "app.js").write_text("console.log(2)", encoding="utf-8")
    check("a changed file gives another build", frontend_build_id(base) != a)
check("the shipped frontend has a build id", len(frontend_build_id()) == 12)


# ── the header: on /api answers only ─────────────────────────────────────────
async def _headers(path: str, build: str = "abc123") -> dict:
    sent = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    async def send(msg):
        sent.append(msg)

    await FrontendBuildMiddleware(app, build=build)({"type": "http", "path": path}, None, send)
    return dict(sent[0]["headers"])


check("an /api answer names the build", asyncio.run(_headers("/api/system/notifications")).get(b"x-curatarr-build") == b"abc123")
check("...static files do not (they are no-cache already)", b"x-curatarr-build" not in asyncio.run(_headers("/js/app.js")))
check("...and no build id, no header", b"x-curatarr-build" not in asyncio.run(_headers("/api/x", build="")))
import src.main as main  # noqa: E402
_mw = next((m for m in main.app.user_middleware if m.cls is FrontendBuildMiddleware), None)
check("the app installs the middleware with the shipped build",
      _mw is not None and _mw.kwargs.get("build") == frontend_build_id())

# ── api(): first build kept, a different one offers a reload, once ───────────
src = (ROOT / "frontend" / "js" / "api.js").read_text(encoding="utf-8")
m = re.search(r"^let _build = null.*?\n\}\n", src, re.S | re.M)
fn = m.group(0).replace("export function", "function") if m else ""
m2 = re.search(r"^export async function api\(.*?^\}\n", src, re.S | re.M)
api_fn = m2.group(0).replace("export async function", "async function") if m2 else ""
node = shutil.which("node")
if not node or not fn or not api_fn:
    check("noteBuild and api() found in api.js", bool(fn) and bool(api_fn))
    print("  (node not installed - behavioural checks skipped)")
else:
    js = """
const toasts = [];
const t = k => k;
const location = {reload: () => toasts.push('reloaded')};
function toast(text, kind, opts) { toasts.push({text, title: opts.title, labels: opts.actions.map(a => a.label)}); opts.actions[0].onClick(); }
%s
const out = [noteBuild(''), noteBuild('a1'), noteBuild('a1'), noteBuild('b2'), noteBuild('c3')];
console.log(JSON.stringify({out, toasts}));
""" % fn
    r = subprocess.run([node, "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
    res = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else {}
    if r.returncode:
        print(r.stderr[:600])
    check("no header and the first build: quiet", res.get("out", [])[:3] == [False, False, False])
    check("a new build: one toast with Reload and Not now; Reload reloads",
          res.get("out", [None] * 5)[3] is True and len(res.get("toasts", [])) == 2
          and res["toasts"][0]["labels"] == ["common.reload", "common.not_now"]
          and res["toasts"][1] == "reloaded")
    check("...asked once per tab, not on every later answer", res.get("out", [None] * 5)[4] is False)
    # api() itself hands every answer's header over, ok or not.
    js2 = """
const noted = [];
function noteBuild(b) { noted.push(b); }
const API = '', state = {token: ''}, _SETUP_PATHS = [];
const authHeaders = () => ({}), _endsSession = () => false, sessionEnded = () => {};
const localStorage = {setItem() {}};
let status = 200;
globalThis.fetch = async () => ({status, ok: status < 400, headers: {get: k => k === 'x-curatarr-build' ? 'b' + status : null},
  json: async () => ({}), text: async () => 'x', clone() { return this; }});
%s
(async () => {
  await api('/api/a');
  status = 500;
  try { await api('/api/b'); } catch (e) {}
  console.log(JSON.stringify({noted}));
})();
""" % api_fn
    r2 = subprocess.run([node, "-"], input=js2, capture_output=True, text=True, encoding="utf-8", timeout=30)
    if r2.returncode:
        print(r2.stderr[:600])
    res2 = json.loads(r2.stdout.strip().splitlines()[-1]) if r2.returncode == 0 else {}
    check("api() hands every answer's build to noteBuild, failed answers too",
          res2.get("noted") == ["b200", "b500"])
for loc in ("en", "de"):
    d = json.loads((ROOT / "frontend" / "i18n" / f"{loc}.json").read_text(encoding="utf-8"))
    check(f"the hint's text exists in {loc}", bool(d.get("app.updated_title")) and bool(d.get("app.updated_body")))

check.done()
