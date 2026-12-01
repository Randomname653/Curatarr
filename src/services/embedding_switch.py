"""A better search model is available: offer the switch once (2026-12-01).

An update never changes what an install runs. The recommended embedding
model (model_catalog.EMBEDDING_MODELS, first entry) beat nomic on every
measure of the embedding bench, but switching re-embeds the whole library,
so the bell asks once (admin only), the way pitcher_switch does:

* offer      "A better search model is available": what gets better, how
             long it takes for THIS library. Switch / Keep current.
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
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

STATE_KEY = "embedding_switch"
UNDO_DAYS = 7
# Measured on the CPU, the way production embeds (num_gpu 0), 2026-12-01:
# embeddinggemma over a copy of the owner's library. A slower NAS CPU takes
# longer; the estimate says "about".
DOCS_PER_S = 7.8
PHRASES_PER_S = 40.0
# Runs that lean on the vector store: the migration waits for them.
_BUSY = ("curation", "recs")
_running: dict = {"task": None}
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


def minutes(docs: int, phrases: int) -> int:
    return max(1, round((docs / DOCS_PER_S + phrases / PHRASES_PER_S) / 60))


def change() -> dict | None:
    """``{"current", "desired", "docs", "phrases", "minutes"}`` when the
    live model is not the recommended one and the recommended one has a
    calibrated profile; None otherwise. Blocking."""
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
    return {"current": current, "desired": desired, "docs": docs, "phrases": phrases,
            "minutes": minutes(docs, phrases)}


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


def _duration(m: int) -> str:
    if m < 90:
        return f"about {m} minutes"
    return f"about {round(m / 60)} hours"


def _offer(state: dict) -> list[dict]:
    c = _cached_change()
    if not c or _key(c) in (state.get("kept") or []):
        return []
    text = (f"{c['desired']} finds what you describe better than {c['current']}, above all "
            f"in German, and tells real matches from near misses more reliably (bench, "
            f"2026-12). Switching re-embeds your library - {c['docs']:,} titles and "
            f"{c['phrases']:,} theme phrases - in the background on the CPU, "
            f"{_duration(c['minutes'])}. Search, chat and recommendations keep working on "
            f"the current model until it is done, and you can undo it for {UNDO_DAYS} days.")
    err = state.get("error")
    if err:
        text = f"The last switch did not finish: {err[:160]}. " + text
    return [{"id": f"embedding-switch:{_key(c)}", "kind": "embedding_switch",
             "severity": "warn" if err else "info",
             "title": "A better search model is available", "text": text,
             "action": {"key": "embedding_switch", "label": "Switch"},
             "secondary": {"key": "embedding_keep", "label": "Keep current"}}]


def _done(state: dict) -> list[dict]:
    done = state.get("done")
    if not done:
        return []
    out = []
    if not done.get("acked"):
        out.append({"id": f"embedding-switch-done:{done['at']}", "kind": "embedding_switch",
                    "severity": "info", "title": "Search model changed",
                    "text": (f"Search, chat memory and recommendations now run on {done['to']} "
                             f"(was {done['from']}). Undo goes back to {done['from']} until "
                             f"{done['undo_until'][:10]}."),
                    "action": {"key": "embedding_ack", "label": "OK"},
                    "secondary": {"key": "embedding_undo", "label": "Undo"}})
    elif datetime.now().isoformat() >= done["undo_until"] and not done.get("cleaned"):
        out.append({"id": f"embedding-cleanup:{done['at']}", "kind": "embedding_switch",
                    "severity": "info", "title": "Remove the old search index?",
                    "text": (f"{done['from']}'s copy of your library is no longer used. Removing "
                             f"it frees its disk space and ends the undo. The model file itself "
                             f"stays in Ollama until you remove it there (ollama rm {done['from']})."),
                    "action": {"key": "embedding_cleanup", "label": "Remove"},
                    "secondary": {"key": "embedding_keep_old", "label": "Keep it"}})
    return out


def bell_items() -> list[dict]:
    task = _running["task"]
    if task is not None:
        return [{"id": "embedding-switch:running", "kind": "embedding_switch", "severity": "info",
                 "title": "Changing the search model",
                 "text": (f"{task.current_message() or 'Starting'}. Everything keeps working on "
                          f"the current model until this is done; the bell says when."),
                 "action": None}]
    state = load_state()
    return _done(state) + _offer(state)


def keep() -> str:
    state = load_state()
    c = change()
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
        state["done"]["undo_until"] = (datetime.now() + timedelta(days=UNDO_DAYS)).isoformat(
            timespec="seconds")
        save_state(state)


def start() -> dict:
    """The change a switch makes now, marked running; the caller runs
    ``switch`` in the background. ValueError when nothing is to change,
    RuntimeError when it runs already or a run that leans on the vector
    store is busy. Blocking."""
    from src.services.task_monitor import task_monitor
    if _running["task"] is not None:
        raise RuntimeError("the switch is already running")
    busy = [t["name"] for t in task_monitor.get_running() if t.get("category") in _BUSY]
    if busy:
        raise RuntimeError(f"{busy[0]} is running - switch when it is done")
    c = change()
    if not c:
        raise ValueError("no search model to change")
    _running["task"] = task_monitor.create(name=f"Search model: {c['desired']}",
                                           category="maintenance", total=c["docs"])
    return c


async def switch(c: dict) -> dict:
    """Pull the model if needed, run the migration, record the result.
    Never raises."""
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
            task_monitor.update(task, message=f"Downloading {c['desired']}")
            if not await pull_ollama_model(url, c["desired"]):
                raise RuntimeError(f"downloading {c['desired']} failed")
        res = await em.run_embedding_migration(task, c["desired"])
        if not res.get("ok"):
            err = ("cancelled" if res.get("cancelled")
                   else f"stopped before the switch ({res.get('reason', 'unknown')})")
    except Exception as e:  # noqa: BLE001 - reported in the bell, never raised
        logger.error("[embedding switch] %s", e, exc_info=True)
        err = str(e)
    finally:
        _running["task"] = None
        forget()
    state = await asyncio.to_thread(load_state)
    state["error"] = err
    if not err:
        now = datetime.now()
        state["done"] = {"at": now.isoformat(timespec="seconds"), "from": c["current"],
                         "to": res.get("model", c["desired"]),
                         "undo_until": (now + timedelta(days=UNDO_DAYS)).isoformat(timespec="seconds")}
        task_monitor.done(task, f"Search model changed to {state['done']['to']}")
    else:
        task_monitor.done(task, f"Search model NOT changed: {err}")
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
