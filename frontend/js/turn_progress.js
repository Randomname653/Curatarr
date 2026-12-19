// ── TURN PROGRESS ─────────────────────────────────────────────────────────────
// What a chat turn is doing before its first word, live (services/
// turn_progress.py sends one frame per step change): one line with the
// current step and how long it has run, a Cancel button, and the list of
// steps with their times underneath. The list opens by itself when a step
// fails or runs longer than usual. The mark turns red only while the GPU
// works on this very prompt (read, write); every other step keeps it amber.
import { t } from './i18n.js';
import { setTurnGpu } from './brand.js';

// Seconds after which a running step reads "taking longer than usual". The
// GPU queue never does: it waits on someone named in its line. Writing streams.
const STALL_S = { context: 20, scan: 120, load: 90, read: 120 };
const GPU_STEPS = new Set(['read', 'write']);

const _el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};

export function fmtSeconds(s) {
  s = Math.max(0, Math.round(s));
  if (s < 60) return t('chat.progress.seconds', { n: s });
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

// One polite region for step changes and one alert region for failures,
// outside the reply (the reply is aria-busy until it is complete).
function _srRegion(id, role) {
  let n = document.getElementById(id);
  if (!n) {
    n = _el('div', 'sr-only');
    n.id = id;
    n.setAttribute('role', role);
    document.body.appendChild(n);
  }
  return n;
}
function _announce(text, alert = false) {
  const n = _srRegion(alert ? 'chat-sr-alert' : 'chat-sr-status', alert ? 'alert' : 'status');
  n.textContent = '';
  n.textContent = text;
}

function _devText(dev) {
  return Object.entries(dev || {}).map(([k, v]) => `${k}=${v}`).join(' · ');
}

export function turnProgress(bubble, { onCancel, stall } = {}) {
  const mark = bubble.querySelector('.thinking-mark');
  const box = bubble.appendChild(_el('div', 'turn-progress'));
  const line = box.appendChild(_el('div', 'turn-line'));
  const text = line.appendChild(_el('span', 'turn-text', t('chat.status.thinking')));
  const clock = line.appendChild(_el('span', 'turn-clock'));
  clock.setAttribute('aria-hidden', 'true');
  const slow = box.appendChild(_el('div', 'turn-slow'));
  slow.hidden = true;
  // No onCancel, no button: a step that cannot be stopped does not offer it.
  const cancel = _el('button', 'btn btn-sm btn-ghost turn-cancel', t('chat.progress.cancel'));
  cancel.type = 'button';
  cancel.addEventListener('click', () => onCancel?.());
  if (onCancel) box.appendChild(cancel);
  const details = box.appendChild(_el('details', 'turn-steps'));
  const summary = details.appendChild(_el('summary', null, t('chat.progress.steps')));
  const list = details.appendChild(_el('ol'));

  const t0 = Date.now();
  let cur = null, failed = null, stopped = false, steps = 0;

  const rowTime = r => r.li.querySelector('.turn-step-time');
  const close = (r, state) => {
    if (!r || r.closed) return;
    r.closed = true;
    r.li.dataset.state = state;
    rowTime(r).textContent = fmtSeconds((Date.now() - r.start) / 1000);
  };
  const setGpu = on => { mark?.classList.toggle('is-gpu', on); setTurnGpu(on); };
  const addRow = f => {
    const li = list.appendChild(_el('li', 'turn-step'));
    li.dataset.step = f.step;
    li.dataset.state = f.state;
    li.appendChild(_el('span', 'turn-step-text', f.status || ''));
    li.appendChild(_el('span', 'turn-step-time'));
    if (f.dev) li.appendChild(_el('code', 'turn-step-dev', _devText(f.dev)));
    steps += 1;
    summary.textContent = t('chat.progress.steps_n', { n: steps });
    return { step: f.step, state: f.state, text: f.status || '', start: Date.now(), li, closed: false };
  };

  const tick = () => {
    if (!cur || stopped) return;
    const s = (Date.now() - cur.start) / 1000;
    clock.textContent = fmtSeconds(s);
    rowTime(cur).textContent = fmtSeconds(s);
    const lim = stall?.[cur.step] ?? STALL_S[cur.step];
    if (lim && s > lim && cur.state === 'run' && slow.hidden) {
      slow.hidden = false;
      slow.textContent = t('chat.progress.slow');
      box.classList.add('is-slow');
      details.open = true;
      _announce(`${cur.text} — ${t('chat.progress.slow')}`);
    }
  };
  const timer = setInterval(tick, 1000);

  function push(f) {
    if (stopped || !f) return;
    if (!f.step) {                       // a plain status line (no live turn)
      if (f.status) push({ step: 'context', state: 'run', status: f.status });
      return;
    }
    if (f.dev && cur && cur.step === f.step) {
      const dev = cur.li.querySelector('.turn-step-dev') || cur.li.appendChild(_el('code', 'turn-step-dev'));
      dev.textContent = _devText(f.dev);
    }
    if (f.state === 'done' || f.state === 'fail') {
      if (cur && cur.step === f.step && f.state === 'fail' && f.status && f.status !== cur.text) {
        // Keep what was running (or waiting) and put the reason under it.
        close(cur, cur.state === 'wait' ? 'done' : 'fail');
        cur = null;
        close(addRow(f), 'fail');
      } else if (cur && cur.step === f.step) {
        if (f.status && f.status !== cur.text) cur.li.querySelector('.turn-step-text').textContent = f.status;
        close(cur, f.state);
        cur = null;
      } else if (f.state === 'fail' || f.status || f.dev) {
        const r = addRow(f);
        close(r, f.state);
      }
      if (f.state === 'fail') {
        failed = f.status || '';
        text.textContent = failed;
        line.classList.add('is-fail');
        clock.textContent = '';
        details.open = true;
        setGpu(false);
        _announce(failed, true);
      }
      return;
    }
    // run / wait: the same step again only refreshes its line (the GPU
    // queue repeats while it waits; its holder can change).
    if (cur && cur.step === f.step && cur.state === f.state) {
      if (!f.status || f.status === cur.text) return;
      text.textContent = f.status;
      if (f.step === 'queue') {          // the same wait, a new holder
        cur.text = f.status;
        cur.li.querySelector('.turn-step-text').textContent = f.status;
        return;
      }
      close(cur, 'done');                // the next thing in the same step
      cur = addRow(f);
      slow.hidden = true;
      box.classList.remove('is-slow');
      _announce(f.status);
      tick();
      return;
    }
    close(cur, 'done');
    cur = addRow(f);
    slow.hidden = true;
    box.classList.remove('is-slow');
    // A step failed and the turn goes on (a Reconsider check that could not
    // run, then the curator says so): the failure stays in the list only.
    failed = null;
    line.classList.remove('is-fail');
    box.dataset.step = f.step;
    box.dataset.state = f.state;
    text.textContent = f.status || t('chat.status.thinking');
    setGpu(GPU_STEPS.has(f.step));
    _announce(text.textContent);
    tick();
  }

  // The first word: the line goes, the list stays above the reply as a
  // closed "took 14 s · 5 steps" for whoever wants to look. Cancel moves
  // under the reply: writing can be stopped too, until stop() ends the turn.
  function handoff() {
    if (stopped) return null;
    if (cur?.step !== 'write') {
      close(cur, 'done');
      cur = addRow({ step: 'write', state: 'run', status: t('chat.status.writing') });
    }
    setGpu(true);
    if (onCancel) {
      // Re-parenting drops focus to <body>; a keyboard user sitting on Cancel keeps their place.
      const held = document.activeElement === cancel;
      bubble.after(cancel);
      if (held) cancel.focus();
    }
    box.remove();
    details.open = false;
    details.classList.add('is-past');
    summary.textContent = t('chat.progress.took', { time: fmtSeconds((Date.now() - t0) / 1000), n: steps });
    return details;
  }

  function stop() {
    if (stopped) return;
    stopped = true;
    clearInterval(timer);
    bubble.classList.add('turn-ended');   // the mark stops: nothing runs any more
    close(cur, failed == null ? 'done' : 'fail');
    cancel.remove();
    // A turn refused at its only step (the GPU lane closed): the line says
    // it all, a list repeating it says nothing.
    if (failed != null && steps <= 1) details.remove();
    setGpu(false);
  }

  return { push, handoff, stop, get failed() { return failed; } };
}
