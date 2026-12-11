"""The Wrap-Up's outside sources (services/wrapup_openings): anime openings
from animethemes.moe, character art from AniList, scene stills from TMDB -
asked by id only, each behind its switch. Fake services over
httpx.MockTransport; every title invented.

    python tests/test_wrapup_openings.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from datetime import datetime

import httpx

conn = app_db()

from src.config import settings  # noqa: E402
from src.services import wrapup_openings as wo  # noqa: E402
from src.services import wrapup_sound as ws  # noqa: E402

sent = []

THEMES = [
    {"type": "ED", "sequence": 1, "entries": [{"videos": {"nodes": [{"link": "https://v.animethemes.moe/AnimeNA-ED1.webm", "resolution": 720, "nc": True}]}}]},
    {"type": "OP", "sequence": 2, "entries": [{"videos": {"nodes": [{"link": "https://v.animethemes.moe/AnimeNA-OP2.webm", "resolution": 720, "nc": True}]}}]},
    {"type": "OP", "sequence": 1, "entries": [{"videos": {"nodes": [
        {"link": "https://v.animethemes.moe/AnimeNA-OP1.webm", "resolution": 1080, "nc": False},
        {"link": "https://v.animethemes.moe/AnimeNA-OP1-NCBD1080.webm", "resolution": 1080, "nc": True},
        {"link": "https://v.animethemes.moe/AnimeNA-OP1-NC.webm", "resolution": 720, "nc": True},
        {"link": "https://elsewhere.example/x.webm", "resolution": 720, "nc": True}]}}]},
]


def fake(request: httpx.Request) -> httpx.Response:
    body = request.content.decode() if request.content else ""
    sent.append((request.url.host, request.url.path, dict(request.url.params), body))
    if request.url.host == "rs.animethemes.moe":
        ids = json.loads(body)["variables"]["id"]
        hit = [{"themes": THEMES}] if ids in ([20], [21]) else []
        return httpx.Response(200, json={"data": {"filterAnimeByExternalSite": hit}})
    if request.url.host == "v.animethemes.moe":
        assert set(request.headers) & {"authorization", "cookie", "x-plex-token"} == set()
        return httpx.Response(206, content=b"webm", headers={"Content-Type": "video/webm",
                              "Content-Range": "bytes 0-3/30200000", "Accept-Ranges": "bytes"})
    if request.url.host == "graphql.anilist.co":
        return httpx.Response(200, json={"data": {"Media": {"characters": {"nodes": [
            {"name": {"full": "Person BQ"}, "image": {"large": "https://s4.anilist.co/file/anilistcdn/character/large/b11-x.png"}},
            {"name": {"full": "Nobody"}, "image": {"large": "https://s4.anilist.co/file/anilistcdn/character/large/default.jpg"}},
            {"name": {"full": "Person NE"}, "image": {"large": "https://evil.example/c.png"}},
            {"name": {"full": "Person BP"}, "image": {"large": "https://s4.anilist.co/file/anilistcdn/character/large/b12-y.png"}}]}}}})
    if request.url.host == "api.themoviedb.org":
        return httpx.Response(200, json={"backdrops": [
            {"file_path": "/low.jpg", "vote_average": 3.1}, {"file_path": "/best.jpg", "vote_average": 5.6},
            {"file_path": "../../x.jpg", "vote_average": 9.9}]})
    return httpx.Response(404)


client = httpx.AsyncClient(transport=httpx.MockTransport(fake))


def _through_fake(real):
    """The module's own network calls, with the fake service where a call names no client."""
    async def call(c, *args, **kw):
        return await real(c or client, *args, **kw)
    return call


wo._post = _through_fake(wo._post)   # ws._outside passes no client: without this it asks the real hosts
wo._get = _through_fake(wo._get)

# ── which opening ───────────────────────────────────────────────────────────
v = wo.pick_video(THEMES)
check("the first opening, the clean 720p version (not the credits, not 1080p, never another host)",
      v == {"link": "https://v.animethemes.moe/AnimeNA-OP1-NC.webm", "nc": True, "resolution": 720,
            "sequence": 1}, v)
check("no opening at all: none", wo.pick_video([THEMES[0]]) is None and wo.pick_video([]) is None)

op = asyncio.run(wo.opening(20, client=client))
check("animethemes finds it by the AniList id", op and op["link"].endswith("AnimeNA-OP1-NC.webm"), op)
check("...and is asked the id, nothing else",
      sent[-1][0] == "rs.animethemes.moe" and json.loads(sent[-1][3])["variables"] == {"id": [20]}
      and "AnimeNA" not in json.loads(sent[-1][3])["query"])
n = len(sent)
asyncio.run(wo.opening(20, client=client))
check("asked once a day", len(sent) == n)
check("an anime the archive lacks: none", asyncio.run(wo.opening(22, client=client)) is None)

# ── characters, stills ──────────────────────────────────────────────────────


async def _no_wait():
    return None
import src.services.media_enricher as me  # noqa: E402
me._anilist_wait = _no_wait
chars = asyncio.run(wo.characters(21, client=client))
check("AniList's main characters, drawn: no placeholder image, no other host",
      [c["name"] for c in chars] == ["Person BQ", "Person BP"], chars)
check("...asked by the AniList id only", json.loads(sent[-1][3])["variables"] == {"id": 21})
settings.TMDB_API_KEY = "tmdb-test-key"
pics = asyncio.run(wo.stills(77, "tv", client=client))
check("a series' scenes from TMDB, best first, text-free, never a path of another shape",
      pics == ["https://image.tmdb.org/t/p/w780/best.jpg", "https://image.tmdb.org/t/p/w780/low.jpg"], pics)
check("...asked by the TMDB id", sent[-1][1] == "/3/tv/77/images" and sent[-1][2].get("include_image_language") == "null")
_deny = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(401, json={})))
try:
    asyncio.run(wo._get(_deny, f"{wo.TMDB_API}/tv/77/images", {"api_key": "tmdb-test-key"}))
    _why = ""
except Exception as _e:   # noqa: BLE001
    _why = str(_e)
check("a refused TMDB call says so without its URL: the key travels in it", "401" in _why and "tmdb-test-key" not in _why, _why)
check("nothing a person typed or watched goes to any of them",
      all("AnimeNA" not in b and "Ren" not in b for _h, _p, _q, b in sent if _h != "graphql.anilist.co")
      and all(set(json.loads(b)["variables"]) <= {"id"} for h, _p, _q, b in sent if b))

# ── the switches ────────────────────────────────────────────────────────────
picks = {"ids": {"Anime AQ": {"media_type": "anime", "anilist_id": 21, "tmdb_id": None},
                 "Series AQ": {"media_type": "show", "anilist_id": None, "tmdb_id": 77}}}
check("openings are off out of the box (AnimeThemes has not said apps may stream them); characters on",
      settings.WRAPUP_OPENINGS is False and settings.WRAPUP_CHARACTERS is True)
settings.WRAPUP_OPENINGS = True
out = {"openings": {}, "art": {}}
asyncio.run(ws._outside(picks, out))
check("on: the anime gets its opening and its characters, the series its scenes",
      out["openings"].get("Anime AQ", {}).get("kind") == "opening" and out["openings"]["Anime AQ"]["key"] == "21"
      and len(out["art"].get("Anime AQ") or []) == 2 and out["art"].get("Series AQ"), out)
settings.WRAPUP_OPENINGS = False
settings.WRAPUP_CHARACTERS = False
wo._cache.clear()
n = len(sent)
out = {"openings": {}, "art": {}}
asyncio.run(ws._outside(picks, out))
check("off: nothing is asked and nothing shown", out == {"openings": {}, "art": {}} and len(sent) == n)
settings.WRAPUP_OPENINGS = True
settings.WRAPUP_CHARACTERS = True

# ── the opening reaches the browser through Curatarr ────────────────────────
pub = ws.public(1, {"openings": {"Anime AQ": {"kind": "opening", "key": "21", "start": 0.0, "label": "Anime AQ"}}},
                now=1_000_000)
url = pub["openings"]["Anime AQ"]["url"]
check("the browser gets a signed same-origin link for the opening",
      url.startswith("/api/wrapup/audio/opening/21?") and "animethemes" not in url, url)
q = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))
check("...valid for that member and that anime only",
      ws.verify(1, "opening", "21", int(q["exp"]), q["sig"], now=1_000_000)
      and not ws.verify(1, "opening", "22", int(q["exp"]), q["sig"], now=1_000_000))

stream = asyncio.run(wo.open_opening(20, "bytes=0-3", client=httpx.AsyncClient(transport=httpx.MockTransport(fake))))
check("the opening streams from animethemes' CDN with the browser's range, nothing of ours attached",
      stream is not None and stream[0] == 206 and stream[1].get("content-range") == "bytes 0-3/30200000"
      and sent[-1][:2] == ("v.animethemes.moe", "/AnimeNA-OP1-NC.webm") and sent[-1][3] == "", stream and stream[:2])
check.done()
