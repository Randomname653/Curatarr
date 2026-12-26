"""What the deletion candidates read from Radarr, Sonarr and Lidarr, edge by
edge: test_arr_listing_fetch drives the same functions over a real server.

  * listings: one cache per service with its age limit, what stands in when
    the arr fails or refuses, what sync_health hears, and the log lines
  * import history: which events and dates count, where the paging stops,
    and unknown (None) against nothing imported ({})

The arrs are faked at the client; every URL, key and title is invented.

    python tests/test_deletion_candidate_sources.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from src.config import settings
from src.services import arr_client as ac
import src.services.deletion_candidates as dc

LOG: list = []


class _Lines(logging.Handler):
    def emit(self, record):
        LOG.append((record.levelname, re.sub(r"\(\d+s old\)", "(Ns old)", record.getMessage())))


_level = dc.logger.level
dc.logger.addHandler(_Lines(logging.DEBUG))
dc.logger.setLevel(logging.DEBUG)

_ARRS = {"radarr": "http://radarr.test", "sonarr": "http://sonarr.test", "lidarr": "http://lidarr.test"}


def configure(*names):
    for n, url in _ARRS.items():
        setattr(settings, f"{n.upper()}_URL", url if n in names else "")
        setattr(settings, f"{n.upper()}_API_KEY", f"{n}-key" if n in names else "")


# ── listings ─────────────────────────────────────────────────────────────────
ANSWER: dict = {}     # endpoint -> (status, body) or an exception
ASKED: list = []
HEALTH: list = []
PATH = {"radarr": "/api/v3/movie", "sonarr": "/api/v3/series", "lidarr": "/api/v1/artist"}
CLIENT = {"radarr": ac.RadarrClient, "sonarr": ac.SonarrClient, "lidarr": ac.LidarrClient}
CATEGORY = {"radarr": "movie", "sonarr": "show", "lidarr": "music"}
BODY = {
    "radarr": [{"id": 1, "title": "Film A", "hasFile": True, "sizeOnDisk": 0},
               {"id": 2, "title": "Film B", "hasFile": True, "sizeOnDisk": 1048576}],
    "sonarr": [{"id": 1, "title": "Show A", "statistics": None},
               {"id": 2, "title": "Show B", "statistics": {"sizeOnDisk": 1048576}}],
    "lidarr": [{"id": 1, "artistName": "Artist A", "statistics": {}},
               {"id": 2, "artistName": "Artist B", "statistics": {"sizeOnDisk": 1048576}}],
}


async def fake_get(client, endpoint, timeout):
    ASKED.append((type(client), client.base_url, client.api_key, endpoint, timeout))
    got = ANSWER[endpoint]
    if isinstance(got, Exception):
        raise got
    return got


async def fake_health(fn, *args):
    HEALTH.append((fn.__name__, *args))


async def fake_plex_music():
    ASKED.append("plex music")
    return [{"title": "Artist P", "category": "music"}, {"title": "Odd one", "category": "movie"}]


def listing(category=None, cache=None):
    """Run the listing against ANSWER; ``cache`` None keeps what is cached."""
    if cache is not None:
        dc._ARR_CACHE.clear()
        dc._ARR_CACHE.update(cache)
    for seen in (ASKED, HEALTH, LOG):
        seen.clear()
    return asyncio.run(dc._fetch_arr_candidates(category))


def titles(items):
    return [i["title"] for i in items]


_real = (dc._arr_get, dc._health, dc._plex_music_candidates)
dc._arr_get, dc._health, dc._plex_music_candidates = fake_get, fake_health, fake_plex_music
budget, settings.ARR_LISTING_TIMEOUT_S = settings.ARR_LISTING_TIMEOUT_S, 77

for svc, path in PATH.items():
    print(f"-- {svc} listing --")
    name, cat = svc.capitalize(), CATEGORY[svc]
    configure(svc)
    old = {svc: {"items": [{"title": "Old", "category": cat}], "at": time.monotonic() - 301}}
    ANSWER[path] = (200, BODY[svc])

    before = time.monotonic()
    got = listing(cat, cache={})
    check(f"{svc}: asks its own client for the full listing with the listing budget",
          ASKED == [(CLIENT[svc], _ARRS[svc], f"{svc}-key", path, 77.0)], ASKED)
    check(f"{svc}: both items, the empty one at size 0",
          [(i["arr_id"], i["size_mb"], i["service"]) for i in got] == [(1, 0, svc), (2, 1.0, svc)], got)
    check(f"{svc}: a good answer reaches sync_health", HEALTH == [("ok", svc)])
    check(f"{svc}: the cache holds the items and their time",
          dc._ARR_CACHE[svc]["items"] == got and before <= dc._ARR_CACHE[svc]["at"] <= time.monotonic())
    said = ("DEBUG", "Radarr: cached 2 items") if svc == "radarr" else (
        "INFO", f"{name}: cached 2 items (1 with size 0 — kept, won't score on size)")
    check(f"{svc}: the size-0 count is logged for series and artists", LOG == [said], LOG)

    again = listing(cat)
    check(f"{svc}: a second read comes from the cache",
          again == got and ASKED == [] and HEALTH == []
          and LOG == [("DEBUG", f"{name}: serving 2 items from cache (Ns old)")], LOG)
    listing(cat, cache={svc: {**old[svc], "at": time.monotonic() - 290}})
    check(f"{svc}: still fresh short of five minutes", ASKED == [])
    check(f"{svc}: asked again after five minutes", titles(listing(cat, cache=old)) != ["Old"] and len(ASKED) == 1)

    ANSWER[path] = (200, BODY[svc][1:])
    listing(cat, cache={})
    check(f"{svc}: no size-0 item, a plain line", LOG == [("DEBUG", f"{name}: cached 1 items")], LOG)
    ANSWER[path] = (200, [])
    check(f"{svc}: an empty library is an answer, not a failure",
          listing(cat, cache=old) == [] and HEALTH == [("ok", svc)] and dc._ARR_CACHE[svc]["items"] == [])

    ANSWER[path] = (503, None)
    check(f"{svc}: 5xx, the last listing stands in", titles(listing(cat, cache=old)) == ["Old"])
    check(f"{svc}: ... counted and logged",
          HEALTH == [("failed", svc, f"{path} returned HTTP 503")]
          and LOG == [("WARNING", f"{name}: {path} returned HTTP 503 — falling back to stale cache (Ns old)")], LOG)
    check(f"{svc}: ... and it stays as old as it was", dc._ARR_CACHE[svc] is old[svc])
    refused = ("WARNING", f"{name}: {path} returned HTTP %d — no candidates from it this cycle "
                          "(check URL / API key)")
    check(f"{svc}: 5xx and nothing cached, no candidates",
          listing(cat, cache={}) == [] and LOG == [(refused[0], refused[1] % 503)], LOG)
    ANSWER[path] = (401, None)
    check(f"{svc}: 4xx, no candidates though a listing is cached",
          listing(cat, cache=old) == [] and LOG == [(refused[0], refused[1] % 401)]
          and HEALTH == [("failed", svc, f"{path} returned HTTP 401")], LOG)

    # Lidarr's line names the exception class: a timeout has no text of its own.
    lidarr = svc == "lidarr"
    for err, line, note in (
            (ConnectionError("gone"), "ConnectionError: gone" if lidarr else "gone", "ConnectionError: gone"),
            (TimeoutError(), "TimeoutError: " if lidarr else "", "TimeoutError: ")):
        ANSWER[path] = err
        check(f"{svc}: {type(err).__name__}, the last listing stands in", titles(listing(cat, cache=old)) == ["Old"])
        check(f"{svc}: ... logged and counted",
              len(LOG) == 2 and LOG[0][1].startswith(f"{name} fetch failed: {line}")
              and LOG[1] == ("WARNING", f"{name}: falling back to stale cache (Ns old)")
              and HEALTH == [("failed", svc, note)], (LOG, HEALTH))
        check(f"{svc}: ... nothing cached, no candidates", listing(cat, cache={}) == [] and len(LOG) == 1)
    for body in (None, [None]):
        ANSWER[path] = (200, body)
        check(f"{svc}: an answer it cannot read ({body}) counts as no answer",
              titles(listing(cat, cache=old)) == ["Old"] and [h[0] for h in HEALTH] == ["failed"]
              and dc._ARR_CACHE[svc] is old[svc], HEALTH)

    configure()
    setattr(settings, f"{svc.upper()}_URL", _ARRS[svc])
    listing(cat, cache={})
    check(f"{svc}: an address without a key is not asked", ASKED == (["plex music"] if lidarr else []), ASKED)

print("-- all services --")
configure(*_ARRS)
for svc, path in PATH.items():
    ANSWER[path] = (200, BODY[svc])
check("Radarr, Sonarr, Lidarr, in this order",
      [i["plex_rating_key"] for i in listing(cache={})]
      == [f"{s}:{n}" for s in PATH for n in (1, 2)] and [a[3] for a in ASKED] == list(PATH.values()))
for cat, want in (("movie", ["radarr"]), ("show", ["sonarr"]), ("anime", ["sonarr"]), ("music", ["lidarr"])):
    listing(cat, cache={})
    check(f"{cat} asks {want[0]} only", [a[3] for a in ASKED] == [PATH[w] for w in want], ASKED)
_clock, dc.time = dc.time, SimpleNamespace(monotonic=lambda: 5.0)
check("just after boot an empty cache is not a fresh one", len(listing(cache={})) == 6 and len(ASKED) == 3)
dc.time = _clock
ANSWER[PATH["sonarr"]] = ConnectionError("gone")
check("one arr down leaves the other two", [i["service"] for i in listing(cache={})]
      == ["radarr", "radarr", "lidarr", "lidarr"] and HEALTH[1][:2] == ("failed", "sonarr"))
ANSWER[PATH["sonarr"]] = (200, BODY["sonarr"])
configure("radarr")
check("without Lidarr the media server's index gives the music",
      titles(listing(cache={})) == ["Film A", "Film B", "Artist P", "Odd one"] and ASKED[-1] == "plex music")
check("... filtered to the category asked for", titles(listing("music")) == ["Artist P"])
check("... and not asked for films", listing("movie") and "plex music" not in ASKED)

dc._arr_get, dc._health, dc._plex_music_candidates = _real
settings.ARR_LISTING_TIMEOUT_S = budget
dc._ARR_CACHE.clear()

# ── import history ───────────────────────────────────────────────────────────
NOW = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
PAGES: list = []      # one answer per page: a body or an exception
CALLS: list = []


def ago(**kw) -> datetime:
    return NOW - timedelta(**kw)


async def fake_request(self, method, endpoint, **kw):
    CALLS.append((type(self), self.base_url, self.api_key, method, endpoint, kw))
    got = PAGES[min(len(CALLS), len(PAGES)) - 1]
    if isinstance(got, Exception):
        raise got
    return got


def history(svc, *pages, **kw):
    CALLS.clear()
    LOG.clear()
    PAGES[:] = pages
    real, ac.MediaService.request = ac.MediaService.request, fake_request
    try:
        return asyncio.run(dc._fetch_arr_recent_imports(svc, **kw))
    finally:
        ac.MediaService.request = real


def full_page(first_id, date, field="movieId"):
    return [{"eventType": 3, field: first_id + i, "date": date} for i in range(250)]


configure(*_ARRS)
for svc, path, field, event, other in (
        ("sonarr", "/api/v3/history", "seriesId", "downloadFolderImported", "trackFileImported"),
        ("radarr", "/api/v3/history", "movieId", "downloadFolderImported", "trackFileImported"),
        ("lidarr", "/api/v1/history", "artistId", "trackFileImported", "downloadFolderImported")):
    print(f"-- {svc} history --")
    d1, d2 = ago(days=1), ago(days=2)
    got = history(svc, {"totalRecords": 9, "records": [
        {"eventType": 3, field: 1, "date": f"{d2.isoformat()}Z"},
        {"eventType": event, field: 2, "date": f"{d1.isoformat()}Z"},
        {"eventType": other, field: 3, "date": f"{d1.isoformat()}Z"},
        {"eventType": 1, field: 4, "date": f"{d1.isoformat()}Z"},
        {"eventType": 3, "otherId": 5, "date": f"{d1.isoformat()}Z"},
        {"eventType": 3, field: 1, "date": f"{d1.isoformat()}Z"},
        {"eventType": 3, field: 1, "date": f"{d2.isoformat()}Z"},
    ]})
    check(f"{svc}: the import event as number or name, its own id field, the latest date",
          got == {1: d1.isoformat(), 2: d1.isoformat()}, got)
    check(f"{svc}: one GET on its own client", CALLS == [(CLIENT[svc], _ARRS[svc], f"{svc}-key", "GET", path, {
        "params": {"pageSize": 250, "page": 1, "eventType": 3, "sortKey": "date", "sortDirection": "descending"},
        "timeout": 30, "max_timeout_retries": 0})], CALLS)
    check(f"{svc}: the summary line", LOG == [(
        "INFO", f"[deletions] {svc} recent-imports map: 2 items active in last 60d "
                f"(scanned 7 records, 5 matched eventType={event}/3)")], LOG)

print("-- history dates --")


def one(date, **kw):
    return history("radarr", {"records": [{"eventType": 3, "movieId": 7, "date": date}]}, **kw)


day = ago(days=1).isoformat()
check.table("the date is kept as the arr wrote it, without its zone", [
    ("Z", f"{day}Z", {7: day}),
    ("an offset", f"{day}+02:00", {7: day}),
    ("no zone", day, {7: day}),
    ("unreadable", "soon", {}),
    ("a number", 20260101, {}),
    ("empty", "", {}),
    ("missing", None, {}),
], one)
check("inside the window asked for", one(ago(days=9).isoformat(), days=10) != {})
check("outside it", one(ago(days=11).isoformat(), days=10) == {})
check("an id of 0 is no item", history("radarr", {"records": [{"eventType": 3, "movieId": 0, "date": day}]}) == {})

print("-- history paging --")
young, past = ago(days=1).isoformat(), ago(days=61).isoformat()
page = {"totalRecords": 99999, "records": full_page(1000, young)}
got = history("radarr", page, {"totalRecords": 99999, "records": full_page(2000, young)[:249]})
check("a short page is the last", len(CALLS) == 2 and len(got) == 499)
history("radarr", {"totalRecords": 500, "records": full_page(1000, young)})
check("stops when every record was read", len(CALLS) == 2)
history("radarr", {"records": full_page(1000, young)})
check("no total counts as all read", len(CALLS) == 1)
mixed = full_page(1000, young)
mixed[100]["date"] = past
got = history("radarr", {"totalRecords": 99999, "records": mixed})
check("stops at the page that reaches past the window, its young records stay", len(CALLS) == 1 and len(got) == 249)
history("radarr", {"totalRecords": 99999, "records": full_page(1000, "soon")})
check("a page without a readable date is the last", len(CALLS) == 1)
half = full_page(1000, young)
half[0]["date"] = "soon"
history("radarr", {"totalRecords": 99999, "records": half}, {"records": []})
check("one unreadable date does not end the walk", len(CALLS) == 2)
history("radarr", page)
check("never more than 40 pages", len(CALLS) == 40 and [c[5]["params"]["page"] for c in CALLS] == list(range(1, 41)))

print("-- history unknown or empty --")
check("no body is no imports", history("radarr", None) == {} and history("radarr", {"records": None}) == {})
check("a refused page makes the whole history unknown",
      history("radarr", page, ac.ArrHTTPError(502, "")) is None and LOG == [(
          "WARNING", "[deletions] radarr history → HTTP 502 — activity timestamps unknown this run")], LOG)
check("no answer, unknown", history("radarr", ConnectionError("gone")) is None and LOG == [(
    "WARNING", "[deletions] radarr history unreadable — activity timestamps unknown this run: "
               "ConnectionError('gone')")], LOG)
check("a service without a history is not asked", history("plex", page) == {} and CALLS == [])
for svc in _ARRS:
    configure(*(a for a in _ARRS if a != svc))
    check(f"{svc} not set up, not asked", history(svc, page) == {} and CALLS == [])
    setattr(settings, f"{svc.upper()}_URL", _ARRS[svc])
    check(f"{svc} without a key, not asked", history(svc, page) == {} and CALLS == [])

dc.logger.setLevel(_level)
check.done()
