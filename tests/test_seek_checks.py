"""A film Plex counted after a jump to its end is no viewing.

Plex writes a history event once a play passes about 90 %, so a transcode
check that skips to the end reads as a whole film. The session watcher's
reads say how long it really ran. These checks pin the verdict (only with
full coverage, only film-length items, paused reads not counted), the
stored reads, the sync's flagging, and that a check never finishes an
earlier unfinished viewing.

In-memory SQLite, invented items only.

    python tests/test_seek_checks.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace

from sqlalchemy.orm import sessionmaker

import src.services.seek_checks as sc
from src.database.models import Base, SessionPoll
from _checks import memory_engine

engine = memory_engine()
Base.metadata.create_all(engine)
Session = sessionmaker(bind=engine, autoflush=False)


@contextmanager
def fake_db_session():
    db = Session()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


sc.get_db_session = fake_db_session
BASE = 300
FILM = 120 * 60_000
END = datetime(2026, 11, 20, 22, 0)


def polls(start, end, step_s=BASE, playing=None):
    """Reads every ``step_s`` from start to end; ``playing(at)`` -> items."""
    out, at = [], start
    while at <= end:
        out.append((at, playing(at) if playing else []))
        at += timedelta(seconds=step_s)
    return out


def film_between(a, b, key="700", paused=False):
    return lambda at: [[key, 1000, paused]] if a <= at <= b else []


watched = polls(END - timedelta(hours=3), END + timedelta(minutes=30),
                playing=film_between(END - timedelta(minutes=115), END))
checked = polls(END - timedelta(hours=3), END + timedelta(minutes=30),
                playing=film_between(END - timedelta(minutes=4), END))
v = sc.verdict
check("a film seen playing for its whole run is a viewing", v(watched, "700", END, FILM, BASE) == "viewing")
check("a film seen for a few minutes before Plex counted it is a check",
      v(checked, "700", END, FILM, BASE) == "check")
check("a jump nobody's read even saw is a check too",
      v(polls(END - timedelta(hours=3), END + timedelta(minutes=30)), "700", END, FILM, BASE) == "check")
paused = polls(END - timedelta(hours=3), END + timedelta(minutes=30),
               playing=film_between(END - timedelta(minutes=115), END, paused=True))
check("reads of a paused film count for nothing", v(paused, "700", END, FILM, BASE) == "check")
check("another item playing is no witness for this one",
      v(polls(END - timedelta(hours=3), END + timedelta(minutes=30),
              playing=film_between(END - timedelta(minutes=115), END, key="701")), "700", END, FILM, BASE)
      == "check")
quiet_then_busy = (polls(END - timedelta(hours=3), END - timedelta(minutes=100), step_s=BASE * 3,
                         playing=film_between(END - timedelta(minutes=115), END))
                   + polls(END - timedelta(minutes=95), END + timedelta(minutes=30),
                           playing=film_between(END - timedelta(minutes=115), END)))
check("the watcher's quiet pace before the film started still covers it",
      v(quiet_then_busy, "700", END, FILM, BASE) == "viewing")

gap = [p for p in checked if not (END - timedelta(minutes=80) < p[0] < END - timedelta(minutes=50))]
check("a gap in the reads (app down, read failed) judges nothing", v(gap, "700", END, FILM, BASE) is None)
late = [p for p in checked if p[0] >= END - timedelta(minutes=60)]
check("reads that start after the film would have begun judge nothing", v(late, "700", END, FILM, BASE) is None)
early = [p for p in checked if p[0] <= END - timedelta(minutes=30)]
check("reads that stop before Plex counted it judge nothing", v(early, "700", END, FILM, BASE) is None)
check("an episode-length item is never judged", v(checked, "700", END, 24 * 60_000, BASE) is None)
check("the watcher off (poll 0) judges nothing", v(checked, "700", END, FILM, 0) is None)

# ── the reads are stored and pruned ─────────────────────────────────────────
live = [SimpleNamespace(item_key="700", position_ms=5_400_000, paused=False),
        SimpleNamespace(item_key="9", position_ms=0, paused=True)]
sc.record(END - timedelta(days=20), [])
sc.record(END, live)
with Session() as db:
    kept = db.query(SessionPoll).all()
check("a read is stored with key, position and pause; reads older than two weeks go",
      len(kept) == 1 and json.loads(kept[0].items) == [["700", 5_400_000, False], ["9", 0, True]])
check("load returns the reads of a window", [at for at, _ in sc.load(END - timedelta(hours=1), END)] == [END])

# ── the sync's pass ─────────────────────────────────────────────────────────
def entry(key, end, dur=FILM, cat="movie", **kw):
    return {"ratingKey": key, "viewedAt": int((end - datetime(1970, 1, 1)).total_seconds()),
            "duration": dur, "_category": cat, **kw}


ents = [entry("700", END), entry("701", END), entry("702", END, cat="show", dur=FILM),
        entry("703", END, _in_progress=True), entry("704", END, dur=30 * 60_000)]
both = polls(END - timedelta(hours=3), END + timedelta(minutes=30),
             playing=lambda at: ([["701", 1, False]] if at >= END - timedelta(minutes=115) else [])
             + ([["700", 1, False]] if at >= END - timedelta(minutes=3) else []))
n = sc.mark_seek_checks(ents, both, BASE)
check("the checked film is flagged as a mark and a check", n == 1 and ents[0].get("_marked")
      and ents[0].get("_seek_check"))
check("the watched film, an episode, a play in progress and a short item are left alone",
      not any(e.get("_marked") for e in ents[1:]))
since, until = sc.window(ents)
check("the window reaches two runs back from the earliest film",
      since <= END - timedelta(minutes=240) and until >= END)
check("no film among the entries needs no reads", sc.window([entry("9", END, cat="music")]) is None)

# ── the session watcher keeps every read ────────────────────────────────────
import src.services.plex_sessions as ps  # noqa: E402

stored: list = []


class FakeAdapter:
    async def live_sessions(self):
        return [SimpleNamespace(session_key="41", item_key="700", position_ms=1, paused=False)]


async def _read():
    saved = sc.record
    sc.record = lambda now, sessions: stored.append(len(sessions))
    try:
        return await ps.read_sessions(FakeAdapter())
    finally:
        sc.record = saved

got = asyncio.run(_read())
check("a session read is stored and still answers the watch loop", got == {("41", "700")} and stored == [1])

check.done()
