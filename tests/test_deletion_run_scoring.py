"""The deletion run's scoring pass (generate_deletion_proposals).

After the per-candidate pass, every candidate gets one deletion score:

* the taste mismatch: the embedding cosine stretched between the
  anchors (the stored global ones, else the batch's), else the genre
  affinity damped to [0.3, 0.6], else the neutral NO_TASTE_MISMATCH,
  counted per source into one log line,
* the size term: a bloated tech profile scores (ratio - 1) x 12, capped,
  a normal one 0, no profile the log1p fallback; the profile is looked up
  by TMDB id, then TVDB id,
* the rating swings (arr/cache rating, the owner's stars), the owner's
  feedback (latest statement wins over the dislike list), the drop
  centroid, music listening depth (by mbid, else by name variants, logged
  at ten points or more) and the household's taste fit,
* the shortlist: above SHORTLIST_SCORE, or rated one star by the owner,
  sorted owner-low first, then by score, with the terms kept apart for
  the card's "Why?".

Other suites reach these lines on full runs; this one pins each term,
through the public entry point, on a synthetic per-candidate pass.

    python tests/test_deletion_run_scoring.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import logging
import math

conn = app_db()

import src.services.recommendations_engine as eng  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.soulsync_client as ss  # noqa: E402
from src.database.models import EncryptedTasteVector, TasteVectorEntry, User  # noqa: E402

DIM = 4


def unit(i):
    v = [0.0] * DIM
    v[i] = 1.0
    return v


with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="Owner", is_admin=True))
    db.flush()
    db.add(TasteVectorEntry(user_id=1, summary_text="[MUSIC] jazz\n[MOVIE] slow dramas",
                            genre_affinity=json.dumps({})))
    for cat in ("music", "movie"):
        db.add(EncryptedTasteVector(user_id=1, media_category=cat, salt="unencrypted",
                                    encrypted_blob=json.dumps({"embedding": unit(0), "version": 0,
                                                               "cal_p10": 0.0, "cal_p90": 0.9})))
    db.commit()


async def _nobody_followed():
    return []


ss.watchlist_artists = _nobody_followed
ss._configured = lambda: True

# What the input loader found, overridden per run (the real loader runs first).
EXTRA: dict = {}
_real_load = eng._load_deletion_inputs


def _load(user_id, category, arr_items):
    ctx = _real_load(user_id, category, arr_items)
    ctx.update(EXTRA)
    return ctx


eng._load_deletion_inputs = _load

# The per-candidate pass, replaced by a synthetic one.
PRELIM: list = []


async def _prelim(ctx, category, arr_items, followed, user_cmps, drop_cmp, cmp_vec, step):
    return [dict(p) for p in PRELIM]


eng._prelim_candidates = _prelim

# Tech profiles and the size-outlier verdict per mb_per_min.
TECH: dict = {}
OUTLIER: dict = {}
OUTLIER_CALLS: list = []
sn.load_tech_index = lambda: dict(TECH)


def _size_outlier(media_type, resolution, codec, mb_per_min, is_remux=False):
    OUTLIER_CALLS.append((media_type, resolution, codec, mb_per_min, is_remux))
    return OUTLIER.get(mb_per_min)


sn.size_outlier = _size_outlier

PLAYS: dict = {"name": {}, "mbid": {}}


def _variants(title):
    t = title.lower()
    return [t, t.replace(" ", "-")]


async def _play_maps(user_id):
    return dict(PLAYS["name"]), dict(PLAYS["mbid"]), _variants


eng._music_play_maps = _play_maps

# The shortlist as the keep-values step receives it; the run stops there.
SCORED: list = []


async def _kv(user_id, category, scored_candidates, reach):
    SCORED[:] = [dict(c) for c in scored_candidates]
    return None


eng._apply_keep_values = _kv


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def msgs(self):
        return [r.getMessage() for r in self.records]


def p(title, cosine=None, *, size_gb=0.0, rating=5.0, user_rating=None, drop_cos=None,
      hh_fits=None, **item):
    it = {"title": title, "genres": "", **item}
    return {"item": it, "cosine": cosine, "drop_cos": drop_cos, "hh_fits": hh_fits or [],
            "size_gb": size_gb, "rating": rating, "rating_breakdown": f"rated {rating}",
            "arr_rating": rating, "cached_rating": None, "user_rating": user_rating}


def run(prelim, category="movie", **extra):
    PRELIM[:] = prelim
    SCORED.clear()
    OUTLIER_CALLS.clear()
    EXTRA.clear()
    EXTRA.update({"ts_genres": {}, "feedback_sentiment_lc": {}, "disliked_lc": set(),
                  "drop_anchors": None, "cal_anchors": (0.0, 0.9),
                  "user_rating_by_artist": {}})
    EXTRA.update(extra)
    log, level = _Capture(), eng.logger.level
    eng.logger.addHandler(log)
    eng.logger.setLevel(logging.DEBUG)
    try:
        out = asyncio.run(eng.generate_deletion_proposals(
            1, [x["item"] for x in prelim], category=category))
    finally:
        eng.logger.removeHandler(log)
        eng.logger.setLevel(level)
    return out, log, {c["item"]["title"]: c for c in SCORED}


def close(a, b):
    return a is not None and b is not None and abs(a - b) < 1e-6


# ── movies: taste sources, size, swings, feedback, drop, household ─────────
TECH.update({("tmdb", 2): {"media_type": "movie", "resolution": "1080", "codec": "h264",
                           "mb_per_min": 50.0},
             ("tmdb", 3): {"media_type": "movie", "resolution": "2160", "codec": "hevc",
                           "mb_per_min": 60.0, "is_remux": True},
             ("tvdb", 7): {"media_type": "movie", "resolution": "720", "codec": "h264",
                           "mb_per_min": 70.0}})
OUTLIER.update({50.0: {"verdict": "bloated", "ratio": 2.0},
                60.0: {"verdict": "normal", "ratio": 1.1},
                70.0: {"verdict": "bloated", "ratio": 5.0}})

out, log, S = run([
    p("Film A", 0.0, size_gb=2.0, tmdb_id=1),
    p("Film B", 0.45, size_gb=8.0, rating=7.0, tmdb_id=2),
    p("Film C", None, size_gb=4.0, rating=2.0, drop_cos=0.5, tmdb_id=3,
      genres="Drama, Horror", hh_fits=[("Member A", 0.95, 1.0)]),
    p("Film D", None, tmdb_id=4),
    p("Film E", 0.0, rating=3.0, hh_fits=[("Member A", 0.95, 0.5), ("Member B", 0.5, 1.0)]),
    p("Film F", 0.0),
    p("Film G", 0.9, rating=1.0, tmdb_id=99, tvdb_id=7),
], ts_genres={"drama": 0.5, "horror": 0.2},
   feedback_sentiment_lc={"film b": ("negative", 3.0), "film e": ("positive", 1.0),
                          "film f": ("positive", 0.5)},
   disliked_lc={"film c", "film f"}, drop_anchors=(0.0, 1.0))

check("movie: the run stops at the keep-values step", out == [])
check("movie: shortlist above the bar, sorted by score",
      [c["item"]["title"] for c in SCORED]
      == ["Film A", "Film B", "Film F", "Film C", "Film G", "Film E"],
      [(c["item"]["title"], round(c["score"], 2)) for c in SCORED])
check("movie: neutral taste (25 points) stays under the bar", "Film D" not in S)

a = S["Film A"]
check("A: embedding mismatch against the stored anchors", close(a["mismatch"], 1.0)
      and a["taste_source"] == "embedding" and a["score_terms"]["taste_src"] == "embedding")
check("A: no tech profile -> log1p size", close(a["score_terms"]["size_pts"], math.log1p(2.0) * 5)
      and a["score_terms"]["size_ratio"] is None and a["score_terms"]["size_gb"] == 2.0)
check("A: score", close(a["score"], 80 + math.log1p(2.0) * 5), a["score"])
check("A: carried fields", a["rating_breakdown"] == "rated 5.0" and a["arr_rating"] == 5.0
      and a["cached_rating"] is None and a["user_rating"] is None and a["owner_low"] is False
      and a["rating"] == 5.0)
check("A: neutral terms", a["score_terms"]["feedback_swing"] == 0.0
      and a["score_terms"]["drop_penalty"] == 0.0 and a["score_terms"]["play_prot"] == 0.0
      and a["score_terms"]["plays"] == 0 and a["score_terms"]["household_taste_pts"] == 0.0
      and a["score_terms"]["household_name"] is None
      and a["score_terms"]["user_rating_swing"] == 0.0)

b = S["Film B"]
check("B: cosine between anchors", close(b["mismatch"], 0.5))
check("B: bloated profile -> (ratio-1) x 12", close(b["score_terms"]["size_pts"], 12.0)
      and b["score_terms"]["size_ratio"] == 2.0)
check("B: rating swing protects", close(b["score_terms"]["rating_swing"], 8.0))
check("B: negative feedback, weight capped at 2", close(b["score_terms"]["feedback_swing"], 30.0))
check("B: score", close(b["score"], 40 + 12 - 8 + 30), b["score"])

c = S["Film C"]
check("C: genre fallback damped", close(c["mismatch"], 0.6 - 0.3 * 0.7)
      and c["taste_source"] == "genre")
check("C: normal profile -> 0 size, no ratio; remux flag passed",
      c["score_terms"]["size_pts"] == 0.0 and c["score_terms"]["size_ratio"] is None
      and ("movie", "2160", "hevc", 60.0, True) in OUTLIER_CALLS)
check("C: low rating penalises", close(c["score_terms"]["rating_swing"], -12.0))
check("C: bare dislike-list entry", c["score_terms"]["feedback_swing"] == 15.0)
check("C: drop penalty stretched by the drop anchors", close(c["score_terms"]["drop_penalty"], 10.0))
check("C: household taste only against an embedding mismatch",
      c["score_terms"]["household_taste_pts"] == 0.0 and "_household_taste" not in c["item"])
check("C: score", close(c["score"], (0.6 - 0.21) * 80 + 12 + 15 + 10), c["score"])

e = S["Film E"]
check("E: positive feedback pulls away", close(e["score_terms"]["feedback_swing"], -15.0))
check("E: household term from the heaviest fit x weight",
      close(e["score_terms"]["household_taste_pts"], 80 * 1.0 * 0.5)
      and e["score_terms"]["household_name"] == "Member B")
check("E: strongest fit tagged on the item",
      e["item"].get("_household_taste") == {"name": "Member A", "fit": 0.95})
check("E: score", close(e["score"], 80 + 8 - 15 - 40), e["score"])

f = S["Film F"]
check("F: a recorded positive statement beats the dislike list",
      close(f["score_terms"]["feedback_swing"], -15.0 * 0.5))

g = S["Film G"]
check("G: profile by TVDB id when TMDB misses; size capped",
      close(g["score_terms"]["size_pts"], eng.SIZE_PTS_CAP) and g["score_terms"]["size_ratio"] == 5.0
      and ("movie", "720", "h264", 70.0, False) in OUTLIER_CALLS)
check("G: score", close(g["score"], 0 + 25 + 16), g["score"])

msgs = log.msgs()
check("movie: anchors log (global)", any("5/7 candidates have embeddings" in m
                                         and "p10=0.000 p90=0.900 (global)" in m for m in msgs), msgs)
check("movie: taste-source counts logged",
      any("taste sources: 5 embedding, 1 genre-fallback, 1 without any taste signal" in m
          for m in msgs), msgs)
check("movie: no listening-depth line", not any("listening-depth" in m for m in msgs))

# ── batch anchors; all-embedding run logs no taste-source line ──────────────
out, log, S = run([p("Film H", 0.61), p("Film I", 0.665, rating=3.0)], cal_anchors=None)
msgs = log.msgs()
check("batch: anchors from the batch (fallback under 20 cosines)",
      any("p10=0.610 p90=0.720 (batch)" in m for m in msgs), msgs)
check("batch: mismatch against batch anchors", close(S["Film H"]["mismatch"], 1.0)
      and close(S["Film I"]["mismatch"], 0.5), {t: c["mismatch"] for t, c in S.items()})
check("batch: no taste-source line when every candidate has an embedding",
      not any("taste sources" in m for m in msgs))

out, log, S = run([p("Film J", 0.0), p("Film K", None, genres="Drama")])
check("no genre stats: neutral taste is still counted and logged",
      any("taste sources: 1 embedding, 0 genre-fallback, 1 without any taste signal" in m
          for m in log.msgs()), log.msgs())

# ── music: listening depth, owner stars, owner-low shortlist ────────────────
PLAYS["mbid"] = {"mb-a": 200}
PLAYS["name"] = {"artist-b": 12, "artist c": 2, "artist a": 999}
out, log, S = run([
    p("Artist A", 0.0, user_rating=2.0, musicbrainz_id="mb-a"),
    p("Artist B", 0.0),
    p("Artist C", 0.9, user_rating=2.0),
    p("Artist D", 0.9, user_rating=10.0),
], category="music", user_rating_by_artist={"artist c": 1.0, "artist d": 10.0})

check("music: owner-low first, then by score, high-rated low score dropped",
      [c["item"]["title"] for c in SCORED] == ["Artist C", "Artist A", "Artist B"],
      [(c["item"]["title"], round(c["score"], 2)) for c in SCORED])
ma, mb, mc = S["Artist A"], S["Artist B"], S["Artist C"]
check("A: plays by mbid win over the name map", ma["score_terms"]["plays"] == 200
      and close(ma["score_terms"]["play_prot"], 30.0))
check("A: the owner's stars swing x 6", close(ma["score_terms"]["user_rating_swing"], -18.0))
check("A: score", close(ma["score"], 80 + 18 - 30), ma["score"])
check("B: plays by name variant", mb["score_terms"]["plays"] == 12
      and close(mb["score_terms"]["play_prot"], math.log1p(12) * 6))
check("C: two plays protect nothing; owner-low shortlisted under the bar",
      mc["score_terms"]["plays"] == 2 and mc["score_terms"]["play_prot"] == 0.0
      and mc["owner_low"] is True and mc["score"] < eng.SHORTLIST_SCORE)
msgs = log.msgs()
check("music: listening-depth line lists the protected artists",
      any("listening-depth protection on 2 artist(s): Artist A (200 plays, -30.0), "
          f"Artist B (12 plays, -{round(math.log1p(12) * 6, 1)})" in m for m in msgs), msgs)

check.done()
