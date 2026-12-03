"""The Wrap-Up's shelf (services/wrapup_shelf): every written story of a
named period kept, the fresh one announced in the bell until it was played
or put off. Fixed zone and moments; every title invented.

    python tests/test_wrapup_shelf.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

conn = app_db()

from src.database.models import User  # noqa: E402
from src.services import notifications, wrapup_shelf as ws, wrapup_store  # noqa: E402

BERLIN = ZoneInfo("Europe/Berlin")
DEC_2 = datetime(2026, 12, 2, 9, 0)            # UTC; the month card's and the year card's moment

with conn.get_db_session() as db:
    u = User(plex_user_id="sh-1", plex_username="Member", timezone="Europe/Berlin")
    other = User(plex_user_id="sh-2", plex_username="Other", timezone="Europe/Berlin")
    db.add_all([u, other])
    db.commit()
    UID, OTHER = u.id, other.id

check("nothing written: an empty shelf, nothing fresh",
      ws.archive(UID) == [] and ws.fresh(UID, now=DEC_2, zone=BERLIN, lang="en") == [])

story = {"version": 2, "slides": []}
for key in ("month:2026-10", "month:2026-11", "year:2026", "year:2025", "season:2026-fall",
            "week:2026-W45", "30d"):
    wrapup_store.save_story(UID, "all", key, "h", story, "llm")
wrapup_store.save_story(UID, "music", "month:2026-09", "h", story, "llm")   # one medium only
wrapup_store.save_facts(UID, "all", "month:2026-08", {"facts_hash": "x"})  # facts, no story
wrapup_store.save_story(OTHER, "all", "month:2026-07", "h", story, "llm")  # someone else's

keys = [r["key"] for r in ws.archive(UID)]
check("the shelf: the member's all-media stories of named periods, newest period first",
      keys == ["year:2026", "season:2026-fall", "month:2026-11", "week:2026-W45", "month:2026-10",
               "year:2025"], keys)
check("...each with its kind and when it was written",
      all(r["kind"] == r["key"].split(":")[0] and r["story_at"] for r in ws.archive(UID)))

fresh = ws.fresh(UID, now=DEC_2, zone=BERLIN, lang="en")
check("2 December: November and the year so far are fresh, the closed month first",
      [c["key"] for c in fresh] == ["month:2026-11", "year:2026"], fresh)

ws.mark_seen(UID, "month:2026-11")
check("played once, November is no longer fresh; the year still is",
      [c["key"] for c in ws.fresh(UID, now=DEC_2, zone=BERLIN, lang="en")] == ["year:2026"])
ws.mark_seen(UID, "month:2026-11")
check("...marking it twice keeps one entry", sorted(ws.seen(UID)) == ["month:2026-11"])
check("...and the shelf keeps it", "month:2026-11" in [r["key"] for r in ws.archive(UID)])
check("another member's seen list is their own", ws.seen(OTHER) == set())

try:
    ws.mark_seen(UID, "30d")
    rolling = "accepted"
except ValueError:
    rolling = "refused"
check("a rolling period is never news: marking it is refused", rolling == "refused")

# The bell asks with the real clock; pin it to 2 December so the suite does
# not depend on the day it runs.
_real_fresh = ws.fresh
ws.fresh = lambda uid, now=None, zone=None, lang=None: _real_fresh(uid, now=DEC_2, zone=BERLIN, lang=lang)
items = ws.bell_items(SimpleNamespace(id=UID))
check("the bell's item: what is ready, Play and Not now, the period as their argument",
      len(items) == 1 and items[0]["kind"] == "wrapup" and items[0]["id"] == "wrapup:year:2026"
      and items[0]["action"] == {"key": "wrapup_play", "label": "Play", "arg": "year:2026"}
      and items[0]["secondary"] == {"key": "wrapup_later", "label": "Not now", "arg": "year:2026"}
      and items[0]["title"] == "Your 2026 is ready", items)

member = SimpleNamespace(id=UID, is_admin=False)
sysn = notifications.system_notifications(member)
mine = [i for i in sysn["items"] if i["kind"] == "wrapup"]
check("every member gets their own in the bell, not only the admin",
      len(mine) == 1 and sysn["needs_action"] >= 1, sysn)
check("...and it does not light the Settings bubble (it is answered in the bell)",
      mine[0]["place"] == "bell"
      and sysn["settings_action"] == sum(1 for i in sysn["items"] if i["place"] == "health"))

ws.mark_seen(UID, "year:2026")
check("put off: gone from the bell for good",
      [i for i in notifications.system_notifications(member)["items"] if i["kind"] == "wrapup"] == [])

check.done()
