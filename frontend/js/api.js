// ── API ───────────────────────────────────────────────────────────────────────
import { state } from './state.js';
import { t, th, uiLang, word } from './i18n.js';
import { API, confirmDialog, esc, openModal } from './ui.js';

// ── UPDATE NOTICE ────────────────────────────────────────────────────────────
// A tab left open across an update keeps running the old frontend: it got
// the new bell items and showed them without buttons it did not know
// As Sonarr does it: the page carries the build it was served
// with (<meta name="curatarr-build">, like window.Sonarr.version), the
// server names its build on every /api answer (x-curatarr-build, like
// X-Application-Version), and the task stream's reconnect after a restart
// asks at once (like SignalR's version message). A different build opens
// "Curatarr was updated" with Reload, once per tab.
// Build ids: "1.3.0+236567c.4f2a91" (version + commit . frontend hash).
const _REPO = 'https://github.com/Randomname653/Curatarr';
let _build = (typeof document !== 'undefined'
  && document.querySelector('meta[name="curatarr-build"]')?.content) || null;
let _buildToldOnce = false;
function _parseBuild(b) {
  const [version, rest = ''] = String(b || '').split('+');
  const sha = rest.split('.')[0];
  return {version, sha: /^[0-9a-f]{7,40}$/.test(sha) ? sha : ''};
}
export function noteBuild(build) {
  if (!build) return false;
  if (_build === null) { _build = build; return false; }
  if (build === _build || _buildToldOnce) return false;
  _buildToldOnce = true;
  const was = _parseBuild(_build), now = _parseBuild(build);
  const label = now.sha ? `${now.version} (${now.sha})` : now.version;
  const changes = was.sha && now.sha ? `${_REPO}/compare/${was.sha}...${now.sha}` : `${_REPO}/releases`;
  openModal({
    title: t('app.updated_title'), size: 'narrow',
    body: `<p>${esc(t('app.updated_body', {version: label}))}</p>`,
    foot: `<a class="btn btn-secondary row-end" href="${esc(changes)}" target="_blank" rel="noopener noreferrer">${esc(t('app.recent_changes'))}</a>
           <button type="button" class="btn btn-primary" id="app-updated-reload">${esc(t('common.reload'))}</button>`,
  });
  const btn = document.getElementById('app-updated-reload');
  if (btn) btn.onclick = () => location.reload();
  return true;
}
// First-run wizard from ANOTHER device: the server prints a one-time setup
// code to its log and wants it on every setup call until the first admin
// exists (a browser on the server itself, at localhost, is exempt). The
// wizard's imports and its own fetches (uploads, logos) are setup calls too:
// /api/import/ went without the code and answered 401 (Docker).
const _SETUP_PATHS = ['/api/setup/', '/api/import/'];
export function setupCode() {
  try { return sessionStorage.getItem('curatarr_setup_code') || ''; } catch (_) { return ''; }
}
export function authHeaders(path = '') {
  // The language the UI is drawn in right now: the server answers a
  // refusal in it (services/i18n.UserError), also before anyone signed in.
  const h = {'X-UI-Language': uiLang()};
  if (state.token) h.Authorization = 'Bearer ' + state.token;
  const code = setupCode();
  if (code && _SETUP_PATHS.some(p => path.startsWith(p))) h['X-Setup-Code'] = code;
  return h;
}

export async function api(path, method='GET', body=null, _retried=false, headers=null) {
  const opts = {method, headers:{'Content-Type':'application/json', ...authHeaders(path)}};
  if (headers) Object.assign(opts.headers, headers);   // per-call extras (the PIN nonce)
  if (body) opts.body = JSON.stringify(body);
  const r = await fetch(API+path, opts);
  if (r.status === 401 && _SETUP_PATHS.some(p => path.startsWith(p)) && !_retried) {
    const msg = await r.clone().text();
    if (/setup code/i.test(msg)) {
      const ask = await confirmDialog({
        title: t('api.setup_code_title'), confirmLabel: t('api.setup_code_continue'),
        body: `<p>${th('api.setup_code_body')}</p>`,
        reason: {label: t('api.setup_code')},
      });
      const entered = ask.ok ? ask.reason : '';
      if (entered && entered.trim()) {
        sessionStorage.setItem('curatarr_setup_code', entered.trim().toUpperCase());
        return api(path, method, body, true, headers);
      }
    }
  }
  // TokenRefreshMiddleware (src/middleware.py) silently reissues a JWT past
  // 1/7th of its 7-day life on ANY response for a still-valid token -- ok or
  // not, so this reads before the ok-check below, not after. A client that
  // ignores the header just keeps its fixed 7-day expiry; picking it up
  // makes a session under active use effectively immortal.
  noteBuild(r.headers.get('x-curatarr-build'));
  const freshToken = r.headers.get('x-curatarr-refreshed-token');
  if (freshToken) { state.token = freshToken; localStorage.setItem('curatarr_token', freshToken); }
  if (!r.ok) {
    const err = new Error(await r.text()); err.status = r.status;
    if (r.status === 401 && _endsSession(path)) sessionEnded(err.message);
    throw err;
  }
  return _drawn(await r.json());
}

// A JSON answer's texts the server names by key (services/i18n: said,
// failed, error_of, refuse) come as English plus "<field>_i18n"; they are
// drawn here, once, in the UI language, so every reader of r.error /
// r.message / r.reason gets the sentence. A field that is itself a spec is
// drawn too; the *_i18n fields stay for resultError(); plain text passes.
const _SAID = ['error', 'message', 'warning', 'reason', 'note', 'summary', 'detail', 'activity_note', 'queued_note'];
function _isSpec(v) { return v && typeof v === 'object' && !Array.isArray(v) && ('i18n' in v || Array.isArray(v.join)); }
export function _drawn(j) {
  if (!j || typeof j !== 'object' || Array.isArray(j)) return j;
  for (const k of _SAID) {
    if (j[`${k}_i18n`]) j[k] = word(j[`${k}_i18n`]);
    else if (_isSpec(j[k])) j[k] = word(j[k]);
  }
  return j;
}

// ── SESSION END ──────────────────────────────────────────────────────────────
// A 401 mid-session means the session is over: signed out on another device
// (token_version bump), account deactivated or deleted. Every view used to
// show "Couldn't load — Session revoked" with a Retry that could never work,
// while the bell, the task stream and the status polls kept failing in the
// background for as long as the tab stayed open. Now the first such 401
// clears the token and reloads, which stops every poller at once and lands
// on the sign-in screen with the reason (app.js shows it).
// Not a session end: the setup gate's 401 (asks for the setup code above),
// and the auth routes, whose callers handle their own answers.
export const SESSION_ENDED_KEY = 'curatarr_session_ended';
let _sessionEnding = false;

function _endsSession(path) {
  return !!state.token && !path.startsWith('/api/setup/') && !path.startsWith('/api/auth/');
}

// For a raw fetch(): a 401 on a signed-in call ends the session like api() does.
// True when it did; the caller then stops.
export async function endsSession(r, path) {
  if (r.status !== 401 || !_endsSession(path)) return false;
  sessionEnded(await r.text().catch(() => ''));
  return true;
}

export function sessionEnded(body) {
  if (_sessionEnding) return;
  _sessionEnding = true;
  let why = t('boot.session_ended_default');
  try { why = JSON.parse(body).detail || why; } catch { /* plain-text body */ }
  state.token = '';
  try { localStorage.removeItem('curatarr_token'); } catch {}
  try { sessionStorage.setItem(SESSION_ENDED_KEY, String(why)); } catch {}
  location.reload();
}

// ── SWR VIEW CACHE ───────────────────────────────────────────────────────────
// Stale-while-revalidate for view loads: render the last-known payload for a
// key INSTANTLY from this in-memory Map (module-level only, deliberately
// never localStorage -- this is a hot cache, not persisted state), then
// refetch in the background and only re-render if the payload actually
// changed (a JSON-string compare is enough, nothing here needs deep-equal).
//
// Deliberately NOT wired into every view -- only report/tasks/admin-users
// and the history-stats tile, plus libraries/reclassify in a restricted
// mode (see noAutoReplace below). recs and deletions already have their own
// purpose-built caching (loadRecs' stale-category guard + self-poll,
// deletions' state._delProposalsAll tab cache) that a second generic layer here
// would fight rather than help; enrich mixes two self-perpetuating poll
// loops across 5 endpoints where the backend's own new 10-30s TTL memo
// already solves the expensive-recompute problem this exists for; arr-*
// pages resolve their own promise before their real tab content has even
// loaded (renderArrTab/renderSynopsisBrowser run un-awaited) so there's
// nothing stable to snapshot at the loadArrPage() level, and the endpoint
// already carries a server-side 15-minute cache of its own.
export const _swrCache = new Map();

// key: cache key. fetchFn: () => Promise<data>. renderFn: (data) => void
// (writes DOM, looks up its own target element(s) -- same convention as
// every other _render*() helper in this file). Returns the data that ended
// up cached (fresh on success, the stale value on a swallowed background
// failure) so callers that need it for follow-on logic don't have to
// re-read the cache themselves.
//
// opts.noAutoReplace: for views whose DOM carries user-editable state a
// JSON diff can't see (an unsaved <select> in libraries, unsaved
// checkboxes in reclassify) -- once there's anything cached for this key,
// leave the DOM alone FOR GOOD, not just after this particular call. The
// naive version of this (skip only the post-fetch re-render) still let a
// plain re-visit -- navigate away, come back, nothing saved -- blow away
// an in-progress edit, because the cache-hit render at the top of this
// function ran unconditionally regardless of the flag. Only an explicit
// _swrInvalidate() (called by the view's own mutating action right before
// its own reload) clears the cache and lets a fresh render through again.
export async function _swrRun(key, fetchFn, renderFn, opts = {}) {
  const cached = _swrCache.get(key);
  const hadCache = cached !== undefined;
  if (hadCache && opts.noAutoReplace) return cached;

  if (hadCache) renderFn(cached);
  let fresh;
  try { fresh = await fetchFn(); }
  catch (e) {
    if (!hadCache) throw e;
    // Stale-but-shown beats an error screen, but it must not pass for
    // current: logged and announced ('swr-stale') so a
    // view can say "last refresh failed". The value itself stays untouched -
    // callers compare and render it.
    console.warn(`[swr] refresh of ${key} failed - showing the cached copy`, e);
    window.dispatchEvent(new CustomEvent('swr-stale', { detail: { key, error: e } }));
    return cached;
  }
  const changed = !hadCache || JSON.stringify(fresh) !== JSON.stringify(cached);
  _swrCache.set(key, fresh);
  if (!hadCache || changed) renderFn(fresh);
  return fresh;
}
export function _swrInvalidate(key) { _swrCache.delete(key); }
