"""An open tab learns that the server was updated, as Sonarr's does.

A tab left open across an update keeps running the old JS. The bell gets a
new offer from the server, but the old notifications.js knows none of its
buttons and shows it without any. A notice that compares only the
frontend's files says nothing after a backend-only update - it is expected
after every deploy, as Sonarr does.

Now, the way Sonarr does it (VersionMiddleware, window.Sonarr.version,
SignalR's version message, AppUpdatedModal):

* the build id is version + commit + frontend hash (app_build_id);
* the page carries the build it was served with (<meta name="curatarr-build">);
* every /api answer names the server's build (x-curatarr-build);
* api() and the task stream's (re)connect hand it to noteBuild, which opens
  "Curatarr was updated" with Recent changes and Reload, once per tab.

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

from src.middleware import FrontendBuildMiddleware, app_build_id, frontend_build_id, index_html

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "frontend" / "js"

# ── the build id: version, commit, frontend ──────────────────────────────────
with tempfile.TemporaryDirectory() as d:
    base = Path(d)
    (base / "js").mkdir()
    (base / "js" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (base / "index.html").write_text("<html></html>", encoding="utf-8")
    a = frontend_build_id(base)
    check("the same files give the same frontend hash", frontend_build_id(base) == a and len(a) == 12)
    (base / "js" / "app.js").write_text("console.log(2)", encoding="utf-8")
    check("a changed file gives another hash", frontend_build_id(base) != a)
b1 = app_build_id({"version": "1.3.0", "short": "236567c"}, "4f2a91abcdef")
check("the build id is version + commit . frontend", b1 == "1.3.0+236567c.4f2a91")
check("...a backend-only update (new commit, same frontend) changes it",
      app_build_id({"version": "1.3.0", "short": "8a3ead0"}, "4f2a91abcdef") != b1)
check("...a frontend edit without a commit changes it too",
      app_build_id({"version": "1.3.0", "short": None}, "aaaaaa") != app_build_id({"version": "1.3.0", "short": None}, "bbbbbb"))

# ── the page carries the build it was served with ────────────────────────────
page = index_html("<!doctype html>\n<html>\n<head>\n<meta charset=\"UTF-8\">", b1)
check("index.html gets the build as a meta tag inside <head>",
      '<head>\n<meta name="curatarr-build" content="1.3.0+236567c.4f2a91">' in page)
check("...without a build the page is left as it is", index_html("<head>", "") == "<head>")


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
served = asyncio.run(main.serve_frontend()).body.decode("utf-8")
meta = re.search(r'<meta name="curatarr-build" content="([^"]+)">', served)
check("the app's header and the page it serves name the same build",
      _mw is not None and meta is not None and _mw.kwargs.get("build") == meta.group(1)
      and meta.group(1).endswith("." + frontend_build_id()[:6]))
direct = asyncio.run(main.catch_all("index.html")).body.decode("utf-8")
check(".../index.html asked for directly carries it too", meta is not None and meta.group(0) in direct)

# ── noteBuild: the page's build kept, a different one opens the notice ───────
api_src = (JS / "api.js").read_text(encoding="utf-8")
m = re.search(r"^const _REPO.*?^export function noteBuild\(.*?^\}\n", api_src, re.S | re.M)
note_fn = m.group(0).replace("export function", "function") if m else ""
m2 = re.search(r"^export async function api\(.*?^\}\n", api_src, re.S | re.M)
api_fn = m2.group(0).replace("export async function", "async function") if m2 else ""
act_src = (JS / "activity.js").read_text(encoding="utf-8")
m3 = re.search(r"^async function _openTaskStream\(.*?^\}\n", act_src, re.S | re.M)
stream_fn = m3.group(0) if m3 else ""
node = shutil.which("node")


def _run(js: str) -> dict:
    r = subprocess.run([node, "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
    if r.returncode:
        print(r.stderr[:800])
        return {}
    return json.loads(r.stdout.strip().splitlines()[-1])


check("noteBuild, api() and the stream opener found", bool(note_fn) and bool(api_fn) and bool(stream_fn))
if not node:
    print("  (node not installed - behavioural checks skipped)")
elif note_fn:
    res = _run("""
const seen = [], modals = [];
const document = {
  querySelector: s => s === 'meta[name="curatarr-build"]' ? {content: '1.3.0+aaaaaaa.111111'} : null,
  getElementById: id => id === 'app-updated-reload' ? modals[modals.length - 1].reload : null,
};
const location = {reload: () => seen.push('reloaded')};
const t = (k, p) => p ? k + ' ' + JSON.stringify(p) : k;
const esc = s => String(s);
function openModal(o) { modals.push({title: o.title, body: o.body, foot: o.foot, reload: {onclick: null}}); }
%s
const out = [noteBuild(''), noteBuild('1.3.0+aaaaaaa.111111'), noteBuild('1.3.1+bbbbbbb.222222'),
             noteBuild('1.3.2+ccccccc.333333')];
modals[0].reload.onclick();
console.log(JSON.stringify({out, modals: modals.map(m => ({title: m.title, body: m.body, foot: m.foot})), seen}));
""" % note_fn)
    out = res.get("out", [None] * 4)
    check("no header, or the build the page was served with: quiet", out[:2] == [False, False])
    modal = (res.get("modals") or [{}])[0]
    check("another build opens 'Curatarr was updated' with the new version and commit",
          out[2] is True and modal.get("title") == "app.updated_title"
          and '1.3.1 (bbbbbbb)' in modal.get("body", ""))
    check("...Recent changes compares the two commits on GitHub, Reload reloads",
          "compare/aaaaaaa...bbbbbbb" in modal.get("foot", "") and res.get("seen") == ["reloaded"])
    check("...shown once per tab, not on every later answer", out[3] is False and len(res.get("modals", [])) == 1)

if node and api_fn:
    res2 = _run("""
const noted = [];
function noteBuild(b) { noted.push(b); }
const API = '', state = {token: ''}, _SETUP_PATHS = [];
const authHeaders = () => ({}), _endsSession = () => false, sessionEnded = () => {};
const _drawn = j => j;   // api.js: the keyed texts, drawn in the UI language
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
""" % api_fn)
    check("api() hands every answer's build to noteBuild, failed answers too", res2.get("noted") == ["b200", "b500"])

if node and stream_fn:
    res3 = _run("""
const noted = [];
function noteBuild(b) { noted.push(b); }
const state = {token: 'tok', taskEventSource: null};
const localStorage = {getItem: () => null};
function _ticketFailed() {}
function sessionEnded() {}
globalThis.fetch = async () => ({status: 200, ok: true, headers: {get: k => k === 'x-curatarr-build' ? 'after-restart' : null},
  json: async () => ({ticket: 'x'}), text: async () => ''});
globalThis.EventSource = function () { return {close() {}, addEventListener() {}}; };
const document = {getElementById: () => null};
%s
(async () => { await _openTaskStream(); console.log(JSON.stringify({noted})); })();
""" % stream_fn)
    check("the task stream's (re)connect hands the server's build over at once, as SignalR's does",
          res3.get("noted") == ["after-restart"])

for loc in ("en", "de"):
    d = json.loads((ROOT / "frontend" / "i18n" / f"{loc}.json").read_text(encoding="utf-8"))
    check(f"the notice's text exists in {loc}",
          all(d.get(k) for k in ("app.updated_title", "app.updated_body", "app.recent_changes")))

check.done()
