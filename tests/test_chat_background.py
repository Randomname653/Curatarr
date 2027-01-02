"""What a chat turn's reply is written from besides the title's own record, by
what goes in and what comes out.

The conversation is real rows in a throwaway database; the searches, the
learned rules, tonight's list, the language and the voice are faked.

    python tests/test_chat_background.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta

import src.services.chat_background as background
import src.services.chat_timing as chat_timing
import src.services.curator_principles as curator_principles
import src.services.curator_voice as curator_voice
import src.services.episodic_memory as episodic_memory
import src.services.tonight as tonight
from _checks import with_users
from src.database.models import ConversationMessage
from src.prompts import chat as prompts
from src.prompts.deletion import DELETION_TALK

conn = app_db()
with_users(conn.engine, 1, 2)
START = datetime(2026, 1, 1)


def down(*a, **k):
    raise ValueError("fake outage")


@contextmanager
def logged():
    """The records the module writes meanwhile."""
    records = []
    grab = logging.Handler(logging.INFO)
    grab.emit = records.append
    level = background.logger.level
    background.logger.addHandler(grab)
    background.logger.setLevel(logging.INFO)
    try:
        yield records
    finally:
        background.logger.removeHandler(grab)
        background.logger.setLevel(level)


def lines(records):
    return [(r.levelno, r.getMessage()) for r in records]


def gather(text="hi", *, memories=(), rules=(), broken=None, principles_on=True, **turn):
    """(the background, the calls in order, the status lines, the log)."""
    calls, status = [], []

    def answers(name, value):
        def fake(*args, **kw):
            calls.append((name, args, kw))
            return down() if name == broken else value
        return fake

    def answers_later(name, value):
        fake = answers(name, value)

        async def later(*args, **kw):
            return fake(*args, **kw)
        return later

    def language(user_id, db, **kw):
        calls.append(("language", (user_id,), kw))
        return "LANG-L"

    table = [
        (background, "get_user_taste_context", answers_later("taste", "TASTE-T")),
        (background, "_get_rag_context", answers_later("library", "RAG-R")),
        (background, "detect_user_language", language),
        (background, "user_language", lambda user_id: "LANG-D"),
        (background.settings, "PRINCIPLES_ENABLED", principles_on),
        (episodic_memory, "retrieve_memories", answers_later("memories", list(memories))),
        (episodic_memory, "format_memories_for_context", lambda ms: "|".join(m["content"] for m in ms)),
        (curator_principles, "retrieve_principles", answers_later("rules", list(rules))),
        (tonight, "tonight_block", answers("tonight", "TONIGHT-N")),
        (curator_voice, "voice_for", answers("voice", "VOICE-V")),
    ]
    asked = {"owner": False, "thread_id": "general", "title": "", "switched": False,
             "category": None, "domain": None, "tonight_ask": False, **turn}
    saved = [(obj, name, getattr(obj, name)) for obj, name, _ in table]
    clock = chat_timing.TurnClock()
    token = chat_timing.current_clock.set(clock)
    for obj, name, value in table:
        setattr(obj, name, value)
    try:
        with logged() as records:
            got = asyncio.run(background.background_for(
                1, text, say=lambda key, **values: (key, values), status=status, **asked))
    finally:
        for obj, name, value in saved:
            setattr(obj, name, value)
        chat_timing.current_clock.reset(token)
    gather.phases = list(clock.phases)
    return got, calls, status, lines(records)


def seed(*rows):
    """(role, text[, thread[, user]]), oldest first, a minute apart."""
    with conn.get_db_session() as db:
        db.query(ConversationMessage).delete()
        for i, (role, content, *where) in enumerate(rows):
            thread, user = (*where, *("general", 1)[len(where):])
            db.add(ConversationMessage(user_id=user, role=role, content=content, thread_id=thread,
                                       created_at=START + timedelta(minutes=i)))


LOADING = ("chat.status.loading_taste", {})

# ── what is asked, with what ────────────────────────────────────────────────

seed(("user", "QUESTION-Q"), ("assistant", "ANSWER-A"))
got, calls, status, log = gather("is it good?")
check("free talk: every block comes back under its own name", got._asdict() == {
    "taste": "TASTE-T", "library": "RAG-R", "memories": "", "language": "LANG-L",
    "conversation": [{"role": "user", "content": "QUESTION-Q"}, {"role": "assistant", "content": "ANSWER-A"}],
    "pillars": prompts.if_asked_to_delete(False), "tonight": "", "voice": "VOICE-V",
    "deletion_talk": False, "note": ""}, got)
check("free talk: asked with the bare words, no rules and no evening list", calls == [
    ("taste", (1,), {"query": "is it good?", "category": None}),
    ("library", ("is it good?",), {"domain": None, "user_id": 1}),
    ("memories", (1, "is it good?"), {"top_k": 6, "media_category": None}),
    ("language", (1,), {"thread_id": "general", "current_message": "is it good?", "default": "LANG-D"}),
    ("voice", (1, False), {})], calls)
check("free talk: the client reads one step, the log nothing", (status, log) == ([LOADING], []), (status, log))
check("the turn's clock splits the time by source",
      gather.phases == ["taste", "rag", "history", "memories", "lang+principles+tonight+voice"], gather.phases)

got, calls, status, log = gather("keep it", title="Show A", category="show", domain="anime",
                                 thread_id="deletion_proposal:9", owner=True, tonight_ask=True)
check("the talk about a proposal: the searches carry the title, the general taste text stays out", calls == [
    ("library", ("Show A: keep it",), {"domain": "anime", "user_id": 1}),
    ("memories", (1, "Show A: keep it"), {"top_k": 6, "media_category": "anime"}),
    ("language", (1,), {"thread_id": "deletion_proposal:9", "current_message": "keep it", "default": "LANG-D"}),
    ("rules", (1,), {"category": "show", "item_profile": "Show A", "top_k": 6}),
    ("tonight", (1, "anime"), {}),
    ("voice", (1, True), {})], calls)
check("about a title: another thread's messages stay out", got.conversation == [], got.conversation)
check("tonight's list comes only when asked for", got.tonight == "TONIGHT-N", got.tonight)

check("...and the prompt is told which talk it is", (got.deletion_talk, got.taste) == (True, ""), got)
got, calls, _, _ = gather("keep it", title="Show A", category="show")
check("any other talk about a title: the taste keeps the member's words",
      calls[0] == ("taste", (1,), {"query": "keep it", "category": "show"}) and got.taste == "TASTE-T", calls[0])

# ── the memories ────────────────────────────────────────────────────────────

GENERAL, OTHER, SEVERAL, LONGER = (
    {"content": "GENERAL", "metadata": None}, {"content": "OTHER", "metadata": {"title": "Film Z"}},
    {"content": "SEVERAL", "metadata": {"titles": ["Film Z", " SHOW A "]}},
    {"content": "LONGER", "metadata": {"title": "Show A: Part Two"}})
MEMORIES = (GENERAL, OTHER, SEVERAL, LONGER)
for name, title, kept in (
        ("without a title all stay", "", "GENERAL|OTHER|SEVERAL|LONGER"),
        ("about a title: its own and the general ones", "Show A", "GENERAL|SEVERAL|LONGER"),
        ("a longer title still finds the short one", "show a: part two", "GENERAL|SEVERAL|LONGER"),
        ("spaces around the title do not matter", " Show A ", "GENERAL|SEVERAL|LONGER")):
    got, _, status, _ = gather(title=title, memories=MEMORIES)
    check(f"memories: {name}", got.memories == kept, got.memories)
    check(f"memories: {name}, counted for the client",
          status == [LOADING, ("chat.status.memories", {"n": kept.count("|") + 1})], status)
got, _, status, _ = gather(title="Show A", memories=[OTHER])
check("memories: none left, no count", (got.memories, status) == ("", [LOADING]), (got.memories, status))

# ── the pillars and the learned rules ───────────────────────────────────────

RULED = DELETION_TALK + "\n\n" + curator_principles.format_principles_block(["RULE-R"])
FAILED = [(logging.WARNING, "[chat] learned-principles injection failed: fake outage")]
for name, options, expect, asks, wrote in (
        ("learned rules follow the talk's text", {"rules": ["RULE-R"]}, RULED, True, []),
        ("none learned: the talk's text alone", {}, DELETION_TALK, True, []),
        ("switched off: not even asked", {"rules": ["RULE-R"], "principles_on": False}, DELETION_TALK, False, []),
        ("unreadable: the talk's text alone, and a warning", {"broken": "rules"}, DELETION_TALK, True, FAILED)):
    got, calls, _, log = gather(title="Show A", thread_id="deletion_proposal:4", **options)
    check(name, (got.pillars, "rules" in [c[0] for c in calls], log) == (expect, asks, wrote), (got.pillars[-80:], log))

# A normal talk is about the work: no law, no learned deletion rules.
for thread in ("general", "starter:4", "proactive_message:7", "watched:Show A"):
    got, calls, _, _ = gather(title="Show A", owner=True, thread_id=thread, rules=["RULE-R"])
    check(f"{thread}: the owner's talk carries no deletion law and asks for no rules",
          "WHAT KEEPS A TITLE" not in got.pillars and "RULE-R" not in got.pillars
          and "rules" not in [c[0] for c in calls], got.pillars[:200])
owners = gather(title="Show A", owner=True)[0].pillars
members = gather(title="Show A")[0].pillars
check("the owner who asks gets a clear opinion", "clear opinion" in owners and "on your own" in owners, owners)
check("a proposal is only mentioned where one is open (chat_title_knowledge)", "proposal" not in owners, owners)
check("a member hears that the owner decides", "owner" in members and "decides" in members
      and "on your own" in members, members)
check("a member is not taken for the owner", "not the owner" in members and "not the owner" not in owners, members)
check("it stays short", max(len(owners.split()), len(members.split())) <= 75, (len(owners.split()), len(members.split())))
check("the same without a title: an old deletion in the memories is not brought up either",
      (gather(owner=True)[0].pillars, gather()[0].pillars) == (owners, members))

got, _, _, log = gather(tonight_ask=True, broken="tonight")
check("tonight unreadable: the turn goes on without it, and a warning", (got.tonight, got.voice, log) == (
    "", "VOICE-V", [(logging.WARNING, "[chat] tonight candidates unreadable: fake outage")]), (got, log))
for source in ("taste", "library", "memories", "voice"):
    try:
        gather(broken=source)
        failed = False
    except ValueError:
        failed = True
    check(f"{source} unreadable: the turn fails, it does not answer without", failed)

# ── the conversation ────────────────────────────────────────────────────────


def talk(**turn):
    got, _, _, log = gather(**turn)
    return [m["content"] for m in got.conversation], log


seed(("user", "OLD", None), ("user", "GENERAL"), ("user", "OTHER-THREAD", "starter:4"),
     ("user", "OTHER-USER", "general", 2))
check("the general thread holds the rows without one", talk()[0] == ["OLD", "GENERAL"], talk()[0])
check("another thread holds only its own", talk(thread_id="starter:4")[0] == ["OTHER-THREAD"])

seed(*(("user", f"M{i}") for i in range(23)))
check("the last twenty messages, oldest first", talk() == ([f"M{i}" for i in range(3, 23)], []), talk())
check("after a change of title only the last four, and logged", talk(switched=True) == (
    ["M19", "M20", "M21", "M22"],
    [(logging.INFO, "[chat] Topic changed — loading only 4/20 messages for thread general")]), talk(switched=True))
seed()
check("a new thread after a change of title: nothing, nothing logged", talk(switched=True) == ([], []))

LONG = "word " * 200      # 1000 characters
seed(("assistant", LONG), ("user", LONG), ("assistant", "x" * 700), ("assistant", LONG))
check("an older answer is clipped at a word, the user's words and the newest answer are whole",
      talk()[0] == [("word " * 140).rstrip() + " … [clipped]", LONG, "x" * 700, LONG],
      [len(x) for x in talk()[0]])

seed(("user", "a" * 10), ("user", "b" * 3000), ("user", "c" * 3000), ("user", "d" * 2000))
check("exactly the budget fits, the next one ends it", ([x[0] for x in talk()[0]], talk()[1]) == (
    ["b", "c", "d"], [(logging.INFO, "[chat] history budget: kept 3/4 messages (8000 chars)")]), talk()[1])
seed(("user", "a" * 10), ("user", "b" * 9000))
check("one message over the budget is kept all the same", talk() == (
    ["b" * 9000], [(logging.INFO, "[chat] history budget: kept 1/2 messages (9000 chars)")]), talk()[1])
check.done()
