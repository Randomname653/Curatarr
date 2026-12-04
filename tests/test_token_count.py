"""Exact token counts from the model's own vocabulary (services/token_count).

The chat fitted its prompt with a 3.2-chars-per-token estimate. Measured
against Ollama on the owner's deletion talks (2026-12-04) that is ~30 % too
many tokens for English data blocks - the talk dropped history that would
have fit - and ~45 % too few for Japanese or emoji. Ollama has no tokenize
endpoint, but /api/show returns the GGUF vocabulary; rebuilt it counted
within 1-3 tokens of Ollama for the curator (gemma4) and pitcher (qwen3.5)
bakes. Here: tiny invented vocabularies of both families, a fake Ollama.

    python tests/test_token_count.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

from src.services import prompt_budget as pb
from src.services import token_count as tc

# ── the two families ────────────────────────────────────────────────────────
GEMMA = {
    "tokenizer.ggml.model": "gemma4", "tokenizer.ggml.pre": "gemma4",
    "tokenizer.ggml.tokens": ["<pad>", "<eos>", "<bos>", "<unk>", "<start_of_turn>"]
    + [f"<0x{b:02X}>" for b in range(256)]
    + ["▁", "q", "u", "i", "e", "t", "▁q", "ui", "▁qui", "et", "▁quiet"],
    "tokenizer.ggml.merges": ["▁ q", "u i", "▁q ui", "e t", "▁qui et"],
    "tokenizer.ggml.token_type": [3, 3, 3, 2, 3] + [6] * 256 + [1] * 11,
}
gemma = tc.build(GEMMA)
ids = lambda tok, s: tok.encode(s, add_special_tokens=False).ids  # noqa: E731
check("gemma4: merges apply to a word with its leading space", ids(gemma, " quiet") == [271], ids(gemma, " quiet"))
check("...a character outside the vocabulary falls back to its bytes",
      len(ids(gemma, "é")) == 2 and all(5 <= i < 261 for i in ids(gemma, "é")), ids(gemma, "é"))
thin = tc.build({**GEMMA, "tokenizer.ggml.tokens": GEMMA["tokenizer.ggml.tokens"] + ["日", "本", "日本"],
                 "tokenizer.ggml.merges": GEMMA["tokenizer.ggml.merges"] + ["日 本"],
                 "tokenizer.ggml.token_type": GEMMA["tokenizer.ggml.token_type"] + [1, 1, 1]})
check("...thinned to the Latin script: another script counts as its bytes, higher than the model (the safe side)",
      len(ids(thin, "日本")) == 6 and ids(thin, " quiet") == ids(gemma, " quiet"), ids(thin, "日本"))
check("...a control token in the text is one token, as llama.cpp reads it",
      ids(gemma, "<start_of_turn>") == [4], ids(gemma, "<start_of_turn>"))

BYTES = [chr(c) for c in range(ord("!"), ord("~") + 1)] + ["Ġ"]          # Ġ = byte-level space
QWEN = {
    "tokenizer.ggml.model": "gpt2", "tokenizer.ggml.pre": "qwen35",
    "tokenizer.ggml.tokens": BYTES + ["he", "hel", "hell", "hello", "Ġw", "Ġwo"],
    "tokenizer.ggml.merges": ["h e", "he l", "hel l", "hell o", "Ġ w", "Ġw o"],
    "tokenizer.ggml.token_type": [1] * (len(BYTES) + 6),
}
qwen = tc.build(QWEN)
check("qwen3.5: byte-level BPE behind the qwen2 split", len(ids(qwen, "hello world")) == 5,
      [qwen.id_to_token(i) for i in ids(qwen, "hello world")])
check("a family this module does not rebuild gives no counter (the estimate stays)",
      tc.build({**QWEN, "tokenizer.ggml.pre": "some-new-family"}) is None
      and tc.build({**GEMMA, "tokenizer.ggml.model": "llama"}) is None)

# ── built once, shared, let go ──────────────────────────────────────────────
shows = []


class _Resp:
    def __init__(self, info):
        self.info = info

    def raise_for_status(self):
        pass

    def json(self):
        return {"model_info": self.info}


class _Client:
    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json):
        shows.append(json["model"])
        return _Resp({"curator": GEMMA, "pitcher": GEMMA, "other": QWEN,
                      "odd": {**QWEN, "tokenizer.ggml.pre": "some-new-family"}}[json["model"]])


import httpx  # noqa: E402

httpx.AsyncClient = _Client


async def _flow():
    a = await tc.counter("http://nas:11434/", "curator")
    b = await tc.counter("http://nas:11434", "curator")
    c = await tc.counter("http://nas:11434", "pitcher")
    d = await tc.counter("http://nas:11434", "odd")
    e = await tc.counter("http://nas:11434", "odd")
    return a, b, c, d, e


a, b, c, d, e = asyncio.run(_flow())
check("the first chat builds the counter, the next one reuses it",
      a is not None and b is not None and a(" quiet") == 1 and shows.count("curator") == 1, shows)
check("a second model with the same vocabulary shares it (the NAS curator and pitcher)",
      c is not None and len(tc._by_vocab) == 1, len(tc._by_vocab))
check("an unsupported family is asked once, then left to the estimate",
      d is None and e is None and shows.count("odd") == 1, shows)
check("a counter in use stays, an idle one is let go after 30 minutes",
      tc.release_idle() == 0 and tc.release_idle(now=1e12) == 1
      and not tc._by_vocab and not tc._by_model)
asyncio.run(tc.counter("http://nas:11434", "curator"))
check("...and built again on the next chat", shows.count("curator") == 2 and len(tc._by_vocab) == 1, shows)

# ── the chat's fit with an exact count ──────────────────────────────────────
system = "rules " * 1000                                      # 6000 chars
talk = [{"role": "user", "content": "scan"}, {"role": "assistant", "content": "the premise fits. " * 60}]


def exact(text):                                                # an English-heavy model: ~4.5 chars/token
    return len(text) // 4 + 1


out_est, dropped_est, _ = pb.fit_chat(lambda **_: system, talk, "and now?", 2000)
out_ex, dropped_ex, _ = pb.fit_chat(lambda **_: system, talk, "and now?", 2000, count=exact)
check("with the estimate only a cut of the last answer fits; counted exactly all of it does",
      out_est[2]["content"].endswith("[trimmed]") and dropped_ex == 0 and out_ex[2] is talk[1],
      (out_est[2]["content"][-20:], dropped_ex))
out, _ = pb.fit_messages([{"role": "system", "content": "日" * 3000},
                          {"role": "user", "content": "q"}, {"role": "assistant", "content": "a"},
                          {"role": "user", "content": "now"}], 1200, count=lambda t: len(t))
check("a dense script counted exactly drops what the estimate would have let overflow",
      len(out) == 2, len(out))

check.done()
