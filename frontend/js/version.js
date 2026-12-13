// ── VERSION ──────────────────────────────────────────────────────────────────
// The build under the sidebar (GET /api/system/version): version plus the
// commit it was built from. For admins the same answer says whether upstream
// has published a newer build; then an amber "Update available" sits above
// the version and opens how to install it. The server asks GitHub at most
// once an hour; this re-reads the stored answer every 15 minutes.
import { api } from './api.js';
import { _fmtAbs, _fmtRel, act, btnDone, esc, escAttr, loc, openModal, renderMarkdown, toast } from './ui.js';
import { state } from './state.js';
import { t, th } from './i18n.js';

const REFRESH_MS = 15 * 60_000;
let _last = null;

export async function loadVersion() {
  let v = null;
  try { v = await api('/api/system/version'); } catch { return; }
  _last = v;
  const el = document.getElementById('sb-version');
  if (el) {
    el.textContent = `v${_ownLabel(v)}${v.short ? ` · ${v.short}` : ''}`;
    el.title = v.sha ? (v.built ? t('version.build_built', {sha: v.sha, built: v.built}) : t('version.build', {sha: v.sha})) : t('version.build_unknown');
    el.hidden = false;
  }
  const btn = document.getElementById('sb-update');
  if (btn) btn.hidden = !(v.update && v.update.update_available);
  if (!state._versionTimer) state._versionTimer = setInterval(loadVersion, REFRESH_MS);
}

// The dialog behind "Update available", top to bottom: the two versions
// side by side (Home Assistant's layout), a tally of what lies between,
// the changes themselves, how to install. What the other *arr-style apps
// leave out and this one adds: a count for the merged work that has no
// changelog line (so "31 commits" next to one line does not look like a
// bug), a GitHub compare link for the full diff, a warning when a security
// fix is in it, and the install steps for THIS kind of install with
// commands to copy.
export function showUpdateInfo() {
  const v = _last || {};
  const u = v.update || {};
  openModal({
    title: t('version.update_available'),
    size: 'wide',   // 560 px wrapped most change lines
    body: `<div class="update-dialog">${_versionsHtml(v, u)}${_tallyHtml(u)}${_changesHtml(v, u)}${_howHtml(u)}</div>`,
    foot: `<a class="update-link fs-12" href="${escAttr(REPO_URL + '/blob/main/CHANGELOG.md')}" target="_blank" rel="noopener">${th('version.full_changelog')}</a>
      <button class="btn btn-primary ml-auto" ${act('closeModal')}>${th('common.got_it')}</button>`,
  });
}

// Copy one update command: the <code> right before the button. Most
// installs are opened as http://<LAN address>, where the browser has no
// navigator.clipboard (secure contexts only): there the old copy command
// does it, and when even that fails the command is left selected for Ctrl+C.
export async function copyUpdateCmd(btn) {
  const code = btn?.previousElementSibling;
  const text = code?.textContent || '';
  const sel = window.getSelection();
  let ok = false;
  try {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); ok = true; }
  } catch { /* the fallback below */ }
  if (!ok && code && sel) {
    const range = document.createRange();
    range.selectNodeContents(code);
    sel.removeAllRanges();
    sel.addRange(range);
    try { ok = document.execCommand('copy'); } catch { ok = false; }
    if (ok) sel.removeAllRanges();
  }
  if (ok) btnDone(btn, t('version.copied'), {revertMs: 1500});
  else toast(t('version.copy_failed'), 'amber');
}

// The credits the data services' terms ask for, shown to every member (the
// Settings and setup lists of the same services are admin-only): TMDB's
// notice, Last.fm / MyAnimeList / AniList / MusicBrainz / OMDb as sources,
// Wikipedia's CC BY-SA line, OpenSubtitles' neutral line for a statistics use. The wording sits in i18n (credits.*), the
// links are the services' own sites.
const CREDITS = [
  ['tmdb', 'https://www.themoviedb.org'],
  ['lastfm', 'https://www.last.fm'],
  ['wikipedia', 'https://www.wikipedia.org', 'https://creativecommons.org/licenses/by-sa/4.0/', 'credits.lic.by_sa'],
  ['mal', 'https://myanimelist.net'],
  ['anilist', 'https://anilist.co'],
  ['musicbrainz', 'https://musicbrainz.org', 'https://creativecommons.org/licenses/by-nc-sa/3.0/', 'credits.lic.by_nc_sa'],
  ['omdb', 'https://www.omdbapi.com', 'https://creativecommons.org/licenses/by-nc/4.0/', 'credits.lic.by_nc'],
  ['imdb', 'https://www.imdb.com'],
  ['aod', 'https://github.com/cedya77/anime-offline-database', 'https://opendatacommons.org/licenses/odbl/1-0/', 'credits.lic.odbl'],
  ['opensubtitles', 'https://www.opensubtitles.com'],
];

export function showCredits() {
  const rows = CREDITS.map(([id, url, licenceUrl, licence]) => `<li><a href="${escAttr(url)}" target="_blank" rel="noopener noreferrer">${th(`credits.${id}`)}</a>${licenceUrl
    ? ` <a class="t3 fs-12" href="${escAttr(licenceUrl)}" target="_blank" rel="noopener noreferrer">${th(licence)}</a>` : ''}</li>`).join('');
  openModal({
    title: t('credits.title'),
    size: 'narrow',
    body: `<p class="t2">${th('credits.lead')}</p><ul class="mt-8">${rows}</ul>
      <p class="t3 fs-12 mt-12"><a href="${escAttr(`${REPO_URL}/blob/main/docs/EXTERNAL_SERVICES.md`)}" target="_blank" rel="noopener noreferrer">${th('credits.all')}</a></p>`,
    foot: `<button class="btn btn-primary w-full" ${act('closeModal')}>${th('common.got_it')}</button>`,
  });
}

// What happened between this build and the published one (services/
// update_check): a release image reads the release notes of each version in
// between; a :main image (and a checkout) the New / Fixed / Security lines
// of the pull requests merged since. The notes are markdown and go through
// the sanitiser; the lines are text.
const REPO_URL = 'https://github.com/Randomname653/Curatarr';
const IMAGE = 'ghcr.io/randomname653/curatarr';
// Security first: the one kind a user should act on soon.
const KINDS = [['security', 'danger'], ['new', 'amber'], ['fixed', 'success']];

function _versionsHtml(v, u) {
  const side = (label, name, sha, when, cls = '') => `<div class="update-ver${cls}">
      <span class="update-ver-label">${th(label)}</span>
      <b class="update-ver-name">${esc(name)}</b>
      <span class="update-ver-meta">${sha ? `<code>${esc(sha)}</code>` : ''}${_fmtRel(when)
        ? ` <span title="${escAttr(_fmtAbs(when))}">${esc(_fmtRel(when))}</span>` : ''}</span></div>`;
  return `<div class="update-versions">
    ${side('version.installed', `v${_ownLabel(v)}`, v.short, v.built)}
    <span class="update-arrow" aria-hidden="true">→</span>
    ${side('version.available', u.latest_tag || (u.latest_label ? `v${u.latest_label}` : 'main'), u.latest_short, u.latest_at, ' is-new')}
  </div>`;
}

// The build's number, "1.3.0+47" (the release plus its commits since): the
// image's own, else the one the update check read for a checkout.
function _ownLabel(v) { return v.label || v.update?.own_label || v.version || '?'; }

function _count(u, kind) { return (u.changes || []).filter(c => c.kind === kind).length; }

function _tallyHtml(u) {
  const bits = KINDS.filter(([k]) => _count(u, k))
    .map(([k, cls]) => `<span class="badge ${cls}">${th(`version.count_${k}`, {n: _count(u, k)})}</span>`);
  if (u.internal) bits.push(`<span class="badge muted">${th('version.count_internal', {n: u.internal})}</span>`);
  if (u.behind_by) bits.push(`<span class="t3 fs-12">${th('version.commits', {n: u.behind_by})}</span>`);
  return bits.length ? `<div class="update-tally">${bits.join('')}</div>` : '';
}

function _compareLink(v, u) {
  if (!v.sha || !u.latest) return '';
  return ` <a href="${escAttr(`${REPO_URL}/compare/${v.sha}...${u.latest}`)}" target="_blank" rel="noopener">${th('version.all_changes')}</a>`;
}

// What happened in between (services/update_check): the New / Fixed /
// Security lines of every pull request merged since this build, as ONE list
// however many releases it spans (a jump over three releases reads once,
// security first), then, for a release image, each release's own notes,
// folded (open only when there are no lines to show). Notes are markdown
// through the sanitiser, lines are text.
function _changesHtml(v, u) {
  const alert = _count(u, 'security') ? `<p class="update-alert">${th('version.security_alert')}</p>` : '';
  const changes = u.changes || [];
  const rel = (u.releases || []).filter(r => r && (r.notes || r.name));
  const more = changes.length
    ? (u.internal ? th('version.internal_more', {n: u.internal}) : '')
    : (rel.length ? '' : th('version.internal_only'));
  const groups = KINDS.map(([k]) => [k, changes.filter(c => c.kind === k)]).filter(([, cs]) => cs.length);
  const notes = rel.length ? `<div class="update-releases"><h4>${th('version.release_notes', {n: rel.length})}</h4>${rel.map(r => {
      const when = r.published_at ? new Date(r.published_at).toLocaleDateString(loc()) : '';
      return `<details class="update-release"${changes.length ? '' : ' open'}>
        <summary><b>${esc(r.name || r.tag || '')}</b>${when ? ` <span class="t3 fs-12">${esc(when)}</span>` : ''}</summary>
        <div class="update-notes">${renderMarkdown(r.notes || '')}</div></details>`;
    }).join('')}</div>` : '';
  return `${alert}<div class="update-between">
    ${changes.length ? `<h4>${th('version.whats_new')}</h4>` : ''}
    ${groups.map(([k, cs]) => `<div class="update-group" data-kind="${k}"><span class="update-kind">${th(`version.kind_${k}`)}</span>
      <ul>${cs.map(c => `<li>${esc(c.text)}${c.pr ? `&nbsp;<a class="t3 fs-12" href="${escAttr(`${REPO_URL}/pull/${Number(c.pr)}`)}" target="_blank" rel="noopener">#${Number(c.pr)}</a>` : ''}</li>`).join('')}</ul></div>`).join('')}
    ${more || _compareLink(v, u) ? `<p class="t3 fs-12 mt-8">${more}${_compareLink(v, u)}</p>` : ''}
    ${notes}
  </div>`;
}

// The steps for THIS install, translated, each command with a copy button.
// An install the dialog has no steps for falls back to the server's text.
function _howHtml(u) {
  const key = u.how_key || '';
  const cmd = c => `<div class="update-cmd"><code>${esc(c)}</code><button type="button" class="btn btn-ghost btn-sm" ${act('copyUpdateCmd', '$el')}>${th('version.copy')}</button></div>`;
  let steps = '', tip = '';
  if (key === 'container' || key === 'container-main') {
    steps = `<li>${th('version.how_truenas')}${cmd(`docker pull ${IMAGE}:${key === 'container' ? 'latest' : 'main'}`)}</li>
      <li>${th('version.how_compose')}${cmd('docker compose pull && docker compose up -d')}</li>`;
    tip = `<p class="t3 fs-12 mt-8">${th('version.how_pull_policy')}</p>`;
  } else if (key === 'git') {
    steps = `<li>${th('version.how_tray')}</li>
      <li>${th('version.how_git')}${cmd('git pull')}</li>`;
  } else {
    return u.how ? `<p class="t2 mt-12">${esc(u.how)}</p>` : '';
  }
  return `<div class="update-how"><h4>${th('version.how_title')}</h4><ul class="update-steps">${steps}</ul>${tip}</div>`;
}
