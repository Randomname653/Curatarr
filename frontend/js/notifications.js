// ── NOTIFICATION CENTER (bell: questions; Settings > Health: what to fix) ────
// The bell holds what is answered right there (a principle
// to review, a game question, a switch offer, a Wrap-Up ready) and one line
// pointing to Settings > Health for outages, refused keys and updates. The
// curator's messages moved to the chat landing (chat.js loadCuratorCard),
// where the conversation is: under outage notices they went unanswered.
import { api } from './api.js';
import { state } from './state.js';
import { EL, _errHtml, _errMsg, act, btnBusy, btnDone, confirmDialog, emptyHtml, esc, setBadge, toast } from './ui.js';
import { _busyStreaming, enterThread, sendMessage } from './chat.js';
import { showView } from './nav.js';
import { t, th } from './i18n.js';
import { openWrapupPeriod } from './wrapup.js';
import { CANCELLED, followModelBuild } from './task_progress.js';
// Consecutive failed polls. The whole poll sat in `catch {}`: the badge and
// list froze at their last values for as long as the server failed.
let _bellFails = 0;
// Last principles list read: a failed read keeps it (as sysOk keeps the
// Settings count) instead of emptying the review queue from the bell.
let _lastPrinciples = [];

export async function loadUnreadMessages() {
  try {
    // System notifications: learned principles awaiting review (admin only —
    // the endpoint is admin-gated anyway, this just avoids a guaranteed 403).
    let principles = [];
    if (state.currentUser?.is_admin) {
      try {
        const pr = await api('/api/recommendations/principles');
        principles = _lastPrinciples = (pr.principles || []).filter(p => p.status === 'shadow');
      } catch (e) {
        console.warn('[bell] principles read failed - showing the last known list', e);
        principles = _lastPrinciples;
      }
    }
    // System notifications (services/notifications.py): model updates today,
    // more kinds later — one list, rendered the same way. The server names an
    // action KEY; only the handlers in SYS_ACTIONS can run from here.
    let sys = {items: [], needs_action: 0}, sysOk = true;
    try { sys = await api('/api/system/notifications'); } catch { sysOk = false; }
    // The Settings bubble in the sidebar: what waits for an admin decision.
    // A failed read keeps the last count: zeroing it hid a pending
    // model-update decision whenever this one call failed.
    const health = sys.items.filter(n => n.place === 'health');
    if (sysOk) {
      setBadge('settings-badge', sys.settings_action ?? health.length);
      setBadge('health-tab-badge', health.length);
      if (!document.querySelector('.settings-pane[data-pane="health"]')?.hidden) renderHealth(sys);
    }
    const badge = document.getElementById('msg-badge');
    const total = principles.length + (sys.needs_action || 0);
    badge.textContent = total;
    badge.classList.toggle('show', total > 0);
    const list = document.getElementById('msg-list');

    let html = '';
    const asks = sys.items.filter(n => n.place !== 'health');
    if (asks.length) {
      html += `<div class="mp-section">${th('bell.system')}</div>`;
      html += asks.map(n => sysItemHtml(n)).join('');
    }
    if (principles.length) {
      html += `<div class="mp-section">${th('bell.principles')}</div>`;
      html += principles.slice(0, 3).map(p => `
        <div class="cursor-default msg-item">
          <div class="mi-text">${p.novelty === 'contradiction' ? `<span class="fs-10 mr-4 badge danger">${th('bell.contradiction')}</span>` : ''}${esc(p.text)}</div>
          ${p.quote ? `<div class="clamp-3 italic fs-12 t3 mt-4">${th('cur.you_said', {quote: p.quote})}</div>` : ''}
          <div class="flex gap-8 mt-10">
            <button class="flex-1 btn btn-primary btn-sm" ${act('discussPrinciple', p.id, p.text)}>${th('bell.review_together')}</button>
          </div>
        </div>`).join('');
      if (principles.length > 3) {
        html += `<div class="mp-more">${th('bell.more_principles', {n: principles.length - 3})}</div>`;
      }
    }
    // Outages, refused keys and updates: one line here, the list in Health
    // (an admin's: the providers send members none).
    if (health.length) {
      const worst = health.some(n => n.severity === 'danger') ? 'danger' : 'amber';
      html += `<div class="cursor-default msg-item">
        <div class="mi-text"><span class="fs-10 mr-4 badge ${worst}">${th('settings.health')}</span>${th('bell.health_line', {n: health.length})}</div>
        <div class="flex gap-8 mt-10"><button class="flex-1 btn btn-secondary btn-sm" ${act('openHealth')}>${th('bell.open_health')}</button></div>
      </div>`;
    }
    list.innerHTML = html || `<div id="msg-empty">${th('bell.empty')}</div>`;
    _bellFails = 0;
  } catch (e) {
    // A 401 already ended the session in api(). Anything else: the third
    // miss in a row marks the bell and puts the error in the panel.
    if (++_bellFails < 3) return;
    const badge = document.getElementById('msg-badge');
    if (badge) { badge.textContent = '!'; badge.classList.add('show'); }
    const list = document.getElementById('msg-list');
    if (list) list.innerHTML = _errHtml(e, act('loadUnreadMessages'));
  }
}

// One system notification: in the bell's list, and in Settings > Health.
export function sysItemHtml(n, cls = 'cursor-default msg-item') {
  const run = n.action && SYS_ACTIONS[n.action.key];
  const run2 = n.secondary && SYS_ACTIONS[n.secondary.key];
  // A third answer ("Keep current" next to two ways to switch) sits
  // under the two, quieter: the question is where, not whether.
  const run3 = n.tertiary && SYS_ACTIONS[n.tertiary.key];
  const tone = n.severity === 'danger' ? 'danger' : n.severity === 'warn' ? 'amber' : 'muted';
  return `<div class="${cls}">
    <div class="mi-text"><span class="fs-10 mr-4 badge ${tone}">${esc(n.kind.replaceAll('_', ' '))}</span><b>${esc(n.title)}</b></div>
    <div class="fs-12 t2 mt-4">${esc(n.text)}</div>
    ${run ? `<div class="flex gap-8 mt-10"><button class="flex-1 btn btn-primary btn-sm" ${run(n.action)}>${esc(n.action.label)}</button>${
      run2 ? `<button class="flex-1 btn btn-secondary btn-sm" ${run2(n.secondary)}>${esc(n.secondary.label)}</button>` : ''}</div>` : ''}
    ${run && run3 ? `<div class="flex mt-6"><button class="flex-1 btn btn-ghost btn-sm" ${run3(n.tertiary)}>${esc(n.tertiary.label)}</button></div>` : ''}
  </div>`;
}

// Settings > Health: everything to fix or update, worst first. Drawn from
// the same answer as the bell (loadUnreadMessages passes it in while the
// pane is open), or read fresh when the pane opens.
const _SEVERITY = {danger: 0, warn: 1, info: 2};
export async function renderHealth(sys) {
  const el = document.getElementById('health-list');
  if (!el) return;
  if (!sys) {
    try { sys = await api('/api/system/notifications'); } catch (e) { el.innerHTML = _errHtml(e, act('renderHealth')); return; }
  }
  const items = (sys.items || []).filter(n => n.place === 'health')
    .sort((a, b) => (_SEVERITY[a.severity] ?? 3) - (_SEVERITY[b.severity] ?? 3));
  setBadge('health-tab-badge', items.length);
  el.innerHTML = items.length
    ? items.map(n => sysItemHtml(n, 'panel-item')).join('')
    : emptyHtml(th('set.health.empty'), null, null, {good: true});
}

export function openHealth() {
  closeMsgPanel();   // reached from the bell
  showView('settings', null, {pane: 'health', focus: true});
}
export function openPlexLibraries() {
  showView('settings', null, {pane: 'plex-libraries', focus: true});
}

// The only handlers a system notification may trigger, by the key the
// server sends. Literal act() calls, so the handler registry stays checkable;
// ``a.arg`` is data (act() escapes it), never a name to call.
const SYS_ACTIONS = {
  model_updates: () => act('openModelUpdates'),
  game_yes: a => act('answerGameQuestion', a.arg, true),
  game_no: a => act('answerGameQuestion', a.arg, false),
  pc_update: () => act('updateNode'),
  rebuild_models: a => act('rebuildFromBell', a.arg, EL),
  run_job: a => act('retryJobFromBell', a.arg, EL),
  pitcher_switch: () => act('answerPitcherSwitch', 'switch', EL),
  pitcher_keep: () => act('answerPitcherSwitch', 'keep', EL),
  pitcher_ack: () => act('answerPitcherSwitch', 'ack', EL),
  embedding_switch: () => act('answerEmbeddingSwitch', 'switch', EL),
  embedding_switch_gpu: () => act('answerEmbeddingSwitch', 'switch_gpu', EL),
  embedding_keep: () => act('answerEmbeddingSwitch', 'keep', EL),
  embedding_ack: () => act('answerEmbeddingSwitch', 'ack', EL),
  embedding_undo: () => act('answerEmbeddingSwitch', 'undo', EL),
  embedding_cleanup: () => act('answerEmbeddingSwitch', 'cleanup', EL),
  embedding_keep_old: () => act('answerEmbeddingSwitch', 'keep_old', EL),
  summariser_measure: a => act('measureSummariser', a.arg, EL),
  summariser_later: () => act('answerSummariserSwitch', 'later', EL),
  summariser_keep: () => act('answerSummariserSwitch', 'keep', EL),
  summariser_ack: () => act('answerSummariserSwitch', 'ack', EL),
  summariser_switch_now: () => act('answerSummariserSwitch', 'switch_now', EL),
  summariser_switch_later: () => act('answerSummariserSwitch', 'switch_later', EL),
  wrapup_play: a => act('playWrapupFromBell', a.arg),
  wrapup_later: a => act('laterWrapupFromBell', a.arg, EL),
  open_plex_libraries: () => act('openPlexLibraries'),
};

// "Your November is ready" (services/wrapup_shelf): Play closes the bell and
// opens that story; Not now puts it off for good (the shelf on the Wrap-Up
// page keeps it).
export function playWrapupFromBell(key) {
  if (document.getElementById('msg-panel')?.classList.contains('open')) toggleMsgPanel();
  openWrapupPeriod(key);
}
export async function laterWrapupFromBell(key, btn) {
  btnBusy(btn, t('bell.saving'));
  try {
    await api('/api/wrapup/seen', 'POST', {period: key});
  } catch (e) {
    toast(_errMsg(e), 'danger');
    btnDone(btn);
    return;
  }
  loadUnreadMessages();
}

// "A better deletion model setup is available" (services/pitcher_switch):
// Switch builds only the deletion model in the background; Keep is
// remembered; OK clears the "Deletion model changed" notice.
export async function answerPitcherSwitch(action, btn) {
  btnBusy(btn, t(action === 'switch' ? 'activity.starting' : 'bell.saving'));
  try {
    await api('/api/setup/pitcher-switch', 'POST', {action});
    if (action === 'switch') toast(t('bell.pitcher_switch_started'), 'info');
    else if (action === 'keep') toast(t('bell.pitcher_kept'), 'success');
    btnDone(btn, null, {keepDisabled: true});
  } catch (e) {
    toast(_errMsg(e), e.status === 409 ? 'info' : 'danger');
    btnDone(btn);
  }
  loadUnreadMessages();
}

// "The models on <host> differ from the code" (services/node_match): the
// same build as Settings > Integrations > Rebuild models, for that host.
// The weights are there already, so it is a re-bake: under a minute.
export async function rebuildFromBell(host, btn) {
  btnBusy(btn, t('bell.rebuilding'));
  // The build's steps live under the bell item, with Cancel.
  const wait = document.createElement('div');
  wait.className = 'mt-8';
  btn.parentElement?.after(wait);
  try {
    const r = await followModelBuild(wait,
      () => api(`/api/setup/build-models?host=${host === 'pc' ? 'pc' : 'main'}`, 'POST'));
    if (r !== CANCELLED) {
      const ok = r.curator && r.summarizer;
      toast(t(ok ? 'bell.rebuilt' : 'set.int.build_failed_toast'), ok ? 'success' : 'danger', {ms: 8000});
    }
  } catch (e) {
    toast(_errMsg(e), e.status === 409 ? 'info' : 'danger');
  }
  wait.remove();
  btnDone(btn);
  loadUnreadMessages();
}

// "A better search model is available" (services/embedding_switch): Switch
// re-embeds the library in the background, Undo rolls it back, Remove
// clears the old index after the undo week.
const _EMB_TOAST = {switch: 'bell.embedding_switch_started', switch_gpu: 'bell.embedding_switch_started',
                    keep: 'bell.embedding_kept', undo: 'bell.embedding_undone',
                    cleanup: 'bell.embedding_removed'};
export async function answerEmbeddingSwitch(action, btn) {
  const starts = action === 'switch' || action === 'switch_gpu';
  btnBusy(btn, t(starts ? 'activity.starting' : 'bell.saving'));
  try {
    await api('/api/setup/embedding-switch', 'POST', {action});
    if (_EMB_TOAST[action]) toast(t(_EMB_TOAST[action]), starts ? 'info' : 'success');
    btnDone(btn, null, {keepDisabled: true});
  } catch (e) {
    toast(_errMsg(e), e.status === 409 ? 'info' : 'danger');
    btnDone(btn);
  }
  loadUnreadMessages();
}

// "Recommended summariser changed" (services/summariser_switch). Measure
// time asks first: it downloads the model and holds the graphics card for a
// couple of minutes, only to estimate. The estimate then comes back in the
// bell with the two ways to switch.
export async function measureSummariser(arg, btn) {
  const [model, size] = String(arg || '').split('@');
  const res = await confirmDialog({
    title: t('bell.summariser_measure_title'),
    body: `<p>${th('bell.summariser_measure_body', {model, gb: Math.max(1, Math.round(Number(size) || 0))})}</p>`,
    confirmLabel: t('bell.summariser_measure_confirm'),
  });
  if (!res.ok) return;
  await answerSummariserSwitch('measure', btn);
}

const _SUM_TOAST = {measure: 'bell.summariser_measuring', switch_now: 'bell.summariser_switch_started',
                    switch_later: 'bell.summariser_switch_started', keep: 'bell.summariser_kept',
                    later: 'bell.summariser_later'};
export async function answerSummariserSwitch(action, btn) {
  const starts = action === 'measure' || action.startsWith('switch');
  btnBusy(btn, t(starts ? 'activity.starting' : 'bell.saving'));
  try {
    await api('/api/setup/summariser-switch', 'POST', {action});
    if (_SUM_TOAST[action]) toast(t(_SUM_TOAST[action]), starts ? 'info' : 'success');
    btnDone(btn, null, {keepDisabled: true});
  } catch (e) {
    toast(_errMsg(e), e.status === 409 ? 'info' : 'danger');
    btnDone(btn);
  }
  loadUnreadMessages();
}

// "Curatarr can't reach Plex" (services/sync_health): run the job that talks
// to it now, the Scheduled tab's Run now. The notice goes by itself once a
// run gets through; the bell re-reads shortly after to show that.
export async function retryJobFromBell(jobId, btn) {
  btnBusy(btn, t('activity.starting'));
  try {
    const r = await api(`/api/tasks/scheduled/${encodeURIComponent(jobId)}/run`, 'POST');
    toast(t(r.state === 'queued' ? 'activity.queued_toast' : 'activity.started_toast'), 'info');
    btnDone(btn, t('activity.in_queue'), {keepDisabled: true});
    setTimeout(() => loadUnreadMessages(), 60000);
  } catch (e) {
    toast(_errMsg(e), e.status === 409 ? 'info' : 'danger');   // a paused job is a 409 too: say which
    btnDone(btn);
  }
}

// Bell → chat: review a learned principle WITH the curator. The backend gets
// both sides (the new rule + the active rule-set) via discuss_context; the
// settled decision is applied automatically post-turn.
export async function discussPrinciple(id, text) {
  if (_busyStreaming()) return;
  toggleMsgPanel();
  if (!await enterThread({ kind: 'principle', principle_id: id }, t('chat.banner.principle'),
                         t('bell.principle_opener', {text}))) return;
  const input = document.getElementById('chat-input');
  if (input) { input.value = t('bell.principle_ask'); }
  sendMessage();
}

// Keyboard users: the panel precedes the bell in the DOM, so opening it left
// focus on the bell with the panel's buttons behind it. Land on the first
// action, or on the close button when the list is empty.
function _focusPanel() {
  const p = document.getElementById('msg-panel');
  if (!p?.classList.contains('open')) return;
  (p.querySelector('#msg-list button') || p.querySelector('.mp-header button'))?.focus();
}

export function toggleMsgPanel() {
  const p = document.getElementById('msg-panel');
  const opening = !p.classList.contains('open');
  p.classList.toggle('open');
  document.getElementById('msg-bell')?.setAttribute('aria-expanded', String(opening));
  // Refresh on open so the list is never the boot-time snapshot — shadow
  // principles land in the background long after the page loaded.
  if (opening) {
    loadUnreadMessages().then(_focusPanel);
    _armPanelClose();
  }
}

// The panel closes like a menu: Escape, or a click outside it and the bell
// (it only had its own x; UI audit). One listener pair, armed
// once; every close (here, Settings' "Model updates" link) goes through
// closeMsgPanel, so aria-expanded never says open over a closed panel.
export function closeMsgPanel() {
  document.getElementById('msg-panel')?.classList.remove('open');
  const bell = document.getElementById('msg-bell');
  bell?.setAttribute('aria-expanded', 'false');
  return bell;
}
let _panelArmed = false;
function _armPanelClose() {
  if (_panelArmed) return;
  _panelArmed = true;
  document.addEventListener('keydown', e => {
    const p = document.getElementById('msg-panel');
    if (e.key === 'Escape' && p?.classList.contains('open')) { e.stopPropagation(); closeMsgPanel()?.focus(); }
  }, true);
  document.addEventListener('pointerdown', e => {
    const p = document.getElementById('msg-panel');
    if (p?.classList.contains('open') && !p.contains(e.target) && !e.target.closest('#msg-bell')) closeMsgPanel();
  }, true);
}
