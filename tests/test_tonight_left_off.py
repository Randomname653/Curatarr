"""A series left lying joins the evening candidates (services/tonight).

"Any open ends?" was answered from the series of this week only, and the
Tonight card never offered one the member had stopped in (2026-12-05). Now:
three or more plays, the last 3 weeks to a year ago, and episodes aired past
where they stopped - by Sonarr's count, or the series is left out.

Every title here is invented.

    python tests/test_tonight_left_off.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime, timedelta

conn = app_db()

from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.database.models import User, WatchHistoryEntry  # noqa: E402
from src.services import tonight  # noqa: E402

NOW = datetime(2026, 12, 5, 20, 0)
HOUR = 3_600_000

with conn.get_db_session() as db:
    u = User(plex_user_id="lo-1", plex_username="Member")
    db.add(u)
    db.commit()
    UID = u.id

    def watch(series, mt, last_days, eps, season=1):
        for n in range(1, eps + 1):
            db.add(WatchHistoryEntry(
                user_id=UID, plex_user_id="lo-1", plex_item_id=f"{series}-{season}-{n}",
                title=f"Episode {n}", series_title=series, media_type=mt, season=season, episode=n,
                duration_ms=HOUR, view_offset_ms=HOUR, completed=True,
                viewed_at=NOW - timedelta(days=last_days + eps - n)))

    watch("Lantern Coast", "anime", 40, 7)          # 7 of 12, six weeks ago: left off
    watch("Copper Sky", "show", 60, 10)             # all 10 aired: caught up
    watch("Glass Harbor", "anime", 30, 2)           # two plays: not a series they took up
    watch("Iron Lattice", "anime", 3, 4)            # this week: in progress, not left off
    watch("Paper Moon", "anime", 500, 5)            # over a year ago: out
    watch("Salt Road", "show", 25, 4)               # Sonarr does not know it: no claim
    db.commit()


def series(title, kind, per_season, status="continuing"):
    return {"title": title, "seriesType": kind, "status": status, "tvdbId": None,
            "seasons": [{"seasonNumber": s, "statistics": {"episodeCount": n}}
                        for s, n in per_season.items()]}


with MetadataCache() as mc:
    mc.set_cache("arr_library:sonarr", {"items_raw": [
        series("Lantern Coast", "anime", {1: 12}),
        series("Copper Sky", "standard", {1: 10}, status="ended"),
        series("Glass Harbor", "anime", {1: 12}),
        series("Iron Lattice", "anime", {1: 12}),
        series("Paper Moon", "anime", {1: 12}),
    ]}, days=1)

got = tonight.candidates(UID, now=NOW)
left = [c for c in got if c["kind"] == "left_off"]
names = [c["title"] for c in left]
check("a series stopped six weeks ago with aired episodes left is an open end",
      names == ["Lantern Coast"], names)
check("...with where the member stopped and how long ago, for the curator",
      "7 of 12" in left[0]["note"] and "weeks ago" in left[0]["note"], left[0]["note"])
check("caught up, two plays, this week's series, over a year ago, unknown to Sonarr: none of them",
      not {"Copper Sky", "Glass Harbor", "Paper Moon", "Salt Road"} & set(names)
      and [c["title"] for c in got if c["kind"] == "series"] == ["Iron Lattice"], names)
check("the chat block says it is left off", "Lantern Coast (anime) - left off, more to watch"
      in tonight.block(got), tonight.block(got))
check("a film evening has no series to pick up",
      not [c for c in tonight.candidates(UID, domain="movie", now=NOW) if c["kind"] == "left_off"])

card = tonight.tonight_card(UID, now=NOW, lang="de")
item = next(i for i in card["items"] if i["kind"] == "left_off")
check("the Tonight card offers it to pick up, in the member's language",
      item["headline"] == "**Lantern Coast** wieder aufnehmen"
      and item["why"] == "Du hast bei Staffel 1, Folge 7 aufgehört.", item)
en = next(i for i in tonight.tonight_card(UID, now=NOW, lang="en")["items"] if i["kind"] == "left_off")
check("...and in English", en["headline"] == "Pick **Lantern Coast** up again"
      and en["why"] == "You stopped at season 1, episode 7.", en)

check.done()
