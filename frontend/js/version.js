// ── VERSION ──────────────────────────────────────────────────────────────────
// The build under the sidebar (GET /api/system/version): version plus the
// commit it was built from. For admins the same answer says whether upstream
// has published a newer build; then an amber "Update available" sits above
// the version and opens how to install it. The server asks GitHub at most
// once an hour; this re-reads the stored answer every 15 minutes.
import { api } from './api.js';
import { act, esc, escAttr, loc, openModal, renderMarkdown } from './ui.js';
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
    el.textContent = `v${v.version || '?'}${v.short ? ` · ${v.short}` : ''}`;
    el.title = v.sha ? (v.built ? t('version.build_built', {sha: v.sha, built: v.built}) : t('version.build', {sha: v.sha})) : t('version.build_unknown');
    el.hidden = false;
  }
  const btn = document.getElementById('sb-update');
  if (btn) btn.hidden = !(v.update && v.update.update_available);
  if (!state._versionTimer) state._versionTimer = setInterval(loadVersion, REFRESH_MS);
}

export function showUpdateInfo() {
  const v = _last || {};
  const u = v.update || {};
  const code = x => `<code>${esc(x)}</code>`;
  // the build ids go in as markup: the words around them are escaped first
  const published = (u.behind_by ? th('version.published_behind', {n: u.behind_by, x: '\u0001'}) : th('version.published', {x: '\u0001'}))
    .replace('\u0001', u.latest_short ? ` (${code(u.latest_short)})` : '');
  const between = _changesHtml(u);
  openModal({
    title: t('version.update_available'),
    size: between ? '' : 'narrow',
    body: `<p>${published}
        ${th('version.this_runs', {x: '\u0001'}).replace('\u0001', code(v.short || '?'))}</p>
      ${between}
      <p class="t2 mt-8">${esc(u.how || '')}</p>
      <p class="t3 fs-12 mt-8"><a href="https://github.com/Randomname653/Curatarr/blob/main/CHANGELOG.md" target="_blank" rel="noopener">${th('version.what_changed')}</a></p>`,
    foot: `<button class="btn btn-primary w-full" ${act('closeModal')}>${th('common.got_it')}</button>`,
  });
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
const KINDS = ['new', 'fixed', 'security'];

function _changesHtml(u) {
  const rel = (u.releases || []).filter(r => r && (r.notes || r.name));
  if (rel.length) {
    return `<div class="update-between mt-12">${rel.map(r => {
      const when = r.published_at ? new Date(r.published_at).toLocaleDateString(loc()) : '';
      return `<section class="update-release">
        <h4>${esc(r.name || r.tag || '')}${when ? ` <span class="t3 fs-12">${esc(when)}</span>` : ''}</h4>
        <div class="update-notes">${renderMarkdown(r.notes || '')}</div></section>`;
    }).join('')}</div>`;
  }
  const changes = u.changes || [];
  if (!changes.length) return '';
  const groups = KINDS.map(k => [k, changes.filter(c => c.kind === k)]).filter(([, cs]) => cs.length);
  return `<div class="update-between mt-12">
    <h4>${th('version.since')}</h4>
    ${groups.map(([k, cs]) => `<div class="mt-8"><b class="fs-13">${th(`version.kind_${k}`)}</b>
      <ul class="mt-4">${cs.map(c => `<li>${esc(c.text)}${c.pr ? ` <a class="t3 fs-12" href="${escAttr(`${REPO_URL}/pull/${Number(c.pr)}`)}" target="_blank" rel="noopener">#${Number(c.pr)}</a>` : ''}</li>`).join('')}</ul></div>`).join('')}
  </div>`;
}
