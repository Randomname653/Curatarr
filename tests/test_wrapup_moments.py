"""The Wrap-Up's moments on the chat landing (stages 3.3 / 3.4 of
docs/UX_RETENTION_DESIGN.md): "Your week" from Sunday 17:00 to the end of
Monday on the member's clock, deterministic, in their language, only for a
week that reached the Wrap-Up's threshold. Fixed zone and moments; every
title invented.

    python tests/test_wrapup_moments.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

conn = app_db()

from src.database.models import User, WatchHistoryEntry  # noqa: E402
from src.services import wrapup_cards as wc  # noqa: E402

BERLIN = ZoneInfo("Europe/Berlin")
H = 3_600_000

check("the week's moment: Sunday from 17:00 (this week), all Monday (the week before), never else",
      wc.week_due(datetime(2026, 11, 8, 17, 0)) == datetime(2026, 11, 8, 17, 0)
      and wc.week_due(datetime(2026, 11, 9, 23, 0)) == datetime(2026, 11, 8, 23, 0)
      and wc.week_due(datetime(2026, 11, 8, 16, 59)) is None
      and wc.week_due(datetime(2026, 11, 10, 9, 0)) is None)

with conn.get_db_session() as db:
    u = User(plex_user_id="mo-1", plex_username="Member", timezone="Europe/Berlin")
    quiet = User(plex_user_id="mo-2", plex_username="Quiet", timezone="Europe/Berlin")
    db.add_all([u, quiet])
    db.commit()
    UID, QUIET = u.id, quiet.id
    for i in range(6):                      # week 45: Monday 2 Nov .. Saturday 7 Nov, 20:00 UTC
        db.add(WatchHistoryEntry(user_id=UID, plex_user_id="mo-1", plex_item_id=f"k{i}", title=f"Episode {i + 1}",
                                 series_title="Anime AQ", media_type="anime", season=1, episode=i + 1,
                                 duration_ms=H, view_offset_ms=H, completed=True, genres="Fantasy",
                                 viewed_at=datetime(2026, 11, 2, 20, 0) + timedelta(days=i)))
    # what the member watched before: no fantasy yet
    db.add(WatchHistoryEntry(user_id=UID, plex_user_id="mo-1", plex_item_id="old", title="Film AQ",
                             media_type="movie", duration_ms=H, view_offset_ms=H, completed=True,
                             genres="Mystery", viewed_at=datetime(2026, 9, 1, 20, 0)))
    db.add(WatchHistoryEntry(user_id=QUIET, plex_user_id="mo-2", plex_item_id="q1", title="Film BO",
                             media_type="movie", duration_ms=H, view_offset_ms=H, completed=True,
                             viewed_at=datetime(2026, 11, 3, 20, 0)))
    db.commit()

monday = datetime(2026, 11, 9, 8, 0)                     # Monday 09:00 in Berlin
card = wc.week_card(UID, now=monday, zone=BERLIN, lang="en")
check("on Monday: the week just ended, its hours, days and what most of it was",
      card == {"kind": "week", "key": "week:2026-W45", "label": "Your week",
               "lines": ["6 h · 6 days with something on", "Most of it: **Anime AQ** (6 h)",
                         "New for you: Fantasy"]}, card)
de = wc.week_card(UID, now=monday, zone=BERLIN, lang="de")
check("in German for a German writer",
      de["label"] == "Deine Woche" and de["lines"][0] == "6 Std · an 6 Tagen lief etwas"
      and de["lines"][1] == "Am meisten: **Anime AQ** (6 Std)", de)
check("the card's numbers the member's way: 8,4 Std in German, whole hours from ten",
      wc._num(8.4, "de") == "8,4" and wc._num(8.4, "en") == "8.4" and wc._num(12.6, "de") == "13"
      and wc._num(6.0, "de") == "6")
check("on a Tuesday there is no week card",
      wc.week_card(UID, now=datetime(2026, 11, 10, 18, 0), zone=BERLIN, lang="en") is None)
check("a week under the Wrap-Up's threshold gets no card - no small number, no 'only'",
      wc.week_card(QUIET, now=monday, zone=BERLIN, lang="en") is None)

# ── "Your month is ready", "Your year is ready" ─────────────────────────────

from src.services import wrapup_store  # noqa: E402

first_nov = datetime(2026, 10, 31, 23, 30)             # 00:30 on 1 November in Berlin
check("no month card before the month's story exists - loading never writes one",
      wc.month_card(UID, now=first_nov, zone=BERLIN, lang="en") is None
      and wrapup_store.load(UID, "all", "month:2026-10") is None)
wrapup_store.save_story(UID, "all", "month:2026-10", "h", {"version": 2, "slides": []}, "llm")
check("in a month's first days, once its story is written: the month just ended, in the member's words",
      wc.month_card(UID, now=first_nov, zone=BERLIN, lang="en")
      == {"kind": "month", "key": "month:2026-10", "label": "Your October is ready",
          "lines": ["A short story of your month."]}
      and wc.month_card(UID, now=first_nov, zone=BERLIN, lang="de")["label"] == "Dein Oktober ist fertig")
check("after the first week the month card is gone",
      wc.month_card(UID, now=datetime(2026, 11, 9, 12, 0), zone=BERLIN, lang="en") is None)
wrapup_store.save_story(UID, "all", "year:2026", "h", {"version": 2, "slides": []}, "llm")
check("the year card from 1 December to 14 January, once the year is written",
      wc.year_card(UID, now=datetime(2026, 11, 30, 23, 30), zone=BERLIN, lang="en")["key"] == "year:2026"
      and wc.year_card(UID, now=datetime(2027, 1, 10, 12, 0), zone=BERLIN, lang="en")["label"] == "Your 2026 is ready"
      and wc.year_card(UID, now=datetime(2026, 11, 20, 12, 0), zone=BERLIN, lang="en") is None
      and wc.year_card(UID, now=datetime(2027, 1, 20, 12, 0), zone=BERLIN, lang="en") is None)

from src.routers import home  # noqa: E402

_real = wc.moments
wc.moments = lambda uid: _real(uid, now=monday, zone=BERLIN, lang="en")
try:
    out = asyncio.run(home.moments(user=SimpleNamespace(id=UID)))
finally:
    wc.moments = _real
check("GET /api/home/moments carries the cards of the moment", out == {"cards": [card]}, out)

# The card reads card_facts, the few facts it shows, not the full Wrap-Up
# (seconds on a big library); the same helpers on the same window, so the
# numbers are the full set's own.
from src.services import wrapup_facts as wf  # noqa: E402
from src.services.wrapup_facts import week_key  # noqa: E402

key = week_key(datetime(2026, 11, 8, 23, 0))
for uid in (UID, QUIET):
    full = wf.build_wrapup_facts(uid, "all", key, now=monday)
    light = wf.card_facts(uid, "all", key, now=monday)
    # under the threshold the card shows nothing: only that has to agree
    shown = ("empty", "eligible", "top", "genres") if full.get("eligible") else ("empty", "eligible")
    same = all(light.get(k) == (full.get(k)[:1] if k == "top" else full.get(k)) for k in shown)
    same = same and all(light.get("tempo", {}).get(k) == full.get("tempo", {}).get(k)
                        for k in ("hours", "active_days"))
    check(f"the card's facts are the full Wrap-Up's own (member {uid})", same,
          {k: (light.get(k), full.get(k)) for k in ("empty", "eligible", "top", "genres")})

_full = wf.build_wrapup_facts
wf.build_wrapup_facts = lambda *a, **k: (_ for _ in ()).throw(AssertionError("full facts built"))
wc._week_cache.clear()
try:
    again = wc.week_card(UID, now=monday, zone=BERLIN, lang="en")
finally:
    wf.build_wrapup_facts = _full
check("the week card never builds the full Wrap-Up", again == card, again)

check.done()
