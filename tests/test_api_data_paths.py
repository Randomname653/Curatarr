"""Data paths from the API audit: the anime-lists mapping picks
a series' first season, "Just arrived" reads the arr history by date, and an arr's refusal of an add says what it is.

Every id, title and payload is invented.

    python tests/test_api_data_paths.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta

from src.config import settings
from src.services.anime_mapping import _parse_xml

# ── C1: which AniDB entry stands for a TVDB series ──────────────────────────
print("\n-- anime-lists mapping --")
XML = """<anime-list>
  <anime anidbid="11" tvdbid="9001" defaulttvdbseason="0"><name>Specials</name></anime>
  <anime anidbid="12" tvdbid="9001" defaulttvdbseason="1"><name>First</name></anime>
  <anime anidbid="13" tvdbid="9001" defaulttvdbseason="2"><name>Second</name></anime>
  <anime anidbid="14" tvdbid="9001" defaulttvdbseason="1" episodeoffset="12"><name>Cour two</name></anime>
  <anime anidbid="21" tvdbid="9002" defaulttvdbseason="0"><name>OVA</name></anime>
  <anime anidbid="22" tvdbid="9002" defaulttvdbseason="a"><name>Whole</name></anime>
  <anime anidbid="31" tvdbid="9003" defaulttvdbseason="3"><name>Third</name></anime>
  <anime anidbid="32" tvdbid="9003" defaulttvdbseason="2"><name>Second</name></anime>
  <anime anidbid="41" tvdbid="9004" defaulttvdbseason="1"><name>A</name></anime>
  <anime anidbid="42" tvdbid="9004" defaulttvdbseason="1"><name>B</name></anime>
  <anime anidbid="51" tvdbid="unknown" defaulttvdbseason="1"><name>Movie</name></anime>
</anime-list>"""
m = _parse_xml(XML)
check("season 1 from its first episode wins over specials, season 2 and a later cour",
      m.tvdb_to_anidb[9001] == 12)
check("absolute numbering beats the specials", m.tvdb_to_anidb[9002] == 22)
check("without a season 1, the earliest season", m.tvdb_to_anidb[9003] == 32)
check("a tie keeps the earlier entry", m.tvdb_to_anidb[9004] == 41)
check("every entry still maps back to its series",
      all(m.anidb_to_tvdb[a] == 9001 for a in (11, 12, 13, 14)) and m.total_entries == 10)

# ── C2: the arr history since a date ───────────────────────────────────────
print("\n-- arr recent imports --")
from src.services import deletion_candidates as dc  # noqa: E402

settings.SONARR_URL, settings.SONARR_API_KEY = "http://sonarr.test:8989", "sonarr-test-key"
now = datetime.utcnow()
asked: list = []


async def sonarr(self, method, endpoint, params=None, **kw):
    asked.append((endpoint, dict(params)))
    # 1,000 imports, one every two hours: a page of 250 would end after three weeks
    return [{"eventType": "downloadFolderImported", "seriesId": 1000 + i,
             "date": (now - timedelta(hours=2 * i, minutes=1)).isoformat() + "Z"} for i in range(1000)]


import src.services.arr_client as ac  # noqa: E402

_Real = ac.MediaService.request
ac.MediaService.request = sonarr
try:
    got = asyncio.run(dc.fetch_arr_recent_imports("sonarr", days=60))
finally:
    ac.MediaService.request = _Real
check("one question for the whole window", len(asked) == 1 and asked[0][0] == "/api/v3/history/since", asked)
check("every import inside the 60 days is kept, none before them", sorted(got) == list(range(1000, 1720)), len(got))

# ── C3: an arr's refusal of an add ──────────────────────────────────────────
print("\n-- arr add refusals --")
from src.routers.library import _add_error as _refusal  # noqa: E402
from src.services.arr_client import ArrHTTPError  # noqa: E402


def _add_error(service, e):
    """(status, English text) of the refusal (a UserError)."""
    u = _refusal(service, e)
    return u.status_code, u.detail


dup = ArrHTTPError(400, '[{"propertyName":"TvdbId","errorMessage":"This series has already been added",'
                        '"attemptedValue":9001}]')
check("a duplicate add is a 409 that says so", _add_error("sonarr", dup) == (409, "Sonarr already has this one"))
movie = ArrHTTPError(400, '[{"propertyName":"TmdbId","errorMessage":"This movie has already been added",'
                          '"errorCode":"MovieExistsValidator"}]')
check("Radarr's MovieExistsValidator too", _add_error("radarr", movie)[0] == 409)
check("a refused key says so", _add_error("lidarr", ArrHTTPError(401, "")) ==
      (502, "Lidarr rejected the API key (HTTP 401)"))
bad = ArrHTTPError(400, '[{"propertyName":"RootFolderPath","errorMessage":"Folder is not writable by user abc"}]')
check("another validation error is a 422 with the arr's own sentence",
      _add_error("radarr", bad) == (422, "Radarr refused the add: Folder is not writable by user abc"))
check("an outage stays a 502 without the body",
      _add_error("sonarr", ArrHTTPError(503, "<html>secret page</html>")) == (502, "Sonarr add failed (HTTP 503)"))
check("the error text the connection test reads is unchanged",
      str(ArrHTTPError(404, "x")) == "API error 404: x")

check.done()
