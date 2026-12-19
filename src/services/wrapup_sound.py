"""Curatarr — the Wrap-Up's soundtrack, from the member's own server.

Spotify and Apple score their stories with the listener's own songs; a
self-hosted Wrap-Up has the files themselves. What plays (the music plan,
picked here, cued per slide in wrapup_sound.js):

* the hero - the member's most-played track of the period: the opening, the
  identity and the send-off;
* an artist's slide - the member's most-played track by that artist;
* a series' or an anime's slide - its theme song (Plex fetches TV themes; on
  Jellyfin where theme files exist). Films have none on either server; their
  slides keep what is playing.

Where in the song: Plex keeps a loudness curve per track (the one Plexamp
draws, ``/library/streams/{id}/levels``); the loudest 20 seconds are mostly
a chorus, so the clip starts there. Without a curve (Jellyfin) a quarter in,
at most a minute (BernardoGiordano/rewind's rule).

How it reaches the browser: the CSP allows media only from Curatarr itself,
and an <audio> element carries no Bearer token. So the server streams it
(Range passed through, no redirect followed - the token would go with it),
and each URL is signed for one member, one item and two hours
(Rewindarr's signed theme and track routes): a link cannot play anything the
member's own story did not pick, nor outlive its use. The paths come from
the server's own answers and are checked against the only shapes they may
have; a caller never names one.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import time
from typing import Optional

logger = logging.getLogger(__name__)

CLIP_S = 20                         # the window searched for the loudest part
MIN_TAIL_S = 45                     # what is left of the song from where it starts, at least
LINK_TTL_S = 2 * 3600
# A day and a bit: the nightly pass asks the server again for what it
# resolved the night before. Kept on disk too (services/wrapup_kept), so a
# restart does not leave every slide to ask while it plays.
_RESOLVED_TTL_S = 26 * 3600
_MAX_TRACKS = 40
_MAX_SHOWS = 12
_MAX_FILMS = 8
_MAX_FANART = 12               # artists asked at fanart.tv per story
_IDS_PER_TYPE = 8              # titles per medium the outside pictures are looked up for
TRAILER_START_S = 20           # past the studio cards
_resolved: dict = {}                # (server kind, item kind, key) -> (monotonic, entry or None)

_PLEX_KEY = re.compile(r"\d{1,12}")
_JF_KEY = re.compile(r"[0-9a-f]{32}")
KINDS = ("track", "theme", "trailer", "opening")


# ── where in the song ───────────────────────────────────────────────────────

def loudest_start(levels: list, duration_s: float, clip_s: float = CLIP_S) -> float:
    """Seconds into the track where the loudest ``clip_s`` begin, from an
    evenly spaced loudness curve (dB). Pure."""
    n = len(levels)
    if not n or duration_s <= clip_s:
        return 0.0
    step = duration_s / n
    w = max(1, round(clip_s / step))
    if w >= n:
        return 0.0
    run = sum(levels[:w])
    best, at = run, 0
    for i in range(1, n - w + 1):
        run += levels[i + w - 1] - levels[i - 1]
        if run > best:
            best, at = run, i
    return round(min(at * step, max(0.0, duration_s - MIN_TAIL_S)), 1)


STARTS = 3                          # places a song may be taken up at
STARTS_APART_S = 30                 # ... this far from each other


def loudest_starts(levels: list, duration_s: float, n: int = STARTS, clip_s: float = CLIP_S) -> list:
    """Up to ``n`` places to take the song up at, the loudest first, each
    STARTS_APART_S from the others: a song that comes back on a later slide
    began at the same bar every time, which wore off.
    Pure."""
    first = loudest_start(levels, duration_s, clip_s)
    out = [first]
    count = len(levels)
    if not count or duration_s <= clip_s:
        return out
    step = duration_s / count
    w = max(1, round(clip_s / step))
    last = max(0.0, duration_s - MIN_TAIL_S)
    sums, run = [], sum(levels[:w])
    for i in range(0, count - w + 1):
        if i:
            run += levels[i + w - 1] - levels[i - 1]
        sums.append((run, i))
    for _v, i in sorted(sums, key=lambda x: -x[0]):
        at = round(i * step, 1)
        if len(out) >= n:
            break
        if at <= last and all(abs(at - o) >= STARTS_APART_S for o in out):
            out.append(at)
    return out


def quarter_start(duration_s: float) -> float:
    """Without a curve: a quarter in, never more than a minute. Pure."""
    return round(min(max(duration_s, 0) / 4, 60.0), 1)


# ── what to play ────────────────────────────────────────────────────────────

def _server_key(value) -> Optional[str]:
    v = str(value or "")
    return v if (_PLEX_KEY.fullmatch(v) or _JF_KEY.fullmatch(v)) else None


def _key_sql(W):
    """A play's item id when it can be the media server's. An import keeps
    its own ("spotify:track:..."), and that sorts above every number: max()
    over a song played from both picked the import's id, which the server
    cannot play - the most played song had no sound and was not the hero
    (audit)."""
    from sqlalchemy import case
    return case((W.plex_item_id.notlike("%:%"), W.plex_item_id))


def _newest_key_sql(W):
    """max() of this is "<time of the play>|<id>" for the newest play that
    carries a server id (_key_sql): ``_newest(value)`` is that id. The media
    server gives an item a new id when a library is rebuilt, and the old
    plays keep the old one, so the most played songs of all time can all
    point to an id the server no longer has. max() of the id alone took an arbitrary one."""
    from sqlalchemy import func
    return func.strftime("%Y%m%d%H%M%S", W.viewed_at) + "|" + _key_sql(W)


def _newest(value):
    return str(value).split("|", 1)[1] if value and "|" in str(value) else None


_LIBRARY_TTL_S = 600
_library: dict = {"at": 0.0, "songs": {}}


def library_songs() -> dict:
    """{(artist, title) as the index writes them: {"key", "year"}} - every
    song the music library holds today, from the index the lyrics walk keeps
    (services/lyrics ``track_lyrics``). A play's own id is the one the song
    had when it was played; after a library was rebuilt many of a year's
    most played songs point to ids the server no longer has, even by
    their newest play. The index
    names the id of today. {} without an index. Kept ten minutes. Blocking."""
    # {} (no index: Jellyfin, a fresh install) is kept as well: asked again
    # for every song, a year's music opened the index once per song, tens of thousands of times
    if _library["at"] and time.monotonic() - _library["at"] < _LIBRARY_TTL_S:
        return _library["songs"]
    songs: dict = {}
    try:
        from src.services import lyrics
        from src.services.music_tags import _norm
        con = lyrics._connect()
        try:
            for key, artist, title, year in con.execute(
                    "SELECT plex_rating_key, artist, title, album_year FROM track_lyrics WHERE gone = 0"):
                if key and title:
                    songs.setdefault((_norm(artist), _norm(title)), {"key": str(key), "year": year})
        finally:
            con.close()
    except Exception as e:  # noqa: BLE001 - no index: the plays' own ids are used
        logger.info("[wrapup-sound] no song index: %s", e)
    _library.update(at=time.monotonic(), songs=songs)
    return songs


def song_key(title, artist, played_key=None) -> Optional[str]:
    """The id to ask the server for a song by: the library's of today,
    else the one its newest play carries."""
    from src.services.music_tags import _norm
    hit = library_songs().get((_norm(artist), _norm(title)))
    return (hit and _server_key(hit["key"])) or _server_key(played_key)


HERO_TRIES = 5                 # the next most played, when the server lost the first
PLAYLIST_TRACKS = 100          # "Your top songs": the period's most played, as a playlist


def playlist_tracks(user_id: int, scope: str, period_key: str, n: int = PLAYLIST_TRACKS, now=None) -> list:
    """[{"track", "artist", "key"|None, "plays"}] - the member's most played
    songs of the period, most played first, at most ``n``: what the Wrap-Up
    playlist holds (Spotify's "Your Top Songs"). A play is one that was
    listened to (finished, or not skipped: ``completed``), so a song skipped
    fifty times is no top song. ``key``: the song's id on the media server
    where a play carries one - a song only ever imported has none and is
    looked up by name. [] outside music. Blocking."""
    from sqlalchemy import case, func
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    from src.services.user_time import user_zone_by_id
    from src.services.wrapup_facts import a_play, resolve_period, scope_types
    if "music" not in scope_types(scope):
        return []
    period = resolve_period(period_key, now, user_zone_by_id(user_id))
    heard = func.sum(case((W.completed == True, 1), else_=0))      # noqa: E712
    with get_db_session() as db:
        rows = (db.query(W.title, W.series_title, func.max(_newest_key_sql(W)), heard)
                .filter(W.user_id == user_id, W.viewed_at >= period.start, W.viewed_at < period.end,
                        a_play(W), W.media_type == "music")
                .group_by(W.title, W.series_title).having(heard > 0)
                .order_by(heard.desc(), func.max(W.viewed_at).desc()).limit(int(n)).all())
    return [{"track": t, "artist": a, "key": song_key(t, a, _newest(k)), "plays": int(c)} for t, a, k, c in rows if t]


def pick(user_id: int, scope: str, period_key: str, now=None) -> dict:
    """{"hero": track|None, "artists": {artist: track}, "shows": {title:
    episode key}} for the member's period, from their own plays. A track is
    {"key", "title", "artist"}. Spotify plays not matched to the library
    have no key on the server and are left out. Blocking."""
    from sqlalchemy import func
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    from src.services.user_time import user_zone_by_id
    from src.services.wrapup_facts import a_play, resolve_period, scope_types
    period = resolve_period(period_key, now, user_zone_by_id(user_id))
    types = scope_types(scope)
    base = (W.user_id == user_id, W.viewed_at >= period.start, W.viewed_at < period.end, a_play(W))
    out: dict = {"hero": None, "hero_alts": [], "artists": {}, "shows": {}, "films": {}, "ids": {},
                 "mbids": {}, "fanart": {}}
    with get_db_session() as db:
        if "music" in types:
            # by listens, as the page's top songs are counted (wrapup_facts._music):
            # the song that opens the story is the page's number one
            from sqlalchemy import case
            heard = func.sum(case((W.completed == True, 1), else_=0))      # noqa: E712
            rows = (db.query(W.title, W.series_title, func.max(_newest_key_sql(W)), heard)
                    .filter(*base, W.media_type == "music")
                    .group_by(W.title, W.series_title).having(heard > 0)
                    .order_by(heard.desc(), func.max(W.viewed_at).desc())
                    .limit(_MAX_TRACKS * 3).all())
            for title, artist, key, _n in rows:
                key = song_key(title, artist, _newest(key))
                if not key:
                    continue
                track = {"key": key, "title": title, "artist": artist}
                if out["hero"] is None:
                    out["hero"] = track
                elif len(out["hero_alts"]) < HERO_TRIES - 1:
                    out["hero_alts"].append(track)
                if artist and artist not in out["artists"] and len(out["artists"]) < _MAX_TRACKS:
                    out["artists"][artist] = track
            # the artist's MusicBrainz id, the one most of their plays carry
            # (services/artist_ids keeps them right): fanart.tv is asked by it
            names = list(out["artists"])
            if names:
                from src.services.fanart_tv import MBID
                best: dict = {}
                for a, mbid, n in (db.query(W.series_title, W.artist_mbid, func.count())
                                   .filter(*base, W.media_type == "music", W.series_title.in_(names),
                                           W.artist_mbid.isnot(None))
                                   .group_by(W.series_title, W.artist_mbid)):
                    if MBID.fullmatch(str(mbid or "").lower()) and n > best.get(a, ("", 0))[1]:
                        best[a] = (str(mbid).lower(), n)
                # in the order of the plays: fanart.tv is asked for the first few,
                # and those were the first of the alphabet, not the most heard
                out["mbids"] = {a: best[a][0] for a in names if a in best}
        video = [t for t in types if t in ("show", "anime")]
        if video:
            rows = (db.query(W.series_title, func.max(_newest_key_sql(W)), func.count())
                    .filter(*base, W.media_type.in_(video), W.series_title.isnot(None))
                    .group_by(W.series_title).order_by(func.count().desc()).limit(_MAX_SHOWS).all())
            for title, key, _n in rows:
                if _server_key(_newest(key)):
                    out["shows"][title] = _newest(key)
        if "movie" in types:
            total = func.sum(func.coalesce(W.view_offset_ms, W.duration_ms, 0))
            rows = (db.query(W.title, func.max(_newest_key_sql(W)), total)
                    .filter(*base, W.media_type == "movie")
                    .group_by(W.title).order_by(total.desc()).limit(_MAX_FILMS).all())
            for title, key, _n in rows:
                if _server_key(_newest(key)):
                    out["films"][title] = _newest(key)
        # the ids the outside sources are asked by (services/wrapup_openings)
        from src.services.wrapup_facts import _identities
        vt = [t for t in types if t in ("show", "anime", "movie")]
        if vt:
            key = func.coalesce(W.series_title, W.title)
            total = func.sum(func.coalesce(W.view_offset_ms, W.duration_ms, 0))
            # each medium's own most watched: a year of series once left its
            # anime (ranked low among all video) without an id and so without pictures
            items = []
            for mt in vt:
                rows = (db.query(key, total).filter(*base, W.media_type == mt)
                        .group_by(key).order_by(total.desc()).limit(_IDS_PER_TYPE).all())
                items += [{"title": t, "media_type": mt} for t, _n in rows if t]
            idents = _identities(db, items)
            profiles = _profile_ids(db, items)
            watched = _anime_episodes(db, W, base, [it["title"] for it in items if it["media_type"] == "anime"])
            arr = _arr_index()
            for it in items:
                mi = idents.get((it["title"].lower(), it["media_type"]))
                pr = profiles.get((it["title"].lower(), it["media_type"])) or {}
                anilist = (mi and mi.anilist_id) or pr.get("anilist_id")
                tmdb = (mi and mi.tmdb_id) or pr.get("tmdb_id")
                svc = "radarr" if it["media_type"] == "movie" else "sonarr"
                tvdb = (mi and mi.tvdb_id) or (arr.get((svc, it["title"].lower())) or {}).get("tvdb")
                if anilist or tmdb or tvdb:
                    out["ids"][it["title"]] = {"media_type": it["media_type"], "anilist_id": anilist,
                                               "tmdb_id": tmdb, "tvdb_id": tvdb if svc == "sonarr" else None}
                    if watched.get(it["title"]):
                        season, episode = watched[it["title"]]
                        out["ids"][it["title"]]["episode"] = episode
                        if season > 1:
                            out["ids"][it["title"]]["season"] = season
            out["fanart"] = _arr_fanart(items, out["ids"], arr)
    return out


def _anime_episodes(db, W, base, titles: list) -> dict:
    """{anime: (season, middle episode)} of the season the member watched
    most of it in the period: the opening is picked by both (a later season
    is its own AniList entry - wrapup_openings.season_entry - and a second
    cour has its own opening). Specials (season 0) are no season."""
    if not titles:
        return {}
    eps: dict = {}
    for name, season, ep in (db.query(W.series_title, W.season, W.episode)
                             .filter(*base, W.media_type == "anime", W.series_title.in_(titles),
                                     W.episode.isnot(None))):
        if season is None or season >= 1:
            eps.setdefault(name, {}).setdefault(int(season or 1), []).append(int(ep))
    out = {}
    for name, seasons in eps.items():
        season = max(seasons, key=lambda s: (len(seasons[s]), s))
        got = sorted(seasons[season])
        out[name] = (season, got[len(got) // 2])
    return out


# The arrs' artwork hosts (TheTVDB for Sonarr, TMDB for Radarr, fanart.tv):
# the image proxy serves exactly these.
_ART_URL = re.compile(r"https://(?:artworks[.]thetvdb[.]com|image[.]tmdb[.]org|assets[.]fanart[.]tv)/"
                      r"[A-Za-z0-9_./()%-]+[.](?:jpg|jpeg|png|webp)")


def _art_url(url) -> Optional[str]:
    url = str(url or "")
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    if not _ART_URL.fullmatch(url):
        return None
    # TMDB's original is up to 4K; the slide needs no more than 1280 wide
    return url.replace("image.tmdb.org/t/p/original/", "image.tmdb.org/t/p/w1280/")


# The index covers the whole arr library and the Tonight card asks for it on
# every home page load; it changes only when a library cache entry is
# replaced (a refresh), so it is rebuilt then. Callers only read it.
_INDEX_MEMO: dict = {"sig": None, "index": {}}


def _arr_index() -> dict:
    """{(service, lower title) | ("tmdb", id): {"bg"?, "logo"?, "tvdb"?}}
    from the Sonarr/Radarr library Curatarr already holds (routers/library's
    cache). Blocking. Shared: callers must not change it."""
    try:
        from src.routers.library import _LIB_CACHE
    except Exception:   # noqa: BLE001 - no library cache: no fanart
        return {}
    sig = tuple((svc, id(e), (e or {}).get("at"), id((e or {}).get("items_raw")))
                for svc in ("sonarr", "radarr") for e in (_LIB_CACHE.get(svc),))
    if _INDEX_MEMO["sig"] == sig:
        return _INDEX_MEMO["index"]
    index = _build_arr_index(_LIB_CACHE)
    _INDEX_MEMO.update(sig=sig, index=index)
    return index


def _build_arr_index(lib_cache: dict) -> dict:
    index: dict = {}
    for svc in ("sonarr", "radarr"):
        for it in (lib_cache.get(svc) or {}).get("items_raw") or []:
            if not isinstance(it, dict):
                continue
            pics: dict = {}
            for im in it.get("images") or []:
                kind = {"fanart": "bg", "clearlogo": "logo"}.get((im or {}).get("coverType"))
                url = kind and _art_url((im or {}).get("remoteUrl"))
                if url and kind not in pics:
                    pics[kind] = url
            if svc == "sonarr" and str(it.get("tvdbId") or "").isdigit() and int(it["tvdbId"]):
                pics["tvdb"] = int(it["tvdbId"])
            if not pics:
                continue
            if it.get("title"):
                index.setdefault((svc, str(it["title"]).lower()), pics)
            if svc == "radarr" and str(it.get("tmdbId") or "").isdigit():
                index.setdefault(("tmdb", int(it["tmdbId"])), pics)
    return index


def _arr_fanart(items: list, ids: dict, index: Optional[dict] = None) -> dict:
    """{title: {"bg"?, "logo"?}}: the series' and films' fanart (a wide
    background) and clear logo from the arrs' library (_arr_index) - nothing
    is asked outside for it. By title, a film also by its TMDB id."""
    index = _arr_index() if index is None else index
    out: dict = {}
    for it in items:
        svc = "radarr" if it["media_type"] == "movie" else "sonarr"
        tmdb = (ids.get(it["title"]) or {}).get("tmdb_id")
        pics = index.get((svc, it["title"].lower())) or (
            svc == "radarr" and tmdb and index.get(("tmdb", int(tmdb))))
        pics = {k: v for k, v in (pics or {}).items() if k in ("bg", "logo")}
        if pics:
            out[it["title"]] = pics
    return out


def _profile_ids(db, items: list) -> dict:
    """{(lower title, media_type): {"anilist_id", "tmdb_id"}} from the
    enrichment profiles. MediaIdentity has an AniList or TMDB id only when
    the media server names it, and Plex's own agents name TVDB for series:
    in practice no anime and no series carried either id there,
    while their profiles nearly all had them."""
    from sqlalchemy import func
    from src.database.models import EnrichmentStatus as ES
    names = list({it["title"].lower() for it in items})
    if not names:
        return {}
    keys: dict = {}
    for key, title, cat in (db.query(ES.plex_rating_key, ES.title, ES.media_category)
                            .filter(ES.enriched == True, func.lower(ES.title).in_(names))):  # noqa: E712
        if key and title:
            keys.setdefault(f"enriched:{cat}:{key}", (title.lower(), cat))
    if not keys:
        return {}
    try:
        from src.cache.metadata_cache import MetadataCache
        with MetadataCache() as cache:
            docs = cache.get_cache_many(list(keys))
    except Exception as e:   # noqa: BLE001 - no profiles, no outside pictures
        logger.debug("[wrapup-sound] profiles not read: %s", e)
        return {}
    out: dict = {}
    for k, entry in docs.items():
        doc = (entry or {}).get("response") or {}
        got = out.setdefault(keys[k], {})
        for f in ("anilist_id", "tmdb_id"):
            v = doc.get(f) if isinstance(doc, dict) else None
            if not got.get(f) and str(v or "").isdigit():
                got[f] = int(v)
    return out


# ── the server's answers (through the adapter: services/media_server) ──────

async def _resolve_one(adapter, client, kind: str, key: str, failed: Optional[list] = None) -> Optional[dict]:
    """{"path", "start"} for one item, kept for hours, or None. A request
    that failed is told in ``failed`` and not kept."""
    from src.services import wrapup_kept
    mem = (adapter.kind, kind, key)
    hit = _resolved.get(mem)
    if hit and time.monotonic() - hit[0] < _RESOLVED_TTL_S:
        return hit[1]
    kept = await wrapup_kept.load("resolved", mem)
    if kept and kept[0] < _RESOLVED_TTL_S:
        _resolved[mem] = (time.monotonic() - kept[0], kept[1])
        return kept[1]
    try:
        if kind == "trailer":
            raw = await adapter.video_trailer(client, key)
            entry = raw and {"path": raw["path"],
                             "start": round(min(TRAILER_START_S, raw["duration_s"] * 0.15), 1)}
        elif kind == "track":
            raw = await adapter.audio_track(client, key)
            entry = raw and {"path": raw["path"],
                             "start": loudest_start(raw["levels"], raw["duration_s"]) if raw.get("levels")
                             else quarter_start(raw["duration_s"])}
            if entry and raw.get("levels"):
                entry["starts"] = loudest_starts(raw["levels"], raw["duration_s"])
        else:
            raw = await adapter.audio_theme(client, key)
            entry = raw and {"path": raw["path"], "start": 0.0}
    except Exception as e:   # noqa: BLE001 - one title without music: the slide keeps what plays
        # Not kept: a refused or unreachable server (a stale token)
        # must not leave the story silent for hours after it is fixed.
        logger.debug("[wrapup-sound] %s %s not resolved: %s", kind, key, e)
        if failed is not None:
            failed.append(f"{type(e).__name__}: {e}"[:200])
        return None
    _resolved[mem] = (time.monotonic(), entry or None)
    await wrapup_kept.store("resolved", mem, entry or None, _RESOLVED_TTL_S)
    return entry or None


async def _outside(picks: dict, out: dict) -> None:
    """Openings and character art / scene stills for the period's titles,
    each behind its switch (services/wrapup_openings). Never raises."""
    import asyncio
    from src.config import settings
    from src.services import wrapup_openings as wo
    want_op, want_art = bool(settings.WRAPUP_OPENINGS), bool(settings.WRAPUP_CHARACTERS)
    await _fanart_tv(picks, out)
    if not (want_op or want_art):
        return

    async def one(title, ids):
        try:
            if ids["media_type"] == "anime" and ids.get("anilist_id"):
                # the season that was watched has its own entry and its own opening
                aid = (await wo.season_entry(ids["anilist_id"], ids["season"]) if (ids.get("season") or 1) > 1
                       else ids["anilist_id"])
                if want_op and await wo.opening(aid, episode=ids.get("episode")):
                    out["openings"][title] = {"kind": "opening", "key": wo.opening_key(aid, ids.get("episode")),
                                              "start": 0.0, "label": title}
                if want_art:
                    chars = await wo.characters(ids["anilist_id"])
                    if chars:
                        out["art"][title] = [c["image"] for c in chars]
            elif want_art and ids.get("tmdb_id"):
                pics = await wo.stills(ids["tmdb_id"], "movie" if ids["media_type"] == "movie" else "tv")
                if pics:
                    out["art"][title] = pics
            # A title the arrs gave no fanart for (not in the library any
            # more, or under another name) stood on its cover blown up to
            # the screen's width - a smear: its best
            # scene from TMDB, wide, is its background.
            if want_art and ids.get("tmdb_id") and not (out["fanart"].get(title) or {}).get("bg"):
                wide = await wo.stills(ids["tmdb_id"], "movie" if ids["media_type"] == "movie" else "tv")
                if wide:
                    out["fanart"].setdefault(title, {})["bg"] = wide[0].replace("/t/p/w780/", "/t/p/w1280/")
        except Exception as e:   # noqa: BLE001 - one title without extras
            logger.debug("[wrapup-sound] extras for %s: %s", title, e)
    await asyncio.gather(*(one(t, i) for t, i in (picks.get("ids") or {}).items()))


async def _fanart_tv(picks: dict, out: dict) -> None:
    """From fanart.tv, when a key is set (services/fanart_tv): the artists'
    backgrounds and logos, and the series' and films' logos and drawn
    characters. What the arrs already gave stays first. Never raises."""
    import asyncio
    from src.config import settings
    if not settings.fanart_key:
        return
    from src.services import fanart_tv
    sem = asyncio.Semaphore(4)
    fanart = out.setdefault("fanart", {})

    def merge(name, got):
        if not got:
            return
        have = fanart.setdefault(name, {})
        if "bg" in have and have.get("bg") != got.get("bg"):
            got = {k: v for k, v in got.items() if k != "bg_credit"}   # the credit is the other picture's
        for k, v in got.items():
            have.setdefault(k, v)

    video_names = set(picks.get("ids") or {}) | set(picks.get("shows") or {}) | set(picks.get("films") or {})

    async def artist(name, mbid):
        async with sem:
            got = await fanart_tv.artist(mbid)
        if got:
            out.setdefault("fanart_music", {})[name] = dict(got)
        if name not in video_names:
            merge(name, got)

    async def title(name, ids):
        kind, id_ = (("movies", ids.get("tmdb_id")) if ids.get("media_type") == "movie"
                     else ("tv", ids.get("tvdb_id")))
        if id_:
            async with sem:
                merge(name, await fanart_tv.title(kind, id_))
    try:
        await asyncio.gather(*(artist(a, m) for a, m in list((picks.get("mbids") or {}).items())[:_MAX_FANART]),
                             *(title(t, i) for t, i in (picks.get("ids") or {}).items()))
    except Exception as e:   # noqa: BLE001 - no backgrounds: the slides keep their colours
        logger.debug("[wrapup-sound] fanart.tv: %s", e)


async def resolve(picks: dict, adapter=None) -> dict:
    """{"hero": item|None, "titles": {title: item}} where an item is
    {"kind", "key", "start", "label"}; what the server has no audio for is
    left out. Never raises."""
    import asyncio
    # ``music_titles`` / ``fanart_music``: an artist's song and pictures by
    # the artist's name, apart from a series or a film of the same name -
    # one map for both gave one of them the other's theme and background.
    out: dict = {"hero": None, "titles": {}, "music_titles": {}, "trailers": {}, "openings": {}, "art": {},
                 "fanart_music": {},
                 "fanart": {t: dict(v) for t, v in (picks.get("fanart") or {}).items()}}
    await _outside(picks, out)
    try:
        if adapter is None:
            from src.services.media_server import get_adapter
            adapter = get_adapter()
    except Exception as e:   # noqa: BLE001 - no server, no soundtrack: the story plays silent
        logger.debug("[wrapup-sound] no media server: %s", e)
        return out
    jobs = []
    if picks.get("hero"):
        jobs.append(("hero", None, "track", picks["hero"]))
    jobs += [("artist", artist, "track", t) for artist, t in (picks.get("artists") or {}).items()]
    video_names = set(picks.get("shows") or {}) | set(picks.get("films") or {}) | set(picks.get("ids") or {})
    jobs += [("title", title, "theme", {"key": key, "title": title}) for title, key in (picks.get("shows") or {}).items()]
    jobs += [("trailer", title, "trailer", {"key": key, "title": title}) for title, key in (picks.get("films") or {}).items()]
    sem = asyncio.Semaphore(4)
    failed: list = []

    async def one(client, job):
        role, title, kind, t = job
        async with sem:
            entry = await _resolve_one(adapter, client, kind, t["key"], failed)
        if not entry:
            return
        label = f"{t['title']} — {t['artist']}" if kind == "track" and t.get("artist") else t["title"]
        item = {"kind": kind, "key": t["key"], "start": entry["start"], "label": label}
        if len(entry.get("starts") or []) > 1:
            item["starts"] = entry["starts"]
        if role == "hero":
            out["hero"] = item
        elif role == "artist":
            out["music_titles"][title] = item
            if title not in video_names:
                out["titles"][title] = item     # as before, for a name only an artist has
        elif role == "trailer":
            out["trailers"][title] = item
        else:
            out["titles"][title] = item
    try:
        async with adapter._client() as client:
            await asyncio.gather(*(one(client, j) for j in jobs))
            for t in picks.get("hero_alts") or []:
                if out["hero"]:
                    break               # the server has the most played one
                await one(client, ("hero", None, "track", t))
    except Exception as e:   # noqa: BLE001 - the server is away: what was found, or silence
        logger.debug("[wrapup-sound] soundtrack not resolved: %s", e)
        failed.append(f"{type(e).__name__}: {e}"[:200])
    if failed and not (out["hero"] or out["titles"] or out["trailers"]):
        # the story then plays without music: say why where the owner looks
        logger.warning("[wrapup-sound] the media server answered none of %d requests (%s) - "
                       "the story plays without its music", len(jobs), failed[0])
    out["complete"] = not failed
    return out


# ── the plan, ready before the story opens ─────────────────────────────────
# A story waited seconds for its music: the picks, the media server's
# answers and the outside pictures were all asked when it opened. The resolved plan is kept per member and period, and the
# custodian's nightly pass (wrapup_story.pregenerate_all -> warm) resolves
# the ones a member is likely to open, so the first tap finds it ready. A
# plan with a failed request is not kept: a fixed server or key shows at
# the next open. Kept on disk too (services/wrapup_kept): in memory only, a
# restart or deploy dropped every plan until the next nightly pass, and the
# story resolved its music while it played.
PLAN_TTL_S = 3 * 86400         # the nightly pass replaces it; a night missed still opens ready
_plans: dict = {}


async def plan_for(user_id: int, scope: str, period: str, fresh: bool = False) -> dict:
    """The resolved soundtrack (resolve) of one member's period, kept."""
    from src.database.runner import run_read
    from src.services import wrapup_kept
    key = (int(user_id), scope, period)
    if not fresh:
        hit = _plans.get(key)
        if hit and time.monotonic() - hit[0] < PLAN_TTL_S:
            return hit[1]
        kept = await wrapup_kept.load("plan", key)
        if kept and kept[0] < PLAN_TTL_S and isinstance(kept[1], dict):
            _plans[key] = (time.monotonic() - kept[0], kept[1])
            return kept[1]
    sound = await resolve(await run_read(pick, user_id, scope, period))
    if sound.get("complete"):
        _plans[key] = (time.monotonic(), sound)
        await wrapup_kept.store("plan", key, sound, PLAN_TTL_S)
    return sound


# ── signed links ────────────────────────────────────────────────────────────

def _secret() -> bytes:
    from src.config import settings
    key = settings.effective_jwt_secret
    if not key:
        raise RuntimeError("no signing key yet (setup not finished)")
    return hashlib.sha256(b"wrapup-audio:" + key.encode()).digest()


def sign(user_id: int, kind: str, key: str, exp: int) -> str:
    mac = hmac.new(_secret(), f"{int(user_id)}:{kind}:{key}:{int(exp)}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:24]).decode().rstrip("=")


def verify(user_id: int, kind: str, key: str, exp: int, sig: str, now: Optional[float] = None) -> bool:
    if kind == "opening":
        from src.services.wrapup_openings import OPENING_KEY
        shaped = bool(OPENING_KEY.fullmatch(str(key or "")))
    else:
        shaped = bool(_server_key(key))
    if kind not in KINDS or not shaped or int(exp) < (now or time.time()):
        return False
    try:
        return hmac.compare_digest(sign(user_id, kind, key, exp), str(sig or ""))
    except RuntimeError:
        return False


def public(user_id: int, sound: dict, now: Optional[float] = None) -> dict:
    """The plan for the browser: each item with its signed URL."""
    exp = int((now or time.time()) + LINK_TTL_S)

    def url(item):
        return (f"/api/wrapup/audio/{item['kind']}/{item['key']}"
                f"?u={int(user_id)}&exp={exp}&sig={sign(user_id, item['kind'], item['key'], exp)}")
    dress = lambda it: {"url": url(it), "start": it["start"], "label": it["label"],  # noqa: E731
                        "kind": it["kind"], **({"starts": it["starts"]} if it.get("starts") else {})}
    return {"hero": dress(sound["hero"]) if sound.get("hero") else None,
            "titles": {t: dress(it) for t, it in (sound.get("titles") or {}).items()},
            "music_titles": {t: dress(it) for t, it in (sound.get("music_titles") or {}).items()},
            "fanart_music": dict(sound.get("fanart_music") or {}),
            "trailers": {t: dress(it) for t, it in (sound.get("trailers") or {}).items()},
            "openings": {t: dress(it) for t, it in (sound.get("openings") or {}).items()},
            "art": dict(sound.get("art") or {}),
            "fanart": dict(sound.get("fanart") or {})}


# ── streaming it ────────────────────────────────────────────────────────────

_PASS = ("content-type", "content-length", "content-range", "accept-ranges", "last-modified", "etag")


async def open_stream(kind: str, key: str, range_header: Optional[str], adapter=None):
    """(status, headers, body iterator, close) for one signed item, or None
    when the server has nothing (or something that is not audio) for it."""
    if kind == "opening":
        from src.services.wrapup_openings import open_opening
        return await open_opening(key, range_header)
    if adapter is None:
        from src.services.media_server import get_adapter
        adapter = get_adapter()
    client = adapter._client()
    try:
        entry = await _resolve_one(adapter, client, kind, key)
        target = adapter.audio_request(kind, (entry or {}).get("path") or "")
        if not target:
            await client.aclose()
            return None
        url, headers = target
        if range_header and re.fullmatch(r"bytes=\d*-\d*", range_header.strip()):
            headers = {**headers, "Range": range_header.strip()}
        req = client.build_request("GET", url, headers=headers)
        resp = await client.send(req, stream=True, follow_redirects=False)
        hops = 0
        while kind == "trailer" and resp.status_code in (301, 302, 303, 307, 308):
            # a cinema trailer lives with the trailer service and its CDN: a
            # few hops, only there, and the server's token stays behind
            nxt = getattr(adapter, "trailer_location", lambda _loc: None)(resp.headers.get("location", ""))
            await resp.aclose()
            hops += 1
            # the host's name is not enough: every address it resolves to
            # must be on the internet (no LAN address behind a CDN name)
            from src.services.setup_icons import _public_ok
            if not nxt or hops > 3 or not await _public_ok(nxt):
                await client.aclose()
                return None
            hop = {"Range": headers["Range"]} if "Range" in headers else {}
            resp = await client.send(client.build_request("GET", nxt, headers=hop), stream=True, follow_redirects=False)
    except Exception:
        await client.aclose()
        raise
    ctype = resp.headers.get("content-type", "")
    media = ("video/",) if kind == "trailer" else ("audio/",)
    if resp.status_code not in (200, 206) or not (ctype.startswith(media) or ctype.startswith("application/octet")):
        await resp.aclose()
        await client.aclose()
        return None

    async def close():
        await resp.aclose()
        await client.aclose()
    out_headers = {k: v for k, v in resp.headers.items() if k.lower() in _PASS}
    out_headers["Cache-Control"] = "private, max-age=3600"
    return resp.status_code, out_headers, resp.aiter_bytes(), close
