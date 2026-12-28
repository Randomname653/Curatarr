"""Memories of a deletion talk: the deletion is the user's last word, so a
"wants to keep" read from the talk afterwards is not stored. And a memory
that says "the show" names it.

    python tests/test_memory_after_deletion.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from datetime import timedelta

conn = app_db()

import src.services.episodic_memory as em  # noqa: E402
import src.services.llm_priority as lp  # noqa: E402
import src.services.memory_extraction as mx  # noqa: E402
from _checks import real_state  # noqa: E402
from src.database.models import ConversationMessage, DeletionProposal, User  # noqa: E402
from src.services.clock import utc_now  # noqa: E402

real_state()
TALK = utc_now() - timedelta(minutes=30)
with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    db.commit()

_next = iter(range(1, 100))
prompts, answers = [], []


class _Client:
    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None):
        prompts.append(json["messages"][0]["content"])
        answer = answers.pop()
        if callable(answer):
            answer = await asyncio.to_thread(answer)

        class R:
            status_code = 200

            @staticmethod
            def json():
                return {"message": {"content": answer}}
        return R


async def _now(quiet_s=0.0):
    return None


async def _nothing(**k):
    return None

mx.ollama_client, lp.make_room_for_summarizer, em.resolve_memory_conflicts = _Client, _now, _nothing


def stored(content, *, deleted=None, during=None, title="Film A"):
    """What is remembered of a talk about Film A. ``deleted``: minutes after
    its last message; ``during``: deleted while the model answers."""
    pid = next(_next)
    written = []

    async def write(**k):
        written.append(k["content"])
        return len(written)

    def _delete(at):
        with conn.get_db_session() as db:
            p = db.get(DeletionProposal, pid)
            p.status, p.resolved_at = "deleted", at
            db.commit()

    with conn.get_db_session() as db:
        db.add(DeletionProposal(id=pid, user_id=1, media_id=f"m{pid}", title="Film A", category="movie",
                                service="radarr", reason="Pitch", status="pending"))
        db.add(ConversationMessage(user_id=1, role="user", content="keep it, great costumes",
                                   thread_id=f"deletion_proposal:{pid}", created_at=TALK))
        db.commit()
    if deleted is not None:
        _delete(TALK + timedelta(minutes=deleted))
    facts = json.dumps([{"content": content, "type": "preference", "title": title}])

    def _answer():
        if during:
            _delete(utc_now())
        return facts
    answers.append(_answer)
    em.write_memory = write
    asyncio.run(mx.extract_memories_from_thread(1, f"deletion_proposal:{pid}", media_category="movie"))
    return written


KEEP = "The user wants to keep 'Film A' because of its great costumes."
check.table("a keep read from the talk", [
    ("the title is still there", {}, [KEEP]),
    ("deleted after the last message", {"deleted": 1}, []),
    ("deleted while the model was reading", {"during": True}, []),
    ("written after the deletion: the newer word counts", {"deleted": -5}, [KEEP]),
], lambda kw: stored(KEEP, **kw))

check.table("after a deletion, what else is remembered", [
    ("leaning to keep", "The user leans toward keeping 'Film A' as a classic.", False),
    ("should be kept", "The user believes 'Film A' should be kept.", False),
    ("not keeping", "The user does not want to keep 'Film A' due to its slow plot.", True),
    ("no need to keep", "The user feels no need to keep 'Film A'.", True),
    ("wants it deleted", "The user wants to delete 'Film A' because it is dull.", True),
    ("a taste, no decision", "The user values the costumes of 'Film A'.", True),
], lambda c: bool(stored(c, deleted=1)))

prompts.clear()
stored(KEEP, deleted=1)
check("the model is told how the talk ended", "deleted" in prompts[0].split("USER MESSAGES")[0].split("\n\n")[0])

check.table("a memory names its title", [
    ("the show", "The user believes the show should be deleted.", "The user believes the show should be deleted. (about 'Film A')"),
    ("already named", "The user finds the show 'Film A' dull.", "The user finds the show 'Film A' dull."),
    ("capital letter", "This movie bored the user.", "This movie bored the user. (about 'Film A')"),
    ("no vague word", "The user finds slow plots dull.", "The user finds slow plots dull."),
], lambda c: stored(c)[0])

check.done()
