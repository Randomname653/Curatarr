"""One TLS context for every outbound HTTP client.

httpx builds a fresh ``ssl.SSLContext`` for each ``AsyncClient`` it creates,
loading the whole CA bundle: about 53 ms of CPU, on the event loop, and the
app opens a client per request in many places (one per enriched title, per
arr probe). Every ``httpx.AsyncClient(...)`` in src/ passes
``verify=tls_context()`` instead, which builds that context once, the way
httpx builds its default (certifi, or SSL_CERT_FILE / SSL_CERT_DIR), and
shares it; an SSLContext may serve many connections and threads.
tests/test_loop_db_ratchet.py refuses a client without it.
"""
from __future__ import annotations

import ssl
import threading

import httpx

# Who is knocking: TMDB, OMDb, AniList, MAL, Last.fm and Deezer got httpx's
# "python-httpx/x" and nothing to tell Curatarr apart from any script
# (API audit). Wikipedia, MusicBrainz and the rest set their own.
from src.config import settings  # noqa: E402 - light: no service imports

# The running version, not a frozen 1.0: MusicBrainz, ListenBrainz, Wikimedia
# and OpenSubtitles all ask for the real one (API audit review).
APP_VERSION = settings.VERSION
USER_AGENT = f"Curatarr/{APP_VERSION} (+https://github.com/Randomname653/curatarr)"
# OpenSubtitles wants "AppName vX.Y" and answers 403 to other shapes.
USER_AGENT_SHORT = f"Curatarr v{APP_VERSION}"
UA = {"User-Agent": USER_AGENT}

_ctx: ssl.SSLContext | None = None
_lock = threading.Lock()


def conditional_headers(tag_file) -> dict:
    """If-None-Match / If-Modified-Since from the validators saved beside a
    downloaded file (``save_validators``); {} when there are none."""
    import json
    try:
        v = json.loads(tag_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    if v.get("etag"):
        out["If-None-Match"] = v["etag"]
    if v.get("last_modified"):
        out["If-Modified-Since"] = v["last_modified"]
    return out


def save_validators(tag_file, resp) -> None:
    """Keep the answer's ETag / Last-Modified for the next conditional GET:
    the weekly anime lists came down whole (60 MB) even when nothing
    changed (API audit)."""
    import json
    v = {"etag": resp.headers.get("etag"), "last_modified": resp.headers.get("last-modified")}
    try:
        if v["etag"] or v["last_modified"]:
            tag_file.write_text(json.dumps(v), encoding="utf-8")
        else:
            tag_file.unlink(missing_ok=True)
    except OSError:
        pass


def tls_context() -> ssl.SSLContext:
    """The shared default-verifying context (built on first use; the
    lifespan builds it before the server takes requests)."""
    global _ctx
    if _ctx is None:
        with _lock:
            if _ctx is None:
                _ctx = httpx.create_ssl_context()
    return _ctx


def declared_length(headers) -> int:
    """The Content-Length a response claims, 0 when absent or not a number
    (a malformed header must not crash the size check; the read stays bounded)."""
    try:
        return max(0, int(headers.get("content-length") or 0))
    except (TypeError, ValueError):
        return 0
