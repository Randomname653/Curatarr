"""A memory superseded by a contradicting one takes its keep reasons with it.

    python tests/test_keep_aspects_superseded.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import json

conn = app_db()

import src.services.episodic_memory as em  # noqa: E402
import src.services.keep_aspects as ka  # noqa: E402
from src.database.models import EpisodicMemory, KeepAspect, User  # noqa: E402

with conn.get_db_session() as db:
    if not db.get(User, 1):
        db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
        db.commit()


def memory(content, importance=0.6, meta=None):
    with conn.get_db_session() as db:
        m = EpisodicMemory(user_id=1, memory_type="explicit_statement", content=content,
                           media_category="movie", importance=importance,
                           metadata_json=json.dumps(meta or {"title": ""}))
        db.add(m)
        db.commit()
        return m.id


def aspect(source_id, value, kind="franchise", source_kind="memory"):
    with conn.get_db_session() as db:
        db.add(KeepAspect(user_id=1, source_kind=source_kind, source_id=source_id, kind=kind,
                          value=value, scope="general", polarity="keep"))
        db.commit()


def reasons():
    return {a["value"] for a in ka.consolidated(1)}


OLD = memory("The user loves Series ZQ.", importance=0.6)
NEW = memory("The user is done with Series ZQ.", importance=0.6)
OTHER = memory("The user values Person EW.")
DEBATE = OLD     # same numeric id, another source kind: must stay untouched
aspect(OLD, "Series ZQ")
aspect(OTHER, "Person EW", kind="person")
aspect(DEBATE, "Film HC", kind="title", source_kind="debate")
check("before: all three reasons count", reasons() == {"Series ZQ", "Person EW", "Film HC"})

em._apply_conflict_verdict(1, NEW, OLD, "CONTRADICTION")
check("a superseded memory's reason no longer counts",
      "Series ZQ" not in reasons())
check("another memory's reason and a debate with the same id stay",
      reasons() == {"Person EW", "Film HC"})
with conn.get_db_session() as db:
    row = db.query(KeepAspect).filter_by(source_kind="memory", source_id=OLD).one()
    check("the row is kept, marked superseded with a time",
          row.status == "superseded" and row.invalid_at is not None)

# memories superseded before this fix: the night job's sweep retires their reasons
OLDER = memory("The user loved Series YP.", meta={"title": "", "superseded_by": NEW})
aspect(OLDER, "Series YP")
check("a reason of an already-superseded memory still counts", "Series YP" in reasons())
ka.retire_superseded()
check("the sweep retires it", "Series YP" not in reasons() and "Person EW" in reasons())
ka.retire_superseded()
check("...and running it again changes nothing", reasons() == {"Person EW", "Film HC"})

check.done()
