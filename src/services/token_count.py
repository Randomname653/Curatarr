"""Curatarr — exact token counts from the running model's own vocabulary.

prompt_budget estimates 3.2 characters per token. Measured against Ollama's
own count on cold calls: the English data blocks of a chat
prompt are about a third fewer tokens than that, so a deletion talk dropped history
that would have fit; German chat text and Japanese or emoji
are MORE tokens, so those prompts could overflow and Ollama cut the system
prompt from the front.

Ollama has no tokenize endpoint (0.40: 404), but ``/api/show`` with
``verbose`` returns the GGUF vocabulary and merges. Rebuilt as a
``tokenizers`` BPE (already in the lock, via chromadb) it counts within 1-3
tokens of Ollama for gemma4 and qwen3.5 (the curator and pitcher bakes),
about 8 ms per 20k characters.

Only the chat's model gets one (the curator picked in Settings), built on
the first chat that needs it, shared by every model with the same
vocabulary and let go after ``IDLE_S`` without a use. A gemma4 counter
keeps only the Latin-script tokens: 35 MB instead of 76, the same counts
for English and German, and every other script falls back to its bytes -
counted HIGHER than the model does (Japanese ~4x), the safe side, since too
many means a turn of history goes and too few means the model's own system
prompt is cut. A byte-level family (qwen) cannot be thinned that way and
stays whole (~60 MB). A family whose pre-tokenizer is not rebuilt here, or
a build that fails, counts nothing: the caller keeps the estimate.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)

IDLE_S = 30 * 60
BUILD_WAIT_S = 6.0

# llama.cpp's "qwen2" pre-tokenizer split (the qwen3.5 GGUFs name it qwen35).
_QWEN2_SPLIT = (r"(?i:'s|'t|'re|'ve|'m|'ll|'d)|[^\r\n\p{L}\p{N}]?\p{L}+|\p{N}"
                r"| ?[^\s\p{L}\p{N}]+[\r\n]*|\s*[\r\n]+|\s+(?!\S)|\s+")
_GPT2_PRE = {"qwen35": _QWEN2_SPLIT, "qwen2": _QWEN2_SPLIT}

_lock = threading.Lock()
_by_model: dict = {}        # (url, model) -> vocab key
_by_vocab: dict = {}        # vocab key -> [tokenizer, last use]
_failed: dict = {}          # (url, model) -> monotonic time of the failure
_building: dict = {}        # (url, model) -> asyncio.Task
_RETRY_S = 10 * 60


def _latin(token: str) -> bool:
    """Latin script with its punctuation, dashes, quotes, currency, arrows."""
    return all(ord(c) < 0x250 or 0x2000 <= ord(c) < 0x20D0 or 0x2190 <= ord(c) < 0x2200
               or c == "▁" for c in token)


def build(model_info: dict):
    """A tokenizer with ``encode`` from Ollama's model_info, or None when this
    family is not rebuilt here. Runs on tokenizers 0.23 and 1.x: 1.x moved the
    byte-level step into the BPE model and encodes only after ``compile()``."""
    from tokenizers import Regex, Tokenizer, models, normalizers, pre_tokenizers
    v1 = hasattr(Tokenizer, "compile")
    kind = model_info.get("tokenizer.ggml.model")
    pre = model_info.get("tokenizer.ggml.pre")
    tokens = model_info.get("tokenizer.ggml.tokens") or []
    merges = model_info.get("tokenizer.ggml.merges") or []
    if not tokens or not merges:
        return None
    types = model_info.get("tokenizer.ggml.token_type") or []
    pairs = [tuple(m.split(" ", 1)) for m in merges]
    if kind == "gemma4":
        # thinned to the Latin script (module doc); byte fallback covers the rest
        keep = {t for t, ty in zip(tokens, types) if ty != 1 or _latin(t)} if types else set(tokens)
        vocab = {t: i for i, t in enumerate(t for t in tokens if t in keep)}
        pairs = [(a, b) for a, b in pairs if a in keep and b in keep and a + b in keep]
        tok = Tokenizer(models.BPE(vocab=vocab, merges=pairs, byte_fallback=True))
        tok.normalizer = normalizers.Replace(" ", "▁")
    elif kind == "gpt2" and pre in _GPT2_PRE and v1:
        # the split patterns are written for Oniguruma, 1.x defaults to fancy_regex
        tok = Tokenizer(models.BPE(vocab={t: i for i, t in enumerate(tokens)}, merges=pairs,
                                   byte_level=True))
        tok.pre_tokenizer = pre_tokenizers.Split(Regex(_GPT2_PRE[pre], syntax="oniguruma"),
                                                 behavior="isolated")
    elif kind == "gpt2" and pre in _GPT2_PRE:
        tok = Tokenizer(models.BPE(vocab={t: i for i, t in enumerate(tokens)}, merges=pairs))
        tok.pre_tokenizer = pre_tokenizers.Sequence([
            pre_tokenizers.Split(Regex(_GPT2_PRE[pre]), behavior="isolated"),
            pre_tokenizers.ByteLevel(add_prefix_space=False, use_regex=False)])
    else:
        return None
    # control (3) and user-defined (4) tokens are matched whole, as llama.cpp does
    tok.add_special_tokens([t for t, ty in zip(tokens, types) if ty in (3, 4)])
    return tok.compile() if v1 else tok


def _vocab_key(model_info: dict) -> str:
    tokens = model_info.get("tokenizer.ggml.tokens") or []
    h = hashlib.sha1(usedforsecurity=False)   # a cache key, not security
    h.update(f"{model_info.get('tokenizer.ggml.model')}|{model_info.get('tokenizer.ggml.pre')}|"
             f"{len(tokens)}|{len(model_info.get('tokenizer.ggml.merges') or [])}".encode())
    for t in tokens[::997]:
        h.update(t.encode("utf-8", "surrogatepass"))
    return h.hexdigest()


async def _load(url: str, model: str) -> None:
    import httpx

    from src.services.http_client import tls_context
    try:
        async with httpx.AsyncClient(verify=tls_context(),
                                     timeout=httpx.Timeout(60.0, connect=5.0)) as client:
            r = await client.post(f"{url}/api/show", json={"model": model, "verbose": True})
            r.raise_for_status()
            info = r.json().get("model_info") or {}
        key = _vocab_key(info)
        with _lock:
            shared = key in _by_vocab
        tok = None if shared else await asyncio.to_thread(build, info)
        del info
        with _lock:
            if shared or tok is not None:
                if not shared:
                    _by_vocab[key] = [tok, time.monotonic()]
                _by_model[(url, model)] = key
                logger.info("[tokens] exact counts for %s (%s)", model,
                            "shared vocabulary" if shared else "built")
            else:
                # the family will not change until the bake does: never retried
                _failed[(url, model)] = float("inf")
                logger.info("[tokens] no exact counts for %s: tokenizer family not rebuilt "
                            "here - the estimate stays", model)
    except Exception as e:  # noqa: BLE001 - the estimate stays; retried later
        with _lock:
            _failed[(url, model)] = time.monotonic()
        logger.info("[tokens] no exact counts for %s yet: %s", model, e)
    finally:
        _building.pop((url, model), None)


def _cached(url: str, model: str) -> Optional[Callable[[str], int]]:
    with _lock:
        key = _by_model.get((url, model))
        entry = _by_vocab.get(key) if key else None
        if entry is None:
            return None
        entry[1] = time.monotonic()
        tok = entry[0]
    return lambda text: len(tok.encode(text or "", add_special_tokens=False).ids)


async def counter(url: str, model: str) -> Optional[Callable[[str], int]]:
    """``count(text) -> tokens`` for ``model`` on the Ollama at ``url``, or
    None (use the estimate). The first call builds it, waiting at most
    BUILD_WAIT_S; a slower build finishes in the background for the next turn."""
    if not url or not model:
        return None
    url = url.rstrip("/")
    hit = _cached(url, model)
    if hit is not None:
        return hit
    failed = _failed.get((url, model))
    if failed is not None and time.monotonic() - failed < _RETRY_S:
        return None
    task = _building.get((url, model))
    if task is None:
        from src.services.bg_tasks import track_task
        task = track_task(_load(url, model), name=f"token-counter-{model}")
        _building[(url, model)] = task
    try:
        await asyncio.wait_for(asyncio.shield(task), BUILD_WAIT_S)
    except asyncio.TimeoutError:
        return None
    return _cached(url, model)


def release_idle(now: Optional[float] = None) -> int:
    """Let go of counters unused for IDLE_S (scheduler, every few minutes).
    Returns how many went."""
    now = time.monotonic() if now is None else now
    with _lock:
        gone = [k for k, (_, used) in _by_vocab.items() if now - used > IDLE_S]
        for k in gone:
            del _by_vocab[k]
        for m in [m for m, k in _by_model.items() if k in gone]:
            del _by_model[m]
    if gone:
        logger.info("[tokens] released %d idle token counter(s)", len(gone))
    return len(gone)


async def release_idle_job() -> str:
    """Scheduler entry for release_idle."""
    n = release_idle()
    return f"released {n}" if n else ""
