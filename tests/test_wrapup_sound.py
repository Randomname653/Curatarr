"""The Wrap-Up's soundtrack (services/wrapup_sound): the member's own tracks
and their series' theme songs, from the server, behind signed links.

A fake Plex answers over httpx.MockTransport; every title invented.

    python tests/test_wrapup_sound.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx

conn = app_db()

# Nothing in this suite may leave the process: a request that reaches a real
# transport is recorded and refused, and checked at the end.
_outbound = []
_real_send = httpx.AsyncClient.send


async def _guarded_send(self, request, **kw):
    if not isinstance(self._transport, httpx.MockTransport):
        _outbound.append(f"{request.method} {request.url.host}")
        raise httpx.ConnectError("the suite answers from its fakes", request=request)
    return await _real_send(self, request, **kw)


httpx.AsyncClient.send = _guarded_send

from fastapi import HTTPException  # noqa: E402
from src.database.models import User, WatchHistoryEntry  # noqa: E402
from src.routers import wrapup as router  # noqa: E402
from src.services import wrapup_openings as wo  # noqa: E402
from src.services import wrapup_sound as ws  # noqa: E402
from src.services.media_server.plex_adapter import PlexAdapter  # noqa: E402

# The CDN hops are checked to resolve to public addresses; the fake hosts
# below answer as public ones, and one named host stands for a LAN address.
import src.services.setup_icons as _icons  # noqa: E402


async def _fake_resolve(host):
    return ["192.168.1.20"] if host.startswith("lan.") else ["93.184.216.34"]
_icons._resolve = _fake_resolve

# ── where in the song ───────────────────────────────────────────────────────
curve = [-40.0] * 128
for i in range(70, 82):                       # the loud stretch: 55 % to 64 % in
    curve[i] = -5.0
start = ws.loudest_start(curve, 200.0)
check("the clip starts where the loudest 20 seconds begin (the curve Plexamp draws)",
      107 <= start <= 110, start)
check("...a track shorter than the clip starts at the top", ws.loudest_start(curve, 15.0) == 0.0)
check("without a curve: a quarter in, at most a minute",
      ws.quarter_start(200) == 50.0 and ws.quarter_start(600) == 60.0 and ws.quarter_start(0) == 0.0)

# ── what to play ────────────────────────────────────────────────────────────
H = 3_600_000
with conn.get_db_session() as db:
    u = User(plex_user_id="snd-1", plex_username="Listener", timezone="Europe/Berlin")
    db.add(u)
    db.commit()
    UID = u.id
    at = datetime(2026, 11, 3, 20, 0)

    def play(**kw):
        db.add(WatchHistoryEntry(**{"user_id": UID, "plex_user_id": "snd-1", "duration_ms": H // 20,
                                    "view_offset_ms": H // 20, "completed": True, **kw}))
    for k in range(6):
        play(plex_item_id="111", title="Series AZ", series_title="The Artist DB Band", media_type="music",
             viewed_at=at + timedelta(hours=k))
    for k in range(3):
        play(plex_item_id="112", title="Track GZ", series_title="Artist CZ", media_type="music",
             viewed_at=at + timedelta(days=1, hours=k))
    for k in range(9):                        # most played, but never matched to the library
        play(plex_item_id="spotify:track:abc", title="Track NE", series_title="Film HI", media_type="music",
             source="spotify", viewed_at=at + timedelta(days=2, hours=k))
    play(plex_item_id="113", title="Second Song", series_title="The Artist DB Band", media_type="music",
         viewed_at=at + timedelta(days=3))
    for k in range(4):
        play(plex_item_id="222", title=f"Episode {k + 1}", series_title="Anime AQ", media_type="anime",
             season=1, episode=k + 1, duration_ms=H, view_offset_ms=H, viewed_at=at + timedelta(days=4, hours=k))
    play(plex_item_id="333", title="Pilot", series_title="Series AQ", media_type="show", season=1, episode=1,
         duration_ms=H, view_offset_ms=H, viewed_at=at + timedelta(days=5))
    play(plex_item_id="444", title="Film AQ", media_type="movie", duration_ms=H, view_offset_ms=H,
         viewed_at=at + timedelta(days=6))
    db.commit()

NOW = datetime(2026, 12, 2, 9, 0)
picks = ws.pick(UID, "all", "month:2026-11", now=NOW)
check("the hero is the most-played track the server has (an unmatched Spotify play has no file)",
      picks["hero"] == {"key": "111", "title": "Series AZ", "artist": "The Artist DB Band"}, picks["hero"])
check("each artist plays their own most-played track",
      picks["artists"] == {"The Artist DB Band": picks["hero"],
                           "Artist CZ": {"key": "112", "title": "Track GZ", "artist": "Artist CZ"}}, picks["artists"])
check("series and anime get an episode to find their theme by; films their trailer",
      picks["shows"] == {"Anime AQ": "222", "Series AQ": "333"}
      and picks["films"] == {"Film AQ": "444"}, (picks["shows"], picks["films"]))
anime_only = ws.pick(UID, "anime", "month:2026-11", now=NOW)
check("the anime-only story picks only anime",
      anime_only["hero"] is None and anime_only["shows"] == {"Anime AQ": "222"}, anime_only)

# ── the server's answers ────────────────────────────────────────────────────
asked = []


def plex(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    asked.append(path)
    if path == "/library/metadata/111":
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"duration": 200000, "Media": [{"Part": [{
            "key": "/library/parts/5/1700/file.flac", "Stream": [{"streamType": 2, "id": 9}]}]}]}]}})
    if path == "/library/streams/9/levels":
        return httpx.Response(200, json={"MediaContainer": {"Level": [{"v": v} for v in curve]}})
    if path == "/library/metadata/112":   # a part key of a shape Curatarr never streams
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"duration": 1000, "Media": [{"Part": [{
            "key": "http://elsewhere.example/x.flac"}]}]}]}})
    if path == "/library/metadata/222":
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"grandparentTheme": "/library/metadata/300/theme/1700"}]}})
    if path == "/library/metadata/333":
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"grandparentRatingKey": "301"}]}})
    if path == "/library/metadata/301":
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"title": "Series AQ"}]}})
    if path == "/library/parts/5/1700/file.flac":
        if request.url.params.get("download") != "1":   # a live Plex: 503 without it
            return httpx.Response(503, text="<html>unavailable</html>", headers={"Content-Type": "text/html"})
        rng = request.headers.get("range")
        return httpx.Response(206 if rng else 200, content=b"fLaC" + b"\0" * 12,
                              headers={"Content-Type": "audio/flac", "Accept-Ranges": "bytes",
                                       **({"Content-Range": "bytes 0-15/9000"} if rng else {})})
    if path == "/library/metadata/444/extras":
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [
            {"subtype": "clip", "Media": [{"Part": [{"key": "/services/iva/assets/76/video.mp4?fmt=4&bitrate=900"}]}]},
            {"subtype": "trailer", "duration": 149000, "Media": [{"Part": [{"key": "/services/iva/assets/77/video.mp4?fmt=4&bitrate=900"}]}]}]}})
    if path == "/services/iva/assets/77/video.mp4":     # the server hands a trailer on
        assert "x-plex-token" in {k.lower() for k in request.headers}
        return httpx.Response(302, headers={"Location": "https://video.internetvideoarchive.net/video.mp4?cmd=6&publishedid=1"})
    if request.url.host == "video.internetvideoarchive.net":
        assert "x-plex-token" not in {k.lower() for k in request.headers}, "the token left the server"
        return httpx.Response(302, headers={"Location": "https://d1.cloudfront.net/3657/clip.mp4?sig=x"})
    if request.url.host == "d1.cloudfront.net":
        assert "x-plex-token" not in {k.lower() for k in request.headers}, "the token left the server"
        return httpx.Response(206, content=b"....ftyp", headers={"Content-Type": "video/mp4", "Content-Range": "bytes 0-7/28903440"})
    if path == "/services/iva/assets/79/video.mp4":     # a CDN name that resolves to the LAN
        return httpx.Response(302, headers={"Location": "https://lan.cloudfront.net/x.mp4"})
    if path == "/services/iva/assets/78/video.mp4":     # a redirect somewhere else
        return httpx.Response(302, headers={"Location": "http://192.168.1.10/admin"})
    if path == "/library/metadata/300/theme/1700":
        return httpx.Response(200, content=b"<html>login</html>", headers={"Content-Type": "text/html"})
    return httpx.Response(404)


adapter = PlexAdapter("http://plex.test:32400", "tok", transport=httpx.MockTransport(plex))
sound = asyncio.run(ws.resolve(picks, adapter=adapter))
check("the hero starts at its loudest part, labelled song and artist",
      sound["hero"] and sound["hero"]["kind"] == "track" and sound["hero"]["key"] == "111"
      and 107 <= sound["hero"]["start"] <= 110 and sound["hero"]["label"] == "Series AZ — The Artist DB Band",
      sound["hero"])
check("a series plays its theme from the top",
      sound["titles"].get("Anime AQ") == {"kind": "theme", "key": "222", "start": 0.0, "label": "Anime AQ"},
      sound["titles"])
check("no theme, or a file of a shape it never streams: that title stays silent",
      "Series AQ" not in sound["titles"] and "Artist CZ" not in sound["titles"], sorted(sound["titles"]))
check("a film's slide gets its trailer (not a clip), from 20 seconds in, as a backdrop",
      sound["trailers"] == {"Film AQ": {"kind": "trailer", "key": "444", "start": 20.0, "label": "Film AQ"}},
      sound["trailers"])
n_before = len(asked)
asyncio.run(ws.resolve(picks, adapter=adapter))
check("asked once: the answers are kept for hours", len(asked) == n_before)
nobody = asyncio.run(ws.resolve(picks, adapter=SimpleNamespace(kind="plex", _client=lambda: (_ for _ in ()).throw(OSError("down")))))
check("a server that is away: an empty plan, the story plays silent",
      nobody == {"hero": None, "titles": {}, "music_titles": {}, "trailers": {}, "openings": {}, "art": {},
                 "fanart_music": {}, "fanart": {}, "complete": False}, nobody)

# A server that refuses (a token that went stale): said in the log,
# and not kept - once the token is renewed the story has its music again.
import logging  # noqa: E402
_warned: list = []


class _Catch(logging.Handler):
    def emit(self, record):
        _warned.append(record.getMessage())


logging.getLogger("src.services.wrapup_sound").addHandler(_Catch(level=logging.WARNING))
fresh = {"hero": {"key": "115", "title": "Series AZ", "artist": "The Artist DB Band"}}
refusing = PlexAdapter("http://plex.test:32400", "stale", transport=httpx.MockTransport(lambda r: httpx.Response(401)))
silent = asyncio.run(ws.resolve(fresh, adapter=refusing))
check("a refusing server: no music, and the log says why",
      silent["hero"] is None and any("answered none of 1" in w and "401" in w for w in _warned), _warned)
renewed = PlexAdapter("http://plex.test:32400", "tok", transport=httpx.MockTransport(
    lambda r: plex(httpx.Request(r.method, str(r.url).replace("/metadata/115", "/metadata/111"), headers=r.headers))))
back = asyncio.run(ws.resolve(fresh, adapter=renewed))
check("...the refusal is not kept: the renewed token plays at once",
      back["hero"] and back["hero"]["key"] == "115", back)

# ── the ids for the outside pictures ────────────────────────────────────────
# MediaIdentity has no AniList id for anime nor a TMDB id for series when
# Plex's agents name only TVDB, the enrichment
# profile has them.
from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.database.models import EnrichmentStatus  # noqa: E402
with conn.get_db_session() as db:
    db.add(EnrichmentStatus(plex_rating_key="sonarr:7", title="Anime AQ", media_category="anime", enriched=True))
    db.add(EnrichmentStatus(plex_rating_key="555", title="Series AQ", media_category="show", enriched=True))
    db.add(EnrichmentStatus(plex_rating_key="556", title="Film AQ", media_category="movie", enriched=False))
    db.commit()
with MetadataCache() as cache:
    cache.set_cache("enriched:anime:sonarr:7", {"title": "Anime AQ", "anilist_id": 5000, "tmdb_id": None})
    cache.set_cache("enriched:show:555", {"title": "Series AQ", "tmdb_id": "777"})
    cache.set_cache("enriched:movie:556", {"title": "Film AQ", "tmdb_id": 888})
ids = ws.pick(UID, "all", "month:2026-11", now=NOW)["ids"]
check("an anime finds its AniList id and a series its TMDB id in the enrichment profile",
      ids.get("Anime AQ") == {"media_type": "anime", "anilist_id": 5000, "tmdb_id": None, "tvdb_id": None,
                                      "episode": 3}   # the middle one of the four watched: picks the opening
      and ids.get("Series AQ") == {"media_type": "show", "anilist_id": None, "tmdb_id": 777, "tvdb_id": None}, ids)
check("...a profile not enriched yet is not asked", "Film AQ" not in ids, ids)

# ── fanart: the arrs' backgrounds and logos, an artist's from fanart.tv ─────
import src.routers.library as _lib  # noqa: E402
from src.config import settings  # noqa: E402
from src.services import fanart_tv  # noqa: E402
_lib._LIB_CACHE["sonarr"] = {"items_raw": [
    {"title": "Anime AQ", "images": [
        {"coverType": "poster", "remoteUrl": "https://artworks.thetvdb.com/banners/p.jpg"},
        {"coverType": "fanart", "remoteUrl": "https://artworks.thetvdb.com/banners/fanart/original/77-1.jpg"},
        {"coverType": "clearlogo", "remoteUrl": "https://artworks.thetvdb.com/banners/v4/series/77/clearlogo/x.png"}]},
    {"title": "Series AQ", "images": [
        {"coverType": "fanart", "remoteUrl": "https://lan.example/fanart.jpg"}]}], "tags": [], "at": 0}
_lib._LIB_CACHE["radarr"] = {"items_raw": [
    {"title": "Film KA, The", "tmdbId": 888, "images": [
        {"coverType": "fanart", "remoteUrl": "http://image.tmdb.org/t/p/original/bg.jpg"}]}], "tags": [], "at": 0}
MBID_A = "0a1b2c3d-0000-4000-8000-00000000000a"
with conn.get_db_session() as db:
    db.query(WatchHistoryEntry).filter(WatchHistoryEntry.series_title == "The Artist DB Band").update(
        {"artist_mbid": MBID_A})
    # the film's profile is done now: its TMDB id finds it in Radarr under another title
    db.query(EnrichmentStatus).filter(EnrichmentStatus.plex_rating_key == "556").update({"enriched": True})
    db.add(WatchHistoryEntry(user_id=UID, plex_user_id="snd-1", plex_item_id="112", title="Track GZ",
                             series_title="Artist CZ", media_type="music", artist_mbid="not-an-id",
                             duration_ms=H // 20, view_offset_ms=H // 20, completed=True,
                             viewed_at=at + timedelta(days=1, hours=5)))
    db.commit()
fp = ws.pick(UID, "all", "month:2026-11", now=NOW)
check("an artist is asked by the MusicBrainz id their plays carry; a malformed id is not used",
      fp["mbids"] == {"The Artist DB Band": MBID_A}, fp["mbids"])
check("a series takes its fanart and clear logo from Sonarr, a film its fanart from Radarr by TMDB id "
      "(TMDB's original made 1280 wide, http made https)",
      fp["fanart"].get("Anime AQ") == {
          "bg": "https://artworks.thetvdb.com/banners/fanart/original/77-1.jpg",
          "logo": "https://artworks.thetvdb.com/banners/v4/series/77/clearlogo/x.png"}
      and fp["fanart"].get("Film AQ") == {"bg": "https://image.tmdb.org/t/p/w1280/bg.jpg"}, fp["fanart"])
check("...an image on any other host is not taken", "Series AQ" not in fp["fanart"], fp["fanart"])

fan_asked = []
FAN = {"answer": None}          # set to an httpx.Response to answer that instead


def fanart_api(request: httpx.Request) -> httpx.Response:
    keys = {k: v for k, v in request.headers.items() if k in ("api-key", "client-key")}
    fan_asked.append({"query": dict(request.url.params), **keys})
    if FAN["answer"] is not None:
        return FAN["answer"]
    if keys.get("client-key") == "project-key":     # a project key is no personal key
        return httpx.Response(401, json={"error": "invalid API key"})
    return httpx.Response(200, json={
        "artistbackground": [
            {"url": f"http://assets.fanart.tv/fanart/music/{MBID_A}/artistbackground/tide-1.jpg", "likes": "2",
             "copyright": "Unknown"},
            {"url": f"https://assets.fanart.tv/fanart/music/{MBID_A}/artistbackground/tide-2.jpg", "likes": "9",
             "copyright": "Studio  MF"},
            {"url": "https://elsewhere.example/x.jpg", "likes": "99"}],
        "hdmusiclogo": [{"url": f"https://assets.fanart.tv/fanart/music/{MBID_A}/hdmusiclogo/tide.png", "likes": "1"}]})


fan_client = httpx.AsyncClient(transport=httpx.MockTransport(fanart_api))
settings.FANART_API_KEY = None
check("no fanart.tv key: nothing is asked", asyncio.run(fanart_tv.artist(MBID_A, client=fan_client)) == {}
      and fan_asked == [])
settings.FANART_API_KEY = "personal-key"
got = asyncio.run(fanart_tv.artist(MBID_A, client=fan_client))
check("a personal key goes as a header, never in the URL; the most liked background with its recorded "
      "holder, and the logo, only from fanart.tv's CDN",
      got == {"bg": f"https://assets.fanart.tv/fanart/music/{MBID_A}/artistbackground/tide-2.jpg",
              "bg_credit": "Studio MF",
              "logo": f"https://assets.fanart.tv/fanart/music/{MBID_A}/hdmusiclogo/tide.png"}
      and fan_asked == [{"query": {}, "client-key": "personal-key"}], (got, fan_asked))
fanart_tv._cache.clear()
fanart_tv._param["name"] = None
fan_asked.clear()
settings.FANART_API_KEY = "project-key"
got = asyncio.run(fanart_tv.artist(MBID_A, client=fan_client))
fanart_tv._cache.clear()
asyncio.run(fanart_tv.artist(MBID_A, client=fan_client))
check("a project key, refused as a personal one, is sent as a project key - and that way from then on",
      bool(got.get("bg")) and fan_asked == [{"query": {}, "client-key": "project-key"},
                                            {"query": {}, "api-key": "project-key"},
                                            {"query": {}, "api-key": "project-key"}], fan_asked)
check("an id that is not a MusicBrainz id is not sent", asyncio.run(fanart_tv.artist("../x", client=fan_client)) == {})
fanart_tv._cache.clear()
fan_asked.clear()
FAN["answer"] = httpx.Response(429, headers={"Retry-After": "120"})
first = asyncio.run(fanart_tv.artist(MBID_A, client=fan_client))
second = asyncio.run(fanart_tv.artist(MBID_A, client=fan_client))
check("a 429 is waited out as its Retry-After says: nothing more is asked meanwhile, nothing kept",
      first == {} and second == {} and len(fan_asked) == 1 and MBID_A not in fanart_tv._cache, fan_asked)
FAN["answer"] = None
fanart_tv._backoff["until"] = 0.0
fan_asked.clear()
tv = fanart_tv.pick_title({
    "hdtvlogo": [{"url": "https://assets.fanart.tv/fanart/tv/77/hdtvlogo/star-ja.png", "likes": "9", "lang": "ja"},
                 {"url": "https://assets.fanart.tv/fanart/tv/77/hdtvlogo/star-en.png", "likes": "1", "lang": "en"}],
    "showbackground": [{"url": "https://assets.fanart.tv/fanart/tv/77/showbackground/bg.jpg", "likes": "3",
                        "copyright": "Unknown"}],
    "characterart": [{"url": f"https://assets.fanart.tv/fanart/tv/77/characterart/c{k}.png", "likes": str(k)}
                     for k in range(6)] + [{"url": "https://elsewhere.example/c.png", "likes": "99"}]}, "tv")
check("a series from fanart.tv: an English or wordless logo before a better liked Japanese one, its "
      "background without an unknown credit, four of its drawn characters, only from its CDN",
      tv == {"logo": "https://assets.fanart.tv/fanart/tv/77/hdtvlogo/star-en.png",
             "bg": "https://assets.fanart.tv/fanart/tv/77/showbackground/bg.jpg",
             "cutouts": [f"https://assets.fanart.tv/fanart/tv/77/characterart/c{k}.png" for k in (5, 4, 3, 2)]}, tv)
check("...a film gets its logo, and never characters", fanart_tv.pick_title({
    "hdmovielogo": [{"url": "https://assets.fanart.tv/fanart/movies/603/hdmovielogo/m.png"}],
    "characterart": [{"url": "https://assets.fanart.tv/fanart/movies/603/characterart/x.png"}]}, "movies")
      == {"logo": "https://assets.fanart.tv/fanart/movies/603/hdmovielogo/m.png"})
check("...asked only by a numeric id of a known kind",
      asyncio.run(fanart_tv.title("tv", "../1", client=fan_client)) == {}
      and asyncio.run(fanart_tv.title("people", 5, client=fan_client)) == {})
_was_off = settings.DISABLED_SERVICES
settings.DISABLED_SERVICES = "fanart"
check("fanart.tv switched off in Settings -> Integrations: nothing is asked, key or not",
      asyncio.run(fanart_tv.artist(MBID_A, client=fan_client)) == {} and fan_asked == [], fan_asked)
settings.DISABLED_SERVICES = _was_off


async def _fanart_resolve():
    orig, orig_title, orig_chars = fanart_tv.artist, fanart_tv.title, wo.characters
    fanart_tv.artist = lambda mbid, client=None: orig(mbid, client=fan_client)
    fanart_tv.title = lambda kind, id_, client=None: orig_title(kind, id_, client=fan_client)

    async def no_characters(anilist_id, n=5, client=None):
        return []
    wo.characters = no_characters
    try:
        return await ws.resolve(fp, adapter=renewed)
    finally:
        fanart_tv.artist, fanart_tv.title, wo.characters = orig, orig_title, orig_chars
plan = ws.public(UID, asyncio.run(_fanart_resolve()))
check("the browser's plan carries the arrs' fanart and the artist's from fanart.tv",
      set(plan["fanart"]) == {"Anime AQ", "Film AQ", "The Artist DB Band"}
      and plan["fanart"]["The Artist DB Band"]["bg"].endswith("tide-2.jpg"), plan["fanart"])
settings.FANART_API_KEY = None

# ── Jellyfin: no loudness curve, theme songs where the files exist ─────────
from src.services.media_server.jellyfin_adapter import JellyfinAdapter  # noqa: E402

TRACK, EP, SERIES, THEME = "a" * 32, "b" * 32, "c" * 32, "d" * 32


def jelly(request: httpx.Request) -> httpx.Response:
    path, ids = request.url.path, request.url.params.get("Ids")
    if path == "/Items" and ids == TRACK:
        return httpx.Response(200, json={"Items": [{"Id": TRACK, "RunTimeTicks": 240 * 10_000_000}]})
    if path == "/Items" and ids == EP:
        return httpx.Response(200, json={"Items": [{"Id": EP, "SeriesId": "cccccccc-cccc-cccc-cccc-cccccccccccc"}]})
    if path == f"/Items/{SERIES}/ThemeSongs":
        return httpx.Response(200, json={"Items": [{"Id": THEME}]})
    if path == f"/Audio/{TRACK}/stream":
        return httpx.Response(200, content=b"ID3", headers={"Content-Type": "audio/mpeg"})
    return httpx.Response(404)


jf = JellyfinAdapter("http://jf.test:8096", "key", transport=httpx.MockTransport(jelly))
jsound = asyncio.run(ws.resolve({"hero": {"key": TRACK, "title": "Track GZ", "artist": "Artist CZ"},
                                 "artists": {}, "shows": {"Anime AQ": EP}}, adapter=jf))
check("Jellyfin: the track starts a quarter in (no curve), the series plays its theme song",
      jsound["hero"] and jsound["hero"]["start"] == 60.0
      and jsound["titles"].get("Anime AQ", {}).get("kind") == "theme", jsound)
jopen = asyncio.run(ws.open_stream("track", TRACK, None, adapter=jf))
check("...and streams from the server's own audio path",
      jopen is not None and jopen[0] == 200 and jopen[1].get("content-type") == "audio/mpeg")
if jopen:
    asyncio.run(jopen[3]())
check("...never a path of another shape", jf.audio_request("track", "/Items/x/Download") is None
      and jf.audio_request("theme", f"/Audio/{THEME}/stream?static=true") is not None)

# ── signed links ────────────────────────────────────────────────────────────
pub = ws.public(UID, sound, now=1_000_000)
url = pub["hero"]["url"]
q = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))
check("the browser gets a same-origin link with where to start",
      url.startswith("/api/wrapup/audio/track/111?") and pub["hero"]["start"] == sound["hero"]["start"]
      and set(pub["titles"]) == {"The Artist DB Band", "Anime AQ"}, pub)
exp = int(q["exp"])
ok = ws.verify(UID, "track", "111", exp, q["sig"], now=1_000_000)
check("the signature holds for its member, item and hours",
      ok and exp == 1_000_000 + ws.LINK_TTL_S)
check("...and for nothing else: another member, another item, a theme, a forged or a spent link",
      not ws.verify(UID + 1, "track", "111", exp, q["sig"], now=1_000_000)
      and not ws.verify(UID, "track", "112", exp, q["sig"], now=1_000_000)
      and not ws.verify(UID, "theme", "111", exp, q["sig"], now=1_000_000)
      and not ws.verify(UID, "track", "111", exp, q["sig"][:-2] + "AA", now=1_000_000)
      and not ws.verify(UID, "track", "111", exp, q["sig"], now=exp + 1)
      and not ws.verify(UID, "file", "../../etc", exp, q["sig"], now=1_000_000))

# ── streaming it ────────────────────────────────────────────────────────────
asked.clear()
opened = asyncio.run(ws.open_stream("track", "111", "bytes=0-15", adapter=adapter))
status, headers, body, close = opened


async def _drain():
    data = b"".join([c async for c in body])
    await close()
    return data
data = asyncio.run(_drain())
check("the track streams from the server with the browser's range (seeking works)",
      status == 206 and headers.get("content-range") == "bytes 0-15/9000" and data.startswith(b"fLaC")
      and asked == ["/library/parts/5/1700/file.flac"], (status, headers, asked))
check("...the token stays on the server", "x-plex-token" not in {k.lower() for k in headers})
topen = asyncio.run(ws.open_stream("trailer", "444", "bytes=0-7", adapter=adapter))
check("the trailer streams as video through the same signed route",
      topen is not None and topen[0] == 206 and topen[1].get("content-type") == "video/mp4", topen and topen[:2])
if topen:
    asyncio.run(topen[3]())
_resolved_key = ("plex", "trailer", "445")
ws._resolved[_resolved_key] = (__import__("time").monotonic(), {"path": "/services/iva/assets/78/video.mp4?fmt=4&bitrate=900", "start": 20.0})
check("a trailer redirected anywhere but the trailer service and its CDN streams nothing",
      asyncio.run(ws.open_stream("trailer", "445", None, adapter=adapter)) is None)
ws._resolved[("plex", "trailer", "446")] = (__import__("time").monotonic(), {"path": "/services/iva/assets/79/video.mp4?fmt=4&bitrate=900", "start": 20.0})
check("...nor to a CDN name that resolves to a LAN address",
      asyncio.run(ws.open_stream("trailer", "446", None, adapter=adapter)) is None)
check("...and only a trailer's shape: a theme path is not a trailer",
      adapter.audio_request("trailer", "/library/metadata/300/theme/1700") is None
      and adapter.audio_request("trailer", "/services/iva/assets/77/video.mp4?fmt=4&bitrate=900") is not None)
check("a server answering something that is not audio streams nothing",
      asyncio.run(ws.open_stream("theme", "222", None, adapter=adapter)) is None)
check("an item with no file Curatarr may stream: nothing",
      asyncio.run(ws.open_stream("track", "112", None, adapter=adapter)) is None)

# ── the route ───────────────────────────────────────────────────────────────
req = SimpleNamespace(headers={})


def status_of(**kw):
    try:
        asyncio.run(router.audio(request=req, **kw))
        return 200
    except HTTPException as e:
        return e.status_code
real_exp = int(datetime.now().timestamp()) + 600
good = ws.sign(UID, "track", "111", real_exp)
check("the route answers 404 to a bad or missing signature",
      status_of(kind="track", key="111", u=UID, exp=real_exp, sig="nope") == 404
      and status_of(kind="track", key="111", u=UID, exp=real_exp, sig="") == 404)
with conn.get_db_session() as db:
    db.query(User).filter(User.id == UID).update({"is_active": False})
    db.commit()
check("...and to a member who was deactivated since",
      status_of(kind="track", key="111", u=UID, exp=real_exp, sig=good) == 404)
check("the plan never carries a server path or token",
      "/library/parts" not in json.dumps(pub) and "X-Plex-Token" not in json.dumps(pub))

# ── the plan in the browser (frontend/js/wrapup_sound.js musicFor) ──────────
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
from pathlib import Path  # noqa: E402

node = shutil.which("node")
if node:
    js = (Path(__file__).resolve().parents[1] / "frontend/js/wrapup_sound.js").read_text(encoding="utf-8")
    body = re.sub(r"^import .*$", "", js, flags=re.M).replace("export function", "function").replace("export async function", "async function")
    script = "const window = {}; const localStorage = {getItem: () => null};\n" + body + r"""
const plan = {hero: {url: 'H', kind: 'track'}, titles: {'Artist CZ': {url: 'M', kind: 'track'},
                                                          'Anime AQ': {url: 'S', kind: 'theme'}}};
let REPLY = {hero: null, titles: {}, trailers: {}, openings: {}, art: {'Series AQ': ['a.jpg']}};
const api = async () => REPLY;
(async () => {
const artOnly = await loadSoundPlan('all', 'year:2026');
REPLY = {hero: null, titles: {}, trailers: {}, openings: {}, art: {}, fanart: {'Artist CZ': {bg: 'b.jpg'}}};
const fanartOnly = await loadSoundPlan('all', 'year:2026');
REPLY = {hero: null, titles: {}, trailers: {}, openings: {}, art: {}, fanart: {}};
const nothing = await loadSoundPlan('all', 'year:2026');
console.log(JSON.stringify([!!artOnly, !!fanartOnly, nothing]));
console.log(JSON.stringify([isBeat(120, 80, 400), isBeat(100, 80, 400), isBeat(120, 80, 200), isBeat(30, 10, 400)]));
console.log(JSON.stringify([
  musicFor({cls: 'open'}, 0, plan), musicFor({cls: 'quiz'}, 1, plan),
  musicFor({cls: 'reveal', title: 'Anime AQ'}, 2, plan), musicFor({cls: 'rhythm'}, 3, plan),
  musicFor({cls: 'beat', title: 'Film AQ'}, 4, plan), musicFor({cls: 'identity'}, 8, plan),
  musicFor({cls: 'end', title: 'Artist CZ'}, 9, plan), musicFor({cls: 'end'}, 9, null),
  musicFor({cls: 'rhythm'}, 3, plan, {url: 'M'}), musicFor({cls: 'rhythm'}, 3, plan, {url: 'S'}),
]));
})();
"""
    r = subprocess.run([node, "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    lines = r.stdout.strip().splitlines() if r.returncode == 0 else []
    got = json.loads(lines[-1]) if lines else r.stderr[:500]
    check("a plan with only pictures, fanart or videos (no music) is kept; an empty one is not",
          json.loads(lines[0]) == [True, True, None] if len(lines) > 1 else False, lines[:1])
    check("a beat is the bass a third above its last second, at most every 280 ms, never in near silence",
          json.loads(lines[1]) == [True, False, False, False] if len(lines) > 2 else False, lines[1:2])
    H, M, S = ({"url": "H", "kind": "track"}, {"url": "M", "kind": "track"}, {"url": "S", "kind": "theme"})
    check("a title's slide plays its music; the opening, 'who you were' and the end the hero; any other "
          "slide a song of the member's (by its place); a song that plays goes on, a title's theme "
          "does not run on under the next slide",
          got == [H, M, S, M, H, H, M, None, None, M], got)


# ── the plan, kept and ready ─────────────────────────────────────────────────
_calls = []


async def _fake_resolve(picks, adapter=None):
    _calls.append(1)
    return {"hero": None, "titles": {}, "trailers": {}, "openings": {}, "art": {}, "fanart": {},
            "complete": len(_calls) > 1}
_real_resolve = ws.resolve
ws.resolve = _fake_resolve
ws._plans.clear()
asyncio.run(ws.plan_for(UID, "all", "month:2026-11"))
asyncio.run(ws.plan_for(UID, "all", "month:2026-11"))
asyncio.run(ws.plan_for(UID, "all", "month:2026-11"))
check("a plan with a failed request is not kept; a complete one is, and the next open reads it",
      len(_calls) == 2, _calls)
asyncio.run(ws.plan_for(UID, "all", "month:2026-11", fresh=True))
check("...the nightly pass asks again (fresh)", len(_calls) == 3, _calls)
ws.resolve = _real_resolve
from src.services.wrapup_story import warm_periods  # noqa: E402
check("the nightly pass readies the last 30 days, this year and the month just ended",
      warm_periods(datetime(2026, 12, 3)) == ["30d", "year:2026", "month:2026-11"])
check("...in January also the year just closed, the one everybody opens then",
      warm_periods(datetime(2027, 1, 2)) == ["30d", "year:2027", "month:2026-12", "year:2026"])

check("no request left the suite for a real host (AniList, fanart.tv or any other)", not _outbound, _outbound)

check.done()
