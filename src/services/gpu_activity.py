"""What the GPU does right now, in words a household admin reads.

One small snapshot for the Activity page's status line: the lane state
(free / game / cpu / paused, from the 30 s watcher), the kind of work that
holds the curator slot and how many callers wait behind it. The gate's
owner labels are debug strings ("deletion pitches: anime"); they map to a
handful of kinds here and never reach the page themselves.
"""
from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)

# Prefix of a gate owner label -> the kind the page names. First match wins.
_KINDS = (
    ("chat starters", "taste"),
    ("chat", "chat"),
    ("reconsider", "chat"),
    ("recommendations", "recommendations"),
    ("deletion", "deletion"),
    ("pillar", "deletion"),
    ("protection", "deletion"),
    ("taste summary", "taste"),
    ("principles", "taste"),
    ("proactive", "taste"),
    ("model update", "model_test"),
    ("speed check", "model_test"),
    ("warming up", "warmup"),
)
KINDS = frozenset(k for _, k in _KINDS) | {"enrichment", "other"}
LANES = frozenset({"free", "game", "cpu", "paused"})

_cache: dict = {"at": 0.0, "lane": "free", "enrich": False}
_STATE_TTL = 5.0


def kind_of(owner: str) -> str:
    o = (owner or "").strip().lower()
    for prefix, kind in _KINDS:
        if o.startswith(prefix):
            return kind
    return "other"


def _state() -> tuple:
    """Lane and enrichment flag from app_state, read at most every few
    seconds (an open Activity tab asks every two)."""
    now = time.monotonic()
    if now - _cache["at"] >= _STATE_TTL:
        from src.services.app_state import get_state
        try:
            lane = get_state("llm_lane") or "free"
            enrich = get_state("enrichment_running") == "1"
        except Exception as e:   # a locked DB costs one stale line, not the stream
            logger.warning("GPU status line: app state unreadable (%s)", e)
            lane, enrich = _cache["lane"], _cache["enrich"]
        _cache.update(at=now, lane=lane if lane in LANES else "free", enrich=enrich)
    return _cache["lane"], _cache["enrich"]


def snapshot() -> dict:
    """{"lane", "work", "waiting"}: ``work`` is the holder's kind, or
    "enrichment" while the summariser runs with the gate free, or ""."""
    from src.services.llm_priority import lanes
    lane, enrich = _state()
    held = [ln for ln in lanes() if ln.gate.locked()]
    work = kind_of(held[0].owner) if held else ("enrichment" if enrich else "")
    return {"lane": lane, "work": work, "waiting": sum(ln.waiters for ln in lanes())}
