"""The "you bailed on ..." question comes soon, but never about a running play.

A play in progress is stored as an unfinished row, so the question came up
while the episode was still running, and stayed after it was finished.

- never while the server still lists the play, paused or not;
- right after something else was watched, else half a day later;
- not after three days, not about a rewatch;
- also in the middle of a series, saying how far the member got;
- a waiting question goes once the title is picked up again;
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
from src.database.models import (  # noqa: E402
    EpisodicMemory, ProactiveMessage, SessionPoll, User, WatchHistoryEntry as W)

NOW = datetime.utcnow().replace(microsecond=0)
MIN = 60_000


def play(title, hours, pct, *, ep=None, kind="anime"):
    series = kind != "movie"
    return W(user_id=1, plex_user_id="p1", plex_item_id=f"{title}-{ep}", media_type=kind,
             title=f"Part {ep}" if series else title, series_title=title if series else None,
             season=1 if series else None, episode=ep, completed=pct == 100,
             duration_ms=100 * MIN, view_offset_ms=pct * MIN, viewed_at=NOW - timedelta(hours=hours))


def setup(*plays, polls=((0.05, []),), questions=()):
    """Only these plays and server reads (hours ago, item keys)."""
    with conn.get_db_session() as db:
        for model in (W, SessionPoll, ProactiveMessage):
            db.query(model).delete()
        db.add_all(plays)
        db.add_all([SessionPoll(polled_at=NOW - timedelta(hours=h), items=json.dumps([[k, 1, True] for k in keys]))
                    for h, keys in polls])
        db.add_all(questions)
        db.commit()


def asked():
    with conn.get_db_session() as db:
        return {q["title"]: q for q in vs._dropped_questions(db, 1, NOW)}


def question(mid, title, kind="anime"):
    return ProactiveMessage(
        id=mid, user_id=1, trigger_type="verification", read=False, message=f"You bailed on {title}?",
        created_at=NOW - timedelta(minutes=100 - mid), expires_at=NOW + timedelta(days=3),
        trigger_data=json.dumps({"type": "dropped", "title": title, "trigger": {
            "kind": "dropped", "title": title, "pct": 12, "media_type": kind}}))


with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="p1", plex_username="u1", is_admin=True, is_active=True))
    db.commit()

print("when it is asked")
setup(play("Series A", 1, 12, ep=1), play("Film B", 0.5, 100, kind="movie"), polls=[(0.05, ["Series A-1"])])
check("not while the server lists the play, even with something else watched", not asked())
setup(play("Series A", 1, 12, ep=1), play("Film B", 0.5, 100, kind="movie"))
check("right after something else was watched", list(asked()) == ["Series A"])
setup(play("Series A", 1, 12, ep=1))
check("not yet when nothing followed", not asked())
setup(play("Series A", 1, 12, ep=1), play("Artist C", 0.5, 100, ep=1, kind="music"))
check("...music does not count as something else", not asked())
setup(play("Series A", 13, 12, ep=1))
check("half a day later it is", list(asked()) == ["Series A"])
setup(play("Series A", 73, 12, ep=1))
check("after three days no more", not asked())
setup(play("Series A", 1, 12, ep=1), play("Film B", 0.5, 100, kind="movie"), polls=[])
check("without server reads it waits a few hours", not asked())
setup(play("Series A", 5, 12, ep=1), play("Film B", 4, 100, kind="movie"), polls=[])
check("...and then comes", list(asked()) == ["Series A"])

print("what counts as dropped")
setup(play("Series A", 14, 12, ep=1), play("Series A", 13, 100, ep=2))
check("not a series that went on", not asked())
setup(play("Film B", 13, 55, kind="movie"))
check("not a film watched past 40 %", not asked())
setup(play("Film B", 500, 100, kind="movie"), play("Film B", 13, 10, kind="movie"))
check("not a rewatch", not asked())
setup(play("Film B", 13, 10, kind="movie"))
q = asked()["Film B"]
check("a film left early is, in the known words", q["question"].startswith("You bailed on 'Film B' at 10%"), q)
setup(play("Series A", 40, 100, ep=1), play("Series A", 38, 100, ep=2), play("Series A", 13, 22, ep=3))
q = asked()["Series A"]
check("a series left after two episodes says so",
      "after 2 finished episodes" in q["question"] and "22%" in q["question"], q["question"])
check("...to the model as well", "2 finished episodes" in vs._format_pattern_hint(q["trigger"]))

print("the half-hourly run")


async def _none(*a, **k):
    return None

def _offline(**k):
    raise vs.httpx.ConnectError("no model here")


import src.services.llm_priority as lp  # noqa: E402
real = (vs.write_memory, vs.ollama_client, lp.make_room_for_summarizer)
vs.write_memory, vs.ollama_client, lp.make_room_for_summarizer = _none, _offline, _none
try:
    out = asyncio.run(vs.start_verification_session(1, only="dropped"))
finally:
    vs.write_memory, vs.ollama_client, lp.make_room_for_summarizer = real
with conn.get_db_session() as db:
    m = db.query(ProactiveMessage).one()
    check("stores the question until three days after the play",
          out == q["question"] and m.expires_at == NOW - timedelta(hours=13) + timedelta(days=3), (out, m.expires_at))

print("a waiting question")
setup(play("Series A", 14, 12, ep=1), play("Series A", 1, 100, ep=1), play("Series D", 13, 12, ep=1),
      questions=[question(1, "Series A"), question(2, "Series D"),
                 ProactiveMessage(id=3, user_id=1, trigger_type="verification", read=False, message="Broken?",
                                  created_at=NOW, expires_at=NOW + timedelta(days=7), trigger_data="not json")])
with conn.get_db_session() as db:
    db.add(question(4, "Series E"))
    db.add(play("Series E", 90, 12, ep=1))
    db.add_all([EpisodicMemory(user_id=1, memory_type="verification_asked", content=f"Asked about: {t}",
                               metadata_json=json.dumps({"title": t, "question_type": kind}))
                for t, kind in (("Series A", "dropped"), ("Series A", "binge"), ("Series D", "dropped"),
                                ("Series E", "dropped"))])
    db.commit()
out = asyncio.run(pm.get_unread_messages(1))
check("goes once the title was picked up, the next one shows",
      out["message"] and out["message"]["id"] == 2 and out["total"] == 2, out)
with conn.get_db_session() as db:
    left = {m.id: m.read for m in db.query(ProactiveMessage)}
    known = {(m["title"], m["question_type"]) for m in
             (json.loads(r.metadata_json) for r in db.query(EpisodicMemory))}
check("...so does one from more than three days ago, the others stay",
      left == {1: True, 2: False, 3: False, 4: True}, left)
check("the picked up title may be asked about again, an ignored one not",
      known == {("Series A", "binge"), ("Series D", "dropped"), ("Series E", "dropped")}, known)

print("the chat behind it")


def ctx(mid):
    return SimpleNamespace(kind="proactive_message", type=None, action=None, category=None, proposal_id=None,
                           message_id=mid, title=None, reevaluate=False)


block, title, domain = asyncio.run(cd._build_discuss_context_block(ctx(1), 1))
check("it is about the title", (title, domain) == ("Series A", "anime"), (title, domain))
check("...says what the history says now", "1 episode finished, the last played S1E1 (finished)" in block, block)
check("...and that this beats the message", "your message is out of date" in block)
block, _t, _d = asyncio.run(cd._build_discuss_context_block(ctx(2), 1))
check("a true one keeps its percentage", "nothing finished, the last played S1E1 (stopped at 12%)" in block, block)

check.done()
