import { state } from './state.js';
import { setNumberLocale, t, th, word } from './i18n.js';

export const API = '';
// Moved the token to state
// Moved state.pendingDiscussContext to state
// Moved state.currentUser to state
// Moved state.pollInterval to state
// Moved state.libraryCfg to state
// Moved setupData to state
// Moved state.setupStep to state
export const SETUP_STEPS = ['plex','ollama','tone','metadata','arr','import','done'];
// The categories' names in the UI's language, read when drawn (CAT_LABELS[cat]).
const _CAT_KEYS = {music: 'nav.music', movie: 'nav.movies', show: 'nav.shows', anime: 'common.anime'};
export const CAT_LABELS = new Proxy({}, {get: (_, k) => (_CAT_KEYS[k] ? t(_CAT_KEYS[k]) : undefined)});
// Small inline status glyphs — reuse the sidebar's stroke-icon language
// (currentColor so they follow whatever text color already wraps them)
// instead of platform emoji, which render inconsistently across OSes.
export const SVG_WARN = '<svg class="icon-inline" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>';
export const SVG_CHECK = '<svg class="icon-inline" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><polyline points="20 6 9 17 4 12"/></svg>';
export const SVG_X = '<svg class="icon-inline" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
export const SVG_TRASH = '<svg width="30" height="30" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';
export const SVG_STAR = '<svg class="icon-inline" width="11" height="11" viewBox="0 0 24 24" fill="currentColor" stroke="none"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26"/></svg>';

// ── TOUCH FEEDBACK ──────────────────────────────────────────────────────────
// Short taps of the vibration motor (Android; iOS has no web API for it).
// Silent under reduced motion — a buzz is motion too. The web API knows no
// strength, only duration, so the device setting (Settings → Account →
// This device, mobile.setHapticLevel) scales length: Light is one pulse at
// half length (a double pulse collapses to its longest half), Full plays the
// pattern as written. Here and not in mobile.js because toast() and
// confirmDialog() buzz too; mobile.js re-exports it.
const REDUCED_MQ = window.matchMedia('(prefers-reduced-motion: reduce)');
const HAPTIC_KEY = 'curatarr_haptics';
export const HAPTIC_LEVELS = ['off', 'light', 'full'];
// The named feels: a tap (tabs, toggles, opening a disclosure), a confirm
// (sending, adopting), a warning (a destructive confirm, an error).
const HAPTIC_KINDS = {tick: 6, light: 8, medium: 15, warn: [20, 40, 30]};

export function hapticLevel() {
  try {
    const v = localStorage.getItem(HAPTIC_KEY);
    return HAPTIC_LEVELS.includes(v) ? v : 'light';
  } catch (_) {
    return 'light';
  }
}

export function setHapticPref(level) {
  try { localStorage.setItem(HAPTIC_KEY, level); } catch (_) { /* private mode: this session only */ }
}

export function haptic(pattern = 'light') {
  if (REDUCED_MQ.matches || !navigator.vibrate) return;
  const level = hapticLevel();
  if (level === 'off') return;
  if (typeof pattern === 'string') pattern = HAPTIC_KINDS[pattern] ?? HAPTIC_KINDS.light;
  if (level === 'light') {
    const pulses = Array.isArray(pattern) ? pattern.filter((_, i) => i % 2 === 0) : [pattern];
    pattern = Math.max(4, Math.round(Math.max(...pulses) / 2));
  }
  try { navigator.vibrate(pattern); } catch (_) {}
}

// ── MOTION ──────────────────────────────────────────────────────────────────
// Swap what is on screen inside a View Transition where the browser has one
// (a crossfade + rise, see app.css); a plain call elsewhere and under
// reduced motion. Without the API fn runs synchronously; with it, a frame
// later — the returned promise settles once fn has run, either way.
export function withTransition(fn) {
  if (!document.startViewTransition || REDUCED_MQ.matches || document.hidden) { fn(); return Promise.resolve(); }
  const root = document.documentElement;
  root.classList.add('vt');
  try {
    const t = document.startViewTransition(fn);
    t.finished.finally(() => root.classList.remove('vt'));
    return t.updateCallbackDone.catch(() => {});
  } catch (_) {
    root.classList.remove('vt');
    fn();
    return Promise.resolve();
  }
}

// Numbers and dates in the user's language, not the browser's: the one they
// write to the curator in (/api/auth/status "locale", services/user_language).
// A German browser read "4.321GB" next to the curator's "1,234 GB".
let _locale;
export function setLocale(tag) { _locale = tag || undefined; setNumberLocale(_locale); }
export const loc = () => _locale;

// A download's count (a run with unit "bytes"): "4.2 of 19.0 GB", under a
// gigabyte "212 of 523 MB".
export function sizeText(run) {
  if (run?.unit !== 'bytes' || !(run.total > 0)) return '';
  if (run.total < 1e9) {
    const mb = b => Math.round(b / 1e6).toLocaleString(loc());
    return t('activity.size_of_mb', {done: mb(run.processed || 0), total: mb(run.total)});
  }
  const gb = b => (b / 1e9).toLocaleString(loc(), {minimumFractionDigits: 1, maximumFractionDigits: 1});
  return t('activity.size_of', {done: gb(run.processed || 0), total: gb(run.total)});
}

// A number that counts up to n instead of jumping (stat boxes). Ease-out
// over ms; reduced motion and an unchanged value write it straight away.
export function countTo(el, n, ms = 600) {
  if (!el) return;
  const from = parseInt(el.textContent.replace(/\D/g, ''), 10) || 0;
  if (from === n || REDUCED_MQ.matches || document.hidden) { el.textContent = n.toLocaleString(loc()); return; }
  const t0 = performance.now();
  const step = t => {
    const p = Math.min(1, (t - t0) / ms), e = 1 - Math.pow(1 - p, 4);
    el.textContent = Math.round(from + (n - from) * e).toLocaleString(loc());
    if (p < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

// A failed api() call throws the raw response body as e.message -- for a
// FastAPI error that's a JSON blob like {"detail":"..."}. Pull the human
// part out instead of dumping that JSON straight into the UI.
export function _errMsg(e) {
  try {
    const j = JSON.parse(e?.message || '');
    // A refusal by key (services/i18n.UserError): drawn here in the UI's
    // language, the server's text where this frontend lacks the key.
    if (j?.key) { const s = t(j.key, j.vars || {}); if (s !== j.key) return s; }
    if (j?.detail) return typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail);
  } catch {}
  // A proxy's own error page (a gateway timeout page) came back as the
  // message: its HTML would fill an error box.
  if (/^\s*<(!doctype|html|head|body)\b/i.test(e?.message || '')) return t('common.server_slow');
  return e?.message || t('common.something_wrong');
}
// Standard "this view failed to load" block: reuses the .loading slot's
// layout but marks it as an error, and always offers a way back in instead
// of leaving the view stuck on a bare "Loading…" forever. `retry` is the
// attribute text from act(): _errHtml(e, act('loadUsers')).
export function _errHtml(e, retry) {
  const button = retry ? `<br><button class="mt-8 btn btn-secondary btn-sm" ${retry}>${th('common.retry')}</button>` : '';
  return `<p class="load-err">${SVG_WARN} ${th('common.load_failed', {error: _errMsg(e)})}</p>${button}`;
}

// Shared poster/cover-art thumbnail. Every card that puts a title next to
// a small image (library rows, add-new results, recs, deletion proposals)
// used to hand-roll this with slightly different sizes and a slightly
// different "no image" fallback (an empty box, a "?" box, or nothing at
// all, depending which one you were looking at). One helper now owns the
// sizing, the proxyImg() routing, and the music round-crop.
export function _posterImg(url, w, h, isMusic) {
  const radius = '4px';
  const shape = isMusic ? ' poster-square' : '';
  if (!url) {
    return `<div class="poster-ph" data-style="width:${w}px;height:${h}px;border-radius:${radius};font-size:${Math.round(w*0.4)}px">?</div>`;
  }
  // TMDB carries its size as a path segment (.../t/p/w92/xyz.jpg) --
  // swapping just that segment gets a sharper (or smaller) variant of the
  // exact same image, whatever size the backend happens to send today.
  // The browser picks from `sizes` vs its real viewport/DPR -- no manual
  // screen-size branching built here, same URL trick works once the
  // backend's own w92->w500 fix (see recommendations.py) lands too.
  const sizeMatch = url.match(/\/(w\d+)\//);
  const srcset = sizeMatch
    ? ['w185', 'w342', 'w500', 'w780'].map(sz => `${esc(proxyImg(url.replace(sizeMatch[1], sz)))} ${sz.slice(1)}w`).join(', ')
    : '';
  const srcsetAttr = srcset ? ` srcset="${srcset}" sizes="${w}px"` : '';
  return `<img src="${esc(proxyImg(url))}"${srcsetAttr} alt="" class="poster-img${shape}" loading="lazy" decoding="async" data-style="width:${w}px;height:${h}px;border-radius:${radius}" ${actOn('load', 'posterLoaded', EL)} ${actOn('error', 'hideOnError', EL)}>`;
}

// A poster arrived: fade it in (its frame stops shimmering, see app.css) and
// lend the card its average colour as an ambient light. One 8×8 canvas for
// every poster — a grid of cards must not allocate a 2D context each. The
// posters come through proxyImg (same origin), so the canvas is readable; a
// foreign one taints it, getImageData throws, and the card stays untinted.
let _tintCtx = null;
export function posterLoaded(img) {
  if (!img || img.classList.contains('is-loaded')) return;
  img.classList.add('is-loaded');
  const card = img.closest('.card');
  if (!card || img.naturalWidth < 2) return;
  try {
    if (!_tintCtx) {
      const c = document.createElement('canvas');
      c.width = c.height = 8;
      _tintCtx = c.getContext('2d', {willReadFrequently: true});
    }
    _tintCtx.clearRect(0, 0, 8, 8);
    _tintCtx.drawImage(img, 0, 0, 8, 8);
    const d = _tintCtx.getImageData(0, 0, 8, 8).data;
    let r = 0, g = 0, b = 0;
    for (let i = 0; i < d.length; i += 4) { r += d[i]; g += d[i + 1]; b += d[i + 2]; }
    const n = d.length / 4;
    card.style.setProperty('--poster-tint', `rgb(${Math.round(r / n)}, ${Math.round(g / n)}, ${Math.round(b / n)})`);
    card.classList.add('has-tint');
  } catch (_) { /* tainted or undecodable: no tint */ }
}

// ── UI GRAMMAR HELPERS ──────────────────────────────────────────────────────
// One implementation per job — toast, modal, confirm, overflow menu, pager,
// button state, badge counts, empty states, times. Views compose these and
// build no overlay, alert() or prompt() of their own
// (tests/test_frontend_hygiene.py ratchets the old mechanisms to zero).

export function _mount(id) {
  let el = document.getElementById(id);
  if (!el) { el = document.createElement('div'); el.id = id; document.body.appendChild(el); }
  return el;
}

// toast(text, kind, {title, ms, actions:[{label, primary, onClick}]}) — bottom
// right, newest last, click dismisses. kind: info | success | danger | amber
// ('error' is accepted as danger). The same text is not repeated within 5 s.
// A toast with actions stays until one of them resolves (onClick may return
// false to keep it open). Errors (danger) and opts.sticky stay until
// dismissed — an error that leaves before it is read was never reported.
// Toasts are for outcomes of something the user just did; a background
// job's failure belongs in a banner on its view and its Activity card.
const _toastRecent = new Map();
/** Run `fn` once the page has loaded - at once if it already has. i18n.js
 *  awaits its dictionaries at import, so every module that imports it can
 *  finish after the load event: a bare `window.onload = …` then never ran,
 *  and the page stayed on the Setup overlay. */
export function onPageLoad(fn) {
  if (document.readyState === 'complete') fn();
  else window.addEventListener('load', () => fn(), {once: true});
}

export function toast(text, kind = 'info', opts = {}) {
  const stack = _mount('toast-stack');
  if (kind === 'error') kind = 'danger';
  const key = `${kind}|${text}`, now = Date.now();
  if (!opts.actions && _toastRecent.get(key) > now - 5000) return null;
  _toastRecent.set(key, now);
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  if (kind === 'danger') haptic('warn');
  el.setAttribute('role', kind === 'danger' ? 'alert' : 'status');
  el.setAttribute('aria-live', kind === 'danger' ? 'assertive' : 'polite');
  el.innerHTML = (opts.actions?.length ? '' : `<button type="button" class="toast-close" aria-label="${th('common.dismiss')}">×</button>`) +
    (opts.title ? `<div class="toast-title">${esc(opts.title)}</div>` : '') + `<div>${esc(text)}</div>` +
    (opts.actions?.length ? `<div class="toast-actions">${opts.actions.map((a, i) =>
      `<button type="button" class="btn btn-sm ${a.primary ? 'btn-primary' : 'btn-secondary'}" data-i="${i}">${esc(a.label)}</button>`).join('')}</div>` : '');
  const close = () => { if (el.parentNode) el.remove(); };
  if (opts.actions?.length) {
    el.classList.add('has-actions');   // a question is never evicted by later toasts
    el.querySelectorAll('.toast-actions button').forEach(b => b.onclick = ev => {
      ev.stopPropagation();
      const a = opts.actions[Number(b.dataset.i)];
      Promise.resolve(a.onClick?.(el)).then(r => { if (r !== false) close(); });
    });
  } else {
    el.onclick = close;
    if (!(opts.sticky ?? kind === 'danger')) setTimeout(close, opts.ms || 3500);
  }
  const plain = () => [...stack.children].filter(t => !t.classList.contains('has-actions'));
  while (plain().length >= 4) plain()[0].remove();
  stack.appendChild(el);
  return el;
}

// openModal({title, body, foot, size: 'narrow'|'wide', danger, onClose}) → {el, close}
// One layer: opening a second modal replaces the first. Escape, the backdrop
// and the X all close it; the first control gets focus. body/foot are HTML.
// Moved state._modal to state
// Focus goes back where it came from on close: the control that opened the
// modal (kept across a replacement, so a confirm opened from a modal returns
// to the first opener) — keyboard and screen-reader users used to land on
// <body> at the top of the page.
export function openModal(o = {}) {
  const opener = state._modal ? state._modal.opener : document.activeElement;
  _closeModal(false);
  const root = _mount('modal-root');
  root.innerHTML = `<div class="modal ${o.size || ''}${o.danger ? ' danger' : ''}" role="dialog" aria-modal="true" aria-label="${escAttr(o.title || '')}">
      <div class="modal-head"><h3>${esc(o.title || '')}</h3><button type="button" class="modal-close" aria-label="${th('common.close')}" ${act('closeModal')}>×</button></div>
      <div class="modal-body">${o.body || ''}</div>
      ${o.foot ? `<div class="modal-foot">${o.foot}</div>` : ''}
    </div>`;
  root.classList.add('open');
  root.onclick = ev => { if (ev.target === root) closeModal(); };
  const el = root.firstElementChild;
  state._modal = {el, onClose: o.onClose, opener};
  // A body with nothing to fill and no enabled button (a countdown confirm)
  // still takes focus: the X, so Tab starts inside the dialog.
  const first = el.querySelector('.modal-body input:not([type=hidden]), .modal-body select, .modal-body textarea, .modal-foot button:not([disabled])')
    || el.querySelector('.modal-close');
  if (first) setTimeout(() => first.focus(), 0);
  return {el, close: closeModal};
}

// Focus trap for whichever dialog is open: Tab and Shift+Tab cycle inside
// it, and a Tab pressed while focus sits outside (on <body> after a click on
// the backdrop, or a dialog that did not focus itself) lands on its first
// control. The app's keydown listener calls it for every Tab.
const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
export function trapFocus(ev, box) {
  if (ev.key !== 'Tab' || !box) return;
  const items = [...box.querySelectorAll(FOCUSABLE)].filter(n => !n.hidden && n.getClientRects().length);
  const at = document.activeElement;
  if (!items.length) { ev.preventDefault(); return; }
  const first = items[0], last = items[items.length - 1];
  if (!box.contains(at)) { ev.preventDefault(); (ev.shiftKey ? last : first).focus(); }
  else if (ev.shiftKey && at === first) { ev.preventDefault(); last.focus(); }
  else if (!ev.shiftKey && at === last) { ev.preventDefault(); first.focus(); }
}
// The open dialog: openModal's, else a page-level one (the onboarding
// overlay) — any visible role="dialog" aria-modal="true".
export function activeDialog() {
  if (state._modal?.el?.isConnected) return state._modal.el;
  return [...document.querySelectorAll('[role="dialog"][aria-modal="true"]')].find(d => d.getClientRects().length) || null;
}
// Focus into a page-level dialog when it opens (openModal does its own).
export function focusDialog(box) {
  const first = box && [...box.querySelectorAll(FOCUSABLE)].find(n => !n.hidden && n.getClientRects().length);
  if (first) first.focus();
}
export function closeModal() { _closeModal(true); }
function _closeModal(restoreFocus) {
  const root = document.getElementById('modal-root');
  const m = state._modal;
  state._modal = null;
  if (root) { root.classList.remove('open'); root.innerHTML = ''; }
  if (m?.onClose) { try { m.onClose(); } catch (_) {} }
  // Not when a replacement is opening, and not when onClose already opened
  // another modal (a confirm chained off this one keeps the focus it took).
  const back = m?.opener;
  if (restoreFocus && !state._modal && back && back !== document.body && back.isConnected && typeof back.focus === 'function') {
    try { back.focus(); } catch (_) {}
  }
}

// confirmDialog({title, body, confirmLabel, cancelLabel, danger, countdown,
//                reason: {label, placeholder, value},
//                check: {label, hint, checked}}) → Promise<{ok, reason, checked}>
// Every destructive action goes through here. countdown: N keeps the confirm
// button disabled for N seconds ("Delete (3)") — the deliberate pause the
// delete flow always had. reason renders a free-text field whose value comes
// back trimmed (Curatarr learns from it). check renders one opt-in checkbox
// (unticked unless check.checked) for a variant of the same decision — Keep's
// "Protect permanently", Delete's "Block re-import" — so the choice stays
// one dialog, not two.
export function confirmDialog(o = {}) {
  return new Promise(resolve => {
    let timer = null, done = false;
    const label = o.confirmLabel || t('common.confirm');
    const finish = ok => {
      if (done) return;
      done = true;
      if (timer) clearInterval(timer);
      const reason = (document.getElementById('confirm-reason')?.value || '').trim();
      const checked = !!document.getElementById('confirm-check')?.checked;
      closeModal();
      resolve({ok, reason, checked});
    };
    const reasonHtml = o.reason
      ? `<label class="stack mt-12 fs-12 t2" for="confirm-reason">${esc(o.reason.label || t('common.reason_optional'))}
           <input id="confirm-reason" class="w-full input" placeholder="${escAttr(o.reason.placeholder || '')}" value="${escAttr(o.reason.value || '')}"></label>`
      : '';
    const checkHtml = o.check
      ? `<label class="row mt-12 fs-13" for="confirm-check"><input type="checkbox" id="confirm-check"${o.check.checked ? ' checked' : ''}> ${esc(o.check.label)}</label>${o.check.hint ? `<div class="fs-12 t3 mt-4">${esc(o.check.hint)}</div>` : ''}`
      : '';
    openModal({
      title: o.title || t('common.are_you_sure'), size: 'narrow', danger: !!o.danger,
      body: `${o.body || ''}${reasonHtml}${checkHtml}${o.countdown ? `<div class="confirm-count" id="confirm-count">${o.countdown}</div>` : ''}`,
      foot: `<button type="button" class="btn btn-secondary row-end" id="confirm-cancel">${esc(o.cancelLabel || t('common.cancel'))}</button>
             <button type="button" class="btn ${o.danger ? 'btn-danger' : 'btn-primary'}" id="confirm-ok"${o.countdown ? ' disabled' : ''}>${esc(label)}${o.countdown ? ` (${o.countdown})` : ''}</button>`,
      onClose: () => finish(false),
    });
    const okBtn = document.getElementById('confirm-ok');
    document.getElementById('confirm-cancel').onclick = () => finish(false);
    okBtn.onclick = () => { if (o.danger) haptic('warn'); finish(true); };
    document.getElementById('confirm-reason')?.addEventListener('keydown', ev => { if (ev.key === 'Enter' && !okBtn.disabled) finish(true); });
    if (o.countdown) {
      let s = o.countdown;
      const cd = document.getElementById('confirm-count');
      timer = setInterval(() => {
        s -= 1;
        if (cd) cd.textContent = s > 0 ? String(s) : '';
        okBtn.textContent = s > 0 ? `${label} (${s})` : label;
        if (s <= 0) { clearInterval(timer); timer = null; okBtn.disabled = false; }
      }, 1000);
    }
  });
}

// menuHtml([{label, call, href, danger, title, attrs, sep}], label) — the
// "More" overflow behind a row's visible actions. `call` is the inline
// handler (rows are string templates; `this` is the menu item, so pass data
// through `attrs`, e.g. attrs: 'data-pid="7"'); `href` renders a link.
// o.size 'md': the trigger matches full-size toolbar buttons (a view's
// toolbar); the default is the row size.
// o.size 'md': a toolbar-sized button. o.align 'start': the list opens from
// the button's left edge, for a menu that can sit at the left of its row
// (a toolbar that wraps on a phone); the default opens leftwards from the
// right edge, for menus at the end of a card or row.
export function menuHtml(items, label = t('common.more'), o = {}) {
  const list = (items || []).filter(Boolean);
  if (!list.length) return '';
  return `<span class="menu${o.align === 'start' ? ' menu-start' : ''}"><button type="button" class="btn btn-secondary${o.size === 'md' ? '' : ' btn-sm'}" aria-haspopup="true" aria-expanded="false" ${act('toggleMenu', EL)}>${esc(label)} ▾</button><div class="menu-list" role="menu">${list.map(it =>
    it.sep ? '<div class="menu-sep"></div>'
    : it.href ? `<a class="menu-item${it.danger ? ' danger' : ''}" role="menuitem" href="${escAttr(it.href)}" target="_blank" rel="noopener"${it.title ? ` title="${escAttr(it.title)}"` : ''}>${esc(it.label)}</a>`
    : `<button type="button" class="menu-item${it.danger ? ' danger' : ''}" role="menuitem" ${it.action || ''}${it.attrs ? ' ' + it.attrs : ''}${it.title ? ` title="${escAttr(it.title)}"` : ''}>${esc(it.label)}</button>`).join('')}</div></span>`;
}
export function toggleMenu(btn) {
  const menu = btn.closest('.menu');
  const wasOpen = menu.classList.contains('open');
  closeMenus();
  if (!wasOpen) menu.classList.add('open');
  btn.setAttribute('aria-expanded', String(!wasOpen));
}
// Every way a menu closes (Escape, an outside click, picking an item, opening
// another) goes through here, so its button never keeps saying
// aria-expanded="true" over a closed list. Pass one menu to close only that.
export function closeMenus(only = null) {
  const menus = only ? [only] : [...document.querySelectorAll('.menu.open')];
  for (const m of menus) {
    m.classList.remove('open');
    m.querySelector('[aria-haspopup]')?.setAttribute('aria-expanded', 'false');
  }
}

// pagerHtml({offset, limit, total, page}) — "1–50 of 800 · Prev · Next";
// `page(o)` returns the attribute text that loads offset o, e.g.
// o => act('loadKbItems', cat, states, o). Nothing renders when everything
// fits on one page.
export function pagerHtml(p) {
  const total = Number(p.total || 0), limit = Number(p.limit || 50), offset = Number(p.offset || 0);
  if (offset === 0 && total <= limit) return '';
  const from = total ? offset + 1 : 0, to = Math.min(offset + limit, total);
  return `<div class="pager"><span>${th('common.range_of', {from: from.toLocaleString(loc()), to: to.toLocaleString(loc()), total: total.toLocaleString(loc())})}</span><span class="row-end"></span>
    <button type="button" class="btn btn-secondary btn-sm"${offset <= 0 ? ' disabled' : ''} ${p.page(Math.max(0, offset - limit))}>${th('common.prev')}</button>
    <button type="button" class="btn btn-secondary btn-sm"${to >= total ? ' disabled' : ''} ${p.page(offset + limit)}>${th('common.next')}</button></div>`;
}

// btnBusy(btn, label) / btnDone(btn, label, {revertMs, keepDisabled}) — the
// pressed button tells its own story; everything beyond it goes to toast().
export function btnBusy(btn, label = '…') {
  if (!btn) return;
  if (btn.dataset.label === undefined) btn.dataset.label = btn.textContent;
  btn.disabled = true;
  btn.setAttribute('aria-busy', 'true');
  btn.textContent = label;
}
export function btnDone(btn, label, o = {}) {
  if (!btn) return;
  btn.textContent = label ?? btn.dataset.label ?? btn.textContent;
  btn.disabled = !!o.keepDisabled;
  btn.removeAttribute('aria-busy');
  if (o.revertMs) setTimeout(() => { btn.textContent = btn.dataset.label ?? btn.textContent; btn.disabled = false; }, o.revertMs);
}

// setBadge(id, n) — count bubbles (#kb-badge, #tasks-badge, tab counts):
// hidden at 0, capped at 999+.
export function setBadge(id, n) {
  const el = document.getElementById(id);
  if (!el) return;
  n = Number(n) || 0;
  el.textContent = n > 999 ? '999+' : String(n);
  el.hidden = !(n > 0);
}

// setPulse(id, source, on) — a pulse dot that several sources may switch
// on (this tab's own request, the server's task stream): it shows while
// ANY source holds it, so the two never fight over the display.
const _pulseSources = new Map();
export function setPulse(id, source, on) {
  const set = _pulseSources.get(id) || new Set();
  if (on) set.add(source); else set.delete(source);
  _pulseSources.set(id, set);
  const el = document.getElementById(id);
  if (el) el.hidden = !set.size;
}
export function pulseHeldBy(id, source) {
  return !!_pulseSources.get(id)?.has(source);
}

// emptyHtml(html, ctaLabel, ctaAction, {good}) — one sentence (HTML, the caller
// escapes), at most one action; ctaAction is the attribute text from act().
// good: the empty state is the happy case.
// Tab rows (.cat-tabs / .arr-tabs of .cat-tab / .arr-tab buttons) tell a
// screen reader which tab is chosen: role="tablist", role="tab" and
// aria-selected from the .active class every view already sets. Only
// Activity said so. Cheap: called after a tab click
// and on view changes.
export function syncTabRoles(root = document) {
  for (const list of root.querySelectorAll('.cat-tabs, .arr-tabs')) {
    list.setAttribute('role', 'tablist');
    for (const tab of list.querySelectorAll(':scope > .cat-tab, :scope > .arr-tab')) {
      tab.setAttribute('role', 'tab');
      tab.setAttribute('aria-selected', String(tab.classList.contains('active')));
    }
    // One Tab stop per row, on the chosen tab; the arrows move along it.
    const tabs = [...list.querySelectorAll(':scope > [role="tab"]')];
    const stop = tabs.find(x => x.classList.contains('active')) || tabs.find(x => !x.hidden);
    for (const tab of tabs) tab.tabIndex = tab === stop ? 0 : -1;
  }
}

// Arrow keys, Home and End move focus along a tab row (WAI-ARIA tabs,
// manual activation: Enter or Space picks the tab, as the button already
// does). Activity's own row has its handler and is left to it.
export function tabRowKey(ev) {
  const keys = ['ArrowRight', 'ArrowLeft', 'Home', 'End'];
  if (!keys.includes(ev.key) || ev.altKey || ev.ctrlKey || ev.metaKey) return;
  const list = ev.target.closest?.('.cat-tabs, .arr-tabs');
  if (!list || list.classList.contains('act-tabs') || ev.target.parentElement !== list) return;
  const tabs = [...list.querySelectorAll(':scope > [role="tab"]')].filter(x => !x.hidden);
  const i = tabs.indexOf(ev.target);
  if (i < 0) return;
  const j = ev.key === 'Home' ? 0 : ev.key === 'End' ? tabs.length - 1
    : (i + (ev.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
  ev.preventDefault();
  tabs[j].focus();
}

// skeletonHtml(label, {kind, n}) — the shape of what is loading, shimmering
// like a poster that has not arrived: 'cards' (recommendations, deletions),
// 'rows' (lists), 'tiles' (Wrap-Up). The label stays for screen readers and
// as a line under it. A bare italic "Loading…" made every first open look
// unfinished.
// One line about work in progress (scanning, searching, still running):
// the plain-text label is escaped here. A list or cards about to appear
// take skeletonHtml instead, the shape of what comes.
export function loadingHtml(label) {
  return `<p class="loading" role="status" aria-live="polite">${esc(label || '')}</p>`;
}
export function skeletonHtml(label, o = {}) {
  const kind = o.kind || 'cards';
  const n = o.n || (kind === 'rows' ? 6 : kind === 'tiles' ? 4 : 3);
  const one = kind === 'cards'
    ? '<div class="sk-card"><div class="sk sk-poster"></div><div class="sk-lines"><div class="sk sk-line w-60"></div><div class="sk sk-line"></div><div class="sk sk-line w-80"></div></div></div>'
    : kind === 'tiles' ? '<div class="sk sk-tile"></div>'
    : '<div class="sk sk-row"></div>';
  return `<div class="skeleton sk-${kind}" role="status" aria-live="polite">${one.repeat(n)}
    <p class="fs-12 t3 mt-8">${esc(label || '')}</p></div>`;
}

// o.mark: the brand mark above the text, for a first-run empty state (a
// fresh install's History and Knowledge Base) - the app's first screens
// carried no mark at all. o.primary: the action is
// the next step, not an aside.
export function emptyHtml(html, ctaLabel, ctaAction, o = {}) {
  const btn = o.primary ? 'btn btn-primary' : 'btn btn-secondary btn-sm';
  return `<div class="empty${o.good ? ' good' : ''}${o.mark ? ' empty-first' : ''}" role="status">${o.mark ? _markHtml() : ''}<p>${html}</p>${ctaLabel ? `<button type="button" class="${btn}" ${ctaAction || ''}>${esc(ctaLabel)}</button>` : ''}</div>`;
}
function _markHtml() {
  const tpl = globalThis.document?.getElementById('brand-mark')?.content?.firstElementChild;
  if (!tpl) return '';
  const m = tpl.cloneNode(true);
  m.setAttribute('class', 'brand-logo empty-mark');
  m.setAttribute('aria-hidden', 'true');
  m.removeAttribute('role');
  m.removeAttribute('aria-label');
  return m.outerHTML;
}

// A server time: one without a zone is UTC (the server keeps every clock in
// UTC), where a bare Date() would read it as this browser's local time.
export function parseTs(v) {
  if (typeof v === 'string' && /\d[T ]\d\d:\d\d/.test(v) && !/(Z|[+-]\d\d:?\d\d)$/.test(v)) v = v.replace(' ', 'T') + 'Z';
  return new Date(v);
}

// _fmtRel(iso) → "in 3 d" / "2 h ago"; pair it with _fmtAbs(iso) in title=.
export function _fmtRel(iso) {
  if (!iso) return '';
  const at = parseTs(iso).getTime();     // not "t": that is the UI's words, t()
  if (isNaN(at)) return '';
  const d = at - Date.now(), a = Math.abs(d);
  if (a < 60e3) return t('time.now');
  const [n, u] = a < 3600e3 ? [Math.round(a / 60e3), 'min'] : a < 86400e3 ? [Math.round(a / 3600e3), 'h'] : [Math.round(a / 86400e3), 'd'];
  return t(d > 0 ? 'time.in' : 'time.ago', {n, unit: t(`time.unit.${u}`)});
}
export function _fmtAbs(iso) { const dt = parseTs(iso); return isNaN(dt.getTime()) ? '' : dt.toLocaleString(loc()); }

// setStatus(el, text, kind) — the inline status next to a Save / Test button
// (kind: ok | err | busy | none). Extra classes on the element survive.
export function setStatus(el, text, kind) {
  if (!el) return;
  el.classList.remove('ok', 'err', 'busy');
  if (kind) el.classList.add(kind);
  el.textContent = text;
}

// trackDirty(form, saveBtn) — the Save button of a card is disabled until a
// field in its form changes (Sonarr's "No changes / Save changes" rule); the
// caller re-renders after a save, which re-arms it.
export function trackDirty(form, saveBtn) {
  if (!form || !saveBtn) return;
  saveBtn.disabled = true;
  const arm = () => { saveBtn.disabled = false; };
  form.addEventListener('input', arm);
  form.addEventListener('change', arm);
}

// A failed check's words (services/i18n.failed): its key in the UI's
// language, else the server's own text.
export function resultError(r) {
  return r?.error_i18n ? word(r.error_i18n) : (r?.error || '');
}

// One shape for every "Test connection" result: connected + version, or the
// error, plus the privacy warning the arr test may carry.
export function _showTestResult(span, r) {
  if (!span) return;
  setStatus(span, r.ok ? `${t('setup.connected')}${r.version ? ' · ' + word(r.version) : ''}` : (resultError(r) || t('common.failed')), r.ok ? 'ok' : 'err');
  if (r.privacy_warning) span.insertAdjacentHTML('beforeend', `<div class="fs-11 t-amber mt-4">${SVG_WARN} ${esc(word(r.privacy_warning))}</div>`);
}

// ── UTILS ─────────────────────────────────────────────────────────────────────
// Quotes too: esc() lands inside quoted attributes (title="${esc(...)}")
// often enough that a text-only escape lets a " in library metadata break
// out of the attribute. &quot; and &#39; render as the same glyphs in text.
export function esc(s){return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');}

// The one way untrusted HTML (model output rendered through marked) reaches
// innerHTML. DOMPurify's defaults keep data-* attributes, and app.js
// dispatches any registered action named in data-action / data-on-<event>
// (error in the capture phase, so <img src=x data-on-error=...> fires with no
// click at all). Data attributes are off wholesale; the hook also strips the
// dispatcher's own attributes by name, so turning data-* back on for some
// other reason cannot reopen the hole.
const _DISPATCH_ATTR = /^data-(action|on-|args)/i;
let _purifyHooked = false;
export function sanitizeHtml(html) {
  if (!_purifyHooked) {
    DOMPurify.addHook('uponSanitizeAttribute', (_node, data) => {
      if (_DISPATCH_ATTR.test(data.attrName)) data.keepAttr = false;
    });
    _purifyHooked = true;
  }
  return DOMPurify.sanitize(html, {ALLOW_DATA_ATTR: false});
}

export function renderMarkdown(md) { return sanitizeHtml(marked.parse(md)); }

// ── data-style: the one road for a COMPUTED style. The CSP allows no inline
// style (style-src 'self'): an inline style attribute in
// markup or a template is refused by the browser, el.style.* from script is not.
// Static styles are classes; a template puts a computed width, size or
// colour into data-style, and this applies it once the node is in the
// document (the observer sees every insertion, innerHTML included).
// Untrusted HTML cannot ride it: the sanitizer drops every data-* attribute.
export function hydrateStyles(root = document) {
  const nodes = root.querySelectorAll ? Array.from(root.querySelectorAll('[data-style]')) : [];
  if (root.matches && root.matches('[data-style]')) nodes.unshift(root);
  for (const el of nodes) {
    for (const decl of el.dataset.style.split(';')) {
      const i = decl.indexOf(':');
      if (i > 0) el.style.setProperty(decl.slice(0, i).trim(), decl.slice(i + 1).trim());
    }
    delete el.dataset.style;   // applied once; a re-render brings a fresh value
  }
}
// Phones show a .tbl.tbl-cards as stacked rows, each cell captioned by its
// column: the caption is the <th> above it, copied into data-label here so
// a template states each heading once and the two can never drift apart.
// A cell that already names itself, the .cell-primary title and a colspan
// row keep what they have.
export function labelTables(root = document) {
  const tables = root.querySelectorAll ? Array.from(root.querySelectorAll('table.tbl.tbl-cards')) : [];
  if (root.matches && root.matches('table.tbl.tbl-cards')) tables.unshift(root);
  for (const t of tables) {
    const heads = Array.from(t.querySelectorAll('thead th'), th => th.textContent.trim());
    for (const tr of t.querySelectorAll('tbody tr')) {
      Array.from(tr.children).forEach((td, i) => {
        if (td.colSpan > 1 || td.classList.contains('cell-primary') || td.hasAttribute('data-label') || !heads[i]) return;
        td.setAttribute('data-label', heads[i]);
      });
    }
  }
}

// A poster already in the cache can finish before its load listener sees
// it; anything inserted complete is marked loaded here so none sits at
// opacity 0.
function _settleCachedPosters(root) {
  const imgs = root.querySelectorAll ? root.querySelectorAll('img.poster-img:not(.is-loaded)') : [];
  for (const img of imgs) if (img.complete && img.naturalWidth > 0) posterLoaded(img);
}

if (typeof MutationObserver !== 'undefined' && typeof document !== 'undefined') {
  new MutationObserver(muts => {
    for (const m of muts) for (const n of m.addedNodes) {
      if (n.nodeType !== 1) continue;
      hydrateStyles(n);
      labelTables(n);
      _settleCachedPosters(n);
    }
  }).observe(document.documentElement, {childList: true, subtree: true});
}

// Pass 97: image proxy front-end helper.
//
// Rewrites any non-same-origin http(s) URL to /api/image/proxy?src=<encoded>.
// Same-origin and non-http(s) URLs (data:, blob:, relative paths) are
// returned unchanged.
//
// FAIL-CLOSED design (security hardening): we used to keep a hostname
// whitelist here too and pass unknown hosts through raw. That was
// fail-OPEN — if the backend ever returned an image URL from a host
// the frontend hadn't been updated to know about, the browser would
// connect directly and leak the user's IP + Referer. Flipping to
// "always proxy" means an unknown host triggers a backend 403 instead
// of a silent leak. The existing ``<img onerror>`` hides the broken
// image, so the worst-case UX is a missing poster — never a leak.
//
// The backend (src/routers/image_proxy.py) remains the single source
// of truth for the host whitelist.
export function proxyImg(rawUrl) {
  if (!rawUrl) return '';
  try {
    const u = new URL(rawUrl, window.location.origin);
    // Only proxy http(s); skip data URIs, blob URLs, etc.
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return rawUrl;
    // Same-origin / relative — never proxy.
    if (u.origin === window.location.origin) return rawUrl;
    // Everything else → through the proxy (fail-closed).
    return '/api/image/proxy?src=' + encodeURIComponent(rawUrl);
  } catch (_) {
    return rawUrl;   // unparseable → return as-is, let <img onerror> hide it
  }
}

// HTML-attribute-safe escape: also handles " and ' (and backtick) so the
// value can be safely interpolated into a data-* attribute or any other
// quoted attribute context. Use this instead of `esc(...).replace(/"/g,'&quot;')`
// chains, and instead of `JSON.stringify(...).replace(/"/g,'&quot;')` for
// embedding objects (encode the JSON string with escAttr instead).
export function escAttr(s){
  return esc(s)
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
    .replace(/`/g, '&#96;');
}

// A link from server data for an href: http(s) or a same-site path, attribute-escaped;
// anything else (javascript:, data:) becomes "#".
export function safeUrl(u){
  try {
    const p = new URL(String(u ?? ''), location.href).protocol;
    return p === 'http:' || p === 'https:' ? escAttr(String(u)) : '#';
  } catch { return '#'; }
}


// Template handler mechanism: the two tokens the dispatcher (app.js) replaces
// at run time — EL becomes the element carrying the attribute, EVENT the event.
export const EL = '$el';
export const EVENT = '$event';

// Handler attributes for templates: act(name, ...args) renders data-action
// (click) with the args as JSON in data-args; actOn(event, name, ...args)
// renders data-on-<event> with its own data-args-<event>, so one element can
// carry a click handler and any number of event handlers, each with its own
// arguments (one shared data-args would keep only the first — the parser drops
// duplicate attributes). Pass raw values, never esc() them. Without args the
// dispatcher calls the function with no arguments — never with the element
// implicitly.
export function act(name, ...args) {
  const base = `data-action="${name}"`;
  if (!args.length) return base;
  return `${base} data-args="${escAttr(JSON.stringify(args))}"`;
}

export function actOn(event, name, ...args) {
  const base = `data-on-${event}="${name}"`;
  if (!args.length) return base;
  return `${base} data-args-${event}="${escAttr(JSON.stringify(args))}"`;
}

// Keyboard activation for div[role=button] rows: Enter or Space acts like a click.
export function keyActivate(event, el) {
  if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); el.click(); }
}

// A failed image is asked for twice more: the server may have been too busy
// to fetch it in time. After that it disappears instead of showing the
// broken-image glyph; its frame stops shimmering and stays a placeholder.
const POSTER_RETRY_MS = [5000, 20000];
export function hideOnError(el) {
  const tries = Number(el.dataset.tries || 0);
  if (tries < POSTER_RETRY_MS.length) {
    el.dataset.tries = tries + 1;
    // Spread out, so a page of cards does not ask all at once again.
    setTimeout(() => {
      if (!el.isConnected) return;
      const {src, srcset} = el;
      if (srcset) el.srcset = srcset;
      el.src = src;             // the same address still starts a new load
    }, POSTER_RETRY_MS[tries] + Math.random() * 2000);
    return;
  }
  el.style.display = 'none';
  el.closest('.glow-interactive')?.classList.add('is-broken');
}
