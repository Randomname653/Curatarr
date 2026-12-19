"""
Curatarr — central embedding service (eval package 2).

ALL embedding traffic goes through this module: one place for the model,
the endpoint, the input formats (embed_models: per model), batching, normalization — and the
atomic migration flip. The four previously-duplicated raw POST callsites
(embedding_generator, taste_engine, episodic_memory, plex_sync's evict)
now delegate here.

The active configuration is an app_state "embedding profile":

    {"model": …, "collection": …, "prefixes": bool, "num_ctx": int,
     "schema": 1|2}

No stored profile → the V2 stack (embedding_migration.V2_PROFILE). This
WAS the legacy v1 default, but the v1 collection was dropped
(ballast cleanup) — a v1 fallback would recreate an
empty legacy collection, and a fresh install should start on today's
stack. The migration runner builds a new corpus in a parallel collection
and then flips the profile in one set_profile() call — model, prefixes
and collection switch together, never partially.

Endpoint: /api/embed (batched, unit-normalized, defined truncation) —
the legacy /api/embeddings returned RAW vectors (norm ~13) and is
deprecated. Vectors are L2-normalized again on receipt, defensively.
num_gpu=0 everywhere: a GPU-resident embedder pushes the packed 27B into
partial offload (0.5 t/s measured). The one exception is a bulk re-embed
put on the GPU by the user (embedding_migration): ``gpu=True`` per call,
and only while no other model holds the card.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
from typing import Optional

import httpx

from src.config import settings
from src.services import embed_models
from src.services.ollama_hosts import host_for, ollama_for
from src.services.http_client import tls_context

logger = logging.getLogger(__name__)

PROFILE_KEY = "embedding_profile"
_BATCH = 32
GPU_ALL_LAYERS = 999   # more than any embedder has: Ollama puts them all on the card
_TIMEOUT = 120.0   # a cold CPU load + a 32-batch takes a while

_profile_cache: dict = {"value": None}
# Bumped by set_profile: a read that started before the flip committed must
# not cache the OLD profile after set_profile cleared it (wrong model and
# collection until restart). Stored only if the generation is unchanged.
_profile_gen = [0]
_profile_lock = threading.Lock()


def _default_profile() -> dict:
    """The profile used when app_state carries none. Today this is
    the V2 stack: the v1 collection was deliberately dropped (ballast
    cleanup), so the old default would send a profile-less boot into an
    EMPTY freshly-created v1 collection — and a genuinely fresh install
    should start on today's stack, not migrate from a v1 it never had."""
    from src.services.embedding_migration import V2_PROFILE
    return dict(V2_PROFILE)


def effective_embedding_model() -> str:
    """The embedding model the runtime ACTUALLY uses — the stored profile's
    model, falling back to the legacy settings default. External eval catch:
    tray/setup/UI kept checking settings.EMBEDDING_MODEL (v1
    'nomic-embed-text') after the v2-moe migration flipped the profile, so
    presence checks green-lit a model the runtime no longer uses."""
    return get_profile().get("model") or settings.EMBEDDING_MODEL


def get_profile() -> dict:
    """The active embedding profile (cached; set_profile invalidates)."""
    cached = _profile_cache["value"]
    if cached is not None:
        return cached
    gen = _profile_gen[0]
    prof = _default_profile()
    try:
        from src.services.app_state import get_state
        stored = json.loads(get_state(PROFILE_KEY) or "{}")
        if stored.get("model"):
            prof.update(stored)
    except Exception as e:
        # Serve the default for this call only. It used to be cached for the
        # process lifetime, so one transient read failure (a locked DB at
        # boot) pinned the wrong model + collection after any migration.
        logger.warning("[embed] profile read failed (default used, not cached): %s", e)
        return prof
    with _profile_lock:
        if _profile_gen[0] == gen:
            _profile_cache["value"] = prof
    return prof


def set_profile(profile: dict) -> None:
    """Atomic flip: model + prefixes + collection switch together. Also
    refreshes the ChromaDB singleton so the new collection is served."""
    from src.services.app_state import set_state
    set_state(PROFILE_KEY, json.dumps(profile))
    with _profile_lock:
        _profile_gen[0] += 1
        _profile_cache["value"] = None
    try:
        from src.vector_store import chromadb_wrapper
        chromadb_wrapper.refresh_singleton()
    except Exception as e:
        logger.warning("[embed] chroma singleton refresh failed: %s", e)
    logger.info("[embed] profile flipped: model=%s collection=%s prefixes=%s",
                profile.get("model"), profile.get("collection"),
                profile.get("prefixes"))


def record_digest(digest: str) -> None:
    """Note which weights the stored vectors come from (the Ollama digest of
    the profile's model). Model, prefixes and collection stay as they are,
    so nothing is flipped. model_check.embedding_identity compares a host's
    copy against it - the guard for a move to another machine."""
    from src.services.app_state import set_state
    if not digest:
        return
    prof = dict(get_profile())
    prof["digest"] = digest
    set_state(PROFILE_KEY, json.dumps(prof))
    with _profile_lock:
        _profile_gen[0] += 1
        _profile_cache["value"] = None
    logger.info("[embed] stored vectors are %s %s", prof.get("model"), digest[:12])


def _l2(vec: list) -> Optional[list]:
    if not vec:
        return None
    norm = math.sqrt(sum(x * x for x in vec))
    # NaN fails `> 0` on its own; Inf does not, and x/inf poisons the vector
    if not math.isfinite(norm) or norm <= 0:
        return None
    return [x / norm for x in vec]


_said_missing: set = set()      # models already reported as not pulled


async def _post_embed(model: str, inputs: list, num_ctx: int, gpu: bool = False) -> list:
    """One /api/embed call. Returns a vector list per input, or [] on error.
    ``gpu``: every layer on the card, let go after 30 s, so a curator load
    finds the card empty again. The layer count must be explicit: a request
    without num_gpu reuses a runner already loaded with num_gpu=0 (Ollama
    reloads only when num_gpu is given and differs), so the first GPU timing
    on a remote host ran on the CPU and the bell never asked."""
    opts = {**host_for("embed").runner, "num_ctx": num_ctx,
            "num_gpu": GPU_ALL_LAYERS if gpu else 0}
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=_TIMEOUT) as client:
            r = await client.post(
                f"{ollama_for("embed")}/api/embed",
                json={"model": model, "input": inputs,
                      "keep_alive": "30s" if gpu else "2m",
                      "options": opts},
            )
        if r.status_code == 400 and len(inputs) > 1:
            # One input Ollama refuses (too long for the window, an odd
            # character) blanked all 32 of the batch: ask for each alone,
            # [] for the one it refuses (API audit).
            out = []
            for one in inputs:
                v = await _post_embed(model, [one], num_ctx, gpu=gpu)
                out.append(v[0] if v else [])
            return out
        if r.status_code != 200:
            from src.services.llm_errors import LLMFailure, classify_status
            kind = classify_status(r.status_code, r.text[:300])
            if kind is LLMFailure.MODEL_MISSING:
                if model not in _said_missing:
                    _said_missing.add(model)
                    logger.warning("[embed] %r is not pulled on %s - search and memory "
                                   "recall wait for it", model, ollama_for("embed"))
            else:
                logger.warning("[embed] HTTP %s from /api/embed (%s)", r.status_code, kind.value)
            return []
        _said_missing.discard(model)
        return r.json().get("embeddings") or []
    except Exception as e:
        logger.warning("[embed] request failed: %s", e)
        return []


async def embed_documents(texts: list, profile: dict = None, gpu: bool = False) -> list:
    """Embed document-side texts (index items, memories, taste inputs).
    Returns one Optional[vector] per input text, unit-normalized."""
    prof = profile or get_profile()
    fmt = embed_models.formats(prof)["document"]
    out: list = []
    for i in range(0, len(texts), _BATCH):
        chunk = [embed_models.apply(fmt, t) for t in texts[i:i + _BATCH]]
        vecs = await _post_embed(prof["model"], chunk, int(prof.get("num_ctx") or 8192), gpu=gpu)
        if len(vecs) != len(chunk):
            out.extend([None] * len(chunk))
            continue
        out.extend(_l2(v) for v in vecs)
    return out


# One chat message embedded the same text up to three times (the page
# help, the library retrieval and the memory recall), each a round trip to
# Ollama that queued behind whatever else that host was doing. A query's
# vector is kept for two minutes, and a second ask while the first is still
# on its way waits for that one. A failure is never kept.
_QUERY_MEMO_S = 120.0
_QUERY_MEMO_MAX = 64
_SLOW_EMBED_S = 3.0
_query_memo: dict = {}      # (model, num_ctx, input) -> (monotonic, loop, task)


async def _embed_one_query(model: str, inp: str, num_ctx: int) -> Optional[list]:
    t0 = time.monotonic()
    vecs = await _post_embed(model, [inp], num_ctx)
    took = time.monotonic() - t0
    if took >= _SLOW_EMBED_S:
        # The chat's "rag" and "memories" steps took tens of seconds at times
        # with no line saying why: this says whether the embedder was it.
        logger.info("[embed] a query embedding took %.1f s on %s", took, ollama_for("embed"))
    return _l2(vecs[0]) if vecs else None


async def embed_query(text: str, profile: dict = None) -> Optional[list]:
    """Embed a retrieval QUERY (chat questions, semantic library search,
    memory lookups) — the asymmetric side of the model's input formats."""
    prof = profile or get_profile()
    fmt = embed_models.formats(prof)["query"]
    inp = embed_models.apply(fmt, text)
    num_ctx = int(prof.get("num_ctx") or 8192)
    key = (prof["model"], num_ctx, inp)
    loop = asyncio.get_running_loop()
    now = time.monotonic()
    hit = _query_memo.get(key)
    if hit is None or now - hit[0] >= _QUERY_MEMO_S or hit[1] is not loop:
        if len(_query_memo) >= _QUERY_MEMO_MAX:
            for k in [k for k, v in _query_memo.items() if now - v[0] >= _QUERY_MEMO_S or v[2].done()]:
                _query_memo.pop(k, None)
            while len(_query_memo) >= _QUERY_MEMO_MAX:
                _query_memo.pop(next(iter(_query_memo)))
        hit = (now, loop, loop.create_task(_embed_one_query(prof["model"], inp, num_ctx)))
        _query_memo[key] = hit
    # shield: one caller giving up (a closed chat) does not cancel the others'
    vec = await asyncio.shield(hit[2])
    if vec is None and _query_memo.get(key) is hit:
        _query_memo.pop(key, None)
    return list(vec) if vec else None


async def embed_queries(texts: list, profile: dict = None) -> list:
    """embed_query for many texts in _BATCH-sized /api/embed calls — one
    round-trip per 32 queries instead of one each. One Optional[vector]
    per input."""
    prof = profile or get_profile()
    fmt = embed_models.formats(prof)["query"]
    out: list = []
    for i in range(0, len(texts), _BATCH):
        chunk = [embed_models.apply(fmt, t) for t in texts[i:i + _BATCH]]
        vecs = await _post_embed(prof["model"], chunk, int(prof.get("num_ctx") or 8192))
        if len(vecs) != len(chunk):
            out.extend([None] * len(chunk))
            continue
        out.extend(_l2(v) for v in vecs)
    return out


async def evict_embedder(profile: dict = None) -> None:
    """Unload the embedder from RAM (keep_alive 0) — called before big
    curator generations so nothing competes for memory."""
    prof = profile or get_profile()
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=15) as c:
            await c.post(f"{ollama_for("embed")}/api/embed",
                         json={"model": prof["model"], "input": "unload",
                               "keep_alive": 0})
    except httpx.HTTPError as e:
        logger.debug("[embed] evict failed: %s", e)
    except Exception as e:
        logger.warning("[embed] evict failed: %s", e, exc_info=True)
