"""
Curatarr — fitting a prompt into the context window on purpose.

Ollama does not refuse an over-long prompt: it truncates it silently, from
the front, and the system prompt is what goes first (chat.py measured it).
So the prompt has to fit BEFORE it is sent, and when it does not, we choose
what goes — the least valuable context, in a stated order — instead of
Ollama choosing the most valuable.

Token counts are estimates unless the caller hands in the model's own
counter (services/token_count, the chat does). ~4 chars/token (the old
watchdog's figure) undercounts German, CJK and punctuation-dense metadata;
3.2 errs toward fitting for most of it - it still undercounts CJK and
emoji and overcounts English data blocks. Ollama's ``prompt_eval_count`` (llm_errors.check_generation) is the
after-the-fact check of the same number.
"""
from __future__ import annotations

from dataclasses import dataclass

CHARS_PER_TOKEN = 3.2
# Chat-template wrapping per message (role headers, turn markers).
_TEMPLATE_TOKENS = 64

_FENCE_OPEN = "<<<UNTRUSTED_SOURCE:"
_FENCE_CLOSE = "<<<END_UNTRUSTED_SOURCE>>>"
_TRIM_MARK = " …[trimmed]"


def est_tokens(text: str) -> int:
    return int(len(text or "") / CHARS_PER_TOKEN) + 1


def budget_for(num_ctx: int, num_predict: int, system_text: str = "") -> int:
    """Tokens left for the variable part of a prompt once the answer's room
    and the fixed system text are paid for."""
    return num_ctx - num_predict - est_tokens(system_text) - _TEMPLATE_TOKENS


@dataclass
class Section:
    """One block of a prompt. ``priority`` 0 is never touched (the title, who
    watched it, what the owner said); higher numbers go first. ``min_chars``
    is how far a big block may be trimmed before it is dropped outright; a
    section without one (a single line: tech, dialogue, a signal) is kept
    whole or dropped whole — half a line is noise."""
    key: str
    text: str
    priority: int
    min_chars: int = 0


def _close_fences(text: str) -> str:
    """A trimmed fenced block must still end with its END marker, or the rest
    of the prompt reads as untrusted data — or worse, the data as prompt."""
    missing = text.count(_FENCE_OPEN) - text.count(_FENCE_CLOSE)
    return text + ("\n" + _FENCE_CLOSE) * max(0, missing)


def _trim(text: str, max_chars: int) -> str:
    """Cut to at most ``max_chars`` INCLUDING what the cut adds back — the
    visible mark, a re-closed fence, the line terminator — at a word
    boundary. Shorter than its own overhead, the section is dropped."""
    if len(text) <= max_chars:
        return text
    # Sections are newline-terminated lines and blocks; keep the terminator
    # so the next section's label still starts a line.
    nl = "\n" if text.endswith("\n") else ""
    overhead = len(_TRIM_MARK) + len(nl) + (len(_FENCE_CLOSE) + 1) * text.count(_FENCE_OPEN)
    room = max_chars - overhead
    if room <= 0:
        return ""
    cut = text[:room]
    cut = cut.rsplit(" ", 1)[0] if " " in cut else cut
    # A cut that landed inside a marker would leave half a marker behind.
    for marker in (_FENCE_OPEN, _FENCE_CLOSE):
        for i in range(1, len(marker)):
            if cut.endswith(marker[:i]):
                cut = cut[:-i]
                break
    return _close_fences(cut.rstrip() + _TRIM_MARK) + nl


def fit(sections: list[Section], budget_tokens: int) -> tuple[str, list[str]]:
    """Join ``sections`` in their given order, trimming or dropping the
    least important ones until the estimate fits ``budget_tokens``.

    Returns (text, keys trimmed or dropped). Priority-0 sections are never
    touched; if they alone exceed the budget the result is over budget, and
    the caller's pre-flight check (or Ollama's own count) reports it."""
    kept = {s.key: s.text for s in sections}
    touched: list[str] = []
    expendable = sorted((s for s in sections if s.priority > 0),
                        key=lambda s: -s.priority)

    def total() -> int:
        # The joined text, as the caller will measure it — a sum of
        # per-section estimates overcounts one rounding per section.
        return est_tokens("".join(kept.values()))

    def over_chars() -> int:
        return int((total() - budget_tokens) * CHARS_PER_TOKEN) + 1

    # Pass 1, least important first: drop single lines, trim blocks down to
    # their floor.
    for s in expendable:
        if total() <= budget_tokens:
            break
        current = kept[s.key]
        if not current:
            continue
        if not s.min_chars:
            kept[s.key] = ""
            touched.append(s.key)
            continue
        target = max(len(current) - over_chars(), s.min_chars)
        if target >= len(current):
            continue
        kept[s.key] = _trim(current, target)
        touched.append(s.key)
    # Pass 2: still over — drop whole sections, floors included.
    for s in expendable:
        if total() <= budget_tokens:
            break
        if kept[s.key]:
            kept[s.key] = ""
            if s.key not in touched:
                touched.append(s.key)
    return "".join(kept[s.key] for s in sections if kept[s.key]), touched


def fit_messages(messages: list[dict], budget_tokens: int,
                 count=None) -> tuple[list[dict], int]:
    """Drop the OLDEST history turns until a chat fits.

    System messages and the final message (the user's current turn) always
    stay, and nothing is reordered. Turns go oldest-first; an answer whose
    question was just dropped goes with it, so the model never reads a reply
    to nothing. ``count``: the model's own token counter (services/
    token_count), else the estimate. Returns (messages, dropped)."""
    count = count or est_tokens

    def total(ms):
        return sum(count(m.get("content") or "") + 4 for m in ms)

    out = list(messages)
    dropped = 0
    while total(out) > budget_tokens:
        # The earliest droppable turn: not a system message, not the last.
        idx = next((i for i, m in enumerate(out[:-1]) if m.get("role") != "system"), None)
        if idx is None:
            break
        out.pop(idx)
        dropped += 1
        if (idx < len(out) - 1 and out[idx].get("role") == "assistant"):
            out.pop(idx)
            dropped += 1
    return out, dropped


def fit_chat(build_system, history: list[dict], user_text: str, budget_tokens: int,
             sheds: tuple = (), count=None) -> tuple[list[dict], int, tuple]:
    """A chat turn that fits and still shows the model its own last answer.

    ``fit_messages`` drops the oldest turns, and with a big system prompt it
    dropped ALL of them: a deletion talk's follow-up was answered by a model
    that had not seen what it said a turn ago, so it argued twice after the
    user softened their stance and it walked back what it had just conceded
    (most follow-ups dropped several messages).

    ``build_system(**overrides)`` returns the system text; ``sheds`` are the
    overrides to try in order, each leaving out more background (library
    items, then memories). The first one that keeps the last answer wins; the
    turns older than that still go oldest-first. When even the leanest system
    text leaves no room for the whole answer, its head goes in, cut to fit -
    where a reply states its position. ``count`` as in fit_messages.
    Returns (messages, dropped, the names left out)."""
    count = count or est_tokens
    at = next((i for i in range(len(history) - 1, -1, -1)
               if history[i].get("role") == "assistant"), None)
    last = history[at] if at is not None else None
    tried = ({},) + tuple(sheds)
    for i, shed in enumerate(tried):
        system = {"role": "system", "content": build_system(**shed)}
        msgs = [system, *history, {"role": "user", "content": user_text}]
        fitted, dropped = fit_messages(msgs, budget_tokens, count)
        if last is None:
            # A first turn has no answer to keep, but its system text can
            # still be over: shed background until it fits. It used to go
            # out as it was, and Ollama cuts an over-long prompt at the
            # front - the rules.
            if sum(count(m.get("content") or "") + 4 for m in fitted) <= budget_tokens:
                return fitted, dropped, tuple(shed)
            continue
        if any(m is last for m in fitted):
            return fitted, dropped, tuple(shed)
    if last is None:
        return fitted, dropped, tuple(shed)
    question = history[at - 1:at] if at and history[at - 1].get("role") == "user" else []
    now = {"role": "user", "content": user_text}
    room = budget_tokens - sum(count(m.get("content") or "") + 4
                               for m in (system, now, *question)) - 4
    if room < 80:
        return fitted, dropped, tuple(shed)
    text = last.get("content") or ""
    chars = int(room * CHARS_PER_TOKEN)
    head = _trim(text, chars)
    while head and count(head) > room:          # an exact count can be denser than 3.2
        chars = int(chars * 0.85)
        head = _trim(text, chars)
    return ([system, *question, {**last, "content": head}, now],
            len(history) - len(question) - 1, tuple(shed))


def keep_tail(text: str, budget_tokens: int, marker: str = "[earlier turns omitted]\n\n") -> str:
    """The newest part of a transcript that fits: what was said last is what
    a debate settled on."""
    max_chars = int(budget_tokens * CHARS_PER_TOKEN)
    if len(text) <= max_chars:
        return text
    tail = text[-(max_chars - len(marker)):]
    # Start at a turn boundary rather than mid-sentence when one is near.
    cut = tail.find("\n\n")
    if 0 <= cut < len(tail) // 4:
        tail = tail[cut + 2:]
    return marker + tail
