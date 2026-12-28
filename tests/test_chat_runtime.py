"""Chat runtime: the GPU slot, the in-flight guard, notification impressions,
verification answers and thread memory extraction.

No Ollama, no network: the eviction, the summariser and the database are
stubbed (a throwaway in-memory SQLite where rows matter).

    python tests/test_chat_runtime.py
"""
import _harness  # noqa: F401,I001 - first: temp stores

import asyncio
import json
import pathlib
import sys
import types
from contextlib import contextmanager
from datetime import datetime

_ROOT = pathlib.Path(__file__).resolve().parents[1]

from fastapi import HTTPException                        # noqa: E402
from sqlalchemy.orm import sessionmaker                  # noqa: E402

from _checks import memory_engine, real_state, with_users  # noqa: E402
import src.services.llm_priority as lp                   # noqa: E402
from src.services import app_help                        # noqa: E402
from src.database.models import (                        # noqa: E402
    Base, ConversationMessage, DeletionProposal, ProactiveMessage)


async def _empty_str() -> str:
    return ""


def _src(rel: str) -> str:
    return (_ROOT / rel).read_text(encoding="utf-8")


def _fresh_gate():
    """Module state bound to the loop asyncio.run() is about to create."""
    lp._reset_lanes()
    lp._last_interactive = float("-inf")


def _db():
    # StaticPool: one in-memory DB for every thread, since services now run
    # their session work on run_read / run_write workers.
    engine = memory_engine()
    Base.metadata.create_all(engine)
    with_users(engine, 1, 2, _UID)
    session = sessionmaker(bind=engine)()

    @contextmanager
    def fake_db_session():
        yield session

    return session, fake_db_session


# ── 1. a cancel inside curator_start's eviction must not leak the slot ──────

def test_a_cancel_during_eviction_releases_the_gpu_slot():
    orig = lp.evict_others
    stuck = {"entered": False}

    async def slow_evict(target, url=None):
        stuck["entered"] = True
        await asyncio.Event().wait()          # a /api/ps that never answers

    async def scenario():
        _fresh_gate()
        lp.evict_others = slow_evict
        t = asyncio.create_task(lp.curator_start("chat"))
        for _ in range(20):
            await asyncio.sleep(0)
            if stuck["entered"]:
                break
        assert stuck["entered"] and lp.curator_busy()
        t.cancel()                              # the client disconnected
        try:
            await t
        except asyncio.CancelledError:
            pass
        assert not lp.curator_busy(), "the slot leaked to a dead chat stream"
        assert lp.lane().active == 0 and lp.lane().event().is_set(), \
            "enrichment must resume once nobody holds the curator"
        # The next request gets the GPU instead of queueing for ever.
        async def fast_evict(target, url=None):
            return None
        lp.evict_others = fast_evict
        await asyncio.wait_for(lp.curator_start("chat retry"), timeout=1.0)
        lp.curator_done()
        if lp.lane().evict_task:
            lp.lane().evict_task.cancel()

    try:
        asyncio.run(scenario())
    finally:
        lp.evict_others = orig
        _fresh_gate()


def test_an_eviction_error_releases_the_slot_and_propagates():
    orig = lp.evict_others

    async def broken_evict(target, url=None):
        raise RuntimeError("ollama down")

    async def scenario():
        _fresh_gate()
        lp.evict_others = broken_evict
        try:
            await lp.curator_start("chat")
            raise AssertionError("the error must reach the caller")
        except RuntimeError:
            pass
        assert not lp.curator_busy() and lp.lane().active == 0
        if lp.lane().evict_task:
            lp.lane().evict_task.cancel()

    try:
        asyncio.run(scenario())
    finally:
        lp.evict_others = orig
        _fresh_gate()


# ── 2. the deletion funnel's yield must not release a slot it gave away ─────

def test_the_funnel_only_releases_a_slot_it_holds():
    from src.services import recommendations_engine as eng

    async def lent():
        """The run is cancelled while a chat has the slot it gave away."""
        _fresh_gate()
        orig, quiet = lp.evict_others, lp.wait_quiet
        evicted = []

        async def noop(target, url=None):
            return None

        async def evict(model, url=None):
            evicted.append(model)

        async def settle(seconds):
            await asyncio.sleep(0)
        lp.evict_others, lp.wait_quiet = noop, settle
        gone, lp.evict_if_resident = lp.evict_if_resident, evict
        try:
            async def judge():
                async with eng._JudgeGate("movie", "bake-pitcher", lambda text: None) as gate:
                    while not await gate.yield_to_chat():
                        await asyncio.sleep(0)
            run = asyncio.create_task(judge())
            await asyncio.sleep(0.01)
            chat = await asyncio.wait_for(lp.curator_start("chat", priority=lp.INTERACTIVE), 5)
            await asyncio.sleep(0.01)          # the run queues behind the chat
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)
            assert run.cancelled()
            assert lp.curator_busy(), "the chat still holds its slot"
            assert not evicted, "nor is its model touched"
            lp.curator_done(lane=chat)
            assert not lp.curator_busy()
        finally:
            lp.evict_others, lp.wait_quiet, lp.evict_if_resident = orig, quiet, gone
            if lp.lane().evict_task:
                lp.lane().evict_task.cancel()
            _fresh_gate()
    asyncio.run(lent())

    # What the flag prevents: a done() without holding frees someone else's
    # slot, letting a third caller onto the GPU next to the current holder.
    async def scenario():
        _fresh_gate()

        async def noop(target, url=None):
            return None
        orig = lp.evict_others
        lp.evict_others = noop
        try:
            await lp.curator_start("chat")         # the holder after the yield
            lp.curator_done()                      # the old finally's stray release
            assert not lp.curator_busy(), "the stray release freed the chat's slot"
        finally:
            lp.evict_others = orig
            if lp.lane().evict_task:
                lp.lane().evict_task.cancel()

    asyncio.run(scenario())
    _fresh_gate()


# ── 3. one reply in flight, taken before anything is saved or built ─────────

def _chat_call(guarded):
    import src.routers.chat as chat
    import src.services.llm_lane as lane
    from src.schemas.chat import ChatMessage
    from src.services import rate_limit as rl
    orig = chat._send_message_guarded, lane.curator_available
    chat._send_message_guarded = guarded
    lane.curator_available = lambda: (True, "")    # the GPU is ours
    rl.reset("chat")
    try:
        user = types.SimpleNamespace(id=424242)

        async def run():
            resp = await chat.send_message(ChatMessage(message="hello"), user)
            return [f async for f in resp.body_iterator]
        return asyncio.run(run())
    finally:
        chat._send_message_guarded, lane.curator_available = orig


def test_a_second_submit_gets_409_before_any_work():
    from src.services import rate_limit as rl
    calls = []

    async def guarded(message, user, _rl, thread_id, **kw):
        calls.append(message.message)          # would save + build the context

        async def body():
            yield "data: reply\n\n"
        return types.SimpleNamespace(body_iterator=body())

    rl.CHAT_IN_FLIGHT.leave(424242)
    rl.CHAT_IN_FLIGHT.enter_or_409(424242)     # the first reply is still streaming
    try:
        _chat_call(guarded)
        raise AssertionError("expected 409")
    except HTTPException as e:
        assert e.status_code == 409
    finally:
        rl.CHAT_IN_FLIGHT.leave(424242)
    assert calls == [], "the double-submit must not persist or build anything"

    frames = _chat_call(guarded)
    assert frames[-1] == "data: reply\n\n" and calls == ["hello"], frames
    assert rl.CHAT_IN_FLIGHT.busy(424242), "the stream owns the guard now"
    rl.CHAT_IN_FLIGHT.leave(424242)


def test_a_failure_before_the_stream_releases_the_guard():
    from src.services import rate_limit as rl

    async def guarded(message, user, _rl, thread_id, **kw):
        raise RuntimeError("RAG exploded")

    rl.CHAT_IN_FLIGHT.leave(424242)
    frames = [json.loads(f[6:]) for f in _chat_call(guarded) if f.startswith("data: ")]
    assert frames[-2]["step"] == "context" and frames[-2]["state"] == "fail" \
        and frames[-2]["status"] and frames[-1] == {"done": True}, frames
    assert not rl.CHAT_IN_FLIGHT.busy(424242), "one pre-stream error locked the user out"


def test_context_steps_reach_the_client_while_the_context_is_built():
    from src.services import turn_progress
    seen_before_done = []
    gate = {}

    async def guarded(message, user, _rl, thread_id, **kw):
        turn_progress.step("context", "run", text="Looking up Film A")
        gate["ev"] = asyncio.Event()
        await gate["ev"].wait()                 # the build is still running

        async def body():
            yield "data: reply\n\n"
        return types.SimpleNamespace(body_iterator=body())

    import src.routers.chat as chat
    import src.services.llm_lane as lane
    from src.schemas.chat import ChatMessage
    from src.services import rate_limit as rl
    orig = chat._send_message_guarded, lane.curator_available
    chat._send_message_guarded = guarded
    lane.curator_available = lambda: (True, "")
    rl.reset("chat")
    rl.CHAT_IN_FLIGHT.leave(424242)
    try:
        async def run():
            resp = await chat.send_message(ChatMessage(message="hello"),
                                           types.SimpleNamespace(id=424242))
            out = []
            async for f in resp.body_iterator:
                out.append(f)
                if "Looking up Film A" in f:
                    seen_before_done.append(not gate["ev"].is_set())
                    gate["ev"].set()
            return out
        frames = asyncio.run(run())
    finally:
        chat._send_message_guarded, lane.curator_available = orig
        rl.CHAT_IN_FLIGHT.leave(424242)
    assert seen_before_done == [True], "the step came while the build was still running"
    assert frames[-1] == "data: reply\n\n", frames


def test_an_unstarted_stream_releases_the_guard_on_collection():
    import gc
    import weakref
    import src.routers.chat as chat
    from src.services import rate_limit as rl

    async def gen(state):
        state["started"] = True
        yield "x"

    rl.CHAT_IN_FLIGHT.enter_or_409(424243)
    state = {"started": False}
    g = gen(state)
    weakref.finalize(g, chat._release_unstarted_chat, rl.CHAT_IN_FLIGHT, 424243, state)
    del g
    gc.collect()
    assert not rl.CHAT_IN_FLIGHT.busy(424243), "client gone before the first chunk"

    # A stream that ran owns its own release; a late collection must not
    # drop the NEXT turn's entry.
    rl.CHAT_IN_FLIGHT.enter_or_409(424243)
    chat._release_unstarted_chat(rl.CHAT_IN_FLIGHT, 424243, {"started": True})
    assert rl.CHAT_IN_FLIGHT.busy(424243)
    rl.CHAT_IN_FLIGHT.leave(424243)

    src = _src("src/routers/chat.py")
    assert "weakref.finalize(stream, _release_unstarted_chat" in src
    # A disconnect while queued is exercised for real in section 9.


# ── 4. Respond must not consume a verification question ─────────────────────

def test_respond_leaves_a_verification_question_open_for_the_answer():
    js = _src("frontend/js/chat.js")
    body = js[js.index("export async function replyToCurator"):]
    body = body[:body.index("\n}\n")]
    mark = body.index("/read`")
    guard = body.rindex("if (triggerType !== 'verification')", 0, mark)
    assert guard < mark, "Respond must not mark a verification question read"
    # …and the backend still matches only unanswered (unread) questions.
    chat = _src("src/routers/chat.py")
    assert "ProactiveMessage.read == False" in chat[chat.index("async def _check_verification_response"):
                                                   chat.index("def _revert_verification_claim")]


# ── 5. a background badge poll is not an impression ─────────────────────────

def test_only_a_shown_message_counts_an_impression():
    import src.services.proactive_messages as pm
    session, fake = _db()
    session.add(ProactiveMessage(user_id=1, trigger_type="binge_episode", message="Anime V?",
                                 read=False, created_at=datetime.utcnow(), impressions=0))
    session.commit()
    orig = pm.get_db_session
    pm.get_db_session = fake
    try:
        for _ in range(45):                       # 45 minutes of an open tab
            r = asyncio.run(pm.get_unread_messages(1))
        assert r["message"] and r["total"] == 1, "polls alone retired an unread message"
        assert session.query(ProactiveMessage).one().impressions == 0
        asyncio.run(pm.get_unread_messages(1, seen=True))
        assert session.query(ProactiveMessage).one().impressions == 1
    finally:
        pm.get_db_session = orig

    # Only the chat landing's card reads messages (seen=1: it is on screen);
    # the bell's minute poll no longer reads them at all.
    assert "'/api/messages/unread?seen=1&landing=1'" in _src("frontend/js/chat.js")
    assert "/api/messages/unread" not in _src("frontend/js/notifications.js")
    assert "setInterval(loadUnreadMessages, 60_000)" in _src("frontend/js/auth.js")
    assert "seen: bool = False" in _src("src/routers/messages.py")


# ── 6. extraction anchors only on the user's own rows ───────────────────────

def _run_extract(thread_id, rows, user_id=1):
    import src.services.app_state as app_state
    import src.services.memory_extraction as mx
    from src.config import settings
    session, fake = _db()
    for r in rows:
        session.add(r)
    session.add(ConversationMessage(user_id=user_id, role="user", content="I love it because of X",
                                    thread_id=thread_id, created_at=datetime.utcnow()))
    session.commit()
    prompts = []

    async def fake_run(uid, prompt, media_category=None, quiet_s=0.0):
        prompts.append(prompt)
        return True

    saved = (mx.get_db_session, mx._run_memory_extraction, app_state.get_state,
             app_state.set_state, settings.PRINCIPLES_ENABLED)
    mx.get_db_session = fake
    mx._run_memory_extraction = fake_run
    real_state().clear()                    # the real app_state table, empty
    settings.PRINCIPLES_ENABLED = False
    try:
        asyncio.run(mx.extract_memories_from_thread(user_id, thread_id))
    finally:
        (mx.get_db_session, mx._run_memory_extraction, app_state.get_state,
         app_state.set_state, settings.PRINCIPLES_ENABLED) = saved
    assert len(prompts) == 1
    return prompts[0]


def test_extraction_never_reads_another_users_message_or_proposal():
    theirs = ProactiveMessage(id=7, user_id=2, trigger_type="binge_episode",
                              message="SECRET of user two", read=False)
    p = _run_extract("proactive_message:7", [theirs])
    assert "SECRET of user two" not in p

    mine = ProactiveMessage(id=7, user_id=1, trigger_type="binge_episode",
                            message="Your own opener", read=False)
    assert "Your own opener" in _run_extract("proactive_message:7", [mine])

    dp = DeletionProposal(id=9, user_id=2, media_id="m", title="Their Private Film",
                          service="radarr", category="movie")
    assert "Their Private Film" not in _run_extract("deletion_proposal:9", [dp])


# ── 7. extraction: malformed items, partial writes, flush category ──────────

class _Resp:
    status_code = 200

    def __init__(self, content):
        self._c = content

    def json(self):
        return {"message": {"content": self._c}}


class _Client:
    content = "[]"

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, *a, **k):
        return _Resp(_Client.content)


def _extract_with(llm_items, write):
    import src.services.episodic_memory as em
    saved = (em.httpx.AsyncClient, em.write_memory, em.resolve_memory_conflicts)
    _Client.content = json.dumps(llm_items)
    em.httpx.AsyncClient = _Client
    em.write_memory = write

    async def no_conflicts(**k):
        return None
    em.resolve_memory_conflicts = no_conflicts
    try:
        return asyncio.run(em._run_memory_extraction(1, "prompt", media_category="music"))
    finally:
        em.httpx.AsyncClient, em.write_memory, em.resolve_memory_conflicts = saved


def test_a_malformed_item_is_skipped_not_fatal():
    written = []

    async def write(**k):
        written.append(k["content"])
        return len(written)

    ok = _extract_with(["just a string", {"content": "The user loves slow-burn sci-fi.",
                                          "type": "preference", "title": ""}], write)
    assert ok is True, "a junk item failed the window, so the next flush rewrites the rest"
    assert written == ["The user loves slow-burn sci-fi."]


def test_a_failure_after_a_write_consumes_the_window():
    written = []

    async def write(**k):
        if written:
            raise RuntimeError("db locked")
        written.append(k["content"])
        return 1

    ok = _extract_with([{"content": "The user values practical effects.", "title": ""},
                        {"content": "The user dislikes laugh tracks in sitcoms.", "title": ""}], write)
    assert ok is True, "a retry would store the first memory a second time"
    assert written == ["The user values practical effects."]

    async def always_fails(**k):
        raise RuntimeError("db locked")
    assert _extract_with([{"content": "The user values practical effects.", "title": ""}],
                         always_fails) is False, "nothing stored — the window is retried"


def test_flush_keeps_the_scheduled_media_category():
    import src.services.memory_extraction as mx
    seen = []

    async def fake_extract(uid, tid, media_category=None):
        seen.append((uid, tid, media_category))

    async def scenario():
        mx.schedule_thread_extraction(1, "general", media_category="music")
        await mx.flush_thread_extraction(1, "general")
        mx.schedule_thread_extraction(1, "t2", media_category="anime")
        await mx.flush_all_pending_extractions()

    orig = mx.extract_memories_from_thread
    mx.extract_memories_from_thread = fake_extract
    try:
        asyncio.run(scenario())
    finally:
        mx.extract_memories_from_thread = orig
    assert seen == [(1, "general", "music"), (1, "t2", "anime")], seen
    assert not mx._pending_thread_categories


# ── 8. an empty library index is cached too ─────────────────────────────────

def test_an_empty_library_index_is_not_rebuilt_every_turn():
    import src.cache.metadata_cache as mcmod
    import src.services.chat_entity as chat_entity
    builds = []

    class FakeCache:
        def __init__(self):
            builds.append(1)

        def get_cache(self, key):
            return None

        def close(self):
            pass

    orig = mcmod.MetadataCache
    mcmod.MetadataCache = FakeCache
    chat_entity._LIB_TITLE_INDEX.update(ts=0.0, items=[])
    try:
        for _ in range(5):
            assert chat_entity._library_title_index() == []
        assert len(builds) == 1, f"rebuilt {len(builds)}x for five chat turns"
        chat_entity._LIB_TITLE_INDEX["ts"] -= chat_entity._LIB_TITLE_EMPTY_TTL_S + 1
        chat_entity._library_title_index()
        assert len(builds) == 2, "an empty index is retried after its short TTL"
    finally:
        mcmod.MetadataCache = orig
        chat_entity._LIB_TITLE_INDEX.update(ts=0.0, items=[])


# ── 9. the chat stream: heartbeat, one-commit turns, the guard to the end ───
#
# The real _send_message_guarded → generate() pipeline, with every outside
# dependency stubbed: a MockTransport plays Ollama's NDJSON, the GPU gate
# and the context sources (taste, RAG, memories) are no-ops, and the turn
# lands in a shared in-memory SQLite.

_UID = 515151


@contextmanager
def _stream_rig(lines=(), first_delay=0.0, delay=0.0, status=200, connect_error=False,
                heartbeat=None, think_tags=None, queue_forever=False, header_delay=0.0,
                fail_first=None, fail_mid=None):
    import httpx
    import src.database.connection as conn
    import src.routers.chat as chat
    import src.services.chat_background as chat_background
    import src.services.chat_title_choice as chat_title_choice
    import src.services.curator_principles as curator_principles
    import src.services.shoko_meta as shoko_meta
    import src.services.tonight as tonight
    import src.services.chat_title_detect as ctd
    import src.services.episodic_memory as em
    from src.services import rate_limit as rl
    from src.services import token_count as tc

    engine = memory_engine()
    Base.metadata.create_all(engine)
    with_users(engine, 1, 2, _UID)
    Session = sessionmaker(bind=engine)
    events = []

    @contextmanager
    def db_session():
        s = Session()
        try:
            yield s
            s.commit()
        finally:
            s.close()

    async def none(*a, **k):
        return ""

    async def empty(*a, **k):
        return []

    async def curator_start(owner="", **k):
        events.append("curator_start")
        if queue_forever:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                events.append("curator_start cancelled")
                raise
        return lp.lane()        # the lane the turn holds

    async def health(model, url=None):
        return {}

    async def body():
        for i, line in enumerate(lines):
            await asyncio.sleep(first_delay if i == 0 else delay)
            if i == 1 and fail_mid is not None:
                raise fail_mid
            yield (json.dumps(line) + "\n").encode()

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            async for chunk in body():
                yield chunk

    async def handler(request):
        sent = json.loads(request.content)
        events.append(("request", str(request.url), sent.get("options", {}).get("num_ctx")))
        events.append(("system", next((m.get("content") for m in sent.get("messages") or []
                                       if m.get("role") == "system"), "")))
        events.append(("messages", sent.get("messages") or []))
        events.append(("sent", sent))
        if fail_first is not None and sum(1 for e in events if e[0] == "request") == 1:
            fail_first(request)
        # Ollama sends its headers with the first token: a load or a long
        # prompt eval happens before the response even starts.
        await asyncio.sleep(header_delay)
        if connect_error:
            raise httpx.ConnectError("refused", request=request)
        if status != 200:
            return httpx.Response(status, json={"error": "model not found"})
        return httpx.Response(200, stream=Body())

    real_persist = chat._persist_turn

    def persist(*a, **k):
        events.append(("persist", rl.CHAT_IN_FLIGHT.busy(_UID)))
        return real_persist(*a, **k)

    real_client = httpx.AsyncClient
    patches = [
        (conn, "get_db_session", db_session),
        *((module, "get_db_session", db_session)      # bound when they are imported
          for module in (shoko_meta, curator_principles, tonight)),
        (chat_background, "get_user_taste_context", none),
        (chat_background, "_get_rag_context", none),
        (app_help, "help_for", lambda *a: _empty_str()),   # retrieval, like the RAG above
        (chat_title_choice, "_match_library_title", lambda m: None),
        (ctd, "_match_library_title", lambda m: None),
        (chat, "_persist_turn", persist),
        (chat, "_schedule_post_turn", lambda *a: events.append("post_turn")),
        (em, "retrieve_memories", empty),
        (tc, "counter", lambda *a: none()),     # the estimate: no /api/show in the stream's request log
        (lp, "curator_start", curator_start),
        (lp, "curator_done", lambda **k: events.append("curator_done")),
        (lp, "curator_busy", lambda: False),
        (lp, "check_curator_vram_health", health),
        (httpx, "AsyncClient",
         lambda **kw: real_client(transport=httpx.MockTransport(handler))),
    ]
    if heartbeat is not None:
        patches.append((chat, "_HEARTBEAT_S", heartbeat))
    if think_tags is not None:
        patches.append((chat.settings, "LLM_THINK_TAGS", think_tags))
    saved = [(obj, name, getattr(obj, name)) for obj, name, _ in patches]
    for obj, name, value in patches:
        setattr(obj, name, value)

    async def start(text="hi", admin=False, ctx=None, thread="general"):
        from src.schemas.chat import ChatMessage
        rl.CHAT_IN_FLIGHT.leave(_UID)
        rl.CHAT_IN_FLIGHT.enter_or_409(_UID)
        user = types.SimpleNamespace(id=_UID, is_admin=admin)
        return await chat._send_message_guarded(
            ChatMessage(message=text, discuss_context=ctx), user, rl, thread)

    def rows():
        s = Session()
        try:
            return [(m.role, m.content) for m in
                    s.query(ConversationMessage).order_by(ConversationMessage.id)]
        finally:
            s.close()

    try:
        yield types.SimpleNamespace(start=start, rows=rows, events=events,
                                    busy=lambda: rl.CHAT_IN_FLIGHT.busy(_UID))
    finally:
        for obj, name, value in saved:
            setattr(obj, name, value)
        rl.CHAT_IN_FLIGHT.leave(_UID)


def _frames(rig, text="hi", admin=False):
    async def run():
        resp = await rig.start(text, admin=admin)
        return resp, [f async for f in resp.body_iterator]
    return asyncio.run(run())


def _tokens(frames):
    return "".join(json.loads(f[6:]).get("token", "") for f in frames if f.startswith("data: "))


_OK = [{"message": {"content": "Hello"}}, {"message": {"content": " there"}}, {"done": True}]


def _live_frames(rig, resident, busy=False, dev=False):
    """A turn run with a live progress channel, as send_message runs it:
    the frames that went out, decoded."""
    import src.routers.chat as chat
    from src.services import llm_priority as lp
    from src.services import turn_progress
    preloads = []

    async def loaded(url=None):
        rig.events.append(("resident", url))
        return resident

    async def preload(*a):
        preloads.append(a[1])
    saved = lp.loaded_models, chat._preload_curator, lp.curator_busy, lp.gate_owner
    lp.loaded_models, chat._preload_curator = loaded, preload
    lp.curator_busy = lambda *a: busy
    lp.gate_owner = lambda *a: "enrichment: summaries"
    try:
        async def run():
            tp = turn_progress.TurnProgress(say=lambda k, **v: k, dev=dev)
            tok = turn_progress.current.set(tp)
            try:
                resp = await rig.start("look again", admin=True)
            finally:
                turn_progress.current.reset(tok)
            return [f async for f in resp.body_iterator]
        raw = asyncio.run(run())
    finally:
        lp.loaded_models, chat._preload_curator, lp.curator_busy, lp.gate_owner = saved
    return [json.loads(f[6:]) for f in raw if f.startswith("data: ")], preloads


def test_a_cold_model_loads_as_its_own_step_then_read_and_write():
    with _stream_rig(_OK) as rig:
        frames, preloads = _live_frames(rig, resident=[])
    steps = [(f["step"], f["state"]) for f in frames if "step" in f]
    assert steps == [("load", "run"), ("load", "done"), ("read", "run"), ("write", "run")], steps
    assert preloads, "the model was loaded before the read"
    assert not any("dev" in f for f in frames), "no machine-room numbers without the dev switch"
    assert not any(f.get("status") == "chat.status.thinking" for f in frames)


def test_a_resident_model_goes_straight_to_reading():
    from src.config import settings
    name = settings.CURATOR_MODEL or settings.BASE_CURATOR_MODEL
    with _stream_rig(_OK) as rig:
        frames, preloads = _live_frames(rig, resident=[{"name": name}])
    steps = [(f["step"], f["state"]) for f in frames if "step" in f]
    assert steps[0] == ("read", "run") and not preloads, steps


def test_a_queued_turn_names_the_holder_and_the_dev_switch_adds_numbers():
    with _stream_rig(_OK) as rig:
        frames, _ = _live_frames(rig, resident=None, busy=True, dev=True)
    q = [f for f in frames if f.get("step") == "queue"]
    assert q and q[0]["state"] == "wait" and q[-1]["state"] == "done", q
    read = next(f for f in frames if f.get("step") == "read")
    assert read["dev"]["prompt_tokens"] > 0, read


def test_a_finished_turn_is_one_commit_and_the_guard_is_held_through_it():
    with _stream_rig(_OK) as rig:
        resp, frames = _frames(rig)
        assert frames[0] == 'data: {"thread": "general"}\n\n', "the thread is named first"
        assert frames[-1] == 'data: {"done": true}\n\n'
        assert _tokens(frames) == "Hello there"
        assert rig.rows() == [("user", "hi"), ("assistant", "Hello there")]
        # The GPU slot goes back as soon as Ollama is done; the in-flight
        # guard only after the writer thread has the turn.
        assert rig.events.index("curator_done") < rig.events.index(("persist", True)), rig.events
        assert rig.events[-1] == "post_turn"
        assert not rig.busy(), "the guard outlived the stream"
        assert resp.headers.get("x-accel-buffering") == "no"
        assert resp.headers.get("cache-control") == "no-cache"


def test_a_finished_turn_logs_where_its_time_went():
    # services/chat_timing: one line per turn with the preparation phases,
    # Ollama's own numbers and how much of the prompt starts like the last
    # turn's in the thread (what the prompt cache can keep).
    import logging
    from src.services import chat_timing as ct
    ct._LAST_PROMPT.clear()
    seen: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            msg = record.getMessage()
            if msg.startswith("[chat] timing:"):
                seen.append(msg)

    log = logging.getLogger("src.routers.chat")
    h, old_level = Grab(), log.level
    log.addHandler(h)
    log.setLevel(logging.INFO)
    done = {"done": True, "prompt_eval_count": 1200, "prompt_eval_duration": 6e8,
            "load_duration": 0, "eval_count": 2, "eval_duration": 1e8}
    try:
        with _stream_rig(_OK[:-1] + [done]) as rig:
            _frames(rig, "first question")
            _frames(rig, "second question")
    finally:
        log.removeHandler(h)
        log.setLevel(old_level)
    assert len(seen) == 2, seen
    assert "prep " in seen[0] and "queue " in seen[0], seen[0]
    assert "1200 new tokens" in seen[0] and "wrote 2 tokens at 20.0 t/s" in seen[0], seen[0]
    assert "first turn seen in this thread" in seen[0], seen[0]
    # The second turn carries the first as history: the system prompt and the
    # first question start the same, the difference is past them.
    assert "same as the last turn, first difference in msg" in seen[1], seen[1]
    assert "(system)" not in seen[1], f"an unchanged system prompt read as changed: {seen[1]}"


def test_an_ollama_error_is_shown_but_never_persisted():
    with _stream_rig(status=404) as rig:
        _, frames = _frames(rig)
        assert "could not start this reply" in _tokens(frames)
        assert frames[-1] == 'data: {"done": true}\n\n'
        assert rig.rows() == [], "an error line poisons the next turn's context"
        assert "post_turn" not in rig.events, "memory extraction must not see an error"
        assert "curator_done" in rig.events and not rig.busy()

    with _stream_rig(connect_error=True) as rig:
        _, frames = _frames(rig)
        # A member reads plain words; the Ollama address is the owner's to read.
        assert "cannot be reached right now" in _tokens(frames)
        assert "Ollama" not in _tokens(frames)
        assert rig.rows() == [] and "post_turn" not in rig.events and not rig.busy()

    with _stream_rig(connect_error=True) as rig:
        _, frames = _frames(rig, admin=True)
        assert "Ollama not reachable" in _tokens(frames)
        assert rig.rows() == [] and "post_turn" not in rig.events and not rig.busy()


def test_a_reply_that_did_not_finish_is_never_persisted():
    # A runner crash mid-reply is one {"error"} line in
    # a 200 stream; a cut at num_predict ends with done_reason "length"; a
    # torn connection ends without "done". None of them is a whole answer.
    cases = {
        "an error line": [{"message": {"content": "Half a"}}, {"error": "llama runner process has terminated"}],
        "a length cut": [{"message": {"content": "Half a"}}, {"done": True, "done_reason": "length"}],
        "no done": [{"message": {"content": "Half a"}}],
    }
    for name, lines in cases.items():
        with _stream_rig(lines) as rig:
            _, frames = _frames(rig)
            assert "could not finish this reply" in _tokens(frames), name
            assert frames[-1] == 'data: {"done": true}\n\n', name
            assert rig.rows() == [], f"{name}: half a reply was kept as a turn"
            assert "post_turn" not in rig.events, name
            assert "curator_done" in rig.events and not rig.busy(), name
    with _stream_rig(_OK[:-1] + [{"done": True, "done_reason": "stop"}]) as rig:
        _frames(rig)
        assert rig.rows() == [("user", "hi"), ("assistant", "Hello there")]


def test_tonight_candidates_ride_only_the_evening_question_the_ui_starts():
    # The candidates help the open "what tonight?", but with the bare list a
    # targeted ask ("a film like X", "ein Film wie Y") answered with the same
    # stored pick every time. So only a turn the UI starts as the evening
    # question (discuss_context kind "tonight": the chips, the Tonight card)
    # carries them; a typed message does not, and no filter reads its text.
    import src.services.tonight as tonight
    from src.routers.chat import _thread_id_for
    from src.schemas.chat import DiscussContext
    real = tonight.tonight_block
    tonight.tonight_block = lambda uid, domain=None, now=None: "[TONIGHT CANDIDATES] TONIGHT-X"
    sent = {}
    try:
        for name, text, ctx in (("typed", "what should I watch tonight?", None),
                                ("targeted", "a film like Film AQ", None),
                                ("evening", "What should I watch tonight?", DiscussContext(kind="tonight")),
                                ("deletion", "and this one?", DiscussContext(kind="deletion_proposal",
                                                                             proposal_id=999_999))):
            with _stream_rig(_OK) as rig:
                asyncio.run(_drain(rig.start(text, ctx=ctx)))
                sent[name] = [e[1] for e in rig.events if isinstance(e, tuple) and e[0] == "system"]
    finally:
        tonight.tonight_block = real
    assert sent["evening"] and "TONIGHT-X" in sent["evening"][0], "the evening question carries the candidates"
    for name in ("typed", "targeted", "deletion"):
        assert sent[name] and "TONIGHT-X" not in sent[name][0], f"a {name} turn does not"
    assert _thread_id_for(DiscussContext(kind="tonight")) == "general", "it is free chat: the general thread"
    assert sent["evening"][0].replace("[TONIGHT CANDIDATES] TONIGHT-X", "") == \
        sent["typed"][0], "otherwise the same prompt as free chat: no discussion block, no banner context"


def test_a_reply_ends_with_actions_for_its_library_titles():
    # A reply's bold library titles get a row of
    # one-tap actions - a frame after the reply's last token, before done.
    import src.services.server_links as sl
    import src.services.title_actions as ta
    real = (ta.for_reply, sl.attach_links)
    ta.for_reply = lambda uid, reply, index: [{"title": "Hello", "category": "movie", "key": "1234",
                                              "protected": False}]

    async def links(items, key_field="key"):
        for it in items:
            it["link"] = "https://app.plex.tv/x"
    sl.attach_links = links
    try:
        with _stream_rig(_OK) as rig:
            frames = asyncio.run(_drain(rig.start("what should I watch?")))
        ta.for_reply = lambda uid, reply, index: []
        with _stream_rig(_OK) as rig:
            plain = asyncio.run(_drain(rig.start("hi")))
    finally:
        ta.for_reply, sl.attach_links = real
    rows = [json.loads(f[6:]) for f in frames if f.startswith("data: ") and '"titles"' in f]
    assert rows == [{"titles": [{"title": "Hello", "category": "movie", "protected": False,
                                 "link": "https://app.plex.tv/x"}]}], rows
    assert frames.index(next(f for f in frames if '"titles"' in f)) < frames.index('data: {"done": true}\n\n')
    assert not any('"titles"' in f for f in plain), "no library titles, no frame"


async def _drain(start):
    resp = await start
    return [f async for f in resp.body_iterator]


def test_a_failed_write_warns_and_still_finishes_the_turn():
    import src.routers.chat as chat
    with _stream_rig(_OK) as rig:
        # Only the turn's write fails: the pre-stream reads open sessions of
        # their own too, so a get_db_session that always raises would fail
        # the turn before it streams.
        def locked(*a, **k):
            raise RuntimeError("database is locked")

        chat._persist_turn = locked           # restored by the rig
        _, frames = _frames(rig)
        assert _tokens(frames) == "Hello there", "the streamed reply stays intact"
        assert any("could not be saved" in f for f in frames)
        assert frames[-1] == 'data: {"done": true}\n\n', "no done frame read as a dropped connection"
        assert "post_turn" not in rig.events and not rig.busy()


def test_a_cold_load_keeps_the_stream_alive():
    # Minutes of model load / prompt eval before the first line: comment
    # frames must keep flowing or the client watchdog (45 s) and nginx (60 s)
    # cut a healthy turn.
    with _stream_rig(_OK, first_delay=0.35, heartbeat=0.05) as rig:
        _, frames = _frames(rig)
        first_token = next(i for i, f in enumerate(frames) if '"token"' in f)
        assert ": keepalive\n\n" in frames[:first_token], frames
        assert _tokens(frames) == "Hello there"


def test_waiting_for_ollamas_headers_keeps_the_stream_alive():
    # Ollama answers with headers only once the first token is ready. The
    # heartbeat ran inside the response only, so a long prompt eval was
    # silent and the client's watchdog dropped the reply.
    with _stream_rig(_OK, header_delay=0.35, heartbeat=0.05) as rig:
        _, frames = _frames(rig)
        first_token = next(i for i, f in enumerate(frames) if '"token"' in f)
        assert frames[:first_token].count(": keepalive\n\n") >= 3, frames
        assert _tokens(frames) == "Hello there"


def test_a_finished_challenge_stamps_its_proposal_and_nothing_else_does():
    import src.routers.chat as chat
    from src.schemas.chat import DiscussContext
    from src.services import scan_verdict as sv
    stamps = []
    saved = chat._mark_scanned, chat._build_discuss_context_block
    chat._mark_scanned = lambda uid, pid: stamps.append((uid, pid))
    block = {"text": sv.result_block("KEEP", ["IMDb: 8.0/10 (9,000 votes)"], [])}

    async def _discuss(ctx, user_id):
        return block["text"], "Film F", "movie"
    chat._build_discuss_context_block = _discuss

    def turn(rig, **kw):
        async def run():
            resp = await rig.start("look again", admin=True,
                                   ctx=DiscussContext(kind="deletion_proposal", proposal_id=77, **kw))
            return [f async for f in resp.body_iterator]
        return asyncio.run(run())
    try:
        with _stream_rig(_OK) as rig:
            turn(rig, reevaluate=True)
            turn(rig)
        with _stream_rig(_OK, status=500) as rig:
            turn(rig, reevaluate=True)
        block["text"] = sv.failed_block("the model did not answer in time")
        with _stream_rig(_OK) as rig:
            turn(rig, reevaluate=True)     # the check did not run: no stamp
    finally:
        chat._mark_scanned, chat._build_discuss_context_block = saved
    assert stamps == [(_UID, 77)], stamps


def test_a_disconnect_while_ollama_has_not_answered_releases_everything():
    with _stream_rig(_OK, header_delay=5.0, heartbeat=0.05) as rig:
        _cancel_after(rig, lambda f: f == ": keepalive\n\n")
        assert "curator_done" in rig.events, "the curator slot stayed held"
        assert rig.rows() == [] and not rig.busy()


def test_a_long_wait_is_said_out_loud_each_interval():
    import src.routers.chat as chat
    saved = chat._STILL_WAITING_S
    chat._STILL_WAITING_S = 0.1
    try:
        with _stream_rig(_OK, header_delay=0.35, heartbeat=0.05) as rig:
            _, frames = _frames(rig)
    finally:
        chat._STILL_WAITING_S = saved
    first_token = next(i for i, f in enumerate(frames) if '"token"' in f)
    waits = [f for f in frames[:first_token] if "Still waiting for the model" in f]
    assert 2 <= len(waits) <= 4, frames
    assert _tokens(frames) == "Hello there"


def test_a_silent_ollama_ends_the_turn_with_its_own_line():
    import httpx

    def silent(request):
        raise httpx.ReadTimeout("no bytes", request=request)
    for admin, words in ((True, "sent no answer for 10 minutes"),
                         (False, "cannot be reached right now")):
        with _stream_rig(_OK, fail_first=silent) as rig:
            _, frames = _frames(rig, admin=admin)
            assert any(words in f for f in frames), (admin, frames)
            assert not any("could not finish" in f for f in frames), frames
            assert rig.rows() == [], "a turn without an answer is not saved"
            assert "curator_done" in rig.events and not rig.busy()


def _two_hosts():
    """The PC (large, 16k) answers the chat role until the test says it left."""
    import src.routers.chat as chat
    import src.services.chat_request as chat_request
    from src.services.ollama_hosts import OllamaHost
    pc = OllamaHost(url="http://pc:11434", profile="large", num_ctx=16384, gpu={"num_gpu": 99})
    nas = OllamaHost(url="http://nas:30068", profile="small", num_ctx=8192, gpu={})
    current = [pc]
    saved = [(module, module.host_for) for module in (chat, chat_request)]
    for module, _ in saved:
        module.host_for = lambda role: current[0]

    def restore():
        for module, real in saved:
            module.host_for = real
    return pc, nas, current, restore


def test_the_pc_leaving_before_the_first_word_retries_on_the_main_host():
    from src.services.pc_guard import PcLost
    pc, nas, current, restore = _two_hosts()

    def leave(request):
        current[0] = nas                      # the routing now answers the NAS
        raise PcLost("the gaming PC stopped taking work", request=request)
    try:
        with _stream_rig(_OK, fail_first=leave) as rig:
            _, frames = _frames(rig)
            reqs = [e for e in rig.events if isinstance(e, tuple) and e[0] == "request"]
            assert [r[1] for r in reqs] == ["http://pc:11434/api/chat", "http://nas:30068/api/chat"], reqs
            assert reqs[1][2] == 8192, "the retry carries the NAS's window"
            assert any("answering on this server" in f for f in frames), frames
            assert _tokens(frames) == "Hello there"
            assert rig.rows()[-1] == ("assistant", "Hello there"), "the retried reply is saved"
    finally:
        restore()


def test_the_pc_leaving_mid_reply_ends_the_turn_unsaved():
    from src.services.pc_guard import PcLost
    pc, nas, current, restore = _two_hosts()
    try:
        with _stream_rig(_OK, fail_mid=PcLost("gone")) as rig:
            _, frames = _frames(rig)
            reqs = [e for e in rig.events if isinstance(e, tuple) and e[0] == "request"]
            assert len(reqs) == 1, "no retry once words went out"
            assert any("went away in the middle of this reply" in f for f in frames), frames
            assert rig.rows() == [], "half a reply is never saved"
            assert frames[-1] == 'data: {"done": true}\n\n'
    finally:
        restore()


def test_a_think_block_keeps_the_stream_alive():
    # Lines keep arriving (so the read never times out) but the think filter
    # swallows them all: the heartbeat has to count what the CLIENT got.
    think = ([{"message": {"content": "<think>"}}]
             + [{"message": {"content": "hmm "}} for _ in range(12)]
             + [{"message": {"content": "</think>Answer"}}, {"done": True}])
    with _stream_rig(think, delay=0.03, heartbeat=0.1, think_tags=True) as rig:
        _, frames = _frames(rig)
        first_token = next(i for i, f in enumerate(frames) if '"token"' in f)
        assert ": keepalive\n\n" in frames[:first_token], frames
        assert _tokens(frames).strip() == "Answer"


def _cancel_after(rig, predicate):
    """Consume the stream in a task, cancel it once ``predicate(frame)``
    holds — what Starlette does when the client goes away."""
    async def run():
        resp = await rig.start()
        seen = asyncio.Event()

        async def consume():
            async for f in resp.body_iterator:
                if predicate(f):
                    seen.set()

        task = asyncio.create_task(consume())
        await asyncio.wait_for(seen.wait(), 5)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        for _ in range(3):
            await asyncio.sleep(0)          # let the cancelled acquire unwind
    asyncio.run(run())


def test_a_disconnect_mid_reply_persists_nothing_and_releases_everything():
    lines = [{"message": {"content": "Hel"}}] + [{"message": {"content": "lo"}}] * 50 + [{"done": True}]
    with _stream_rig(lines, delay=0.02) as rig:
        _cancel_after(rig, lambda f: '"token"' in f)
        assert rig.rows() == [], "half a reply (or its lone user turn) was kept"
        assert "curator_done" in rig.events and "post_turn" not in rig.events
        assert not rig.busy()


def test_a_disconnect_while_queued_releases_slot_and_guard():
    with _stream_rig(_OK, heartbeat=0.05, queue_forever=True) as rig:
        _cancel_after(rig, lambda f: f == ": keepalive\n\n")
        assert "curator_start cancelled" in rig.events, "the queued acquire was left waiting"
        assert "curator_done" not in rig.events, "released a slot it never held"
        assert rig.rows() == [] and not rig.busy()


def test_one_failing_post_turn_step_does_not_skip_the_others():
    import src.routers.chat as chat
    import src.services.bg_tasks as bg
    import src.services.episodic_memory as em
    names = []

    def track(coro, name=None):
        coro.close()
        names.append(name)

    def boom(*a, **k):
        raise RuntimeError("extraction scheduler down")

    orig = bg.track_task, em.schedule_thread_extraction
    bg.track_task, em.schedule_thread_extraction = track, boom
    try:
        chat._schedule_post_turn(_UID, "general", "keep it", "ok", None)
    finally:
        bg.track_task, em.schedule_thread_extraction = orig
    assert names == ["check_protection_intent_bg", "check_verification_response"], names


def _cascade_for(text, artist, *, detected=None):
    """The domains a turn tries for ``text`` when the household has ``artist``."""
    import src.routers.chat as chat
    import src.services.chat_context as chat_context
    import src.services.chat_entity as ce
    import src.services.chat_title_choice as choice
    seen = []

    async def cascade(title, year, domains):
        seen.append((title, list(domains)))
        return None, None

    async def detect(q):
        return detected, None, False

    saved = (chat_context._enrich_with_cascade, choice._detect_media_in_query, choice.music_artist_in,
             ce.is_music_artist)
    chat_context._enrich_with_cascade, choice._detect_media_in_query = cascade, detect
    choice.music_artist_in = lambda m: artist if artist and artist in m else None
    ce.is_music_artist = lambda t: bool(artist) and t.lower() == artist.lower()
    chat._clear_thread_active_titles(_UID)      # each case is a fresh thread
    try:
        with _stream_rig(_OK) as rig:
            _frames(rig, text)
    finally:
        (chat_context._enrich_with_cascade, choice._detect_media_in_query, choice.music_artist_in,
         ce.is_music_artist) = saved
    return seen


def test_a_household_artist_is_looked_up_as_music_first():
    seen = _cascade_for("Mit wem hat Gruppe QX zusammengearbeitet?", "Gruppe QX")
    assert seen and seen[0][0] == "Gruppe QX" and seen[0][1][0] == "music", seen


def test_the_extracted_name_is_kept_when_it_names_another_title():
    seen = _cascade_for("Did Gruppe QX score Film QZ?", "Gruppe QX", detected="Film QZ")
    assert seen and seen[0][0] == "Film QZ" and seen[0][1][0] == "movie", seen


def test_a_one_word_artist_is_left_to_the_model():
    seen = _cascade_for("What is in the Window view?", "Window")
    assert not seen, seen
    seen = _cascade_for("Did Window ever tour?", "Window", detected="Window")
    assert seen and seen[0][1][0] == "music", seen


def test_a_one_word_artist_next_to_a_music_word_needs_no_model():
    seen = _cascade_for("Who has Window worked with?", "Window")
    assert seen and seen[0] == ("Window", ["music", "movie", "show", "anime"]), seen
    seen = _cascade_for("Hat Window je einen Musikpreis gewonnen?", "Window")
    assert seen and seen[0][0] == "Window", seen


def test_without_a_household_artist_the_order_stays():
    seen = _cascade_for("Mit wem hat Gruppe QX zusammengearbeitet?", None, detected="Gruppe QX")
    assert seen and seen[0][1][0] == "movie", seen

if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"  FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{'all passed' if not fails else f'{fails} failed'}")
    sys.exit(1 if fails else 0)
