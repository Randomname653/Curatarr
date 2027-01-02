"""The SoulSync→Lidarr catalog sync feeds its custodian Activity card while
it runs: one message per SoulSync page, the compare loop as done/of every
250 artists, one step per queued refresh, then the run's tallies. The sync
runs for real; SoulSync, Lidarr and the tombstone read are faked.

    python tests/test_catalog_sync_progress.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

from _checks import real_state

import src.services.arr_client as arr_client
import src.services.music_catalog_sync as mcs
import src.services.soulsync_client as sc
from src.services.i18n import num, spec
from src.services.task_monitor import task_monitor

real_state()

CARD = object()
updates: list = []


def _update(task, message=None, **kw):
    updates.append((task, message, kw))


def _artists(n, start=0):
    return [{"name": f"Artist {i:04d}", "musicbrainz_id": f"mb-{i}", "album_count": 1}
            for i in range(start, start + n)]


SCENARIO: dict = {}


async def _pages(page=1, limit=100):
    pages = SCENARIO["pages"]
    if page > len(pages):
        return None
    return {"artists": pages[page - 1],
            "pagination": {"has_next": page < len(pages)}}


class FakeLidarr:
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

    async def get_artists(self):
        return SCENARIO["lidarr"]

    async def add_artist(self, **kw):
        return {"id": 9000 + int(kw["mbid"].split("-")[1])}

    async def refresh_artist(self, artist_id):
        return {"id": 1}


real = (task_monitor.update, sc._configured, sc.list_artists_page,
        arr_client._get_arr_url_key, arr_client._make_client, arr_client._read_defaults,
        mcs.music_tombstones)
task_monitor.update = _update
sc._configured = lambda: True
sc.list_artists_page = _pages
arr_client._get_arr_url_key = lambda svc: ("http://lidarr", "key")
arr_client._make_client = lambda svc, url, key: FakeLidarr()
arr_client._read_defaults = lambda svc: {"root_folder_path": "/music",
                                         "quality_profile_id": 1,
                                         "metadata_profile_id": 1}
mcs.music_tombstones = lambda: (set(), set())


def _run(pages, lidarr, task=CARD):
    SCENARIO.update(pages=pages, lidarr=lidarr)
    updates.clear()
    result = asyncio.run(mcs.sync_soulsync_to_lidarr(task=task))
    return result, list(updates)


def _keyed(ups, key):
    return [(msg, kw) for _, msg, kw in ups
            if isinstance(msg, dict) and msg.get("i18n") == key]


# ── a small catalogue: 2 pages, 1 known artist, 2 file-less ones, 1 new ──────
known = [{"id": 11, "artistName": "Artist 0000", "foreignArtistId": "mb-0",
          "statistics": {"trackFileCount": 5, "albumCount": 1}},
         {"id": 22, "artistName": "Artist 0001", "foreignArtistId": "mb-1",
          "statistics": {"trackFileCount": 0, "albumCount": 1}},
         {"id": 33, "artistName": "Artist 0002", "foreignArtistId": "mb-2",
          "statistics": {"trackFileCount": 0, "albumCount": 1}}]
res, ups = _run([_artists(3), _artists(1, start=3)], known)

check("every update goes to the run's own card", ups and all(t is CARD for t, _, _ in ups))
check("one fetching message per SoulSync page, with the page and the artists so far",
      [m for m, _ in _keyed(ups, "task.mcs.fetching")]
      == [spec("task.mcs.fetching", page=1, n=num(0)),
          spec("task.mcs.fetching", page=2, n=num(3))])
check("...a page fetch sets no processed/total (the size is not known yet)",
      all(kw == {} for _, kw in _keyed(ups, "task.mcs.fetching")))
check("the Lidarr load names the catalogue size, without a bar",
      _keyed(ups, "task.mcs.loading_lidarr")
      == [(spec("task.mcs.loading_lidarr", n=num(4)), {})])
check("a small catalogue gets one compare step: 0 of all artists",
      _keyed(ups, "task.mcs.comparing")
      == [(spec("task.mcs.comparing", done=num(0), of=num(4), added=0, failed=0),
           {"processed": 0, "total": 4})])
check("one refresh step per queued refresh, counted before it runs, ON TOP of the compared "
      "artists (one count: a second one from 0 sent the bar back)",
      _keyed(ups, "task.mcs.refreshing")
      == [(spec("task.mcs.refreshing", done=i, of=3), {"processed": 4 + i, "total": 4 + 3})
          for i in range(3)]
      and res["refreshes_queued"] == 3)
check("the run closes with its tallies",
      ups[-1][1] == spec("task.mcs.done", added=1, failed=0, refreshed=3, mismatches=2)
      and ups[-1][2] == {})
check("the steps come in phase order",
      [m["i18n"] for _, m, _ in ups]
      == ["task.mcs.fetching"] * 2 + ["task.mcs.loading_lidarr", "task.mcs.comparing"]
      + ["task.mcs.refreshing"] * 3 + ["task.mcs.done"])

# ── a large catalogue: the compare loop ticks every 250 artists ──────────────
big = _artists(600)
res, ups = _run([big[:200], big[200:400], big[400:]],
                [{"id": i + 1, "artistName": a["name"], "foreignArtistId": a["musicbrainz_id"],
                  "statistics": {"trackFileCount": 1, "albumCount": 1}} for i, a in enumerate(big)])
check("a large catalogue walks every page",
      [m["vars"]["page"] for m, _ in _keyed(ups, "task.mcs.fetching")] == [1, 2, 3]
      and res["soulsync_artists"] == 600)
check("the compare loop ticks at 0, 250 and 500 of 600",
      [kw for _, kw in _keyed(ups, "task.mcs.comparing")]
      == [{"processed": p, "total": 600} for p in (0, 250, 500)])
check("...and its message counts the same position",
      [(m["vars"]["done"], m["vars"]["of"]) for m, _ in _keyed(ups, "task.mcs.comparing")]
      == [(num(p), num(600)) for p in (0, 250, 500)])
check("nothing to refresh -> no refresh step",
      _keyed(ups, "task.mcs.refreshing") == [] and res["refreshes_queued"] == 0)

# ── a refresh queue longer than the per-run cap ──────────────────────────────
empty = [{"id": 100 + i, "artistName": a["name"], "foreignArtistId": a["musicbrainz_id"],
          "statistics": {"trackFileCount": 0, "albumCount": 1}}
         for i, a in enumerate(_artists(20))]
res, ups = _run([_artists(20)], empty)
steps = _keyed(ups, "task.mcs.refreshing")
check("a capped refresh queue counts against the cap, not the backlog",
      len(steps) == mcs._REFRESH_CAP_PER_RUN
      and all(kw["total"] == 20 + mcs._REFRESH_CAP_PER_RUN for _, kw in steps)
      and [kw["processed"] for _, kw in steps] == [20 + i for i in range(mcs._REFRESH_CAP_PER_RUN)]
      and res["refresh_backlog"] == 20 - mcs._REFRESH_CAP_PER_RUN)

# ── no card, or a card that fails ────────────────────────────────────────────
res, ups = _run([_artists(3)], known, task=None)
check("a manual run (no task) touches no card and still syncs",
      ups == [] and res["soulsync_artists"] == 3 and res["refreshes_queued"] == 2)


def _broken(*a, **k):
    raise RuntimeError("card store down")


task_monitor.update = _broken
try:
    SCENARIO.update(pages=[_artists(3)], lidarr=known)
    res = asyncio.run(mcs.sync_soulsync_to_lidarr(task=CARD))
finally:
    task_monitor.update = _update
check("a failing card update never stops the sync",
      res["ok"] and res["soulsync_artists"] == 3 and res["refreshes_queued"] == 2)

(task_monitor.update, sc._configured, sc.list_artists_page,
 arr_client._get_arr_url_key, arr_client._make_client, arr_client._read_defaults,
 mcs.music_tombstones) = real
check.done()
