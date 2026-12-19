"""GET /api/enrichment/status: counts kept, flags fresh.

The chat's admin tile reads the per-category counts; the Knowledge page
polls the endpoint every few seconds for the running flag and the last
run. The counts are kept per member (and served stale while one
recompute runs behind them), the flags are read on every call. Enriched
and vector-ready are counted in one pass, each over the member's own
titles only.

    python tests/test_enrichment_status_counts.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime
from types import SimpleNamespace

conn = app_db()

from src.database.models import EnrichmentStatus, User, WatchHistoryEntry as W  # noqa: E402
from src.services.app_state import set_state  # noqa: E402
import src.routers.enrichment as en  # noqa: E402

with conn.get_db_session() as db:
    db.add_all([User(id=1, plex_user_id="p1", plex_username="u1", is_admin=True),
                User(id=2, plex_user_id="p2", plex_username="u2")])
    db.flush()
    plays = [(1, "music", "Track 1", "Artist A"), (1, "music", "Track 2", "Artist A"),
             (1, "music", "Track 3", "Artist B"), (1, "music", "Track 4", "Artist C"),
             (1, "movie", "Film A", None), (2, "music", "Track 9", "Artist D")]
    for n, (uid, mt, title, series) in enumerate(plays):
        db.add(W(user_id=uid, plex_user_id=f"p{uid}", plex_item_id=f"k{n}", title=title,
                 series_title=series, media_type=mt, viewed_at=datetime(2026, 11, 1)))
    rows = [("Artist A", "music", True, True), ("Artist B", "music", True, False),
            ("Artist C", "music", False, True), ("Artist D", "music", True, True),
            ("Film A", "movie", True, False)]
    for n, (title, cat, enr, vec) in enumerate(rows):
        db.add(EnrichmentStatus(plex_rating_key=f"r{n}", title=title, media_category=cat,
                                enriched=enr, vector_ready=vec))
    db.commit()

set_state("enrichment_running", "0")
set_state("last_enrichment_at", "2026-11-01T10:00:00")


def status(uid=1):
    return asyncio.run(en.enrichment_status(user=SimpleNamespace(id=uid), quick=True))


en._status_counts.invalidate()
first = status()
music = first["categories"]["music"]
check("the member's artists: three titles, four plays", (music["total_unique"], music["total_in_history"]) == (3, 4), music)
check("enriched counts the enriched ones only", music["enriched"] == 2 and music["not_enriched"] == 1, music)
check("vector-ready counts the ready ones, enriched or not", music["vector_ready"] == 2, music)
check("another member's artist is not counted", status(2)["categories"]["music"]["enriched"] == 1)
check("films count by title", first["categories"]["movie"]["enriched"] == 1
      and first["categories"]["movie"]["vector_ready"] == 0, first["categories"]["movie"])
check("not running yet", first["running"] is False and first["last_run"] == "2026-11-01T10:00:00", first)

set_state("enrichment_running", "1")
set_state("last_enrichment_at", "2026-11-02T10:00:00")
with conn.get_db_session() as db:
    db.query(EnrichmentStatus).filter(EnrichmentStatus.title == "Artist C").update({"enriched": True})
    db.commit()
second = status()
check("the running flag is read fresh", second["running"] is True, second)
check("...and the last run too", second["last_run"] == "2026-11-02T10:00:00", second)
check("the counts inside their window are the kept ones", second["categories"]["music"]["enriched"] == 2,
      second["categories"]["music"])

second["categories"]["music"]["enriched"] = 99
check("a caller changing its answer does not change the kept counts",
      status()["categories"]["music"]["enriched"] == 2)

en._status_counts.invalidate()
check("a recompute sees the new count", status()["categories"]["music"]["enriched"] == 3)

check.done()
