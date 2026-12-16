"""The music pipeline feeds its custodian Activity card phase by phase:
matching, artist ids, MBIDs, MusicBrainz genres, Last.fm, done — each step
out of 5, sent before its phase starts, so the slow MBID phase never sits
at 0%. The pipeline runs for real; its phases are faked.

    python tests/test_music_pipeline_progress.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import src.services.artist_ids as ai
import src.services.music_matcher as mm
import src.services.music_rematch as mr
from src.services.i18n import spec
from src.services.task_monitor import task_monitor

CARD = object()
timeline: list = []
calls: dict = {}
SCENARIO: dict = {}


def _update(task, message=None, **kw):
    if SCENARIO.get("update_raises"):
        raise RuntimeError("card gone")
    timeline.append(("update", task, message, kw))


def _phase(name, result_key):
    async def run(user_id, **kw):
        timeline.append(("phase", name))
        calls[name] = kw
        r = SCENARIO.get(result_key)
        if isinstance(r, Exception):
            raise r
        return r
    return run


def _arrivals(user_id):
    timeline.append(("phase", "arrivals"))
    return {"arrivals": 0}


task_monitor.update = _update
mm.match_spotify_to_plex = _phase("match", "match")
mr.rematch_arrivals = _arrivals
ai.repair = _phase("ids", "ids")
mm.resolve_artist_mbids = _phase("mbids", "mbids")
mm.fill_genres_from_musicbrainz = _phase("mb_genres", "mb_genres")
mm.enrich_music_genres_lastfm = _phase("lastfm", "lastfm")

DEFAULTS = {"match": {"matched": 3}, "ids": {"repaired": 0},
            "mbids": {"resolved": 7}, "mb_genres": {"filled": 2},
            "lastfm": {"tracks_queried": 11}}


def _run(*args, **kwargs):
    timeline.clear()
    calls.clear()
    SCENARIO.clear()
    SCENARIO.update(DEFAULTS)
    SCENARIO.update(kwargs.pop("scenario", {}))
    result = asyncio.run(mm.run_music_pipeline(1, *args, **kwargs))
    return result, list(timeline)


def _ups(tl):
    return [e for e in tl if e[0] == "update"]


# ── a default custodian run ──────────────────────────────────────────────────
res, tl = _run(task=CARD)
ups = _ups(tl)

check("every update goes to the run's own card", ups and all(e[1] is CARD for e in ups))
check("six steps, each out of 5 phases",
      [e[3] for e in ups] == [{"processed": p, "total": 5} for p in (0, 1, 1, 2, 3, 5)])
check("the messages name each phase (default batch 300, MBIDs resolved, tracks queried)",
      [e[2] for e in ups] == [
          spec("task.mm.matching"), spec("task.mm.ids"),
          spec("task.mm.mbids", batch=300), spec("task.mm.mb_genres", n=7),
          spec("task.mm.lastfm"), spec("task.mm.done", n=11)])
order = [e[2]["i18n"] if e[0] == "update" else e[1] for e in tl]
check("each step is sent before its phase starts, done after the last one",
      order == ["task.mm.matching", "match", "arrivals", "task.mm.ids", "ids",
                "task.mm.mbids", "mbids", "task.mm.mb_genres", "mb_genres",
                "task.mm.lastfm", "lastfm", "task.mm.done"], order)
check("the default batch reaches the phases (MusicBrainz genres capped at 100)",
      calls["mbids"] == {"batch": 300} and calls["lastfm"] == {"batch": 300}
      and calls["mb_genres"] == {"batch": 100})
check("the result carries every phase",
      set(res) == {"phase1_plex_match", "phase1b_arrivals", "phase1_3_artist_ids",
                   "phase1_4_mbid", "phase2_lastfm_genres", "phase2_5_mb_genres"}
      and res["phase1_4_mbid"] == {"resolved": 7})

# ── a custodian batch is named on the MBID step ──────────────────────────────
_, tl = _run(batch=50, task=CARD)
check("a given batch shows on the MBID step and reaches the phases",
      _ups(tl)[2][2] == spec("task.mm.mbids", batch=50)
      and calls["mbids"] == {"batch": 50} and calls["mb_genres"] == {"batch": 50})

# ── no card (the manual router run cards the phases itself) ──────────────────
res, tl = _run()
check("without a card nothing is reported and every phase still runs",
      _ups(tl) == [] and [e[1] for e in tl]
      == ["match", "arrivals", "ids", "mbids", "mb_genres", "lastfm"]
      and res["phase2_lastfm_genres"] == {"tracks_queried": 11})

# ── empty or failing phases still move the card ──────────────────────────────
_, tl = _run(task=CARD, scenario={"mbids": None, "lastfm": {},
                                  "ids": RuntimeError("x"), "mb_genres": RuntimeError("y")})
ups = _ups(tl)
check("no MBID result counts 0 resolved, no Last.fm result 0 tracks, failed phases "
      "keep every step",
      [e[3]["processed"] for e in ups] == [0, 1, 1, 2, 3, 5]
      and ups[3][2] == spec("task.mm.mb_genres", n=0)
      and ups[-1][2] == spec("task.mm.done", n=0))

# ── a failing card never stops the work ──────────────────────────────────────
res, tl = _run(task=CARD, scenario={"update_raises": True})
check("a progress update that raises does not stop a phase",
      [e[1] for e in tl] == ["match", "arrivals", "ids", "mbids", "mb_genres", "lastfm"]
      and res["phase2_lastfm_genres"] == {"tracks_queried": 11})

check.done()
