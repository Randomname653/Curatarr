"""The Discogs styles refresh feeds its custodian Activity card while it
streams the masters dump: an MB bar against the response's content-length
(a plain MB count when the size is unknown), every ~16 MB, with the masters
matched so far. The refresh runs for real on a stored (uncompressed) gzip
dump served by httpx's MockTransport; the index lookup and the library
artists are faked.

    python tests/test_discogs_stream_progress.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import gzip
import sqlite3
import tempfile
from pathlib import Path

import httpx

import src.services.discogs_offline as dg
from src.services.i18n import num, spec
from src.services.task_monitor import task_monitor

CARD = object()
MB = 1 << 20
updates: list = []


async def _no_artists(*a, **k):
    return {}


dg._artists_after = _no_artists   # the masters stream's own cadence; the artists file has its test


def _update(task, message=None, **kw):
    updates.append((task, message, kw))


def _master(i: int, artist: bytes, pad: int = 0) -> bytes:
    return (b'<master id="%d"><artist><id>1</id><name>%s</name></artist>'
            b"<title>T%d%s</title><year>2001</year><genre>Electronic</genre>"
            b"<style>Ambient</style></master>" % (i, artist, i, b"x" * pad))


# ~40 MB of masters, one library artist's master after every stranger's
# 60 KB one, so matches arrive all through the stream (also in its first
# 512 KB chunk). Stored, not deflated: the compressed size is the stream size.
_xml = b"<masters>" + b"".join(
    _master(2 * i, b"Artist Y") + _master(2 * i + 1, b"Stranger", pad=60_000)
    for i in range(700)) + b"</masters>"
PAYLOAD = gzip.compress(_xml, compresslevel=0)
TOTAL_MB = len(PAYLOAD) >> 20

TMP = Path(tempfile.mkdtemp())
real_client = httpx.AsyncClient
SCENARIO: dict = {}


async def _body():
    for i in range(0, len(PAYLOAD), 1 << 16):
        yield PAYLOAD[i:i + (1 << 16)]


def _route(request):
    headers = SCENARIO.get("headers")
    if headers is None:
        return httpx.Response(200, content=PAYLOAD)      # sets content-length
    return httpx.Response(200, headers=headers, content=_body())


saved = (dg.STYLES_DB_PATH, dg._latest_masters_key, dg._library_artists,
         dg._gaming, httpx.AsyncClient, task_monitor.update)
dg._latest_masters_key = lambda: "discogs_masters.xml.gz"
dg._library_artists = lambda: {"artist y": (set(), set())}
dg._gaming = lambda: False
httpx.AsyncClient = lambda **kw: real_client(
    **{k: v for k, v in kw.items() if k != "verify"},
    transport=httpx.MockTransport(_route))
task_monitor.update = _update


def _run(name, task=CARD, headers=None):
    SCENARIO["headers"] = headers
    dg.STYLES_DB_PATH = TMP / f"{name}.db"
    updates.clear()
    result = asyncio.run(dg.refresh_discogs_styles(force=True, task=task))
    return result, list(updates)


def _styles(name):
    con = sqlite3.connect(str(TMP / f"{name}.db"))
    try:
        return con.execute("SELECT styles FROM artist_styles "
                           "WHERE artist_norm='artist y'").fetchone()
    finally:
        con.close()


try:
    check("the fixture is a ~40 MB dump (three 16 MB report windows)",
          40 <= TOTAL_MB < 48)

    # ── known size: an MB bar against content-length ────────────────────────
    res, ups = _run("sized")
    check("the run itself completes: every library master matched",
          res.get("matched_masters") == 700 and _styles("sized") is not None)
    check("every update goes to the run's own card",
          ups and all(t is CARD for t, _, _ in ups))
    check("one update every 16 MB from the first chunk on: 0, 16, 32 MB read",
          [kw.get("processed") for _, _, kw in ups] == [0, 16, 32])
    check("...each against the content-length in MB",
          all(kw == {"processed": kw["processed"], "total": TOTAL_MB}
              for _, _, kw in ups))
    check("the message is the 'of' variant with read MB, total MB and masters so far",
          [m["i18n"] for _, m, _ in ups] == ["task.discogs.streaming_of"] * 3
          and all(m["vars"]["mb"] == num(kw["processed"])
                  and m["vars"]["total"] == num(TOTAL_MB)
                  for _, m, kw in ups))
    _ns = [m["vars"]["n"]["num"] for _, m, _ in ups]
    check("the first report comes before the first chunk is scanned (0 masters)",
          _ns[0] == 0)
    check("...later reports count the masters matched so far",
          0 < _ns[1] < _ns[2] < 700)
    check("the first update is exactly the spec the card renders",
          ups[0][1] == spec("task.discogs.streaming_of", mb=num(0),
                            total=num(TOTAL_MB), n=num(0)))

    # ── unknown size: a plain MB count, no bar ──────────────────────────────
    res2, ups2 = _run("unsized", headers={})
    check("without content-length: same cadence, total 0 (no bar)",
          res2.get("matched_masters") == 700
          and [kw for _, _, kw in ups2]
          == [{"processed": p, "total": 0} for p in (0, 16, 32)])
    check("...and the plain 'streaming' message",
          [m["i18n"] for _, m, _ in ups2] == ["task.discogs.streaming"] * 3)

    res3, ups3 = _run("garbled", headers={"content-length": "many"})
    check("an unreadable content-length counts as unknown, the stream goes on",
          res3.get("matched_masters") == 700
          and [m["i18n"] for _, m, _ in ups3] == ["task.discogs.streaming"] * 3
          and all(kw["total"] == 0 for _, _, kw in ups3))

    # ── no card, failing card ───────────────────────────────────────────────
    res4, ups4 = _run("no_card", task=None)
    check("without a card: no updates, same result",
          ups4 == [] and res4.get("matched_masters") == 700)


    def _boom(task, message=None, **kw):
        updates.append((task, message, kw))
        raise RuntimeError("card store down")


    task_monitor.update = _boom
    res5, ups5 = _run("failing_card")
    task_monitor.update = _update
    check("a failing card update never stops the stream or the rebuild",
          len(ups5) == 3 and res5.get("matched_masters") == 700
          and _styles("failing_card") is not None)
finally:
    (dg.STYLES_DB_PATH, dg._latest_masters_key, dg._library_artists,
     dg._gaming, httpx.AsyncClient, task_monitor.update) = saved

check.done()
