"""The deletion run's per-candidate pass (generate_deletion_proposals).

Before any score is computed, the run walks every library item once and
drops the ones it must never propose, then gathers what the score reads:

* skipped: a manual protection (title or TMDB id), a judge protection
  unless the owner rated the artist one star, a followed artist, a file of
  zero bytes, a recent "Keep" (title or id), a title the curator discussed,
  one consumed lately (unless rated one star), kids/family/children genres
  (text or list), a music artist the owner rated four stars or more (logged,
  five names and "+N more"),
* the rating: the *arr sources first, then the enrichment cache, else a
  neutral 5.5,
* the taste cosine against the item's prefetched embedding, the drop
  centroid's cosine, and a cosine that fails (wrong dimension) counted
  into one WARNING after the pass.

Other suites reach these lines on full runs; this one pins what each
branch decides, through the public entry point on the app's own database,
with fakes for the model and the network.

    python tests/test_deletion_run_prelim.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

conn = app_db()

import src.services.episodic_memory as epm  # noqa: E402
import src.services.llm_priority as llp  # noqa: E402
import src.services.media_enricher as me  # noqa: E402
import src.services.ollama_hosts as oh  # noqa: E402
import src.services.pillars as pillars  # noqa: E402
import src.services.reception as reception  # noqa: E402
import src.services.recommendations_engine as eng  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.soulsync_client as ss  # noqa: E402
import src.services.subtitle_signals as subs  # noqa: E402
import src.services.verdict_cache as vc  # noqa: E402
import src.services.wikidata as wikidata  # noqa: E402
import src.vector_store.chromadb_wrapper as cw  # noqa: E402
from src.config import settings  # noqa: E402
from src.database.models import EncryptedTasteVector, TasteVectorEntry, User  # noqa: E402

DIM = 8


def unit(i):
    v = [0.0] * DIM
    v[i] = 1.0
    return v


# ── fakes: vectors, hosts, GPU gate, network top-ups, the model ─────────────
_vectors: dict = {}


async def _run_chroma(fn, *a, **k):
    return fn(*a, **k)


class _Chroma:
    def get_by_ids(self, ids, chunk_size=1000):
        return {i: {"id": i, "embedding": _vectors[i]} for i in ids if i in _vectors}


cw.get_chroma_db = lambda: _Chroma()
cw.run_chroma = _run_chroma
sn.load_tech_index = lambda: {}

HOST = oh.OllamaHost(url="http://judge.invalid:11434", profile="large", num_ctx=8192)
eng.host_for = lambda role: HOST
oh.routed_host = lambda role: HOST
oh.judge_fallback = lambda: False
eng._judge_lane = lambda: (True, "")


class _Lane:
    url = HOST.url


async def _curator_start(owner="", **kw):
    return _Lane()


async def _evict(model, url=None):
    return None


async def _pitcher(url=None):
    return "fake-pitcher"


async def _digest(url, model):
    return "digest0"


async def _no_topup(*a, **k):
    return False


async def _fill(category, items):
    return 0


llp.curator_start = _curator_start
llp.curator_done = lambda priority=None, lane=None: None
llp.evict_if_resident = _evict
llp.gate_contested = lambda lane=None: False
llp.resolve_pitcher_model = _pitcher
vc.bake_digest = _digest
me.topup_significance = _no_topup
reception.topup_reception = _no_topup
wikidata.topup_wikidata = _no_topup
subs.topup_subtitle_metrics = _no_topup
eng.fill_deferred = _fill

judged: list = []        # (title, the item handed to the evidence builder)


async def _build_evidence(item, user_id, category, db=None, host=None):
    judged.append((item.get("title"), item))
    return {"facts": f"TITLE: {item.get('title')}", "flags": {}, "law_extra": ""}


async def _adjudicate(facts, *, model=None, skip_priority=False, law_extra="", host=None):
    return {"verdict": "CUT", "protecting_pillar": "NONE", "reasoning": "far off"}


async def _monologue(facts, verdict, *, lang_directive="", model=None,
                     skip_priority=False, host=None):
    return "A pitch."


pillars.build_evidence = _build_evidence
pillars.adjudicate = _adjudicate
pillars.write_monologue = _monologue


async def _no_considerations(user_id, profiles, media_category=None, top_k=3):
    return [[] for _ in profiles]


epm.retrieve_considerations_many = _no_considerations
settings.PILLARS_ENABLED = True
settings.DELETION_POOL_SIZE = 20


# What the input loader found, topped up per run (the real loader runs first).
EXTRA: dict = {}
_real_load = eng._load_deletion_inputs


def _load(user_id, category, arr_items):
    ctx = _real_load(user_id, category, arr_items)
    for k, v in EXTRA.items():
        ctx[k] = (set(ctx.get(k) or ()) | v) if isinstance(v, set) else v
    return ctx


eng._load_deletion_inputs = _load

# The scored candidates the pass led to, as the keep-values step sees them.
SCORED: dict = {}
_real_kv = eng._apply_keep_values


async def _kv(user_id, category, scored_candidates):
    SCORED.clear()
    SCORED.update({c["item"]["title"]: dict(c) for c in scored_candidates})
    return await _real_kv(user_id, category, scored_candidates)


eng._apply_keep_values = _kv

CACHED: dict = {}
eng._bulk_cached_ratings = lambda items, cat: dict(CACHED)


async def _nobody_followed():
    return []


ss.watchlist_artists = _nobody_followed
ss._configured = lambda: True

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="Owner", is_admin=True))
    db.flush()
    db.add(TasteVectorEntry(user_id=1, summary_text="[MUSIC] jazz\n[MOVIE] slow dramas",
                            genre_affinity=json.dumps({"music": {"genre_affinity": {"jazz": 1.0}}})))
    for cat in ("music", "movie"):
        db.add(EncryptedTasteVector(user_id=1, media_category=cat, salt="unencrypted",
                                    encrypted_blob=json.dumps({"embedding": unit(0), "version": 0,
                                                               "cal_p10": 0.0, "cal_p90": 0.9})))
    db.commit()

_now = datetime.now(timezone.utc).replace(tzinfo=None)


def item(n, title, category="movie", vec=1, **kw):
    service = "lidarr" if category == "music" else "radarr"
    key = f"{service}:{800 + n}"
    if isinstance(vec, int):
        _vectors[key] = unit(vec)
    elif vec is not None:
        _vectors[key] = vec
    it = {"title": title, "plex_rating_key": key, "arr_id": 800 + n,
          "service": service, "size_mb": 9000 - 10 * n, "genres": "Drama",
          "overview": f"About {title}.", "category": category,
          "added": (_now - timedelta(days=100 + n)).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if category == "movie":
        it["tmdb_id"] = 800 + n
    it.update(kw)
    return it


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def has(self, level, needle):
        return any(r.levelno == level and needle in r.getMessage() for r in self.records)


def run(items, category="movie"):
    SCORED.clear()
    eng.DELETION_RUN_SUMMARY.clear()
    with conn.get_db_session() as db:
        from src.database.models import DeletionProposal, JudgeVerdict
        db.query(DeletionProposal).delete()
        db.query(JudgeVerdict).delete()
        db.commit()
    log, level = _Capture(), eng.logger.level
    eng.logger.addHandler(log)
    eng.logger.setLevel(logging.DEBUG)
    try:
        asyncio.run(eng.generate_deletion_proposals(1, items, category=category))
    finally:
        eng.logger.removeHandler(log)
        eng.logger.setLevel(level)
    return log


def _day(ago):
    return (_now - timedelta(days=ago)).strftime("%Y-%m-%d")


# ── movies: the skip filters, the rating sources, the cosines ──────────────
MOVIES = [
    item(1, "Plain", released=_day(32)),
    item(2, "Arr Rated", ratings={"tmdb": {"value": 8.0, "votes": 100}}),
    item(3, "Cache Rated"),
    item(4, "Both Rated", ratings={"imdb": {"value": 3.0, "votes": 50}}),
    item(5, "Protected Title"),
    item(6, "Protected Id"),
    item(7, "Zero Bytes", size_mb=0),
    item(8, "No Size", size_mb=None),
    item(9, "Kept Lately"),
    item(10, "Kept Id"),
    item(11, "Discussed"),
    item(12, "Seen Lately"),
    item(13, "Family Night", genres="Animation, Family"),
    item(14, "Kids List", genres=["Comedy", "Children"]),
    item(15, "Kids Upper", genres="KIDS"),
    item(16, "No Embedding", vec=None),
    item(17, "Wrong Shape", vec=[1.0, 0.0, 0.0]),
    item(18, "Like Dropped", vec=2),
    item(19, "Premiered Lately", released=_day(5)),
    item(20, "Not Out Yet", released=_day(-3)),
]
CACHED.update({"enriched:movie:803": (None, 7.25, []),
               "enriched:movie:804": (None, 9.0, [])})
EXTRA.update({
    "protected": {"Protected Title", "806"},
    "rejected_recent": {"Kept Lately", "810"},
    "curator_positioned": {"Discussed"},
    "recent_watched": {"Seen Lately"},
    "drop_vector": unit(2),
    "drop_anchors": (0.0, 1.0),
})
log = run(MOVIES)
check("movies: exactly the unfiltered titles are scored",
      sorted(SCORED) == sorted(["Plain", "Arr Rated", "Cache Rated", "Both Rated",
                                "No Embedding", "Wrong Shape", "Like Dropped"]),
      sorted(SCORED))
for t in ("Protected Title", "Protected Id", "Zero Bytes", "No Size", "Kept Lately",
          "Kept Id", "Discussed", "Seen Lately", "Family Night", "Kids List",
          "Kids Upper", "Premiered Lately", "Not Out Yet"):
    check(f"...{t!r} is skipped", t not in SCORED)
check("...the run says how many wait for reviews and scores",
      log.has(logging.INFO, "[deletions] 2 title(s) released under 31 days ago wait: "
                            "Not Out Yet, Premiered Lately"))
check("...the pass keeps 7 of 20: 5 with an embedding, the two others without",
      log.has(logging.INFO, "[deletions] movie: 5/7 candidates have embeddings; "
                            "cosine anchors p10=0.000 p90=0.900 (global)"))
check("...'No Embedding' and 'Wrong Shape' have no taste cosine: not scored from an embedding",
      all(SCORED[t]["taste_source"] != "embedding" for t in ("No Embedding", "Wrong Shape")),
      [SCORED[t]["taste_source"] for t in ("No Embedding", "Wrong Shape")])
check("...'Wrong Shape' fails its cosine: one WARNING after the pass, naming it",
      log.has(logging.WARNING, "[deletions] movie: taste cosine failed for 1 candidate(s)")
      and log.has(logging.WARNING, "(first: 'Wrong Shape': ValueError("))
p = SCORED["Plain"]
check("unrated: neutral 5.5, empty breakdown, no cached rating",
      (p["rating"], p["rating_breakdown"], p["arr_rating"], p["cached_rating"])
      == (5.5, {}, 0.0, None), (p["rating"], p["rating_breakdown"], p["arr_rating"]))
p = SCORED["Arr Rated"]
check("*arr rating first: 8.0 from tmdb",
      (p["rating"], p["rating_breakdown"]) == (8.0, {"tmdb": 8.0}),
      (p["rating"], p["rating_breakdown"]))
p = SCORED["Cache Rated"]
check("no *arr rating: the enrichment cache's 7.25",
      (p["rating"], p["rating_breakdown"], p["arr_rating"], p["cached_rating"])
      == (7.25, {"tmdb_cache": 7.25}, 0.0, 7.25),
      (p["rating"], p["rating_breakdown"], p["cached_rating"]))
p = SCORED["Both Rated"]
check("both: the *arr rating wins over the cache",
      (p["rating"], p["rating_breakdown"], p["cached_rating"]) == (3.0, {"imdb": 3.0}, 9.0),
      (p["rating"], p["rating_breakdown"], p["cached_rating"]))
check("taste cosine 0 against the owner: full mismatch, from the embedding",
      SCORED["Plain"]["mismatch"] == 1.0 and SCORED["Plain"]["taste_source"] == "embedding",
      (SCORED["Plain"]["mismatch"], SCORED["Plain"]["taste_source"]))
check("drop centroid: a title like the dropped ones carries the full 20 points",
      SCORED["Like Dropped"]["score_terms"]["drop_penalty"] == 20.0,
      SCORED["Like Dropped"]["score_terms"])
check("...one unlike them carries none", SCORED["Plain"]["score_terms"]["drop_penalty"] == 0.0)

# ── music: owner ratings decide over protections and recent plays ───────────
EXTRA.clear()
CACHED.clear()
LOVED = ["Loved A", "Loved B", "Loved C", "Loved D", "Loved E", "Loved F"]
MUSIC = [item(30 + n, t, "music") for n, t in enumerate(LOVED)] + [
    item(40, "Judge Kept Low", "music"),
    item(41, "Judge Kept Plain", "music"),
    item(42, "Manual Kept Low", "music"),
    item(43, "Heard Low", "music"),
    item(44, "Heard Plain", "music"),
    item(45, "Mid Rated", "music"),
    item(46, "Just Below Loved", "music"),
]
EXTRA.update({
    "protected": {"Judge Kept Low", "Judge Kept Plain", "Manual Kept Low"},
    "judge_protected": {"Judge Kept Low", "Judge Kept Plain"},
    "recent_watched": {"Heard Low", "Heard Plain"},
    "user_rating_by_artist": {**{t.lower(): 9.0 for t in LOVED[:5]}, "loved f": 8.0,
                              "judge kept low": 2.0, "manual kept low": 2.0,
                              "heard low": 1.0, "mid rated": 6.0,
                              "just below loved": 7.9},
    "owner_low_artists": {"judge kept low", "manual kept low", "heard low"},
})
log = run(MUSIC, "music")
check("music: the scored artists",
      sorted(SCORED) == sorted(["Judge Kept Low", "Heard Low", "Mid Rated",
                                "Just Below Loved"]), sorted(SCORED))
check("...four stars or more is hard-protected (8.0 included, 7.9 not)",
      not set(LOVED) & set(SCORED) and "Just Below Loved" in SCORED)
check("...logged: five names sorted, '+1 more'",
      log.has(logging.INFO, "[deletions] hard-protected by ≥ 4-star user rating: 6 artist(s) — "
                            "Loved A, Loved B, Loved C, Loved D, Loved E, +1 more"))
check("...a judge protection gives way to the owner's one star", "Judge Kept Low" in SCORED)
check("...but not without it", "Judge Kept Plain" not in SCORED)
check("...a manual protection never gives way", "Manual Kept Low" not in SCORED)
check("...recent listening skips an artist unless rated one star",
      "Heard Low" in SCORED and "Heard Plain" not in SCORED)
check("...the owner's star rating rides along (6.0), none for others",
      SCORED["Mid Rated"]["user_rating"] == 6.0
      and SCORED["Judge Kept Low"]["user_rating"] == 2.0,
      (SCORED["Mid Rated"]["user_rating"], SCORED["Judge Kept Low"]["user_rating"]))
check("...one-star artists are flagged owner_low",
      SCORED["Heard Low"]["owner_low"] and not SCORED["Mid Rated"]["owner_low"])

# A movie run never reads artist ratings: the same names are not protected.
EXTRA.clear()
EXTRA["user_rating_by_artist"] = {"loved a": 9.0}
log = run([item(50, "Loved A")])
check("a movie titled like a loved artist is scored, with no user rating",
      "Loved A" in SCORED and SCORED["Loved A"]["user_rating"] is None, sorted(SCORED))
check("...and nothing is logged as hard-protected",
      not log.has(logging.INFO, "hard-protected by"))
EXTRA.clear()

check.done()
