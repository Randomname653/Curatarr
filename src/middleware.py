"""Security-header middleware (adapted from Jules Sentinel branch).

Pure ASGI instead of Starlette's BaseHTTPMiddleware: the app serves SSE
streams (chat, task monitor), and BaseHTTPMiddleware wraps every response
in its own send loop — pure ASGI just decorates headers on the first
``http.response.start`` message and stays out of the stream's way.

Deliberately NOT set: Strict-Transport-Security (the app is served over
plain HTTP on the LAN — browsers ignore HSTS on http://, and advertising
it would only bite someone who later fronts a whole domain with TLS) and
X-XSS-Protection (deprecated; modern browsers dropped the auditor).
"""


import asyncio
import logging
import time

from starlette.exceptions import HTTPException

from src.database.runner import open_request_scope, pool_stats

logger = logging.getLogger(__name__)

# One number to answer "which pages are actually slow?" — the page-switch
# sluggishness felt in the frontend is either per-endpoint server time
# (this catches it) or fetch-on-every-switch behaviour (the frontend's
# stale-while-revalidate cache addresses that). 300ms is the threshold of
# "a human notices".
SLOW_REQUEST_MS = 300
# a request still unanswered after this logs every thread's stack (stall_watch)
REQUEST_STALL_S = 20.0


class SlowRequestLogMiddleware:
    """Log requests whose response START took longer than SLOW_REQUEST_MS.

    Pure ASGI, same reasoning as below: timing stops at the first
    ``http.response.start`` message, so SSE streams (chat, task monitor)
    are measured on time-to-first-byte, not on how long they stay open —
    a stream that runs for minutes is not a slow endpoint.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        t0 = time.perf_counter()
        # Reads from here until the last body byte use the request pool
        # (runner.run_read); background tasks the handler starts fall back
        # to the default pool once the answer is sent.
        req = open_request_scope()
        watch = asyncio.get_running_loop().call_later(
            REQUEST_STALL_S, _dump_waiting, scope.get("method", "?"), scope.get("path", "?"))

        async def send_timed(message):
            if message["type"] == "http.response.start":
                watch.cancel()
                ms = (time.perf_counter() - t0) * 1000
                if ms >= SLOW_REQUEST_MS:
                    logger.warning("[slow] %s %s — %.0f ms to response start (%s)",
                                   scope.get("method", "?"),
                                   scope.get("path", "?"), ms, pool_stats())
            elif message["type"] == "http.response.body" and not message.get("more_body"):
                req.open = False
            await send(message)

        try:
            await self.app(scope, receive, send_timed)
        finally:
            watch.cancel()
            req.open = False


def _dump_waiting(method: str, path: str) -> None:
    from src.services.stall_watch import dump_waiting_request
    try:
        dump_waiting_request(method, path, REQUEST_STALL_S)
    except Exception as e:  # noqa: BLE001 - a diagnosis must never break a request
        logger.debug("[stall] request dump failed: %r", e)


def _load_refresh_subject(user_id: int):
    """Live account facts for the rolling refresh; None = do not refresh.
    Module-level so tests can substitute it without a database."""
    try:
        from src.database.connection import get_db_session
        from src.database.models import User
        with get_db_session() as db:
            u = db.query(User).filter(User.id == user_id).first()
            if not u:
                return None
            return {"id": u.id, "is_admin": bool(u.is_admin),
                    "is_active": bool(u.is_active),
                    "token_version": int(u.token_version or 0)}
    except Exception as e:
        # Fails closed (no refresh; the token runs to its expiry), but a dead
        # DB here would otherwise be silent. Per request: rate-limited.
        now = time.monotonic()
        if now - _refresh_warned["at"] > 60:
            _refresh_warned["at"] = now
            logger.warning("[auth] token refresh skipped - account unreadable: %s", e)
        return None


_refresh_warned = {"at": float("-inf")}


def frontend_build_id(root=None) -> str:
    """A short hash of every file the browser loads (frontend/). Changes
    with any deployed frontend change, not with a restart. Blocking: once,
    at startup."""
    import hashlib
    from pathlib import Path

    from src.paths import frontend_root
    base = Path(root) if root else frontend_root()
    h = hashlib.sha1(usedforsecurity=False)
    for p in sorted(x for x in base.rglob("*") if x.is_file()):
        h.update(p.relative_to(base).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


def app_build_id(build: dict, frontend: str) -> str:
    """``1.0.0+abc1234.def456``: version, commit (``dev`` without one) and
    the frontend's hash. Changes with every deploy, as Sonarr's
    X-Application-Version does - so the notice also appears after a
    backend-only update - and with a frontend edit that has no commit
    yet (a development checkout)."""
    return f"{build.get('version') or '0'}+{build.get('short') or 'dev'}.{(frontend or '')[:6]}"


def index_html(text: str, build: str) -> str:
    """index.html carrying the build it was served with, as Sonarr's page
    carries window.Sonarr.version: a tab compares later answers with what it
    actually loaded, not with whichever answer came first."""
    if not build or "<head>" not in text:
        return text
    return text.replace("<head>", f'<head>\n<meta name="curatarr-build" content="{build}">', 1)


class FrontendBuildMiddleware:
    """Every /api answer says which build the server runs
    (``x-curatarr-build``, app_build_id). A tab left open across an update
    keeps running the old JS: it got new bell items whose buttons it did not
    know and showed them without any. api() and the task
    stream's reconnect compare it with the build the page was served with
    and show "Curatarr was updated" with Reload, as Sonarr does."""

    def __init__(self, app, build: str = ""):
        self.app = app
        self.build = (build or "").encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self.build or not scope.get("path", "").startswith("/api/"):
            await self.app(scope, receive, send)
            return

        async def send_with_build(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).append((b"x-curatarr-build", self.build))
            await send(message)

        await self.app(scope, receive, send_with_build)


class TokenRefreshMiddleware:
    """Silently reissue a JWT that is past 1/7th of its life.

    JWTs are stateless, so "sliding expiry" has to happen in band: when a
    request carries a valid token older than a day, the response gains an
    ``x-curatarr-refreshed-token`` header with a fresh 7-day token. The
    frontend's api() helper swaps it into localStorage; a client that
    ignores the header simply keeps its fixed 7-day expiry. Invalid or
    absent tokens pass through untouched — 401 handling stays where it is.
    """

    REFRESH_AFTER_S = 24 * 3600

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        fresh: bytes | None = None
        auth = next((v for k, v in scope.get("headers", [])
                     if k == b"authorization"), b"")
        if auth.startswith(b"Bearer "):
            import jwt
            try:
                from src.config import settings
                payload = jwt.decode(auth[7:].decode(),
                                     settings.effective_jwt_secret,
                                     algorithms=["HS256"])
                iat = int(payload.get("iat", 0))
                if iat and (time.time() - iat) > self.REFRESH_AFTER_S:
                    # Re-issue from the DB row, not the token's own claims:
                    # a deactivated or logged-out user must not be handed a
                    # fresh week by the very token that should have died.
                    # On the read pool: a sync User query here stalled the
                    # loop on every request a day-old token makes.
                    from src.database.runner import run_read
                    subject = await run_read(_load_refresh_subject, int(payload["sub"]))
                    if subject and subject["is_active"] \
                            and int(payload.get("ver", 0) or 0) == subject["token_version"]:
                        from src.routers.auth import _create_jwt
                        fresh = _create_jwt(subject["id"], subject["is_admin"],
                                            subject["token_version"]).encode()
            except (jwt.PyJWTError, ValueError, KeyError, TypeError):
                pass          # expired/garbage → the endpoint 401s as before
            except Exception as e:
                # No refresh this request (the token itself stays as valid as it was).
                logger.warning("[auth] rolling token refresh failed: %r", e)

        async def send_with_token(message):
            if fresh and message["type"] == "http.response.start":
                message.setdefault("headers", []).append(
                    (b"x-curatarr-refreshed-token", fresh))
            await send(message)

        await self.app(scope, receive, send_with_token)


class SecurityHeadersMiddleware:
    HEADERS = [
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),  # no iframes anywhere in the frontend
        (b"referrer-policy", b"same-origin"),
        # Scripts are the module tree only, so script-src is 'self'; styles
        # are the stylesheet only (the inline style
        # attributes became classes, computed values travel as data-style and
        # are applied from script - see ui.hydrateStyles), so style-src is
        # 'self' too: injected markup can neither run nor style. Everything
        # else is locked to the origin - the frontend loads no external
        # resource (posters go through /api/image/proxy, Plex login is a
        # window.open), so connect-src 'self' means a script injection that
        # survived DOMPurify still cannot phone the token home.
        (b"content-security-policy",
         b"default-src 'self'; script-src 'self'; "
         b"style-src 'self'; img-src 'self' data: blob:; "
         b"connect-src 'self'; font-src 'self' data:; object-src 'none'; "
         b"base-uri 'self'; form-action 'self'; frame-ancestors 'none'"),
        (b"permissions-policy",
         b"camera=(), microphone=(), geolocation=(), payment=(), usb=()"),
    ]

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                headers.extend(self.HEADERS)
            await send(message)

        await self.app(scope, receive, send_with_headers)


# Always admitted, whatever ALLOWED_HOSTS says: the owner on the machine
# itself (and the tray launcher's browser tab, http://localhost:<port>)
# can never be locked out by a typo in the list.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_host_warned = {"at": float("-inf")}


def parse_allowed_hosts(raw: str | None) -> list[str]:
    """``ALLOWED_HOSTS`` (comma-separated) -> lower-case names, blanks dropped."""
    return [h.strip().lower().rstrip(".") for h in (raw or "").split(",") if h.strip()]


def host_without_port(value: str) -> str:
    """``Host`` header -> lower-case name: ``[::1]:8000`` -> ``::1``,
    ``Curatarr.LAN:8000`` -> ``curatarr.lan``."""
    v = value.strip().lower()
    if v.startswith("["):
        v = v[1:v.find("]")] if "]" in v else ""
    elif v.count(":") == 1:
        v = v.split(":", 1)[0]
    return v.rstrip(".")


def host_allowed(host: str, allowed: list[str]) -> bool:
    if host in LOOPBACK_HOSTS:
        return True
    for pat in allowed:
        if pat == host or pat == "*":
            return True
        # "*.example.com" covers sub.example.com, not example.com itself.
        if pat.startswith("*.") and host.endswith(pat[1:]) and len(host) > len(pat) - 1:
            return True
    return False


class _BodyTooLarge(HTTPException):
    # An HTTPException, so a route's body parser passes it on as the 413
    # it is instead of turning it into "error parsing the body" (400).
    def __init__(self):
        super().__init__(status_code=413, detail="Request body too large")


class BodySizeLimitMiddleware:
    """Refuse a request body past ``max_bytes`` with 413, while it streams.

    FastAPI reads a route's body (JSON into memory, multipart into temp
    files) BEFORE it runs the route's dependencies, so auth answers 401
    only after the whole upload has been taken in. Without a cap an
    anonymous client's one large POST held its body several times over in
    memory. ``limits`` maps a path prefix to a larger cap (the import
    uploads); the Content-Length is checked up front, a chunked body as it
    arrives. Pure ASGI like the others.
    """

    def __init__(self, app, max_bytes: int, limits: dict | None = None):
        self.app = app
        self.max_bytes = max_bytes
        self.limits = sorted((limits or {}).items(), key=lambda kv: -len(kv[0]))

    def _cap(self, path: str) -> int:
        return next((n for p, n in self.limits if path.startswith(p)), self.max_bytes)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        cap = self._cap(scope.get("path", ""))
        raw = next((v for k, v in scope.get("headers", []) if k == b"content-length"), None)
        try:
            declared = int(raw) if raw is not None else None
        except ValueError:
            declared = None
        if declared is not None and declared > cap:
            await _send_413(send)
            return
        seen = 0
        started = False

        async def counted_receive():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > cap:
                    raise _BodyTooLarge()
            return message

        async def tracked_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, tracked_send)
        except _BodyTooLarge:
            if started:
                raise
            await _send_413(send)


async def _send_413(send) -> None:
    body = b"Request body too large"
    await send({"type": "http.response.start", "status": 413,
                "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                            (b"content-length", str(len(body)).encode()),
                            (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})


class HostAllowListMiddleware:
    """Opt-in ``ALLOWED_HOSTS`` check (DNS-rebinding defence).

    A rebound page reaches the server under the attacker's own name, so a
    request whose Host is not on the list is answered 400 before auth, the
    API or the static files see it. An empty list disables the check — the
    default, because any fixed list would lock out installs reached by IP,
    hostname or a reverse proxy's name. Pure ASGI like the others.
    """

    def __init__(self, app, allowed_hosts: str = ""):
        self.app = app
        self.allowed = parse_allowed_hosts(allowed_hosts)

    async def __call__(self, scope, receive, send):
        if not self.allowed or scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        raw = next((v for k, v in scope.get("headers", []) if k == b"host"), b"")
        host = host_without_port(raw.decode("latin-1"))
        if host_allowed(host, self.allowed):
            await self.app(scope, receive, send)
            return
        now = time.monotonic()
        if now - _host_warned["at"] > 60:      # a scanner must not flood the log
            _host_warned["at"] = now
            logger.warning("[host] refused %s %s - Host %r is not in ALLOWED_HOSTS",
                           scope.get("method", "WS"), scope.get("path", "?"), host[:100])
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b"Invalid host header"
        await send({"type": "http.response.start", "status": 400,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


_cf_warned = {"at": float("-inf")}


class CloudflareAccessMiddleware:
    """Opt-in Cloudflare Access check for the public names (``CF_ACCESS_HOSTS``).

    A request under such a name must carry a valid Access token
    (services/cf_access.py); one that reached the reverse proxy around
    Cloudflare carries none and is answered 403 before auth, the API or the
    static files see it. Every other Host - the LAN address, the PC's name,
    localhost - passes untouched, so the local route never depends on
    Cloudflare. A public name without team or audience configured fails
    closed. Pure ASGI like the others.
    """

    def __init__(self, app, hosts: str = "", team: str = "", aud: str = ""):
        from src.services.cf_access import parse_hosts
        self.app = app
        self.hosts = parse_hosts(hosts)
        self.team = (team or "").strip().lower().removeprefix("https://").rstrip("/")
        self.aud = (aud or "").strip()

    async def __call__(self, scope, receive, send):
        if not self.hosts or scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        from src.services import cf_access
        raw = next((v for k, v in scope.get("headers", []) if k == b"host"), b"")
        if not cf_access.host_matches(host_without_port(raw.decode("latin-1")), self.hosts):
            await self.app(scope, receive, send)
            return
        token = next((v for k, v in scope.get("headers", []) if k == cf_access.JWT_HEADER),
                     b"").decode("latin-1").strip()
        if not (self.team and self.aud):
            why = "CF_ACCESS_TEAM_DOMAIN / CF_ACCESS_AUD not set"
        elif not token:
            why = "no Access token (request did not come through Cloudflare Access)"
        else:
            keys = await cf_access.team_keys(self.team, cf_access.token_kid(token))
            why = cf_access.verify_token(token, keys, self.team, self.aud)
        if why is None:
            await self.app(scope, receive, send)
            return
        now = time.monotonic()
        if now - _cf_warned["at"] > 60:      # a scanner must not flood the log
            _cf_warned["at"] = now
            logger.warning("[cf-access] refused %s %s - %s",
                           scope.get("method", "WS"), scope.get("path", "?"), why)
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b"Cloudflare Access required"
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
