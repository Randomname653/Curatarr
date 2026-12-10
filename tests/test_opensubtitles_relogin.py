"""OpenSubtitles: an ended session signs in again, new credentials lift the pause.

A 401 on a search with a session kept from an earlier call paused the whole
day, although only the session had ended (a password changed on the site
ends it early). Saving new credentials in Settings did not lift that pause
either. These checks drive ``fetch_opensubtitles`` against a mock service.

    python tests/test_opensubtitles_relogin.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

app_db()

import httpx

import src.services.subtitle_signals as ss
from src.services import key_health

calls = []


def _fetch(handler, imdb="tt0000001"):
    orig_conf, orig_client = ss._os_conf, httpx.AsyncClient
    orig_refused, orig_accepted = key_health.refused, key_health.accepted
    ss._os_conf = lambda: ("app-key", "user", "pw", 0)

    async def _noop(*a, **k):
        return None

    key_health.refused = key_health.accepted = _noop

    class _Mocked(orig_client):
        def __init__(self, *a, **k):
            k["transport"] = httpx.MockTransport(handler)
            super().__init__(*a, **k)

    httpx.AsyncClient = _Mocked
    try:
        return asyncio.run(ss.fetch_opensubtitles(imdb))
    finally:
        ss._os_conf, httpx.AsyncClient = orig_conf, orig_client
        key_health.refused, key_health.accepted = orig_refused, orig_accepted


def _service(search_codes):
    """Login hands out tok-1, tok-2, ...; each search answers the next code."""
    codes = list(search_codes)
    logins = {"n": 0}

    def handler(req):
        path = req.url.path
        calls.append((path, req.headers.get("authorization")))
        if path.endswith("/login"):
            logins["n"] += 1
            return httpx.Response(200, json={"token": f"tok-{logins['n']}",
                                             "base_url": "api.opensubtitles.com"})
        if path.endswith("/subtitles"):
            code = codes.pop(0) if codes else 200
            return httpx.Response(code, json={"data": []})
        return httpx.Response(404)
    return handler, logins


def _fresh():
    ss.reset_opensubtitles()
    calls.clear()


# -- a kept session that ended: one fresh login, no pause ----------------------
_fresh()
ss._os_token.update(jwt="old-token", at=__import__("time").time(), base=None)
handler, logins = _service([401, 200])
out = _fetch(handler)
check("a kept session's 401 signs in again and finishes the title", out == "")
check("exactly one fresh login", logins["n"] == 1)
check("the retry carries the new token",
      [a for p, a in calls if p.endswith("/subtitles")] == ["Bearer old-token", "Bearer tok-1"])
check("no day pause after a successful retry", ss._os_blocked_today() is False)

# -- a fresh session refused: the day pauses, no loop --------------------------
_fresh()
handler, logins = _service([401, 401])
out = _fetch(handler)
check("a fresh session's 401 is transient", out is None)
check("no second login for a fresh session", logins["n"] == 1)
check("a fresh session's 401 pauses the day", ss._os_blocked_today() is True)

# -- the retry happens once, not in a loop -------------------------------------
_fresh()
ss._os_token.update(jwt="old-token", at=__import__("time").time(), base=None)
handler, logins = _service([401, 401, 401])
out = _fetch(handler)
check("two 401s in a row stop after one retry",
      out is None and len([p for p, _ in calls if p.endswith("/subtitles")]) == 2)
check("and then the day pauses", ss._os_blocked_today() is True)

# -- new credentials lift the pause --------------------------------------------
ss._os_token["refused"] = ("user", "old-pw")
ss._os_pause["until"] = 1e12
ss.reset_opensubtitles()
check("reset lifts the day pause", ss._os_blocked_today() is False)
check("reset forgets refused credentials and the session",
      ss._os_token["refused"] is None and ss._os_token["jwt"] is None)
check("reset ends a Retry-After pause", ss._os_pause["until"] == 0.0)

src = open("src/routers/setup.py", encoding="utf-8").read()
check("Settings → Integrations calls the reset when an OpenSubtitles field changes",
      'k.startswith("opensubtitles_")' in src and "reset_opensubtitles" in src)

check.done()
