"""What becomes of a chat turn once its reply is whole, by what goes in and
what the household's database and the background work get.

Real rows in a throwaway database; the models behind the background work are
faked, the work itself runs.

    python tests/test_chat_after_turn.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta

import src.services.bg_tasks as bg_tasks
import src.services.chat_after_turn as after
import src.services.curator_principles as curator_principles
import src.services.episodic_memory as episodic_memory
import src.services.user_language as user_language
import src.services.verification_session as verification_session
from _checks import with_users
from src.database.models import ConversationMessage, DeletionProposal, ProactiveMessage
from src.services.clock import utc_now
from src.services.i18n import spec, word

conn = app_db()
with_users(conn.engine, 1, 2)
START = datetime(2026, 1, 1)
KEEP, DELETE = "Verdict: Retain. Film A stays.", "Verdict: Delete. Film A has to go."


def down(*a, **k):
    raise ValueError("fake outage")


async def adown(*a, **k):
    raise ValueError("fake outage")


@contextmanager
def patched(*table):
    saved = [(obj, name, getattr(obj, name)) for obj, name, _ in table]
    for obj, name, value in table:
        setattr(obj, name, value)
    try:
        yield
    finally:
        for obj, name, value in saved:
            setattr(obj, name, value)


@contextmanager
def logged():
    """(level, text, has a traceback) of what the module writes meanwhile."""
    records = []
    grab = logging.Handler(logging.INFO)
    grab.emit = lambda r: records.append((r.levelno, r.getMessage(), bool(r.exc_info)))
    level = after.logger.level
    after.logger.addHandler(grab)
    after.logger.setLevel(logging.INFO)
    try:
        yield records
    finally:
        after.logger.removeHandler(grab)
        after.logger.setLevel(level)


def clear(*rows):
    """An empty conversation with ``rows`` in the database; their ids."""
    with conn.get_db_session() as db:
        for model in (ConversationMessage, DeletionProposal, ProactiveMessage):
            db.query(model).delete()
        db.add_all(rows)
        db.flush()
        ids = [r.id for r in rows]
        db.commit()
    return ids


def rows(model, *columns):
    with conn.get_db_session() as db:
        return [tuple(getattr(r, c) for c in columns) for r in db.query(model).order_by(model.id)]


def meanwhile(*args):
    """``rows`` from inside a coroutine: no statement on the loop's thread."""
    with ThreadPoolExecutor(1) as other:
        return other.submit(rows, *args).result()


# ── the turn is kept, and what is started for it ────────────────────────────

def keep(thread="general", *, text="keep it", scan=None, domain="movie", title=None, gate=True, broken=()):
    """(kept, the background work in order, the log) of one kept turn."""
    calls = []

    def work(name):
        async def fake(*a, **k):
            calls.append((name, a, k))
        return fake

    def extract(*a, **k):
        calls.append(("extract", a, k, len(meanwhile(ConversationMessage, "id"))))

    def ask_gate(*a, **k):
        calls.append(("gate", a, k))
        return gate

    def anchor():
        calls.append(("anchor",))
        return title

    names, tasks = [], []

    def track(coro, *, name=None):
        names.append(name)
        tasks.append(asyncio.ensure_future(coro))

    async def run():
        kept = await after.keep_turn(1, thread, text, "The reply", START, domain=domain, scan_pid=scan,
                                     anchor=down if "anchor" in broken else anchor)
        await asyncio.gather(*tasks)
        return kept
    with patched((bg_tasks, "track_task", track),
                 (episodic_memory, "schedule_thread_extraction", down if "extract" in broken else extract),
                 (episodic_memory, "protection_gate", down if "gate" in broken else ask_gate),
                 (curator_principles, "detect_and_apply_principle_verdict", work("verdict")),
                 (after, "_check_protection_intent_bg", work("protection")),
                 (after, "_check_verification_response", work("verification")),
                 *((after, name, down) for name in broken if name.startswith("_"))), logged() as log:
        kept = asyncio.run(run())
    return kept, calls, names, log


def saving():
    ids = clear(*(DeletionProposal(user_id=u, media_id=t, title=t, service="radarr", reason="R",
                                   confidence=0.8, category="movie")
                  for u, t in ((1, "Film A"), (2, "Film B"), (1, "Film C"))))
    before = utc_now()
    kept, calls, names, log = keep("deletion_proposal:7", text="a" * 41, scan=ids[0], title=("Film A", {}, "movie"))
    now = utc_now()
    saved = rows(ConversationMessage, "user_id", "role", "content", "tokens_approx", "thread_id")
    check("both messages are saved, the member's first",
          kept is True and saved == [(1, "user", "a" * 41, 10, "deletion_proposal:7"),
                                     (1, "assistant", "The reply", 2, "deletion_proposal:7")], saved)
    (asked,), (answered,) = rows(ConversationMessage, "created_at")
    check("the message has the time it was sent, the reply the time it was saved",
          asked == START and before <= answered <= now, (asked, answered))
    (own,), (other,), (another,) = rows(DeletionProposal, "scanned_at")
    check("the re-evaluated proposal is stamped, no other",
          own and before <= own <= now and other is None and another is None, (own, other, another))
    check("nothing to report", log == [], log)

    keep("deletion_proposal:7", scan=ids[1])
    check("another member's proposal is never stamped", rows(DeletionProposal, "scanned_at")[1] == (None,))

    clear()
    kept, calls, names, log = keep(broken=("_persist_turn",))
    check("a turn that cannot be saved: told so, nothing follows",
          (kept, calls, names, rows(ConversationMessage, "id")) == (False, [], [], []), (kept, calls))
    check("...the log has the thread and the trace",
          log == [(logging.ERROR, "[chat] turn not persisted (thread=general)", True)], log)
    kept, calls, names, _ = keep(scan=5, broken=("_mark_scanned",))
    check("a stamp that fails: told so, nothing follows, the messages stay",
          (kept, calls, names, len(rows(ConversationMessage, "id"))) == (False, [], [], 2), (kept, calls))
    check("no proposal, no stamp", keep(broken=("_mark_scanned",))[0] is True)


def following():
    protection = {"anchor_title": "Film A", "anchor_category": "movie", "thread_id": "general"}
    clear()
    kept, calls, names, log = keep(title=("Film A", {}, "movie"))
    check("the turn is saved before anything reads it", calls[0] == (
        "extract", (1, "general"), {"media_category": "movie"}, 2), calls[0])
    check("a turn about a title: the keep check gets it with its category, then the answer check",
          calls[1:] == [("anchor",), ("gate", ("keep it", "Film A"), {}),
                        ("protection", (1, "keep it", "The reply"), protection),
                        ("verification", (1, "keep it", "general"), {})], calls)
    check("the tasks have their names", names == ["check_protection_intent_bg", "check_verification_response"], names)

    calls = keep(title=None, domain=None)[1]
    check("no title in the thread, no category: the checks run without",
          calls[0][2] == {"media_category": None} and calls[2][1] == ("keep it", None)
          and calls[3][2] == {"anchor_title": None, "anchor_category": None, "thread_id": "general"}, calls)
    calls = keep(title=("Film A", {}))[1]
    check("a title without a category", calls[3][2] == {**protection, "anchor_category": None}, calls)

    calls = keep(gate=False, title=("Film A", {}, "movie"))[1]
    check("words without a keep cue: no keep check is started",
          [c[0] for c in calls] == ["extract", "anchor", "gate", "verification"], calls)

    calls = keep("principle:12")[1]
    check("a principle's thread: the verdict on it, no keep check",
          calls[1:] == [("verdict", (1, 12, "keep it", "The reply"), {}),
                        ("verification", (1, "keep it", "principle:12"), {})], calls)
    check("...under its own name", keep("principle:12")[2][0] == "principle_verdict_bg")
    kept, calls, _, log = keep("principle:x")
    check("a principle's thread without a number: neither, and no error",
          [c[0] for c in calls] == ["extract", "verification"] and log == [], (calls, log))

    for broken, step, left in (("extract", "_extract", ["anchor", "gate", "protection", "verification"]),
                               ("anchor", "_verdict_or_protection", ["extract", "verification"]),
                               ("gate", "_verdict_or_protection", ["extract", "anchor", "verification"])):
        kept, calls, _, log = keep(title=("Film A", {}, "movie"), broken=(broken,))
        check(f"{broken} fails: the turn is kept, the other steps run",
              kept is True and [c[0] for c in calls] == left, calls)
        check(f"{broken} fails: the log names the step",
              log == [(logging.ERROR, f"[chat] post-turn step {step} failed (thread=general)", True)], log)


# ── the answer to a verification question ───────────────────────────────────

def question(**kw):
    return ProactiveMessage(**{"user_id": 1, "trigger_type": "verification", "read": False,
                               "message": "Did you finish it?",
                               "trigger_data": json.dumps({"title": "Film A"}), **kw})


def verification():
    asked = []

    def answers(value):
        async def fake(*a):
            asked.append((a, meanwhile(ProactiveMessage, "read")))
            return value
        return fake

    def answer(process, thread=None, **kw):
        """(what was processed, whether the question counts as read, the log)."""
        asked.clear()
        qid, *_ = clear(question(**kw), question(message="Open?"), question(message="Answered?", read=True))
        with patched((verification_session, "process_verification_response", process)), logged() as log:
            asyncio.run(after._check_verification_response(
                1, "yes", (thread or "proactive_message:{}").format(qid)))
        states = [r for r, in rows(ProactiveMessage, "read")]
        check(f"the other questions are left alone ({kw or thread or 'answered'})", states[1:] == [False, True], states)
        return list(asked), states[0], log

    got, read, log = answer(answers(True))
    check("an answer in the question's thread: claimed first, then processed with the question's data",
          got == [((1, "yes", {"title": "Film A"}), [(True,), (False,), (True,)])] and read is True and log == [], (got, log))
    got, read, log = answer(answers(True), trigger_data=None)
    check("a question without data", got[0][0] == (1, "yes", {}) and read is True, got)
    got, read, log = answer(answers(False))
    check("an answer that could not be processed: the question is open again",
          len(got) == 1 and read is False
          and [(lv, "reverted — user can answer again" in m) for lv, m, _ in log] == [(logging.INFO, True)], log)
    got, read, log = answer(adown)
    check("a crash: the question is open again, the log has the trace",
          read is False and log[0] == (logging.WARNING, "Verification response check failed: fake outage", True), log)

    for name, kw, stays in (("another member's question", {"user_id": 2}, False),
                            ("another kind of message", {"trigger_type": "binge_episode"}, False),
                            ("a question already answered", {"read": True}, True)):
        got, read, log = answer(answers(False), **kw)
        check(f"{name}: not claimed, nothing processed", (got, read, log) == ([], stays, []), (got, read, log))
    for thread in ("general", "", "deletion_proposal:{}", "proactive_message:x", "proactive_message:999"):
        got, read, log = answer(answers(True), thread=thread or " ")
        check(f"thread {thread!r}: no answer to any question", (got, read, log) == ([], False, []), (got, read, log))
    # Another request claims the question between the look and the claim.
    real = conn.get_db_session

    @contextmanager
    def overtaken():
        with real() as db:
            query, looks = db.query, []

            def late(*a):
                if looks:
                    with real() as other:
                        other.query(ProactiveMessage).update({"read": True})
                        other.commit()
                looks.append(a)
                return query(*a)
            db.query = late
            yield db
    asked.clear()
    qid, = clear(question())
    with patched((conn, "get_db_session", overtaken), (after, "run_write", asyncio.to_thread),
                 (verification_session, "process_verification_response", answers(True))), logged() as log:
        asyncio.run(after._check_verification_response(1, "yes", f"proactive_message:{qid}"))
    check("two requests with an answer: the one that comes second processes nothing", (asked, log) == ([], []), (asked, log))

    with patched((after, "run_write", adown)), logged() as log:
        asyncio.run(after._check_verification_response(1, "yes", None))
        asyncio.run(after._check_verification_response(1, "yes", "general"))
        check("another thread never touches the database", log == [], log)
        asyncio.run(after._check_verification_response(1, "yes", "proactive_message:1"))
        check("a claim that fails: nothing to hand back, the log says why",
              log == [(logging.WARNING, "Verification response check failed: fake outage", True)], log)


# ── a keep said in the chat ─────────────────────────────────────────────────

def reply(content, minute, thread="t", role="assistant", user=1):
    return ConversationMessage(user_id=user, role=role, content=content, thread_id=thread,
                               created_at=START + timedelta(minutes=minute))


def debate(*contents, **kw):
    return [reply(c, i, **kw) for i, c in enumerate(contents)]


def flipflop():
    three = (DELETE, KEEP, DELETE)
    for name, talk, thread, unsettled in (
            ("delete, keep, delete", debate(*three), "t", True),
            ("keep, delete, keep", debate(KEEP, DELETE, KEEP), "t", True),
            ("one change of mind", debate(DELETE, DELETE, KEEP, KEEP), "t", False),
            ("nothing said yet", [], "t", False),
            ("a reply without the title does not count",
             debate(DELETE, "Verdict: Retain.", DELETE, KEEP), "t", False),
            ("the title in other letters counts", debate(DELETE, "FILM A: WE KEEP it", DELETE), "t", True),
            ("both in one reply is the recommendation to delete",
             debate(DELETE, "Film A: for deletion, you are right", DELETE), "t", False),
            ("a reply that takes no side does not count",
             debate(DELETE, "Film A is from 2001.", DELETE), "t", False),
            ("only the last six replies count", debate(DELETE, *[KEEP] * 5, DELETE), "t", False),
            ("...the last ones, not the first", debate(*three, *[DELETE] * 5), "t", False),
            ("...a change inside them does", debate(KEEP, DELETE, *[KEEP] * 4, DELETE), "t", True),
            ("the member's own words do not count", debate(*three, role="user"), "t", False),
            ("another member's debate does not count", debate(*three, user=2), "t", False),
            ("another thread does not count", debate(*three, thread="u"), "t", False),
            ("without a thread every one counts", debate(*three, thread="u"), None, True),
            ("the general thread holds the replies without one",
             [reply(DELETE, 0, "general"), reply(KEEP, 1, None), reply(DELETE, 2, "general")], "general", True),
            ("...and no other thread's",
             [reply(DELETE, 0, "general"), reply(KEEP, 1, "u"), reply(DELETE, 2, "general")], "general", False)):
        clear(*talk)
        got = after._is_in_flipflop_loop(1, "Film A", thread_id=thread)
        check(f"{name}: {'unsettled' if unsettled else 'settled'}", got is unsettled, got)
    clear(*reversed(debate(DELETE, DELETE, KEEP, KEEP)))
    check("read in the order they were written", after._is_in_flipflop_loop(1, "Film A", thread_id="t") is False)
    clear(*debate(*three))
    check("no title: settled", after._is_in_flipflop_loop(1, "", thread_id="t") is False)


def protection():
    asked = []

    def detects(value):
        async def fake(*a, **k):
            asked.append((a, k))
            return value
        return fake

    def said(detect, title="Film A"):
        """The bell's notes and the log after one keep check."""
        asked.clear()
        with patched((episodic_memory, "detect_and_handle_protection", detect)), logged() as log:
            asyncio.run(after._check_protection_intent_bg(
                1, "keep it", "Fine", anchor_title=title, anchor_category="movie", thread_id="t"))
        return rows(ProactiveMessage, "user_id", "trigger_type", "trigger_data", "message", "read"), log

    clear(*debate(DELETE, KEEP, DELETE))
    notes, log = said(detects("done"))
    check("an unsettled debate: the detector does not run, the log says so",
          (asked, notes, log) == ([], [], [
              (logging.INFO, "[protection] flip-flop loop on 'Film A' — skipping detector for this turn", False)]), log)
    clear(*debate(DELETE, KEEP, DELETE, thread="u"))
    said(detects(None))
    check("a debate in another thread does not hold it up", len(asked) == 1, asked)
    said(detects(None), title=None)
    check("without a title there is no debate to look at", len(asked) == 1, asked)

    clear(*debate(DELETE, KEEP))
    notes, log = said(detects(None))
    check("a settled one: the detector gets the turn, its title, category and thread",
          asked == [((1, "keep it", "Fine"), {"anchor_title": "Film A", "anchor_category": "movie",
                                              "thread_id": "t"})], asked)
    check("nothing detected: no note", (notes, log) == ([], []), (notes, log))

    result = spec("chat.warn.not_saved")
    user_language.set_setting(1, "de")
    try:
        notes, log = said(detects(result))
    finally:
        user_language.set_setting(1, "auto")
    german = word(result, "de")
    check("what was done goes to the member's bell, unread, in their language",
          notes == [(1, "protection_intent", json.dumps({"anchor": "Film A"}), german, False)]
          and german != word(result, "en"), notes)
    check("...and to the log", len(log) == 1 and log[0][1].startswith("Protection intent handled for user 1: "), log)

    clear()
    with patched((after, "run_write", adown)):
        notes, log = said(detects("done"))
    check("a note that cannot be stored costs the note only",
          notes == [] and [x[:2] for x in log][1:] == [
              (logging.WARNING, "protection note not stored: fake outage")], log)
    notes, log = said(adown)
    check("a detector that fails: no note, the log has the trace",
          (notes, log) == ([], [(logging.WARNING, "Protection intent check failed: fake outage", True)]), log)


for part in (saving, following, verification, flipflop, protection):
    part()
check.done()
