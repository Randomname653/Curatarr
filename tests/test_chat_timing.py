"""services/chat_timing: the per-turn timing line and the prompt-prefix
comparison that predicts what Ollama's prompt cache can keep.

    python tests/test_chat_timing.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from src.services import chat_timing as ct

SYSTEM = ("You are the curator.\n\nAPP MAP: pages.\n\n"
          "RELEVANT LIBRARY ITEMS:\n{rag}\n\nCRITICAL BEHAVIOR RULES:\n1. be honest\n")


def _msgs(rag, history=(), user="hi"):
    out = [{"role": "system", "content": SYSTEM.format(rag=rag)}]
    out += [{"role": r, "content": c} for r, c in history]
    out.append({"role": "user", "content": user})
    return out


ct._LAST_PROMPT.clear()

# First turn of a thread: nothing to compare with.
r = ct.prefix_reuse("1:general", _msgs("A"))
check("first turn: nothing to compare", r["first"] is True and r["same_chars"] == 0)

# Same system prompt, the history grew: the difference is after the system
# prompt, so everything before the new turn could come from the cache.
r = ct.prefix_reuse("1:general", _msgs("A", [("user", "hi"), ("assistant", "hello")], "more"))
check("grown history: the difference is past the system prompt",
      r["msg_index"] == 2 and r["msg_role"] == "assistant" and "section" not in r, r)

# A block in the system prompt changed: named by its section heading.
r = ct.prefix_reuse("1:general", _msgs("B", [("user", "hi"), ("assistant", "hello")], "more"))
check("changed RAG block: named by its heading",
      r["msg_index"] == 0 and r.get("section") == "RELEVANT LIBRARY ITEMS:", r)
check("changed RAG block: only the part above it is the same",
      0 < r["same_chars"] < r["total_chars"] / 2, r)

# The identical prompt again.
r = ct.prefix_reuse("1:general", _msgs("B", [("user", "hi"), ("assistant", "hello")], "more"))
check("identical prompt", r.get("identical") is True, r)

# Threads and users are kept apart.
r = ct.prefix_reuse("2:general", _msgs("B"))
check("another user's thread starts fresh", r["first"] is True)

# A difference in the very first line has no heading above it.
r = ct.prefix_reuse("3:t", [{"role": "system", "content": "x" * 10}])
r = ct.prefix_reuse("3:t", [{"role": "system", "content": "y" * 10}])
check("difference at the top", r.get("section") == "(top)", r)

# Long prompts: the block-wise compare finds the exact offset.
long_a = "z" * 20000 + "A" + "q" * 100
long_b = "z" * 20000 + "B" + "q" * 100
ct.prefix_reuse("4:t", [{"role": "user", "content": long_a}])
r = ct.prefix_reuse("4:t", [{"role": "user", "content": long_b}])
check("long prompt: exact offset", r["same_chars"] == len("user\x00") + 20000, r)

# Bounded: old threads age out.
ct._LAST_PROMPT.clear()
for i in range(ct._MAX_THREADS + 10):
    ct.prefix_reuse(f"u:{i}", _msgs("A"))
check("bounded store", len(ct._LAST_PROMPT) == ct._MAX_THREADS)
check("the oldest thread aged out", "u:0" not in ct._LAST_PROMPT)

# The line: phases, queue, Ollama's own numbers, the prefix.
clock = ct.TurnClock()
clock.phases.update({"anchor": 0.30, "rag": 0.20, "tiny": 0.001, "stream:queue": 1.5})
clock.extra["first_word_s"] = 2.25
line = ct.summary(clock, reuse={"first": False, "same_chars": 50, "total_chars": 200,
                                "msg_index": 0, "msg_role": "system",
                                "section": "[MEMORIES]"},
                  done={"prompt_eval_count": 4000, "prompt_eval_duration": 2e9,
                        "load_duration": 1e8, "eval_count": 300, "eval_duration": 1e10},
                  counted_tokens=9000)
check("line: prep adds up the phases before the stream", "prep 0.50 s" in line, line)
check("line: phases under 5 ms are left out", "tiny" not in line, line)
check("line: the slot wait", "queue 1.50 s" in line, line)
check("line: first word", "first word 2.25 s" in line, line)
check("line: new tokens against the counted prompt",
      "4000 new tokens of ~9000 (2000 t/s)" in line, line)
check("line: generation speed", "wrote 300 tokens at 30.0 t/s" in line, line)
check("line: prefix share and section",
      "25% same as the last turn" in line and "section [MEMORIES]" in line, line)

line = ct.summary(ct.TurnClock(), reuse={"first": True}, done={})
check("line without Ollama numbers", line.startswith("[chat] timing: prep")
      and "first turn" in line and "wrote" not in line, line)

# What a prompt weighs: characters by role, tokens with four on top per message.
MSGS = [{"role": "system", "content": "s" * 320}, {"role": "user", "content": "u" * 32},
        {"role": "assistant", "content": None}, {}]
size = ct.prompt_size(MSGS, lambda text: 2 * len(text))
check("size: characters by role, the model's own count plus four a message",
      size == ct.PromptSize(chars=352, system_chars=320, tokens=720, counted=True), size)
size = ct.prompt_size(MSGS, None)
check("size: without a counter an estimate, and it says so",
      size == ct.PromptSize(chars=352, system_chars=320, tokens=101 + 11 + 1 + 1 + 16, counted=False), size)
check("size: no messages weigh nothing",
      ct.prompt_size([], len) == ct.PromptSize(chars=0, system_chars=0, tokens=0, counted=True))
check.table("size: near the window from nine tenths of the prompt's part on", [
    (f"{tokens} of 1000", tokens, near) for tokens, near in ((899, False), (900, False), (901, True))],
    lambda tokens: ct.PromptSize(1, 1, tokens, True).near(1200, 200))
check("size: the line of a prompt that fits",
      ct.PromptSize(352, 320, 900, True).line(1200, 200)
      == "[chat] prompt size: 352 chars (900 tokens; system=320, history+user=32)")
check("size: the line near the window names it",
      ct.PromptSize(352, 320, 901, False).line(1200, 200)
      == "[chat] prompt size 352 chars (901 tokens estimated; system=320, history+user=32)"
         " — near the 1200-token window minus 200 predict; expect squeezed generation")

# Ollama's closing line, for the log and for the dev switch.
DONE = {"prompt_eval_count": 1200, "load_duration": 156e7, "prompt_eval_duration": 64e7,
        "eval_duration": 214e7, "eval_count": 7}
AT = dict(counted_tokens=1100, window=4096, predict=512, first_word_s=2.26, url="http://main:11434")
check("closing: the log line",
      ct.read_line(DONE, **AT) == "[chat] Ollama read 1200 prompt tokens (counted 1100, window 4096 minus "
      "512 predict); first word after 2.3 s (load 1.6 s, prompt 0.6 s) on http://main:11434",
      ct.read_line(DONE, **AT))
check("closing: the dev switch's numbers",
      ct.dev_numbers(DONE) == {"ollama_read_tokens": 1200, "load_s": 1.6, "read_s": 0.6,
                               "write_s": 2.1, "tokens_out": 7}, ct.dev_numbers(DONE))
for name, bare in (("missing", {}), ("null", dict.fromkeys(DONE))):
    check(f"closing: {name} numbers are no time and no count",
          "read None prompt" in ct.read_line(bare, **AT) and "(load 0.0 s, prompt 0.0 s)" in ct.read_line(bare, **AT)
          and ct.dev_numbers(bare) == {"ollama_read_tokens": None, "load_s": 0.0, "read_s": 0.0,
                                       "write_s": 0.0, "tokens_out": None}, ct.dev_numbers(bare))

# Code the router calls into marks on the running turn's clock (contextvar),
# and does nothing outside a turn.
ct.mark("d:outside")
_c = ct.TurnClock()
_tok = ct.current_clock.set(_c)
ct.mark("d:verified")
ct.current_clock.reset(_tok)
ct.mark("d:after")
check("mark() books on the turn's clock only while it is set",
      list(_c.phases) == ["d:verified"], list(_c.phases))
_disc = open("src/services/chat_discuss.py", encoding="utf-8").read()
check("the discussion block builder splits its time into marks",
      all(f'_tmark("d:{n}")' in _disc for n in ("proposal+facts", "verified", "wikipedia+rest", "scan")))
_pi = open("src/services/protection_intent.py", encoding="utf-8").read()
check("the protection scan on the curator waits out most of the keep window, not seconds",
      "quiet_s=max(CURATOR_IDLE_KEEP_S - 60, 30)" in _pi and "quiet_s=3," not in _pi)

check.done()
