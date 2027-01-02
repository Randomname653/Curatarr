"""Chat client: the stream controller, the thread the pane and + New act on,
the guarded discussion entry points, and the single task stream.

Pinned: + New wiped the free-chat log from inside a discussion;
a stalled stream locked the composer for good; per-token markdown parsing
grew quadratically; a 409 burned the one-shot Level-2 flag; the history
pane never loaded; two EventSources could open at once; and a quote in a
poster URL opened a second url() past the image proxy. Node runs the pure
helpers where it is installed (CI has it); the wiring is pinned statically.

    python tests/test_chat_client.py
"""
import _harness  # noqa: F401,I001 - first: temp stores

from _i18n_js import i18n_js

import json
import pathlib
import re
import shutil
import subprocess
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_JS = _ROOT / "frontend" / "js"


def _read(name: str) -> str:
    return (_JS / name).read_text(encoding="utf-8")


def _function(src: str, name: str) -> str:
    """The source of a top-level ``export function name(...) {...}``."""
    m = re.search(r"^export (?:async )?function %s\(.*?^\}$" % re.escape(name), src, re.M | re.S)
    assert m, f"{name}() not found"
    return m.group(0).removeprefix("export ")


def _node(js: str) -> str | None:
    node = shutil.which("node")
    if not node:
        print("  (node not installed - checked statically)")
        return None
    r = subprocess.run([node, "-"], input=js, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr[:800]
    return r.stdout


# ── the thread id: one rule on both sides ───────────────────────────────────

_CONTEXTS = [
    None,
    {"kind": "deletion_proposal", "proposal_id": 12},
    {"action": "deletion", "proposal_id": 12},
    {"kind": "deletion_proposal"},
    {"kind": "proactive_message", "message_id": 4},
    {"kind": "principle", "principle_id": 9},
    {"kind": "starter", "starter_id": 3},
    {"kind": "watched_title", "tmdb_id": 1234, "series_title": "Ignored"},
    {"type": "watched_title", "series_title": "Series A!  (2000)", "title": "Ep 1"},
    {"kind": "watched_title", "title": "Film B — Édition Spéciale"},
    {"kind": "watched_title", "title": "x" * 120},
    {"kind": "watched_title", "title": "!!!"},
    {"kind": "something_new", "proposal_id": 1},
    {"kind": "tonight"},
]


def test_the_client_names_the_same_thread_as_the_server():
    """+ New, the anchor re-fetch, the memory flush and the history pane all
    target the client's thread id. Principle / starter / watched-title
    threads used to fall through to "general" here."""
    from src.routers.chat import _thread_id_for
    from src.schemas.chat import DiscussContext
    want = [_thread_id_for(DiscussContext(**c) if c else None) for c in _CONTEXTS]
    fn = _function(_read("chat.js"), "_threadIdForContext")
    out = _node(fn + f"\nprocess.stdout.write(JSON.stringify({json.dumps(_CONTEXTS)}.map(_threadIdForContext)));")
    if out is None:
        for kind in ("principle", "starter", "watched_title", "proactive_message", "deletion_proposal"):
            assert f"'{kind}'" in fn, f"_threadIdForContext lost the {kind} thread"
        return
    assert json.loads(out) == want, f"client {out} != server {want}"


def test_a_poster_url_cannot_open_a_second_css_url():
    fn = _function(_read("chat.js"), "_cssUrl")
    cases = ['/a"), url("https://tracker.example/x', "/poster.jpg", "javascript:alert(1)",
             "https://image.tmdb.org/t/p/w780/a'b.jpg", "/a\\\"), url(//evil"]
    out = _node("globalThis.location = {origin: 'http://curatarr.local'};\n" + fn
                + f"\nprocess.stdout.write(JSON.stringify({json.dumps(cases)}.map(_cssUrl)));")
    if out is None:
        assert "encodeURIComponent" in fn and "new URL(" in fn
        return
    got = json.loads(out)
    for raw, css in zip(cases, got):
        if css is None:
            continue
        inner = css[len('url("'):-len('")')]
        # Inside a double-quoted url() only a quote, a backslash or a newline ends it.
        assert css.startswith('url("') and css.endswith('")') and not re.search(r'["\\\n\r]', inner), \
            f"{raw!r} -> {css!r}"
    assert got[2] is None, "a non-http(s) URL must not reach url()"
    assert got[1] == 'url("http://curatarr.local/poster.jpg")'


# ── the stream controller ───────────────────────────────────────────────────

def test_the_stream_is_abortable_and_watched():
    chat = _read("chat.js")
    send = _function(chat, "sendMessage")
    assert "new AbortController()" in send and "signal: ctrl.signal" in send
    assert "arm(STREAM_IDLE_MS)" in send and "arm(STREAM_HEADERS_MS)" in send, \
        "a stalled read must not hold the composer for good"
    m = re.search(r"const STREAM_IDLE_MS = ([\d_]+);", chat)
    assert m and int(m.group(1).replace("_", "")) >= 3 * 15_000, \
        "the idle limit must cover several of the server's 15 s keepalives"
    assert "requestAnimationFrame(paint)" in send, "one markdown parse per frame, not per token"
    assert "thinking.innerHTML = renderMarkdown(fullResponseText)" not in chat
    # The partial reply survives a dropped connection; the note goes beside it.
    assert "thinking.textContent = e.message" not in chat
    assert "if (_busyStreaming()) return;" in send


def test_the_one_shot_reevaluate_flag_survives_a_refused_send():
    send = _function(_read("chat.js"), "sendMessage")
    assert send.index("if (!resp.ok)") < send.index("ctx.reevaluate = false"), \
        "a 409 must not spend the Level-2 framing"


def test_new_chat_clears_the_active_thread_and_stops_the_stream():
    new = _function(_read("chat.js"), "newChat")
    assert "thread_id=general" not in new, "+ New wiped free chat from inside a discussion"
    assert "const tid = activeThreadId();" in new
    assert new.index("abortActiveStream()") < new.index("'DELETE'"), \
        "a reply still streaming would land in the cleared thread"


def test_the_anchor_refetch_targets_the_active_thread():
    fn = _function(_read("chat.js"), "correctChatAnchor")
    assert "thread_id: activeThreadId()" in fn and "thread_id: 'general'" not in fn


# ── the stream watchdog, run for real ───────────────────────────────────────
# The real sendMessage (with the real limits and abort helpers) on a virtual
# clock: a fake fetch whose body yields scripted frames at virtual times, a
# minimal DOM, and timers that only fire when the test advances the clock.

_RIG = i18n_js() + r"""
const T = [];                                   // virtual timers: {at, fn, id}
let NOW = 0, NEXT_ID = 1;
globalThis.setTimeout = (fn, ms) => { const id = NEXT_ID++; T.push({at: NOW + (ms || 0), fn, id}); return id; };
globalThis.clearTimeout = id => { const i = T.findIndex(t => t.id === id); if (i >= 0) T.splice(i, 1); };
const flush = () => new Promise(r => setImmediate(r));
async function advance(ms) {                    // fire due timers in time order
  const end = NOW + ms;
  for (;;) {
    await flush(); await flush();
    T.sort((a, b) => a.at - b.at);
    if (!T.length || T[0].at > end) break;
    const t = T.shift(); NOW = t.at; t.fn();
  }
  NOW = end; await flush(); await flush();
}
function el(id) {
  return {id, textContent: '', innerHTML: '', value: '', disabled: false, style: {},
          isConnected: true, parentElement: null, previousElementSibling: null, siblings: [],
          classList: {contains: () => false, add() {}, remove() {}},
          setAttribute(k, v) { this[k] = v; }, focus() {}, remove() {},
          before(x) { this.siblings.push(x); }, after(x) { this.siblings.push(x); }};
}
const DOM = {'chat-input': el('chat-input'), 'send-btn': el('send-btn'), messages: el('messages')};
globalThis.document = {getElementById: id => DOM[id] || null, createElement: tag => el(tag)};
globalThis.requestAnimationFrame = fn => setTimeout(fn, 16);
globalThis.cancelAnimationFrame = id => clearTimeout(id);
globalThis.localStorage = globalThis.sessionStorage = {getItem: () => ''};
const state = {token: 't', pendingDiscussContext: null};
const BUBBLE = el('bubble');
const haptic = () => {}, addMsg = () => {}, _follow = () => {}, _atBottom = () => true,
      toast = () => {}, loadUnreadMessages = () => {}, renderMarkdown = s => s,
      addThinkingMsg = () => BUBBLE, _threadIdForContext = () => 'general',
      showEarlierChat = () => {};
let DIALOG = null;
const activeDialog = () => DIALOG;
let WORK = 0;
const modelWorkStarted = () => WORK++, modelWorkEnded = () => WORK--;
const turnProgress = () => ({push() {}, stop() {}, handoff() { return null; }, failed: null});
const _endProgress = (b, note) => { b.textContent = note; };

// The fake server: SCRIPT = {headersAt, frames: [[t, text], ...], endAt}
let SCRIPT = null, FETCHED = null;
globalThis.fetch = (url, opts) => new Promise((resolve, reject) => {
  FETCHED = {url, opts};
  const sig = opts.signal;
  const abortErr = () => Object.assign(new Error('aborted'), {name: 'AbortError'});
  sig.addEventListener('abort', () => reject(abortErr()));
  setTimeout(() => {
    const queue = SCRIPT.frames.map(([t, text]) => ({t, text}));
    let waiting = null;
    const enc = new TextEncoder();
    for (const f of queue) setTimeout(() => {
      f.ready = true; if (waiting) { const w = waiting; waiting = null; w(); }
    }, f.t);
    if (SCRIPT.endAt != null) setTimeout(() => { SCRIPT.ended = true; if (waiting) { const w = waiting; waiting = null; w(); } }, SCRIPT.endAt);
    resolve({ok: true, body: {getReader: () => ({
      read: () => new Promise((res, rej) => {
        sig.addEventListener('abort', () => rej(abortErr()));
        const take = () => {
          const f = queue.find(q => q.ready && !q.taken);
          if (f) { f.taken = true; return res({done: false, value: enc.encode(f.text)}); }
          if (SCRIPT.ended) return res({done: true});
          waiting = take;
        };
        take();
      })})}});
  }, SCRIPT.headersAt);
});
"""


def _watchdog(script: dict, steps: list) -> list | None:
    """Run the real sendMessage against ``script``; after each advance in
    ``steps`` (virtual ms) record what a user would see."""
    chat = _read("chat.js")
    consts = "\n".join(re.findall(r"^const STREAM_(?:IDLE|HEADERS)_MS = [\d_]+;$", chat, re.M))
    assert consts.count("const") == 2, "the stream limits moved"
    body = "\n".join([consts, "let _stream = null;", "let _tonightAsk = false;", _function(chat, "abortActiveStream"),
                      _function(chat, "_busyStreaming"), _function(chat, "sendMessage")])
    drive = f"""
SCRIPT = {json.dumps(script)};
DOM['chat-input'].value = 'hello';
(async () => {{
  const out = [];
  const turn = sendMessage();
  for (const ms of {json.dumps(steps)}) {{
    await advance(ms);
    out.push({{t: NOW, streaming: !!_stream, composer: !DOM['chat-input'].disabled,
              text: BUBBLE.textContent || BUBBLE.innerHTML,
              note: BUBBLE.siblings.map(s => s.textContent).join(' | '), work: WORK}});
  }}
  await advance(1); await turn;
  process.stdout.write(JSON.stringify(out));
}})();
"""
    out = _node(_RIG + body + drive)
    return None if out is None else json.loads(out)


_TOKEN = 'data: {"token": "%s"}\n'
_DONE = 'data: {"done": true}\n'


def test_a_stream_that_goes_quiet_after_the_headers_is_dropped_at_45_s():
    got = _watchdog({"headersAt": 100, "frames": []}, [100 + 44_000, 2_000])
    if got is None:
        return
    at_44, at_46 = got
    assert at_44["streaming"] and not at_44["composer"], at_44
    assert not at_46["streaming"] and at_46["composer"], "a dead stream must free the composer"
    assert "went quiet" in at_46["text"], at_46
    assert at_46["work"] == 0, "the model-work indicator must end with the turn"


def test_keepalives_hold_a_slow_turn_open_until_its_reply():
    # The server's 15 s keepalives for two minutes (queue, cold load, think),
    # then the reply: 2 min > 45 s, yet the watchdog never fires.
    frames = [[100 + 15_000 * i, ": keepalive\n\n"] for i in range(1, 9)]
    # The reply's first token shares its chunk with a keepalive: the comment
    # line must be skipped, not end the parse of the chunk.
    frames += [[121_000, ": keepalive\n\n" + _TOKEN % "Hello"], [121_100, _DONE]]
    got = _watchdog({"headersAt": 100, "frames": frames, "endAt": 121_200}, [120_000, 2_000])
    if got is None:
        return
    mid, end = got
    assert mid["streaming"] and "went quiet" not in mid["text"], mid
    assert not end["streaming"] and end["text"] == "Hello" and end["note"] == "", end


def test_the_header_phase_gets_its_own_wider_limit():
    # No headers yet (the server is still building context): 45 s is not
    # enough to give up, 300 s is.
    got = _watchdog({"headersAt": 10_000_000, "frames": []}, [200_000, 101_000])
    if got is None:
        return
    at_200, at_301 = got
    assert at_200["streaming"], "the header phase must outlast the 45 s idle limit"
    assert not at_301["streaming"] and "went quiet" in at_301["text"], at_301


def test_a_partial_reply_survives_the_drop_with_a_note_beside_it():
    got = _watchdog({"headersAt": 100, "frames": [[200, _TOKEN % "Half a "]]}, [1_000, 46_000])
    if got is None:
        return
    _, dropped = got
    assert dropped["text"] == "Half a ", "the partial reply must stay on screen"
    assert "went quiet" in dropped["note"] and "not saved" in dropped["note"], dropped


# ── where the focus is when a reply ends ────────────────────────────────────

def test_a_finished_reply_takes_the_focus_only_from_someone_still_at_the_composer():
    # The user moves on (or not) while the reply streams; the real sendMessage
    # then ends the turn. ``None``: focus stayed where the user had put it.
    chat = _read("chat.js")
    consts = "\n".join(re.findall(r"^const STREAM_(?:IDLE|HEADERS)_MS = [\d_]+;$", chat, re.M))
    body = "\n".join([consts, "let _stream = null;", "let _tonightAsk = false;", _function(chat, "abortActiveStream"),
                      _function(chat, "_busyStreaming"), _function(chat, "sendMessage")])
    out = _node(_RIG + body + """
document.body = el('body');
let TOOK = null;
DOM['chat-input'].focus = () => { TOOK = 'chat-input'; };
async function endWith(at, dialog = null) {
  SCRIPT = {headersAt: 10, frames: [[20, 'data: {"token": "Hi"}\\n'], [500, 'data: {"done": true}\\n']], endAt: 510};
  DOM['chat-input'].value = 'hello';
  TOOK = null; DIALOG = null;
  const turn = sendMessage();
  await advance(100);
  document.activeElement = at; DIALOG = dialog;
  await advance(1000); await turn;
  return TOOK;
}
(async () => {
  const r = {};
  r.page = await endWith(document.body);
  r.input = await endWith(DOM['chat-input']);
  r.send = await endWith(DOM['send-btn']);
  r.elsewhere = await endWith(el('msg-bell'));
  r.dialog = await endWith(el('confirm-cancel'), el('dialog'));
  r.dialogText = await endWith(document.body, el('dialog'));
  process.stdout.write(JSON.stringify(r));
})();
""")
    if out is None:
        return
    got = json.loads(out)
    for still_there in ("page", "input", "send"):
        assert got[still_there] == "chat-input", f"{still_there}: the next message needs a click first"
    for moved_on in ("elsewhere", "dialog", "dialogText"):
        assert got[moved_on] is None, f"{moved_on}: the finished reply pulled the focus into the message box"


# ── where the focus goes when a control takes itself away ───────────────────

_FOCUS_RIG = i18n_js() + r"""
let AT = null, DIALOG = null, HISTORY = [];
const body = {name: 'body'};
// A small tree: removing, hiding or disabling the focused node drops the focus to <body>.
class Node {
  constructor(name) { Object.assign(this, {name, kids: [], up: null, attrs: {}, on: {}, className: '', dataset: {},
    textContent: '', _hidden: false, _disabled: false, classList: {add() {}, remove() {}}, scrollTop: 0, scrollHeight: 0}); }
  contains(n) { for (; n; n = n.up) if (n === this) return true; return false; }
  _drop(n) { if (n.contains(AT)) { AT = body; n.on.blur?.(); } }
  set hidden(v) { this._hidden = v; if (v) this._drop(this); } get hidden() { return this._hidden; }
  set disabled(v) { this._disabled = v; if (v) this._drop(this); } get disabled() { return this._disabled; }
  set id(v) { this._id = v; } get id() { return this._id; }
  set innerHTML(h) {
    this.replaceChildren();
    for (const m of h.matchAll(/<button[^>]*>([^<]*)/g)) this.appendChild(mk(m[1]));
  }
  appendChild(k) { return this.insertBefore(k, null); }
  insertBefore(k, ref) { k.up = this; const i = this.kids.indexOf(ref); this.kids.splice(i < 0 ? this.kids.length : i, 0, k); return k; }
  replaceChildren() { for (const k of this.kids) this._drop(k); this.kids = []; }
  remove() { const u = this.up; if (!u) return; u._drop(this); u.kids.splice(u.kids.indexOf(this), 1); this.up = null; }
  get firstChild() { return this.kids[0] || null; }
  all() { return this.kids.flatMap(k => [k, ...k.all()]); }
  querySelectorAll(sel) {
    const [last, ...up] = sel.split(' ').reverse();
    const is = (n, q) => q[0] === '.' ? q.slice(1).split('.').every(c => n.className.split(' ').includes(c)) : n.tag === q;
    return this.all().filter(n => is(n, last) && up.every(q => { for (let p = n.up; p; p = p.up) if (is(p, q)) return true; }));
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  matches() { return this.ring !== false; }
  addEventListener(ev, fn) { this.on[ev] = fn; }
  removeAttribute(k) { if (k === 'tabindex') delete this.tabIndex; }
  setAttribute() {} scrollTo() {}
  focus() { if (this._hidden || this._disabled || !(this.tag === 'button' || this.tabIndex === -1)) return;
    const was = AT; AT = this; was?.on?.blur?.(); }
}
const mk = (name, tag = 'button', cls = '') => Object.assign(new Node(name), {tag, className: cls, textContent: name});
const IDS = {};
const put = (id, n = mk(id, 'div')) => { n.id = id; return IDS[id] = n; };
const find = id => IDS[id] || IDS.messages.all().find(n => n.id === id) || null;
const LANDING = mk('landing first');
globalThis.document = {body, get activeElement() { return AT; }, getElementById: find, createElement: tag => mk(tag, tag),
  querySelector: sel => sel.startsWith('#landing') ? LANDING : null};
globalThis.window = {matchMedia: () => ({matches: false})};
const activeDialog = () => DIALOG, toast = () => {}, haptic = () => {}, act = () => '', esc = s => s, _errMsg = e => String(e),
  loadUnreadMessages = () => {}, _flushThreadMemories = () => {}, _busyStreaming = () => false, _follow = () => {},
  _threadIdForContext = () => 'general', activeThreadId = () => 'general', _quietRepaint = (m, paint) => paint(),
  _setDiscussBanner = () => { IDS['discuss-banner'].hidden = true; }, _stream = null,
  exclusionCheck = () => null, exclusionChoice = () => true, deleteFateLines = async () => '', _deleteBody = () => '',
  confirmDialog = async () => ({ok: true}),
  _historyBubble = m => mk(m, 'div', 'msg'), _loadThread = async () => HISTORY.shift(),
  addMsg = text => IDS.messages.appendChild(mk(text, 'div', 'msg'));
const state = {pendingDiscussContext: null};
let API = async () => ({ok: true});
const api = (...a) => API(...a);
"""


def _private(src: str, start: str) -> str:
    m = re.search(r"^%s.*?^\}[;]?$" % re.escape(start), src, re.M | re.S)
    assert m, f"{start} not found"
    return m.group(0)


def test_a_control_that_takes_itself_away_hands_the_focus_on():
    # Each press removes, hides, disables or repaints the button it came from.
    # "body" would leave a keyboard user nowhere on the page.
    chat = _read("chat.js")
    parts = ["let _threadSeq = 0;"]
    for start in ("const _focusWasIn", "function _focusLanding", "function _focusText", "function _historyErrorRow",
                  "async function _showThread"):
        parts.append(_private(chat, start))
    parts += re.findall(r"^const (?:_focusLostFrom|_onRetry) = .*;$", chat, re.M)
    parts += [_function(chat, n) for n in ("jumpLatest", "correctChatAnchor", "answerFollowup", "hideFollowup",
                                           "restoreChatHistory", "showEarlierChat", "exitDiscussion",
                                           "deleteFromDiscussion")]
    out = _node(_FOCUS_RIG + "\n".join(parts) + r"""
function page() {
  for (const k in IDS) delete IDS[k];
  DIALOG = null; HISTORY = []; API = async () => ({ok: true}); state.pendingDiscussContext = null;
  const msgs = put('messages', mk('messages', 'div'));
  put('landing', msgs.appendChild(mk('landing', 'div')));
  put('followup-panel').innerHTML = '<button>Loved it</button><button>Not now</button>';
  const banner = put('discuss-banner');
  put('discuss-delete-btn', banner.appendChild(mk('Delete & exit')));
  banner.appendChild(mk('Exit'));
  put('recheck-btn', mk('Re-enrich')).querySelector = () => null;
  put('jump-latest', mk('New reply'));
  return msgs;
}
const where = () => AT.name + (AT.tag === 'button' ? '' : AT === body ? '' : ':text');
const press = async (btn, fn) => { AT = btn; await fn(); return where(); };
(async () => {
  const r = {};
  let m = page(), panel = IDS['followup-panel'];
  r.not_now = await press(panel.kids[1], hideFollowup);
  page(); panel = IDS['followup-panel'];
  r.verdict = await press(panel.kids[0], () => answerFollowup(1, 'loved', 'x', panel.kids[0]));
  r.done = await press(panel.kids[1], hideFollowup);
  page(); panel = IDS['followup-panel'];
  API = async () => { AT = IDS['jump-latest']; return {ok: true}; };
  r.verdict_moved_on = await press(panel.kids[0], () => answerFollowup(1, 'loved', 'x', panel.kids[0]));
  page(); panel = IDS['followup-panel'];
  API = async () => { DIALOG = {}; return {ok: true}; };
  r.verdict_dialog = await press(panel.kids[0], () => answerFollowup(1, 'loved', 'x', panel.kids[0]));

  m = page(); m.appendChild(mk('old', 'div', 'msg')); m.appendChild(mk('reply', 'div', 'msg'));
  r.jump = await press(IDS['jump-latest'], jumpLatest);
  const reply = AT; IDS['recheck-btn'].focus(); r.tabindex_after_blur = reply.tabIndex ?? null;
  page().appendChild(mk('reply', 'div', 'msg')); IDS['jump-latest'].ring = false;
  r.jump_by_mouse = await press(IDS['jump-latest'], jumpLatest);

  m = page(); HISTORY = [['a', 'b']]; AT = body; await restoreChatHistory();
  r.boot_leaves_focus = where();
  r.unfold = await press(find('earlier-chat-btn'), showEarlierChat);
  m = page(); HISTORY = [null, null, ['a']]; AT = body; await restoreChatHistory();
  r.boot_retry_failed = await press(m.querySelector('.load-err button'), restoreChatHistory);
  r.boot_retry = await press(m.querySelector('.load-err button'), restoreChatHistory);
  m = page(); HISTORY = [null, []]; AT = body; await restoreChatHistory();
  r.boot_retry_empty = await press(m.querySelector('.load-err button'), restoreChatHistory);
  r.boot_retry_empty_error = !!m.querySelector('.load-err');
  m = page(); HISTORY = [null, []]; AT = body; await restoreChatHistory();
  r.boot_empty_moved_on = await press(IDS['jump-latest'], restoreChatHistory);
  m = page(); HISTORY = [null, null, ['a']]; AT = body; await _showThread('t');
  r.thread_retry_failed = await press(m.querySelector('.load-err button'), () => _showThread('t'));
  r.thread_retry = await press(m.querySelector('.load-err button'), () => _showThread('t'));

  page(); HISTORY = [['a']];
  r.exit = await press(IDS['discuss-banner'].kids[1], exitDiscussion);
  const del = () => { page(); HISTORY = [['a']];
    state.pendingDiscussContext = {kind: 'deletion_proposal', proposal_id: 3, title: 'Film B'}; };
  del(); r.delete_exit = await press(IDS['discuss-delete-btn'], deleteFromDiscussion);
  del(); API = async url => url.includes('approve') ? {limbo: true, error: 'down'} : {};
  r.delete_unreachable = await press(IDS['discuss-delete-btn'], deleteFromDiscussion);
  page(); r.re_enrich = await press(IDS['recheck-btn'], correctChatAnchor);
  process.stdout.write(JSON.stringify(r));
})();
""")
    if out is None:
        return
    got = json.loads(out)
    want = {
        "not_now": "landing first", "verdict": "Tell the curator why", "done": "landing first",
        "verdict_moved_on": "New reply", "verdict_dialog": "body",
        "jump": "reply:text", "tabindex_after_blur": None, "jump_by_mouse": "body",
        "boot_leaves_focus": "body", "unfold": "messages:text",
        "boot_retry_failed": "button", "boot_retry": "button",
        "boot_retry_empty": "landing first", "boot_retry_empty_error": False, "boot_empty_moved_on": "New reply",
        "thread_retry_failed": "button", "thread_retry": "messages:text",
        "exit": "div:text", "delete_unreachable": "Delete & exit", "re_enrich": "Re-enrich",
    }
    closed = got.pop("delete_exit")
    wrong = {k: (got[k], v) for k, v in want.items() if got[k] != v}
    assert not wrong, f"(got, wanted): {wrong}"
    assert "Film B" in closed and closed.endswith(":text"), closed


# ── the thread pane ─────────────────────────────────────────────────────────

def test_every_way_into_a_thread_is_guarded_and_loads_its_history():
    chat, dels, notes = _read("chat.js"), _read("deletions.js"), _read("notifications.js")
    entries = [(chat, "discussDeletion"), (chat, "useStarter"), (chat, "discussLastPlayed"),
               (dels, "onReevaluateDeletion"), (notes, "discussPrinciple"),
               (chat, "replyToCurator")]
    for src, name in entries:
        fn = _function(src, name)
        assert "_busyStreaming()" in fn, f"{name}() switches threads under a running reply"
        assert "await enterThread(" in fn, f"{name}() does not load the thread's history"
        assert "state.pendingDiscussContext = " not in fn, f"{name}() sets the context around enterThread()"
    assert "_busyStreaming()" in _function(chat, "discussInChat")
    exit_ = _function(chat, "exitDiscussion")
    assert "_busyStreaming()" in exit_ and "await _showThread('general')" in exit_
    show = _function(chat, "enterThread")
    assert "_showThread(_threadIdForContext(ctx), opener)" in show


def test_a_history_load_never_paints_over_a_newer_thread():
    chat = _read("chat.js")
    show = re.search(r"async function _showThread\(.*?^\}$", chat, re.M | re.S).group(0)
    assert show.index("++_threadSeq") < show.index("await _loadThread") < show.index("seq !== _threadSeq")
    assert "_threadSeq++" in _function(chat, "newChat")
    restore = _function(chat, "restoreChatHistory")
    assert "seq !== _threadSeq" in restore and ".msg.user" in restore, \
        "the boot restore must not clobber a turn the user already sent"
    bubble = re.search(r"function _historyBubble\(.*?^\}$", chat, re.M | re.S).group(0)
    assert "renderMarkdown(" in bubble and "div.textContent = m.content" in bubble, \
        "saved replies are model output: sanitized markdown; user turns are text"


def test_the_pane_is_restored_on_boot():
    auth = _read("auth.js")
    assert "restoreChatHistory } from './chat.js'" in auth
    assert "restoreChatHistory();" in _function(auth, "showApp")


def test_a_protection_from_chat_reaches_the_deletions_cache():
    send = _function(_read("chat.js"), "sendMessage")
    assert "me.threadId.startsWith('deletion_proposal:')" in send
    assert "state._delProposalsAll = null" in send and "loadUnreadMessages()" in send


def test_a_slow_deletions_load_cannot_overwrite_a_newer_one():
    fn = _function(_read("deletions.js"), "loadDeletions")
    assert fn.count("seq !== _delLoadSeq") >= 2 and "const seq = ++_delLoadSeq;" in fn


# ── the task stream ─────────────────────────────────────────────────────────

def test_only_one_task_stream_opens():
    act = _read("activity.js")
    start = _function(act, "startTaskStream")
    assert "_taskStreamOpening" in start, "two callers could both pass the guard"
    opener = re.search(r"async function _openTaskStream\(.*?^\}$", act, re.M | re.S).group(0)
    after_await = opener[opener.index("await r.json()"):]
    assert "if (state.taskEventSource) return;" in after_await, "no re-check after the ticket await"
    assert "if (state.taskEventSource !== es) return;" in opener, \
        "a stale onerror must not clear a newer stream"
    assert "r.status === 401" in opener, "an expired session retried every 3 s forever"
    assert "setTimeout(startTaskStream" not in opener, "retries go through the one retry timer"
    for name in ("auth.js", "curation.js"):
        src = _read(name)
        assert "stopTaskStream()" in src and "taskEventSource.close()" not in src, name


# ── the evening question: only a chip or the Tonight card sends it ──────────

def _sent_contexts(drive_js: str) -> list | None:
    """Run the real fillPrompt / askTonight / sendMessage; return the
    discuss_context of every request the turns sent."""
    chat = _read("chat.js")
    consts = "\n".join(re.findall(r"^const STREAM_(?:IDLE|HEADERS)_MS = [\d_]+;$", chat, re.M))
    body = "\n".join([consts, "let _stream = null;", "let _tonightAsk = false;", "let _tonight = null;",
                      _function(chat, "abortActiveStream"), _function(chat, "_busyStreaming"),
                      _function(chat, "fillPrompt"), _function(chat, "askTonight"), _function(chat, "sendMessage")])
    drive = f"""
SCRIPT = {{headersAt: 10, frames: [[20, 'data: {{"done": true}}\\n']], endAt: 30}};
const SENT = [];
const _fetch = globalThis.fetch;
globalThis.fetch = (url, opts) => {{ SENT.push(JSON.parse(opts.body).discuss_context || null); return _fetch(url, opts); }};
async function turn(start) {{ const t = start(); await advance(100); await t; }}
(async () => {{
{drive_js}
  process.stdout.write(JSON.stringify(SENT));
}})();
"""
    out = _node(_RIG + body + drive)
    return None if out is None else json.loads(out)


def test_a_tonight_chip_sends_the_evening_question_once_then_typed_turns_send_nothing():
    got = _sent_contexts("""
  fillPrompt('What should I watch tonight?', 'tonight');
  await turn(sendMessage);
  DOM['chat-input'].value = 'and something lighter?';
  await turn(sendMessage);
  fillPrompt('I am in the mood for ', '');
  DOM['chat-input'].value = 'I am in the mood for a heist';
  await turn(sendMessage);
""")
    if got is None:
        return
    assert got == [{"kind": "tonight"}, None, None], got


def test_the_tonight_cards_ask_sends_its_question_as_the_evening_question():
    got = _sent_contexts("""
  _tonight = {ask: 'Was soll ich heute Abend schauen?', items: [{}], at: 0};
  await turn(askTonight);
""")
    if got is None:
        return
    assert got == [{"kind": "tonight"}], got


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"  FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{'all passed' if not fails else f'{fails} failed'}")
    sys.exit(1 if fails else 0)
