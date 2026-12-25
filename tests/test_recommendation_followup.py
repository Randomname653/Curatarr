"""Tests for the recommendation_followup proactive trigger (Block 4).

Detector peek semantics, asked-subject suppression, runner ordering and the
disabled-toggle path.

    python tests/test_recommendation_followup.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import json
from datetime import datetime


import src.services.proactive_messages as pm  # noqa: E402

import src.services.watch_followup as wf  # noqa: E402
from _checks import real_state  # noqa: E402

now = datetime(2026, 8, 11, 12, 0, 0)
_state = real_state()                       # the real app_state table, not a dict
_state["rec_watch_hits:user_id=1"] = json.dumps(
    [{"rec_id": 7, "title": "Artist A", "category": "music", "watched_at": "2026-08-10T20:00:00"}])

# ── detector (which play it picks: test_watch_followup.py) ────────────────────

hit = wf.detect_recommendation(1, {}, now)
check("payload carries trigger_type + category",
      hit["trigger_type"] == "recommendation_followup" and hit["category"] == "music" and hit["rec_id"] == 7)
check("peek semantics: a second call returns the same hit (never consumes)",
      wf.detect_recommendation(1, {}, now) == hit)
asked = {"titles": {pm.normalize_title("Artist A")}, "series": {}}
check("an asked title is not asked about again", wf.detect_recommendation(1, asked, now) is None)
check("empty queue -> None (user 2 has no hits)", wf.detect_recommendation(2, {}, now) is None)
_state["rec_watch_hits:user_id=3"] = "{not json"
check("corrupt queue state -> None, no raise", wf.detect_recommendation(3, {}, now) is None)

# ── runner ordering + toggle (all other types marked recently_fired, so no
#    other detector body ever runs -> no DB access) ──────────────────────────

ALL_TYPES = {t["type"] for t in pm.TRIGGER_TYPES}
others = ALL_TYPES - {"recommendation_followup"}

res = pm._run_all_triggers([], now, 1, recently_fired=others,
                           disabled=set(), asked_subjects={})
check("runner returns the followup FIRST (before any other detector)",
      res and res["trigger_type"] == "recommendation_followup")

res = pm._run_all_triggers([], now, 1, recently_fired=others,
                           disabled={"recommendation_followup"},
                           asked_subjects={})
check("settings toggle (disabled) suppresses it", res is None)

res = pm._run_all_triggers([], now, 1,
                           recently_fired=others | {"recommendation_followup"},
                           disabled=set(), asked_subjects={})
check("1-day type cooldown (recently_fired) suppresses it", res is None)

check("TRIGGER_TYPES lists recommendation_followup first (settings UI)",
      pm.TRIGGER_TYPES[0]["type"] == "recommendation_followup")

check.done()
