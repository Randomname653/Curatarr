"""Curatarr — Wrap-Up answers that outlive a restart.

The soundtrack plan, the media server's answer per song and the openings'
answers lived in memory only: every restart or deploy dropped them, the
nightly pass that readies them ran again only a day later, and the next
story resolved its music while it played - slides without sound (owner,
2026-12-04). Each caller keeps its own memory as before and asks here on a
miss: the enrichment cache (cache/metadata_cache) holds the value with the
time it was kept, so each caller's "how long is it good" rule stays its own
and reads the same before and after a restart.

Values are JSON (a tuple comes back as a list). Never raises: a cache that
cannot be read or written is a miss, and the answer is asked again.
"""
from __future__ import annotations

import json
import logging
import math
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)


def _key(name: str, key) -> str:
    return f"wrapup:{name}:{json.dumps(key, separators=(',', ':'), default=str)}"


async def load(name: str, key) -> Optional[tuple]:
    """(age in seconds, value) as kept on disk, or None."""
    from src.cache.metadata_cache import acache_get
    try:
        hit = await acache_get(_key(name, key))
    except Exception as e:  # noqa: BLE001 - an unreadable cache is a miss
        logger.debug("[wrapup-kept] %s not read: %s", name, e)
        return None
    doc = (hit or {}).get("response")
    if not isinstance(doc, dict) or not isinstance(doc.get("at"), (int, float)):
        return None
    return max(0.0, time.time() - doc["at"]), doc.get("value")


async def store(name: str, key, value: Any, ttl_s: float) -> None:
    """Kept on disk for ``ttl_s`` (the cache counts whole days; the caller's
    own rule decides within them)."""
    from src.cache.metadata_cache import acache_set
    try:
        await acache_set(_key(name, key), {"at": time.time(), "value": value},
                         days=max(1, math.ceil(ttl_s / 86400)))
    except Exception as e:  # noqa: BLE001 - not kept: asked again after a restart
        logger.debug("[wrapup-kept] %s not stored: %s", name, e)

