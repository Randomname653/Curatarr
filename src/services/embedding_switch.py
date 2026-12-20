"""A better search model is available: offer the switch once.

An update never changes what an install runs. The recommended embedding
model (model_catalog.EMBEDDING_MODELS, first entry) beat nomic on every
measure of the embedding bench, but switching re-embeds the whole library,
so the bell asks once (admin only), the way pitcher_switch does:

* offer      "A better search model is available": what gets better, how
             long it takes for THIS library. With a graphics card on the
             embed host the bell asks where: on the GPU (minutes; only while
             no other model needs the card) or on the CPU (hours). Keep
             current either way.
* running    the migration's own progress (services/embedding_migration).
* done       "Search model changed", OK and Undo. Undo is the migration's
             rollback (profile, collections and memory vectors).
* clean up   a week later: remove the old index (the collections the old
             model's vectors are in) and the old model's file.

A new install never sees any of this: the setup starts it on the
recommended model (``start_profile_for_new_install``). Keep is remembered
for exactly this change.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from datetime import datetime, timedelta

from src.services.i18n import keyed, spec

logger = logging.getLogger(__name__)

STATE_KEY = "embedding_switch"
UNDO_DAYS = 7
# Until this machine has been measured (probe() below): embeddinggemma on
# the CPU over a copy of a library (a desktop CPU).
DOCS_PER_S = 10.7
PHRASES_PER_S = 46.0
# The recommended model's speed against the one it replaces, both timed on
# the same CPU (embedding bench). Used when only the current
# model can be timed because the new one is not downloaded yet.
SPEED_RATIO = {("nomic-embed-text-v2-moe", "embeddinggemma"): 1.2}
CALIBRATION_DAYS = 7
# The probe embeds for a fixed time, not a fixed count: one or two batches
# on a server that is also running other containers say more about that moment
# than about the hours a switch takes. The median batch rate ignores a few
# slow (or fast) batches.
_PROBE_DOCS, _PROBE_PHRASES = 320, 640
PROBE_SECONDS = 30            # per kind: documents, then phrases
GPU_PROBE_SECONDS = 10        # the card is fast, and someone else's soon
PROBE_VERSION = 4             # stored with the rates; an older one is measured again
_probe = {"on": False}
# Runs that lean on the vector store: the migration waits for them.
_BUSY = ("curation", "recs")
_running: dict = {"task": None}
_start_lock = threading.Lock()   # start() runs on worker threads: one check-and-claim at a time
# Every open client polls the bell; change() counts the collections.
_cache = {"at": float("-inf"), "change": None}
_CACHE_S = 60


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


def recommended() -> str:
    from src.services.model_catalog import EMBEDDING_MODELS
    return EMBEDDING_MODELS[0]["model"]


def _counts() -> tuple[int, int]:
    """(documents, phrases) the live profile's collections hold."""
    from src.services.embed_service import get_profile
    from src.services.embedding_migration import phrases_name
    from src.vector_store.chromadb_wrapper import get_chroma_db
    db = get_chroma_db()
    names = {getattr(c, "name", c) for c in db.client.list_collections()}
    prof = get_profile()
    docs = db.client.get_collection(prof["collection"]).count() if prof.get("collection") in names else 0
    pn = phrases_name(prof)
    phrases = db.client.get_collection(pn).count() if pn in names else 0
    return docs, phrases


def minutes(docs: int, phrases: int, rates: dict | None = None) -> int:
    d = (rates or {}).get("docs_per_s") or DOCS_PER_S
    p = (rates or {}).get("phrases_per_s") or PHRASES_PER_S
    return max(1, round((docs / d + phrases / p) / 60))


def _rate(url: str, model: str, texts: list, fmt: str, seconds: float = PROBE_SECONDS,
          gpu: bool = False) -> float:
    """Texts per second for ``model`` on ``url``, the way production embeds
    (CPU, 32 a call): batches over the sample, round and round, for
    ``seconds`` (at least three), and the median of their rates. The first
    call loads the model and is not counted."""
    import itertools
    import statistics
    import time

    import httpx
    from src.services import embed_models
    from src.services.http_client import tls_context
    batches = [texts[i:i + 32] for i in range(0, len(texts), 32)]
    with httpx.Client(verify=tls_context(), timeout=300) as cl:
        from src.services.embed_service import GPU_ALL_LAYERS
        # Explicit on the card too: without num_gpu Ollama keeps the CPU
        # runner the CPU timing just loaded (see embed_service._post_embed).
        opts = {"num_gpu": GPU_ALL_LAYERS if gpu else 0, "num_ctx": 512}

        def call(batch) -> float:
            t0 = time.perf_counter()
            r = cl.post(f"{url}/api/embed", json={
                "model": model, "input": [embed_models.apply(fmt, t) for t in batch],
                "keep_alive": "30s" if gpu else "2m", "options": opts})
            r.raise_for_status()
            return len(batch) / max(1e-6, time.perf_counter() - t0)
        call(batches[0])
        rates: list = []
        end = time.monotonic() + seconds
        for b in itertools.cycle(batches):
            rates.append(call(b))
            if len(rates) >= 3 and time.monotonic() >= end:
                break
        return statistics.median(rates)


def probe(c: dict) -> dict:
    """Time the embedder on the machine that will do the work, over a few
    of this library's own documents and phrases (PROBE_SECONDS each, the
    median batch rate), and store the rates.
    The new model when it is downloaded, else the current one scaled by
    SPEED_RATIO. Blocking (about a minute of CPU, once a week)."""
    import httpx
    from src.services import embed_models
    from src.services.embed_service import get_profile
    from src.services.embedding_migration import phrases_name, target_profile
    from src.services.ollama_hosts import ollama_for
    from src.vector_store.chromadb_wrapper import get_chroma_db
    url = ollama_for("embed").rstrip("/")
    prof = get_profile()
    client = get_chroma_db().client
    docs = client.get_collection(prof["collection"]).get(
        limit=_PROBE_DOCS, include=["documents"]).get("documents") or []
    try:
        phrases = client.get_collection(phrases_name(prof)).get(
            limit=_PROBE_PHRASES, include=["documents"]).get("documents") or []
    except Exception:  # noqa: BLE001 - no phrase index: phrases need no time
        phrases = []
    tags = httpx.get(f"{url}/api/tags", timeout=10).json().get("models") or []
    have = {embed_models.base_name(m.get("name", "")) for m in tags}
    timed = c["desired"] if embed_models.base_name(c["desired"]) in have else c["current"]
    fmt = embed_models.formats(target_profile(timed) or prof)["document"]
    scale = 1.0 if timed == c["desired"] else SPEED_RATIO.get((c["current"], c["desired"]), 1.0)
    docs = [d or "" for d in docs]
    phrases = [p or "" for p in phrases]
    # Never beside a running switch: its CPU pages and the card timing make
    # Ollama reload the same model between CPU and GPU before every batch.
    # Measured that way, the card came out many times slower than
    # the CPU; measured alone it is far faster.
    if _running["task"] is not None:
        raise RuntimeError("a switch is running - not measured beside it")
    rates = {"docs_per_s": round(_rate(url, timed, docs, fmt) * scale, 2),
             "phrases_per_s": (round(_rate(url, timed, phrases, fmt) * scale, 2)
                               if phrases else None),
             "gpu": _probe_gpu(url, timed, docs, phrases, fmt, scale),
             "timed": timed, "host": url, "for": _key(c), "v": PROBE_VERSION,
             "at": datetime.utcnow().isoformat(timespec="seconds")}
    if _running["task"] is not None:
        raise RuntimeError("a switch started while measuring - the timing is not kept")
    gpu = rates["gpu"]
    if gpu and gpu["docs_per_s"] <= rates["docs_per_s"]:
        # A card is never slower than the CPU for an embedder; a timing that
        # says so was disturbed (another tenant reloading it). Not offered.
        logger.warning("[embedding switch] the card timed slower than the CPU (%s vs %s docs/s) "
                       "- not offering the GPU this time", gpu["docs_per_s"], rates["docs_per_s"])
        rates["gpu"] = None
    state = load_state()
    state["calibration"] = rates
    save_state(state)
    forget()
    logger.info("[embedding switch] measured %s on %s: %s docs/s, %s phrases/s, GPU %s%s", timed,
                url, rates["docs_per_s"], rates["phrases_per_s"], rates["gpu"],
                f" (x{scale} for {c['desired']})" if scale != 1.0 else "")
    return rates


def _ps(url: str) -> list | None:
    import httpx
    try:
        return httpx.get(f"{url}/api/ps", timeout=5).json().get("models") or []
    except Exception:  # noqa: BLE001 - unknown counts as a busy card
        return None


def _card_free(url: str, model: str) -> bool:
    """No other model on the card and no curator slot taken. Blocking."""
    from src.services import embed_models, llm_priority
    if any(ln.gate.locked() for ln in llm_priority.lanes()):
        return False
    ps = _ps(url)
    return ps is not None and not any(
        embed_models.base_name(m.get("name", "")) != embed_models.base_name(model)
        and (m.get("size_vram") or 0) > 0 for m in ps)


def _probe_gpu(url: str, model: str, docs: list, phrases: list, fmt: str,
               scale: float) -> dict | None:
    """The same timing on the graphics card, when the embed host has one and
    it is free now: {"docs_per_s", "phrases_per_s"}, else None (no card, or
    a busy one - the offer then asks nothing about it)."""
    from src.services import embed_models
    if not docs or not _card_free(url, model):
        return None
    d = _rate(url, model, docs, fmt, seconds=GPU_PROBE_SECONDS, gpu=True)
    on_card = any(embed_models.base_name(m.get("name", "")) == embed_models.base_name(model)
                  and (m.get("size_vram") or 0) > 0 for m in (_ps(url) or []))
    if not on_card:
        return None          # Ollama found no card: the CPU timing is all there is
    p = _rate(url, model, phrases, fmt, seconds=GPU_PROBE_SECONDS, gpu=True) if phrases else None
    return {"docs_per_s": round(d * scale, 2),
            "phrases_per_s": round(p * scale, 2) if p else None}


def ollama_for_embed() -> str:
    from src.services.ollama_hosts import ollama_for
    return ollama_for("embed").rstrip("/")


def _calibration(c: dict, measure: bool = True) -> dict | None:
    """This machine's measured rates for this change, or None while a
    measurement is pending (started in the background, once, when
    ``measure`` and no switch runs). A failed measurement is stored too
    ({"failed": True}): the offer then falls back to the bench rates
    instead of waiting forever."""
    import threading
    from src.services.ollama_hosts import ollama_for
    cal = load_state().get("calibration") or {}
    since = (datetime.utcnow() - timedelta(days=CALIBRATION_DAYS)).isoformat()
    host = ollama_for("embed").rstrip("/")
    # A measurement of an older probe version is measured again: v1 knew
    # nothing about the card, v2 timed the card on a CPU runner (no num_gpu),
    # v3 could run beside a switch.
    fresh = (cal.get("for") == _key(c) and cal.get("host") == host
             and cal.get("at", "") >= since and cal.get("v") == PROBE_VERSION)
    if fresh:
        return cal
    if measure and not _probe["on"] and _running["task"] is None:
        _probe["on"] = True

        def run():
            try:
                probe(c)
            except Exception as e:  # noqa: BLE001 - the bench rates stand in
                logger.warning("[embedding switch] measuring the embedder failed: %s", e)
                try:
                    state = load_state()
                    state["calibration"] = {"failed": True, "for": _key(c), "host": host,
                                            "v": PROBE_VERSION, "gpu": None,
                                            "at": datetime.utcnow().isoformat(timespec="seconds")}
                    save_state(state)
                except Exception as e2:  # noqa: BLE001 - asked again on the next look
                    logger.warning("[embedding switch] could not record the failed measurement: %s", e2)
            finally:
                _probe["on"] = False
                forget()
        threading.Thread(target=run, name="embedding-probe", daemon=True).start()
    return None


def change(measure: bool = True) -> dict | None:
    """``{"current", "desired", "docs", "phrases", "minutes", "measuring",
    ...}`` when the live model is not the recommended one and the
    recommended one has a calibrated profile; None otherwise.
    ``measuring``: this machine is being timed, the offer waits for it.
    Blocking."""
    from src.services import embed_models
    from src.services.embed_service import get_profile
    from src.services.embedding_migration import target_profile
    desired = recommended()
    current = embed_models.base_name(get_profile().get("model", ""))
    if current == embed_models.base_name(desired) or target_profile(desired) is None:
        return None
    docs, phrases = _counts()
    if not docs:
        return None
    c = {"current": current, "desired": desired, "docs": docs, "phrases": phrases}
    cal = _calibration(c, measure=measure)
    ok = bool(cal) and not cal.get("failed")
    c.update(minutes=minutes(docs, phrases, cal if ok else None), measured=ok,
             measuring=cal is None,
             gpu_minutes=minutes(docs, phrases, cal["gpu"]) if ok and cal.get("gpu") else None)
    return c


def _cached_change() -> dict | None:
    import time
    now = time.monotonic()
    if now - _cache["at"] >= _CACHE_S:
        _cache.update(at=now, change=change())
    return _cache["change"]


def forget() -> None:
    _cache["at"] = float("-inf")


def _key(c: dict) -> str:
    return f"{c['current']}->{c['desired']}"


def _duration(m: int) -> dict:
    """"about 40 minutes" / "about 3 hours", by key."""
    if m < 90:
        return {"i18n": "bell.about_minutes", "vars": {"n": m}}
    return {"i18n": "bell.about_hours", "vars": {"n": round(m / 60)}}


def _offer(state: dict) -> list[dict]:
    c = _cached_change()
    if not c or _key(c) in (state.get("kept") or []):
        return []
    if c.get("measuring"):
        # Nothing in the bell until this machine is timed, CPU and card;
        # then the offer comes once, with every number. An offer made before
        # the timing would show the bench machine's minutes and no GPU
        # choice, and could be clicked within the minute the timing takes.
        return []
    measured = {"i18n": "bell.emb_measured"} if c.get("measured") else ""
    if c.get("gpu_minutes"):
        where = {"i18n": "bell.emb_where_gpu", "vars": {"gpu": _duration(c["gpu_minutes"]),
                                                       "cpu": _duration(c["minutes"]), "measured": measured}}
    else:
        where = {"i18n": "bell.emb_where_cpu", "vars": {"cpu": _duration(c["minutes"]), "measured": measured}}
    err = state.get("error")
    if err == "cancelled":              # the owner's own cancel is no failure to report
        err = None
    parts = [{"i18n": "bell.emb_failed", "vars": {"error": err[:160]}}] if err else []
    parts.append({"i18n": "bell.emb_offer_text",
                  "vars": {"desired": c["desired"], "current": c["current"], "docs": {"num": c["docs"]},
                           "phrases": {"num": c["phrases"]}, "where": where, "days": UNDO_DAYS}})
    return [{"id": f"embedding-switch:{_key(c)}", "kind": "embedding_switch",
             "severity": "warn" if err else "info",
             "i18n": {"title": "bell.emb_offer_title", "text": "bell.parts", "vars": {"parts": parts}},
             **({"action": {"key": "embedding_switch_gpu", "label": "", "i18n": "bell.emb_switch_gpu"},
                 "secondary": {"key": "embedding_switch", "label": "", "i18n": "bell.emb_on_cpu"},
                 "tertiary": {"key": "embedding_keep", "label": "", "i18n": "bell.keep_current"}}
                if c.get("gpu_minutes") else
                {"action": {"key": "embedding_switch", "label": "", "i18n": "bell.switch"},
                 "secondary": {"key": "embedding_keep", "label": "", "i18n": "bell.keep_current"}})}]


def _done(state: dict) -> list[dict]:
    done = state.get("done")
    if not done:
        return []
    out = []
    if not done.get("acked"):
        out.append({"id": f"embedding-switch-done:{done['at']}", "kind": "embedding_switch",
                    "severity": "info",
                    "i18n": {"title": "bell.emb_done_title", "text": "bell.emb_done_text",
                             "vars": {"new": done["to"], "old": done["from"], "until": done["undo_until"][:10]}},
                    "action": {"key": "embedding_ack", "label": "", "i18n": "bell.ok"},
                    "secondary": {"key": "embedding_undo", "label": "", "i18n": "bell.undo"}})
    elif datetime.utcnow().isoformat() >= done["undo_until"] and not done.get("cleaned"):
        out.append({"id": f"embedding-cleanup:{done['at']}", "kind": "embedding_switch",
                    "severity": "info",
                    "i18n": {"title": "bell.emb_cleanup_title", "text": "bell.emb_cleanup_text",
                             "vars": {"old": done["from"]}},
                    "action": {"key": "embedding_cleanup", "label": "", "i18n": "bell.remove"},
                    "secondary": {"key": "embedding_keep_old", "label": "", "i18n": "bell.keep_it"}})
    return out


def _progress(task):
    """'12,000 of 130,000 re-embedded, about 1 hour left' from the task's
    own rate (by key); its message while there is nothing to count yet."""
    eta = task.eta_s
    if task.total and task.processed:
        left = {"i18n": "bell.emb_left", "vars": {"dur": _duration(max(1, round(eta / 60)))}} if eta else ""
        return {"i18n": "bell.emb_progress", "vars": {"done": {"num": task.processed},
                                                      "total": {"num": task.total}, "left": left}}
    return task.current_message() or {"i18n": "bell.starting"}


def bell_items(lang: str | None = None) -> list[dict]:
    """The running or stopping change, what the last one did, the offer.
    Words by key; ``lang`` fills them in (notifications.localise)."""
    from src.services.notifications import localised
    task = _running["task"]
    if task is not None and getattr(task, "cancelled", False):
        return localised([{"id": "embedding-switch:stopping", "kind": "embedding_switch", "severity": "info",
                           "i18n": {"title": "bell.emb_stopping_title", "text": "bell.emb_stopping_text"},
                           "action": None}], lang)
    if task is not None:
        return localised([{"id": "embedding-switch:running", "kind": "embedding_switch", "severity": "info",
                           "i18n": {"title": "bell.emb_running_title", "text": "bell.emb_running_text",
                                    "vars": {"progress": _progress(task)}},
                           "action": None}], lang)
    state = load_state()
    return localised(_done(state) + _offer(state), lang)


def keep() -> str:
    state = load_state()
    c = change(measure=False)
    key = _key(c) if c else ""
    kept = list(state.get("kept") or [])
    if key and key not in kept:
        kept.append(key)
    state.update(kept=kept, error=None)
    save_state(state)
    forget()
    logger.info("[embedding switch] owner keeps the current search model (%s)", key)
    return key


def ack() -> None:
    state = load_state()
    if state.get("done"):
        state["done"]["acked"] = True
        save_state(state)


def keep_old() -> None:
    """"Keep it" on the clean-up: asked again in another week."""
    state = load_state()
    if state.get("done"):
        state["done"]["undo_until"] = (datetime.utcnow() + timedelta(days=UNDO_DAYS)).isoformat(
            timespec="seconds")
        save_state(state)


def start(gpu: bool = False) -> dict:
    """The change a switch makes now, marked running; the caller runs
    ``switch`` in the background. ValueError when nothing is to change,
    RuntimeError when it runs already or a run that leans on the vector
    store is busy. Blocking."""
    from src.services.task_monitor import task_monitor
    # Runs on a worker thread: a double click must not pass the check twice.
    with _start_lock:
        if _running["task"] is not None:
            raise keyed(RuntimeError, "err.switch.running")
        busy = [t["name"] for t in task_monitor.get_running() if t.get("category") in _BUSY]
        if busy:
            raise keyed(RuntimeError, "err.switch.job_busy", job=busy[0])
        c = change(measure=False)
        if not c:
            raise keyed(ValueError, "err.switch.no_embedder")
        _running["task"] = task_monitor.create(
            name=spec("task.search_model.gpu" if gpu else "task.search_model.name", model=c["desired"]),
            category="maintenance", total=c["docs"])
        return c


async def switch(c: dict, gpu: bool = False) -> dict:
    """Pull the model if needed, run the migration, record the result.
    A run the owner cancelled records nothing: the offer comes back as it
    was. Never raises."""
    from src.services import embedding_migration as em
    from src.services.ollama_hosts import ollama_for
    from src.services.setup_wizard import model_exists, pull_ollama_model
    from src.services.task_monitor import task_monitor
    task = _running["task"]
    task_monitor.start(task)
    err, res = None, {}
    try:
        url = ollama_for("embed")
        if not await model_exists(url, c["desired"]):
            task_monitor.update(task, message=spec("task.measure.pull", model=c["desired"]))
            if not await pull_ollama_model(url, c["desired"]):
                raise RuntimeError(f"downloading {c['desired']} failed")
        res = await em.run_embedding_migration(task, c["desired"], gpu=gpu)
        if not res.get("ok"):
            err = ("cancelled" if res.get("cancelled")
                   else f"stopped before the switch ({res.get('reason', 'unknown')})")
    except Exception as e:  # noqa: BLE001 - reported in the bell, never raised
        logger.error("[embedding switch] %s", e, exc_info=True)
        err = str(e)
    finally:
        _running["task"] = None
        forget()
    if res.get("cancelled") or getattr(task, "cancelled", False):
        logger.info("[embedding switch] cancelled by the owner - nothing switched")
        return {"ok": False, "error": "cancelled"}
    state = await asyncio.to_thread(load_state)
    state["error"] = err
    if not err:
        now = datetime.utcnow()
        state["done"] = {"at": now.isoformat(timespec="seconds"), "from": c["current"],
                         "to": res.get("model", c["desired"]),
                         "undo_until": (now + timedelta(days=UNDO_DAYS)).isoformat(timespec="seconds")}
        task_monitor.done(task, spec("task.search_model.done", model=state["done"]["to"]))
    else:
        task_monitor.done(task, spec("task.search_model.failed", error=str(err)))
    await asyncio.to_thread(save_state, state)
    return {"ok": not err, "error": err}


async def undo() -> dict:
    """The Undo button: the migration's rollback; the offer comes back as
    kept, so the bell does not ask again at once."""
    from src.services import embedding_migration as em
    out = await em.rollback_embedding_migration()
    if out.get("ok"):
        state = await asyncio.to_thread(load_state)
        done = state.pop("done", None) or {}
        if done:
            kept = list(state.get("kept") or [])
            k = f"{done['from']}->{done['to']}"
            if k not in kept:
                kept.append(k)
            state["kept"] = kept
        await asyncio.to_thread(save_state, state)
    forget()
    return out


def cleanup() -> dict:
    """Remove the previous profile's collections and its vector file: the
    undo ends here. Blocking."""
    from src.services import embedding_migration as em
    from src.vector_store.chromadb_wrapper import get_chroma_db
    state = load_state()
    prev = em._read_prev()
    from src.services.embed_service import get_profile
    live = get_profile()
    removed = []
    if prev.get("collection") and prev.get("collection") != live.get("collection"):
        client = get_chroma_db().client
        for name in (prev["collection"], em.phrases_name(prev)):
            if name in (live.get("collection"), em.phrases_name(live)):
                continue        # never the live index
            try:
                client.delete_collection(name)
                removed.append(name)
            except Exception as e:  # noqa: BLE001 - absent already: nothing to free
                logger.info("[embedding switch] %s not removed: %s", name, e)
        try:
            em._vectors_file(prev["model"]).unlink(missing_ok=True)
        except OSError as e:
            logger.warning("[embedding switch] vector file not removed: %s", e)
    if state.get("done"):
        state["done"]["cleaned"] = True
        save_state(state)
    logger.info("[embedding switch] removed the old index: %s", removed)
    return {"removed": removed}


def start_profile_for_new_install(model: str) -> bool:
    """The setup's embedding model as the live profile - only on an install
    whose library has no vectors yet (nothing to migrate). An install with
    a corpus keeps its model; the bell offers the switch there. Blocking."""
    from src.services import embedding_migration as em
    from src.services.app_state import get_state
    from src.services.embed_service import set_profile
    target = em.target_profile(model or "")
    if target is None:
        return False
    try:
        if get_state("embedding_profile"):
            return False
        docs, _ = _counts()
        if docs:
            return False
        set_profile(target)
    except Exception as e:  # noqa: BLE001 - unreadable state or store: keep the default
        logger.warning("[embedding switch] could not start the new install on %s, "
                       "keeping the default model: %s", target["model"], e)
        return False
    logger.info("[embedding switch] new install starts on %s", target["model"])
    return True
