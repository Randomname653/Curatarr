// ── Wrap-Up story sound: the member's own music under their story ──────────
// The plan comes from the server (GET /api/wrapup/soundtrack, services/
// wrapup_sound): the hero track, and per title its music - an artist's most
// played track, a series' theme song. A slide about a title plays its music;
// the opening, "who you were" and the send-off play the hero; every other
// slide plays a song of the member's own (the bed) - it keeps a song that is
// playing, but a title's theme stays on its title's slide: an anime's theme
// ran on under a series and a curator's chapter (owner, 2026-12-03).
//
// Three decks cross-fade through Web Audio gains (the one that plays, the
// one going out, and one the next slide's song is loaded on ahead): iOS
// ignores audio.volume, so a fade written there is a cut on an iPhone. A switch waits a moment
// (SETTLE_MS), so tapping through slides does not flick between songs. The
// context is made inside the tap that opened the story - the only moment a
// browser lets sound start; when it still says no, the next tap tries again.
// Sound is on unless the member turned it off (remembered in this browser).
import { api } from './api.js';

const SOUND_KEY = 'curatarr_story_sound';
const VOL = 0.7, FADE_IN_S = 1.2, FADE_OUT_S = 0.5, CROSS_S = 1.2, SETTLE_MS = 300;
const snd = {ctx: null, master: null, decks: [], cur: null, wanted: null, settle: null, plan: null};

export function soundOn() {
  try { return localStorage.getItem(SOUND_KEY) !== 'off'; } catch { return true; }
}

/** The songs that may play under any slide: the hero, then each artist's
 *  track (a theme belongs to its title). Pure. */
export function bedOf(plan) {
  const songs = [plan?.hero, ...Object.values(plan?.music_titles || {}),
    ...Object.values(plan?.titles || {}).filter(e => (e.kind || 'track') === 'track')];
  return songs.filter((e, k) => e?.url && songs.findIndex(x => x?.url === e.url) === k);
}

/** What was watched: a slide about one of these never starts a song of the
 *  member's music library under it. */
const SEEN = new Set(['anime', 'show', 'movie']);

/** The music a slide plays: its title's; the hero on the opening, "who you
 *  were" and the end; otherwise a song of the bed - null (go on) while one
 *  of those plays, a different one by the slide's place when a title's
 *  theme or nothing plays. Something watched without a theme of its own
 *  takes its opening's sound, else a theme of the same slide (an anime's
 *  list went on under a pop song - owner, 2026-12-04), else what plays,
 *  else the hero.
 *  ``playing``: the entry now playing. Pure. */
export function musicFor(slide, i, plan, playing = null) {
  if (!plan || !slide) return null;
  // an artist's song by the artist: a series of the same name has its theme under ``titles``
  const own = slide.title && ((slide.mt === 'music' && plan.music_titles?.[slide.title]) || plan.titles?.[slide.title]);
  if (own) return own;
  if (i === 0 || slide.cls === 'identity' || slide.cls === 'end') return plan.hero || null;
  if (slide.title && SEEN.has(slide.mt)) {
    const op = plan.openings?.[slide.title];
    if (op?.url) return op;
    const themes = (slide.spot || []).map(x => plan.titles?.[x]).filter(e => e?.url && e.kind === 'theme');
    if (themes.length) return playing && themes.some(e => e.url === playing.url) ? null : themes[0];
    if (playing) return null;
    if (plan.hero) return plan.hero;
  }
  const bed = bedOf(plan);
  if (!bed.length) return null;
  if (playing && bed.some(e => e.url === playing.url)) return null;
  return bed[i % bed.length];
}

/** Where a song is taken up: the plan's places in turn (``starts``, the
 *  loudest first), one further each time the song comes back. Pure. */
export function startOf(entry, uses = 0) {
  const starts = Array.isArray(entry?.starts) && entry.starts.length ? entry.starts : [entry?.start];
  return Math.max(0, +starts[uses % starts.length] || 0);
}

/** In the tap that opens the story: the audio context and both decks. */
export function unlockSound() {
  if (snd.ctx) return;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return;
  try {
    // iOS: follow the volume buttons like a music app, not the silent switch
    if (navigator.audioSession) navigator.audioSession.type = 'playback';
    snd.ctx = new AC();
    snd.master = snd.ctx.createGain();
    snd.master.connect(snd.ctx.destination);
    snd.decks = [0, 1, 2].map(() => {
      const a = new Audio();
      a.preload = 'auto';
      const g = snd.ctx.createGain();
      g.gain.value = 0;
      const src = snd.ctx.createMediaElementSource(a);
      src.connect(g);
      g.connect(snd.master);
      return {a, g, src, url: null, start: 0, fading: false, live: false};
    });
    snd.ctx.resume?.().catch(() => { /* the next tap tries again */ });
    if (BEAT.cb) onBeat(BEAT.cb);   // asked for before there was sound
  } catch (e) {
    console.warn('[wrapup] no sound', e);
    snd.ctx = null;
  }
}

/** Fetch the story's music plan; resolves to null when there is none. */
export async function loadSoundPlan(scope, period) {
  try {
    const plan = await api(`/api/wrapup/soundtrack?scope=${encodeURIComponent(scope)}&period=${encodeURIComponent(period)}`);
    // music, or only what lies behind a slide (openings, trailers, art, fanart)
    snd.plan = plan && (plan.hero || ['titles', 'openings', 'trailers', 'art', 'fanart']
      .some(k => Object.keys(plan[k] || {}).length)) ? plan : null;
  } catch {
    snd.plan = null;                 // no server, no soundtrack: the story plays silent
  }
  return snd.plan;
}

function _ramp(g, to, s) {
  const now = snd.ctx.currentTime;
  g.gain.cancelScheduledValues(now);
  g.gain.setValueAtTime(g.gain.value, now);
  g.gain.linearRampToValueAtTime(to, now + s);
}

// How often each song was taken up in this story: the next time it starts
// at another of its places (startOf).
const _uses = new Map();

/** A deck made ready for a song: its source, and the seek to its start once
 *  the file says how long it is (the fragment is the hint, the seek the rule). */
function _load(deck, entry, start) {
  deck.url = entry.url;
  deck.start = start;
  deck.live = false;
  deck.a.addEventListener('loadedmetadata', () => { try { deck.a.currentTime = start; } catch { /* not seekable yet */ } },
    {once: true});
  deck.a.src = `${entry.url}#t=${start}`;
  deck.g.gain.value = 0;
}

function _out(deck, s = FADE_OUT_S) {
  if (!deck || deck.fading) return;
  deck.fading = true;
  deck.live = false;
  _ramp(deck.g, 0, s);
  setTimeout(() => {
    deck.fading = false;
    if (snd.cur !== deck) { deck.a.pause(); deck.url = null; }
  }, s * 1000 + 50);
}

/** The next slide's song, loaded on a free deck before its turn: the switch
 *  then starts at once - it waited for the file's first bytes while the
 *  slide was already up (owner, 2026-12-04). */
export function prepSound(entry) {
  if (!snd.ctx || !soundOn() || !entry?.url || snd.cur?.url === entry.url) return;
  if (snd.decks.some(d => d.url === entry.url)) return;
  const deck = snd.decks.find(d => d !== snd.cur && !d.fading && d.a.paused);
  if (!deck) return;
  deck.a.onended = null;
  _load(deck, entry, startOf(entry, _uses.get(entry.url) || 0));
}

function _switch(entry) {
  if (!snd.ctx || !soundOn() || snd.quiet) return;
  if (snd.cur?.url === entry.url && !snd.cur.a.paused) return;
  snd.ctx.resume?.().catch(() => {});
  const old = snd.cur;
  // Each time at another of its places: from where it had stopped felt cut
  // (owner, 2026-12-03), always from the same bar wore off (2026-12-04).
  const uses = _uses.get(entry.url) || 0, start = startOf(entry, uses);
  let deck = snd.decks.find(d => d !== old && d.url === entry.url && d.start === start && !d.fading);
  if (!deck) {
    // a free one; tapping on fast, one that was asked for and never sounded;
    // the one that is heard only when nothing else is left
    deck = snd.decks.find(d => d !== old && !d.fading && d.a.paused)
      || snd.decks.find(d => d !== old && !d.live) || snd.decks.find(d => d !== old) || snd.decks[0];
    deck.fading = false;
    _load(deck, entry, start);
  }
  _uses.set(entry.url, uses + 1);
  // A song that runs out starts again from its start point: the clip often
  // begins at the last chorus, and the slides after it had no music at all
  // (they keep "what plays", and nothing did).
  deck.a.onended = () => {
    if (snd.cur !== deck || snd.quiet || !soundOn()) return;
    try { deck.a.currentTime = start; } catch { /* not seekable */ }
    deck.a.play().catch(() => { /* the next tap tries again */ });
  };
  deck.g.gain.value = 0;
  snd.cur = deck;
  // The song before goes when this one sounds, not when it was asked for:
  // between the two lay the wait for the file, in silence.
  let crossed = false;
  const cross = () => {
    if (crossed) return;
    crossed = true;
    if (snd.cur !== deck || snd.quiet) return;
    deck.live = true;
    _ramp(deck.g, VOL, FADE_IN_S);
    for (const d of snd.decks) if (d !== deck && !d.a.paused) _out(d, CROSS_S);
  };
  deck.a.addEventListener('playing', cross, {once: true});
  deck.a.play().then(cross).catch(() => { /* blocked: retrySound() on the next tap */ });
}

/** This slide's music (null: keep what plays). */
export function cueSound(entry) {
  if (!entry) return;
  snd.wanted = entry;
  clearTimeout(snd.settle);
  snd.settle = setTimeout(() => _switch(entry), SETTLE_MS);
}

/** A tap after the browser said no: try once more, inside the gesture. */
export function retrySound() {
  if (!snd.ctx || !soundOn() || !snd.wanted) return;
  if (snd.ctx.state !== 'running' || snd.cur?.a.paused) {
    snd.ctx.resume?.().catch(() => {});
    if (snd.cur) snd.cur.url = null;   // force the play again
    _switch(snd.wanted);
  }
}

export function setSoundOn(on) {
  try { localStorage.setItem(SOUND_KEY, on ? 'on' : 'off'); } catch { /* private mode: this story only */ }
  if (!on) {
    for (const d of snd.decks) { if (snd.ctx) _ramp(d.g, 0, 0.2); setTimeout(() => d.a.pause(), 250); }
    if (snd.cur) snd.cur.url = null;
  } else {
    unlockSound();
    if (snd.wanted) _switch(snd.wanted);
  }
}

/** An anime's opening plays with its own sound: the music steps aside
 *  while it runs, and comes back with the next slide. */
export function quietMusic(on) {
  if (!snd.ctx) return;
  if (on && !snd.quiet) {
    snd.quiet = true;
    clearTimeout(snd.settle);
    for (const d of snd.decks) {
      if (d.a.paused) continue;
      _ramp(d.g, 0, FADE_OUT_S);
      setTimeout(() => { if (snd.quiet) d.a.pause(); }, FADE_OUT_S * 1000 + 50);
    }
  } else if (!on && snd.quiet) {
    snd.quiet = false;
    if (snd.cur) snd.cur.url = null;   // start it again
    // after a moment (cueSound): the slide that ends the quiet names its own
    // music right after, and the song before must not start for that moment
    if (snd.wanted && soundOn()) cueSound(snd.wanted);
  }
}

/** A hidden tab is quiet; back, it plays on. */
export function holdSound(on) {
  if (!snd.ctx) return;
  (on ? snd.ctx.suspend?.() : snd.ctx.resume?.())?.catch?.(() => {});
}

// ── the beat: the slide pulses with the music ─────────────────────────────
// An AnalyserNode on the decks' own graph (same-origin audio, so it reads
// real samples): the bass band (40-150 Hz) against its own last second; a
// jump of a third, at most every 280 ms, is a beat. Where it reads flat
// (some iOS versions give zeros) nothing pulses and the slide's own
// animation goes on.
const BEAT = {cb: null, timer: null, avg: 0, last: 0, data: null};
const BEAT_TICK_MS = 33, BEAT_JUMP = 1.3, BEAT_GAP_MS = 280, BEAT_FLOOR = 40;
export function onBeat(cb) {
  BEAT.cb = cb;
  clearInterval(BEAT.timer);
  BEAT.timer = null;
  if (!cb || !snd.ctx) return;
  if (!snd.analyser) {
    try {
      snd.analyser = snd.ctx.createAnalyser();
      snd.analyser.fftSize = 2048;
      snd.analyser.smoothingTimeConstant = 0.5;
      // the decks' own sound, before their faders: read after them, every
      // fade-in rose past the running average and counted as beats
      for (const d of snd.decks) d.src.connect(snd.analyser);
      BEAT.data = new Uint8Array(snd.analyser.frequencyBinCount);
    } catch { snd.analyser = null; return; }
  }
  BEAT.timer = setInterval(_beatTick, BEAT_TICK_MS);
}
/** Whether the bass energy ``e`` is a beat after a running average ``avg``
 *  and the last beat ``since`` ms ago. Pure. */
export function isBeat(e, avg, since) {
  return e > BEAT_FLOOR && e > avg * BEAT_JUMP && since > BEAT_GAP_MS;
}
function _beatTick() {
  const a = snd.analyser;
  if (!a || !snd.ctx || snd.ctx.state !== 'running' || snd.quiet) return;
  a.getByteFrequencyData(BEAT.data);
  const hz = snd.ctx.sampleRate / a.fftSize;
  const lo = Math.max(1, Math.floor(40 / hz)), hi = Math.max(lo, Math.ceil(150 / hz));
  let e = 0;
  for (let i = lo; i <= hi; i++) e += BEAT.data[i];
  e /= hi - lo + 1;
  const now = performance.now();
  if (isBeat(e, BEAT.avg, now - BEAT.last)) { BEAT.last = now; BEAT.cb?.(); }
  BEAT.avg = BEAT.avg * 0.94 + e * 0.06;
}

export function stopSound() {
  clearTimeout(snd.settle);
  onBeat(null);
  const ctx = snd.ctx, decks = snd.decks;
  if (ctx) for (const d of decks) _ramp(d.g, 0, FADE_OUT_S);
  setTimeout(() => {
    for (const d of decks) { d.a.pause(); d.a.removeAttribute('src'); }
    ctx?.close?.().catch(() => {});
  }, FADE_OUT_S * 1000 + 80);
  _uses.clear();
  Object.assign(snd, {ctx: null, master: null, analyser: null, decks: [], cur: null, wanted: null, plan: null, quiet: false});
}

// ── small sounds, made in the browser (no files) ────────────────────────────
// A whoosh as a slide opens: a short burst of noise swept through a band
// filter, quiet under the music.
export function whoosh() {
  const c = snd.ctx;
  if (!c || !soundOn() || c.state !== 'running') return;
  const dur = 0.32, now = c.currentTime;
  const buf = c.createBuffer(1, Math.floor(c.sampleRate * dur), c.sampleRate);
  const d = buf.getChannelData(0);
  for (let i = 0; i < d.length; i++) d[i] = (Math.random() * 2 - 1) * (1 - i / d.length);
  const src = c.createBufferSource();
  src.buffer = buf;
  const f = c.createBiquadFilter();
  f.type = 'bandpass'; f.Q.value = 0.9;
  f.frequency.setValueAtTime(500, now);
  f.frequency.exponentialRampToValueAtTime(2800, now + dur);
  const g = c.createGain();
  g.gain.setValueAtTime(0.0001, now);
  g.gain.exponentialRampToValueAtTime(0.09, now + 0.05);
  g.gain.exponentialRampToValueAtTime(0.0001, now + dur);
  src.connect(f); f.connect(g); g.connect(snd.master);
  src.start(now);
  src.stop(now + dur);
}
