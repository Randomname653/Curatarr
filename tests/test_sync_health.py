"""The bell says when Plex/Jellyfin or an arr has failed for six hours.

When Plex stays unreachable for days, the log gets one
"[scheduler] Plex sync failed: All connection attempts failed" line
every 30 minutes, and nothing shows in the app. A failed sync counts as
"partial" for the custodian, so there was not even a failure streak.

    python tests/test_sync_health.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

app_db()

import src.services.app_state as app_state  # noqa: E402
import src.services.notifications as nf  # noqa: E402
import src.services.plex_sync as ps  # noqa: E402
import src.services.scheduler as sched  # noqa: E402
import src.services.sync_health as sh  # noqa: E402
import src.routers.library as lib  # noqa: E402
from src.services import media_server  # noqa: E402

run = asyncio.run
T0 = datetime(2026, 1, 10, 12, 0)
TOKEN = "s3cr3tT0ken"


def at(when, fn, *a):
    """Run fn with sync_health's clock at ``when``."""
    real = sh.datetime

    class _Clock(datetime):
        @classmethod
        def utcnow(cls):
            return when
    sh.datetime = _Clock
    try:
        return fn(*a)
    finally:
        sh.datetime = real


def reset():
    for s in sh.SERVICES:
        app_state.set_state(sh._key(s), "")


# ── scrubbing ────────────────────────────────────────────────────────────────
print("error texts")
s = sh.scrub(f"GET http://plex:32400/status/sessions?X-Plex-Token={TOKEN}&x=1 failed\n  boom")
check("a Plex token in a URL is blanked", TOKEN not in s and "X-Plex-Token=***" in s, s)
check("...and the text is one line", "\n" not in s)
check("apikey, api_key and token values are blanked",
      TOKEN not in sh.scrub(f"apikey={TOKEN} api_key: {TOKEN} token='{TOKEN}'"))
check("user:password@ in a URL is removed",
      TOKEN not in sh.scrub(f"http://admin:{TOKEN}@radarr:7878/api"))
check("at most 200 characters", len(sh.scrub("x" * 999)) == 200)

# ── the run of failures ──────────────────────────────────────────────────────
print("the run of failures")
reset()
at(T0, sh.failed, "media_server", "All connection attempts failed")
check("one failure is no notice", at(T0 + timedelta(hours=7), sh.down) == [])
at(T0 + timedelta(minutes=30), sh.failed, "media_server", "All connection attempts failed")
check("two failures under six hours are no notice (a Plex restart, an update)",
      at(T0 + timedelta(hours=5, minutes=59), sh.down) == [])
d = at(T0 + timedelta(hours=6), sh.down)
check("six hours after the first of two failures: down, since the first",
      len(d) == 1 and d[0]["service"] == "media_server" and d[0]["since"] == T0 and d[0]["n"] == 2)
for i in range(2, 500):
    at(T0 + timedelta(minutes=30 * i), sh.failed, "media_server", "All connection attempts failed")
d = at(T0 + timedelta(days=11), sh.down)
check("a long outage: still since the first failure, 500 attempts",
      d and d[0]["since"] == T0 and d[0]["n"] == 500)
sh.ok("media_server")
check("one success ends it", at(T0 + timedelta(days=11), sh.down) == [])
check("...and a healthy service writes nothing", app_state.get_state(sh._key("media_server")) in ("", None))
at(T0, sh.failed, "radarr", "radarr unreachable: ConnectError")
at(T0 + timedelta(hours=1), sh.failed, "radarr", "radarr unreachable: ConnectError")
check("services are counted apart", [x["service"] for x in at(T0 + timedelta(hours=7), sh.down)] == ["radarr"])
reset()

# ── the notice ───────────────────────────────────────────────────────────────
print("the notice")
real_kind = media_server.active_kind
media_server.active_kind = lambda: "plex"
at(T0, sh.failed, "media_server", f"ConnectError at /library?X-Plex-Token={TOKEN}")
at(T0 + timedelta(hours=1), sh.failed, "media_server", f"ConnectError at /library?X-Plex-Token={TOKEN}")
items = at(T0 + timedelta(days=2), lambda: sh.notice_items(lang="en"))
n = items[0] if items else {}
check("one danger item for the admin's bell", len(items) == 1 and n["severity"] == "danger"
      and n["kind"] == "sync_down")
check("it names Plex and says what stops arriving",
      n.get("title") == "Curatarr can't reach Plex" and "New plays, ratings and watch status" in n["text"])
check("it says since when and how many attempts", "(2 days, 2 attempts)" in n["text"], n.get("text"))
check("its last error carries no token", "ConnectError" in n["text"] and TOKEN not in n["text"])
check("Retry now runs the sync", n.get("action") == {"key": "run_job", "label": "Retry now",
                                                      "arg": "plex_sync"})
media_server.active_kind = lambda: "jellyfin"
check("on a Jellyfin install it names Jellyfin",
      at(T0 + timedelta(days=2), lambda: sh.notice_items(lang="en"))[0]["title"] == "Curatarr can't reach Jellyfin")
media_server.active_kind = real_kind

saved = list(nf.PROVIDERS)
nf.PROVIDERS[:] = [(nf._sync_down_items, True)]
real_items = sh.notice_items
sh.notice_items = lambda now=None: real_items(T0 + timedelta(days=2))
media_server.active_kind = lambda: "plex"
try:
    admin = nf.system_notifications(SimpleNamespace(is_admin=True))
    member = nf.system_notifications(SimpleNamespace(is_admin=False))
finally:
    nf.PROVIDERS[:] = saved
    sh.notice_items = real_items
    media_server.active_kind = real_kind
check("Settings > Health shows it to the admin and counts it on the Settings bubble",
      len(admin["items"]) == 1 and admin["items"][0]["place"] == "health" and admin["settings_action"] == 1)
check("...not on the bell badge (an outage is no question)", admin["needs_action"] == 0)
check("a member's bell stays empty", member["items"] == [])
reset()

# ── the media-server sync reports ────────────────────────────────────────────
print("the media-server sync")


async def _tech_ok(**kw):
    return {"skipped": True}


async def _noop(*a, **kw):
    return None


ps.sync_tech_profiles = _tech_ok
sched._recompute_and_cache_recs = _noop


def plex_returns(value):
    async def fake(**kw):
        if isinstance(value, Exception):
            raise value
        return value
    ps.sync_plex_history = fake


def runs():
    return int(sh._read("media_server").get("n") or 0)


plex_returns(OSError("All connection attempts failed"))
run(sched.job_plex_sync(chain_llm=False))
check("an unreachable Plex is a failed attempt", runs() == 1
      and sh._read("media_server")["error"] == "All connection attempts failed")
plex_returns({"error": "PLEX_URL / PLEX_TOKEN not configured"})
run(sched.job_plex_sync(chain_llm=False))
check("a setup gap (not configured) is not an attempt either way", runs() == 1)
plex_returns({"skipped": True, "busy": True, "reason": "A sync is already running"})
run(sched.job_plex_sync(chain_llm=False))
check("another sync running is not an attempt either way", runs() == 1)
plex_returns({"synced": 2})
run(sched.job_plex_sync(chain_llm=False))
check("a sync that gets through ends the run", sh._read("media_server") == {})

real_kind = media_server.active_kind
import src.services.media_server.jellyfin_history as jh  # noqa: E402
real_jh = jh.sync_history
media_server.active_kind = lambda: "jellyfin"
try:
    async def jf_down(**kw):
        return {"synced": 0, "merged": 0, "users": {1: {"error": "ConnectError"}, 2: {"error": "ConnectError"}}}
    jh.sync_history = jf_down
    run(sched.job_plex_sync(chain_llm=False))
    check("Jellyfin: every member failing is a failed attempt", runs() == 1
          and "ConnectError" in sh._read("media_server")["error"])

    async def jf_partly(**kw):
        return {"synced": 3, "merged": 0, "users": {1: {"error": "ConnectError"}, 2: {"report": {}}}}
    jh.sync_history = jf_partly
    run(sched.job_plex_sync(chain_llm=False))
    check("Jellyfin: one member through means the server answers", sh._read("media_server") == {})
finally:
    jh.sync_history = real_jh
    media_server.active_kind = real_kind

# ── the arr library fetch reports ────────────────────────────────────────────
print("the arr library fetch")


class _Client:
    def __init__(self, fail):
        self.fail = fail

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get_movies(self):
        if self.fail:
            raise ConnectionError("Connection refused")
        return [{"id": 1, "title": "Film A"}]

    async def list_tags(self):
        return []


real_client, real_persist = lib._make_client, lib._persist_lib_cache
lib._persist_lib_cache = lambda *a: None
try:
    lib._make_client = lambda *a: _Client(True)
    try:
        run(lib._live_arr_library("radarr", "http://radarr:7878", "k", None))
        raised = False
    except ConnectionError:
        raised = True
    check("a Radarr that refuses is a failed attempt, and the fetch still raises",
          raised and sh._read("radarr").get("n") == 1
          and "Connection refused" in sh._read("radarr")["error"])
    lib._make_client = lambda *a: _Client(False)
    run(lib._live_arr_library("radarr", "http://radarr:7878", "k", None))
    check("the next good read ends the run", sh._read("radarr") == {})
finally:
    lib._make_client, lib._persist_lib_cache = real_client, real_persist
    lib._LIB_CACHE.pop("radarr", None)

check.done()
