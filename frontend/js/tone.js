// The tone example (services/tone_examples): one invented member's question
// about an invented film, answered by the curator once in each voice, with
// each curator model, and kept in their own file (/examples/tone_examples.json:
// models → language → voice). Whichever models the file holds are shown: a
// new model is a new run of scripts/tone_examples.py, no code. The setup
// wizard shows the model the owner just picked; Settings → Account → Tone,
// the start card and the member onboarding show the model this install
// runs (the server's example_model). The start card "How should I talk to
// you?" is for anyone who never picked a voice; "Not now" hides it in this
// browser and keeps the default voice.
import { api } from './api.js';
import { t, th, uiLang } from './i18n.js';
import { act, esc, toast, haptic, _errMsg } from './ui.js';

export const VOICES = ['friendly', 'neutral', 'elite'];
const _LABEL = {friendly: 'account.tone_friendly', neutral: 'account.tone_neutral', elite: 'account.tone_sharp'};
export const voiceLabel = v => t(_LABEL[v] || 'account.tone_neutral');

const _DEFAULT = 'gemma4:31b';
let _models = {};             // the file's models, once loadToneExamples() resolved
let _loading = null;
let _installed = _DEFAULT;    // the server's example_model (curator-voice GET)
export function setExampleModel(m) { if (m) _installed = m; }

/** The file, fetched once; a missing or broken file shows no examples. */
export function loadToneExamples() {
  _loading ??= fetch('/examples/tone_examples.json', {cache: 'no-cache'})
    .then(r => (r.ok ? r.json() : {}))
    .then(d => { _models = d?.models || {}; })
    .catch(() => { _loading = null; });   // a later call asks again
  return _loading;
}

// The answer text in the UI's language (else English), '' when there is none.
const _text = (m, v) => _models[m]?.[uiLang()]?.[v] || _models[m]?.en?.[v] || '';
// The model whose answers stand for ``model``: its own, else the default's.
const _of = m => (m && VOICES.every(v => _text(m, v)) ? m : _DEFAULT);
const _ready = m => VOICES.every(v => _text(_of(m), v));

// An answer is plain text with the chat's **bold**; paragraphs by blank line.
function _answerHtml(text) {
  return text.split(/\n\s*\n/).map(p => `<p class="fs-12 lh-16 mt-4">${
    esc(p.trim()).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>').replace(/\n/g, '<br>')}</p>`).join('');
}
const _answer = (v, m) => _answerHtml(_text(_of(m), v));
const _question = () => `${th('tone.example.who')} ${th('common.quoted', {text: t('tone.example.ask')})}`;

/** The question, then ``voice``'s answer; "" until the file is loaded or
 *  when it has no answers. */
export function toneExampleHtml(voice, model = _installed) {
  if (!_ready(model)) return '';
  return `<div class="caps fs-10 t3">${th('tone.example.head')}</div>
    <p class="fs-12 t2 mt-4">${_question()}</p>
    ${_answer(voice, model)}
    <p class="fs-11 t3 mt-4">${th('tone.example.note')}</p>`;
}

/** The three voices as radio cards, with each answer when the file has
 *  them: the setup wizard's tone step and the member onboarding. Read the
 *  pick from input[name=``name``]:checked. */
export function tonePickerHtml(name, checked, model = _installed) {
  const ready = _ready(model);
  return `${ready ? `<p class="fs-13 t2 mb-8">${_question()}</p>` : ''}
    <div class="wiz-choices col" role="radiogroup" aria-label="${th('account.tone')}">
    ${VOICES.map(v => `<label class="wiz-choice">
      <input type="radio" name="${esc(name)}" value="${v}" ${v === checked ? 'checked' : ''}>
      <span class="wiz-choice-body"><b>${esc(voiceLabel(v))}</b>${ready ? _answer(v, model) : ''}</span>
    </label>`).join('')}
    </div>
    ${ready ? `<p class="fs-11 t3 mt-8">${th('tone.example.note')}</p>` : ''}`;
}

// ── the start card ──────────────────────────────────────────────────────────
const _HIDDEN = 'curatarr_voice_intro_hidden';
const _hidden = () => { try { return localStorage.getItem(_HIDDEN) === '1'; } catch { return false; } };

export async function loadVoiceIntro() {
  const el = document.getElementById('voice-panel');
  if (!el) return;
  if (_hidden()) { el.innerHTML = ''; return; }
  try {
    const [r] = await Promise.all([api('/api/users/me/curator-voice'), loadToneExamples()]);
    setExampleModel(r.example_model);
    if (r.picked || !_ready(_installed)) { el.innerHTML = ''; return; }
    el.innerHTML = `<div class="card moment-card">
      <div class="inline-flex gap-6 mb-4"><span class="mi-badge">${th('tone.intro.title')}</span></div>
      <p>${th('tone.intro.text')}</p>
      <p class="fs-12 t2 mt-10">${_question()}</p>
      ${VOICES.map(v => `<div class="mt-10">
        <div class="caps fs-10 t3">${esc(voiceLabel(v))}</div>
        ${_answer(v, _installed)}
        <button type="button" class="btn ${v === r.voice ? 'btn-primary' : 'btn-secondary'} btn-sm mt-4" ${act('pickVoiceIntro', v)}>${th('tone.intro.use', {tone: voiceLabel(v)})}</button>
      </div>`).join('')}
      <div class="flex gap-8 flex-wrap mt-10">
        <button type="button" class="btn btn-ghost btn-sm" ${act('hideVoiceIntro')}>${th('common.not_now')}</button>
      </div></div>`;
  } catch { el.innerHTML = ''; } // best-effort nicety: Settings → Account has the switch
}

export async function pickVoiceIntro(voice) {
  haptic('light');
  try {
    await api('/api/users/me/curator-voice', 'POST', {voice});
    toast(t('tone.intro.saved', {tone: voiceLabel(voice)}), 'success');
    const el = document.getElementById('voice-panel');
    if (el) el.innerHTML = '';
    (document.querySelector('#landing button, #landing a[href]') || document.getElementById('chat-input'))?.focus();
  } catch (e) {
    toast(_errMsg(e), 'danger');
  }
}

export function hideVoiceIntro() {
  try { localStorage.setItem(_HIDDEN, '1'); } catch { /* private mode: hidden for this view only */ }
  const el = document.getElementById('voice-panel');
  if (el) el.innerHTML = '';
  (document.querySelector('#landing button, #landing a[href]') || document.getElementById('chat-input'))?.focus();
}
