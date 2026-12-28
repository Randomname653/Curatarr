"""
Curatarr — MyAnimeList data for anime, from its official API v2 with this
install's own client id (MyAnimeList's API agreement wants one per
application, never shared). Without one, nothing is asked.

The client id travels in the X-MAL-CLIENT-ID header (a free app at
myanimelist.net/apiconfig, type "other", no secret). What Curatarr takes:
scores, rank, popularity and the content rating (facts, not MyAnimeList's
words), genres, studios and the source material where AniList has none, and
the synopsis only as the last resort when AniList and TMDB have no text for
a title (the agreement forbids altering MyAnimeList's content).

Jikan, the keyless scraper used before, is gone: it scraped
MyAnimeList against its terms and went down.
"""
from __future__ import annotations

import logging
from typing import Callable, Optional

import httpx

from src.config import settings

logger = logging.getLogger(__name__)

API = "https://api.myanimelist.net/v2"
UNAVAILABLE = object()   # rate-limited, down, or the client id refused: ask again later

_warned: set = set()

_DETAIL_FIELDS = ("id,title,alternative_titles,start_date,start_season,synopsis,mean,rank,"
                  "popularity,num_list_users,num_scoring_users,nsfw,genres,media_type,status,"
                  "num_episodes,source,rating,studios")
# MAL's own taxonomy: the API returns one "genres" list; split into four here.
_GENRES = frozenset({"Action", "Adventure", "Avant Garde", "Award Winning", "Boys Love",
                     "Comedy", "Drama", "Fantasy", "Girls Love", "Gourmet", "Horror",
                     "Mystery", "Romance", "Sci-Fi", "Slice of Life", "Sports",
                     "Supernatural", "Suspense"})
_EXPLICIT = frozenset({"Ecchi", "Erotica", "Hentai"})
_DEMOGRAPHICS = frozenset({"Josei", "Kids", "Seinen", "Shoujo", "Shounen"})
# Jikan's strings: the tone hints and the adult guard read these.
_RATING = {"g": "G - All Ages", "pg": "PG - Children", "pg_13": "PG-13 - Teens 13 or older",
           "r": "R - 17+ (violence & profanity)", "r+": "R+ - Mild Nudity", "rx": "Rx - Hentai"}
_SIDE_TYPES = frozenset({"movie", "special", "tv_special", "pv", "cm", "music"})
_STATUS = {"finished_airing": "Finished Airing", "currently_airing": "Currently Airing",
           "not_yet_aired": "Not yet aired"}


def client_id() -> Optional[str]:
    cid = settings.mal_key
    return cid or None



# ── the official API ──────────────────────────────────────────────────────────

async def get(client: httpx.AsyncClient, path: str, params: dict) -> object:
    """One official call: the JSON on 200, None when MAL answered that there
    is nothing (400 bad query, 404), UNAVAILABLE otherwise."""
    cid = client_id()
    if not cid:
        return UNAVAILABLE
    try:
        from src.services.http_client import USER_AGENT
        r = await client.get(f"{API}{path}", params=params,
                             headers={"X-MAL-CLIENT-ID": cid, "User-Agent": USER_AGENT})
    except Exception as e:  # noqa: BLE001 — the network: ask again later
        logger.debug("[mal] %s: %s", path, type(e).__name__)
        return UNAVAILABLE
    if r.status_code == 200:
        try:
            body = r.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):   # a proxy's block page says nothing about the title or the id
            logger.debug("[mal] %s: HTTP 200 without a JSON record", path)
            return UNAVAILABLE
        from src.services import key_health
        await key_health.accepted("mal")
        return body
    if r.status_code == 400 and "client id" in r.text.lower():
        # A wrong or revoked MAL_CLIENT_ID answers 400 "Invalid client id",
        # not 401: it was recorded as "no such anime" for every title.
        from src.services import key_health
        await key_health.refused("mal", "HTTP 400: Invalid client id")
        if 400 not in _warned:
            _warned.add(400)
            logger.warning("[mal] the MyAnimeList API refused the client id, check MAL_CLIENT_ID")
        return UNAVAILABLE
    if r.status_code in (400, 404):
        return None
    if r.status_code == 401:            # 403 is MAL's "too many requests", not the id
        from src.services import key_health
        await key_health.refused("mal", "HTTP 401: the client id was refused")
    if r.status_code in (401, 403) and r.status_code not in _warned:
        _warned.add(r.status_code)
        logger.warning("[mal] HTTP %d from the MyAnimeList API: %s", r.status_code,
                       "the client id was refused, check MAL_CLIENT_ID" if r.status_code == 401
                       else "refused; MyAnimeList answers 403 to too many requests")
    return UNAVAILABLE


async def anime(client: httpx.AsyncClient, mal_id: int) -> object:
    """The detail record of one MAL id, None, or UNAVAILABLE."""
    return await get(client, f"/anime/{int(mal_id)}", {"fields": _DETAIL_FIELDS, "nsfw": "true"})


async def search(client: httpx.AsyncClient, title: str,
                 close: Callable[[str, list], bool], rejected=(), year=None) -> object:
    """The MAL id of the first result whose titles ``close`` accepts for
    ``title`` and that started within a year of ``year`` (when known), a series
    before a film or special; None when none does, or UNAVAILABLE. The owner's
    rejected ids are skipped."""
    q = (title or "").strip()[:64]
    if len(q) < 3:                      # MAL refuses shorter searches
        return None
    data = await get(client, "/anime", {"q": q, "limit": 8, "nsfw": "true",
                                        "fields": "id,title,alternative_titles,start_date,"
                                                  "start_season,media_type"})
    if data is UNAVAILABLE:
        return UNAVAILABLE
    side = None
    for row in (data or {}).get("data") or []:
        node = row.get("node") or {}
        if node.get("id") in rejected:
            continue
        alt = node.get("alternative_titles") or {}
        names = [node.get("title") or "", alt.get("en") or "", alt.get("ja") or "",
                 *(alt.get("synonyms") or [])]
        if not close(title, names):
            continue
        started = _start_year(node)
        if year and started and abs(started - int(year)) > 1:
            continue
        if node.get("media_type") not in _SIDE_TYPES:
            return node.get("id")
        side = side or node.get("id")
    return side


def _start_year(d: dict) -> Optional[int]:
    year = (d.get("start_season") or {}).get("year")
    if not year and (d.get("start_date") or "")[:4].isdigit():
        year = int(d["start_date"][:4])
    return year


async def reception_stats(client: httpx.AsyncClient, mal_id: int) -> object:
    """MAL's numbers for the reception line, keyed the way Jikan's were
    (score, scored_by, members); {} when MAL has no such anime."""
    d = await get(client, f"/anime/{int(mal_id)}",
                  {"fields": "mean,num_scoring_users,num_list_users", "nsfw": "true"})
    if d is UNAVAILABLE:
        return UNAVAILABLE
    if not d:
        return {}
    return {"score": d.get("mean"), "scored_by": d.get("num_scoring_users"),
            "members": d.get("num_list_users")}


def _source_label(code: Optional[str]) -> Optional[str]:
    if not code:
        return None
    return "4-koma manga" if code == "4_koma_manga" else code.replace("_", " ").capitalize()


def to_supplement(d: dict) -> dict:
    """The official record in the shape the Jikan fetcher always returned,
    so the merge, the tone hints and the adult guard read it unchanged."""
    names = [g.get("name") for g in d.get("genres") or [] if g.get("name")]
    alt = d.get("alternative_titles") or {}
    return {
        "source": "mal",
        "mal_id": d.get("id"),
        "title": alt.get("en") or d.get("title"),
        "year": _start_year(d),
        "synopsis": (d.get("synopsis") or "")[:800],
        "genres": [n for n in names if n in _GENRES],
        "themes": [n for n in names if n not in _GENRES | _EXPLICIT | _DEMOGRAPHICS],
        "demographics": [n for n in names if n in _DEMOGRAPHICS],
        "explicit_genres": [n for n in names if n in _EXPLICIT],
        "score": d.get("mean"),
        "scored_by": d.get("num_scoring_users"),
        "rank": d.get("rank"),
        "popularity": d.get("popularity"),
        "episodes": d.get("num_episodes") or None,
        "status": _STATUS.get(d.get("status"), d.get("status")),
        "rating": _RATING.get(d.get("rating"), d.get("rating")),
        "studios": [s.get("name") for s in d.get("studios") or [] if s.get("name")],
        "source_material": _source_label(d.get("source")),
    }
