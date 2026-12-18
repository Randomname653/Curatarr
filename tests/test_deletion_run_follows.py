"""The deletion run's SoulSync follow veto (generate_deletion_proposals).

Before scoring a music category, the run reads the artists the owner
follows in SoulSync: a followed artist is wanted (its watchlist would
fetch every new release again anyway), so it is never proposed.

* a followed artist is skipped, matched on the normalised name (case,
  accents and dashes do not matter), and the skip is logged with the
  first five names,
* SoulSync configured but not answering stops the music category: nothing
  is judged, the run record says why and a WARNING is logged,
* SoulSync not configured: nobody is followed, the run goes on,
* other categories never ask SoulSync.

test_deletion_run_characterisation pins one followed artist on a full
run; this suite pins the rest, through the public entry point on the
app's own database, with fakes for the model and the network.

    python tests/test_deletion_run_follows.py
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

judged: list = []        # (title, the item handed to the evidence builder)


async def _build_evidence(item, user_id, category, db=None, host=None):
    judged.append((item.get("title"), item))
    return {"facts": f"TITLE: {item.get('title')}", "flags": {}, "law_extra": ""}


async def _adjudicate(facts, *, model=None, skip_priority=False, law_extra="", host=None):
    return {"verdict": "CUT", "protecting_pillar": "NONE", "reasoning": "far off"}


async def _monologue(facts, verdict, *, lang_directive="", model=None,
                     skip_priority=False, host=None):
    return "A pitch."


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

# What SoulSync answers: a list of names, or None (not answering).
FOLLOWS: dict = {"names": []}
asked: list = []


async def _watchlist():
    asked.append(1)
    return FOLLOWS["names"]


ss.watchlist_artists = _watchlist
CONFIGURED = {"on": True}
ss._configured = lambda: CONFIGURED["on"]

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

ARTISTS = ["Alpha Band", "Beyoncé Knowles", "Gamma–Ray", "Delta Choir", "Epsilon Trio",
           "Zeta Duo", "Eta Ensemble", "Theta Quartet"]


def items(category="music"):
    out = []
    service = "lidarr" if category == "music" else "radarr"
    names = ARTISTS if category == "music" else ["Alpha Film", "Beta Film"]
    for n, title in enumerate(names):
        key = f"{service}:{700 + n}"
        _vectors[key] = unit(1)
        it = {"title": title, "plex_rating_key": key, "arr_id": 700 + n,
              "service": service, "size_mb": 9000 - 500 * n, "genres": "Jazz",
              "overview": f"About {title}.", "category": category,
              "added": (_now - timedelta(days=100 + n)).strftime("%Y-%m-%dT%H:%M:%SZ")}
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
    asked.clear()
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
        props = asyncio.run(eng.generate_deletion_proposals(1, items(category), category=category))
    finally:
        eng.logger.removeHandler(log)
        eng.logger.setLevel(level)
    return ({p["title"]: p for p in props}, eng.DELETION_RUN_SUMMARY.get(category) or {}, log)


def en(s):
    return word(s or "", "en")


def judged_titles():
    return [t for t, _ in judged]


# ── nobody followed: every artist judged ────────────────────────────────────
props, summary, log = run()
check("nobody followed: SoulSync is asked once", asked == [1], asked)
check("...every artist is judged and proposed",
      sorted(judged_titles()) == sorted(ARTISTS) and set(props) == set(ARTISTS),
      judged_titles())
check("...and no skip is logged", not log.has(logging.INFO, "followed in SoulSync"))
check("...the run is not stopped", not summary.get("stopped"), summary)

# ── followed artists are skipped, on the normalised name ───────────────────
FOLLOWS["names"] = ["ALPHA BAND", "beyonce knowles", "Gamma-Ray", "Somebody Else"]
props, summary, log = run()
skipped = {"Alpha Band", "Beyoncé Knowles", "Gamma–Ray"}
check("followed artists are neither judged nor proposed (case, accents, dashes)",
      not skipped & set(judged_titles()) and not skipped & set(props),
      judged_titles())
check("...the others still are",
      sorted(judged_titles()) == sorted(set(ARTISTS) - skipped)
      and set(props) == set(ARTISTS) - skipped, judged_titles())
check("...the skip is logged at INFO, names sorted",
      log.has(logging.INFO, "3/8 candidates skipped — followed in SoulSync: "
                            "Alpha Band, Beyoncé Knowles, Gamma–Ray"))
check("...without an ellipsis for five names or fewer",
      not log.has(logging.INFO, ", ..."))

# ── more than five hits: the log names the first five ───────────────────────
FOLLOWS["names"] = list(ARTISTS[:7])
props, summary, log = run()
check("seven followed: only one artist left to judge",
      judged_titles() == ["Theta Quartet"] and set(props) == {"Theta Quartet"},
      judged_titles())
first5 = ", ".join(sorted(ARTISTS[:7])[:5])
check("...the log names the first five and an ellipsis",
      log.has(logging.INFO, f"7/8 candidates skipped — followed in SoulSync: {first5}, ..."))

# ── SoulSync configured but not answering: the music run stops ─────────────
FOLLOWS["names"] = None
props, summary, log = run()
stopped = en(summary.get("stopped"))
check("SoulSync silent: nothing judged, nothing proposed", judged == [] and props == {})
check(f"...the run record says why ({stopped!r})",
      stopped == "could not read the SoulSync watchlist; nothing proposed")
check("...and it is logged at WARNING",
      log.has(logging.WARNING, "[deletions] music: skipped — could not read the SoulSync watchlist"))

# ── SoulSync not configured: nobody followed, the run goes on ──────────────
CONFIGURED["on"] = False
props, summary, log = run()
check("SoulSync off: every artist is judged and proposed",
      sorted(judged_titles()) == sorted(ARTISTS) and set(props) == set(ARTISTS),
      judged_titles())
check("...the run is not stopped", not summary.get("stopped"), summary)
CONFIGURED["on"] = True

# ── other categories never ask SoulSync ─────────────────────────────────────
props, summary, log = run("movie")
check("a movie run does not ask SoulSync, even when it would not answer",
      asked == [] and set(props) == {"Alpha Film", "Beta Film"}, (asked, sorted(props)))
check("...and is not stopped", not summary.get("stopped"), summary)
FOLLOWS["names"] = []

check.done()
