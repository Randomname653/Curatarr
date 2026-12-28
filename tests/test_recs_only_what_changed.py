"""New plays refresh the recommendations of their own category only.

A new song had the recommendations of every category written again, minutes
on the graphics card each time. The weekly refresh in turn took one fresh
category for all four being fresh. And a taste text the curator could not
write replaced the good one with a line of counts.

    python tests/test_recs_only_what_changed.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta

import httpx

conn = app_db()

import src.services.deletion_candidates as cand  # noqa: E402
import src.services.plex_sync as plex_sync  # noqa: E402
import src.services.recommendations_engine as engine  # noqa: E402
import src.services.taste_context as tc  # noqa: E402
import src.services.taste_engine as te  # noqa: E402
import src.services.verification_session as verification  # noqa: E402
from src.database.models import CachedRecommendation, TasteVectorEntry, User  # noqa: E402
from src.services import app_state, embed_service, llm_priority  # noqa: E402
from src.services import data_custodian as dc  # noqa: E402
from src.services import scheduler as sched  # noqa: E402
from src.services.pc_guard import PcLost  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402
from src.services.taste_text import is_stats_line  # noqa: E402

task_monitor.persist = False
ALL = ["movie", "show", "anime", "music"]

with conn.get_db_session() as db:
    db.add_all([User(id=1, plex_user_id="p1", plex_username="admin", is_admin=True, is_active=True),
                User(id=2, plex_user_id="p2", plex_username="member", is_active=True)])
    db.commit()

# ── the refresh after new plays ─────────────────────────────────────────────
generated, taste = [], []


async def _none(*a, **kw):
    return []


async def _generate(user_id, category, limit, arr_library=None):
    generated.append(category)
    return []


async def _taste(uid, categories=None, **kw):
    taste.append(categories)


async def _offline(cat):
    raise RuntimeError("offline")

_real_taste = te.compute_all_taste_vectors
cand.fetch_arr_unwatched, cand.fetch_arr_candidates = _none, _offline
engine.generate_recommendations = _generate
te.compute_all_taste_vectors = _taste
verification.start_verification_session = _none
sched._gaming = lambda: False


def refresh(categories):
    generated.clear()
    asyncio.run(sched._recompute_and_cache_recs(1, categories=categories))
    return list(generated)


check("a new song refreshes the music recommendations only", refresh(["music"]) == ["music"], generated)
card = next(t for t in task_monitor.get_all() if t["id"] == "recs-cache-1")
check("... and the card counts that category only", card["total"] == 1, card["total"])
check("two categories: these two, in the usual order", refresh(["anime", "movie"]) == ["movie", "anime"], generated)
check("no categories named: all of them", refresh(None) == ALL, generated)

# ── the weekly refresh ──────────────────────────────────────────────────────
cached = []


async def _cache(uid, categories=None):
    cached.append((uid, categories))

_real_cache = sched._cache_recommendations
sched._cache_recommendations = _cache


def weekly(ages: dict, sampled: str = ""):
    """``ages``: days since each category's recommendations were written."""
    cached.clear()
    with conn.get_db_session() as db:
        db.query(CachedRecommendation).delete()
        for uid in (1, 2):
            for cat, days in (ages if uid == 1 else dict.fromkeys(ALL, 0)).items():
                db.add(CachedRecommendation(user_id=uid, category=cat, lane="discovery", title=f"T {cat}",
                                            cached_at=datetime.utcnow() - timedelta(days=days)))
        db.commit()
    app_state.set_state("recs_all_sampled:user_id=1", sampled)
    assert asyncio.run(dc._run_recs()) is True
    return list(cached)


check("music fresh from today, films a week old: the films are refreshed",
      weekly({"movie": 7, "show": 0, "anime": 0, "music": 0}) == [(1, ["movie"])], cached)
check("a category without any recommendations joins a due one",
      weekly({"movie": 7, "show": 0, "music": 0}) == [(1, ["movie", "anime"])], cached)
check("... but does not start a refresh alone", weekly({"movie": 0, "show": 0, "music": 0}) == [], cached)
check("everything fresh: nothing to do", weekly(dict.fromkeys(ALL, 0)) == [], cached)
check("nothing cached at all: everything", weekly({}) == [(1, ALL)], cached)
check("every recommendation tried: everything, however fresh",
      weekly(dict.fromkeys(ALL, 0), "1") == [(1, ALL)], cached)
sched._cache_recommendations = _real_cache

# ── the taste text when the model fails ─────────────────────────────────────
script, urls, hosts = [], [], []


class _Resp:
    status_code = 200

    def json(self):
        return {"message": {"content": "You favour slow burns."}}


class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None):
        urls.append(url)
        step = script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


async def _call(label, fn):
    return await fn()


async def _nothing(*a, **kw):
    return []

tc.ollama_client = lambda timeout=None: _Client()
tc.ollama_for = lambda role: hosts.pop(0) if len(hosts) > 1 else hosts[0]
tc.retrieve_memories = _nothing
llm_priority.background_curator_call = _call
embed_service.evict_embedder = _nothing
LOST = PcLost("gone", request=httpx.Request("POST", "http://pc"))


def write(steps, on=("http://pc", "http://server")):
    script[:], hosts[:] = steps, list(on)
    urls.clear()
    return asyncio.run(tc._generate_taste_summary(1, {"Drama": 1.0}, ["Film A"], 40, 0.9))


check("the PC goes away mid-text: the server writes it",
      write([LOST, _Resp()]) == "You favour slow burns."
      and [u.split("/api")[0] for u in urls] == ["http://pc", "http://server"], urls)
line = write([LOST, LOST])
check("gone twice: the line of counts, after two tries", line.startswith("You've watched 40") and len(urls) == 2, urls)
check("the line of counts is told from a written text",
      is_stats_line(line) and not is_stats_line("You've watched how trust breaks, again and again."))

answer = {"text": line}


async def _summary(**kw):
    return answer["text"]

plex_sync._generate_taste_summary = _summary
RESULT = {"genre_affinity": {"Drama": 1.0}, "theme_affinity": {}, "mood_affinity": {}, "top_titles": ["Film A"],
          "watch_count": 40, "avg_completion": 0.9}


def stored_after(before, text):
    answer["text"] = text
    with conn.get_db_session() as db:
        db.query(TasteVectorEntry).delete()
        if before is not None:
            db.add(TasteVectorEntry(user_id=1, summary_text=before))
        db.commit()
    parts = asyncio.run(te._generate_summaries(1, {"movie": RESULT}, False))
    return te._update_plain_taste_stats(1, {"movie": RESULT}, parts)


GOOD = "[MUSIC] Loud.\n\n[MOVIE] You favour slow burns."
check("a failed text leaves the good one in place", stored_after(GOOD, line) == GOOD)
check("a new text replaces the old one", stored_after(GOOD, "New.") == "[MUSIC] Loud.\n\n[MOVIE] New.")
check("nothing written yet: the line of counts is better than nothing",
      stored_after(None, line) == f"[MOVIE] {line}")
check("an older line of counts is replaced by a newer one",
      stored_after(f"[MOVIE] {line}", line.replace("40", "41")) == "[MOVIE] " + line.replace("40", "41"))
check("another category's text does not count as this one's",
      stored_after("[MUSIC] Loud.", line) == f"[MUSIC] Loud.\n\n[MOVIE] {line}")

check.done()
