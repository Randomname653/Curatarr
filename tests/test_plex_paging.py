"""Plex listings are paged until totalSize, and every Plex call identifies
Curatarr the same way (API audit 2026-12, section D).

    python tests/test_plex_paging.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json

import httpx

from src.config import settings
from src.services.media_server import plex_http
from src.services.media_server.plex_adapter import PlexAdapter
from src.services.media_server.base import Library


def run(coro):
    return asyncio.run(coro)


class Server:
    """A fake Plex section with ``n`` invented items. ``report_total`` False
    leaves totalSize out; ``honour_paging`` False answers everything at once."""

    def __init__(self, n, *, report_total=True, honour_paging=True, fail_at=None):
        self.n, self.report_total, self.honour_paging, self.fail_at = n, report_total, honour_paging, fail_at
        self.calls = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        h = request.headers
        start = int(h.get("x-plex-container-start", "0"))
        size = int(h.get("x-plex-container-size", str(self.n)))
        self.calls.append((start, size, dict(h)))
        if self.fail_at is not None and start >= self.fail_at:
            return httpx.Response(500, json={})
        if not self.honour_paging:
            start, size = 0, self.n
        rows = [{"ratingKey": str(i), "type": "movie", "title": f"Item {i}"}
                for i in range(start, min(start + size, self.n))]
        mc = {"size": len(rows), "offset": start, "Metadata": rows}
        if self.report_total:
            mc["totalSize"] = self.n
        return httpx.Response(200, json={"MediaContainer": mc})


async def listing(server, **kw):
    async with httpx.AsyncClient(transport=httpx.MockTransport(server.handler)) as c:
        return await plex_http.page_listing(
            c, "http://plex.invalid/library/sections/1/all",
            headers=plex_http.plex_headers("tok"), **kw)


# -- paging until totalSize -------------------------------------------------
s = Server(1050)
res = run(listing(s, page_size=500))
check("every page is requested until totalSize (3 pages for 1050 items)",
      len(res.items) == 1050 and [c[0] for c in s.calls] == [0, 500, 1000])
check("the items arrive in order, none twice",
      [it["ratingKey"] for it in res.items] == [str(i) for i in range(1050)])
check("totalSize is read from the MediaContainer", res.total == 1050)
check("start and size are both sent on every request",
      all(c[1] == 500 for c in s.calls))

s = Server(1000)
res = run(listing(s, page_size=500))
check("an exact multiple of the page size stops on totalSize, no empty extra request",
      len(res.items) == 1000 and len(s.calls) == 2)

s = Server(0)
res = run(listing(s, page_size=500))
check("an empty listing is one request, status 200, no items",
      res.items == [] and res.status_code == 200 and len(s.calls) == 1)

# -- no totalSize -----------------------------------------------------------
s = Server(1050, report_total=False)
res = run(listing(s, page_size=500))
check("without totalSize the walk stops at the first short page",
      len(res.items) == 1050 and len(s.calls) == 3 and res.total is None)

s = Server(1000, report_total=False)
res = run(listing(s, page_size=500))
check("without totalSize an exact multiple ends on the empty page after it",
      len(res.items) == 1000 and len(s.calls) == 3)

# -- the guards ---------------------------------------------------------------
s = Server(5000, report_total=False)
res = run(listing(s, page_size=100, max_items=350))
check("the hard cap stops a walk that never reaches a short page",
      350 <= len(res.items) < 450 and len(s.calls) == 4)

s = Server(1200, honour_paging=False)
res = run(listing(s, page_size=500))
check("a server that ignores paging is read once, not looped over (no duplicates)",
      len(res.items) == 1200 and len(s.calls) == 1)

s = Server(1500, fail_at=500)
res = run(listing(s, page_size=500))
check("a failing page ends the walk and reports its status",
      res.status_code == 500 and len(res.items) == 500)

s = Server(10)
r1 = run(listing(s, page_size=500, params={"type": 1}))
check("params ride along", any(c[0] == 0 for c in s.calls) and len(r1.items) == 10)


# -- the total can also arrive as a header ------------------------------------
def header_total(request):
    start = int(request.headers["x-plex-container-start"])
    rows = [{"ratingKey": str(i)} for i in range(start, min(start + 2, 4))]
    return httpx.Response(200, json={"MediaContainer": {"Metadata": rows}},
                          headers={"X-Plex-Container-Total-Size": "4"})


async def via_header():
    async with httpx.AsyncClient(transport=httpx.MockTransport(header_total)) as c:
        return await plex_http.page_listing(c, "http://plex.invalid/x", headers={}, page_size=2)


res = run(via_header())
check("X-Plex-Container-Total-Size is honoured when the body has none",
      len(res.items) == 4 and res.total == 4)

# -- the shared header set ----------------------------------------------------
h = plex_http.plex_headers("tok")
check("the set names product, running version, client id and device",
      h["X-Plex-Product"] == "Curatarr" and h["X-Plex-Version"] == str(settings.VERSION)
      and h["X-Plex-Client-Identifier"] == settings.PLEX_CLIENT_ID
      and h["X-Plex-Device-Name"] == "Curatarr")
check("token and Accept are added when given, not otherwise",
      h["X-Plex-Token"] == "tok" and h["Accept"] == "application/json"
      and "X-Plex-Token" not in plex_http.plex_headers()
      and "Accept" not in plex_http.plex_headers(accept=None))
check("a given client id wins (the setup wizard's own)",
      plex_http.plex_headers(client_id="wiz-1")["X-Plex-Client-Identifier"] == "wiz-1")
check("extra headers are merged in",
      plex_http.plex_headers("t", extra={"X-Plex-Container-Size": "1"})["X-Plex-Container-Size"] == "1")

s = Server(3)
run(listing(s))
sent = {k.lower(): v for k, v in s.calls[0][2].items()}
check("a paged request carries the identification set on the wire",
      sent["x-plex-product"] == "Curatarr" and sent["x-plex-token"] == "tok"
      and sent["x-plex-client-identifier"] == settings.PLEX_CLIENT_ID)

from src.routers import auth as auth_router  # noqa: E402
from src.services.media_server import plex_connect  # noqa: E402

check("the plex.tv sign-in and the wizard use the same set",
      auth_router._plex_headers("c1")["X-Plex-Version"] == str(settings.VERSION)
      and plex_connect.headers("c1", "t")["X-Plex-Product"] == "Curatarr"
      and plex_connect.headers("c1", "t")["X-Plex-Client-Identifier"] == "c1")

# -- the adapter walks with the same rules ----------------------------------
s = Server(1100, report_total=True)
adapter = PlexAdapter("http://plex.invalid", "tok", transport=httpx.MockTransport(s.handler))


async def walk():
    lib = Library(key="1", title="Movies", kind="movie")
    return [it async for it in adapter.items(lib, kinds=("movie",))]


out = run(walk())
check("the adapter's library walk reads every page", len(out) == 1100 and len(s.calls) == 3)
check("and sends the shared identification set",
      all({k.lower(): v for k, v in c[2].items()}["x-plex-product"] == "Curatarr" for c in s.calls))
check("the adapter's own headers are the shared set too",
      adapter._headers()["X-Plex-Version"] == str(settings.VERSION))

# -- the sync's big listings go through the pager -------------------------------
# A history listing as orphan_repair reads it: three pages, none dropped.
from src.services import orphan_repair  # noqa: E402

pages = []


def history(request):
    if request.url.path == "/library/sections":
        return httpx.Response(200, json={"MediaContainer": {"Directory": []}})
    start = int(request.headers["x-plex-container-start"])
    size = int(request.headers["x-plex-container-size"])
    pages.append(start)
    rows = [{"ratingKey": str(i), "librarySectionID": 77, "type": "movie", "title": f"Film {i}",
             "viewedAt": 1700000000 + i, "accountID": 1} for i in range(start, min(start + size, 1200))]
    return httpx.Response(200, json={"MediaContainer": {"totalSize": 1200, "Metadata": rows}})


_real_client = httpx.AsyncClient


def _mock_client(*a, **kw):
    kw["transport"] = httpx.MockTransport(history)
    return _real_client(*a, **kw)


orphan_repair.httpx.AsyncClient = _mock_client
settings.PLEX_URL = "http://plex.invalid"
from pydantic import SecretStr  # noqa: E402
settings.PLEX_TOKEN = SecretStr("tok")
conn = app_db()
try:
    found = run(orphan_repair.detect_orphaned_sections())
finally:
    orphan_repair.httpx.AsyncClient = _real_client
check("orphan detection reads the whole history, paged",
      pages == [0, 500, 1000] and found and found[0]["count"] == 1200)

check.done()
