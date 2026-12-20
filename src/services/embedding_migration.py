"""
Curatarr — the embedding migration: every vector onto another embedding
model, one atomic flip, a full rollback (the first version,
eval package 2, did only v1 -> v2).

What a model holds vectors for, and what a run re-embeds:

    media_knowledge_*   one document per title       parallel collection
    media_phrases_*     one point per theme phrase   parallel collection
    episodic_memories   memory texts (DB column)     collected, written at the flip
    curator_principles  principle texts (DB column)  collected, written at the flip

Caches keyed by model (tag vectors, title embeddings, taste snapshots,
nanogenres) rebuild by themselves; taste vectors are rebuilt after the flip.

Order, and why:

1. Preflight before anything is created or deleted: the target model must
   have a calibrated spec (embed_models - formats and thresholds), and its
   collections may never be the live or the previous profile's.
2. Documents and phrases into fresh target collections, page by page,
   then a catch-up for whatever enrichment added meanwhile.
3. Eval gate: a document's old nearest neighbour must still sit closer
   than an unrelated one in the new space.
4. The DB vectors are embedded into memory only - nothing is written yet.
5. THE FLIP, one writer call: the old DB vectors go to a backup file, the
   new ones are written, the previous profile is recorded, the profile
   switches (model, formats, thresholds, both collections together).
6. Rows written after step 4 are re-embedded; taste vectors rebuilt.

Until step 5 the app runs fully on the old model: a cancelled or failed
run changes nothing live. The old collections stay for rollback, which
restores the profile AND the DB vectors.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from collections import deque
from pathlib import Path

from src.services import embed_models
from src.services.i18n import num, spec

logger = logging.getLogger(__name__)

# The live default (embed_service._default_profile) and what an install that
# never migrated runs on.
V2_PROFILE = {
    "model": "nomic-embed-text-v2-moe",
    "collection": "media_knowledge_v2",
    "prefixes": True,
    "num_ctx": 512,      # v2-moe native max sequence length
    "schema": 2,
}
DEFAULT_PHRASES = "media_phrases_v1"

_EVAL_SAMPLE = 30
_EVAL_GATE = 0.8         # similar-beats-random rate required to flip
_BATCH = 200             # docs per source page
_MAX_FAILED = 0.05       # embed failures above this share abort the run
_CATCH_UP_ROUNDS = 3

# The profile that was live before the flip — what rollback restores.
PREV_PROFILE_KEY = "embedding_profile_prev"


def _cos(a, b) -> float:
    return sum(float(x) * float(y) for x, y in zip(a, b))


def _collection_names(client) -> set:
    """chromadb 0.6 lists names, 1.x lists Collection objects."""
    return {getattr(c, "name", c) for c in client.list_collections()}


def phrases_name(profile: dict) -> str:
    return (profile or {}).get("phrases_collection") or DEFAULT_PHRASES


def target_profile(model: str) -> dict | None:
    """The profile a run onto ``model`` flips to, or None when the model has
    no calibrated spec (formats and thresholds unknown: not offered)."""
    spec = embed_models.spec(model)
    if not spec:
        return None
    base = embed_models.base_name(model)
    slug = re.sub(r"[^a-z0-9]+", "_", base.lower()).strip("_")
    return {"model": base, "collection": f"media_knowledge_{slug}",
            "phrases_collection": f"media_phrases_{slug}", "prefixes": True,
            "num_ctx": spec["num_ctx"], "schema": 2}


def _preflight(live: dict, target: dict | None, names: set, prev: dict) -> str | None:
    """Why a run must NOT start, or None. Checked before anything is
    created or deleted: the run drops its target collections to start
    fresh, so a target that names a kept collection would delete it (the
    v1 -> v2 run once deleted the live corpus that way)."""
    if target is None:
        return "no_calibrated_spec"
    if embed_models.base_name(live.get("model", "")) == target["model"]:
        return "already_on_model"
    kept = {live.get("collection"), phrases_name(live)}
    if prev:
        kept |= {prev.get("collection"), phrases_name(prev)}
    if {target["collection"], target["phrases_collection"]} & kept:
        return "target_is_a_kept_collection"
    if live.get("collection") not in names:
        return "live_collection_missing"
    return None


def _neighborhood_eval(src_collection, dst, sample) -> tuple[int, int]:
    """(hits, tried) for the eval gate. A pair that RAISES counts as tried
    and missed: skipping it let the gate pass on whichever pairs happened to
    survive, so a half-broken corpus could still be flipped live."""
    hits = tried = errors = 0
    for n, (doc_id, old_emb) in enumerate(sample):
        counted = False
        try:
            nb = src_collection.query(query_embeddings=[list(old_emb)], n_results=3)
            nb_ids = [i for i in (nb.get("ids") or [[]])[0] if i != doc_id]
            if not nb_ids:
                continue
            a = dst.get_by_id(doc_id)
            b = dst.get_by_id(nb_ids[0])
            r = dst.get_by_id(sample[(n + 7) % len(sample)][0])   # unrelated
            if not (a and b and r) or a["embedding"] is None:
                continue
            tried += 1
            counted = True
            if _cos(a["embedding"], b["embedding"]) > _cos(a["embedding"], r["embedding"]):
                hits += 1
        except Exception as e:
            if not counted:
                tried += 1
            errors += 1
            if errors == 1:
                logger.warning("[emb-migration] eval pair failed (counted as a "
                               "miss): %r", e, exc_info=True)
            else:
                logger.debug("[emb-migration] eval pair failed: %s", e)
    return hits, tried


def _vectors_file(model: str) -> Path:
    """Where the DB vectors of ``model`` are kept for a rollback."""
    from src.config import settings
    slug = re.sub(r"[^a-z0-9]+", "_", embed_models.base_name(model).lower()).strip("_")
    return Path(str(settings.CHROMADB_PATH)) / f"prev_db_vectors_{slug}.json"


def _db_spaces():
    from src.database.models import CuratorPrinciple, EpisodicMemory
    return ((EpisodicMemory, "content", "memories"), (CuratorPrinciple, "text", "principles"))


def _load_rows(model_cls, text_attr) -> list:
    from src.database.connection import get_db_session
    with get_db_session() as db:
        return [(r.id, getattr(r, text_attr) or "", r.embedding_json) for r in
                db.query(model_cls).filter(model_cls.embedding_json.isnot(None)).all()]


def _store_vectors(model_cls, vec_by_id: dict) -> None:
    from src.database.connection import get_db_session
    if not vec_by_id:
        return
    with get_db_session() as db:
        for r in db.query(model_cls).filter(model_cls.id.in_(list(vec_by_id))).all():
            r.embedding_json = json.dumps(vec_by_id[r.id])
        db.commit()


async def _gpu_free(model: str) -> bool:
    """True when the embed host's card holds no other model and nothing is
    about to load one: no curator slot taken (a call that holds one loads
    its model next), no game, no foreign GPU tenant. Unknown counts as
    busy - the CPU is never wrong, only slow."""
    from src.services import llm_lane, llm_priority
    from src.services.ollama_hosts import ollama_for
    if any(ln.gate.locked() for ln in llm_priority.lanes()):
        return False
    if await asyncio.to_thread(llm_lane._game) or await asyncio.to_thread(llm_lane._pressed):
        return False
    ps = await llm_priority.loaded_models(ollama_for("embed"))
    if ps is None:
        return False
    return not any(embed_models.base_name(m.get("name", "")) != model and (m.get("size_vram") or 0) > 0
                   for m in ps)


class _Placement:
    """Where the next page is embedded. The owner chose the GPU or the CPU;
    the GPU is used only while _gpu_free says so, looked at every few
    seconds, so a chat or a curation run gets the card back at once (its
    curator_start evicts the idle embedder; the next page sees the curator
    and goes to the CPU)."""
    RECHECK_S = 5.0

    def __init__(self, want_gpu: bool, model: str):
        self.want = bool(want_gpu)
        self.model = embed_models.base_name(model)
        self._at = float("-inf")
        self._gpu = False

    async def gpu(self) -> bool:
        if not self.want:
            return False
        now = time.monotonic()
        if now - self._at >= self.RECHECK_S:
            self._at = now
            try:
                self._gpu = await _gpu_free(self.model)
            except Exception as e:  # noqa: BLE001 - the CPU is the safe answer
                logger.warning("[emb-migration] GPU check failed, page on the CPU: %s", e)
                self._gpu = False
        return self._gpu


class _Clock:
    """Where a copy's time goes (read / embed / write) and how fast each
    kind runs now - the bench had only timed the embedder, and a first
    real run went at half the measured rate."""
    WINDOW = 10      # pages the current rate is taken over

    def __init__(self):
        self.read = self.embed = self.write = self.wait = 0.0
        self.pages = self.gpu_pages = 0
        self.recent: deque = deque(maxlen=self.WINDOW)

    def page(self, n: int, seconds: float) -> None:
        self.recent.append((n, seconds))

    def rate(self) -> float:
        n = sum(x for x, _ in self.recent)
        s = sum(y for _, y in self.recent)
        return n / s if s > 0 else 0.0

    def line(self) -> str:
        share = round(100 * self.gpu_pages / self.pages) if self.pages else 0
        return (f"read {self.read:.0f} s, embed {self.embed:.0f} s ({share}% of pages on the GPU), "
                f"write {self.write:.0f} s (waited {self.wait:.0f} s)")


# A phrase costs about a quarter of a document (short text; 46 against
# 10.7 a second on the bench CPU). Used for the time left until the phrase
# copy has its own rate.
_PHRASE_SPEEDUP = 4.3


def _write(dst, ids, docs, metas, vecs, target) -> float:
    """Upsert the embedded points of a page (Chroma thread). Seconds taken."""
    t0 = time.perf_counter()
    ok = [i for i, v in enumerate(vecs) if v]
    if ok:
        dst.upsert(ids=[ids[i] for i in ok], documents=[docs[i] for i in ok],
                   embeddings=[vecs[i] for i in ok],
                   metadatas=[{**(metas[i] or {}), "emb_model": target["model"]} for i in ok])
    return time.perf_counter() - t0


async def _copy_collection(src, dst, target: dict, task, label: str, failed: list,
                           base: int = 0, place: "_Placement | None" = None,
                           eta=None) -> int:
    """Re-embed every point of ``src`` into ``dst`` (same ids, documents and
    metadata, the target's model stamped). Returns the points read.
    ``base``: points done before this collection - progress runs over
    documents and phrases together. ``eta(left, rate)``: the time left for
    the whole run from this copy's remaining points and current rate.

    Pipelined: page n+1 is read and page n-1 written (Chroma thread) while
    page n is embedded (Ollama), so the slower of the two sets the pace,
    not their sum."""
    from src.services.embed_service import embed_documents
    from src.services.task_monitor import task_monitor
    from src.vector_store.chromadb_wrapper import run_chroma
    place = place or _Placement(False, target["model"])
    clock = _Clock()
    total = await run_chroma(src.count)
    done = offset = 0

    def read(off):
        t0 = time.perf_counter()
        page = src.get(include=["documents", "metadatas"], limit=_BATCH, offset=off)
        return page, time.perf_counter() - t0

    nxt = asyncio.ensure_future(run_chroma(read, 0))
    writing = None
    try:
        while True:
            if task.status.value == "skipped":
                raise _Cancelled()
            t_page = time.perf_counter()
            page, t_read = await nxt
            clock.read += t_read
            ids = page.get("ids") or []
            if not ids:
                break
            offset += _BATCH
            nxt = asyncio.ensure_future(run_chroma(read, offset))
            docs = page.get("documents") or []
            gpu = await place.gpu()
            t0 = time.perf_counter()
            vecs = await embed_documents([d or "" for d in docs], profile=target, gpu=gpu)
            clock.embed += time.perf_counter() - t0
            clock.pages += 1
            clock.gpu_pages += int(gpu)
            if writing is not None:
                t0 = time.perf_counter()
                clock.write += await writing
                clock.wait += time.perf_counter() - t0
            writing = asyncio.ensure_future(run_chroma(
                _write, dst, ids, docs, page.get("metadatas") or [], vecs, target))
            failed[0] += sum(1 for v in vecs if not v)
            done += len(ids)
            clock.page(len(ids), time.perf_counter() - t_page)
            task_monitor.update(task, processed=base + done,
                                message=spec("task.emb.page", label=label, done=num(done), total=num(total),
                                             failed=num(failed[0]), on="GPU" if gpu else "CPU"))
            if eta is not None:
                task_monitor.set_eta(task, eta(max(0, total - done), clock.rate()))
            if clock.pages % 25 == 0:
                logger.info("[emb-migration] %s %d/%d: %s", label, done, total, clock.line())
    finally:
        if writing is not None:
            clock.write += await writing
        if not nxt.done():
            with contextlib.suppress(Exception):
                await nxt
    logger.info("[emb-migration] %s done, %d points: %s", label, done, clock.line())
    return done


async def _embed_into(dst, ids, docs, metas, target, embed_documents) -> int:
    from src.vector_store.chromadb_wrapper import run_chroma
    vecs = await embed_documents([d or "" for d in docs], profile=target)
    await run_chroma(_write, dst, ids, docs, metas, vecs, target)
    return sum(1 for v in vecs if v)


async def _catch_up(src, dst, target: dict) -> int:
    """Points enrichment added to ``src`` while the copy ran. Returns how
    many were still missing after the last round (0 = in step)."""
    from src.services.embed_service import embed_documents
    from src.vector_store.chromadb_wrapper import run_chroma
    missing: list = []
    for _ in range(_CATCH_UP_ROUNDS):
        have = set((await run_chroma(dst.get, include=[])).get("ids") or [])
        missing = [i for i in (await run_chroma(src.get, include=[])).get("ids") or [] if i not in have]
        if not missing:
            return 0
        for k in range(0, len(missing), _BATCH):
            chunk = missing[k:k + _BATCH]
            page = await run_chroma(src.get, ids=chunk, include=["documents", "metadatas"])
            await _embed_into(dst, page.get("ids") or [], page.get("documents") or [],
                              page.get("metadatas") or [], target, embed_documents)
    return len(missing)


class _Cancelled(Exception):
    pass


def _fresh(client, name: str, target: dict, source: str):
    try:
        client.delete_collection(name)
    except Exception:  # noqa: BLE001 - absent on a first run; create below fails loud
        pass
    spec = embed_models.spec(target["model"]) or {}
    return client.create_collection(name=name, metadata={
        "hnsw:space": "cosine", "emb_model": target["model"], "emb_dim": spec.get("dims", 0),
        "text_schema": target["schema"], "migrated_from": source})


def _read_prev() -> dict:
    from src.services.app_state import get_state
    try:
        return json.loads(get_state(PREV_PROFILE_KEY) or "{}")
    except (TypeError, ValueError):
        return {}


async def run_embedding_migration(task, model: str, gpu: bool = False) -> dict:
    """Full migration onto ``model`` under a task_monitor task. Honors
    cancellation between pages: no flip happens on a cancelled run.
    ``gpu``: the owner put it on the graphics card - used page by page
    while the card is free (_Placement), else the CPU as always."""
    from src.services.embed_service import get_profile
    from src.services.task_monitor import task_monitor
    from src.database.runner import run_read
    from src.vector_store.chromadb_wrapper import get_chroma_db, run_chroma

    live_prof = dict(await run_read(get_profile))
    prev = await run_read(_read_prev)
    target = target_profile(model)
    live = await run_chroma(get_chroma_db)      # the first call opens the store
    client = live.client
    names = await run_chroma(_collection_names, client)
    refusal = _preflight(live_prof, target, names, prev)
    if refusal:
        task_monitor.update(task, message=spec("task.emb.refused", reason=refusal), level="error")
        return {"ok": False, "reason": refusal}

    src_docs = await run_chroma(client.get_collection, live_prof["collection"])
    total = await run_chroma(src_docs.count)
    if total == 0:
        task_monitor.update(task, message=spec("task.emb.empty"), level="error")
        return {"ok": False, "reason": "live_collection_empty"}
    src_phr = (await run_chroma(client.get_collection, phrases_name(live_prof))
               if phrases_name(live_prof) in names else None)
    n_phr = await run_chroma(src_phr.count) if src_phr is not None else 0
    task_monitor.update(task, total=total + n_phr,
                        message=spec("task.emb.moving", docs=num(total), phrases=num(n_phr),
                                     model=target["model"]))

    dst_docs = await run_chroma(_fresh, client, target["collection"], target, live_prof["collection"])
    dst_phr = await run_chroma(_fresh, client, target["phrases_collection"], target, phrases_name(live_prof))
    failed = [0]
    place = _Placement(gpu, target["model"])

    def docs_eta(left, rate):
        return (left / rate + n_phr / (rate * _PHRASE_SPEEDUP)) if rate > 0 else None

    def phrases_eta(left, rate):
        return left / rate if rate > 0 else None

    try:
        done = await _copy_collection(src_docs, dst_docs, target, task, "Documents", failed,
                                      place=place, eta=docs_eta)
        phrases = (await _copy_collection(src_phr, dst_phr, target, task, "Phrases", failed,
                                          base=done, place=place, eta=phrases_eta)
                   if src_phr is not None else 0)
        task_monitor.set_eta(task, None)
    except _Cancelled:
        return {"ok": False, "cancelled": True}
    if failed[0] > (done + phrases) * _MAX_FAILED:
        task_monitor.update(task, message=spec("task.emb.too_many_failures", failed=num(failed[0]),
                                               limit=f"{_MAX_FAILED:.0%}"), level="error")
        return {"ok": False, "reason": "too_many_failures", "failed": failed[0]}
    behind = await _catch_up(src_docs, dst_docs, target)
    if src_phr is not None:
        behind += await _catch_up(src_phr, dst_phr, target)

    # ── eval gate ────────────────────────────────────────────────────────
    page = await run_chroma(src_docs.get, include=["documents", "embeddings"], limit=1000, offset=0)
    sample = [(page["ids"][i], page["embeddings"][i])
              for i, doc in enumerate(page.get("documents") or []) if doc and len(doc) > 80][:_EVAL_SAMPLE]
    from src.vector_store.chromadb_wrapper import ChromaDBWrapper
    dst = await run_chroma(ChromaDBWrapper, target["collection"])
    hits, tried = await run_chroma(_neighborhood_eval, src_docs, dst, sample)
    rate = (hits / tried) if tried else 0.0
    task_monitor.update(task, message=spec("task.emb.eval", hits=hits, tried=tried, rate=f"{rate:.0%}"))
    if tried < 10 or rate < _EVAL_GATE:
        task_monitor.update(task, message=spec("task.emb.eval_failed"), level="error")
        return {"ok": False, "reason": "eval_gate", "rate": rate}

    # ── DB vectors: embedded now, written at the flip ────────────────────
    from src.services.embed_service import embed_documents
    new_db: dict = {}
    old_db: dict = {}
    seen_text: dict = {}   # the text each new vector was made from
    for model_cls, text_attr, label in _db_spaces():
        rows = await run_read(_load_rows, model_cls, text_attr)
        old_db[label] = {rid: emb for rid, _t, emb in rows}
        seen_text[label] = {rid: t for rid, t, _e in rows}
        got: dict = {}
        for i in range(0, len(rows), 32):
            if task.status.value == "skipped":
                return {"ok": False, "cancelled": True}
            chunk = rows[i:i + 32]
            vecs = await embed_documents([t for _, t, _e in chunk], profile=target,
                                         gpu=await place.gpu())
            got.update({rid: v for (rid, _t, _e), v in zip(chunk, vecs) if v})
        new_db[label] = got
        task_monitor.update(task, message=spec("task.emb.embedded", n=num(len(got)), label=label))

    # ── THE FLIP: one writer call ────────────────────────────────────────
    from src.database.runner import run_write

    def _flip():
        from src.services.app_state import set_state
        from src.services.embed_service import set_profile
        path = _vectors_file(live_prof["model"])
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"model": live_prof["model"], "spaces": {
            label: {str(k): v for k, v in vecs.items()} for label, vecs in old_db.items()}}),
            encoding="utf-8")
        os.replace(tmp, path)
        for model_cls, _attr, label in _db_spaces():
            _store_vectors(model_cls, new_db[label])
        set_state(PREV_PROFILE_KEY, json.dumps(live_prof))
        set_profile(target)
        live.facets_restamp(target["model"])     # nanogenres rebuilds on it

    await run_write(_flip)
    task_monitor.update(task, message=spec("task.emb.flipped", model=target["model"]))

    # Rows written between the embed above and the flip still carry the old
    # model's vectors.
    late = 0
    for model_cls, text_attr, label in _db_spaces():
        rows = await run_read(_load_rows, model_cls, text_attr)
        # new rows, and rows whose text was edited after their embed
        todo = [(rid, t) for rid, t, _e in rows
                if rid not in new_db[label] or seen_text[label].get(rid) != t]
        if todo:
            vecs = await embed_documents([t for _, t in todo], profile=target)
            fix = {rid: v for (rid, _t), v in zip(todo, vecs) if v}
            await run_write(_store_vectors, model_cls, fix)
            late += len(fix)

    users = await _rebuild_taste(task)
    return {"ok": True, "model": target["model"], "docs": done, "phrases": phrases,
            "failed": failed[0], "behind": behind, "eval_rate": round(rate, 3),
            "db_vectors": sum(len(v) for v in new_db.values()) + late,
            "users_rebuilt": users}


async def _rebuild_taste(task) -> int:
    """Taste vectors from lookups against the new corpus, no LLM."""
    from src.database.connection import get_db_session
    from src.database.models import User
    from src.database.runner import run_read
    from src.services.task_monitor import task_monitor
    from src.services.taste_engine import compute_all_taste_vectors

    def _active_ids():
        with get_db_session() as db:
            return [u_id for (u_id,) in db.query(User.id).filter(User.is_active == True).all()]  # noqa: E712

    user_ids = await run_read(_active_ids)
    for uid in user_ids:
        try:
            await compute_all_taste_vectors(uid, skip_summaries=True)
            if task is not None:
                task_monitor.update(task, message=spec("task.emb.user_rebuilt", user=uid))
        except Exception as e:
            logger.warning("[emb-migration] taste rebuild failed for %d: %s", uid, e)
    return len(user_ids)


async def rollback_embedding_migration() -> dict:
    """Back to the profile that was live before the flip: its collections
    (kept), its DB vectors (from the file the flip wrote), and rows created
    since re-embedded on it. Taste vectors are rebuilt."""
    from src.database.runner import run_read, run_write
    from src.services.embed_service import embed_documents, get_profile, set_profile
    prev = await run_read(_read_prev)
    if not prev.get("collection") or not prev.get("model"):
        return {"ok": False, "reason": "no_previous_profile_recorded"}
    live = await run_read(get_profile)
    if prev.get("collection") == live.get("collection"):
        return {"ok": False, "reason": "already_on_previous_profile"}
    path = _vectors_file(prev["model"])
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))["spaces"]
    except (OSError, ValueError, KeyError):
        saved = {}
    restored = re_embedded = 0
    for model_cls, text_attr, label in _db_spaces():
        old = {int(k): v for k, v in (saved.get(label) or {}).items()}
        rows = await run_read(_load_rows, model_cls, text_attr)
        back = {rid: json.loads(old[rid]) if isinstance(old[rid], str) else old[rid]
                for rid, _t, _e in rows if rid in old}
        todo = [(rid, t) for rid, t, _e in rows if rid not in old]
        if todo:
            vecs = await embed_documents([t for _, t in todo], profile=prev)
            fresh = {rid: v for (rid, _t), v in zip(todo, vecs) if v}
            back.update(fresh)
            re_embedded += len(fresh)
            todo = list(fresh)
        restored += len(back) - len(todo)
        await run_write(_store_vectors, model_cls, back)
    await run_write(set_profile, prev)
    from src.vector_store.chromadb_wrapper import get_chroma_db, run_chroma
    await run_chroma(lambda: get_chroma_db().facets_restamp(prev["model"]))
    users = await _rebuild_taste(None)
    return {"ok": True, "profile": prev["collection"], "model": prev["model"],
            "db_vectors_restored": restored, "db_vectors_re_embedded": re_embedded,
            "vectors_file": bool(saved), "users_rebuilt": users}
