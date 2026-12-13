"""Principle capture and recommendation-followup scheduling run even when
the lexical pre-gate skips the memory-extraction LLM call.

A conditional local ``from src.services.i18n import spec`` inside the
extraction ``else:`` branch previously shadowed the module-level ``spec``
and raised ``UnboundLocalError`` on ``deletion_proposal:*`` and
recommendation-followup threads that had no preference cue.

    python tests/test_principles_spec_no_cue.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime

conn = app_db()

from src.config import settings  # noqa: E402
from src.database.models import ConversationMessage, User  # noqa: E402
from src.services import bg_tasks, curator_principles, memory_extraction as mx  # noqa: E402

with conn.get_db_session() as db:
    u = User(
        plex_user_id="test-admin-1",
        plex_username="Admin Example",
        is_admin=True,
        is_active=True,
    )
    db.add(u)
    db.flush()
    uid = u.id
    db.add(ConversationMessage(
        user_id=uid,
        thread_id="deletion_proposal:42",
        role="user",
        content="Run a Level 2 thematic scan on this deletion.",
        created_at=datetime.utcnow(),
    ))

scheduled = []
captured = []


def fake_track_task(coro, *, name=None):
    scheduled.append((name, coro))


async def fake_capture(user_id, thread_id, media_category=None):
    captured.append((user_id, thread_id, media_category))


async def fake_carded(coro, title, task_id):
    return await coro


saved_enabled = settings.PRINCIPLES_ENABLED
saved_track = bg_tasks.track_task
saved_capture = curator_principles.capture_principles_from_thread
saved_carded = mx._carded

settings.PRINCIPLES_ENABLED = True
bg_tasks.track_task = fake_track_task
curator_principles.capture_principles_from_thread = fake_capture
mx._carded = fake_carded

try:
    ok = asyncio.run(mx.extract_memories_from_thread(uid, "deletion_proposal:42"))
    check("extract_memories_from_thread succeeds when lexical pre-gate skips LLM", ok is True)
    check("principle capture is scheduled without UnboundLocalError on spec",
          len(scheduled) == 1 and scheduled[0][0] == "principle_capture:deletion_proposal:42",
          [n for n, _ in scheduled])
    for _, coro in scheduled:
        asyncio.run(coro)
    check("scheduled principle capture coroutine runs cleanly",
          captured == [(uid, "deletion_proposal:42", None)], captured)
finally:
    settings.PRINCIPLES_ENABLED = saved_enabled
    bg_tasks.track_task = saved_track
    curator_principles.capture_principles_from_thread = saved_capture
    mx._carded = saved_carded

check.done()
