"""Input formats and cosine thresholds travel with the embedding model
(services/embed_models.py). On nomic nothing may change: these were the
constants in the code before.

    python tests/test_embed_models.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import re
from pathlib import Path

app_db()

from src.services import embed_models as m  # noqa: E402
import src.services.embed_service as es  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

check("nomic keeps every value the code had (no behaviour change on a running install)",
      m.NOMIC_THRESHOLDS == {"ev_floor": 0.72, "ev_ceil": 0.95, "t_low": 0.78, "t_neg": 0.85,
                             "memory_dup": 0.80, "memory_neutral": 0.3, "consideration_floor": 0.34,
                             "lift_min": 0.2, "hook_min": 0.15, "taste_dup": 0.9,
                             "aspect_phrase": 0.80,        # new with keep reasons Phase C
                             "close_title": 0.22})         # new with the deletion talk
check("...and the formats the code had",
      m.formats({"model": "nomic-embed-text-v2-moe", "prefixes": True})
      == {"query": "search_query: {}", "document": "search_document: {}", "symmetric": "search_document: {}"})
check("every spec names every threshold, each with a documented use",
      all(set(s["thresholds"]) == set(m.THRESHOLD_USES) for s in m.SPECS.values()))
check("embeddinggemma: the model card's prompts, ':latest' resolves",
      m.formats({"model": "embeddinggemma:latest", "prefixes": True})["query"] == "task: search result | query: {}"
      and m.formats({"model": "embeddinggemma"})["symmetric"] == "task: sentence similarity | query: {}")
check("embeddinggemma sits lower on memories and search evidence (mapped on real data)",
      m.thresholds({"model": "embeddinggemma"})["memory_dup"] < 0.8
      and m.thresholds({"model": "embeddinggemma"})["ev_floor"] < 0.72)
check("a v1 profile (prefixes false) embeds raw text",
      m.formats({"model": "nomic-embed-text", "prefixes": False}) == m.RAW)
check("a profile's own formats win", m.formats({"model": "x", "formats": {"query": "Q: {}"}})["query"] == "Q: {}")
check("an unknown model gets nomic's thresholds", m.thresholds({"model": "mystery:1b"}) == m.NOMIC_THRESHOLDS)
check("braces in a text survive the format", m.apply("q: {}", "a {b} c") == "q: a {b} c")

captured = []


async def fake_post(model, inputs, num_ctx, gpu=False):
    captured.append(list(inputs))
    return [[1.0, 0.0] for _ in inputs]


es._post_embed = fake_post
gemma = {"model": "embeddinggemma", "prefixes": True, "num_ctx": 512}
asyncio.run(es.embed_documents(["a doc"], profile=gemma))
asyncio.run(es.embed_query("a query", profile=gemma))
asyncio.run(es.embed_queries(["q2"], profile=gemma))
check("embed_service applies the profile model's formats on every path",
      captured == [["title: none | text: a doc"], ["task: search result | query: a query"],
                   ["task: search result | query: q2"]])

used = set()
for path in (ROOT / "src").rglob("*.py"):
    used |= set(re.findall(r'threshold\("([a-z_]+)"\)', path.read_text(encoding="utf-8")))
_ss = (ROOT / "src/services/semantic_search.py").read_text(encoding="utf-8")
# the scorer reads its four at once from the profile's thresholds
used |= set(re.findall(r'"(ev_floor|ev_ceil|t_low|t_neg)"', _ss))
check("every threshold a call site asks for exists, and every one is used",
      used == set(m.THRESHOLD_USES))
import math  # noqa: E402

import src.services.semantic_search as ss  # noqa: E402

nomic = {"model": "nomic-embed-text-v2-moe", "prefixes": True, "num_ctx": 512}
captured.clear()
es.get_profile = lambda: gemma
asyncio.run(ss._texts_to_vectors(["Gore"]))
check("tag evidence embeds on the model's symmetric format",
      captured and captured[-1] == ["task: sentence similarity | query: Gore"])

# A constraint and its best tag at cosine 0.74: below nomic's positive cap
# (0.78), above embeddinggemma's (0.712) - the same pair reads differently
# on the two scales, as the profile says.
ss._vec_memo[ss._norm_tag("bleak tone")] = [1.0, 0.0]
ss._vec_memo[ss._norm_tag("Despair")] = [0.74, math.sqrt(1 - 0.74 ** 2)]


def _note(profile):
    es.get_profile = lambda: profile
    return ss._evidence_scores(["bleak tone"], [["Despair"]], [{"title": "x", "score": 0.5}])[0][1]


check("search evidence takes its cut-offs from the live profile",
      "no evidence" in _note(nomic) and "no evidence" not in _note(gemma))

check.done()
