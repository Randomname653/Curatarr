"""Plex technical profiles: the whole-library walk behind size-outlier norms.

Pins the parsers (resolution buckets, Guid ids, the Media/Part/Stream tree)
and one full ``sync_tech_profiles`` run against a fake Plex: the
MediaTechProfile rows it writes, its answer, the 12-hour rate limit and
the missing-token error.

    python tests/test_plex_tech_profiles.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import types
from datetime import datetime, timedelta

conn = app_db()

from src.database.models import LibraryConfig, MediaTechProfile  # noqa: E402
from src.services import plex_tech_profiles as tp  # noqa: E402

print("-- resolution buckets --")
check.table("videoResolution -> class bucket", [
    ("4k", "4k", "4k"), ("2160p", "2160p", "4k"), ("1080 upper", "1080I", "1080"),
    ("720p", "720p", "720"), ("sd", "SD", "sd"), ("576", "576", "sd"), ("360", "360", "sd"),
    ("empty", "", None), ("None", None, None), ("unknown kept", " 8k ", "8k"),
], tp._res_bucket)

print("\n-- Guid ids --")
check("tmdb and tvdb ints, query stripped, junk ignored",
      tp._parse_guids({"Guid": [{"id": "imdb://tt1"}, {"id": "tmdb://800124?lang=en"},
                                {"id": "tvdb://abc"}, {"id": "tvdb://800123"}]})
      == {"tmdb_id": 800124, "tvdb_id": 800123})
check("no Guid -> both None", tp._parse_guids({}) == {"tmdb_id": None, "tvdb_id": None})

print("\n-- Media tree --")
check("no Media -> zeros, keeps item duration",
      tp._parse_media({"duration": 5000}) == {
          "size_bytes": 0, "primary_bytes": 0, "duration_ms": 5000, "resolution": None,
          "codec": None, "hdr": False, "audio": set(), "subs": set(), "versions": 0})
two = {"duration": 100, "Media": [
    {"videoResolution": "1080", "videoCodec": "H264", "duration": 7_000_000,
     "Part": [{"size": 4_000, "file": "/m/Film.1080p.mkv",
               "Stream": [{"streamType": 2, "languageCode": "fra"}]}]},
    {"videoResolution": "4k", "videoCodec": "HEVC", "duration": 7_200_000,
     "Part": [{"size": 9_000, "file": "/m/Film.Bluray.REMUX.mkv",
               "Stream": [{"streamType": 1, "colorTrc": "smpte2084"},
                          {"streamType": 2, "languageCode": "eng"},
                          {"streamType": 2, "languageCode": "ger"},
                          {"streamType": 3, "languageCode": "eng"},
                          {"streamType": 3}]}]}]}
check("two versions: total size, primary = largest, its streams only",
      tp._parse_media(two) == {
          "size_bytes": 13_000, "primary_bytes": 9_000, "duration_ms": 7_200_000,
          "resolution": "4k", "codec": "hevc", "hdr": True, "audio": {"eng", "ger"},
          "subs": {"eng"}, "versions": 2, "remux": True})
check("HDR from videoDynamicRange, streams on the Media",
      tp._parse_media({"Media": [{"videoDynamicRange": "HDR10", "Part": [{"size": 1}],
                                  "Stream": [{"streamType": 1, "displayTitle": "x"}]}]})["hdr"] is True)
check("Dolby Vision from the display title",
      tp._parse_media({"Media": [{"Part": [{"size": 1, "Stream": [
          {"streamType": 1, "extendedDisplayTitle": "4K Dolby Vision"}]}]}]})["hdr"] is True)
check("SDR stays SDR, no file -> no remux",
      tp._parse_media({"Media": [{"videoDynamicRange": "SDR", "Part": [{}]}]}) == {"size_bytes": 0, "primary_bytes": 0, "duration_ms": 0, "resolution": None,
               "codec": None, "hdr": False, "audio": set(), "subs": set(), "versions": 1,
               "remux": False})

print("\n-- a full walk --")
MB = 1024 * 1024
SECTIONS = {
    ("1", "1"): [
        {"ratingKey": 101, "type": "movie", "title": "Film A", "addedAt": 1700000000,
         "Guid": [{"id": "tmdb://9001"}],
         "Media": [{"videoResolution": "1080", "videoCodec": "h264", "duration": 6_000_000,
                    "Part": [{"size": 600 * MB, "Stream": [{"streamType": 1, "colorTrc": "smpte2084"},
                                                           {"streamType": 2, "languageCode": "eng"}]}]}]},
        {"ratingKey": 102, "type": "movie", "title": "Film B", "Media": []},
    ],
    ("2", "4"): [
        {"ratingKey": 201, "type": "episode", "grandparentRatingKey": 200, "grandparentTitle": "Show S",
         "Media": [{"videoResolution": "720", "videoCodec": "hevc", "duration": 1_200_000,
                    "Part": [{"size": 100 * MB, "file": "/tv/s.remux.mkv",
                              "Stream": [{"streamType": 3, "languageCode": "spa"}]}]}]},
        {"ratingKey": 202, "grandparentRatingKey": 200, "grandparentTitle": "Show S",
         "Media": [{"videoResolution": "1080", "videoCodec": "hevc", "duration": 1_200_000,
                    "Part": [{"size": 140 * MB}]}]},
        {"ratingKey": 203, "parentRatingKey": 200,
         "Media": [{"videoResolution": "1080", "videoCodec": "hevc", "duration": 1_200_000,
                    "Part": [{"size": 160 * MB, "file": "/tv/s.REMUX.mkv"}]}]},
    ],
    ("2", "2"): [{"ratingKey": 200, "type": "show", "title": "Show S", "Guid": [{"id": "tvdb://7001"}, {"id": "tmdb://8001"}]}],
    ("3", "10"): [{"ratingKey": 301, "grandparentRatingKey": 300, "Media": []}],
}
calls: list = []


def _without_streams(item):
    """Plex leaves the streams out of a listing unless it is asked for them."""
    return {**item, "Media": [{**m, "Part": [{k: v for k, v in p.items() if k != "Stream"} for p in m.get("Part", [])]}
                              for m in item["Media"]]} if item.get("Media") else item


class _Resp:
    status_code = 200

    def __init__(self, items):
        self._items = items

    def json(self):
        return {"MediaContainer": {"Metadata": self._items}}


class _Client:
    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, headers=None, params=None):
        sec = url.rsplit("/sections/", 1)[1].split("/")[0]
        calls.append((sec, params["type"]))
        items = SECTIONS.get((sec, params["type"]), [])
        return _Resp(items if params.get("includeElements") == "Stream" else [_without_streams(i) for i in items])


with conn.get_db_session() as db:
    db.add_all([LibraryConfig(plex_section_key="1", plex_section_title="Films", plex_section_type="movie", media_category="movie"),
                LibraryConfig(plex_section_key="2", plex_section_title="TV", plex_section_type="show", media_category="show"),
                LibraryConfig(plex_section_key="3", plex_section_title="Music", plex_section_type="artist", media_category="music"),
                MediaTechProfile(plex_rating_key="999", media_type="movie", title="Gone")])
    db.commit()

from src.services import arr_ledger  # noqa: E402
from src.services.media_server import id_map  # noqa: E402
walked: list = []


async def _record(server, items, **kw):
    walked.append((server, len(items)))
    return {"added": 0, "updated": 0, "verified": 0}


async def _no_ledger(**kw):
    return True

id_map.record_walk = _record
arr_ledger.run_arr_ledger = _no_ledger
arr_ledger.covered = lambda: {}
real_settings = tp.settings
tp.httpx = types.SimpleNamespace(AsyncClient=_Client)
tp.settings = types.SimpleNamespace(effective_plex_url="http://plex", effective_plex_token="tok",
                                    PLEX_CLIENT_ID="test", MEDIA_SERVER_TYPE="plex")
out = asyncio.run(tp.sync_tech_profiles(force=True))
check("answer: profiles, items, pruned", out == {"profiles": 3, "items": 3, "pruned": 1})
check("music skipped by default, series ids from the show items",
      calls == [("1", "1"), ("2", "4"), ("2", "2")])
check("the id memory gets the typed items of the walk and the show items", walked == [("plex", 4)])


def rows():
    with conn.get_db_session() as db:
        return {r.plex_rating_key: (r.media_type, r.title, r.tmdb_id, r.tvdb_id, r.size_mb,
                                    r.duration_min, r.mb_per_min, r.resolution, r.codec, r.hdr,
                                    r.audio_langs, r.sub_langs, r.item_count, r.versions,
                                    r.redundant_mb, r.is_remux)
                for r in db.query(MediaTechProfile).all()}


got = rows()
check("film row: HDR and languages from the streams", got.get("101") == ("movie", "Film A", 9001, None, 600.0, 100.0, 6.0, "1080",
                                     "h264", True, "eng", None, 1, 1, 0.0, False))
check("empty film row: one version floor", got.get("102") == ("movie", "Film B", None, None, 0.0, 0.0,
                                                               None, None, None, False, None, None,
                                                               1, 1, 0.0, False))
check("series row: episodes summed, majority bucket, remux by majority",
      got.get("200") == ("show", "Show S", 8001, 7001, 400.0, 60.0, 6.67, "1080", "hevc", False,
                         None, "spa", 3, 1, 0.0, True))
check("the stale complete-category row is pruned", "999" not in got and len(got) == 3)
check("completeness recorded per section/type",
      tp._LAST_FETCH_COMPLETE[("1", "1")] is True and tp._LAST_FETCH_COMPLETE[("2", "2")] is True)

print("\n-- rate limit and config --")
check("within 12 h: skipped", asyncio.run(tp.sync_tech_profiles()).get("skipped") is True)
from src.services import app_state  # noqa: E402
app_state.set_datetime("last_tech_sync_at", datetime.utcnow() - timedelta(hours=13))
calls.clear()
again = asyncio.run(tp.sync_tech_profiles(include_music=True))
check("after 12 h it walks again, music when asked", ("3", "10") in calls and again["profiles"] == 4)
tp.settings = types.SimpleNamespace(effective_plex_url="", effective_plex_token="")
check("no token -> the i18n error", asyncio.run(tp.sync_tech_profiles(force=True))
      == __import__("src.services.i18n", fromlist=["error_of"]).error_of("err.plex.no_token"))
tp.settings = real_settings

check.done()
