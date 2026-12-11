"""
Curatarr - Deletion execution

The one DELETE per approved proposal against the service that holds it
(Radarr, Sonarr, Lidarr, Plex, Jellyfin), and the id check every such
request passes first. The approve / bulk / limbo paths in
routers/recommendations.py decide WHETHER to delete; this module only
carries it out and says how it went: deleted, refused, or unknown.
"""

import asyncio
import logging
import re
from typing import Optional

import httpx

from src.config import settings
from src.database.models import DeletionProposal
from src.services.enrichment_state import log_topup_failure
from src.services.http_client import tls_context
from src.services.media_server.plex_http import plex_headers

logger = logging.getLogger(__name__)



# Arr ids are positive integers; a media server's keys have that server's own
# shape (Plex: the same integers, Jellyfin: 32 hex). Anything else - "" from
# a proposal built without an arr_id, "None", a path fragment - must never
# reach a DELETE URL: "" turns /movie/{id} into the collection path, and httpx
# collapses "../" segments into a different endpoint.
_MEDIA_ID = re.compile(r"[1-9][0-9]{0,9}")
_SERVER_SERVICES = ("plex", "jellyfin")


def _require_media_id(value, service: Optional[str] = None) -> Optional[str]:
    """The id as a canonical string, or None when it is not one. A proposal
    of a media server (``service`` plex / jellyfin) is checked against that
    server's key shape, every other id against the arr shape."""
    if service in _SERVER_SERVICES:
        from src.services.media_server.base import require_server_key
        return require_server_key(service, value)
    s = str(value if value is not None else "").strip()
    return s if _MEDIA_ID.fullmatch(s) else None


async def _plex_delete_artist(key: str, client=None,
                              gone_ok: bool = False) -> Optional[bool]:
    """Delete a Plex artist WITH its files (Plex 'Allow media deletion' must
    be on), then re-read the item: a 200 means
    Plex kept it (deletion not allowed, or a scan raced) and that is a
    failure, never a success. On success the artist leaves the Plex music
    index at once so the next proposal run cannot re-propose it before the
    daily walk confirms."""
    base = str(settings.effective_plex_url).rstrip("/")
    token = settings.effective_plex_token
    if not base or not token:
        logger.error("[plex] delete: Plex not configured")
        return False
    checked = _require_media_id(key, "plex")
    if checked is None:
        logger.error("[plex] delete refused: malformed rating key %r", key)
        return False
    key = checked
    headers = plex_headers(token)
    owns = client is None
    client = client or httpx.AsyncClient(verify=tls_context(), timeout=30)
    try:
        r = await client.delete(f"{base}/library/metadata/{key}", headers=headers)
        if gone_ok and r.status_code in (404, 410):
            # A retry of a delete whose outcome was lost: already gone.
            logger.info("[plex] artist %s already gone — the earlier delete "
                        "went through", key)
            chk = r
        elif r.status_code not in (200, 204):
            logger.error("[plex] delete HTTP %s for artist %s — is 'Allow media deletion' "
                         "enabled on the Plex server?", r.status_code, key)
            return False
        else:
            # The DELETE was accepted: from here on the files may be gone, so
            # a check that cannot answer is "outcome unknown" (limbo,
            # retryable), never "error". And only a 404 proves the artist
            # gone - a 401/500 on the re-read is not success.
            try:
                chk = await client.get(f"{base}/library/metadata/{key}", headers=headers)
            except Exception as e:
                logger.warning("[plex] artist %s: delete accepted, check failed (%s) "
                               "— outcome unknown", key, e)
                return None
        if chk.status_code == 200:
            logger.error("[plex] artist %s is still there after the delete — files kept", key)
            return False
        if chk.status_code not in (404, 410):
            logger.warning("[plex] artist %s: delete accepted, check answered HTTP %s "
                           "— outcome unknown", key, chk.status_code)
            return None
        try:
            from src.services.lyrics import mark_artist_gone
            await asyncio.to_thread(mark_artist_gone, key)   # the lyrics index file
        except Exception as e:
            # The delete itself is confirmed; only the local index is stale.
            logger.warning("[plex] artist %s gone, index update failed: %s", key, e,
                           exc_info=True)
        return True
    except Exception as e:
        logger.error("[plex] delete failed for artist %s: %s", key, e)
        return False
    finally:
        if owns:
            await client.aclose()


# A delete with deleteFiles=true is synchronous on the arr side: it returns
# only once every file is gone, and on a NAS a big series takes minutes. A
# short read timeout marks those "error" while the arr finishes the delete —
# and "error" is not approvable, so the row is stuck. Generous read timeout,
# short connect timeout (a down arr still fails fast).
_DELETE_TIMEOUT = httpx.Timeout(300.0, connect=10.0)
# After a read timeout the arr may still be mid-delete: poll the item until
# it 404s (deleted) or give up (outcome unknown → limbo, retryable).
_DELETE_VERIFY_POLLS = 6
_DELETE_VERIFY_INTERVAL_S = 10.0


async def _verify_arr_item_gone(client, url: str, headers: dict) -> Optional[bool]:
    """True once the arr answers 404 for the item, None if that never
    happened (still present, or the arr stayed silent) — never False: a
    timed-out delete may still complete, so "still there" is not proof of
    failure either."""
    for attempt in range(_DELETE_VERIFY_POLLS):
        try:
            r = await client.get(url, headers=headers)
            if r.status_code == 404:
                return True
        except Exception as e:
            # Never proof either way — the caller treats None as limbo.
            log_topup_failure(logger, "[arr] post-timeout verify", url, e)
        if attempt < _DELETE_VERIFY_POLLS - 1:
            await asyncio.sleep(_DELETE_VERIFY_INTERVAL_S)
    return None


async def _execute_arr_delete(p: DeletionProposal) -> Optional[bool]:
    """True = deleted, False = the arr refused / failed, None = outcome
    unknown (connection lost or timed out and the follow-up check could not
    confirm) — the caller parks None in limbo instead of a dead-end error.
    ``p.retry_delete`` marks a Retry from limbo, where a 404 means the first
    attempt already deleted the item."""
    retry = bool(getattr(p, "retry_delete", False))

    def _check(r, label: str) -> bool:
        if r.status_code in (200, 204):
            return True
        if retry and r.status_code == 404:
            logger.info("[%s] %r already gone — the earlier delete went through",
                        label, p.title)
            return True
        logger.error("[%s] delete HTTP %s — %s", label, r.status_code, r.text[:300])
        return False

    # Every delete also adds an import-list exclusion. Without it,
    # an item managed by an *arr import list comes straight back on the
    # next list sync — Curatarr deletes it, the list re-adds it, forever.
    # Otherwise the two just keep fighting each other.
    # NOTE: the parameter name differs by service — Radarr calls it
    # ``addImportExclusion``, Sonarr and Lidarr ``addImportListExclusion``
    # (verified against each project's OpenAPI spec, not guessed).
    _ARRS = {
        "radarr": (settings.RADARR_URL, settings.RADARR_API_KEY,
                   settings.effective_radarr_url, "api/v3/movie",
                   {"deleteFiles": "true", "addImportExclusion": "true"}),
        "sonarr": (settings.SONARR_URL, settings.SONARR_API_KEY,
                   settings.effective_sonarr_url, "api/v3/series",
                   {"deleteFiles": "true", "addImportListExclusion": "true"}),
        "lidarr": (settings.LIDARR_URL, settings.LIDARR_API_KEY,
                   settings.effective_lidarr_url, "api/v1/artist",
                   {"deleteFiles": "true", "addImportListExclusion": "true"}),
    }
    try:
        if p.service in _ARRS:
            conf_url, api_key, base, path, params = _ARRS[p.service]
            if not (conf_url and api_key):
                return False
            media_id = _require_media_id(p.media_id)
            if media_id is None:
                # Nothing is sent: "error", never a guess at what to delete.
                logger.error("[%s] delete refused for %r: malformed media id %r",
                             p.service, p.title, p.media_id)
                return False
            url = f"{base}/{path}/{media_id}"
            headers = {"X-Api-Key": api_key}
            async with httpx.AsyncClient(verify=tls_context(), timeout=_DELETE_TIMEOUT) as client:
                try:
                    r = await client.delete(url, headers=headers, params=params)
                except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                    # never reached the arr — nothing was deleted; retryable
                    logger.error("[%s] delete could not connect: %s", p.service, e)
                    return None
                except (httpx.TimeoutException, httpx.RemoteProtocolError,
                        httpx.ReadError) as e:
                    logger.warning(
                        "[%s] delete of %r got no answer (%s) — checking "
                        "whether the arr finished it anyway",
                        p.service, p.title, type(e).__name__)
                    gone = await _verify_arr_item_gone(client, url, headers)
                    if gone:
                        logger.info("[%s] %r is gone — delete completed "
                                    "after the timeout", p.service, p.title)
                    else:
                        logger.error("[%s] %r delete outcome unknown — parked "
                                     "for retry", p.service, p.title)
                    return gone
            return _check(r, p.service)
        if p.service == "plex":
            return await _plex_delete_artist(str(p.media_id), gone_ok=retry)
        if p.service == "jellyfin":
            media_id = _require_media_id(p.media_id, "jellyfin")
            if media_id is None:
                logger.error("[jellyfin] delete refused for %r: malformed item id %r", p.title, p.media_id)
                return False
            from src.services.media_server import get_adapter
            jf = get_adapter(kind="jellyfin")
            if getattr(p, "category", None) == "music":
                # A music-index artist (no Lidarr): album by album, then the index.
                gone = await jf.delete_artist(media_id)
                if gone:
                    try:
                        from src.services.lyrics import mark_artist_gone
                        await asyncio.to_thread(mark_artist_gone, media_id)
                    except Exception as e:
                        logger.warning("[jellyfin] artist %s gone, index update failed: %s", media_id, e)
            else:
                gone = await jf.delete_item(media_id)
            if not gone:
                logger.error("[jellyfin] %r is still there after the delete - is media "
                             "deletion allowed for the API key's user?", p.title)
            return gone
    except Exception as e:
        logger.error("[arr] delete failed: %s", e)
    return False
