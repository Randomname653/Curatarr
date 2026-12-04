// ── Wrap-Up story mode: one idea per screen, the identity last ──────────────
// v1 put everything on one scroll: the archetype first (the conclusion before
// the evidence), fifteen tiles of equal weight, the story under them. Here the
// period is told as a paced sequence (docs/WRAPUP_V2_BLUEPRINT.md §4.2):
// a cold-open number, a prediction, the reveal, the rhythm, the curator's
// slides in the editor's order, the roast and the toast, and only then who you
// were — then the send-off. Slides without data are skipped, so a quiet month
// is short. The bento stays behind it as "Explore".
//
// Charts are SVG with attributes and classes only (style-src is 'self').
import { _posterImg, act, countTo, esc, haptic, hydrateStyles, loc, proxyImg } from './ui.js';
import { brandMark } from './brand.js';
import { t, th } from './i18n.js';
import { cueSound, holdSound, loadSoundPlan, musicFor, onBeat, prepSound, quietMusic, retrySound, setSoundOn, soundOn, stopSound, unlockSound, whoosh } from './wrapup_sound.js';

// How long a slide stays: long enough to read it. A fixed 7 s cut the
// curator's longer slides off mid-sentence (2026-10-25). About three words a
// second after a 3 s look, between 6 and 20 s.
const DWELL_BASE_MS = 3000, DWELL_PER_WORD_MS = 330, DWELL_MIN_MS = 6000, DWELL_MAX_MS = 20000;

/** The time a slide's html needs to be read, in ms. */
export function dwellMs(html) {
  const words = String(html || '').replace(/<[^>]*>/g, ' ').split(/\s+/).filter(Boolean).length;
  return Math.min(DWELL_MAX_MS, Math.max(DWELL_MIN_MS, DWELL_BASE_MS + words * DWELL_PER_WORD_MS));
}
const REDUCED = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : {matches: false};
const HOLD_MS = 400, QUIZ_NEXT_MS = 1800;
const st = {slides: [], i: 0, timer: null, paused: false, el: null, data: null, answered: null, downAt: 0,
            left: null, startedAt: 0, tap: null, hiddenPause: false, plan: null, playing: null, npTimer: null,
            spotK: -1, spotTimer: null};

// ── colours from the art ────────────────────────────────────────────────────
// Spotify and Apple paint each slide in its cover's colour. A 32x32 draw of
// the cover is bucketed 4 bits a channel, each bucket measured in OKLCH (the
// lightness people see, so one clamp gives every hue the same weight; HSL's
// yellow and blue at "50 %" are worlds apart) and scored by how much and how
// colourful; the winner is the background, held between 36 and 62 %
// lightness so a dull or a pale cover still gives a bold slide; the accent
// is the strongest other hue (40 degrees away) set far from the background's
// lightness, so it always reads; the ink white or near-black. A grey cover
// gives nothing - the slide keeps its palette.
const _lin = c => { c /= 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
/** [L 0-1, C, H degrees] of an sRGB colour (Björn Ottosson's OKLab). */
export function oklch(r, g, b) {
  const R = _lin(r), G = _lin(g), B = _lin(b);
  const l = Math.cbrt(0.4122214708 * R + 0.5363325363 * G + 0.0514459929 * B);
  const m = Math.cbrt(0.2119034982 * R + 0.6806995451 * G + 0.1073969566 * B);
  const s = Math.cbrt(0.0883024619 * R + 0.2817188376 * G + 0.6299787005 * B);
  const L = 0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s;
  const a = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s;
  const bb = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s;
  return [L, Math.hypot(a, bb), (Math.atan2(bb, a) * 180 / Math.PI + 360) % 360];
}
const _ok = (L, C, H) => `oklch(${(L * 100).toFixed(1)}% ${C.toFixed(3)} ${Math.round(H)})`;
const _clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const _hueGap = (a, b) => Math.min(Math.abs(a - b), 360 - Math.abs(a - b));
const INK_DARK_FROM = 0.6;          // a background this light takes dark ink
const DARK_COVER_L = 0.33;          // a cover this dark on average gives a dark slide

/** A cover with no bold colour (a dark poster, a grey photo): its slide
 *  dark when the cover is dark, light when it is light, in the cover's own
 *  hue, the accent its most colourful bit or amber - a dark poster got a
 *  bright mint palette by position (owner, 2026-12-03). Pure. */
function _muted(cands, total) {
  const L = cands.reduce((a, c) => a + c.L * c.n, 0) / total;
  const lead = [...cands].sort((a, b) => b.n - a.n)[0];
  const spark = cands.filter(c => c.C > 0.04 && c.n >= total * 0.01).sort((a, b) => b.C - a.C)[0];
  const dark = L < 0.55;
  const bg = _ok(dark ? _clamp(L, 0.17, 0.27) : _clamp(L, 0.86, 0.93), Math.min(0.035, lead.C), lead.H);
  // no colour in it at all: the app's amber - by its own token, since a
  // slide points --amber at its accent and "var(--amber)" here named itself
  // (the big number came out white and every bar empty - owner, 2026-12-04)
  const accent = spark ? _ok(dark ? 0.8 : 0.38, _clamp(spark.C, 0.1, 0.18), spark.H)
    : dark ? 'var(--wus-p0-acc)' : _ok(0.42, 0.11, 70);
  return {bg, accent, ink: dark ? 'var(--wus-ink-light)' : 'var(--wus-ink-dark)'};
}

/** {bg, accent, ink} for a slide from RGBA pixels (a small draw of its
 *  cover), or null for a cover without colour. Pure. */
export function pickColors(px) {
  const buckets = new Map();
  let total = 0;
  for (let i = 0; i + 3 < px.length; i += 4) {
    if (px[i + 3] < 128) continue;
    const key = ((px[i] >> 4) << 8) | ((px[i + 1] >> 4) << 4) | (px[i + 2] >> 4);
    const e = buckets.get(key) || {n: 0, r: 0, g: 0, b: 0};
    e.n++; e.r += px[i]; e.g += px[i + 1]; e.b += px[i + 2];
    buckets.set(key, e);
    total++;
  }
  const cands = [...buckets.values()].map(e => {
    const [L, C, H] = oklch(e.r / e.n, e.g / e.n, e.b / e.n);
    return {L, C, H, n: e.n, score: e.n * (0.03 + C) * (1.2 - Math.abs(L - 0.6))};
  }).sort((a, b) => b.score - a.score);
  if (!total) return null;
  // a mostly dark cover makes a dark slide whatever small colour it holds:
  // a dark poster with a red patch came out a bright red page
  const meanL = cands.reduce((a, c) => a + c.L * c.n, 0) / total;
  if (meanL < DARK_COVER_L) return _muted(cands, total);
  const vivid = cands.filter(c => c.C > 0.05 && c.L > 0.2 && c.L < 0.97 && c.n >= total * 0.02);
  const top = vivid[0];
  if (!top) return _muted(cands, total);
  const bgL = _clamp(top.L, 0.36, 0.62), bgC = _clamp(top.C, 0.09, 0.19);
  const darkInk = bgL >= INK_DARK_FROM;
  const other = vivid.find(c => _hueGap(c.H, top.H) > 40);
  const accH = other ? other.H : (top.H + 150) % 360;
  return {bg: _ok(bgL, bgC, top.H), accent: _ok(darkInk ? 0.32 : 0.86, _clamp(other?.C ?? 0.16, 0.11, 0.2), accH),
          ink: darkInk ? 'var(--wus-ink-dark)' : 'var(--wus-ink-light)'};
}
const _art = new Map();
function _artColors(url) {
  if (!url) return Promise.resolve(null);
  if (!_art.has(url)) {
    _art.set(url, new Promise(res => {
      const img = new Image();
      img.decoding = 'async';
      img.onload = () => {
        try {
          const c = document.createElement('canvas');
          c.width = c.height = 32;
          const g = c.getContext('2d', {willReadFrequently: true});
          g.drawImage(img, 0, 0, 32, 32);
          res(pickColors(g.getImageData(0, 0, 32, 32).data));
        } catch { res(null); }          // a tainted or broken image: the palette stays
      };
      img.onerror = () => res(null);
      img.src = proxyImg(String(url).replace(/\/w\d+\//, '/w92/'));
    }));
  }
  return _art.get(url);
}
// back to the slide's own palette (its class): the value the stylesheet gives
const _unpaint = slide => _vars(slide, {'--wus-bg': 'revert-layer', '--wus-accent': 'revert-layer', '--wus-ink': 'revert-layer'});
function _paint(slide, url) {
  // The slide remembers whose colours it asked for last: a cover that
  // arrives late (the walk has moved on) must not paint over the next
  // title's, and a title without a cover gives the slide its palette back
  // instead of keeping the last one's colours.
  slide.dataset.paint = url || '';
  if (!url) { if (slide.dataset.painted) _unpaint(slide); return; }
  _artColors(url).then(c => {
    if (!slide.isConnected || slide.dataset.paint !== url) return;
    if (!c) { if (slide.dataset.painted) _unpaint(slide); return; }
    slide.dataset.painted = '1';
    _vars(slide, {'--wus-bg': c.bg, '--wus-accent': c.accent, '--wus-ink': c.ink});
  });
}

// The cover behind the slide, sharp and slowly moving (a Ken Burns pan):
// the blurred, turning copies of it could not be recognised - an artist was
// a smear (owner, 2026-12-03). One picture, large enough, transform only;
// still when motion is reduced.
function _live(box, slide, url) {
  if (!box || !url) return;
  const img = new Image();
  img.decoding = 'async';
  img.className = 'wus-kb';
  img.alt = '';
  img.setAttribute('aria-hidden', 'true');
  img.onload = () => {
    if (!box.isConnected) return;
    box.prepend(img);
    slide.classList.add('has-live');
  };
  // the large one not served (the proxy's size limit, a size TMDB does not
  // cut for this picture): the phone's size rather than no picture
  const big = _wide(url), small = _wide(url, 0);
  img.onerror = () => { if (big !== small && !img.dataset.small) { img.dataset.small = '1'; img.src = proxyImg(small); } };
  img.src = proxyImg(big);
}
/** A cover's address in the size a full slide needs: 780 wide on a phone,
 *  1280 on a large screen - a 780 px poster across a desktop monitor was a
 *  smear (owner, 2026-12-04). Not TMDB's original: several megabytes, past
 *  what the image proxy passes. An artist's Deezer picture comes as the
 *  card's 250 px square (picture_medium) and was a blur behind a slide: 500
 *  on a phone, 1000 (picture_xl) on a large screen. Other hosts as they
 *  are. Pure. */
function _wide(url, px = (window.innerWidth || 0) * (window.devicePixelRatio || 1)) {
  const u = String(url);
  if (/^https:\/\/[a-z0-9-]+\.dzcdn\.net\//.test(u)) {
    return u.replace(/\/\d+x\d+-/, px > 1000 ? '/1000x1000-' : '/500x500-');
  }
  return u.replace(/\/t\/p\/w\d+\//, px > 1000 ? '/t/p/w1280/' : '/t/p/w780/');
}

// Computed values (a cover's colour, a stagger, the tap point) go the one
// sanctioned way, the element's dataset applied by ui.hydrateStyles: never
// an inline style attribute.
function _vars(el, vars) {
  el.dataset.style = Object.entries(vars).map(([k, v]) => `${k}:${v}`).join(';');
  hydrateStyles(el);
}

// ── building blocks ─────────────────────────────────────────────────────────
/** A heading's words rise one after another: each word in a mask, its --i
 *  the stagger. The words stay readable as one label; long text is left. */
export function splitWords(el) {
  const text = (el.textContent || '').trim();
  const words = text.split(/\s+/);
  if (!text || el.children.length || words.length > 24) return;
  el.setAttribute('aria-label', text);
  el.textContent = '';
  words.forEach((w, i) => {
    const mask = document.createElement('span');
    mask.className = 'wus-w';
    mask.setAttribute('aria-hidden', 'true');
    const inner = document.createElement('span');
    inner.className = 'wus-wi';
    inner.textContent = w;
    inner.dataset.style = `--i:${i}`;
    mask.appendChild(inner);
    el.appendChild(mask);
    if (i < words.length - 1) el.appendChild(document.createTextNode(' '));
  });
  hydrateStyles(el);
}
const _DECO = {open: 'rings', reveal: 'rings', identity: 'rings', milestone: 'rings', end: 'rings',
               rhythm: 'dots', clock: 'dots', river: 'dots', 'anime-season': 'dots'};
/** What lies behind a slide's words: rings, a dot grid or a marquee of the
 *  period (Spotify's repeated type). Decorative, hidden from readers. */
function _deco(sl, label) {
  const kind = _DECO[sl.cls] || 'marquee';
  if (kind === 'rings') {
    return `<svg class="wus-rings" viewBox="0 0 100 100">${[47, 39, 31, 23, 15].map(r =>
      `<circle class="wus-ring" cx="50" cy="50" r="${r}"></circle>`).join('')}</svg>`;
  }
  if (kind === 'dots') return `<div class="wus-dots">${'<i class="wus-dot"></i>'.repeat(18)}</div>`;
  const run = _s(`${label} · `.repeat(4));
  return `<div class="wus-mq">${[0, 1, 2].map(() => `<div class="wus-mq-row"><span>${run}</span><span>${run}</span></div>`).join('')}</div>`;
}
const _wasHold = () => Date.now() - st.downAt > HOLD_MS && st.downAt > 0;

const _s = v => esc(String(v ?? ''));
/** The facts' times are UTC without a zone mark ("2026-12-03T10:00:00"):
 *  the instant they name. ``new Date`` alone reads such a text as local. */
const _utc = iso => new Date(/(Z|[+-]\d\d:?\d\d)$/.test(String(iso || '')) ? iso : `${iso}Z`);
/** A title's cover: its own medium's where the facts keep one (a film and an
 *  artist of one name are two pictures - ``posters_mt``), else by its name. */
const _pos = (f, title, mt) => (mt && (f?.posters_mt || {})[`${mt}:${title}`]) || (f?.posters || {})[title] || null;
const _pct = v => Math.round(100 * (v || 0));
/** "25K" for a medal: a number short enough to stand in a circle. */
const _compact = n => { try { return new Intl.NumberFormat(loc(), {notation: 'compact', maximumFractionDigits: 1}).format(+n || 0); } catch { return String(n ?? ''); } };
/** Several artists of one song as the media server joins them ("A;B"): "A, B". */
const _names = v => String(v ?? '').split(';').map(x => x.trim()).filter(Boolean).join(', ');
const _fmt = n => (Math.round((n || 0) * 10) / 10).toLocaleString(loc());
// "12.5 hours": the plural by the number, the number as the locale writes it
const _hours = n => t('story.hours', {n: Math.round((n || 0) * 10) / 10, h: _fmt(n)});

/** A period's name in the UI language, from its key (services/wrapup_facts
 *  .resolve_period writes the English ``label`` the curator reads). */
export function periodLabel(p) {
  const k = String(p?.key || '');
  let m;
  if ((m = k.match(/^week:(\d{4})-W(\d{2})$/))) return t('wrapup.period.week', {w: +m[2], y: m[1]});
  if ((m = k.match(/^month:(\d{4})-(\d{2})$/))) {
    return new Date(Date.UTC(+m[1], +m[2] - 1, 1)).toLocaleDateString(loc(), {month: 'long', year: 'numeric', timeZone: 'UTC'});
  }
  if ((m = k.match(/^season:(\d{4})-(winter|spring|summer|fall)$/))) return seasonLabel(k, true);
  if ((m = k.match(/^year:(\d{4})$/))) return t('wrapup.period.year', {y: m[1]});
  if (['30d', '6m', 'all'].includes(k)) return t(`wrapup.period.${k}`);
  return p?.label || '';
}
/** "Fall 2026" (a chip), or "Fall 2026 season" (a heading). */
export function seasonLabel(key, long = false) {
  const [y, s] = String(key).replace('season:', '').split('-');
  const name = ['winter', 'spring', 'summer', 'fall'].includes(s) ? t(`wrapup.season.${s}`) : (s || '');
  return t(long ? 'wrapup.period.season' : 'wrapup.season_chip', {season: name, y});
}

// ── charts ──────────────────────────────────────────────────────────────────
/** GitHub-style grid of the period (the last 365 days of a longer one): a
 *  column per week, a row per weekday, four levels by the period's quartiles. */
export function heatmap(byDay, startIso, endIso, cal = null) {
  const days = Object.keys(byDay || {});
  if (!days.length) return '';
  // The window's ends are UTC instants, the days are the member's own
  // (by_day_h): each end is read as the calendar day it is on the member's
  // clock - the browser's. Read as local time they slid a day near midnight.
  // ``cal``: the period's own first and last calendar day, as the server
  // names them (wrapup_facts.period_days) - no date arithmetic in the
  // browser's zone. Without them (facts stored before) the ends are read on
  // the browser's clock.
  const day = s => { const [y, m, d] = String(s).split('-').map(Number); return new Date(Date.UTC(y, m - 1, d)); };
  const first = _utc(startIso), last = new Date(_utc(endIso).getTime() - 1);
  const end = cal?.last ? day(cal.last) : new Date(Date.UTC(last.getFullYear(), last.getMonth(), last.getDate()));
  const start0 = cal?.first ? day(cal.first) : new Date(Date.UTC(first.getFullYear(), first.getMonth(), first.getDate()));
  const start = new Date(Math.max(start0.getTime(), end.getTime() - 364 * 86400000));
  const vals = days.map(d => byDay[d]).filter(v => v > 0).sort((a, b) => a - b);
  const q = p => vals[Math.min(vals.length - 1, Math.floor(p * vals.length))] || 0;
  const cuts = [q(0.25), q(0.5), q(0.75)];
  const lvl = v => !v ? 0 : v <= cuts[0] ? 1 : v <= cuts[1] ? 2 : v <= cuts[2] ? 3 : 4;
  const offset = (start.getUTCDay() + 6) % 7;            // Monday = row 0
  const span = Math.round((end - start) / 86400000);
  const cells = [];
  for (let i = 0; i <= span; i++) {
    const iso = new Date(start.getTime() + i * 86400000).toISOString().slice(0, 10);
    const k = i + offset, col = Math.floor(k / 7), row = k % 7, h = byDay[iso] || 0;
    cells.push(`<rect x="${col * 13}" y="${row * 13}" width="11" height="11" rx="2" class="wus-hm l${lvl(h)}"><title>${_s(iso)}${h ? ` · ${_fmt(h)} h` : ''}</title></rect>`);
  }
  const cols = Math.floor((span + offset) / 7) + 1;
  // drawn at most 22px a column: a month is a small block, a year fills the width
  return `<svg class="wus-chart wus-heat" width="${Math.min(560, cols * 22)}" viewBox="0 0 ${cols * 13} ${7 * 13}" role="img" aria-label="${th('story.heat_aria', {n: days.length})}">${cells.join('')}</svg>`;
}

/** Six axes of taste, 0..1 each; at least four must be known. */
export function radarAxes(f) {
  const tp = f.tempo || {}, top = (f.top || [])[0];
  const ax = [
    ['Acclaim', f.highbrow_comfort?.highbrow],
    ['Novelty', f.discovery?.new_share],
    ['Commitment', f.completion?.completion_rate],
    ['Catalogue', f.eras?.split?.catalogue],
    ['Contrarian', f.contrarian ? Math.min(1, (f.contrarian.gap || 0) / 3) : (f.highbrow_comfort ? 0 : undefined)],
    ['Focus', top && tp.hours ? Math.min(1, top.hours / tp.hours * 2) : undefined],
  ];
  return ax.filter(([, v]) => typeof v === 'number' && !Number.isNaN(v));
}

export function radar(f, median = null) {
  const ax = radarAxes(f);
  if (ax.length < 4) return '';
  const c = 110, r = 80, n = ax.length;
  const pt = (i, v) => {
    const a = -Math.PI / 2 + i * 2 * Math.PI / n;
    return [c + Math.cos(a) * r * v, c + Math.sin(a) * r * v];
  };
  const ring = v => ax.map((_, i) => pt(i, v).map(x => x.toFixed(1)).join(',')).join(' ');
  const shape = ax.map(([, v], i) => pt(i, Math.max(0.04, v)).map(x => x.toFixed(1)).join(',')).join(' ');
  // the household median (opt-in, services/household_compare): drawn only
  // when it has every axis the user's own shape has
  const med = median && ax.every(([name]) => typeof median[name] === 'number')
    ? `<polygon points="${ax.map(([name], i) => pt(i, Math.max(0.04, median[name])).map(x => x.toFixed(1)).join(',')).join(' ')}" class="wus-rd-median"><title>${th('story.household_median')}</title></polygon>`
    : '';
  const labels = ax.map(([name, v], i) => {
    const [x, y] = pt(i, 1.22);
    return `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}" class="wus-rd-lbl" text-anchor="middle">${th(`story.axis.${name}`)} ${_pct(v)}%</text>`;
  }).join('');
  return `<svg class="wus-chart wus-radar" width="300" viewBox="0 0 220 220" role="img" aria-label="${th('story.radar_aria', {list: ax.map(([n, v]) => `${t(`story.axis.${n}`)} ${_pct(v)}%`).join(', ')})}">
    <polygon points="${ring(1)}" class="wus-rd-grid"/><polygon points="${ring(0.5)}" class="wus-rd-grid"/>
    ${med}<polygon points="${shape}" class="wus-rd-shape"/>${labels}</svg>`;
}

/** Hoarder vs pruner: GB in up, GB out down, by month. */
export function balance(v) {
  const months = Object.entries(v?.by_month || {});
  if (!months.length) return '';
  const max = Math.max(1, ...months.map(([, m]) => Math.max(m.in, m.out)));
  const w = 300 / months.length, mid = 60;
  const bars = months.map(([k, m], i) => {
    const hi = m.in / max * 55, ho = m.out / max * 55, x = (i * w + w * 0.15).toFixed(1), bw = (w * 0.7).toFixed(1);
    return `<rect x="${x}" y="${(mid - hi).toFixed(1)}" width="${bw}" height="${hi.toFixed(1)}" class="wus-bal-in"><title>${th('story.gb_in', {k, gb: _fmt(m.in)})}</title></rect>
      <rect x="${x}" y="${mid}" width="${bw}" height="${ho.toFixed(1)}" class="wus-bal-out"><title>${th('story.gb_out', {k, gb: _fmt(m.out)})}</title></rect>`;
  }).join('');
  return `<svg class="wus-chart wus-bal" width="460" viewBox="0 0 300 120" role="img" aria-label="${th('story.balance_aria', {gb_in: _fmt(v.gb_in), gb_out: _fmt(v.gb_out)})}">
    <line x1="0" x2="300" y1="${mid}" y2="${mid}" class="wus-axis"/>${bars}</svg>`;
}

/** The court: debates won and lost as two bars, and the boldest keep. */
// Your decades: one bar per decade, the leading one in amber (SVG, by class).
export function decades(e) {
  const d = Object.entries(e?.decades || {});
  if (d.length < 2) return '';
  const max = Math.max(...d.map(([, v]) => v)) || 1, W = 300, row = 26;
  const bars = d.map(([k, v], i) => {
    const y = i * row, w = Math.max(2, Math.round((W - 110) * v / max));
    return `<text x="0" y="${y + 13}" class="wus-dec-k${v === max ? ' is-lead' : ''}" dominant-baseline="middle">${_s(k)}</text>
      <rect x="60" y="${y + 6}" width="${w}" height="14" rx="4" class="wus-dec-bar${v === max ? ' is-lead' : ''}"><title>${_s(k)} · ${Math.round(100 * v)}%</title></rect>
      <text x="${66 + w}" y="${y + 13}" class="wus-dec-v" dominant-baseline="middle">${Math.round(100 * v)}%</text>`;
  }).join('');
  return `<svg class="wus-dec" viewBox="0 0 ${W} ${d.length * row}" role="img" aria-label="${th('story.decades_aria')}">${bars}</svg>`;
}

export function court(c, gy = null) {
  if (!c) return '';
  // what became of the decisions (services/wrapup_sections.aftermath): only
  // what WAS played or came back - a keep that was not played is never said
  const after = [
    c.vindicated?.score != null ? th('story.court_vindicated', {title: c.vindicated.title, score: c.vindicated.score}) : '',
    c.aftermath ? th('story.court_played', {n: c.aftermath.played, of: c.aftermath.kept}) : '',
    gy?.returned >= 2 && gy?.deleted >= 5 ? th('story.court_returned', {n: gy.returned.toLocaleString(loc()), of: gy.deleted.toLocaleString(loc())}) : '',
  ].filter(Boolean);
  const tot = Math.max(1, (c.won || 0) + (c.lost || 0));
  const bar = (n, cls, label) => `<div class="wus-ct-row"><span>${_s(label)}</span>
    <svg viewBox="0 0 100 8" class="wus-ct-bar" aria-hidden="true"><rect width="100" height="8" rx="4" class="wus-ct-bg"/>
    <rect width="${(100 * n / tot).toFixed(1)}" height="8" rx="4" class="${cls}"/></svg><b>${_s(n)}</b></div>`;
  return `<div class="wus-glass wus-court">${bar(c.won || 0, 'wus-ct-you', t('story.court_won'))}${bar(c.lost || 0, 'wus-ct-cur', t('story.court_lost'))}
    <div class="wus-ct-meta">${th('story.court_meta', {decided: c.decided ?? '', kept: c.kept ?? '', deleted: c.deleted ?? '', overrides: c.overrides ?? ''})}</div>
    ${after.map(l => `<div class="wus-ct-meta">${l}</div>`).join('')}</div>`;
}

// Weekday names as the locale writes them, Monday = 0 (1 Jan 2024 was a Monday).
const _weekday = (d, weekday) => new Date(Date.UTC(2024, 0, 1 + d))
  .toLocaleDateString(loc(), {weekday, timeZone: 'UTC'});

/** The rhythm clock: 24 hour sectors, a ring per weekday (Monday inside),
 *  four levels by the quartiles of the active cells. */
export function clock(rows) {
  const cells = (rows || []).flat().filter(v => v > 0).sort((a, b) => a - b);
  if (cells.length < 10) return '';
  const q = p => cells[Math.min(cells.length - 1, Math.floor(p * cells.length))];
  const cuts = [q(0.25), q(0.5), q(0.75)];
  const lvl = v => !v ? 0 : v <= cuts[0] ? 1 : v <= cuts[1] ? 2 : v <= cuts[2] ? 3 : 4;
  const c = 120, r0 = 30, ring = 10;            // the hour marks sit inside the 240 box
  const pt = (r, a) => [c + r * Math.sin(a), c - r * Math.cos(a)].map(x => x.toFixed(1));
  const arcs = [];
  rows.forEach((row, d) => row.forEach((v, h) => {
    const a0 = h * Math.PI / 12 + 0.012, a1 = (h + 1) * Math.PI / 12 - 0.012;
    const ri = r0 + d * ring + 1, ro = r0 + (d + 1) * ring - 1;
    const [x1, y1] = pt(ro, a0), [x2, y2] = pt(ro, a1), [x3, y3] = pt(ri, a1), [x4, y4] = pt(ri, a0);
    arcs.push(`<path d="M${x1} ${y1}A${ro} ${ro} 0 0 1 ${x2} ${y2}L${x3} ${y3}A${ri} ${ri} 0 0 0 ${x4} ${y4}Z" class="wus-hm l${lvl(v)}"><title>${_s(_weekday(d, 'short'))} ${h}:00${v ? ` · ${_fmt(v)} h` : ''}</title></path>`);
  }));
  const ticks = [0, 6, 12, 18].map(h => {
    const [x, y] = pt(r0 + 7 * ring + 10, h * Math.PI / 12);
    return `<text x="${x}" y="${y}" class="wus-rd-lbl" text-anchor="middle" dominant-baseline="middle">${h}</text>`;
  }).join('');
  return `<svg class="wus-chart wus-clock" width="300" viewBox="0 0 240 240" role="img" aria-label="${th('story.clock_aria')}">${arcs.join('')}${ticks}</svg>`;
}

/** The taste river: the leading nanogenres' hours stacked month by month
 *  around a centre line, each a shade of the accent, named at its widest. */
export function river(byMonth) {
  const months = Object.keys(byMonth || {}).sort();
  const names = [...new Set(months.flatMap(m => Object.keys(byMonth[m])))];
  if (months.length < 3 || names.length < 2) return '';
  const totals = names.map(n => months.reduce((s, m) => s + (byMonth[m][n] || 0), 0));
  const order = names.map((n, i) => [n, totals[i]]).sort((a, b) => b[1] - a[1]).map(([n]) => n);
  const W = 300, H = 140, x = i => (i / (months.length - 1) * W).toFixed(1);
  const col = months.map(m => order.reduce((s, n) => s + (byMonth[m][n] || 0), 0));
  const scale = (H - 10) / Math.max(1, ...col);
  const layers = [], labels = [], placed = [];
  const base = col.map(t => H / 2 - t * scale / 2);
  const CHAR_W = 4.2;                            // the 8px label's width per character
  order.forEach((n, k) => {
    const top = base.slice(), bot = base.map((b, i) => b + (byMonth[months[i]][n] || 0) * scale);
    const up = top.map((y, i) => `${x(i)},${y.toFixed(1)}`).join(' L');
    const down = bot.map((y, i) => `${x(i)},${y.toFixed(1)}`).reverse().join(' L');
    layers.push(`<path d="M${up} L${down}Z" class="wus-rv s${Math.min(k, 4)}"><title>${_s(n)}</title></path>`);
    const widest = bot.map((y, i) => y - top[i]).reduce((b, w, i, a) => (w > a[b] ? i : b), 0);
    if (bot[widest] - top[widest] >= 12) {
      // inside the box, and never over a label already placed
      const w = n.length * CHAR_W, y = (top[widest] + bot[widest]) / 2;
      const left = Math.min(Math.max(+x(widest) - w / 2, 2), W - 2 - w);
      if (!placed.some(p => Math.abs(p.y - y) < 10 && left < p.right && left + w > p.left)) {
        placed.push({left, right: left + w, y});
        labels.push(`<text x="${left.toFixed(1)}" y="${y.toFixed(1)}" class="wus-rv-lbl" dominant-baseline="middle">${_s(n)}</text>`);
      }
    }
    bot.forEach((y, i) => { base[i] = y; });
  });
  const ends = `<text x="0" y="${H + 12}" class="wus-rd-lbl">${_s(months[0])}</text><text x="${W}" y="${H + 12}" class="wus-rd-lbl" text-anchor="end">${_s(months[months.length - 1])}</text>`;
  return `<svg class="wus-chart wus-river" width="460" viewBox="0 0 ${W} ${H + 16}" role="img" aria-label="${th('story.river_aria', {list: order.join(', ')})}">${layers.join('')}${labels.join('')}${ends}</svg>`;
}

/** You and the crowd: one title and its two places among the same titles -
 *  yours by hours, the community's by score (services/wrapup_sections
 *  .consensus "duel"). Replaced a scatter of every scored title, which hid
 *  the one the headline named among thirty anonymous dots (2026-11-08).
 *  The side the slide is about carries the amber number. */
export function duel(d, posters) {
  if (!d || !d.title) return null;
  const yours = d.kind === 'yours';
  const poster = (posters || {})[d.title];
  const side = (lead, label, rank, sub) => `<div class="wus-glass wus-duel-side${lead ? ' lead' : ''}">
      <span class="wus-duel-lbl">${label}</span><span class="wus-duel-n">#${rank}</span><span class="wus-duel-sub">${sub}</span></div>`;
  return {
    eyebrow: th(yours ? 'story.duel_yours' : 'story.duel_crowd'),
    share: t(yours ? 'story.share_mine' : 'story.share_theirs', {title: d.title}),
    html: `${poster ? _posterImg(poster, 120, d.media_type === 'music' ? 120 : 180, d.media_type === 'music') : ''}
      <h2 class="wus-h">${_s(d.title)}</h2>
      <div class="wus-duel">${side(yours, th('story.for_you'), d.your_rank, _s(_hours(d.hours)))}${side(!yours, th('story.community'), d.crowd_rank, th('story.of_ten', {x: _fmt(d.community)}))}</div>`,
    note: t('story.duel_note', {n: d.of}),
  };
}
// ── the slides ──────────────────────────────────────────────────────────────
function _posters(f, refs, story) {
  // no artwork, no frame: an empty "?" tile says nothing on a story slide
  const items = (refs || []).map(r => story?.refs?.[r]).filter(Boolean)
    .map(it => ({...it, url: it.poster || (f.posters || {})[it.title]})).filter(it => it.url).slice(0, 3);
  if (!items.length) return '';
  return `<div class="wus-posters">${items.map(it => _posterImg(it.url, 96,
    it.media_type === 'music' ? 96 : 144, it.media_type === 'music')).join('')}</div>`;
}

/** "As of 1 December" for a period still running (the year in December,
 *  the rolling 30 days): the data's last day, as Spotify and YouTube name
 *  their cutoff. A closed period is complete and says nothing. */
export function asOf(p) {
  if (!p || p.closed !== false || !p.end) return '';
  const d = _utc(p.end);
  if (Number.isNaN(d.getTime())) return '';
  return t('story.as_of', {date: d.toLocaleDateString(loc(), {day: 'numeric', month: 'long'})});
}

// "#1 of 48 series" and "first played in 2019" under the number one: a
// number means something next to how many it beat (Spotify's "of 2,917
// titles", Apple's "fan since"). The counts are the period's (facts extras).
const SPLIT_ORDER = ['music', 'anime', 'show', 'movie'];
/** The hours by medium under the opening number: "2,630 hours" alone was
 *  hard to read (owner, 2026-12-03). A bar per medium with its hours, the
 *  largest first; nothing for one medium only. */
export function _split(byType, total) {
  const rows = SPLIT_ORDER.filter(mt => (byType || {})[mt] > 0).map(mt => [mt, byType[mt]])
    .sort((a, b) => b[1] - a[1]);
  if (rows.length < 2 || !total) return '';
  return `<ul class="wus-split">${rows.map(([mt, h]) => `<li><span class="wus-split-n">${th(`story.split.${mt}`)}</span>
    <span class="wus-split-b"><i data-w="${Math.max(2, Math.round(100 * h / total))}"></i></span>
    <span class="wus-split-h">${_s(_hours(h))}</span></li>`).join('')}</ul>`;
}

function _rankLine(x, ex, period) {
  const c = ex.counts || {};
  const n = x.media_type === 'music' ? c.artists : x.media_type === 'movie' ? c.films : c.series || c.titles;
  const parts = [];
  if (n > 1) parts.push(t('story.rank_of', {n: n.toLocaleString(loc())}));
  const y = ex.since?.title === x.title ? ex.since.year : null;
  const start = _utc(period?.start || '').getFullYear();
  if (y && start && y < start) parts.push(t('story.since', {y}));
  return parts.length ? `<p class="wus-text wus-quiet">${_s(parts.join(' · '))}</p>` : '';
}

// Month by month (Apple's top artist per month, Spotify 2024's "phases"):
// each month's title of the month, and where one nanogenre held most of the
// month's hours, that month's phase. Only for a period of three months and
// more (facts of_the_month needs a title to own its month).
const PHASE_SHARE = 0.4;
function _months(f) {
  const rows = f.of_the_month || [];
  if (rows.length < 3) return null;
  const by = f.nanogenres?.by_month || {};
  const items = rows.slice(-12).map(r => {
    const g = by[r.month] || {};
    const total = Object.values(g).reduce((a, b) => a + b, 0);
    const [name, h] = Object.entries(g).sort((a, b) => b[1] - a[1])[0] || [];
    const month = new Date(Date.UTC(r.year, +String(r.month).slice(5) - 1, 1)).toLocaleDateString(loc(), {month: 'short', timeZone: 'UTC'});
    return {month, title: r.title, phase: name && total && h / total >= PHASE_SHARE ? name : null};
  });
  return {cls: 'months', share: items.map(i => `${i.month}: ${i.title}`).join(' · '),
    html: `<div class="wus-eyebrow">${th('story.months')}</div>
      <ul class="wus-glass wus-months">${items.map(i => `<li><span class="wus-months-m">${_s(i.month)}</span><span class="wus-months-t">${_s(i.title)}</span>${
        i.phase ? `<span class="wus-months-p">${th('story.phase', {name: i.phase})}</span>` : ''}</li>`).join('')}</ul>`};
}

// The year against the years before it (services/wrapup_years, in the facts'
// extras): each year's hours and number one; who stayed and what was new; who
// was always there and what burned out in three weeks. A pair is two cards
// side by side - a contrast is the point - and one alone where only one
// stands. Only a year's wrap-up has them.
function _vsCard(f, x, eyebrow, line) {
  const cover = _pos(f, x.title, x.media_type);
  return `<div class="wus-glass"><div class="wus-eyebrow">${eyebrow}</div>
    <div class="wus-vs">${cover ? _posterImg(cover, 66, x.media_type === 'music' ? 66 : 99, x.media_type === 'music') : ''}
      <div><div class="wus-vs-t">${_s(x.title)}</div><p class="wus-text wus-quiet">${_s(line)}</p></div></div></div>`;
}
/** A year's number ones in one line: of what was watched (the most hours of
 *  anime, series and film) and of what was heard - by hours alone an artist
 *  leads every year where music is most of the time. One medium: its number one. */
function _yearTops(r) {
  const tops = r.tops || {};
  const video = ['anime', 'show', 'movie'].map(mt => tops[mt]).filter(Boolean).sort((a, b) => b.hours - a.hours)[0];
  const names = [video?.title, tops.music?.title].filter(Boolean);
  return names.length ? names.join(' · ') : (r.top?.title || '');
}
/** One or two cards side by side as a slide (a contrast, or one fact alone);
 *  null without a card. ``cards``: [{x: {title, media_type}, head, line}]. */
function _vsSlide(f, cards, cls) {
  cards = cards.filter(Boolean);
  if (!cards.length) return null;
  return {cls: `pair ${cls}`, title: cards[0].x.title, mt: cards[0].x.media_type,
    art: _pos(f, cards[0].x.title, cards[0].x.media_type),
    share: cards.map(c => `${c.head}: ${c.x.title}`).join(' · '),
    html: cards.map(c => _vsCard(f, c.x, _s(c.head), c.line)).join('')};
}
// How two artists were listened to (facts music.depth): three songs over and
// over against far into the catalogue. One alone where only one stands.
function _depthSlide(f) {
  const d = f.music?.depth || {};
  const art = a => ({title: a.artist, media_type: 'music'});
  return _vsSlide(f, [
    d.loop && {x: art(d.loop), head: t('story.loop'), line: t('story.loop_line', {p: _pct(d.loop.loop_share), n: d.loop.listens})},
    d.deep && {x: art(d.deep), head: t('story.deep'), line: t('story.deep_line', {n: d.deep.songs})}], 'depth');
}
// Back after a year or more (facts comebacks: one per medium, what was
// watched first). Two at most: a slide, not a list.
function _comebackSlide(f) {
  const gap = days => (days >= 730 ? t('story.gap_years', {n: Math.floor(days / 365)}) : t('story.gap_year'));
  return _vsSlide(f, (f.comebacks || []).filter(c => c.media_type).slice(0, 2).map(c => (
    {x: {title: c.title, media_type: c.media_type}, head: t('story.comeback'), line: gap(c.gap_days)})), 'comeback');
}
function _yearSlides(f) {
  const y = f.extras?.years || {}, out = [];
  const rows = (y.by_year || []).slice(-6);
  if (rows.length >= 2) {
    const max = Math.max(...rows.map(r => r.hours)) || 1, now = rows[rows.length - 1];
    out.push({cls: 'years', title: now.top?.title, mt: now.top?.media_type, art: _pos(f, now.top?.title, now.top?.media_type),
      share: rows.map(r => `${r.year}: ${_yearTops(r)}`).join(' · '),
      html: `<div class="wus-eyebrow">${th('story.years')}</div>
        <ol class="wus-glass wus-years" aria-label="${th('story.years_aria')}">${rows.map(r => `<li class="${r === now ? 'is-now' : ''}">
          <span class="wus-years-y">${_s(r.year)}</span>
          <span class="wus-split-b"><i data-w="${Math.max(2, Math.round(100 * r.hours / max))}"></i></span>
          <span class="wus-years-h">${_s(_hours(r.hours))}</span>
          <span class="wus-years-t">${_s(_yearTops(r))}</span></li>`).join('')}</ol>`});
  }
  const pair = (a, b, cls) => {
    const cards = [a, b].filter(Boolean);
    if (!cards.length) return;
    out.push({cls: `pair ${cls}`, title: cards[0].x.title, mt: cards[0].x.media_type, art: _pos(f, cards[0].x.title, cards[0].x.media_type),
      share: cards.map(c => `${c.head}: ${c.x.title}`).join(' · '),
      html: cards.map(c => _vsCard(f, c.x, _s(c.head), c.line)).join('')});
  };
  pair(y.staying && {x: y.staying, head: t('story.stayed'), line: t('story.stayed_line', {y: y.staying.since})},
    y.newcomer && {x: y.newcomer, head: t('story.new_year'),
      line: t(`story.new_line.${y.newcomer.media_type}`, {n: y.newcomer.rank})}, 'stayed');
  pair(y.loyal && {x: y.loyal, head: t(y.loyal.months / Math.max(1, y.loyal.of_months) >= 0.8 ? 'story.loyal' : 'story.returning'), line: t('story.loyal_line', {n: y.loyal.months, of: y.loyal.of_months})},
    y.obsession && {x: y.obsession, head: t('story.obsession'),
      line: t('story.obsession_line', {p: _pct(y.obsession.share), hours: _hours(y.obsession.hours)})}, 'loyal');
  return out;
}

/** The parts of the day as points in a field: up is louder, right is more
 *  dynamic (services/wrapup_sonic "by_daypart"). The field spans the points'
 *  own range, so a difference of two decibels is seen; '' under two points. */
export function soundField(parts) {
  const pts = ['morning', 'afternoon', 'evening', 'night'].filter(p => parts?.[p]?.loudness != null && parts[p].lra != null)
    .map(p => ({p, x: parts[p].lra, y: parts[p].loudness}));
  if (pts.length < 2) return '';
  const W = 240, H = 170, L = 26, R = 214, T = 22, B = 148;
  const span = k => { const v = pts.map(o => o[k]), lo = Math.min(...v), hi = Math.max(...v); return [lo, Math.max(hi - lo, 0.5)]; };
  const [x0, xs] = span('x'), [y0, ys] = span('y');
  const dots = pts.map(o => {
    const cx = (L + 22 + (o.x - x0) / xs * (R - L - 44)).toFixed(1), cy = (B - 22 - (o.y - y0) / ys * (B - T - 44)).toFixed(1);
    return `<circle class="wus-snd-dot" cx="${cx}" cy="${cy}" r="6"><title>${_s(t(`story.daypart.${o.p}`))} · ${_fmt(o.y)} LUFS · ${_fmt(o.x)} LU</title></circle>
      <text class="wus-snd-name" x="${cx}" y="${(+cy - 10).toFixed(1)}" text-anchor="middle">${th(`story.daypart.${o.p}`)}</text>`;
  }).join('');
  return `<svg class="wus-chart wus-snd" width="420" viewBox="0 0 ${W} ${H}" role="img" aria-label="${th('story.sound_aria')}">
    <line class="wus-snd-axis" x1="${L}" y1="${B}" x2="${R}" y2="${B}"/><line class="wus-snd-axis" x1="${L}" y1="${T}" x2="${L}" y2="${B}"/>
    <text class="wus-snd-end" x="${L}" y="${T - 8}">${th('story.sound_loud')}</text><text class="wus-snd-end" x="${L}" y="${B + 14}">${th('story.sound_quiet')} · ${th('story.sound_tight')}</text>
    <text class="wus-snd-end" x="${R}" y="${B + 14}" text-anchor="end">${th('story.sound_wide')}</text>${dots}</svg>`;
}
// What the music sounded like (facts extras "sound"): the field of the day,
// the loudest and the most dynamic of the most played songs, and the music's
// year next to the year of what was watched. Each says how much of the music
// time it was measured on - the values are collected night by night.
function _soundSlides(f) {
  const s = f.extras?.sound || {}, out = [];
  // the field only where the day moves: four points on one spot say nothing
  const moves = (s.spread?.db ?? 9) >= 1 || (s.spread?.lu ?? 9) >= 1;
  const field = moves ? soundField(s.by_daypart) : '';
  if (s.character) {
    const lines = [s.loudest && t('story.sound_loudest', {track: s.loudest.track, artist: s.loudest.artist || ''}),
      s.widest && t('story.sound_widest', {track: s.widest.track, artist: s.widest.artist || ''})].filter(Boolean);
    out.push({cls: 'sound', title: s.loudest?.artist, mt: 'music', art: _pos(f, s.loudest?.artist, 'music'),
      share: lines[0] || t('story.sound'),
      html: `<div class="wus-eyebrow">${th('story.sound')}</div>
        <h2 class="wus-h">${th(`story.sound_char.${s.character}`)}</h2>${field}
        ${!field && s.by_daypart ? `<p class="wus-text">${th('story.sound_same')}</p>` : ''}
        ${lines.map(l => `<p class="wus-text">${_s(l)}</p>`).join('')}
        <p class="wus-text wus-quiet">${th('story.sound_cover', {p: _pct(s.coverage)})}</p>`});
  }
  if (s.year) {
    const video = f.eras?.viewing_age_year;
    out.push({cls: 'music-age', share: `${t('story.music_age')}: ${s.year}`,
      html: `<div class="wus-eyebrow">${th('story.music_age')}</div>
        <div class="wus-big"><span class="wus-n">${_s(s.year)}</span></div>
        <p class="wus-text">${th('story.music_age_line', {y: s.year})}</p>
        ${video ? `<p class="wus-text">${th('story.music_age_video', {y: video})}</p>` : ''}
        <p class="wus-text wus-quiet">${th('story.sound_cover', {p: _pct(s.year_coverage)})}</p>`});
  }
  return out;
}

function build(d) {
  const f = d.facts || {}, s = d.story || null, tp = f.tempo || {}, out = [], ex = f.extras || {};
  const label = periodLabel(f.period), period = _s(label), cutoff = asOf(f.period);
  if (tp.hours) {
    const days = tp.hours / 24;
    out.push({cls: 'open', share: `${_hours(tp.hours)} — ${label}`,
      html: `<div class="wus-eyebrow">${period}${cutoff ? ` · ${_s(cutoff)}` : ''}</div><div class="wus-big"><span class="wus-n" data-count="${Math.round(tp.hours)}">${Math.round(tp.hours).toLocaleString(loc())}</span><span class="wus-unit">${th('story.hours_unit', {n: Math.round(tp.hours)})}</span></div>
        <p class="wus-text">${days >= 1 ? `${th('story.full_days', {n: days, x: _fmt(days)})} ` : ''}${th('story.plays_on_days', {plays: tp.plays ?? '', days: tp.active_days ?? ''})}</p>
        ${_split(tp.by_type, tp.hours)}
        ${ex.member_since && String(f.period?.key || '').startsWith('year:') && ex.member_since < +String(f.period.key).slice(5)
          ? `<p class="wus-text wus-quiet">${th('story.member_since', {y: ex.member_since})}</p>` : ''}`});
  }
  const top = f.top || [];
  if (top.length >= 3) {
    const opts = top.slice(0, 4).map((x, i) => ({x, i})).sort((a, b) => (a.x.title > b.x.title ? 1 : -1));
    out.push({cls: 'quiz', hold: true,
      html: `<div class="wus-eyebrow">${th('story.quiz_eyebrow')}</div><h2 class="wus-h">${th('story.quiz_head')}</h2>
        <div class="wus-quiz">${opts.map(o => `<button type="button" class="wus-opt" ${act('answerWrapupStory', o.i)}>${_s(o.x.title)}</button>`).join('')}</div>
        <p class="wus-text wus-quiz-out" aria-live="polite"></p>`});
  }
  if (top.length) {
    const x = top[0];
    out.push({cls: 'reveal', share: `${x.title}: ${_hours(x.hours)}`, art: _pos(f, x.title, x.media_type), title: x.title, mt: x.media_type,
      html: `<div class="wus-eyebrow">${th('story.number_one')}</div>${_pos(f, x.title, x.media_type) ? _posterImg(_pos(f, x.title, x.media_type), 240, x.media_type === 'music' ? 240 : 360, x.media_type === 'music') : ''}
        <h2 class="wus-h">${_s(x.title)}</h2><div class="wus-big"><span class="wus-n" data-count="${Math.round(x.hours)}">${Math.round(x.hours)}</span><span class="wus-unit">${th('story.hours_unit', {n: Math.round(x.hours)})}</span></div>
        ${_rankLine(x, ex, f.period)}`});
  }
  // Spotify's block: the number one, then the five it led (Top Songs, Top Artists).
  if (top.length >= 3) {
    out.push({cls: 'top5', share: top.slice(0, 5).map((x, i) => `${i + 1}. ${x.title}`).join(' · '),
      ..._spotOf(top.slice(0, 5)), spotMt: top.slice(0, 5).map(x => x.media_type),
      html: `<div class="wus-eyebrow">${period}</div><h2 class="wus-h">${th('story.top5')}</h2>
        <ol class="wus-top5">${top.slice(0, 5).map((x, i) => `<li data-spot="${i}" class="${x.media_type === 'music' ? 'is-music' : ''}"><span class="wus-top5-n">${i + 1}</span>
          ${_pos(f, x.title, x.media_type) ? _posterImg(_pos(f, x.title, x.media_type), 160, x.media_type === 'music' ? 160 : 240, x.media_type === 'music') : '<span class="wus-top5-ph"></span>'}
          <span class="wus-top5-t">${_s(x.title)}</span><span class="wus-top5-h">${_s(_hours(x.hours))}</span></li>`).join('')}</ol>`});
  }
  // Each medium's number one, with its next four (Spotify's "top artists"):
  // the overall top five of a music year held no anime, so an anime's
  // opening and characters never had a slide (owner, 2026-12-02).
  // A medium's slide is about what the top five did not show: the walk (its
  // picture, colour and music, row by row) takes only the titles new to the
  // story, and a medium whose five were all on the top five has no slide -
  // five list slides in a row repeated the same titles for minutes (audit
  // 2026-12-03). Media are compared by place and share, never by hours: an
  // artist's hours and a film's are not the same measure.
  const tops = ex.top_by_type || {};
  const shown = new Set(top.length >= 3 ? top.slice(0, 5).map(x => `${x.media_type}:${x.title}`) : []);
  if (top.length) shown.add(`${top[0].media_type}:${top[0].title}`);      // the reveal
  for (const mt of MEDIUM_ORDER) {
    const list = tops[mt] || [];
    const fresh = list.map((x, row) => ({x, row})).filter(o => !shown.has(`${mt}:${o.x.title}`));
    if (!list.length || !fresh.length) continue;
    const one = list[0], poster = _pos(f, one.title, mt), lead = fresh[0].x;
    const of = (tp.by_type || {})[mt];
    const place = [of > 0 ? t(`story.medium_share.${mt}`, {p: Math.max(1, _pct(one.hours / of))}) : '',
      one.overall > 1 ? t('story.rank_overall', {n: one.overall}) : ''].filter(Boolean).join(' · ');
    out.push({cls: 'medium', title: lead.title, mt, art: _pos(f, lead.title, mt), ..._spotOf(fresh.map(o => o.x)),
      spotRows: fresh.map(o => o.row), spotMt: mt,
      share: `${t(`story.medium_one.${mt}`)}: ${one.title}`,
      html: `<div class="wus-eyebrow">${th(`story.medium_one.${mt}`)}</div>
        <ol class="wus-mlist">
          <li data-spot="0" class="wus-mlist-one">${poster ? _posterImg(poster, 240, mt === 'music' ? 240 : 360, mt === 'music') : ''}
            <h2 class="wus-h">${_s(one.title)}</h2>
            <div class="wus-big"><span class="wus-n" data-count="${Math.round(one.hours)}">${Math.round(one.hours)}</span><span class="wus-unit">${th('story.hours_unit', {n: Math.round(one.hours)})}</span></div>
            ${place ? `<p class="wus-text wus-quiet">${_s(place)}</p>` : ''}</li>
          ${list.slice(1).map((x, i) => `<li data-spot="${i + 1}"><span class="wus-top5-n">${i + 2}</span>
            ${_pos(f, x.title, mt) ? _posterImg(_pos(f, x.title, mt), 66, mt === 'music' ? 66 : 99, mt === 'music') : '<span class="wus-top5-ph"></span>'}
            <span class="wus-top5-t">${_s(x.title)}</span><span class="wus-top5-h">${_s(_hours(x.hours))}</span></li>`).join('')}
        </ol>`});
  }
  const al = ex.top_album;
  if (al?.album) {
    out.push({cls: 'album', share: `${al.album} — ${al.artist || ''}`, title: al.artist, mt: 'music', art: _pos(f, al.artist, 'music'),
      html: `<div class="wus-eyebrow">${th('story.top_album')}</div><h2 class="wus-h">${_s(al.album)}</h2>
        ${al.artist ? `<p class="wus-text">${_s(al.artist)}</p>` : ''}
        <div class="wus-big"><span class="wus-n" data-count="${al.plays}">${al.plays}</span><span class="wus-unit">${th('story.plays_unit', {n: al.plays})}</span></div>
        ${ex.counts?.albums > 1 ? `<p class="wus-text wus-quiet">${th('story.of_albums', {n: ex.counts.albums})}</p>` : ''}`});
  }
  const months = _months(f);
  if (months) out.push(months);
  for (const sl of _yearSlides(f)) out.push(sl);
  for (const sl of _soundSlides(f)) out.push(sl);
  for (const sl of [_depthSlide(f), _comebackSlide(f)]) if (sl) out.push(sl);
  if (tp.by_day_h && Object.keys(tp.by_day_h).length >= 5) {
    const bd = tp.biggest_day || {};
    out.push({cls: 'rhythm', share: t('story.rhythm_share', {n: tp.active_days, run: tp.longest_streak_days}),
      html: `<div class="wus-eyebrow">${th('story.rhythm')}</div><h2 class="wus-h">${th('story.days_on', {n: tp.active_days})}</h2>
        ${heatmap(tp.by_day_h, f.period.start, f.period.end, {first: f.period.first_day, last: f.period.last_day})}
        <p class="wus-text">${th('story.longest_run', {n: tp.longest_streak_days})}${bd.date ? ` ${th('story.biggest_day', {date: bd.date, hours: _hours(bd.hours)})}` : ''}</p>`});
  }
  const clockSvg = clock(tp.clock_h);
  if (clockSvg) {
    const moods = f.music?.moods?.by_daypart || {};
    const parts = ['morning', 'afternoon', 'evening', 'night'].filter(p => moods[p]);
    const kinds = new Set(parts.map(p => moods[p].mood));
    // "morning: Aggressive · afternoon: Aggressive · ..." said one thing four
    // times (owner, 2026-12-03): one mood is one line, a change a small table.
    const moodLine = !parts.length ? ''
      : kinds.size === 1 ? th('story.moods_same', {mood: [...kinds][0]})
        : `${th('story.moods')}<dl class="wus-moods">${parts.map(p =>
          `<dt>${th(`story.daypart.${p}`)}</dt><dd>${_s(moods[p].mood)}</dd>`).join('')}</dl>`;
    const day = _weekday(((tp.peak_weekday ?? 1) + 6) % 7, 'long');
    const head = t('story.clock_head', {h: tp.peak_hour ?? '', day});
    out.push({cls: 'clock', share: head,
      html: `<div class="wus-eyebrow">${th('story.clock')}</div><h2 class="wus-h">${_s(head)}</h2>
        ${clockSvg}${moodLine ? `<div class="wus-text">${moodLine}</div>` : ''}`});
  }
  // A slide's share line: the curator's headline, or - told from the cards
  // alone - the claim. Never one that names what the household named itself
  // (a device: ``private``), and never a story's body text, which can.
  const written = !!s?.slides?.length;
  const slides = written ? s.slides
    : (d.insights || []).slice(0, 5).map(c => ({id: c.id, beat: c.slide, headline: '', text: c.claim, item_refs: [],
      private: !!c.private}));
  for (const sl of slides) {
    let visual = '';
    if (sl.beat === 'court') visual = court(f.court, f.curatarr?.graveyard);
    else if (sl.beat === 'decades') visual = decades(f.eras);
    else if (sl.beat === 'balance' && f.velocity) visual = balance(f.velocity);
    const ref = (sl.item_refs || []).map(r => s?.refs?.[r]).find(Boolean);
    out.push({cls: `beat beat-${esc(sl.beat || '')}`, share: sl.private ? '' : (sl.headline || (written ? '' : sl.text)),
      art: ref && (ref.poster || _pos(f, ref.title, ref.media_type)), title: ref?.title, mt: ref?.media_type,
      html: `${sl.headline ? `<h2 class="wus-h">${_s(sl.headline)}</h2>` : ''}${_posters(f, sl.item_refs, s)}${visual}
        <p class="wus-text">${_s(sl.text)}</p>`});
  }
  const ng = f.nanogenres || {};
  const riverSvg = river(ng.by_month);
  if (riverSvg) {
    const lead = (ng.top || [])[0];
    // New to you came in one by one over the slide, not as a list in one
    // breath (owner, 2026-12-03): each NEW_STEP_MS, the slide as long as it.
    const fresh = (ng.new_to_you || []).slice(0, 6);
    const html = `<div class="wus-eyebrow">${th('story.river')}</div>${lead ? `<h2 class="wus-h">${th('story.led', {name: lead.name})}</h2>` : ''}
        ${riverSvg}${fresh.length ? `<div class="wus-new"><div class="wus-eyebrow">${th('story.new_to_you_head')}</div>
        <ul class="wus-new-l">${fresh.map((x, k) => `<li data-i="${k}">${_s(x)}</li>`).join('')}</ul></div>` : ''}`;
    out.push({cls: 'river', share: lead ? `${lead.name}: ${_hours(lead.hours)}` : t('story.river'), html,
      dwell: Math.max(dwellMs(html), NEW_FIRST_MS + fresh.length * NEW_STEP_MS + 2500)});
  }
  const du = duel(f.consensus?.duel, f.posters);
  if (du) {
    const more = (f.consensus.yours_alone || []).filter(x => x !== f.consensus.duel.title);
    const also = f.consensus.duel.kind === 'yours' && more.length ? ` ${th('story.also_yours', {list: more.join(', ')})}` : '';
    out.push({cls: 'consensus', share: du.share, art: _pos(f, f.consensus.duel.title, f.consensus.duel.media_type), title: f.consensus.duel.title, mt: f.consensus.duel.media_type,
      html: `<div class="wus-eyebrow">${du.eyebrow}</div>${du.html}<p class="wus-text wus-duel-note">${_s(du.note)}${also}</p>`});
  }
  const rt = s?.roast_and_toast;
  if (rt?.roast && rt?.toast) {
    // no share line: the toast is the story's body text, which may quote the
    // member's own words or name what the household named (the rule above)
    out.push({cls: 'pair', pal: 'amber', share: '',
      html: `<div class="wus-glass wus-roast"><div class="wus-eyebrow">${th('story.roast')}</div><p class="wus-text">${_s(rt.roast)}</p></div>
        <div class="wus-glass wus-toast"><div class="wus-eyebrow">${th('story.toast')}</div><p class="wus-text">${_s(rt.toast)}</p></div>`});
  }
  const title = s?.archetype_title;
  if (title) {
    out.push({cls: 'identity', share: `${title}${s.share_line && s.share_line !== title ? ` — ${s.share_line}` : ''}`,
      art: top[0] && (f.posters || {})[top[0].title],
      html: `<div class="wus-eyebrow">${period} · ${th('story.who_you_were')}</div>${radar(f, d.household?.radar_median)}
        <h2 class="wus-arch">${_s(title)}</h2>${s.archetype_subhead ? `<p class="wus-text">${_s(s.archetype_subhead)}</p>` : ''}`});
  }
  // The anime season: started, finished, dropped (wrapup_facts._anime_season).
  const as = f.anime_season;
  if (as && (as.started?.length || as.finished?.length)) {
    const started = t('story.season_started', {n: as.started?.length || 0}), finished = t('story.season_finished', {n: as.finished?.length || 0});
    out.push({cls: 'anime-season', share: `${label}: ${started}, ${finished}`,
      html: `<div class="wus-eyebrow">${period}</div>
        <h2 class="wus-h">${_s(started)} · ${_s(finished)}${as.dropped?.length ? ` · ${th('story.season_dropped', {n: as.dropped.length})}` : ''}</h2>
        ${as.finished?.length ? `<p class="wus-text">${th('story.season_finished_list', {list: as.finished.slice(0, 4).map(x => x.title).join(', ')})}</p>` : ''}
        ${as.dropped?.length ? `<p class="wus-text">${th('story.season_left_list', {list: as.dropped.slice(0, 3).map(x => x.title).join(', ')})}</p>` : ''}`});
  }
  // Milestones reached in this period (services/milestones), one slide.
  const ms = d.milestones?.period || [];
  if (ms.length) {
    const lead = ms[ms.length - 1];
    const cap = x => String(x || '').replace(/^./, c => c.toUpperCase());
    // One line of small grey text per milestone could not be read (owner,
    // 2026-12-04): each is a badge - its number as a medal, what it was, and
    // who was playing when it fell, with their picture where the page has one.
    const badge = x => {
      const who = _names(x.title), pic = x.title && _pos(f, x.title);
      return `<li class="wus-glass wus-badge"><span class="wus-medal" aria-hidden="true">${_s(_compact(x.value))}</span>
        <span class="wus-badge-b"><span class="wus-badge-t">${_s(cap(x.phrase))}</span>${who ? `<span class="wus-badge-w">${_s(who)}</span>` : ''}</span>
        ${pic ? _posterImg(pic, 44, 44, true) : ''}</li>`;
    };
    out.push({cls: 'milestone', share: `${cap(lead.phrase)}${lead.title ? `: ${_names(lead.title)}` : ''}`,
      html: `<div class="wus-eyebrow">${th('story.milestones', {n: ms.length})}</div>
        <h2 class="wus-h">${_s(cap(lead.phrase))}</h2>${lead.title ? `<p class="wus-text">${_s(_names(lead.title))}</p>` : ''}
        ${ms.length > 1 ? `<ul class="wus-badges">${ms.slice(0, -1).reverse().slice(0, 6).map(badge).join('')}</ul>` : ''}`});
  }
  const hook = s?.look_ahead_hook;
  const pick = hook?.item_ref && s?.refs?.[hook.item_ref];
  out.push({cls: 'end', hold: true, art: pick && (pick.poster || (f.posters || {})[pick.title]), title: pick?.title,
    html: `${pick && (pick.poster || (f.posters || {})[pick.title]) ? _posterImg(pick.poster || (f.posters || {})[pick.title], 96, 144, pick.media_type === 'music') : ''}
      ${hook?.challenge ? `<div class="wus-eyebrow">${th('story.next_up')}</div><p class="wus-text">${_s(hook.challenge)}</p>` : ''}
      ${s?.share_line ? `<p class="wus-share">${th('story.quoted', {text: s.share_line})}</p>` : ''}
      <div class="wus-actions"><button type="button" class="btn btn-primary" ${act('shareWrapup')}>${th('story.share')}</button>
        <button type="button" class="btn btn-secondary" ${act('storyWrapupPlaylist')}>${th('story.playlist')}</button>
        ${s ? `<button type="button" class="btn btn-secondary" ${act('storyWrapupAsk')}>${th('wrapup.ask')}</button>` : ''}
        <button type="button" class="btn btn-ghost" ${act('closeWrapupStory')}>${th('story.explore')}</button></div>`});
  return out;
}

// ── playing it ──────────────────────────────────────────────────────────────
// A slide replaces the last one at once, in its own colours, and only its
// content moves in: two slides seen at the same time read as a glitch
// (owner, 2026-12-02 - the circle reveal and the fade showed both).

// A list slide walks its rows like Spotify's top songs: the first one long
// enough for its opening or trailer, each next one with its own picture,
// colour and music.
// 6.5 s and 3 s let a theme barely start and a picture barely build
// (owner, 2026-12-03): the first long enough for an opening's first bars,
// each next one long enough to see its picture and hear its music arrive.
const SPOT_FIRST_MS = 9000, SPOT_MS = 4500;
const NEW_FIRST_MS = 1500, NEW_STEP_MS = 2200;      // the river's "new to you", one by one
const MEDIUM_ORDER = ['anime', 'show', 'movie', 'music'];
/** The spotlight of a list slide: its titles and the time it needs. */
function _spotOf(items) {
  const spot = items.map(x => x.title).filter(Boolean);
  return spot.length > 1 ? {spot, dwell: SPOT_FIRST_MS + (spot.length - 1) * SPOT_MS + 1500} : {};
}
// A speaker; .is-off on the button strikes it through (CSS).
const SPEAKER = '<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">'
  + '<path d="M11 5 6 9H3v6h3l5 4z"/><path class="wus-sound-on" d="M15.5 8.5a5 5 0 0 1 0 7M18.5 5.5a9 9 0 0 1 0 13"/>'
  + '<path class="wus-sound-x" d="m16 9 5 6m0-6-5 6"/></svg>';
const _current = () => st.el?.querySelector('.wus-slides')?.lastElementChild || null;

function _show(dir) {
  const el = st.el;
  if (!el) return;
  clearTimeout(st.timer);
  st.left = null;
  const sl = st.slides[st.i];
  if (sl.cls !== 'quiz') st.quizDone = true;      // back on the quiz later: it waits for a tap
  const dwell = sl.dwell || dwellMs(sl.html);
  const bars = el.querySelector('.wus-bars');
  _vars(bars, {'--dwell': `${dwell}ms`});
  bars.innerHTML = st.slides.map((_, k) => `<i class="wus-seg${k < st.i ? ' is-done'
    : k === st.i ? ` is-on${sl.hold || REDUCED.matches ? ' is-hold' : ''}` : ''}"></i>`).join('');
  const host = el.querySelector('.wus-slides');
  const slide = document.createElement('section');
  slide.className = `wus-slide wus-pal-${sl.pal || st.i % 6}`;
  slide.innerHTML = `<div class="wus-deco" aria-hidden="true">${_deco(sl, periodLabel(st.data?.facts?.period))}</div>
    <div class="wus-stage wus-s-${sl.cls}${REDUCED.matches ? '' : ' is-in'}">${sl.html}</div>`;
  slide.querySelectorAll('.wus-ring, .wus-dot').forEach((n, k) => _vars(n, {'--i': k}));
  if (!REDUCED.matches) slide.querySelectorAll('.wus-h, .wus-arch').forEach(splitWords);
  _paint(slide, sl.art);
  // a stagger and a bar's width, set the sanctioned way (_vars)
  slide.querySelectorAll('.wus-new-l li[data-i]').forEach(li => _vars(li, {'--i': li.dataset.i}));
  slide.querySelectorAll('.wus-split-b i[data-w]').forEach(b => _vars(b, {'--w': `${b.dataset.w}%`}));
  host.querySelectorAll('video').forEach(_dropVideo);       // a detached video can play, and load, on
  _freshPlan();
  host.replaceChildren(slide);
  el.querySelector('.wus-share-btn')?.toggleAttribute('hidden', !sl.share);
  slide.querySelectorAll('.wus-n[data-count]').forEach(n => { n.textContent = '0'; countTo(n, +n.dataset.count, 900); });
  if (st.answered != null && sl.cls === 'quiz') _quizResult();
  if (!sl.hold && !REDUCED.matches) _arm(dwell);
  if (dir) whoosh();
  clearTimeout(st.spotTimer);
  st.spotK = -1;
  if (sl.spot && !REDUCED.matches) _spot(0);
  else {
    if (sl.art && !sl.title) _live(slide.querySelector('.wus-deco'), slide, sl.art);
    quietMusic(_backdrop(slide, sl));
    _music();
  }
  // what comes next, loading while this slide is read - after this slide
  // took its own video (the one loaded ahead of it)
  const next = st.slides[st.i + 1];
  if (next?.title) {
    const first = next.spot?.[0] || next.title;
    _preload(first);
    _prepVideo(first, _mtOf(next, first));
    if (!sl.spot || REDUCED.matches) _prepMusic(next, st.i + 1, next.spot ? first : null);
  }
}

// A beat in the music (wrapup_sound.onBeat): the slide's rings, dots, cover
// and big number give a short pulse - the class is taken off and put back so
// the CSS animation starts again. Not while held.
function _beat() {
  const fr = st.el?.querySelector('.wus-frame');
  if (!fr || st.paused) return;
  fr.classList.remove('is-beat');
  void fr.offsetWidth;            // restart the pulse
  fr.classList.add('is-beat');
}

// The plan's links are signed for two hours (services/wrapup_sound). A story
// left open longer - a paused tab over lunch - asks for a new plan before its
// next slide, so the music and the openings do not go silent on a 404.
const PLAN_MAX_AGE_MS = 90 * 60 * 1000;
function _freshPlan() {
  const f = st.data?.facts, data = st.data;
  if (!st.plan || !st.planAt || Date.now() - st.planAt < PLAN_MAX_AGE_MS || !f?.scope || !f.period?.key) return;
  st.planAt = Date.now();                       // one request, not one per slide
  loadSoundPlan(f.scope, f.period.key).then(plan => {
    if (st.data === data && st.el && plan) st.plan = plan;
  });
}

// One step of a list slide's spotlight (_spotOf): the row lights up, and the
// slide takes that title's picture, colour and music.
function _spot(k) {
  const sl = st.slides[st.i], slide = _current();
  if (!sl?.spot || !slide || k >= sl.spot.length) return;
  st.spotK = k;
  // the row of this step: a medium's slide walks only the titles the story
  // has not shown yet (spotRows), the top five every row
  const row = sl.spotRows ? sl.spotRows[k] : k;
  slide.querySelectorAll('[data-spot]').forEach(li => li.classList.toggle('is-lit', +li.dataset.spot === row));
  slide.classList.add('is-spot');
  const title = sl.spot[k];
  const poster = _pos(st.data?.facts, title, Array.isArray(sl.spotMt) ? sl.spotMt[k] : sl.spotMt);
  _paint(slide, poster || _fanart(title, _mtOf(sl, title)).bg);
  quietMusic(_backdrop(slide, sl, title, {video: k === 0}));
  _music(title);
  if (k + 1 < sl.spot.length) { _preload(sl.spot[k + 1]); _prepMusic(sl, st.i, sl.spot[k + 1]); }
  else {
    // the walk's last row: the next slide's song
    const next = st.slides[st.i + 1];
    if (next) _prepMusic(next, st.i + 1, next.spot ? next.spot[0] : null);
  }
  clearTimeout(st.spotTimer);
  if (k + 1 < sl.spot.length && !st.paused) st.spotTimer = setTimeout(() => _spot(k + 1), k === 0 ? SPOT_FIRST_MS : SPOT_MS);
}

// A title's pictures, fetched before its turn: they arrived while the
// spotlight was already on the next one (owner, 2026-12-03).
const _preloaded = new Set();
const _vids = new Map();          // title -> its video, loading before its slide
/** The opening or trailer of the title that comes next, loading while the
 *  slide before it is read: it began to load when its slide was already up,
 *  and hung on its first seconds (owner, 2026-12-04). One ahead at a time. */
function _prepVideo(title, mt) {
  const src = mt !== 'music' && (st.plan?.openings?.[title] || st.plan?.trailers?.[title]);
  if (!src || REDUCED.matches || _vids.has(title)) return;
  _dropPrepared();
  const v = document.createElement('video');
  v.preload = 'auto'; v.muted = true; v.playsInline = true; v.loop = true;
  v.src = `${src.url}#t=${Math.max(0, +src.start || 0)}`;
  _vids.set(title, v);
}
function _dropPrepared() {
  for (const v of _vids.values()) _dropVideo(v);
  _vids.clear();
}
/** The song the title that comes next will play, loaded on a free deck a
 *  moment after this slide's own music has changed over. */
function _prepMusic(sl, i, title) {
  clearTimeout(st.prepTimer);
  st.prepTimer = setTimeout(() => {
    if (!st.el || !st.plan || !sl) return;
    const m = musicFor(title ? {...sl, title, mt: _mtOf(sl, title)} : sl, i, st.plan, st.playing);
    if (m && m.url !== st.playing?.url) prepSound(m);
  }, 1500);
}
function _preload(title) {
  const fa = _fanart(title, _mtOf(st.slides[st.i], title) || _mtOf(st.slides[st.i + 1], title));
  const urls = [fa.bg, fa.logo, ...(fa.cutouts || []).slice(0, 3), ...(st.plan?.art?.[title] || []).slice(0, 5),
    (st.data?.facts?.posters || {})[title]].filter(Boolean);
  for (const u of urls) {
    if (_preloaded.has(u)) continue;
    _preloaded.add(u);
    const img = new Image();
    img.decoding = 'async';
    img.src = proxyImg(u);
  }
}

// What moves behind a slide about a title (services/wrapup_openings,
// wrapup_sound): an anime's opening, full-bleed WITH its sound - the music
// steps aside; a film's trailer, with its sound too; otherwise the
// title's characters as AniList draws them, or its scenes, as a collage of
// five tilted cards, over its fanart (a wide background: Sonarr/Radarr, an
// artist's from fanart.tv). Never a cast photo. Returns whether a video
// carries the sound (the music steps aside).
/** The medium of a title on a slide: its row's in a walk, else the slide's. */
function _mtOf(sl, title) {
  const k = sl?.spot && sl.spotMt ? sl.spot.indexOf(title) : -1;
  if (k >= 0) return Array.isArray(sl.spotMt) ? sl.spotMt[k] : sl.spotMt;
  return sl?.title === title ? sl.mt : undefined;
}
/** A title's wide picture and logo from the plan: an artist's by the
 *  artist (``fanart_music``) - a series of the same name has its own. */
const _fanart = (title, mt) => (mt === 'music' && st.plan?.fanart_music?.[title]) || st.plan?.fanart?.[title] || {};
const VIDEO_WAIT_MS = 3000;
/** Stop a video for good: paused, and its download let go (a removed
 *  element with a source goes on loading the file). */
function _dropVideo(v) {
  try { v.pause(); v.removeAttribute('src'); v.load(); } catch { /* already gone */ }
}
const _BD_CLASSES = ['has-video', 'is-opening-video', 'is-trailer', 'has-fanart', 'has-art', 'has-cutouts', 'has-live'];
function _img(cls, url, k = null) {
  const img = document.createElement('img');
  img.className = cls;
  img.alt = '';
  img.decoding = 'async';
  img.src = proxyImg(url);
  if (k != null) img.dataset.style = `--i:${k}`;
  return img;
}
function _backdrop(slide, sl, title = sl?.title, {video = true} = {}) {
  if (!slide || !title || !st.plan) return false;
  const deco = slide.querySelector('.wus-deco');
  if (!deco) return false;
  if (slide.dataset.backdrop === title) return slide.dataset.opening === '1';
  // a spotlight moving on: the last title's pictures and video go
  const last = deco.querySelector('.wus-bd');
  last?.querySelectorAll('video').forEach(_dropVideo);
  last?.remove();
  slide.classList.remove(..._BD_CLASSES);
  slide.dataset.backdrop = title;
  slide.dataset.opening = '';
  // an artist has no opening, trailer or scenes: those of a series or a film
  // of the same name are not the artist's
  const mt = _mtOf(sl, title), seen = mt !== 'music';
  const op = seen && st.plan.openings?.[title], tr = seen && st.plan.trailers?.[title], art = seen && st.plan.art?.[title];
  const fa = _fanart(title, mt);
  const bd = document.createElement('div');
  bd.className = 'wus-bd';
  bd.setAttribute('aria-hidden', 'true');
  deco.prepend(bd);
  if (fa.logo && title === sl.title) _logo(slide, title, fa.logo);
  // the fanart first: it stands at once, under a video until that plays
  if (fa.bg) {
    slide.classList.add('has-fanart');
    bd.appendChild(_img('wus-fanart', fa.bg));
    if (fa.bg_credit) {             // the holder fanart.tv recorded for the picture
      const c = document.createElement('span');
      c.className = 'wus-credit';
      c.textContent = `© ${fa.bg_credit}`;
      bd.appendChild(c);
    }
  }
  if ((op || tr) && video && !REDUCED.matches) {
    // the one loaded ahead (_prepVideo), else a new one
    const ready = _vids.get(title);
    _vids.delete(title);
    const v = ready || document.createElement('video');
    v.className = 'wus-bgvid is-wait';
    v.loop = true; v.playsInline = true; v.preload = 'auto';
    // a film's trailer speaks too: its slide had no music at all (owner, 2026-12-03)
    v.muted = !soundOn();
    if (!ready) v.src = `${(op || tr).url}#t=${Math.max(0, +(op || tr).start || 0)}`;
    v.addEventListener('playing', () => v.classList.remove('is-wait'), {once: true});
    slide.classList.add('has-video', op ? 'is-opening-video' : 'is-trailer');
    bd.appendChild(v);
    if (!st.paused) {
      // no sound allowed: muted, and the music comes back
      v.play().catch(() => { v.muted = true; slide.dataset.opening = ''; quietMusic(false); v.play().catch(() => {}); });
    }
    slide.dataset.opening = v.muted ? '' : '1';
    // A video that does not start (the archive is slow, the link ran out,
    // the browser cannot play the file) left the slide without any sound:
    // the music had stepped aside for it. After a moment it comes back.
    const giveUp = () => {
      if (!v.classList.contains('is-wait') || !slide.isConnected || slide.dataset.opening !== '1' || st.paused) return;
      v.muted = true;
      slide.dataset.opening = '';
      quietMusic(false);
    };
    v.addEventListener('error', giveUp, {once: true});
    setTimeout(giveUp, VIDEO_WAIT_MS);
    return !v.muted;
  }
  // no fanart: the cover itself, alive
  if (!fa.bg) _live(bd, slide, (st.data?.facts?.posters || {})[title] || (title === sl.title ? sl.art : null));
  // characters: fanart.tv's cut-outs as drawn, else AniList's cards, else scenes
  if (fa.cutouts?.length) {
    slide.classList.add('has-cutouts');
    const wrap = document.createElement('div');
    wrap.className = 'wus-cutouts';
    fa.cutouts.slice(0, 3).forEach((u, k) => wrap.appendChild(_img('wus-cut', u, k)));
    bd.appendChild(wrap);
    hydrateStyles(wrap);
  } else if (art?.length) {
    slide.classList.add('has-art');
    const wrap = document.createElement('div');
    wrap.className = 'wus-collage';
    art.slice(0, 5).forEach((u, k) => wrap.appendChild(_img('wus-card', u, k)));
    bd.appendChild(wrap);
    hydrateStyles(wrap);
  }
  return false;
}

// The title's logo above its heading; on a wide screen it stands for the
// heading (CSS), which stays for screen readers.
function _logo(slide, title, url) {
  const h = [...slide.querySelectorAll('.wus-h')].find(n => n.textContent.trim() === title);
  if (!h) return;
  const img = document.createElement('img');
  img.className = 'wus-logo';
  img.alt = '';
  img.decoding = 'async';
  img.src = proxyImg(url);
  img.addEventListener('error', () => { img.remove(); h.classList.remove('is-logo'); });
  h.before(img);
  h.classList.add('is-logo');
}

// This slide's music (wrapup_sound.musicFor), and a moment's "now playing"
// when it changes to a song with a name.
function _music(title) {
  const sl = st.slides[st.i];
  const m = musicFor(title ? {...sl, title, mt: _mtOf(sl, title)} : sl, st.i, st.plan, st.playing);
  if (!m) return;
  const changed = m.url !== st.playing?.url;
  st.playing = m;
  cueSound(m);
  const np = st.el?.querySelector('.wus-np');
  if (!np || !changed || !soundOn() || !m.label) return;
  np.textContent = t('story.now_playing', {label: m.label});
  np.classList.add('is-on');
  clearTimeout(st.npTimer);
  st.npTimer = setTimeout(() => np.classList.remove('is-on'), 4500);
}

/** The speaker in the story's corner: sound on or off, remembered. */
export function toggleWrapupSound() {
  const on = !soundOn();
  setSoundOn(on);
  _soundButton();
  if (on) { st.playing = null; _music(); }
}
function _soundButton() {
  const b = st.el?.querySelector('.wus-sound');
  if (!b) return;
  const on = soundOn();
  b.setAttribute('aria-pressed', String(on));
  b.setAttribute('aria-label', t(on ? 'story.sound_off' : 'story.sound_on'));
  b.classList.toggle('is-off', !on);
}

// The slide's clock: the time it has left survives a hold, so the bar and the
// advance stay together (a hold used to restart the full reading time).
function _arm(ms) {
  clearTimeout(st.timer);
  st.left = ms;
  st.startedAt = Date.now();
  if (!st.paused) st.timer = setTimeout(nextWrapupSlide, ms);
}

function _key(e) {
  if (!st.el) return;
  if (e.key === 'Escape') closeWrapupStory();
  else if (e.key === 'ArrowRight' || e.key === ' ') { e.preventDefault(); nextWrapupSlide(); }
  else if (e.key === 'ArrowLeft') prevWrapupSlide();
}

function _hold(on) {
  if (!st.el || on === st.paused) return;
  st.paused = on;
  st.el.classList.toggle('is-paused', on);
  // CSS animations stop by the .is-paused rule; the reveal (Web Animations)
  // by hand.
  for (const a of st.el.querySelector('.wus-frame')?.getAnimations?.({subtree: true}) || []) {
    if (typeof CSSAnimation !== 'undefined' && a instanceof CSSAnimation) continue;
    if (on) a.pause(); else a.play();
  }
  st.el.querySelectorAll('.wus-bgvid').forEach(v => (on ? v.pause() : v.play().catch(() => {})));
  clearTimeout(st.spotTimer);
  const sl = st.slides[st.i];
  if (!on && sl?.spot && st.spotK >= 0 && st.spotK + 1 < sl.spot.length && !REDUCED.matches) {
    st.spotTimer = setTimeout(() => _spot(st.spotK + 1), SPOT_MS);
  }
  if (on) {
    clearTimeout(st.timer);
    if (st.left != null) st.left = Math.max(0, st.left - (Date.now() - st.startedAt));
  } else if (!st.slides[st.i]?.hold && !REDUCED.matches && st.left != null) {
    st.startedAt = Date.now();
    st.timer = setTimeout(nextWrapupSlide, st.left);
  } else if (sl?.cls === 'quiz' && st.answered != null && !st.quizDone) {
    // a touch right after the answer took the advance with it
    st.timer = setTimeout(nextWrapupSlide, QUIZ_NEXT_MS);
  }
}

// A hidden tab is a paused story: it does not run on behind the member's back.
function _visibility() {
  if (!st.el) return;
  if (document.hidden) { st.hiddenPause = !st.paused; _hold(true); holdSound(true); }
  else { holdSound(false); if (st.hiddenPause) { st.hiddenPause = false; _hold(false); } }
}

// ── a slide as an image (UX design record, stage 3.6) ──────────────────────
// Every slide carries a ``share`` line (build() above); "Share this slide"
// draws it on a 1080x1920 canvas IN THE BROWSER - the period, the line, the
// wordmark - and hands the PNG to the system share sheet, or saves it. Nothing
// is uploaded, and the picture carries no server name and no user name: only
// the slide's own line and the period's label go on it.
const SHARE_W = 1080, SHARE_H = 1920;

/** The share line laid out to fit the picture: wrapped by MEASURED width
 *  (``measure(text, px)`` - the canvas's measureText), the font shrunk
 *  until every word fits on a line and every line fits the height, a word
 *  wider than the narrowest line broken with a hyphen rather than cut.
 *  Nothing is dropped. Pure. */
export function shareLayout(share, measure, {maxWidth = SHARE_W - 192, maxHeight = 1240,
  sizes = [92, 80, 70, 62, 56, 48], lead = 1.26} = {}) {
  const words = String(share || '').split(/\s+/).filter(Boolean);
  const wrap = px => {
    const lines = [];
    let cur = '';
    for (const w of words) {
      const next = cur ? `${cur} ${w}` : w;
      if (!cur || measure(next, px) <= maxWidth) cur = next;
      else { lines.push(cur); cur = w; }
    }
    if (cur) lines.push(cur);
    return lines;
  };
  for (const px of sizes) {
    const lines = wrap(px);
    if (lines.every(l => measure(l, px) <= maxWidth) && lines.length * px * lead <= maxHeight) return {size: px, lines};
  }
  // the smallest size, a too-long word broken where it must
  const px = sizes[sizes.length - 1];
  const out = [];
  for (const line of wrap(px)) {
    let rest = line;
    while (measure(rest, px) > maxWidth && rest.length > 1) {
      let n = rest.length - 1;
      while (n > 1 && measure(rest.slice(0, n) + '-', px) > maxWidth) n--;
      out.push(rest.slice(0, n) + '-');
      rest = rest.slice(n);
    }
    out.push(rest);
  }
  // more than the picture holds even at the smallest size: it ends with an
  // ellipsis rather than run over the wordmark and off the edge
  const max = Math.max(1, Math.floor(maxHeight / (px * lead)));
  if (out.length > max) {
    out.length = max;
    out[max - 1] = `${out[max - 1].replace(/[\s.,;:–-]+$/, '')}…`;
  }
  return {size: px, lines: out};
}

/** The file name of a slide's image. Pure. */
export function shareFileName(label, i) {
  const slug = String(label || 'wrap-up').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
  return `curatarr-${slug || 'wrap-up'}-${i + 1}.png`;
}

function _token(name, fallback) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

function _slideImage(sl, label) {
  const c = document.createElement('canvas');
  c.width = SHARE_W; c.height = SHARE_H;
  const g = c.getContext('2d');
  const bg = _token('--bg', '#1a1d23'), text = _token('--text', '#c8cdd8'), amber = _token('--amber', '#e5a00d');
  g.fillStyle = bg;
  g.fillRect(0, 0, SHARE_W, SHARE_H);
  const glow = g.createRadialGradient(SHARE_W * 0.7, SHARE_H * 0.25, 40, SHARE_W * 0.7, SHARE_H * 0.25, SHARE_W);
  glow.addColorStop(0, amber + '33');
  glow.addColorStop(1, 'transparent');
  g.fillStyle = glow;
  g.fillRect(0, 0, SHARE_W, SHARE_H);
  const face = px => `700 ${px}px system-ui, sans-serif`;
  const measure = (t, px) => { g.font = face(px); return g.measureText(t).width; };
  const {size, lines} = shareLayout(sl.share, measure);
  g.textBaseline = 'top';
  g.fillStyle = amber;
  g.font = '600 44px system-ui, sans-serif';
  g.fillText(String(label || '').toUpperCase(), 96, 300);
  g.fillStyle = text;
  g.font = face(size);
  lines.forEach((l, k) => g.fillText(l, 96, 420 + k * Math.round(size * 1.26)));
  g.fillStyle = amber;
  g.font = '700 52px system-ui, sans-serif';
  g.fillText('Curatarr', 96, SHARE_H - 200);
  return new Promise(res => c.toBlob(res, 'image/png'));
}

export async function shareWrapupSlide() {
  const sl = st.slides[st.i];
  if (!sl?.share) return;
  const label = periodLabel(st.data?.facts?.period);
  _hold(true);
  try {
    const blob = await _slideImage(sl, label);
    if (!blob) return;
    const file = new File([blob], shareFileName(label, st.i), {type: 'image/png'});
    if (navigator.canShare?.({files: [file]})) {
      await navigator.share({files: [file], text: sl.share});
    } else {
      const a = Object.assign(document.createElement('a'), {href: URL.createObjectURL(blob), download: file.name});
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    }
  } catch (e) {
    if (e?.name !== 'AbortError') console.warn('[wrapup] slide image not shared', e);
  } finally {
    _hold(false);
  }
}

// ── the whole period as one picture ─────────────────────────────────────────
// The end of the story is the moment to share, and it shared plain text. The
// summary card is the period on one 1080x1920 picture: its name, the
// archetype, the hours, and the top five with their covers - drawn IN THE
// BROWSER like a slide's image, nothing uploaded, no server name and no user
// name on it. The covers come through Curatarr's own image proxy, so the
// canvas can be read back as a PNG.

/** What the summary picture says, from the page's data. Pure. */
export function summarySpec(d) {
  const f = d?.facts || {}, s = d?.story || {}, tp = f.tempo || {};
  const hours = Math.round(tp.hours || 0);
  return {
    label: periodLabel(f.period),
    title: s.archetype_title || '',
    line: s.share_line && s.share_line !== s.archetype_title ? s.share_line : '',
    hours: hours.toLocaleString(loc()),
    unit: t('story.hours_unit', {n: hours}),
    days: tp.active_days ? `${tp.active_days} ${t('wrapup.active_days', {n: tp.active_days})}` : '',
    top: (f.top || []).slice(0, 5).map((x, i) => ({rank: i + 1, title: x.title, sub: _hours(x.hours),
      art: _pos(f, x.title, x.media_type), square: x.media_type === 'music'})),
  };
}

/** ``text`` cut to ``maxWidth`` with an ellipsis, by measured width. Pure. */
export function fitText(text, measure, maxWidth) {
  let s = String(text || '');
  if (measure(s) <= maxWidth) return s;
  while (s.length > 1 && measure(`${s}…`) > maxWidth) s = s.slice(0, -1);
  return `${s.trimEnd()}…`;
}

const COVER_WAIT_MS = 1800;
function _cover(url) {
  return new Promise(res => {
    if (!url) { res(null); return; }
    const img = new Image();
    let done = false;
    const end = v => { if (!done) { done = true; res(v); } };
    img.onload = () => end(img);
    img.onerror = () => end(null);
    setTimeout(() => end(null), COVER_WAIT_MS);       // a slow cover: its row goes without
    // TMDB's size segment only: the loose "/w<digits>/" also matched inside
    // an inline (data:) picture and broke it
    img.src = proxyImg(String(url).replace(/\/t\/p\/w\d+\//, '/t/p/w342/'));
  });
}

async function _summaryImage(spec) {
  const covers = await Promise.all(spec.top.map(r => _cover(r.art)));
  const c = document.createElement('canvas');
  c.width = SHARE_W; c.height = SHARE_H;
  const g = c.getContext('2d');
  const bg = _token('--bg', '#1a1d23'), text = _token('--text', '#c8cdd8'), amber = _token('--amber', '#e5a00d');
  const X = 96, W = SHARE_W - 2 * X;
  g.fillStyle = bg;
  g.fillRect(0, 0, SHARE_W, SHARE_H);
  const glow = g.createRadialGradient(SHARE_W * 0.75, SHARE_H * 0.18, 40, SHARE_W * 0.75, SHARE_H * 0.18, SHARE_W);
  glow.addColorStop(0, amber + '33');
  glow.addColorStop(1, 'transparent');
  g.fillStyle = glow;
  g.fillRect(0, 0, SHARE_W, SHARE_H);
  const face = (px, w = 700) => `${w} ${px}px system-ui, sans-serif`;
  const measure = (s, px) => { g.font = face(px); return g.measureText(s).width; };
  g.textBaseline = 'top';
  let y = 140;
  g.fillStyle = amber;
  g.font = face(44, 600);
  g.fillText(fitText(String(spec.label || '').toUpperCase(), s => g.measureText(s).width, W), X, y);
  y += 96;
  if (spec.title) {
    const lay = shareLayout(spec.title, measure, {maxWidth: W, maxHeight: 250, sizes: [96, 84, 72, 60]});
    g.fillStyle = text;
    g.font = face(lay.size);
    lay.lines.forEach((l, k) => g.fillText(l, X, y + k * Math.round(lay.size * 1.16)));
    y += lay.lines.length * Math.round(lay.size * 1.16) + 28;
  }
  if (spec.line) {
    const lay = shareLayout(spec.line, measure, {maxWidth: W, maxHeight: 110, sizes: [40]});
    g.globalAlpha = 0.75;
    g.font = face(40, 500);
    lay.lines.forEach((l, k) => g.fillText(l, X, y + k * 52));
    g.globalAlpha = 1;
    y += lay.lines.length * 52 + 28;
  }
  y += 24;
  g.fillStyle = amber;
  g.font = face(190);
  g.fillText(spec.hours, X, y);
  const numW = g.measureText(spec.hours).width;
  g.fillStyle = text;
  g.font = face(56, 600);
  g.fillText(spec.unit, X + numW + 28, y + 108);
  y += 212;
  if (spec.days) {
    g.globalAlpha = 0.75;
    g.font = face(42, 500);
    g.fillText(spec.days, X, y);
    g.globalAlpha = 1;
    y += 70;
  }
  // the top five fill what is left above the wordmark
  const bottom = SHARE_H - 230, rows = spec.top.length;
  const rowH = rows ? Math.min(176, Math.floor((bottom - (y + 40)) / rows)) : 0;
  const art = Math.max(60, rowH - 26);
  y += 40;
  spec.top.forEach((r, k) => {
    const top = y + k * rowH, img = covers[k];
    g.fillStyle = amber;
    g.font = face(54);
    g.fillText(String(r.rank), X, top + (art - 54) / 2);
    const ax = X + 78, aw = r.square ? art : Math.round(art * 2 / 3);
    g.save();
    g.beginPath();
    if (g.roundRect) g.roundRect(ax + (art - aw) / 2, top, aw, art, 12); else g.rect(ax + (art - aw) / 2, top, aw, art);
    g.clip();
    if (img) {
      // cover the box, the picture's middle kept
      const sc = Math.max(aw / img.naturalWidth, art / img.naturalHeight);
      const dw = img.naturalWidth * sc, dh = img.naturalHeight * sc;
      g.drawImage(img, ax + (art - aw) / 2 + (aw - dw) / 2, top + (art - dh) / 2, dw, dh);
    } else {
      g.globalAlpha = 0.12;
      g.fillStyle = text;
      g.fillRect(ax, top, art, art);
      g.globalAlpha = 1;
    }
    g.restore();
    const tx = ax + art + 34, tw = SHARE_W - X - tx;
    g.fillStyle = text;
    g.font = face(50);
    g.fillText(fitText(r.title, s => g.measureText(s).width, tw), tx, top + art / 2 - 58);
    g.globalAlpha = 0.7;
    g.font = face(36, 500);
    g.fillText(r.sub, tx, top + art / 2 + 8);
    g.globalAlpha = 1;
  });
  g.fillStyle = amber;
  g.font = face(52);
  g.fillText('Curatarr', X, SHARE_H - 150);
  return new Promise(res => c.toBlob(res, 'image/png'));
}

/** Share (or save) the period's summary picture. Resolves to whether a
 *  picture went out - false tells the caller to share its text instead. */
export async function shareWrapupSummary(data = st.data) {
  if (!data?.facts || data.facts.empty) return false;
  const spec = summarySpec(data);
  if (!spec.top.length) return false;
  const inStory = !!st.el;
  if (inStory) _hold(true);
  try {
    const blob = await _summaryImage(spec);
    if (!blob) return false;
    const file = new File([blob], shareFileName(spec.label, 0).replace(/-1\.png$/, '.png'), {type: 'image/png'});
    if (navigator.canShare?.({files: [file]})) {
      await navigator.share({files: [file], text: [spec.title, spec.label].filter(Boolean).join(' — ')});
    } else {
      const a = Object.assign(document.createElement('a'), {href: URL.createObjectURL(blob), download: file.name});
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    }
    return true;
  } catch (e) {
    if (e?.name === 'AbortError') return true;        // the member closed the share sheet
    console.warn('[wrapup] summary picture not shared', e);
    return false;
  } finally {
    if (inStory) _hold(false);
  }
}

/** Open the story for this wrap-up's data (the page's GET /api/wrapup answer). */
export function playStory(data) {
  if (!data?.facts || data.facts.empty) return;
  closeWrapupStory();
  st.data = data;
  st.slides = build(data);
  st.i = 0;
  st.answered = null;
  st.paused = false;
  st.slides.forEach(sl => _artColors(sl.art));     // colours ready before their slide
  st.plan = null; st.playing = null;
  if (soundOn()) unlockSound();                     // inside the tap that opened it
  if (!REDUCED.matches) onBeat(_beat);
  const f = data.facts || {};
  if (f.scope && f.period?.key) {
    loadSoundPlan(f.scope, f.period.key).then(plan => {
      if (st.data !== data || !st.el) return;
      st.plan = plan;
      st.planAt = Date.now();
      const sl = st.slides[st.i];
      if (sl?.spot && st.spotK >= 0) {
        quietMusic(_backdrop(_current(), sl, sl.spot[st.spotK], {video: st.spotK === 0}));
        _music(sl.spot[st.spotK]);
      } else {
        quietMusic(_backdrop(_current(), sl));
        _music();
      }
    });
  }
  const el = document.createElement('div');
  el.className = 'wus';
  el.setAttribute('role', 'dialog');
  el.setAttribute('aria-modal', 'true');
  el.setAttribute('aria-label', t('story.dialog'));
  el.tabIndex = -1;
  el.innerHTML = `<div class="wus-frame"><div class="wus-slides" aria-live="polite"></div>
    <div class="wus-bars" aria-hidden="true"></div>
    <button type="button" class="wus-close" aria-label="${th('common.close')}" ${act('closeWrapupStory')}>×</button>
    <button type="button" class="wus-share-btn" aria-label="${th('story.share_slide')}" title="${th('story.share_slide')}" ${act('shareWrapupSlide')}>${th('story.share')}</button>
    <button type="button" class="wus-sound" ${act('toggleWrapupSound')}>${SPEAKER}</button>
    <div class="wus-np" aria-live="polite"></div>
    <button type="button" class="wus-zone wus-prev" aria-label="${th('story.prev')}" ${act('prevWrapupSlide', 'tap')}></button>
    <button type="button" class="wus-zone wus-next" aria-label="${th('common.next')}" ${act('nextWrapupSlide', 'tap')}></button></div>`;
  const frame = el.querySelector('.wus-frame');
  // Holding anywhere but a real button pauses; a tap on the sides moves on,
  // unless it was the end of a hold (reading, not skipping).
  el.addEventListener('pointerdown', ev => {
    if (ev.target.closest('button:not(.wus-zone)')) return;
    st.downAt = Date.now(); _hold(true);
    retrySound();                 // the browser said no to sound before: a tap lets it
  });
  el.addEventListener('pointerup', () => _hold(false));
  // a touch the system took over (a scroll, a gesture) ends the hold too:
  // without it the story stayed paused until the next tap, which then skipped
  el.addEventListener('pointercancel', () => _hold(false));
  // The watermark: a screenshot of a slide says where it came from.
  frame.appendChild(brandMark('wus-mark'));
  document.body.appendChild(el);
  document.addEventListener('keydown', _key);
  document.addEventListener('visibilitychange', _visibility);
  st.el = el;
  _soundButton();
  haptic('medium');
  _show();
  el.focus();          // the dialog, not a tap zone: no focus ring on open
}

export function closeWrapupStory() {
  clearTimeout(st.timer);
  clearTimeout(st.spotTimer);
  onBeat(null);
  document.removeEventListener('keydown', _key);
  document.removeEventListener('visibilitychange', _visibility);
  if (st.el) stopSound();
  clearTimeout(st.prepTimer);
  _dropPrepared();
  st.el?.querySelectorAll('video').forEach(_dropVideo);
  clearTimeout(st.npTimer);
  st.el?.remove();
  st.el = null;
  st.paused = false;
}
export function nextWrapupSlide(fromTap) {
  if (!st.el) return;
  if (fromTap === 'tap' && _wasHold()) { st.downAt = 0; return; }
  st.downAt = 0;
  if (st.i >= st.slides.length - 1) { clearTimeout(st.timer); return; }
  st.i += 1; haptic('tick'); _show('next');
}
export function prevWrapupSlide(fromTap) {
  if (!st.el) return;
  if (fromTap === 'tap' && _wasHold()) { st.downAt = 0; return; }
  st.downAt = 0;
  if (st.i === 0) return;
  st.i -= 1; haptic('tick'); _show('prev');
}

function _quizResult() {
  const top = st.data?.facts?.top || [];
  const slide = _current();
  const out = slide?.querySelector('.wus-quiz-out');
  if (!out || !top.length) return;
  const right = st.answered === 0;
  out.textContent = t(right ? 'story.quiz_right' : 'story.quiz_wrong', {title: top[0].title});
  slide.querySelectorAll('.wus-opt').forEach(b => b.disabled = true);
}
export function answerWrapupStory(i) {
  st.answered = +i;
  haptic(st.answered === 0 ? 'medium' : 'light');
  _quizResult();
  clearTimeout(st.timer);
  st.quizDone = false;
  st.timer = setTimeout(nextWrapupSlide, QUIZ_NEXT_MS);
}
