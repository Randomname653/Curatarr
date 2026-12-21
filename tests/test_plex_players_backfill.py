"""The once-backfill of players reads Plex's whole history; one history item
with an unreadable timestamp or device id must not stop it for good.

    python tests/test_plex_players_backfill.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import calendar
from datetime import datetime

app_db()

import httpx  # noqa: E402

import src.services.plex_players as pp  # noqa: E402
from src.database.connection import get_db_session  # noqa: E402
from src.database.models import User, WatchHistoryEntry as W  # noqa: E402
from src.services import plex_sync  # noqa: E402
from src.services.app_state import get_state  # noqa: E402

T = datetime(2026, 10, 3, 23, 30)
TS = calendar.timegm(T.utctimetuple())

with get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="user1", is_admin=True))
    db.flush()
    db.add(W(user_id=1, plex_user_id="1", plex_item_id="100", title="Pilot", media_type="show",
             viewed_at=T, completed=True))

HISTORY = [
    {"ratingKey": "100", "viewedAt": "not-a-time", "deviceID": 7, "title": "Broken A"},
    {"ratingKey": "101", "viewedAt": TS, "deviceID": "none", "title": "Broken B"},
    {"ratingKey": "100", "viewedAt": TS - 30, "deviceID": 7, "title": "Pilot"},
]


def handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"MediaContainer": {"Metadata": HISTORY}})


async def fake_players(url, headers):
    return {7: ("iPhone", "iOS")}


_real_client = httpx.AsyncClient
pp._plex = lambda: ("http://plex.invalid", {})
plex_sync.fetch_players = fake_players
httpx.AsyncClient = lambda **kw: _real_client(transport=httpx.MockTransport(handler), **kw)

try:
    done = asyncio.run(pp.run_player_backfill())
finally:
    httpx.AsyncClient = _real_client

with get_db_session() as db:
    row = db.query(W).filter(W.plex_item_id == "100").one()
    got = (row.player, row.platform)

check("a history item with an unreadable time or device is skipped, the backfill finishes", done is True)
check("...and the readable item still fills its play", got == ("iPhone", "iOS"))
check("...so the once-flag is set", get_state(pp.PLAYERS_DONE_KEY) == "1")

check.done()
