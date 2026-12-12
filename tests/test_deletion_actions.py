"""The DELETE an approved proposal sends (services/deletion_actions).

Pins the request each service gets and how its answer is read:
  - Radarr / Sonarr / Lidarr: the item path, deleteFiles plus the
    import-list exclusion under each arr's own parameter name
  - never reached the arr -> None (limbo, retryable); service not set up or
    unknown -> False, nothing sent
  - Jellyfin: an item delete, or album-by-album for a music-index artist
  - the router keeps serving the same functions (limbo_reconcile and the
    approve path resolve them there)

    python tests/test_deletion_actions.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace

import httpx

import src.routers.recommendations as recs
import src.services.deletion_actions as da
import src.services.media_server as ms
from src.config import settings

_RealClient = httpx.AsyncClient
_ARR_KEYS = ("RADARR_URL", "RADARR_API_KEY", "SONARR_URL", "SONARR_API_KEY",
             "LIDARR_URL", "LIDARR_API_KEY")
_saved = {k: getattr(settings, k) for k in _ARR_KEYS}


@contextmanager
def mock_http(handler):
    def factory(*a, **kw):
        kw.pop("transport", None)
        return _RealClient(*a, transport=httpx.MockTransport(handler), **kw)
    httpx.AsyncClient = factory
    try:
        yield
    finally:
        httpx.AsyncClient = _RealClient


def run(p):
    return asyncio.run(da._execute_arr_delete(p))


sent = []


def record(status=200):
    def handler(req):
        sent.append((req.method, req.url.path, dict(req.url.params),
                     req.headers.get("X-Api-Key")))
        return httpx.Response(status)
    return handler


try:
    settings.RADARR_URL, settings.RADARR_API_KEY = "http://radarr.test/", "rk"
    settings.SONARR_URL, settings.SONARR_API_KEY = "http://sonarr.test", "sk"
    settings.LIDARR_URL, settings.LIDARR_API_KEY = "http://lidarr.test", "lk"

    # ── the request per arr ──────────────────────────────────────────────────
    for svc, path, params, key in (
        ("radarr", "/api/v3/movie/7",
         {"deleteFiles": "true", "addImportExclusion": "true"}, "rk"),
        ("sonarr", "/api/v3/series/7",
         {"deleteFiles": "true", "addImportListExclusion": "true"}, "sk"),
        ("lidarr", "/api/v1/artist/7",
         {"deleteFiles": "true", "addImportListExclusion": "true"}, "lk"),
    ):
        sent.clear()
        with mock_http(record()):
            ok = run(SimpleNamespace(service=svc, media_id=" 7 ", title="T"))
        check(f"{svc}: one DELETE with files and the import-list exclusion",
              ok is True and sent == [("DELETE", path, params, key)])
        sent.clear()
        with mock_http(record()):
            ok = run(SimpleNamespace(service=svc, media_id="7", title="T", add_exclusion=False))
        check(f"{svc}: \"Block re-import\" unticked: files go, no exclusion",
              ok is True and sent == [("DELETE", path, {**params, next(k for k in params if k != "deleteFiles"):
                                                         "false"}, key)], sent)

    for status, want in ((204, True), (404, False), (403, False), (500, False)):
        with mock_http(record(status)):
            check(f"radarr answers {status} -> {want}",
                  run(SimpleNamespace(service="radarr", media_id="7", title="T")) is want)

    # ── never reached / not set up ───────────────────────────────────────────
    def refuse(req):
        raise httpx.ConnectError("refused", request=req)

    with mock_http(refuse):
        check("connect refused -> None (nothing deleted, retryable)",
              run(SimpleNamespace(service="sonarr", media_id="3", title="T")) is None)

    def connect_timeout(req):
        raise httpx.ConnectTimeout("slow", request=req)

    with mock_http(connect_timeout):
        check("connect timeout -> None",
              run(SimpleNamespace(service="lidarr", media_id="3", title="T")) is None)

    sent.clear()
    settings.SONARR_API_KEY = ""
    with mock_http(record()):
        check("sonarr without a key -> False, nothing sent",
              run(SimpleNamespace(service="sonarr", media_id="3", title="T")) is False
              and sent == [])
        check("an unknown service -> False, nothing sent",
              run(SimpleNamespace(service="emby", media_id="3", title="T")) is False
              and sent == [])
        check("no service at all -> False",
              run(SimpleNamespace(service=None, media_id="3", title="T")) is False)

    # ── Jellyfin ─────────────────────────────────────────────────────────────
    GUID = "0123456789abcdef0123456789abcdef"
    calls = []

    class _Jf:
        def __init__(self, ok):
            self.ok = ok

        async def delete_item(self, mid):
            calls.append(("item", mid))
            return self.ok

        async def delete_artist(self, mid):
            calls.append(("artist", mid))
            return self.ok

    import src.services.lyrics as lyr
    gone_marks = []
    real_adapter, real_mark = ms.get_adapter, lyr.mark_artist_gone
    lyr.mark_artist_gone = gone_marks.append
    try:
        for ok in (True, False):
            ms.get_adapter = lambda kind=None, _ok=ok: _Jf(_ok)
            calls.clear()
            gone_marks.clear()
            check(f"jellyfin item delete answers {ok}",
                  run(SimpleNamespace(service="jellyfin", media_id=GUID, title="T",
                                      category="movie")) is ok
                  and calls == [("item", GUID)] and gone_marks == [])
            calls.clear()
            check(f"jellyfin music artist goes album by album ({ok})",
                  run(SimpleNamespace(service="jellyfin", media_id=GUID, title="T",
                                      category="music")) is ok
                  and calls == [("artist", GUID)]
                  and gone_marks == ([GUID] if ok else []))
        calls.clear()
        check("jellyfin with an arr-shaped id -> False, adapter untouched",
              run(SimpleNamespace(service="jellyfin", media_id="42", title="T",
                                  category="movie")) is False and calls == [])

        def boom(kind=None):
            raise RuntimeError("not configured")
        ms.get_adapter = boom
        check("jellyfin adapter failure -> False, not raised",
              run(SimpleNamespace(service="jellyfin", media_id=GUID, title="T",
                                  category="movie")) is False)
    finally:
        ms.get_adapter, lyr.mark_artist_gone = real_adapter, real_mark

    # ── the router serves the same functions ─────────────────────────────────
    check("router re-exports the executor and the id check",
          recs._execute_arr_delete is da._execute_arr_delete
          and recs._plex_delete_artist is da._plex_delete_artist
          and recs._require_media_id is da._require_media_id)
finally:
    httpx.AsyncClient = _RealClient
    for k, v in _saved.items():
        setattr(settings, k, v)

check.done()
