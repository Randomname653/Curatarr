"""
Curatarr - an outside service that refuses our key gets a notice in the bell.

Most clients sorted a refused key (401/403, Last.fm's error 10/26, OMDb's
"Invalid API key!") together with "no such title" or with an outage: a
revoked TMDB key would have stamped the whole library "not found", a wrong
MAL client id was retried forever, and nothing said why (API audit,
2026-12-03). A refused key is no blip that waits six hours like sync_health:
the first refusal shows, and the first accepted answer clears it.

``refused(service, detail)`` / ``accepted(service)`` are cheap to call on
every request: the state is kept in memory and written to app_state (one
JSON value) only when it changes. They are coroutines (the write goes
through run_write); ``refused_sync`` is for code already on a worker thread.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

STATE_KEY = "key_refused"

# service -> (what the notice calls it, what stops working while it is refused)
SERVICES = {
    "tmdb": ("TMDB", "New films and series get no profile; nothing is marked as not found meanwhile."),
    "omdb": ("OMDb", "Critic scores and awards are not filled in."),
    "lastfm": ("Last.fm", "Music profiles miss their tags, similar artists and listener counts."),
    "mal": ("MyAnimeList", "Anime miss their MyAnimeList scores and rankings."),
    "fanart": ("fanart.tv", "Wrap-Up slides miss their backdrops and logos."),
    "opensubtitles": ("OpenSubtitles", "Subtitle signals for the curator are not read."),
    "listenbrainz": ("ListenBrainz", "Listens are not sent and popularity is not read."),
    "soulsync": ("SoulSync", "Music profiles and wishes do not reach SoulSync."),
    "shoko": ("Shoko", "Watched anime episodes are not sent to Shoko."),
    "plex": ("Plex", "New plays, ratings and watch status don't arrive."),
    "jellyfin": ("Jellyfin", "New plays, ratings and watch status don't arrive."),
}

_mem: dict = {}            # service -> "refused" | "ok", as last written or read


def _load() -> dict:
    from src.services.app_state import get_state
    try:
        rec = json.loads(get_state(STATE_KEY) or "{}")
    except (TypeError, ValueError):
        return {}
    return rec if isinstance(rec, dict) else {}


def _store(rec: dict) -> None:
    from src.services.app_state import set_state
    set_state(STATE_KEY, json.dumps(rec) if rec else "")


def _write_refused(service: str, detail: str) -> None:
    from src.services.sync_health import scrub
    rec = _load()
    prev = rec.get(service) or {}
    rec[service] = {"since": prev.get("since") or datetime.utcnow().isoformat(timespec="seconds"),
                    "detail": scrub(detail)}
    _store(rec)


def _write_accepted(service: str) -> None:
    rec = _load()
    if service in rec:
        del rec[service]
        _store(rec)
        logger.info("[keys] %s accepts the key again", service)


def refused_sync(service: str, detail: str = "") -> None:
    """The service refused the key (on a worker thread)."""
    if _mem.get(service) == "refused":
        return
    _mem[service] = "refused"
    logger.warning("[keys] %s refuses the key: %s", service, detail)
    try:
        _write_refused(service, detail)
    except Exception as e:  # noqa: BLE001 - the notice is a courtesy; the caller's verdict stands
        _mem.pop(service, None)          # the next refusal tries the note again
        logger.warning("[keys] could not note %s: %s", service, e)


def accepted_sync(service: str) -> None:
    if _mem.get(service) == "ok":
        return
    _mem[service] = "ok"
    try:
        _write_accepted(service)
    except Exception as e:  # noqa: BLE001 - clearing is a courtesy; the next accepted answer tries again
        _mem.pop(service, None)
        logger.warning("[keys] could not clear %s: %s", service, e)


async def refused(service: str, detail: str = "") -> None:
    if _mem.get(service) == "refused":
        return
    from src.database.runner import run_write
    await run_write(refused_sync, service, detail)


async def accepted(service: str) -> None:
    if _mem.get(service) == "ok":
        return
    from src.database.runner import run_write
    await run_write(accepted_sync, service)


def _configured_server_token(service: str) -> str:
    from src.config import settings
    if service == "plex":
        return settings.effective_plex_token or ""
    v = getattr(settings, "JELLYFIN_API_KEY", None)
    return (v.get_secret_value() if hasattr(v, "get_secret_value") else v) or ""


async def server_token(service: str, token: str, status: int) -> None:
    """A media server's answer to Curatarr's own token: 401 notes the
    refusal, 200 clears it. A token being tried (the setup wizard, a
    test) is not the configured one and says nothing."""
    if status not in (200, 401) or not token or token != _configured_server_token(service):
        return
    if status == 401:
        await refused(service, "HTTP 401: the token was refused")
    else:
        await accepted(service)


def notice_items() -> list[dict]:
    """The bell's items (services/notifications), one per refused key."""
    items = []
    for service, rec in sorted(_load().items()):
        if service not in SERVICES or not isinstance(rec, dict):
            continue
        label, lost = SERVICES[service]
        text = (f"{label} refuses the key or token Curatarr sends. {lost} "
                f"Check it under Settings > Integrations; the notice goes by itself "
                f"with the first answer {label} accepts.")
        if rec.get("detail"):
            text += f" {label} said: {rec['detail']}"
        items.append({"id": f"key-refused:{service}:{rec.get('since', '')}",
                      "kind": "key_refused", "severity": "danger",
                      "title": f"{label} refuses Curatarr's key",
                      "text": text, "action": None})
    return items
