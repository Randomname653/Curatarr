"""Chat memory extraction and its post-chat curator calls on Activity cards,
run for real.

An extraction that reaches the model runs on a "memory" card named
``task.memx.name`` with one id per thread (``memx-<user>-<thread>``), so two
threads extract on two cards. A window without a preference cue skips the
model and creates no card, so idle catch-up ticks stay silent. The owner's
principle capture runs on ``princ-<thread>`` and a recommendation
follow-up's feedback on ``recfb-<thread>``, both named by their own spec.
The model runner, the principle capture and the feedback analyser are
faked; everything else runs on the app database.

    python tests/test_memory_cards.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json

conn = app_db()

import src.services.bg_tasks as bg  # noqa: E402
import src.services.curator_principles as cp  # noqa: E402
import src.services.memory_extraction as MOD  # noqa: E402
from src.database.models import ConversationMessage, ProactiveMessage, User  # noqa: E402
from src.services.i18n import spec  # noqa: E402
from src.services.task_monitor import TaskStatus, task_monitor  # noqa: E402

task_monitor.persist = False

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    db.add(User(id=2, plex_user_id="2", plex_username="member", is_admin=False))
    db.flush()
    followup = ProactiveMessage(
        user_id=1, trigger_type="recommendation_followup", message="How was Film A?",
        trigger_data=json.dumps({"title": "Film A", "category": "movie"}))
    db.add(followup)
    db.flush()
    followup_t = f"proactive_message:{followup.id}"
    for uid, tid, text in (
            (1, "cue-a", "I loved the ending because it was quiet"),
            (1, "cue-b", "The pacing was boring"),
            (2, "cue-a", "I liked the soundtrack"),
            (1, "no-cue", "what year is it from?"),
            (1, "deletion_proposal:77", "Keep it, I love that show"),
            (2, "deletion_proposal:78", "Keep it, I love that show"),
            (1, followup_t, "I loved it, the cast was great")):
        db.add(ConversationMessage(user_id=uid, role="user", thread_id=tid, content=text))

created = []
_create = task_monitor.create


def _rec_create(name, category, *a, **kw):
    card = _create(name, category, *a, **kw)
    created.append((kw.get("task_id"), name, category))
    return card


task_monitor.create = _rec_create

runs, captured, feedback, scheduled = [], [], [], []


async def _runner(uid, prompt, **k):
    runs.append(uid)
    return True


async def _capture(uid, tid, category=None):
    captured.append((uid, tid, category))
    return []


async def _feedback(uid, title, category, msgs):
    feedback.append((uid, title, category, list(msgs)))


def _track(coro, name=None):
    scheduled.append((name, coro))


saved = (MOD._run_memory_extraction, bg.track_task, cp.capture_principles_from_thread,
         MOD.analyze_recommendation_feedback, getattr(MOD.settings, "PRINCIPLES_ENABLED", False))
MOD._run_memory_extraction, bg.track_task = _runner, _track
cp.capture_principles_from_thread = _capture
MOD.analyze_recommendation_feedback = _feedback
MOD.settings.PRINCIPLES_ENABLED = True


def _extract(uid, tid):
    """One extraction, then the background work it scheduled.
    Returns (result, cards created, background names)."""
    created.clear()
    scheduled.clear()

    async def go():
        ok = await MOD.extract_memories_from_thread(uid, tid)
        for _, coro in scheduled:
            await coro
        return ok

    ok = asyncio.run(go())
    return ok, list(created), [n for n, _ in scheduled]


def _card(tid):
    return task_monitor._tasks.get(tid)


try:
    # ── the extraction card ──────────────────────────────────────────────────
    ok, cards, _ = _extract(1, "cue-a")
    check("an extraction that reaches the model runs on one memory card",
          ok is True and runs == [1]
          and cards == [("memx-1-cue-a", spec("task.memx.name"), "memory")], cards)
    memx = _card("memx-1-cue-a")
    check("...that ends done with the message count",
          memx.status == TaskStatus.DONE
          and memx.logs[-1].i18n == spec("task.memx.done", n=1), memx.logs[-1])

    _, cards_b, _ = _extract(1, "cue-b")
    _, cards_m, _ = _extract(2, "cue-a")
    check("each thread and each user gets its own card id",
          [c[0] for c in cards_b + cards_m] == ["memx-1-cue-b", "memx-2-cue-a"]
          and _card("memx-1-cue-a") is not _card("memx-1-cue-b"), cards_b + cards_m)

    runs.clear()
    ok, cards, _ = _extract(1, "cue-a")
    check("a thread with nothing past the cursor creates no card",
          ok is True and cards == [] and runs == [], cards)

    ok, cards, _ = _extract(1, "no-cue")
    check("a window without a preference cue skips the model and creates no card",
          ok is True and cards == [] and runs == [] and _card("memx-1-no-cue") is None, cards)

    # ── the principle capture ────────────────────────────────────────────────
    ok, cards, names = _extract(1, "deletion_proposal:77")
    check("an owner's deletion debate captures principles on a princ- card",
          ("princ-deletion_proposal:77", spec("task.mem.principles"), "memory") in cards
          and names == ["principle_capture:deletion_proposal:77"]
          and captured == [(1, "deletion_proposal:77", None)], (cards, names, captured))
    check("...that ends done", _card("princ-deletion_proposal:77").status == TaskStatus.DONE)

    captured.clear()
    _, cards, names = _extract(2, "deletion_proposal:78")
    check("a member's debate gets no principle card",
          not any(c[0].startswith("princ-") for c in cards) and names == []
          and captured == [], (cards, names))

    # ── the recommendation follow-up ─────────────────────────────────────────
    ok, cards, names = _extract(1, followup_t)
    check("a recommendation follow-up runs its feedback on a recfb- card",
          (f"recfb-{followup_t}", spec("task.mem.rec_feedback"), "memory") in cards
          and names == [f"rec_feedback:{followup_t}"], (cards, names))
    check("...with the follow-up's title, category and the user's messages",
          feedback == [(1, "Film A", "movie", ["I loved it, the cast was great"])], feedback)
    check("...and the card ends done", _card(f"recfb-{followup_t}").status == TaskStatus.DONE)
finally:
    (MOD._run_memory_extraction, bg.track_task, cp.capture_principles_from_thread,
     MOD.analyze_recommendation_feedback, MOD.settings.PRINCIPLES_ENABLED) = saved
    task_monitor.create = _create

check.done()
