import { loadProfiles } from './kb.js';
// ── ADMIN ─────────────────────────────────────────────────────────────────────
import { EL, _errHtml, _errMsg, act, btnBusy, btnDone, confirmDialog, esc, toast } from './ui.js';
import { _swrInvalidate, _swrRun, api } from './api.js';
import { refreshSpotifyPending, spotifyDropZone } from './spotify_import.js';
import { netflixDropZone, refreshNetflixPending } from './netflix_import.js';
import { t, th } from './i18n.js';
// A redraw replaces every button of the list, and the one just pressed (busy,
// so disabled) was holding the keyboard user's place: focus fell to <body>
// (WCAG 2.4.3). The handlers name the control they pressed; its replacement,
// found by action and user id, takes the focus back when nothing else has it.
let _keep = null;
function _keepFocus(btn, id) {
  const ae = document.activeElement;
  _keep = btn?.dataset?.action && (!ae || ae === document.body || ae === btn)
    ? {action: btn.dataset.action, id} : null;
}
function _restoreFocus(keep, targets) {
  if (!keep) return;
  for (const el of targets) {
    const next = [...el.querySelectorAll('[data-action]')].find(b => b.dataset.action === keep.action
      && (b.dataset.args || '').startsWith(`[${JSON.stringify(keep.id)},`) && b.getClientRects().length);
    if (next) { next.focus(); return; }
  }
}
export function _renderUsers(users) {
  const keep = _keep; _keep = null;
  const ae = document.activeElement;
  const free = !ae || ae === document.body || ae.disabled || !ae.isConnected || !!ae.closest('.user-list-target');
  const targets = document.querySelectorAll('.user-list-target');
  const html = `<div class="tbl-wrap"><table class="tbl tbl-cards"><thead><tr><th>${th('admin.col.username')}</th><th>${th('admin.col.role')}</th><th>${th('admin.col.status')}</th><th class="t-right">${th('admin.col.actions')}</th></tr></thead><tbody>
    ${users.map(u=>`<tr>
      <td class="cell-primary">${esc(u.plex_username)}</td>
      <td><span class="badge ${u.is_admin?'amber':'muted'}">${th(u.is_admin?'admin.role_admin':'admin.role_user')}</span></td>
      <td><span class="badge ${u.is_active?'success':'danger'}">${th(u.is_active?'admin.active':'admin.disabled')}</span></td>
      <td class="t-right"><button type="button" class="btn btn-secondary btn-sm" ${act('toggleUser', u.id, !u.is_active, EL)}>${th(u.is_active?'admin.disable':'admin.enable')}</button>${u.is_admin ? '' : ` <button type="button" class="btn btn-danger btn-sm" ${act('deleteUserData', u.id, u.plex_username, EL)}>${th('admin.delete_data')}</button>`}</td>
    </tr>`).join('')}
  </tbody></table></div>`;
  targets.forEach(el => el.innerHTML = html);
  if (free) _restoreFocus(keep, targets);
}

export async function loadUsers(force = false) {
  // The same list is rendered into the standalone admin-view AND the
  // Settings → Users pane. Both targets carry .user-list-target.
  const targets = document.querySelectorAll('.user-list-target');
  if (!targets.length) return;
  if (force) _swrInvalidate('admin-users');
  try {
    const users = await _swrRun('admin-users', () => api('/api/users/'), _renderUsers);
    // Spotify-import dropdown/status: a side effect of visiting this view,
    // not of the user list itself changing -- runs every time regardless of
    // whether _renderUsers actually redrew the table above.
    const zone = document.getElementById('adm-sp-zone');
    if (zone && !zone.innerHTML) zone.innerHTML = spotifyDropZone('adm-sp');
    const sel = document.getElementById('adm-sp-user');
    if (sel) sel.innerHTML = users.map(u =>
      `<option value="${u.id}">${esc(u.plex_username)}</option>`).join('');
    refreshSpotifyPending('adm-sp');
    const nf = document.getElementById('adm-nf-zone');
    if (nf && !nf.innerHTML) nf.innerHTML = netflixDropZone();
    refreshNetflixPending(users);
  } catch (e) {
    _keep = null;
    targets.forEach(el => el.innerHTML = _errHtml(e, act('loadUsers')));
  }
}
export async function toggleUser(id, active, btn) {
  if (!active) {
    const res = await confirmDialog({title: t('admin.disable_title'), danger: true, confirmLabel: t('admin.disable'),
      body: `<p>${th('admin.disable_body')}</p>`});
    if (!res.ok) return;
  }
  btnBusy(btn);
  try {
    await api(`/api/users/${encodeURIComponent(id)}`, 'PATCH', {is_active: active});
    toast(t(active ? 'admin.enabled_toast' : 'admin.disabled_toast'), 'success');
    _keepFocus(btn, id);
    loadUsers(true);
  } catch (e) { toast(_errMsg(e), 'danger'); btnDone(btn); }
}

// Everything Curatarr stored about a member goes; the account stays switched
// off (services/member_wipe). Members only: an admin's data is the household's.
export async function deleteUserData(id, name, btn) {
  const res = await confirmDialog({title: t('admin.delete_data_title', {name}), danger: true, countdown: 3,
    confirmLabel: t('admin.delete_data'), body: `<p>${th('admin.delete_data_body')}</p>`});
  if (!res.ok) return;
  btnBusy(btn);
  try {
    await api(`/api/users/${encodeURIComponent(id)}/delete-data`, 'POST');
    toast(t('admin.delete_data_toast', {name}), 'success');
    _keepFocus(btn, id);
    loadUsers(true);
  } catch (e) { toast(_errMsg(e), 'danger'); btnDone(btn); }
}

export function loadProfilesOnEnter(event) { if (event.key === 'Enter') loadProfiles(); }
