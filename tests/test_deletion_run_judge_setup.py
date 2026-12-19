"""The deletion run's judge setup (generate_deletion_proposals, between the
pool and the judge).

The run resolves its host, its bake and the bake's digest once, before
any title is judged:

* the host comes first: a node away (PcUnavailable) defers the run, says
  so on the card and in the banner, and no model is resolved,
* the node away long enough (judge_fallback): the server judges, the card
  names the node, and the finished run's summary carries it,
* the bake is resolved on the host's URL, the digest read once for that
  bake, and the card and the log name both,
* the legacy pitch path gets the same host and bake.

The full-run suite always has its host; this one pins the rest through
the public entry point, on a synthetic shortlist.

    python tests/test_deletion_run_judge_setup.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging

conn = app_db()

import src.services.llm_priority as llp  # noqa: E402
import src.services.ollama_hosts as oh  # noqa: E402
import src.services.pc_host as pc  # noqa: E402
import src.services.recommendations_engine as eng  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.verdict_cache as vc  # noqa: E402
from src.config import settings  # noqa: E402
from src.services.i18n import category as cat_label, spec  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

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


async def _scored(*a, **k):
    return []


async def _kv(user_id, category, scored_candidates, reach):
    return scored_candidates


eng._load_deletion_inputs = _load
eng._soulsync_follows = _nobody_followed
eng._prelim_candidates = _no_prelim
eng._score_candidates = _scored
eng._apply_keep_values = _kv
sn.load_tech_index = lambda: {}

pc._names["custom"] = "Node A"
HOST = oh.OllamaHost(url="http://judge.invalid:11434", profile="large", num_ctx=8192)
oh.routed_host = lambda role: HOST
# Every setup call in the order it happens: ("host", role), ("pitcher", url),
# ("digest", url, model), ("legacy", model, host).
seen: list = []
AWAY = {"on": False}
FALLBACK = {"on": False}


def _host_for(role):
    seen.append(("host", role))
    if AWAY["on"]:
        raise oh.PcUnavailable("Node A is asleep")
    return HOST


def _judge_fallback():
    seen.append(("fallback?",))
    return FALLBACK["on"]


async def _pitcher(url=None):
    seen.append(("pitcher", url))
    return "fake-pitcher"


async def _digest(url, model):
    seen.append(("digest", url, model))
    return "digest0"


eng.host_for = _host_for
oh.judge_fallback = _judge_fallback
llp.resolve_pitcher_model = _pitcher
vc.bake_digest = _digest


async def _legacy(user_id, category, scored_candidates, pitch_model, judge_host,
                  lang_directive_str, taste_blurb, _msg):
    seen.append(("legacy", pitch_model, judge_host))
    return [{"title": "Film Legacy"}]


eng._legacy_pitches = _legacy

LANE = {"open": False}
eng._judge_lane = lambda: (LANE["open"], spec("task.del.why.game"))


class _Lane:
    url = HOST.url


async def _curator_start(owner="", **kw):
    seen.append(("gate", kw.get("exclusive_model")))
    return _Lane()


def _no_op(*a, **k):
    return None


async def _async_no_op(*a, **k):
    return None


llp.curator_start = _curator_start
llp.curator_done = _no_op
llp.evict_if_resident = _async_no_op
llp.gate_contested = lambda lane=None: False

MSGS: list = []
task_monitor.update = lambda task, message=None, **kw: MSGS.append(message)
task_monitor.substep = lambda *a, **k: None


class _Logs(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines: list = []

    def emit(self, record):
        self.lines.append(record.getMessage())


logs = _Logs()
eng.logger.addHandler(logs)
eng.logger.setLevel(logging.INFO)


def run(pillars, category="movie"):
    settings.PILLARS_ENABLED = pillars
    seen.clear()
    MSGS.clear()
    logs.lines.clear()
    eng.DELETION_RUN_SUMMARY.pop(category, None)
    return asyncio.run(eng.generate_deletion_proposals(
        1, [{"title": "Film A"}], category=category, monitor_task="card"))


def msg(key, **values):
    return spec(key, cat=cat_label("movie"), **values)


# ── the node away: the run waits, nothing is resolved ──────────────────────
for pillars in (False, True):
    AWAY["on"], FALLBACK["on"] = True, False
    out = run(pillars)
    tag = "pillar path" if pillars else "legacy path"
    check(f"{tag}: a node away defers the run with nothing proposed", out == [])
    check(f"{tag}: ...after asking for the judge's host, before any model",
          seen == [("host", "judge")])
    check(f"{tag}: ...the card says it waits for the node by name",
          msg("task.del.waiting", node="Node A") in MSGS
          and msg("task.del.model", model="fake-pitcher") not in MSGS)
    summary = eng.deletion_run_summary("movie")
    check(f"{tag}: ...the banner records a stopped run, waiting for the node",
          summary["stopped"] == spec("task.del.waiting_node", node="Node A")
          and summary["judged"] == 0 and summary["fallback"] == "")
    check(f"{tag}: ...so its stored proposals stay", not eng.run_judged_everything("movie"))
    check(f"{tag}: ...the log says why", "[deletions] movie: Node A is asleep - run deferred"
          in logs.lines)

# ── the node here: host, bake, digest, in that order, once ─────────────────
AWAY["on"], FALLBACK["on"] = False, False
out = run(False)
check("legacy path: the run's host and bake reach the pitches",
      out == [{"title": "Film Legacy"}] and seen[-1] == ("legacy", "fake-pitcher", HOST))
check("the host first, then the bake on its URL, then that bake's digest, once each",
      seen[:-1] == [("host", "judge"), ("fallback?",), ("pitcher", HOST.url),
                    ("digest", HOST.url, "fake-pitcher")])
check("the card names the run's model, and no fallback",
      msg("task.del.model", model="fake-pitcher") in MSGS
      and not any(isinstance(m, dict) and m.get("i18n") == "task.del.fallback" for m in MSGS))
check("the log names model, host and profile",
      "[deletions] movie: run model = fake-pitcher on http://judge.invalid:11434 (large profile)"
      in logs.lines)

# ── the node away long enough: the server judges, the run says so ──────────
FALLBACK["on"] = True
out = run(False)
check("fallback: the card names the node before it names the model",
      MSGS.index(msg("task.del.fallback", node="Node A"))
      < MSGS.index(msg("task.del.model", model="fake-pitcher")))
check("fallback: the run still resolves host, bake and digest once each",
      [s[0] for s in seen] == ["host", "fallback?", "pitcher", "digest", "legacy"])

LANE["open"] = False
run(True)
summary = eng.deletion_run_summary("movie")
check("fallback, lane closed: the stop is the lane's, the setup already ran",
      summary["stopped"] == spec("task.del.why.game") and summary["fallback"] == ""
      and ("digest", HOST.url, "fake-pitcher") in seen)

LANE["open"] = True
out = run(True)
summary = eng.deletion_run_summary("movie")
check("fallback, a pillar run to its end: the banner names the node it judged without",
      out == [] and summary["stopped"] == "" and summary["fallback"] == "Node A")
check("...and the judge gate takes the run's bake",
      ("gate", "fake-pitcher") in seen)

FALLBACK["on"] = False
run(True)
check("no fallback, a pillar run to its end: no node named",
      eng.deletion_run_summary("movie")["fallback"] == "")

check.done()
