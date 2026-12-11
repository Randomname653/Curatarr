"""Owner match overrides: the candidate search, the pin and the unpin, run
end to end on the app's own database and enrichment cache.

    python tests/test_match_override_routes.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from types import SimpleNamespace

conn = app_db()
from src.cache.metadata_cache import MetadataCache, _CACHE_VERSION  # noqa: E402
from src.config import settings  # noqa: E402
from src.database.models import (ArrEnrichmentStatus, EnrichmentFinding,  # noqa: E402
                                 EnrichmentStatus, MediaMatchOverride, User)
from src.routers import enrichment as en  # noqa: E402
from src.routers import library as lib  # noqa: E402
from src.services import kb_overview, media_enricher  # noqa: E402
from src.services.i18n import error_of, spec  # noqa: E402

with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="u1", plex_username="owner"))
    db.add(ArrEnrichmentStatus(service="sonarr", arr_id=5, category="anime",
                               title="Series P", tvdb_id=321, enriched=True,
                               error="Not found: year_mismatch"))
    db.add(EnrichmentStatus(plex_rating_key="sonarr:5", title="Series P Long",
                            media_category="anime", enriched=True, attempt_count=3,
                            error="Not found: year_mismatch",
                            sources_state=json.dumps({"_context": {"arr_year": 2004}})))
    db.add(EnrichmentFinding(plex_rating_key="sonarr:5", service="sonarr", arr_id=5,
                             kind="wrong_entity:year", status="pending"))
    db.commit()

KEYS = ["raw_prefetch:sonarr:5", "raw:anime:sonarr:5", "enriched:show:Series P",
        f"{_CACHE_VERSION}:enriched:anime:Series P Long", "raw:show:321",
        "raw:movie:sonarr:5"]   # the last one is another category: kept


def seed_cache():
    mc = MetadataCache()
    try:
        for k in KEYS:
            mc.conn.execute("INSERT OR REPLACE INTO api_cache (cache_key, response) "
                            "VALUES (?, '{}')", (k,))
        mc.conn.commit()
    finally:
        mc.close()


def cache_keys():
    mc = MetadataCache()
    try:
        return {r[0] for r in mc.conn.execute("SELECT cache_key FROM api_cache")}
    finally:
        mc.close()


invalidated = []
kb_overview.invalidate = lambda: invalidated.append(1)
owner = SimpleNamespace(id=1)


from src.routers.auth import require_admin  # noqa: E402
routes = {(r.path, m): r for r in en.router.routes for m in r.methods}
check.table("the three routes are mounted, each behind the admin gate", [
    ("candidates", "/match-candidates", "GET", True),
    ("pin", "/match-override", "POST", True),
    ("unpin", "/match-override/{service}/{arr_id}", "DELETE", True),
], lambda path, method: (path, method) in routes and any(
    d.call is require_admin for d in routes[(path, method)].dependant.dependencies))


def apply(payload):
    return en.apply_match_override(payload, user=owner)


# ── POST /match-override: validation ─────────────────────────────────────────
check.table("apply refuses a malformed request with its error code", [
    ("arr_id not a number", {"service": "sonarr", "arr_id": "x", "tmdb_id": 1}, "err.match.arr_id", {}, True),
    ("arr_id missing", {"service": "sonarr", "tmdb_id": 1}, "err.match.arr_id", {}, True),
    ("unknown service", {"service": "plex", "arr_id": 5, "tmdb_id": 1}, "err.match.service", {}, True),
    ("only empty ids", {"service": "sonarr", "arr_id": 5, "tmdb_id": "", "imdb_id": ""},
     "err.match.one_id", {}, True),
    ("empty exclusion list", {"service": "sonarr", "arr_id": 5, "rejected": []}, "err.match.one_id", {}, True),
    ("a pasted id that is not a number", {"service": "sonarr", "arr_id": 5, "tmdb_id": "abc"},
     "err.match.numeric", {"field": "tmdb_id"}, True),
    ("a second id field that is not a number", {"service": "sonarr", "arr_id": 5, "mal_id": "1x"},
     "err.match.numeric", {"field": "mal_id"}, True),
], lambda payload, key, vals: apply(payload) == {"success": False, **error_of(key, **vals)})
check("nothing was written by a refused request",
      not invalidated and "raw:anime:sonarr:5" not in cache_keys())

# ── positive pin ─────────────────────────────────────────────────────────────
seed_cache()
res = apply({"service": " Sonarr ", "arr_id": "5", "tmdb_id": "77", "imdb_id": " tt0001 ",
             "note": "the 2004 one"})
check("positive pin answers with the purge counts, the derived category and its text",
      res == {"success": True, "purged_cache_rows": 5, "status_rows_flipped": 2,
              "category": "anime", "message": spec("picker.pinned")}, res)
check("every key shape of the item is purged, another category's row is kept",
      cache_keys() == {"raw:movie:sonarr:5"}, cache_keys())
with conn.get_db_session() as db:
    row = db.query(MediaMatchOverride).filter_by(service="sonarr", arr_id=5).one()
    pin = (row.category, row.tmdb_id, row.imdb_id, row.note, row.created_by, row.title,
           row.rejected_ids)
    es = db.query(EnrichmentStatus).filter_by(plex_rating_key="sonarr:5").one()
    es_state = (es.enriched, es.enriched_at, es.error, es.attempt_count, es.next_retry_at)
    aes = db.query(ArrEnrichmentStatus).filter_by(service="sonarr", arr_id=5).one()
    aes_state = (aes.enriched, aes.enriched_at, aes.error)
    f = db.query(EnrichmentFinding).filter_by(plex_rating_key="sonarr:5").one()
    finding = (f.status, f.resolved_by, f.note)
check("the pin row carries the ids, the category from the item and the owner",
      pin == ("anime", 77, "tt0001", "the 2004 one", 1, None, None), pin)
check("both status tables start fresh",
      es_state == (False, None, None, 0, None) and aes_state == (False, None, None),
      (es_state, aes_state))
check("the item's pending finding closes as pinned by the owner",
      finding == ("resolved", 1, "pinned by the owner"), finding)
check("the KB cache is dropped once", len(invalidated) == 1)

# ── negative pins merge, the positive pin survives ──────────────────────────
apply({"service": "sonarr", "arr_id": 5, "rejected": [{"tmdb_id": 9}, {"mbid": "b"}],
       "title": "Series P (2004)"})
res = apply({"service": "sonarr", "arr_id": 5, "category": "show",
             "rejected": [{"tmdb_id": 8}, {"tmdb_id": 9}, {"mbid": "a"}]})
with conn.get_db_session() as db:
    row = db.query(MediaMatchOverride).filter_by(service="sonarr", arr_id=5).one()
    pin = (row.category, row.tmdb_id, row.title, row.note, json.loads(row.rejected_ids))
check("an exclusion answers with its own text and the valid category hint",
      res["success"] is True and res["category"] == "show"
      and res["message"] == spec("picker.excluded"), res)
check("exclusions merge sorted per id kind; ids, title and note are kept",
      pin == ("show", 77, "Series P (2004)", "the 2004 one",
              [{"mbid": "a"}, {"mbid": "b"}, {"tmdb_id": 8}, {"tmdb_id": 9}]), pin)

# ── DELETE /match-override ──────────────────────────────────────────────────
n = len(invalidated)
check("unpin of an item without a pin says so",
      en.delete_match_override("radarr", 404, user=owner)
      == {"success": False, **error_of("err.match.no_override")}
      and len(invalidated) == n)
seed_cache()
res = en.delete_match_override("sonarr", 5, user=owner)
check("unpin purges on the pin's category and answers with its text",
      res == {"success": True, "purged_cache_rows": 5, "status_rows_flipped": 2,
              "message": spec("picker.unpinned")} and len(invalidated) == n + 1, res)
with conn.get_db_session() as db:
    gone = db.query(MediaMatchOverride).filter_by(service="sonarr", arr_id=5).first() is None
check("the pin row is gone", gone)


# ── GET /match-candidates ───────────────────────────────────────────────────
def cands(**kw):
    kw.setdefault("title", "")
    kw.setdefault("category", "")
    kw.setdefault("year", None)
    kw.setdefault("service", None)
    kw.setdefault("arr_id", None)
    return asyncio.run(en.match_candidates(user=owner, **kw))


tmdb_calls, lookups = [], []


async def fake_tmdb_get(client, path, params):
    tmdb_calls.append((path, dict(params)))
    if params["query"] == "Boom":
        raise RuntimeError("tmdb down")
    return {"results": [
        {"id": 11, "name": "Series P", "first_air_date": "2004-04-01", "overview": "x" * 300},
        {"id": 12, "title": "Film P", "release_date": "", "overview": None},
    ]}


async def fake_anilist(title):
    return [{"kind": "anilist", "anilist_id": 7, "title": title}]


class FakeArr:
    def __init__(self, service, url, key):
        self.service = service

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def lookup_series(self, title):
        lookups.append(("series", title))
        return [{"title": f"S{i}", "year": 2000 + i, "tvdbId": i, "id": i % 2} for i in range(10)]

    async def lookup_movie(self, title):
        lookups.append(("movie", title))
        raise RuntimeError("radarr down")

    async def lookup_artist(self, title):
        lookups.append(("artist", title))
        return [{"artistName": "A", "foreignArtistId": "mb-1"}]


media_enricher._tmdb_get = fake_tmdb_get
media_enricher.anilist_candidates = fake_anilist
lib._make_client = FakeArr
arr_conf = {"sonarr": ("http://s", "k"), "radarr": ("http://r", "k"), "lidarr": ("", "")}
lib._get_arr_url_key = lambda svc: arr_conf[svc]

settings.TMDB_API_KEY = ""
check("an unknown service is refused",
      cands(title="X", service="plex", arr_id=1)
      == {"candidates": [], **error_of("err.match.service")})
check("no title anywhere is refused",
      cands(service="radarr", arr_id=99) == {"candidates": [], **error_of("err.match.title")})
check("without a TMDB key a movie with no arr hit says so",
      cands(title="Film", category="movie")
      == {"candidates": [], "category": "movie", "media_type": "movie",
          **error_of("err.match.no_tmdb")})
check("music needs no TMDB key; a lidarr without url is skipped",
      cands(title="Band", service="lidarr")
      == {"candidates": [], "category": "music", "media_type": "tv"} and not lookups)
check("a bogus category falls back to the service's domain",
      cands(title="Band", category="bogus", service="lidarr")["category"] == "music"
      and cands(title="X", category="bogus")["category"] == "movie")

settings.TMDB_API_KEY = "tmdb-test-key"
res = cands(service="sonarr", arr_id=5)
arr_hits = [c for c in res["candidates"] if c["kind"] == "sonarr"]
tmdb_hits = [c for c in res["candidates"] if c["kind"] == "tmdb"]
anime_hits = [c for c in res["candidates"] if c["kind"] == "anilist"]
check("item-keyed search: category, title and year come from the item",
      res["category"] == "anime" and res["media_type"] == "tv"
      and lookups == [("series", "Series P")]
      and tmdb_calls == [("/search/tv", {"query": "Series P", "page": 1,
                                         "first_air_date_year": 2004})],
      (res["category"], lookups, tmdb_calls))
check("arr lookup first (8 at most, normalised), then TMDB, then AniList",
      [c["kind"] for c in res["candidates"]] == ["sonarr"] * 8 + ["tmdb"] * 2 + ["anilist"]
      and arr_hits[0]["tvdb_id"] == 0 and arr_hits[1]["already_added"] is True)
check("TMDB hits carry id, title, year and a 180-char overview",
      tmdb_hits == [{"kind": "tmdb", "tmdb_id": 11, "title": "Series P", "year": 2004,
                     "overview": "x" * 180},
                    {"kind": "tmdb", "tmdb_id": 12, "title": "Film P", "year": None,
                     "overview": ""}], tmdb_hits)
check("anime adds the AniList candidates", anime_hits == [
    {"kind": "anilist", "anilist_id": 7, "title": "Series P"}])

tmdb_calls.clear()
lookups.clear()
res = cands(title="Film", year=1999, service="radarr", arr_id=77)
check("a movie searches TMDB by year; a failing arr lookup only loses its own hits",
      res["category"] == "movie" and res["media_type"] == "movie"
      and lookups == [("movie", "Film")]
      and tmdb_calls == [("/search/movie", {"query": "Film", "page": 1, "year": 1999})]
      and [c["kind"] for c in res["candidates"]] == ["tmdb", "tmdb"], res)
res = cands(title="Boom", category="show")
check("a failing TMDB search answers an empty list, not an error",
      res == {"candidates": [], "category": "show", "media_type": "tv"}, res)

check.done()
