"""One reply read off the lines of Ollama's stream: what is shown as it
comes, what is saved, and when a reply does not count as whole.

    python tests/test_chat_reply.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
import logging

import src.services.chat_reply as chat_reply
from src.config import settings
from src.services.chat_reply import ReplyReader

MARK = "<<<UNTRUSTED_SOURCE:plot>>>"
logs = []
_grab = logging.Handler(logging.WARNING)
_grab.emit = lambda record: logs.append((record.levelname, record.getMessage()))
chat_reply.logger.addHandler(_grab)


def word(text, **more):
    return json.dumps({"message": {"content": text}, **more})


def read(*lines, thoughts=False):
    """Every line fed in turn; the reader, what each gave, and what closing gave."""
    logs.clear()
    kept, settings.LLM_THINK_TAGS = settings.LLM_THINK_TAGS, thoughts
    try:
        reader = ReplyReader()
        given = [reader.feed(line) for line in lines]
        before = (reader.ended, reader.failed)
        rest = reader.close()
        return reader, given, before, rest, reader.saved
    finally:
        settings.LLM_THINK_TAGS = kept


END = json.dumps({"done": True, "eval_count": 7})

reader, given, before, rest, saved = read(word("Hello"), word(" there"), END)
check("a whole reply: each word as it comes, nothing left for the end",
      (given, rest) == (["Hello", " there", None], ""), (given, rest))
check("a whole reply: ended, not failed, quiet", (before, reader.failed, logs) == ((True, False), False, []),
      (before, logs))
check("a whole reply: Ollama's closing line is kept as it came", reader.done == json.loads(END), reader.done)
check("a whole reply: text and saved text", (reader.text, saved) == ("Hello there",) * 2)

reader = ReplyReader()
check("nothing read yet: not ended, nothing to save",
      (reader.ended, reader.failed, reader.done, reader.text, reader.saved) == (False, False, None, "", ""))
reader.feed(word("a"))
check("in the middle: not ended", (reader.ended, reader.text) == (False, "a"))

reader, given, before, _, _ = read("no json", "{}", '{"message": {}}', word(""), word("ok"))
check("lines without a word give None and end nothing",
      (given, before, reader.text) == ([None] * 4 + ["ok"], (False, False), "ok"), (given, before))

reader, given, before, rest, _ = read(word(" end", done=True))
check("the closing line's own words count", (given, before, reader.text) == ([" end"], (True, False), " end"), given)

# ── what the filters hold back ──────────────────────────────────────────────

reader, given, _, rest, saved = read(word("a "), word(MARK[:9]), word(MARK[9:]), word("b"), END)
check('our own marker: "" while it is held, then gone',
      (given, rest, saved) == (["a ", "", "", "b", None], "", "a b"), (given, rest, saved))
check("the raw text keeps it", reader.text == f"a {MARK}b", reader.text)

_, given, _, rest, saved = read(word("1 <"), END)
check("a held character that was no marker comes with the end",
      (given, rest, saved) == (["1 ", None], "<", "1 <"), (given, rest, saved))

lines = (word("<think>hm"), word("</think> "), word("ok"), END)
reader, given, _, _, saved = read(*lines, thoughts=True)
check("thoughts are not shown and not saved",
      (given, saved) == (["", " ", "ok", None], "ok"), (given, saved))
_, given, _, rest, _ = read(*lines)
check("a model without thinking tags is shown as it writes",
      "".join(filter(None, given)) + rest == "<think>hm</think> ok", (given, rest))
_, given, _, rest, _ = read(word("1 <th"), END, thoughts=True)
check("the start of a tag that never closed comes with the end", (given, rest) == (["1 ", None], "<th"), (given, rest))
_, _, _, rest, _ = read(word("ok <think>hm"), END, thoughts=True)
check("a thought left open stays out", rest == "", rest)

_, _, _, _, saved = read(word("\n ok \n"), END)
check("the saved text has no blank ends", saved == "ok", saved)
_, _, _, _, saved = read(word(f"ok \n{MARK}"), END)
check("...also where a marker stood at the end", saved == "ok", saved)

# ── replies that are not whole ──────────────────────────────────────────────

_, given, before, rest, _ = read(word("ok <"), json.dumps({"error": "E" * 400, "message": {"content": "NO"}}))
check("an error line ends the reply as failed, its words and the held ones stay out",
      (given, before, rest) == (["ok ", None], (True, True), ""), (given, before, rest))
check("...logged once, cut to a length", logs == [("ERROR", f"[chat] Ollama stopped mid-reply: {'E' * 300!r}")], logs)
reader, *_ = read(json.dumps({"error": "gone", "done": True}))
check("an error line that calls itself done is still an error",
      (reader.failed, reader.done) == (True, None), (reader.failed, reader.done))
check("an error that is no text is logged as text",
      (read(json.dumps({"error": {"code": 5}})), logs)[1] == [("ERROR", "[chat] Ollama stopped mid-reply: \"{'code': 5}\"")],
      logs)

reader, _, before, rest, _ = read(word("ok <"), json.dumps({"done": True, "done_reason": "length"}))
check("cut at the length limit: known at the close, the held words still come",
      (before, reader.failed, rest) == ((True, False), True, "<"), (before, reader.failed, rest))
check("...logged with its length", logs == [("WARNING", "[chat] reply cut at the length limit (4 chars)")], logs)
reader, *_ = read(word("ok"), json.dumps({"done": True, "done_reason": "stop"}))
check("a reply that stopped by itself is whole", (reader.failed, logs) == (False, []), logs)

reader, _, before, rest, saved = read(word("ok <"))
check("no closing line: failed at the close, the held words stay out",
      (before, reader.failed, rest) == ((False, False), True, ""), (before, reader.failed, rest))
check("...logged with its length", logs == [("WARNING", "[chat] Ollama's stream ended without done (4 chars)")], logs)
check("...the text is still there for whoever asks", saved == "ok <", saved)

check.done()
