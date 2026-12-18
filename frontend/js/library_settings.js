// ── Pass 16b: Library Settings (admin only) ───────────────────────────────
import { api } from './api.js';
import { EL, _errHtml, _errMsg, _showTestResult, act, btnBusy, btnDone, esc, escAttr, setStatus, toast, trackDirty, loadingHtml } from './ui.js';
import { t, th } from './i18n.js';
import { CANCELLED, withProgress } from './task_progress.js';
export async function loadLibrarySettings() {
  const shell = document.getElementById('library-settings-shell');
  if (!shell) return;
  shell.innerHTML = loadingHtml(t('common.loading'));
  try {
    const status = await api('/api/library/status');
    shell.innerHTML = '';
    for (const svc of ['sonarr', 'radarr', 'lidarr']) {
      shell.appendChild(renderArrCard(svc, status[svc] || {}));
    }
  } catch (e) {
    shell.innerHTML = _errHtml(e, act('loadLibrarySettings'));
  }
}

// "Sonarr (TV)": the app's name stays, the kind is a word
const _ARR_KEY = { sonarr: 'libset.arr_sonarr', radarr: 'libset.arr_radarr', lidarr: 'libset.arr_lidarr' };
const ARR_LABELS = new Proxy({}, { get: (_, svc) => (_ARR_KEY[svc] ? t(_ARR_KEY[svc]) : undefined) });

export function renderArrCard(svc, info) {
  const card = document.createElement('section');
  card.className = 'section';
  const last = info.last_test || '';
  const state = !info.configured ? `<span class="badge amber badge-sm">${th('libset.not_configured')}</span>`
    : last.startsWith('ok|') ? `<span class="badge success badge-sm">${th('libset.connected')}${last.split('|')[1] ? ' · ' + esc(last.split('|')[1]) : ''}</span>`
    : last.startsWith('fail|') ? `<span class="badge danger badge-sm" title="${escAttr(last.split('|')[1] || t('common.failed'))}">${th('libset.connection_failed')}</span>`
    : `<span class="badge muted badge-sm">${th('libset.not_tested')}</span>`;
  const port = svc === 'sonarr' ? '8989' : svc === 'radarr' ? '7878' : '8686';
  card.innerHTML = `
    <div class="section-head"><h2>${esc(ARR_LABELS[svc])} ${state}</h2></div>
    <div class="section-body">
      ${svc === 'lidarr' ? `<p class="fs-12 t3 mb-12">${th('libset.lidarr_optional')}</p>` : ''}
      <div id="arr-form-${svc}" class="grid-form-120 fs-12 mb-12">
        <label for="arr-url-${svc}" class="t3">URL</label>
        <input type="url" id="arr-url-${svc}" class="input" aria-label="${esc(ARR_LABELS[svc])} URL" value="${esc(info.url || '')}" placeholder="http://localhost:${port}">
        <label for="arr-key-${svc}" class="t3">${th('libset.api_key')}</label>
        <input type="password" id="arr-key-${svc}" class="input" aria-label="${esc(ARR_LABELS[svc])} API Key" placeholder="${th(info.has_key ? 'libset.key_saved' : 'libset.key_paste')}">
      </div>
      <div class="row mb-12">
        <button type="button" class="btn btn-primary btn-sm" id="arr-save-${svc}" ${act('saveArrConfig', svc, EL)}>${th('libset.save_url_key')}</button>
        <button type="button" class="btn btn-secondary btn-sm" ${act('testArr', svc, EL)}>${th('libset.test_connection')}</button>
        <span id="arr-msg-${svc}" class="status"></span>
      </div>
      <div id="arr-wait-${svc}" class="mt-8"></div>
      <div class="rule-top" id="arr-defaults-${svc}"${info.configured ? '' : ' hidden'}>
        ${info.configured ? `<div class="row"><span class="fs-11 t3">${th('libset.defaults_hint')}</span><button type="button" class="btn btn-secondary btn-sm row-end" ${act('loadArrProfiles', svc, EL)}>${th('libset.load_profiles')}</button></div>` : ''}
      </div>
    </div>`;
  trackDirty(card.querySelector(`#arr-form-${svc}`), card.querySelector(`#arr-save-${svc}`));
  return card;
}

export async function testArr(svc, btn) {
  // Pass 16b.1: empty fields fall back to saved values. So "Test
  // connection" with blank inputs re-tests the existing config without
  // forcing the admin to re-paste the API key.
  const url = document.getElementById(`arr-url-${svc}`).value.trim();
  const key = document.getElementById(`arr-key-${svc}`).value.trim();
  const msg = document.getElementById(`arr-msg-${svc}`);
  btnBusy(btn, t('libset.testing_btn'));
  setStatus(msg, t('libset.testing'), 'busy');
  try {
    const body = { service: svc };
    if (url) body.url = url;
    if (key) body.api_key = key;
    // A slow answer gets the live step with its time and Cancel, as every
    // other wait does. _showTestResult renders the privacy warning under
    // the result line so the user sees it even when the connection is fine.
    const wait = document.getElementById(`arr-wait-${svc}`);
    const r = await withProgress(wait, t('libset.testing'), () => api('/api/library/test', 'POST', body));
    wait?.replaceChildren();
    if (r === CANCELLED) setStatus(msg, t('task.cancelled'), '');
    else _showTestResult(msg, r);
  } catch (e) {
    document.getElementById(`arr-wait-${svc}`)?.replaceChildren();
    setStatus(msg, _errMsg(e), 'err');
  }
  btnDone(btn);
}

export async function saveArrConfig(svc, btn) {
  const url = document.getElementById(`arr-url-${svc}`).value.trim();
  const key = document.getElementById(`arr-key-${svc}`).value.trim();
  const msg = document.getElementById(`arr-msg-${svc}`);
  if (!url || !key) { setStatus(msg, t('libset.url_key_required'), 'err'); return; }
  btnBusy(btn, t('libset.saving_btn'));
  setStatus(msg, t('libset.saving'), 'busy');
  try {
    await api('/api/library/configure', 'POST', { service: svc, url, api_key: key });
    setStatus(msg, t('libset.saved_connected'), 'ok');
    toast(t('libset.saved_connected_toast', {app: ARR_LABELS[svc]}), 'success');
    // Reload the whole pane so the defaults section becomes visible
    setTimeout(loadLibrarySettings, 600);
  } catch (e) { setStatus(msg, _errMsg(e), 'err'); btnDone(btn); }
}

export async function loadArrProfiles(svc, btn) {
  const target = document.getElementById(`arr-defaults-${svc}`);
  btnBusy(btn, t('common.loading'));
  target.innerHTML = loadingHtml(t('libset.loading_profiles'));
  try {
    const [profiles, defaults, shape] = await Promise.all([
      api(`/api/library/profiles/${encodeURIComponent(svc)}`),
      api('/api/library/defaults'),
      // where anime goes today (saved, else read off Sonarr); a failed read shows the fields
      svc === 'sonarr' ? api('/api/library/reclassify/applicable').catch(() => ({})) : null,
    ]);
    const cur = (defaults || {})[svc] || {};
    // A failed read comes back as [] plus "<field>_error": say so and keep
    // the dropdown disabled, instead of "(none configured)" as if it were fact.
    const arrName = ARR_LABELS[svc] || svc;
    const readErr = (field) => profiles[`${field}_error`];
    const errOption = (field) => `<option value="">${th('libset.couldnt_read_from', {app: arrName, error: readErr(field)})}</option>`;
    const dis = (field) => (readErr(field) ? 'disabled' : '');
    const failed = ['root_folders', 'quality_profiles', 'metadata_profiles'].filter(readErr);
    const errBanner = failed.length
      ? `<p class="load-err">${th('libset.couldnt_read_lists', {fields: failed.map(f => t(`libset.field.${f}`)).join(', '), app: arrName})} <button type="button" class="btn btn-secondary btn-sm" ${act('loadArrProfiles', svc, EL)}>${th('common.retry')}</button></p>`
      : '';
    const rootFolderOptions = (profiles.root_folders || []).map(rf =>
      `<option value="${esc(rf.path)}" ${cur.root_folder_path === rf.path ? 'selected' : ''}>${esc(rf.path)}</option>`
    ).join('');
    const qualityOptions = (profiles.quality_profiles || []).map(q =>
      `<option value="${q.id}" ${cur.quality_profile_id === q.id ? 'selected' : ''}>${esc(q.name)}</option>`
    ).join('');
    let extra = '';
    if (svc === 'sonarr') {
      // Pass 16b.1: language profiles dropped — Sonarr v4 doesn't have them.
      extra += `
        <label for="arr-series-type-${svc}" class="t3">${th('libset.series_type')}</label>
        <select id="arr-series-type-${svc}" class="input">
          <option value="standard" ${cur.series_type === 'standard' ? 'selected' : ''}>${th('libset.type_standard')}</option>
          <option value="anime" ${cur.series_type === 'anime' ? 'selected' : ''}>${th('common.anime')}</option>
          <option value="daily" ${cur.series_type === 'daily' ? 'selected' : ''}>${th('libset.type_daily')}</option>
        </select>
      `;
      // Anime gets its own root folder + profile, like Overseerr's. Only where
      // this Sonarr holds anime at all, or a choice was saved before.
      const savedAnime = cur.anime_root_folder_path != null || cur.anime_quality_profile_id != null;
      if (shape?.has_anime !== false || savedAnime) {
        const aRoot = shape?.anime_root || '';
        const aQp = shape?.anime_profile_id || 0;
        const same = `<option value="">${th('libset.same_as_tv')}</option>`;
        extra += `
          <label for="arr-anime-root-${svc}" class="t3">${th('libset.anime_root_folder')}</label>
          <select id="arr-anime-root-${svc}" class="input" ${dis('root_folders')}>
            ${readErr('root_folders') ? errOption('root_folders') : same + (profiles.root_folders || []).map(rf =>
              `<option value="${esc(rf.path)}" ${aRoot === rf.path ? 'selected' : ''}>${esc(rf.path)}</option>`).join('')}
          </select>
          <label for="arr-anime-quality-${svc}" class="t3">${th('libset.anime_quality_profile')}</label>
          <select id="arr-anime-quality-${svc}" class="input" ${dis('quality_profiles')}>
            ${readErr('quality_profiles') ? errOption('quality_profiles') : same + (profiles.quality_profiles || []).map(q =>
              `<option value="${q.id}" ${aQp === q.id ? 'selected' : ''}>${esc(q.name)}</option>`).join('')}
          </select>
          <span></span><span class="fs-11 t3">${th('libset.anime_hint')}</span>
        `;
      }
    }
    if (svc === 'lidarr' && profiles.metadata_profiles) {
      extra += `
        <label for="arr-meta-${svc}" class="t3">${th('libset.metadata_profile')}</label>
        <select id="arr-meta-${svc}" class="input" ${dis('metadata_profiles')}>
          ${readErr('metadata_profiles') ? errOption('metadata_profiles') : (profiles.metadata_profiles || []).map(m => `<option value="${m.id}" ${cur.metadata_profile_id === m.id ? 'selected' : ''}>${esc(m.name)}</option>`).join('')}
        </select>
        <label for="arr-monitor-${svc}" class="t3">${th('libset.monitor_option')}</label>
        <select id="arr-monitor-${svc}" class="input">
          ${['all','future','missing','existing','first','latest','none'].map(m => `<option value="${m}" ${cur.monitor_option === m ? 'selected' : ''}>${m}</option>`).join('')}
        </select>
      `;
    }
    target.innerHTML = `
      ${errBanner}
      <div id="arr-defaults-form-${svc}" class="grid-form-140 fs-12 mb-8">
        <label for="arr-root-${svc}" class="t3">${th('libset.root_folder')}</label>
        <select id="arr-root-${svc}" class="input" ${dis('root_folders')}>
          ${readErr('root_folders') ? errOption('root_folders') : (rootFolderOptions || `<option value="">${th('libset.none_in_arr')}</option>`)}
        </select>
        <label for="arr-quality-${svc}" class="t3">${th('libset.quality_profile')}</label>
        <select id="arr-quality-${svc}" class="input" ${dis('quality_profiles')}>
          ${readErr('quality_profiles') ? errOption('quality_profiles') : (qualityOptions || `<option value="">${th('libset.none_configured')}</option>`)}
        </select>
        ${extra}
      </div>
      <div class="row">
        <button type="button" class="btn btn-primary btn-sm" id="arr-defaults-save-${svc}" ${act('saveArrDefaults', svc, EL)}>${th('libset.save_defaults')}</button>
        <span id="arr-defaults-msg-${svc}" class="status"></span>
      </div>
    `;
    trackDirty(document.getElementById(`arr-defaults-form-${svc}`), document.getElementById(`arr-defaults-save-${svc}`));
  } catch (e) {
    target.innerHTML = _errHtml(e);
    btnDone(btn);
  }
}

export async function saveArrDefaults(svc, btn) {
  const root  = document.getElementById(`arr-root-${svc}`)?.value || '';
  const qual  = parseInt(document.getElementById(`arr-quality-${svc}`)?.value || '0', 10);
  const meta  = parseInt(document.getElementById(`arr-meta-${svc}`)?.value || '0', 10);
  const mon   = document.getElementById(`arr-monitor-${svc}`)?.value || '';
  const stype = document.getElementById(`arr-series-type-${svc}`)?.value || '';
  const msg   = document.getElementById(`arr-defaults-msg-${svc}`);
  btnBusy(btn, t('libset.saving_btn'));
  setStatus(msg, t('libset.saving'), 'busy');
  const body = {};
  if (root) body.root_folder_path = root;
  if (qual) body.quality_profile_id = qual;
  if (svc === 'sonarr' && stype) body.series_type = stype;
  // "" / 0 = same as TV shows; only sent when the fields are there (and readable)
  const aRoot = document.getElementById(`arr-anime-root-${svc}`);
  const aQual = document.getElementById(`arr-anime-quality-${svc}`);
  if (aRoot && !aRoot.disabled) body.anime_root_folder_path = aRoot.value;
  if (aQual && !aQual.disabled) body.anime_quality_profile_id = parseInt(aQual.value || '0', 10);
  if (svc === 'lidarr' && meta) body.metadata_profile_id = meta;
  if (mon) body.monitor_option = mon;
  try {
    await api(`/api/library/defaults/${encodeURIComponent(svc)}`, 'PUT', body);
    setStatus(msg, t('libset.saved'), 'ok');
    toast(t('libset.defaults_saved', {app: ARR_LABELS[svc]}), 'success');
    btnDone(btn, null, {keepDisabled: true});
    // the anime choice decides whether Reclassify has anything to sort
    if (svc === 'sonarr') import('./reclassify.js').then(m => m.gateReclassify()).catch(() => {});
  } catch (e) { setStatus(msg, _errMsg(e), 'err'); btnDone(btn); }
}













// Two recommendation lanes: 'library' (owned, unwatched) and 'discovery' (not
// owned, taste-fit). 'all' stacks both. The lane is a client-side view filter
// over the cached recs — the scheduler always caches BOTH lanes.
// Moved state.currentRecsLane to state
