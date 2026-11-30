"""The deletion model's recommended base changed: offer the switch once.

An update never changes what an install runs. Its .env names the pitcher's
base (or, written before that line existed, falls back to the config
default, which keeps the old base on purpose). When the catalog's
recommended pitcher (model_catalog.PITCHER_MODELS[0]) differs from the base
a host bakes its pitcher from, and that base is one of the catalog's older
pitchers, the bell asks once:

``switch``  pulls the new base and rebuilds curatarr-pitcher on each such
            host - only that bake, the curator and the summariser stay as
            they are - and writes the new base to .env AFTER the bake
            succeeded, so .env never names a model that is not running.
            A failed build leaves the old bake (Ollama replaces a model only
            on success) and the bell says what failed.
``keep``    remembers the decision for this pair (old -> new); the item
            comes back only when the catalog recommends yet another model.

A custom pitcher base that is not in the catalog is the owner's own choice
and is never offered a switch.
"""
from __future__ import annotations

import asyncio
import json
import logging

logger = logging.getLogger(__name__)

STATE_KEY = "pitcher_switch"
_ENV_KEY = {"main": "base_pitcher_model", "pc": "pc_base_pitcher_model"}
_running = {"on": False}
# Every open client polls the bell; host_plan reads the embedding profile.
_cache = {"at": float("-inf"), "targets": []}
_CACHE_S = 60


def _norm(name: str | None) -> str:
    n = (name or "").strip()
    return n[:-len(":latest")] if n.endswith(":latest") else n


def recommended() -> str:
    from src.services.model_catalog import PITCHER_MODELS
    return PITCHER_MODELS[0]["model"]


def load_state() -> dict:
    from src.services.app_state import get_state
    try:
        state = json.loads(get_state(STATE_KEY) or "{}")
        return state if isinstance(state, dict) else {}
    except ValueError:
        return {}


def save_state(state: dict) -> None:
    from src.services.app_state import set_state
    set_state(STATE_KEY, json.dumps(state, ensure_ascii=False))


def _record_error(err: str | None) -> None:
    state = load_state()
    state["error"] = err
    save_state(state)


def targets() -> list[dict]:
    """The hosts whose pitcher bakes from an older catalog pitcher:
    ``[{"host", "url", "base", "num_ctx"}]``. Empty when the split is off."""
    from src.services.model_catalog import PITCHER_MODELS
    from src.services.model_check import host_plan
    from src.services.ollama_hosts import split
    rec = recommended()
    older = {_norm(e["model"]) for e in PITCHER_MODELS[1:]}
    out = []
    for host in ("main", "pc") if split() else ("main",):
        try:
            plan = host_plan(host)
        except ValueError:
            continue
        base = _norm(plan.get("pitcher"))
        if base and base != rec and base in older:
            out.append({"host": host, "url": plan["url"], "base": base,
                        "num_ctx": plan["num_ctx"]})
    return out


def _cached_targets() -> list[dict]:
    import time
    now = time.monotonic()
    if now - _cache["at"] >= _CACHE_S:
        _cache.update(at=now, targets=targets())
    return _cache["targets"]


def forget() -> None:
    _cache["at"] = float("-inf")


def _pair(base: str) -> str:
    return f"{base}->{recommended()}"


def bell_items() -> list[dict]:
    """At most one item: the offer, the running switch, or what failed."""
    state = load_state()
    if _running["on"]:
        return [{"id": "pitcher-switch:running", "kind": "pitcher_switch", "severity": "info",
                 "title": f"Switching the deletion model to {recommended()}",
                 "text": "Downloading it and rebuilding the deletion model. Chat keeps "
                         "working; deletion runs use the old model until this is done.",
                 "action": None}]
    todo = [t for t in _cached_targets() if _pair(t["base"]) not in (state.get("kept") or [])]
    if not todo:
        return []
    from src.services.model_catalog import PITCHER_MODELS
    old = ", ".join(sorted({t["base"] for t in todo}))
    entry = PITCHER_MODELS[0]
    rec = entry["model"]
    err = state.get("error")
    why = f" Compared with {old}, {entry['why']}." if entry.get("why") else ""
    text = (f"Deletion decisions run on {old}; the recommended model is now {rec}.{why} "
            f"Switching downloads about {entry['vram_gb']:.0f} GB and rebuilds only the "
            f"deletion model; chat stays as it is.")
    if err:
        text = f"The last switch did not finish: {err[:160]}. " + text
    return [{"id": f"pitcher-switch:{_pair(todo[0]['base'])}", "kind": "pitcher_switch",
             "severity": "warn" if err else "info",
             "title": "A better deletion model is available",
             "text": text,
             "action": {"key": "pitcher_switch", "label": f"Switch to {rec}"},
             "secondary": {"key": "pitcher_keep", "label": "Keep current"}}]


def keep() -> list[str]:
    """Remember "keep" for every pair the bell offers now."""
    state = load_state()
    kept = list(state.get("kept") or [])
    for t in targets():
        if _pair(t["base"]) not in kept:
            kept.append(_pair(t["base"]))
    state.update(kept=kept, error=None)
    save_state(state)
    forget()
    logger.info("[pitcher switch] owner keeps the current deletion model (%s)", ", ".join(kept))
    return kept


def start() -> list[dict]:
    """Check what a switch would do and mark it running; the caller runs
    ``switch`` in the background. Raises ValueError (nothing to switch) or
    RuntimeError (already running, or the node is busy)."""
    if _running["on"]:
        raise RuntimeError("the switch is already running")
    todo = targets()
    if not todo:
        raise ValueError("no deletion model to switch")
    if any(t["host"] == "pc" for t in todo):
        from src.services.ollama_hosts import pc_usable
        if not pc_usable():
            from src.services.pc_host import node_name
            raise RuntimeError(f"{node_name(cap=True)} is away or busy - switch when it is free")
    _running["on"] = True
    return todo


async def switch(todo: list[dict]) -> dict:
    """Rebuild curatarr-pitcher from the recommended base on every target
    host, then write .env for the hosts that succeeded. Never raises."""
    from src.config import settings
    from src.services.setup_wizard import (build_pitcher_bake, current_env_config,
                                           merge_env_config, write_env)
    rec = recommended()
    done, failed = [], []
    try:
        for t in todo:
            try:
                ok = await build_pitcher_bake(t["url"], rec, t["num_ctx"])
            except Exception as e:  # noqa: BLE001 - reported in the bell, never raised
                logger.error("[pitcher switch] %s: %s", t["host"], e, exc_info=True)
                ok = False
            (done if ok else failed).append(t)
        if done:
            changes = {_ENV_KEY[t["host"]]: rec for t in done}
            await asyncio.to_thread(write_env, merge_env_config(current_env_config(), changes))
            settings.__init__()
        err = (f"rebuilding on {', '.join(t['host'] for t in failed)} failed - see the log"
               if failed else None)
        await asyncio.to_thread(_record_error, err)
        logger.info("[pitcher switch] %s -> %s: switched %s%s", ", ".join(t["base"] for t in todo),
                    rec, ", ".join(t["host"] for t in done) or "nothing",
                    f", failed {', '.join(t['host'] for t in failed)}" if failed else "")
        return {"switched": [t["host"] for t in done], "failed": [t["host"] for t in failed]}
    finally:
        _running["on"] = False
        forget()
