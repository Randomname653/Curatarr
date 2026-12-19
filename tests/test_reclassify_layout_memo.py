"""The sidebar's Reclassify gate keeps Sonarr's layout for a while.

The gate is asked on every admin page load and needs Sonarr's whole series
list. Its answer changes only when Sonarr's roots or profiles do, or when
the saved anime choice changes. So the layout is kept for LAYOUT_TTL_S,
keyed by Sonarr and the saved choice: a second ask inside the window does
not go to Sonarr, a changed choice or another Sonarr does, a failed read
is never kept, a scan refreshes the kept layout and an apply drops it.

    python tests/test_reclassify_layout_memo.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

import src.services.library_sorting as ls  # noqa: E402
from src.config import settings  # noqa: E402

app_db()

ANY = {"id": 1, "name": "Any"}
ANIME_QP = {"id": 2, "name": "Anime"}
state = {"calls": 0, "down": False, "qps": [ANY, ANIME_QP]}
saved = {"value": {}}


async def fake_fetch(client, sonarr, key):
    state["calls"] += 1
    if state["down"]:
        raise ConnectionError("down")
    return [], [{"path": "/tv"}], list(state["qps"])


ls._fetch_sonarr = fake_fetch
ls.saved_anime_defaults = lambda: dict(saved["value"])
ls._anime_library_mapped = lambda: False
settings.SONARR_URL = "http://sonarr.invalid:8989"
settings.SONARR_API_KEY = "test-key"


def ask():
    return asyncio.run(ls.reclassify_layout())


def reset():
    ls.forget_layout()
    state.update(calls=0, down=False, qps=[ANY, ANIME_QP])
    saved["value"] = {}


reset()
first, second = ask(), ask()
check("a second ask inside the window does not go to Sonarr", state["calls"] == 1, state)
check("and gives the same answer", first == second and first["applicable"] is True, (first, second))

reset()
ask()
real = ls.time.monotonic
ls.time.monotonic = lambda: real() + ls.LAYOUT_TTL_S + 1
try:
    ask()
finally:
    ls.time.monotonic = real
check("past the window Sonarr is asked again", state["calls"] == 2, state)

reset()
ask()
saved["value"] = {"anime_quality_profile_id": 2}
ask()
check("a changed anime choice asks Sonarr again", state["calls"] == 2, state)

reset()
ask()
old = settings.SONARR_API_KEY
settings.SONARR_API_KEY = "other-key"
try:
    ask()
finally:
    settings.SONARR_API_KEY = old
check("another Sonarr (url or key) asks again", state["calls"] == 2, state)

reset()
state["down"] = True
down = ask()
state["down"] = False
up = ask()
check("a failed read is not kept", down["applicable"] is None and up["applicable"] is True
      and state["calls"] == 2, (down, up, state))

reset()
ask()
state["qps"] = [ANY]   # the anime profile is gone in Sonarr
scan = asyncio.run(ls.scan_misclassified())
after = ask()
check("a scan refreshes the kept layout", scan["applicable"] is False
      and after["applicable"] is False and state["calls"] == 2, (scan, after, state))

reset()
ask()
asyncio.run(ls.apply_reclassify([]))
ask()
check("an apply drops the kept layout", state["calls"] == 2, state)

reset()
a = ask()
a["applicable"] = "changed by a caller"
b = ask()
check("a caller changing its answer does not change the kept one", b["applicable"] is True, b)

check.done()
