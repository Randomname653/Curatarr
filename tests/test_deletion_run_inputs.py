"""The deletion run's input loads, where they fail (generate_deletion_proposals).

Before scoring, a run reads the owner's taste profile and every veto that
shields a title: protections, the keep-cooldown, the curator's stances in
chat, the recent-watch veto and, for music, the Plex artist ratings.
test_deletion_run_characterisation pins what these loads drop when they
read fine; this suite pins what happens when they don't:

* a veto that cannot be read stops the category: nothing is proposed, the
  run record names the veto, and a WARNING says which one,
* a taste blob that is no object, or an old encrypted (v1) one, is scored
  without the taste signals, logged and named on the run record,
* unreadable household taste profiles leave the owner's taste alone in
  charge: logged, the run is not stopped.

Everything runs through the public entry point on the app's own database,
with the judge lane closed so the run ends after scoring.

    python tests/test_deletion_run_inputs.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import logging
from types import SimpleNamespace

conn = app_db()

import src.database.models as models  # noqa: E402
import src.services.episodic_memory as epm  # noqa: E402
import src.services.llm_priority as llp  # noqa: E402
import src.services.recommendations_engine as eng  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.soulsync_client as ss  # noqa: E402
import src.vector_store.chromadb_wrapper as cw  # noqa: E402
from src.config import settings  # noqa: E402
from src.database.connection import get_db_session  # noqa: E402
from src.database.models import (ConversationMessage,  # noqa: E402
                                 EncryptedTasteVector, TasteVectorEntry, User)
from src.services.i18n import word  # noqa: E402

DIM = 8


def unit(i):
    v = [0.0] * DIM
    v[i] = 1.0
    return v


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def warnings(self, needle):
        return [r for r in self.records
                if r.levelno >= logging.WARNING and needle in r.getMessage()]


class _Unreadable:
    """A model whose columns raise, as a table the run cannot read."""

    def __getattr__(self, name):
        raise RuntimeError("no such table")


async def _run_chroma(fn, *a, **k):
    return fn(*a, **k)


async def _pitcher(url=None):
    return "test-model"


async def _no_cons_many(profiles):
    return [[] for _ in profiles]


async def _no_follows():
    return []


_vectors = {}
cw.run_chroma = _run_chroma
cw.get_chroma_db = lambda: SimpleNamespace(
    get_by_ids=lambda ids, chunk_size=1000: {
        i: {"id": i, "embedding": _vectors[i]} for i in ids if i in _vectors})
eng._bulk_cached_ratings = lambda items, cat: {}
sn.load_tech_index = lambda: {}
llp.resolve_pitcher_model = _pitcher
eng._judge_lane = lambda: (False, "test stops before the judge")
epm.retrieve_considerations_many = lambda uid, profiles, **k: _no_cons_many(profiles)
ss.watchlist_artists = _no_follows
settings.PILLARS_ENABLED = True

with get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    db.commit()


def seed(category, blob):
    with get_db_session() as db:
        db.query(TasteVectorEntry).delete()
        db.query(EncryptedTasteVector).delete()
        db.add(TasteVectorEntry(
            user_id=1, summary_text=f"[{category.upper()}] taste",
            genre_affinity=json.dumps({category: {"genre_affinity": {"drama": 1.0}}})))
        db.add(EncryptedTasteVector(user_id=1, media_category=category,
                                    salt="unencrypted", encrypted_blob=blob))
        db.commit()


GOOD = json.dumps({"version": 0, "embedding": unit(0)})


def items(category):
    svc = {"movie": "radarr", "music": "lidarr"}[category]
    out = []
    for title in ("Alpha", "Beta"):
        key = f"{svc}:{title}"
        _vectors[key] = unit(1)
        out.append({"title": title, "plex_rating_key": key, "size_mb": 40 * 1024,
                    "genres": "Drama", "service": svc, "arr_id": 1})
    return out


def run(category="movie"):
    eng.DELETION_RUN_SUMMARY.clear()
    log = _Capture()
    eng.logger.addHandler(log)
    try:
        got = asyncio.run(eng.generate_deletion_proposals(1, items(category),
                                                          category=category))
    finally:
        eng.logger.removeHandler(log)
    return got, eng.DELETION_RUN_SUMMARY.get(category) or {}, log


def en(s):
    return word(s or "", "en")


# ── every load readable: the run reaches the (closed) judge lane ────────────
seed("movie", GOOD)
got, summary, log = run()
check(f"readable loads: the run is stopped by the judge lane only ({en(summary.get('stopped'))!r})",
      "test stops before the judge" in en(summary.get("stopped"))
      and "could not read" not in en(summary.get("stopped")))
check("...and scores without degradation", not summary.get("degraded"))

# ── a veto that cannot be read stops the category ───────────────────────────


def guard_case(label, category, needle, warn, patch, undo):
    seed(category, GOOD)
    patch()
    try:
        got, summary, log = run(category)
    finally:
        undo()
    stopped = en(summary.get("stopped"))
    check(f"{label}: nothing proposed", got == [])
    check(f"{label}: the run record names it ({stopped!r})",
          stopped.startswith(f"could not read {needle};")
          and "nothing proposed" in stopped)
    check(f"{label}: logged at WARNING", log.warnings(warn))
    check(f"{label}: no other veto is blamed",
          all(other not in stopped for other in
              ("keep-cooldown", "curator stances", "recent-watch veto", "Plex artist ratings")
              if other != needle))


_real = {"dp": models.DeletionProposal, "wh": models.WatchHistoryEntry,
         "pr": models.PlexRating, "pooled": eng._pooled, "pos": eng.positioned_titles}


def _swap(name, value):
    return lambda: setattr(models, name, value)


def _cooldown_patch():
    eng._pooled = lambda u, c: {}
    models.DeletionProposal = _Unreadable()


def _cooldown_undo():
    eng._pooled = _real["pooled"]
    models.DeletionProposal = _real["dp"]


guard_case("keep-cooldown unreadable", "movie", "keep-cooldown",
           "keep-cooldown load failed", _cooldown_patch, _cooldown_undo)

with get_db_session() as db:
    db.add(ConversationMessage(user_id=1, role="assistant", thread_id="t1",
                               content="Alpha is a keeper."))
    db.commit()


def _stance_boom(blob, titles):
    raise RuntimeError("stance scan broke")


guard_case("curator stances unreadable", "movie", "curator stances",
           "curator-stance scan failed",
           lambda: setattr(eng, "positioned_titles", _stance_boom),
           lambda: setattr(eng, "positioned_titles", _real["pos"]))

guard_case("recent-watch veto unreadable", "movie", "recent-watch veto",
           "watch-history veto check failed",
           _swap("WatchHistoryEntry", _Unreadable()), _swap("WatchHistoryEntry", _real["wh"]))

guard_case("music artist ratings unreadable", "music", "Plex artist ratings",
           "artist-rating preload failed",
           _swap("PlexRating", _Unreadable()), _swap("PlexRating", _real["pr"]))

# the same unreadable ratings table is never read outside music
seed("movie", GOOD)
models.PlexRating = _Unreadable()
try:
    got, summary, log = run("movie")
finally:
    models.PlexRating = _real["pr"]
check("an unreadable ratings table does not stop a movie run",
      "could not read" not in en(summary.get("stopped"))
      and not log.warnings("artist-rating preload failed"))

# ── an unreadable taste blob degrades loudly, the run goes on ───────────────
for label, blob, warn in (
        ("a taste blob that is a list", json.dumps([1, 2]), "taste blob is corrupt"),
        ("an encrypted (v1) taste blob", json.dumps({"version": 1, "embedding": unit(0)}),
         "taste blob is encrypted (v1)")):
    seed("movie", blob)
    got, summary, log = run()
    check(f"{label}: logged at WARNING", log.warnings(warn))
    check(f"{label}: named on the run record ({en(summary.get('degraded'))!r})",
          "taste vector and owner feedback" in en(summary.get("degraded")))
    check(f"{label}: the run is not stopped by it",
          "could not read" not in en(summary.get("stopped")))

# ── unreadable household tastes: the owner's taste alone, not a stop ────────
_real_household = eng._load_household_tastes


def _household_boom(owner_id, category):
    raise RuntimeError("household profiles broke")


seed("movie", GOOD)
eng._load_household_tastes = _household_boom
try:
    got, summary, log = run()
finally:
    eng._load_household_tastes = _real_household
check("unreadable household tastes are logged at WARNING",
      log.warnings("household taste profiles unreadable"))
check("...and neither stop nor degrade the run",
      "could not read" not in en(summary.get("stopped")) and not summary.get("degraded"))

check.done()
