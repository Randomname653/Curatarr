"""A Wrap-Up card opens exactly what it names (bug 2026-12-01).

"Your November is ready" on the chat landing opened the Wrap-Up on the
member's remembered tab instead: a Music tab picked last time stayed, the
card's month went to the Music wrap-up, which has no story (the custodian
writes the "all" one), so nothing played and the chip read "This month"
over last month's numbers. The card now opens on all media and that
period, plays the story it announced, loads once, and leaves the
remembered selection alone.

frontend/js/wrapup.js runs in node with its imports stubbed (like
tests/test_wrapup_story_mode.py).

    python tests/test_wrapup_open_period.py
"""
from _harness import check  # noqa: I001 - first: temp stores
from _i18n_js import i18n_js  # noqa: E402

import json
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "frontend/js/wrapup.js").read_text(encoding="utf-8")

node = shutil.which("node")
if node:
    body = re.sub(r"^import .*$", "", JS, flags=re.M).replace("export async function", "async function") \
        .replace("export function", "function")
    harness = i18n_js() + r"""
const calls = {api: [], play: 0};
const __store = {curatarr_wrapup: JSON.stringify({scope: 'music', period: 'month'})};
const localStorage = {getItem: k => __store[k] ?? null, setItem: (k, v) => { __store[k] = v; }};
const location = {hash: '#chat'};
const __els = {};
const __el = () => ({innerHTML: '', querySelector: () => null, querySelectorAll: () => [], classList: {add() {}}});
const document = {getElementById: id => (__els[id] ??= __el()), querySelector: () => null, querySelectorAll: () => []};
const window = {};
const REPLY = {scopes: ['all', 'music'], facts: {empty: true, eligible: false, tempo: {plays: 3}},
               story: {version: 1}, generating: null};
async function api(url) { calls.api.push(url); return JSON.parse(JSON.stringify(REPLY)); }
const serverLabel = () => 'Plex', state = {};
const _busyStreaming = () => false, enterThread = () => {}, sendMessage = () => {};
const _bar = () => '', renderLedger = () => {};
const skeletonHtml = () => '<skeleton>', EL = '__el__', _errHtml = e => 'ERR ' + e, _errMsg = e => String(e);
const _posterImg = () => '', act = (name, ...a) => `data-action="${name}" data-args='${JSON.stringify(a)}'`;
const actOn = act, btnBusy = () => {}, btnDone = () => {}, countTo = () => {}, haptic = () => {}, toast = () => {};
const esc = s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const escAttr = esc, loc = () => 'en-US';
const periodLabel = p => 'PL:' + p.key, seasonLabel = k => k, playStory = () => { calls.play++; };
const brandMarkHtml = () => '';
""" + body + r"""
const tick = () => new Promise(r => setTimeout(r, 0));
const html = () => document.getElementById('wrapup-content').innerHTML;
(async () => {
  const out = {};
  // from the chat landing: the route renders the view (nav.showView -> loadWrapup)
  openWrapupPeriod('month:2025-11');
  out.hash = location.hash; out.callsBeforeRoute = calls.api.length;
  await loadWrapup(); await tick();
  out.month = {url: calls.api[0], calls: calls.api.length, play: calls.play, html: html(),
               saved: JSON.parse(__store.curatarr_wrapup)};
  // a reload of the page (Retry, a language switch) does not play it again
  await loadWrapup();
  out.replay = calls.play;
  // already on the Wrap-Up: the card loads in place, once
  calls.api.length = 0; calls.play = 0; location.hash = '#wrapup';
  openWrapupPeriod('year:2025'); await tick();
  out.year = {url: calls.api[0], calls: calls.api.length, play: calls.play};
  // the week card shows the week; there is no week story to play
  calls.api.length = 0; calls.play = 0;
  openWrapupPeriod('week:2025-W45'); await tick();
  out.week = {url: calls.api[0], play: calls.play, html: html()};
  // the chip goes back to the current month
  calls.api.length = 0;
  openWrapupPeriod('month:2025-11'); await tick();
  setWrapupPeriod('month'); await tick();
  out.back = {url: calls.api[calls.api.length - 1], html: html()};
  console.log(JSON.stringify(out));
})();
"""
    r = subprocess.run([node, "-"], input=harness, capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        print(r.stderr[:1500])
    res = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 and r.stdout.strip() else {}
    m = res.get("month") or {}
    check("the card navigates and leaves the load to the route (one request, not two racing)",
          res.get("hash") == "#wrapup" and res.get("callsBeforeRoute") == 0 and m.get("calls") == 1, res)
    check("the month card opens all media on its month, not the remembered Music tab",
          m.get("url") == "/api/wrapup?scope=all&period=month%3A2025-11", m.get("url"))
    check("...and plays the story it announced, even one that was seen before", m.get("play") == 1, m)
    check("...a reload does not play it again", res.get("replay") == 1, res.get("replay"))
    check("the chip names the month the card opened, not 'This month'",
          "PL:month:2025-11" in m.get("html", "") and "This month" not in m.get("html", ""))
    check("the remembered selection is left as the member saved it",
          m.get("saved") == {"scope": "music", "period": "month"}, m.get("saved"))
    y = res.get("year") or {}
    check("already on the Wrap-Up: the year card loads in place, once, and plays",
          y == {"url": "/api/wrapup?scope=all&period=year%3A2025", "calls": 1, "play": 1}, y)
    w = res.get("week") or {}
    check("the week card shows its week without a story to play",
          w.get("url") == "/api/wrapup?scope=all&period=week%3A2025-W45" and w.get("play") == 0
          and "PL:week:2025-W45" in w.get("html", ""), w)
    b = res.get("back") or {}
    check("a click on the named chip goes back to this month",
          "This month" in b.get("html", "") and "month%3A2025-11" not in (b.get("url") or ""), b)
else:
    print("  (node not installed - skipped)")

check.done()
