"""The deletion verdict reserve.

A verdict is stored under a hash of everything that decides it - bake,
weights, the judging host's profile and window, the system prompt with its
principles, the evidence - and reused while that hash holds: temperature 0
and a fixed seed give the same answer, so paying the GPU again bought
nothing. Reused verdicts do not spend the run's cap, so a run reaches
further down the ranking; on a split install (server + GPU node) runs are
deeper on top, building a reserve that lasts while the node is off.

A throwaway cache file; no model.

    python tests/test_verdict_cache.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import dataclasses
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

import httpx  # noqa: E402

from src.config import settings  # noqa: E402

_tmp = tempfile.mkdtemp()
settings.ENRICHMENT_CACHE = str(Path(_tmp) / "enrichment.db")   # never the real cache

from src.services import verdict_cache as vc  # noqa: E402
from src.services.ollama_hosts import OllamaHost  # noqa: E402


PC = OllamaHost(url="http://pc:11434", profile="large", num_ctx=16384, gpu={"num_gpu": 99})
FACTS = "TITLE: Some Film (2001) — movie, Drama\nOWNER: never watched.\n"
k = vc.key(FACTS, "", "curatarr-pitcher", "abc123", PC)

# ── what the identity covers ────────────────────────────────────────────────
check("the same inputs give the same identity", k == vc.key(FACTS, "", "curatarr-pitcher", "abc123", PC))
check("a changed fact (a play, a rating, a household watch) is a new verdict",
      k != vc.key(FACTS.replace("never watched", "watched once"), "", "curatarr-pitcher", "abc123", PC))
check("a new principle is a new verdict",
      k != vc.key(FACTS, "PRINCIPLE: keep cult classics", "curatarr-pitcher", "abc123", PC))
check("other weights (an update under the same name) are a new verdict",
      k != vc.key(FACTS, "", "curatarr-pitcher", "def456", PC))
check("another bake is a new verdict", k != vc.key(FACTS, "", "curatarr-curator", "abc123", PC))
check("another host profile or window is a new verdict (small model, compact constitution)",
      k != vc.key(FACTS, "", "curatarr-pitcher", "abc123", dataclasses.replace(PC, profile="small"))
      and k != vc.key(FACTS, "", "curatarr-pitcher", "abc123", dataclasses.replace(PC, num_ctx=8192)))

# Counters that move with the calendar enter the key in steps.
def _k(facts):
    return vc.key(facts, "", "curatarr-pitcher", "abc123", PC)
PAUSE = "Pattern: S1E1-E4 in order, paused at S1E4, last played {d} days ago"
check("a paused series a day later keeps it", _k(PAUSE.format(d=15)) == _k(PAUSE.format(d=16)))
check("...a month later does not", _k(PAUSE.format(d=15)) != _k(PAUSE.format(d=45)))
IDLE = "stopped after S1E2 ({m} months without activity)"
check("a stopped series a month later keeps it", _k(IDLE.format(m=7)) == _k(IDLE.format(m=8)))
check("...a year later does not", _k(IDLE.format(m=7)) != _k(IDLE.format(m=19)))
CUR = "CURRENTLY WATCHING — at S2E3 so far, last episode played {w}. Availability: 10 aired"
check("currently watching keeps it from day to day", _k(CUR.format(w="today")) == _k(CUR.format(w="3 days ago")))
check("...a new episode played does not",
      _k(CUR.format(w="today")) != _k(CUR.format(w="today").replace("S2E3", "S2E4")))
check("the judge still reads the exact numbers: only the key is coarse",
      vc._stable(IDLE.format(m=7)) == "stopped after S1E2 (6-11 months without activity)")

# ── store and reuse ─────────────────────────────────────────────────────────
check("nothing stored yet", vc.get_verdict(k) is None)
keep = {"verdict": "KEEP_WITH_FLAG", "protecting_pillar": "EGO", "pillar_0_ego": "fits"}
check("a real verdict is stored", vc.put_verdict(k, keep))
got = vc.get_verdict(k)
check("...and comes back marked as reused", got and got["verdict"] == "KEEP_WITH_FLAG" and got["_cached"])
check("an outage is never stored",
      not vc.put_verdict("other", {"verdict": "EVALUATE", "_error": "x", "_error_kind": "infra_offline"})
      and vc.get_verdict("other") is None)
check("an empty answer is never stored", not vc.put_verdict("other", {}) and not vc.put_verdict("other", None))
vc.put_verdict(k, got)
check("re-storing a reused verdict does not store the marker", "_cached" not in vc._get(f"verdict:{k}"))

vc.put_pitch(k, "lang:de|", "Ein bissiger Satz.")
check("a pitch comes back for the same language and guard", vc.get_pitch(k, "lang:de|") == "Ein bissiger Satz.")
check("...not for another language or a floored CUT",
      vc.get_pitch(k, "lang:en|") is None and vc.get_pitch(k, "lang:de|household_floor") is None)
vc.put_pitch(k, "lang:fr|", "  ")
check("an empty pitch is never stored", vc.get_pitch(k, "lang:fr|") is None)

# ── the bake's digest ───────────────────────────────────────────────────────
import src.services.pc_guard as pg  # noqa: E402
_real = pg.ollama_client


def _tags(request):
    return httpx.Response(200, json={"models": [
        {"name": "curatarr-pitcher:latest", "digest": "22130167c4c2deadbeef"},
        {"name": "gemma4:31b", "digest": "34095ebb7f49"}]})


pg.ollama_client = lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(_tags))
try:
    check("the digest of the bake is read from /api/tags (short)",
          asyncio.run(vc.bake_digest("http://pc:11434", "curatarr-pitcher")) == "22130167c4c2deadbeef"[:16])
    check("an unknown bake has no digest", asyncio.run(vc.bake_digest("http://pc:11434", "nope")) == "")
finally:
    pg.ollama_client = _real

# ── the run ─────────────────────────────────────────────────────────────────
from src.services import recommendations_engine as re_  # noqa: E402
check.table("a run judges for the pool's open slots, six verdicts a slot, 180 at most", [
    ("three cards resolved", 3, (3, 18)),
    ("the classic ten", 10, (10, 60)),
    ("an empty pool of 50", 50, (50, 180)),
    ("a full pool", 0, (0, 0)),
], re_._run_caps)

src = (ROOT / "src/services/recommendations_engine.py").read_text(encoding="utf-8")
loop = src[src.index("async def _plan_deletion_run("):]
check("the stored verdict is consulted before the model",
      loop.index("verdict_cache.get_verdict, _vkey") < loop.index("verdict = await adjudicate("))
check("...a new one is stored", loop.index("verdict = await adjudicate(")
      < loop.index("verdict_cache.put_verdict, _vkey, verdict"))
check("the pitch is reused per variant",
      "verdict_cache.get_pitch, _vkey, _variant" in loop and "verdict_cache.note_variant(" in loop)
from src.prompts import deletion as _dp  # noqa: E402
_note = vc.note_variant("en", "")
check("a note's variant is stable, and its own per language and guard",
      _note == vc.note_variant("en", "") and len({_note, vc.note_variant("de", ""),
                                                  vc.note_variant("en", "stature_floor")}) == 3)
for _name, _text in (("NOTE_STANCE", {**_dp.NOTE_STANCE, "CUT": "Say why it can go"}),
                     ("GUARD_STANCE", {**_dp.GUARD_STANCE, "stature_floor": "Name both sides"}),
                     ("card_note", lambda **kw: "Write a note.")):
    _was = getattr(_dp, _name)
    setattr(_dp, _name, _text)
    check(f"a changed {_name} retires the stored notes", vc.note_variant("en", "") != _note)
    setattr(_dp, _name, _was)
check("every title over the bar has its keep-value scored, the walk stays within its reach",
      "_apply_keep_values(user_id, category, scored_candidates)" in loop and "or _ci >= plan.reach):" in loop)

check.done()
