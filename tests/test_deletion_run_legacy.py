"""The deletion run's legacy pitch path (generate_deletion_proposals with
PILLARS_ENABLED off).

The ten best-scored candidates each get one pitch from the run's model on
the run's host, inside one curator gate:

* a household member's keep makes the proposal the owner's call; a keep
  lookup that failed leaves the title for the next scan,
* the rating block: the weighted breakdown per source, else the cached
  rating line, else the arr rating, else the no-rating hedge; music reads
  the owner's own stars or nothing,
* the prompt: verified data (or the thin item details plus the hedge),
  the category's critique axes, memories, considerations, watch status
  and, for films, the size context,
* an empty pitch is asked once more, then replaced by the honest fallback,
* the proposal: confidence from the score (clamped), score factors with
  the guard, the host's profile, sizes and the resolving ids,
* the gate is released and a separate pitch model evicted, also when a
  pitch fails.

The full-run suite reaches the plain cases; this one pins the rest
through the public entry point, on a synthetic shortlist.

    python tests/test_deletion_run_legacy.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import random

conn = app_db()

import src.services.llm_priority as llp  # noqa: E402
import src.services.media_enricher as me  # noqa: E402
import src.services.ollama_hosts as oh  # noqa: E402
import src.services.recommendations_engine as eng  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.verdict_cache as vc  # noqa: E402
import src.services.watch_status as ws  # noqa: E402
from src.config import settings  # noqa: E402
from src.services.episodic_memory import format_considerations_for_pitch  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

settings.PILLARS_ENABLED = False

CTX = {"guard_failures": [], "lang_directive_str": "LANGUAGE: answer in English.",
       "user_vector": None, "taste_blurb": "slow dramas", "cal_anchors": None,
       "corpus_mean": None, "drop_vector": None, "drop_anchors": None,
       "taste_clusters": None, "ts_genres": {"drama": 0.5}, "candidate_titles": [],
       "household_tastes": [], "taste_unreadable": []}


def _load(user_id, category, arr_items):
    return dict(CTX)


async def _nobody_followed(category, titles):
    return set()


async def _no_prelim(*a, **k):
    return []


# The shortlist the scoring pass hands over (deep enough copies per run).
SHORT: list = []


async def _scored(*a, **k):
    return [{**c, "item": dict(c["item"])} for c in SHORT]


async def _kv(user_id, category, scored_candidates, reach):
    return scored_candidates


async def _play_maps(user_id):
    return {}, {}, lambda t: [t]


eng._load_deletion_inputs = _load
eng._soulsync_follows = _nobody_followed
eng._prelim_candidates = _no_prelim
eng._score_candidates = _scored
eng._apply_keep_values = _kv
eng._music_play_maps = _play_maps
sn.load_tech_index = lambda: {}

HOST = oh.OllamaHost(url="http://judge.invalid:11434", profile="large", num_ctx=8192)
eng.host_for = lambda role: HOST
oh.judge_fallback = lambda: False
PITCHER = {"model": "fake-pitcher"}


async def _pitcher(url=None):
    return PITCHER["model"]


async def _digest(url, model):
    return "digest0"


class _Lane:
    url = HOST.url


gate: dict = {"start": [], "done": 0, "evicted": []}


async def _curator_start(owner="", **kw):
    gate["start"].append((owner, kw))
    return _Lane()


def _curator_done(priority=None, lane=None):
    gate["done"] += 1


EVICT_FAILS = {"on": False}


async def _evict(model, url=None):
    gate["evicted"].append((model, url))
    if EVICT_FAILS["on"]:
        raise RuntimeError("evict refused")


llp.resolve_pitcher_model = _pitcher
llp.curator_start = _curator_start
llp.curator_done = _curator_done
llp.evict_if_resident = _evict
vc.bake_digest = _digest

# Each prompt with the call's keywords; REPLIES are popped per call ("" = empty).
calls: list = []
REPLIES: list = []
RAISE = {"on": False}


async def _call_llm(prompt, max_tokens=800, skip_priority=False, model_override=None,
                    host=None, **kw):
    calls.append({"prompt": prompt, "skip_priority": skip_priority,
                  "model": model_override, "host": host})
    if RAISE["on"]:
        raise RuntimeError("model gone")
    return REPLIES.pop(0) if REPLIES else f"Pitch {len(calls)}."


eng._call_llm = _call_llm

MEM_CALLS: list = []
MEMORIES: list = []


async def _memories(user_id, query, top_k=5, media_category=None, **kw):
    MEM_CALLS.append((user_id, query, top_k, media_category))
    return list(MEMORIES)


eng.retrieve_memories = _memories

KEEPS: dict = {}
eng._member_keeps_for = lambda user_id, items, category: {
    eng._idx_key(it): KEEPS.get(it.get("title"), []) for it in items}

WATCH: dict = {}
WATCH_CALLS: list = []


def _watched(user_id, titles, category=None):
    WATCH_CALLS.append((user_id, list(titles), category))
    return dict(WATCH)


ws.watched_lookup = _watched

CACHED: dict = {}
eng._get_cached_rating = lambda item, category, strict=False: CACHED.get(
    item.get("title"), ("", None, None))

VERIFIED: dict = {}
ENSURE_CALLS: list = []


async def _ensure(title, category, **kw):
    ENSURE_CALLS.append((title, category, kw))
    return VERIFIED.get(title)


me.ensure_verified_data = _ensure
me.format_verified_block = lambda data: data or ""

SIZE_CALLS: list = []


def _size_ctx(**kw):
    SIZE_CALLS.append(kw)
    return "SIZE CONTEXT: twice the usual bitrate."


sn.size_context_for = _size_ctx

AXES: list = []
_real_choice = random.choice


def _choice(seq):
    AXES.append(list(seq))
    return seq[0]


random.choice = _choice

MSGS: list = []
task_monitor.update = lambda task, message=None, **kw: MSGS.append(message)
task_monitor.substep = lambda *a, **k: None


def c(title, score, *, rating=0.0, breakdown=None, user_rating=None, considerations=None,
      terms=None, **item):
    return {"item": {"title": title, "genres": ["Drama"], **item}, "score": score,
            "arr_rating": rating, "rating_breakdown": breakdown or {},
            "user_rating": user_rating, "considerations": considerations,
            "score_terms": terms}


def run(short, category="movie", monitor=None):
    SHORT[:] = short
    calls.clear()
    gate.update(start=[], done=0, evicted=[])
    MSGS.clear()
    AXES.clear()
    SIZE_CALLS.clear()
    ENSURE_CALLS.clear()
    WATCH_CALLS.clear()
    MEM_CALLS.clear()
    return asyncio.run(eng.generate_deletion_proposals(
        1, [x["item"] for x in short], category=category, monitor_task=monitor))


def prompt_for(title):
    return next(x["prompt"] for x in calls
                if f"Title: {title} " in x["prompt"] or f"ARTIST: {title}\n" in x["prompt"]
                or f"VERIFIED {title}" in x["prompt"])


# ── films: shortlist, rating blocks, prompt sections, proposals ────────────
KEEPS.update({"Film Kept": ["Member A"], "Film Unknown": None})
CACHED.update({"Film Cached": ("6.8/10 (TMDB cache)", None, ["Noir", "Crime"])})
VERIFIED.update({"Film Verified": "VERIFIED Film Verified: director, awards."})
WATCH.update({"Film Watched": {"count": 2, "completed": True, "last": None}})
MEMORIES[:] = [{"type": "explicit_statement", "age_days": 0, "content": "keeps noir classics"}]
SF_TERMS = {"mismatch": 0.5, "taste_src": "embedding", "size_pts": 5.0, "size_gb": 3.0,
            "size_ratio": None, "rating": None, "rating_swing": 0.0, "user_rating": None,
            "user_rating_swing": 0.0, "feedback_swing": 0.0, "drop_penalty": 0.0,
            "play_prot": 0.0}

films = [
    c("Film Breakdown", 90, rating=7.2,
      breakdown={"tmdb": 7.0, "imdb": 7.5, "rt": 8.0, "metacritic": 6.0, "other": 5.0},
      tmdb_id=11, tvdb_id=12, anilist_id=13, anidb_id=14, plex_rating_key="pk1", year=2001,
      size_mb=3000, arr_id=101, service="radarr", arr_url="http://radarr.invalid",
      path="/media/a", added="2020-01-01", latest_activity_at="2024-05-01T00:00:00"),
    c("Film Cached", 85, rating=6.0),
    c("Film Arr", 80, rating=6.5),
    c("Film Unrated", 75, considerations=[{"content": "you said slow dramas stay"}]),
    c("Film Kept", 150, terms=SF_TERMS),
    c("Film Unknown", 70),
    c("Film Verified", 65),
    c("Film Watched", 52),
    c("Film Nine", 55, terms=SF_TERMS),
    c("Film Ten", 6),
    c("Film Eleven", 4),
    c("Film Twelve", 3),
]
props = run(films, monitor=object())
got = {p["title"]: p for p in props}

check("films: the ten best-scored are pitched in score order, the unknown keep skipped",
      [p["title"] for p in props] == ["Film Kept", "Film Breakdown", "Film Cached", "Film Arr",
                                      "Film Unrated", "Film Verified", "Film Nine", "Film Watched",
                                      "Film Ten"]
      and len(calls) == 9, [p["title"] for p in props])
check("...each pitch from the run's model on the run's host, outside the priority lane",
      all(x["model"] == "fake-pitcher" and x["host"] is HOST and x["skip_priority"]
          for x in calls), calls[:1])
check("...the eleventh and twelfth are never looked at",
      "Film Eleven" not in got and not any("Film Eleven" in x["prompt"] for x in calls))
check("...watch status asked once, for the ten pitched titles, in the category",
      len(WATCH_CALLS) == 1 and WATCH_CALLS[0][0] == 1 and WATCH_CALLS[0][2] == "movie"
      and len(WATCH_CALLS[0][1]) == 10 and "Film Eleven" not in WATCH_CALLS[0][1], WATCH_CALLS)
check("...memories read once, scoped to the category",
      MEM_CALLS == [(1, "deletion reasons nostalgia classics", 5, "movie")], MEM_CALLS)

pb = prompt_for("Film Breakdown")
check("rating: the breakdown names each source on its own line",
      "RATING (weighted across sources, 7.2/10):\n"
      "    · TMDB: 7.0/10\n    · IMDb: 7.5/10\n"
      "    · Rotten Tomatoes (audience score, 0-10): 8.0/10\n"
      "    · Metacritic (0-10): 6.0/10\n    · other: 5.0/10" in pb, pb[:900])
pc = prompt_for("Film Cached")
check("...else the cached rating line, with the cache's genres",
      "RATING: 6.8/10 (TMDB cache)" in pc and "- Genres: Noir, Crime" in pc, pc[:700])
pa = prompt_for("Film Arr")
check("...else the arr rating", "RATING: 6.5/10 (source: ARR metadata)" in pa, pa[:700])
pu = prompt_for("Film Unrated")
check("...else the no-rating hedge",
      "RATING: No external rating data available for this item." in pu, pu[:900])

check("prompt: the language directive, taste summary and memories",
      pb.startswith("[MODE: SURGICAL DELETION PITCH]\n") and "LANGUAGE: answer in English." in pb
      and "USER TASTE SUMMARY: slow dramas" in pb
      and "KNOWN EXCEPTIONS & MEMORIES: [MEMORIES" in pb and "keeps noir classics" in pb)
check("...without verified data: the thin item details and the hedge",
      "ITEM DETAILS:\n- Title: Film Breakdown (2001)\n- Genres: Drama\n- Synopsis:\n"
      "No description available." in pb and eng.NO_VERIFIED_DATA_HEDGE in pb, pb[:900])
pv = prompt_for("Film Verified")
check("...with verified data: the block instead, and no hedge",
      "VERIFIED Film Verified: director, awards." in pv and "ITEM DETAILS:" not in pv
      and eng.NO_VERIFIED_DATA_HEDGE not in pv, pv[:900])
ens = {t: kw for t, cat, kw in ENSURE_CALLS}
check("...verified data asked with every id the item carries, without the summariser",
      ens["Film Breakdown"] == {"tmdb_id": 11, "tvdb_id": 12, "anilist_id": 13, "anidb_id": 14,
                                "plex_rating_key": "pk1", "year": 2001,
                                "allow_summarizer": False}
      and all(cat == "movie" for _, cat, _ in ENSURE_CALLS), ens.get("Film Breakdown"))
check("...the considerations block where they apply",
      format_considerations_for_pitch([{"content": "you said slow dramas stay"}]) in pu
      and "WHAT YOU'VE TOLD ME" not in pb)
pw = prompt_for("Film Watched")
check("...the candidate's watch status, unwatched otherwise",
      eng._watch_pitch_line(WATCH["Film Watched"]) in pw
      and eng._watch_pitch_line(None) in pb)
check("...the size context for every film, asked by its ids",
      "SIZE CONTEXT: twice the usual bitrate." in pb and len(SIZE_CALLS) == 9
      and {"tmdb_id": 11, "tvdb_id": 12, "plex_rating_key": "pk1", "media_type": "movie"}
      in SIZE_CALLS, SIZE_CALLS[:2])
check("...one film critique axis per pitch",
      len(AXES) == 9 and all(a[0][0] == "PACING & RHYTHM" for a in AXES)
      and "PRIMARY CRITIQUE ANGLE for this pitch: PACING & RHYTHM (" in pb)
check("...the domain rules and the untrusted-data rule close it",
      eng._FORBIDDEN_CROSS_DOMAIN in pb and pb.endswith(eng.UNTRUSTED_RULE)
      and "10. RESPECT ACCLAIM" in pb)

fb = got["Film Breakdown"]
check("proposal: the item's fields, ids and activity carried over",
      {k: fb[k] for k in ("arr_id", "service", "arr_url", "path", "added", "tvdb_id", "tmdb_id",
                          "latest_activity_at", "category", "judged_on", "size_mb", "size_gb")}
      == {"arr_id": 101, "service": "radarr", "arr_url": "http://radarr.invalid",
          "path": "/media/a", "added": "2020-01-01", "tvdb_id": 12, "tmdb_id": 11,
          "latest_activity_at": "2024-05-01T00:00:00", "category": "movie",
          "judged_on": "large", "size_mb": 3000, "size_gb": 2.9}
      and fb["pitch"] == "Pitch 2." and fb["stagnant"] is False and fb["score_factors"] is None,
      fb)
check("...confidence is the score in hundredths, clamped to 0.10..0.99",
      fb["confidence"] == 0.9 and got["Film Kept"]["confidence"] == 0.99
      and got["Film Ten"]["confidence"] == 0.1)
fk = got["Film Kept"]
check("...a member's keep: the owner's call, with the guard in the score factors",
      fk["stagnant"] is True and fk["score_factors"]["guard"] == "household_floor"
      and fk["score_factors"]["total"] == 150 and fk["score_factors"]["factors"])
check("...without a keep, the score factors stay plain",
      "guard" not in (got["Film Nine"]["score_factors"] or {})
      and got["Film Nine"]["score_factors"]["total"] == 55)
check("...a missing size is 0", got["Film Cached"]["size_mb"] == 0
      and got["Film Cached"]["size_gb"] == 0.0)

msg_keys = [m.get("i18n") for m in MSGS if isinstance(m, dict)]
pitch_msgs = [m for m in MSGS if isinstance(m, dict) and m.get("i18n") == "task.del.pitch"]
check("activity: the shortlist size, then one line per pitched title",
      "task.del.scored_pitches" in msg_keys
      and next(m for m in MSGS if m.get("i18n") == "task.del.scored_pitches")["vars"]["top"] == 10
      and len(pitch_msgs) == 9 and pitch_msgs[0]["vars"]["i"] == 1
      and pitch_msgs[0]["vars"]["of"] == 10 and pitch_msgs[0]["vars"]["title"] == "Film Kept"
      and pitch_msgs[-1]["vars"]["i"] == 10, msg_keys)
check("gate: taken once for the pitcher in the judge role, released once",
      gate["start"] == [("deletion pitches: movie",
                         {"exclusive_model": "fake-pitcher", "role": "judge"})]
      and gate["done"] == 1, gate)
check("...a separate pitch model is evicted from the lane's host",
      gate["evicted"] == [("fake-pitcher", HOST.url)], gate["evicted"])

# ── empty pitches ───────────────────────────────────────────────────────────
KEEPS.clear()
REPLIES[:] = [None, "Second try."]
props = run([c("Film Empty", 60)])
check("an empty pitch is asked once more, the second answer kept",
      len(calls) == 2 and calls[0]["prompt"] == calls[1]["prompt"]
      and props[0]["pitch"] == "Second try.", props)
REPLIES[:] = ["   ", ""]
props = run([c("Film Blank", 60)])
check("...a blank one twice: the honest fallback",
      len(calls) == 2 and props[0]["pitch"].startswith(
          "Curatarr flagged this as a poor fit for your taste but couldn't write its reasoning."))

# ── music ───────────────────────────────────────────────────────────────────
VERIFIED["Artist B"] = "VERIFIED Artist B: a scene, two decades."
props = run([c("Artist A", 70, rating=7.9, breakdown={"tmdb": 7.9}, user_rating=8),
             c("Artist B", 60, rating=6.0)], category="music")
pma = prompt_for("Artist A")
pmb = prompt_for("Artist B")
check("music: the owner's own stars replace every film rating",
      "USER RATING: 4.0/5 stars — the user's OWN rating of this artist" in pma
      and "TMDB: 7.9" not in pma and "RATING (weighted" not in pma, pma[:700])
check("...no stars: judged on taste fit alone",
      "RATING: none — the user hasn't rated this artist" in pmb
      and "ARR metadata" not in pmb, pmb[:700])
check("...the artist prompt with its own taste line and verified data",
      pma.startswith("[MODE: SURGICAL DELETION PITCH — MUSIC]\n")
      and "ARTIST: Artist A\nGENRES / STYLE: Drama\n" in pma
      and "USER MUSIC TASTE: slow dramas" in pma
      and "VERIFIED Artist B: a scene, two decades." in pmb
      and eng.NO_VERIFIED_DATA_HEDGE in pma and eng.NO_VERIFIED_DATA_HEDGE not in pmb)
check("...music critique axes, no size context, no watch line",
      len(AXES) == 2 and all(a[0][0] == "GENRE & SCENE FIT" for a in AXES)
      and SIZE_CALLS == [] and "WATCH STATUS" not in pma
      and "PRIMARY CRITIQUE ANGLE for this pitch: GENRE & SCENE FIT (" in pma)
check("...memories scoped to music", MEM_CALLS[0][3] == "music", MEM_CALLS)
check("...and the proposals carry the category",
      [p["category"] for p in props] == ["music", "music"])

# ── gate cleanup ────────────────────────────────────────────────────────────
PITCHER["model"] = settings.CURATOR_MODEL or settings.BASE_CURATOR_MODEL
run([c("Film Curator", 60)])
check("the curator's own model stays loaded; the gate is still released",
      gate["evicted"] == [] and gate["done"] == 1, gate)

PITCHER["model"] = "fake-pitcher"
RAISE["on"] = True
try:
    run([c("Film Crash", 60)])
    crashed = None
except RuntimeError as e:
    crashed = str(e)
RAISE["on"] = False
check("a failing pitch propagates, after the pitcher is evicted and the gate released",
      crashed == "model gone" and gate["evicted"] == [("fake-pitcher", HOST.url)]
      and gate["done"] == 1, (crashed, gate))

EVICT_FAILS["on"] = True
props = run([c("Film Evict", 60)])
EVICT_FAILS["on"] = False
check("...an eviction that fails costs nothing",
      [p["title"] for p in props] == ["Film Evict"] and gate["done"] == 1, gate)

KEEPS["Film Gone"] = None
props = run([c("Film Gone", 60)])
check("only unreadable keeps: nothing pitched, the gate still released",
      props == [] and calls == [] and gate["done"] == 1, gate)
KEEPS.clear()

random.choice = _real_choice
check.done()
