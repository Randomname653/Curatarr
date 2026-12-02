// ── Wrap-Up story sound: the member's own music under their story ──────────
// The plan comes from the server (GET /api/wrapup/soundtrack, services/
// wrapup_sound): the hero track, and per title its music - an artist's most
// played track, a series' theme song. A slide about a title plays its music;
// the opening, "who you were" and the send-off play the hero; every other
// slide keeps what is playing (jellyfin-wrapped's music plan, Rewind's
// "a slide without its own song keeps the current one").
//
// Two decks cross-fade through Web Audio gains: iOS ignores audio.volume, so
// a fade written there is a cut on an iPhone. A switch waits a moment
// (SETTLE_MS), so tapping through slides does not flick between songs. The
// context is made inside the tap that opened the story - the only moment a
// browser lets sound start; when it still says no, the next tap tries again.
// Sound is on unless the member turned it off (remembered in this browser).
import { api } from './api.js';

const SOUND_KEY = 'curatarr_story_sound';
const VOL = 0.7, FADE_IN_S = 1.5, FADE_OUT_S = 0.5, SETTLE_MS = 300;
const snd = {ctx: null, master: null, decks: [], cur: null, wanted: null, settle: null, plan: null};

export function soundOn() {
  try { return localStorage.getItem(SOUND_KEY) !== 'off'; } catch { return true; }
}

/** The music a slide plays: its title's, the hero on the opening, "who you
 *  were" and the end, otherwise null - what is playing goes on. Pure. */
export function musicFor(slide, i, plan) {
  if (!plan || !slide) return null;
  const own = slide.title && plan.titles?.[slide.title];
  if (own) return own;
  if (i === 0 || slide.cls === 'identity' || slide.cls === 'end') return plan.hero || null;
  return null;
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
    snd.decks = [0, 1].map(() => {
      const a = new Audio();
      a.preload = 'auto';
      const g = snd.ctx.createGain();
      g.gain.value = 0;
      snd.ctx.createMediaElementSource(a).connect(g);
      g.connect(snd.master);
      return {a, g, url: null};
    });
    snd.ctx.resume?.().catch(() => { /* the next tap tries again */ });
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

function _switch(entry) {
  if (!snd.ctx || !soundOn() || snd.quiet) return;
  if (snd.cur?.url === entry.url && !snd.cur.a.paused) return;
  snd.ctx.resume?.().catch(() => {});
  const old = snd.cur;
  const deck = snd.decks.find(d => d !== old) || snd.decks[0];
  deck.url = entry.url;
  deck.a.src = `${entry.url}#t=${Math.max(0, +entry.start || 0)}`;
  deck.g.gain.value = 0;
  deck.a.play().then(() => _ramp(deck.g, VOL, FADE_IN_S)).catch(() => { /* blocked: retrySound() on the next tap */ });
  snd.cur = deck;
  if (old && old !== deck) {
    _ramp(old.g, 0, FADE_OUT_S);
    setTimeout(() => { if (snd.cur !== old) old.a.pause(); }, FADE_OUT_S * 1000 + 50);
  }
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
    const d = snd.cur;
    if (d) { _ramp(d.g, 0, FADE_OUT_S); setTimeout(() => { if (snd.quiet) d.a.pause(); }, FADE_OUT_S * 1000 + 50); }
  } else if (!on && snd.quiet) {
    snd.quiet = false;
    if (snd.cur) snd.cur.url = null;   // start it again
    if (snd.wanted && soundOn()) _switch(snd.wanted);
  }
}

/** A hidden tab is quiet; back, it plays on. */
export function holdSound(on) {
  if (!snd.ctx) return;
  (on ? snd.ctx.suspend?.() : snd.ctx.resume?.())?.catch?.(() => {});
}

export function stopSound() {
  clearTimeout(snd.settle);
  const ctx = snd.ctx, decks = snd.decks;
  if (ctx) for (const d of decks) _ramp(d.g, 0, FADE_OUT_S);
  setTimeout(() => {
    for (const d of decks) { d.a.pause(); d.a.removeAttribute('src'); }
    ctx?.close?.().catch(() => {});
  }, FADE_OUT_S * 1000 + 80);
  Object.assign(snd, {ctx: null, master: null, decks: [], cur: null, wanted: null, plan: null, quiet: false});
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
