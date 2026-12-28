"""
Curatarr — the query-side vector of each library title, kept on disk.

The deletion scan compares every title over the bar with the owner's
memories. The comparison is one matrix product; embedding the titles was
nearly all of the time and gave the same vectors every run. They are kept in
the metadata cache under the exact input, the model and its weights: a
changed text or another model is simply a new key, and old rows expire.

The matches themselves are not stored: a new memory shifts what stands out
for every title, so they are worked out fresh each run.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import random
import time
from typing import Optional

logger = logging.getLogger(__name__)

# The texts hold plots from outside services: as long as their raw answers stay.
# Each write draws its own lifetime, so a library never expires in one go.
KEEP_DAYS = (60, 90)
_CHUNK = 256                # titles embedded between two writes
RUN_BUDGET_S = 15 * 60      # how long one background run may take, pauses included
# The background run: small steps, a look at the curator before each, and a
# pause after every portion of the library.
_STEP = 64
PORTION = 0.05
PAUSE_S = 60.0


def title_profile(item: dict) -> str:
    """The one line a library title is compared by: name, genres, plot."""
    g = item.get("genres") or item.get("genre") or ""
    if isinstance(g, list):
        g = ", ".join(str(x) for x in g)
    return " — ".join(p for p in (
        str(item.get("title") or ""),
        str(g),
        (item.get("overview") or item.get("synopsis") or "")[:200],
    ) if p.strip())


def _key(text: str, prof: dict) -> str:
    from src.services import embed_models
    raw = "\n".join((str(prof.get("model")), str(prof.get("digest") or ""),
                     embed_models.apply(embed_models.formats(prof)["query"], text)))
    return "title_vec:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _read(keys: list) -> dict:
    """{key: vector} for the stored ones. Blocking."""
    import numpy as np  # here, not at the top: the web process starts without it
    from src.cache.metadata_cache import MetadataCache
    with MetadataCache() as cache:
        rows = cache.get_cache_many(keys)
    out = {}
    for k, row in rows.items():
        try:
            out[k] = np.frombuffer(base64.b64decode(row["response"]["v"]), dtype="<f4").tolist()
        except (KeyError, TypeError, ValueError):
            continue                            # unreadable: embedded again
    return out


def _write(vecs: dict) -> None:
    """Blocking."""
    import numpy as np  # here, not at the top: the web process starts without it
    from src.cache.metadata_cache import MetadataCache
    with MetadataCache() as cache:
        cache.set_cache_many(
            {k: {"v": base64.b64encode(np.asarray(v, dtype="<f4").tobytes()).decode("ascii")}
             for k, v in vecs.items()}, days=random.randint(*KEEP_DAYS))


async def _curator_idle(within_s: float) -> bool:
    """Wait until no curator call runs on the embedder's host; False when that
    takes longer than ``within_s``."""
    from src.services.llm_priority import lane
    from src.services.ollama_hosts import ollama_for
    try:
        await asyncio.wait_for(lane(ollama_for("embed")).event().wait(), timeout=max(0.0, within_s))
        return True
    except asyncio.TimeoutError:
        return False


async def title_vectors(texts: list, budget_s: Optional[float] = None, progress=None,
                        give_way: bool = False) -> list:
    """embed_queries for title profiles, from the store where it has them;
    one Optional[vector] per text. ``budget_s``: stop embedding after that
    long, the rest stays None. ``progress(done, total)`` counts the missing
    ones. ``give_way`` (needs a budget): the background pace, see _STEP. A store that cannot be read or written costs time, never a vector."""
    from src.services.embed_service import embed_queries, get_profile
    prof = await asyncio.to_thread(get_profile)
    keys = [_key(t, prof) for t in texts]
    try:
        have = await asyncio.to_thread(_read, keys)
    except Exception as e:  # noqa: BLE001 - embedded below instead
        logger.warning("[title vectors] store not read: %s", e)
        have = {}
    missing = list({k: t for k, t in zip(keys, texts) if k not in have}.items())
    t0 = time.monotonic()
    step = _STEP if give_way else _CHUNK
    portion = max(_CHUNK, int(len(set(keys)) * PORTION))
    since_pause = 0
    for i in range(0, len(missing), step):
        if give_way and since_pause >= portion:
            await asyncio.sleep(PAUSE_S)
            since_pause = 0
        left = None if budget_s is None else budget_s - (time.monotonic() - t0)
        if left is not None and left <= 0:
            break
        if give_way and not await _curator_idle(left):
            break
        if progress:
            progress(i, len(missing))
        chunk = missing[i:i + step]
        since_pause += len(chunk)
        vecs = await embed_queries([t for _, t in chunk], prof)
        new = {k: v for (k, _), v in zip(chunk, vecs) if v}
        if not new:
            break                               # the embedder is away
        have.update(new)
        try:
            await asyncio.to_thread(_write, new)
        except Exception as e:  # noqa: BLE001 - used now, embedded again next time
            logger.warning("[title vectors] not stored: %s", e)
    if missing:
        logger.info("[title vectors] %d of %d titles embedded in %.1f s",
                    sum(1 for k, _ in missing if k in have), len(set(keys)), time.monotonic() - t0)
    return [have.get(k) for k in keys]


async def run_title_vectors(task=None) -> bool:
    """The custodian job: vectors for new and changed titles, so the deletion
    scan finds them ready. True when none is missing."""
    from src.services.deletion_candidates import fetch_arr_candidates
    from src.services.i18n import num, spec
    from src.services.task_monitor import task_monitor

    def progress(done: int, total: int) -> None:
        if task is not None:
            task_monitor.update(task, processed=done, total=total,
                                message=spec("task.title_vectors.running", done=num(done), total=num(total)))

    texts = [p for p in map(title_profile, await fetch_arr_candidates()) if p]
    vecs = await title_vectors(texts, budget_s=RUN_BUDGET_S, progress=progress, give_way=True)
    return all(vecs)
