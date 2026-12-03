"""Last.fm's "Pro Required" (error 33) pauses Last.fm and says so in the bell.

Seen live on 2026-12-03: every call answered error 33, which was read as an
outage, so every music profile stayed due and the music lane gave up. Now a
key Last.fm will not serve (33, or a refused key) is held back for a day:
settings.lastfm_key reads "" so the "no key, skip" paths cover it, the bell
names the cause, and a new key lifts the pause at once. Keys are invented.

    python tests/test_lastfm_plan_pause.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import httpx

app_db()

import src.config as cfg  # noqa: E402
from src.config import settings  # noqa: E402
from src.services import key_health  # noqa: E402
from src.services import lastfm_budget as lb  # noqa: E402


def reset(key="lf-test-key-one"):
    cfg._PAUSED.clear()
    key_health._mem.clear()
    key_health._store({})
    lb._said.clear()
    settings.DISABLED_SERVICES = ""
    settings.LASTFM_API_KEY = key


def answer(code, message="", status=200):
    return httpx.Response(status, json={"error": code, "message": message})


def raises_config(resp) -> bool:
    try:
        lb.read(resp)
    except lb.LastfmConfigError:
        return True
    return False


def titles():
    return [n["title"] for n in key_health.notice_items()]


# ── error 33 ────────────────────────────────────────────────────────────────
print("Pro Required")
reset()
check("the key is read while nothing is paused", settings.lastfm_key == "lf-test-key-one")
check("error 33 is a configuration verdict, not an outage",
      raises_config(answer(33, "Pro Required - an active Pro subscription is needed", 403)))
check("... Last.fm sits out: the key reads empty", settings.lastfm_key == "")
check("... the bell names the paid plan", titles() == ["Last.fm needs a paid plan for this key"], titles())
note = key_health.notice_items()[0]["text"]
check("... and says what to do", "Settings > Integrations" in note and "Where your data goes" in note)

settings.LASTFM_API_KEY = "lf-test-key-two"
check("a new key lifts the pause at once", settings.lastfm_key == "lf-test-key-two")
check("... and the old notice leaves the bell", titles() == [])

settings.LASTFM_API_KEY = "lf-test-key-one"
until, value = cfg._PAUSED["lastfm"]
cfg._PAUSED["lastfm"] = (until - lb.PAUSE_S - 1, value)
check("after a day the key is read again (one call asks)", settings.lastfm_key == "lf-test-key-one")

reset()
settings.DISABLED_SERVICES = "lastfm"
check("switched off, nothing to pause", raises_config(answer(33, "Pro Required")) and cfg._PAUSED == {})
check("... and no notice for a service that is off", titles() == [])

# ── a refused key pauses too, with the old notice ───────────────────────────
print("refused key")
reset()
check("error 10 (invalid key) is a configuration verdict", raises_config(answer(10, "Invalid API key")))
check("... pauses Last.fm as well", settings.lastfm_key == "")
check("... with the refused-key notice", titles() == ["Last.fm refuses Curatarr's key"], titles())

# ── what does not pause ─────────────────────────────────────────────────────
print("no pause")
reset()
try:
    lb.read(answer(29, "Rate Limit Exceeded"))
    throttled = False
except lb.LastfmConfigError:
    throttled = False
except lb.LastfmTransient:
    throttled = True
check("a throttle stays transient", throttled)
check("... and does not pause", settings.lastfm_key == "lf-test-key-one")
check("'not found' is a miss, no pause", lb.read(answer(6, "not found", 404)) is None
      and settings.lastfm_key == "lf-test-key-one")
check("other services are untouched by Last.fm's pause",
      not cfg._paused("tmdb", "") and "lastfm" not in cfg._PAUSED)

check.done()
