"""The reception and significance walkers feed their custodian Activity card
one step per title: the count done so far, the pass size (the limit, or
fewer when fewer rows wait), and which title runs now with how many are
left. Both walkers run for real on a seeded raw cache; only the per-title
work (the top-ups) and the GPU courtesy calls are faked.

    python tests/test_walker_progress.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

from src.cache.metadata_cache import MetadataCache
from src.services import anime_offline, app_state, imdb_ratings, llm_priority
from src.services import media_enricher as me
from src.services import reception as rc
from src.services.i18n import category
from src.services.task_monitor import task_monitor

app_db()

# More rows than either walker's default pass, so the defaults show.
WAITING = 155
TITLES = {f"Walker {i:03d}" for i in range(WAITING)}
with MetadataCache() as mc:
    for t in TITLES:
        mc.set_cache(f"raw:movie:{t}", {"title": t}, days=30)

timeline: list = []
CARD = object()


def _update(task, processed=None, total=None, message=None, level="info"):
    timeline.append(("update", task, processed, total, message))


async def _topup(title, *a, **k):
    timeline.append(("topup", title))
    return False


async def _nothing(*a, **k):
    return None


real = (task_monitor.update, rc.topup_reception, rc.topup_franchise,
        me.topup_significance, llm_priority.make_room_for_summarizer,
        app_state.game_active, anime_offline.ensure_offline_db,
        imdb_ratings.ensure_ratings_db)
task_monitor.update = _update
rc.topup_reception = rc.topup_franchise = me.topup_significance = _topup
llm_priority.make_room_for_summarizer = _nothing
anime_offline.ensure_offline_db = imdb_ratings.ensure_ratings_db = _nothing
app_state.game_active = lambda: False


def _run(walker, **kw):
    timeline.clear()
    result = asyncio.run(walker(**kw))
    return result, list(timeline)


def _steps(events):
    return [e for e in events if e[0] == "update"]


def _check_walker(label, walker, default_limit):
    res, events = _run(walker, limit=3, task=CARD)
    steps = _steps(events)
    check(f"{label}: one card step per title of the pass",
          len(steps) == 3 and res["checked"] == 3, (res, len(steps)))
    check(f"{label}: every step goes into the card it was handed",
          all(s[1] is CARD for s in steps))
    check(f"{label}: a step counts the titles done before it",
          [s[2] for s in steps] == [0, 1, 2], [s[2] for s in steps])
    check(f"{label}: the step's total is the pass size (the limit)",
          {s[3] for s in steps} == {3}, {s[3] for s in steps})
    # each step comes before its title's work: the update/topup pairs alternate
    check(f"{label}: the step is reported before the title is worked",
          [e[0] for e in events] == ["update", "topup"] * 3,
          [e[0] for e in events])
    msgs = [s[4] for s in steps]
    check(f"{label}: the step names the title, its category and what is left",
          all(m["i18n"] == "task.check.progress"
              and m["vars"]["cat"] == category("movie")
              and m["vars"]["title"] == e[1]
              for m, e in zip(msgs, [e for e in events if e[0] == "topup"]))
          and [m["vars"]["left"] for m in msgs]
          == [{"num": WAITING}, {"num": WAITING - 1}, {"num": WAITING - 2}],
          msgs)
    check(f"{label}: the titles come from the waiting rows",
          {m["vars"]["title"] for m in msgs} <= TITLES)

    res, events = _run(walker, limit=WAITING + 20, task=CARD)
    steps = _steps(events)
    check(f"{label}: a limit above the queue reports the queue size as total",
          len(steps) == WAITING and {s[3] for s in steps} == {WAITING}
          and [s[2] for s in steps] == list(range(WAITING)),
          (len(steps), {s[3] for s in steps}))

    res, events = _run(walker, task=CARD)
    steps = _steps(events)
    check(f"{label}: the default pass is {default_limit} titles, and the card "
          "says so",
          res["checked"] == default_limit and len(steps) == default_limit
          and {s[3] for s in steps} == {default_limit}
          and steps[-1][2] == default_limit - 1,
          (res, len(steps)))

    res, events = _run(walker, limit=4)
    check(f"{label}: without a card the pass runs and reports nothing",
          res["checked"] == 4 and not _steps(events)
          and len([e for e in events if e[0] == "topup"]) == 4, res)

    def _broken(*a, **k):
        timeline.append(("broken",))
        raise RuntimeError("card gone")
    task_monitor.update = _broken
    try:
        res, events = _run(walker, limit=3, task=CARD)
    finally:
        task_monitor.update = _update
    check(f"{label}: a failing card update never stops the pass",
          res["checked"] == 3
          and [e[0] for e in events] == ["broken", "topup"] * 3, events)


try:
    _check_walker("reception", rc.run_reception_backfill, 40)
    _check_walker("significance", me.run_significance_backfill, 150)
finally:
    (task_monitor.update, rc.topup_reception, rc.topup_franchise,
     me.topup_significance, llm_priority.make_room_for_summarizer,
     app_state.game_active, anime_offline.ensure_offline_db,
     imdb_ratings.ensure_ratings_db) = real

check.done()
