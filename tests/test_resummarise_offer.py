"""Persona-prompts round: the re-summarise offer, the summariser's
GPU placement on small cards, its catalog tiers and the JSON schemas the
free-JSON summariser calls now send. The switch notice, its measurement and
the switch itself: tests/test_summariser_switch.py.

    python tests/test_resummarise_offer.py

Offline: a temp enrichment cache and DB from _harness, no Ollama.
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

from src.cache.metadata_cache import MetadataCache
from src.config import settings
from src.services import archive_backfill as ab
from src.services import llm_lane as L
from src.services import media_enricher as me
from src.services.llm_utils import object_schema
from src.services.model_catalog import recommend_models

conn = app_db()

# ── summary coverage on the current prompt version ─────────────────────────
cur, old = me._PROMPT_VERSION, "v-old"
cache = MetadataCache()
rows = [("movie", "m1", cur, "tmdb+llm"), ("movie", "m2", old, "tmdb+llm"),
        ("movie", "m3", old, "llm"), ("movie", "m4", old, "tmdb"),     # rule-based: not counted
        ("anime", "a1", cur, "anilist+llm")]
for cat, key, ver, source in rows:
    cache.set_cache(f"enriched:{cat}:{key}", {
        "title": f"Title {key}", "source": source, "prompt_version": ver,
        "plex_rating_key": f"prk-{key}"})

by_key = {r["key"]: r for r in ab.summary_coverage(cache)}
mv = by_key.get("summary:movie") or {}
check("movies: two of three polished summaries are stale, the rule-based one is not counted",
      mv.get("done") == 1 and mv.get("missing") == 2 and mv.get("pct") == 33.3, mv)
check("...below the threshold, so the re-summarise is offered", mv.get("offer") is True)
check("anime fully on the current version: no offer",
      (by_key.get("summary:anime") or {}).get("offer") is False)
check("a category with no summaries offers nothing",
      (by_key.get("summary:show") or {}).get("offer") is False)
check("the summary rows ride along in coverage() for the panel",
      any(s["key"] == "summary:movie" and s.get("kind") == "summary"
          for s in ab.coverage(cache)["sources"]))

stale = ab.stale_summaries("movie", cache)
check("stale_summaries names the two old polished movies only",
      sorted(prk for _k, prk, _t in stale) == ["prk-m2", "prk-m3"], stale)

# ── the requeue flips status rows and keeps the old summary ───────────────
from src.database.models import EnrichmentStatus      # noqa: E402
from src.routers import enrichment as er              # noqa: E402
with conn.get_db_session() as db:
    for key in ("m1", "m2", "m3"):
        db.add(EnrichmentStatus(plex_rating_key=f"prk-{key}", title=f"Title {key}",
                                media_category="movie", enriched=True))
    db.commit()
n = er._requeue_stale_summaries(stale)
with conn.get_db_session() as db:
    state = {r.plex_rating_key: r.enriched for r in db.query(EnrichmentStatus).all()}
check("the requeue flips exactly the stale rows back to not enriched",
      n == 2 and state == {"prk-m1": True, "prk-m2": False, "prk-m3": False}, state)
check("...and leaves the old summary in the cache until the new one is in",
      (cache.get_cache("enriched:movie:m2") or {}) != {})
cache.close()

# ── summariser placement: -1 lets Ollama split a model larger than the card ─
saved = getattr(settings, "SUMMARIZER_NUM_GPU", 99)
try:
    settings.SUMMARIZER_NUM_GPU = 99
    check("summariser on a free card: all layers by default",
          L.placement(L.SUMMARIZER, pressed=False) == {"num_gpu": 99})
    settings.SUMMARIZER_NUM_GPU = -1
    check("SUMMARIZER_NUM_GPU=-1: no num_gpu pin, Ollama may offload",
          L.placement(L.SUMMARIZER, pressed=False) == {})
    check("...the CPU lane still wins under GPU pressure",
          L.placement(L.SUMMARIZER, pressed=True, game=False, ram=True)["num_gpu"] == 0)
    check("...and the curator's placement is untouched",
          L.placement(L.CURATOR, pressed=False) == {"num_gpu": 99})
finally:
    settings.SUMMARIZER_NUM_GPU = saved

# ── catalog tiers ─────────────────────────────────────────────────────────
def _first(vram, ram):
    s = recommend_models(vram, set(), ram_gb=ram)["summarizer"][0]
    return s["model"], s["fits"], s["offload"]

check("12 GB: gemma4:12b, whole on the card", _first(12.0, 32.0) == ("gemma4:12b", True, False))
check("8 GB: gemma4:e4b, whole on the card", _first(8.0, 16.0) == ("gemma4:e4b", True, False))
check("4 GB with RAM to spare: gemma4:e4b with RAM offload",
      _first(4.0, 16.0) == ("gemma4:e4b", True, True))
check("4 GB, little system RAM: qwen3.5:4b, offloaded",
      _first(4.0, 5.0) == ("qwen3.5:4b", True, True))
check("below 4 GB nothing claims to fit", _first(3.0, 32.0)[1] is False)

# ── JSON schemas on the free-JSON summariser calls ─────────────────────────
from src.services import episodic_memory as em          # noqa: E402
from src.services import verification_session as vs     # noqa: E402
check("object_schema requires every property",
      object_schema(a={"type": "string"}, b={"type": "boolean"})["required"] == ["a", "b"])
check("conflict schema: the four statuses",
      em._CONFLICT_SCHEMA["properties"]["status"]["enum"]
      == ["CONTRADICTION", "REAFFIRMATION", "NUANCE", "UNRELATED"])
check("deletion-comment schema: action, reason, sentiment, aspects",
      em._DELETION_COMMENT_SCHEMA["required"] == ["action", "reason", "sentiment", "aspects"])
check("sentiment-extraction schema carries answers_question as a boolean",
      vs._SENTIMENT_SCHEMA["properties"]["answers_question"]["type"] == "boolean"
      and "mixed" in vs._SENTIMENT_SCHEMA["properties"]["sentiment"]["enum"])

sent = []


class _Resp:
    status_code = 200

    def json(self):
        return {"message": {"content": '{"sentiment": "neutral", "reason": "", "aspects": []}'}}


class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None):
        sent.append(json)
        return _Resp()


async def _no_wait(*a, **k):
    return None

import src.services.llm_priority as lp                  # noqa: E402
import src.services.protection_intent as pi             # noqa: E402
_real_client, _real_room = pi.ollama_client, lp.make_room_for_summarizer
pi.ollama_client = lambda timeout=None: _Client()
lp.make_room_for_summarizer = _no_wait
try:
    asyncio.run(em.analyze_recommendation_feedback(1, "A title", "movie", ["loved it"]))
finally:
    pi.ollama_client, lp.make_room_for_summarizer = _real_client, _real_room
check("the recommendation-feedback call sends its schema as format",
      bool(sent) and sent[0].get("format") == em._REC_FEEDBACK_SCHEMA)

# ── v10 belongs to the switch: no offer while granite runs ───────────────
_saved_sum, _saved_cur = settings.BASE_SUMMARIZER_MODEL, settings.BASE_CURATOR_MODEL
cache = MetadataCache()
try:
    settings.BASE_SUMMARIZER_MODEL = "granite4.1:8b"
    check("granite configured: the panel offers no re-summarise",
          ab.summary_coverage(cache) == []
          and not any(s.get("kind") == "summary" for s in ab.coverage(cache)["sources"]))
    check("...while the counts the bell quotes are still there",
          any(r["key"] == "summary:movie" and r["missing"] == 2 for r in ab.summary_counts(cache)))
    settings.BASE_SUMMARIZER_MODEL = "gemma4:e4b"
    check("a benched small-card tier opens the offer too",
          any(r["key"] == "summary:movie" for r in ab.summary_coverage(cache)))
finally:
    settings.BASE_SUMMARIZER_MODEL, settings.BASE_CURATOR_MODEL = _saved_sum, _saved_cur
    cache.close()

check.done()
