"""The self-hosted subtitle service's HTTP contract, as Curatarr speaks it.

The request carries exactly one id (the service resolves the rest), the
operator's key as a bearer token, and an episode only when one is known.
An error body's ``permanent`` flag is believed over the status code: it
decides whether a title is stamped "no subtitles" or asked about again.
These checks drive ``fetch_best`` against a mock service and read what it
sent and what it returned.

    python tests/test_subtitle_provider_contract.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import httpx

from src.services import subtitle_provider as prov

SRT = "".join(f"{i}\n00:00:{i % 60:02d},000 --> 00:00:{i % 60:02d},900\n"
              f"some words spoken here\n\n" for i in range(1, 40))


def _fetch(handler, key="sekret", **kw):
    """Run fetch_best(**kw) against ``handler``; return (result, requests)."""
    seen = []
    orig_conf, orig_client = prov._conf, httpx.AsyncClient
    prov._conf = lambda: ("http://subs.test/api/v1", key)

    def _record(req):
        seen.append(req)
        return handler(req)

    class _Mocked(orig_client):
        def __init__(self, *a, **k):
            k["transport"] = httpx.MockTransport(_record)
            super().__init__(*a, **k)

    httpx.AsyncClient = _Mocked
    try:
        return asyncio.run(prov.fetch_best(**kw)), seen
    finally:
        prov._conf, httpx.AsyncClient = orig_conf, orig_client


def _ok(req):
    return httpx.Response(200, headers={"content-type": "text/plain"}, text=SRT)


def _params(**kw):
    _res, seen = _fetch(_ok, **kw)
    return dict(seen[0].url.params) if seen else None


# -- one id per request, in a fixed order of preference ----------------------
check.table("the request names exactly one id, the first one known", [
    ("all three", dict(anidb_id=5, anilist_id=6, tvdb_id=7), {"lang": "en", "anidb_id": "5"}),
    ("anilist + tvdb", dict(anilist_id=6, tvdb_id=7), {"lang": "en", "anilist_id": "6"}),
    ("tvdb only", dict(tvdb_id=7), {"lang": "en", "tvdb_id": "7"}),
    ("an empty id is skipped", dict(anidb_id=0, tvdb_id=7), {"lang": "en", "tvdb_id": "7"}),
], lambda kw: _params(**kw))

# -- the episode is optional --------------------------------------------------
res, seen = _fetch(_ok, anidb_id=5)
check("without an episode the request carries no ep",
      "ep" not in seen[0].url.params)
check("...and the answer is still the subtitle text", res == SRT)
check("an episode, when known, rides along as ep",
      _params(anidb_id=5, episode=3) == {"lang": "en", "anidb_id": "5", "ep": "3"})
check("the request goes to the best-file endpoint",
      seen[0].url.path == "/api/v1/subs/best")

# -- the operator's key travels as a bearer token ----------------------------
check("a configured key is sent as Bearer",
      seen[0].headers.get("authorization") == "Bearer sekret")
_res, seen = _fetch(_ok, key="", anidb_id=5)
check("no key, no Authorization header", "authorization" not in seen[0].headers)


# -- an explicit permanent flag outranks the status code ---------------------
def _err(status, body):
    return lambda req: httpx.Response(status, json=body)


check.table("the JSON permanent flag decides, whatever the status", [
    ("404 + permanent:false is asked again", 404, {"permanent": False}, None),
    ("404 + permanent:true is settled", 404, {"permanent": True}, ""),
    ("503 + permanent:true is settled", 503, {"error": "gone", "permanent": True}, ""),
    ("503 + permanent:false is asked again", 503, {"permanent": False}, None),
    ("401 + permanent:true is settled", 401, {"permanent": True}, ""),
], lambda status, body: _fetch(_err(status, body), anidb_id=5)[0])

check.table("without the flag the status code decides", [
    ("404 JSON without the flag is settled", 404, {"error": "none"}, ""),
    ("503 JSON without the flag is asked again", 503, {"error": "busy"}, None),
    ("a JSON list body is not a flag", 404, ["permanent"], ""),
], lambda status, body: _fetch(_err(status, body), anidb_id=5)[0])

check.done()
