"""Where the deletion model should run changed: offer the switch once.

An update never changes what an install runs. When the bench recommends a
different deletion-model setup for a host than the one it has, the bell
asks once (admin only):

* per host (this server, and the node on a split install), the model that
  should judge deletions there: the first catalog pitcher
  (model_catalog.PITCHER_MODELS) that scores higher than the host's own
  curator in the bench matrix and fits its card, else none - the curator
  judges itself (on 24 GB the 31b out-judges every pitcher);
* fitting: the node's card from its agent; this server's card is often not
  readable from the app's container, so there a pitcher fits when it needs
  no more than the host's curator (they never share the card at once);
* a host running a pitcher that is not in the catalog is the owner's own
  choice and is left alone.

``switch`` builds the new deletion model on each host that gets one (only
curatarr-pitcher - the curator and the summariser stay as they are), then
writes .env (PITCHER_HOSTS and the bases) for what stood. A failed build
keeps that host as it was and the bell says so. A host that only loses its
pitcher needs no build, so dropping the node's pitcher does not wait for
the node. ``keep`` remembers the decision for exactly this change.
"""
from __future__ import annotations

import asyncio
import json
import logging

logger = logging.getLogger(__name__)

STATE_KEY = "pitcher_switch"
_BASE_KEY = {"main": "base_pitcher_model", "pc": "pc_base_pitcher_model"}
_running = {"on": False}
# Every open client polls the bell; host_plan reads the embedding profile.
_cache = {"at": float("-inf"), "changes": []}
_CACHE_S = 60


def _norm(name: str | None) -> str:
    n = (name or "").strip()
    return n[:-len(":latest")] if n.endswith(":latest") else n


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


def _reload() -> None:
    """The .env just written, live in this process."""
    from src.config import settings
    settings.__init__()


def _label(host: str) -> str:
    if host == "pc":
        from src.services.pc_host import node_name
        return node_name(cap=True)
    return "This server"


def _card_gb(host: str) -> float | None:
    if host != "pc":
        return None
    from src.services.host_advice import node_card
    return node_card().get("vram_gb")


def _fits(pitcher: dict, host: str, curator: str, matrix) -> bool:
    from src.services.model_catalog import CURATOR_MODELS, need_gb
    need = need_gb(pitcher, "pitcher", matrix)[0]
    card = _card_gb(host)
    if card:
        return card >= need
    cur = next((e for e in CURATOR_MODELS if e["model"] == _norm(curator)), None)
    return cur is not None and need <= need_gb(cur, "curator", matrix)[0]


def advise(host: str, matrix=None) -> dict | None:
    """What should judge deletions on ``host``: ``{"host", "url", "num_ctx",
    "curator", "profile", "current", "desired", "scores"}`` or None (host not
    configured)."""
    from src.services.model_catalog import PITCHER_MODELS, judge_score, load_matrix
    from src.services.model_check import host_plan
    from src.services.ollama_hosts import main_host, pc_host, pitcher_hosts
    matrix = matrix if matrix is not None else load_matrix()
    try:
        plan = host_plan(host)
    except ValueError:
        return None
    h = pc_host() if host == "pc" else main_host()
    curator = plan["curator"]
    profile = h.profile if h else None
    cur_s = judge_score(curator, profile, matrix)
    desired = None
    for e in PITCHER_MODELS:
        s = judge_score(e["model"], profile, matrix)
        if cur_s is not None and s is not None and s > cur_s and _fits(e, host, curator, matrix):
            desired = e["model"]
            break
    current = _norm(plan.get("pitcher")) if host in pitcher_hosts() else None
    return {"host": host, "url": plan["url"], "num_ctx": plan["num_ctx"], "curator": curator,
            "profile": profile, "current": current or None, "desired": desired,
            "scores": {"curator": cur_s,
                       "desired": judge_score(desired, profile, matrix) if desired else None}}


def changes() -> list[dict]:
    """The hosts whose deletion model should change. Only with the split on
    (PITCHER_MODEL): an install that never asked for a second model is not
    talked into one here. A pitcher outside the catalog is left alone."""
    from src.config import settings
    from src.services.model_catalog import PITCHER_MODELS, load_matrix
    from src.services.ollama_hosts import split
    if not (settings.PITCHER_MODEL or "").strip():
        return []
    catalog = {_norm(e["model"]) for e in PITCHER_MODELS}
    matrix = load_matrix()
    out = []
    for host in ("main", "pc") if split() else ("main",):
        a = advise(host, matrix)
        if not a or a["desired"] == a["current"]:
            continue
        if a["current"] and a["current"] not in catalog:
            continue
        if a["scores"]["curator"] is None:
            continue    # nothing to compare against: no advice
        out.append(a)
    return out


def _cached_changes() -> list[dict]:
    import time
    now = time.monotonic()
    if now - _cache["at"] >= _CACHE_S:
        _cache.update(at=now, changes=changes())
    return _cache["changes"]


def forget() -> None:
    _cache["at"] = float("-inf")


def _key(todo: list[dict]) -> str:
    return "|".join(f"{c['host']}:{c['current'] or 'none'}->{c['desired'] or 'none'}"
                    for c in sorted(todo, key=lambda c: c["host"]))


def _needs_node(c: dict) -> bool:
    return c["host"] == "pc" and bool(c["desired"])


def _line(c: dict) -> str:
    who = _label(c["host"])
    if c["desired"] and c["current"]:
        return f"{who}: {c['desired']} instead of {c['current']} for deletions."
    if c["desired"]:
        return (f"{who}: {c['desired']} for deletions - it judges better than the chat model "
                f"{c['curator']} there ({c['scores']['desired']} vs {c['scores']['curator']} "
                f"of 25 in the bench).")
    return (f"{who}: drop the deletion model {c['current']} - its chat model {c['curator']} "
            f"judges better itself ({c['scores']['curator']} of 25 in the bench).")


def _no_wait_after(todo: list[dict]) -> bool:
    """After the switch, would the server judge within JUDGE_TIE of the node
    (so a busy node no longer holds deletion runs back)?"""
    from src.services.ollama_hosts import JUDGE_TIE, judge_model, split
    from src.services.model_catalog import judge_score
    if not split():
        return False
    new = {c["host"]: c for c in todo}
    scores = {}
    for host in ("main", "pc"):
        c = new.get(host)
        if c:
            model, prof = (c["desired"] or c["curator"]), c["profile"]
        else:
            model, prof = judge_model(host)
        scores[host] = judge_score(model, prof)
    return (None not in scores.values()) and scores["main"] >= scores["pc"] - JUDGE_TIE


def bell_items() -> list[dict]:
    """At most one item: the offer, the running switch, or what failed."""
    state = load_state()
    if _running["on"]:
        return [{"id": "pitcher-switch:running", "kind": "pitcher_switch", "severity": "info",
                 "title": "Changing the deletion model",
                 "text": "Downloading and building it. Chat keeps working; deletion runs use "
                         "the old setup until this is done.",
                 "action": None}]
    todo = _cached_changes()
    if not todo or _key(todo) in (state.get("kept") or []):
        return []
    from src.services.model_catalog import PITCHER_MODELS
    from src.services.ollama_hosts import pc_usable
    builds = [c for c in todo if c["desired"]]
    text = " ".join(_line(c) for c in todo)
    if builds:
        size = max(next((e["vram_gb"] for e in PITCHER_MODELS if e["model"] == c["desired"]), 0)
                   for c in builds)
        text += (f" Switching downloads about {size:.0f} GB and builds only the deletion "
                 f"model; chat stays as it is.")
    if _no_wait_after(todo):
        from src.services.pc_host import node_name
        text += f" Deletion runs then no longer wait for {node_name()} while it is busy."
    if any(_needs_node(c) for c in todo) and not pc_usable():
        text += f" The part on {_label('pc')} waits until it is free."
    err = state.get("error")
    if err:
        text = f"The last switch did not finish: {err[:160]}. " + text
    return [{"id": f"pitcher-switch:{_key(todo)}", "kind": "pitcher_switch",
             "severity": "warn" if err else "info",
             "title": "A better deletion model setup is available",
             "text": text,
             "action": {"key": "pitcher_switch", "label": "Switch"},
             "secondary": {"key": "pitcher_keep", "label": "Keep current"}}]


def keep() -> str:
    """Remember "keep" for exactly the change the bell offers now."""
    state = load_state()
    key = _key(changes())
    kept = list(state.get("kept") or [])
    if key and key not in kept:
        kept.append(key)
    state.update(kept=kept, error=None)
    save_state(state)
    forget()
    logger.info("[pitcher switch] owner keeps the current deletion model setup (%s)", key)
    return key


def start() -> list[dict]:
    """The changes a switch can make now, marked running; the caller runs
    ``switch`` in the background. A build on a busy node waits for a later
    click; ValueError when nothing is to change, RuntimeError when the
    switch runs already or only the busy node's part is left."""
    from src.services.ollama_hosts import pc_usable
    if _running["on"]:
        raise RuntimeError("the switch is already running")
    todo = changes()
    if not todo:
        raise ValueError("no deletion model to change")
    now = [c for c in todo if not _needs_node(c) or pc_usable()]
    if not now:
        raise RuntimeError(f"{_label('pc')} is away or busy - switch when it is free")
    _running["on"] = True
    return now


async def switch(todo: list[dict]) -> dict:
    """Build the new deletion models, then write .env for what stood.
    Never raises."""
    from src.services.ollama_hosts import forget_judge_scores, pitcher_hosts
    from src.services.setup_wizard import (build_pitcher_bake, current_env_config,
                                           merge_env_config, write_env)
    done, failed = [], []
    try:
        for c in todo:
            if not c["desired"]:
                done.append(c)
                continue
            try:
                ok = await build_pitcher_bake(c["url"], c["desired"], c["num_ctx"])
            except Exception as e:  # noqa: BLE001 - reported in the bell, never raised
                logger.error("[pitcher switch] %s: %s", c["host"], e, exc_info=True)
                ok = False
            (done if ok else failed).append(c)
        if failed:
            # Only the builds that stood: dropping the node's pitcher while
            # the server's new one failed would switch the split off and
            # take the offer with it (it only shows with the split on).
            done = [c for c in done if c["desired"]]
        if done:
            hosts = set(pitcher_hosts())
            env = {}
            for c in done:
                if c["desired"]:
                    hosts.add(c["host"])
                    env[_BASE_KEY[c["host"]]] = c["desired"]
                else:
                    hosts.discard(c["host"])
            env["pitcher_hosts"] = ",".join(sorted(hosts))
            if not hosts:
                env["enable_pitcher"] = False
            await asyncio.to_thread(write_env, merge_env_config(current_env_config(), env))
            _reload()
            forget_judge_scores()
        err = (f"building on {', '.join(_label(c['host']) for c in failed)} failed - see the log"
               if failed else None)
        await asyncio.to_thread(_record_error, err)
        logger.info("[pitcher switch] done: %s%s", _key(done) or "nothing",
                    f"; failed {_key(failed)}" if failed else "")
        return {"switched": [c["host"] for c in done], "failed": [c["host"] for c in failed]}
    finally:
        _running["on"] = False
        forget()
