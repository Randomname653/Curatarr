"""Deezer's pictures pass through the image proxy and are never stored.

Deezer's developer terms (27 October 2026) bar any local copy of its content,
images included. The proxy serves a picture from api.deezer.com / *.dzcdn.net
from memory with ``no-store`` and writes nothing to disk; a file left from
before is deleted on sight. Every other host keeps the long cache.

    python tests/test_image_proxy_pass_through.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import hashlib
import pathlib
import tempfile

import httpx

import src.routers.image_proxy as ip  # noqa: E402

ip._CACHE_DIR = pathlib.Path(tempfile.mkdtemp())

DEEZER = "https://e-cdns-images.dzcdn.net/images/artist/x/500x500.jpg"
TMDB = "https://image.tmdb.org/t/p/w92/a.jpg"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64


def stored(url):
    h = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    p = ip._CACHE_DIR / f"{h}.jpg"
    p.write_bytes(JPEG)
    return p


check("which hosts pass through: Deezer's API and CDN, nobody else",
      ip._pass_through("api.deezer.com") and ip._pass_through("e-cdns-images.dzcdn.net")
      and not ip._pass_through("image.tmdb.org") and not ip._pass_through("notdzcdn.net.evil.example"))
left = stored(DEEZER)
check("a Deezer picture left on disk from before is deleted and counts as a miss",
      ip._find_existing(DEEZER) is None and not left.exists())
poster = stored(TMDB)
check("a poster from any other host is served from the cache", ip._find_existing(TMDB) == poster)
check("the browser keeps no Deezer picture, a poster a year",
      ip._headers_for("api.deezer.com")["Cache-Control"] == "no-store"
      and "max-age=31536000" in ip._headers_for("image.tmdb.org")["Cache-Control"])


# A fetch end to end: the picture is served, nothing is written.
class _Upstream(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request):
        return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=JPEG)


async def _public(host):
    return True


real_client, real_public = ip.httpx.AsyncClient, ip._host_resolves_public


class _Client(real_client):
    def __init__(self, *a, **kw):
        kw["transport"] = _Upstream()
        super().__init__(*a, **kw)


ip.httpx.AsyncClient, ip._host_resolves_public = _Client, _public
try:
    before = set(ip._CACHE_DIR.iterdir())
    resp = asyncio.run(ip.proxy_image(src=DEEZER))
    after = set(ip._CACHE_DIR.iterdir())
finally:
    ip.httpx.AsyncClient, ip._host_resolves_public = real_client, real_public
check("a Deezer picture is served from memory with no-store, and no file is written",
      getattr(resp, "body", b"") == JPEG and resp.headers.get("cache-control") == "no-store"
      and after == before)
check.done()
