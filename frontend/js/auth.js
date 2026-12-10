// ── AUTH ──────────────────────────────────────────────────────────────────────
import { loadVoiceIntro, setExampleModel } from './tone.js';
import { api } from './api.js';
import { API, _errMsg, btnDone, setLocale, toast } from './ui.js';
import { setLanguage, t } from './i18n.js';
import { state } from './state.js';
import { loadUnreadMessages } from './notifications.js';
import { showOnboarding } from './setup.js';
import { loadLibraryConfig } from './libraries.js';
import { loadHistoryStatus } from './history.js';
import { loadCuratorCard, loadFollowupCard, loadGlancePanel, loadMomentsCards, loadTonightCard, loadLastPlayed, loadStarters, paintStaticChips, restoreChatHistory } from './chat.js';
import { startTaskStream, stopTaskStream } from './activity.js';
import { startProcessMonitor } from './game.js';
import { routeFromHash } from './nav.js';
import { loadVersion } from './version.js';
import { gateReclassify } from './reclassify.js';


// The poll used to ignore every answer but ok / 429 / 403: a plex.tv outage
// or a server mid-restart left "Waiting for authentication…" up for the
// PIN's whole 15 minutes. Three misses in a row say so (and keep retrying).
const PLEX_POLL_MISSES = 3;
export function _plexPollNote(misses) {
  return t(misses >= PLEX_POLL_MISSES ? 'auth.plex_not_answering' : 'auth.waiting_auth');
}

export async function startPlexLogin() {
  let data;
  try {
    data = await api('/api/auth/plex/pin','POST');
  } catch (e) {
    // The button used to do nothing at all on a failure here.
    toast(t('auth.plex_start_failed', {error: _errMsg(e)}), 'danger');
    return;
  }
  document.getElementById('pin-box').hidden = false;
  document.getElementById('pin-code').textContent = data.code.slice(0,4)+' '+data.code.slice(4);
  const pollStatus = document.getElementById('poll-status');
  if (pollStatus) pollStatus.textContent = t('auth.waiting_auth');
  window.open(data.auth_url,'_blank');
  if (state.pollInterval) clearInterval(state.pollInterval);
  // Plex PINs expire after 15 minutes — there's no point polling forever.
  const expiresAt = Date.now() + 15 * 60 * 1000;
  // Backend caps polling at 5/pin/60s, sliding window (auth.py's
  // MAX_POLLS_PER_MINUTE) -- 13s keeps every poll comfortably under that
  // on its own (12s is the exact breakeven). A 429 still widens the gap
  // further rather than hammering the same still-closed window again next
  // tick -- plex.tv itself can be slow enough that even a careful client
  // ends up bursty around a page reload or a second tab polling the same
  // pin_id.
  const POLL_MS = 13000;
  const POLL_MS_BACKOFF = 30000;
  const schedulePoll = (ms) => { clearInterval(state.pollInterval); state.pollInterval = setInterval(doPoll, ms); };
  let misses = 0;
  const codeText = data.code.slice(0,4)+' '+data.code.slice(4);
  const showMisses = () => {
    const status = document.getElementById('poll-status');
    if (status) { status.textContent = _plexPollNote(misses); return; }
    // No status line on this screen: the code's own slot carries the note,
    // and gets the code back once Plex answers again.
    const codeEl = document.getElementById('pin-code');
    if (codeEl) codeEl.textContent = misses >= PLEX_POLL_MISSES ? _plexPollNote(misses) : codeText;
  };
  showMisses();   // a fresh PIN starts from "Waiting…", not a previous attempt's note
  async function doPoll() {
    if (Date.now() > expiresAt) {
      // PIN expired client-side — stop polling and let the user re-trigger.
      clearInterval(state.pollInterval);
      state.pollInterval = null;
      const codeEl = document.getElementById('pin-code');
      if (codeEl) codeEl.textContent = t('auth.plex_code_expired');
      return;
    }
    try {
      // The nonce binds the PIN to this browser: the server refuses a poll
      // for it from anyone else (auth.py _check_pin_binding). Sent as a
      // header so it never lands in an access log.
      const r = await api(`/api/auth/plex/poll/${data.pin_id}`, 'GET', null, false, {'X-Plex-Pin-Nonce': data.nonce});
      if (misses) { misses = 0; showMisses(); }
      if (r.status==='ok') {
        clearInterval(state.pollInterval);
        state.pollInterval = null;
        state.token=r.token; localStorage.setItem('curatarr_token',state.token);
        // Restart stream with new token
        stopTaskStream();
        state.taskStreamRetries = 0;
        setUser(r.user); showApp();
      }
    } catch (e) {
      if (e.status === 429) schedulePoll(POLL_MS_BACKOFF);
      // 403 is final - the server no longer knows this PIN (restarted
      // mid-login, binding expired) or refused the account: polling on can
      // never succeed, so stop and say why.
      else if (e.status === 403) {
        clearInterval(state.pollInterval);
        state.pollInterval = null;
        let why = t('auth.plex_signin_expired');
        try { why = JSON.parse(e.message).detail || why; } catch { /* plain-text body */ }
        const codeEl = document.getElementById('pin-code');
        if (codeEl) codeEl.textContent = why;
      }
      // 5xx, a network error, anything else: keep polling, but say so.
      else if (++misses >= PLEX_POLL_MISSES) showMisses();
    }
  }
  schedulePoll(POLL_MS);
}

// The sign-in screen's tagline and password intro, and History's libraries
// button, name the media server: auth.js writes them, so they come from the
// dictionary on every path (Plex and Jellyfin) and again when the language
// changes - markup's data-i18n cannot carry them.
const _login = {server: 'Plex', quickConnect: true};
let _libsServer = 'Plex';
function _paintAuthTexts() {
  const tagline = document.getElementById('auth-tagline');
  if (tagline) tagline.textContent = t('auth.tagline', {server: _login.server});
  // Named after the server this install runs on: they said Plex on a
  // Jellyfin install too (UI audit).
  const libsTab = document.getElementById('settings-libs-tab');
  if (libsTab) libsTab.textContent = _libsServer === 'Plex' ? t('settings.plex_libraries') : t('auth.libraries_btn', {server: _libsServer});
  const signedIn = document.getElementById('account-signed-in');
  if (signedIn) signedIn.textContent = t('account.signed_in_via', {server: _libsServer});
  const intro = document.getElementById('jf-pw-intro');
  if (intro) intro.textContent = t(_login.quickConnect ? 'auth.jf_pw_intro_or' : 'auth.jf_pw_intro');
}
globalThis.addEventListener?.('i18n:changed', _paintAuthTexts);

// ── Jellyfin (docs/JELLYFIN_DESIGN.md) ───────────────────────────────────────
// The login screen asks which server signs people in before it draws its
// buttons; a failed ask keeps the Plex screen, which is every install from
// before Jellyfin support.
export async function prepareLogin() {
  let srv;
  try { srv = await api('/api/auth/server'); } catch (e) { console.warn('[auth] server kind not read - Plex screen stays', e); _paintAuthTexts(); return; }
  if (srv?.kind !== 'jellyfin') { _paintAuthTexts(); return; }
  _login.server = 'Jellyfin';
  _login.quickConnect = srv.quick_connect !== false;
  _paintAuthTexts();
  document.getElementById('plex-login-btn').hidden = true;
  document.getElementById('jf-login').hidden = false;
  // Quick Connect is off by default on a Jellyfin server: then the password
  // form is the way in, and says so instead of offering a dead button.
  if (srv.quick_connect === false) document.getElementById('jf-qc-btn').hidden = true;
}

function _signedIn(r) {
  state.token = r.token; localStorage.setItem('curatarr_token', state.token);
  stopTaskStream();
  state.taskStreamRetries = 0;
  setUser(r.user); showApp();
}

function _detail(e, fallback) {
  try { return JSON.parse(e.message).detail || fallback; } catch { return fallback; }
}

export async function startJellyfinQuickConnect() {
  let data;
  try {
    data = await api('/api/auth/jellyfin/quickconnect', 'POST');
  } catch (e) {
    toast(t('auth.qc_start_failed', {error: _detail(e, _errMsg(e))}), 'danger');
    return;
  }
  const code = String(data.code || '');
  document.getElementById('jf-qc-box').hidden = false;
  document.getElementById('jf-qc-code').textContent = code.length === 6 ? `${code.slice(0, 3)} ${code.slice(3)}` : code;
  const status = document.getElementById('jf-qc-status');
  status.textContent = t('auth.waiting_approval');
  if (state.pollInterval) clearInterval(state.pollInterval);
  const expiresAt = Date.now() + (data.expires_in || 600) * 1000;
  // 5 s: the poll is a LAN call to Curatarr and one to Jellyfin, budgeted
  // per client at 30 a minute (auth.py MAX_POLLS_PER_IP_PER_MINUTE).
  const POLL_MS = 5000;
  let misses = 0;
  const stop = (note) => { clearInterval(state.pollInterval); state.pollInterval = null; if (note) status.textContent = note; };
  state.pollInterval = setInterval(async () => {
    if (Date.now() > expiresAt) { stop(t('auth.qc_code_expired')); return; }
    try {
      const r = await api(`/api/auth/jellyfin/quickconnect/${encodeURIComponent(data.login_id)}`, 'GET', null, false,
                          {'X-Jellyfin-Login-Nonce': data.nonce});
      misses = 0;
      status.textContent = t('auth.waiting_approval');
      if (r.status === 'ok') { stop(); _signedIn(r); }
    } catch (e) {
      // 403: the server no longer knows this sign-in, or refused the account.
      if (e.status === 403) stop(_detail(e, t('auth.qc_signin_expired')));
      else if (++misses >= 3) status.textContent = t('auth.jf_not_answering');
    }
  }, POLL_MS);
}

export async function jellyfinPasswordLogin(ev) {
  if (ev) ev.preventDefault();
  const user = document.getElementById('jf-user').value.trim();
  const pass = document.getElementById('jf-pass');
  const btn = document.getElementById('jf-pw-btn');
  if (!user) return;
  btn.disabled = true;
  try {
    const r = await api('/api/auth/jellyfin/login', 'POST', {username: user, password: pass.value});
    pass.value = '';
    _signedIn(r);
  } catch (e) {
    pass.value = '';
    toast(_detail(e, t('auth.signin_failed', {error: _errMsg(e)})), 'danger');
  } finally {
    btn.disabled = false;
  }
}

// The code is shown split for reading ("ABCD EFGH"); plex.tv/link wants it whole.
export async function copyPlexCode(btn) {
  const code = (document.getElementById('pin-code')?.textContent || '').replace(/\s+/g, '');
  try {
    await navigator.clipboard.writeText(code);
    btnDone(btn, t('auth.copied'), {revertMs: 2000});
  } catch {
    toast(t('auth.copy_failed'), 'amber');
  }
}

// The user's own clock: the Wrap-Up's night-owl hours and calendars run on
// the zone this browser reports (services/user_time). Sent when it differs
// from the stored one; a failure only means the server's clock for now.
function syncTimezone(u) {
  let tz = '';
  try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch { return; }
  if (!tz || tz === u.timezone) return;
  api('/api/users/me/timezone', 'POST', {timezone: tz})
    .catch(e => console.warn('[tz] time zone not stored - the server clock stands in', tz, e));
}

// The badge beside the user's own chat bubbles and in the sidebar: their
// initial at once, their Plex/Jellyfin picture once the server has fetched
// it (src/services/user_avatar.py). A 404 is the normal "no picture". The
// picture comes as a blob: an <img> or CSS url() cannot send the token.
let _myPictureUrl = '';
async function showMyPicture(u) {
  const root = document.documentElement;
  root.style.setProperty('--me-initial', JSON.stringify((u.username || '?')[0].toUpperCase()));
  root.classList.remove('me-avatar');
  if (_myPictureUrl) { URL.revokeObjectURL(_myPictureUrl); _myPictureUrl = ''; }
  try {
    const r = await fetch(API + '/api/users/me/avatar', {headers: {Authorization: 'Bearer ' + state.token}});
    if (!r.ok) return;
    _myPictureUrl = URL.createObjectURL(await r.blob());
    root.style.setProperty('--me-avatar', `url("${_myPictureUrl}")`);
    root.classList.add('me-avatar');
  } catch (e) {
    console.warn('[avatar] picture not loaded - the initial stands in', e);
  }
}

export function setUser(u) {
  state.currentUser = u;
  setLocale(u.locale);
  setLanguage(u.ui_language);    // the UI's words: the setting, else the chat's language
  syncTimezone(u);
  document.getElementById('user-name').textContent = u.username || t('top.user');
  document.getElementById('user-avatar').textContent = (u.username||'?')[0].toUpperCase();
  showMyPicture(u);
  _libsServer = u.server === 'jellyfin' ? 'Jellyfin' : 'Plex';
  _paintAuthTexts();
  if (u.is_admin) {
    // Admin-only chrome: the sidebar's Curate section, the admin Settings
    // tabs, inline admin actions (e.g. Force sync) — let CSS decide layout
    document.querySelectorAll('.admin-action-row').forEach(el => el.hidden = false);
    // ...and what a member gets in their place (the phone tab bar's History)
    document.querySelectorAll('.member-only-row').forEach(el => el.hidden = true);
    // ...except Reclassify where Sonarr has nothing to sort (reclassify.js).
    gateReclassify();
  }
  document.getElementById('auth-overlay').classList.add('hidden');
  loadUnreadMessages();
  loadVersion();
  // Notifications arrive while the app is open (principles are captured in the
  // background AFTER a debate ends) — without a poll the bell stayed frozen at
  // its boot-time state and new shadow principles never surfaced for review.
  if (!state._notifPollTimer) {
    state._notifPollTimer = setInterval(loadUnreadMessages, 60_000);
  }
}

export async function showApp() {
  document.getElementById('auth-overlay').classList.add('hidden');

  // Library + sync onboarding is the ADMIN's first-run setup. A secondary
  // (non-admin) user must never get trapped there: their data is set up
  // automatically on login (re-attribution + taste vector in the background),
  // and a brand-new user with no watch history yet — e.g. nothing of theirs
  // survives in Plex's retention window — should still land straight in the
  // app. Their taste profile builds as they watch and chat.
  // A failed check is NOT a first run: one transient error here used to drop
  // a configured admin into onboarding (whose Save rewrites the library
  // mapping). Unknown means "say so and open the app".
  if (state.currentUser?.is_admin) {
    // Check if onboarding is needed
    let cfg = null;
    try { cfg = await api('/api/libraries/config'); }
    catch (e) { toast(t('auth.check_libs_failed', {error: _errMsg(e)}), 'amber', {ms: 8000}); }
    if (cfg && (!cfg.configured || !cfg.libraries?.length)) {
      showOnboarding('libraries');
      return;
    }

    // Check if initial sync has happened (only meaningful once the libraries are known)
    let hist = null;
    if (cfg) {
      try { hist = await api('/api/history/status'); }
      catch (e) { toast(t('auth.check_sync_failed', {error: _errMsg(e)}), 'amber', {ms: 8000}); }
    }
    if (hist && hist.watch_history_entries === 0) {
      showOnboarding('sync');
      return;
    }
  }

  // A new member picks the curator's tone first (one step, Neutral
  // preselected); members from before the choice get the start card.
  if (!state.currentUser?.is_admin) {
    let voice = null;
    try { voice = await api('/api/users/me/curator-voice'); } catch (_) { /* the app opens; the start card asks */ }
    if (voice?.ask) {
      setExampleModel(voice.example_model);
      showOnboarding('tone');
      return;
    }
  }

  // A bookmarked or reloaded #view opens where the owner left off.
  routeFromHash({focus: false});
  // The Plex-libraries pane and its /discover call are admin-only.
  if (state.currentUser?.is_admin) loadLibraryConfig();
  loadHistoryStatus();
  restoreChatHistory();
  loadFollowupCard();
  loadCuratorCard();
  loadMomentsCards();
  loadTonightCard();
  loadVoiceIntro();
  loadGlancePanel();
  loadLastPlayed();
  paintStaticChips();
  loadStarters();
  startTaskStream();
  // Process monitor polls the admin-only /api/processes router — only start it
  // for admins so a normal user doesn't spam 403s in the background.
  if (state.currentUser?.is_admin) startProcessMonitor();
}
