// ── COMPUTE NODES ────────────────────────────────────────────────────────────
// Settings → Maintenance: this server and the node that lends its card
// (GET /api/hosts). The node is named like a Tdarr node: it reports a name
// of its own (PC_AGENT_NAME, else its computer name) and the owner can rename
// it here. Its update state comes from its agent; "Update" asks it to
// fast-forward and restart (the same call as the bell's button).
// Under each card, what it does right now (GET /api/hosts/cards): the lane's
// holder and queue, the card's memory, on this server the container's.
import { api } from './api.js';
import { EL, _errHtml, _errMsg, _fmtRel, act, actOn, btnBusy, btnDone, esc, escAttr, loc, toast } from './ui.js';
import { loadUnreadMessages } from './notifications.js';
import { t, th, word } from './i18n.js';

function _nodeState(pc) {
  if (pc.available && !pc.busy && !pc.draining && !pc.off_hours) return ['success', t('nodes.free')];
  if (pc.available && pc.busy) return ['amber', t('nodes.busy', {reason: pc.busy_reason || t('nodes.card_taken')})];
  if (pc.available && pc.paused) return ['muted', pc.paused_until
    ? t('nodes.paused_until', {time: new Date(pc.paused_until * 1000).toLocaleTimeString(loc(), {hour: '2-digit', minute: '2-digit'})})
    : t('nodes.paused')];
  if (pc.available && pc.off_hours) return ['muted', t('nodes.off_hours')];
  if (pc.draining) return ['amber', t('nodes.going_away')];
  return ['muted', `${t('nodes.away')}${pc.reason ? ` — ${pc.reason}` : ''}`];
}

// Against this server's own commit (services/node_match): a node on other
// code gets no work, and Update moves it to exactly the server's version.
// Why the node cannot update: by key where its agent sent one (src/self_update), else its text.
const _why = b => (b.reason_i18n ? word(b.reason_i18n) : b.reason) || '';

function _matchLine(pc) {
  const m = pc.match || {};
  if (m.match == null || !pc.available) return null;
  const blocked = (pc.why_not || []).filter(w => !w.startsWith('code '));
  if (m.match) {
    return blocked.length
      ? `<span>${th('nodes.bakes_drift', {models: blocked.join('; ')})}</span>`
      : `<span class="t3">${th('nodes.same_code', {sha: String(m.server).slice(0, 7)})}</span>`;
  }
  const b = pc.build || {};
  const line = th('nodes.other_code', {node: String(m.node || '?').slice(0, 7), server: String(m.server).slice(0, 7)});
  return _why(b)
    ? `<span>${line} ${th('nodes.cannot_move', {reason: _why(b)})}</span>`
    : `<span>${line}</span> <button type="button" class="btn btn-secondary btn-sm" ${act('updateNode')}>${th('nodes.update')}</button>`;
}

function _buildLine(b) {
  if (!b) return `<span class="t3">${th('nodes.update_not_reported')}</span>`;
  // When the agent last looked: its answer is cached between checks, so
  // "up to date" is only as fresh as this.
  const at = b.checked_at ? ` <span class="t3">· ${th('nodes.checked', {when: _fmtRel(new Date(b.checked_at * 1000).toISOString())})}</span>` : '';
  // A failed check has no count: say why instead of claiming "up to date".
  if (b.behind == null) return `<span class="t3">${th('nodes.update_unknown', {reason: _why(b) || t('nodes.not_run_yet')})}</span>${at}`;
  if (!b.behind) return `<span class="t3">${th('nodes.up_to_date')}</span>${at}`;
  const n = t('nodes.behind', {n: b.behind});
  return b.can_update
    ? `<span>${esc(n)}</span> <button type="button" class="btn btn-secondary btn-sm" ${act('updateNode')}>${th('nodes.update')}</button>`
    : `<span>${esc(n)} ${th('nodes.cannot_update', {reason: _why(b) || t('nodes.unknown')})}</span>`;
}

export async function loadNodes() {
  const box = document.getElementById('maint-nodes');
  if (!box) return;
  let d;
  try { d = await api('/api/hosts'); }
  catch (e) { box.innerHTML = _errHtml(e, act('loadNodes')); return; }
  const pc = d.pc || {};
  const server = `<div class="panel-item"><div class="panel-item-head"><span class="panel-item-title">${th('nodes.this_server')}</span></div>
      <div class="panel-item-sub">${th('nodes.this_server_hint')}</div>
      <div class="panel-item-foot fs-12" id="card-now-nas"></div></div>`;
  if (!pc.configured) {
    box.innerHTML = server + `<p class="fs-12 t3 mt-8">${th('nodes.none_set_up')}</p>`;
    loadCards();
    return;
  }
  const [tone, text] = _nodeState(pc);
  const seen = pc.seen_at ? ` · ${th('nodes.last_report', {when: _fmtRel(new Date(pc.seen_at * 1000).toISOString())})}` : '';
  box.innerHTML = server + `<div class="panel-item">
      <div class="panel-item-head"><span class="panel-item-title">${esc(pc.name)} <span class="badge ${tone} badge-sm">${esc(text)}</span></span></div>
      <div class="panel-item-sub">${th('nodes.lends')}${seen}.</div>
      <div class="panel-item-foot row">
        <input id="node-name" class="input grow" maxlength="40" value="${escAttr(pc.name_custom || '')}"
               placeholder="${escAttr(pc.name_reported || t('nodes.name_placeholder'))}" aria-label="${th('nodes.name_aria')}">
        <button type="button" class="btn btn-secondary btn-sm" ${act('saveNodeName', '$el')}>${th('nodes.rename')}</button>
      </div>
      <label class="pref-row panel-item-foot" for="node-enrich">
        <span class="pref-text">${th('nodes.enrich_title')}<small>${th('nodes.enrich_hint')}</small></span>
        <input type="checkbox" class="switch" id="node-enrich" ${pc.enrich_on_pc ? 'checked' : ''} ${actOn('change', 'setNodeEnrich', EL)}>
      </label>
      ${_hoursHtml(pc.schedule)}
      <div class="panel-item-foot fs-12" id="card-now-pc"></div>
      <div class="panel-item-foot fs-12">${_matchLine(pc) ?? _buildLine(pc.build)}</div>
    </div>`;
  loadCards();
}

// The node's working hours (services/node_schedule): always, or one daily
// window in this server's time; outside it "Help now" lends the card for
// two hours.
function _hoursHtml(s) {
  if (!s) return '';
  const win = s.mode === 'window';
  const time = (id, v, aria) => `<input type="time" class="field-sm" id="${id}" value="${escAttr(v)}" aria-label="${th(aria)}">`;
  let help = '';
  if (win && s.help_until) {
    const until = new Date(s.help_until * 1000).toLocaleTimeString(loc(), {hour: '2-digit', minute: '2-digit'});
    help = `<div class="row mt-8 fs-12"><span class="grow">${th('nodes.helping_until', {time: until})}</span>
      <button type="button" class="btn btn-ghost btn-sm" ${act('nodeHelpNow', false)}>${th('nodes.help_stop')}</button></div>`;
  } else if (win && !s.allowed) {
    help = `<div class="mt-8"><button type="button" class="btn btn-secondary btn-sm" ${act('nodeHelpNow', true)}>${th('nodes.help_now')}</button></div>`;
  }
  return `<div class="panel-item-foot">
      <div class="pref-row"><span class="pref-text">${th('nodes.hours_title')}<small>${th('nodes.hours_hint', {now: s.server_time})}</small></span></div>
      <div class="row mt-8" role="radiogroup" aria-label="${th('nodes.hours_title')}">
        <label class="row gap-6"><input type="radio" name="node-hours" value="always" ${win ? '' : 'checked'}>${th('nodes.hours_always')}</label>
        <label class="row gap-6"><input type="radio" name="node-hours" value="window" ${win ? 'checked' : ''}>${th('nodes.hours_window')}</label>
        ${time('node-hours-start', s.start, 'nodes.hours_start_aria')} ${th('nodes.hours_to')} ${time('node-hours-end', s.end, 'nodes.hours_end_aria')}
        <button type="button" class="btn btn-secondary btn-sm" ${act('saveNodeHours', EL)}>${th('nodes.hours_save')}</button>
      </div>${help}
    </div>`;
}

export async function saveNodeHours(btn) {
  const mode = document.querySelector('input[name="node-hours"]:checked')?.value || 'always';
  const start = document.getElementById('node-hours-start')?.value || '';
  const end = document.getElementById('node-hours-end')?.value || '';
  btnBusy(btn, t('setup.saving'));
  try {
    await api('/api/hosts/pc/schedule', 'PUT', {mode, start, end});
    toast(t('nodes.hours_saved'), 'success');
    loadNodes();
  } catch (e) {
    btnDone(btn, t('nodes.hours_save'));
    toast(t('nodes.hours_failed', {error: _errMsg(e)}), 'danger');
  }
}

export async function nodeHelpNow(on) {
  try {
    await api('/api/hosts/pc/help-now', 'POST', {on});
    toast(t(on ? 'nodes.help_started' : 'nodes.help_ended'), 'success');
  } catch (e) {
    toast(_errMsg(e), 'danger');
  }
  loadNodes();
}

const _gb = mb => (mb / 1024).toFixed(1);

function _laneLine(l) {
  const q = l.queued ? ` · ${esc(t('nodes.waiting', {n: l.queued}))}${l.queued_interactive ? ` ${esc(t('nodes.chat', {n: l.queued_interactive}))}` : ''}` : ` · ${esc(t('nodes.nobody_waiting'))}`;
  return l.holder ? `${th('nodes.working', {holder: l.holder})}${q}` : `${th('nodes.idle')}${q}`;
}

function _vramLine(v) {
  if (!v) return '';
  return ` · ${th('nodes.card', {used: _gb(v.used_mb), total: _gb(v.total_mb)})}${v.util != null ? `, ${v.util} %` : ''}`;
}

function _memLine(m) {
  if (!m) return '';
  const parts = [];
  if (m.used_mb != null) parts.push(m.limit_mb ? th('nodes.container_of', {used: _gb(m.used_mb), limit: _gb(m.limit_mb)}) : th('nodes.container', {used: _gb(m.used_mb)}));
  if (m.rss_mb != null) parts.push(`Curatarr ${_gb(m.rss_mb)} GB`);
  if (m.free_mb != null) parts.push(th('nodes.gb_free', {gb: _gb(m.free_mb)}));
  return parts.length ? `<div class="t3">${th('nodes.memory')} ${parts.join(' · ')}</div>` : '';
}

const _MODE = {game: 'nodes.mode_game', cpu: 'nodes.mode_cpu', paused: 'nodes.mode_paused'};

function _nasNow(c) {
  const mode = _MODE[c.mode] ? ` <span class="badge amber badge-sm">${th(_MODE[c.mode])}</span>` : '';
  return `<div>${_laneLine(c.lane)}${_vramLine(c.vram)}${mode}</div>${_memLine(c.memory)}`;
}

function _pcNow(c) {
  if (c.state === 'away') return `<span class="t3">${th('nodes.away_no_lane')}</span>`;
  const game = c.game ? ` <span class="badge amber badge-sm">${esc(c.game)}</span>` : '';
  return `<div>${_laneLine(c.lane)}${_vramLine(c.vram)}${game}</div>`;
}

// Re-read every 5 s while the section is on screen; stops by itself once
// the pane is left (the next loadNodes starts it again).
let _cardsTimer = null;
export async function loadCards() {
  clearTimeout(_cardsTimer);
  _cardsTimer = null;
  const nas = document.getElementById('card-now-nas');
  if (!nas || nas.offsetParent === null) return;
  let d;
  try { d = await api('/api/hosts/cards'); }
  catch (e) { nas.innerHTML = `<span class="t3">${th('nodes.now_unknown', {error: _errMsg(e)})}</span>`; return; }
  nas.innerHTML = _nasNow(d.nas);
  const pc = document.getElementById('card-now-pc');
  if (pc && d.pc) pc.innerHTML = _pcNow(d.pc);
  _cardsTimer = setTimeout(loadCards, 5000);
}

export async function saveNodeName(btn) {
  const input = document.getElementById('node-name');
  if (!input) return;
  btnBusy(btn, t('nodes.saving'));
  try {
    const r = await api('/api/hosts/pc/name', 'PUT', {name: input.value});
    btnDone(btn, t('common.saved'));
    toast(t(r.name_custom ? 'nodes.renamed' : 'nodes.own_name', {name: r.name}), 'success');
    loadNodes();
  } catch (e) {
    btnDone(btn, t('nodes.rename'));
    toast(t('nodes.rename_failed', {error: _errMsg(e)}), 'danger');
  }
}

// The node helps with enrichment: saved at once (a switch is its own
// commit), live for a run in progress too.
export async function setNodeEnrich(el) {
  const on = el.checked;
  el.disabled = true;
  try {
    await api('/api/hosts/pc/enrich', 'PUT', {on});
    toast(t(on ? 'nodes.enrich_on' : 'nodes.enrich_off'), 'success');
  } catch (e) {
    el.checked = !on;
    toast(t('nodes.enrich_failed', {error: _errMsg(e)}), 'danger');
  } finally {
    el.disabled = false;
  }
}

// The bell's "Update <node>" and the button above: the node's agent moves
// its checkout to this server's commit (forward or back) and restarts.
export async function updateNode() {
  toast(t('nodes.asking_update'), 'info');
  try {
    const r = await api('/api/hosts/pc/update', 'POST');
    const name = r.name || t('nodes.the_node');
    toast(r.updated ? t('nodes.updated', {name, sha: String(r.to || '').slice(0, 7)})
                    : t('nodes.already_current', {name}), 'success');
  } catch (e) {
    toast(t('nodes.update_failed', {error: _errMsg(e)}), 'danger', {ms: 9000});
  }
  loadUnreadMessages();
  loadNodes();
}
