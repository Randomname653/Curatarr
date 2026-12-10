"""Whether the node runs what this server runs.

A node lends its card to the server's work, so it has to do that work the
way the server would. Two things decide it:

* its CODE: the commit its checkout is on (the agent reports it) against
  the commit this server was built from (build_info). A node far
  behind would summarise with prompts and parsers the server had left
  behind, and both versions' results landed in one library. The update
  button brings the node to exactly the server's commit, forward or back
  (self_update.apply with a target), the way Tdarr keeps its nodes on the
  server's version. Another commit that differs only in files no running
  code reads (self_update.NOT_CODE: the changelog workflow's commit right
  after a merge) counts as the same code: the agent compares, it has git.
  A server that does not know its own commit (a copy without .git and
  without a build stamp) has nothing to compare: no gate.
* its BAKES: the curator, summariser and pitcher bakes on its Ollama
  against what this server's code would build (model_check.bake_drift: the
  system prompt, the base, the window). Read over HTTP, cached here, read
  again every DRIFT_EVERY_S, when the node comes back, and after a rebuild.

``fit()`` is the gate ollama_hosts.pc_usable asks on every routing
decision, so it only reads what is cached. This server's own bakes are
checked the same way: they gate nothing (there is no other host to take the
work), the bell offers the rebuild.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

DRIFT_EVERY_S = 600
# A host that did not answer the check is asked again sooner.
RETRY_S = 60
_HOSTS = ("main", "pc")

_drift: dict = {h: {"at": float("-inf"), "items": None, "running": False} for h in _HOSTS}
_lock = threading.Lock()
_seen: dict = {"changed_at": None, "fit": None}


# ── code ────────────────────────────────────────────────────────────────────

def server_sha() -> Optional[str]:
    """The commit this server was built from (40 hex), or None."""
    from src.services.build_info import current
    sha = (current() or {}).get("sha")
    return sha if isinstance(sha, str) and len(sha) == 40 else None


def node_head() -> Optional[str]:
    """The commit the node's checkout is on, from its last report: the
    agent's own ``head`` (every report of newer agents) or its
    update check's (older agents, after their first check). None while it
    is away or has not said."""
    from src.services import pc_host
    snap = pc_host.snapshot() or {}
    head = snap.get("head") or (pc_host.build() or {}).get("head")
    return head if isinstance(head, str) and len(head) == 40 else None


def code_state() -> dict:
    """{"server", "node", "match"}: ``match`` is None when this server does
    not know its commit (no gate), False when the node is on another commit
    or has not said which."""
    server, node = server_sha(), node_head()
    if server is None:
        return {"server": None, "node": node, "match": None}
    return {"server": server, "node": node, "match": node == server or _same_code(server, node)}


def _same_code(server: str, node: Optional[str]) -> bool:
    """The agent's own answer (self_update.same_code): another commit, but
    one that differs from this server's in files no running code reads
    (the changelog workflow's commit after a merge). Only an answer about
    exactly these two commits counts."""
    from src.services import pc_host
    said = (pc_host.snapshot() or {}).get("same_code")
    return (isinstance(said, dict) and node is not None and said.get("server") == server
            and said.get("head") == node and said.get("same") is True)


# ── bakes ───────────────────────────────────────────────────────────────────

def drift(host: str) -> Optional[list]:
    """The last bake check for ``host``: [{"model", "reasons"}], [] when all
    match, None when it has not run or the host did not answer."""
    return _drift[host]["items"]


def set_drift(host: str, items: Optional[list]) -> None:
    """Store a check's answer (the startup build hands its own over)."""
    with _lock:
        _drift[host].update(items=items, at=time.monotonic())


def forget(host: Optional[str] = None) -> None:
    """A rebuild or a switch ran: the next look checks again."""
    with _lock:
        for h in ([host] if host else _HOSTS):
            _drift[h]["at"] = float("-inf")


def check_drift(host: str) -> Optional[list]:
    """Read ``host``'s bakes now and store the answer. Blocking (HTTP)."""
    from src.services.model_check import bake_drift, host_plan
    try:
        items = bake_drift(host_plan(host))
    except Exception as e:  # noqa: BLE001 - no plan (not split), no settings: nothing known
        logger.debug("[models] bake check on %s failed: %s", host, e)
        items = None
    before = drift(host)
    set_drift(host, items)
    if items and items != before:
        from src.services.model_autobuild import _report_drift
        _report_drift(items, host_label(host), host)
    elif before and items == []:
        logger.info("[models] the bakes on %s match the code again", host_label(host))
    return items


def _stale(host: str) -> bool:
    d = _drift[host]
    wait = RETRY_S if d["items"] is None else DRIFT_EVERY_S
    return not d["running"] and time.monotonic() - d["at"] >= wait


def refresh(host: str) -> bool:
    """Check ``host`` in the background when its answer is stale. Never
    blocks: the gate and the bell read the cache. True when it started."""
    with _lock:
        if not _stale(host):
            return False
        _drift[host]["running"] = True

    def run():
        try:
            check_drift(host)
        finally:
            with _lock:
                _drift[host]["running"] = False
    threading.Thread(target=run, name=f"curatarr-bake-check-{host}", daemon=True).start()
    return True


def host_label(host: str) -> str:
    if host == "pc":
        from src.services.pc_host import node_name
        return node_name()
    return "this server"


# ── the gate ────────────────────────────────────────────────────────────────

def fit() -> bool:
    """The node may take work: on this server's commit (where that is
    known) and none of its bakes drifting. Cached reads only."""
    if code_state()["match"] is False:
        return False
    return not drift("pc")


def why_not() -> list[str]:
    """What keeps the node from work, for the log and the UI ([] = fit)."""
    out = []
    c = code_state()
    if c["match"] is False:
        out.append(f"code {(c['node'] or 'unknown')[:7]} (this server: {c['server'][:7]})")
    for d in drift("pc") or []:
        out.append(f"{d['model']}: {', '.join(d['reasons'])}")
    return out


def on_poll() -> None:
    """After every node poll (pc_host.poll_once): re-check its bakes when the
    answer is stale or the node just came back, and say once in the log
    when it stops or starts fitting."""
    from src.services import pc_host
    st = pc_host.status()
    if st["changed_at"] != _seen["changed_at"]:
        _seen["changed_at"] = st["changed_at"]
        if st["available"]:
            forget("pc")
    if st["available"] and not st["draining"]:
        refresh("pc")
    if not st["available"]:
        return
    now = fit()
    if now != _seen["fit"]:
        if now:
            if _seen["fit"] is not None:
                logger.info("[node] %s matches this server again - it takes work", pc_host.node_name(cap=True))
        else:
            logger.warning("[node] %s gets no work until it matches this server: %s",
                           pc_host.node_name(cap=True), "; ".join(why_not()))
        _seen["fit"] = now
