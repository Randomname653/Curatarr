"""Is a saying of the owner really about this title?

The considerations (episodic_memory) compare a sentence the owner once said
with a title's text; one shared word was enough to protect a title the
sentence has nothing to do with. The curator model reads both once and the
answer is kept in the metadata cache, under the saying and the title.

The caller hands in the model call (``ask``), so this module needs no other
service.

An unanswered question changes nothing: with the model away or the time
spent, a saying counts as it did, and is asked about in the next run.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import time
from typing import Awaitable, Callable, Optional

from src.cache.metadata_cache import MetadataCache

logger = logging.getLogger(__name__)

ANSWERS = ("yes", "partly", "no")
KEEP_DAYS = (60, 90)        # each answer draws its own, so they do not all expire at once
RUN_BUDGET_S = 120.0        # per category; what is left is asked in the next run
_PLOT_CHARS = 500

SYSTEM = """An owner of a media library once said something. Does it say anything about whether the owner would want to keep THIS OTHER title?
yes = the same work, franchise, person, genre taste or quality the owner named is really present in the title. partly = related, but weak. no = it is about something else; a shared word alone means nothing."""
SCHEMA = {"type": "object", "additionalProperties": False,
          "properties": {"applies": {"type": "string", "enum": list(ANSWERS)}},
          "required": ["applies"]}


def _genres(item: dict) -> str:
    g = item.get("genres") or item.get("genre") or ""
    return ", ".join(str(x) for x in g) if isinstance(g, list) else str(g)


def _key(category: Optional[str], item: dict, said: str) -> str:
    raw = "\n".join((SYSTEM, str(category or ""), str(item.get("title") or ""),
                     str(item.get("year") or ""), said))
    return "saying_fit:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _read(keys: list) -> dict:
    """Blocking."""
    with MetadataCache() as cache:
        rows = cache.get_cache_many(keys)
    got = {k: (row.get("response") or {}).get("applies") for k, row in rows.items()}
    return {k: v for k, v in got.items() if v in ANSWERS}


def _write(key: str, answer: str) -> None:
    """Blocking."""
    with MetadataCache() as cache:
        cache.set_cache_many({key: {"applies": answer}}, days=random.randint(*KEEP_DAYS))


async def _answer(ask: Callable[..., Awaitable[dict]], category: Optional[str], item: dict,
                  said: str) -> str:
    year = f" ({item['year']})" if item.get("year") else ""
    plot = str(item.get("overview") or item.get("synopsis") or "")[:_PLOT_CHARS]
    question = (f"OWNER SAID: {said}\n\nTITLE: {item.get('title')}{year}"
                f" ({category or 'any'}), {_genres(item)}\n{plot}")
    got = await ask(SYSTEM, question, SCHEMA)
    answer = got.get("applies") if isinstance(got, dict) else None
    if answer not in ANSWERS:
        raise ValueError("no usable answer")
    return answer


async def fitting(category: Optional[str], items: list, found: list, *,
                  ask: Optional[Callable[..., Awaitable[dict]]] = None, keep: int = 3,
                  budget_s: float = RUN_BUDGET_S) -> list:
    """``found`` (the considerations per item) without the sayings that are
    about something else, at most ``keep`` each. ``ask(system, user, schema)``
    is asked about the items in their order; without it only kept answers count."""
    keys = {(i, c["content"]): _key(category, items[i], c["content"])
            for i, cons in enumerate(found) for c in cons}
    if not keys:
        return [list(cons) for cons in found]
    try:
        known = await asyncio.to_thread(_read, list(keys.values()))
    except Exception as e:  # noqa: BLE001 - asked again below
        logger.warning("[sayings] kept answers not read: %s", e)
        known = {}
    until = time.monotonic() + budget_s
    asking = ask is not None
    asked = dropped = open_ = 0
    out: list = [[] for _ in found]
    for i, cons in enumerate(found):
        for c in cons:
            if len(out[i]) >= keep:
                break
            k = keys[i, c["content"]]
            if k not in known and asking:
                try:
                    known[k] = await asyncio.wait_for(_answer(ask, category, items[i], c["content"]),
                                                      timeout=max(0.0, until - time.monotonic()))
                    asked += 1
                except ValueError as e:         # an odd answer says nothing about the next one
                    logger.info("[sayings] unreadable answer for %r: %s", items[i].get("title"), e)
                except Exception as e:  # noqa: BLE001 - the model is away or the time is spent
                    logger.info("[sayings] %s: not asked any further this run: %s",
                                category, str(e) or type(e).__name__)
                    asking = False
                else:
                    try:
                        await asyncio.to_thread(_write, k, known[k])
                    except Exception as e:  # noqa: BLE001 - used now, asked again next time
                        logger.warning("[sayings] answer not kept: %s", e)
            if known.get(k) == "no":
                dropped += 1
                continue
            open_ += k not in known
            out[i].append(c)
    if ask is not None:
        logger.info("[sayings] %s: %d asked, %d about something else, %d still open",
                    category, asked, dropped, open_)
    return out
