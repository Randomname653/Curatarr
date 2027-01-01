"""How the categories of an enrichment run take turns at the summariser.

Pinned through ``_run_enrichment`` on the real app database, with the fetch
and the summariser answering from a script: every category gets ten titles in
turn, a full category holds only its own fetches back, the run waits for the
slowest fetch and ends when nothing is left, and with a node that helps both
cards take from the same titles, the node only while it can.

    python tests/test_enrichment_turns.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging

from src.database.connection import get_db_session
from src.database.models import User

app_db()
with get_db_session() as _db:
    _db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    _db.commit()

from src.services import enrichment_pipeline as pipe, enrichment_polish  # noqa: E402
from src.services import llm_priority, media_enricher as me, ollama_hosts, pc_host, process_monitor  # noqa: E402
from src.services import taste_engine, verification_session  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402


class _Lines(logging.Handler):
    """The lines of a run, wherever the code that writes them lives."""
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


log = _Lines()
logging.getLogger("src.services").addHandler(log)
logging.getLogger("src.services").setLevel(logging.INFO)


async def nothing(*a, **kw):
    return None


written: list = []


async def note_row(item, profile, cat, **kw):
    written.append((item["plex_rating_key"], profile["title"], cat))
    return True


real_sleep = asyncio.sleep


async def until(cond, what):
    for _ in range(4000):
        if cond():
            return
        await real_sleep(0.005)
    raise AssertionError(f"never happened: {what}")


class Run:
    """One run over ``{category: number of titles}``.

    ``fetch(run, key)`` runs before a title's fetch answers, ``polish(run,
    key)`` before the summariser does. ``takes`` scripts what the node may do:
    a callable, or None for a server without a node."""
    def __init__(self, counts, *, fetch=None, polish=None, takes=None, switch=lambda: True,
                 categories=None):
        log.lines.clear()
        written.clear()
        self.fetched, self.polished, self.on, self.idle = [], [], [], []
        self.asked = 0
        items = [{"plex_rating_key": f"{cat}{i}", "media_type": cat, "title": f"{cat}{i}"}
                 for cat, n in counts.items() for i in range(n)]
        self.total = len(items)
        known = set(task_monitor._tasks)

        async def _fetch(**kw):
            key = kw["plex_rating_key"]
            self.fetched.append(key)
            if fetch:
                await fetch(self, key)
            return {"title": key, "media_type": kw["media_type"]}

        async def _polish(raw):
            key = raw["title"]
            self.polished.append(key)
            self.on.append(ollama_hosts.enrich_pin())
            if polish:
                await polish(self, key)
            return {"source": "tmdb+llm", "title": key, "media_type": raw["media_type"]}

        async def collect(*a):
            return items

        async def sleep(s, *a):
            self.idle.append(s)
            return await real_sleep(min(s, 0.01), *a)

        def usable():
            self.asked += 1
            return takes()

        me.fetch_and_prepare_raw, me.process_and_save, pipe.collect_items = _fetch, _polish, collect
        ollama_hosts.split = lambda: takes is not None
        ollama_hosts.enrich_on_pc = switch
        ollama_hosts.pc_usable = usable
        self.card = None

        def find_card():
            self.card = next((t for k, t in task_monitor._tasks.items() if k not in known and t.total), None)
            return self.card

        self.find_card = find_card
        asyncio.sleep = sleep
        try:
            asyncio.run(self.go(list(categories or counts)))
        finally:
            asyncio.sleep = real_sleep
        find_card()
        self.lines = list(log.lines)
        self.messages = [e.message for e in self.card.logs]

    @staticmethod
    async def go(categories):
        """A run ends normally when it is cancelled, so a timeout around it
        would pass for an end of its own."""
        task = asyncio.create_task(pipe._run_enrichment(1, categories, "both", None))
        _, late = await asyncio.wait({task}, timeout=20)
        if late:
            task.cancel()
            await task
            raise AssertionError("the run never ended")
        await task

    def turns(self):
        """The order of the titles as (category, how many in a row)."""
        out = []
        for key in self.polished:
            cat = key.rstrip("0123456789")
            if out and out[-1][0] == cat:
                out[-1][1] += 1
            else:
                out.append([cat, 1])
        return [tuple(t) for t in out]


def keys(cat, *numbers):
    return [f"{cat}{i}" for i in numbers]


async def all_fetched(run, key):
    """Hold the summariser until every title is fetched."""
    await until(lambda: len(run.fetched) == run.total, "every title fetched")


_patched = [(me, "fetch_and_prepare_raw"), (me, "process_and_save"), (pipe, "collect_items"),
            (pipe, "_enrichment_order"), (enrichment_polish, "_write_enrichment_db"),
            (ollama_hosts, "split"),
            (ollama_hosts, "enrich_on_pc"), (ollama_hosts, "pc_usable"), (pc_host, "node_name"),
            (process_monitor, "is_game_running"), (llm_priority, "wait_for_enrichment_slot"),
            (llm_priority, "make_room_for_summarizer"), (taste_engine, "compute_all_taste_vectors"),
            (verification_session, "start_verification_session")]
real = [(mod, name, getattr(mod, name)) for mod, name in _patched]
pipe._enrichment_order = lambda items, ts: items
enrichment_polish._write_enrichment_db = note_row
pc_host.node_name = lambda cap=False: "Node N"
process_monitor.is_game_running = lambda: False
llm_priority.wait_for_enrichment_slot = nothing
llm_priority.make_room_for_summarizer = nothing
taste_engine.compute_all_taste_vectors = nothing
verification_session.start_verification_session = nothing

try:
    print("turns")
    r = Run({"music": 25, "anime": 12, "show": 3}, polish=all_fetched)
    check("ten titles of a category, then the next one; an empty one is passed over",
          r.turns() == [("music", 10), ("anime", 10), ("show", 3), ("music", 10), ("anime", 2), ("music", 5)],
          r.turns())
    check("each category keeps its own order",
          [k for k in r.polished if k.startswith("music")] == keys("music", *range(25))
          and [k for k in r.polished if k.startswith("anime")] == keys("anime", *range(12)), r.polished)
    check("each title is written with its own profile and category",
          written == [(k, k, k.rstrip("0123456789")) for k in r.polished], written)
    check("the card counts every title", (r.card.processed, r.card.total, r.card.status.value) == (40, 40, "done")
          and "40 of 40 items processed" in r.card.summary, r.card.summary)
    check("the start line names the sizes", any(
        "(3 categories, 40 items total, per-cat output queue depth 500, round-robin consumer batch=10)" in x
        for x in r.lines), r.lines)
    check("the titles run on this server and say nothing about a node",
          set(r.on) == {None} and r.asked == 0 and "[music] 'music0'" in r.messages
          and not any("Node N" in m for m in r.messages), r.messages[:3])

    print("a full category")
    seen = {}

    async def look(run, key):
        if run.polished != [key]:
            return
        await until(lambda: len([k for k in run.fetched if k.startswith("show")]) == 30
                    and len([k for k in run.fetched if k.startswith("music")]) >= 502, "the queue filled")
        for _ in range(20):
            await real_sleep(0.005)
        seen["music"] = len([k for k in run.fetched if k.startswith("music")])
        seen["first"] = key

    r = Run({"music": 520, "show": 30}, polish=look)
    check("500 titles wait, one is summarised and one is in hand: no more is fetched",
          seen == {"music": 502, "first": "music0"}, seen)
    check("once there is room the rest follows, none is lost",
          sorted(r.polished) == sorted(keys("music", *range(520)) + keys("show", *range(30))), len(r.polished))

    print("a slow fetch")

    async def late(run, key):
        if key == "anime1":
            await until(lambda: len(run.polished) == 3 and run.idle.count(0.25) >= 3, "the rest done, waiting")

    r = Run({"music": 2, "anime": 2}, fetch=late)
    check("the run waits for it, looking again every quarter second",
          sorted(r.polished) == ["anime0", "anime1", "music0", "music1"] and r.polished[-1] == "anime1"
          and set(r.idle) == {0.25}, (r.polished, r.idle))
    check("... and ends without another wait once it is done",
          r.card.status.value == "done" and r.card.processed == 4, r.card.summary)

    print("cancelled")

    async def cancel(run, key):
        await all_fetched(run, key)
        if len(run.polished) == 3:
            task_monitor.cancel(run.find_card().id)

    r = Run({"music": 25, "anime": 12}, polish=cancel)
    check("the round under way is finished, no other begins",
          r.turns() == [("music", 10), ("anime", 10)], r.turns())
    check("the card stays cancelled", r.card.status.value == "skipped", r.card.status)

    print("cancelled while fetches wait for room")

    async def cancel_full(run, key):
        if len(run.polished) == 10:
            # The last of the round: 500 wait, and each of the four workers
            # holds one more that finds no room.
            await until(lambda: len(run.fetched) == 514, "the queue filled")
            task_monitor.cancel(run.find_card().id)

    def ended(**kw):
        """(summarised, fetched, card) of a run, or why it did not end."""
        try:
            r = Run({"movie": 530}, polish=cancel_full, **kw)
        except AssertionError as e:
            return str(e)
        return len(r.polished), len(r.fetched), r.card.status.value

    got = ended()
    check("the run ends after the round under way and fetches nothing new", got == (10, 514, "skipped"), got)
    got = ended(takes=lambda: False)
    check("... also beside a node that is away", got == (10, 514, "skipped"), got)

    print("a node that helps")
    both = {"here": 0, "node": 0, "most": 0}

    async def side_by_side(run, key):
        await all_fetched(run, key)
        side = "node" if ollama_hosts.enrich_pin() == "pc" else "here"
        both[side] += 1
        both["most"] = max(both["most"], both["here"] + both["node"])
        await real_sleep(0.002)
        both[side] -= 1

    r = Run({"music": 24, "anime": 11}, polish=side_by_side, takes=lambda: True)
    check("both cards take from the same titles, each title once",
          sorted(r.polished) == sorted(keys("music", *range(24)) + keys("anime", *range(11)))
          and set(r.on) == {None, "pc"}, r.on)
    check("one title per card at a time", both["most"] == 2, both)
    named = [m for m in r.messages if m.endswith("' on Node N")]
    check("the card names the node for its titles only", len(named) == r.on.count("pc"), (named, r.on))
    check("every title is counted", r.card.processed == 35, r.card.processed)

    def takes_first(n):
        """The node may take ``n`` titles; then it is away."""
        return lambda: run_now[0].on.count("pc") < n

    run_now = [None]

    async def note(run, key):
        run_now[0] = run
        await all_fetched(run, key)
        await real_sleep(0.002)

    class First:
        on: list = []
    run_now[0] = First
    r = Run({"music": 30}, polish=note, takes=takes_first(4))
    check("the node is asked before every title, also within a turn",
          r.on.count("pc") == 4 and len(r.polished) == 30, r.on)
    check("while it is away it is asked again every five seconds", r.idle.count(5) >= 1, r.idle)

    r = Run({"music": 12}, polish=all_fetched, takes=lambda: False)
    check("a node that is away the whole run takes nothing, and the run still ends",
          r.on == [None] * 12 and r.card.status.value == "done" and 5 in r.idle, (r.on, r.idle))

    back = []

    async def slow_here(run, key):
        await all_fetched(run, key)
        if ollama_hosts.enrich_pin() is None and len(run.polished) == 2:
            # The anime title is taken: one category is empty, the other is not.
            asked = run.idle.count(5)
            await until(lambda: run.idle.count(5) >= asked + 2, "the node asked again")
            back.append(1)
            await until(lambda: "pc" in run.on, "the node took a title")

    r = Run({"anime": 1, "music": 12}, polish=slow_here, takes=lambda: bool(back))
    check("a node that comes back joins in", "pc" in r.on
          and sorted(r.polished) == sorted(["anime0"] + keys("music", *range(12))), r.on)

    r = Run({"music": 12}, polish=all_fetched, takes=lambda: True, switch=lambda: False)
    check("switched off, a usable node takes nothing", r.on == [None] * 12 and r.asked == 0, (r.on, r.asked))

    async def cancel_away(run, key):
        await all_fetched(run, key)
        if len(run.polished) == 1:
            await until(lambda: 5 in run.idle, "the node waits")
            task_monitor.cancel(run.find_card().id)

    r = Run({"music": 25}, polish=cancel_away, takes=lambda: False)
    check("cancelled while the node is away: this server's turn ends, the rest stays due",
          len(r.polished) == 10 and r.card.status.value == "skipped", len(r.polished))
finally:
    for mod, name, was in real:
        setattr(mod, name, was)

check.done()
