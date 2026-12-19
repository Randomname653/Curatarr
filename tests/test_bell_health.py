"""The bell and Settings > Health keep their items apart.

The bell had grown to hold outages, refused keys, updates, the weekly
"orphaned Plex sections" line and the curator's chat starters in one list, so
a quiet question sat under a list of outages. Now every system
item has a ``place``: "health" (something to fix or update, Settings > Health,
counted on the Settings bubble) or "bell" (a question answered right there,
counted on the bell badge). The orphan check writes app_state instead of a
chat message, and the curator's messages are read by the chat landing's card,
which leaves out the one the follow-up card already shows. Data is invented.

    python tests/test_bell_health.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores
from _checks import with_users

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

connection = app_db()
with_users(connection.engine, 1, 2)

from src.database.models import ProactiveMessage  # noqa: E402
from src.services import notifications as nf  # noqa: E402
from src.services import proactive_messages as pm  # noqa: E402
from src.services.app_state import get_state, set_state  # noqa: E402

ADMIN = SimpleNamespace(id=1, is_admin=True)


def with_providers(items):
    saved = list(nf.PROVIDERS)
    nf.PROVIDERS[:] = [(lambda: [dict(i) for i in items], True)]
    try:
        return nf.system_notifications(ADMIN)
    finally:
        nf.PROVIDERS[:] = saved


# ── places and the two counts ────────────────────────────────────────────────
print("places")
out = with_providers([
    {"id": "a", "kind": "key_refused", "severity": "warn", "title": "t", "text": "x", "action": None},
    {"id": "b", "kind": "ollama_down", "severity": "danger", "title": "t", "text": "x", "action": None},
    {"id": "c", "kind": "model_update", "severity": "info", "title": "t", "text": "x",
     "action": {"key": "model_updates", "label": "Test"}},
    {"id": "d", "kind": "game_question", "severity": "warn", "title": "t", "text": "x",
     "action": {"key": "game_yes", "label": "Yes"}},
    {"id": "e", "kind": "wrapup", "severity": "info", "title": "t", "text": "x", "action": None},
])
places = {i["id"]: i["place"] for i in out["items"]}
check("outages, refused keys and updates go to Health, questions stay in the bell",
      places == {"a": "health", "b": "health", "c": "health", "d": "bell", "e": "bell"}, places)
check("the Settings bubble counts every Health item, with or without a button",
      out["settings_action"] == 3)
check("the bell badge counts only its own questions that wait for an answer",
      out["needs_action"] == 1)
check("the answer keeps its three keys", set(out) == {"items", "needs_action", "settings_action"})
check("a danger in the bell lights its badge even without a button",
      with_providers([{"id": "f", "kind": "pitcher_switch", "severity": "danger", "title": "t",
                       "text": "x", "action": None}])["needs_action"] == 1)

# ── orphaned Plex sections: a Health item from app_state ─────────────────────
print("orphan sections")
set_state(nf.ORPHAN_STATE_KEY, "")
check("nothing stored: no item", nf._orphan_section_items() == [])
set_state(nf.ORPHAN_STATE_KEY, json.dumps([{"section_id": "7", "count": 40}, {"section_id": "9", "count": 2}]))
items = [nf.localise(i, "en") for i in nf._orphan_section_items()]
check("two unmapped libraries: one Health item naming both counts",
      len(items) == 1 and items[0]["kind"] == "orphan_sections" and items[0]["id"] == "orphan-sections:2:42"
      and items[0]["title"] == "Plays from 2 Plex libraries no longer mapped" and "42 plays" in items[0]["text"]
      and items[0]["action"] == {"key": "open_plex_libraries", "label": "Review"}, items)
de = nf.localise(nf._orphan_section_items()[0], "de")
check("...in German too, the plural from the dictionary",
      de["title"] == "Wiedergaben aus 2 Plex-Bibliotheken ohne Zuordnung" and de["action"]["label"] == "Prüfen", de)
check("...placed in Health", "orphan_sections" in nf.HEALTH_KINDS)
check("...an admin's: members never see it", (nf._orphan_section_items, True) in nf.PROVIDERS)
set_state(nf.ORPHAN_STATE_KEY, "{not json")
check("a broken stored value shows nothing instead of failing the list", nf._orphan_section_items() == [])

from src.services import orphan_repair  # noqa: E402
from src.services import scheduler  # noqa: E402

real_detect = orphan_repair.detect_orphaned_sections


def count_messages(kind):
    with connection.get_db_session() as db:
        return db.query(ProactiveMessage).filter_by(trigger_type=kind).count()


try:
    async def found():
        return [{"section_id": "7", "count": 40, "title": "ignored"}]
    orphan_repair.detect_orphaned_sections = found
    asyncio.run(scheduler.job_orphan_check())
    check("the weekly check stores what it found", json.loads(get_state(nf.ORPHAN_STATE_KEY))
          == [{"section_id": "7", "count": 40}])
    check("...and writes no chat message any more", count_messages("orphan_sections") == 0)

    async def none():
        return []
    orphan_repair.detect_orphaned_sections = none
    asyncio.run(scheduler.job_orphan_check())
    check("a check that finds none clears the item", get_state(nf.ORPHAN_STATE_KEY) == ""
          and nf._orphan_section_items() == [])
finally:
    orphan_repair.detect_orphaned_sections = real_detect

# ── the curator's messages: the landing card's read ──────────────────────────
print("curator card")
with connection.get_db_session() as db:
    old = ProactiveMessage(user_id=1, trigger_type="orphan_sections", message="old library line",
                           read=False, created_at=datetime(2026, 1, 1))
    first = ProactiveMessage(user_id=1, trigger_type="night_owl", message="first", read=False,
                             created_at=datetime(2026, 1, 2))
    second = ProactiveMessage(user_id=1, trigger_type="rewatch", message="second", read=False,
                              created_at=datetime(2026, 1, 3))
    db.add_all([old, first, second])
    db.commit()
    first_id = first.id

r = asyncio.run(pm.get_unread_messages(1))
check("an old orphan line from before Health is never shown",
      r["message"]["message"] == "first" and r["total"] == 2, r)
r = asyncio.run(pm.get_unread_messages(1, skip_id=first_id))
check("the landing leaves out the message the follow-up card already shows",
      r["message"]["message"] == "second" and r["total"] == 1, r)
check("...and another member's read sees none of them",
      asyncio.run(pm.get_unread_messages(2))["message"] is None)
with connection.get_db_session() as db:
    retired = db.query(ProactiveMessage).filter_by(trigger_type="orphan_sections").one().read
check("the old orphan line is retired on the read, not left in the queue", retired is True)

with connection.get_db_session() as db:
    db.add_all([ProactiveMessage(user_id=2, trigger_type="orphan_sections", message="old",
                                 read=False, created_at=datetime(2026, 1, 1)) for _ in range(12)])
    db.commit()
seen = {}
real_rr = pm.run_read


async def stop_after_load(fn, *a, **kw):
    seen["load"] = await asyncio.to_thread(fn)
    return None
pm.run_read = stop_after_load
try:
    asyncio.run(pm._generate_messages(2))
finally:
    pm.run_read = real_rr
check("old orphan lines do not fill the unread cache (generation still runs)",
      seen.get("load") is not None and seen["load"][0] == 0, seen)


def unread_seen_by_generator(uid):
    seen.clear()
    pm.run_read = stop_after_load
    try:
        asyncio.run(pm._generate_messages(uid))
    finally:
        pm.run_read = real_rr
    return seen["load"][0] if seen.get("load") else None


with connection.get_db_session() as db:
    db.add_all([ProactiveMessage(user_id=2, trigger_type="protection_intent", message="note",
                                 read=False, created_at=datetime(2026, 1, 2)) for _ in range(12)])
    db.add_all([ProactiveMessage(user_id=2, trigger_type="last_night", message="gone",
                                 read=False, created_at=datetime(2026, 1, 2),
                                 expires_at=datetime(2026, 1, 3)) for _ in range(12)])
    db.add_all([ProactiveMessage(user_id=2, trigger_type="rewatch", message="worn",
                                 read=False, created_at=datetime(2026, 1, 2),
                                 impressions=40) for _ in range(12)])
    db.add(ProactiveMessage(user_id=2, trigger_type="rewatch", message="live",
                            read=False, created_at=datetime(2026, 1, 2)))
    db.commit()
check("bell notes, expired and worn-out bubbles leave the cache open; a live message counts",
      unread_seen_by_generator(2) == 1, seen)

check.done()
