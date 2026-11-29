"""An artist the owner rated one star or less reaches the deletion judge
(2026-11-29, owner's call after a check of the 11-28 backup: of 47 artists
with a one-star track, 31 were held out by the 90-day recent-play veto,
~10 never reached the judge on +18 points, and three were kept - and
protected for good - for significance despite "1/5 stars").

* the 90-day recent-play veto does not hold a one-star artist back;
* a JUDGE protection gives way to it, a manual one never does;
* it is shortlisted whatever its score and judged first;
* the highest rating counts: a better-rated track keeps the old behaviour;
* a judge keep on anything but the household pillar becomes the owner's
  call ("owner_rating" guard), never a protection.

    python tests/test_owner_low_rating.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import json
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy.orm import sessionmaker

import src.database.connection as conn
import src.services.episodic_memory as epm
import src.services.llm_priority as llp
import src.services.recommendations_engine as eng
import src.services.size_norms as sn
import src.services.soulsync_client as ss
import src.vector_store.chromadb_wrapper as cw
from src.config import settings
from src.database.models import (Base, EncryptedTasteVector, PlexRating, ProtectedMedia,
                                 TasteVectorEntry, WatchHistoryEntry)
from _checks import memory_engine, with_users

# ── the pure parts ──────────────────────────────────────────────────────────
R = {"low": 2.0, "half": 1.0, "mixed": 4.0, "liked": 8.0}
check("one star or less is low; music only; two stars and up is not",
      eng.owner_low_rated("music", "Low", R) and eng.owner_low_rated("music", "HALF", R)
      and not eng.owner_low_rated("music", "Mixed", R)
      and not eng.owner_low_rated("music", "Liked", R)
      and not eng.owner_low_rated("movie", "Low", R)
      and not eng.owner_low_rated("music", "Unrated", R)
      and not eng.owner_low_rated("music", None, R))

low_cand = {"owner_low": True, "user_rating": 2.0}
keep = {"verdict": "HARD_KEEP", "protecting_pillar": "CUSTODIAN", "reasoning": "x"}
f = eng.owner_rating_floor(keep, low_cand)
check("a significance keep of a one-star artist becomes the owner's call",
      f["verdict"] == "STAGNANT" and f["_guard"] == "owner_rating"
      and f["protecting_pillar"] == "NONE" and f["_guard_detail"] == "1/5 stars"
      and f["reasoning"] == "x")
check("...so does a keep-with-flag on resonance or taste",
      eng.owner_rating_floor({"verdict": "KEEP_WITH_FLAG", "protecting_pillar": "RESONANCE"},
                             low_cand)["verdict"] == "STAGNANT"
      and eng.owner_rating_floor({"verdict": "HARD_KEEP", "protecting_pillar": "EGO"},
                                 low_cand)["verdict"] == "STAGNANT")
check("the household pillar still keeps (another member's engagement)",
      eng.owner_rating_floor({"verdict": "HARD_KEEP", "protecting_pillar": "HOUSEHOLD"},
                             low_cand) is None
      and eng.owner_rating_floor(keep, low_cand, household_claim="Ana") is None)
check("a CUT, STAGNANT or EVALUATE is left as the judge gave it",
      all(eng.owner_rating_floor({"verdict": v, "protecting_pillar": "NONE"}, low_cand) is None
          for v in ("CUT", "STAGNANT", "EVALUATE")))
check("an artist without a one-star rating keeps the judge's keep",
      eng.owner_rating_floor(keep, {"owner_low": False, "user_rating": 8.0}) is None
      and eng.owner_rating_floor(keep, {}) is None)
check("the card has its own reason line, and the note its own stance",
      "owner_rating" in __import__("src.services.pillars", fromlist=["_"])._GUARD_STANCE)

# ── end to end: the music run up to the judge, on an in-memory DB ────────────
engine = memory_engine()
Base.metadata.create_all(engine)
with_users(engine, 1)
Session = sessionmaker(bind=engine)


@contextmanager
def _session():
    db = Session()
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


conn.get_db_session = _session
eng.get_db_session = _session

DIM = 8


def unit(i):
    v = [0.0] * DIM
    v[i] = 1.0
    return v


TASTE = unit(0)
# Close to the taste: a mismatch far under the shortlist bar on its own.
NEAR = [0.95, 0.31, 0, 0, 0, 0, 0, 0]


class _FakeChroma:
    def __init__(self):
        self.vectors = {}

    def get_by_ids(self, ids, chunk_size=1000):
        return {i: {"id": i, "embedding": self.vectors[i]} for i in ids if i in self.vectors}


chroma = _FakeChroma()
cw.get_chroma_db = lambda: chroma


async def _run_chroma(fn, *a, **k):
    return fn(*a, **k)


async def _pitcher(url=None):
    return "test-model"


async def _no_follows():
    return []


cw.run_chroma = _run_chroma
eng._bulk_cached_ratings = lambda items, cat: {}
sn.load_tech_index = lambda: {}
llp.resolve_pitcher_model = _pitcher
ss.watchlist_artists = _no_follows
ss._configured = lambda: False
eng._judge_lane = lambda: (False, "test stops before the judge")
settings.PILLARS_ENABLED = True

considered: list = []


async def _considerations(user_id, profiles, media_category=None, top_k=3):
    considered.extend(sys._getframe(1).f_locals["_consider_slice"])
    return [[] for _ in profiles]


epm.retrieve_considerations_many = _considerations

now = datetime.now(timezone.utc).replace(tzinfo=None)
with _session() as db:
    db.add(TasteVectorEntry(user_id=1, summary_text="[MUSIC] test taste",
                            genre_affinity=json.dumps({"music": {"genre_affinity": {}}})))
    db.add(EncryptedTasteVector(user_id=1, media_category="music", salt="unencrypted",
                                encrypted_blob=json.dumps({"embedding": TASTE, "cal_p10": 0.0,
                                                           "cal_p90": 0.9, "version": 0})))
    for i, (artist, rating) in enumerate([
            ("Played Low", 2.0), ("Quiet Low", 2.0), ("Judge Kept Low", 2.0),
            ("Manual Kept Low", 2.0), ("Mixed", 2.0), ("Mixed", 6.0), ("Played Fine", 6.0)]):
        db.add(PlexRating(user_id=1, plex_item_id=f"t{i}", media_type="track",
                          rating=rating, artist_name=artist))
    for artist in ("Played Low", "Played Fine", "Mixed"):
        db.add(WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id=f"p-{artist}",
                                 media_type="music", title="a song",
                                 series_title=artist, viewed_at=now - timedelta(days=3),
                                 completed=True))
    db.add(ProtectedMedia(user_id=1, identifier="Judge Kept Low", category="music",
                          source="judge", verdict="HARD_KEEP", title="Judge Kept Low"))
    db.add(ProtectedMedia(user_id=1, identifier="Manual Kept Low", category="music",
                          source="manual", title="Manual Kept Low"))
    db.add(ProtectedMedia(user_id=1, identifier="Judge Kept Fine", category="music",
                          source="judge", verdict="HARD_KEEP", title="Judge Kept Fine"))


def artist(title, vec=NEAR):
    key = f"plex:{title}"
    chroma.vectors[key] = vec
    return {"title": title, "plex_rating_key": key, "size_mb": 900, "genres": "",
            "service": "plex", "arr_id": key, "category": "music"}


considered.clear()
asyncio.run(eng.generate_deletion_proposals(
    1, [artist(t) for t in ("Played Low", "Quiet Low", "Judge Kept Low", "Manual Kept Low",
                            "Mixed", "Played Fine", "Judge Kept Fine", "Far Unrated")[:-1]]
    + [artist("Far Unrated", unit(1))], category="music"))
order = [c["item"]["title"] for c in considered]
got = {c["item"]["title"]: c for c in considered}
check("recently played, rated one star: past the 90-day veto", "Played Low" in got, order)
check("near the taste, rated one star: shortlisted under the score bar",
      "Quiet Low" in got and got["Quiet Low"]["score"] <= eng.SHORTLIST_SCORE, order)
check("a judge protection gives way to the one-star rating", "Judge Kept Low" in got, order)
check("a manual protection never does", "Manual Kept Low" not in got, order)
check("the highest rating counts: a two-star track keeps the recent-play veto",
      "Mixed" not in got, order)
check("an artist without a one-star rating keeps the old rules",
      "Played Fine" not in got and "Judge Kept Fine" not in got, order)
check("a far unrated artist is still shortlisted on taste", "Far Unrated" in got, order)
check("the one-star artists are judged first, ahead of the score order",
      order.index("Far Unrated") > max(order.index(t) for t in
                                        ("Played Low", "Quiet Low", "Judge Kept Low"))
      and got["Far Unrated"]["score"] > got["Quiet Low"]["score"], order)
check("...and carry the flag and the rating the judge and the floor read",
      got["Quiet Low"]["owner_low"] is True and got["Quiet Low"]["user_rating"] == 2.0
      and got["Far Unrated"]["owner_low"] is False)

check.done()
