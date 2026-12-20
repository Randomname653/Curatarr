"""POST /api/library/reenrich for one arr item: which caches it drops per
mode, what it hands the enricher, and how it refuses.

    python tests/test_library_reenrich.py
"""
import asyncio
import logging

from _harness import app_db, check  # noqa: E402  (first: temp stores)

conn = app_db()

from src.cache.metadata_cache import MetadataCache, _CACHE_VERSION  # noqa: E402
from src.database.models import EnrichmentStatus  # noqa: E402
from src.routers import library as lib  # noqa: E402
from src.services import bg_tasks as bg  # noqa: E402
from src.services import lyrics as ly  # noqa: E402
from src.services import media_enricher as me  # noqa: E402
from src.services.i18n import UserError  # noqa: E402

with conn.get_db_session() as db:
    db.add(EnrichmentStatus(plex_rating_key="pk-movie", title="Fake Film", media_category="movie"))
    db.add(EnrichmentStatus(plex_rating_key="pk-other", title="Other Film", media_category="movie"))
    db.commit()


class _Client:
    def __init__(self, svc, fail=False, payload=None):
        self.svc, self.fail, self.payload = svc, fail, payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def _answer(self, arr_id):
        if self.fail:
            raise OSError("connection refused")
        return dict(self.payload)

    get_series_details = get_movie = get_artist_details = _answer


PAYLOADS = {
    "radarr": {"title": "Fake Film", "tmdbId": 603, "year": 1999},
    "sonarr": {"title": "Fake Anime", "tmdbId": None, "tvdbId": 4242, "year": 2004,
               "seriesType": "standard", "genres": ["Anime"]},
    "lidarr": {"artistName": "Fake Band", "foreignArtistId": "mb-1"},
}
state = {"configured": {"radarr", "sonarr", "lidarr"}, "fail": False, "payload": None}
lib._get_arr_url_key = lambda svc: (("http://arr", "key") if svc in state["configured"] else (None, None))
lib._make_client = lambda svc, url, key: _Client(
    svc, state["fail"], state["payload"] or PAYLOADS[svc])

queued = []


def _fake_track(coro, name=None):
    queued.append((name, coro))


bg.track_task = _fake_track

enrich_calls = []


async def _fake_enrich(**kw):
    enrich_calls.append(kw)
    if kw.get("title") == "Boom":
        raise RuntimeError("boom")


me.enrich_media_item = _fake_enrich


class _Logs(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


logs = _Logs()
logging.getLogger().addHandler(logs)
logging.getLogger().setLevel(logging.INFO)


def _req(service, arr_id, mode):
    return lib.ReEnrichRequest(service=service, arr_id=arr_id, mode=mode)


def _call(service, arr_id, mode):
    queued.clear()
    enrich_calls.clear()
    res = asyncio.run(lib.library_reenrich(_req(service, arr_id, mode), _user=None))
    return res


def _drain():
    for _name, coro in queued:
        asyncio.run(coro)


def _seed(keys):
    cache = MetadataCache()
    try:
        for k in keys:
            cache.set_cache(k, {"x": 1}, days=30)
    finally:
        cache.close()


def _has(key):
    cache = MetadataCache()
    try:
        return cache.conn.execute("SELECT 1 FROM api_cache WHERE cache_key = ?",
                                  (f"{_CACHE_VERSION}:{key}",)).fetchone() is not None
    finally:
        cache.close()


def _refusal(fn):
    try:
        fn()
    except UserError as e:
        return e.status_code, e.key
    except Exception as e:  # noqa: BLE001
        return type(e).__name__, str(e)
    return None


# ── radarr, metadata: profile, doc-id rows and embeddings go ──────────────
print("radarr metadata")
KEYS = ["enriched:movie:603", "raw:movie:radarr:7", "raw_prefetch:radarr:7",
        "emb:m1:pk-movie", "emb_ts:pk-movie", "emb_ts:pk-other",
        "enriched:movie:604", "raw:movie:radarr:77"]
_seed(KEYS)
res = _call("radarr", 7, "metadata")
check("response dict", res == {"ok": True, "service": "radarr", "title": "Fake Film",
                               "mode": "metadata", "queued": True})
check("dropped: profile, doc-id rows, the title's embeddings",
      not any(_has(k) for k in KEYS[:5]))
check("kept: other items' rows (incl. the suffix-distinct radarr:77)",
      all(_has(k) for k in KEYS[5:]))
check("track name", [n for n, _ in queued] == ["library_reenrich:radarr:7"])
check("logged the clear with the emb count",
      "[library] re-enrich: cleared cache enriched:movie:603 (+1 emb rows)" in logs.lines)
_drain()
check("radarr kwargs", enrich_calls == [{"title": "Fake Film", "media_type": "movie", "year": 1999,
                                         "plex_rating_key": "radarr:7", "tmdb_id": 603,
                                         "force": True}])
check("done logged", "[library] re-enrich done: radarr/Fake Film mode=metadata" in logs.lines)

# ── summary mode: the polished profile and its embeddings go, the fetch stays
print("radarr summary")
_seed(KEYS)
res = _call("radarr", 7, "summary")
check("summary: response mode", res["mode"] == "summary" and res["queued"] is True)
check("summary: the profile and the title's embeddings are dropped",
      not any(_has(k) for k in ("enriched:movie:603", "emb:m1:pk-movie", "emb_ts:pk-movie")))
check("summary: the fetched data stays (raw, prefetch) and other items too",
      all(_has(k) for k in ("raw:movie:radarr:7", "raw_prefetch:radarr:7", *KEYS[5:])))
_drain()
check("summary: the pipeline runs past the cache", enrich_calls and enrich_calls[0].get("force") is True)

# ── sonarr: anime by genre, tvdb fallback id ──────────────────────────────
print("sonarr anime")
_seed(["enriched:anime:4242", "raw:anime:sonarr:3", "enriched:show:4242"])
res = _call("sonarr", 3, "both")
check("sonarr response", res == {"ok": True, "service": "sonarr", "title": "Fake Anime",
                                 "mode": "both", "queued": True})
check("both: anime profile under the tvdb id + doc-id row dropped",
      not _has("enriched:anime:4242") and not _has("raw:anime:sonarr:3"))
check("both: the show-keyed profile is left", _has("enriched:show:4242"))
check("no title match: no embedding count",
      "[library] re-enrich: cleared cache enriched:anime:4242 (+0 emb rows)" in logs.lines)
_drain()
check("sonarr kwargs", enrich_calls == [{"title": "Fake Anime", "media_type": "anime", "year": 2004,
                                         "plex_rating_key": "sonarr:3", "tmdb_id": None,
                                         "tvdb_id": 4242, "force": True}])

# ── lidarr with an arr: mbid pinned ───────────────────────────────────────
print("lidarr")
res = _call("lidarr", 9, "metadata")
check("lidarr response", res["service"] == "lidarr" and res["title"] == "Fake Band")
check("lidarr track name", [n for n, _ in queued] == ["library_reenrich:lidarr:9"])
_drain()
check("lidarr kwargs", enrich_calls == [{"title": "Fake Band", "media_type": "music", "year": None,
                                         "plex_rating_key": "lidarr:9", "mbid": "mb-1",
                                         "force": True}])

# ── an enricher failure is logged, not raised ─────────────────────────────
print("failure")
state["payload"] = {"title": "Boom", "tmdbId": 1, "year": 2000}
_call("radarr", 8, "summary")
_drain()
state["payload"] = None
check("failure logged", "[library] re-enrich failed for radarr/Boom: boom" in logs.lines)

# ── refusals ──────────────────────────────────────────────────────────────
print("refusals")
state["payload"] = {"title": "No Ids", "tmdbId": None, "year": 2000}
check("no external id → 400", _refusal(lambda: _call("radarr", 5, "metadata")) == (400, "err.arr.no_external_id"))
check("...and nothing queued", queued == [])
state["payload"] = None
state["fail"] = True
check("arr down → 502", _refusal(lambda: _call("sonarr", 5, "metadata")) == (502, "err.arr.unreachable_detail"))
state["fail"] = False
state["configured"] = {"radarr", "lidarr"}
check("sonarr not set up → 400", _refusal(lambda: _call("sonarr", 5, "metadata")) == (400, "err.arr.not_set_up"))

# ── no Lidarr: a Plex-index artist, or the same refusal ───────────────────
print("no lidarr")
state["configured"] = {"radarr"}
_orig_plex_artist = ly.plex_artist
ly.plex_artist = lambda key: {"name": "Plex Band", "mbid": "mb-2", "artist_key": key} if key == "11" else None
try:
    res = _call("lidarr", 11, "summary")
    check("plex artist response", res == {"ok": True, "service": "plex", "title": "Plex Band",
                                          "mode": "summary", "queued": True})
    check("plex track name", [n for n, _ in queued] == ["library_reenrich:plex:11"])
    _drain()
    check("plex kwargs", enrich_calls == [{"title": "Plex Band", "media_type": "music",
                                           "mbid": "mb-2", "plex_rating_key": "11"}])
    check("unknown artist → 400", _refusal(lambda: _call("lidarr", 12, "summary")) == (400, "err.arr.not_set_up"))
finally:
    ly.plex_artist = _orig_plex_artist

check.done()
