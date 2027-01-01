"""Accessibility and navigation: the last UI/UX items of the silent-failure sweep
(docs/SILENT_FAILURE_SWEEP_2026_10.md, row "UI/UX").

  * #messages had no live region: a new reply was never announced. It is a
    role="log" (polite, additions); a streaming reply is aria-busy until it
    is complete, and a repaint (thread switch, restored history) is quiet
  * modals returned focus but did not trap it: Tab walked out of an open
    dialog into the page behind. ui.trapFocus cycles Tab/Shift+Tab inside
    the open dialog (openModal's or the onboarding overlay)
  * only Settings panes were in the hash; the Deletions category, the
    Knowledge Base tab and the arr page tabs are now #<view>/<tab> too,
    through one registry (nav.registerTabRoute) any view can join
  * --danger-fill was defined and never used
  * .thinking-status-log was --text3 under 0.55 x 0.85 opacity (~2.3:1)

The trap and the router run in node against the real functions with a
small DOM stub; markup and CSS are checked at source. Each check fails on
the code before this change.

    python tests/test_a11y_nav.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
from tests.frontend_files import markup, styles  # noqa: E402

_JS = ROOT / "frontend" / "js"


def _read(name: str) -> str:
    return (_JS / name).read_text(encoding="utf-8")


def _fn(src: str, name: str) -> str:
    """The source of a top-level ``[export] [async] function name(...)``,
    without the export keyword (same extractor as the r3 frontend suite)."""
    m = re.search(r"^(?:export )?(?:async )?function %s\(" % re.escape(name), src, re.M)
    if not m:
        return ""
    first = src[m.start():src.index("\n", m.start())]
    if first.count("{") and first.count("{") == first.count("}"):
        return first.removeprefix("export ")
    end = re.compile(r"^\}$", re.M).search(src, m.start())
    return src[m.start():end.end()].removeprefix("export ")


def _node(js: str):
    node = shutil.which("node")
    if not node:
        print("  (node not installed - behavioural checks skipped)")
        return None
    r = subprocess.run([node, "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
    if r.returncode != 0:
        print(r.stderr[:800])
        return {}
    return json.loads(r.stdout.strip().splitlines()[-1])


# ── 1. #messages is a live log, quiet while streaming / repainting ──────────

def test_messages_live_region():
    m = markup()
    tag = re.search(r'<div id="messages"[^>]*>', m)
    tag = tag.group(0) if tag else ""
    check("#messages is role=log, polite, additions only",
          'role="log"' in tag and 'aria-live="polite"' in tag and 'aria-relevant="additions"' in tag)
    chat = _read("chat.js")
    send = _fn(chat, "sendMessage")
    busy_on = send.find("setAttribute('aria-busy', 'true')")
    reader = send.find("resp.body.getReader()")
    fin = send.find("} finally {")
    busy_off = send.find("setAttribute('aria-busy', 'false')")
    check("the streaming reply is aria-busy from the first frame until the turn ends",
          -1 < busy_on < reader and -1 < fin < busy_off)
    brand = (ROOT / "frontend/js/brand.js").read_text(encoding="utf-8")
    check("the thinking placeholder is announced as 'Thinking' (a labelled img, not a bare div)",
          "div.appendChild(thinkingIndicator());" in chat
          and "el.setAttribute('role', 'img');" in brand and "el.setAttribute('aria-label', tr('chat.thinking_aria'));" in brand)
    # landing panels inside the log are not conversation
    for pid in ("glance-panel", "last-played-panel", "suggested-prompts"):
        check(f"#{pid} is not read out as it fills",
              re.search(r'id="%s"[^>]*aria-live="off"' % pid, m) is not None
              and re.search(r'id="%s"[^>]*aria-live="off"' % pid, chat) is not None)
    quiet = _fn(chat, "_quietRepaint")
    out = _node("""
let _quietTimer = 0; const timers = [];
globalThis.setTimeout = f => { timers.push(f); return timers.length; };
globalThis.clearTimeout = () => {};
%s
const attrs = {'aria-live': 'polite'};
const msgs = {setAttribute(k, v) { attrs[k] = v; }};
const out = {};
_quietRepaint(msgs, () => { out.during = attrs['aria-live']; });
out.right_after = attrs['aria-live'];
timers.forEach(f => f());
out.later = attrs['aria-live'];
console.log(JSON.stringify(out));
""" % quiet) if quiet else {}
    if out is not None:
        check("a repaint runs with the log off, and it is live again afterwards",
              out.get("during") == "off" and out.get("right_after") == "off" and out.get("later") == "polite")
    check("thread switches and the restored history repaint quietly",
          "_quietRepaint(msgs" in _fn(chat, "_showThread") and "_quietRepaint(msgs" in _fn(chat, "restoreChatHistory"))


# ── 2. focus trap ────────────────────────────────────────────────────────────

_TRAP_HARNESS = r"""
const state = {_modal: null};
const mk = (name, visible = true) => ({name, hidden: false, getClientRects: () => visible ? [1] : [], focus() { document.activeElement = this; }});
const a = mk('close'), b = mk('input'), c = mk('ok'), ghost = mk('hidden-btn', false), outside = mk('page-link');
const box = {isConnected: true, querySelectorAll: () => [a, ghost, b, c], contains: n => [a, b, c, ghost].includes(n), getClientRects: () => [1]};
globalThis.document = {activeElement: null, querySelectorAll: () => []};
%s
%s
%s
const press = (at, shiftKey = false) => {
  document.activeElement = at;
  let prevented = false;
  trapFocus({key: 'Tab', shiftKey, preventDefault() { prevented = true; }}, box);
  return {to: document.activeElement.name, prevented};
};
const out = {};
out.wrap = press(c);                   // Tab on the last control
out.back = press(a, true);             // Shift+Tab on the first
out.middle = press(a);                 // Tab inside: the browser moves on
out.pulled = press(outside);           // focus outside the dialog
out.pulledBack = press(outside, true);
out.noModal = activeDialog();
state._modal = {el: box};
out.modal = activeDialog() === box;
state._modal = null;
const onboarding = {getClientRects: () => [1]}, hiddenDlg = {getClientRects: () => []};
document.querySelectorAll = sel => sel === '[role="dialog"][aria-modal="true"]' ? [hiddenDlg, onboarding] : [];
out.page = activeDialog() === onboarding;
console.log(JSON.stringify(out));
"""


def test_modal_focus_trap():
    ui, app = _read("ui.js"), _read("app.js")
    focusable = re.search(r"^const FOCUSABLE = .*;$", ui, re.M)
    trap, active = _fn(ui, "trapFocus"), _fn(ui, "activeDialog")
    out = _node(_TRAP_HARNESS % (focusable.group(0) if focusable else "", trap, active)) \
        if (focusable and trap and active) else {}
    if out is not None:
        check("Tab on the last control wraps to the first",
              out.get("wrap") == {"to": "close", "prevented": True})
        check("Shift+Tab on the first control wraps to the last",
              out.get("back") == {"to": "ok", "prevented": True})
        check("Tab between controls is left to the browser (hidden ones skipped)",
              out.get("middle") == {"to": "close", "prevented": False})
        check("a Tab from outside the open dialog lands inside it",
              out.get("pulled") == {"to": "close", "prevented": True}
              and out.get("pulledBack") == {"to": "ok", "prevented": True})
        check("the open dialog is openModal's, else a visible aria-modal one, else none",
              out.get("modal") is True and out.get("page") is True and out.get("noModal") is None)
    keydown = app[app.index("document.addEventListener('keydown', ev => {"):app.index("const actions = {")]
    check("the app's keydown listener traps every Tab", "trapFocus(ev, activeDialog())" in keydown)
    om = _fn(ui, "openModal")
    check("openModal renders role=dialog aria-modal and focuses the X when nothing else is focusable",
          'role="dialog" aria-modal="true"' in om and "el.querySelector('.modal-close')" in om)
    m = markup()
    onb = m[m.index('<div id="onboarding-overlay"'):][:400]
    check("the onboarding overlay (the one dialog openModal does not draw) is an aria-modal dialog",
          'role="dialog" aria-modal="true" aria-labelledby="onboarding-title"' in onb)
    check("opening onboarding moves focus into it",
          "focusDialog(overlay)" in _fn(_read("setup.js"), "showOnboarding"))


# ── 3. in-view tabs in the hash ──────────────────────────────────────────────

_ROUTER_HARNESS = r"""
const calls = [];
const log = {push: [], replace: []};
const state = {currentUser: {is_admin: true}, currentDelCategory: null, _kbTab: 'overview', currentRecsCategory: null, currentRecsLane: 'all'};
const _arrTab = {sonarr: 'all', radarr: 'all', lidarr: 'all'};
// The view modules' own setters, reduced to what the router relies on:
// they open the tab and report it with tabToHash (as deletions/kb/arr do).
function loadDeletions(cat) { state.currentDelCategory = cat; calls.push(['del', cat]); tabToHash('deletions', cat); }
function showKbTab(t) { state._kbTab = t || 'overview'; calls.push(['kb', state._kbTab]); tabToHash('enrich', state._kbTab); }
function loadArrPage(svc, tab) { if (tab) _arrTab[svc] = tab; calls.push(['arr', svc, tab]); tabToHash('arr-' + svc, _arrTab[svc]); }
function arrActiveTab(svc) { return _arrTab[svc]; }
let pane = 'account';
function openSettingsPane(p) { pane = p; calls.push(['settings', p]); }
function loadRecs() {} function searchLibrary() {} function loadHistoryStatus() {} function loadTaskHistory() {}
function loadReclassify() {} function loadReport() {}
const REC_LANES = ['all', 'library', 'discovery'];
function openRecLane(lane) { state.currentRecsLane = lane; calls.push(['lane', lane]); tabToHash('recs', lane); }
globalThis.CSS = {escape: s => s};
globalThis.location = {hash: ''};
globalThis.history = {
  pushState: (_, __, u) => { log.push.push(u); location.hash = u; },
  replaceState: (_, __, u) => { log.replace.push(u); location.hash = u; },
};
const cls = () => { const s = new Set(); return {add: c => s.add(c), remove: c => s.delete(c), contains: c => s.has(c), toggle: (c, on) => (on ?? !s.has(c)) ? s.add(c) : s.delete(c)}; };
const views = {};
for (const v of ['chat', 'deletions', 'enrich', 'settings', 'recs', 'arr-sonarr', 'arr-lidarr', 'demo']) views[v + '-view'] = {id: v + '-view', classList: cls(), style: {}, querySelector: () => null};
const chrome = {sidebar: {classList: cls()}, 'sb-backdrop': {classList: cls()}};
// ui.js motion helpers: the swap runs at once, no vibration motor here
const withTransition = fn => (fn(), Promise.resolve());
const haptic = () => {};
const tabs = (key, ids) => ids.map(id => ({dataset: {[key]: id}}));
globalThis.document = {
  getElementById: id => views[id] || chrome[id] || null,
  querySelector: sel => sel === '.view.active' ? Object.values(views).find(v => v.classList.contains('active')) || null
    : sel === '.settings-pane:not([hidden])' ? {dataset: {pane}} : null,
  querySelectorAll: sel => sel === '.view' ? Object.values(views)
    : sel === '#deletions-view .cat-tab[data-cat]' ? tabs('cat', ['', 'movie', 'show', 'anime', 'music'])
    : sel === '#kb-tabs .cat-tab[data-kbtab]' ? tabs('kbtab', ['overview', 'attention', 'maintenance', 'music', 'profiles'])
    : sel === '.settings-tab[data-pane]' ? tabs('pane', ['account', 'users', 'maintenance'])
    : [],
};
// A view module joining from its own top level, which can run before
// nav.js's body has (the modules import each other): one call.
let demoTab = 'a';
registerTabRoute('demo', {open: t => { demoTab = t; calls.push(['demo', t]); tabToHash('demo', t); },
                          current: () => demoTab, tabs: () => ['a', 'b'], fallback: 'a'});
%s
const out = {};
const go = h => { calls.length = 0; location.hash = h; routeFromHash({focus: false}); return {calls: calls.slice(), hash: location.hash}; };
out.del = go('#deletions/movie');
out.delBogus = go('#deletions/bogus');
out.kb = go('#enrich/attention');
out.arr = go('#arr-sonarr/anime');
out.settings = go('#settings/users');
out.settingsBogus = go('#settings/nope');
out.lane = go('#recs/discovery');
out.demo = go('#demo/b');
// a plain #view keeps the tab last open (backward compatible) and the hash names it
go('#chat');
state._kbTab = 'maintenance';
out.plain = go('#enrich');
// same view, same tab: nothing re-renders
out.same = go('#enrich/maintenance');
// picking a tab replaces the address, never pushes
const before = {push: log.push.length, replace: log.replace.length};
showKbTab('profiles');
out.pick = {hash: location.hash, pushed: log.push.length - before.push, replaced: log.replace.length - before.replace};
showKbTab('overview');
out.dflt = location.hash;
// a background reload of another view's data leaves the address alone
loadDeletions('show');
out.background = location.hash;
console.log(JSON.stringify(out));
"""


def _nav_as_script() -> str:
    src = _read("nav.js")
    src = re.sub(r"^import .*?;\s*$", "", src, flags=re.M)
    return re.sub(r"^export ", "", src, flags=re.M)


def test_tabs_are_in_the_hash():
    out = _node(_ROUTER_HARNESS % _nav_as_script())
    if out is None:
        check("(static) tab registry present", "registerTabRoute(" in _read("nav.js"))
        return
    check("#deletions/movie opens the Movies category",
          out.get("del", {}).get("calls") == [["del", "movie"]] and out["del"]["hash"] == "#deletions/movie")
    check("an unknown category falls back to All and the hash is corrected",
          out.get("delBogus", {}).get("calls") == [["del", None]] and out["delBogus"]["hash"] == "#deletions")
    check("#enrich/attention opens the Needs attention tab",
          out.get("kb", {}).get("calls") == [["kb", "attention"]])
    check("#arr-sonarr/anime hands the tab to the arr page",
          out.get("arr", {}).get("calls") == [["arr", "sonarr", "anime"]] and out["arr"]["hash"] == "#arr-sonarr/anime")
    check("Settings panes still route, an unknown pane opens Account",
          out.get("settings", {}).get("calls") == [["settings", "users"]]
          and out.get("settingsBogus", {}).get("calls") == [["settings", "account"]])
    check("the recommendation lane routes through the same registry",
          out.get("lane", {}).get("calls") == [["lane", "discovery"]] and out["lane"]["hash"] == "#recs/discovery")
    check("a view registered from another module (before nav.js ran) routes too",
          out.get("demo", {}).get("calls") == [["demo", "b"]] and out["demo"]["hash"] == "#demo/b")
    check("a plain #view still opens, on the tab last open, and the hash names it",
          out.get("plain", {}).get("calls") == [["kb", "maintenance"]] and out["plain"]["hash"] == "#enrich/maintenance")
    check("the same view and tab again re-renders nothing", out.get("same", {}).get("calls") == [])
    check("picking a tab replaces the hash (Back leaves the view)",
          out.get("pick") == {"hash": "#enrich/profiles", "pushed": 0, "replaced": 1})
    check("the default tab is left out of the hash", out.get("dflt") == "#enrich")
    check("a background load of another view does not rewrite the address", out.get("background") == "#enrich")
    for mod, needle in (("deletions.js", "tabToHash('deletions', category)"),
                        ("kb.js", "tabToHash('enrich', state._kbTab)"),
                        ("arr.js", "tabToHash('arr-' + svc, tabId)")):
        check(f"{mod} reports the selected tab", needle in _read(mod))
    arr = _fn(_read("arr.js"), "loadArrPage")
    check("the arr page validates a tab from the hash against the tabs it shows",
          "async function loadArrPage(svc, tab)" in arr and "!tabs.some(t => t.id === _arrActiveTab[svc])" in arr)


# ── 4 / 5. CSS tokens ────────────────────────────────────────────────────────

def _tokens(css: str) -> dict:
    root = css[css.index(":root {"):css.index("}", css.index(":root {"))]
    return dict(re.findall(r"(--[\w-]+):\s*([^;]+);", root))


def _rule(css: str, selector: str) -> str:
    m = re.search(r"(?:^|\n)%s\s*\{([^}]*)\}" % re.escape(selector), css)
    return m.group(1) if m else ""


def _lum(hex_):
    hex_ = hex_.lstrip("#")
    rgb = [int(hex_[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _blend(fg, bg, alpha):
    f, b = fg.lstrip("#"), bg.lstrip("#")
    return "#" + "".join("%02x" % round(alpha * int(f[i:i + 2], 16) + (1 - alpha) * int(b[i:i + 2], 16)) for i in (0, 2, 4))


def _ratio(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_danger_fill_is_used():
    css = styles()
    body = css[css.index("}", css.index(":root {")):]     # outside the token block
    rule = re.search(r"([^\n{}]*)\{[^}]*background:\s*var\(--danger-fill\)[^}]*\}", body)
    hard = re.findall(r"background:\s*(?:#(?:c93a3a|e55353)|rgba?\(2[0-9]{2},\s*[0-9]{1,2},)", body)
    # White text through --on-fill (the token for text on a strong fill)
    white = re.search(r"--on-fill:\s*#fff\b", css) is not None
    check("--danger-fill paints the solid danger fill (white text, no hard-coded red beside it)",
          rule is not None and white and "color: var(--on-fill)" in rule.group(0)
          and "--danger-fg" not in rule.group(0) and not hard)


def test_thinking_status_log_contrast():
    # The turn's step list (turn_progress.js) is the status trail now.
    css = styles()
    tok = _tokens(css)
    log = _rule(css, ".turn-steps")
    child = _rule(css, ".turn-step-dev")
    colour = re.search(r"color:\s*var\((--text\d?)\)", log)
    if not colour:
        check("the status trail uses a text-ladder token, not a literal colour", False)
        return
    alpha = 1.0
    for block in (log, child):
        op = re.search(r"opacity:\s*([\d.]+)", block)
        if op:
            alpha *= float(op.group(1))
    bubble = re.search(r"background:\s*var\((--[\w-]+)\)", _rule(css, ".msg.assistant")).group(1)
    fg, bg = tok[colour.group(1)].strip(), tok[bubble].strip()
    ratio = _ratio(_blend(fg, bg, alpha), bg)
    print(f"    status trail {colour.group(1)} x opacity {alpha:.2f} on {bubble}: {ratio:.2f}:1")
    # The app ships one palette (dark; there is no light theme to check).
    check("the status trail (a text-ladder token) clears 4.5:1 on the reply bubble", ratio >= 4.5)


# ── 4. the setup wizard keeps focus on a radio it redraws ────────────────────

def test_setup_radio_keeps_focus():
    """Changing the media-server (or Plex server) radio redraws the whole
    step; focus fell to <body> and the arrow keys could not walk the group
    (WCAG 2.4.3 / 2.1.1). It returns to the group's checked radio."""
    setup = _read("setup.js")
    fn = _fn(setup, "rerenderKeepingRadio")
    out = _node("""
const state = {setupStep: 1};
const radio = {focused: false, focus() { this.focused = true; }};
const asked = [];
globalThis.document = {querySelector: sel => { asked.push(sel); return radio; }};
let drawn = 0;
const renderSetupStep = () => { drawn++; };
%s
rerenderKeepingRadio('s-media-server');
console.log(JSON.stringify({drawn, focused: radio.focused, asked}));
""" % fn) if fn else {}
    if out is not None:
        check("the redraw is followed by focus on the group's checked radio",
              out.get("drawn") == 1 and out.get("focused") is True
              and out.get("asked") == ['input[name="s-media-server"]:checked'])
    check("both radio handlers use it",
          "rerenderKeepingRadio('s-media-server')" in _fn(setup, "setupServerKind")
          and "rerenderKeepingRadio('s-plex-server')" in _fn(setup, "pickPlexServer"))


# ── 5. the setup wizard moves focus to the new step's heading ───────────────

def test_setup_nav_focuses_step_heading():
    """Next/Back replace the step body under the focused button: a screen
    reader heard nothing, and on the last step (Next hidden) or the first
    (Back invisible) focus fell to <body> (WCAG 2.4.3, 4.1.3). setupNav now
    focuses the new step's heading, like a view change focuses its h1."""
    setup = _read("setup.js")
    fn = _fn(setup, "setupNav")
    out = _node("""
const state = {setupStep: 1};
const SETUP_STEPS = ['plex', 'ollama', 'metadata', 'done'];
const h = {tabIndex: 0, opts: null, focus(o) { this.opts = o; this.focused = true; }};
globalThis.document = {querySelector: sel => sel === '#setup-body .setup-heading' ? h : null};
const codeNeeded = () => false, collectStep = () => {}, toast = () => {}, serverMissing = () => '';
const renderSetupStep = n => { state.setupStep = n; };
%s
setupNav(1);
console.log(JSON.stringify({step: state.setupStep, focused: h.focused === true, tabIndex: h.tabIndex, opts: h.opts}));
""" % fn) if fn else {}
    if out is not None:
        check("after Next the new step's heading is focused (programmatically, not tabbable)",
              out.get("step") == 2 and out.get("focused") is True and out.get("tabIndex") == -1
              and out.get("opts") == {"preventScroll": True})
    check("the programmatic focus draws no ring on the heading",
          '.setup-heading[tabindex="-1"]:focus' in styles())


def test_tab_rows_roving_and_arrows():
    ui = _read("ui.js")
    sync, key = _fn(ui, "syncTabRoles"), _fn(ui, "tabRowKey")
    check("syncTabRoles and tabRowKey exist", bool(sync) and bool(key))
    out = _node(r"""
const mkTab = (n, active = false, hidden = false) => ({name: n, hidden, tabIndex: 0, attrs: {}, classList: {contains: c => c === 'active' && active},
  setAttribute(k, v) { this.attrs[k] = v; }, focus() { document.activeElement = this; }});
const tabs = [mkTab('a'), mkTab('b', true), mkTab('c'), mkTab('gone', false, true)];
const list = {classList: {contains: () => false}, querySelectorAll: () => tabs};
tabs.forEach(t => { t.parentElement = list; t.closest = () => list; });
globalThis.document = {activeElement: null, querySelectorAll: () => [list]};
list.setAttribute = () => {};
%s
%s
syncTabRoles();
const out = {stops: tabs.map(t => t.tabIndex)};
const press = (at, k, extra = {}) => { document.activeElement = at; let p = false;
  tabRowKey({key: k, target: at, preventDefault() { p = true; }, ...extra}); return [document.activeElement.name, p]; };
out.right = press(tabs[1], 'ArrowRight');
out.wrap = press(tabs[2], 'ArrowRight');
out.left = press(tabs[0], 'ArrowLeft');
out.end = press(tabs[0], 'End');
out.home = press(tabs[2], 'Home');
out.other = press(tabs[0], 'a');
out.ctrl = press(tabs[0], 'ArrowRight', {ctrlKey: true});
console.log(JSON.stringify(out));
""" % (sync, key)) if sync and key else None
    if out is not None:
        check("one Tab stop per row: the active tab", out.get("stops") == [-1, 0, -1, -1])
        check("ArrowRight moves to the next tab, wrapping past the last (hidden tabs skipped)",
              out.get("right") == ["c", True] and out.get("wrap") == ["a", True])
        check("ArrowLeft wraps to the last visible tab; Home and End jump", out.get("left") == ["c", True]
              and out.get("end") == ["c", True] and out.get("home") == ["a", True])
        check("other keys and modified arrows are left alone",
              out.get("other") == ["a", False] and out.get("ctrl") == ["a", False])
    sw = _fn(_read("swipe.js"), "_renderTabs")
    out = _node(r"""
const act = () => '', esc = x => x, _cats = () => [['a', 'A'], ['b', 'B']]; let _cat = 'b';
let focused = null; const active = {focus() { focused = 'active'; }};
let inside = true;
const el = {contains: () => inside, set innerHTML(v) {}, querySelector: () => active};
globalThis.document = {activeElement: {}, getElementById: () => el};
const _el = id => document.getElementById(id);
%s
_renderTabs(); const kept = focused; focused = null; inside = false; _renderTabs();
console.log(JSON.stringify({kept, left: focused}));
""" % sw) if sw else None
    if out is not None:
        check("Swipe's tab redraw refocuses the active tab, only if focus was on the row",
              out.get("kept") == "active" and out.get("left") is None)


def test_swipe_tab_arrows_do_not_answer():
    """An arrow on Swipe's category tabs moves focus along the row (app.js
    runs tabRowKey first). The same key reaches Swipe's own handler, where
    it is a shortcut for an answer: ArrowRight there is "Want to watch",
    which also writes to the member's watchlist."""
    key, on_key = _fn(_read("ui.js"), "tabRowKey"), _fn(_read("swipe.js"), "_onKey")
    keymap = re.search(r"^const KEY_REACT = \{.*?\};$", _read("swipe.js"), re.M | re.S)
    check("tabRowKey, _onKey and KEY_REACT exist", bool(key) and bool(on_key) and bool(keymap))
    out = _node(r"""
let answers = [];
const _active = () => true, activeDialog = () => null, _exactOpen = false;
const swipeReact = k => answers.push(k), swipeStars = n => answers.push(n);
const swipeExact = () => {}, swipeUndo = () => {}, _closeExact = () => {};
const list = {classList: {contains: () => false}};
const tabs = ['a', 'b', 'c'].map(name => ({name, tagName: 'BUTTON', hidden: false, parentElement: list,
  closest: () => list, focus() { document.activeElement = this; }}));
list.querySelectorAll = () => tabs;
const react = {name: 'react', tagName: 'BUTTON', closest: () => null};
globalThis.document = {activeElement: null};
%s
%s
%s
const press = (at, key) => {
  document.activeElement = at; answers = [];
  const e = {key, target: at, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }};
  tabRowKey(e); _onKey(e);
  return [document.activeElement.name, answers];
};
console.log(JSON.stringify({right: press(tabs[0], 'ArrowRight'), left: press(tabs[1], 'ArrowLeft'),
  card: press(react, 'ArrowRight'), letter: press(tabs[0], 'm')}));
""" % (keymap.group(0), key, on_key)) if key and on_key and keymap else None
    if out is not None:
        check("ArrowRight on a tab moves focus and answers nothing", out.get("right") == ["b", []])
        check("ArrowLeft on a tab moves focus and answers nothing", out.get("left") == ["a", []])
        check("the arrow still answers away from the tabs", out.get("card") == ["react", ["want"]])
        check("the other shortcuts still work from a tab", out.get("letter") == ["a", ["meh"]])


def test_swipe_synopsis_button():
    """The drag captures the pointer on the card, so a mouse click never
    reaches the synopsis text, and text takes no keyboard focus: the card
    offers a real button for the full synopsis, and only when there is more."""
    src = _read("swipe.js")
    card, bind = _fn(src, "_cardNode"), _fn(src, "_bindSynopsis")
    out = _node(r"""
const ORDER = [], REACT = {}, ICON = {}, _cat = 'movie'; let _uid = 0;
const esc = s => String(s), t = k => k, th = k => k, proxyImg = u => u, _bindDrag = () => {};
const el = () => ({on: {}, attrs: {}, open: false, textContent: '',
  classList: {toggle() { return (this.o.open = !this.o.open); }},
  setAttribute(k, v) { this.attrs[k] = v; }, addEventListener(e, f) { this.on[e] = f; }});
globalThis.document = {createElement: () => {
  const p = el(), b = el(); p.classList.o = p;
  return {dataset: {}, setAttribute() {}, p, b, querySelector(s) {
    return s === '.swipe-synopsis' ? p : s === '.swipe-more' && /<button[^>]*swipe-more/.test(this.innerHTML) ? b : null; }};
}};
%s
%s
const n = _cardNode({title: 'Film A', pitch: 'One.', synopsis: 'One. Two.'});
const seen = [];
if (n.querySelector('.swipe-more')) for (let i = 0; i < 2; i++) {
  n.b.on.click?.(); seen.push([n.p.textContent, n.b.attrs['aria-expanded']]);
}
const same = _cardNode({title: 'Film B', pitch: 'One.', synopsis: 'One.'});
const none = _cardNode({title: 'Film C', pitch: '', synopsis: ''});
console.log(JSON.stringify({seen, extra: [same, none].map(c => !!c.querySelector('.swipe-more'))}));
""" % (card, bind or "")) if card else None
    check("_cardNode exists", bool(card))
    if out is not None:
        check("a button opens and closes the full synopsis and says so",
              out.get("seen") == [["One. Two.", "true"], ["One.", "false"]])
        check("no button when the card already shows all of it", out.get("extra") == [False, False])


def test_swipe_deck_redraw_keeps_focus():
    """Answering a card or starting the next deck removes the focused button
    with it: focus goes to the button in its place, not to <body>."""
    src = _read("swipe.js")
    msg = _fn(src, "_deckMsg")
    helpers = [_fn(src, "_deckFocus") or "", _fn(src, "_refocus") or ""]
    sel = re.search(r"^const _DECK_BUTTONS = .*?;$", src, re.M)
    out = _node(r"""
let msg = null;
const btn = name => ({name, focus() { document.activeElement = this; }});
const react = btn('react');
const deck = {name: 'deck', focus() { document.activeElement = this; }, removeAttribute() { delete this.tabIndex; },
  contains: x => x === deck || !!msg?.includes(x),
  querySelector: () => msg, querySelectorAll: s => s.includes('button') ? msg || [] :
    [{remove() { if (msg?.includes(document.activeElement)) document.activeElement = body; msg = null; }}],
  insertAdjacentHTML: (_, h) => { msg = h.replace(/<[^>]*>/g, '').split(',').filter(Boolean).map(btn); }};
const body = {name: 'body'};
const _el = id => id === 'swipe-deck' ? deck : id === 'swipe-reactions' ? {querySelector: () => react, contains: x => x === react} : null;
const _ambient = () => {};
globalThis.document = {activeElement: body};
%s
%s
%s
const at = () => document.activeElement.name;
_deckMsg('another,done'); const out = {idle: at()};
msg[1].focus(); _deckMsg('another,done'); out.same = at();
_deckMsg(''); out.loading = [at(), deck.tabIndex];
_deckMsg('retry'); out.next = [at(), deck.tabIndex ?? null];
react.focus(); _deckMsg('another,done'); out.answers = at();
console.log(JSON.stringify(out));
""" % (sel.group(0) if sel else "", "\n".join(helpers), msg)) if msg else None
    check("_deckMsg exists", bool(msg))
    if out is not None:
        check("a redraw takes no focus that was elsewhere", out.get("idle") == "body")
        check("the end screen's redraw keeps focus on the same button", out.get("same") == "done")
        check("a message without a button leaves focus on the deck", out.get("loading") == ["deck", -1])
        check("the next redraw passes it on to its button", out.get("next") == ["retry", None])
        check("focus on an answer, hidden by a message, moves to the message's button",
              out.get("answers") == "another")


def test_swipe_star_row_returns_focus():
    """The exact-star row takes focus when it opens. Closing it removes the
    focused star, so focus goes back to where the row was opened from."""
    src = _read("swipe.js")
    opened, closed = _fn(src, "swipeExact"), _fn(src, "_closeExact")
    state = re.search(r"^let _exactFrom = .*?;", src, re.M)
    out = _node(r"""
const body = {name: 'body', focus() {}};
const btn = name => ({name, focus() { if (!this.gone) document.activeElement = this; }});
globalThis.document = {activeElement: body};
const react = btn('answers'), star = btn('star'), liked = btn('liked'), more = btn('synopsis'), tab = btn('tab');
const row = {_h: '', set innerHTML(h) { this._h = h; if (!h && document.activeElement === star) document.activeElement = body; },
  get innerHTML() { return this._h; }, contains: x => x === star, querySelector: () => star};
const _el = id => id === 'swipe-exact' ? row : id === 'swipe-reactions' ? {querySelector: () => react} : null;
const _queue = [{}], _deckDone = () => false, th = k => k, act = () => '', reactionOf = () => '';
let _exactOpen = false;
%s
%s
%s
const at = () => document.activeElement.name, out = {};
liked.focus(); swipeExact(); out.open = at(); _closeExact(); out.back = [at(), row.hidden];
liked.focus(); swipeExact(); tab.focus(); _closeExact(); out.moved = at();
more.focus(); swipeExact(); more.gone = true; _closeExact(); out.gone = at();
document.activeElement = body; swipeExact(); _closeExact(); out.page = at();
tab.focus(); _closeExact(); out.shut = at();
console.log(JSON.stringify(out));
""" % (state.group(0) if state else "", opened, closed)) if opened and closed else None
    check("swipeExact and _closeExact exist", bool(opened and closed))
    if out is not None:
        check("opening the star row moves focus to a star", out.get("open") == "star")
        check("closing it returns focus to what opened it", out.get("back") == ["liked", True])
        check("closing it takes no focus that already left the row", out.get("moved") == "tab")
        check("when what opened it is gone, focus goes to the answers", out.get("gone") == "answers")
        check("opened from the page itself, focus stays there", out.get("page") == "body")
        check("closing a row that is not open moves no focus", out.get("shut") == "tab")


# ── 6. the wizard's "connect again" actions keep keyboard focus ──────────────

def test_setup_connect_redraws_keep_focus():
    """Starting a Plex sign-in, "Use another Plex account" and "Connect
    another server" redraw the step, replacing the control that was just
    pressed; focus fell to <body> (WCAG 2.4.3). Each now focuses the control
    that took its place."""
    setup = _read("setup.js")
    cases = [("startPlexConnect", "plex-connect-btn"), ("plexConnectAgain", "plex-connect-btn"),
             ("jellyfinConnectAgain", "s-jellyfin-url")]
    for name, want in cases:
        fn = _fn(setup, name)
        # Fakes: a drawn step swaps in a fresh element; only that one can be focused.
        out = _node("""
const state = {setupStep: 0, setupData: {}};
let focusedId = null, drawn = 0;
globalThis.document = {getElementById: id => ({focus() { focusedId = drawn ? id : null; }})};
globalThis.window = {open: () => null};
const renderSetupStep = () => { drawn++; };
const stopPlexConnect = () => {}, btnBusy = () => {}, btnDone = () => {}, t = k => k, toast = () => {};
const api = async () => ({code: 'C', auth_url: 'x', login_id: '1', nonce: 'n'});
let _plexPoll = null; const setInterval = () => 0;
%s
(async () => {
  await %s(%s);
  console.log(JSON.stringify({drawn, focusedId}));
})();
""" % (fn, name, "{}" if name == "startPlexConnect" else "")) if fn else {}
        if out is not None:
            check("%s redraws, then focuses #%s" % (name, want),
                  out.get("drawn") == 1 and out.get("focusedId") == want)


# ── 7. the bell panel takes focus when opened; Not now keeps it ────────────

def test_bell_panel_focus():
    """#msg-panel precedes #msg-bell in the DOM and nothing moved focus, so a
    keyboard user who opened it stayed on the bell with its buttons behind
    them (WCAG 2.4.3). The panel is a labelled region and opening focuses its
    first action. The curator's messages moved to the chat landing's card
    : Not now there redraws the card, and focus goes to the next
    message's button or back to the landing, never to <body>."""
    check("panel is a labelled region",
          re.search(r'<div id="msg-panel" role="region" aria-label="[^"]+" data-i18n-aria-label="top.notifications"', markup()) is not None)
    src = _read("notifications.js")
    fns = "\n".join(_fn(src, n) for n in ("_focusPanel", "toggleMsgPanel"))
    out = _node("""
let focused = null, open = false;
const mk = (name, conn) => ({name, isConnected: conn, focus() { focused = name; }, setAttribute() {}, textContent: '', disabled: false});
let listBtn = mk('first', true), closeBtn = mk('close', true);
const panel = {classList: {contains: () => open, toggle() { open = !open; }},
  querySelector: s => s === '#msg-list button' ? listBtn : closeBtn};
globalThis.document = {getElementById: id => id === 'msg-panel' ? panel : id === 'msg-bell' ? mk('bell', true) : null};
const _armPanelClose = () => {};
async function loadUnreadMessages() { return; }
%s
(async () => {
  toggleMsgPanel(); await new Promise(r => setTimeout(r, 0));
  const afterOpen = focused;
  listBtn = null; focused = null;                       // empty list: close button
  await _focusPanel(); const empty = focused;
  console.log(JSON.stringify({afterOpen, empty}));
})();
""" % fns) if fns.strip() else {}
    if out is not None:
        check("opening focuses the first action", out.get("afterOpen") == "first")
        check("empty panel focuses the close button", out.get("empty") == "close")

    chat = _read("chat.js")
    skip = _fn(chat, "skipCurator")
    out = _node("""
let focused = null, inCard = true, nextBtn = null;
const mk = name => ({name, focus() { focused = name; }, disabled: false});
const card = {querySelector: s => s === 'button' ? nextBtn : null};
globalThis.document = {getElementById: id => id === 'curator-panel' ? card : null};
const api = async () => ({}), encodeURIComponent = x => x;
const _focusWasIn = () => inCard;
async function loadCuratorCard() { return; }
function _focusLanding() { focused = 'landing'; }
%s
(async () => {
  nextBtn = mk('next');
  await skipCurator(1, mk('skip')); const next = focused;        // another message waits
  nextBtn = null; focused = null;
  await skipCurator(1, mk('skip')); const empty = focused;       // the card is gone
  inCard = false; nextBtn = mk('next'); focused = null;
  await skipCurator(1, mk('skip')); const away = focused;        // focus was elsewhere: leave it
  console.log(JSON.stringify({next, empty, away}));
})();
""" % skip) if skip else {}
    if out is not None:
        check("Not now on the curator card focuses the next message", out.get("next") == "next")
        check("...or the landing when none is left", out.get("empty") == "landing")
        check("...and leaves focus alone when it was not in the card", out.get("away") is None)


# ── 8. Back after deletion: removing a row keeps keyboard focus ─────────────

def test_returned_row_focus():
    """Dismiss / Keep / Delete again remove their row, taking the focused
    button with it: focus fell to <body> (WCAG 2.4.3). It moves to the next
    row's first action, else the previous one's, else the sort select."""
    src = _read("deletions.js")
    fn = _fn(src, "_returnedRowGone")
    out = _node("""
let focused = null, body = {};
const mkBtn = n => ({focus() { focused = n; }});
const mkRow = (n, active) => ({btn: mkBtn(n), contains: e => e === (active ? body : null) || e === mkRow.cur,
  remove() { rows.splice(rows.indexOf(this), 1); }, querySelector() { return this.btn; }});
let rows = [], activeEl = null;
const sel = {focus() { focused = 'sort'; }};
const box = {querySelectorAll: () => rows, querySelector: () => null, remove() {}};
globalThis.document = {body, get activeElement() { return activeEl; },
  querySelectorAll: () => rows.slice(),
  getElementById: id => id === 'del-returned' ? box : id === 'del-sort' ? sel : null};
%s
const run = (n, idx, active) => {
  rows = Array.from({length: n}, (_, i) => mkRow('row' + i));
  const row = rows[idx]; activeEl = active === 'in' ? {} : body;
  row.contains = e => active === 'in' && e === activeEl;
  focused = null; _returnedRowGone(row); return focused;
};
console.log(JSON.stringify({first: run(3, 0, 'in'), last: run(2, 1, 'in'), only: run(1, 0, 'in'),
  bodyAfterBusy: run(2, 0, 'body'), elsewhere: (() => { rows = [mkRow('a'), mkRow('b')]; activeEl = {}; rows[0].contains = () => false; focused = null; _returnedRowGone(rows[0]); return focused; })()}));
""" % fn) if fn.strip() else {}
    if out is not None:
        check("focus moves to the next row", out.get("first") == "row1")
        check("last row falls back to the previous row", out.get("last") == "row0")
        check("the only row falls back to the sort select", out.get("only") == "sort")
        check("a busy (disabled) button that read as body still moves focus", out.get("bodyAfterBusy") == "row1")
        check("focus elsewhere is left alone", out.get("elsewhere") is None)


# ── 9. Setup step dots: "done" is not colour alone ─────────────────────────

def test_setup_dot_done_state():
    """A finished step differed from a pending one only by a slightly
    brighter text colour and border (WCAG 1.4.1). It now carries a check
    mark and a visually hidden "done" from the locale files."""
    src = _read("setup.js")
    fn = _fn(src, "setupDotHtml")
    out = _node("""
const DOT_KEYS = {a: 'k.a', b: 'k.b', c: 'k.c'};
const th = k => k === 'setup.step_done' ? 'DONE' : k.toUpperCase();
%s
const html = [0, 1, 2].map(i => setupDotHtml('abc'[i], i, 1));
console.log(JSON.stringify({html}));
""" % fn) if fn.strip() else {}
    if out is not None:
        h = out.get("html") or ["", "", ""]
        check("a finished step says done in words and a mark", "DONE" in h[0] and "\u2713" in h[0])
        check("the current step is marked current and not done", 'aria-current="step"' in h[1] and "DONE" not in h[1])
        check("a pending step carries no done text", "DONE" not in h[2] and "\u2713" not in h[2])
    import json as _j
    for loc in ("en", "de"):
        d = _j.loads((ROOT / "frontend" / "i18n" / f"{loc}.json").read_text(encoding="utf-8"))
        check(f"setup.step_done exists in {loc}", bool(d.get("setup.step_done")))


# ── 9. Home cards: Something else / Not now keep keyboard focus ─────────────

def test_home_card_focus():
    """The Tonight card repaints itself (Something else) or empties (Not now),
    and a moment card removes itself: the pressed button went with it and focus
    fell to <body> (WCAG 2.4.3). Something else refocuses its replacement;
    Not now / a hidden moment move to the landing's first action, else the
    message box. Focus elsewhere is left alone."""
    src = _read("chat.js")
    helpers = re.search(r"const _focusWasIn.*?(?=export function hideMoment)", src, re.S).group(0)
    fns = "\n".join([helpers, _fn(src, "hideMoment"), _fn(src, "tonightNext"), _fn(src, "hideTonight")])
    out = _node("""
let focused = null, activeEl = null;
const body = {};
const mk = n => ({focus() { focused = n; }});
const panel = {contains: e => e === inPanel};
let inPanel = null, cardEl = null;
const card = {contains: e => e === inPanel, remove() { cardEl = null; }};
const chatInput = mk('input'), nextBtn = mk('next'), firstAction = mk('first');
let landingHas = true;
globalThis.CSS = {escape: x => x};
globalThis.localStorage = {getItem: () => '[]', setItem() {}};
globalThis.document = {body, get activeElement() { return activeEl; },
  getElementById: id => id === 'tonight-panel' ? panel : id === 'tonight-next' ? nextBtn : id === 'chat-input' ? chatInput : null,
  querySelector: sel => sel.startsWith('#moments-panel') ? card : sel.startsWith('#landing') ? (landingHas ? firstAction : null) : null};
const _hiddenMoments = () => [];
let _tonight = {at: 0, items: [1, 2]}; const _paintTonight = () => {};
%s
const run = (fn, where) => { inPanel = {}; activeEl = where === 'in' ? inPanel : where === 'body' ? body : {}; focused = null; fn(); return focused; };
const r = {};
r.next = run(tonightNext, 'in'); r.nextBody = run(tonightNext, 'body'); r.nextElsewhere = run(tonightNext, 'out');
r.hide = run(hideTonight, 'in'); _tonight = {at: 0, items: [1]};
landingHas = false; r.hideEmpty = run(hideTonight, 'in'); landingHas = true;
r.moment = run(() => hideMoment('k'), 'in'); r.momentElsewhere = run(() => hideMoment('k'), 'out');
console.log(JSON.stringify(r));
""" % fns) if fns.strip() else {}
    if out is not None:
        check("Something else refocuses the repainted button", out.get("next") == "next")
        check("a busy (disabled) pressed button that read as body still refocuses", out.get("nextBody") == "next")
        check("Something else leaves focus elsewhere alone", out.get("nextElsewhere") is None)
        check("Not now moves focus to the landing's first action", out.get("hide") == "first")
        check("Not now falls back to the message box", out.get("hideEmpty") == "input")
        check("a hidden moment card moves focus on", out.get("moment") == "first")
        check("a hidden moment leaves focus elsewhere alone", out.get("momentElsewhere") is None)


# ── 10. Wrap-Up: a repaint keeps focus on the control that was pressed ──────

def test_wrapup_repaint_focus():
    """Period chips, medium tabs, layout and Snapshot repaint the whole page, so
    the pressed button was replaced and focus fell to <body> (WCAG 2.4.3). The
    control in focus is found again by its action and arguments."""
    src = _read("wrapup.js")
    helpers = re.search(r"function _focusedControl.*?(?=\nfunction _render)", src, re.S).group(0)
    out = _node("""
let focused = null, activeEl = null;
const body = {};
const mk = (action, args) => ({dataset: {action, ...(args ? {args} : {})}, focus() { focused = action + args; }});
const chips = [mk('setWrapupPeriod', '["week"]'), mk('setWrapupPeriod', '["year"]'), mk('toggleWrapupSnapshot', '')];
const el = {contains: e => chips.includes(e), querySelectorAll: () => chips2};
let chips2 = chips;
globalThis.document = {get activeElement() { return activeEl; }};
%s
const r = {};
const run = (active, replacement) => { activeEl = active; focused = null; chips2 = replacement; const c = _focusedControl(el); _refocus(el, c); return focused; };
const fresh = [mk('setWrapupPeriod', '["week"]'), mk('setWrapupPeriod', '["year"]'), mk('toggleWrapupSnapshot', '')];
r.period = run(chips[1], fresh);
r.snapshot = run(chips[2], fresh);
r.sameAction = run(chips[0], fresh);
r.gone = run(chips[1], [fresh[0]]);
r.body = run(body, fresh);
r.elsewhere = run({dataset: {action: 'x'}}, fresh);
console.log(JSON.stringify(r));
""" % helpers) if helpers.strip() else {}
    if out is not None:
        check("the pressed period chip's replacement takes focus", out.get("period") == 'setWrapupPeriod["year"]')
        check("Snapshot's replacement takes focus", out.get("snapshot") == "toggleWrapupSnapshot")
        check("a chip with other arguments is not mistaken for it", out.get("sameAction") == 'setWrapupPeriod["week"]')
        check("a control the repaint dropped leaves focus alone", out.get("gone") is None)
        check("focus on <body> is not taken", out.get("body") is None)
        check("focus outside the page is left alone", out.get("elsewhere") is None)


# ── 11. Settings -> Users: a redraw keeps focus on the pressed button ──────

def test_users_redraw_focus():
    """Disable/Enable and Delete data redraw the whole user table; the pressed
    button was busy (disabled) and then replaced, so focus fell to <body>
    (WCAG 2.4.3). The replacement, found by action and user id, takes it back."""
    src = _read("admin.js")
    m = re.search(r"let _keep = null;.*?(?=\nexport function _renderUsers)", src, re.S)
    helpers = m.group(0) if m else ""
    check("admin.js names the control a redraw must refocus", bool(helpers))
    out = _node("""
let activeEl = null, focused = null;
const body = {};
globalThis.document = {body, get activeElement() { return activeEl; }};
%s
const mk = (action, args, shown = true) => ({dataset: {action, args}, getClientRects: () => shown ? [1] : [], focus() { focused = action + args; }});
const table = () => [mk('toggleUser', '[1,false,"$el"]'), mk('toggleUser', '[2,false,"$el"]'), mk('deleteUserData', '[2,"m","$el"]')];
const pane = rows => ({querySelectorAll: () => rows});
const r = {};
const run = (pressed, active, targets) => { focused = null; activeEl = active; _keepFocus(pressed, 2); _restoreFocus(_keep, targets); return focused; };
const old = {dataset: {action: 'toggleUser', args: '[2,true,"$el"]'}};
r.toggle = run(old, body, [pane(table())]);
r.del = run({dataset: {action: 'deleteUserData'}}, body, [pane(table())]);
r.onButton = run(old, old, [pane(table())]);
r.moved = run(old, {dataset: {action: 'other'}}, [pane(table())]);
r.hiddenPane = run(old, body, [pane([mk('toggleUser', '[2,false,"$el"]', false)]), pane(table())]);
r.gone = run(old, body, [pane([mk('toggleUser', '[1,false,"$el"]')])]);
r.id12 = (() => { focused = null; activeEl = body; _keepFocus(old, 1); _restoreFocus(_keep, [pane([mk('toggleUser', '[12,false]'), mk('toggleUser', '[1,false]')])]); return focused; })();
console.log(JSON.stringify(r));
""" % helpers) if helpers else None
    if out is not None:
        check("Enable/Disable: the replacement toggle takes focus", out.get("toggle") == 'toggleUser[2,false,"$el"]')
        check("Delete data: the replacement button takes focus", out.get("del") == 'deleteUserData[2,"m","$el"]')
        check("focus already on a control is not moved by the helper", out.get("moved") is None)
        check("the visible pane's button is chosen, not a hidden twin", out.get("hiddenPane") == 'toggleUser[2,false,"$el"]')
        check("a row that is gone leaves focus alone", out.get("gone") is None)
        check("user 1 is not mistaken for user 12", out.get("id12") == "toggleUser[1,false]")


# ── 12. Recommendations: the chosen tab is marked, whoever loads the picks ──

def test_recs_category_tab():
    """Opening the view, a lane chip and Back from a search load the picks
    without a pressed tab: the category stayed filtered and no tab was active,
    so none was aria-selected either (WCAG 4.1.2). Runs the real loadRecs
    against the page's own tab buttons."""
    src = _read("recs.js")
    view = re.search(r'id="recs-view".*?<div class="toolbar">', markup(), re.S).group(0)
    args = [json.loads(a) for a in re.findall(r"class=\"cat-tab[^>]*data-args='([^']*)'", view)]
    check("the page has a tab per category", [a[0] for a in args] == [None, "movie", "show", "anime", "music"])
    out = _node("""
const tabs = %s.map(a => { const on = new Set(); return {dataset: {args: JSON.stringify(a)}, on,
  classList: {add: c => on.add(c), remove: c => on.delete(c)}}; });
const content = {innerHTML: ''};
globalThis.document = {getElementById: () => content, querySelectorAll: () => tabs};
const state = {currentRecsCategory: null, currentRecsLane: 'all'};
const _focusOutOfContent = () => {}, _stopRecsPoll = () => {}, skeletonHtml = () => '', t = k => k, _errHtml = e => String(e), _laneParam = () => '';
const _refreshWishMode = async () => {}, api = () => new Promise(() => {});
%s
%s
const active = () => tabs.filter(b => b.on.has('active')).map(b => JSON.parse(b.dataset.args)[0]);
const r = {};
loadRecs(); r.open = active();
loadRecs('movie', tabs[1]); r.pressed = active();
loadRecs('movie'); r.reload = active();
loadRecs('music'); r.other = active();
loadRecs(null); r.all = active();
console.log(JSON.stringify(r));
""" % (json.dumps(args), _fn(src, "_categoryTab"), _fn(src, "loadRecs")))
    if out is not None:
        check("opening the view marks All", out.get("open") == [None])
        check("a pressed tab is marked", out.get("pressed") == ["movie"])
        check("a reload without a button keeps the category's tab marked", out.get("reload") == ["movie"])
        check("another category moves the mark, one tab at a time", out.get("other") == ["music"])
        check("back to every category marks All", out.get("all") == [None])


# ── 13. Recommendations: a repaint hands the focus on ───────────────────────

def test_recs_keep_focus():
    """Hide, Back from a search and Cancel sit inside the picks they repaint:
    the focus fell to the page (WCAG 2.4.3). Runs the real functions; the
    content stub drops its controls, and the focus with them, like a browser."""
    src = _read("recs.js")
    out = _node("""
const body = {name: 'body'};
const mk = (name, action, args) => ({name, dataset: {action, args: JSON.stringify(args || [])},
  classList: {add() {}, remove() {}}, focus() { document.activeElement = this; }});
const tabs = [null, 'movie'].map(c => mk('tab:' + c, 'loadRecs', [c, '$el'])), field = mk('field');
let kids = [], titles = [], onCancel = null, answer = null;
const drop = () => { if (kids.includes(document.activeElement)) document.activeElement = body; kids = []; };
const content = {
  contains: n => kids.includes(n),
  set innerHTML(h) {
    drop();
    kids = h.includes('YEAR') ? titles.map(x => mk('hide:' + x, 'hideYearAgo'))
      : h.includes('reloadRecs') ? [mk('back', 'reloadRecs')] : [];
  },
};
globalThis.document = {activeElement: body,
  getElementById: id => id === 'recs-content' ? content : {value: 'calm mood'},
  querySelectorAll: s => s.includes('cat-tab') ? tabs : kids.filter(k => k.dataset.action === 'hideYearAgo')};
const state = {currentRecsCategory: null, currentRecsLane: 'all'};
const _stopRecsPoll = () => {}, skeletonHtml = () => '', t = k => k, th = t, toast = () => {}, esc = t;
const _errHtml = e => 'ERR ' + e, _laneParam = () => '', _refreshWishMode = async () => {};
const _fmtAbs = t, _fmtRel = t, escAttr = t, act = a => a, emptyHtml = () => '', genreNames = t;
const _becauseSections = () => '', _recSection = () => '', _yearAgoRow = async () => 'YEAR';
let duringLoad = null;
const api = async (url, method, data) => {
  if (data) { titles = titles.filter(x => x !== data.title); return {}; }
  if (url.includes('semantic-search')) return new Promise(r => { answer = r; });
  duringLoad?.();
  return {recommendations: [{lane: 'library'}]};
};
const progressPanel = (el, o) => {
  drop(); onCancel = o.onCancel; kids = [mk('cancel')];
  return {push() {}, stop: drop};
};
let _searchSeq = 0;
%s
const at = () => document.activeElement.name;
const tick = () => new Promise(r => setTimeout(r, 0));
const hide = async (names, i) => {
  titles = names; await loadRecs(state.currentRecsCategory);
  kids[i].focus(); await hideYearAgo(names[i], kids[i]); await tick();
  return at();
};
(async () => {
  const r = {};
  r.first = await hide(['A', 'B', 'C'], 0);
  r.last = await hide(['A', 'B', 'C'], 2);
  r.only = await hide(['A'], 0);
  duringLoad = () => field.focus();
  r.movedOn = await hide(['A', 'B'], 0);
  duringLoad = null;
  state.currentRecsCategory = 'movie';
  field.focus(); searchLibrary(); await tick();
  r.searching = at();
  kids[0].focus(); onCancel(); await tick();
  r.cancel = at();
  searchLibrary(); await tick();
  kids[0].focus(); answer({results: []}); await tick();
  r.answered = at();
  kids[0].focus(); reloadRecs(); await tick();
  r.back = at();
  field.focus(); await loadRecs('movie');
  r.outside = at();
  console.log(JSON.stringify(r));
})();
""" % "\n".join(_fn(src, f) for f in ("_categoryTab", "_contentHasFocus", "_focusOutOfContent", "loadRecs",
                                      "reloadRecs", "searchLibrary", "hideYearAgo")))
    if out is not None:
        check("Hide moves to the next title's Hide", out.get("first") == "hide:B")
        check("Hide on the last title moves to the one before", out.get("last") == "hide:B")
        check("Hide on the only title moves to the category tab", out.get("only") == "tab:null")
        check("a user who moved on while the picks loaded is left alone", out.get("movedOn") == "field")
        check("a search leaves the focus in its field", out.get("searching") == "field")
        check("Cancel of a search moves to the category tab", out.get("cancel") == "tab:movie")
        check("results arriving while Cancel has the focus hand it on", out.get("answered") == "tab:movie")
        check("Back from a search moves to the category tab", out.get("back") == "tab:movie")
        check("a repaint leaves focus outside the picks alone", out.get("outside") == "field")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - a crashed test is a failure, not a stop
                check.failed += 1
                print(f"  FAIL  {name} crashed: {type(e).__name__}: {e}")
    check.done()
