"""Last.fm's terms: an average of two requests a second and 50,000 a month.

Every call goes through services/lastfm_budget: spaced at least half a second
apart across the whole app, counted per month in app_state, and refused
(LastfmBudgetSpent) once the month's budget is spent, which every caller
already reads as "Last.fm did not answer".

    python tests/test_lastfm_budget.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import time

import httpx

app_db()
from src.config import settings  # noqa: E402
from src.services import lastfm_budget as lb  # noqa: E402

seen = []


def handler(request: httpx.Request) -> httpx.Response:
    seen.append((time.monotonic(), request.url.host, dict(request.url.params)))
    return httpx.Response(200, json={"ok": True})


async def calls(n):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await asyncio.gather(*(lb.get(client, {"method": "artist.getinfo", "artist": f"a{i}"}) for i in range(n)))


settings.LASTFM_MONTHLY_BUDGET = 45000
out = asyncio.run(calls(4))
check("a call reaches Last.fm's API with its parameters", len(out) == 4 and seen[0][1] == "ws.audioscrobbler.com"
      and seen[0][2]["method"] == "artist.getinfo")
gaps = [b[0] - a[0] for a, b in zip(sorted(seen), sorted(seen)[1:])]
check("four calls at once are spaced half a second apart: two a second at most", all(g >= 0.45 for g in gaps), gaps)
check("each call is counted for the month", lb.calls_this_month() == 4, lb.calls_this_month())

settings.LASTFM_MONTHLY_BUDGET = 4
seen.clear()
try:
    asyncio.run(calls(1))
    spent = False
except lb.LastfmBudgetSpent:
    spent = True
check("with the month's budget used up the call is refused before it is sent", spent and not seen)

settings.LASTFM_MONTHLY_BUDGET = 0
asyncio.run(calls(1))
check("a budget of 0 turns the monthly count off", len(seen) == 1)

check.done()
