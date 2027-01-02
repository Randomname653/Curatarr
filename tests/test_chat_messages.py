"""The messages a chat turn sends to the model, by what goes in and what
comes out: which block ends up where in both prompt layouts, and what is left
out when the host's window is too small.

The prompt builder and the fitting are the real ones; the token counter is
one token a character, so a window can be set to the token.

    python tests/test_chat_messages.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import logging

import src.services.chat_messages as chat_messages
import src.services.chat_prompt as chat_prompt
import src.services.chat_timing as chat_timing
from src.services.chat_background import Background
from src.services.ollama_hosts import OllamaHost

PREDICT = 500
WORDS = "is it good?"
settings = chat_messages.settings
HISTORY = [{"role": "user", "content": "OLD-Q " + "q" * 300}, {"role": "assistant", "content": "OLD-A " + "a" * 300},
           {"role": "user", "content": "LAST-Q"}, {"role": "assistant", "content": "LAST-A " + "z" * 300}]
BACK = Background(taste="TASTE-T", library="LIBRARY-L " + "l" * 1000, conversation=HISTORY,
                  memories="MEMORY-M " + "m" * 1000, language="de", pillars="PILLARS-P",
                  tonight="TONIGHT-N", voice="elite")
TURN = {"title": "Film A", "discussion": "DISCUSSION-D", "record": "RECORD-R", "app_help": "HELP-H",
        "ui_lang": "en"}
# The builder's own names for the same turn.
BLOCKS = {"voice": "elite", "user_lang": "de", "ui_lang": "en", "taste_context": "TASTE-T",
          "memory_context": BACK.memories, "rag_context": BACK.library, "discuss_block": "DISCUSSION-D",
          "active_title": "Film A", "pillar_framework": "PILLARS-P", "hidden_metadata_context": "RECORD-R",
          "tonight_context": "TONIGHT-N", "app_help": "HELP-H"}


def turn(num_ctx=10 ** 6, *, layout="classic", back=BACK, count=len, **over):
    """(messages, the log, the clock's phases)."""
    records = []
    grab = logging.Handler(logging.INFO)
    grab.emit = records.append
    logger = chat_messages.logger
    saved, level = settings.CHAT_PROMPT_LAYOUT, logger.level
    clock = chat_timing.TurnClock()
    token = chat_timing.current_clock.set(clock)
    logger.addHandler(grab)
    logger.setLevel(logging.INFO)
    settings.CHAT_PROMPT_LAYOUT = layout
    try:
        messages = chat_messages.messages_for(
            WORDS, back, host=OllamaHost("http://main:11434", "large", num_ctx), predict=PREDICT,
            count=count, **{**TURN, **over})
    finally:
        settings.CHAT_PROMPT_LAYOUT = saved
        logger.removeHandler(grab)
        logger.setLevel(level)
        chat_timing.current_clock.reset(token)
    return messages, [(r.levelno, r.getMessage()) for r in records], list(clock.phases)


def size(messages):
    return sum(len(m["content"]) + 4 for m in messages)


def window(tokens):
    """The host window that leaves ``tokens`` for the prompt."""
    return tokens + PREDICT + 64 + 1        # template, and the estimate's one for no system text


def built(layout, **over):
    return chat_prompt.build_prompt_parts(layout=layout, **{**BLOCKS, **over})


# ── everything fits ─────────────────────────────────────────────────────────

messages, log, phases = turn()
check("classic: all blocks in the system message, then the talk, then the member's words",
      messages == [{"role": "system", "content": built("classic")[0]}, *HISTORY,
                   {"role": "user", "content": WORDS}], messages)
check("classic: the model still reads that it executes nothing in the library",
      chat_prompt.NO_LIBRARY_ACTIONS_RULE in messages[0]["content"])
check("nothing left out, nothing logged", log == [], log)
check("the turn's clock books it as the fitting", phases == ["fit"], phases)

system, context = built("cache")
messages, log, _ = turn(layout="cache")
check("cache: what changes by the message rides in front of the member's words",
      messages == [{"role": "system", "content": system}, *HISTORY,
                   {"role": "user", "content": chat_prompt.with_context(context, WORDS)}] and context != "",
      messages)
check("cache: nothing logged", log == [], log)
noted = BACK._replace(note="NOTE-N")
for layout in ("classic", "cache"):
    last = turn(layout=layout, back=noted)[0][-1]["content"]
    check(f"{layout}: a note stands in front of the words, marked as Curatarr's, once",
          last.endswith(WORDS) and last.count(chat_prompt.CONTEXT_OPEN) == 1
          and last.index("NOTE-N") < last.index(chat_prompt.CONTEXT_CLOSE), last[-300:])
check("an unknown layout is the classic one", turn(layout="no such")[0] == turn()[0])
check("the first message of a thread: system and words",
      [m["role"] for m in turn(back=BACK._replace(conversation=[]))[0]] == ["system", "user"])

# ── the window is too small ─────────────────────────────────────────────────

FULL = size(turn()[0])
NEEDED = FULL - size(HISTORY[:2])          # without the older exchange


def left(names, num_ctx):
    return (logging.INFO, f"[chat] left out {names} to keep the last answer in the {num_ctx}-token window")


def dropped(n, num_ctx):
    return (logging.INFO, f"[chat] dropped the {n} oldest history message(s) to fit the {num_ctx}-token window")


def same_but(messages, talked, **over):
    return messages == [{"role": "system", "content": built("classic", **over)[0]}, *talked,
                        {"role": "user", "content": WORDS}]


at = window(FULL)
messages, log, _ = turn(at)
check("exactly full: everything stays", (len(messages), log) == (6, []), (len(messages), log))
messages, log, _ = turn(at - 1)
check("one token over: the oldest exchange goes, the blocks stay",
      same_but(messages, HISTORY[2:]) and log == [dropped(2, at - 1)], log)

LIBRARY, MEMORY = {"rag_context": ""}, {"rag_context": "", "memory_context": ""}
at = window(NEEDED - len(BACK.library))
messages, log, _ = turn(at)
check("the last answer would go: the library items go instead, the memories stay",
      same_but(messages, HISTORY[2:], **LIBRARY) and log == [left("rag_context", at), dropped(2, at)], log)
at = window(NEEDED - len(BACK.library) - len(BACK.memories))
messages, log, _ = turn(at)
check("still too small: the memories go as well",
      same_but(messages, HISTORY[2:], **MEMORY)
      and log == [left("memory_context and rag_context", at), dropped(2, at)], log)

for names, gone in (("rag_context", LIBRARY), ("memory_context and rag_context", MEMORY)):
    system, context = built("cache", **gone)
    whole = [{"content": f"{system}\n\n{context}"}, *HISTORY[2:], {"content": WORDS}]
    at = window(size(whole))
    messages, log, _ = turn(at, layout="cache")
    check(f"cache: {names} left out of the member's turn too, its context counted",
          messages == [{"role": "system", "content": system}, *HISTORY[2:],
                       {"role": "user", "content": chat_prompt.with_context(context, WORDS)}]
          and log == [left(names, at), dropped(2, at)], (log, [m["content"][-300:] for m in messages]))

# Without the model's counter 3.2 characters are a token.
at = window(int(FULL / 3.2) + 64)
messages, log, _ = turn(at, count=None)
check("no counter: the estimate fits it", (len(messages), log) == (6, []), (len(messages), log))
check("the member's blocks are left as they were", BACK.conversation is HISTORY and len(HISTORY) == 4)
check.done()
