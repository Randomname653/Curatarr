"""
Curatarr — an outside service that keeps failing gets a notice in the bell.

2026-11: Plex was unreachable for 11 days (a sync attempt every 30 minutes,
522 "All connection attempts failed" in the log) and nothing said so: a
failed sync counts as "partial" for the custodian, which retries without a
failure streak, and the bell only knew about Ollama. New plays, ratings and
watch status did not arrive the whole time.

Modelled on Sonarr's health checks: each service remembers when its current
run of failures began; one success ends the run. A run older than
DOWN_AFTER (Sonarr's long-term check uses the same 6 hours) with at least
two attempts in it is a notice for the admin, and the notice goes away by
itself with the next success. A short blip - a Plex restart, an update -
never shows.

Callers report what they saw: ``failed(key, error)`` / ``ok(key)``, from
the media-server sync (scheduler.job_plex_sync, which the custodian retries
every 30 minutes while it fails) and the arr library fetch
(routers/library._live_arr_library, refreshed every 30 minutes). Both are
sync functions that read and write app_state: call them through run_write.
A healthy service costs one read per attempt, no write.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

DOWN_AFTER = timedelta(hours=6)
MIN_ATTEMPTS = 2

# key -> (what the notice calls it, the job "Retry now" runs, what stops
# arriving while it is down). The media server's name is read when the
# notice is built (Plex or Jellyfin).
SERVICES = {
    "media_server": (None, "plex_sync",
                     "New plays, ratings and watch status don't arrive."),
    "radarr": ("Radarr", "arr_cache_refresh",
               "Movies in your library pages and Deletions are from the last good read."),
    "sonarr": ("Sonarr", "arr_cache_refresh",
               "Series in your library pages and Deletions are from the last good read."),
    "lidarr": ("Lidarr", "arr_cache_refresh",
               "Artists in your library pages and Deletions are from the last good read."),
}

# Error texts can carry a token: Plex URLs take X-Plex-Token as a query
# parameter, arr clients can echo apikey. The bell shows none of it.
_SECRET = re.compile(
    r"(?i)((?:x-plex-token|plex-token|token|api[_-]?key|apikey|access_token|password)"
    r"[\"']?\s*[=:]\s*[\"']?)[^&\s\"',;)]+")
_USERINFO = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)[^/\s@]+@")


def scrub(text) -> str:
    """An error text with secrets blanked, one line, at most 200 characters."""
    s = " ".join(str(text or "").split())
    s = _SECRET.sub(r"\1***", s)
    s = _USERINFO.sub(r"\1", s)
    return s[:200]


def _key(service: str) -> str:
    return f"sync_down:{service}"


def _read(service: str) -> dict:
    from src.services.app_state import get_state
    raw = get_state(_key(service))
    if not raw:
        return {}
    try:
        rec = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return rec if isinstance(rec, dict) else {}


def failed(service: str, error) -> None:
    """One failed attempt: starts the run of failures, or extends it."""
    from src.services.app_state import set_state
    now = datetime.utcnow().isoformat(timespec="seconds")
    rec = _read(service)
    set_state(_key(service), json.dumps({
        "since": rec.get("since") or now, "at": now,
        "n": int(rec.get("n") or 0) + 1, "error": scrub(error)}))


def ok(service: str) -> None:
    """One success ends the run. Writes only when a run is open."""
    if _read(service):
        from src.services.app_state import set_state
        set_state(_key(service), "")
        logger.info("[sync-health] %s answers again", service)


def down(now: datetime | None = None) -> list[dict]:
    """The services down long enough for a notice, as
    ``{"service", "since", "at", "n", "error"}`` (times naive UTC)."""
    now = now or datetime.utcnow()
    out = []
    for service in SERVICES:
        rec = _read(service)
        try:
            since = datetime.fromisoformat(rec["since"])
            at = datetime.fromisoformat(rec.get("at") or rec["since"])
        except (KeyError, TypeError, ValueError):
            continue
        if now - since >= DOWN_AFTER and int(rec.get("n") or 0) >= MIN_ATTEMPTS:
            out.append({"service": service, "since": since, "at": at,
                        "n": int(rec["n"]), "error": rec.get("error") or ""})
    return out


def _local(utc: datetime) -> datetime:
    """Naive UTC -> naive local time, for the notice's wording."""
    from datetime import timezone
    return utc.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def _ago(delta: timedelta) -> str:
    h = int(delta.total_seconds() // 3600)
    return f"{h} h" if h < 48 else f"{h // 24} days"


def notice_items(now: datetime | None = None) -> list[dict]:
    """The bell's items (services/notifications), one per service down."""
    now = now or datetime.utcnow()
    items = []
    for d in down(now):
        label, job, lost = SERVICES[d["service"]]
        if label is None:
            from src.services.media_server import active_kind
            label = "Jellyfin" if active_kind() == "jellyfin" else "Plex"
        since = _local(d["since"])
        text = (f"Failing since {since:%a %d %b, %H:%M} ({_ago(now - d['since'])}, "
                f"{d['n']} attempts). {lost} Curatarr keeps retrying; check that "
                f"{label} is running and reachable from this server.")
        if d["error"]:
            text += f" Last error: {d['error']}"
        items.append({"id": f"sync-down:{d['service']}:{d['since']:%Y%m%d%H%M}",
                      "kind": "sync_down", "severity": "danger",
                      "title": f"Curatarr can't reach {label}",
                      "text": text,
                      "action": {"key": "run_job", "label": "Retry now", "arg": job}})
    return items
