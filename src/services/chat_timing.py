"""
Curatarr - where a chat turn spends its time before the first word

One log line per turn: the preparation phases before the request goes to
Ollama, the wait for the GPU slot, Ollama's own load / prompt / generation
timings, and how much of this turn's prompt starts exactly like the last
turn's in the same thread.

That last number is the one the prompt cache cares about: Ollama (llama.cpp)
only re-reads a prompt from the first character that differs from the
previous request on the slot, so a block that changes every turn near the
top of the system prompt makes the model read the whole history again.
It is computed here from the text alone, so it can be read without a GPU,
and Ollama's own prompt_eval_count next to it shows what the cache actually
kept.

Measurement only: nothing here changes what a turn does. The log names the
section of the system prompt where the difference starts (its heading, app
text), never what the user wrote.
"""

from __future__ import annotations

import re
import time
from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable, Optional

from src.services.prompt_budget import est_tokens

# Last prompt per user:thread, in memory only. Bounded: one prompt is tens of
# kilobytes, and a thread nobody writes in again just ages out.
_LAST_PROMPT: "OrderedDict[str, str]" = OrderedDict()
_MAX_THREADS = 64

# A heading in the system prompt: "RELEVANT LIBRARY ITEMS:", "[MEMORIES]",
# "CRITICAL BEHAVIOR RULES:". Read only to name where a difference starts.
_HEADING = re.compile(r"^\s*(\[[A-Z][A-Z0-9 _\-]{2,}\]|[A-Z][A-Z0-9 _\-]{3,}:)", re.M)


class TurnClock:
    """Marks between the phases of one turn. ``mark(name)`` books the time
    since the previous mark under ``name``; a name marked twice adds up."""

    def __init__(self) -> None:
        self._t0 = time.perf_counter()
        self._last = self._t0
        self.phases: "OrderedDict[str, float]" = OrderedDict()
        self.extra: dict = {}

    def mark(self, name: str) -> None:
        now = time.perf_counter()
        self.phases[name] = self.phases.get(name, 0.0) + (now - self._last)
        self._last = now

    def since_start(self) -> float:
        return time.perf_counter() - self._t0


# The turn's clock for code the chat router calls into (the discussion block
# builder): marks there split the router's own phases without passing the
# clock through every signature.
current_clock: ContextVar[Optional[TurnClock]] = ContextVar("chat_turn_clock", default=None)


def mark(name: str) -> None:
    """Mark on the running turn's clock; a no-op outside a chat turn."""
    clock = current_clock.get()
    if clock is not None:
        clock.mark(name)


def _serialize(messages: list) -> list[tuple[str, str]]:
    return [(m.get("role") or "", m.get("content") or "") for m in messages]


def _heading_before(text: str, offset: int) -> str:
    """The last heading at or before ``offset`` in ``text``, or "(top)"."""
    found = "(top)"
    for m in _HEADING.finditer(text, 0, max(0, offset) + 1):
        if m.start() > offset:
            break
        found = m.group(1).strip()[:40]
    return found


def prefix_reuse(key: str, messages: list) -> dict:
    """Compare this turn's prompt with the last one stored under ``key`` and
    store this one. Returns the share of characters that start the same, and
    where the first difference is: message index, role, and for a system
    message the heading of the section it falls in. ``first`` is True when
    there was nothing to compare with."""
    cur = _serialize(messages)
    flat_cur = "".join(r + "\x00" + c + "\x01" for r, c in cur)
    prev_flat = _LAST_PROMPT.pop(key, None)
    _LAST_PROMPT[key] = flat_cur
    while len(_LAST_PROMPT) > _MAX_THREADS:
        _LAST_PROMPT.popitem(last=False)

    total = len(flat_cur)
    if prev_flat is None:
        return {"first": True, "same_chars": 0, "total_chars": total}

    # Longest common prefix, in chars.
    n = min(len(prev_flat), total)
    i = 0
    # Compare in blocks first: the prompts run to tens of kilobytes.
    step = 4096
    while i + step <= n and prev_flat[i:i + step] == flat_cur[i:i + step]:
        i += step
    while i < n and prev_flat[i] == flat_cur[i]:
        i += 1

    out = {"first": False, "same_chars": i, "total_chars": total,
           "identical": i == total == len(prev_flat)}
    # Which message the difference falls in.
    pos = 0
    for idx, (role, content) in enumerate(cur):
        size = len(role) + 1 + len(content) + 1
        if i < pos + size:
            out["msg_index"] = idx
            out["msg_role"] = role
            in_content = i - pos - len(role) - 1
            if role == "system" and in_content >= 0:
                out["section"] = _heading_before(content, in_content)
            break
        pos += size
    return out


def _fmt_reuse(r: Optional[dict]) -> str:
    if not r:
        return "prefix n/a"
    if r.get("first"):
        return "prefix: first turn seen in this thread"
    if r.get("identical"):
        return "prefix: identical to the last turn"
    pct = 100.0 * r["same_chars"] / max(1, r["total_chars"])
    where = f"msg {r.get('msg_index', '?')} ({r.get('msg_role', '?')})"
    if r.get("section"):
        where += f", section {r['section']}"
    return f"prefix: {pct:.0f}% same as the last turn, first difference in {where}"


def _ns(v) -> float:
    return (v or 0) / 1e9


def summary(clock: TurnClock, *, reuse: Optional[dict] = None,
            done: Optional[dict] = None, counted_tokens: Optional[int] = None) -> str:
    """The one log line for a turn. ``done`` is Ollama's final stream chunk."""
    parts = []
    prep = sum(v for k, v in clock.phases.items() if not k.startswith("stream:"))
    phases = ", ".join(f"{k} {v:.2f}" for k, v in clock.phases.items()
                       if not k.startswith("stream:") and v >= 0.005)
    parts.append(f"prep {prep:.2f} s ({phases or 'nothing measurable'})")
    q = clock.phases.get("stream:queue")
    if q is not None:
        parts.append(f"queue {q:.2f} s")
    first = clock.extra.get("first_word_s")
    if first is not None:
        parts.append(f"first word {first:.2f} s after the request")
    if done:
        new = done.get("prompt_eval_count")
        load = _ns(done.get("load_duration"))
        pe = _ns(done.get("prompt_eval_duration"))
        txt = f"load {load:.2f} s, prompt {pe:.2f} s"
        if new is not None:
            txt += f" for {new} new tokens"
            if counted_tokens:
                txt += f" of ~{counted_tokens}"
            if pe > 0:
                txt += f" ({new / pe:.0f} t/s)"
        parts.append(txt)
        ec, ed = done.get("eval_count"), _ns(done.get("eval_duration"))
        if ec and ed > 0:
            parts.append(f"wrote {ec} tokens at {ec / ed:.1f} t/s")
    parts.append(_fmt_reuse(reuse))
    parts.append(f"turn {clock.since_start():.2f} s")
    return "[chat] timing: " + "; ".join(parts)


@dataclass(frozen=True)
class PromptSize:
    """What a turn's messages weigh. ``counted``: with the model's own
    vocabulary, else the tokens are an estimate."""
    chars: int
    system_chars: int
    tokens: int
    counted: bool

    def near(self, window: int, predict: int) -> bool:
        """Input and answer share the window: a prompt this close to its part
        leaves an answer that breaks off."""
        return self.tokens > (window - predict) * 0.9

    def line(self, window: int, predict: int) -> str:
        """The log line; near the limit it names the window, so an answer that
        breaks off has its cause in the log."""
        near = self.near(window, predict)
        text = (f"[chat] prompt size{'' if near else ':'} {self.chars} chars "
                f"({self.tokens} {'tokens' if self.counted else 'tokens estimated'}; "
                f"system={self.system_chars}, history+user={self.chars - self.system_chars})")
        if near:
            text += (f" — near the {window}-token window minus {predict} predict; "
                     "expect squeezed generation")
        return text


def prompt_size(messages: list, count: Optional[Callable[[str], int]]) -> PromptSize:
    """Measure ``messages`` with the model's own ``count``, or estimate."""
    sizes = [(role, len(text), (count or est_tokens)(text) + 4) for role, text in _serialize(messages)]
    return PromptSize(chars=sum(n for _, n, _ in sizes),
                      system_chars=sum(n for role, n, _ in sizes if role == "system"),
                      tokens=sum(t for _, _, t in sizes), counted=count is not None)


def read_line(done: dict, *, counted_tokens: int, window: int, predict: int,
              first_word_s: float, url: str) -> str:
    """Ollama's own count of the prompt next to ours (the check on the window),
    and what the first word waited for."""
    return (f"[chat] Ollama read {done.get('prompt_eval_count')} prompt tokens "
            f"(counted {counted_tokens}, window {window} minus {predict} predict); "
            f"first word after {first_word_s:.1f} s (load {_ns(done.get('load_duration')):.1f} s, "
            f"prompt {_ns(done.get('prompt_eval_duration')):.1f} s) on {url}")


def dev_numbers(done: dict) -> dict:
    """The closing numbers the dev switch shows under a reply."""
    return {"ollama_read_tokens": done.get("prompt_eval_count"),
            "load_s": round(_ns(done.get("load_duration")), 1),
            "read_s": round(_ns(done.get("prompt_eval_duration")), 1),
            "write_s": round(_ns(done.get("eval_duration")), 1),
            "tokens_out": done.get("eval_count")}
