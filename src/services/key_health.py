"""
Curatarr - an outside service that refuses our key gets a notice in the bell.

Most clients sorted a refused key (401/403, Last.fm's error 10/26, OMDb's
"Invalid API key!") together with "no such title" or with an outage: a
revoked TMDB key would have stamped the whole library "not found", a wrong
MAL client id was retried forever, and nothing said why. A refused key is no blip that waits six hours like sync_health:
the first refusal shows, and the first accepted answer clears it.

A notice also stays out of the bell once the key it was about is gone:
the service switched off or left without a key, or the key replaced (a
keyed fingerprint of the configured value is kept with the refusal,
never the value). Before, the notice stayed for good when no call came
any more to clear it.

``refused(service, detail)`` / ``accepted(service)`` are cheap to call on
every request: the state is kept in memory and written to app_state (one
JSON value) only when it changes. They are coroutines (the write goes
through run_write); ``refused_sync`` is for code already on a worker thread.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime

logger = logging.getLogger(__name__)

STATE_KEY = "key_refused"

# service -> (what the notice calls it, what stops working while it is refused)
# Service id -> its name. What a refused key costs is in the dictionaries
# (bell.key_lost.<id>, frontend/i18n).
SERVICES = {
    "tmdb": "TMDB",
    "omdb": "OMDb",
    "lastfm": "Last.fm",
    "mal": "MyAnimeList",
    "fanart": "fanart.tv",
    "opensubtitles": "OpenSubtitles",
    "listenbrainz": "ListenBrainz",
    "soulsync": "SoulSync",
    "shoko": "Shoko",
    "plex": "Plex",
    "jellyfin": "Jellyfin",
}

_mem: dict = {}            # service -> "refused:<fingerprint>" | "ok", as last written or read
_write_lock = threading.Lock()   # the stored JSON holds every service: one read-edit-write at a time


def _configured(service: str) -> str:
    """What this install has configured for ``service`` right now: "" when
    it is off or has no key. For OpenSubtitles the app key and the account
    name: never the password, which no fingerprint may be made of."""
    from src.config import settings as s

    def plain(v) -> str:
        return ((v.get_secret_value() if hasattr(v, "get_secret_value") else v) or "").strip()

    if service == "opensubtitles":
        user = plain(getattr(s, "OPENSUBTITLES_USERNAME", None))
        return f"{s.opensubtitles_key}|{user}" if s.opensubtitles_key and user else ""
    if service == "plex":
        return s.effective_plex_token or ""
    if service in ("tmdb", "omdb", "mal", "listenbrainz", "fanart"):
        return getattr(s, f"{service}_key") or ""
    # Last.fm by its raw field: settings.lastfm_key reads "" while it is
    # paused, and a paused key is still the configured one.
    attr = {"soulsync": "SOULSYNC_API_KEY", "shoko": "SHOKO_API_KEY", "jellyfin": "JELLYFIN_API_KEY",
            "lastfm": "LASTFM_API_KEY"}.get(service)
    if not attr or not s.service_on(service):
        return ""
    return plain(getattr(s, attr, None))


def _fingerprint(service: str):
    """A short keyed hash of the configured key (None: nothing is
    configured). Keyed with the install's secret."""
    import hashlib
    import hmac
    v = _configured(service)
    if not v:
        return None
    from src.config import settings
    secret = (settings.effective_jwt_secret or "curatarr-key-health").encode()
    return hmac.new(secret, v.encode(), hashlib.sha256).hexdigest()[:12]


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


def _write_refused(service: str, detail: str, fp=None, why: str = "") -> None:
    with _write_lock:
        _write_refused_locked(service, detail, fp, why)


def _write_refused_locked(service: str, detail: str, fp, why: str) -> None:
    from src.services.sync_health import scrub
    rec = _load()
    prev = rec.get(service) or {}
    same = prev.get("since") and prev.get("fp") == fp
    rec[service] = {"since": prev["since"] if same else datetime.utcnow().isoformat(timespec="seconds"),
                    "detail": scrub(detail), "fp": fp, "why": why}
    _store(rec)


def _write_accepted(service: str) -> None:
    with _write_lock:
        rec = _load()
        if service in rec:
            del rec[service]
            _store(rec)
            logger.info("[keys] %s accepts the key again", service)


def refused_sync(service: str, detail: str = "", why: str = "") -> None:
    """The service refused the key (on a worker thread). ``why`` "plan":
    the key works but its account lacks the paid plan the call needs."""
    fp = _fingerprint(service)
    if _mem.get(service) == f"refused:{fp}":
        return
    _mem[service] = f"refused:{fp}"
    logger.warning("[keys] %s refuses the key: %s", service, detail)
    try:
        _write_refused(service, detail, fp, why)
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


async def refused(service: str, detail: str = "", why: str = "") -> None:
    if _mem.get(service) == f"refused:{_fingerprint(service)}":
        return
    from src.database.runner import run_write
    await run_write(refused_sync, service, detail, why)


async def accepted(service: str) -> None:
    if _mem.get(service) == "ok":
        return
    from src.database.runner import run_write
    await run_write(accepted_sync, service)


async def note_status(service: str, status: int) -> None:
    """A raw call site's answer with the configured key: 401 notes the
    refusal, 200 clears it, anything else says nothing about the key. The
    TMDB poster, trending, /find and match-search calls went around the
    enricher and never told the bell."""
    if status == 401:
        await refused(service, "HTTP 401: the key was refused")
    elif status == 200:
        await accepted(service)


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


def notice_items(lang: str | None = None) -> list[dict]:
    """The bell's items (services/notifications), one per refused key that
    is still the configured one. Words by key; ``lang`` fills them in."""
    items = []
    for service, rec in sorted(_load().items()):
        if service not in SERVICES or not isinstance(rec, dict):
            continue
        fp = _fingerprint(service)
        if fp is None or (rec.get("fp") and rec["fp"] != fp):
            continue                     # switched off, key removed or replaced
        why = "plan" if rec.get("why") == "plan" else "refused"
        said = ({"i18n": "bell.key_said", "vars": {"label": SERVICES[service], "detail": rec["detail"]}}
                if rec.get("detail") else "")
        items.append({"id": f"key-refused:{service}:{rec.get('since', '')}",
                      "kind": "key_refused", "severity": "danger",
                      "i18n": {"title": f"bell.key_{why}_title", "text": f"bell.key_{why}_text",
                               "vars": {"label": SERVICES[service], "said": said,
                                        "lost": {"i18n": f"bell.key_lost.{service}"}}},
                      "action": None})
    from src.services.notifications import localised
    return localised(items, lang)
