"""A year's Wrap-Up against the years before it (services/wrapup_years):
each year's hours and number one, the title that stayed in the top five,
the newcomer, the title that was always there and the one that burned out
in three weeks - and the cards the curator gets for them.

Every title invented.

    python tests/test_wrapup_years.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime, timedelta

conn = app_db()

from src.database.models import User, WatchHistoryEntry  # noqa: E402
from src.services import wrapup_claims as wc  # noqa: E402
from src.services import wrapup_insights as wi  # noqa: E402
from src.services.wrapup_facts import build_wrapup_facts, facts_hash  # noqa: E402
from src.services.wrapup_years import year_extras_for  # noqa: E402

H = 3_600_000
NOW = datetime(2026, 12, 4, 12, 0)
with conn.get_db_session() as db:
    u = User(plex_user_id="yr-1", plex_username="Viewer", timezone="Europe/Berlin")
    db.add(u)
    db.commit()
    UID = u.id

    def play(at, hours, title, series=None, mt="show", ep=1):
        db.add(WatchHistoryEntry(user_id=UID, plex_user_id="yr-1", plex_item_id="1", title=title, series_title=series,
                                 media_type=mt, season=1 if series else None, episode=ep if series else None,
                                 duration_ms=int(hours * H), view_offset_ms=int(hours * H), completed=True,
                                 viewed_at=at))
    # 2024: one series. 2025: it again, behind another. 2026: it every month, and an anime in two weeks of March.
    for k in range(4):
        play(datetime(2024, 5, 1 + k, 20), 1, f"E{k}", "Harbour Lights", ep=k + 1)
    for k in range(5):
        play(datetime(2025, 2, 1 + k, 20), 1, f"E{k}", "Harbour Lights", ep=k + 10)
    for k in range(10):
        play(datetime(2025, 6, 1 + k, 20), 2, f"E{k}", "Paper Moon Club", ep=k + 1)
    for m in range(1, 11):
        play(datetime(2026, m, 5, 20), 1, f"E{m}", "Harbour Lights", ep=m + 20)
    for k in range(6):
        play(datetime(2026, 3, 2 + 2 * k, 21), 2, f"E{k}", "Starfall Archive", mt="anime", ep=k + 1)
    play(datetime(2026, 11, 20, 20), 2, "The Lantern Room", mt="movie")
    # a series known since 2025 that was there most months, and one new this year
    play(datetime(2025, 9, 9, 20), 1, "E0", "Tide Diaries")
    for m in range(1, 8):
        play(datetime(2026, m, 12, 20), 1, f"E{m}", "Tide Diaries", ep=m)
    play(datetime(2026, 2, 20, 20), 2.5, "E1", "Night Ferry")
    play(datetime(2026, 9, 20, 20), 2.5, "E2", "Night Ferry", ep=2)
    db.commit()

y = year_extras_for(UID, "all", "year:2026", now=NOW)
check("each year with its hours and its number one, oldest first",
      [(r["year"], r["hours"], r["top"]["title"]) for r in y["by_year"]]
      == [(2024, 4.0, "Harbour Lights"), (2025, 26.0, "Paper Moon Club"), (2026, 36.0, "Starfall Archive")], y["by_year"])
check("...and each medium's own number one of the year (by hours an artist would lead every year)",
      y["by_year"][-1]["tops"] == {"show": {"title": "Harbour Lights", "hours": 10.0},
                                   "anime": {"title": "Starfall Archive", "hours": 12.0},
                                   "movie": {"title": "The Lantern Room", "hours": 2.0}}, y["by_year"][-1].get("tops"))
check("the one that stayed: in the top five of its medium every year, for the longest run",
      y["staying"] == {"title": "Harbour Lights", "media_type": "show", "years": 3, "since": 2024, "hours": 10.0},
      y.get("staying"))
check("always there: the title of the most months that is not the one that stayed",
      y["loyal"] == {"title": "Tide Diaries", "media_type": "show", "months": 7, "of_months": 11, "hours": 7.0},
      y.get("loyal"))
check("the newcomer: never played before this year, with its place in its own medium - and not the "
      "title the three weeks already tell",
      y["newcomer"] == {"title": "Night Ferry", "media_type": "show", "hours": 5.0, "rank": 3}, y.get("newcomer"))
check("the four tell four different titles",
      len({y[k]["title"] for k in ("staying", "loyal", "obsession", "newcomer")}) == 4)
check("three weeks: nearly all of a title's year inside 21 days, and over since",
      y["obsession"] == {"title": "Starfall Archive", "media_type": "anime", "hours": 12.0, "share": 1.0,
                         "start": "2026-03-02", "end": "2026-03-12", "days": 6}, y.get("obsession"))
check("a film watched once is no obsession, nor a series played on two evenings",
      y["obsession"]["title"] not in ("The Lantern Room", "Night Ferry"))

with conn.get_db_session() as db:
    for k in range(4):                     # an anime the member is in the middle of: not over yet
        play(NOW - timedelta(days=2 + k), 5, f"E{k}", "Glass Garden", mt="anime", ep=k + 1)
    db.commit()
again = year_extras_for(UID, "all", "year:2026", now=NOW)
check("a run still going is no \"and then it was over\"", again["obsession"]["title"] == "Starfall Archive",
      again.get("obsession"))
anime = year_extras_for(UID, "anime", "year:2026", now=NOW)
check("one medium reads only its own: anime has no earlier year here, but its three weeks",
      "by_year" not in anime and "newcomer" not in anime and "staying" not in anime
      and anime["obsession"]["title"] == "Starfall Archive", anime)
check("a first year has no years to stand against, but its own months",
      "by_year" not in year_extras_for(UID, "all", "year:2024", now=NOW)
      and "staying" not in year_extras_for(UID, "all", "year:2024", now=NOW))
check("no year, no plays: nothing", year_extras_for(UID, "all", "30d", now=NOW) == {}
      and year_extras_for(UID, "all", "year:2020", now=NOW) == {})

with conn.get_db_session() as db:
    for m in range(1, 13):                 # an artist heard every month, far more than anything watched
        if datetime(2026, m, 1) < NOW:
            play(datetime(2026, m, 3, 8), 20, "Song", "The Tidewater Band", mt="music")
    db.commit()
mixed = year_extras_for(UID, "all", "year:2026", now=NOW)
check("next to music, \"always there\" is still a series: an artist heard every month says little",
      mixed["loyal"]["title"] == "Tide Diaries" and mixed["by_year"][-1]["top"]["media_type"] == "music"
      and mixed["by_year"][-1]["tops"]["anime"]["title"] in ("Starfall Archive", "Glass Garden"), mixed)
check("...music alone has its own",
      year_extras_for(UID, "music", "year:2026", now=NOW)["loyal"]["title"] == "The Tidewater Band")

# ── in the facts, outside the hash ──────────────────────────────────────────
f = build_wrapup_facts(UID, "all", "year:2026", now=NOW)
check("a year's facts carry them in their extras", f["extras"]["years"]["staying"]["title"] == "Harbour Lights")
check("...a month's do not", "years" not in build_wrapup_facts(UID, "all", "month:2026-03", now=NOW)["extras"])
check("...and they are no numbers of the hash: a story written before them is not out of date",
      facts_hash({**f, "extras": {}}) == f["facts_hash"])

# ── the cards ───────────────────────────────────────────────────────────────
cards = {c["key"]: c for c in wi.mine({**f, "extras": {"years": y}}, floor=0, limit=99)}
check("the curator gets a card for each", {"years_staying", "years_newcomer", "returning_title", "obsession_title"} <= set(cards),
      sorted(cards))
check("...each names its title and its medium",
      cards["years_staying"]["refs"] == ["Harbour Lights"] and cards["years_staying"]["media_type"] == "show"
      and cards["obsession_title"]["refs"] == ["Starfall Archive"] and cards["obsession_title"]["media_type"] == "anime")
check("the claims, in English",
      cards["years_staying"]["claim"] == "Harbour Lights has been in your top five every year since 2024."
      and cards["returning_title"]["claim"] == "Tide Diaries was played in 7 of 11 months."
      and cards["obsession_title"]["claim"]
      == "Starfall Archive: 12 hours, 100% of its year, inside three weeks from 2026-03-02."
      and cards["years_newcomer"]["claim"] == "Night Ferry was new this year and took 5 hours.",
      [c["claim"] for c in cards.values()])
de = {c["key"]: c for c in wi.mine({**f, "extras": {"years": y}}, floor=0, limit=99, lang="de")}
check("...and in German, numbers and dates the German way",
      de["obsession_title"]["claim"]
      == "Starfall Archive: 12 Stunden, 100 % seines Jahres, in drei Wochen ab dem 2.3.2026."
      and de["years_staying"]["claim"] == "Harbour Lights ist seit 2024 jedes Jahr in deinen Top 5."
      and de["returning_title"]["say"]["months"][0] == "7 Monate", [c["claim"] for c in de.values()])
check("every new card has its headline in both languages and a German note for the editor",
      all(wc.headline(cards[k], "en") and wc.headline(de[k], "de") and k in wc.WHY_DE
          for k in ("years_staying", "years_newcomer", "returning_title", "obsession_title")))
always = {c["key"]: c for c in wi.mine({**f, "extras": {"years": {"loyal": {**y["loyal"], "months": 10}}}}, floor=0, limit=99)}
check("seven months of eleven \"kept coming back\"; \"always there\" is said from four fifths of the months",
      wc.headline(cards["returning_title"], "en") == "Kept coming back" and wc.warm(cards["returning_title"], "en") == ""
      and "nearly every month" not in cards["returning_title"]["why"]
      and wc.headline(always["loyal_title"], "en") == "Always there" and "returning_title" not in always)

check.done()
