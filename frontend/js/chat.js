// ── CHAT ──────────────────────────────────────────────────────────────────────
import { loadVoiceIntro } from './tone.js';
import { EL, EVENT, _errMsg, _posterImg, act, activeDialog, actOn, btnBusy, btnDone, confirmDialog, esc, escAttr, safeUrl, haptic, proxyImg, renderMarkdown, resultError, toast } from './ui.js';
import { api, endsSession } from './api.js';
import { serverLabel, state } from './state.js';
import { _updateKbBadge } from './kb.js';
import { playlistCardHtml } from './wrapup.js';
import { showView } from './nav.js';
import { _deleteBody, deleteFateLines, exclusionCheck, exclusionChoice } from './deletions.js';
import { applyOrphanRepair } from './libraries.js';
import { loadUnreadMessages } from './notifications.js';
import { modelWorkEnded, modelWorkStarted, thinkingIndicator } from './brand.js';
import { t, th, word } from './i18n.js';
import { turnProgress } from './turn_progress.js';
export function handleKey(e) { if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();sendMessage();} }

export async function newChat() {
  // Clear conversation history for the active thread (free chat = "general")
  // and wipe the visible messages. Memories + library remain — only the
  // chat-message log gets reset, so the curator starts each new topic
  // without prior-turn baggage. The thread is read BEFORE the dialog: it
  // used to be hard-coded to "general", so + New inside a discussion wiped
  // the free-chat log and left the discussion's own log in place.
  const tid = activeThreadId();
  const res = await confirmDialog({
    title: t('chat.clear.title'), danger: true, confirmLabel: t('chat.clear.confirm'),
    body: `<p>${th('chat.clear.body')}</p>`,
  });
  if (!res.ok) return;
  // A reply still streaming would be persisted AFTER the wipe and open the
  // "fresh" thread. Aborting it disconnects the stream, and the server
  // never persists a turn whose client went away.
  abortActiveStream();
  _threadSeq++;                              // a history load in flight must not repaint the pane
  try {
    const url = `/api/chat/history?thread_id=${encodeURIComponent(tid)}`;
    try {
      await api(url, 'DELETE');
    } catch (e) {
      // 409: the server could not save this chat's memories before the wipe
      // (summarizer down). Clearing now would lose them, so ask first.
      if (e.status !== 409) throw e;
      const again = await confirmDialog({
        title: t('chat.clear.unsaved_title'), danger: true, confirmLabel: t('chat.clear.anyway'),
        body: `<p>${esc(_errMsg(e).replace(/,? or clear anyway with \?force=1\.?/, '.'))}</p><p>${th('chat.clear.unsaved_body')}</p>`,
      });
      if (!again.ok) return;
      await api(url + '&force=1', 'DELETE');
    }
    const msgs = document.getElementById('messages');
    if (msgs) {
      // Pass: + New is the explicit "start over" action, so it's also the
      // right moment to bring the glance/last-played/suggested-prompts
      // panels back -- they only die on send (see sendMessage()), not on
      // every view switch, so without this a user would see them exactly
      // once per page load and never again for the rest of the session.
      // The landing panels sit inside the live log but are not conversation:
      // aria-live="off" keeps their late-loading tiles from being read out.
      msgs.innerHTML = `
        <div class="msg assistant">${th('chat.fresh')}</div>
        <div id="landing" class="landing" aria-live="off">
          <div id="glance-panel" aria-live="off"></div>
          <div id="followup-panel" aria-live="off"></div>
          <div id="curator-panel" aria-live="off"></div>
          <div id="voice-panel" aria-live="off"></div>
          <div id="tonight-panel" aria-live="off"></div>
          <div id="moments-panel" aria-live="off"></div>
          <div id="last-played-panel" aria-live="off"></div>
          <div class="starters" id="suggested-prompts" aria-live="off">${_staticChipsHtml()}</div>
        </div>`;
      loadFollowupCard();
      loadCuratorCard();
      loadMomentsCards();
      loadTonightCard();
      loadVoiceIntro();
      loadGlancePanel();
      loadLastPlayed();
      loadStarters();
    }
    // Pass 27: + New also exits any active discussion thread — sticky
    // discuss-context shouldn't survive a chat reset.
    state.pendingDiscussContext = null;
    _setDiscussBanner(null);
  } catch (e) {
    toast(t('chat.clear.failed', {error: _errMsg(e)}), 'danger');
  }
}

// Pass 18: invalidate the cached enrichment for the chat's current
// anchor — the title Curatarr is currently focused on. Use case: the
// LLM said something factually wrong about the current topic and the
// cached profile keeps reproducing the error. After clicking, the next
// question re-runs the cascade and re-fetches metadata from the
// upstream APIs (TMDB / AniList / MusicBrainz). Memory + chat history
// are untouched — only the metadata cache row goes.
export async function correctChatAnchor() {
  const btn = document.getElementById('recheck-btn');
  if (!btn || btn.disabled) return;
  // The label span only: the button also carries its icon (phones show it alone).
  const label = btn.querySelector('.btn-label') || btn;
  const original = label.textContent;
  btn.disabled = true;
  btn.classList.add('busy');
  label.textContent = t('chat.refetch_busy');
  try {
    const r = await api('/api/chat/correct-anchor', 'POST', { thread_id: activeThreadId() });
    // Inject a small system note into the chat so the user sees what happened
    // without a modal interrupting their flow.
    const msgs = document.getElementById('messages');
    if (msgs) {
      const note = document.createElement('div');
      note.className = 'msg system';
      note.textContent = r.ok
        ? (word(r.message) || t('chat.refetch_done', {title: r.title}))
        : (word(r.reason) || t('chat.refetch_none'));
      msgs.appendChild(note);
      _follow(msgs, true);
    }
  } catch (e) {
    toast(t('chat.refetch_failed', {error: _errMsg(e)}), 'danger');
  } finally {
    btn.disabled = false;
    btn.classList.remove('busy');
    label.textContent = original;
    if (_focusLostFrom(btn)) btn.focus();
  }
}

// ── STREAM CONTROLLER ───────────────────────────────────────────────────────
// One chat stream at a time, abortable (+ New aborts it), with an idle
// watchdog. The server sends ': keepalive' at least every 15 s for the whole
// turn — queued for the GPU, cold-loading the model, evaluating the prompt,
// inside a <think> block — so 45 s of silence after the headers means the
// connection is dead, not slow. The headers come at once now (the context
// is built while the stream runs, its steps arrive live); the wider limit
// before them stays for a proxy that holds the response back.
const STREAM_IDLE_MS = 45_000;
const STREAM_HEADERS_MS = 300_000;
let _stream = null;                       // { ctrl, threadId }

// The thread the next turn (or the running one) lives on. The server names
// it in each stream's first frame; between streams it is derived from the
// discuss context exactly as chat.py's _thread_id_for does.
export function activeThreadId() {
  return _stream?.threadId || _threadIdForContext(state.pendingDiscussContext);
}

export function abortActiveStream(reason = 'superseded') {
  _stream?.ctrl.abort(reason);
  _stream = null;
}

// Every discuss / respond / review entry point starts here: switching the
// thread under a running reply would show the new banner over the old
// answer and send the next turn into a 409.
export function _busyStreaming() {
  if (!_stream) return false;
  toast(t('chat.still_answering'), 'amber');
  return true;
}

// The log follows a growing reply only while the reader is at the bottom;
// scrolled up to reread, they keep their place and a "New reply" pill
// offers the way down. force: the reader's own message always lands in view.
const NEAR_BOTTOM_PX = 96;
function _atBottom(msgs) { return msgs.scrollHeight - msgs.scrollTop - msgs.clientHeight < NEAR_BOTTOM_PX; }
export function _follow(msgs, force = false, wasAtBottom = null) {
  if (!msgs) return;
  const pill = document.getElementById('jump-latest');
  if (force || (wasAtBottom ?? _atBottom(msgs))) {
    msgs.scrollTop = msgs.scrollHeight;
    if (pill) pill.hidden = true;
  } else if (pill) {
    pill.hidden = false;
  }
}
export function jumpLatest() {
  const msgs = document.getElementById('messages');
  if (!msgs) return;
  msgs.scrollTo({top: msgs.scrollHeight, behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'});
  const pill = document.getElementById('jump-latest');
  // A pill reached by keyboard hands its focus to the newest message; after a
  // mouse or touch press the composer still takes it when the reply ends.
  const byKeyboard = pill === document.activeElement && pill.matches(':focus-visible');
  pill.hidden = true;
  if (byKeyboard) _focusText([...msgs.querySelectorAll('.msg')].pop());
}
let _pillBound = false;
function _bindJumpPill(msgs) {
  if (_pillBound || !msgs) return;
  _pillBound = true;
  msgs.addEventListener('scroll', () => {
    const pill = document.getElementById('jump-latest');
    if (pill && !pill.hidden && _atBottom(msgs)) pill.hidden = true;
  }, {passive: true});
}

// A turn that ends before its first word keeps its step list (what ran,
// for how long, where it stopped) under the note that says why it ended.
function _endProgress(bubble, note) {
  const steps = bubble.querySelector('.turn-steps');
  bubble.textContent = note;
  if (steps) { steps.open = true; bubble.appendChild(steps); }
}

export async function sendMessage() {
  if (_busyStreaming()) return;
  const inp = document.getElementById('chat-input');
  const btn = document.getElementById('send-btn');
  const text = inp.value.trim(); if (!text) return;
  inp.value = ''; inp.style.height = 'auto';
  inp.disabled = btn.disabled = true;
  document.getElementById('landing')?.remove();
  showEarlierChat();           // a send continues the thread: its history shows above it
  haptic('medium');
  addMsg(text, 'user');
  _follow(document.getElementById('messages'), true);
  const bubble = addThinkingMsg();

  // Pass 27: state.pendingDiscussContext is STICKY — it stays until the user
  // exits the discussion, starts a new chat, or opens another one. The
  // payload gets a snapshot so clearing a one-shot flag below cannot reach
  // back into this turn.
  const ctx = state.pendingDiscussContext || (_tonightAsk ? { kind: 'tonight' } : null);
  _tonightAsk = false;           // one turn: the follow-up is typed free chat
  const payload = { message: text, ...(ctx && { discuss_context: { ...ctx } }) };
  const ctrl = new AbortController();
  const me = _stream = { ctrl, threadId: _threadIdForContext(ctx) };
  modelWorkStarted();
  // Cancel always works: the server sees the stream close and frees the GPU
  // slot; the message goes back into the input.
  const status = turnProgress(bubble, { onCancel: () => ctrl.abort('cancelled') });

  let idle = null, rafId = 0, full = '', painted = '', gotDone = false, httpError = false;
  const arm = ms => { clearTimeout(idle); idle = setTimeout(() => ctrl.abort('idle'), ms); };
  // marked passes raw HTML through and the model can quote metadata text
  // from foreign sources: renderMarkdown sanitizes it and strips the
  // data-action / data-on-* attributes the dispatcher would run. One parse
  // per animation frame, not per token — the whole reply is re-parsed each
  // time, so per-token rendering grew quadratically with its length.
  const paint = () => {
    rafId = 0;
    if (full !== painted && bubble.isConnected) {
      const msgs = bubble.parentElement, stick = msgs ? _atBottom(msgs) : false;
      bubble.innerHTML = renderMarkdown(full); painted = full;
      _follow(msgs, false, stick);
    }
  };

  try {
    arm(STREAM_HEADERS_MS);
    const tok = state.token || localStorage.getItem('curatarr_token') || sessionStorage.getItem('curatarr_token') || '';
    const resp = await fetch('/api/chat/message', {
      method: 'POST',
      signal: ctrl.signal,
      headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${tok}` },
      body: JSON.stringify(payload),
    });

    if (!resp.ok) {
      httpError = true;
      status.stop();
      if (await endsSession(resp, '/api/chat/message')) return;
      const err = await resp.json().catch(() => ({ detail: resp.statusText }));
      // Pydantic 422 detail is an array of validation error objects — flatten to readable string
      bubble.textContent = Array.isArray(err.detail)
        ? err.detail.map(e => e.msg || JSON.stringify(e)).join('; ')
        : (err.detail || resp.statusText);
      return;
    }

    // Pass 81d: ``reevaluate`` fires the Level-2 framing on the FIRST turn
    // after the Reevaluate button only. It is spent once the server has
    // accepted the turn — a 409 used to burn it before anything ran.
    if (ctx?.reevaluate && state.pendingDiscussContext === ctx) ctx.reevaluate = false;

    // #messages is a live log (role="log", additions): without this a screen
    // reader would read every status line and every repainted frame of the
    // reply. Busy until the reply is complete, then it is read once.
    bubble.setAttribute('aria-busy', 'true');
    // The animated dots stay until the first real token, otherwise the
    // bubble flashes empty between the spinner and the first character.
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';
    while (!gotDone) {
      arm(STREAM_IDLE_MS);
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split('\n');
      buf = lines.pop(); // keep incomplete line
      for (const line of lines) {
        if (!line.startsWith('data: ')) continue;   // ': keepalive' only re-arms the watchdog
        let data;
        try { data = JSON.parse(line.slice(6)); } catch { continue; }
        if (data.thread) me.threadId = data.thread;
        if (data.step || data.status) status.push(data);
        if (data.warning && !bubble.previousElementSibling?.classList.contains('banner')) {
          // VRAM fallback / health warning from the backend — shown as a
          // small banner above the streaming bubble so the user knows the
          // response will be slower than usual.
          const banner = document.createElement('div');
          banner.className = 'banner ' + (data.severity === 'severe' ? 'danger' : 'warn');
          banner.style.alignSelf = 'stretch';
          banner.textContent = data.warning;
          bubble.before(banner);
        }
        if (data.token) {
          if (!full) {
            const past = status.handoff();
            bubble.textContent = '';
            if (past) bubble.before(past);
          }
          full += data.token;
          if (!rafId) rafId = requestAnimationFrame(paint);
        }
        if (data.titles) _titleRow(bubble, data.titles);
        if (data.done) { gotDone = true; break; }
      }
    }
  } catch (e) {
    if (e.name !== 'AbortError') console.warn('[chat] stream failed:', e);
  } finally {
    modelWorkEnded();
    clearTimeout(idle);
    status.stop();
    if (rafId) cancelAnimationFrame(rafId);
    paint();                                      // the last frame is never lost
    const why = ctrl.signal.reason;
    if (!gotDone && !httpError) {
      // The partial reply stays on screen; the note says it was not kept
      // (the server persists a turn only once its stream completes).
      const note = t(why === 'superseded' ? 'chat.stream.stopped'
        : why === 'cancelled' ? 'chat.stream.cancelled'
        : why === 'idle' ? 'chat.stream.quiet' : 'chat.stream.lost');
      if (!full) _endProgress(bubble, note);
      else bubble.after(Object.assign(document.createElement('div'), {className: 'msg system', textContent: note}));
    } else if (gotDone && !full && status.failed == null) {
      bubble.textContent = t('chat.stream.no_response');
    }
    // Nothing was kept of a turn without an answer (cancelled, refused, the
    // check failed before a word): the message goes back to be sent again.
    if (!full && !httpError && (why === 'cancelled' || status.failed != null) && !inp.value) {
      inp.value = text;
    }
    bubble.setAttribute('aria-busy', 'false');
    if (_stream === me) _stream = null;
    inp.disabled = btn.disabled = false;
    // Ready for the next message, but only for someone still at the composer
    // (disabling it put their focus on the page): whoever went on to the bell,
    // a dialog or a button under the reply stays there.
    const at = document.activeElement;
    const waiting = !at || at === document.body || at === inp || at === btn;
    if (bubble.isConnected && waiting && !activeDialog()) inp.focus();
    // A "keep it" in a deletion discussion protects the title in a
    // background job after the turn: the Deletions tab cache must not serve
    // the stale proposal, and the outcome note lands in the bell.
    if (gotDone && me.threadId.startsWith('deletion_proposal:')) {
      state._delProposalsAll = null;
      setTimeout(() => loadUnreadMessages(), 5000);
    }
  }
}

// ── CHAT EMPTY-STATE "AT A GLANCE" PANEL ────────────────────────────────────
// Fires once after login, before the first message. Every source is fetched
// independently (Promise.allSettled) so one failing endpoint just means one
// missing tile, not a blank panel -- and each tile jumps straight to the
// view it summarizes. Gone the moment the user actually sends something
// (see sendMessage()); the point is a landing glance, not a permanent
// dashboard competing with the conversation.
export async function loadGlancePanel() {
  const el = document.getElementById('glance-panel');
  if (!el) return;
  const isAdmin = !!state.currentUser?.is_admin;

  // Enrichment coverage is the owner's machine room: a member's landing
  // shows what is ready for them, not how far the pipeline got (UX audit).
  // The recs count reads the cache only: an empty cache
  // used to start a generation from this tile.
  const [enrich, overview, recs, dels, tasks] = await Promise.allSettled([
    isAdmin ? api('/api/enrichment/status?quick=true') : Promise.resolve(null),
    isAdmin ? api('/api/enrichment/overview') : Promise.resolve(null),
    api('/api/recommendations/?source=cache&cache_only=true&limit=1'),
    isAdmin ? api('/api/recommendations/deletions?refresh=false') : Promise.resolve(null),
    api('/api/tasks/history'),
  ]);

  const tiles = [];

  // Two honest numbers with two denominators. The Knowledge-Base overview
  // divides by DOWNLOADED library items — the same basis as the per-library
  // cards. The quick status divides by distinct WATCHED titles; that used to
  // be this tile's only figure and read a high percentage next to lower per-library cards.
  let libPct = null, watchedPct = null;
  if (overview.status === 'fulfilled' && overview.value) {
    let live = 0, of = 0;
    for (const c of Object.values(overview.value.categories || {})) {
      live += (c?.states?.enriched || 0) + (c?.states?.enriched_provisional || 0);
      of += c?.denominator?.downloaded || 0;
    }
    if (of) libPct = Math.round(100 * live / of);
    _updateKbBadge(overview.value);
  }
  if (enrich.status === 'fulfilled' && enrich.value) {
    let done = 0, total = 0;
    for (const c of Object.values(enrich.value.categories || {})) {
      done += c?.enriched || 0;
      total += c?.total_unique || 0;
    }
    if (total) watchedPct = Math.round(100 * done / total);
  }
  if (libPct !== null) {
    tiles.push({num: libPct + '%', view: 'enrich',
                lbl: watchedPct !== null ? t('glance.library_enriched_of', {pct: watchedPct}) : t('glance.library_enriched')});
  } else if (watchedPct !== null) {
    tiles.push({num: watchedPct + '%', lbl: t('glance.watched_enriched'), view: 'enrich'});
  }

  if (recs.status === 'fulfilled' && recs.value.recommendations?.length) {
    tiles.push({num: recs.value.recommendations.length, lbl: t('glance.recs_ready'), view: 'recs'});
  }

  if (isAdmin && dels.status === 'fulfilled' && dels.value) {
    const n = dels.value.total ?? (dels.value.proposals || []).length;   // the pool, not one page
    tiles.push({num: n, lbl: t('glance.deletions', {n}), view: 'deletions'});
  }

  if (tasks.status === 'fulfilled') {
    const latest = Object.values(tasks.value.last_runs || {})
      .filter(r => r.at).sort((a, b) => (b.at || '').localeCompare(a.at || ''))[0];
    if (latest) {
      const mins = Math.round((Date.now() - new Date(latest.at).getTime()) / 60000);
      const when = mins < 1 ? t('time.just_now') : mins < 60 ? t('time.minutes_ago', {n: mins}) : t('time.hours_ago', {n: Math.round(mins / 60)});
      tiles.push({num: when, lbl: t('glance.last_activity'), view: 'tasks', small: true});
    }
  }

  if (!tiles.length) return; // every source failed -- say nothing rather than show an empty shell

  // A row of small chips at the top of the landing: three big
  // tiles in the middle of the page read as a dashboard nobody asked for.
  el.innerHTML = `<div class="glance">` + tiles.map(t => `
    <button type="button" class="glance-chip" aria-label="${th('glance.go_to', {what: t.lbl})}" ${act('goToView', t.view)}>
      <b class="num">${esc(String(t.num))}</b><span class="lbl">${esc(t.lbl)}</span>
    </button>`).join('') + `</div>`;
}

// ── CHAT EMPTY-STATE "LAST PLAYED" STRIP ────────────────────────────────────
// Same lifecycle as the glance panel (loaded once at boot, gone once the
// user sends anything -- see sendMessage()). poster_url isn't in
// /api/history/recent's response yet (verified against
// src/routers/history.py before writing this) -- _posterImg() already
// degrades that to a "?" tile with zero special-casing here, so this ships
// now and just gets prettier the day that field lands.
// Moved state._lastPlayedEntries to state
export async function loadLastPlayed() {
  const el = document.getElementById('last-played-panel');
  if (!el) return;
  try {
    // Per-category, not just "the last N overall" -- a music-heavy stretch
    // would otherwise crowd out movies/shows/anime entirely (a run of
    // only music entries). 2 per category, interleaved
    // back to newest-first so it still reads as "recent" as a whole.
    const cats = ['movie', 'show', 'anime', 'music'];
    const results = await Promise.allSettled(
      cats.map(c => api(`/api/history/recent?limit=2&category=${c}`))
    );
    state._lastPlayedEntries = results
      .flatMap(r => r.status === 'fulfilled' ? (r.value.entries || []) : [])
      .sort((a, b) => (b.viewed_at || '').localeCompare(a.viewed_at || ''));
    if (!state._lastPlayedEntries.length) return;
    el.innerHTML = `<div class="lp-heading">${th('chat.last_played')}</div><div class="lp-row">` +
      state._lastPlayedEntries.map((e, i) => {
        const isMusic = e.media_type === 'music';
        let title = e.title;
        if (isMusic && e.series_title) title = `${e.title} — ${e.series_title}`;
        else if ((e.media_type === 'anime' || e.media_type === 'show') && e.series_title) title = `${e.series_title}: ${e.title}`;
        return `<div class="lp-chip glow-interactive selectable" role="button" tabindex="0" aria-label="${th('actions.discuss_title', {title})}" ${act('discussLastPlayed', i)} ${actOn('keydown', 'keyActivate', EVENT, EL)}>
          ${_posterImg(e.poster_url, 72, isMusic ? 72 : 108, isMusic)}
          <div class="lp-title">${esc(title)}</div>
        </div>`;
      }).join('') + `</div>`;
  } catch {} // best-effort nicety, not core functionality -- fail silent
}
// Unlike discussLastPlayed()/discussInChat(), this only fills + focuses --
// no auto-send -- since a suggested prompt is a starting point the user is
// expected to tweak, not a specific-title primer that's already complete.
// A chip that asks what to put on (kind 'tonight') starts its turn as the
// evening question: the next send carries discuss_context {kind: 'tonight'},
// the one turn that gets [TONIGHT CANDIDATES] (routers/chat). Free chat in
// every other way - the general thread, no banner - so a follow-up stays in
// the same history. A typed message carries nothing. No filter reads the text.
let _tonightAsk = false;
export function fillPrompt(text, kind) {
  const inp = document.getElementById('chat-input');
  inp.value = text;
  _tonightAsk = kind === 'tonight';
  inp.focus();
}
// ── CHAT LANDING "HOW DID IT LAND?" CARD ────────────────────────────────────
// The newest unread follow-up about one film or series (a watched
// recommendation, or a morning line about exactly one title) as a card above
// the landing panels (services/proactive_messages.followup_card). One tap is
// a verdict on that play (POST /api/messages/{id}/verdict,
// services/post_watch): the taste rebuild weighs the play by it, and the
// message retires. "Tell the curator why" opens the message's own thread for
// the words a tap cannot carry. Same lifecycle as the other landing panels:
// gone on the first send.
export async function loadFollowupCard() {
  const el = document.getElementById('followup-panel');
  if (!el) return;
  try {
    const { card } = await api('/api/messages/followup');
    if (!card) { el.innerHTML = ''; return; }
    el.innerHTML = `<div class="card mt-14">
      <div class="inline-flex gap-6 mb-4"><span class="mi-badge">${esc(card.label)}</span></div>
      <p>${esc(card.message)}</p>
      <div class="flex gap-8 flex-wrap mt-10">${card.answers.map(a =>
        `<button type="button" class="sp-chip" ${act('answerFollowup', card.id, a.verdict, card.message, EL)}>${esc(a.label)}</button>`).join('')}
        <button type="button" class="btn btn-ghost btn-sm" title="${th('followup.hide_title')}" ${act('hideFollowup')}>${th('common.not_now')}</button>
      </div></div>`;
  } catch { el.innerHTML = ''; } // best-effort nicety: the next landing shows it again
}
// ── CHAT LANDING: THE CURATOR'S MESSAGE ─────────────────────────────────────
// The curator's own lines (services/proactive_messages) sat in the bell under
// outage and update notices and went unanswered there; now the
// next one is a card here, where the conversation is. Reply opens its own
// thread, Not now retires it and shows the next. On screen = an impression
// (seen=1, the 40-impression cap retires an ignored one); landing=1 leaves
// out the message the follow-up card above already asks about.
export async function loadCuratorCard() {
  const el = document.getElementById('curator-panel');
  if (!el) return;
  try {
    const { message: m, total } = await api('/api/messages/unread?seen=1&landing=1');
    if (!m) { el.innerHTML = ''; return; }
    el.innerHTML = `<div class="card mt-14">
      <div class="inline-flex gap-6 mb-4"><span class="mi-badge">${esc(m.label || m.trigger_type.replaceAll('_', ' '))}</span>${
        total > 1 ? `<span class="fs-12 t3">${th('bell.more_waiting', {n: total - 1})}</span>` : ''}</div>
      <p>${esc(m.message)}</p>
      <div class="flex gap-8 flex-wrap mt-10">
        <button type="button" class="btn btn-primary btn-sm" ${act('replyToCurator', m.id, m.message, m.trigger_type)}>${th('bell.respond')}</button>
        <button type="button" class="btn btn-ghost btn-sm" title="${th('bell.skip_title')}" ${act('skipCurator', m.id, EL)}>${th('common.not_now')}</button>
      </div></div>`;
  } catch { el.innerHTML = ''; }
}
export async function replyToCurator(id, msgText, triggerType) {
  if (_busyStreaming()) return;
  // A verification question stays unread until it is ANSWERED: the backend
  // claims it (read → true) when the user's reply in this thread is
  // processed, and only matches unread questions. Marking it read here, before
  // the user has typed a word, meant no answer was ever recorded.
  if (triggerType !== 'verification') {
    await api(`/api/messages/${encodeURIComponent(id)}/read`, 'POST')
      .catch(e => console.warn('[curator card] mark-read failed', id, e));
  }
  // This message's thread, opened by the curator's line as an assistant
  // bubble (the backend looks the message up by id for its context).
  if (!await enterThread({ kind: 'proactive_message', message_id: id },
                         t('chat.banner.proactive'), msgText)) return;
  const input = document.getElementById('chat-input');
  if (input) { input.value = ''; input.focus(); }
}
export async function skipCurator(id, btn) {
  const el = document.getElementById('curator-panel');
  const wasIn = _focusWasIn(el);
  if (btn) btn.disabled = true;
  await api(`/api/messages/${encodeURIComponent(id)}/read`, 'POST')
    .catch(e => console.warn('[curator card] not now (mark-read) failed', id, e));
  await loadCuratorCard();
  // The card was redrawn: Not now is gone, focus would fall to <body>.
  if (wasIn) {
    const next = el?.querySelector('button');
    if (next) next.focus(); else _focusLanding();
  }
}
export async function answerFollowup(id, verdict, msgText, btn) {
  const el = document.getElementById('followup-panel');
  if (!el) return;
  el.querySelectorAll('button').forEach(b => { b.disabled = true; });
  try {
    const r = await api(`/api/messages/${encodeURIComponent(id)}/verdict`, 'POST', { verdict });
    haptic('light');
    const lost = _focusLostFrom(el);
    el.innerHTML = `<div class="card mt-14" role="status">
      <p>${(r.lifted || []).length
        ? th('followup.lifted', {n: r.lifted.length, title: r.title})
        : th('followup.weighed', {title: r.title})}</p>
      <div class="flex gap-8 flex-wrap mt-10">
        <button type="button" class="btn btn-secondary btn-sm" ${act('explainFollowup', id, msgText)}>${th('followup.tell_why')}</button>
        <button type="button" class="btn btn-ghost btn-sm" ${act('hideFollowup')}>${th('common.done')}</button>
      </div></div>`;
    if (lost) el.querySelector('button')?.focus();
    loadUnreadMessages();
  } catch (e) {
    el.querySelectorAll('button').forEach(b => { b.disabled = false; });
    toast(t('common.not_saved', {error: _errMsg(e)}), 'danger');
    btn?.focus();
  }
}
// After a verdict: the message's own thread, the curator's line as the opener,
// the input left to the member's words.
export async function explainFollowup(id, msgText) {
  if (_busyStreaming()) return;
  if (!await enterThread({ kind: 'proactive_message', message_id: id },
                         t('chat.banner.proactive'), msgText)) return;
  const inp = document.getElementById('chat-input');
  if (inp) { inp.value = ''; inp.focus(); }
}
// ── CHAT LANDING WRAP-UP MOMENTS ────────────────────────────────────────────
// "Your week" from Sunday evening to Monday (GET /api/home/moments,
// services/wrapup_cards), on the member's clock and in their language. "Not
// now" hides that one card for good (this browser): a moment, not a nag.
const _momentOpen = kind => (['week', 'month', 'year'].includes(kind) ? t(`moments.open.${kind}`) : t('common.open'));
const _MOMENT_HIDDEN = 'curatarr_moments_hidden';
function _hiddenMoments() {
  try { return JSON.parse(localStorage.getItem(_MOMENT_HIDDEN) || '[]'); } catch { return []; }
}
export async function loadMomentsCards() {
  const el = document.getElementById('moments-panel');
  if (!el) return;
  try {
    const { cards } = await api('/api/home/moments');
    const hidden = new Set(_hiddenMoments());
    el.innerHTML = (cards || []).filter(c => !hidden.has(c.key)).map(c => `<div class="card moment-card" data-moment="${escAttr(c.key)}">
      <div class="inline-flex gap-6 mb-4"><span class="mi-badge">${esc(c.label)}</span></div>
      ${(c.lines || []).map(l => `<p>${_bold(l)}</p>`).join('')}
      <div class="flex gap-8 flex-wrap mt-10">
        <button type="button" class="btn btn-primary btn-sm" ${act('openWrapupPeriod', c.key)}>${esc(_momentOpen(c.kind))}</button>
        ${c.kind === 'week' || c.kind === 'month' ? `<button type="button" class="btn btn-secondary btn-sm" ${act('momentPlaylist', c.key, EL)}>${th('moments.playlist')}</button>` : ''}
        <button type="button" class="btn btn-ghost btn-sm" ${act('hideMoment', c.key)}>${th('common.not_now')}</button>
      </div></div>`).join('');
  } catch { el.innerHTML = ''; } // best-effort nicety: the Wrap-Up page has it all
}
// The week's / month's titles as one rolling playlist on the member's own
// server (POST /api/wrapup/playlist), then the play card in place.
export async function momentPlaylist(key, btn) {
  btnBusy(btn, t('moments.playlist_busy'));
  try {
    const r = await api('/api/wrapup/playlist', 'POST', { scope: 'all', period: key });
    haptic('medium');
    btn.closest('.card')?.insertAdjacentHTML('afterend', playlistCardHtml(r));
    btnDone(btn, t('moments.playlist_ready'));
    btn.disabled = true;
  } catch (e) {
    btnDone(btn, t('moments.playlist'));
    toast(_errMsg(e).slice(0, 200), 'danger');
  }
}
// A card's button removes or repaints the card it sits in, and focus falls to
// <body> (WCAG 2.4.3): a keyboard user would tab back from the top of the page.
// `wasIn` is read before the change (a pressed button reads as <body> if busy).
const _focusWasIn = el => {
  const ae = document.activeElement;
  return !!el && (el.contains(ae) || ae === document.body || !ae);
};
// The same question after a wait: a dialog opened meanwhile keeps the focus.
const _focusLostFrom = el => !activeDialog() && _focusWasIn(el);
// Focus on text, for when no button is left to take it: unlike the message box
// it opens no phone keyboard. The tabindex goes again on blur, because a
// lasting -1 takes a scrolling log out of the browser's own Tab order.
function _focusText(el) {
  if (!el) return;
  el.tabIndex = -1;
  el.addEventListener('blur', () => el.removeAttribute('tabindex'), {once: true});
  el.focus({preventScroll: true});
}
// After a landing card is gone: the landing's first action, else the message box.
function _focusLanding() {
  (document.querySelector('#landing button, #landing a[href]') || document.getElementById('chat-input'))?.focus();
}
export function hideMoment(key) {
  const card = document.querySelector(`#moments-panel [data-moment="${CSS.escape(key)}"]`);
  const wasIn = _focusWasIn(card);
  try {
    const keep = _hiddenMoments().filter(k => k !== key).slice(-30);
    localStorage.setItem(_MOMENT_HIDDEN, JSON.stringify([...keep, key]));
  } catch { /* private mode: hidden for this view only */ }
  card?.remove();
  if (wasIn) _focusLanding();
}
// ── CHAT LANDING "TONIGHT" CARD ─────────────────────────────────────────────
// One pick for this moment of the member's week (GET /api/home/tonight,
// services/tonight.tonight_card): their series in progress on a weeknight, a
// film on Friday and Saturday, a rewatch on Sunday, a "for later" from their
// Swipe wants in the day. No model: the line is a template of facts. "Something
// else" steps through the other candidates; a stored pick goes onto the
// watchlist in one tap; the link opens it on their own server.
const _tonightLabel = m => (['weeknight', 'film_night', 'sunday', 'late', 'later'].includes(m) ? t(`tonight.label.${m}`) : t('tonight.label.weeknight'));
let _tonight = null;
export async function loadTonightCard() {
  const el = document.getElementById('tonight-panel');
  if (!el) return;
  try {
    const { card } = await api('/api/home/tonight');
    _tonight = card && card.items?.length ? { ...card, at: 0 } : null;
    _paintTonight();
  } catch { el.innerHTML = ''; } // best-effort nicety: the chat works without it
}
function _bold(text) {
  return esc(text).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>');
}
function _paintTonight() {
  const el = document.getElementById('tonight-panel');
  if (!el) return;
  const it = _tonight?.items[_tonight.at];
  if (!it) { el.innerHTML = ''; return; }
  const canList = ['because', 'library', 'rediscover'].includes(it.kind);
  // The title's backdrop and poster (routers/home: the arr's fanart, else
  // the media server's own); without them the card keeps its colours.
  const art = it.art || {};
  const bg = art.bg ? proxyImg(art.bg) : '', poster = art.poster ? proxyImg(art.poster) : '';
  el.innerHTML = `<div class="tonight${bg ? ' has-bg' : ''}">
    ${bg ? `<img class="tonight-bg" src="${escAttr(bg)}" alt="" decoding="async" ${actOn('error', 'hideOnError', EL)}>` : ''}
    <div class="tonight-body">
    ${poster ? `<img class="tonight-poster" src="${escAttr(poster)}" alt="" decoding="async" ${actOn('error', 'hideOnError', EL)}>` : ''}
    <div class="tonight-text">
    <div class="inline-flex gap-6 mb-4"><span class="mi-badge">${esc(_tonight.label || _tonightLabel(_tonight.moment))}</span></div>
    <p class="tonight-headline">${_bold(it.headline)}</p>
    <p class="fs-12 t3 mt-4">${esc(it.why)}</p>
    <div class="flex gap-8 flex-wrap mt-10">
      ${it.link ? `<a class="btn btn-primary btn-sm" href="${safeUrl(it.link)}" target="_blank" rel="noopener">${th('actions.open_in', {server: serverLabel()})}</a>` : ''}
      ${canList ? `<button type="button" class="btn btn-secondary btn-sm" ${act('tonightWatchlist', EL)}>${th('actions.watchlist')}</button>` : ''}
      ${_tonight.items.length > 1 ? `<button type="button" class="btn btn-ghost btn-sm" id="tonight-next" ${act('tonightNext')}>${th('tonight.something_else')}</button>` : ''}
      ${_tonight.ask ? `<button type="button" class="btn btn-ghost btn-sm" ${act('askTonight')}>${th('tonight.ask')}</button>` : ''}
      <button type="button" class="btn btn-ghost btn-sm" ${act('hideTonight')}>${th('common.not_now')}</button>
    </div></div></div></div>`;
}
// "Ask the curator": the card's own question, in the member's language, sent
// as the evening question (kind 'tonight').
export function askTonight() {
  if (!_tonight?.ask || _busyStreaming()) return;
  fillPrompt(_tonight.ask, 'tonight');
  sendMessage();
}
export function tonightNext() {
  if (!_tonight) return;
  const wasIn = _focusWasIn(document.getElementById('tonight-panel'));
  _tonight.at = (_tonight.at + 1) % _tonight.items.length;
  _paintTonight();
  if (wasIn) document.getElementById('tonight-next')?.focus(); // the repaint replaced the pressed button
}
export async function tonightWatchlist(btn) {
  const it = _tonight?.items[_tonight.at];
  if (!it) return;
  btnBusy(btn, t('common.adding'));
  try {
    const r = await api('/api/home/watchlist', 'POST', { title: it.title, category: it.category, year: it.year || null });
    if (r.ok) { btnDone(btn, t('actions.on_watchlist')); btn.disabled = true; haptic('light'); }
    else { btnDone(btn, t('actions.watchlist')); toast(t('actions.watchlist_not_added', {error: resultError(r) || t('actions.no_match')}), 'info'); }
  } catch (e) {
    btnDone(btn, t('actions.watchlist'));
    toast(t('common.not_added', {error: _errMsg(e)}), 'danger');
  }
}
export function hideTonight() {
  const wasIn = _focusWasIn(document.getElementById('tonight-panel'));
  _tonight = null;
  _paintTonight();
  if (wasIn) _focusLanding();
}
export function hideFollowup() {
  const el = document.getElementById('followup-panel');
  const wasIn = _focusWasIn(el);
  if (el) el.innerHTML = '';
  if (wasIn) _focusLanding();
}
// The fallback before /starters answers (and if it fails): the static chips
// of the page's initial HTML, the owner's clean-up chip for the owner only --
// a member cannot open Deletions at all.
function _staticChipsHtml() {
  const chip = (key, kind = '') => `<button class="sp-chip" ${act('fillPrompt', t(key), kind)}>${th(key)}</button>`;
  return chip('chips.tonight', 'tonight')
    + (state.currentUser?.is_admin ? chip('chips.cleanup') : '')
    + chip('chips.taste');
}
// The fallback chips on the landing, in the UI's language, until /starters
// answers (auth.showApp calls this before loadStarters).
export function paintStaticChips() {
  const el = document.getElementById('suggested-prompts');
  if (el) el.innerHTML = _staticChipsHtml();
}
// Swaps the static #suggested-prompts chips (already in the DOM, written by
// newChat()/the page's initial HTML) for the server's: the curator's openers
// first (useStarter -- the curator says the line), then the user-voiced
// chips (fillPrompt -- the member's own words, built from their facts in the
// language they write to the curator in; services/chat_starters.user_chips).
// Nothing back, or a failed GET, leaves the static chips as they were: no
// partial replace, no empty panel.
export async function loadStarters() {
  const el = document.getElementById('suggested-prompts');
  if (!el) return;
  try {
    const r = await api('/api/chat/starters');
    const starters = (r.starters || []).slice(0, 3);
    const chips = (r.chips || []).slice(0, 3);
    if (!starters.length && !chips.length) return;
    el.innerHTML = starters.map(s =>
      `<button class="sp-chip" title="${th('chips.starter_title')}" ${act('useStarter', s.id, EL)}>${esc(s.text)}</button>`
    ).join('') + chips.map(c =>
      `<button class="sp-chip" ${act('fillPrompt', c.text, c.kind || '')}>${esc(c.label || c.text)}</button>`
    ).join('');
  } catch {} // best-effort nicety, keep the static fallback -- fail silent
}
// Unlike fillPrompt(), auto-sends -- a curator-picked starter is already a
// complete, ready-to-send question, not a template to tweak. Marking it
// used is fire-and-forget: the pool bookkeeping shouldn't gate the send.
// Backend contract (e9ff931): a starter chip makes the CURATOR say the
// opener, not the user -- discuss_context {kind:'starter', starter_id} is
// re-injected server-side on every turn of the thread (never persisted as
// a fake assistant message), the same non-persisted-opener mechanism as
// proactive-message discussions. Mirrors respondToMessage()'s shape, not
// discussInChat()'s: render the line as an assistant bubble, set the
// sticky context, leave the input empty for the user's own reply -- no
// auto-send, there's nothing of the user's to send yet. The static
// fallback chips (fillPrompt(), never routed through here) stay
// unchanged: user-voiced text the user fills in and edits, not opened by
// the curator.
export async function useStarter(id, btn) {
  if (_busyStreaming()) return;
  const text = btn.textContent;
  api(`/api/chat/starters/${encodeURIComponent(id)}/used`, 'POST')
    .catch(e => console.warn('[chat] starter mark-used failed', id, e));
  if (!await enterThread({ kind: 'starter', starter_id: id }, t('chat.banner.starter'), text)) return;
  const inp = document.getElementById('chat-input');
  inp.value = '';
  inp.focus();
}
export async function discussLastPlayed(i) {
  const e = state._lastPlayedEntries[i];
  if (!e || _busyStreaming()) return;
  const isMusic = e.media_type === 'music';
  let title = e.title;
  if (isMusic && e.series_title) title = `${e.title} — ${e.series_title}`;
  else if ((e.media_type === 'anime' || e.media_type === 'show') && e.series_title) title = `${e.series_title}: ${e.title}`;

  // Structured context anchors on this exact watch-history row (history_id,
  // always present -- every /api/history/recent entry carries its own PK)
  // so the backend can inject real facts instead of trusting our text. Same
  // trust model + sticky state.pendingDiscussContext pipeline as discussDeletion/
  // respondToMessage: set it, then let sendMessage() pick it up below.
  const ctx = e.id ? {
    kind: 'watched_title',
    history_id: e.id,
    series_title: e.series_title || null,
    title: e.title || null,
    category: e.media_type || null,
    season: e.season ?? null,
    episode: e.episode ?? null,
    viewed_at: e.viewed_at || null,
    poster_url: e.poster_url || null,
  } : null;
  if (!await enterThread(ctx, ctx ? t('chat.banner.title', {title}) : null)) return;
  discussInChat('custom', {message: t(isMusic ? 'chat.discuss_listened' : 'chat.discuss_watched', {title})});
}

// ── ONE-TAP ACTIONS UNDER A REPLY ───────────────────────────────────────────
// The reply's bold library titles (services/title_actions), each with Open on
// the server, + Watchlist and Keep - the reply stops being text only. Keep is
// the explicit form of "never delete this": a protection written now, said
// now, instead of a detector's guess reported later in the bell.
// Keep, for the owner, is a protection their own rules honour; for a member it
// is a household voice the owner's protection rules weigh - the words say so.
function _keepTip() {
  return t(state.currentUser?.is_admin ? 'actions.keep_tip_owner' : 'actions.keep_tip_member');
}
function _titleRow(bubble, titles) {
  if (!bubble?.isConnected || !Array.isArray(titles) || !titles.length) return;
  const msgs = bubble.parentElement;
  const stick = msgs ? _atBottom(msgs) : false;
  // A film and a series of one name both get a row: say which is which.
  const twice = new Set(titles.map(x => x.title).filter((n, i, all) => all.indexOf(n) !== i));
  const noun = c => (['movie', 'show', 'anime', 'music'].includes(c) ? t(`common.noun.${c}`) : c);
  const row = document.createElement('div');
  row.className = 'msg-actions';
  row.setAttribute('aria-live', 'off');
  row.innerHTML = titles.map(x => {
    const video = ['movie', 'show', 'anime'].includes(x.category);
    return `<div class="msg-actions-item" role="group" aria-label="${escAttr(x.title)}">
      <span class="msg-actions-t">${esc(x.title)}${twice.has(x.title) ? ` · ${esc(noun(x.category))}` : ''}</span>
      ${x.link ? `<a class="btn btn-secondary btn-sm" href="${safeUrl(x.link)}" target="_blank" rel="noopener">${th('actions.open_in', {server: serverLabel()})}</a>` : ''}
      ${video ? `<button type="button" class="btn btn-ghost btn-sm" ${act('titleWatchlist', x.title, x.category, EL)}>${th('actions.watchlist')}</button>` : ''}
      <button type="button" class="btn btn-ghost btn-sm" title="${escAttr(_keepTip())}" ${x.protected ? 'disabled' : ''} ${act('titleKeep', x.title, x.category, EL)}>${th(x.protected ? 'actions.kept' : 'actions.keep')}</button>
    </div>`;
  }).join('');
  bubble.after(row);
  if (msgs) _follow(msgs, false, stick);   // the row, too, comes into view when the reply did
}
export async function titleWatchlist(title, category, btn) {
  btnBusy(btn, t('common.adding'));
  try {
    const r = await api('/api/home/watchlist', 'POST', { title, category });
    if (r.ok) { btnDone(btn, t('actions.on_watchlist')); btn.disabled = true; haptic('light'); }
    else { btnDone(btn, t('actions.watchlist')); toast(t('actions.watchlist_not_added', {error: resultError(r) || t('actions.no_match')}), 'info'); }
  } catch (e) {
    btnDone(btn, t('actions.watchlist'));
    toast(t('common.not_added', {error: _errMsg(e)}), 'danger');
  }
}
export async function titleKeep(title, category, btn) {
  btnBusy(btn, t('actions.keeping'));
  try {
    await api('/api/home/keep', 'POST', { title, category });
    btnDone(btn, t('actions.kept'));
    btn.disabled = true;
    toast(t(state.currentUser?.is_admin ? 'actions.kept_owner' : 'actions.kept_member', {title}), 'success');
  } catch (e) {
    btnDone(btn, t('actions.keep'));
    toast(t('actions.not_kept', {error: _errMsg(e)}), 'danger');
  }
}

export function addMsg(text,role) {
  const div = document.createElement('div'); div.className='msg '+role;
  div.textContent=text;
  const msgs = document.getElementById('messages');
  const stick = _atBottom(msgs); msgs.appendChild(div); _bindJumpPill(msgs); _follow(msgs, false, stick);
  return div;
}

// The thinking badge (brand.js) as the placeholder while we wait for the first token
// from the streaming chat endpoint. Same structure as addMsg() so the
// caller can later replace innerHTML with the real response.
export function addThinkingMsg() {
  const div = document.createElement('div');
  div.className = 'msg assistant';
  div.appendChild(thinkingIndicator());
  const msgs = document.getElementById('messages');
  const stick = _atBottom(msgs);
  msgs.appendChild(div);
  _follow(msgs, false, stick);
  return div;
}

// ── THREAD PANE ───────────────────────────────────────────────────────────────
// #messages shows ONE thread. The curator reads a thread's saved history as
// context on every turn, so switching into or out of a discussion — or a
// reload — paints that thread's history: the pane used to keep whatever the
// previous thread left in it, and showed nothing at all after F5.
const HISTORY_LIMIT = 50;
let _threadSeq = 0;           // a newer switch (or + New) overtakes an older load

// A repaint (a thread switch, the history restored at boot) is not
// news: with the log live, a screen reader would read every restored message
// aloud. The region goes quiet for the repaint and comes back once the
// browser has taken the new content in (a frame or so; a fixed short delay,
// because animation frames stop in a background tab).
let _quietTimer = 0;
function _quietRepaint(msgs, paint) {
  msgs.setAttribute('aria-live', 'off');
  try { paint(); } finally {
    clearTimeout(_quietTimer);
    _quietTimer = setTimeout(() => msgs.setAttribute('aria-live', 'polite'), 150);
  }
}

function _historyBubble(m) {
  const div = document.createElement('div');
  if (m.role === 'user') {
    div.className = 'msg user';
    div.textContent = m.content || '';
  } else {
    div.className = 'msg assistant';
    div.innerHTML = renderMarkdown(m.content || '');
  }
  return div;
}

async function _loadThread(tid) {
  try {
    const r = await api(`/api/chat/history?thread_id=${encodeURIComponent(tid)}&limit=${HISTORY_LIMIT}`);
    return r.messages || [];
  } catch (e) {
    // null, not []: an empty thread would claim there is no history
    console.warn('[chat] history load failed', tid, e);
    return null;
  }
}

function _historyErrorRow(onRetry) {
  const row = document.createElement('div');
  row.className = 'msg system load-err';
  row.textContent = t('chat.history_failed') + ' ';
  const retry = document.createElement('button');
  retry.type = 'button';
  retry.className = 'btn btn-secondary btn-sm';
  retry.textContent = t('common.retry');
  retry.addEventListener('click', () => { if (!_busyStreaming()) onRetry(); });
  row.appendChild(retry);
  return row;
}

// A repaint replaces the Retry button that asked for it.
const _onRetry = msgs => !!msgs.querySelector('.load-err')?.contains(document.activeElement);

// Repaint #messages with thread `tid`: the curator's opener first (UI-only —
// the backend injects the real record as context and never persists it),
// then the saved exchange. False when a newer switch overtook this one.
async function _showThread(tid, opener) {
  const seq = ++_threadSeq;
  const history = await _loadThread(tid);
  const msgs = document.getElementById('messages');
  if (seq !== _threadSeq || !msgs) return false;
  const retried = _onRetry(msgs);
  _quietRepaint(msgs, () => {
    msgs.replaceChildren();
    if (opener) addMsg(opener, 'assistant');
    if (history === null) msgs.appendChild(_historyErrorRow(() => _showThread(tid, opener)));
    else for (const m of history) msgs.appendChild(_historyBubble(m));
  });
  _follow(msgs, true);
  if (retried) {
    const again = msgs.querySelector('.load-err button');
    if (again) again.focus(); else _focusText(msgs);
  }
  return true;
}

// Every way into a discussion: the sticky context, its banner, the chat
// view, and that thread's history. Callers check _busyStreaming() first.
export async function enterThread(ctx, banner, opener) {
  state.pendingDiscussContext = ctx;
  _setDiscussBanner(banner);
  showView('chat');
  return _showThread(_threadIdForContext(ctx), opener);
}

// Boot: the free-chat history loads FOLDED above the greeting and the
// landing panels (follow-up card, glance, last played, chips), which stay
// until the first send. A returning member used to land in the tail of
// yesterday's thread, scrolled to its bottom (UX audit): now
// the landing is what they see, and "Continue our last conversation" (or the
// first send - the curator reads that history either way) unfolds it.
// Skipped once anything else owns the pane — a send, a discussion, + New.
export async function restoreChatHistory() {
  const seq = ++_threadSeq;
  const history = await _loadThread('general');
  const msgs = document.getElementById('messages');
  if (seq !== _threadSeq || !msgs || state.pendingDiscussContext
      || msgs.querySelector('.msg.user')) return;
  const anchor = document.getElementById('landing');
  const retried = _onRetry(msgs);
  if (history === null) {
    // keep the greeting and the landing panels, but say the history is missing
    msgs.querySelector('.msg.load-err')?.remove();
    msgs.insertBefore(_historyErrorRow(restoreChatHistory), anchor);
    if (retried) msgs.querySelector('.load-err button')?.focus();
    return;
  }
  if (!history.length) {
    // Nothing saved yet is an answer too: the error and its Retry go.
    msgs.querySelector('.msg.load-err')?.remove();
    if (retried) _focusLanding();
    return;
  }
  _quietRepaint(msgs, () => {
    msgs.querySelector('.msg.load-err')?.remove();
    const first = msgs.firstChild;
    const fold = document.createElement('button');
    fold.type = 'button';
    fold.id = 'earlier-chat-btn';
    fold.className = 'btn btn-ghost btn-sm';
    fold.addEventListener('click', showEarlierChat);
    fold.textContent = t('chat.continue_last', {n: history.length});
    msgs.insertBefore(fold, first);
    for (const m of history) {
      const b = _historyBubble(m);
      b.classList.add('chat-earlier');
      b.hidden = true;
      msgs.insertBefore(b, first);
    }
    if (retried) fold.focus();
  });
}
// Unfolds the history restoreChatHistory loaded folded, and scrolls to its end.
export function showEarlierChat() {
  const msgs = document.getElementById('messages');
  if (!msgs) return;
  msgs.querySelectorAll('.chat-earlier').forEach(el => { el.hidden = false; el.classList.remove('chat-earlier'); });
  const fold = document.getElementById('earlier-chat-btn');
  const wasOn = !!fold && fold === document.activeElement;
  fold?.remove();
  _follow(msgs, true);
  if (wasOn) _focusText(msgs);
}

// ── DISCUSS IN CHAT ───────────────────────────────────────────────────────────
export function discussInChat(type, data) {
  if (_busyStreaming()) return;
  warmCurator();
  // Switch to chat view
  showView('chat');

  // Prime the chat with context
  let primer = '';
  if (type === 'rec') {
    primer = t('chat.discuss_rec', {title: data.title, reason: data.reason});
  } else if (type === 'delete') {
    primer = t('disc.just_deleted', {title: data.title, reason: data.reason || t('disc.no_reason')});
  } else if (type === 'custom') {
    primer = data.message || '';
  }

  if (primer) {
    const input = document.getElementById('chat-input');
    input.value = primer;
    input.focus();
    // Auto-send after short delay so user can see what's being sent
    setTimeout(() => sendMessage(), 300);
  }
}

// The note saves itself on blur / Ctrl+Enter; the hint line under it says
// what happened. A note that reads as "keep" closes the proposal; one the model
// could not read is sent again the next time the field is left.
export async function saveComment(id) {
  const ta = document.getElementById(`del-comment-${id}`);
  const hint = document.getElementById(`del-note-hint-${id}`);
  if (!ta) return;
  const comment = ta.value.trim();
  if (comment === (ta.dataset.saved || '') && !ta.dataset.unread) return;   // nothing new
  if (hint) hint.textContent = t('del.saving');
  try {
    const r = await api(`/api/recommendations/deletions/${encodeURIComponent(id)}/comment?comment=${encodeURIComponent(comment)}`, 'POST');
    ta.dataset.saved = comment;
    ta.dataset.unread = r?.unread ? '1' : '';
    if (r && r.is_kept) {
      if (hint) hint.textContent = t('del.note_kept');
      ta.closest('.card')?.classList.add('done');
      if (state._delProposalsAll) state._delProposalsAll = state._delProposalsAll.filter(p => p.id !== id);
    } else if (hint) {
      hint.textContent = t(r?.unread ? 'del.note_unread' : comment ? 'del.note_saved' : 'del.note_cleared');
    }
  } catch (e) {
    if (hint) hint.textContent = t('del.note_failed', {error: _errMsg(e)});
  }
}

// Pass 27: discuss-banner helpers. Sticky discuss_context means the user
// can be "anchored" on a proposal across many turns — they need to see
// that AND have a way out.
export function _setDiscussBanner(text) {
  const banner = document.getElementById('discuss-banner');
  const txt    = document.getElementById('discuss-banner-text');
  const delBtn = document.getElementById('discuss-delete-btn');
  if (!banner || !txt) return;
  if (text) {
    txt.textContent = text;
    banner.hidden = false;
    // Pass 53: the "Delete & exit" button only makes sense for deletion
    // discussions — proactive-message threads have nothing to delete.
    // Relies on state.pendingDiscussContext being set BEFORE this call, which
    // both call sites (discussDeletion, discussInChat/proactive) do.
    if (delBtn) {
      const isDeletion = state.pendingDiscussContext?.kind === 'deletion_proposal';
      delBtn.hidden = !isDeletion;
      delBtn.disabled = false;
      delBtn.textContent = t('disc.delete_exit');
    }
  } else {
    banner.hidden = true;
    txt.textContent = '';
    if (delBtn) delBtn.hidden = true;
  }
  // B4: every set/clear of the banner already means state.pendingDiscussContext
  // just changed (both happen together at every call site), so this is
  // the one chokepoint to also drive the watermark from -- no need to
  // touch discussDeletion/discussLastPlayed/etc. individually.
  _setChatWatermark(state.pendingDiscussContext?.poster_url || null);
}

// Faint poster wash behind the active discussion -- var(--bg-veil) is the
// app's own --bg at ~93% opacity, so the ~7% of image that shows through
// reads as texture, not a picture competing with the message text on top.
// No watermark at all when the context has no poster (proactive_message,
// principle -- neither is about one specific titled thing).
export function _setChatWatermark(url) {
  const msgs = document.getElementById('messages');
  if (!msgs) return;
  if (!url) { msgs.style.backgroundImage = ''; return; }
  const sizeMatch = url.match(/\/(w\d+)\//);
  // w780, not w342: the chat pane spans most of a desktop viewport, and a
  // 342px source stretched across ~1500+px reads as mush even under the
  // veil. w780 is TMDB's largest fixed poster size; at ~7% visibility the
  // extra bytes are paid once (disk-cached by the proxy, immutable in the
  // browser) and the texture actually resolves.
  const big = sizeMatch ? url.replace(sizeMatch[1], 'w780') : url;
  const css = _cssUrl(proxyImg(big));
  msgs.style.backgroundImage = css ? `linear-gradient(var(--bg-veil), var(--bg-veil)), ${css}` : '';
}

// A CSS url() from a URL string. proxyImg() hands same-origin URLs back
// raw, and a quote in one (poster_url = '/a"), url("https://tracker/x')
// closed the url() and opened a second one straight to a third-party host,
// past the fail-closed image proxy. Serialising through URL() and
// percent-encoding what can end a double-quoted url() (", \, a newline)
// closes that.
export function _cssUrl(raw) {
  try {
    const u = new URL(raw, location.origin);
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return null;
    return `url("${u.href.replace(/["\\\n\r]/g, c => encodeURIComponent(c))}")`;
  } catch {
    return null;
  }
}

// Pass 61: mirror of the backend _thread_id_for (src/routers/chat.py) —
// derive the thread id from a discuss context so the frontend targets the
// right thread for the memory flush, + New, the anchor re-fetch and the
// history pane. Keep the two in step: principle / starter / watched-title
// threads used to fall through to "general" here, so their memories were
// never flushed on exit. A running stream's server-named thread wins (see
// activeThreadId()).
export function _threadIdForContext(ctx) {
  if (!ctx) return 'general';
  const kind = ctx.kind || ctx.type || ctx.action;
  if ((kind === 'deletion_proposal' || kind === 'deletion') && ctx.proposal_id) return `deletion_proposal:${ctx.proposal_id}`;
  if (kind === 'proactive_message' && ctx.message_id) return `proactive_message:${ctx.message_id}`;
  if (kind === 'principle' && ctx.principle_id) return `principle:${ctx.principle_id}`;
  if (kind === 'starter' && ctx.starter_id) return `starter:${ctx.starter_id}`;
  if (kind === 'wrapup' && ctx.wrapup_scope && ctx.wrapup_period) return `wrapup:${ctx.wrapup_scope}:${ctx.wrapup_period}`.slice(0, 64);
  if (kind === 'watched_title') {
    if (ctx.tmdb_id) return `watched:tmdb:${ctx.tmdb_id}`;
    const t = (ctx.series_title || ctx.title || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
    if (t) return `watched:${t.slice(0, 80)}`;
  }
  return 'general';
}

// Fire-and-forget on an explicit end of conversation. A failure gets a toast:
// it is what the owner said in this thread not being remembered yet. The
// endpoint answers {ok: false} (HTTP 200) when the extraction itself failed.
function _flushThreadMemories(tid) {
  api('/api/chat/flush-memories', 'POST', { thread_id: tid })
    .then(r => { if (r && r.ok === false) throw new Error(r.error || t('disc.extraction_failed')); })
    .catch(e => {
      console.warn('[chat] flush-memories failed', tid, e);
      toast(t('disc.memories_failed', {error: _errMsg(e)}), 'amber');
    });
}

export async function exitDiscussion() {
  if (_busyStreaming()) return;
  // Pass 61: "Exit discussion" is an explicit end-of-conversation signal —
  // flush the thread's pending memory extraction NOW instead of letting it
  // wait out the 90s debounce (or get lost if the user never returns to
  // this thread). Fire-and-forget — the UI shouldn't block on it. Must
  // read the thread id BEFORE we null state.pendingDiscussContext below.
  const tid = _threadIdForContext(state.pendingDiscussContext);
  if (tid && tid !== 'general') {
    // A Reconsider that ended in KEEP closes its proposal now; the
    // Deletions list does the same when this call is lost.
    api('/api/chat/leave', 'POST', { thread_id: tid })
      .then(r => { for (const title of r?.kept || []) toast(t('del.kept_title', {title}), 'success'); })
      .catch(e => console.warn('[chat] leave failed', tid, e));
    _flushThreadMemories(tid);
  }
  // Drops the sticky discuss_context so the next message is plain free chat.
  // Doesn't wipe chat history — that's what the "+ New" button is for.
  state.pendingDiscussContext = null;
  _setDiscussBanner(null);
  if (!await _showThread('general')) return;
  // Inject a small system note so the user sees their action took effect.
  const msgs = document.getElementById('messages');
  if (msgs) {
    const note = document.createElement('div');
    note.className = 'msg system';
    note.textContent = t('disc.exited');
    msgs.appendChild(note);
    _follow(msgs, true);
    if (_focusLostFrom(document.getElementById('discuss-banner'))) _focusText(note);
  }
}

// Pass 53: act on the deletion proposal we're already discussing, straight
// from the chat thread. We know the proposal_id from state.pendingDiscussContext,
// so there's no reason to send the user back to the Deletions view just to
// click delete on something the whole thread was about. Hits the same
// /approve endpoint the Deletions-view "Delete" button uses.
export async function deleteFromDiscussion() {
  const ctx = state.pendingDiscussContext;
  if (!ctx || ctx.kind !== 'deletion_proposal' || !ctx.proposal_id) return;
  const id    = ctx.proposal_id;
  const title = ctx.title || t('del.this_item');
  // The approve waits on the arr deleting the files, long enough to open
  // another discussion meanwhile. Its answer then closed THAT thread and
  // flushed its memories, and the next message went to free chat without
  // the title. Everything after the approve acts on this
  // proposal's own thread; the pane is only touched while it still shows it.
  const tid = _threadIdForContext(ctx);
  const stillHere = () => {
    const c = state.pendingDiscussContext;
    return !!c && c.kind === 'deletion_proposal' && String(c.proposal_id) === String(id);
  };
  const say = (text, tone) => (stillHere() ? addMsg(text, 'assistant') : toast(text, tone));

  // Deletion is irreversible — keep the 3-second-countdown confirm. No
  // reason field here: the discussion thread itself IS the reasoning.
  // The service is only known once the deletion list was loaded; unknown,
  // there is no box and the delete keeps its default (re-import blocked).
  const service = (state._delProposalsAll || []).find(p => String(p.id) === String(id))?.service;
  const check = exclusionCheck([service]);
  const res = await confirmDialog({
    title: t('del.delete_from_library'), danger: true, countdown: 3, confirmLabel: t('del.delete'),
    body: _deleteBody(title, await deleteFateLines([service])),
    check,
  });
  if (!res.ok) return;
  const exclude = exclusionChoice(check, res);

  const btn = document.getElementById('discuss-delete-btn');
  if (btn) { btn.disabled = true; btn.textContent = t('del.deleting'); }
  // The banner re-arms its button for whichever discussion opened since.
  const rearm = () => {
    if (!btn || !stillHere()) return;
    btn.disabled = false;
    btn.textContent = t('disc.delete_exit');
    if (_focusLostFrom(btn)) btn.focus();
  };

  try {
    // Lightweight audit trail — the actual reasoning lives in the thread
    // history, this is just a marker on the proposal row.
    await api(
      `/api/recommendations/deletions/${encodeURIComponent(id)}/comment?comment=${encodeURIComponent('Deleted after in-chat discussion')}`,
      'POST',
    ).catch(e => console.warn('[chat] deletion audit comment failed', id, e));

    const r = await api(`/api/recommendations/deletions/${encodeURIComponent(id)}/approve?exclude=${exclude}`, 'POST');

    if (r.limbo) {
      // ARR unreachable — proposal kept in limbo, user can retry.
      say(r.error, 'amber');
      rearm();
      return;
    }

    if (r.ok) {
      // Evict from the Deletions-view client cache so the card doesn't
      // reappear when the user switches tabs.
      if (typeof state._delProposalsAll !== 'undefined' && state._delProposalsAll) {
        state._delProposalsAll = state._delProposalsAll.filter(p => p.id !== id);
      }
      // Pass 61: explicit end-of-conversation — flush this thread's pending
      // memory extraction now. Fire-and-forget; the thread id was read
      // from this proposal's context before the approve.
      if (tid && tid !== 'general') {
        _flushThreadMemories(tid);
      }
      if (!stillHere()) {
        // Another discussion owns the pane now: it stays as it is.
        toast(t('disc.deleted', {title}), 'success');
        return;
      }
      // Close the discussion — same end-state as exitDiscussion(), minus
      // its "exited thread" note (a more specific one follows). A reply
      // still streaming keeps its pane; the next send is free chat either way.
      state.pendingDiscussContext = null;
      _setDiscussBanner(null);
      if (!_stream) await _showThread('general');
      const closed = addMsg(t('disc.deleted_closed', {title}), 'assistant');
      if (_focusLostFrom(document.getElementById('discuss-banner'))) _focusText(closed);
    } else {
      say(t('disc.delete_failed', {title}), 'danger');
      rearm();
    }
  } catch (e) {
    say(t('disc.request_failed', {title}), 'danger');
    rearm();
  }
}

// The pane's first bubble: what the card proposed. A "Your call" card is no
// deletion suggestion - its text is the case for the owner to weigh.
export function proposalOpener(title, pitch, stagnant) {
  return t(stagnant ? 'disc.opener_your_call' : 'disc.opener_cut', {title, pitch});
}

export async function discussDeletion(id, title, pitch, category, poster_url, stagnant = false) {
  if (_busyStreaming()) return;
  warmCurator();
  const userNote = (document.getElementById(`del-comment-${id}`)?.value || '').trim();

  // 1. Save the context for the next API send event. Backend looks up the
  //    proposal by id (with ownership check) and builds the RAG block from
  //    the trusted DB row — title/pitch are NOT forwarded to the server.
  //    `category` is forwarded only as a domain hint for RAG-quarantine.
  // Pass 27: ``state.pendingDiscussContext`` is now sticky across follow-up sends.
  // We update the banner so the user can SEE they're in a discussion thread
  // and have an exit hatch.
  // 2. Switch to the chat view, with this proposal's thread history.
  // 3. The pitch opens the pane as an Assistant message (UI-only; this is
  //    what the user sees, NOT what the backend persists).
  const ctx = {
    kind: 'deletion_proposal',
    proposal_id: id,
    category: category || null,
    // Pass 53: title is a legacy hint field — the backend ignores it
    // (it looks the proposal up by id), but the in-chat "Delete & exit"
    // button needs it for the confirm modal + the success note.
    title: title || null,
    poster_url: poster_url || null,
  };
  if (!await enterThread(ctx, t('disc.banner_deletion', {title}),
                         proposalOpener(title, pitch, stagnant))) return;

  // 4. Prepare the input field for the user
  const input = document.getElementById('chat-input');
  if (userNote) {
    input.value = t('disc.ask_note', {note: userNote});
  } else {
    input.value = t('disc.ask_stay');
  }

  input.focus();
  // We NO LONGER auto-send using setTimeout(() => sendMessage(), 300) here.
  // The user should have time to review the message and press "Send" manually!
}

// ── DOM-event-friendly wrappers for the discuss / orphan buttons ─────────────
// Buttons render with data-* attributes; these helpers read them and call
// the underlying handler. Avoids the previous JSON.stringify-into-onclick
// pattern that was an XSS surface for any LLM-generated text in the title /
// reason / pitch fields.

export function onDiscussRec(btn) {
  if (!btn) return;
  discussInChat('rec', {
    title:    btn.dataset.title    || '',
    reason:   btn.dataset.reason   || '',
    category: btn.dataset.category || '',
  });
}

export function onDiscussDeletion(btn) {
  if (!btn) return;
  const pid = parseInt(btn.dataset.pid || '0', 10);
  if (!pid) return;
  discussDeletion(
    pid,
    btn.dataset.title    || '',
    btn.dataset.pitch    || '',
    btn.dataset.category || '',
    btn.dataset.poster   || '',
    btn.dataset.stagnant === '1',
  );
}

export function onApplyOrphanRepair(btn) {
  if (!btn) return;
  let sections;
  try { sections = JSON.parse(btn.dataset.sections || '[]'); }
  catch { sections = []; }
  applyOrphanRepair(sections);
}

// ── SPECULATIVE CURATOR WARM-UP ──────────────────────────────────────────────
// Focus on / typing in the chat input, or a Discuss click, pings the server
// (debounced, at most every 20 s). The server marks the user active — so
// background LLM work keeps off the GPU while they type — and, when the
// curator is not resident, starts loading it now instead of after Send: the
// 20 GB load overlaps the typing rather than the wait for the first token.
let _warmTimer = 0, _warmAt = 0;
const WARM_DEBOUNCE_MS = 400, WARM_MIN_GAP_MS = 20000;

export function warmCurator() {
  clearTimeout(_warmTimer);
  _warmTimer = setTimeout(() => {
    if (!state.token || Date.now() - _warmAt < WARM_MIN_GAP_MS) return;
    _warmAt = Date.now();
    // Speculative: a failed warm-up costs nothing but the head start.
    api('/api/chat/warm', 'POST').catch(e => console.debug('[chat] warm-up skipped:', e?.message || e));
  }, WARM_DEBOUNCE_MS);
}

// Delegated, so it covers the input however and whenever the view renders it.
document.addEventListener('focusin', e => { if (e.target?.id === 'chat-input') warmCurator(); });
document.addEventListener('input', e => { if (e.target?.id === 'chat-input') warmCurator(); });
