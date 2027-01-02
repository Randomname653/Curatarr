"""
Curatarr - Deletion candidates

What the deletion engine and the library lane pick from: the Radarr, Sonarr
and Lidarr listings as one candidate shape (or the Plex / Jellyfin music
index when Lidarr is not configured), the card details attached to each
proposal, the reachability probe a delete waits for, and what each arr
imported lately.
"""

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Optional

import httpx

from src.config import settings
from src.database.runner import run_read, run_write
from src.services.arr_client import (
    ArrHTTPError, LidarrClient, MediaService, RadarrClient, SonarrClient, listing_timeout,
)
from src.services.clock import utc_now
from src.services.enrichment_state import log_topup_failure
from src.services import sync_health
from src.services.http_client import tls_context
from src.services.media_server.plex_http import plex_headers
from src.services.rec_art import fetch_tmdb

logger = logging.getLogger(__name__)

# Per-service cache so Radarr, Sonarr and Lidarr degrade independently: a
# failed fetch serves the stale entry, so a briefly unreachable arr never
# empties the candidate pool.
_ARR_CACHE: dict[str, dict] = {}   # {"radarr"|"sonarr"|"lidarr": {"items": list, "at": float}}
_ARR_CACHE_TTL = 300               # arr libraries don't change minute to minute


def build_proposal_item_map(arr_items: list) -> dict:
    """Item lookup for enrich_proposal with two key shapes per item:
    ("id", service, str(arr_id)) — unique, wins — plus the (title, category)
    fallback for anything without an arr_id."""
    item_map: dict = {}
    for i in arr_items:
        item_map[(i["title"], i.get("category"))] = i
        if i.get("arr_id") is not None:
            item_map[("id", i.get("service"), str(i.get("arr_id")))] = i
    return item_map


async def enrich_proposal(p: dict, item_map: dict, fallback_category: Optional[str] = None) -> dict:
    """Attach poster / synopsis / genres to one proposal dict from TMDB + the
    arr item. Shared by the Analyse endpoint and the scheduler's nightly scan.

    The lookup is by arr id first: one service can hold two items with the
    same title, and a title key alone would give one card the other's
    synopsis and genres."""
    orig = (item_map.get(("id", p.get("service"), str(p.get("arr_id") or "")))
            or item_map.get((p["title"], p.get("category")), {}))
    cat = orig.get("category", p.get("category") or fallback_category or "movie")
    genres = orig.get("genres", "")
    # Every stable id the arr item carries, so the exact entry is resolved
    # instead of a title search.
    poster, synopsis = await fetch_tmdb(
        p["title"], cat,
        tmdb_id=orig.get("tmdb_id"),
        year=orig.get("year"),
        tvdb_id=orig.get("tvdb_id"),
        mbid=orig.get("musicbrainz_id"),
    )
    # The arr's own overview describes this exact entry: the fallback when
    # TMDB has no synopsis.
    if not synopsis:
        synopsis = (orig.get("overview") or "").strip() or None
    return {**p, "category": cat, "genres": genres, "poster_url": poster, "synopsis": synopsis}


async def _plex_music_candidates() -> list:
    """Music deletion candidates from the media server's music index
    (src/services/lyrics.py, rebuilt by the daily walk) when Lidarr is not
    configured. Same shape as the Lidarr candidates, so the engine, the cards
    and the delete path need no special case: service 'plex' (or 'jellyfin'),
    arr_id = the artist key, which is also its enrichment key."""
    try:
        from src.services.lyrics import plex_artists
        arts = await asyncio.to_thread(plex_artists)   # the lyrics index is a SQLite file
    except Exception as e:
        logger.warning("Plex music index unavailable: %s", e)
        return []
    if not arts:
        return []
    from src.services.media_server import active_kind
    service = active_kind()     # the index holds the active server's artists
    mid, jf = None, None
    if service == "jellyfin":
        # Filled from Jellyfin (media_server/jellyfin_music): deleted and
        # linked through Jellyfin.
        from src.services.media_server import get_adapter
        try:
            jf = get_adapter()
        except Exception as e:
            log_topup_failure(logger, "[jellyfin] adapter", "music candidates", e)
    else:
        try:
            from src.services.plex_playlists import get_machine_identifier
            mid = await get_machine_identifier()
        except Exception as e:
            log_topup_failure(logger, "[plex] machine id", "music candidates", e)
    base = str(settings.effective_plex_url).rstrip("/")
    items = []
    for a in arts:
        key = str(a["artist_key"])
        link: Optional[str]
        if jf is not None:
            link = jf.deep_link(key)
        elif service == "jellyfin":
            link = None     # no adapter, no link; a Plex page would be wrong
        else:
            link = (f"{base}/web/index.html#!/server/{mid}/details?key=%2Flibrary%2Fmetadata%2F{key}"
                    if mid else f"{base}/web/index.html")
        items.append({
            "title": a.get("name") or "", "year": None, "genres": "",
            "size_mb": (a.get("size_bytes") or 0) / (1024 * 1024),
            "service": service, "arr_id": key, "plex_rating_key": key, "arr_url": link,
            "category": "music", "musicbrainz_id": a.get("mbid"), "monitored": True,
            "album_count": a.get("albums") or 0, "track_count": a.get("tracks") or 0,
        })
    logger.debug("Plex music: %d artist candidates", len(items))
    return items


async def _arr_get(client: MediaService, endpoint: str, timeout: float) -> tuple:
    """One GET of a full listing: ``(200, body)``, or ``(status, None)``
    when the arr refused it. Unreachable, timed out or unparseable raises."""
    try:
        async with client as c:
            return 200, await c.request("GET", endpoint, timeout=timeout,
                                        max_timeout_retries=0, parse_in_thread=True)
    except ArrHTTPError as e:
        return e.status, None


async def _health(fn, *args) -> None:
    """Report to sync_health (the bell after a long run of failures); best-effort."""
    try:
        await run_write(fn, *args)
    except Exception as e:  # noqa: BLE001 - the notice must never fail the listing
        logger.warning("[deletion] sync health not recorded: %s", e)


async def _unreachable(service: str, e: Exception, hit: dict, age: float) -> list:
    """No answer: the last listing, if any, and a failure for sync_health."""
    await _health(sync_health.failed, service, f"{type(e).__name__}: {e}")
    if not hit:
        return []
    logger.warning("%s: falling back to stale cache (%.0fs old)", service.capitalize(), age)
    return hit["items"]


async def _refused(service: str, path: str, status: int, hit: dict, age: float) -> list:
    """A non-200 answer. 5xx is the arr having trouble: the last listing
    stands in, as for no answer. 4xx is a wrong key or URL: no candidates
    rather than a list that never refreshes. Both count toward the bell."""
    name = service.capitalize()
    await _health(sync_health.failed, service, f"{path} returned HTTP {status}")
    if status >= 500 and hit:
        logger.warning("%s: %s returned HTTP %d — falling back to stale cache (%.0fs old)",
                       name, path, status, age)
        return hit["items"]
    logger.warning("%s: %s returned HTTP %d — no candidates from it this cycle "
                   "(check URL / API key)", name, path, status)
    return []


def _first_day(*dates) -> str:
    """The earliest of an arr's release dates as YYYY-MM-DD; "" when it has none."""
    return min((str(d)[:10] for d in dates if d), default="")


def _radarr_items(body: list) -> list:
    items = []
    for m in body:
        if not m.get("hasFile"): continue
        items.append({
            "title": m.get("title", ""), "year": m.get("year"),
            "genres": ", ".join((m.get("genres") or [])[:4]),
            "size_mb": (m.get("sizeOnDisk") or 0) / (1024 * 1024),
            "service": "radarr", "arr_id": m.get("id"),
            "plex_rating_key": f"radarr:{m.get('id')}",
            "arr_url": f"{settings.effective_radarr_url}/movie/{m.get('titleSlug', '')}",
            "path": m.get("path"), "added": m.get("added"),
            "category": "movie",
            "released": _first_day(m.get("inCinemas"), m.get("digitalRelease"),
                                   m.get("physicalRelease")),
            "tmdb_id": m.get("tmdbId"),
            "imdb_id": m.get("imdbId"),
            "overview": m.get("overview", ""),
            "ratings": m.get("ratings", {}),
            "monitored": m.get("monitored", True),
            # TMDB collection: the franchise a keep-reason
            # names (services/keep_aspects)
            "collection_id": (m.get("collection") or {}).get("tmdbId"),
            "collection": (m.get("collection") or {}).get("title") or "",
        })
    return items


def _sonarr_items(body: list) -> list:
    from src.services.arr_client import classify_sonarr_category
    items = []
    for s in body:
        size = (s.get("statistics") or {}).get("sizeOnDisk", 0) or 0
        genres = s.get("genres") or []
        # The classifier enrichment uses too, so a series is cached and
        # looked up under the same category.
        cat = classify_sonarr_category(s)
        items.append({
            "title": s.get("title", ""), "year": s.get("year"),
            "genres": ", ".join(genres[:4]),
            "size_mb": size / (1024 * 1024),
            "service": "sonarr", "arr_id": s.get("id"),
            "plex_rating_key": f"sonarr:{s.get('id')}",
            "arr_url": f"{settings.effective_sonarr_url}/series/{s.get('titleSlug', '')}",
            "path": s.get("path"), "added": s.get("added"),
            "category": cat,
            "released": _first_day(s.get("firstAired")),
            "tvdb_id": s.get("tvdbId"),
            # None only for poorly matched series, which then
            # take fetch_tmdb's year-aware title search.
            "tmdb_id": s.get("tmdbId"),
            "imdb_id": s.get("imdbId"),
            "overview": s.get("overview", ""),
            "ratings": s.get("ratings", {}),
            "sonarr_series_type": s.get("seriesType", "standard"),
            "monitored": s.get("monitored", True),
        })
    return items


def _lidarr_items(body: list) -> list:
    """SOURCE-OF-TRUTH note: Lidarr stays the structural source for music:
    sizes, the lidarr:{id} identity of embeddings and proposals, monitored
    state and every write path. SoulSync only adds metadata
    (music_metadata.enrich_artist)."""
    items = []
    for a in body:
        size = (a.get("statistics") or {}).get("sizeOnDisk", 0) or 0
        items.append({
            "title": a.get("artistName", ""), "year": None,
            "genres": ", ".join((a.get("genres") or [])[:4]),
            "size_mb": size / (1024 * 1024),
            "service": "lidarr", "arr_id": a.get("id"),
            "plex_rating_key": f"lidarr:{a.get('id')}",
            "arr_url": f"{settings.effective_lidarr_url}/artist/{a.get('foreignArtistId', '')}",
            "path": a.get("path"), "added": a.get("added"),
            "category": "music",
            "musicbrainz_id": a.get("foreignArtistId"),
            "monitored": a.get("monitored", True),
        })
    return items


async def _listing(service: str, client_cls: Callable[[str, str], MediaService], path: str,
                   to_items: Callable[[list], list], now: float) -> list:
    """One arr's items: from the cache while it is fresh, else its full
    listing at ``path`` turned into candidates by ``to_items``. An answer
    that cannot be read counts as no answer."""
    name = service.capitalize()
    hit = _ARR_CACHE.get(service, {})
    age = now - hit.get("at", 0)
    if hit and age < _ARR_CACHE_TTL:
        logger.debug("%s: serving %d items from cache (%.0fs old)", name, len(hit["items"]), age)
        return hit["items"]
    try:
        client = client_cls(getattr(settings, f"{service.upper()}_URL"),
                            getattr(settings, f"{service.upper()}_API_KEY"))
        # Lidarr computes statistics across the whole library for its
        # listing and can take minutes, so the listing budget applies.
        status, body = await _arr_get(client, path, listing_timeout())
        if status != 200:
            return await _refused(service, path, status, hit, age)
        items = to_items(body)
        _ARR_CACHE[service] = {"items": items, "at": now}
        await _health(sync_health.ok, service)
        size_zero = 0 if service == "radarr" else sum(i["size_mb"] <= 0 for i in items)
        if size_zero:
            # All of them at size 0 means the statistics field is missing
            # wholesale, not a few items without files.
            logger.info("%s: cached %d items (%d with size 0 — kept, won't score on size)",
                        name, len(items), size_zero)
        else:
            logger.debug("%s: cached %d items", name, len(items))
        return items
    except Exception as e:
        if service == "lidarr":
            # The exception class names the cause: a timeout str()s to "".
            logger.warning("Lidarr fetch failed: %s: %s",
                           type(e).__name__, e or "(no message — likely timeout)")
        else:
            logger.warning("%s fetch failed: %s", name, e)
        return await _unreachable(service, e, hit, age)


async def fetch_arr_candidates(category: Optional[str] = None) -> list:
    """
    Fetch all items from the arr services.

    Each service is cached independently for _ARR_CACHE_TTL seconds; on a
    connection error or a 5xx its stale cache is used (``_refused``).

    plex_rating_key is "{service}:{arr_id}", the id the enrichment pipeline
    (_collect_arr_items) stores embeddings under, so deletion scoring finds
    each item's taste vector.

    ``statistics`` and ``genres`` can arrive as null (no files, sparse
    metadata): ``or {}`` / ``or []``, since ``.get(k, default)`` only covers
    a missing key. A size-0 item stays a candidate that doesn't score on size.
    """
    now = time.monotonic()
    candidates = []
    if (not category or category == "movie") and settings.RADARR_URL and settings.RADARR_API_KEY:
        candidates += await _listing("radarr", RadarrClient, "/api/v3/movie", _radarr_items, now)
    if (not category or category in ("show", "anime")) and settings.SONARR_URL and settings.SONARR_API_KEY:
        candidates += await _listing("sonarr", SonarrClient, "/api/v3/series", _sonarr_items, now)
    if (not category or category == "music") and settings.LIDARR_URL and settings.LIDARR_API_KEY:
        candidates += await _listing("lidarr", LidarrClient, "/api/v1/artist", _lidarr_items, now)

    # ── PLEX MUSIC (Lidarr optional) ──────────────────
    if (not category or category == "music") and not (settings.LIDARR_URL and settings.LIDARR_API_KEY):
        candidates.extend(await _plex_music_candidates())

    # One cached Sonarr listing serves both show and anime.
    if category:
        candidates = [c for c in candidates if c.get("category") == category]

    return candidates


_ARR_BEHIND = {"movie": "radarr", "show": "sonarr", "anime": "sonarr", "music": "lidarr"}


def listing_unread(category: str) -> bool:
    """True when the arr behind ``category`` is set up but its last fetch got
    no listing, so an empty ``fetch_arr_candidates`` says nothing about the
    library. Ask right after that call. Music without Lidarr comes from the
    media server's index, not from an arr: False."""
    service = _ARR_BEHIND.get(category)
    if not service or not (getattr(settings, f"{service.upper()}_URL")
                           and getattr(settings, f"{service.upper()}_API_KEY")):
        return False
    hit = _ARR_CACHE.get(service)
    return not hit or time.monotonic() - hit["at"] >= _ARR_CACHE_TTL


def unread_arrs(items: list, category: Optional[str] = None) -> str:
    """The arrs ``items`` (a ``fetch_arr_candidates(category)`` answer) has
    nothing from because they gave no listing, named for a message; "" when
    every arr that is set up was read. Ask right after that call."""
    listed = {i.get("service") for i in items}
    return ", ".join(_ARR_BEHIND[cat].capitalize()
                     for cat in ([category] if category else ("movie", "show", "music"))
                     if _ARR_BEHIND.get(cat) not in listed and listing_unread(cat))


async def fetch_arr_unwatched(user_id: int, category: Optional[str] = None) -> list:
    """
    Arr items downloaded but not yet watched: the candidate pool for the
    library recommendation lane.

    Watched-matching goes through library_memory (stable id + normalised
    title, scoped to this category), so a track named like a film never hides
    the film.
    """
    all_items = await fetch_arr_candidates(category)
    if not all_items:
        return []

    from src.services.library_memory import seen_index, is_seen
    seen = await run_read(seen_index, user_id, category)
    unwatched = [item for item in all_items if not is_seen(item, seen)]
    logger.info("ARR unwatched: %d/%d items (cat=%s)",
                len(unwatched), len(all_items), category or "all")
    return unwatched


async def probe_arr(service: str) -> bool:
    """
    Quick reachability check before a destructive delete: the service's
    cheapest read-only endpoint with a tight timeout. True only on HTTP 200.
    """
    if service == "jellyfin":
        # A proposal rebound from Plex (scripts/rebind_server.py) deletes
        # through Jellyfin; the adapter's ping is its cheapest call.
        try:
            from src.services.media_server import MediaServerNotConfigured, get_adapter
            try:
                adapter = get_adapter(kind="jellyfin")
            except MediaServerNotConfigured:
                return False
            await adapter.ping()
            return True
        except Exception as e:
            log_topup_failure(logger, "[deletions] probe", service, e)
            return False
    if service == "plex":
        # Plex-music proposals (Lidarr not configured); /identity is Plex's
        # cheapest endpoint.
        base, token = settings.effective_plex_url, settings.effective_plex_token
        if not base or not token:
            return False
        try:
            async with httpx.AsyncClient(verify=tls_context(), timeout=5) as client:
                r = await client.get(f"{str(base).rstrip('/')}/identity",
                                     headers=plex_headers(token))
            return r.status_code == 200
        except Exception as e:
            # unreachable reads as "down": the delete is deferred to limbo
            log_topup_failure(logger, "[deletions] probe", service, e)
            return False
    _STATUS = {
        "radarr": (settings.RADARR_URL,  settings.RADARR_API_KEY,  "v3"),
        "sonarr": (settings.SONARR_URL,  settings.SONARR_API_KEY,  "v3"),
        "lidarr": (settings.LIDARR_URL,  settings.LIDARR_API_KEY,  "v1"),
    }
    if service not in _STATUS:
        return False
    base_url, api_key, ver = _STATUS[service]
    if not base_url or not api_key:
        return False
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=5) as client:
            r = await client.get(
                f"{base_url.rstrip('/')}/api/{ver}/system/status",
                headers={"X-Api-Key": api_key},
            )
        return r.status_code == 200
    except Exception as e:
        log_topup_failure(logger, "[deletions] probe", service, e)
        return False


async def fetch_arr_recent_imports(svc: str, days: int = 60) -> Optional[dict[int, str]]:
    """Return ``{arr_item_id: latest_imported_iso}`` from arr ``/history/since``.

    ``eventType`` is an ``array<integer>`` in the arrs' OpenAPI specs, and 3
    means "import succeeded" in all three. The answer carries it as the
    number or as the enum's name, depending on the version, so both count.

    Returns ``None`` when the history could not be read (HTTP error,
    unreachable, unparseable) — "unknown", which callers must not treat as
    "nothing imported recently" — and ``{}`` only when the service is not
    configured or the history really holds no recent imports.
    """
    client_cls: Callable[[str, str], MediaService]
    if svc == "sonarr":
        url_base, api_key = settings.SONARR_URL, settings.SONARR_API_KEY
        client_cls = SonarrClient
        path = "/api/v3/history/since"
        event_type_int, event_type_name = 3, "downloadFolderImported"
        id_field = "seriesId"
    elif svc == "radarr":
        url_base, api_key = settings.RADARR_URL, settings.RADARR_API_KEY
        client_cls = RadarrClient
        path = "/api/v3/history/since"
        event_type_int, event_type_name = 3, "downloadFolderImported"
        id_field = "movieId"
    elif svc == "lidarr":
        url_base, api_key = settings.LIDARR_URL, settings.LIDARR_API_KEY
        client_cls = LidarrClient
        path = "/api/v1/history/since"
        event_type_int, event_type_name = 3, "trackFileImported"
        id_field = "artistId"
    else:
        return {}

    if not url_base or not api_key:
        return {}

    # The whole window in one answer: a page costs a big library's Sonarr
    # seconds, and 60 days are dozens of pages.
    cutoff = utc_now() - timedelta(days=days)
    try:
        async with client_cls(url_base, api_key) as client:
            records = await client.request(
                "GET", path,
                params={"date": cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"), "eventType": event_type_int},
                timeout=120, max_timeout_retries=0,
            )
        if not isinstance(records, list):
            raise ValueError("the answer is not a list")
    except ArrHTTPError as e:
        logger.warning("[deletions] %s history → HTTP %d — activity timestamps "
                       "unknown this run", svc, e.status)
        return None
    except Exception as e:
        logger.warning("[deletions] %s history unreadable — activity timestamps "
                       "unknown this run: %r", svc, e)
        return None

    result: dict[int, str] = {}
    matched_events = 0
    for rec in records:
        evt = rec.get("eventType")
        if evt != event_type_int and evt != event_type_name:
            continue
        matched_events += 1
        item_id  = rec.get(id_field)
        date_str = rec.get("date")
        if not item_id or not date_str:
            continue
        try:
            # Naive, like every stored time.
            dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                dt = dt.replace(tzinfo=None)
        except (TypeError, ValueError, AttributeError):
            continue
        if dt < cutoff:
            continue
        prev_iso = result.get(item_id)
        cur_iso  = dt.isoformat()
        if not prev_iso or cur_iso > prev_iso:
            result[item_id] = cur_iso
    logger.info(
        "[deletions] %s recent-imports map: %d items active in last %dd "
        "(scanned %d records, %d matched eventType=%s/%d)",
        svc, len(result), days, len(records), matched_events,
        event_type_name, event_type_int,
    )
    return result
