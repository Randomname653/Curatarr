"""Data paths from the API audit: the anime-lists mapping picks
a series' first season, "Just arrived" reads the arr history past its first
page, and an arr's refusal of an add says what it is.

Every id, title and payload is invented.

    python tests/test_api_data_paths.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta

import httpx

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

# ── C2: the arr history, page by page ───────────────────────────────────────
print("\n-- arr recent imports --")
from src.routers import recommendations as recs  # noqa: E402

settings.SONARR_URL, settings.SONARR_API_KEY = "http://sonarr.test:8989", "sonarr-test-key"
now = datetime.utcnow()
asked: list = []


def page_of(page: int) -> list:
    # 250 imports a page: page 1 = today .. page 3 = 59 days back, page 4 past the window
    day = {1: 0, 2: 30, 3: 59, 4: 61, 5: 90}[page]
    return [{"eventType": 3, "seriesId": page * 1000 + i,
             "date": (now - timedelta(days=day, minutes=i)).isoformat() + "Z"} for i in range(250)]


def sonarr(request: httpx.Request) -> httpx.Response:
    p = dict(request.url.params)
    asked.append(p)
    page = int(p["page"])
    return httpx.Response(200, json={"page": page, "pageSize": 250, "totalRecords": 1250,
                                     "records": page_of(page) if page <= 5 else []})


_Real = httpx.AsyncClient


class _Mocked(_Real):
    def __init__(self, *a, **k):
        k.pop("verify", None)
        super().__init__(*a, transport=httpx.MockTransport(sonarr), **k)

httpx.AsyncClient = _Mocked
try:
    got = asyncio.run(recs._fetch_arr_recent_imports("sonarr", days=60))
finally:
    httpx.AsyncClient = _Real
check("the walk goes on past the first page", len(asked) >= 3)
check("... newest first", all(p.get("sortKey") == "date" and p.get("sortDirection") == "descending" for p in asked))
check("... and stops at the page that reaches past 60 days", len(asked) == 4 and asked[-1]["page"] == "4")
check("imports from all three pages inside the window are kept",
      len(got) == 750 and 1000 in got and 2000 in got and 3000 in got)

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
