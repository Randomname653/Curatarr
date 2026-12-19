"""The deletion run's music listening depth (generate_deletion_proposals).

Before scoring a music category, the run counts the owner's plays per
artist in one grouped read of the watch history; the count becomes the
score's listening-depth protection (``plays`` in the score terms).

* an artist is matched on its MusicBrainz id first; with no plays under
  the id, on its name (case does not matter), taking the best of the
  dash-folded spellings rather than their sum,
* only real listens count: a completed play or one that ran at least
  REAL_LISTEN_MS; skips, another user's plays and other media do not,
* artists protected by 10 points or more are logged with their counts,
* a failed read stops the music category: nothing is judged, the run
  record says why and a WARNING is logged,
* other categories never read the play map.

test_deletion_run_characterisation pins one heavily played artist on a
full run; this suite pins the rest, through the public entry point on
the app's own database, with fakes for the model and the network.

    python tests/test_deletion_run_play_maps.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

conn = app_db()

import src.database.connection as dbc  # noqa: E402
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
from src.database.models import (EncryptedTasteVector, TasteVectorEntry, User,  # noqa: E402
                                 WatchHistoryEntry)
from src.services.i18n import word  # noqa: E402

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
eng._bulk_cached_ratings = lambda items, cat: {}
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

judged: list = []


async def _build_evidence(item, user_id, category, db=None, host=None):
    judged.append(item.get("title"))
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


async def _no_follows():
    return []


epm.retrieve_considerations_many = _no_considerations
ss.watchlist_artists = _no_follows
ss._configured = lambda: False
settings.PILLARS_ENABLED = True
settings.DELETION_POOL_SIZE = 20

# The scored shortlist, read where the run hands it to the keep-values.
scored: dict = {}
_real_keep_values = eng._apply_keep_values


async def _spy_keep_values(user_id, category, scored_candidates, reach):
    scored.update({c["item"]["title"]: c["score_terms"] for c in scored_candidates})
    return await _real_keep_values(user_id, category, scored_candidates, reach)


eng._apply_keep_values = _spy_keep_values

# A read of the play map that fails: any query naming the artist id column.
FAIL = {"on": False}
_real_session = dbc.get_db_session


class _FailingPlays:
    def __init__(self, db):
        self._db = db

    def query(self, *cols):
        if FAIL["on"] and any("artist_mbid" in str(c) for c in cols):
            raise RuntimeError("database is locked")
        return self._db.query(*cols)

    def __getattr__(self, name):
        return getattr(self._db, name)


@contextmanager
def _session():
    with _real_session() as db:
        yield _FailingPlays(db)


dbc.get_db_session = _session

_now = datetime.now(timezone.utc).replace(tzinfo=None)
_n = [0]


def plays(artist, count, *, mbid=None, user_id=1, media_type="music", completed=True,
          offset_ms=None):
    for _ in range(count):
        _n[0] += 1
        db.add(WatchHistoryEntry(user_id=user_id, plex_user_id=str(user_id),
                                 plex_item_id=f"p{_n[0]}", media_type=media_type,
                                 title=f"track {_n[0]}", series_title=artist,
                                 artist_mbid=mbid, completed=completed,
                                 view_offset_ms=offset_ms,
                                 viewed_at=_now - timedelta(days=300 + _n[0] % 50)))


with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="Owner", is_admin=True))
    db.add(User(id=2, plex_user_id="2", plex_username="Guest", is_admin=False))
    db.flush()
    db.add(TasteVectorEntry(user_id=1, summary_text="[MUSIC] jazz\n[MOVIE] slow dramas",
                            genre_affinity=json.dumps({"music": {"genre_affinity": {"jazz": 1.0}}})))
    for cat in ("music", "movie"):
        db.add(EncryptedTasteVector(user_id=1, media_category=cat, salt="unencrypted",
                                    encrypted_blob=json.dumps({"embedding": unit(0), "version": 0,
                                                               "cal_p10": 0.0, "cal_p90": 0.9})))
    # by id: two spellings under one id, summed; the id wins over the name
    plays("Old Mbid Name", 5, mbid="mbid-a")
    plays("Mbid Artist", 3, mbid="mbid-a")
    plays("Mbid Artist", 40)
    # by name: case folded; rows under other ids are summed in
    plays("NAME ARTIST", 4)
    plays("name artist", 2, mbid="mbid-other")
    # dash spellings: the best one, not their sum
    plays("Gamma–Ray", 2)
    plays("Gamma-Ray", 3)
    # an id without plays falls back to the name
    plays("Fallback Artist", 6)
    # only real listens count
    plays("Skipped Artist", 4, completed=False, offset_ms=30_000)
    plays("Skipped Artist", 3, completed=False, offset_ms=None)
    plays("Skipped Artist", 2, completed=False, offset_ms=eng.REAL_LISTEN_MS)
    plays("Skipped Artist", 1, completed=True, offset_ms=1_000)
    # someone else's plays and other media are not the owner's listening
    plays("Guest Artist", 30, user_id=2)
    plays("Guest Artist", 30, media_type="movie")
    # heavy rotation
    plays("Heavy Artist", 60)
    db.commit()

ARTISTS = [("Mbid Artist", "mbid-a"), ("Name Artist", None), ("Gamma–Ray", None),
           ("Fallback Artist", "mbid-none"), ("Skipped Artist", None),
           ("Guest Artist", None), ("Heavy Artist", None), ("Quiet Artist", None)]


def items(category="music"):
    out = []
    service = "lidarr" if category == "music" else "radarr"
    names = ARTISTS if category == "music" else [("Heavy Artist", None), ("Beta Film", None)]
    for n, (title, mbid) in enumerate(names):
        key = f"{service}:{700 + n}"
        _vectors[key] = unit(1)
        it = {"title": title, "plex_rating_key": key, "arr_id": 700 + n,
              "service": service, "size_mb": 90000 - 500 * n, "genres": "Jazz",
              "overview": f"About {title}.", "category": category,
              "added": (_now - timedelta(days=100 + n)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        if mbid:
            it["musicbrainz_id"] = mbid
        if category == "movie":
            it["tmdb_id"] = 700 + n
        out.append(it)
    return out


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def has(self, level, needle):
        return any(r.levelno == level and needle in r.getMessage() for r in self.records)


def run(category="music"):
    judged.clear()
    scored.clear()
    eng.DELETION_RUN_SUMMARY.clear()
    with conn.get_db_session() as s:
        from src.database.models import DeletionProposal, JudgeVerdict
        s.query(DeletionProposal).delete()
        s.query(JudgeVerdict).delete()
        s.commit()
    log, level = _Capture(), eng.logger.level
    eng.logger.addHandler(log)
    eng.logger.setLevel(logging.DEBUG)
    try:
        props = asyncio.run(eng.generate_deletion_proposals(1, items(category), category=category))
    finally:
        eng.logger.removeHandler(log)
        eng.logger.setLevel(level)
    return ({p["title"]: p for p in props}, eng.DELETION_RUN_SUMMARY.get(category) or {}, log)


def depth(title):
    return (scored.get(title) or {}).get("plays")


# ── the play map: who counts, and how ───────────────────────────────────────
props, summary, log = run()
check("every artist is shortlisted (the spy sees them all)",
      set(scored) == {t for t, _ in ARTISTS}, sorted(scored))
check("by MusicBrainz id: both spellings under the id are summed, the name's own plays ignored",
      depth("Mbid Artist") == 8, depth("Mbid Artist"))
check("by name: case does not matter, rows under any id are summed",
      depth("Name Artist") == 6, depth("Name Artist"))
check("dash spellings: the best one counts, not their sum",
      depth("Gamma–Ray") == 3, depth("Gamma–Ray"))
check("an id with no plays falls back to the name",
      depth("Fallback Artist") == 6, depth("Fallback Artist"))
check("only real listens: completed, or at least REAL_LISTEN_MS",
      depth("Skipped Artist") == 3, depth("Skipped Artist"))
check("another user's plays and other media are not counted",
      depth("Guest Artist") == 0, depth("Guest Artist"))
check("an artist never played counts zero", depth("Quiet Artist") == 0)
check("the count becomes the listening-depth protection",
      all((scored[t]["play_prot"] == eng._play_protection(scored[t]["plays"])) for t in scored),
      {t: (s["plays"], s["play_prot"]) for t, s in scored.items()})
_logged = [r.getMessage() for r in log.records
           if "listening-depth protection on" in r.getMessage()]
check("artists protected by 10 points or more are logged with their counts, "
      "in candidate order; lighter ones are not",
      _logged == ["[deletions] listening-depth protection on 4 artist(s): "
                  "Mbid Artist (8 plays, -13.2), Name Artist (6 plays, -11.7), "
                  "Fallback Artist (6 plays, -11.7), Heavy Artist (60 plays, -24.7)"], _logged)
check("...the run judges and is not stopped",
      len(judged) > 0 and not summary.get("stopped"), (judged, summary))

# ── a failed read stops the music run ──────────────────────────────────────
FAIL["on"] = True
props, summary, log = run()
stopped = word(summary.get("stopped") or "", "en")
check("play map unreadable: nothing scored, judged or proposed",
      scored == {} and judged == [] and props == {}, (sorted(scored), judged))
check(f"...the run record says why ({stopped!r})",
      stopped == "could not read listening depth; nothing proposed rather than "
                 "assessing without it")
check("...and it is logged at WARNING with the error",
      log.has(logging.WARNING, "[deletions] music: play-map build failed: database is locked"))

# ── other categories never read the play map ────────────────────────────────
props, summary, log = run("movie")
check("a movie run does not read plays, even when the read would fail",
      not summary.get("stopped") and set(props) == {"Heavy Artist", "Beta Film"}, summary)
check("...and counts no plays for a title that shares an artist's name",
      depth("Heavy Artist") == 0, scored.get("Heavy Artist"))
FAIL["on"] = False

check.done()
