"""The profile audit asks the offline anime snapshot once per run, not once
per series, and finds what the lookup per series found. All titles and ids
are invented.

    python tests/test_audit_anime_names.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import sqlite3
import tempfile
from pathlib import Path

conn = app_db()

import src.routers.enrichment as en  # noqa: E402
import src.services.anime_offline as ao  # noqa: E402
from src.cache.metadata_cache import MetadataCache  # noqa: E402

ao.OFFLINE_DB_PATH = Path(tempfile.mkdtemp()) / "offline.db"
ao._rebuild([{"sources": [f"https://anilist.co/anime/{5000 + i}"], "title": f"Anime {i}",
              "synonyms": [f"Alias {i}"], "type": "TV", "animeSeason": {"year": 2000}}
             for i in range(700)]
            + [{"sources": ["https://anilist.co/anime/5001"], "title": "Second Entry", "synonyms": [],
                "type": "TV", "animeSeason": {"year": 1970}}])

OPENED = []
real_connect = ao.sqlite_connect


def counted(path, *a, **kw):
    OPENED.append(path)
    return real_connect(path, *a, **kw)


ao.sqlite_connect = counted

# ── many ids at once answer like one at a time ───────────────────────────────
ids = [5000 + i for i in range(700)] + ["5003", 999999, None, 0, "", "no number"]
many = ao.names_for_many(ids)
check("700 ids are one connection", len(OPENED) == 1, len(OPENED))
check("the same answer as one id at a time", all(many.get(i) == ao.names_for(i) for i in ids))
check("names and year of an entry", many[5002] == (frozenset({"anime 2", "alias 2"}), 2000), many[5002])
check("two entries on one id: the first answers", "second entry" not in many[5001][0] and many[5001][1] == 2000)
check("an id as text answers under that text", many["5003"] == many[5003])
check("unknown, empty and junk ids are left out", not {999999, None, 0, "", "no number"} & set(many))
check("no ids, no connection", (OPENED.clear(), ao.names_for_many([None, 0]), OPENED) == (None, {}, []))

with sqlite3.connect(ao.OFFLINE_DB_PATH) as con:
    plan = str(con.execute("EXPLAIN QUERY PLAN SELECT name FROM offline_names WHERE anime_id = 1").fetchall())
con.close()
check("one entry's names come from an index, not a scan of every name", "USING INDEX" in plan, plan)


# ── the audit ────────────────────────────────────────────────────────────────
def profile(i):
    """Every fifth series sits on the entry of another year, every seventh on an id the snapshot lacks."""
    return {"source": "anilist+llm", "title": f"Anime {i}", "rating": 7.5, "year": 2000,
            "plex_rating_key": f"sonarr:{i}", "anilist_id": 800000 + i if i % 7 == 0 else 5000 + i}


def arr_item(i):
    return {"plex_rating_key": f"sonarr:{i}", "title": f"Alias {i}", "year": 2015 if i % 5 == 0 else 2000}


def audit(n):
    with MetadataCache() as mc:
        for i in range(1, n + 1):
            mc.set_cache(f"enriched:anime:sonarr:{i}", profile(i), days=30)

    async def arrs(_cats):
        return [arr_item(i) for i in range(1, n + 1)]
    real, en._collect_arr_items = en._collect_arr_items, arrs
    OPENED.clear()
    try:
        out = asyncio.run(en._audit_enrichments(dry_run=True))
    finally:
        en._collect_arr_items = real
    return len(OPENED), out


few, _ = audit(10)
many_opened, out = audit(60)
check("the snapshot is opened as often for 60 series as for 10", few == many_opened == 1, (few, many_opened))

want: dict = {}
for i in range(1, 61):
    reason = en._entity_divergence_reason(profile(i), "anime", arr_item(i))
    if reason:
        want[reason] = want.get(reason, 0) + 1
check("the findings are those of the lookup per series", want and out["by_reason"] == want, (want, out))

ao.sqlite_connect = real_connect
check.done()
