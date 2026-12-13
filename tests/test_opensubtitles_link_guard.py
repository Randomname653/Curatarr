"""OpenSubtitles: the download link is fetched only from the internet.

The ``/download`` answer names the file's address, and that address was
fetched as given, redirects followed: an answer naming a LAN address (or a
CDN that redirects to one) made the server request it. The link and every
redirect hop now have to be https on a host that resolves to public
addresses only. These checks drive ``fetch_opensubtitles`` against a mock
service.

    python tests/test_opensubtitles_link_guard.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

app_db()

import httpx

import src.services.subtitle_signals as ss
from src.services import key_health, setup_icons

_SRT = "1\n00:00:01,000 --> 00:00:02,000\nHello there.\n"
seen = []


async def _fake_resolve(host):
    """Names under .lan are a home network, the rest the internet."""
    return ["192.168.0.9"] if host.endswith(".lan") else ["93.184.216.34"]


def _service(link):
    """A signed-in search with one file, whose download points at ``link``.
    cdn.example redirects /hop to router.lan, and router.lan serves a file
    to anyone who asks."""
    def handler(req):
        seen.append(req.url.host)
        path = req.url.path
        if path.endswith("/login"):
            return httpx.Response(200, json={"token": "tok", "base_url": "api.opensubtitles.com"})
        if path.endswith("/subtitles"):
            return httpx.Response(200, json={"data": [
                {"attributes": {"language": "en", "files": [{"file_id": 7}]}}]})
        if path.endswith("/download"):
            return httpx.Response(200, json={"link": link})
        if req.url.host == "cdn.example" and path == "/hop":
            return httpx.Response(302, headers={"location": "https://router.lan/x.srt"})
        return httpx.Response(200, text=_SRT, headers={"content-type": "text/plain"})
    return handler


def _fetch(link):
    seen.clear()
    ss.reset_opensubtitles()
    orig_conf, orig_client, orig_resolve = ss._os_conf, httpx.AsyncClient, setup_icons._resolve
    orig_refused, orig_accepted = key_health.refused, key_health.accepted
    ss._os_conf = lambda: ("app-key", "user", "pw", 0)
    setup_icons._resolve = _fake_resolve

    async def _noop(*a, **k):
        return None

    key_health.refused = key_health.accepted = _noop
    handler = _service(link)

    class _Mocked(orig_client):
        def __init__(self, *a, **k):
            k["transport"] = httpx.MockTransport(handler)
            super().__init__(*a, **k)

    httpx.AsyncClient = _Mocked
    try:
        return asyncio.run(ss.fetch_opensubtitles("tt0000001"))
    finally:
        ss._os_conf, httpx.AsyncClient, setup_icons._resolve = orig_conf, orig_client, orig_resolve
        key_health.refused, key_health.accepted = orig_refused, orig_accepted


out = _fetch("https://cdn.example/x.srt")
check("a link on the internet is downloaded", isinstance(out, tuple) and out[0] == _SRT)

out = _fetch("http://192.168.1.20/x.srt")
check("a link to a LAN address is not requested", "192.168.1.20" not in seen)
check("and the title is retried later, not marked empty", out is None)

out = _fetch("https://router.lan/x.srt")
check("a link whose name resolves to the LAN is not requested", "router.lan" not in seen)

out = _fetch("http://cdn.example/x.srt")
check("a plain-http link is not requested", seen.count("cdn.example") == 0)

out = _fetch("https://cdn.example/hop")
check("the CDN is asked", "cdn.example" in seen)
check("a redirect from the CDN to the LAN is not followed", "router.lan" not in seen)
check("and nothing is returned for it", out is None)

check.done()
