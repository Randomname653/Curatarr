"""The recommended summariser changed: offer the switch, with a time estimate.

An update never changes what an install runs, and an .env that names
granite4.1:8b keeps it after the switch to gemma4:12b. The summary
prompts moved to v10 with that switch, and the re-summarise of the library
belongs to it (archive_backfill offers it only on a benched summariser). So
the bell asks once (admin only), the way the deletion-model switch does:

* the notice shows while a summariser that writes summaries is not in the
  catalog (model_catalog.SUMMARIZER_MODELS) and names the tier that fits its
  card, with the wizard's own fit logic (recommend_models). Summaries are
  written where enrichment goes: this server, and on a split install the
  node as well (ENRICH_ON_PC lets it help; a node is checked
  and switched with the server whether it helps now or not, so turning
  the setting on never mixes two summarisers in one library). Both hosts
  run ONE model: the server's when the bench measured it and it fits the
  node's card, else the tier for the server's card (enrich_hosts). This
  server's card is often not readable from the app's container; the curator
  it runs is the floor instead (the two never share the card: llm_priority
  evicts one for the other), as in pitcher_switch. The node's card comes
  from its agent. A host where no tier fits leaves the whole notice out:
  switching one host of two would leave the library on two models;
* it says how many summaries the switch moves to v10, per category (the
  backfill panel's counts, in SQL and cached for ten minutes);
* "Measure time" runs only after the admin agreed in a dialog: it pulls the
  model (needed for the switch anyway), loads it once with the placement it
  would run with, re-summarises a few real stale titles with the v10 prompts
  on it and THROWS THE RESULTS AWAY. Only answers the model wrote count (a
  failed call falls back to the rule-based profile in milliseconds); fewer
  than MIN_VALID of those and nothing is stored. Seconds per summary (load
  excluded) times the stale count is the estimate. The measurement is kept
  by role, model and host for later use;
* "Later" asks again in a week; "Keep current" stays quiet until the
  recommendation changes again (the key is host:current -> desired);
* the switch builds the summariser bake from the new base on each host
  first and writes .env only once every build worked, then re-summarises
  now or leaves it to the Knowledge page;
* measuring and switching hold the enrichment lock: neither starts while an
  enrichment run goes (409), and no enrichment run starts under them.
"""
from __future__ import annotations

import asyncio
import json
import logging
import statistics
import threading
import time
from datetime import datetime, timedelta

from src.services.bg_tasks import track_task
from src.services.i18n import keyed

logger = logging.getLogger(__name__)

STATE_KEY = "summariser_switch"
SPEED_KEY = "llm_speed"
LOCK_KEY = "enrichment_running"
MEASURE_TITLES = 5
MIN_VALID = 3
LATER_DAYS = 7
MEASURE_CTX = 8192               # the summariser bake's window (setup_wizard)
_running = {"on": None}          # None | "measure" | "switch"
_claim_lock = threading.Lock()
_cache = {"at": float("-inf"), "advice": None}
_CACHE_S = 60
_counts = {"at": float("-inf"), "value": None}
_COUNTS_S = 600

# host -> (settings attribute, .env config key, its num_gpu config key)
HOST_KEYS = {"main": ("BASE_SUMMARIZER_MODEL", "base_summarizer_model", "summarizer_num_gpu"),
             "pc": ("PC_BASE_SUMMARIZER_MODEL", "pc_base_summarizer_model", "pc_summarizer_num_gpu")}


def _norm(name: str | None) -> str:
    n = (name or "").strip()
    return n[:-len(":latest")] if n.endswith(":latest") else n


# ── state ───────────────────────────────────────────────────────────────────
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


def _update(**kw) -> dict:
    state = load_state()
    state.update(kw)
    save_state(state)
    return state


# ── measured speed, by role + model + host ─────────────────────────────────
def speed_key(role: str, model: str, host: str) -> str:
    return f"{role}|{_norm(model)}|{(host or '').rstrip('/')}"


def store_speed(role: str, model: str, host: str, sec_per_call: float, calls: int) -> None:
    """Seconds per call measured on this machine, for whatever wants an
    estimate later. One entry per role, model and host; a new measurement
    replaces the old."""
    from src.services.app_state import get_state, set_state
    try:
        speeds = json.loads(get_state(SPEED_KEY) or "{}")
        speeds = speeds if isinstance(speeds, dict) else {}
    except ValueError:
        speeds = {}
    speeds[speed_key(role, model, host)] = {
        "sec_per_call": round(float(sec_per_call), 2), "calls": int(calls),
        "at": datetime.utcnow().isoformat(timespec="seconds")}
    set_state(SPEED_KEY, json.dumps(speeds))


def read_speed(role: str, model: str, host: str) -> dict | None:
    from src.services.app_state import get_state
    try:
        return (json.loads(get_state(SPEED_KEY) or "{}") or {}).get(speed_key(role, model, host))
    except (ValueError, AttributeError):
        return None


# ── hosts ───────────────────────────────────────────────────────────────────
def enrich_hosts() -> list[str]:
    """The hosts that write summaries, or may: this server ("main"), plus
    the node ("pc") on every split install - with ENRICH_ON_PC it works the
    queue next to this server, and the setting can go on at any time."""
    from src.services.ollama_hosts import split
    return ["main", "pc"] if split() else ["main"]


def configured(host: str) -> str:
    from src.config import settings
    return _norm(getattr(settings, HOST_KEYS[host][0], "") or "")


def all_benched() -> bool:
    """Every host that writes summaries runs a summariser the bench measured
    the v10 prompts on (archive_backfill.summary_offered)."""
    from src.services.model_catalog import is_benched_summarizer
    return all(is_benched_summarizer(configured(h)) for h in enrich_hosts())


def host_url(host: str) -> str:
    from src.services.ollama_hosts import main_host, pc_host
    h = pc_host() if host == "pc" else main_host()
    if h is None:
        raise keyed(ValueError, "err.switch.no_node")
    return h.url.rstrip("/")


def host_label(host: str) -> str:
    if host != "pc":
        return "this server"
    try:
        from src.services.pc_host import node_name
        return node_name()
    except Exception:  # noqa: BLE001 - a label only
        return "the node"


# ── advice ──────────────────────────────────────────────────────────────────
def _curator_floor(model: str) -> float | None:
    from src.services.model_catalog import CURATOR_MODELS, load_matrix, need_gb
    cur = next((e for e in CURATOR_MODELS if e["model"] == _norm(model)), None)
    return need_gb(cur, "curator", load_matrix())[0] if cur else None


def card_gb(host: str = "main") -> float | None:
    """The VRAM a host's summariser can count on. This server: what its
    curator needs (catalog figure). The node: the card its agent reports,
    else its curator's figure. None when neither is known."""
    from src.config import settings
    if host == "pc":
        try:
            from src.services.host_advice import node_card
            vram = node_card().get("vram_gb")
        except Exception:  # noqa: BLE001 - no agent: the curator floor
            vram = None
        return vram or _curator_floor(getattr(settings, "PC_BASE_CURATOR_MODEL", ""))
    return _curator_floor(settings.BASE_CURATOR_MODEL)


def ram_gb(host: str) -> float | None:
    """The system RAM an offloaded tier can use on the host: the node's as
    its agent reports it, None (no RAM check) for this server and for an
    agent that does not report it - the wizard's rule for an unread size."""
    if host != "pc":
        return None
    try:
        from src.services.host_advice import node_card
        return node_card().get("ram_gb")
    except Exception:  # noqa: BLE001 - unknown RAM: no RAM check
        return None


def recommend(vram_gb: float | None, ram_gb: float | None = None) -> dict | None:
    """The first summariser that fits, with the wizard's logic; on an
    unknown card the catalog's first."""
    from src.services.model_catalog import recommend_models
    rows = recommend_models(vram_gb, set(), ram_gb=ram_gb)["summarizer"]
    if vram_gb is None:
        return rows[0] if rows else None
    return next((r for r in rows if r["fits"]), None)


def stale_counts() -> dict:
    """{"by_category": {category: stale}, "total": n} from the backfill
    counts (one SQL count per category), cached for _COUNTS_S."""
    now = time.monotonic()
    if _counts["value"] is not None and now - _counts["at"] < _COUNTS_S:
        return _counts["value"]
    from src.cache.metadata_cache import MetadataCache
    from src.services.archive_backfill import summary_counts
    cache = MetadataCache()
    try:
        rows = summary_counts(cache)
    finally:
        cache.close()
    by = {r["key"].split(":", 1)[1]: r["missing"] for r in rows if r["missing"]}
    value = {"by_category": by, "total": sum(by.values())}
    _counts.update(at=now, value=value)
    return value


def advise() -> dict | None:
    """What the bell should offer, or None: every summarising host runs a
    benched summariser already, or a host that needs the switch has no tier
    that fits its card. {"changes": [{host, current, desired, offload,
    size_gb, bench_pct}], "key"}. No counts: those are read only when the
    notice shows (stale_counts)."""
    from src.services.model_catalog import is_benched_summarizer
    changes = []
    # One model for every host: the server's if the bench measured it, else
    # the tier that fits the server's card.
    current = configured("main")
    if is_benched_summarizer(current):
        target = current
    else:
        rec = recommend(card_gb("main"), ram_gb("main"))
        if not rec:
            logger.info("[summariser switch] no summariser tier fits %s's card: no notice",
                        host_label("main"))
            return None
        target = rec["model"]
        changes.append(_change("main", current, rec))
    if "pc" in enrich_hosts():
        # The server's model where the node's card holds it; a smaller card
        # gets the best tier it does hold (a second model beats none).
        rec = row_for(target, "pc") or recommend(card_gb("pc"), ram_gb("pc"))
        if not rec:
            logger.info("[summariser switch] no summariser tier fits %s's card: no notice",
                        host_label("pc"))
            return None
        if configured("pc") != _norm(rec["model"]):
            changes.append(_change("pc", configured("pc"), rec))
    if not changes:
        return None
    return {"changes": changes,
            "key": "|".join(f"{c['host']}:{c['current']}->{c['desired']}" for c in changes)}


def _change(host: str, current: str, rec: dict) -> dict:
    return {"host": host, "current": current, "desired": rec["model"],
            "offload": bool(rec.get("offload")), "size_gb": rec.get("vram_gb"),
            "bench_pct": rec.get("bench_pct")}


def row_for(model: str, host: str) -> dict | None:
    """The catalog row of ``model`` for ``host``'s card, when it fits there
    (an unknown card: when the catalog has it)."""
    from src.services.model_catalog import recommend_models
    vram = card_gb(host)
    rows = recommend_models(vram, set(), ram_gb=ram_gb(host))["summarizer"]
    row = next((r for r in rows if _norm(r["model"]) == _norm(model)), None)
    return row if row and (vram is None or row["fits"]) else None


def _cached_advice() -> dict | None:
    now = time.monotonic()
    if now - _cache["at"] >= _CACHE_S:
        _cache.update(at=now, advice=advise())
    return _cache["advice"]


def forget() -> None:
    _cache["at"] = float("-inf")
    _counts["at"] = float("-inf")


def _key(a: dict) -> str:
    return a["key"]


def _measured_fits(m: dict, a: dict) -> bool:
    """A measurement stays good while the advice still moves its host to
    its model: seconds per summary on one machine do not change when the
    other host's line of the advice does (a node that reports its RAM
    after an update, a restart before the node's card is read again)."""
    if m.get("key") == a["key"]:
        return True
    return any(c["host"] == m.get("host") and _norm(c["desired"]) == _norm(m.get("model"))
               for c in a["changes"])


def measure_target(a: dict) -> dict:
    """The change to time: the one on the host enrichment goes to now, so
    the estimate is for the machine that will do the work."""
    from src.services.llm_lane import _enrich_host
    now = _enrich_host()
    return next((c for c in a["changes"] if c["host"] == now), a["changes"][0])


# ── estimate ────────────────────────────────────────────────────────────────
def estimate(sec_per_call: float, stale: int) -> dict:
    """Seconds per summary x summaries to redo, and how to say it (by key,
    notifications.localise)."""
    total = max(0.0, float(sec_per_call)) * max(0, int(stale))
    if total < 3600:
        text = {"i18n": "bell.sum_est_min", "vars": {"n": max(1, round(total / 60))}}
    else:
        h = total / 3600
        text = {"i18n": "bell.sum_est_h", "vars": {"h": f"{h:.0f}" if h >= 10 else f"{h:.1f}"}}
    return {"seconds": round(total), "text": text}


async def time_calls(raws: list[dict], run, clock=time.monotonic) -> list[float]:
    """Wall seconds of each ``run(raw)`` that returned True (a summary the
    model wrote). The summaries are not kept: ``run`` reports only whether
    there was one, and a call that fell back without the model is left out
    rather than timed as a fast summary."""
    out = []
    for raw in raws:
        t0 = clock()
        ok = await run(raw)
        if ok:
            out.append(clock() - t0)
    return out


def _counts_line(counts: dict) -> list:
    """"Movies 1,200, Shows 300" as parts (by key): bell.sum_count each."""
    items = list((counts.get("by_category") or {}).items())
    return [{"i18n": "bell.sum_count", "vars": {"cat": {"i18n": f"bell.cat.{c}"}, "n": {"num": n},
                                                 "sep": "," if i < len(items) - 1 else ""}}
            for i, (c, n) in enumerate(items)]


# ── bell ────────────────────────────────────────────────────────────────────
def bell_items(lang: str | None = None) -> list[dict]:
    """The measurement or switch that runs, what the last switch did, the
    offer. Words by key; ``lang`` fills them in (notifications.localise)."""
    from src.services.notifications import localised
    state = load_state()
    if _running["on"] in ("measure", "switch"):
        what = "measuring" if _running["on"] == "measure" else "switching"
        return localised([{"id": f"summariser-switch:{what}", "kind": "summariser_switch", "severity": "info",
                           "i18n": {"title": f"bell.sum_{what}_title", "text": f"bell.sum_{what}_text"},
                           "action": None}], lang)
    return localised(_done_items(state) + _offer_items(state), lang)


def _done_items(state: dict) -> list[dict]:
    done = state.get("done")
    if not done:
        return []
    then = done.get("resummarise")
    then = {"i18n": f"bell.sum_then_{then}"} if then in ("started", "later", "busy") else ""
    return [{"id": f"summariser-switch-done:{done.get('at', '')}", "kind": "summariser_switch",
             "severity": "info",
             "i18n": {"title": "bell.sum_done_title", "text": "bell.sum_done_text",
                      "vars": {"model": done.get("model"), "then": then}},
             "action": {"key": "summariser_ack", "label": "", "i18n": "bell.ok"}}]


def _bench_words(pct) -> dict:
    return ({"i18n": "bell.sum_bench_better", "vars": {"pct": pct}} if pct and pct > 50
            else {"i18n": "bell.sum_bench_level"})


def _change_line(c: dict, split: bool) -> dict:
    card = ({"i18n": "bell.sum_card_this"} if not split else
            {"i18n": "bell.sum_card_server"} if c["host"] == "main" else
            {"i18n": "bell.sum_card_node", "vars": {"node": host_label("pc")}})
    return {"i18n": "bell.sum_change", "vars": {
        "desired": c["desired"], "current": c["current"], "card": card,
        "bench": _bench_words(c.get("bench_pct")),
        "offload": {"i18n": "bell.sum_offload"} if c["offload"] else ""}}


def _offer_items(state: dict) -> list[dict]:
    a = _cached_advice()
    if not a:
        return []
    key = _key(a)
    if key in (state.get("kept") or []):
        return []
    until = state.get("later_until")
    if until and until.get("key") == key and until.get("at", "") > datetime.utcnow().isoformat():
        return []
    counts = stale_counts()
    split = len(enrich_hosts()) > 1
    parts = [_change_line(c, split) for c in a["changes"]]
    parts.append({"i18n": "bell.sum_redo", "vars": {"n": counts["total"], "total": {"num": counts["total"]},
                                                    "cats": _counts_line(counts)}}
                 if counts["total"] else {"i18n": "bell.sum_redo_none"})
    after = {h: next((c["desired"] for c in a["changes"] if c["host"] == h), configured(h))
             for h in enrich_hosts()}
    if split and len(set(after.values())) == 1:
        parts.append({"i18n": "bell.sum_same_both"})
    err = state.get("error")
    if err:
        parts.insert(0, {"i18n": "bell.sum_failed", "vars": {"error": err[:400]}})
    title = {"title": "bell.sum_offer_title", "text": "bell.parts"}
    m = state.get("measured")
    if m and _measured_fits(m, a):
        if counts["total"]:
            est = estimate(m["sec_per_call"], counts["total"])
            where = ({"i18n": "bell.sum_on", "vars": {"node": host_label(m["host"])}}
                     if split and m.get("host") else "")
            parts.insert(0, {"i18n": "bell.sum_estimate", "vars": {
                "est": est["text"], "n": counts["total"], "total": {"num": counts["total"]},
                "model": m["model"], "where": where, "sec": f"{m['sec_per_call']:.0f}"}})
        return [{"id": f"summariser-switch:measured:{key}", "kind": "summariser_switch",
                 "severity": "warn" if err else "info",
                 "i18n": title | {"vars": {"parts": parts}},
                 "action": {"key": "summariser_switch_now", "label": "", "i18n": "bell.sum_switch_now"},
                 "secondary": {"key": "summariser_switch_later", "label": "", "i18n": "bell.sum_switch_later"},
                 "tertiary": {"key": "summariser_keep", "label": "", "i18n": "bell.keep_current"}}]
    target = measure_target(a)
    return [{"id": f"summariser-switch:{key}", "kind": "summariser_switch",
             "severity": "warn" if err else "info",
             "i18n": title | {"vars": {"parts": parts}},
             "action": {"key": "summariser_measure", "label": "", "i18n": "bell.sum_measure",
                        "arg": f"{target['desired']}@{target['size_gb'] or 0}"},
             "secondary": {"key": "summariser_later", "label": "", "i18n": "bell.later"},
             "tertiary": {"key": "summariser_keep", "label": "", "i18n": "bell.keep_current"}}]


def keep() -> str:
    """Quiet until the recommendation changes again."""
    a = advise()
    if not a:
        return ""
    state = load_state()
    kept = list(state.get("kept") or [])
    if _key(a) not in kept:
        kept.append(_key(a))
    state.update(kept=kept, error=None)
    state.pop("measured", None)
    save_state(state)
    forget()
    logger.info("[summariser switch] owner keeps %s", _key(a))
    return _key(a)


def later() -> None:
    a = advise()
    if a:
        at = (datetime.utcnow() + timedelta(days=LATER_DAYS)).isoformat()
        _update(later_until={"key": _key(a), "at": at})
    forget()


def ack() -> None:
    state = load_state()
    state.pop("done", None)
    save_state(state)


# ── starting a measurement or switch ───────────────────────────────────────
class Busy(RuntimeError):
    """A measurement, switch or enrichment run holds the way (HTTP 409)."""


def prepare(kind: str) -> dict:
    """The advice to act on, checked (blocking: run it in a thread).
    ValueError: nothing to switch. Busy: an enrichment run goes, the node a
    switch would build on is away, or the machine to measure on cannot take
    it now (its card held). Nothing is stored for a refusal."""
    from src.services.app_state import get_state
    a = advise()
    if not a:
        raise keyed(ValueError, "err.switch.no_summariser")
    # A refusal is answered (409, a toast) and not kept: the bell's "did
    # not finish" line is for attempts that started.
    if get_state(LOCK_KEY) == "1":
        raise keyed(Busy, "err.switch.enriching")
    # A switch builds (maintenance: reachable is enough, it fixes a drifting
    # bake); a measurement is work and needs the node as it would run.
    from src.services.ollama_hosts import pc_reachable, pc_usable
    if kind == "switch" and any(c["host"] == "pc" for c in a["changes"]) and not pc_reachable():
        raise keyed(Busy, "err.switch.node_off_switch", host=host_label("pc"))
    if kind == "measure":
        target = measure_target(a)
        if target["host"] == "pc":
            if not pc_usable():
                raise keyed(Busy, "err.switch.node_off_measure", host=host_label("pc"))
        else:
            from src.services.llm_lane import GPU, SUMMARIZER, lane
            if lane(SUMMARIZER) != GPU:
                raise keyed(Busy, "err.switch.gpu_busy")
    return a


def claim(kind: str) -> None:
    """Mark the switch busy, atomically: one measurement or switch at a time.
    The task this starts clears it (``release``) when it ends."""
    with _claim_lock:
        if _running["on"]:
            raise keyed(Busy, "err.switch.summariser_busy")
        _running["on"] = kind


def release() -> None:
    with _claim_lock:
        _running["on"] = None


async def _hold_enrichment() -> None:
    """Take the enrichment lock for the measurement or switch: no enrichment
    run starts under it. Raises Busy when a run got in first."""
    from src.database.runner import run_write
    from src.services.app_state import acquire_state_lock
    if not await run_write(acquire_state_lock, LOCK_KEY):
        raise keyed(Busy, "err.switch.enrich_first")


async def _free_enrichment() -> None:
    from src.database.runner import run_write
    from src.services.app_state import release_state_lock
    await run_write(release_state_lock, LOCK_KEY)


# ── measure ─────────────────────────────────────────────────────────────────
async def _ensure_pulled(url: str, model: str) -> bool:
    from src.services.setup_wizard import model_exists, pull_ollama_model
    if await model_exists(url, model):
        return True
    return await pull_ollama_model(url, model)


def measure_place(offload: bool) -> dict:
    """The options the candidate would run with in production: the bake's
    window, and all layers on the card unless the tier needs RAM offload
    (then llama.cpp splits it, as SUMMARIZER_NUM_GPU=-1 does)."""
    return {"num_ctx": MEASURE_CTX, **({} if offload else {"num_gpu": 99})}


async def _load(url: str, model: str, place: dict) -> None:
    """Load the model once with the measured calls' options, generating
    nothing, so its load time stays out of the measurement."""
    from src.services.pc_guard import ollama_client
    async with ollama_client(timeout=600) as client:
        r = await client.post(f"{url}/api/generate",
                              json={"model": model, "keep_alive": "5m", "options": place})
    if r.status_code != 200:
        raise RuntimeError(f"loading {model} failed: HTTP {r.status_code}")


async def _unload(url: str, model: str) -> None:
    from src.services.pc_guard import ollama_client
    try:
        async with ollama_client(timeout=60) as client:
            await client.post(f"{url}/api/generate", json={"model": model, "keep_alive": 0})
    except Exception as e:  # noqa: BLE001 - it unloads by itself after five minutes
        logger.info("[summariser switch] unloading %s: %s", model, e)


async def measure(a: dict) -> dict:
    """Time MEASURE_TITLES real stale summaries on the candidate, results
    discarded. Never raises; the bell carries the outcome. Runs under a
    ``claim("measure")`` and releases it."""
    from src.services.archive_backfill import stale_raw_samples
    from src.services.llm_priority import make_room_for_summarizer
    from src.services.media_enricher import summarize_with_small_llm
    from src.services.task_monitor import task_monitor
    target = measure_target(a)
    model = target["desired"]
    url = None
    held = False
    from src.services.i18n import spec
    task = task_monitor.create(name=spec("task.measure.name", model=model),
                               category="enrichment", total=MEASURE_TITLES)
    task_monitor.start(task)
    try:
        await _hold_enrichment()
        held = True
        url = host_url(target["host"])
        raws = await asyncio.to_thread(stale_raw_samples, MEASURE_TITLES)
        if len(raws) < MIN_VALID:
            raise RuntimeError(f"only {len(raws)} stale summaries with cached source data "
                               f"to measure on (needs {MIN_VALID})")
        task_monitor.update(task, total=len(raws), message=spec("task.measure.pull", model=model))
        if not await _ensure_pulled(url, model):
            raise RuntimeError(f"pulling {model} failed - see the log")
        from src.services.llm_lane import _enrich_host
        if target["host"] == _enrich_host():
            # The card the summariser shares with the curator (llm_priority).
            await make_room_for_summarizer()
        place = measure_place(target["offload"])
        task_monitor.update(task, message=spec("task.measure.load", model=model))
        await _load(url, model, place)
        took: list[float] = []

        async def _run(raw) -> bool:
            t0 = time.monotonic()
            res = await summarize_with_small_llm(raw, model=model, url=url, place=place)
            took.append(time.monotonic() - t0)
            task_monitor.update(task, processed=len(took),
                                message=spec("task.measure.progress", done=len(took), n=len(raws)))
            # Activity's own rate would count the download and the load too.
            task_monitor.set_eta(task, (len(raws) - len(took)) * statistics.median(took))
            return "+llm" in str((res or {}).get("source") or "")   # the summary itself is dropped

        secs = await time_calls(raws, _run)
        if len(secs) < MIN_VALID:
            raise RuntimeError(f"only {len(secs)} of {len(raws)} test summaries came from the "
                               f"model (needs {MIN_VALID}); nothing was measured")
        per = statistics.median(secs)
        await asyncio.to_thread(store_speed, "summarizer", model, url, per, len(secs))
        result = {"key": _key(a), "host": target["host"], "model": model,
                  "sec_per_call": round(per, 2), "calls": len(secs),
                  "at": datetime.utcnow().isoformat(timespec="seconds")}
        await asyncio.to_thread(_update, measured=result, error=None)
        task_monitor.done(task, spec("task.measure.done", seconds=f"{per:.1f}", model=model))
        logger.info("[summariser switch] measured %s on %s: %.1f s a summary over %d titles",
                    model, target["host"], per, len(secs))
        return result
    except Exception as e:  # noqa: BLE001 - reported in the bell
        logger.warning("[summariser switch] measuring %s failed: %s", model, e, exc_info=True)
        await asyncio.to_thread(_update, error=f"measuring failed: {e}")
        task_monitor.done(task, spec("task.measure.failed", error=str(e)))
        return {}
    finally:
        if url:
            await _unload(url, model)
        if held:
            await _free_enrichment()
        release()
        forget()


# ── switch ──────────────────────────────────────────────────────────────────
def _reload() -> None:
    from src.services.setup_wizard import reload_settings
    reload_settings()


async def _build(host: str, desired: str) -> bool:
    """Bake curatarr-summarizer from ``desired`` on the host (pulled first
    if missing), the setup's own steps, then unload it so the next call
    loads the new bake (as model_autobuild does). The running bake is
    replaced only on success."""
    from src.prompts.persona import SUMMARIZER_SYSTEM_PROMPT
    from src.services.setup_wizard import create_bake
    url = host_url(host)
    if not await _ensure_pulled(url, desired):
        return False
    if not await create_bake(url, "curatarr-summarizer", desired, SUMMARIZER_SYSTEM_PROMPT, 8192):
        return False
    await _unload(url, "curatarr-summarizer")
    from src.services import node_match
    node_match.forget(host)     # the bake check reads the new one
    return True


async def _rollback(built: list[dict]) -> list[str]:
    """Put every host in ``built`` back on its old base. Returns a line for
    each host where that failed too: it now runs the new model while .env
    names the old one."""
    stranded = []
    for b in built:
        try:
            ok = await _build(b["host"], b["current"])
        except Exception as e:  # noqa: BLE001 - reported with the others
            logger.warning("[summariser switch] rebuilding %s from %s: %s",
                           host_label(b["host"]), b["current"], e)
            ok = False
        if not ok:
            logger.error("[summariser switch] rebuilding %s from %s failed too",
                         host_label(b["host"]), b["current"])
            who = host_label(b["host"])
            stranded.append(f"{who[:1].upper()}{who[1:]} is now on {b['desired']}; "
                            f"Settings > Rebuild models puts it back")
    return stranded


def _failed(what: str, stranded: list[str]) -> RuntimeError:
    return RuntimeError(what + "".join(f". {s}" for s in stranded))


# While a switch replaces the bakes and the settings follow, a summariser
# call outside enrichment (post-turn memory extraction, lyrics profiles) would
# send the old SUMMARIZER_NUM_GPU against the new bake. make_room_for_summarizer
# waits on this; the enrichment lock covers enrichment itself.
_switching = {"on": False}
SWITCH_WAIT_S = 1800


def switching() -> bool:
    return _switching["on"]


async def wait_while_switching(limit_s: float = SWITCH_WAIT_S, step_s: float = 0.5) -> None:
    """Hold a summariser call while a switch replaces the bake (at most
    ``limit_s``: a stuck switch never stops the summariser for good)."""
    waited = 0.0
    while _switching["on"] and waited < limit_s:
        await asyncio.sleep(step_s)
        waited += step_s


def env_changes(a: dict) -> dict:
    """The .env keys the switch writes, per changed host."""
    out = {}
    for c in a["changes"]:
        _attr, model_key, gpu_key = HOST_KEYS[c["host"]]
        out[model_key] = c["desired"]
        out[gpu_key] = -1 if c["offload"] else 99
    return out


async def switch(a: dict, resummarise_now: bool, user_id: int) -> dict:
    """Pull the new bases, then - with summariser calls held - build the
    summariser bake on every changed host, write .env once all builds worked
    and reload the settings; then re-summarise now or leave it to the
    Knowledge page. Any failure puts the rebuilt hosts back (a host where
    that fails too is named in the bell) and leaves .env as it was. Never
    raises. Runs under a ``claim("switch")`` and releases it."""
    from src.services.setup_wizard import current_env_config, update_env, write_env
    held = False
    handed_over = False
    built: list[dict] = []
    try:
        await _hold_enrichment()
        held = True
        # The downloads first, while every call still runs on the old bake.
        for c in a["changes"]:
            if not await _ensure_pulled(host_url(c["host"]), c["desired"]):
                raise RuntimeError(f"pulling {c['desired']} on {host_label(c['host'])} "
                                   f"failed - see the log")
        _switching["on"] = True
        for c in a["changes"]:
            if not await _build(c["host"], c["desired"]):
                raise _failed(f"building the summariser from {c['desired']} on "
                              f"{host_label(c['host'])} failed - see the log",
                              await _rollback(built))
            built.append(c)
        before = await asyncio.to_thread(current_env_config)
        try:
            wrote = True   # putting `before` back is harmless if this write never landed
            await asyncio.to_thread(update_env, env_changes(a))   # written and reloaded
        except Exception as e:  # noqa: BLE001 - the bakes go back to match the .env
            if wrote:
                try:
                    await asyncio.to_thread(write_env, before)
                    _reload()
                except Exception as e2:  # noqa: BLE001 - named in the error below
                    logger.error("[summariser switch] putting .env back failed: %s", e2)
            raise _failed(f"writing .env failed: {e}", await _rollback(built))
        _switching["on"] = False
        how = "later"
        if resummarise_now:
            from src.services.archive_backfill import summary_offered
            if summary_offered():
                how = "started"
                handed_over = True        # the run releases the lock when it ends
                _start_resummarise(user_id)
        await asyncio.to_thread(_update, error=None, measured=None, done={
            "at": datetime.utcnow().isoformat(timespec="seconds"),
            "model": ", ".join(dict.fromkeys(c["desired"] for c in a["changes"])),
            "resummarise": how})
        logger.info("[summariser switch] switched %s, re-summarise: %s", _key(a), how)
        return {"ok": True, "resummarise": how}
    except Exception as e:  # noqa: BLE001 - reported in the bell
        logger.error("[summariser switch] %s failed: %s", _key(a), e, exc_info=True)
        await asyncio.to_thread(_update, error=str(e))
        return {"ok": False, "error": str(e)}
    finally:
        _switching["on"] = False
        if held and not handed_over:
            await _free_enrichment()
        release()
        forget()


def _start_resummarise(user_id: int) -> None:
    """Every category's stale summaries, as one enrichment run. The caller
    holds the enrichment lock; the run releases it."""
    from src.routers.enrichment import _run_resummarise
    from src.services.archive_backfill import SUMMARY_CATEGORIES
    track_task(_run_resummarise(list(SUMMARY_CATEGORIES), user_id), name="resummarise")
