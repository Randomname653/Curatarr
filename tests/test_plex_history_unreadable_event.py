"""One unreadable play event in Plex's history must not cost the walk the
other events: every play would fall back to the admin account.

    python tests/test_plex_history_unreadable_event.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import httpx

from src.services import plex_sync


def history(request: httpx.Request) -> httpx.Response:
    rows = [
        {"ratingKey": "10", "viewedAt": 1700000000, "accountID": 2},
        {"ratingKey": "11", "viewedAt": "not a time", "accountID": 2},
        {"ratingKey": "12", "viewedAt": 1700000100, "accountID": "n/a"},
        {"ratingKey": "13", "viewedAt": 1700000200, "accountID": 3, "deviceID": 7},
    ]
    return httpx.Response(200, json={"MediaContainer": {"Metadata": rows}})


_real = httpx.AsyncClient


class Mocked(_real):
    def __init__(self, *a, **kw):
        kw["transport"] = httpx.MockTransport(history)
        super().__init__(*a, **kw)


plex_sync.httpx.AsyncClient = Mocked
capture = {"events": [], "complete": False}
if True:
    try:
        exact, by_rk = asyncio.run(plex_sync._fetch_plex_history_lookup(
            "http://plex.invalid", {}, capture=capture))
    except Exception as e:  # the failure this suite pins
        exact, by_rk = None, repr(e)

check("the readable events of a page with unreadable ones still attribute",
      exact == {("10", 1700000000): 2, ("13", 1700000200): 3})
check("the walk still reaches the last page", capture["complete"] is True)
check("the player of a readable event is kept",
      capture.get("devices") == {"13": [(1700000200, 7)]})
check.done()
