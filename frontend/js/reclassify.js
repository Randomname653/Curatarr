// ── Reclassify (Manage → anime ↔ TV library config audit) ────────────────
// noAutoReplace: cards carry unsaved checkbox selections (and, for
// "uncertain" items, a picked direction) that moveReclassify() reads
// straight from the DOM -- a background revalidation must never silently
// redraw these out from under a selection in progress. moveReclassify()
// invalidates explicitly before its own reload, so a real refresh after an
// apply still shows the post-apply state, not a stale one.
import { EL, _errHtml, _errMsg, _posterImg, act, actOn, btnBusy, btnDone, confirmDialog, emptyHtml, esc, escAttr, safeUrl, toast, loadingHtml } from './ui.js';
import { _swrCache, _swrInvalidate, _swrRun, api } from './api.js';
import { t, th } from './i18n.js';
// The sidebar shows Reclassify only where it has something to sort: anime in
// a Sonarr root folder of its own, or an anime quality profile. Unknown
// (Sonarr not answering) keeps the entry, and the page says what went wrong.
function _showReclassifyNav(on) {
  const a = document.querySelector('.sb-item[data-view="reclassify"]');
  if (a) a.hidden = !on;
}
export async function gateReclassify() {
  try {
    const r = await api('/api/library/reclassify/applicable');
    _showReclassifyNav(r.applicable !== false);
  } catch (e) {
    console.warn('reclassify gate:', e);   // unknown: the entry stays as it is
  }
}

export function _renderReclassify(res) {
  const el = document.getElementById('reclassify-content');
  const sum = document.getElementById('reclassify-summary');
  if (res.error) { el.innerHTML = `<p class="load-err">${esc(res.error)}</p>`; return; }
  if (res.applicable === false) {
    _showReclassifyNav(false);
    if (sum) sum.textContent = '';
    el.innerHTML = emptyHtml(th('recl.not_applicable'), null, null, {good: true});
    return;
  }
  _showReclassifyNav(true);
  const c = res.counts || {};
  if (sum) sum.textContent = t('recl.summary', {tv: c.to_tv||0, anime: c.to_anime||0, settings: c.fix_settings||0, uncertain: c.uncertain||0});
  const sections = [
    [th('recl.sec_to_tv'), res.to_tv, 'fix'],
    [th('recl.sec_to_anime'), res.to_anime, 'fix'],
    [th('recl.sec_settings'), res.fix_settings, 'fix'],
    [th('recl.sec_uncertain'), res.uncertain, 'uncertain'],
  ];
  let html = '';
  for (const [label, items, mode] of sections) {
    if (!items || !items.length) continue;
    // One .section per group, like every other view: heading + count, the
    // group's own "Select all" at the right, the cards in its body.
    const all = mode === 'fix' ? `<div class="section-actions"><label class="chip"><input type="checkbox" ${actOn('change', 'rcToggleSection', EL)}> ${th('recl.select_all')}</label></div>` : '';
    html += `<section class="section"><div class="section-head"><h2>${label}<span class="badge muted badge-sm">${items.length}</span></h2>${all}</div><div class="section-body"><div class="grid-cards">`;
    for (const it of items) html += reclassifyCard(it, mode);
    html += '</div></div></section>';
  }
  el.innerHTML = html || emptyHtml(th('recl.all_good'), null, null, {good: true});
  updateReclassifyCount();
}

export async function loadReclassify() {
  const el = document.getElementById('reclassify-content');
  const sum = document.getElementById('reclassify-summary');
  if (!_swrCache.has('reclassify')) {
    el.innerHTML = loadingHtml(t('recl.scanning'));
    if (sum) sum.textContent = '';
  }
  try {
    await _swrRun('reclassify', () => api('/api/library/reclassify/scan'), _renderReclassify, { noAutoReplace: true });
  } catch (e) {
    el.innerHTML = _errHtml(e, act('loadReclassify'));
  }
}

// One settings row: greyed when unchanged, struck-through → green when it's an issue.
export function _rcRow(from, to, changed) {
  if (!changed) return `<div class="fs-11 t3">${esc(from || '—')}</div>`;
  return `<div class="fs-11"><span class="strike t-danger">${esc(from || '—')}</span> <span class="t3">→</span> <span class="t-success b">${esc(to || '—')}</span></div>`;
}

export function reclassifyCard(it, mode) {
  const cu = it.current, ex = it.expected || {}, iss = it.issues || [];
  const poster = _posterImg(it.poster, 48, 72, false);
  const link = it.sonarr_link
    ? ` <a href="${safeUrl(it.sonarr_link)}" target="_blank" rel="noopener" aria-label="${th('cur.open_title_in', {title: it.title, app: 'Sonarr'})}" title="${th('actions.open_in', {server: 'Sonarr'})}" class="no-underline t-amber fs-11">↗</a>` : '';
  const card = (inner) => `<div class="panel-item rc-card">${inner}</div>`;

  if (mode === 'uncertain') {
    // No confident origin — the admin chooses. Hidden checkbox carries both
    // candidate fixes; the direction chips select one.
    const fa = escAttr(JSON.stringify(it.fix_to_anime || {}));
    const ft = escAttr(JSON.stringify(it.fix_to_tv || {}));
    const dirBtn = (dir, txt) => `<button type="button" class="chip rc-dir" ${act('rcPickUncertain', EL, dir)}>${txt}</button>`;
    return card(`<input type="checkbox" class="rc-cb" data-id="${it.sonarr_id}" data-title="${escAttr(it.title)}" data-fix="" data-fa='${fa}' data-ft='${ft}' hidden>
      ${poster}
      <div class="grow">
        <div class="fs-13 mb-3 b">${esc(it.title)}${link}</div>
        <div class="fs-11 t3">${esc(cu.library)} · ${esc(cu.series_type || '')} · ${esc(cu.profile || '—')}</div>
        <div class="gap-5 row mt-8">${dirBtn('tv', th('recl.to_tv'))}${dirBtn('anime', th('recl.to_anime'))}${dirBtn('skip', th('recl.skip'))}</div>
      </div>`);
  }

  const body = _rcRow(cu.library, ex.library, iss.includes('root'))
             + _rcRow(cu.series_type, ex.series_type, iss.includes('type'))
             + _rcRow(cu.profile, ex.profile, iss.includes('profile'));
  const moveTag = (it.fix && it.fix.moveFiles)
    ? ` <span class="badge amber badge-sm" title="${th('recl.move_files_title')}">${th('recl.move_files')}</span>` : '';
  return card(`<input type="checkbox" class="mt-3 shrink-0 rc-cb" data-id="${it.sonarr_id}" data-title="${escAttr(it.title)}" data-fix='${escAttr(JSON.stringify(it.fix || {}))}' ${actOn('change', 'updateReclassifyCount')}>
    ${poster}
    <div class="grow">
      <div class="fs-13 mb-3 b">${esc(it.title)}${link}${moveTag}</div>
      ${body}
    </div>`);
}

export function rcPickUncertain(btn, dir) {
  const card = btn.closest('.rc-card');
  if (!card) return;
  const cb = card.querySelector('.rc-cb');
  card.querySelectorAll('.rc-dir').forEach(b => b.classList.remove('active'));
  if (dir === 'skip') {
    cb.checked = false;
    cb.dataset.fix = '';
  } else {
    btn.classList.add('active');
    cb.dataset.fix = (dir === 'anime') ? cb.dataset.fa : cb.dataset.ft;
    cb.checked = true;
  }
  updateReclassifyCount();
}

export function rcToggleSection(master) {
  const section = master.closest('.section');
  if (section) section.querySelectorAll('.rc-cb').forEach(cb => { cb.checked = master.checked; });
  updateReclassifyCount();
}

// The selection bar at the bottom carries Apply; it shows only with a selection.
export function updateReclassifyCount() {
  const n = document.querySelectorAll('#reclassify-content .rc-cb:checked').length;
  const bar = document.getElementById('rc-select-bar');
  const btn = document.getElementById('reclassify-move-btn');
  if (bar) bar.classList.toggle('show', n > 0);
  const count = document.getElementById('rc-select-count');
  if (count) count.textContent = t('recl.n_selected', {n});
  if (btn) { btn.textContent = t('recl.apply_selected'); btn.disabled = n === 0; }
}
export function rcClearSelection() {
  document.querySelectorAll('#reclassify-content .rc-cb:checked').forEach(cb => { cb.checked = false; if (cb.dataset.fa !== undefined) cb.dataset.fix = ''; });
  document.querySelectorAll('#reclassify-content .rc-dir.active').forEach(b => b.classList.remove('active'));
  document.querySelectorAll('#reclassify-content .section-actions input[type=checkbox]').forEach(m => { m.checked = false; });
  updateReclassifyCount();
}

export async function moveReclassify(btn) {
  const cbs = [...document.querySelectorAll('#reclassify-content .rc-cb:checked')];
  const items = cbs.map(cb => { let f = {}; try { f = JSON.parse(cb.dataset.fix || '{}'); } catch (_) {} return { sonarr_id: +cb.dataset.id, title: cb.dataset.title, fix: f }; })
                   .filter(i => i.fix && i.fix.seriesType);
  if (!items.length) { toast(t('recl.nothing_selected'), 'amber'); return; }
  const moves = items.filter(i => i.fix.moveFiles).length;
  const res = await confirmDialog({
    title: t('recl.apply_title'), danger: moves > 0, confirmLabel: t('recl.apply_n', {n: items.length}),
    body: `<p>${th('recl.apply_pre')} <b>${items.length}</b> ${th('recl.apply_post', {n: items.length})}${moves ? ` <b>${moves}</b> ${th('recl.will_move')}` : ''}</p><p class="t3 fs-12 mt-8">${th('recl.no_reenrich')}</p>`,
  });
  if (!res.ok) return;
  btnBusy(btn, t('recl.applying', {n: items.length}));
  try {
    const r = await api('/api/library/reclassify/apply', 'POST',
      { items: items.map(i => ({ sonarr_id: i.sonarr_id, fix: i.fix })) });
    const fails = (r.results || []).filter(x => !x.ok);
    // "partial": Sonarr moved it, Curatarr's own re-file failed - a warning, not a success
    toast(t('recl.applied', {n: r.applied || 0}) + (r.partial ? `, ${t('recl.n_partial', {n: r.partial})}` : '')
          + (r.failed ? `, ${t('recl.n_failed', {n: r.failed})}` : ''),
          fails.length || r.partial ? 'amber' : 'success', {ms: 6000});
    _swrInvalidate('reclassify'); // without this, noAutoReplace above would suppress this intentional re-render too
    await loadReclassify();   // re-scan so the lists reflect the new state
    if (fails.length) {
      // The failure list outlives a toast: a banner above the fresh scan.
      document.getElementById('reclassify-content')?.insertAdjacentHTML('afterbegin',
        `<div class="banner danger"><div class="banner-text"><b>${th('recl.n_failed', {n: fails.length})}</b>${fails.slice(0, 12).map(f => `<div class="mt-4">${esc(f.title || f.sonarr_id)}: ${esc(f.error || '?')}</div>`).join('')}</div></div>`);
    }
  } catch (e) {
    toast(t('recl.apply_failed', {error: _errMsg(e)}), 'danger');
  }
  btnDone(btn);
  updateReclassifyCount();
}
