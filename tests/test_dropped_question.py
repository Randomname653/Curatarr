"""The "you bailed on ..." question is asked only about something really left.

A play in progress is stored as an unfinished row, so the question came up
while the episode was still running, and stayed after it was finished.

- asked only when nothing of the title was finished, no play got to 40 %
  and it has been quiet for two weeks;
- a waiting question goes once the member picks the title up again;
- the chat behind it knows the title and what the play history says now.

Every title here is invented.

    python tests/test_dropped_question.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

conn = app_db()

import src.services.chat_discuss as cd  # noqa: E402
import src.services.proactive_messages as pm  # noqa: E402
import src.services.verification_session as vs  # noqa: E402
from src.database.models import ProactiveMessage, User, WatchHistoryEntry as W  # noqa: E402

NOW = datetime.utcnow()
MIN = 60_000


def play(title, days, pct, *, ep=None, kind="anime", done=False):
    series = kind != "movie"
    return W(user_id=1, plex_user_id="p1", plex_item_id=f"{title}-{ep}-{days}", media_type=kind,
             title=f"Part {ep}" if series else title, series_title=title if series else None,
             season=1 if series else None, episode=ep, completed=done,
             duration_ms=100 * MIN, view_offset_ms=pct * MIN, viewed_at=NOW - timedelta(days=days))


def question(mid, title, kind="anime", pct=12):
    return ProactiveMessage(
        id=mid, user_id=1, trigger_type="verification", read=False, message=f"You bailed on {title}?",
        created_at=NOW - timedelta(minutes=100 - mid), expires_at=NOW + timedelta(days=7),
        trigger_data=json.dumps({"type": "dropped", "title": title, "trigger": {
            "kind": "dropped", "title": title, "pct": pct, "media_type": kind}}))


with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="u1", is_admin=True, is_active=True))
    db.flush()
    db.add_all([
        play("Series Running", 0, 12, ep=1),
        play("Series Left", 20, 12, ep=1),
        play("Series Midway", 21, 100, ep=1, done=True), play("Series Midway", 20, 22, ep=2),
        play("Series Resumed", 20, 12, ep=1), play("Series Resumed", 0, 100, ep=1, done=True),
        play("Film Left", 20, 15, kind="movie"),
        play("Film Half", 20, 15, kind="movie"), play("Film Half", 19, 60, kind="movie"),
        play("Film Long Ago", 200, 15, kind="movie"),
    ])
    db.commit()

print("which titles are asked about")
asked = {q["title"]: q["trigger"]["pct"] for q in vs._verification_questions(1) if q["type"] == "dropped"}
check("an episode that is still running is not", "Series Running" not in asked)
check("one started and left for weeks is", asked.get("Series Left") == 12, asked)
check("a series with a finished episode is not", "Series Midway" not in asked)
check("one finished later is not", "Series Resumed" not in asked)
check("a film left early is, one watched to the half is not",
      asked.get("Film Left") == 15 and "Film Half" not in asked)
check("one from half a year ago is not", "Film Long Ago" not in asked)

print("a waiting question")
with conn.get_db_session() as db:
    db.add_all([question(1, "Series Resumed"), question(2, "Series Left")])
    db.add(ProactiveMessage(id=3, user_id=1, trigger_type="verification", read=False, message="Broken?",
                            created_at=NOW, expires_at=NOW + timedelta(days=7), trigger_data="not json"))
    db.commit()
out = asyncio.run(pm.get_unread_messages(1))
check("goes once the title was picked up, the next one shows",
      out["message"] and out["message"]["id"] == 2 and out["total"] == 2, out)
with conn.get_db_session() as db:
    left = {m.id: m.read for m in db.query(ProactiveMessage)}
check("...only that one is retired", left == {1: True, 2: False, 3: False}, left)

print("the chat behind it")


def ctx(mid):
    return SimpleNamespace(kind="proactive_message", type=None, action=None, category=None, proposal_id=None,
                           message_id=mid, title=None, reevaluate=False)


block, title, domain = asyncio.run(cd._build_discuss_context_block(ctx(1), 1))
check("it is about the title", (title, domain) == ("Series Resumed", "anime"), (title, domain))
check("...says what the history says now", "1 episode finished, the last played S1E1 (finished)" in block, block)
check("...and that this beats the message", "your message is out of date" in block)
block, _t, _d = asyncio.run(cd._build_discuss_context_block(ctx(2), 1))
check("a true one keeps its percentage", "nothing finished, the last played S1E1 (stopped at 12%)" in block, block)

check.done()
