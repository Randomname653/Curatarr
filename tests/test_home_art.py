"""The home page's Tonight card on the title's backdrop, whatever keys the
install has: the arr's fanart, else the media server's own picture behind a
signed link, else nothing (the card keeps its colours).

    python tests/test_home_art.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import time

conn = app_db()

import httpx  # noqa: E402

import src.services.server_art as sa  # noqa: E402
from src.services.media_server.plex_adapter import PlexAdapter  # noqa: E402
from src.services.media_server.jellyfin_adapter import JellyfinAdapter  # noqa: E402
from src.config import settings  # noqa: E402

run = asyncio.run
settings.JWT_SECRET = settings.JWT_SECRET or "test-only-secret-" + "x" * 32

# ── signed links ───────────────────────────────────────────────────────────
print("signed links")
now = time.time()
url = sa.link(7, "art", "4242", now=now)
q = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))
check("a link names the member, the picture and its end", url.startswith("/api/home/art/art/4242?u=7&exp="))
check("...and verifies", sa.verify(7, "art", "4242", int(q["exp"]), q["sig"], now=now))
check("another member's link does not", not sa.verify(8, "art", "4242", int(q["exp"]), q["sig"], now=now))
check("another picture does not", not sa.verify(7, "thumb", "4242", int(q["exp"]), q["sig"], now=now)
      and not sa.verify(7, "art", "4243", int(q["exp"]), q["sig"], now=now))
check("an expired link does not", not sa.verify(7, "art", "4242", int(q["exp"]), q["sig"], now=now + sa.LINK_TTL_S + 1))
check("a kind outside art/thumb does not", not sa.verify(7, "track", "4242", int(q["exp"]), q["sig"], now=now))

# ── the chain: arr fanart, else the server's own ───────────────────────────
print("the picture chain")
items = [{"title": "Starfall Returns", "category": "movie", "key": "11"},
         {"title": "Night Ward", "category": "show", "key": "12"},
         {"title": "No Key Show", "category": "show"},
         {"title": "Mira Vale", "category": "music", "key": "13"}]
index = {("radarr", "starfall returns"): {"bg": "https://image.tmdb.org/t/p/w1280/bg.jpg",
                                          "logo": "https://image.tmdb.org/t/p/w500/logo.png"}}
sa.pictures(7, items, index=index)
check("the arr's fanart comes first (no key, nothing asked outside)",
      items[0]["art"]["bg"].startswith("https://image.tmdb.org/") and "logo" in items[0]["art"])
check("...the poster from the media server either way", items[0]["art"]["poster"].startswith("/api/home/art/thumb/11?"))
check("no arr picture: the media server's own background, signed",
      items[1]["art"]["bg"].startswith("/api/home/art/art/12?u=7&"))
check("no arr picture and no server key: no picture (the card keeps its colours)", "art" not in items[2])
check("music has no backdrop here", "art" not in items[3])

# ── the adapters only build requests for their own item keys ───────────────
print("adapters")
plex = PlexAdapter.__new__(PlexAdapter)
plex._base, plex._token = "http://plex:32400", "tok"
got = plex.image_request("art", "4242")
check("Plex: the server resizes its own art, the token in a header",
      got and "/photo/:/transcode?width=1280" in got[0] and "%2Flibrary%2Fmetadata%2F4242%2Fart" in got[0]
      and got[1]["X-Plex-Token"] == "tok" and "tok" not in got[0])
check("Plex: nothing for a key that is not a plain number",
      plex.image_request("art", "../x") is None and plex.image_request("art", "12/../13") is None
      and plex.image_request("poster", "12") is None)
jf = JellyfinAdapter.__new__(JellyfinAdapter)
jf._base = "http://jf:8096"
jf._headers = lambda: {"Authorization": 'MediaBrowser Token="t"'}
got = jf.image_request("thumb", "a" * 32)
check("Jellyfin: the primary image by item id, the token in a header",
      got and got[0] == f"http://jf:8096/Items/{'a' * 32}/Images/Primary?maxWidth=342&quality=85"
      and "Authorization" in got[1])
check("Jellyfin: nothing for anything but an item id", jf.image_request("art", "abc") is None)

# ── fetching: images only ──────────────────────────────────────────────────
print("fetching")


class _Adapter:
    def __init__(self, resp):
        self.resp = resp

    def image_request(self, kind, key):
        return ("http://server/img", {"X-Token": "t"}) if key == "1" else None

    def _client(self):
        resp = self.resp

        class C:
            async def get(self, url, headers=None, follow_redirects=True):
                assert follow_redirects is False
                return resp

            async def aclose(self):
                pass
        return C()


def resp(status=200, ctype="image/jpeg", body=b"\xff\xd8jpeg"):
    return httpx.Response(status, headers={"content-type": ctype}, content=body)


check("a JPEG is served", run(sa.fetch("art", "1", adapter=_Adapter(resp()))) == ("image/jpeg", b"\xff\xd8jpeg"))
check("HTML is not", run(sa.fetch("art", "1", adapter=_Adapter(resp(ctype="text/html")))) is None)
check("SVG is not", run(sa.fetch("art", "1", adapter=_Adapter(resp(ctype="image/svg+xml")))) is None)
check("a redirect is not followed", run(sa.fetch("art", "1", adapter=_Adapter(resp(status=302)))) is None)
check("an oversized picture is not", run(sa.fetch("art", "1", adapter=_Adapter(
    resp(body=b"x" * (sa.MAX_BYTES + 1))))) is None)
check("a key the adapter does not build for is not asked", run(sa.fetch("art", "2", adapter=_Adapter(resp()))) is None)

# ── the route ──────────────────────────────────────────────────────────────
print("the route")
from fastapi.testclient import TestClient  # noqa: E402
import src.main as m  # noqa: E402
import src.routers.wrapup as wr  # noqa: E402
from src.database.models import User  # noqa: E402

with conn.get_db_session() as db:
    if not db.get(User, 7):
        db.add(User(id=7, plex_user_id="7", plex_username="member", is_admin=False, is_active=True))
        db.commit()


async def fake_fetch(kind, key, adapter=None):
    return ("image/jpeg", b"\xff\xd8x") if key == "4242" else None

real_fetch = sa.fetch
sa.fetch = fake_fetch
try:
    c = TestClient(m.app)
    good = c.get(sa.link(7, "art", "4242"))
    check("a signed link serves the picture, private and sandboxed, with no sign-in header",
          good.status_code == 200 and good.headers["content-type"] == "image/jpeg"
          and good.headers["cache-control"].startswith("private")
          and good.headers.get("content-security-policy", "").startswith("sandbox"))
    bad = c.get(sa.link(7, "art", "4242").replace("sig=", "sig=x"))
    check("a forged signature is a 404", bad.status_code == 404)
    gone = c.get(sa.link(7, "art", "9999"))
    check("no picture on the server is a 404", gone.status_code == 404)
    with conn.get_db_session() as db:
        db.get(User, 7).is_active = False
        db.commit()
    check("a member switched off gets nothing", c.get(sa.link(7, "art", "4242")).status_code == 404)
finally:
    sa.fetch = real_fetch
_ = wr

check.done()
