"""Small fixes from an outside code audit, each with the case it missed.

    python tests/test_audit_fixes.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import pathlib
import tempfile

import httpx

from src.config import ROOT, Settings

# ── config: a relative override keeps its leading dot ─────────────────────
check("'.data/x.db' stays under .data, './data/x.db' under data",
      Settings._anchor_relative_paths(".data/x.db") == str(ROOT / ".data/x.db")
      and Settings._anchor_relative_paths("./data/x.db") == str(ROOT / "data/x.db"))

# ── Spotify import: a file that is no list of plays ───────────────────────
from src.services import spotify_import as si  # noqa: E402

check("an entry that is no object is skipped", si._entry("text") == ("skipped", None))

# ── image proxy: a redirect onto Deezer's CDN is not stored ────────────────
import src.routers.image_proxy as ip  # noqa: E402

ip._CACHE_DIR = pathlib.Path(tempfile.mkdtemp())
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64
START = "https://image.tmdb.org/t/p/w92/a.jpg"


class _Upstream(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request):
        if request.url.host == "image.tmdb.org":
            return httpx.Response(302, headers={"location": "https://e-cdns-images.dzcdn.net/x.jpg"})
        return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=JPEG)


async def _public(host):
    return True


real_client, real_public, real_allowed = ip.httpx.AsyncClient, ip._host_resolves_public, ip._host_allowed


class _Client(real_client):
    def __init__(self, *a, **kw):
        kw["transport"] = _Upstream()
        super().__init__(*a, **kw)


ip.httpx.AsyncClient, ip._host_resolves_public = _Client, _public
ip._host_allowed = lambda h: True
try:
    resp = asyncio.run(ip.proxy_image(src=START))
    files = list(ip._CACHE_DIR.iterdir())
finally:
    ip.httpx.AsyncClient, ip._host_resolves_public, ip._host_allowed = real_client, real_public, real_allowed
check("a redirect into Deezer's CDN is served with no-store and not written to disk",
      getattr(resp, "body", b"") == JPEG and resp.headers.get("cache-control") == "no-store"
      and files == [], files)

# ── Plex playlists: a refused delete is reported ──────────────────────────
import src.services.plex_playlists as pp  # noqa: E402


def _answer(status):
    class _T(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            return httpx.Response(status)

    class _C(real_client):
        def __init__(self, *a, **kw):
            kw["transport"] = _T()
            super().__init__(*a, **kw)
    return _C


pp._base = lambda: "http://plex.test:32400"
outcomes = []
for status in (200, 404, 500):
    pp.httpx.AsyncClient = _answer(status)
    outcomes.append(asyncio.run(pp.delete_playlist("tok", "1")))
pp.httpx.AsyncClient = real_client
check("a playlist delete says whether it worked (404 = already gone)",
      outcomes == [True, True, False], outcomes)

# ── a user's re-enrich never answers from the cache ───────────────────────
import src.services.media_enricher as me  # noqa: E402
from src.cache.metadata_cache import MetadataCache  # noqa: E402

c = MetadataCache()
c.set_cache("enriched:movie:900005", {"title": "Film A", "source": "tmdb+llm", "plot_summary": "old"}, days=30)
c.close()


async def _tmdb(tmdb_id, kind, *a, **k):
    return {"title": "Film A", "year": 2001, "media_type": "movie", "tmdb_id": tmdb_id,
            "genres": ["Drama"], "overview": "A plot.", "source": "tmdb"}


async def _summary(raw):
    return {"title": "Film A", "plot_summary": "new", "source": "tmdb+llm", "genres": ["Drama"]}


async def _stored(profile, **kw):
    return True


me.fetch_tmdb_full, me.summarize_with_small_llm, me.store_profile_vector = _tmdb, _summary, _stored
cached = asyncio.run(me.enrich_media_item("Film A", "movie", tmdb_id=900005))
fresh = asyncio.run(me.enrich_media_item("Film A", "movie", tmdb_id=900005, force=True))
check("without force the cached profile answers", cached and cached["plot_summary"] == "old")
check("with force the title is summarised again", fresh and fresh["plot_summary"] == "new")

# ── the franchise check knows the films too ───────────────────────────────
from src.services.chat_discuss import _arr_titles  # noqa: E402


async def _cache(key):
    return {"sonarr": {"response": [{"title": "Series A"}]},
            "radarr": {"response": {"items_raw": [{"title": "Film B"}]}}}[key.split(":")[1]]

check("the franchise check reads Sonarr and Radarr",
      asyncio.run(_arr_titles(_cache)) == ["Series A", "Film B"])

check.done()
