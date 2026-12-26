"""The deletion run's learned keep-values (generate_deletion_proposals).

After scoring, the run asks two sources what the owner wants kept and
moves the score of every candidate:

* the learned considerations (episodic_memory): each title's profile is
  looked up in one batch, the matched strength x 30 points (at most 45)
  come off its score and show up as a "keep rules" factor,
* the typed keep and delete reasons (keep_aspects): their signed points
  move the score, their factors are listed as given; a title pushed under
  the shortlist bar is not judged,
* both reach every candidate, however far down the ranking it starts,
* a considerations lookup that fails stops the category (nothing is judged
  without its learned protections) and the run record says so,
* keep reasons that cannot be read are logged and skipped, the run goes on,
* each judged title carries the category's library-age yardstick.

test_deletion_run_characterisation pins one learned consideration on a
full run; this suite pins the rest, through the public entry point on the
app's own database, with fakes for the model and the network.

    python tests/test_deletion_run_keep_values.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

conn = app_db()

import src.services.episodic_memory as epm  # noqa: E402
import src.services.keep_aspects as ka  # noqa: E402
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


async def _no_follows():
    return []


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
ss.watchlist_artists = _no_follows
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

# What the owner taught: per title, the considerations the lookup returns
# and the typed reasons' points (drop +, keep -).
CONSIDER: dict = {}
REASONS: dict = {}
profiles_seen: list = []
topics_seen: list = []


async def _considerations(user_id, profiles, media_category=None, top_k=3):
    profiles_seen.append(list(profiles))
    return [list(CONSIDER.get(p.split(" — ")[0], [])) for p in profiles]


async def _topics(user_id, category, items):
    topics_seen.append([i.get("title") for i in items])
    return {"topics": "seen"}


def _aspect_points(user_id, category, items, topics=None):
    out = {}
    for i, it in enumerate(items):
        pts = REASONS.get(it.get("title"))
        if pts is not None:
            out[i] = {"points": pts, "factors": [
                {"key": "keep_reason" if pts < 0 else "drop_reason", "points": pts,
                 "label": f"said about {it.get('title')}"}]}
    return out


async def _fits(system, user, schema):
    return {"applies": "yes"}


epm.retrieve_considerations_many = _considerations
epm.ask_about_saying = _fits
ka.topic_context = _topics
ka.aspect_points = _aspect_points
settings.PILLARS_ENABLED = True
settings.DELETION_POOL_SIZE = 10

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="Owner", is_admin=True))
    db.flush()
    db.add(TasteVectorEntry(user_id=1, summary_text="[MOVIE] slow dramas",
                            genre_affinity=json.dumps({"movie": {"genre_affinity": {"drama": 1.0}}})))
    db.add(EncryptedTasteVector(user_id=1, media_category="movie", salt="unencrypted",
                                encrypted_blob=json.dumps({"embedding": unit(0), "version": 0,
                                                           "cal_p10": 0.0, "cal_p90": 0.9})))
    db.commit()

_now = datetime.now(timezone.utc).replace(tzinfo=None)


def items():
    out = []
    for n, (title, size_mb, genres, days) in enumerate((
            ("Alpha Film", 9000, "Drama", 40),
            ("Beta Film", 8000, ["Drama", "War"], 100),
            ("Gamma Film", 7000, "Drama", 400),
            ("Delta Film", 6000, "Drama", 800),
            ("Epsilon Film", 5000, "Drama", 1600))):
        key = f"radarr:{600 + n}"
        _vectors[key] = unit(1)
        out.append({"title": title, "plex_rating_key": key, "arr_id": 600 + n,
                    "tmdb_id": 600 + n, "service": "radarr", "size_mb": size_mb,
                    "genres": genres, "overview": f"About {title}.", "category": "movie",
                    "added": (_now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")})
    return out


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def has(self, level, needle):
        return any(r.levelno == level and needle in r.getMessage() for r in self.records)


def run():
    judged.clear()
    profiles_seen.clear()
    topics_seen.clear()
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
        props = asyncio.run(eng.generate_deletion_proposals(1, items(), category="movie"))
    finally:
        eng.logger.removeHandler(log)
        eng.logger.setLevel(level)
    return ({p["title"]: p for p in props}, eng.DELETION_RUN_SUMMARY.get("movie") or {}, log)


def factors(p):
    return {f["key"]: f["points"] for f in (p.get("score_factors") or {}).get("factors", [])}


def en(s):
    return word(s or "", "en")


ALL = ["Alpha Film", "Beta Film", "Gamma Film", "Delta Film", "Epsilon Film"]

# ── nothing learned: every candidate judged, biggest first ──────────────────
props, summary, log = run()
base_order = [t for t, _ in judged]
check("no keep-values: every candidate is judged, biggest first",
      base_order == ALL, base_order)
check("...one batched lookup over the profiles, a list of genres joined",
      len(profiles_seen) == 1
      and profiles_seen[0] == [
          "Alpha Film — Drama — About Alpha Film.",
          "Beta Film — Drama, War — About Beta Film.",
          "Gamma Film — Drama — About Gamma Film.",
          "Delta Film — Drama — About Delta Film.",
          "Epsilon Film — Drama — About Epsilon Film."], profiles_seen)
check("...the keep reasons see the same slice", topics_seen == [ALL], topics_seen)
check("...and no keep factor on any proposal",
      all("keep_rules" not in factors(p) for p in props.values()))
ages = judged[0][1].get("_library_ages")
check(f"each judged title carries the library-age yardstick ({ages})",
      ages == {"median": 13, "min": 1, "max": 53, "n": 5}
      and all(it.get("_library_ages") == ages for _, it in judged))
base_scores = {t: p["score_factors"]["total"] for t, p in props.items()}

# ── learned considerations: capped points, a new judge order ───────────────
CONSIDER.update({
    "Alpha Film": [{"content": "Keep the war epics", "strength": 0.2}],
    "Gamma Film": [{"content": "Keep films about memory", "strength": 2.0},
                   {"content": "and their sequels", "strength": 1.0}],
})
props, summary, log = run()
check("a matched consideration takes strength x 30 points off",
      factors(props["Alpha Film"]).get("keep_rules") == -6.0
      and props["Alpha Film"]["score_factors"]["total"] == round(base_scores["Alpha Film"] - 6.0, 1),
      factors(props.get("Alpha Film", {})))
check("...at most 45 points, however strong the match",
      factors(props["Gamma Film"]).get("keep_rules") == -45.0
      and props["Gamma Film"]["score_factors"]["total"] == round(base_scores["Gamma Film"] - 45.0, 1))
check("...and the judge order follows the new scores",
      [t for t, _ in judged] == ["Beta Film", "Delta Film", "Epsilon Film", "Alpha Film",
                                 "Gamma Film"], [t for t, _ in judged])
check("...the nudge is logged at INFO",
      log.has(logging.INFO, "learned considerations nudged 2 item(s); 0 fell below the bar"))
CONSIDER.clear()

# ── a saying about something else ───────────────────────────────────────────
asked: list = []


async def _about_saying(system, user, schema):
    asked.append(user)
    return {"applies": "no" if "old trains" in user else "yes"}


CONSIDER.update({
    "Alpha Film": [{"content": "likes old trains", "strength": 1.0},
                   {"content": "Keep films about work", "strength": 0.2}]})
epm.ask_about_saying = _about_saying
props, summary, log = run()
check("a saying about something else takes no points off, the fitting one does",
      factors(props["Alpha Film"]).get("keep_rules") == -6.0, factors(props["Alpha Film"]))
check("...and \"Why?\" quotes the fitting one",
      "Keep films about work" in json.dumps(props["Alpha Film"]["score_factors"]))
run()
check("...asked once, not in every run", len(asked) == 2, asked)
CONSIDER.clear()

# ── typed keep and delete reasons move the score and the judge order ────────
REASONS.update({"Epsilon Film": 25.0, "Beta Film": -60.0})
props, summary, log = run()
order = [t for t, _ in judged]
check(f"a delete reason moves a title up the judge order ({order})",
      order[0] == "Epsilon Film")
check("...its factor is listed as given",
      factors(props["Epsilon Film"]).get("drop_reason") == 25.0
      and props["Epsilon Film"]["score_factors"]["total"]
      == round(base_scores["Epsilon Film"] + 25.0, 1))
check("a keep reason that pulls a title under the bar keeps it unjudged",
      "Beta Film" not in order and "Beta Film" not in props)
check("...logged with the moved titles",
      log.has(logging.INFO, "keep reasons moved 2 candidate(s), 1 fell below the bar")
      and log.has(logging.INFO, "'Beta Film' -60"))
REASONS.clear()

# ── keep reasons that cannot be read: logged, the run goes on ──────────────


async def _topics_boom(user_id, category, items):
    raise RuntimeError("topic index broke")


ka.topic_context = _topics_boom
try:
    props, summary, log = run()
finally:
    ka.topic_context = _topics
check("unreadable keep reasons are logged at WARNING",
      log.has(logging.WARNING, "movie: keep reasons not applied: topic index broke"))
check("...and the run judges as if none were stored",
      [t for t, _ in judged] == base_order and set(props) == set(ALL))

# ── every candidate, however far down ──────────────────────────────────────


def _far_down(user_id, category, items, topics=None):
    return {i: {"points": 40.0, "factors": [{"key": "drop_reason", "points": 40.0, "label": "x"}]}
            for i, it in enumerate(items) if it["title"] == "Film 1499"}


many = [{"item": {"title": f"Film {i}", "arr_id": i}, "score": 60.0 - i / 100} for i in range(1500)]
_points, ka.aspect_points = ka.aspect_points, _far_down
try:
    ranked = asyncio.run(eng._apply_keep_values(1, "movie", many))
finally:
    ka.aspect_points = _points
check("a delete reason lifts a title from place 1,500 to the top",
      ranked[0]["item"]["title"] == "Film 1499" and len(ranked) == 1500, ranked[0]["item"]["title"])

# ── a failed considerations lookup stops the category ──────────────────────


async def _considerations_boom(user_id, profiles, media_category=None, top_k=3):
    raise RuntimeError("embedder down")


epm.retrieve_considerations_many = _considerations_boom
try:
    props, summary, log = run()
finally:
    epm.retrieve_considerations_many = _considerations
stopped = en(summary.get("stopped"))
check("a failed considerations lookup: nothing judged, nothing proposed",
      judged == [] and props == {})
check(f"...the run record says why ({stopped!r})",
      stopped.startswith("learned keep-considerations could not be read"))
check("...and the failure is logged at WARNING",
      log.has(logging.WARNING, "considerations lookup failed — deferred: embedder down"))
check("...the keep reasons are not read", topics_seen == [])

check.done()
