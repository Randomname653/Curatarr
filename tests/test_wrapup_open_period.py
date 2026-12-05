"""A Wrap-Up card opens exactly what it names (bug 2026-12-01), and the page
opens on a fresh story until it was played.

"Your November is ready" on the chat landing opened the Wrap-Up on the
member's remembered tab instead: a Music tab picked last time stayed, the
card's month went to the Music wrap-up, which has no story (the custodian
writes the "all" one), so nothing played and the chip read "This month"
over last month's numbers. The card now opens on all media and that
period, plays the story it announced, loads once, and leaves the
remembered selection alone.

The sidebar does the same while a story is fresh (services/wrapup_shelf):
the first open in a tab goes to it instead of the remembered selection;
playing it tells the server, so the bell and the sidebar let it go. The
shelf row lists every written story.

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

PRELUDE = r"""
const calls = {api: [], post: [], play: 0};
const __store = {curatarr_wrapup: JSON.stringify({scope: 'music', period: 'month'})};
const localStorage = {getItem: k => __store[k] ?? null, setItem: (k, v) => { __store[k] = v; }};
const location = {hash: '#chat'};
const __els = {};
const __el = () => ({innerHTML: '', querySelector: () => null, querySelectorAll: () => [], classList: {add() {}}, contains: () => false});
const document = {activeElement: null, getElementById: id => (__els[id] ??= __el()), querySelector: () => null, querySelectorAll: () => []};
const window = {};
const REPLY = {scopes: ['all', 'music'], facts: {empty: true, eligible: false, tempo: {plays: 3}},
               story: {version: 1}, generating: null, fresh: null,
               shelf: [{key: 'year:2025', kind: 'year'}, {key: 'month:2025-11', kind: 'month'}]};
async function api(url, method, body) {
  if (method === 'POST') { calls.post.push([url, body]); return {ok: true}; }
  calls.api.push(url); return JSON.parse(JSON.stringify(REPLY));
}
const serverLabel = () => 'Plex', state = {};
const _busyStreaming = () => false, enterThread = () => {}, sendMessage = () => {};
const _bar = () => '', renderLedger = () => {};
const skeletonHtml = () => '<skeleton>', EL = '__el__', _errHtml = e => 'ERR ' + e, _errMsg = e => String(e);
const _posterImg = () => '', act = (name, ...a) => `data-action="${name}" data-args='${JSON.stringify(a)}'`;
const actOn = act, btnBusy = () => {}, btnDone = () => {}, countTo = () => {}, haptic = () => {}, toast = () => {};
const esc = s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const escAttr = esc, loc = () => 'en-US';
const periodLabel = p => 'PL:' + p.key, seasonLabel = k => k, playStory = () => { calls.play++; }, asOf = () => '';
const brandMarkHtml = () => '';
"""

CARD = r"""
const tick = () => new Promise(r => setTimeout(r, 0));
const html = () => document.getElementById('wrapup-content').innerHTML;
(async () => {
  const out = {};
  // from the chat landing: the route renders the view (nav.showView -> loadWrapup)
  openWrapupPeriod('month:2025-11');
  out.hash = location.hash; out.callsBeforeRoute = calls.api.length;
  await loadWrapup(); await tick();
  out.month = {url: calls.api[0], calls: calls.api.length, play: calls.play, html: html(),
               saved: JSON.parse(__store.curatarr_wrapup), posts: calls.post.slice()};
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

FRESH = r"""
const tick = () => new Promise(r => setTimeout(r, 0));
const html = () => document.getElementById('wrapup-content').innerHTML;
(async () => {
  const out = {};
  // the sidebar: the first open of the page in this tab, a fresh story waiting
  location.hash = '#wrapup';
  REPLY.fresh = 'month:2025-11';
  await loadWrapup(); await tick(); await tick();
  out.first = {urls: calls.api.slice(), play: calls.play, posts: calls.post.slice(), html: html(),
               saved: JSON.parse(__store.curatarr_wrapup)};
  // later opens in the same tab: the member's own choices, no redirect
  calls.api.length = 0; calls.play = 0;
  setWrapupScope('music'); await tick();
  out.later = {urls: calls.api.slice(), play: calls.play};
  console.log(JSON.stringify(out));
})();
"""

QUIET = r"""
const tick = () => new Promise(r => setTimeout(r, 0));
(async () => {
  location.hash = '#wrapup';
  REPLY.story = null;
  await loadWrapup(); await tick();
  console.log(JSON.stringify({urls: calls.api, play: calls.play, posts: calls.post}));
})();
"""

SLICED = r"""
const tick = () => new Promise(r => setTimeout(r, 0));
(async () => {
  location.hash = '#wrapup';
  REPLY.story = {version: 2, sliced_from: 'all', slides: []};
  await loadWrapup(); await tick();
  console.log(JSON.stringify({play: calls.play}));
})();
"""


def run(script: str) -> dict:
    body = re.sub(r"^import .*$", "", JS, flags=re.M).replace("export async function", "async function") \
        .replace("export function", "function")
    r = subprocess.run([node, "-"], input=i18n_js() + PRELUDE + body + script,
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        print(r.stderr[:1500])
    return json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 and r.stdout.strip() else {}


node = shutil.which("node")
if node:
    res = run(CARD)
    m = res.get("month") or {}
    check("the card navigates and leaves the load to the route (one request, not two racing)",
          res.get("hash") == "#wrapup" and res.get("callsBeforeRoute") == 0 and m.get("calls") == 1, res)
    check("the month card opens all media on its month, not the remembered Music tab",
          m.get("url") == "/api/wrapup?scope=all&period=month%3A2025-11", m.get("url"))
    check("...and plays the story it announced, even one that was seen before", m.get("play") == 1, m)
    check("...and tells the server it was played (the bell lets it go)",
          m.get("posts") == [["/api/wrapup/seen", {"period": "month:2025-11"}]], m.get("posts"))
    check("...a reload does not play it again", res.get("replay") == 1, res.get("replay"))
    check("the chip names the month the card opened, not 'This month'",
          "PL:month:2025-11" in m.get("html", "") and "This month" not in m.get("html", ""))
    check("the remembered selection is left as the member saved it",
          m.get("saved") == {"scope": "music", "period": "month"}, m.get("saved"))
    check("the shelf lists every written story, newest first, each one a play button",
          m.get("html", "").find("PL:year:2025") < m.get("html", "").find("PL:month:2025-11")
          and m.get("html", "").count("wu-shelf-item") == 2
          and """data-action="openWrapupPeriod" data-args='["month:2025-11"]'""" in m.get("html", ""))
    check("...and marks the one on screen", 'wu-shelf-item is-on' in m.get("html", ""))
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

    fr = run(FRESH)
    first = fr.get("first") or {}
    check("the sidebar's first open goes to the fresh story, on all media, and plays it",
          (first.get("urls") or [None])[-1] == "/api/wrapup?scope=all&period=month%3A2025-11"
          and len(first.get("urls") or []) == 2 and first.get("play") == 1, first)
    check("...tells the server, and marks the fresh one New on the shelf",
          first.get("posts") == [["/api/wrapup/seen", {"period": "month:2025-11"}]]
          and "is-new" in first.get("html", ""), first.get("posts"))
    check("...without overwriting the remembered selection",
          first.get("saved") == {"scope": "music", "period": "month"}, first.get("saved"))
    later = fr.get("later") or {}
    check("after that the member's own choices: no second redirect",
          later.get("urls") == ["/api/wrapup?scope=music&period=month%3A2025-11"] and later.get("play") == 0, later)

    q = run(QUIET)
    check("nothing fresh: one request on the remembered selection, nothing played, nothing marked",
          len(q.get("urls") or []) == 1 and "scope=music" in q["urls"][0] and q.get("play") == 0
          and q.get("posts") == [], q)
    sliced = run(SLICED)
    check("a story borrowed from all media (one medium's tab) does not play by itself",
          sliced.get("play") == 0, sliced)
else:
    print("  (node not installed - skipped)")

check.done()
