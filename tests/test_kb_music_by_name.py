"""The Knowledge Base's Music card counts an artist profiled from a play.

A played artist's profile and vector sit under the key of the play they
came from; the card looked them up under the music index's key and
showed 17 % enriched and 1 vector while 5,175 of the owner's 6,037 index
artists had a profile (2026-12). Music is matched by the artist's name.

    python tests/test_kb_music_by_name.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

conn = app_db()

from fastapi import HTTPException  # noqa: E402

import src.routers.library as lib  # noqa: E402
import src.services.kb_overview as kb  # noqa: E402
from src.database.models import EnrichmentStatus  # noqa: E402

with conn.get_db_session() as db:
    db.add(EnrichmentStatus(plex_rating_key="98765", title="Harbour Lights", media_category="music",
                            enriched=True, vector_ready=True))
    db.add(EnrichmentStatus(plex_rating_key="98766", title="Copper Saints", media_category="music",
                            enriched=False, error="no artist record found"))
    db.commit()


async def fake_library(svc):
    if svc != "lidarr":
        raise HTTPException(400, f"{svc} not configured")
    raw = [{"id": "501", "artistName": "Harbour Lights", "statistics": {"sizeOnDisk": 1}, "_source": "plex"},
           {"id": "502", "artistName": "Copper Saints", "statistics": {"sizeOnDisk": 1}, "_source": "plex"},
           {"id": "503", "artistName": "Mira Vale", "statistics": {"sizeOnDisk": 1}, "_source": "plex"}]
    return raw, [], {"source": "plex-index"}

real = lib._fetch_arr_library
lib._fetch_arr_library = fake_library
kb.invalidate()
try:
    items = {i["title"]: i for i in asyncio.run(kb.classified_items()) if i["category"] == "music"}
finally:
    lib._fetch_arr_library = real
    kb.invalidate()

check("an artist profiled from a play counts as enriched on the Music card",
      items["Harbour Lights"]["state"] == "enriched", items.get("Harbour Lights"))
check("...and its vector counts", items["Harbour Lights"]["vector"] is True)
check("an artist whose lookup failed is not counted as enriched", items["Copper Saints"]["state"] != "enriched")
check("an artist nobody profiled is still 'never'", items["Mira Vale"]["state"] == "never_processed")

check.done()
