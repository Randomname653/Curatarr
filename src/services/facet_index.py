"""Curatarr — facet index: multi-vector item representation (stage 1).

One embedding per title averages its whole description into a single
point — a contrast query ("cute pastel" + "sociopathic manipulation")
then searches BETWEEN two regions, where bland averages also live
(measured in search round 9). Stage 1 indexes each title's ~6 theme
phrases as individual points in a SEPARATE collection (media_facets_v1),
so a title can stand in the cute region AND the psycho region at once.
Retrieval gains resolution; the deterministic tag-evidence scoring stays
the truth layer.

The separate collection is load-bearing, not cosmetic: mixing facets
into media_knowledge_v2 would break n_results slot math on all five
query sites, let the anchor resolver return a facet vector, silently
truncate embeddings_for_domain's 30k-cap calibration pass (music alone
is most of the docs), and double count the two id-prefix coverage UIs.
"""

from src.services.i18n import spec, num
import asyncio
import logging

logger = logging.getLogger(__name__)

FACET_KIND = "theme"
_BACKFILL_CURSOR_KEY = "facet_backfill_offset"
_BACKFILL_DONE_KEY = "facet_backfill_done"
_PAGE = 500


def _phrases_from_themes(themes) -> list:
    """Metadata stores themes as a comma-joined string; the enriched cache
    as a list. Accept both, normalize the U+2011 hyphens, drop empties."""
    if isinstance(themes, str):
        parts = themes.split(",")
    else:
        parts = list(themes or [])
    out = []
    for p in parts:
        s = str(p).replace("‑", "-").strip()
        if len(s) >= 3:
            out.append(s)
    return out[:8]


async def write_facets(doc_id: str, title: str, domain: str,
                       genres_str: str, themes, vec_map: dict = None) -> int:
    """(Re)write one title's facet points. Full upsert: delete-by-parent
    then add — a failed embed leaves the title WITHOUT facets rather than
    with stale ones. Returns the number of facet points written.

    ``vec_map`` ({phrase: vector}) lets the backfill pre-embed a whole page
    in batched, deduped calls (themes repeat ~6.7x across the corpus; one
    embed call per title was the backfill's bottleneck). Phrases missing
    from the map are embedded here as stragglers."""
    return await _write_facets(doc_id, title, domain, genres_str, themes,
                               vec_map=vec_map) or 0


async def _write_facets(doc_id: str, title: str, domain: str,
                        genres_str: str, themes, vec_map: dict = None):
    """write_facets, but None when the write FAILED (chroma error), so the
    backfill can tell "nothing to write" (0) from "lost" and not advance."""
    if not doc_id:
        return 0
    phrases = _phrases_from_themes(themes)
    try:
        from src.services.embed_service import embed_documents, get_profile
        from src.vector_store.chromadb_wrapper import get_chroma_db, run_chroma
        chroma = get_chroma_db()
        # A title whose themes vanished must not keep stale facet points, and
        # a failed embed leaves it WITHOUT facets rather than with stale
        # ones: both clear first. The normal rewrite replaces in place
        # (facets_replace) - delete + add burned a new HNSW slot per point.
        if not phrases:
            await run_chroma(chroma.facets_delete_by_parent, str(doc_id))
            return 0
        # emb_model stamp (external eval catch): without it a profile
        # rollback would probe v1 queries against v2 facet points with no
        # way to tell the spaces apart.
        emb_model = get_profile().get("model") or ""
        try:
            lookup = dict(vec_map or {})
            # A phrase the index already holds (in this model) is not
            # embedded again: themes repeat across titles.
            unknown = [p for p in phrases if not lookup.get(p)]
            if unknown:
                lookup.update(await run_chroma(chroma.facets_phrase_vectors, unknown, emb_model))
            missing = [p for p in phrases if not lookup.get(p)]
            if missing:
                mv = await embed_documents(missing)
                lookup.update({p: v for p, v in zip(missing, mv) if v})
            pairs = [(p, lookup[p]) for p in phrases if lookup.get(p)]
        except Exception:
            await run_chroma(chroma.facets_delete_by_parent, str(doc_id))
            raise
        if not pairs:
            await run_chroma(chroma.facets_delete_by_parent, str(doc_id))
            return 0
        ok = await run_chroma(
            chroma.facets_replace, str(doc_id),
            documents=[p for p, _ in pairs],
            embeddings=[v for _, v in pairs],
            metadatas=[{"parent": str(doc_id), "title": title or "",
                        "domain": domain or "", "genres": genres_str or "",
                        "facet": FACET_KIND, "emb_model": emb_model}
                       for _ in pairs],
            ids=[f"{doc_id}::f{i}" for i in range(len(pairs))])
        return len(pairs) if ok else None
    except Exception as e:
        logger.warning("[facets] write for %r failed: %s", title, e)
        return None


async def facet_probe(constraint_vecs: list, domain: str = None,
                      k: int = 20) -> dict:
    """One facets query per constraint vector → aggregation per PARENT:
    {parent_id: {"title", "genres", "sims": {c_idx: max_sim},
                 "phrases": {c_idx: best_phrase}, "hits": n_constraints}}.
    A parent whose DIFFERENT facets hit DIFFERENT constraints is exactly
    the contrast-resolution stage 1 exists for."""
    from src.vector_store.chromadb_wrapper import get_chroma_db, domain_where, run_chroma
    chroma = get_chroma_db()
    out: dict = {}
    for ci, vec in enumerate(constraint_vecs):
        if not vec:
            continue
        res = await run_chroma(
            chroma.facets_query, query_embeddings=[vec], n_results=k,
            where=domain_where(domain))
        docs = (res.get("documents") or [[]])[0]
        metas = (res.get("metadatas") or [[]])[0]
        dists = (res.get("distances") or [[]])[0]
        for i, meta in enumerate(metas):
            parent = str(meta.get("parent") or "")
            if not parent:
                continue
            sim = 1.0 - dists[i] if i < len(dists) and \
                isinstance(dists[i], (int, float)) else 0.0
            rec = out.setdefault(parent, {
                "title": meta.get("title", ""),
                "genres": meta.get("genres", ""),
                "sims": {}, "phrases": {}})
            if sim > rec["sims"].get(ci, 0.0):
                rec["sims"][ci] = round(sim, 4)
                rec["phrases"][ci] = docs[i] if i < len(docs) else ""
    for rec in out.values():
        rec["hits"] = len(rec["sims"])
    return out


async def migrate_facets(task=None) -> bool:
    """One point per phrase (ChromaDBWrapper's facet index):
    move the old per-title collection over once - its vectors are reused,
    nothing is embedded again - then drop the phrase points no title
    carries any more. True when done, False when a step failed (the
    custodian retries next tick; the move resumes where it stopped)."""
    from src.vector_store.chromadb_wrapper import get_chroma_db, run_chroma
    chroma = get_chroma_db()
    left = await run_chroma(chroma.facets_legacy_count)

    def _report(done: int, total: int, message: str) -> None:
        if task is None:
            return
        try:
            from src.services.task_monitor import task_monitor
            task_monitor.update(task, processed=min(done, total), total=total, message=message)
        except Exception:  # noqa: BLE001 - the progress card only; the move is unaffected
            pass

    if left is not None:
        logger.info("[facets] moving %d per-title facets onto one point per phrase", left)
        moved = 0
        try:
            while True:
                r = await run_chroma(chroma.facets_migrate_step)
                moved += r["moved"]
                _report(r["offset"], left, spec("task.facets.moved", n=num(moved)))
                if r["done"]:
                    break
                await asyncio.sleep(0)    # other Chroma calls queue between pages
        except Exception as e:
            logger.warning("[facets] the move to one point per phrase stopped: %s", e)
            return False
    try:
        swept = await run_chroma(chroma.facets_sweep)
    except Exception as e:
        logger.warning("[facets] phrase sweep failed: %s", e)
        return False
    if left is not None:
        # The dropped collection's index stays resident until a fresh client.
        await run_chroma(chroma.release_indexes)
    # Chroma leaves a dropped collection's folder on disk; one still held
    # open is left for the next run.
    try:
        freed = await run_chroma(chroma.drop_orphan_segment_dirs)
        if freed:
            logger.info("[facets] %d MB of unused index folders removed", freed // (1024 * 1024))
    except Exception as e:  # noqa: BLE001 - only disk; the next run tries again
        logger.warning("[facets] unused index folders not removed: %s", e)
    if left is not None:
        logger.info("[facets] %d facets on %d phrase points; the per-title index is gone",
                    await run_chroma(chroma.facets_count),
                    await run_chroma(lambda: chroma._phrases_collection().count()))
    elif swept:
        logger.info("[facets] %d phrase point(s) no title carries any more were dropped", swept)
    return True


def backfill_done() -> bool:
    try:
        from src.services.app_state import get_state
        return get_state(_BACKFILL_DONE_KEY) == "1"
    except Exception as e:
        logger.warning("[facets] backfill-done flag unreadable - read as not done: %s", e)
        return False


async def run_facet_backfill(task=None) -> bool:
    """Custodian-driven, resumable backfill: page media_knowledge_v2,
    embed each title's themes (CPU — nomic runs num_gpu=0 everywhere),
    write facet points. Cursor in app_state; returns True when complete
    (the custodian stamps the task done), False to continue next tick.
    Runs IN-process — the chroma process lock forbids sidecar scripts.
    ``task`` is the custodian's Activity card (task_monitor Task) — page
    progress goes there so the run is visible outside the console."""
    from src.services.app_state import get_state, set_state
    from src.database.runner import run_read, run_write
    from src.vector_store.chromadb_wrapper import get_chroma_db, run_chroma

    if await run_read(backfill_done):
        return True
    chroma = get_chroma_db()
    try:
        offset = int(await run_read(get_state, _BACKFILL_CURSOR_KEY) or 0)
    except (ValueError, TypeError):
        # A garbled cursor restarts the (idempotent) backfill. A failed READ
        # is raised instead: restarting tens of thousands of titles over a locked DB was waste.
        offset = 0
    total = await run_chroma(chroma.get_count)

    start_offset = offset

    def _report(written: int = None, within: int = 0):
        # Progress/rate/ETA are for THIS tick's slice — reporting the global
        # cursor as `processed` on a resumed run would inflate the rate with
        # titles done in earlier ticks and show a nonsense ETA. The global
        # position goes in the message instead. ``within`` = titles finished
        # inside the current page (a 500-title page embeds for minutes — one
        # update per page left the bar frozen between updates).
        if task is None:
            return
        try:
            from src.services.task_monitor import task_monitor
            slice_total = min(pages_per_run * _PAGE, max(total - start_offset, 0))
            pos = min(offset + within, total)
            msg = f"{pos:,}/{total:,} titles indexed overall"
            if written is not None:
                msg += f" (+{written} facet points)"
            task_monitor.update(task, processed=offset - start_offset + within,
                                total=slice_total, message=msg)
        except Exception:  # noqa: BLE001 - progress card only; the backfill is unaffected
            pass
    # Budget per custodian tick: one page batch keeps a tick short; the
    # 30-min custodian interval finishes a large library in a few days, or
    # instantly via the manual maintenance button loop.
    pages_per_run = 6
    _report()
    for _ in range(pages_per_run):
        if offset >= total:
            await run_write(set_state, _BACKFILL_DONE_KEY, "1")
            logger.info("[facets] backfill COMPLETE — %d facet points",
                        await run_chroma(chroma.facets_count))
            _report()
            return True
        try:
            page = await run_chroma(
                chroma.collection.get, include=["metadatas"], limit=_PAGE, offset=offset)
        except Exception as e:
            logger.warning("[facets] backfill page read failed at %d: %s",
                           offset, e)
            return False
        ids = page.get("ids") or []
        metas = page.get("metadatas") or []
        # Pre-embed the page's phrases: dedupe (themes repeat heavily across
        # titles) + chunked batch calls — turns ~500 per-title embed calls
        # per page into a handful, which is where the 39-min ticks went.
        page_phrases: list = []
        for meta in metas:
            page_phrases.extend(_phrases_from_themes((meta or {}).get("themes", "")))
        uniq = list(dict.fromkeys(page_phrases))
        vec_map: dict = {}
        from src.services.embed_service import embed_documents
        _CHUNK = 256
        for j in range(0, len(uniq), _CHUNK):
            chunk = uniq[j:j + _CHUNK]
            _report(within=0)   # keep the card's clock moving during embeds
            try:
                vecs = await embed_documents(chunk)
                vec_map.update({p: v for p, v in zip(chunk, vecs) if v})
            except Exception as e:
                # An empty vec_map stops the tick below with the cursor kept.
                from src.services.enrichment_state import log_topup_failure
                log_topup_failure(logger, "[facets] page embed chunk", offset, e)
        # The cursor used to advance past titles whose write failed (embedder
        # down, chroma error) and eventually stamp facet_backfill_done=1, so
        # they were never retried. Now a failed page stops the tick with the
        # cursor kept; the page re-runs next tick (writes are idempotent).
        if uniq and not vec_map:
            logger.warning("[facets] backfill: embedder returned nothing for "
                           "the page at %d — retrying next tick", offset)
            return False
        written = 0
        for i, (doc_id, meta) in enumerate(zip(ids, metas)):
            meta = meta or {}
            n = await _write_facets(
                str(doc_id), meta.get("title", ""),
                meta.get("domain", "") or meta.get("media_type", ""),
                meta.get("genres", ""), meta.get("themes", ""),
                vec_map=vec_map)
            if n is None:
                logger.warning("[facets] backfill: write failed for %s — cursor "
                               "kept at %d, page retried next tick", doc_id, offset)
                _report(written)
                return False
            written += n
            if (i + 1) % 25 == 0:
                _report(written, within=i + 1)
        offset += len(ids) if ids else _PAGE
        await run_write(set_state, _BACKFILL_CURSOR_KEY, str(offset))
        logger.info("[facets] backfill %d/%d titles (+%d points this page)",
                    min(offset, total), total, written)
        _report(written)
    return False
