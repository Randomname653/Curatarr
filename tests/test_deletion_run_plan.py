"""What a deletion run decides before it judges: the stops, and the plan.

Each way to stop before judging is pinned through the public entry point:
nothing is proposed, the Activity card and the run record name the reason, the
log says it once, and the judge is never set up. A run that goes on hands the
judge the ranked candidates, the open slots and its caps.

    python tests/test_deletion_run_plan.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import logging

import src.services.ollama_hosts as oh  # noqa: E402
import src.services.pillars as pillars  # noqa: E402
import src.services.recommendations_engine as eng  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
from src.config import settings  # noqa: E402
from src.services.i18n import category as cat_label, joined, spec  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

OK = {"guard_failures": [], "lang_directive_str": "", "taste_blurb": "", "ts_genres": {"Drama": 1},
      "candidate_titles": set(), "taste_unreadable": []}


class S:
    ctx: dict = {}
    follows: object = set()
    compare: list = [1]
    plays: object = ({}, {}, None)
    keep_values: object = True
    plan: tuple = ({"900"}, 5, 9)
    pillars_on = True


CARD: list = []
LOG: list = []
JUDGED: list = []
SEEN: dict = {}


async def _follows(*a):
    return S.follows


async def _prelim(*a):
    return []


async def _plays(*a):
    return S.plays


async def _scored(*a):
    return [{"item": {"title": f"Film {n}", "arr_id": n}, "score": float(n)} for n in (1, 3, 2)]


async def _keep(user_id, category, scored):
    return scored if S.keep_values else None


async def _setup(category, msg):
    JUDGED.append(category)
    return None


async def _pooled(*a):
    return {"900": 1, "901": 1}


def _pool_plan(scored, pooled, profile=None):
    SEEN["ranked"] = [c["item"]["title"] for c in scored]
    kept, slots, cap = S.plan
    return kept, scored, slots, cap


eng.run_read = _pooled
eng._load_deletion_inputs = lambda *a: {**OK, **S.ctx}
eng._soulsync_follows = _follows
eng._comparison_space = lambda ctx, category: (S.compare, None, None, None, None)
eng._prelim_candidates = _prelim
eng._cosine_calibration = lambda *a: (0.0, 1.0)
eng._music_play_maps = _plays
eng._score_candidates = _scored
eng._apply_keep_values = _keep
eng._pool_plan = _pool_plan
eng._judge_setup = _setup
eng._judge_order = lambda c: c["score"]
eng.score_log.log_deletion = lambda *a: None
sn.load_tech_index = lambda: {}
pillars.library_age_stats = lambda items: {"n": 3}
oh.routed_host = lambda role: None
task_monitor.update = lambda task, message=None, **kw: CARD.append(message)
task_monitor.substep = lambda *a, **k: None


class _Logs(logging.Handler):
    def emit(self, record):
        LOG.append((record.levelname, record.getMessage()))


eng.logger.addHandler(_Logs())
eng.logger.setLevel(logging.DEBUG)
eng.logger.propagate = False
DEFAULTS = {k: v for k, v in vars(S).items() if not k.startswith("__")}


def run(category="movie", **scenario):
    for k, v in {**DEFAULTS, **scenario}.items():
        setattr(S, k, v)
    for lst in (CARD, LOG, JUDGED):
        lst.clear()
    eng.DELETION_RUN_SUMMARY.clear()
    settings.PILLARS_ENABLED = S.pillars_on
    out = asyncio.run(eng.generate_deletion_proposals(1, [{}], category=category, monitor_task="card"))
    return out, eng.deletion_run_summary(category)


saved = settings.PILLARS_ENABLED
BAD = ["taste vector"]
DEGRADED = spec("task.del.degraded", what=joined(BAD))
try:
    for name, scenario, why, degraded, level in (
            ("a veto that cannot be read", {"ctx": {"guard_failures": ["protections"]}},
             spec("task.del.why.guard", what=joined(["protections"])), "", "WARNING"),
            ("SoulSync's watchlist silent", {"follows": None}, spec("task.del.why.watchlist"), "", "WARNING"),
            ("no taste yet", {"compare": [], "ctx": {"ts_genres": {}}}, spec("task.del.why.no_taste"), "", "INFO"),
            ("a taste that cannot be read",
             {"compare": [], "ctx": {"ts_genres": {}, "taste_unreadable": BAD}},
             spec("task.del.why.taste_unreadable", what=joined(BAD)), "", "WARNING"),
            ("play counts unreadable", {"category": "music", "plays": None, "ctx": {"taste_unreadable": BAD}},
             spec("task.del.why.depth"), DEGRADED, None),
            ("considerations unreadable", {"keep_values": None, "ctx": {"taste_unreadable": BAD}},
             spec("task.del.why.considerations"), DEGRADED, None)):
        category = scenario.get("category", "movie")
        out, summary = run(**scenario)
        check(f"{name}: nothing proposed, nothing judged", out == [] and not JUDGED)
        check("...the card says why",
              CARD[-1] == spec("task.del.not_proposing", cat=cat_label(category), why=why), CARD)
        check("...and the record", (summary["stopped"], summary["degraded"]) == (why, degraded), summary)
        check("...no stored proposal is retired", eng.pool_kept(category) is None)
        said = [lv for lv, text in LOG if f"[deletions] {category}: skipped" in text]
        check("...the log says it once, or leaves it to the reader that failed",
              said == ([level] if level else []), LOG)

    out, summary = run(plan=({"900"}, 0, 9), ctx={"taste_unreadable": BAD})
    check("a full pool: no judging, and that is no stop", out == [] and not JUDGED
          and (summary["stopped"], summary["degraded"], summary["kept"]) == ("", DEGRADED, 1), summary)
    check("...the card counts what stays",
          CARD[-1] == spec("task.del.pool_full", cat=cat_label("movie"), n=1), CARD)
    check("...the log what stays and what goes",
          ("INFO", "[deletions] movie: pool full (1 kept, 1 retired), no judging") in LOG, LOG)
    check("...and the pool keeps those", eng.pool_kept("movie") == {"900"})

    run()
    check("a run with open slots goes on to the judge", JUDGED == ["movie"])
    check("...best score first", SEEN["ranked"] == ["Film 3", "Film 2", "Film 1"], SEEN)
    check("...and says how many slots are open",
          ("INFO", "[deletions] movie: pool keeps 1, retires 1, judges for 5 open slot(s)") in LOG, LOG)
    SEEN.clear()
    run(pillars_on=False)
    check("without the judge there is no pool to plan", not SEEN and JUDGED == ["movie"])
finally:
    settings.PILLARS_ENABLED = saved

check.done()
