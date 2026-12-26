"""The keep check of a deletion talk waits for a quiet moment only while the
talk goes on: leaving it, or opening the Deletions list, runs it at once.

    python tests/test_keep_checks.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

app_db()

import asyncio  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import src.routers.chat as chat  # noqa: E402
import src.routers.recommendations as recs  # noqa: E402
import src.services.episodic_memory as em  # noqa: E402
import src.services.llm_lane as llm_lane  # noqa: E402
import src.services.llm_priority as lp  # noqa: E402
import src.services.protection_intent as pi  # noqa: E402
from src.database.connection import SessionLocal  # noqa: E402
from src.services import keep_checks  # noqa: E402

ran = []
resident = [True]


async def _resident(url=None):
    return resident[0]


async def _call(owner, call, *, quiet_s=0.0, skip=None, **kw):
    await lp.wait_quiet(quiet_s, skip=skip)
    ran.append("curator")
    return {"message": {"content": "NO_ACTION"}}


async def _room(quiet_s=45.0):
    await lp.wait_quiet(quiet_s)
    ran.append("summariser")
    raise RuntimeError("far enough")


async def _flush(user_id, thread_id):
    return True


lp.curator_resident, lp.background_curator_call, lp.make_room_for_summarizer = _resident, _call, _room
lp.seconds_since_interactive = lambda: 0.0          # the user has only just written
em.flush_thread_extraction = _flush
llm_lane.curator_available = lambda: (False, "GPU held")   # a message ends in the busy notice
settings_kw = dict(anchor_title="Film A", anchor_category="movie")


def talk(leave, message="please keep it", thread="deletion_proposal:7"):
    """One keep check; ``leave`` runs while it waits. (ran before, ran after, listed while waiting)."""
    async def go():
        ran.clear()
        task = asyncio.create_task(pi.detect_and_handle_protection(
            1, message, "Fine.", thread_id=thread, **settings_kw))
        await asyncio.sleep(0.3)
        before, listed = list(ran), keep_checks.pending(1)
        got = await leave()
        for _ in range(12):
            if ran:
                break
            await asyncio.sleep(0.05)
        after = list(ran)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return before, after, listed, got
    return asyncio.run(go())


async def _stay():
    return None


async def _exit():
    return await chat.flush_memories(SimpleNamespace(thread_id="deletion_proposal:7"),
                                     user=SimpleNamespace(id=1))


async def _other_exit():
    return await chat.flush_memories(SimpleNamespace(thread_id="deletion_proposal:8"),
                                     user=SimpleNamespace(id=1))


def _switch_to(thread):
    """Another conversation opened in the chat: its history is loaded, on a pool thread."""
    async def go():
        def load():
            with SessionLocal() as db:
                return chat.get_chat_history(thread_id=thread, user=SimpleNamespace(id=1), db=db)
        return await asyncio.to_thread(load)
    return go


async def _write_in_general():
    """After "+ New" no history is loaded; the next message is the sign."""
    await chat.send_message(SimpleNamespace(content="hello", discuss_context=None),
                            user=SimpleNamespace(id=1))


async def _open_list():
    return await recs.get_deletion_proposals(category=None, refresh=False, recent_only=False,
                                             recent_days=7, user=SimpleNamespace(id=1))


before, after, listed, _ = talk(_stay)
check("while the talk goes on the check waits", before == [] and after == [])
check("...and its proposal is listed as being checked", listed == [7])
check("leaving the discussion runs it at once", talk(_exit)[1] == ["curator"])
check("leaving another discussion does not", talk(_other_exit)[1] == [])
check("switching straight to another conversation runs it at once",
      talk(_switch_to("deletion_proposal:8"))[1] == ["curator"])
check("reloading the same discussion does not", talk(_switch_to("deletion_proposal:7"))[1] == [])
check("writing in another conversation runs it at once", talk(_write_in_general)[1] == ["curator"])
before, after, _, page = talk(_open_list)
check("opening the Deletions list runs it at once", before == [] and after == ["curator"])
check("...and the answer names the proposal being checked", page["keep_checks"] == [7])
resident[0] = False
check("the same without a curator in memory", talk(_exit)[1] == ["summariser"])
resident[0] = True
check("a message without a keep in it marks no card", talk(_stay, "the ending was odd")[2] == [])
check("nothing stays listed afterwards", keep_checks.pending(1) == [])
check("another user's checks are not listed", talk(_stay)[2] == [7] and keep_checks.pending(2) == [])

check.done()
