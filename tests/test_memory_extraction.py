"""Memory extraction from chat threads (src/services/memory_extraction.py).

Pins the summarizer-answer handling of the extraction runner, the per-thread
debounce registry (reschedule, flush, shutdown flush), the Activity card
wrapper and the custodian's catch-up against a real app database. Calls the
code; the LLM and the memory writer are faked.
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from datetime import datetime, timedelta

conn = app_db()

import src.services.episodic_memory as em  # noqa: E402
import src.services.llm_priority as lp  # noqa: E402
import src.services.memory_extraction as MOD  # noqa: E402
from _checks import real_state  # noqa: E402
from src.database.models import ConversationMessage, User  # noqa: E402
from src.services.task_monitor import task_monitor  # noqa: E402


# ── the runner: what the summarizer answered → what gets written ────────────

class _Resp:
    def __init__(self, status, content):
        self.status_code = status
        self._c = content

    def json(self):
        return {"message": {"content": self._c}}


def _client(status, content, calls):
    class _C:
        def __init__(self, *a, **k):
            calls.append(k)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None):
            calls.append({"url": url, "body": json})
            return _Resp(status, content)
    return _C


async def _no_wait(quiet_s=0.0):
    return None


def _run(status, content, media_category="movie"):
    """(return value, written memories, conflict checks, client calls)."""
    written, conflicts, calls = [], [], []

    async def write(**k):
        written.append(k)
        return 100 + len(written)

    async def resolve(**k):
        conflicts.append(k)

    saved = (MOD.ollama_client, em.write_memory, em.resolve_memory_conflicts,
             lp.make_room_for_summarizer)
    MOD.ollama_client = _client(status, content, calls)
    em.write_memory, em.resolve_memory_conflicts = write, resolve
    lp.make_room_for_summarizer = _no_wait
    try:
        ok = asyncio.run(MOD._run_memory_extraction(1, "PROMPT", media_category=media_category))
    finally:
        (MOD.ollama_client, em.write_memory, em.resolve_memory_conflicts,
         lp.make_room_for_summarizer) = saved
    return ok, written, conflicts, calls


FACT = {"content": "The user loves slow-burn sci-fi.", "type": "preference", "title": "Film AB"}

ok, written, conflicts, calls = _run(200, json.dumps([FACT]))
body = calls[-1]["body"]
check("one fact is written with its type, title and source", ok is True and written == [{
    "user_id": 1, "memory_type": "preference", "content": FACT["content"],
    "metadata": {"title": "Film AB", "source": "chat"}, "media_category": "movie"}], written)
check("the written fact gets a conflict check",
      conflicts == [{"user_id": 1, "new_memory_id": 101, "new_content": FACT["content"],
                     "metadata": {"title": "Film AB"}}], conflicts)
check("the summarizer call: 90 s client, JSON format, the prompt as the only message",
      calls[0] == {"timeout": 90} and body["format"] == "json" and body["stream"] is False
      and body["messages"] == [{"role": "user", "content": "PROMPT"}]
      and calls[-1]["url"].endswith("/api/chat"), calls)

check.table("'nothing to extract' answers are a success with no write", [
    ("empty", "", True),
    ("null", "null", True),
    ("empty list", "[]", True),
    ("empty dict", "{}", True),
    ("wrapper with empty list", json.dumps({"facts": []}), True),
    ("unknown dict shape", json.dumps({"opinion": "x"}), True),
    ("a bare number", "42", True),
], lambda content: (lambda r: r[0] is True and r[1] == [])(_run(200, content)))

check("a wrapper key holding facts is unwrapped",
      _run(200, json.dumps({"memories": [FACT]}))[1][0]["content"] == FACT["content"])
check("a bare single fact dict is accepted",
      _run(200, json.dumps(FACT))[1][0]["content"] == FACT["content"])
check("a non-200 answer fails the window", _run(503, "[]")[0] is False)
check("unparseable JSON fails the window", _run(200, "[{oops")[0] is False)


class _Down:
    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        raise TimeoutError()

    async def __aexit__(self, *a):
        return False


_saved_client, _saved_wait = MOD.ollama_client, lp.make_room_for_summarizer
MOD.ollama_client, lp.make_room_for_summarizer = _Down, _no_wait
try:
    check("an unreachable summarizer fails the window",
          asyncio.run(MOD._run_memory_extraction(1, "PROMPT")) is False)
finally:
    MOD.ollama_client, lp.make_room_for_summarizer = _saved_client, _saved_wait

three = [dict(FACT, content=f"The user values thing {i}.") for i in range(3)]
check("at most two facts are written", len(_run(200, json.dumps(three))[1]) == 2)
ok, written, _, _ = _run(200, json.dumps([{"content": "The user wants to keep the series",
                                           "title": ""}, FACT]))
check("a pronoun-only fact without a title is rejected, the next one kept",
      ok is True and [w["content"] for w in written] == [FACT["content"]], written)
ok, written, _, _ = _run(200, json.dumps([{"content": "The user dislikes laugh tracks.",
                                           "title": ""}]))
check("a fact without a title is fine when it names no 'the series'", len(written) == 1)
check("no type falls back to 'preference'", written[0]["memory_type"] == "preference")

saved_classify = em.classify_memory_category
em.classify_memory_category = lambda content, title: "music"
try:
    _, written, _, _ = _run(200, json.dumps([FACT]), media_category=None)
finally:
    em.classify_memory_category = saved_classify
check("a domain-less run classifies each fact from its content",
      written[0]["media_category"] == "music", written)


# ── the debounce registry ────────────────────────────────────────────────────

check("the registry key is user:thread", MOD._extract_key(3, "general") == "3:general")
check("debounce window and post-turn quiet are unchanged",
      MOD._THREAD_EXTRACT_DEBOUNCE_S == 300.0 and MOD._POST_TURN_QUIET_S == 45.0)
check("episodic_memory re-exports the entry points (callers resolve them there)",
      em.schedule_thread_extraction is MOD.schedule_thread_extraction
      and em.flush_thread_extraction is MOD.flush_thread_extraction
      and em.flush_all_pending_extractions is MOD.flush_all_pending_extractions
      and em.extract_catchup is MOD.extract_catchup)

MOD.schedule_thread_extraction(1, "no-loop", media_category="music")
check("scheduling without a running loop is a silent no-op",
      "1:no-loop" not in MOD._pending_thread_extracts
      and "1:no-loop" not in MOD._pending_thread_categories)

seen = []


async def _fake_extract(uid, tid, media_category=None, quiet_s=0.0):
    seen.append((uid, tid, media_category, quiet_s))
    return True


async def _debounce_scenario():
    MOD.schedule_thread_extraction(1, "t1", media_category="anime")
    first = MOD._pending_thread_extracts["1:t1"]
    MOD.schedule_thread_extraction(1, "t1", media_category="movie")
    second = MOD._pending_thread_extracts["1:t1"]
    await asyncio.sleep(0)
    state = (first.cancelled(), second is not first,
             MOD._pending_thread_categories["1:t1"])
    await second
    return state


saved = MOD.extract_memories_from_thread, MOD._THREAD_EXTRACT_DEBOUNCE_S
MOD.extract_memories_from_thread, MOD._THREAD_EXTRACT_DEBOUNCE_S = _fake_extract, 0.01
try:
    cancelled, replaced, cat = asyncio.run(_debounce_scenario())
finally:
    MOD.extract_memories_from_thread, MOD._THREAD_EXTRACT_DEBOUNCE_S = saved
check("a new turn cancels the pending timer and replaces it",
      cancelled and replaced and cat == "movie", (cancelled, replaced, cat))
check("the debounced run extracts once, with the post-turn quiet",
      seen == [(1, "t1", "movie", 45.0)], seen)
check("a finished debounce clears its registry slot",
      "1:t1" not in MOD._pending_thread_extracts and "1:t1" not in MOD._pending_thread_categories)

results = []


async def _flush_scenario():
    MOD.schedule_thread_extraction(2, "general", media_category="music")
    results.append(await MOD.flush_thread_extraction(2, "general"))
    results.append(await MOD.flush_thread_extraction(2, "idle", media_category="show"))
    MOD.schedule_thread_extraction(2, "a", media_category="anime")
    MOD.schedule_thread_extraction(3, "b:c")
    await MOD.flush_all_pending_extractions()
    await MOD.flush_all_pending_extractions()   # nothing left: returns at once


seen.clear()
saved = MOD.extract_memories_from_thread
MOD.extract_memories_from_thread = _fake_extract
try:
    asyncio.run(_flush_scenario())
finally:
    MOD.extract_memories_from_thread = saved
check("flushes run now, with the scheduled (or given) category, no quiet wait",
      seen == [(2, "general", "music", 0.0), (2, "idle", "show", 0.0),
               (2, "a", "anime", 0.0), (3, "b:c", None, 0.0)], seen)
check("flush reports success", results == [True, True], results)
check("the shutdown flush empties the registry",
      not MOD._pending_thread_extracts and not MOD._pending_thread_categories)


# ── the Activity card wrapper ────────────────────────────────────────────────

async def _fine():
    return "x"


async def _broken():
    raise RuntimeError("curator down")


asyncio.run(MOD._carded(_fine(), "Memory task", "mx-ok"))
check("a carded run ends done", task_monitor._tasks["mx-ok"].status == "done"
      and task_monitor._tasks["mx-ok"].category == "memory")
try:
    asyncio.run(MOD._carded(_broken(), "Memory task", "mx-err"))
    raised = False
except RuntimeError:
    raised = True
check("a carded failure marks the card and re-raises",
      raised and task_monitor._tasks["mx-err"].status == "error")


# ── custodian catch-up ───────────────────────────────────────────────────────

old = datetime.utcnow() - timedelta(hours=2)
with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    db.flush()
    rows = [ConversationMessage(user_id=1, role="user", content="I loved it",
                                thread_id="done", created_at=old),
            ConversationMessage(user_id=1, role="user", content="It was boring",
                                thread_id="behind", created_at=old),
            ConversationMessage(user_id=1, role="user", content="Keep it",
                                thread_id="fresh", created_at=datetime.utcnow()),
            ConversationMessage(user_id=1, role="assistant", content="Noted",
                                thread_id="assistant-only", created_at=old),
            ConversationMessage(user_id=1, role="user", content="no thread",
                                thread_id=None, created_at=old)]
    db.add_all(rows)
    db.flush()
    done_id = rows[0].id
state = real_state()
state["mem_extract_cursor:1:done"] = str(done_id)
state["mem_extract_cursor:1:behind"] = "not-a-number"

seen.clear()
saved = MOD.extract_memories_from_thread
MOD.extract_memories_from_thread = _fake_extract
try:
    out = asyncio.run(MOD.extract_catchup())
finally:
    MOD.extract_memories_from_thread = saved
check("catch-up re-runs only quiet threads with user messages past the cursor",
      out == {"threads_caught_up": 1} and seen == [(1, "behind", None, 45.0)], (out, seen))


# ── the cursor only moves past a window the model processed ─────────────────

with conn.get_db_session() as db:
    msg = ConversationMessage(user_id=1, role="user", content="I loved the ending",
                              thread_id="cursor-t")
    db.add(msg)
    db.flush()
    msg_id = msg.id
state["mem_extract_cursor:1:cursor-t"] = "0"


def _extract_with(ok):
    async def runner(*a, **k):
        return ok
    saved = MOD._run_memory_extraction
    MOD._run_memory_extraction = runner
    try:
        return asyncio.run(MOD.extract_memories_from_thread(1, "cursor-t"))
    finally:
        MOD._run_memory_extraction = saved


card = "memx-1-cursor-t"
check("a window the model failed reports False", _extract_with(False) is False)
check("...keeps the cursor, so the next flush retries it",
      state["mem_extract_cursor:1:cursor-t"] == "0", state["mem_extract_cursor:1:cursor-t"])
check("...and marks the Activity card failed", task_monitor._tasks[card].status == "error")
check("a processed window reports True", _extract_with(True) is True)
check("...and moves the cursor past it",
      state["mem_extract_cursor:1:cursor-t"] == str(msg_id), state["mem_extract_cursor:1:cursor-t"])
check("...and the card ends done", task_monitor._tasks[card].status == "done")


# ── starter-pill threads: the anchor title and the principle capture ─────────

from src.database.models import ChatStarter  # noqa: E402
import src.services.bg_tasks as bg  # noqa: E402

with conn.get_db_session() as db:
    db.add(User(id=2, plex_user_id="2", plex_username="member", is_admin=False))
    db.flush()
    own = ChatStarter(user_id=1, text="Series A has sat idle for weeks. Keep it?",
                      anchor_title="Series A", anchor_media_type="anime")
    other = ChatStarter(user_id=2, text="Film B again tonight?",
                        anchor_title="Film B", anchor_media_type="movie")
    db.add_all([own, other])
    db.flush()
    own_t, other_t = f"starter:{own.id}", f"starter:{other.id}"
    for uid, t in ((1, own_t), (1, other_t), (1, "general"), (2, own_t)):
        db.add(ConversationMessage(user_id=uid, role="user", thread_id=t,
                                   content="I liked it and that is why I keep it"))


def _starter_run(uid, thread_id, principles=True):
    """Run one extraction; return (prompt sent, scheduled background names)."""
    prompts, scheduled = [], []

    async def runner(_uid, prompt, **k):
        prompts.append(prompt)
        return True

    def fake_track(coro, name=None):
        coro.close()
        scheduled.append(name)

    saved = (MOD._run_memory_extraction, bg.track_task,
             getattr(MOD.settings, "PRINCIPLES_ENABLED", False))
    MOD._run_memory_extraction, bg.track_task = runner, fake_track
    MOD.settings.PRINCIPLES_ENABLED = principles
    try:
        asyncio.run(MOD.extract_memories_from_thread(uid, thread_id))
    finally:
        MOD._run_memory_extraction, bg.track_task = saved[0], saved[1]
        MOD.settings.PRINCIPLES_ENABLED = saved[2]
    return (prompts[0] if prompts else ""), scheduled


prompt, sched = _starter_run(1, own_t)
check("a starter thread names its anchor title as the subject",
      "CONVERSATION SUBJECT: 'Series A' (anime)" in prompt, prompt[:300])
check("...and marks the curator's opening as context only",
      "extract nothing from it: Series A has sat idle" in prompt, prompt[:400])
check("an owner's starter thread is mined for principles",
      f"principle_capture:{own_t}" in sched, sched)

prompt, _ = _starter_run(1, other_t)
check("another user's starter id gives no anchor",
      "CONVERSATION SUBJECT" not in prompt and "Film B" not in prompt, prompt[:300])

_, sched = _starter_run(1, "general")
check("the general thread is not mined for principles",
      not any(n and n.startswith("principle_capture") for n in sched), sched)

_, sched = _starter_run(2, own_t)
check("a member's starter thread is not mined (principles are owner-only)",
      not any(n and n.startswith("principle_capture") for n in sched), sched)

_, sched = _starter_run(1, own_t, principles=False)
check("with principles off nothing is captured",
      not any(n and n.startswith("principle_capture") for n in sched), sched)


# ── one-time backfill: finished starter chats from before starter mining ────

import src.services.curator_principles as cp  # noqa: E402

with conn.get_db_session() as db:
    long_own = ChatStarter(user_id=1, text="Series C again?", anchor_title="Series C",
                           anchor_media_type="show")
    long_member = ChatStarter(user_id=2, text="Artist A on repeat?",
                              anchor_title="Artist A", anchor_media_type="music")
    db.add_all([long_own, long_member])
    db.flush()
    long_t, member_t = f"starter:{long_own.id}", f"starter:{long_member.id}"
    for uid, t in ((1, long_t), (2, member_t)):
        for i in range(4):
            db.add(ConversationMessage(user_id=uid, role="user" if i % 2 == 0 else "assistant",
                                       thread_id=t, content=f"turn {i}"))


def _backfill(enabled=True):
    mined = []

    async def fake_capture(uid, tid, category=None):
        mined.append((uid, tid, category))
        return []

    saved = cp.capture_principles_from_thread, getattr(MOD.settings, "PRINCIPLES_ENABLED", False)
    cp.capture_principles_from_thread = fake_capture
    MOD.settings.PRINCIPLES_ENABLED = enabled
    try:
        n = asyncio.run(MOD.backfill_starter_principles())
    finally:
        cp.capture_principles_from_thread, MOD.settings.PRINCIPLES_ENABLED = saved
    return n, mined


# The catch-up above already ran it on a DB without starter chats.
state.pop(MOD._STARTER_BACKFILL_KEY, None)
check("with principles off the backfill does nothing and stays due",
      _backfill(enabled=False) == (0, []) and not state.get(MOD._STARTER_BACKFILL_KEY))
n, mined = _backfill()
check("the backfill mines only the owner's starter chats with four messages or more",
      n == 1 and mined == [(1, long_t, "show")], (n, mined))
check("...and marks itself done", bool(state.get(MOD._STARTER_BACKFILL_KEY)))
check("a second run mines nothing", _backfill() == (0, []))

check.done()
