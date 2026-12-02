"""A used session never expires mid-click; an idle one dies in a week.

Live failure: JWTs carried a hard 24h ``exp`` and nothing ever renewed
them, so the owner was logged out exactly one day after each login — a
200 and a 401 six seconds apart on the same connection. The fix is a
7-day token plus in-band rolling refresh: any request carrying a valid
token older than a day gets a fresh one in the
``x-curatarr-refreshed-token`` response header. Clients that ignore the
header keep a fixed 7-day expiry; nothing about 401 handling changes.
"""
import _harness  # noqa: F401,I001 - first: temp stores


import asyncio
import datetime as dt
import pathlib

_ROOT = pathlib.Path(__file__).resolve().parents[1]

import jwt as jose_jwt  # PyJWT

from src.config import settings

# CI has no .env, so the secret is empty - and PyJWT (unlike jose) refuses
# to sign with an empty key. Give the suite its own throwaway secret.
if not settings.effective_jwt_secret:
    from pydantic import SecretStr
    settings.JWT_SECRET = SecretStr("test-only-secret-never-shipped-32-bytes-min-per-rfc7518")
import src.middleware as mw
from src.middleware import TokenRefreshMiddleware

# The rolling refresh re-issues from the LIVE account row (is_active, token
# version), not from the token's own claims. Stub the lookup: no database in
# CI, and the cases below flip the facts per test.
_SUBJECT = {"id": 1, "is_admin": True, "is_active": True, "token_version": 0}
mw._load_refresh_subject = lambda uid: dict(_SUBJECT, id=uid) if _SUBJECT else None
from src.routers.auth import _create_jwt


def _mint(age_seconds: int) -> str:
    now = dt.datetime.now(dt.timezone.utc)
    return jose_jwt.encode(
        {"sub": "1", "admin": True,
         "iat": now - dt.timedelta(seconds=age_seconds),
         "exp": now + dt.timedelta(days=5)},
        settings.effective_jwt_secret, algorithm="HS256")


def _run(token: str | None):
    """Drive the middleware with a minimal ASGI app; return response headers."""
    headers = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def send(message):
        if message["type"] == "http.response.start":
            headers.extend(message.get("headers", []))

    scope = {"type": "http", "method": "GET", "path": "/api/x",
             "headers": ([(b"authorization", b"Bearer " + token.encode())]
                         if token else [])}
    asyncio.run(TokenRefreshMiddleware(app)(scope, None, send))
    return dict(headers)


def test_tokens_now_live_seven_days():
    payload = jose_jwt.decode(_create_jwt(1, True),
                              settings.effective_jwt_secret, algorithms=["HS256"])
    lifetime = payload["exp"] - payload["iat"]
    assert lifetime == 7 * 24 * 3600, lifetime


def test_a_day_old_token_is_silently_refreshed():
    hdrs = _run(_mint(age_seconds=2 * 24 * 3600))
    fresh = hdrs.get(b"x-curatarr-refreshed-token")
    assert fresh, "old-but-valid token must earn a replacement"
    payload = jose_jwt.decode(fresh.decode(), settings.effective_jwt_secret,
                              algorithms=["HS256"])
    assert payload["sub"] == "1" and payload["admin"] is True
    assert payload["exp"] - payload["iat"] == 7 * 24 * 3600


def test_a_deactivated_or_revoked_user_earns_no_refresh():
    global _SUBJECT
    keep = dict(_SUBJECT)
    try:
        _SUBJECT.update(is_active=False)
        assert b"x-curatarr-refreshed-token" not in _run(_mint(age_seconds=2 * 24 * 3600)), \
            "a deactivated account must not be handed a fresh week"
        _SUBJECT.update(is_active=True, token_version=3)     # logged out since
        assert b"x-curatarr-refreshed-token" not in _run(_mint(age_seconds=2 * 24 * 3600)), \
            "a token from before a logout must not be renewed"
    finally:
        _SUBJECT.clear(); _SUBJECT.update(keep)


def test_tokens_carry_the_revocation_version():
    payload = jose_jwt.decode(_create_jwt(1, True, token_version=4),
                              settings.effective_jwt_secret, algorithms=["HS256"])
    assert payload["ver"] == 4
    legacy = jose_jwt.decode(_create_jwt(1, True),
                             settings.effective_jwt_secret, algorithms=["HS256"])
    assert legacy["ver"] == 0, "pre-existing sessions read as version 0 and stay valid"


def test_a_young_token_is_left_alone():
    hdrs = _run(_mint(age_seconds=3600))
    assert b"x-curatarr-refreshed-token" not in hdrs


def test_garbage_and_absent_tokens_pass_through_untouched():
    assert b"x-curatarr-refreshed-token" not in _run("not.a.jwt")
    assert b"x-curatarr-refreshed-token" not in _run(None)


def test_poster_bytes_are_cached_as_the_immutables_they_are():
    """TMDB/Deezer/TVDB poster URLs are content-addressed — the bytes behind
    a URL never change, so view switches must not re-request every image."""
    from src.routers import image_proxy as ip
    for host in ("image.tmdb.org", "artworks.thetvdb.com", "coverartarchive.org"):
        assert "max-age=31536000, immutable" in ip._headers_for(host)["Cache-Control"], host
    # Deezer's terms bar local copies: its pictures are kept nowhere, not even the browser
    assert ip._headers_for("api.deezer.com")["Cache-Control"] == "no-store"


def test_a_sign_in_in_another_tab_reloads_the_signed_out_tab():
    """On a phone the user sees the tab plex.tv sends back, not the one that
    polled the PIN to completion - it showed the login again (2026-10-22)."""
    js = (_ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    i = js.index("window.addEventListener('storage'")
    handler = js[i:js.index("});", i)]
    assert "ev.key === 'curatarr_token'" in handler and "ev.newValue" in handler
    assert "!state.token" in handler        # a refresh while signed in is ignored
    assert "location.reload()" in handler
