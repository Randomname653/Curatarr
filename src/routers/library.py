"""
Curatarr — Library Manager Router (Pass 16b foundation)

Endpoints powering the Settings → Library Defaults panel + Setup-Modal,
plus the foundation for the upcoming Library sidebar pages (16c–g).

Endpoint surface:
  GET  /api/library/status               — per-arr config + connection state
  POST /api/library/test                 — test URL+API-key (without saving)
  POST /api/library/configure            — save URL+API-key + reload settings
  GET  /api/library/profiles/{service}   — root folders + quality/metadata profiles
  GET  /api/library/defaults             — saved defaults per service
  PUT  /api/library/defaults/{service}   — set defaults for one service

Defaults live in AppState as ``lib_default:<service>:<key>`` rows so we
don't need a new schema migration.

Connection settings live in ``.env`` and are written via the existing
setup_wizard write_env helper (re-using the file format the wizard owns).
"""

import asyncio
import json
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from src.config import settings
from src.database.models import User
from src.database.runner import run_read, run_write
from src.routers.auth import get_current_user, require_admin
from src.services.app_state import get_state, set_state
from src.services.endpoint_policy import (
    NEW_ADDRESS_NEEDS_KEY, resolved_refusal, secret_for_target, validate_service_url)

logger = logging.getLogger(__name__)
router = APIRouter()


# ── Schemas ───────────────────────────────────────────────────────────────────

class ArrTestRequest(BaseModel):
    service: str = Field(..., pattern="^(sonarr|radarr|lidarr)$")
    # Pass 16b.1: both optional. Empty fields fall back to saved values
    # so the user doesn't have to re-paste the API key just to re-test.
    url: Optional[str] = None
    api_key: Optional[str] = None

    # http(s), no query/fragment/credentials, no link-local or metadata
    # address - see src/services/endpoint_policy.py.
    _url = field_validator("url")(validate_service_url)


class ArrConfigureRequest(BaseModel):
    service: str = Field(..., pattern="^(sonarr|radarr|lidarr)$")
    url: str
    api_key: str

    _url = field_validator("url")(validate_service_url)


def _public_test_error(exc: Exception) -> str:
    """What a failed arr test may tell the browser. arr_client raises
    "API error <status>: <body>" and connection errors say refused vs timed
    out; returned verbatim, that made Test connection read any internal page's
    error body and scan LAN ports. The detail goes to the log instead.

    Every answer is a fixed sentence. The status is looked up in a constant
    range rather than sliced out of the text, so nothing of the exception
    reaches the browser (CodeQL py/stack-trace-exposure)."""
    text = str(exc)
    if text.startswith(("API error 401", "API error 403")):
        return "The service rejected the API key (HTTP 401/403)"
    if text.startswith("API error "):
        for status in range(400, 600):
            if text.startswith(f"API error {status}:"):
                return (f"Unexpected answer (HTTP {status}) - is this the right "
                        "service and address?")
        return "Unexpected answer - is this the right service and address?"
    if "ContentType" in type(exc).__name__ or isinstance(exc, ValueError):
        return "Something answered, but not this service's API - check the address"
    return "Could not connect - check the address and that the service is running"


_ALREADY = ("already been added", "already exists", "already configured", "existsvalidator",
            "already in your library")


def _add_error(service: str, e) -> tuple:
    """(status, sentence) for an arr's refusal of an add. A duplicate add is
    a 400 with a validation list, and it read as "502 add failed: [{json}]",
    an outage (API audit, 2026-12-03)."""
    name = service.capitalize()
    said = e.messages()
    text = " ".join(said).lower() + " " + e.body[:2000].lower()
    if e.status in (400, 409, 422) and any(m in text for m in _ALREADY):
        return 409, f"{name} already has this one"
    if e.status in (401, 403):
        return 502, f"{name} rejected the API key (HTTP {e.status})"
    if e.status == 404:
        return 404, f"{name} does not know this title"
    if 400 <= e.status < 500:
        return 422, f"{name} refused the add" + (f": {said[0]}" if said else f" (HTTP {e.status})")
    return 502, f"{name} add failed (HTTP {e.status})"


class ArrDefaultsRequest(BaseModel):
    root_folder_path: Optional[str] = None
    quality_profile_id: Optional[int] = None
    language_profile_id: Optional[int] = None     # Sonarr only
    metadata_profile_id: Optional[int] = None     # Lidarr only
    monitor_option: Optional[str] = None           # mostly Lidarr-relevant
    series_type: Optional[str] = None              # Sonarr only — "standard|anime|daily"


# ── Helpers ───────────────────────────────────────────────────────────────────

_DEFAULT_KEYS = (
    "root_folder_path",
    "quality_profile_id",
    "language_profile_id",
    "metadata_profile_id",
    "monitor_option",
    "series_type",
)


def _read_defaults(service: str) -> dict:
    """Read all saved defaults for one service from AppState."""
    out = {}
    for key in _DEFAULT_KEYS:
        val = get_state(f"lib_default:{service}:{key}")
        if val is not None:
            # Numeric fields stored as strings in app_state — coerce back
            if "_id" in key:
                try:
                    out[key] = int(val)
                except (TypeError, ValueError):
                    out[key] = None
            else:
                out[key] = val
    return out


def _get_arr_url_key(service: str) -> tuple[Optional[str], Optional[str]]:
    """Read URL + API-key for a service from runtime settings."""
    if service == "sonarr":
        return settings.SONARR_URL, settings.SONARR_API_KEY
    if service == "radarr":
        return settings.RADARR_URL, settings.RADARR_API_KEY
    if service == "lidarr":
        return settings.LIDARR_URL, settings.LIDARR_API_KEY
    return None, None


def _make_client(service: str, url: str, api_key: str):
    """Instantiate the right client class for a service."""
    from src.services.arr_client import SonarrClient, RadarrClient, LidarrClient
    if service == "sonarr":
        return SonarrClient(url, api_key)
    if service == "radarr":
        return RadarrClient(url, api_key)
    if service == "lidarr":
        return LidarrClient(url, api_key)
    raise ValueError(f"unknown service: {service}")


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/status")
def library_status(_user: User = Depends(get_current_user)):
    """
    Return per-arr config + connection state for the Library settings UI.

    For each service: configured (has URL+key in env), and a quick
    last-known connection status (from cache; we DON'T spam test calls
    on every page load — use /test for fresh checks).
    """
    # Members get the shape the arr browser and the recs page need
    # (configured, music source); the LAN address, root folders and test
    # results are the admin's (2026-09-25).
    admin = bool(getattr(_user, "is_admin", False))
    out = {}
    for svc in ("sonarr", "radarr", "lidarr"):
        url, key = _get_arr_url_key(svc)
        configured = bool(url and key)
        last_test = get_state(f"lib_test:{svc}:last") if admin else None
        out[svc] = {
            "configured": configured,
            "url": (url or "") if admin else "",
            "has_key": bool(key),
            "last_test": last_test,
            "defaults": _read_defaults(svc) if admin else {},
        }
        if svc == "lidarr":
            # Lidarr is optional (2026-09-15): 'plex' means the Music page,
            # the deletion candidates and the curator's evidence come from
            # the Plex music index instead.
            from src.services.music_source import music_service
            out[svc]["music_source"] = music_service()
            # 'plex' names the media server's music index; which server it is:
            from src.services.media_server import active_kind
            out[svc]["media_server"] = active_kind()
    return out


@router.post("/test")
async def library_test(
    req: ArrTestRequest,
    _user: User = Depends(require_admin),
):
    """
    Test a URL + API-key combination without saving. Used by the Setup-Modal
    and the Settings panel before committing.

    Pass 16b.1: empty url / api_key fall back to the saved values. So
    "Test connection" with both fields blank tests the existing config
    without forcing the admin to re-enter the API key from memory.
    """
    saved_url, saved_key = _get_arr_url_key(req.service)
    effective_url = req.url or saved_url or ""
    # The saved key goes to the saved address only: a new URL with a blank
    # key field used to send it wherever the URL pointed.
    try:
        effective_key = secret_for_target(req.url, req.api_key, saved_url, saved_key)
    except ValueError:
        return {"ok": False, "service": req.service, "error": NEW_ADDRESS_NEEDS_KEY}
    if not effective_url or not effective_key:
        return {
            "ok": False,
            "service": req.service,
            "error": "URL or API key missing — fill in fields or save config first",
        }
    # Pass 97: warn if the endpoint isn't loopback / RFC1918 / .local.
    # We don't block — the user may legitimately point at a remote ARR —
    # but the UI shows a yellow banner so a typo / accidental public URL
    # doesn't silently leak the API key over the open internet.
    from src.services.setup_wizard import endpoint_privacy_note
    privacy_warning = endpoint_privacy_note(effective_url)
    refused = await resolved_refusal(effective_url)
    if refused:
        logger.warning("[library] %s test refused: %s", req.service, refused)
        return {"ok": False, "service": req.service,
                "error": "That address resolves to a link-local / metadata "
                         "address - not a media service"}

    client = _make_client(req.service, effective_url, effective_key)
    try:
        async with client:
            try:
                status = await client.test_connection()
                version = (status or {}).get("version", "")
                await run_write(set_state, f"lib_test:{req.service}:last",
                                f"ok|{version}|{__import__('datetime').datetime.utcnow().isoformat()}")
                return {
                    "ok": True,
                    "service": req.service,
                    "version": version,
                    "instance_name": (status or {}).get("instanceName"),
                    "privacy_warning": privacy_warning,
                }
            except Exception as exc:
                logger.info("[library] %s test failed: %s", req.service, exc)
                error = _public_test_error(exc)
                await run_write(set_state, f"lib_test:{req.service}:last",
                                f"fail|{error}|{__import__('datetime').datetime.utcnow().isoformat()}")
                return {
                    "ok": False,
                    "service": req.service,
                    "error": error,
                    "privacy_warning": privacy_warning,
                }
    except Exception as exc:
        logger.info("[library] %s test failed: %s", req.service, exc)
        return {
            "ok": False,
            "service": req.service,
            "error": _public_test_error(exc),
            "privacy_warning": privacy_warning,
        }


@router.post("/configure")
async def library_configure(
    req: ArrConfigureRequest,
    _user: User = Depends(require_admin),
):
    """
    Save URL + API-key for a service to .env. Reuses setup_wizard's
    write_env so the file format stays consistent. Reload settings after.
    """
    # Test first so we don't save broken creds
    test_result = await library_test(
        ArrTestRequest(service=req.service, url=req.url, api_key=req.api_key),
        _user=_user,
    )
    if not test_result.get("ok"):
        raise HTTPException(
            status_code=400,
            detail=f"Connection test failed: {test_result.get('error', 'unknown')}",
        )

    # The live config with secrets unwrapped, from the one place that knows
    # the .env shape (setup_wizard.current_env_config); a hand-built copy
    # here once passed raw SecretStr objects and stale model fallbacks.
    from src.services.setup_wizard import write_env, current_env_config
    cfg = current_env_config()
    # Override the changed service
    cfg[f"{req.service}_url"]     = req.url
    # A blank key keeps the saved one: the test above already ran with it
    # (it only lends the saved key to the saved address). Writing the blank
    # erased the key while the answer said ok.
    if req.api_key.strip():
        cfg[f"{req.service}_api_key"] = req.api_key

    try:
        # write_env runs icacls twice on Windows: a subprocess, off the loop.
        await asyncio.to_thread(write_env, cfg)
    except ValueError as e:   # a value .env must not hold (line break, mask)
        raise HTTPException(status_code=400, detail=str(e))
    # Live-reload the in-process settings so the next request sees the
    # new values without a full app restart.
    settings.__init__()
    logger.info("[library] %s reconfigured by admin (URL changed)", req.service)
    return {"ok": True, "service": req.service, "version": test_result.get("version")}


@router.get("/profiles/{service}")
async def library_profiles(
    service: str,
    # Admin only (2026-10-10): root folders are server paths and the error
    # texts carry LAN addresses - SECURITY.md promises members neither.
    _user: User = Depends(require_admin),
):
    """
    Return root folders + quality profiles + (Lidarr) metadata profiles +
    (Sonarr) language profiles + tags for the Settings dropdowns.
    """
    if service not in ("sonarr", "radarr", "lidarr"):
        raise HTTPException(400, "unknown service")
    url, api_key = _get_arr_url_key(service)
    if not url or not api_key:
        raise HTTPException(400, f"{service} not configured")

    client = _make_client(service, url, api_key)
    out: dict = {"service": service}

    async def _field(name: str, fetch) -> None:
        # An empty list plus ``<name>_error``: the Settings dropdown says the
        # read failed instead of "(none configured)".
        try:
            out[name] = await fetch()
        except Exception as e:
            logger.warning("[library] %s %s fetch failed: %s", service, name, e)
            out[name] = []
            out[f"{name}_error"] = str(e)

    try:
        async with client:
            await _field("root_folders", client.list_root_folders)
            await _field("quality_profiles", client.list_quality_profiles)
            # Pass 16b.1: language_profiles removed — Sonarr v4 dropped them.
            # The arr_client method still exists (defensive) but the UI
            # doesn't need them anymore.
            if service == "lidarr":
                await _field("metadata_profiles", client.list_metadata_profiles)
            await _field("tags", client.list_tags)
    except Exception as e:
        raise HTTPException(502, f"{service} unreachable: {e}")
    return out


@router.get("/defaults")
def library_defaults_all(_user: User = Depends(require_admin)):
    """All saved defaults for all configured arrs. Admin-only: root folder
    paths and profile ids are the admin's (only Library settings reads it)."""
    return {svc: _read_defaults(svc) for svc in ("sonarr", "radarr", "lidarr")}


@router.put("/defaults/{service}")
def library_set_defaults(
    service: str,
    req: ArrDefaultsRequest,
    _user: User = Depends(require_admin),
):
    """Persist defaults for one service. Only writes provided keys
    (caller can patch a single field without resetting the rest)."""
    if service not in ("sonarr", "radarr", "lidarr"):
        raise HTTPException(400, "unknown service")
    saved = {}
    for key in _DEFAULT_KEYS:
        val = getattr(req, key, None)
        if val is None:
            continue
        set_state(f"lib_default:{service}:{key}", str(val))
        saved[key] = val
    logger.info("[library] %s defaults updated: %s", service, list(saved.keys()))
    return {"ok": True, "service": service, "saved": saved}


# ── Pass 16d: Synopsis Browser (items list + enrichment status + re-enrich) ──

def _arr_poster(item: dict) -> str:
    """The arr's poster as a REMOTE url (TVDB / fanart.tv / TMDB - hosts the
    image proxy serves); the arr-local /MediaCover path would need the arr
    itself reachable from the browser. Lidarr: the artist's poster or
    cover. '' when there is none (the Plex music index has no images)."""
    images = item.get("images") or []
    for kind in ("poster", "cover"):
        for img in images:
            if img.get("coverType") == kind and str(img.get("remoteUrl") or "").startswith("http"):
                return img["remoteUrl"]
    return ""


def _deezer_artist_picture(enrich: dict | None) -> str:
    """An artist's picture when no arr has one (the Plex music index carries
    no images since Lidarr went off): the artist profile's Deezer id, from
    SoulSync. Deezer's /artist/{id}/image redirects to its CDN; both hosts
    are on the image proxy's list, which checks every hop. '' without an id."""
    try:
        deezer_id = int((enrich or {}).get("deezer_id") or 0)
    except (TypeError, ValueError):
        return ""
    return f"https://api.deezer.com/artist/{deezer_id}/image?size=big" if deezer_id > 0 else ""


def _flatten_arr_item(svc: str, item: dict, enrich: dict | None) -> dict:
    """Normalise an arr-side record into a single item shape the Synopsis
    Browser frontend expects.

    Carries the arr's ID + the title/year/size/added fields, plus our
    enrichment status (synopsis snippet + last-update timestamp + a
    has_enrichment flag) so the UI can sort/filter on either side.
    """
    if svc == "sonarr":
        out = {
            "id":              item.get("id"),
            "title":           item.get("title"),
            "year":            item.get("year"),
            "tmdb_id":         item.get("tmdbId"),
            "tvdb_id":         item.get("tvdbId"),
            "imdb_id":         item.get("imdbId"),
            "size_on_disk":    (item.get("statistics") or {}).get("sizeOnDisk", 0),
            "added":           item.get("added"),
            "status":          item.get("status"),
            "monitored":       item.get("monitored"),
            "root_folder":     item.get("rootFolderPath"),
            "tags":            item.get("tags") or [],
            "series_type":     item.get("seriesType"),
        }
    elif svc == "radarr":
        out = {
            "id":              item.get("id"),
            "title":           item.get("title"),
            "year":            item.get("year"),
            "tmdb_id":         item.get("tmdbId"),
            "imdb_id":         item.get("imdbId"),
            "size_on_disk":    item.get("sizeOnDisk", 0),
            "added":           item.get("added"),
            "status":          item.get("status"),
            "monitored":       item.get("monitored"),
            "root_folder":     item.get("rootFolderPath") or item.get("path"),
            "tags":            item.get("tags") or [],
            "has_file":        item.get("hasFile", False),
        }
    else:  # lidarr
        out = {
            "id":              item.get("id"),
            "title":           item.get("artistName"),
            "year":            None,
            "mbid":            item.get("foreignArtistId"),
            "size_on_disk":    (item.get("statistics") or {}).get("sizeOnDisk", 0),
            "added":           item.get("added"),
            "status":          item.get("status"),
            "monitored":       item.get("monitored"),
            "root_folder":     item.get("rootFolderPath") or item.get("path"),
            "tags":            item.get("tags") or [],
            "album_count":     (item.get("statistics") or {}).get("albumCount", 0),
        }

    out["poster"] = _arr_poster(item) or _deezer_artist_picture(enrich)

    # Enrichment status from our cache
    if enrich:
        synopsis = (enrich.get("plot_summary")
                    or enrich.get("overview")
                    or enrich.get("bio")
                    or "")
        out["synopsis"] = synopsis[:300] + ("…" if len(synopsis) > 300 else "")
        out["synopsis_full_length"] = len(synopsis)
        out["enrichment_source"] = enrich.get("source", "")
        out["enrichment_updated"] = enrich.get("_cached_at") or enrich.get("created_at")
        out["has_enrichment"] = bool(synopsis)
    else:
        out["synopsis"] = ""
        out["synopsis_full_length"] = 0
        out["enrichment_source"] = ""
        out["enrichment_updated"] = None
        out["has_enrichment"] = False

    return out


def _enrichment_lookup(svc: str, item: dict, cache) -> dict | None:
    """Best-effort lookup of an enriched profile from MetadataCache.

    Cache keys written by ``enrich_media_item`` are
    ``enriched:{media_type}:{id_key}`` where ``id_key`` falls back through
    anilist_id → anidb_id → tmdb_id → tvdb_id → title[:40].

    Pass 16h fixes:
      - Sonarr's anime tab was missing because cache keys for anime use
        ``enriched:anime:`` (set by chat cascade calling with
        ``media_type="anime"``) — we now check both show + anime keys,
        prioritising by the arr's seriesType.
      - Lidarr was lowercasing the artist name before lookup but the
        enricher stores title[:40] verbatim — case-mismatch caused a
        100% cache miss in the music browser. Fix: drop the .lower().
    """
    try:
        # ALL the key shapes the writers have used over the app's history —
        # the browser previously checked only tmdb/tvdb and missed everything
        # keyed by arr doc-id ("sonarr:3176", the ARR enrichment run), by
        # plex rating-key / title[:40] (the watch-history path), which is why
        # The Simpsons / Stranger Things showed "no synopsis" at 100% enriched.
        if svc == "sonarr":
            mts = ("anime", "show") if (item.get("seriesType") == "anime") else ("show", "anime")
            id_keys = [item.get("tmdbId"), item.get("tvdbId"),
                       f"sonarr:{item.get('id')}" if item.get("id") else None,
                       (item.get("title") or "")[:40] or None]
        elif svc == "radarr":
            mts = ("movie",)
            id_keys = [item.get("tmdbId"),
                       f"radarr:{item.get('id')}" if item.get("id") else None,
                       (item.get("title") or "")[:40] or None]
        else:  # lidarr
            mts = ("music",)
            name = item.get("artistName") or ""
            id_keys = [name[:40] or None,
                       f"lidarr:{item.get('id')}" if item.get("id") else None,
                       item.get("foreignArtistId")]
        id_keys = [k for k in id_keys if k]

        for mt in mts:
            for ext in id_keys:
                row = cache.get_cache(f"enriched:{mt}:{ext}")
                if row:
                    return row.get("response")
        # No live enriched profile — fall back to the raw API cache so the
        # browser can at least show the real synopsis instead of "no synopsis
        # on file" while the item waits for its (re-)polish.
        for mt in mts:
            for ext in id_keys:
                row = cache.get_cache(f"raw:{mt}:{ext}")
                resp = (row or {}).get("response")
                if isinstance(resp, dict) and (resp.get("overview")
                                               or resp.get("overview_extended")
                                               or resp.get("bio")):
                    return {
                        "plot_summary": resp.get("overview_extended") or resp.get("overview"),
                        "bio": resp.get("bio"),
                        "source": "raw metadata (awaiting polish)",
                        "_cached_at": row.get("created_at"),
                    }
    except Exception as e:
        # Runs once per library row: one warning, not one per item.
        if not _LOOKUP_WARNED:
            _LOOKUP_WARNED.append(True)
            logger.warning("[library] enrichment lookup failed for %r: %r",
                           item.get("title") or item.get("artistName"), e,
                           exc_info=True)
        else:
            logger.debug("[library] enrichment lookup failed: %s", e)
    return None


_LOOKUP_WARNED: list = []


# ── Pass 16i/16k: Arr library cache (in-memory + DB-persisted) ────────────
#
# Library Manager doesn't need second-by-second freshness — series/movie/
# artist lists change minutes-to-hours apart. We cache the raw arr response
# for ``_LIB_CACHE_TTL`` seconds and serve from cache. On a transient
# connection failure we fall back to the stale cache so a briefly-down
# arr doesn't break the UI; the user sees a banner explaining the data
# is stale. The "↻ Refresh" button passes ``?refresh=true`` to bypass.
#
# Pass 16k: cache is now two-tier:
#   L1 = in-process dict (fastest; lost on restart)
#   L2 = MetadataCache rows under key ``arr_library:<svc>`` (persistent;
#        loaded into L1 by prewarm_arr_caches() at app startup)
# Live fetches populate both layers. Wall-clock timestamps are used so
# the freshness check survives process restarts (monotonic resets at
# start-of-process and would mark every reloaded entry as 0s old).
import time
from src.services.http_client import tls_context

_LIB_CACHE: dict[str, dict] = {}

# Fields of the arr's raw items that nothing in Curatarr reads (grep over src/,
# frontend/ and tests/), and that make up about half of the cached bytes:
# Sonarr's per-language translations, Radarr's file/mediaInfo block, Lidarr's
# last/next album and link lists. The cache holds every library item in RAM
# as Python objects (~110 MB for Sonarr + Radarr before this).
_ARR_UNREAD_FIELDS = {
    "sonarr": ("translations",),
    "radarr": ("movieFile", "translations"),
    "lidarr": ("lastAlbum", "nextAlbum", "links"),
}


def _slim_arr_items(service: str, items_raw: list) -> list:
    """``items_raw`` without the fields in _ARR_UNREAD_FIELDS (in place)."""
    drop = _ARR_UNREAD_FIELDS.get(service, ())
    if drop:
        for it in items_raw:
            if isinstance(it, dict):
                for f in drop:
                    it.pop(f, None)
    return items_raw
_LIB_CACHE_TTL = 900       # 15 min freshness window (after which we re-fetch)
_LIB_DB_TTL_DAYS = 30      # how long to keep the persisted blob — long enough
                           # that a several-day outage of the arr still has
                           # something to serve

# Cache key in MetadataCache (gets auto-prefixed with _CACHE_VERSION)
def _lib_cache_key(svc: str) -> str:
    return f"arr_library:{svc}"


def _format_arr_error(svc: str, exc: Exception) -> str:
    """Build a useful error message even when the exception stringifies empty.

    aiohttp's ClientConnectorError sometimes has a non-empty repr() but an
    empty str(), which used to surface as ``"lidarr unreachable: "`` with
    nothing after the colon. Falling back through repr → class name keeps
    the user informed.
    """
    msg = str(exc) or repr(exc) or exc.__class__.__name__
    return f"{svc} unreachable: {msg}"


def _persist_lib_cache(svc: str, items_raw: list, tags: list, at: float) -> None:
    """Write the in-memory L1 cache entry to the L2 (DB) cache.

    Best-effort — failures are logged but don't break the live-fetch path.
    Stored as a single MetadataCache row so we get the existing schema
    versioning + cleanup-expired support for free.
    """
    try:
        from src.cache.metadata_cache import MetadataCache
        mc = MetadataCache()
        try:
            mc.set_cache(
                _lib_cache_key(svc),
                {"items_raw": items_raw, "tags": tags, "at": at},
                days=_LIB_DB_TTL_DAYS,
            )
        finally:
            mc.close()
    except Exception as e:
        logger.warning("[library] persist cache failed for %s: %s", svc, e)


def _load_lib_cache_from_db() -> int:
    """Populate ``_LIB_CACHE`` (L1) from the DB on startup.

    Returns the number of services successfully restored. Errors are
    logged but suppressed — pre-warm is best-effort and the on-demand
    fetch path always works as a fallback.
    """
    restored = 0
    try:
        from src.cache.metadata_cache import MetadataCache
        mc = MetadataCache()
        try:
            for svc in ("sonarr", "radarr", "lidarr"):
                url, key = _get_arr_url_key(svc)
                if not url or not key:
                    continue   # not configured: its old list must not come back
                row = mc.get_cache(_lib_cache_key(svc))
                if not row:
                    continue
                payload = row.get("response") or {}
                items_raw = payload.get("items_raw")
                tags      = payload.get("tags", [])
                at        = payload.get("at")
                if items_raw is None or at is None:
                    continue
                # This runs in a thread while requests are already served: a
                # live fetch that landed first is fresher than the DB copy.
                cur = _LIB_CACHE.get(svc)
                if cur is not None and (cur.get("at") or 0) >= at:
                    continue
                _LIB_CACHE[svc] = {"items_raw": _slim_arr_items(svc, items_raw),
                                   "tags": tags, "at": at}
                restored += 1
                age = max(0, time.time() - at)
                logger.info(
                    "[library] L2→L1 restored %s cache: %d items, %d tags, %.0fs old",
                    svc, len(items_raw), len(tags), age,
                )
        finally:
            mc.close()
    except Exception as e:
        logger.warning("[library] L2 cache load failed: %s", e)
    return restored


async def prewarm_arr_caches() -> None:
    """Startup hook (called from main.py lifespan).

    Step 1: load any persisted caches from L2 → L1 so the first user
    request after a restart serves instantly.

    Step 2: fire a background refresh for each configured arr so the
    cached data is freshened in the background. If the arr is down,
    the refresh quietly fails and we keep serving the stale L1 entry.

    Both steps are best-effort and never raise — the normal on-demand
    fetch path remains available regardless.
    """
    restored = await asyncio.to_thread(_load_lib_cache_from_db)
    logger.info("[library] prewarm: restored %d arr cache(s) from DB", restored)

    async def _bg_refresh(svc: str):
        # Wait a few seconds so we don't compete with anime mapping load,
        # plex sync, etc. fighting for startup CPU/network.
        await asyncio.sleep(8)
        try:
            await _fetch_arr_library(svc, force_refresh=True)
            logger.info("[library] prewarm refresh OK: %s", svc)
        except Exception as e:
            logger.info(
                "[library] prewarm refresh failed for %s (%s) — "
                "L1 cache remains; user will see stale or live-fetch on demand",
                svc, e,
            )

    # Pass 41: use track_task so the prewarm refreshes can't be GC'd
    # mid-fetch (would silently drop the warmer for an arr).
    from src.services.bg_tasks import track_task
    for svc in ("sonarr", "radarr", "lidarr"):
        url, api_key = _get_arr_url_key(svc)
        if not url or not api_key:
            continue
        track_task(_bg_refresh(svc), name=f"arr_prewarm_refresh:{svc}")


def _plex_music_library() -> "tuple[list, list, dict] | None":
    """The Music page without Lidarr: the Plex music index rendered in the
    shape Lidarr's /api/v1/artist has, so _flatten_arr_item, the enrichment
    lookup and the rows need no second code path. ``id`` is the Plex artist
    key (numeric, so Re-enrich's int arr_id still fits). None = no index."""
    try:
        from src.services.lyrics import plex_artists
        arts = plex_artists()
    except Exception as e:
        logger.warning("[library] plex music index unavailable: %s", e)
        return None
    if not arts:
        return None
    from datetime import datetime as _dt
    items_raw = []
    for a in arts:
        added = a.get("added_at")
        items_raw.append({
            "id": str(a["artist_key"]),
            "artistName": a.get("name") or "",
            "foreignArtistId": a.get("mbid"),
            "statistics": {"sizeOnDisk": a.get("size_bytes") or 0,
                           "albumCount": a.get("albums") or 0,
                           "trackFileCount": a.get("tracks") or 0},
            "added": _dt.utcfromtimestamp(added).isoformat() if added else None,
            "status": "", "monitored": True, "path": None, "tags": [],
            "_source": "plex",
        })
    return items_raw, [], {"source": "plex-index", "age_s": 0, "ttl_s": 0}


async def _live_arr_library(service: str, url: str, api_key: str,
                            hit: Optional[dict]) -> tuple[list, list]:
    """One live fetch of an arr's library and tags into L1 and L2. Raises
    on failure. Every outcome goes to sync_health: a run of failures longer
    than six hours is a notice in the admin's bell."""
    from src.services import sync_health
    now = time.time()
    client = _make_client(service, url, api_key)
    async with client:
        try:
            if service == "sonarr":
                items_raw = await client.get_series()
            elif service == "radarr":
                items_raw = await client.get_movies()
            else:
                items_raw = await client.get_artists()
        except Exception as e:
            await _note_health(sync_health.failed, service, _format_arr_error(service, e))
            raise
        await _note_health(sync_health.ok, service)
        try:
            tags = await client.list_tags()
        except Exception as e:
            logger.debug("[library] %s tags fetch failed: %s", service, e)
            tags = (hit or {}).get("tags", [])
    # L1 (in-memory) + L2 (persisted DB row) populated together so the
    # next process restart starts warm.
    _slim_arr_items(service, items_raw)
    _LIB_CACHE[service]= {"items_raw": items_raw, "tags": tags, "at": now}
    await asyncio.to_thread(_persist_lib_cache, service, items_raw, tags, now)
    return items_raw, tags


async def _note_health(fn, *args) -> None:
    """Report to sync_health; a failed write never fails the fetch."""
    try:
        await run_write(fn, *args)
    except Exception as e:  # noqa: BLE001 - the notice is best-effort; logged
        logger.warning("[library] sync health not recorded: %s", e)


_LIB_REFRESHING: dict = {}   # service -> the background refresh in flight


def _refresh_behind(service: str, url: str, api_key: str, hit: dict) -> None:
    """Refresh an expired copy behind the request that is being served it;
    one refresh per service at a time, a failure leaves the copy as it was."""
    running = _LIB_REFRESHING.get(service)
    if running is not None and not running.done():
        return

    async def run():
        try:
            await _live_arr_library(service, url, api_key, hit)
        except Exception as e:
            logger.warning("[library] %s background refresh failed (%s) — still serving the "
                           "copy from %.0fs ago", service, _format_arr_error(service, e),
                           time.time() - hit["at"])

    from src.services.bg_tasks import track_task
    _LIB_REFRESHING[service] = track_task(run(), name=f"arr_refresh:{service}")


async def _fetch_arr_library(service: str, *, force_refresh: bool = False) -> tuple[list, list, dict]:
    """Fetch (items_raw, tags, cache_status) for a service.

    Returns ``(items_raw, tags, cache_info)`` where cache_info is a dict
    suitable for surfacing in the response so the UI can render a "from
    cache" / "stale" badge:

      ``{"source": "live"|"cache"|"stale", "age_s": int, "stale_error": str?,
        "refreshing": bool?}``

    An expired copy is served at once and refreshed behind the request. The
    Knowledge Base used to wait for the live fetch whenever the 15-minute
    window had run out, and Lidarr's artist list takes a minute, or two
    90-second attempts when it hangs (185-198 s overview loads on
    2026-10-06; the background refresher only comes every 30 minutes). Only
    a missing copy or a forced refresh waits. An arr that is not configured
    never serves its old copy: Lidarr falls back to the Plex music index.

    Raises HTTPException(502) only when there's NO cached data to fall
    back on — first-time failure with a broken arr.
    """
    url, api_key = _get_arr_url_key(service)
    if not url or not api_key:
        if service == "lidarr":
            plex = await asyncio.to_thread(_plex_music_library)   # a SQLite file
            if plex is not None:
                return plex
        raise HTTPException(400, f"{service} not configured")
    now = time.time()  # wall clock so cache age survives restarts (Pass 16k)
    hit = _LIB_CACHE.get(service)
    age = (now - hit["at"]) if hit else float("inf")
    if hit and not force_refresh:
        expired = age >= _LIB_CACHE_TTL
        if expired:
            _refresh_behind(service, url, api_key, hit)
        info = {"source": "cache", "age_s": int(age), "ttl_s": _LIB_CACHE_TTL}
        if expired:
            info["refreshing"] = True
        return hit["items_raw"], hit["tags"], info

    try:
        items_raw, tags = await _live_arr_library(service, url, api_key, hit)
        return items_raw, tags, {"source": "live", "age_s": 0, "ttl_s": _LIB_CACHE_TTL}
    except Exception as e:
        if hit:
            logger.warning("[library] %s live fetch failed (%s) — serving stale cache (%.0fs old)",
                           service, e, age)
            return hit["items_raw"], hit["tags"], {
                "source": "stale", "age_s": int(age), "ttl_s": _LIB_CACHE_TTL,
                "stale_error": str(e) or repr(e) or e.__class__.__name__,
            }
        raise HTTPException(502, _format_arr_error(service, e))


# The values frontend/js/arr.js sends for the TV and Anime tabs.
_MEMBER_ROOT_FILTERS = frozenset({"tv", "anime"})


@router.get("/items/{service}")
async def library_items(
    service: str,
    sort: str = "size_desc",
    needs_enrichment: bool = False,
    root_filter: str | None = None,   # substring match on root path (for TV/Anime split)
    curatarr_only: bool = False,       # filter to items with the 'curatarr' tag
    search: str | None = None,         # case-insensitive title substring
    limit: int = 200,
    refresh: bool = False,             # Pass 16i: bypass cache (force live fetch)
    _user: User = Depends(get_current_user),
):
    """List arr-side items + enrichment-status for the Synopsis Browser.

    Sorting options:
      size_desc           — biggest items first (default)
      size_asc
      added_desc          — most recently added first
      added_asc
      synopsis_updated_asc — items whose synopsis is OLDEST first (default
                             for "needs work" workflows)
      title_asc

    Pass 16i: cached for 15 min in-process. Stale cache served on transient
    connection failures. Pass ``refresh=true`` to bypass the cache.
    """
    if service not in ("sonarr", "radarr", "lidarr"):
        raise HTTPException(400, "unknown service")
    admin = bool(getattr(_user, "is_admin", False))
    if root_filter and not admin and root_filter.lower() not in _MEMBER_ROOT_FILTERS:
        # A member never sees root_folder, but an arbitrary substring would
        # let them binary-search the arr's folder names through the result
        # counts. Members get exactly the TV/Anime tab keywords.
        raise HTTPException(400, "root_filter must be 'tv' or 'anime'")
    if refresh and not admin:
        # The Refresh button is a member's too, but each one is a full live
        # pull from the arr (minutes for Lidarr) — budget it per user.
        from src.services import rate_limit as _rl
        _rl.enforce("arr-refresh", _user.id, _rl.ARR_REFRESHES_PER_10MIN, 600,
                    f"{service} was refreshed recently — try again in a few minutes")

    try:
        items_raw, tags, cache_info = await _fetch_arr_library(service, force_refresh=refresh)
    except HTTPException as e:
        # The 502 carries the connector's text (host:port of the arr).
        if admin or e.status_code != 502:
            raise
        raise HTTPException(502, f"{service} unreachable") from None

    curatarr_tag_id = None
    if curatarr_only:
        for t in tags or []:
            if (t.get("label") or "").lower() == "curatarr":
                curatarr_tag_id = t.get("id")
                break

    def _flatten_all() -> list:
        from src.cache.metadata_cache import MetadataCache
        cache = MetadataCache()
        try:
            return [
                _flatten_arr_item(service, raw, _enrichment_lookup(service, raw, cache))
                for raw in items_raw
            ]
        finally:
            cache.close()
    items = await asyncio.to_thread(_flatten_all)

    # Apply filters
    if needs_enrichment:
        items = [i for i in items if not i["has_enrichment"]]
    if search and search.strip():
        s = search.strip().lower()
        items = [i for i in items if s in (i.get("title") or "").lower()]
    if root_filter:
        rf = root_filter.lower()
        items = [i for i in items if (i.get("root_folder") or "").lower().find(rf) >= 0]
    if curatarr_only and curatarr_tag_id is not None:
        items = [i for i in items if curatarr_tag_id in (i.get("tags") or [])]
    elif curatarr_only:
        items = []  # tag doesn't even exist yet → empty list

    # Sort
    sort_map = {
        "size_desc":            (lambda x: -(x.get("size_on_disk") or 0)),
        "size_asc":             (lambda x:  (x.get("size_on_disk") or 0)),
        "added_desc":           (lambda x:  (x.get("added") or "")),  # ISO strings sort lexicographically
        "added_asc":            (lambda x:  (x.get("added") or "")),
        "synopsis_updated_asc": (lambda x:  (x.get("enrichment_updated") or "0000")),
        "title_asc":            (lambda x:  (x.get("title") or "").lower()),
    }
    limit = max(1, min(int(limit or 200), 2000))
    key_fn = sort_map.get(sort, sort_map["size_desc"])
    if sort in ("size_desc", "added_desc"):
        items.sort(key=key_fn)
        if sort == "added_desc":
            items.reverse()
    else:
        items.sort(key=key_fn)

    page = items[:limit]
    if not admin:
        # Members don't get the arr's filesystem layout or raw connector
        # errors (SECURITY.md); root_filter above already ran on the path.
        page = [{k: v for k, v in i.items() if k != "root_folder"} for i in page]
        if "stale_error" in cache_info:
            cache_info = {k: v for k, v in cache_info.items() if k != "stale_error"}

    return {
        "service": service,
        "total":   len(items),
        "items":   page,
        "limit":   limit,
        "filters": {
            "sort":              sort,
            "needs_enrichment":  needs_enrichment,
            "root_filter":       root_filter,
            "curatarr_only":     curatarr_only,
        },
        "cache":   cache_info,   # Pass 16i: {source, age_s, ttl_s, [stale_error]}
    }


async def _reenrich_plex_artist(req, row: dict) -> dict:
    """Re-enrich one artist of the Plex music index (no Lidarr). The
    enricher keys music by name[:40] (raw:music:<name>, enriched:music:<name>)
    and the artist's Plex key; metadata mode drops both entries, summary mode
    only the polished one, then the pipeline runs with the mbid pinned."""
    title = row.get("name") or ""
    mbid = row.get("mbid")
    key = str(row.get("artist_key"))

    def _drop_caches() -> None:
        from src.cache.metadata_cache import MetadataCache, _CACHE_VERSION
        cache = MetadataCache()
        try:
            drop = [f"enriched:music:{title[:40]}"]
            if req.mode in ("metadata", "both"):
                drop += [f"raw:music:{title[:40]}", f"raw:music:{key}", f"raw_prefetch:{key}"]
            for k in drop:
                cache.conn.execute("DELETE FROM api_cache WHERE cache_key = ?", (f"{_CACHE_VERSION}:{k}",))
            # The embedding keys carry the model tag ({ver}:emb:{model}:{pid});
            # the bare {ver}:emb:{pid} this used to delete matched nothing.
            from src.routers.enrichment import _clear_emb_caches
            _clear_emb_caches(cache.conn, {key})
            cache.conn.commit()
        except Exception as e:
            logger.warning("[library] plex re-enrich cache clear failed: %s", e)
        finally:
            cache.close()
    await asyncio.to_thread(_drop_caches)

    async def _run():
        try:
            from src.services.media_enricher import enrich_media_item
            from src.services.llm_priority import priority_enrichment
            async with priority_enrichment():
                await enrich_media_item(title=title, media_type="music", mbid=mbid, plex_rating_key=key)
            logger.info("[library] re-enrich done: plex/%s mode=%s", title, req.mode)
        except Exception as e:
            logger.warning("[library] re-enrich failed for plex/%s: %s", title, e)

    from src.services.bg_tasks import track_task
    track_task(_run(), name=f"library_reenrich:plex:{key}")
    return {"ok": True, "service": "plex", "title": title, "mode": req.mode, "queued": True}


@router.get("/editions/{series_id}/releases")
async def edition_releases(series_id: int, _user: User = Depends(require_admin)):
    """On demand: what the owner's indexers offer as uncensored for a series.
    Sonarr searches live, season by season (1 and 2) — a button, never a sweep."""
    url, api_key = _get_arr_url_key("sonarr")
    if not url or not api_key:
        raise HTTPException(400, "sonarr not configured")
    from src.services.editions import check_releases
    client = _make_client("sonarr", url, api_key)
    try:
        async with client:
            rels = await check_releases(client, series_id)
    except Exception as e:
        raise HTTPException(502, f"sonarr release search failed: {e}")
    return {"series_id": series_id, "releases": rels, "total": len(rels)}


# ── Music wishes (Lidarr optional, 2026-09-15) ───────────────────────────────
class WishRequest(BaseModel):
    title: str = Field(..., max_length=200)
    mbid: Optional[str] = Field(None, max_length=40)
    source: str = Field("manual", pattern="^(rec|backlog|manual)$")
    note: Optional[str] = Field(None, max_length=300)


# None until the first warning: time.monotonic() counts from boot, so a 0.0
# start swallowed the first one on a host up for less than the window.
_wish_lookup_warned_at: Optional[float] = None


def _wish_in_library(title: str, mbid: Optional[str]) -> Optional[bool]:
    """True/False from the Plex artist index; None when the index could not
    be read - "unknown", which the UI must not show as "not in library"."""
    global _wish_lookup_warned_at
    try:
        from src.services.lyrics import plex_artist_lookup
        return plex_artist_lookup(name=title, mbid=mbid) is not None
    except Exception as e:
        import time as _t
        # once a minute: list_wishes looks up every row
        now = _t.monotonic()
        if _wish_lookup_warned_at is None or now - _wish_lookup_warned_at > 60:
            _wish_lookup_warned_at = now
            logger.warning("[wishes] Plex artist lookup failed for %r - "
                           "in_library unknown: %s", title, e)
        return None


def _deleted_artist_check():
    """``(name, mbid) -> bool``: did the owner delete this artist? The
    backlog and the wish list offer an add for streamed-but-not-owned
    artists, deleted ones included; the flag lets the page say so before
    the click brings it back. An unreadable table flags nothing."""
    try:
        from src.services.music_catalog_sync import music_tombstones
        from src.services.soulsync_client import norm_name
        dead_mb, dead_names = music_tombstones()
    except Exception as e:
        logger.warning("[library] deleted-artist lookup failed: %s", e)
        return lambda name, mbid=None: False
    return lambda name, mbid=None: bool(
        (mbid and mbid in dead_mb) or (name and norm_name(name) in dead_names))


@router.get("/wishes")
def list_wishes(user: User = Depends(get_current_user)):
    """The wanted list: artists asked for while no arr is configured. Each
    row says whether Plex has the artist meanwhile — the owner fulfils
    wishes in SoulSync and the daily walk sees the result."""
    from src.database.connection import get_db_session
    from src.database.models import MusicWish
    is_deleted = _deleted_artist_check()
    with get_db_session() as db:
        names = {uid: (n or f"user {uid}")
                 for uid, n in db.query(User.id, User.plex_username).all()}
        rows = (db.query(MusicWish).filter(MusicWish.resolved_at.is_(None))
                .order_by(MusicWish.created_at.desc()).all())
        wishes = [{"id": w.id, "title": w.title, "mbid": w.mbid, "source": w.source, "note": w.note,
                   "created_at": w.created_at.isoformat() if w.created_at else None,
                   "in_library": _wish_in_library(w.title, w.mbid),
                   "deleted": is_deleted(w.title, w.mbid),
                   # Household list: everyone sees who asked; the owner or
                   # the one who asked may take a wish back.
                   "wished_by": names.get(w.user_id, f"user {w.user_id}"),
                   "own": w.user_id == user.id,
                   "can_remove": bool(user.is_admin) or w.user_id == user.id,
                   "soulsync": _json_or_none(w.soulsync)}
                  for w in rows]
    return {"wishes": wishes, "total": len(wishes), "soulsync_ready": _soulsync_ready()}


@router.post("/wish")
def add_wish(req: WishRequest, user: User = Depends(get_current_user)):
    """Add a wish; a second one for the same artist (by mbid, else name)
    returns the existing row. in_library tells the caller when Plex already
    has the artist — then there is nothing to wish for.

    Any household member may wish (owner decision 2026-10-20): the wish is
    filed under their name, and the owner fulfils it in SoulSync. A wish
    acquires nothing by itself. Members have an hourly budget and a cap on
    open wishes, since every wish is work for the owner."""
    from sqlalchemy import func
    from src.database.connection import get_db_session
    from src.database.models import MusicWish
    from src.services import rate_limit as _rl
    title = (req.title or "").strip()
    if not title:
        raise HTTPException(400, "title required")
    member = not user.is_admin
    in_lib = _wish_in_library(title, req.mbid)
    with get_db_session() as db:
        q = db.query(MusicWish).filter(MusicWish.resolved_at.is_(None))
        dup = (q.filter(MusicWish.mbid == req.mbid).first() if req.mbid else None) \
            or q.filter(func.lower(MusicWish.title) == title.lower()).first()
        if dup:
            return {"ok": True, "id": dup.id, "already": True, "in_library": in_lib}
        if member:
            open_n = q.filter(MusicWish.user_id == user.id).with_entities(func.count(MusicWish.id)).scalar() or 0
            if open_n >= _rl.MEMBER_OPEN_WISHES:
                raise HTTPException(429, f"You have {open_n} open wishes — wait until some "
                                         "are fulfilled, or take one back")
            _rl.enforce("wish", user.id, _rl.MEMBER_WISHES_PER_HOUR, 3600,
                        detail="Too many wishes this hour — try again later")
        w = MusicWish(user_id=user.id, title=title, mbid=req.mbid, source=req.source, note=req.note)
        db.add(w)
        db.flush()
        wid = w.id
    return {"ok": True, "id": wid, "already": False, "in_library": in_lib}


@router.delete("/wish/{wish_id}")
def remove_wish(wish_id: int, user: User = Depends(get_current_user)):
    """The owner removes any wish; a member only their own."""
    from src.database.connection import get_db_session
    from src.database.models import MusicWish
    with get_db_session() as db:
        w = db.query(MusicWish).filter(MusicWish.id == wish_id).first()
        # A member probing someone else's wish id learns nothing: 404 either way.
        if not w or (not user.is_admin and w.user_id != user.id):
            raise HTTPException(404, "no such wish")
        w.resolved_at = datetime.utcnow()
    return {"ok": True}


def _soulsync_ready() -> bool:
    """SoulSync is set up, so the owner's wishes can go to its wishlist."""
    from src.services.soulsync_client import _configured
    return _configured()


def _json_or_none(raw):
    try:
        return json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None


# A wish sends at most this many of the artist's streamed tracks.
_WISH_TRACKS_MAX = 100


def _wish_spotify_tracks(user_id: int, artist: str) -> list:
    """What ``user_id`` streamed on Spotify by ``artist`` and the music
    server does not have, as SoulSync wishlist entries, most played first."""
    from sqlalchemy import func
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    from src.services.soulsync_client import spotify_track_data
    with get_db_session() as db:
        rows = (db.query(W.spotify_uri, func.max(W.title), func.max(W.album))
                .filter(W.user_id == user_id, W.media_type == "music", W.source == "spotify",
                        W.plex_item_id.like("spotify%"), W.spotify_uri.like("spotify:track:%"),
                        func.lower(W.series_title) == (artist or "").strip().lower())
                .group_by(W.spotify_uri)
                .order_by(func.count(W.id).desc(), func.max(W.title))
                .limit(_WISH_TRACKS_MAX).all())
    return [d for d in (spotify_track_data(u, t, artist, a) for u, t, a in rows) if d]


@router.post("/wish/{wish_id}/soulsync")
async def send_wish_to_soulsync(wish_id: int, user: User = Depends(require_admin)):
    """The owner sends a wish to SoulSync's wishlist (owner decision
    2026-11-01): the tracks the wisher streamed on Spotify by that artist,
    which SoulSync's Auto-Process Wishlist then fetches. Owner only - a
    member's wish waits for the owner's click, so nothing is downloaded on a
    member's say. A banned artist is refused by SoulSync's own gate."""
    from src.database.connection import get_db_session
    from src.database.models import MusicWish
    from src.database.runner import run_read, run_write
    from src.services.soulsync_client import wishlist_tracks

    def _load():
        with get_db_session() as db:
            w = (db.query(MusicWish)
                 .filter(MusicWish.id == wish_id, MusicWish.resolved_at.is_(None)).first())
            return (w.user_id, w.title) if w else None

    found = await run_read(_load)
    if not found:
        raise HTTPException(404, "No open wish with that id")
    if not _soulsync_ready():
        raise HTTPException(409, "SoulSync is not set up (SOULSYNC_URL and SOULSYNC_API_KEY)")
    tracks = await run_read(_wish_spotify_tracks, *found)
    res = await wishlist_tracks(tracks)
    if res.get("sent"):
        note = {k: res[k] for k in ("sent", "added", "already", "refused", "rejected")}
        note["at"] = datetime.utcnow().isoformat()

        def _store():
            with get_db_session() as db:
                w = db.get(MusicWish, wish_id)
                if w:
                    w.soulsync = json.dumps(note)
        await run_write(_store)
    return res


class ReEnrichRequest(BaseModel):
    service: str = Field(..., pattern="^(sonarr|radarr|lidarr)$")
    arr_id: int                                      # the arr's internal id
    mode: str = Field(..., pattern="^(metadata|summary|both)$")


@router.post("/reenrich")
async def library_reenrich(
    req: ReEnrichRequest,
    _user: User = Depends(require_admin),    # Pass 16l: write/queue ops admin-only
):
    """Trigger a fresh enrichment for one arr-side item.

    mode = "metadata" : re-fetch from TMDB / AniList / OMDB / MusicBrainz
                        (drops cached profile, runs full pipeline)
    mode = "summary"  : re-run summarize_with_small_llm on existing raw
                        data — useful when the LLM's output was bad but
                        the upstream metadata is still fine.
    mode = "both"     : metadata refresh AND summary refresh.
    """
    url, api_key = _get_arr_url_key(req.service)
    if not url or not api_key:
        if req.service == "lidarr":
            # Lidarr optional: a Plex-index artist re-enriches by name + mbid
            from src.services.lyrics import plex_artist
            row = await asyncio.to_thread(plex_artist, str(req.arr_id))
            if row:
                return await _reenrich_plex_artist(req, row)
        raise HTTPException(400, f"{req.service} not configured")

    # Resolve arr-side IDs we need for the enrichment lookup
    client = _make_client(req.service, url, api_key)
    try:
        async with client:
            re_year = re_tvdb = re_mbid = None
            if req.service == "sonarr":
                series = await client.get_series_details(req.arr_id)
                tmdb_id = series.get("tmdbId")
                title = series.get("title", "")
                # Was hardcoded "show" — anime then resolved via the wrong
                # (TMDB) path. Use the shared classifier so anime re-enriches
                # through AniList like the bulk run does.
                from src.services.arr_client import classify_sonarr_category
                media_type = classify_sonarr_category(series)
                re_year = series.get("year")
                re_tvdb = series.get("tvdbId")
                ext_id = tmdb_id or re_tvdb     # anime often has no tmdbId
            elif req.service == "radarr":
                movie = await client.get_movie(req.arr_id)
                tmdb_id = movie.get("tmdbId")
                title = movie.get("title", "")
                media_type = "movie"
                ext_id = tmdb_id
                re_year = movie.get("year")
            else:
                artist = await client.get_artist_details(req.arr_id)
                title = artist.get("artistName", "")
                ext_id = artist.get("foreignArtistId")   # the MusicBrainz id
                media_type = "music"
                tmdb_id = None
                re_mbid = ext_id
    except Exception as e:
        raise HTTPException(502, f"{req.service} unreachable: {e}")

    if not ext_id:
        raise HTTPException(400, "Item has no external ID — cannot re-enrich")

    # mode=metadata or both → bust the cached profile so the next
    # enrich_media_item call re-fetches
    def _bust_caches() -> None:
        from src.cache.metadata_cache import MetadataCache, _CACHE_VERSION
        cache = MetadataCache()
        try:
            if req.mode in ("metadata", "both"):
                cache_key = f"enriched:{media_type}:{ext_id}"
                doc_id = f"{req.service}:{req.arr_id}"
                try:
                    # Direct DELETE — no helper for this; safe even if row absent.
                    # Pass 16h: use _CACHE_VERSION instead of hardcoded "v2:" so a
                    # version bump doesn't silently break re-enrich invalidation.
                    cache.conn.execute("DELETE FROM api_cache WHERE cache_key = ?",
                                       (f"{_CACHE_VERSION}:{cache_key}",))
                    # Also bust EVERY doc-id-keyed entry (enriched / raw /
                    # raw_prefetch under e.g. "sonarr:3568") — those are what the
                    # deletion discussion + pitch actually read, and a wrong-entity
                    # resolution (Lupin III → Fujiko Mine) poisoned exactly those.
                    cache.conn.execute("DELETE FROM api_cache WHERE cache_key LIKE ?",
                                       (f"%:{doc_id}",))

                    # Pass 46 (Bug 4 / B7): bust the per-item embedding cache too.
                    # The taste-vector recompute decides whether to re-embed by
                    # comparing the stored ``emb_ts:{pid}`` against
                    # ``EnrichmentStatus.enriched_at``. ``enrich_media_item`` on
                    # this single-item path does NOT update ``enriched_at``
                    # (only the bulk ``_run_enrichment`` does that), so without
                    # an explicit emb-cache bust here the stored 90-day TTL
                    # vector would keep representing the OLD profile long after
                    # the user clicked "re-fetch metadata". Fix: look the
                    # plex_rating_key up by title + category and DELETE both
                    # ``emb:{pid}`` and ``emb_ts:{pid}``. Title-mismatch falls
                    # back to the pre-existing TTL-based invalidation — safe
                    # to miss, not safe to skip.
                    from src.database.connection import get_db_session
                    from src.database.models import EnrichmentStatus
                    cleared_embs = 0
                    with get_db_session() as _db:
                        rows = _db.query(EnrichmentStatus).filter(
                            EnrichmentStatus.title == title,
                            EnrichmentStatus.media_category == media_type,
                        ).all()
                        pids = [r.plex_rating_key for r in rows if r.plex_rating_key]
                    if pids:
                        # Keys carry the model tag ({ver}:emb:{model}:{pid}); the
                        # bare {ver}:emb:{pid} this built matched nothing, so the
                        # stale vector survived every "re-fetch metadata".
                        from src.routers.enrichment import _clear_emb_caches
                        _clear_emb_caches(cache.conn, set(pids))
                        cleared_embs = len(pids)

                    cache.conn.commit()
                    logger.info(
                        "[library] re-enrich: cleared cache %s (+%d emb rows)",
                        cache_key, cleared_embs,
                    )
                except Exception as e:
                    logger.warning("[library] cache clear failed: %s", e)
        finally:
            cache.close()
    await asyncio.to_thread(_bust_caches)

    # Fire enrichment in the background — don't block the user
    from src.services.media_enricher import enrich_media_item
    from src.services.llm_priority import priority_enrichment

    async def _run():
        try:
            kwargs = {
                "title": title,
                "media_type": media_type,
                "year": re_year,     # disambiguates same-name title search
                # Write the corrected profile under the doc-id the discussion +
                # pitch read from — not only the resolved-id key.
                "plex_rating_key": f"{req.service}:{req.arr_id}",
            }
            if req.service == "sonarr":
                kwargs["tmdb_id"] = tmdb_id
                kwargs["tvdb_id"] = re_tvdb
            elif req.service == "radarr":
                kwargs["tmdb_id"] = tmdb_id
            else:  # lidarr — pin MusicBrainz to the exact artist
                kwargs["mbid"] = re_mbid
            #
            # Pass 60: wrap in priority_enrichment() so this user-triggered
            # re-enrich jumps ahead of an already-running bulk enrichment.
            # The bulk consumer's wait_for_enrichment_slot() checkpoint
            # pauses it after its current item until this finishes. The
            # summarizer is NOT evicted (unlike curator priority) — this
            # re-enrich needs it itself.
            async with priority_enrichment():
                await enrich_media_item(**kwargs)
            logger.info("[library] re-enrich done: %s/%s mode=%s",
                        req.service, title, req.mode)
        except Exception as e:
            logger.warning("[library] re-enrich failed for %s/%s: %s",
                           req.service, title, e)

    # Pass 41: track the re-enrich task so the user's "queued" status
    # message isn't lying — the task can't be silently GC'd before it
    # actually runs the enrichment pipeline.
    from src.services.bg_tasks import track_task
    track_task(_run(), name=f"library_reenrich:{req.service}:{req.arr_id}")
    return {
        "ok": True,
        "service": req.service,
        "title": title,
        "mode": req.mode,
        "queued": True,
    }


# ── Pass 16e: Add New (live search + add with curatarr tag) ───────────────

def _normalise_lookup_result(svc: str, item: dict) -> dict:
    """Strip the arr's lookup payload to what the Add-New cards need."""
    if svc == "sonarr":
        images = item.get("images") or []
        poster = next((img.get("remoteUrl") or img.get("url")
                       for img in images if img.get("coverType") == "poster"), "")
        return {
            "title":      item.get("title") or "",
            "year":       item.get("year"),
            "overview":   (item.get("overview") or "")[:400],
            "tvdb_id":    item.get("tvdbId"),
            "tmdb_id":    item.get("tmdbId"),
            "imdb_id":    item.get("imdbId"),
            "poster":     poster,
            "status":     item.get("status"),    # Continuing / Ended / Upcoming
            "network":    item.get("network"),
            "runtime":    item.get("runtime"),
            "already_added": bool(item.get("id")),  # arr returns existing id when already in library
        }
    if svc == "radarr":
        images = item.get("images") or []
        poster = next((img.get("remoteUrl") or img.get("url")
                       for img in images if img.get("coverType") == "poster"), "")
        return {
            "title":      item.get("title") or "",
            "year":       item.get("year"),
            "overview":   (item.get("overview") or "")[:400],
            "tmdb_id":    item.get("tmdbId"),
            "imdb_id":    item.get("imdbId"),
            "poster":     poster,
            "status":     item.get("status"),
            "studio":     item.get("studio"),
            "runtime":    item.get("runtime"),
            "already_added": bool(item.get("id")),
        }
    # lidarr
    images = item.get("images") or []
    poster = next((img.get("remoteUrl") or img.get("url")
                   for img in images if img.get("coverType") == "poster"), "")
    return {
        "title":         item.get("artistName") or "",
        "year":          None,
        "overview":      (item.get("overview") or "")[:400],
        "mbid":          item.get("foreignArtistId"),
        "poster":        poster,
        "status":        item.get("status"),
        "disambiguation": item.get("disambiguation"),
        "type":          item.get("artistType"),
        "already_added": bool(item.get("id")),
    }


@router.get("/search/{service}")
async def library_search(
    service: str,
    q: str,
    _user: User = Depends(get_current_user),
):
    """Live search wrapper around the arr's own lookup endpoint.

    Returns a normalised list of matches the Add-New UI can render
    without knowing service-specific shapes.
    """
    if service not in ("sonarr", "radarr", "lidarr"):
        raise HTTPException(400, "unknown service")
    q = (q or "").strip()
    if len(q) < 2:
        return {"service": service, "matches": []}
    from src.services import rate_limit as _rl
    # Every lookup is an upstream call the arr makes on our behalf (TVDB /
    # TMDB / MusicBrainz via its metadata proxy) — budget it per user.
    _rl.enforce("arr-lookup", _user.id, _rl.ARR_LOOKUPS_PER_MIN, 60)
    url, api_key = _get_arr_url_key(service)
    if not url or not api_key:
        raise HTTPException(400, f"{service} not configured")

    client = _make_client(service, url, api_key)
    try:
        async with client:
            if service == "sonarr":
                raw = await client.lookup_series(q)
            elif service == "radarr":
                raw = await client.lookup_movie(q)
            else:
                raw = await client.lookup_artist(q)
    except Exception as e:
        # The exception text names the arr's LAN address — log it, don't send it.
        logger.warning("[library] %s lookup failed: %s", service, _format_arr_error(service, e))
        raise HTTPException(502, f"{service} lookup failed — see the server log")

    matches = [_normalise_lookup_result(service, m) for m in (raw or [])][:25]
    return {"service": service, "matches": matches}


@router.get("/semantic-search")
async def semantic_library_search(
    q: str,
    category: Optional[str] = None,
    limit: int = 10,
    user: User = Depends(get_current_user),
):
    """Natural-language search over the OWN library.

    Rides the same ChromaDB retrieval the chat's hidden RAG uses
    (services.semantic_search), then layers the curated rerank on top:
    query parse → anchor-aware retrieval (similar-to-item when the query
    references a library title) → summarizer rerank against the parsed
    constraints using the raw enrichment tags. Falls back to the plain
    vector order at every stage — ``mode`` in the response says which
    path served. Read-only, so no admin gate; coverage follows the
    enrichment/vector index."""
    q = (q or "").strip()
    if len(q) < 2:
        return {"query": q, "category": category, "results": [], "mode": "vector"}
    cat = category if category in ("movie", "show", "anime", "music") else None
    from src.services import rate_limit as _rl
    # One query = one summarizer parse (+ embeddings) on the shared GPU.
    _rl.enforce("search", user.id, _rl.SEARCH_PARSES_PER_MIN, 60,
                "Too many searches at once — try again in a moment")
    from src.services.semantic_search import curated_search
    res = await curated_search(q, n_results=max(1, min(int(limit or 10), 25)),
                               domain=cat, user_id=user.id)
    return {"query": q, "category": cat, "results": res["results"],
            "mode": res["mode"], "anchor": res.get("anchor"),
            "coverage": res.get("coverage")}


class LibraryAddRequest(BaseModel):
    service: str = Field(..., pattern="^(sonarr|radarr|lidarr)$")
    # ID fields — caller provides whichever the service needs
    tvdb_id: Optional[int] = None      # Sonarr
    tmdb_id: Optional[int] = None      # Sonarr / Radarr
    mbid: Optional[str] = None         # Lidarr
    title: str
    year: Optional[int] = None
    # Per-add overrides (optional — fall back to saved defaults)
    monitored: bool = True
    search_for_missing: bool = True
    monitor_option: Optional[str] = None     # Lidarr only
    series_type: Optional[str] = None         # Sonarr only — overrides default


@router.post("/add")
async def library_add(
    req: LibraryAddRequest,
    _user: User = Depends(require_admin),    # Pass 16l: writing to shared arrs is admin-only
):
    """Add an item to the matching arr using saved defaults + auto-tag
    with 'curatarr'.

    Defaults come from /api/library/defaults; the per-request overrides
    above let the caller tweak monitored/search/monitor_option without
    touching the saved defaults.

    Tagging: ensures the 'curatarr' tag exists in the arr (creates it
    if missing) and attaches it to the new item so the user can filter
    'Curatarr-Added' in both the Synopsis Browser and the native arr UI.
    """
    url, api_key = _get_arr_url_key(req.service)
    if not url or not api_key:
        raise HTTPException(400, f"{req.service} not configured")

    defaults = await run_read(_read_defaults, req.service)
    root_folder = defaults.get("root_folder_path")
    quality_id  = defaults.get("quality_profile_id")
    if not root_folder or not quality_id:
        raise HTTPException(
            400,
            f"{req.service} defaults incomplete — set root folder + quality "
            f"profile in Settings → Library first.",
        )

    from src.services.arr_client import ArrHTTPError, ensure_curatarr_tag
    client = _make_client(req.service, url, api_key)
    try:
        async with client:
            tag_id = await ensure_curatarr_tag(client)
            tags = [tag_id] if tag_id is not None else []

            if req.service == "sonarr":
                if not req.tvdb_id:
                    raise HTTPException(400, "tvdb_id required for Sonarr add")
                series_type = req.series_type or defaults.get("series_type") or "standard"
                result = await client.add_series(
                    tvdb_id=req.tvdb_id,
                    title=req.title,
                    root_folder_path=root_folder,
                    quality_profile_id=quality_id,
                    monitored=req.monitored,
                    search_for_missing=req.search_for_missing,
                    series_type=series_type,
                    tags=tags,
                )
            elif req.service == "radarr":
                if not req.tmdb_id:
                    raise HTTPException(400, "tmdb_id required for Radarr add")
                if not req.year:
                    raise HTTPException(400, "year required for Radarr add")
                result = await client.add_movie(
                    tmdb_id=req.tmdb_id,
                    title=req.title,
                    year=req.year,
                    root_folder_path=root_folder,
                    quality_profile_id=quality_id,
                    monitored=req.monitored,
                    search_for_movie=req.search_for_missing,
                    tags=tags,
                )
            else:  # lidarr
                if not req.mbid:
                    raise HTTPException(400, "mbid required for Lidarr add")
                metadata_id = defaults.get("metadata_profile_id")
                if not metadata_id:
                    raise HTTPException(
                        400, "Lidarr metadata profile not set in defaults",
                    )
                monitor_opt = req.monitor_option or defaults.get("monitor_option") or "all"
                result = await client.add_artist(
                    mbid=req.mbid,
                    artist_name=req.title,
                    root_folder_path=root_folder,
                    quality_profile_id=quality_id,
                    metadata_profile_id=metadata_id,
                    monitored=req.monitored,
                    monitor_option=monitor_opt,
                    search_for_missing=req.search_for_missing,
                    tags=tags,
                )
    except HTTPException:
        raise
    except ArrHTTPError as e:
        status, detail = _add_error(req.service, e)
        logger.info("[library] %s add of %r: HTTP %s %s", req.service, req.title, e.status, e.body[:300])
        raise HTTPException(status, detail)
    except Exception as e:
        raise HTTPException(502, f"{req.service} add failed: {e}")

    logger.info(
        "[library] added %s/%s id=%s tag=%s",
        req.service, req.title, (result or {}).get("id"), tag_id,
    )
    return {
        "ok":         True,
        "service":    req.service,
        "title":      req.title,
        "arr_id":     (result or {}).get("id"),
        "tag_id":     tag_id,
    }


# ── Pass 16g: Spotify Backlog (aggregated artists + Lidarr add) ───────────

def _top_tracks_by_artist(rows, per_artist: int = 3) -> dict:
    """Group ``(series_title, title, p)`` rows into the top tracks per artist.

    Ordering is pinned to (plays desc, title asc). The per-artist queries this
    replaces ended in ``ORDER BY count DESC LIMIT 3`` with no secondary key, so
    tracks on equal play counts came back in whatever order the engine
    happened to produce. Listening histories are full of tracks played exactly
    once, which puts ties right at the third slot as a matter of course — so
    the tie-break is spelled out rather than inherited.
    """
    by_artist: dict = {}
    for row in rows:
        by_artist.setdefault(row.series_title, []).append(
            {"title": row.title, "plays": row.p})
    for tracks in by_artist.values():
        tracks.sort(key=lambda t: (-t["plays"], t["title"] or ""))
        del tracks[per_artist:]
    return by_artist


@router.get("/spotify-backlog")
def spotify_backlog(
    limit: int = 100,
    only_resolved: bool = False,
    not_added_only: bool = False,
    user: User = Depends(get_current_user),
):
    """
    Top Spotify-only artists by play count, with pre-resolved MBID +
    top-3 tracks per artist.

    Items are filtered to Spotify-source plays whose plex_item_id is
    still `spotify:...` (i.e. NOT matched to a local Plex track via
    Phase 1) — the user's "stuff I only stream, never own" set.

    ``only_resolved=True`` hides artists whose MBID hasn't been
    pre-resolved yet by Phase 1.4. With a fresh import you might want
    only_resolved=False to see the whole pipeline progress; once
    Phase 1.4 has caught up you'd flip it on so the Add-to-Lidarr
    buttons are clickable for everything visible.

    ``not_added_only=True`` (Pass 30) hides artists whose pre-resolved
    MBID is already in the cached Lidarr library. Combines with
    ``only_resolved`` — both can be on at once for a strict "ready to
    add, not yet in Lidarr" view. Artists without a resolved MBID are
    kept visible under this filter (we can't determine "added" status
    without the MBID, so we default to showing them).
    """
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry
    from sqlalchemy import func

    # Pass 16o: build a set of MBIDs already in the Lidarr library so we
    # can flag artists as "already added" in the response. Pulls from the
    # cached Lidarr listing — no extra API call. If the cache hasn't been
    # populated yet, we just skip the cross-check (badge stays off, the
    # add button stays clickable; Lidarr will return 400 if it's truly
    # already there, which we already surface to the user).
    in_lidarr: set[str] = set()
    library_checked = False
    lidarr_hit = _LIB_CACHE.get("lidarr") if all(_get_arr_url_key("lidarr")) else None
    if lidarr_hit:
        for raw in lidarr_hit.get("items_raw", []):
            mbid = raw.get("foreignArtistId")
            if mbid:
                in_lidarr.add(mbid)
    # Lidarr optional: artists Plex already has count as "in the library" too
    try:
        from src.services.lyrics import plex_artists
        in_lidarr.update(a["mbid"] for a in plex_artists() if a.get("mbid"))
        library_checked = True
    except Exception as e:
        logger.warning("[backlog] plex index unavailable: %s", e)

    # Pass 30: when not_added_only is on, the python-side in_lidarr filter
    # below culls already-added artists AFTER SQL aggregation. Without
    # headroom that would cap the visible page below ``limit`` (e.g. if
    # the top-100 listened artists include 60 already in Lidarr the user
    # would only see 40 cards). Fetch a multiplier from SQL so the filter
    # has room to operate, then truncate to ``limit`` at the end.
    # Bounded like its siblings: -1 read every artist (then dropped the last)
    # and the top-tracks IN() below took every name at once.
    limit = max(1, min(int(limit or 100), 500))
    sql_fetch_limit = limit * 4 if not_added_only and in_lidarr else limit

    with get_db_session() as db:
        # Aggregate by artist (series_title in our schema for music plays)
        q = (
            db.query(
                WatchHistoryEntry.series_title,
                func.count(WatchHistoryEntry.id).label("plays"),
                func.max(WatchHistoryEntry.artist_mbid).label("mbid"),
            )
            .filter(
                WatchHistoryEntry.user_id      == user.id,
                WatchHistoryEntry.media_type   == "music",
                WatchHistoryEntry.source       == "spotify",
                WatchHistoryEntry.plex_item_id.like("spotify%"),
                WatchHistoryEntry.series_title.isnot(None),
            )
            .group_by(WatchHistoryEntry.series_title)
        )
        if only_resolved:
            q = q.having(func.max(WatchHistoryEntry.artist_mbid).isnot(None))
        rows = q.order_by(func.count(WatchHistoryEntry.id).desc()).limit(sql_fetch_limit).all()

        # Pass 30: apply not_added_only BEFORE fetching top-tracks per
        # artist, so we don't run N+1 queries for rows we're about to
        # drop. Artists without a resolved MBID keep showing (we can't
        # know their added-status — safer default is "visible").
        if not_added_only and in_lidarr:
            rows = [r for r in rows if (not r.mbid) or (r.mbid not in in_lidarr)]
        # Truncate to the requested page size after filtering.
        rows = rows[:limit]

        # Top tracks for the whole page in ONE grouped query. This used to be
        # a query per artist; on a full page that is a hundred round-trips for
        # data a single GROUP BY already has.
        page_artists = [r.series_title for r in rows]
        top_by_artist: dict = {}
        if page_artists:
            track_rows = (
                db.query(
                    WatchHistoryEntry.series_title,
                    WatchHistoryEntry.title,
                    func.count(WatchHistoryEntry.id).label("p"),
                )
                .filter(
                    WatchHistoryEntry.user_id == user.id,
                    WatchHistoryEntry.series_title.in_(page_artists),
                    WatchHistoryEntry.title.isnot(None),
                    # An artist sharing a name with a TV series would otherwise
                    # count that series' episodes as "top tracks".
                    WatchHistoryEntry.media_type == "music",
                )
                .group_by(WatchHistoryEntry.series_title, WatchHistoryEntry.title)
                .all()
            )
            top_by_artist = _top_tracks_by_artist(track_rows)

        is_deleted = _deleted_artist_check()
        artists = []
        for r in rows:
            artists.append({
                "artist_name": r.series_title,
                "play_count":  r.plays,
                "mbid":        r.mbid,
                "mbid_resolved":   bool(r.mbid),
                "in_lidarr":       bool(r.mbid) and r.mbid in in_lidarr,  # 16o
                "in_library":      bool(r.mbid) and r.mbid in in_lidarr,  # Lidarr ∪ Plex
                "deleted":     is_deleted(r.series_title, r.mbid),
                "top_tracks":  top_by_artist.get(r.series_title, []),
            })

        # Stats for the toolbar header
        from sqlalchemy import case as _case
        stats = db.query(
            func.count(func.distinct(WatchHistoryEntry.series_title)).label("total_unique"),
            func.count(func.distinct(_case((WatchHistoryEntry.artist_mbid.isnot(None), WatchHistoryEntry.series_title), else_=None))).label("total_resolved")
        ).filter(
            WatchHistoryEntry.user_id      == user.id,
            WatchHistoryEntry.media_type   == "music",
            WatchHistoryEntry.source       == "spotify",
            WatchHistoryEntry.plex_item_id.like("spotify%"),
            WatchHistoryEntry.series_title.isnot(None)
        ).first()
        total_unique = stats.total_unique or 0 if stats else 0
        total_resolved = stats.total_resolved or 0 if stats else 0

    in_lidarr_count = sum(1 for a in artists if a.get("in_lidarr"))

    return {
        "artists":         artists,
        "shown":           len(artists),
        "limit":           limit,
        "only_resolved":   only_resolved,
        "not_added_only":  not_added_only,  # Pass 30
        "stats": {
            "total_unique_artists":   total_unique,
            "mbid_resolved_artists":  total_resolved,
            "mbid_pending_artists":   max(0, total_unique - total_resolved),
            # 16o: only counts artists in the current visible page (matches
            # the per-card "in_lidarr" flags). Lidarr cache absent → 0.
            "lidarr_cache_loaded":    bool(lidarr_hit),
            # Without Lidarr the music server's index is the library (2026-11-01).
            "library_checked":        bool(lidarr_hit) or library_checked,
            "in_lidarr_visible":      in_lidarr_count,
        },
        "soulsync_ready":  _soulsync_ready(),
    }


# ── Pass 96a: Unified per-library breakdown panel ─────────────────────────────
#
# Single source of truth for both the Library Configuration screen
# (/medianew/<category>) and the Enrichment Status screen. Previously each
# screen rendered its own ad-hoc number set: View 1 (Enrichment by Category)
# showed watch-history-scoped counts, View 2 (Library Configuration) showed
# whole-library + ARR counts, and the user had no way to tell why they
# disagreed (was Music 330% a bug? was Lidarr 0% a bug? how does "232 not
# found" relate to "6,341 never processed"?). Pass 91a/b/c patched the
# headline arithmetic, but the underlying duplication of two different
# breakdowns kept biting.
#
# This endpoint resolves that by returning ONE breakdown per configured
# library, with every number carrying its denominator + basis-explanation
# inline. Both screens render the same panel; differences become impossible.
#
# Mutually-exclusive pipeline states: ONE classifier for every view —
# services/enrichment_state.py (STATES / STATE_DEFINITIONS /
# classify_enrichment_row). ``never_processed`` is the implied state:
# ``denominator - sum(other states)``.

@router.get("/reclassify/scan")
async def reclassify_scan(_admin: User = Depends(require_admin)):
    """Admin dry-run for the Manage → Reclassify tool.

    Read-only scan of Sonarr for series filed in the wrong library:
    Western cartoons sitting in Anime (→ TV), and AniDB anime sitting in the
    TV library (→ Anime). Returns proposed moves with posters + Sonarr
    deep-links; the actual move is a separate, explicit POST.
    """
    from src.services.library_sorting import scan_misclassified
    return await scan_misclassified()


@router.post("/reclassify/apply")
async def reclassify_apply(body: dict, _admin: User = Depends(require_admin)):
    """Execute selected reclassifications (Manage → Reclassify, Stage 2).

    Body: ``{"items": [{"sonarr_id": int, "fix": {...}}]}``. PUTs each series
    back to Sonarr (root/seriesType/qualityProfile; ``moveFiles`` queues the
    physical relocation) and re-files it inside Curatarr without re-enriching.
    """
    from src.services.library_sorting import apply_reclassify
    return await apply_reclassify(body.get("items") or [])


@router.get("/breakdown")
async def library_breakdown(
    user: User = Depends(get_current_user),
    quick: bool = False,
):
    """Unified per-library breakdown for the Library Configuration +
    Enrichment Status panels.

    Each configured library returns:
      - inventory      : Plex section + ARR counts (where data lives)
      - watch_history  : unique titles + total plays (what the user consumed)
      - pipeline       : mutually-exclusive enrichment-state counts
                         (LLM-polished / rule-based / awaiting-LLM /
                          not-findable / processing-error / never-processed)
      - vector_store   : ChromaDB embedding coverage
      - music_extras   : (music only) MBID-resolve + Plex-match + Spotify-/
                         Last.fm-genre coverage from the music pipeline

    Every number includes its denominator + ``basis`` text so the UI can
    explain WHY a count is what it is — no more cryptic percentages.

    ``quick=True`` reuses cached ARR counts (no live ARR calls); use it
    for fast page loads. The Enrichment Status SSE refresh uses
    ``quick=False`` to keep ARR totals fresh between manual refreshes.
    """
    import asyncio as _asyncio
    import httpx as _httpx
    from sqlalchemy import func as _func
    from src.database.connection import get_db_session
    from src.database.models import (
        LibraryConfig as _LC,
        EnrichmentStatus as _ES,
        WatchHistoryEntry as _WH,
    )

    # ── 1. Read configured libraries ─────────────────────────────────────────
    def _load_libraries() -> list:
        with get_db_session() as db:
            configs = db.query(_LC).all()
            return [
                {
                    "key":       c.plex_section_key,
                    "title":     c.plex_section_title,
                    "plex_type": c.plex_section_type,
                    "category":  c.media_category,
                }
                for c in configs
            ]
    library_rows = await run_read(_load_libraries)

    # ── 2. ARR counts (cached for 5 min; quick=True bypasses live fetch) ─────
    from src.routers.enrichment import _get_arr_counts
    if quick:
        import json as _json
        cached_raw = await run_read(get_state, "arr_counts_cache")
        arr_counts = _json.loads(cached_raw) if cached_raw else {}
    else:
        try:
            arr_counts = await _get_arr_counts()
        except Exception as e:
            logger.warning("[breakdown] ARR counts fetch failed: %s", e)
            arr_counts = {}

    # ── 3. Plex section item counts (one call per section, parallel) ────────
    plex_section_counts: dict[str, int] = {}
    plex_scanned_at: dict[str, str | None] = {}
    plex_url   = settings.effective_plex_url
    plex_token = settings.effective_plex_token
    from src.services.media_server import active_kind
    on_jellyfin = active_kind() == "jellyfin"
    if on_jellyfin and library_rows:
        # The same counts from Jellyfin (top-level titles, as the library
        # mapping shows them); never from a Plex still named in .env.
        from src.services.media_server import get_adapter
        from src.services.media_server.base import normalize_jellyfin_id
        try:
            adapter = get_adapter()
            libs = {lib.key: lib for lib in await adapter.libraries()}
            for row in library_rows:
                lib = libs.get(normalize_jellyfin_id(row["key"]) or "")
                if lib is not None:
                    try:
                        plex_section_counts[row["key"]] = await adapter.count_items(lib)
                    except Exception as e:  # noqa: BLE001 - a count is decoration; logged
                        logger.warning("[breakdown] Jellyfin count for %s failed: %s", lib.title, e)
                        plex_section_counts[row["key"]] = 0
        except Exception as e:
            logger.warning("[breakdown] Jellyfin libraries not read: %s", e)
    elif plex_url and plex_token and library_rows:
        from src.services.media_server.plex_http import plex_headers
        headers = plex_headers(plex_token)
        # Section metadata (scanned_at + verify keys still exist) — single call
        try:
            async with _httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
                meta_resp = await client.get(f"{plex_url}/library/sections", headers=headers)
                if meta_resp.status_code == 200:
                    for sec in (meta_resp.json()
                                .get("MediaContainer", {})
                                .get("Directory", []) or []):
                        skey = str(sec.get("key", ""))
                        ts   = sec.get("scannedAt")
                        try:
                            plex_scanned_at[skey] = (
                                datetime.utcfromtimestamp(int(ts)).isoformat() + "Z"
                                if ts else None
                            )
                        except (ValueError, TypeError, OverflowError, OSError):
                            plex_scanned_at[skey] = None

                async def _count(client_, key):
                    try:
                        r = await client_.get(
                            f"{plex_url}/library/sections/{key}/all",
                            params={"X-Plex-Container-Size": "0",
                                    "X-Plex-Container-Start": "0"},
                            headers=headers,
                        )
                        if r.status_code == 200:
                            return int(r.json()
                                       .get("MediaContainer", {})
                                       .get("totalSize", 0))
                    except (_httpx.HTTPError, ValueError) as e:
                        logger.debug("[breakdown] Plex count for section %s failed: %s", key, e)
                    except Exception as e:
                        logger.warning("[breakdown] Plex count for section %s failed: %r",
                                       key, e)
                    return 0

                counts_out = await _asyncio.gather(
                    *[_count(client, row["key"]) for row in library_rows],
                    return_exceptions=True,
                )
                for row, val in zip(library_rows, counts_out):
                    plex_section_counts[row["key"]] = (
                        val if isinstance(val, int) else 0
                    )
        except Exception as e:
            logger.warning("[breakdown] Plex section fetch failed: %s", e)

    # ── 4. Per-category EnrichmentStatus state breakdown ────────────────────
    # One pass: group by (media_category, state_bucket) using SQL CASE.
    # Excludes Spotify ext-script seeds (Pass 91b — they aren't in any Plex
    # section so they don't belong to a library row here).
    from src.services.enrichment_state import classify_enrichment_row as _classify

    def _load_counts() -> tuple:
        state_buckets: dict[str, dict[str, int]] = {}
        with get_db_session() as db:
            # One classifier for every view (services/enrichment_state.py): the
            # SQL CASE that lived here disagreed with the KB tile's own if-chain
            # (and neither knew about the not-found backoff). Row-level Python
            # over ~20k rows is a few ms and keeps the vocabulary in one place.
            _now = datetime.utcnow()
            for r in (
                db.query(_ES.media_category, _ES.enriched, _ES.error,
                         _ES.provisional, _ES.next_retry_at)
                .filter(~_ES.plex_rating_key.like("ext-script:%"))
                .all()
            ):
                bucket = _classify(r, now=_now)
                cb = state_buckets.setdefault(r.media_category, {})
                cb[bucket] = cb.get(bucket, 0) + 1

            vector_ready_counts = dict(
                db.query(_ES.media_category, _func.count(_ES.id))
                .filter(
                    _ES.vector_ready == True,
                    ~_ES.plex_rating_key.like("ext-script:%"),
                )
                .group_by(_ES.media_category)
                .all()
            )

            # Watch-history per category (unique titles + total plays) for the
            # logged-in user.
            wh_unique_show = dict(
                db.query(
                    _WH.media_type,
                    _func.count(_func.distinct(_WH.series_title)),
                )
                .filter(
                    _WH.user_id == user.id,
                    _WH.media_type.in_(["show", "anime", "music"]),
                    _WH.series_title.isnot(None),
                )
                .group_by(_WH.media_type)
                .all()
            )
            wh_unique_movie = (
                db.query(_func.count(_func.distinct(_WH.title)))
                .filter(_WH.user_id == user.id, _WH.media_type == "movie")
                .scalar() or 0
            )
            wh_total_plays = dict(
                db.query(_WH.media_type, _func.count(_WH.id))
                .filter(_WH.user_id == user.id)
                .group_by(_WH.media_type)
                .all()
            )

            # ── Music-specific: Spotify pipeline phase coverage ──────────────────
            # Computed once even if multiple music libraries are configured (rare).
            music_extras = None
            has_music_lib = any(r["category"] == "music" for r in library_rows)
            if has_music_lib:
                # ⚡ BOLT OPTIMIZATION:
                # Replaced 5 redundant aggregate queries against WatchHistoryEntry
                # with a single pass using conditional SUM(CASE...) and COUNT(DISTINCT CASE...).
                # This cuts database roundtrips for the music phase coverage stats.
                from sqlalchemy import and_, case as _case
                spotify_stats = db.query(
                    _func.count(_WH.id).label("total_plays"),
                    _func.sum(_case((_WH.plex_item_id.like("spotify%"), 1), else_=0)).label("unmatched_plays"),
                    _func.count(_func.distinct(_case((
                        and_(_WH.plex_item_id.like("spotify%"), _WH.series_title.isnot(None)),
                        _WH.series_title
                    ), else_=None))).label("unique_artists"),
                    _func.count(_func.distinct(_case((
                        and_(_WH.plex_item_id.like("spotify%"), _WH.series_title.isnot(None), _WH.artist_mbid.isnot(None)),
                        _WH.series_title
                    ), else_=None))).label("mbid_resolved"),
                    _func.sum(_case((
                        and_(_WH.plex_item_id.like("spotify%"), _WH.genres.isnot(None)), 1
                    ), else_=0)).label("with_genres")
                ).filter(
                    _WH.user_id == user.id,
                    _WH.media_type == "music",
                    _WH.source == "spotify"
                ).first()

                # Phase 1: Plex match — spotify-source rows whose plex_item_id no
                # longer starts with 'spotify:' have been rewritten to point at a
                # real Plex track ID by match_spotify_to_plex.
                spotify_total_plays = spotify_stats.total_plays or 0
                spotify_unmatched_plays = spotify_stats.unmatched_plays or 0
                spotify_matched_plays = max(0, spotify_total_plays - spotify_unmatched_plays)

                # Phase 1.4: MBID resolve — distinct spotify artists with
                # artist_mbid set. Counts only the still-unmatched set (matched
                # rows had their plex_item_id rewritten and already feed
                # taste-vector through the local Plex track).
                spotify_unique_artists = spotify_stats.unique_artists or 0
                spotify_mbid_resolved = spotify_stats.mbid_resolved or 0

                # Phase 1.5 + Phase 2: Genre coverage — both phases write to the
                # same ``genres`` column on the same rows, so we report combined
                # coverage. The split between "Spotify wrote it" vs "Last.fm
                # fallback wrote it" isn't tracked at the row level (would
                # require a new column); the honest number is the combined
                # "rows with genres" / "rows total".
                spotify_with_genres = spotify_stats.with_genres or 0

                music_extras = {
                    "phase_1_plex_match": {
                        "label":     "Phase 1 — Plex Match",
                        "matched":   spotify_matched_plays,
                        "total":     spotify_total_plays,
                        "remaining": spotify_unmatched_plays,
                        "pct":       round(
                            100 * spotify_matched_plays / max(spotify_total_plays, 1)
                        ),
                        "explainer": (
                            "Spotify plays where a local Plex track was found "
                            "and ``plex_item_id`` was rewritten from "
                            "``spotify:track:…`` to the Plex rating key. "
                            "Matched plays feed the taste vector through the "
                            "local track and skip Phases 1.4/1.5/2 entirely."
                        ),
                    },
                    "phase_1_4_mbid_resolve": {
                        "label":     "Phase 1.4 — MBID Resolve (MusicBrainz)",
                        "resolved":  spotify_mbid_resolved,
                        "total":     spotify_unique_artists,
                        "remaining": max(0, spotify_unique_artists - spotify_mbid_resolved),
                        "pct":       round(
                            100 * spotify_mbid_resolved / max(spotify_unique_artists, 1)
                        ),
                        "explainer": (
                            "Distinct still-unmatched Spotify artists with a "
                            "resolved MusicBrainz MBID (``artist_mbid``). MBID "
                            "enables the one-click ‘Add to Lidarr’ flow on the "
                            "Spotify-Backlog page without a live MB lookup. "
                            "Throttled to 1 req/s — use ``scripts/mbid_speedrunner.py`` "
                            "to clear a backlog faster than the daily cap allows."
                        ),
                    },
                    "phase_1_5_2_genres": {
                        "label":     "Phase 1.5 + 2 — Genre Coverage (Spotify + Last.fm)",
                        "with_genres": spotify_with_genres,
                        "total":     spotify_unmatched_plays,
                        "remaining": max(0, spotify_unmatched_plays - spotify_with_genres),
                        "pct":       round(
                            100 * spotify_with_genres / max(spotify_unmatched_plays, 1)
                        ),
                        "explainer": (
                            "Still-unmatched Spotify plays with genres filled. "
                            "Phase 1.5 (Spotify Client-Credentials API) runs first; "
                            "Phase 2 (Last.fm) is the fallback for anything Spotify "
                            "couldn't resolve. Both phases write the same "
                            "``genres`` column, so the split is reported combined."
                        ),
                    },
                }
        return (state_buckets, vector_ready_counts, wh_unique_show, wh_unique_movie,
                wh_total_plays, music_extras)
    (state_buckets, vector_ready_counts, wh_unique_show, wh_unique_movie,
     wh_total_plays, music_extras) = await run_read(_load_counts)

    # ── 5. Vector-store counts (ChromaDB, per-service prefix) ───────────────
    # Lazy import so the endpoint still loads when Chroma is misconfigured.
    def _vector_count(svc: str) -> Optional[int]:
        try:
            from src.vector_store.chromadb_wrapper import get_chroma_db
            return get_chroma_db().count_by_id_prefix(f"{svc}:")
        except Exception as e:
            logger.warning("[library] ChromaDB count for %s: failed: %s", svc, e)
            return None

    _vector_counts: dict = {}   # svc -> count, filled on first need

    # ── 6. Assemble per-library response ────────────────────────────────────
    arr_for_category = {
        "movie": "radarr",
        "show":  "sonarr",
        "anime": "sonarr",
        "music": "lidarr",
    }
    unit_for_category = {
        "movie": "movies",
        "show":  "series",
        "anime": "series",
        "music": "artists",
    }
    label_for_category = {
        "movie": "Movies",
        "show":  "Shows",
        "anime": "Anime",
        "music": "Music",
    }

    # The shared vocabulary (label, explainer) — services/enrichment_state.py.
    from src.services.enrichment_state import STATE_DEFINITIONS as _SD
    state_definitions = {k: (v["label"], v["explainer"]) for k, v in _SD.items()}

    # Sonarr backs BOTH 'show' and 'anime', so its ``total`` is the COMBINED
    # series count. Using it as a per-category denominator reports the other
    # category's items as "never processed" (all anime counted as unprocessed
    # shows and vice-versa) — that's why those bars read a bogus 33% / 74%
    # (and their sum exceeded the real Sonarr total). Flag any service that
    # backs more than one category; for those, the per-category Plex section
    # count is the correct denominator instead of the shared ARR total.
    from collections import Counter as _Counter
    _shared_arr_services = {
        s for s, n in _Counter(arr_for_category.values()).items() if n > 1
    }

    libraries_out = []
    for row in library_rows:
        cat = row["category"]
        if cat == "ignore":
            continue

        svc = arr_for_category.get(cat)
        arr_block = None
        if svc and svc in arr_counts and not arr_counts[svc].get("error"):
            ac = arr_counts[svc]
            arr_block = {
                "service":    svc,
                "total":      ac.get("total"),
                "downloaded": ac.get("downloaded"),
                "monitored":  ac.get("monitored"),
                "stale":      bool(ac.get("stale")),
                "stale_reason": ac.get("stale_reason"),
            }
            if svc == "lidarr":
                arr_block["total_albums"] = ac.get("total_albums")
        elif svc and svc in arr_counts:
            arr_block = {
                "service": svc,
                "error":   arr_counts[svc].get("error", "unreachable"),
            }

        plex_block = {
            "key":         row["key"],
            "title":       row["title"],
            "item_count":  plex_section_counts.get(row["key"], 0),
            "scanned_at":  plex_scanned_at.get(row["key"]),
        }

        # Pipeline state breakdown — fill in missing buckets with 0
        cat_buckets = state_buckets.get(cat, {})
        tracked_total = sum(cat_buckets.values())

        # Denominator picks the most authoritative whole-library count
        # available. For Movies/Music (1 category per ARR): ARR total wins
        # (file-level truth, includes items not yet in Plex). For an ARR that
        # backs several categories (Sonarr → show + anime), its total is the
        # combined count and would over-count per category, so we use the
        # per-category Plex section count instead. No ARR / no Plex section:
        # fall back to the tracked count.
        if (arr_block and isinstance(arr_block.get("total"), int)
                and svc not in _shared_arr_services):
            denominator = arr_block["total"]
            denom_basis = (
                f"{svc.capitalize()} total — every artist/series/movie "
                f"the ARR is aware of (managed or not yet downloaded)."
            )
        elif plex_block["item_count"]:
            denominator = plex_block["item_count"]
            denom_basis = (
                "Plex section item count — number of items in the matched "
                "Plex library section"
                + (f" ({svc.capitalize()} backs multiple categories, so its "
                   f"combined total can't be a per-category denominator)."
                   if svc in _shared_arr_services else ".")
            )
        else:
            denominator = tracked_total
            denom_basis = (
                "Tracked-only fallback — no ARR or Plex inventory number "
                "available, so the denominator is just the number of items "
                "with an EnrichmentStatus row."
            )

        # ``never_processed`` is the implied state: denominator minus every
        # item we have a row for. Clamped at 0 because the ARR/Plex
        # denominator can occasionally drift below tracked (e.g. items
        # removed from ARR but still in EnrichmentStatus).
        never_processed = max(0, denominator - tracked_total)

        states_out = {}
        for key, (label, explainer) in state_definitions.items():
            if key == "never_processed":
                count = never_processed
            else:
                count = cat_buckets.get(key, 0)
            states_out[key] = {
                "count":     count,
                "pct":       min(100.0, round(100 * count / max(denominator, 1), 1)),
                "label":     label,
                "explainer": explainer,
            }

        # Vector store coverage — use EnrichmentStatus.vector_ready
        # (per-category, accurate) over ChromaDB prefix counts (per-service,
        # mixes show+anime under sonarr:). Fall back to Chroma when the
        # category has no ARR (e.g. movies → radarr: but no LibraryConfig).
        vector_indexed = vector_ready_counts.get(cat, 0)
        vector_basis = (
            "EnrichmentStatus.vector_ready=True for this category — "
            "per-category, accurate (show vs anime stay split)."
        )
        if vector_indexed == 0 and svc:
            # count_by_id_prefix fetches every id in the collection: Chroma
            # thread, once per service.
            if svc not in _vector_counts:
                from src.vector_store.chromadb_wrapper import run_chroma
                _vector_counts[svc] = await run_chroma(_vector_count, svc)
            chroma_n = _vector_counts[svc]
            if chroma_n is None:
                vector_basis = (
                    f"ChromaDB could not be read for ``{svc}:`` - the vector "
                    f"count is unknown, not zero."
                )
            elif chroma_n:
                vector_indexed = chroma_n
                vector_basis = (
                    f"ChromaDB doc count with id prefix ``{svc}:`` — "
                    f"per-service, may mix show+anime under ``sonarr:``."
                )

        # Watch-history slice for this category
        if cat == "movie":
            wh_unique = int(wh_unique_movie or 0)
        else:
            wh_unique = int(wh_unique_show.get(cat, 0) or 0)
        wh_total  = int(wh_total_plays.get(cat, 0) or 0)

        lib_entry = {
            "category":     cat,
            "label":        label_for_category.get(cat, cat.capitalize()),
            "unit":         unit_for_category.get(cat, "items"),
            "arr_service":  svc,

            "inventory": {
                "plex_section": plex_block,
                "arr":          arr_block,
            },

            "watch_history": {
                "unique_titles": wh_unique,
                "total_plays":   wh_total,
                "scope": (
                    "Distinct movies you've watched (counted once per title, "
                    "no matter how many times you re-watched)."
                    if cat == "movie" else
                    "Distinct series you've watched (counted once per series, "
                    "summed across all episodes)."
                    if cat in ("show", "anime") else
                    "Distinct artists in your listening history (Plex + Spotify)."
                ),
            },

            "pipeline": {
                "denominator":       denominator,
                "denominator_basis": denom_basis,
                "tracked":           tracked_total,
                "states":            states_out,
            },

            "vector_store": {
                "indexed":     vector_indexed,
                "denominator": denominator,
                "pct":         min(100.0, round(100 * vector_indexed / max(denominator, 1), 1)),
                "basis":       vector_basis,
            },

            "music_extras": music_extras if cat == "music" else None,
        }
        libraries_out.append(lib_entry)

    return {
        "libraries":    libraries_out,
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "arr_quick":    quick,
    }
