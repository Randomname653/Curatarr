"""One deletion comment is one memory, however many titles it covers
(services/comment_memories).

* a bulk delete's titles join one memory; other words, another category, a
  later day or a delete without words of the owner's stay apart,
* copies stored before that are merged once: titles kept, copies retired
  with their reasons, nothing deleted,
* a changed mind about one title takes that title off the list, no more,
* a genre named for several titles counts, one named for a single title
  does not.

    python tests/test_comment_memories.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from datetime import timedelta

conn = app_db()

import src.services.comment_memories as cm  # noqa: E402
import src.services.episodic_memory as em  # noqa: E402
import src.services.keep_aspects as ka  # noqa: E402
import src.services.protection_intent as pi  # noqa: E402
from src.database.models import EpisodicMemory, KeepAspect, User  # noqa: E402
from src.routers.chat import _filter_memories_for_topic  # noqa: E402
from src.services.clock import utc_now  # noqa: E402

with conn.get_db_session() as db:
    if not db.get(User, 1):
        db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
        db.commit()

embedded = []


async def _embed(text, kind="document"):
    embedded.append(text)
    return [1.0, 0.0]


async def _nothing(*_a, **_k):
    return None


em._embed = _embed
em.resolve_memory_conflicts = em.update_taste_profile_from_memory = _nothing


def memories(live=True):
    with conn.get_db_session() as db:
        rows = db.query(EpisodicMemory).order_by(EpisodicMemory.id).all()
        return [(m.id, m.content, json.loads(m.metadata_json), m.importance) for m in rows
                if not (live and em._is_superseded(m.metadata_json))]


def clear():
    with conn.get_db_session() as db:
        db.query(KeepAspect).delete()
        db.query(EpisodicMemory).delete()
        db.commit()


def delete(title, comment, cat="movie"):
    asyncio.run(pi.analyze_deletion_comment(1, title, f"Deleted: {comment}", cat))


# ── writing ─────────────────────────────────────────────────────────────────
for t in "ABCDE":
    delete(f"Film {t}", "stale formulas")
delete("Film E", "stale formulas")
rows = memories()
check("five titles, one comment: one memory, embedded once", len(rows) == 1 and len(embedded) == 1, rows)
check("it lists every title once", rows[0][2].get("titles") == [f"Film {t}" for t in "ABCDE"], rows[0][2])
check("its sentence names three and counts the rest", rows[0][1] ==
      "The user agreed to delete 'Film A', 'Film B', 'Film C' and 2 more titles. Reason: stale formulas", rows[0][1])
delete("Film F", "too long")
delete("Series G", "stale formulas", "show")
check("other words or another category: their own memory", len(memories()) == 3)
with conn.get_db_session() as db:
    db.query(EpisodicMemory).update({"created_at": utc_now() - timedelta(days=2)})
    db.commit()
delete("Film H", "stale formulas")
check("said again days later: a statement of its own", len(memories()) == 4)
asyncio.run(pi.analyze_deletion_comment(1, "Film I", "Deleted after in-chat discussion", "movie"))
asyncio.run(pi.analyze_deletion_comment(1, "Film J", "Deleted after in-chat discussion", "movie"))
check("a delete without words stays one memory per title", len(memories()) == 6)


# ── what is stored already ──────────────────────────────────────────────────
def stored(title, reason, minutes=0, importance=0.5):
    with conn.get_db_session() as db:
        m = EpisodicMemory(user_id=1, memory_type="feedback", media_category="movie", importance=importance,
                           content=f"The user agreed to delete '{title}'. Reason: {reason}",
                           metadata_json=json.dumps({"title": title, "source": "deletion_comment"}),
                           created_at=utc_now() - timedelta(days=9) + timedelta(minutes=minutes))
        db.add(m)
        db.commit()
        return m.id


def aspect(mid, value, kind="theme", subject=None):
    with conn.get_db_session() as db:
        db.add(KeepAspect(user_id=1, source_kind="memory", source_id=mid, kind=kind, value=value,
                          scope="general", polarity="drop", category="movie", subject_title=subject))
        db.commit()


clear()
a, b, c = (stored(f"Film {t}", "stale formulas", n, 0.5 + n / 10) for n, t in enumerate("ABC"))
late = stored("Film D", "stale formulas", 600)
single = stored("Film S", "a western")
for mid, v in ((a, "stale formulas"), (b, "very stale formulas"), (c, "stale formulas")):
    aspect(mid, v)
aspect(a, "biography", "genre")
aspect(single, "western", "genre")
check("before: one opinion, two reasons", sum(x["kind"] == "theme" for x in ka.consolidated(1, "movie")) == 2)
done = cm.merge_repeated()
ka.retire_superseded()
live = {m[0]: m for m in memories()}
check("three copies become the first one", done == {"comments": 1, "copies": 2} and set(live) == {a, late, single}, done)
check("...with every title and the highest importance",
      live[a][2]["titles"] == ["Film A", "Film B", "Film C"] and live[a][3] == 0.7, live[a])
gone = [m for m in memories(live=False) if m[0] in (b, c)]
check("the copies are kept, with their text and where they went",
      len(gone) == 2 and all(m[2]["superseded_by"] == a and "stale formulas" in m[1] for m in gone))
themes = [x["value"] for x in ka.consolidated(1, "movie") if x["kind"] == "theme"]
check("one opinion, one reason", themes == ["stale formulas"], themes)
check("a second run finds nothing", cm.merge_repeated() == {"comments": 0, "copies": 0})
genres = [x["value"] for x in ka.usable(ka.consolidated(1, "movie"), "movie") if x["kind"] == "genre"]
check("a genre named for several titles counts, for one title it does not", genres == ["biography"], genres)

# ── a changed mind about one title ──────────────────────────────────────────
targets = [i for i, _ in em._conflict_targets(1, 0, "Film B")]
check("the comment is found by any of its titles", targets == [a], targets)
with conn.get_db_session() as db:
    m = EpisodicMemory(user_id=1, memory_type="explicit_statement", importance=1.0, media_category="movie",
                       content="The user decided to keep 'Film B'.", metadata_json='{"title": "Film B"}')
    db.add(m)
    db.commit()
    new = m.id
em._apply_conflict_verdict(1, new, a, "CONTRADICTION", "Film B")
live = {m[0]: m for m in memories()}
check("only that title leaves the list, the comment and its reason stay",
      live[a][2]["titles"] == ["Film A", "Film C"]
      and "stale formulas" in {x["value"] for x in ka.consolidated(1, "movie")}, live.get(a))
em._apply_conflict_verdict(1, a, late, "REAFFIRMATION", "Film C")
live = {m[0]: m for m in memories()}
check("a restated title never deletes the comment for the others", live[a][2].get("title") == "Film A", live.get(a))

mem = [{"metadata": {"titles": ["Film A", "Film B"]}}, {"metadata": {"title": "Film Q"}}, {"metadata": {}}]
check("a chat about one title keeps the comments that name it",
      _filter_memories_for_topic(mem, "Film B") == [mem[0], mem[2]])

check.done()
