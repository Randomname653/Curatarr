"""
Curatarr - Enrichment item collectors

What an enrichment run is handed and in which order: the *arr listings as
item rows, the media server's library and music index where no *arr lists
a category, the watched-first order and the category rotation.
"""

import asyncio
import json
import logging

from src.config import settings
from src.database.connection import get_db_session
from src.database.runner import run_read
from src.services.http_client import tls_context

logger = logging.getLogger(__name__)


def _mb(size_bytes) -> float:
    """An *arr ``sizeOnDisk`` in MB; 0 when missing or not a number."""
    try:
        return max(0.0, float(size_bytes or 0)) / 1048576
    except (TypeError, ValueError):
        return 0.0


# _collect_arr_items' listing parsers. A full listing is 15-30 MB of JSON;
# parsed AND reduced to the item rows in a worker thread. They append to the
# caller's (coroutine-local) list, so a bad entry mid-list keeps the rows
# before it.
def _collect_radarr_rows(body: bytes, items: list) -> None:
    for m in json.loads(body):
        if not m.get("hasFile"):
            continue
        items.append({
            "plex_rating_key": f"radarr:{m['id']}",
            "title": m.get("title", ""),
            "series_title": None,
            "media_type": "movie",
            "tmdb_id": m.get("tmdbId"),
            "tvdb_id": None,
            "imdb_id": m.get("imdbId"),
            "year": m.get("year"),          # disambiguate same-name films
            "arr_id": m["id"],
            "service": "radarr",
            "size_mb": _mb(m.get("sizeOnDisk")),
        })


def _collect_sonarr_rows(body: bytes, categories: list, items: list) -> None:
    from src.services.arr_client import classify_sonarr_category
    for s in json.loads(body):
        # ``or {}``: Sonarr returns "statistics": null for file-less
        # series; the .get default doesn't cover a present-null value.
        if not (s.get("statistics") or {}).get("episodeFileCount", 0):
            continue
        series_type = s.get("seriesType", "standard")
        # The shared classifier, also used by the deletion-proposal
        # pipeline: two rules would cache one series under two
        # different category keys.
        cat = classify_sonarr_category(s)
        if cat not in categories:
            continue
        items.append({
            "plex_rating_key": f"sonarr:{s['id']}",
            "title": s.get("title", ""),
            "series_title": s.get("title", ""),
            "media_type": cat,
            "tmdb_id": s.get("tmdbId"),
            "tvdb_id": s.get("tvdbId"),
            "imdb_id": None,
            "year": s.get("year"),          # disambiguate franchise entries
            "arr_id": s["id"],
            "service": "sonarr",
            "sonarr_series_type": series_type,
            "size_mb": _mb((s.get("statistics") or {}).get("sizeOnDisk")),
        })


def _collect_lidarr_rows(body: bytes, items: list) -> None:
    for a in json.loads(body):
        items.append({
            "plex_rating_key": f"lidarr:{a['id']}",
            "title": a.get("artistName", ""),
            "series_title": a.get("artistName", ""),
            "media_type": "music",
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
            # Lidarr's foreignArtistId IS the MusicBrainz artist id —
            # the only reliable disambiguator for name-colliding bands
            # (several different bands share one name). Name-only lookup
            # picked the wrong artist.
            "mbid": a.get("foreignArtistId"),
            "arr_id": a["id"],
            "service": "lidarr",
            "size_mb": _mb((a.get("statistics") or {}).get("sizeOnDisk")),
        })


async def _collect_arr_items(categories: list) -> list:
    """Fetch downloaded items from configured ARR services."""
    import httpx as _httpx
    # The diagnostic helper from library.py, so an aiohttp
    # ClientConnectorError (empty str(), non-empty repr()) doesn't surface
    # as ``"ARR collect (radarr) failed: "`` with nothing after the colon.
    from src.routers.library import _format_arr_error
    items = []

    # The shared listing read budget, with a 10 s connect: /api/v3/movie and
    # /api/v1/artist return the FULL library with per-item metadata (15-30 MB
    # JSON), which a loaded Radarr/Lidarr can't serialise inside a short
    # timeout, and even 60 s was short of a big Lidarr listing. These are
    # background bulk fetches, so a generous budget is correct.
    from src.services.arr_client import listing_timeout as _listing_timeout
    _ARR_TIMEOUT = _httpx.Timeout(_listing_timeout(), connect=10.0)
    if "movie" in categories and settings.RADARR_URL and settings.RADARR_API_KEY:
        try:
            async with _httpx.AsyncClient(verify=tls_context(), timeout=_ARR_TIMEOUT) as client:
                r = await client.get(
                    f"{settings.effective_radarr_url}/api/v3/movie",
                    headers={"X-Api-Key": settings.RADARR_API_KEY},
                )
            if r.status_code == 200:
                await asyncio.to_thread(_collect_radarr_rows, r.content, items)
        except Exception as e:
            logger.warning("ARR collect (radarr) failed: %s", _format_arr_error("radarr", e))

    if any(c in categories for c in ("show", "anime")) and settings.SONARR_URL and settings.SONARR_API_KEY:
        try:
            async with _httpx.AsyncClient(verify=tls_context(), timeout=_ARR_TIMEOUT) as client:
                r = await client.get(
                    f"{settings.effective_sonarr_url}/api/v3/series",
                    headers={"X-Api-Key": settings.SONARR_API_KEY},
                )
            if r.status_code == 200:
                await asyncio.to_thread(_collect_sonarr_rows, r.content, categories, items)
        except Exception as e:
            logger.warning("ARR collect (sonarr) failed: %s", _format_arr_error("sonarr", e))

    if "music" in categories and settings.LIDARR_URL and settings.LIDARR_API_KEY:
        try:
            async with _httpx.AsyncClient(verify=tls_context(), timeout=_ARR_TIMEOUT) as client:
                r = await client.get(
                    f"{settings.effective_lidarr_url}/api/v1/artist",
                    headers={"X-Api-Key": settings.LIDARR_API_KEY},
                )
            if r.status_code == 200:
                await asyncio.to_thread(_collect_lidarr_rows, r.content, items)
        except Exception as e:
            logger.warning("ARR collect (lidarr) failed: %s", _format_arr_error("lidarr", e))

    return items


def _library_categories_without_arr(categories: list) -> list:
    """The video categories no *arr lists: Radarr for films, Sonarr for
    series and anime. For those the media server's own library is the
    inventory. Music without Lidarr comes from its own index
    (_collect_music_index_items)."""
    out = []
    if "movie" in categories and not (settings.RADARR_URL and settings.RADARR_API_KEY):
        out.append("movie")
    if not (settings.SONARR_URL and settings.SONARR_API_KEY):
        out += [c for c in ("show", "anime") if c in categories]
    return out


def _library_sections(cats: list) -> list:
    """(section key, category) of every mapped library in ``cats``."""
    from src.database.models import LibraryConfig
    with get_db_session() as db:
        return [(c.plex_section_key, c.media_category)
                for c in db.query(LibraryConfig).filter(LibraryConfig.media_category.in_(cats)).all()]


def _library_sizes(keys: list) -> dict:
    """Plex key -> size in MB as the library walk last saw it (LibraryItem)."""
    from src.database.models import LibraryItem
    out: dict = {}
    with get_db_session() as db:
        for i in range(0, len(keys), 500):
            chunk = [str(k) for k in keys[i:i + 500]]
            for key, mb in (db.query(LibraryItem.plex_rating_key, LibraryItem.size_mb)
                            .filter(LibraryItem.plex_rating_key.in_(chunk)).all()):
                out[key] = float(mb or 0)
    return out


def _collect_music_index_items() -> list:
    """The media server's music index as enrichment items, when Lidarr is
    not set up. Without this only artists someone had played got a
    profile: most of a large library's artists never had one,
    so the deletion judge knew next to nothing about exactly the
    unplayed artists it judges. Keyed like the Knowledge Base keys them
    ("lidarr:<artist key>": the index stands in Lidarr's shape), with the
    media server's MusicBrainz id where it has one. Blocking."""
    if settings.LIDARR_URL and settings.LIDARR_API_KEY:
        return []
    try:
        from src.services.lyrics import plex_artists
        arts = plex_artists()
    except Exception as e:  # noqa: BLE001 - no index: the played artists still run
        logger.warning("Music index collect failed: %s", e)
        return []
    items = []
    for a in arts or []:
        name = a.get("name") or ""
        if not name or not a.get("artist_key"):
            continue
        items.append({
            "plex_rating_key": f"lidarr:{a['artist_key']}",
            "title": name,
            "series_title": name,
            "media_type": "music",
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
            "mbid": a.get("mbid") or None,
            "source": "library",
        })
    return items


async def _collect_library_items(categories: list) -> list:
    """Films and series of the media server's libraries, for the categories
    no *arr covers. Without this an install on Plex or Jellyfin alone only
    ever enriched what someone had watched: its unwatched library never got
    a profile, so recommendations from the collection had nothing to pick
    from. One item per film / series; the
    run puts these behind the watched titles."""
    cats = _library_categories_without_arr(categories)
    music = await asyncio.to_thread(_collect_music_index_items) if "music" in categories else []
    if not cats:
        return music
    sections = await run_read(_library_sections, cats)
    if not sections:
        return music
    from src.services.media_server import get_adapter
    from src.services.media_server.base import Library
    items: list = []
    try:
        ad = get_adapter()
        for key, cat in sections:
            kind = "movie" if cat == "movie" else "show"
            lib = Library(key=str(key), title="", kind=kind)
            async for it in ad.items(lib, kinds=("movie",) if kind == "movie" else ("series",)):
                ids = it.external_ids
                is_series = kind == "show"
                items.append({
                    "plex_rating_key": it.key,
                    "title": it.title,
                    "series_title": it.title if is_series else None,
                    "media_type": cat,
                    "tmdb_id": ids.tmdb_id,
                    "tvdb_id": ids.tvdb_id,
                    "imdb_id": ids.imdb_id,
                    "year": it.year,
                    "source": "library",
                })
    except Exception as e:  # noqa: BLE001 - the watched titles still run
        logger.warning("Library collect failed: %s", e)
    if items:
        try:
            sizes = await run_read(_library_sizes, [it["plex_rating_key"] for it in items])
        except Exception as e:  # noqa: BLE001 - sizes only order the run; without them it still runs
            logger.warning("Library sizes unreadable, unwatched titles keep the walk order: %s", e)
            sizes = {}
        for it in items:
            it["size_mb"] = sizes.get(str(it["plex_rating_key"]), 0.0)
    logger.info("Library collect (%s): %d items, %d music index artists",
                ", ".join(cats), len(items), len(music))
    return items + music


def _enrichment_order(items: list, enriched_at: dict) -> list:
    """The order a run takes its items in, before its budget cuts the list:

    1. never enriched before a refresh of an old profile;
    2. watched titles before the rest of the library - the taste vectors
       are built from what was watched, so those profiles come first;
    3. the categories in turn: the k-th film next to the k-th artist. The
       cut comes after the turn-taking: before it, a library with thousands
       of listened artists would fill all 2,000 places with music and not
       one film would be in the first run;
    4. among the unwatched, the biggest files first: the first deletion
       verdict is about what takes the most space, and the taste it needs
       comes from the watched titles of step 2 (measured on a real library:
       the top-50 candidates only settle once nearly every watched title
       is in, so there is no smaller "core" to stop at).

    Refreshes keep oldest-first. ``enriched_at`` maps (title, category) to
    the last enrichment time."""
    rank: dict = {}
    keyed = []
    # Stable: watched titles keep their order, the rest goes biggest first.
    by_size = sorted(items, key=lambda it: 0.0 if it.get("source") == "watch_history"
                     else -float(it.get("size_mb") or 0))
    for it in by_size:
        key = ((it.get("series_title") or it["title"]), it["media_type"])
        ts = enriched_at.get(key)
        watched = 0 if it.get("source") == "watch_history" else 1
        if ts is None:
            slot = (0, watched)
            n = rank.get((slot, it["media_type"]), 0)
            rank[(slot, it["media_type"])] = n + 1
            keyed.append(((0, watched, n, 0.0), it))
        else:
            keyed.append(((1, 0, 0, ts.timestamp()), it))
    keyed.sort(key=lambda kv: kv[0])
    return [it for _, it in keyed]


_BATCH_SIZE = 10       # items per category per rotation slice


def _interleave_by_cat(by_cat: dict, batch_size: int = _BATCH_SIZE) -> list:
    """Round-robin items across categories in batches so no category starves."""
    cats = [c for c in by_cat if by_cat[c]]
    offsets = {c: 0 for c in cats}
    result = []
    while True:
        added = 0
        for c in cats:
            chunk = by_cat[c][offsets[c]:offsets[c] + batch_size]
            result.extend(chunk)
            offsets[c] += len(chunk)
            added += len(chunk)
        if added == 0:
            break
    return result
