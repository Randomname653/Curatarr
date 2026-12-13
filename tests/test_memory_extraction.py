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

check.done()
