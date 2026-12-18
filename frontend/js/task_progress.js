// ── TASK PROGRESS ─────────────────────────────────────────────────────────────
// The chat's live progress (turn_progress.js) for the pages' long waits:
// recommendations, a Wrap-Up, a library search. One panel with the amber
// mark, the current step and its time, Cancel, and the steps underneath.
// A background run reports itself as an Activity card (task_monitor); push
// takes that card as it comes from the task stream or a status poll, and
// turns it into steps: each new line the run logs is the next step.
import { t } from './i18n.js';
import { thinkingIndicator } from './brand.js';
import { turnProgress } from './turn_progress.js';

const DONE = new Set(['completed', 'warning', 'partial']);
const ENDED = new Set(['cancelled', 'skipped']);

// panel(container, {onCancel, stall}): the panel replaces the container's
// content. ``stall``: seconds per step id before "taking longer than usual"
// (a run's step is "task"; one lane of recommendations takes minutes).
export function progressPanel(container, { onCancel, stall } = {}) {
  const panel = document.createElement('div');
  panel.className = 'turn-panel';
  panel.setAttribute('aria-live', 'off');
  panel.appendChild(thinkingIndicator());
  container.replaceChildren(panel);
  const p = turnProgress(panel, { onCancel, stall });
  let ended = null;

  // A run (an Activity card): queued, running with its last log line,
  // then its outcome. Returns the outcome once it has ended, else null.
  function pushRun(run) {
    if (ended || !run) return ended;
    const o = run.outcome || 'running';
    if (o === 'queued') {
      p.push({ step: 'queue', state: 'wait', status: t('activity.waiting_slot') });
      return null;
    }
    if (o === 'running') {
      const last = run.logs?.slice(-1)[0]?.msg || run.message || t('activity.working');
      const phase = run.phased && run.total > 0
        ? `${t('activity.step_of', { n: Math.min((run.processed || 0) + 1, run.total), total: run.total })} · ` : '';
      p.push({ step: 'task', state: 'run', status: phase + last });
      return null;
    }
    if (o === 'failed') p.push({ step: 'task', state: 'fail', status: run.error || run.summary || t('chat.stream.no_response') });
    else if (DONE.has(o)) p.push({ step: 'task', state: 'done' });
    ended = ENDED.has(o) ? 'cancelled' : o;
    p.stop();
    return ended;
  }

  return {
    push: p.push,
    pushRun,
    stop: () => { ended = ended || 'stopped'; p.stop(); },
    get failed() { return p.failed; },
    get ended() { return ended; },
    el: panel,
  };
}

// A short wait (a connection test): the caller's own "Testing…" line until
// ``delay`` ms have passed, then the panel with its time and Cancel. Returns
// what ``work`` returns, or CANCELLED when the user stopped waiting (the
// request itself still ends on the server; its answer is dropped).
export const CANCELLED = Symbol('cancelled');
export async function withProgress(container, status, work, { delay = 700, stall = { task: 20 } } = {}) {
  let panel = null, settled = false, stopWaiting;
  const cancelled = new Promise(r => { stopWaiting = r; });
  const timer = setTimeout(() => {
    if (settled || !container?.isConnected) return;
    panel = progressPanel(container, { stall, onCancel: () => stopWaiting(CANCELLED) });
    panel.push({ step: 'task', state: 'run', status });
  }, delay);
  try {
    return await Promise.race([work(), cancelled]);
  } finally {
    settled = true;
    clearTimeout(timer);
    panel?.stop();
  }
}
