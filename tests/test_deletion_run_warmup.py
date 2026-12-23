"""The deletion run's pre-judge warm-up (generate_deletion_proposals, between
the lane check and the GPU gate).

The judge reads only what is on file, so the run tops up the titles it is
about to judge before it takes the gate:

* exactly the first ``judge_cap`` titles of the ranking, with their ids,
* significance one title at a time (it needs the summariser); reception,
  dialogue metrics and Wikidata next to it, at most four titles at once and
  in that order per title,
* each top-up under its own timeout; a miss, a timeout or a crash costs
  that one record, is logged under its own name, and the rest go on,
* the card and one INFO line count what was added, and say nothing when
  nothing was,
* a warm-up that fails as a whole is a WARNING; the run goes on to judge,
* a closed lane (a game took the GPU) stops the run before any of it.

Everything goes through the public entry point; the run ends at the gate.

    python tests/test_deletion_run_warmup.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging
from contextlib import contextmanager

conn = app_db()

import src.services.enrichment_state as es  # noqa: E402
import src.services.llm_priority as llp  # noqa: E402
import src.services.media_enricher as me  # noqa: E402
import src.services.ollama_hosts as oh  # noqa: E402
import src.services.reception as reception  # noqa: E402
import src.services.recommendations_engine as eng  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.subtitle_signals as subs  # noqa: E402
import src.services.verdict_cache as vc  # noqa: E402
import src.services.wikidata as wikidata  # noqa: E402
from src.config import settings  # noqa: E402
from src.services.i18n import category as cat_label, spec  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

settings.PILLARS_ENABLED = True

CTX = {"guard_failures": [], "lang_directive_str": "", "user_vector": None,
       "taste_blurb": "", "cal_anchors": None, "corpus_mean": None,
       "drop_vector": None, "drop_anchors": None, "taste_clusters": None,
       "ts_genres": {"drama": 0.5}, "candidate_titles": [],
       "household_tastes": [], "taste_unreadable": []}
SHORTLIST: list = []
CAP = {"n": 10}


async def _nobody_followed(category, titles):
    return set()


async def _nothing(*a, **k):
    return []


async def _scored(*a, **k):
    return [{"item": i, "score": 90 - n} for n, i in enumerate(SHORTLIST)]


async def _keep_all(user_id, category, scored_candidates, reach):
    return scored_candidates


async def _pitcher(url=None):
    return "fake-pitcher"


async def _digest(url, model):
    return "digest0"


HOST = oh.OllamaHost(url="http://judge.invalid:11434", profile="large", num_ctx=8192)
eng._load_deletion_inputs = lambda user_id, category, arr_items: dict(CTX)
eng._soulsync_follows = _nobody_followed
eng._prelim_candidates = _nothing
eng._score_candidates = _scored
eng._apply_keep_values = _keep_all
eng._pool_plan = lambda scored, pooled, profile=None: (set(), scored, 5, CAP["n"])
eng.host_for = lambda role: HOST
LANE = {"open": True}
eng._judge_lane = lambda: (LANE["open"], spec("task.del.why.game"))
sn.load_tech_index = lambda: {}
oh.routed_host = lambda role: HOST
oh.judge_fallback = lambda: False
llp.resolve_pitcher_model = _pitcher
vc.bake_digest = _digest


class _Gate(Exception):
    """The run reached the GPU gate: the warm-up is over."""


async def _curator_start(owner="", **kw):
    EVENTS.append(("gate",))
    raise _Gate


llp.curator_start = _curator_start

# Every top-up as ("start"/"end", kind, title), then ("gate",).
EVENTS: list = []
CALLS: list = []         # (kind, title, category, ids)
ACTIVE = {"sig": 0, "net": 0}
PEAK = {"sig": 0, "net": 0, "both": 0}
OUTCOME: dict = {}       # (kind, title) or kind → return value or exception


def _fake(kind):
    lane = "sig" if kind == "sig" else "net"

    async def topup(title, category, **ids):
        CALLS.append((kind, title, category, ids))
        EVENTS.append(("start", kind, title))
        ACTIVE[lane] += 1
        PEAK[lane] = max(PEAK[lane], ACTIVE[lane])
        PEAK["both"] = max(PEAK["both"], min(ACTIVE.values()))
        try:
            for _ in range(3):
                await asyncio.sleep(0)
            result = OUTCOME.get((kind, title), OUTCOME.get(kind, False))
            if isinstance(result, BaseException):
                raise result
            return result
        finally:
            ACTIVE[lane] -= 1
            EVENTS.append(("end", kind, title))
    topup.__qualname__ = kind      # names the coroutine for _wait_for below
    return topup


me.topup_significance = _fake("sig")
reception.topup_reception = _fake("rec")
subs.topup_subtitle_metrics = _fake("sub")
wikidata.topup_wikidata = _fake("wd")

# (kind, seconds) of every top-up awaited under a timeout.
TIMEOUTS: list = []
_real_wait_for = asyncio.wait_for


async def _wait_for(aw, timeout):
    TIMEOUTS.append((getattr(aw, "__qualname__", ""), timeout))
    return await _real_wait_for(aw, timeout)


MSGS: list = []
task_monitor.update = lambda task, message=None, **kw: MSGS.append(message)
task_monitor.substep = lambda *a, **k: None


class _Logs(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records: list = []

    def emit(self, record):
        self.records.append(record)


logs = _Logs()
eng.logger.addHandler(logs)
eng.logger.setLevel(logging.DEBUG)
eng.logger.propagate = False


def film(n, **extra):
    return {"title": f"Film {n}", "arr_id": n, "tmdb_id": 100 + n, "tvdb_id": 200 + n,
            "plex_rating_key": f"rk{n}", "year": 1990 + n, **extra}


def run(titles=3, cap=10, category="movie", outcome=None):
    """One run up to the gate; True when it got there."""
    SHORTLIST[:] = [film(n) for n in range(1, titles + 1)]
    CAP["n"] = cap
    OUTCOME.clear()
    OUTCOME.update(outcome or {})
    for seen in (EVENTS, CALLS, MSGS, logs.records):
        seen.clear()
    for k in PEAK:
        PEAK[k] = 0
    es._CRASH_TRACEBACKS.clear()
    try:
        asyncio.run(eng.generate_deletion_proposals(
            1, list(SHORTLIST), category=category, monitor_task="card"))
    except _Gate:
        return True
    return False


def titles_of(kind):
    return [c[1] for c in CALLS if c[0] == kind]


def lines(level):
    return [r.getMessage() for r in logs.records
            if r.levelno == level and "warm-up" in r.getMessage()]


def warmed_cards():
    return [m for m in MSGS if isinstance(m, dict) and m.get("i18n") == "task.del.warmed"]


KINDS = ("sig", "rec", "sub", "wd")

# ── which titles, with which ids, before the gate ──────────────────────────
reached = run(titles=9, cap=7)
want = [f"Film {n}" for n in range(1, 8)]
check("the run goes on to the gate", reached and EVENTS[-1] == ("gate",))
check("every top-up is over before the gate",
      EVENTS.count(("gate",)) == 1
      and sum(e[0] == "start" for e in EVENTS) == sum(e[0] == "end" for e in EVENTS) == 28)
for kind in KINDS:
    check(f"{kind}: the first judge_cap titles once each, none past it",
          sorted(titles_of(kind)) == want, titles_of(kind))
check("significance follows the ranking", titles_of("sig") == want)
IDS = {"tmdb_id": 101, "tvdb_id": 201}
check.table("the ids each top-up gets",
            [("significance", "sig", ("movie", {**IDS, "plex_rating_key": "rk1", "year": 1991})),
             ("reception", "rec", ("movie", {**IDS, "plex_rating_key": "rk1", "year": 1991})),
             ("dialogue", "sub", ("movie", IDS)),
             ("wikidata", "wd", ("movie", {**IDS, "plex_rating_key": "rk1"}))],
            lambda kind: next(c[2:] for c in CALLS if c[0] == kind and c[1] == "Film 1"))
run(titles=1, category="music")
check("the run's category reaches every top-up",
      [c[2] for c in CALLS] == ["music"] * 4)

# ── what runs next to what ─────────────────────────────────────────────────
run(titles=9, cap=9)
check("significance: one title at a time", PEAK["sig"] == 1, PEAK)
check("the network top-ups: four titles at once, no more", PEAK["net"] == 4, PEAK)
check("the two run side by side", PEAK["both"] >= 1, PEAK)
check("per title: reception, then dialogue, then wikidata, one after another",
      all([e[:2] for e in EVENTS if len(e) == 3 and e[2] == t and e[1] != "sig"]
          == [(w, k) for k in ("rec", "sub", "wd") for w in ("start", "end")]
          for t in titles_of("sig")))

# ── each top-up has its own timeout ────────────────────────────────────────
eng.asyncio.wait_for = _wait_for
TIMEOUTS.clear()
run(titles=1)
eng.asyncio.wait_for = _real_wait_for
check("significance and reception get 20 s, dialogue and wikidata 25 s",
      {k: t for k, t in TIMEOUTS if k in KINDS}
      == {"sig": 20.0, "rec": 20.0, "sub": 25.0, "wd": 25.0}, TIMEOUTS)

# ── the count: on the card and in the log, or nowhere ──────────────────────
run()
check("nothing added: no card message and no log line",
      not warmed_cards() and not lines(logging.INFO))
run(outcome={"sig": True, ("rec", "Film 1"): True, ("rec", "Film 2"): True,
             ("sub", "Film 3"): True})
check("the card counts each kind",
      warmed_cards() == [spec("task.del.warmed", cat=cat_label("movie"), sig=3, rec=2,
                              wd=0, sub=1)], warmed_cards())
check("so does one INFO line",
      lines(logging.INFO) == ["[deletions] movie: pre-judge warm-up added 3 article(s), "
                              "2 reception record(s), 0 wikidata record(s), "
                              "1 dialogue profile(s)"], lines(logging.INFO))
check.table("one added record of any kind is enough to say so",
            [(kind, kind, [int(k == kind) for k in KINDS]) for kind in KINDS],
            lambda kind: run(outcome={(kind, "Film 2"): True})
            and [warmed_cards()[0]["vars"][k] for k in KINDS])

# ── one top-up fails: that record only ─────────────────────────────────────
TAGS = {"sig": "significance", "rec": "reception", "sub": "dialogue", "wd": "wikidata"}
for kind in KINDS:
    others = {k: True for k in KINDS}
    reached = run(outcome={**others, (kind, "Film 2"): RuntimeError("boom")})
    counts = {k: 3 - (k == kind) for k in KINDS}
    check(f"{kind} crashes on one title: every other top-up still runs and counts",
          reached and len(CALLS) == 12
          and warmed_cards() == [spec("task.del.warmed", cat=cat_label("movie"), **counts)])
    check(f"{kind}: ...a WARNING names the top-up and the title",
          lines(logging.WARNING) == [f"[deletions] warm-up {TAGS[kind]} top-up crashed "
                                     "for 'Film 2': RuntimeError('boom')"],
          lines(logging.WARNING))
    run(outcome={(kind, "Film 2"): TimeoutError("slow")})
    check(f"{kind}: a timeout is a DEBUG line, not a warning",
          lines(logging.DEBUG) == [f"[deletions] warm-up {TAGS[kind]} transient "
                                   "for 'Film 2': slow"]
          and not lines(logging.WARNING), lines(logging.DEBUG))


# ── the warm-up as a whole fails, or has nothing to do ─────────────────────
@contextmanager
def missing(mod, name):
    kept = getattr(mod, name)
    delattr(mod, name)
    try:
        yield
    finally:
        setattr(mod, name, kept)


with missing(wikidata, "topup_wikidata"):
    reached = run()
_warn = [r for r in logs.records if r.levelno == logging.WARNING]
check("a warm-up that cannot start does not stop the run", reached and not CALLS)
check("...it is one WARNING with the traceback",
      len(_warn) == 1 and _warn[0].exc_info
      and _warn[0].getMessage().startswith("[deletions] pre-judge warm-up failed: "),
      [r.getMessage() for r in _warn])
check("...and nothing is counted", not warmed_cards() and not lines(logging.INFO))

check("an empty shortlist: no top-up, on to the gate",
      run(titles=0) and not CALLS and not lines(logging.WARNING))

# The summariser would load into a running game's VRAM.
LANE["open"] = False
reached = run()
check("a closed lane stops the run before any top-up", not reached and not CALLS and not EVENTS)
check("...and the banner says why",
      eng.deletion_run_summary("movie")["stopped"] == spec("task.del.why.game"))

check.done()
