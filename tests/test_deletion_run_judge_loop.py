"""The deletion run's judge loop (generate_deletion_proposals, from the GPU
gate to the run report), driven through the public entry point.

* the caps: verdicts per run, how far reused verdicts carry the walk, the
  open slots of the pool,
* a waiting chat gets the GPU between two verdicts and between a verdict and
  its pitch; the run waits for quiet only when it holds its own bake, takes
  the gate back with that bake, and never releases a slot it gave away,
* a lane closing mid-run (also while a chat had the GPU) stops the run
  before the next verdict,
* two outages in a row stop it before any new evidence; an outage judged
  nothing; what does and does not end the streak,
* the deferral gates: no model call, no verdict counted, each under its own
  heading in the report, the first of several wins, the titles without data handed to the after-run fill,
* the floors: which verdicts each one turns into the owner's call, what the
  record, the pitch and the log get, each counted under its own heading,
* the proposal: every field of the card, what a missing one falls back to,
  the text for a pitch that could not be written (shown, never kept on file),
* the run report: every line with its number, in order, next to the summary
  the banner keeps; the after-run fill waits for the gate to be free,
* the caller's card: how far its bar is while scoring and while judging; a run
  without a card, or with one that fails, ends the same,
* the next title's evidence is built during this verdict, and is cancelled
  and reaped before the gate is freed.

The phases before the gate are stubbed: they have suites of their own.

    python tests/test_deletion_run_judge_loop.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging

conn = app_db()

import src.services.llm_priority as llp  # noqa: E402
import src.services.ollama_hosts as oh  # noqa: E402
import src.services.pillars as pillars  # noqa: E402
import src.services.recommendations_engine as eng  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.verdict_cache as vc  # noqa: E402
from src.config import settings  # noqa: E402
from src.services.i18n import category as cat_label, joined, num, spec  # noqa: E402
from src.services.llm_errors import describe  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402

settings.PILLARS_ENABLED = True
settings.CURATOR_MODEL = "bake-curator"
HOST = oh.OllamaHost(url="http://judge.invalid:11434", profile="large", num_ctx=8192)
CTX = {"guard_failures": [], "lang_directive_str": "", "user_vector": None,
       "taste_blurb": "", "cal_anchors": None, "corpus_mean": None,
       "drop_vector": None, "drop_anchors": None, "taste_clusters": None,
       "ts_genres": {"drama": 0.5}, "candidate_titles": set(),
       "household_tastes": [], "taste_unreadable": []}
CUT = {"verdict": "CUT", "protecting_pillar": "NONE"}
UNSURE = {"verdict": "EVALUATE", "protecting_pillar": "NONE"}
KEEP = {"verdict": "HARD_KEEP", "protecting_pillar": "CUSTODIAN"}


def failed(kind):
    return {"verdict": "EVALUATE", "_error": "it broke", "_error_kind": kind}


OUT = failed("infra_offline")


class S:
    """One scenario; ``run`` sets it, the fakes read it."""
    cands: list = []
    verdicts: dict = {}      # title → verdict or exception
    flags: dict = {}         # title → evidence flags
    stored: dict = {}        # title → verdict on file
    pitches: dict = {}       # title → what the pitch call returns
    broken: set = set()      # titles whose evidence raises
    hang: set = set()        # titles whose evidence never arrives
    slots, cap = 99, 99
    model = "bake-pitcher"
    unreadable: list = []    # taste signals the run scores without
    fallback = ""            # the node it judges without
    contested = staticmethod(lambda: False)
    closed = staticmethod(lambda: False)
    regain = None            # raised when the run takes the gate a second time
    scored: list = []        # what the scoring pass reports: (done, total)
    card = "card"            # the caller's task
    card_fails = False       # whether every call to the card raises


T: list = []                 # what happened, in order
PROTECTED: list = []
FILLED: list = []
FILL_TASKS: list = []        # the names of the tasks that filled them
EV_ARGS: list = []
RECORDS: list = []           # what the court record was given
PITCHED: list = []           # the verdicts the pitches were written for
KEPT: list = []              # the pitches put on file
MSGS: list = []
BAR: list = []               # (card, done, total) of every move of the bar
CARDS: list = []             # the proposals of the last run, whole


def seen(*kinds):
    return [e for e in T if e[0] in kinds]


def titles(kind):
    return [e[1] for e in seen(kind)]


async def _nothing(*a, **k):
    return []


async def _prelim(*args):
    for done, total in S.scored:
        args[-1](done, total, "score")
    return []


async def _nobody(category, titles):
    return set()


async def _shortlist(*a, **k):
    return [dict(c) for c in S.cands]


async def _same(user_id, category, scored):
    return scored


async def _setup(category, _msg):
    return HOST, S.fallback, S.model, "digest0"


async def _no_warmup(*a, **k):
    return None


async def _fill(category, items):
    T.append(("fill", category))
    FILLED.append((category, [i["title"] for i in items]))
    FILL_TASKS.append(asyncio.current_task().get_name())
    return 0


eng._load_deletion_inputs = lambda user_id, category, arr_items: {
    **CTX, "taste_unreadable": S.unreadable}
eng._soulsync_follows = _nobody
eng._prelim_candidates = _prelim
eng._score_candidates = _shortlist
eng._apply_keep_values = _same
eng._pool_plan = lambda scored, pooled, profile=None: ({"900"}, scored, S.slots, S.cap)
eng._judge_setup = _setup
eng._prejudge_warmup = _no_warmup
eng.fill_deferred = _fill
eng._judge_lane = lambda: (not S.closed(), spec("task.del.why.game") if S.closed() else "")
eng._persist_judge_protection = lambda uid, item, cat, v, verdict: PROTECTED.append(item["title"])
eng.score_log.log_deletion = lambda *a, **k: None
sn.load_tech_index = lambda: {}
oh.routed_host = lambda role: HOST


async def _record(user_id, item, category, verdict, **kw):
    T.append(("record", item["title"], verdict["verdict"], kw["model_verdict"]))
    RECORDS.append((user_id, item["title"], category, verdict, kw))


eng.judge_record.keep_verdict = _record


class _Lane:
    def __init__(self, n):
        self.url = f"http://lane-{n}.invalid"


async def _curator_start(owner="", *, exclusive_model=None, role=None):
    n = len(seen("start")) + 1
    if n > 1 and S.regain is not None:
        raise S.regain
    T.append(("start", n, owner, exclusive_model, role))
    return _Lane(n)


async def _quiet(seconds):
    T.append(("quiet", seconds))


async def _evict(model, url=None):
    T.append(("evict", model, url))


llp.curator_start = _curator_start
llp.curator_done = lambda priority=None, lane=None: T.append(("done", lane.url))
llp.gate_contested = lambda lane=None: S.contested()
llp.wait_quiet = _quiet
llp.evict_if_resident = _evict


async def _build_evidence(item, *a, **kw):
    t = item["title"]
    EV_ARGS.append((a, kw))
    T.append(("evidence", t))
    if t in S.hang:
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)      # a teardown that takes a turn
            T.append(("reaped", t))
    if t in S.broken:
        raise RuntimeError("no evidence")
    return {"facts": t, "flags": S.flags.get(t, {}), "law_extra": ""}


async def _adjudicate(facts, **kw):
    T.append(("judge", facts))
    v = S.verdicts.get(facts, CUT)
    if isinstance(v, BaseException):
        raise v
    return dict(v)


async def _monologue(facts, verdict, **kw):
    T.append(("pitch", facts))
    PITCHED.append(verdict)
    return S.pitches.get(facts, f"Pitch for {facts}.")


pillars.build_evidence = _build_evidence
pillars.adjudicate = _adjudicate
pillars.write_monologue = _monologue
vc.key = lambda facts, *a: facts
vc.get_verdict = lambda k: dict(S.stored[k]) if k in S.stored else None
vc.put_verdict = lambda k, v: None
vc.get_pitch = lambda k, variant: None
vc.put_pitch = lambda k, variant, text: KEPT.append((k, text))


def _update(task, message=None, **kw):
    assert task == S.card, task
    MSGS.append(message)
    T.append(("card", message["i18n"]))
    if S.card_fails:
        raise RuntimeError("no card")


def _substep(task, done, total, **kw):
    BAR.append((task, done, total))
    T.append(("bar", done))
    if S.card_fails:
        raise RuntimeError("no card")


task_monitor.update = _update
task_monitor.substep = _substep


class _Logs(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines: list = []

    def emit(self, record):
        self.lines.append((record.levelname, record.getMessage()))


logs = _Logs()
eng.logger.addHandler(logs)
eng.logger.setLevel(logging.DEBUG)
eng.logger.propagate = False
DEFAULTS = {k: v for k, v in vars(S).items() if not k.startswith("__")}


def film(n, **extra):
    return {"item": {"title": f"Film {n}", "arr_id": n, "service": "radarr", "size_mb": 1024},
            "score": 90.0 - n, **extra}


def run(n=3, category="movie", cands=None, raises=None, **scenario):
    """(proposed titles, run summary, {report line: vars}) of one run over
    Film 1…n; the summary alone when it ended in ``raises``."""
    for k, v in {**DEFAULTS, **scenario}.items():
        setattr(S, k, v)
    S.cands = cands or [film(i) for i in range(1, n + 1)]
    for lst in (T, PROTECTED, FILLED, FILL_TASKS, EV_ARGS, RECORDS, PITCHED, KEPT, MSGS,
                BAR, logs.lines):
        lst.clear()
    eng.DELETION_RUN_SUMMARY.clear()

    async def go():
        out = await eng.generate_deletion_proposals(1, [], category=category,
                                                    monitor_task=S.card)
        await asyncio.sleep(0)          # the after-run fill's task
        return out
    if raises:
        try:
            asyncio.run(go())
        except raises:
            return eng.deletion_run_summary(category)
        raise AssertionError(f"expected {raises}")
    out = asyncio.run(go())
    CARDS[:] = out
    more = {m["i18n"]: m.get("vars") for m in (MSGS[-1]["vars"].get("more", []) if MSGS else [])}
    return [p["title"] for p in out], eng.deletion_run_summary(category), more


def counts(summary):
    return tuple(summary[k] for k in ("judged", "flagged", "deferred", "failed"))


def judging():
    """The running count the card showed before each title."""
    return [(m["vars"]["n"], m["vars"]["flagged"]) for m in MSGS
            if m["i18n"] == "task.del.judging"]


F1, F2, F3, F4, F5 = (f"Film {i}" for i in range(1, 6))

# ── a plain run, and where it ends ─────────────────────────────────────────
props, summary, more = run(3)
check("every title is judged and proposed", props == [F1, F2, F3]
      and counts(summary) == (3, 3, 0, 0), (props, summary))
check("nothing went wrong: the report has no extra lines",
      more == {} and MSGS[-1] == spec("task.del.done", cat=cat_label("movie"), flagged=3,
                                      judged=3, more=[]), MSGS[-1])
check("...and the summary no stop, no failure, the pool's kept count",
      (summary["stopped"], summary["failed_by_kind"], summary["kept"]) == ("", {}, 1), summary)
check("the card counts titles and proposals as it goes",
      judging() == [(num(1), num(0)), (num(2), num(1)), (num(3), num(2))], judging())
check("the gate: taken once with the run's bake, the bake evicted, then released",
      seen("start") == [("start", 1, "deletion scan: movie", "bake-pitcher", "judge")]
      and T[-3:-1] == [("evict", "bake-pitcher", "http://lane-1.invalid"),
                       ("done", "http://lane-1.invalid")]
      and T[-1][0] == "card", T[-3:])
check("evidence gets the host and no database session",
      all(a == (1, "movie") and kw == {"host": HOST} for a, kw in EV_ARGS), EV_ARGS)

props, summary, _ = run(5, slots=2)
check("the run ends when the open slots are filled",
      props == [F1, F2] and titles("judge") == [F1, F2] and summary["judged"] == 2, summary)
props, summary, _ = run(5, cap=2, verdicts={f"Film {i}": UNSURE for i in range(1, 6)})
check("the run ends at its verdict cap", titles("judge") == [F1, F2]
      and counts(summary) == (2, 0, 0, 0), summary)

R = eng.REUSE_FACTOR
on_file = {f"Film {i}": UNSURE for i in range(1, 40)}
props, summary, more = run(20, cap=1, stored=on_file)
check("reused verdicts are free up to REUSE_FACTOR x the cap, the next one spends it",
      (more["task.del.done.reused"], summary["judged"], titles("judge"))
      == ({"n": R + 1}, 1, []), (more, summary))
props, summary, more = run(20, cap=2, stored=on_file,
                           flags={f"Film {i}": {"evidence_thin": True} for i in range(1, 21)})
check("the walk ends at its reach even when nothing spends the cap",
      summary["deferred"] == 2 * (1 + R) and summary["judged"] == 0, summary)


# ── a chat waits: between two verdicts ─────────────────────────────────────
def once(when):
    """True the first time ``when()`` holds, then never again."""
    fired = []

    def contested():
        if fired or not when():
            return False
        fired.append(1)
        return True
    return contested


after_first_pitch = lambda: titles("pitch") == [F1]  # noqa: E731
props, summary, _ = run(2, contested=once(after_first_pitch))
i = T.index(("card", "task.del.yield"))
check("a waiting chat gets the GPU between two verdicts: release, quiet, take it back",
      T.index(("pitch", F1)) < i < T.index(("judge", F2))
      and [e for e in T[i + 1:] if e[0] in ("done", "quiet", "start", "judge")][:4]
      == [("done", "http://lane-1.invalid"), ("quiet", 90.0),
          ("start", 2, "deletion scan: movie", "bake-pitcher", "judge"), ("judge", F2)], T)
check("...the card names it", MSGS[[m["i18n"] for m in MSGS].index("task.del.yield")]
      == spec("task.del.yield", cat=cat_label("movie")))
check("...the run finishes, and ends on the slot it took back",
      props == [F1, F2] and [e[1] for e in seen("done")]
      == ["http://lane-1.invalid", "http://lane-2.invalid"]
      and seen("evict") == [("evict", "bake-pitcher", "http://lane-2.invalid")], T)

# ── ...and between a verdict and its pitch ─────────────────────────────────
judged_not_pitched = lambda: titles("judge") == [F1] and not titles("pitch")  # noqa: E731
props, summary, _ = run(2, contested=once(judged_not_pitched))
check("a waiting chat gets the GPU between a verdict and its pitch",
      [e[0] for e in T if e[0] in ("judge", "done", "quiet", "start", "pitch", "evict")]
      == ["start", "judge", "done", "quiet", "start", "pitch", "judge", "pitch", "evict", "done"]
      and seen("card").count(("card", "task.del.yield")) == 1, T)
check("...with the same wait and the same bake",
      seen("quiet") == [("quiet", 90.0)]
      and seen("start")[1] == ("start", 2, "deletion scan: movie", "bake-pitcher", "judge"))
check("...the pitch is written and the last slot is the one released",
      props == [F1, F2] and seen("done")[-1] == ("done", "http://lane-2.invalid"), T)
run(1, verdicts={F1: UNSURE}, contested=once(lambda: titles("judge") == [F1]))
check("a title that is not proposed has no pitch to wait for", not seen("quiet"), T)

# The run judges on chat's own bake: no swap to avoid, nothing to evict.
for name, when in (("two verdicts", after_first_pitch), ("verdict and pitch", judged_not_pitched)):
    run(2, model="bake-curator", contested=once(when))
    check(f"on the chat's own bake it takes the gate back at once ({name})",
          seen("quiet") == [("quiet", 0.0)] and not seen("evict") and len(seen("done")) == 2, T)

# ── cancelled while the chat has the slot ──────────────────────────────────
for name, when in (("two verdicts", after_first_pitch), ("verdict and pitch", judged_not_pitched)):
    summary = run(2, contested=once(when), regain=asyncio.CancelledError(),
                  raises=asyncio.CancelledError)
    check(f"a cancel while the chat holds the slot releases nothing more ({name})",
          seen("done") == [("done", "http://lane-1.invalid")] and not seen("evict")
          and summary is None, T)

# ── the lane closes mid-run ────────────────────────────────────────────────
GAME = spec("task.del.why.game")
props, summary, more = run(3, closed=lambda: titles("pitch") == [F1])
check("a game started mid-run: no further verdict, what was proposed stays",
      titles("judge") == [F1] and props == [F1] and counts(summary) == (1, 1, 0, 0), T)
check("...card, summary and report say why",
      spec("task.del.stopping", cat=cat_label("movie"), why=GAME) in MSGS
      and summary["stopped"] == GAME and more == {"task.del.done.stopped": {"why": GAME}},
      (summary, more))
check("...the gate is released once, the bake evicted",
      len(seen("done")) == 1 and len(seen("evict")) == 1, T)
check("...and a part-run retires no stored proposal", eng.pool_kept("movie") is None
      and not eng.run_judged_everything("movie"))
run(3, contested=once(after_first_pitch), closed=lambda: len(seen("start")) == 2)
check("a game started while a chat had the GPU is seen before the next verdict",
      titles("judge") == [F1] and [e[1] for e in seen("done")]
      == ["http://lane-1.invalid", "http://lane-2.invalid"], T)

props, summary, more = run(3, contested=once(judged_not_pitched),
                           closed=lambda: len(seen("start")) == 2)
check("a game started while a chat had the GPU is seen before the pitch too",
      titles("judge") == [F1] and not seen("pitch") and props == [], T)
check("...the run stops and says why", summary["stopped"] == GAME
      and spec("task.del.stopping", cat=cat_label("movie"), why=GAME) in MSGS, summary)
check("...the verdict is on record, and no stored proposal is retired",
      seen("record") == [("record", F1, "CUT", "CUT")] and eng.pool_kept("movie") is None, T)
props, _, _ = run(1, closed=lambda: titles("judge") == [F1])
check("without a chat in between the pitch follows its verdict", props == [F1], T)

# ── outages ────────────────────────────────────────────────────────────────
WHY = describe("infra_offline")
props, summary, more = run(5, verdicts={F1: UNSURE, F2: OUT, F3: OUT})
check("two outages in a row stop the run", titles("judge") == [F1, F2, F3], T)
check("...before any evidence for the next title", F4 not in titles("evidence"), T)
check("...an outage judged nothing", counts(summary) == (1, 0, 0, 2), summary)
check("...card, summary and report name the outage",
      spec("task.del.stopping", cat=cat_label("movie"), why=WHY) in MSGS
      and summary["stopped"] == WHY and summary["failed_by_kind"] == {"infra_offline": 2}
      and more == {"task.del.done.failed": {"n": 2, "why": summary["failed_reason"]},
                   "task.del.done.stopped": {"why": WHY}}, (summary, more))
check("...and the log how many", ("WARNING", "[deletions] movie: 2 outages in a row "
                                  "(infra_offline) — stopping the run") in logs.lines, logs.lines)
_, summary, _ = run(6, verdicts={F1: failed("schema"), F2: failed("schema"), F3: failed("schema"),
                                 F4: OUT, F5: OUT})
check("the reason given is the run's most frequent failure, not the last",
      summary["stopped"] == describe("schema") and "Film 6" not in titles("judge"), summary)


def judged_after(middle, **kw):
    """Titles judged when ``middle`` sits between two outages: all four when
    it ended the streak, two or three when it did not."""
    run(4, verdicts={F1: OUT, F2: middle, F3: OUT, F4: UNSURE}, **kw)
    return titles("judge")


check.table("between two outages", [
    ("a verdict ends the streak", UNSURE, [F1, F2, F3, F4]),
    ("an unreadable answer ends it (the model is there)", failed("parse"), [F1, F2, F3, F4]),
    ("an unknown failure ends it", failed("something new"), [F1, F2, F3, F4]),
    ("a crash of our own call does not", RuntimeError("bug"), [F1, F2, F3]),
], judged_after)
check("evidence that breaks does not end it either",
      judged_after(UNSURE, broken={F2}) == [F1, F3])
check("a deferred title does not end it either",
      judged_after(UNSURE, flags={F2: {"evidence_thin": True}}) == [F1, F3])
run(3, verdicts={F1: OUT, F2: UNSURE})
check("no evidence is built ahead while a streak runs, again once it ended",
      T.index(("judge", F2)) < T.index(("evidence", F3))
      and T.index(("evidence", F2)) < T.index(("judge", F1)), T)

# ── failures that are no outage ────────────────────────────────────────────
_, summary, more = run(4, broken={F1}, verdicts={
    F2: RuntimeError("bug"), F3: failed("parse"), F4: {**failed("x"), "_error_kind": None}})
check("each failure under its own cause; only broken evidence is not judged",
      summary["failed_by_kind"] == {"evidence": 1, "unknown": 2, "parse": 1}
      and counts(summary) == (3, 0, 0, 4), summary)
check("...in one report line", more == {"task.del.done.failed":
                                       {"n": 4, "why": summary["failed_reason"]}}, more)
check("...no failure is kept as a verdict", not seen("record"))
check("...and the two crashes are WARNINGs with the title",
      [ln for lv, ln in logs.lines if lv == "WARNING"]
      == ["[deletions] evidence failed for 'Film 1': no evidence",
          "[deletions] pillar judge failed for 'Film 2': bug"], logs.lines)

# ── the deferral gates ─────────────────────────────────────────────────────
DATA_FIRST = "[deletions] movie: deferring 'Film 1' — "
GATES = [
    ("evidence_thin", "thin", True, "INFO", "[deletions] movie: skipping 'Film 1' — no "
     "enrichment on file yet (thin-evidence gate)"),
    ("evidence_mismatched", "misfiled", False, "WARNING", "[deletions] movie: skipping 'Film 1' "
     "— the profile on file is another work (misfiled-record gate)"),
    ("reception_unknown", "unchecked", True, "INFO", DATA_FIRST + "nothing on record about "
     "the work or from the household"),
    ("significance_unchecked", "unchecked", False, "INFO", DATA_FIRST + "significance never "
     "checked; not judging a title on data we don't have yet"),
    ("household_unknown", "watch_unknown", False, "WARNING", DATA_FIRST + "watch history could "
     "not be read"),
    ("owner_watch_unknown", "watch_unknown", False, "WARNING", DATA_FIRST + "watch history "
     "could not be read"),
    ("owner_signal_unknown", "signal_unknown", False, "WARNING", DATA_FIRST + "the owner's "
     "feedback, keep-reasons or principles could not be read"),
]
for flag, heading, filled, level, line in GATES:
    props, summary, more = run(2, flags={F1: {flag: True}})
    check(f"{flag}: no model call, not judged, deferred",
          titles("judge") == [F2] and props == [F2] and counts(summary) == (1, 1, 1, 0), summary)
    check(f"{flag}: ...under its own heading, with its reason in the log",
          more == {f"task.del.done.{heading}": {"n": 1}} and (level, line) in logs.lines,
          (more, logs.lines))
    check(f"{flag}: ...{'filled after the run' if filled else 'nothing to fill'}",
          FILLED == ([("movie", [F1])] if filled else []), FILLED)
_, summary, more = run(8, flags={f"Film {i + 1}": {g[0]: True} for i, g in enumerate(GATES)})
check("all of them add up in the summary",
      counts(summary) == (1, 1, 7, 0) and more == {
          "task.del.done.thin": {"n": 1}, "task.del.done.misfiled": {"n": 1},
          "task.del.done.unchecked": {"n": 2}, "task.del.done.watch_unknown": {"n": 2},
          "task.del.done.signal_unknown": {"n": 1}}, (summary, more))
check("the after-run fill gets its titles in judge order", FILLED == [("movie", [F1, F3])], FILLED)
check("a deferred title does not advance the count on the card",
      judging() == [(num(1), num(0))] * 8, judging())


def deferred_under(first, second):
    """Heading, log line and fill of a title that two gates would defer."""
    _, summary, more = run(1, flags={F1: {second[0]: True, first[0]: True}})
    return more, counts(summary), logs.lines[-1:], list(FILLED)


for i, first in enumerate(GATES[:-1]):
    _, heading, filled, level, line = first
    got = {second[0]: deferred_under(first, second) for second in GATES[i + 1:]}
    check(f"{first[0]} is named before every gate after it, and counts once",
          all(g == ({f"task.del.done.{heading}": {"n": 1}}, (0, 0, 1, 0), [(level, line)],
                    [("movie", [F1])] if filled else []) for g in got.values()), got)
props, summary, more = run(3, flags={F1: None, F2: {g[0]: False for g in GATES},
                                     F3: {"dialogue_signal": True}})
check("no flags, flags that are off and other flags defer nothing",
      props == [F1, F2, F3] and counts(summary) == (3, 3, 0, 0) and more == {}, (summary, more))

# ── the floors ─────────────────────────────────────────────────────────────
_, summary, more = run(cands=[film(1), film(2), film(3, owner_low=True, user_rating=2.0),
                              film(4), film(5)],
                       flags={F1: {"household_claim": "Member A"},
                              F2: {"major_honours": ["Award A", "Award B"]}},
                       verdicts={F3: KEEP, F4: KEEP})
check("each floor turns the verdict into the owner's call, under its own heading",
      more == {"task.del.done.household": {"n": 1}, "task.del.done.stature": {"n": 1},
               "task.del.done.owner": {"n": 1}} and counts(summary) == (5, 4, 0, 0),
      (more, summary))
check("...the record keeps what the model said next to it",
      seen("record") == [("record", F3, "STAGNANT", "HARD_KEEP"),
                         ("record", F1, "STAGNANT", "CUT"), ("record", F2, "STAGNANT", "CUT"),
                         ("record", F4, "HARD_KEEP", "HARD_KEEP"), ("record", F5, "CUT", "CUT")],
      seen("record"))
check("...and only the plain keep protects", PROTECTED == [F4], PROTECTED)
_, _, more = run(1, flags={F1: {"household_claim": "Member A", "major_honours": ["Award A"]}})
check("a title under two floors counts once, for the household",
      more == {"task.del.done.household": {"n": 1}}, more)

FLOOR_LINE = "[deletions] movie: "
BY_HOUSEHOLD = ("household_floor", "Member A", "household", "WARNING", FLOOR_LINE
                + "CUT on 'Film 1' overruled — Member A engaged with it (household floor)")
BY_STATURE = ("stature_floor", "Award A, Award B", "stature", "INFO", FLOOR_LINE
              + "CUT on 'Film 1' turned into the owner's call - Award A, Award B (stature floor)")


def by_owner(verdict):
    return ("owner_rating", "1/5 stars", "owner", "INFO", FLOOR_LINE + f"{verdict} on 'Film 1' "
            "turned into the owner's call - rated 1/5 stars by the owner (owner-rating floor)")


CLAIM, HONOURS = {"household_claim": "Member A"}, {"major_honours": ["Award A", "Award B"]}
LOW = {"owner_low": True, "user_rating": 2.0}
FLAG_KEEP = {"verdict": "KEEP_WITH_FLAG", "protecting_pillar": "RESONANCE"}
STALE = {"verdict": "STAGNANT", "protecting_pillar": "NONE"}
FAMILY = {"verdict": "HARD_KEEP", "protecting_pillar": "HOUSEHOLD"}


def floor_of(verdict, flags, cand, stored=False):
    """(guard, detail, report heading, log level, log line) of the floor that
    changed this verdict, None when none did; raises on any other trace."""
    given = {**verdict, "reasoning": "R"}
    props, _, more = run(cands=[film(1, **cand)], flags={F1: flags},
                         **{"stored" if stored else "verdicts": {F1: given}})
    ((_, _, _, kept, kw),) = RECORDS
    lines = [ln for ln in logs.lines if "floor)" in ln[1]]
    assert kw["model_verdict"] == verdict["verdict"], kw
    if not lines:
        assert kept == given and not {k for k in more if not k.endswith("reused")}, (kept, more)
        assert PROTECTED == ([F1] if "KEEP" in verdict["verdict"] else []), PROTECTED
        return None
    ((level, line),) = lines
    (heading,) = [k for k in more if not k.endswith("reused")]
    pillar = "NONE" if kept["_guard"] == "owner_rating" else verdict["protecting_pillar"]
    assert kept == {"verdict": "STAGNANT", "protecting_pillar": pillar, "reasoning": "R",
                    "_guard": kept["_guard"], "_guard_detail": kept["_guard_detail"]}, kept
    assert props == [F1] and PITCHED == [kept] and not PROTECTED, (props, PITCHED)
    assert CARDS[0]["stagnant"] is True, CARDS
    assert more[heading] == {"n": 1}, more
    return (kept["_guard"], kept["_guard_detail"], heading.rsplit(".", 1)[1], level, line)


check.table("the floor that decides", [
    ("a CUT of a title a member engaged with", CUT, CLAIM, {}, BY_HOUSEHOLD),
    ("a CUT of an honoured title", CUT, HONOURS, {}, BY_STATURE),
    ("the household comes before the honours", CUT, {**HONOURS, **CLAIM}, {}, BY_HOUSEHOLD),
    ("a one-star artist's CUT is floored like any other", CUT, CLAIM, LOW, BY_HOUSEHOLD),
    ("...for the honours too", CUT, HONOURS, LOW, BY_STATURE),
    ("a CUT of a one-star artist stands", CUT, {}, LOW, None),
    ("a keep of a one-star artist", KEEP, {}, LOW, by_owner("HARD_KEEP")),
    ("...also a flagged one, honours or not", FLAG_KEEP, HONOURS, LOW,
     by_owner("KEEP_WITH_FLAG")),
    ("...not when a member engaged with it", KEEP, CLAIM, LOW, None),
    ("...nor when the household pillar keeps it", FAMILY, {}, LOW, None),
    ("a keep needs no floor", KEEP, {**CLAIM, **HONOURS}, {}, None),
    ("nor does a verdict that is the owner's call already", STALE, {**CLAIM, **HONOURS}, LOW,
     None),
    ("an undecided one stays undecided", UNSURE, {**CLAIM, **HONOURS}, LOW, None),
    ("empty flags floor nothing", CUT, {"household_claim": "", "major_honours": []}, {}, None),
    ("no flags at all", CUT, None, {}, None),
], floor_of)
check("a verdict on file goes through the floors as well",
      floor_of(CUT, CLAIM, {}, stored=True) == BY_HOUSEHOLD and not titles("judge"), T)
run(1, category="show", flags={F1: CLAIM})
check("the record gets the title with its score, the judge and the verdict's key",
      [(u, t, c, kw) for u, t, c, _, kw in RECORDS]
      == [(1, F1, "show", {"model_verdict": "CUT", "score": 89.0, "model": "bake-pitcher",
                           "verdict_key": F1})], RECORDS)
check("...before the pitch is written", T.index(("record", F1, "STAGNANT", "CUT"))
      < T.index(("pitch", F1)), T)

# ── the proposal ───────────────────────────────────────────────────────────
TERMS = {"mismatch": 0.5, "taste_src": "embedding", "size_pts": 5.0, "size_gb": 3.0,
         "size_ratio": None, "rating": None, "rating_swing": 0.0, "user_rating": None,
         "user_rating_swing": 0.0, "feedback_swing": 0.0, "drop_penalty": 0.0,
         "play_prot": 0.0}
FULL = {"title": F1, "arr_id": 101, "service": "sonarr", "size_mb": 3000,
        "arr_url": "http://arr.invalid/1", "path": "/media/a", "added": "2020-01-01",
        "tvdb_id": 12, "tmdb_id": 11, "latest_activity_at": "2024-05-01T00:00:00"}


def proposal(cand, verdict=CUT, category="movie", **scenario):
    run(cands=[cand], category=category, verdicts={F1: verdict}, **scenario)
    (card,) = CARDS
    return card


full = proposal({"item": {**FULL, "year": 2001}, "score": 55.0, "score_terms": TERMS},
                category="show")
factors = full.pop("score_factors")
check("a proposal carries the title's fields, its pitch, category and judge, nothing else",
      full == {**FULL, "size_gb": 2.9, "pitch": "Pitch for Film 1.", "confidence": 0.55,
               "stagnant": False, "judged_on": "large", "category": "show"}, full)
check("...and the score's breakdown, without a guard",
      factors["total"] == 55.0 and len(factors["factors"]) > 0 and "guard" not in factors, factors)
bare = proposal({"item": {"title": F1}, "score": 55.0})
check("what the *arr did not say: no size is 0, no service or link is empty, the rest None",
      bare == {"title": F1, "arr_id": None, "service": "", "arr_url": "", "path": None,
               "added": None, "tvdb_id": None, "tmdb_id": None, "latest_activity_at": None,
               "size_mb": 0, "size_gb": 0.0, "pitch": "Pitch for Film 1.", "confidence": 0.55,
               "score_factors": None, "stagnant": False, "judged_on": "large",
               "category": "movie"}, bare)
sizeless = proposal({"item": {**FULL, "size_mb": None}, "score": 55.0})
check("a size that is None counts as 0", (sizeless["size_mb"], sizeless["size_gb"]) == (0, 0.0))
check.table("the confidence is the score / 100, kept between", [
    ("0.10", 3.0, 0.10), ("(just above the floor)", 11.0, 0.11),
    ("(just below the ceiling)", 98.0, 0.98), ("0.99", 125.0, 0.99),
], lambda score: proposal({"item": FULL, "score": score})["confidence"])
check("the owner's call is marked, with no guard when the judge said so itself",
      (lambda p: (p["stagnant"], "guard" in p["score_factors"]))(
          proposal({"item": FULL, "score": 55.0, "score_terms": TERMS}, STALE)) == (True, False))
held = proposal({"item": FULL, "score": 55.04, "score_terms": TERMS}, flags={F1: CLAIM})
check("a floor's guard rides in the breakdown",
      held["stagnant"] and held["score_factors"] == {**factors, "guard": "household_floor"}, held)
check("...also when the score has none",
      proposal({"item": FULL, "score": 55.04}, flags={F1: HONOURS})["score_factors"]
      == {"total": 55.0, "factors": [], "guard": "stature_floor"})

NO_PITCH = "Curatarr flagged this title but couldn't write its reasoning. Use Discuss to ask why."


def pitched(answer):
    """(the card's pitch, what went on file)."""
    return proposal({"item": FULL, "score": 55.0}, pitches={F1: answer})["pitch"], list(KEPT)


check.table("a pitch that", [
    ("was written is shown as it is", " A pitch.\n", (" A pitch.\n", [(F1, " A pitch.\n")])),
    ("failed is replaced on the card only", None, (NO_PITCH, [(F1, "")])),
    ("came back empty too", "", (NO_PITCH, [(F1, "")])),
    ("is only blanks too", " \n ", (NO_PITCH, [(F1, " \n ")])),
], pitched)

# ── the run report ─────────────────────────────────────────────────────────
# One run in which everything happens, each a different number of times.
HAPPENS = [("owner", 9, {}, LOW), ("thin", 2, {"evidence_thin": True}, {}),
           ("misfiled", 3, {"evidence_mismatched": True}, {}),
           ("unchecked", 4, {"significance_unchecked": True}, {}),
           ("watch_unknown", 5, {"owner_watch_unknown": True}, {}),
           ("signal_unknown", 6, {"owner_signal_unknown": True}, {}),
           ("household", 7, CLAIM, {}), ("stature", 8, HONOURS, {}),
           ("reused", 1, {}, {}), ("outage", 2, {}, {}), ("never reached", 1, {}, {})]
kinds = [h for h in HAPPENS for _ in range(h[1])]
named = {f"Film {i}": h for i, h in enumerate(kinds, 1)}
DEGRADED = spec("task.del.degraded", what=joined(["the taste profile"]))
_, summary, _ = run(
    cands=[film(i, **h[3]) for i, h in enumerate(kinds, 1)],
    flags={t: h[2] for t, h in named.items()},
    stored={t: UNSURE for t, h in named.items() if h[0] == "reused"},
    verdicts={t: {"owner": KEEP, "outage": OUT}.get(h[0], CUT) for t, h in named.items()},
    unreadable=["the taste profile"], fallback="Node A")
check("the report: judged and flagged, then a line per thing that happened, in this order",
      MSGS[-1] == spec("task.del.done_more", cat=cat_label("movie"), flagged=24, judged=24, more=[
          spec("task.del.done.reused", n=1), spec("task.del.done.thin", n=2),
          spec("task.del.done.misfiled", n=3), spec("task.del.done.unchecked", n=4),
          spec("task.del.done.watch_unknown", n=5), spec("task.del.done.signal_unknown", n=6),
          spec("task.del.done.household", n=7), spec("task.del.done.stature", n=8),
          spec("task.del.done.owner", n=9),
          spec("task.del.done.failed", n=2, why=summary["failed_reason"]),
          spec("task.del.done.stopped", why=WHY),
          spec("task.del.done.degraded", what=DEGRADED)]), MSGS[-1])
check("...and the summary the banner keeps", {k: v for k, v in summary.items() if k != "at"} == {
    "judged": 24, "flagged": 24, "deferred": 20, "failed": 2,
    "failed_by_kind": {"infra_offline": 2},
    "failed_reason": joined([spec("llm.fail.counted", what=WHY, n=2)], "; "),
    "stopped": WHY, "degraded": DEGRADED, "kept": 1, "fallback": "Node A"}, summary)
check("a run that stopped still fills what it deferred", len(FILLED) == 1
      and len(FILLED[0][1]) == 2, FILLED)
props, summary, more = run(2, category="show", flags={F1: {"evidence_thin": True}})
check("the fill is one background task named after the category, once the gate is free",
      FILL_TASKS == ["deletions-fill-show"] and FILLED == [("show", [F1])]
      and T.index(("done", "http://lane-1.invalid")) < T.index(("fill", "show")), (FILL_TASKS, T))
check("a run that went to its end says which stored proposals it kept",
      eng.pool_kept("show") == {"900"} and eng.run_judged_everything("show"))
props, summary, more = run(1, unreadable=["the taste profile"])
check("a signal it scored without is a line of its own and no stop",
      more == {"task.del.done.degraded": {"what": DEGRADED}} and summary["degraded"] == DEGRADED
      and summary["stopped"] == "" and props == [F1], (more, summary))
props, summary, more = run(1, fallback="Node A")
check("the node it judged without is in the summary, not in the report",
      summary["fallback"] == "Node A" and more == {}, (more, summary))

# ── the caller's card ──────────────────────────────────────────────────────
def bar(*scored, n=0, **scenario):
    """Where the bar stood after each report, in thousandths."""
    run(n, scored=list(scored), **scenario)
    assert all((task, total) == ("card", 1000) for task, _, total in BAR), BAR
    return [done for _, done, _ in BAR]


check.table("scoring fills the first 300 thousandths of the bar", [
    ("not begun", (0, 7), [0]), ("one of seven", (1, 7), [42]), ("all", (7, 7), [300]),
    ("more than there are", (9, 7), [300]), ("a count below zero", (-1, 7), [0]),
    ("nothing to score", (0, 0), [0]), ("one, of an unknown total", (1, 0), [300]),
], bar)
check("judging fills the rest, a step per title", bar((7, 7), n=3) == [300, 533, 766, 1000], BAR)
check("...measured against the verdict cap when that is what ends the run",
      bar(n=5, cap=4, verdicts={f"Film {i}": UNSURE for i in range(1, 6)})
      == [475, 650, 825, 1000], BAR)
check("...a deferred title gives its step back",
      bar(n=2, flags={F1: {"evidence_thin": True}}) == [650, 650], BAR)
run(1)
check("...and the bar moves before the card names the title",
      T.index(("bar", 1000)) + 1 == T.index(("card", "task.del.judging")), T)
with_card = run(3, flags={F1: CLAIM}, scored=[(1, 1)])[0], list(CARDS)
for name, scenario in (("without a card", {"card": None}),
                       ("whose card fails every time", {"card_fails": True})):
    props, summary, _ = run(3, flags={F1: CLAIM}, scored=[(1, 1)], **scenario)
    check(f"a run {name} proposes the same", (props, CARDS) == with_card
          and counts(summary) == (3, 3, 0, 0), (props, summary))
    check("...and touches a card only when it has one",
          (bool(MSGS), len(BAR)) == ((False, 0) if S.card is None else (True, 4)), (MSGS, BAR))

# ── evidence built ahead ───────────────────────────────────────────────────
run(2)
check("the next title's evidence starts before this verdict's model call, once",
      T.index(("evidence", F2)) < T.index(("judge", F1)) and titles("evidence") == [F1, F2], T)
run(3, slots=1, hang={F2})
check("evidence built ahead and not used is cancelled and reaped before the gate is freed",
      T.index(("reaped", F2)) < T.index(("evict", "bake-pitcher", "http://lane-1.invalid"))
      < T.index(("done", "http://lane-1.invalid")), T)

check.done()
