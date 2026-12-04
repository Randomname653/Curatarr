"""The Wrap-Up's court after the verdict, comebacks per medium, and how an
artist is listened to - with the guard rails each one has.

* what became of a keep: a title is named only when it was really played
  after the keep; a keep that was not played is never named and never
  counted alone;
* deleted titles that came back to the library;
* comebacks: one per medium, what was watched before what was heard;
* deep cuts against loops: two artists side by side, no lowered thresholds.

Every title and name invented.

    python tests/test_wrapup_court_depth.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime, timedelta
from types import SimpleNamespace

conn = app_db()

from src.database.models import CuratorResolutionLog, DeletionProposal, User, WatchHistoryEntry  # noqa: E402
from src.services import wrapup_claims as wc  # noqa: E402
from src.services import wrapup_insights as wi  # noqa: E402
from src.services import wrapup_sections as sec  # noqa: E402
from src.services.wrapup_facts import _depth, build_wrapup_facts, song_name  # noqa: E402

H = 3_600_000
NOW = datetime(2026, 12, 4, 12)
PERIOD = SimpleNamespace(start=datetime(2026, 1, 1), end=datetime(2026, 12, 4, 12))


def keep(title, cat, score, at, verdict="CUT"):
    return SimpleNamespace(title=title, category=cat, score=score, verdict=verdict, created_at=at)


with conn.get_db_session() as db:
    u = User(plex_user_id="cd-1", plex_username="Keeper", timezone="UTC")
    db.add(u)
    db.commit()
    UID = u.id

    def play(at, title, series=None, mt="show", n=1, done=True, key="1", album=None):
        for k in range(n):
            db.add(WatchHistoryEntry(user_id=UID, plex_user_id="cd-1", plex_item_id=key, title=title if not series else f"{title} {k}",
                                     series_title=series, media_type=mt, album=album, duration_ms=H // 3,
                                     view_offset_ms=H // 3, completed=done, viewed_at=at + timedelta(minutes=30 * k)))
    # kept in March, then six episodes on three days in April: played for real
    for d in (2, 3, 9):
        play(datetime(2026, 4, d, 20), "E", "Harbour Lights", n=2)
    # kept in March while already in the middle of it: ten episodes before, four after
    play(datetime(2026, 2, 20, 20), "E", "Tide Diaries", n=10)
    play(datetime(2026, 3, 20, 20), "E", "Tide Diaries", n=2)
    play(datetime(2026, 3, 21, 20), "E", "Tide Diaries", n=2)
    # a film kept and watched once; one episode of a kept series (not enough to name)
    play(datetime(2026, 5, 5, 20), "The Lantern Room", mt="movie")
    play(datetime(2026, 6, 1, 20), "E", "Paper Moon Club", mt="anime")
    db.commit()

KEEPS = [keep("Harbour Lights", "show", 82.4, datetime(2026, 3, 10)),
         keep("Tide Diaries", "show", 95.0, datetime(2026, 3, 15)),
         keep("The Lantern Room", "movie", 71.0, datetime(2026, 3, 1)),
         keep("Paper Moon Club", "anime", 90.0, datetime(2026, 3, 1)),
         keep("Night Ferry", "show", 99.0, datetime(2026, 3, 1)),                   # kept, never played
         keep("Glass Garden", "anime", 30.0, datetime(2026, 3, 1), verdict="KEEP"),  # the judge was not sure
         keep("Late Keep", "movie", 99.0, datetime(2026, 11, 28))]                  # no time yet to play it
with conn.get_db_session() as db:
    a = sec.aftermath(db, UID, PERIOD, KEEPS)
check("the keep that was played for real is named - not the surer one that was mid-watch, not the unplayed one",
      a["vindicated"] == {"title": "Harbour Lights", "media_type": "show", "plays": 6, "days": 3, "score": 82}, a.get("vindicated"))
check("how many keeps were played since, where a real part was: four of the five with room to be played "
      "(the unsure verdict and the keep of last week are no part of it), the unplayed one not named",
      a["aftermath"] == {"kept": 5, "played": 4}, a.get("aftermath"))
with conn.get_db_session() as db:
    none = sec.aftermath(db, UID, PERIOD, [keep(f"Unplayed {i}", "show", 99.0, datetime(2026, 3, 1)) for i in range(80)])
    few = sec.aftermath(db, UID, PERIOD, [keep(f"Unplayed {i}", "show", 99.0, datetime(2026, 3, 1)) for i in range(20)]
                        + [keep("Harbour Lights", "show", 82.0, datetime(2026, 3, 10))])
check("eighty keeps and none played: nothing is said at all - no name, no count, no reproach", none == {}, none)
check("one of twenty-one played: the one is named, the twenty are not counted against the member",
      few.get("vindicated", {}).get("title") == "Harbour Lights" and "aftermath" not in few, few)

# ── in the facts: the court, the returns, the comebacks ─────────────────────
with conn.get_db_session() as db:
    for k in KEEPS:
        db.add(CuratorResolutionLog(user_id=UID, title=k.title, category=k.category, outcome="kept",
                                    resolution_type="override", score=k.score, verdict=k.verdict,
                                    created_at=k.created_at))
    for i in range(12):
        db.add(DeletionProposal(user_id=UID, media_id=str(i), title=f"Gone {i}", service="sonarr", category="show",
                                status="deleted", storage_mb=1000, resolved_at=datetime(2026, 5, 1),
                                returned_at=datetime(2026, 7, 1) if i < 3 else None))
    # an old film and an old artist, both back after years; an artist with a longer gap must not hide the film
    play(datetime(2023, 3, 1, 20), "Old Film", mt="movie")
    play(datetime(2026, 8, 1, 20), "Old Film", mt="movie")
    play(datetime(2016, 3, 1, 20), "Song", "Old Band", mt="music")
    play(datetime(2026, 8, 2, 20), "Song", "Old Band", mt="music")
    db.commit()
f = build_wrapup_facts(UID, "all", "year:2026", now=NOW)
check("the court carries what became of the keeps", f["court"]["vindicated"]["title"] == "Harbour Lights")
check("the graveyard counts what came back", f["curatarr"]["graveyard"]["deleted"] == 12
      and f["curatarr"]["graveyard"]["returned"] == 3, f["curatarr"]["graveyard"])
check("comebacks: one per medium, the film before the artist though the artist was gone far longer",
      [(c["title"], c["media_type"]) for c in f["comebacks"]] == [("Old Film", "movie"), ("Old Band", "music")]
      and f["comebacks"][1]["gap_days"] > f["comebacks"][0]["gap_days"], f.get("comebacks"))

cards = {c["key"]: c for c in wi.mine(f, floor=0, limit=99)}
check("the cards: the keep that was played, the returns, the comeback",
      cards["court_vindicated_series"]["claim"]
      == "The curator was 82% sure Harbour Lights should go. You kept it and watched 6 episodes since."
      and cards["court_returns"]["claim"] == "3 of the 12 titles deleted came back to the library."
      and cards["comeback"]["refs"] == ["Old Film"] and cards["comeback"]["media_type"] == "movie",
      [cards[k]["claim"] for k in ("court_vindicated_series", "court_returns", "comeback") if k in cards])
check("...the keep that was played is told once: not again as \"the boldest keep\"",
      "court_keep" not in cards or cards["court_keep"]["refs"] != ["Harbour Lights"])
de = {c["key"]: c for c in wi.mine(f, floor=0, limit=99, lang="de")}
check("...in German, without the word the page never uses for the curator's verdict",
      de["court_vindicated_series"]["claim"]
      == "Der Curator war sich zu 82 % sicher, dass Harbour Lights gehen sollte. Du hast es behalten und seitdem "
         "6 Folgen gesehen." and "Richter" not in de["court_returns"]["claim"], de["court_vindicated_series"]["claim"])
check("how often, in words: once, twice, then a number",
      [wc._Formatter("en").format("{n:x}", n=k) for k in (1, 2, 14)] == ["once", "twice", "14 times"]
      and [wc._Formatter("de").format("{n:x}", n=k) for k in (1, 2, 14)] == ["einmal", "zweimal", "14-mal"])
check("every new card has its headline in both languages and a German note",
      all(wc.headline({"key": k, "slots": {}}, "en") and wc.headline({"key": k, "slots": {}}, "de") and k in wc.WHY_DE
          for k in ("court_vindicated_film", "court_vindicated_series", "court_vindicated_music", "court_aftermath",
                    "court_returns", "comeback", "music_depth", "music_loop", "music_deep")))

# ── deep cuts against loops ─────────────────────────────────────────────────
check("a remaster is the song it remasters; a live take is its own",
      song_name("Glass Harbour - Remastered 2011") == song_name("Glass Harbour (2009 Remaster)") == "glass harbour"
      and song_name("Glass Harbour - Live") == "glass harbour - live")
with conn.get_db_session() as db:
    m = User(plex_user_id="cd-2", plex_username="Listener", timezone="UTC")
    db.add(m)
    db.commit()
    MID = m.id

    def listens(artist, counts, at=datetime(2026, 6, 1)):
        for i, n in enumerate(counts):
            for k in range(n):
                db.add(WatchHistoryEntry(user_id=MID, plex_user_id="cd-2", plex_item_id="2", title=f"Song {i}",
                                         series_title=artist, media_type="music", view_offset_ms=H // 20,
                                         completed=True, viewed_at=at + timedelta(minutes=i * 97 + k)))
    listens("Loop Band", [40, 30, 20, 2, 2, 2, 2, 2])            # 90 of 100 on three songs, eight songs heard
    listens("Deep Band", [3] * 40)                               # forty songs, none above 3 of 120
    listens("Tiny Band", [30, 30, 30, 1, 1])                     # only five songs: three of five is arithmetic
    listens("Various Artists", [50, 50, 50, 1, 1, 1, 1, 1])      # a compilation is no artist
    db.commit()
    from src.database.models import WatchHistoryEntry as W
    mb = (W.user_id == MID, W.viewed_at >= datetime(2026, 1, 1), W.viewed_at < NOW, W.media_type == "music")
    both = _depth(db, W, mb)
check("two artists, two ways: three songs over and over against far into the catalogue",
      both["loop"] == {"artist": "Loop Band", "listens": 100, "songs": 8, "loop_share": 0.9}
      and both["deep"] == {"artist": "Deep Band", "listens": 120, "songs": 40, "loop_share": 0.07}, both)
with conn.get_db_session() as db:
    db.query(WatchHistoryEntry).filter(WatchHistoryEntry.user_id == MID,
                                       WatchHistoryEntry.series_title == "Loop Band").delete()
    listens("Wide Band", [2] * 70, at=datetime(2026, 7, 1))
    listens("Half Loop", [20, 15, 10] + [3] * 20, at=datetime(2026, 8, 1))      # 0.43 on three songs: no loop
    db.commit()
    wide = _depth(db, W, mb)
check("a listener who hears everybody widely gets no loop - the threshold is not lowered to find one",
      "loop" not in wide and wide["deep"]["artist"] == "Wide Band" and wide["deep"]["songs"] == 70, wide)
with conn.get_db_session() as db:
    db.query(WatchHistoryEntry).filter(WatchHistoryEntry.user_id == MID,
                                       WatchHistoryEntry.series_title == "Wide Band").delete()
    db.commit()
    quiet = _depth(db, W, mb)
check("forty songs alone are no slide: one side stands alone only where it is extreme", quiet == {}, quiet)

fm = {"music": {"depth": both}, "tempo": {"hours": 10, "plays": 10}}
dc = {c["key"]: c for c in wi.mine(fm, floor=0, limit=99)}
check("the card says both, and names no song",
      dc["music_depth"]["claim"] == "90% of your Loop Band listens were three songs; with Deep Band you heard 40 "
                                    "different songs." and dc["music_depth"]["refs"] == ["Loop Band", "Deep Band"])
check("one side alone has its own card",
      {c["key"] for c in wi.mine({**fm, "music": {"depth": wide}}, floor=0, limit=99)} >= {"music_deep"}
      and "music_depth" not in {c["key"] for c in wi.mine({**fm, "music": {"depth": wide}}, floor=0, limit=99)})

check.done()
