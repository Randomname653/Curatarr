"""The Wrap-Up after a restart: what was readied is still there, and a
period is computed once (services/wrapup_kept, wrapup_sound, wrapup_openings,
routers/wrapup).

The soundtrack plan, the media server's answer per song and the openings'
answers lived in memory only - a deploy dropped them and the story resolved
its music while it played. A restart is played here by clearing the memory:
the next ask finds the answer on disk and asks nobody. A page open and the
neighbours computed behind it join one computation of the same period. A
library without a song index looks for it once, not per song. An artist's
picture behind a slide is asked large.

A temp app database and cache, fake servers, invented titles only.

    python tests/test_wrapup_kept.py
"""
from _harness import ROOT, app_db, check  # noqa: I001 - first: temp stores

import asyncio
import re
import shutil
import subprocess
from types import SimpleNamespace

from _checks import with_users

connection = app_db()
with_users(connection.engine, 1)

from src.routers import wrapup as rw  # noqa: E402
from src.services import lyrics  # noqa: E402
from src.services import wrapup_kept as wk  # noqa: E402
from src.services import wrapup_openings as wo  # noqa: E402
from src.services import wrapup_sound as ws  # noqa: E402

run = asyncio.run

# ── the store itself ────────────────────────────────────────────────────────
run(wk.store("probe", ("plex", "track", "71"), {"path": "/a", "starts": [40.0, 120.0]}, 3600))
got = run(wk.load("probe", ("plex", "track", "71")))
check("a value comes back with its age", got is not None and got[0] < 60
      and got[1] == {"path": "/a", "starts": [40.0, 120.0]}, got)
check("...a key never kept is a miss", run(wk.load("probe", ("plex", "track", "72"))) is None)
run(wk.store("probe", "none", None, 3600))
check("...a kept None is an answer, not a miss", run(wk.load("probe", "none")) is not None)

# ── the soundtrack plan ─────────────────────────────────────────────────────
asked = []


async def _resolve(picks, adapter=None):
    asked.append(1)
    return {"hero": {"kind": "track", "key": "71", "start": 40.0, "label": "Tin Kettles"},
            "titles": {}, "trailers": {}, "openings": {}, "art": {}, "fanart": {}, "complete": True}

_real_resolve = ws.resolve
ws.resolve = _resolve
first = run(ws.plan_for(1, "music", "month:2026-11"))
ws._plans.clear()                                   # the restart
again = run(ws.plan_for(1, "music", "month:2026-11"))
check("a plan readied before a restart is there after it, and nothing is asked",
      len(asked) == 1 and again == first, (asked, again))
run(ws.plan_for(1, "music", "month:2026-11", fresh=True))
check("...the nightly pass still asks again", len(asked) == 2, asked)
ws.resolve = _real_resolve

# ── the media server's answer per song ──────────────────────────────────────
server = []


class _Adapter:
    kind = "plex"

    async def audio_theme(self, client, key):
        server.append(key)
        return {"path": f"/library/metadata/{key}/theme/1"}


one = run(ws._resolve_one(_Adapter(), None, "theme", "555"))
ws._resolved.clear()                                # the restart
two = run(ws._resolve_one(_Adapter(), None, "theme", "555"))
check("the server's answer for a theme outlives a restart", server == ["555"] and two == one == {
      "path": "/library/metadata/555/theme/1", "start": 0.0}, (server, two))

# ── the openings' answers ───────────────────────────────────────────────────
posted = []
THEMES = [{"type": "OP", "sequence": 1, "entries": [{"version": 1, "episodes": "1-12", "videos": {"nodes": [
    {"link": "https://v.animethemes.moe/StarfallArchive-OP1.webm", "resolution": 720, "nc": True}]}}]}]


async def _post(client, url, body, on_429=None, on_headers=None):
    posted.append(url)
    return {"data": {"filterAnimeByExternalSite": [{"themes": THEMES}]}}

wo._post = _post
op1 = run(wo.opening(4242))
wo._cache.clear()                                   # the restart
op2 = run(wo.opening(4242, episode=3))
check("an anime's opening is found once, a restart later too",
      len(posted) == 1 and op1 == op2 and (op2 or {}).get("link", "").endswith("StarfallArchive-OP1.webm"),
      (posted, op2))

# ── no song index ───────────────────────────────────────────────────────────
opened = []


def _no_index(*a, **kw):
    opened.append(1)
    raise FileNotFoundError("no index")

_real_connect = lyrics._connect
lyrics._connect = _no_index
ws._library.update(at=0.0, songs={})
for i in range(50):
    ws.song_key(f"Song {i}", "Quiet Engines")
check("a library without a song index looks for it once, not per song", opened == [1], len(opened))
lyrics._connect = _real_connect
ws._library.update(at=0.0, songs={})

# ── one computation per period ──────────────────────────────────────────────
built = []


async def _build(user, scope, period):
    built.append((scope, period))
    await asyncio.sleep(0.05)
    return {"scope": scope, "period": period}

_real_build = rw._build
rw._build = _build
who = SimpleNamespace(id=1, is_admin=True)


async def _together():
    return await asyncio.gather(rw._compute(who, "all", "year:2026"), rw._compute(who, "all", "year:2026"),
                                rw._compute(who, "music", "year:2026"))

a, b, c = run(_together())
check("a click and the neighbours behind the page join one computation of the year",
      sorted(built) == [("all", "year:2026"), ("music", "year:2026")] and a == b, built)


async def _gave_up():
    page = asyncio.ensure_future(rw._compute(who, "anime", "30d"))
    await asyncio.sleep(0.01)
    page.cancel()
    return await rw._compute(who, "anime", "30d")

built.clear()
out = run(_gave_up())
check("a page that gave up does not stop it: the next ask gets the same one",
      built == [("anime", "30d")] and out == {"scope": "anime", "period": "30d"} and not rw._computing, built)
rw._build = _real_build

# ── an artist's picture behind a slide ──────────────────────────────────────
node = shutil.which("node")
if node:
    js = (ROOT / "frontend/js/wrapup_story.js").read_text(encoding="utf-8")
    fn = re.search(r"^function _wide\(.*?^}\n", js, flags=re.M | re.S).group(0)
    script = fn + """
const dz = 'https://cdn-images.dzcdn.net/images/artist/abc123/250x250-000000-80-0-0.jpg';
console.log(JSON.stringify([_wide(dz, 2560), _wide(dz, 0),
  _wide('https://image.tmdb.org/t/p/w780/x.jpg', 2560), _wide('https://example.org/250x250-a.jpg', 2560)]));
"""
    r = subprocess.run([node, "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    check("an artist's Deezer picture is asked at 1000 px on a large screen, 500 on a phone; TMDB and "
          "other hosts as before",
          r.returncode == 0 and r.stdout.strip() == (
              '["https://cdn-images.dzcdn.net/images/artist/abc123/1000x1000-000000-80-0-0.jpg",'
              '"https://cdn-images.dzcdn.net/images/artist/abc123/500x500-000000-80-0-0.jpg",'
              '"https://image.tmdb.org/t/p/w1280/x.jpg","https://example.org/250x250-a.jpg"]'),
          (r.stdout[-400:], r.stderr[-300:]))

check.done()
