"""Curatarr — what an anime looks and sounds like in the Wrap-Up story.

* the opening: animethemes.moe, the community archive of anime openings and
  endings (WebM, VP9 + Opus - every current browser plays it), found by the
  AniList id Curatarr already holds. A clean version (no credits) first,
  720p before 1080p. Streamed through Curatarr with the browser's Range, so
  only what the slide plays crosses the line;
* the characters: AniList's main characters by popularity, drawn - never the
  voice actor;
* a live-action title's scenes: TMDB backdrops without text, the characters
  in their roles - never a cast photo.

Only ids leave: the AniList id to animethemes and AniList, the TMDB id to
TMDB, a file's name to animethemes' CDN. No title, no member, no history.
Each is a switch (settings WRAPUP_OPENINGS, WRAPUP_CHARACTERS); off, nothing
is asked. Answers are kept for a week (none for an hour), across restarts
(services/wrapup_kept), so a story opened again asks nothing. Never raises: a source that is away leaves the slide in
its colours.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Optional

import httpx

from src.services.http_client import USER_AGENT

logger = logging.getLogger(__name__)

ANIMETHEMES_API = "https://rs.animethemes.moe/graphql"
ANILIST_API = "https://graphql.anilist.co"
TMDB_API = "https://api.themoviedb.org/3"
# The only addresses a stream or an image may come from.
OPENING_URL = re.compile(r"https://v[.]animethemes[.]moe/[A-Za-z0-9_.-]+[.]webm")
CHARACTER_IMG = re.compile(r"https://s4[.]anilist[.]co/file/anilistcdn/character/[a-z]+/[A-Za-z0-9_.-]+")
_TTL_S, _MISS_TTL_S = 7 * 86400, 3600
_cache: dict = {}


async def _kept(key):
    from src.services import wrapup_kept
    hit = _cache.get(key)
    if hit is None:
        disk = await wrapup_kept.load("openings", key)
        if disk:
            hit = _cache[key] = (time.monotonic() - disk[0], disk[1])
    if hit and time.monotonic() - hit[0] < (_TTL_S if hit[1] else _MISS_TTL_S):
        return True, hit[1]
    return False, None


async def _keep(key, value):
    from src.services import wrapup_kept
    _cache[key] = (time.monotonic(), value)
    await wrapup_kept.store("openings", key, value, _TTL_S if value else _MISS_TTL_S)
    return value


def covers(spec, episode: int) -> bool:
    """Whether animethemes' episode list ("1-13", "14-25, 27", "5") holds
    ``episode``. Pure."""
    for part in str(spec or "").split(","):
        m = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+))?\s*", part)
        if m and int(m.group(1)) <= episode <= int(m.group(2) or m.group(1)):
            return True
    return False


def pick_video(themes: list, episode: Optional[int] = None) -> Optional[dict]:
    """The opening to play from animethemes' themes: the one that ran over
    ``episode`` (where the member watched - a second cour has its own), else
    the first (sequence 1 or none). Of its versions the first; never one
    marked as a spoiler or as not safe for work (a later version often shows
    what the story has not told yet, and the member may not be that far). A
    clean video (nc) before one with credits, 720p before larger and
    smaller. {"link", "nc", "resolution", "sequence"} or None. Pure."""
    ops = [t for t in themes or [] if t.get("type") == "OP"]
    ops.sort(key=lambda t: t.get("sequence") or 1)

    def safe(theme):
        return sorted((e for e in theme.get("entries") or [] if not e.get("nsfw") and not e.get("spoiler")),
                      key=lambda e: e.get("version") or 1)
    if episode:
        ops.sort(key=lambda t: not any(covers(e.get("episodes"), episode) for e in safe(t)))   # stable
    for theme in ops:
        for entry in safe(theme):
            videos = [v for v in ((entry.get("videos") or {}).get("nodes") or [])
                      if OPENING_URL.fullmatch(v.get("link") or "")]
            if videos:
                best = min(videos, key=lambda v: (not v.get("nc"), abs((v.get("resolution") or 720) - 720)))
                return {"link": best["link"], "nc": bool(best.get("nc")), "resolution": best.get("resolution"),
                        "sequence": theme.get("sequence") or 1}
    return None


SEASON_FORMATS = ("TV", "TV_SHORT", "ONA")


async def season_entry(anilist_id: int, season: int, client: Optional[httpx.AsyncClient] = None) -> int:
    """The AniList id of an anime's ``season``: AniList keeps every season
    as an entry of its own, linked to the one before as its SEQUEL. From the
    first season's id the chain is walked ``season - 1`` steps over series
    (films and OVAs in between are no season). The id it reached - the
    first season's when the chain ends early or cannot be asked. Sends: the
    AniList id. Kept a week."""
    aid = int(anilist_id)
    for _ in range(max(0, int(season or 1) - 1)):
        key = ("sequel", aid)
        known, nxt = await _kept(key)
        if not known:
            query = ("query ($id: Int) { Media(id: $id) { relations { edges { relationType(version: 2) "
                     "node { id type format } } } } }")       # fields checked live, 2026-12-04
            try:
                from src.services.media_enricher import _anilist_note, _anilist_set_backoff, _anilist_wait
                await _anilist_wait()
                r = await _post(client, ANILIST_API, {"query": query, "variables": {"id": aid}},
                                on_429=_anilist_set_backoff, on_headers=_anilist_note)
                edges = ((((r or {}).get("data") or {}).get("Media") or {}).get("relations") or {}).get("edges") or []
                nxt = next((int(e["node"]["id"]) for e in edges
                            if e.get("relationType") == "SEQUEL" and (e.get("node") or {}).get("type") == "ANIME"
                            and (e.get("node") or {}).get("format") in SEASON_FORMATS), None)
                await _keep(key, nxt)
            except Exception as e:   # noqa: BLE001 - AniList is away: the first season's opening
                logger.debug("[wrapup-openings] AniList sequel of %s: %s", aid, e)
                return int(anilist_id)
        if not nxt:
            return int(anilist_id)
        aid = nxt
    return aid


OPENING_KEY = re.compile(r"(\d{1,9})(?:e(\d{1,4}))?")


def opening_key(anilist_id: int, episode: Optional[int] = None) -> str:
    """What a signed opening link names: the AniList id, and the episode the
    opening is picked by ("16498e20")."""
    return f"{int(anilist_id)}e{int(episode)}" if episode else str(int(anilist_id))


async def opening(anilist_id: int, client: Optional[httpx.AsyncClient] = None,
                  episode: Optional[int] = None) -> Optional[dict]:
    """The anime's opening video (pick_video, by ``episode`` when given), or
    None. Sends: the AniList id. The anime's themes are kept, so another
    episode asks nothing."""
    key = ("op", int(anilist_id))
    known, value = await _kept(key)
    if known:
        return pick_video(value, episode)
    # fields as animethemes' schema names them (introspected 2026-12-03)
    query = ("query ($id: [Int!]) { filterAnimeByExternalSite(site: ANILIST, id: $id) { themes { type sequence "
             "entries { version episodes nsfw spoiler videos { nodes { link resolution nc } } } } } }")
    try:
        r = await _post(client, ANIMETHEMES_API, {"query": query, "variables": {"id": [int(anilist_id)]}})
        anime = (((r or {}).get("data") or {}).get("filterAnimeByExternalSite") or [None])[0] or {}
        themes = anime.get("themes") or []
        # kept only when there is an opening to play: a miss is asked again sooner
        return pick_video(await _keep(key, themes if pick_video(themes) else None), episode)
    except Exception as e:   # noqa: BLE001 - away: no opening, the theme song plays
        logger.debug("[wrapup-openings] animethemes for %s: %s", anilist_id, e)
        return None


async def characters(anilist_id: int, n: int = 5, client: Optional[httpx.AsyncClient] = None) -> list:
    """The anime's main characters, most loved first, as AniList draws them:
    [{"name", "image"}]. Sends: the AniList id."""
    key = ("chars", int(anilist_id))
    known, value = await _kept(key)
    if known:
        return value or []
    query = ("query ($id: Int) { Media(id: $id) { characters(role: MAIN, sort: FAVOURITES_DESC, perPage: 8) "
             "{ nodes { name { full } image { large } } } } }")
    try:
        from src.services.media_enricher import _anilist_note, _anilist_set_backoff, _anilist_wait
        await _anilist_wait()
        r = await _post(client, ANILIST_API, {"query": query, "variables": {"id": int(anilist_id)}},
                        on_429=_anilist_set_backoff, on_headers=_anilist_note)
        nodes = ((((r or {}).get("data") or {}).get("Media") or {}).get("characters") or {}).get("nodes") or []
        out = [{"name": (nd.get("name") or {}).get("full") or "", "image": (nd.get("image") or {}).get("large")}
               for nd in nodes if CHARACTER_IMG.fullmatch((nd.get("image") or {}).get("large") or "")
               and "default" not in ((nd.get("image") or {}).get("large") or "")][:n]
        return await _keep(key, out)
    except Exception as e:   # noqa: BLE001 - no characters: the slide keeps its colours
        logger.debug("[wrapup-openings] AniList characters for %s: %s", anilist_id, e)
        return []


async def stills(tmdb_id: int, kind: str, n: int = 5, client: Optional[httpx.AsyncClient] = None) -> list:
    """A live-action title's scenes: TMDB backdrops without text, best rated
    first (image.tmdb.org URLs). Sends: the TMDB id and the TMDB key."""
    from src.config import settings
    key_ = settings.tmdb_key
    if not key_ or kind not in ("movie", "tv"):
        return []
    key = ("stills", kind, int(tmdb_id))
    known, value = await _kept(key)
    if known:
        return value or []
    try:
        r = await _get(client, f"{TMDB_API}/{kind}/{int(tmdb_id)}/images",
                       {"api_key": key_, "include_image_language": "null"})
        rows = sorted((r or {}).get("backdrops") or [], key=lambda b: -(b.get("vote_average") or 0))
        out = [f"https://image.tmdb.org/t/p/w780{b['file_path']}" for b in rows
               if re.fullmatch(r"/[A-Za-z0-9]+[.](jpg|png)", b.get("file_path") or "")][:n]
        return await _keep(key, out)
    except Exception as e:   # noqa: BLE001 - no stills: the slide keeps its colours
        logger.debug("[wrapup-openings] TMDB stills for %s/%s: %s", kind, tmdb_id, e)
        return []


async def _post(client, url, body, on_429=None, on_headers=None):
    """A GraphQL call. {} for a 404 (the id is dead: kept as nothing); raises
    for a throttle, an outage, or an answer that is only ``errors`` -
    AnimeThemes and AniList put those in a 200, and reading one as "no
    opening" kept the miss for an hour (API audit, 2026-12-03)."""
    from src.services.http_client import tls_context
    own = client is None
    client = client or httpx.AsyncClient(verify=tls_context(), timeout=15)
    try:
        r = await client.post(url, json=body, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        if on_headers:
            on_headers(r.headers)
        if r.status_code == 429 and on_429:
            on_429(r.headers)
        if r.status_code == 404:
            return {}
        r.raise_for_status()
        data = r.json()
        # Errors with nothing beside them - no data, or every field null
        # ({"data": {"filterAnimeByExternalSite": null}}) - are no answer.
        got = data.get("data") if isinstance(data, dict) else None
        if isinstance(data, dict) and data.get("errors") and not (
                isinstance(got, dict) and any(v is not None for v in got.values())):
            raise httpx.HTTPError(f"GraphQL errors from {r.url.host}: {str(data['errors'])[:120]}")
        return data
    finally:
        if own:
            await client.aclose()


async def _get(client, url, params):
    from src.services.http_client import tls_context
    own = client is None
    client = client or httpx.AsyncClient(verify=tls_context(), timeout=15)
    try:
        r = await client.get(url, params=params, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        if url.startswith(TMDB_API):
            from src.services import key_health
            await key_health.note_status("tmdb", r.status_code)
        if r.status_code >= 400:
            # not raise_for_status(): its message carries the whole URL, and
            # this one holds the TMDB key as ?api_key=
            raise httpx.HTTPError(f"HTTP {r.status_code} from {r.url.host}")
        return r.json()
    finally:
        if own:
            await client.aclose()


async def open_opening(key, range_header: Optional[str], client: Optional[httpx.AsyncClient] = None):
    """(status, headers, body, close) of the anime's opening from
    animethemes' CDN with the browser's range, or None. ``key``: the AniList
    id, or opening_key's "<id>e<episode>"."""
    m = OPENING_KEY.fullmatch(str(key))
    if not m:
        return None
    op = await opening(int(m.group(1)), client=client, episode=int(m.group(2)) if m.group(2) else None)
    if not op or not OPENING_URL.fullmatch(op["link"]):
        return None
    from src.services.http_client import tls_context
    client = client or httpx.AsyncClient(verify=tls_context(), timeout=30)
    headers = {"User-Agent": USER_AGENT}
    if range_header and re.fullmatch(r"bytes=[0-9]*-[0-9]*", range_header.strip()):
        headers["Range"] = range_header.strip()
    try:
        resp = await client.send(client.build_request("GET", op["link"], headers=headers),
                                 stream=True, follow_redirects=False)
    except Exception:
        await client.aclose()
        raise
    if resp.status_code not in (200, 206) or not resp.headers.get("content-type", "").startswith("video/"):
        await resp.aclose()
        await client.aclose()
        return None

    async def close():
        await resp.aclose()
        await client.aclose()
    keep = ("content-type", "content-length", "content-range", "accept-ranges", "last-modified", "etag")
    out = {k: v for k, v in resp.headers.items() if k.lower() in keep}
    out["Cache-Control"] = "private, max-age=3600"
    return resp.status_code, out, resp.aiter_bytes(), close
