"""One place that knows how complete each metadata source is, and how to
catch it up.

A fresh install starts with none of it. The background custodian fills it at
a deliberately gentle pace, which is right for a library that is already
running and wrong for one that was set up an hour ago — at 150 titles a day
a large library is not backfilling, it is waiting out the year. Meanwhile
every deletion verdict passed in the interim is reasoned from whatever
happened to be there.

So: the same walkers, on demand, with the coverage figure that says whether
that is still worth doing. Above THRESHOLD the offer disappears from the UI
and the ordinary ticks carry the remainder — a backfill button that never
goes away is just clutter with a progress bar.

Coverage is measured over LIVE raw cache entries for video categories, which
is the population every one of these sources actually applies to.
"""
import asyncio
import json
import logging

logger = logging.getLogger(__name__)
from src.services.i18n import category as i18n_category, num, spec as i18n_spec, error_of
from src.services.enrichment_state import log_topup_failure  # noqa: E402

# Above this, catching up by hand stops being worth a button: the remainder
# is a rounding error the daily ticks clear on their own.
THRESHOLD_PCT = 90.0

VIDEO = ("movie", "show", "anime")

# Titles in flight at once. Two is enough to hide the fetch behind the model
# and no more: Ollama serialises requests for one model on one card, so a
# wider pool queues rather than distils, while pressing harder on services
# that asked us to be gentle.
WIDTH = 2


def _has_significance(raw: dict) -> bool:
    from src.services.media_enricher import _SIG_PROMPT_VERSION
    return raw.get("significance_v") == _SIG_PROMPT_VERSION


def _has_reception(raw: dict) -> bool:
    from src.services.reception import _reception_settled
    return _reception_settled(raw)


def _has_wikidata(raw: dict) -> bool:
    from src.services.wikidata import _LOGIC_VERSION
    if raw.get("wikidata_v") == _LOGIC_VERSION:
        return True
    # Both Wikidata and OMDb are keyed on the IMDb id. A title without one can
    # never gain either, so counting it as outstanding would hold coverage
    # below the threshold for good and leave a button on screen that cannot
    # finish its own job. "Has what it can have" is the honest measure.
    return not raw.get("imdb_id")


# label and blurb per source: kb.source.<key>.* in the dictionaries
SOURCES = {
    "external_ids": {
        "done": lambda raw: bool(raw.get("imdb_id")),
    },
    "significance": {
        "done": _has_significance,
    },
    "reception": {
        # the settled-test, not the bare marker: a checked-but-empty entry
        # from before the transient/empty distinction is offered once more
        "done": _has_reception,
    },
    "wikidata": {
        "done": _has_wikidata,
    },
    "omdb": {
        "done": lambda raw: bool(raw.get("omdb_checked") or not raw.get("imdb_id")),
    },
}


def _key_tail(cache_key: str) -> str:
    """The part of ``raw:{media_type}:{X}`` that is X.

    Titles contain colons ("Artist BQ: Album MI"), so the
    split is bounded rather than greedy.
    """
    key = cache_key
    if key.startswith("v2:"):
        key = key[3:]
    parts = key.split(":", 2)
    return parts[2] if len(parts) == 3 else ""


def _live_raw_entries(cache) -> list[dict]:
    """Every live raw entry for a video category, deduplicated by title."""
    cur = cache.conn.execute(
        """
        SELECT cache_key, response FROM api_cache
        WHERE (cache_key LIKE 'v2:raw:%' OR cache_key LIKE 'raw:%')
          AND expires_at > strftime('%Y-%m-%dT%H:%M:%S', 'now')
        """
    )
    seen, out = set(), []
    for cache_key, resp in cur:
        try:
            raw = json.loads(resp)
        except (ValueError, TypeError):
            continue
        title = raw.get("title")
        # The category the row is FILED under (raw:{category}:{id}) is what
        # every top-up looks it up by. The row's own media_type is TMDB's
        # vocabulary: an anime filed under raw:anime: says "tv", read as
        # "show", and the top-up then searched raw:show: and never found it
        # - a handful of wikidata titles stayed outstanding for good.
        filed = (cache_key[3:] if cache_key.startswith("v2:") else cache_key).split(":", 2)
        mtype = filed[1] if len(filed) == 3 and filed[1] in VIDEO else None
        if mtype is None:
            # raw entries carry TMDB's vocabulary ("tv"); the rest of the app
            # says "show".
            mtype = {"tv": "show"}.get(raw.get("media_type"), raw.get("media_type"))
        if not title or mtype not in VIDEO:
            continue
        key = (title, mtype)
        if key in seen:
            continue
        seen.add(key)
        raw["_media_type"] = mtype
        # The identifier this row is FILED under, which is not reliably
        # derivable from what the row contains. Entries are keyed by the
        # library's title while the stored "title" is the enriched one, so
        # "Anime V: The Sequel Subtitle" holds a row titled "Romanised
        # Anime V", and "Title X" one titled "TITLE X". A top-up that
        # rebuilds the key from title[:40] misses both, finds no row to write,
        # and reports done — leaving the title outstanding for ever.
        raw["_cache_id"] = _key_tail(cache_key)
        out.append(raw)
    return out


# ── summaries on the current prompt version ───────────────────────────────
# A summariser prompt bump (media_enricher._PROMPT_VERSION) re-polishes a
# title only when the producer sees it again, and the enrichment pre-filter
# skips every title already marked enriched. So after a bump the library
# keeps the old summaries for good unless someone asks. The same rule as the
# sources above: below THRESHOLD_PCT on the current version, offer it.
# v10 belongs to the summariser switch: the offer only shows once a benched
# summariser runs (model_catalog.SUMMARIZER_MODELS). An install that kept
# granite in its .env stays quiet here; the bell offers the switch instead
# (services/summariser_switch), with these counts.
SUMMARY_CATEGORIES = {"movie": "Movies", "show": "Shows", "anime": "Anime", "music": "Music"}
SUMMARY_PREFIX = "summary:"


# A live LLM-polished summary of one category, in SQL: the counts run on
# every Knowledge page load and bell poll, so no row is parsed in Python.
# SQLite does not promise to test AND terms in order, so every json_extract
# sits behind its own json_valid (one broken row would fail the query).
def _json(path: str) -> str:
    return f"CASE WHEN json_valid(response) THEN json_extract(response, '{path}') END"


_POLISHED_SQL = (
    "cache_key LIKE ? AND expires_at > strftime('%Y-%m-%dT%H:%M:%S', 'now') "
    f"AND ({_json('$.source')} LIKE '%+llm%' OR {_json('$.source')} = 'llm')")


def _polished_args(category: str) -> tuple:
    from src.cache.metadata_cache import _CACHE_VERSION
    return (f"{_CACHE_VERSION}:enriched:{category}:%",)


def summary_offered() -> bool:
    """Does every host that writes summaries run a summariser the bench
    measured the v10 prompts on (this server, and the node with ENRICH_ON_PC)?"""
    from src.services.summariser_switch import all_benched
    return all_benched()


def summary_coverage(cache) -> list[dict]:
    """The summary rows for the backfill panel: ``summary_counts`` while a
    benched summariser runs, nothing otherwise."""
    return summary_counts(cache) if summary_offered() else []


def summary_counts(cache) -> list[dict]:
    """One row per category: how many polished summaries are on the current
    prompt version. Shaped like a source row of ``coverage``."""
    from src.services.media_enricher import _PROMPT_VERSION
    rows = []
    for cat in SUMMARY_CATEGORIES:
        total, done = cache.conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM({_json('$.prompt_version')} = ?), 0) "
            f"FROM api_cache WHERE {_POLISHED_SQL}",  # nosec B608 - a constant, '?' placeholders only
            (_PROMPT_VERSION, *_polished_args(cat))).fetchone()
        pct = (100.0 * done / total) if total else 100.0
        rows.append({
            "key": SUMMARY_PREFIX + cat,
            "label": i18n_spec("kb.source.summaries.label", category=i18n_category(cat)),
            "blurb": i18n_spec("kb.source.summaries.blurb"),
            "done": done,
            "missing": total - done,
            "pct": round(pct, 1),
            "offer": total > 0 and pct < THRESHOLD_PCT,
            "kind": "summary",
        })
    return rows


def stale_summaries(category: str, cache=None) -> list[tuple]:
    """(cache_key, plex_rating_key, title) of every polished summary of
    ``category`` that is not on the current prompt version."""
    from src.services.media_enricher import _PROMPT_VERSION
    from src.cache.metadata_cache import MetadataCache
    owns = cache is None
    if owns:
        cache = MetadataCache()
    try:
        return [tuple(r) for r in cache.conn.execute(
            f"SELECT cache_key, {_json('$.plex_rating_key')}, "
            f"{_json('$.title')} FROM api_cache WHERE "
            f"{_POLISHED_SQL} "  # nosec B608 - constants, '?' placeholders only
            f"AND COALESCE({_json('$.prompt_version')}, '') != ?",
            (*_polished_args(category), _PROMPT_VERSION))]
    finally:
        if owns:
            cache.close()


def _reaches_llm(raw: dict) -> bool:
    """False for the music input media_enricher profiles without the model
    (no genres, tags, bio or lyrics profile)."""
    if raw.get("media_type") != "music":
        return True
    return bool(raw.get("genres") or raw.get("tags") or raw.get("bio")
                or (raw.get("lyrics") or {}).get("lyrical_profile"))


def stale_raw_samples(n: int, cache=None) -> list[dict]:
    """Up to ``n`` stale summaries' RAW inputs (the cached source data the
    re-summarise reads), taken round-robin across the categories so the mix
    is the library's. Only inputs the summariser model would see: an artist
    known by id alone gets its profile without the LLM, and timing that
    would measure nothing. Read-only."""
    from src.cache.metadata_cache import MetadataCache
    owns = cache is None
    if owns:
        cache = MetadataCache()
    try:
        queues = []
        for cat in SUMMARY_CATEGORIES:
            keys = [k for k, _prk, _t in stale_summaries(cat, cache)]
            if keys:
                queues.append(keys)
        out = []
        while queues and len(out) < n:
            for q in list(queues):
                if not q:
                    queues.remove(q)
                    continue
                key = q.pop(0)
                row = cache.conn.execute(
                    "SELECT response FROM api_cache WHERE cache_key = ? "
                    "AND expires_at > strftime('%Y-%m-%dT%H:%M:%S', 'now')",
                    (key.replace(":enriched:", ":raw:", 1),)).fetchone()
                try:
                    raw = json.loads(row[0]) if row else None
                except (ValueError, TypeError):
                    raw = None
                if isinstance(raw, dict) and raw.get("title") and _reaches_llm(raw):
                    out.append(raw)
                    if len(out) >= n:
                        break
        return out
    finally:
        if owns:
            cache.close()


def coverage(cache=None) -> dict:
    """Per-source completeness over the live library.

    Returns ``{"total": N, "sources": [{key, label, blurb, done, missing,
    pct, offer}]}``. ``offer`` is the whole point: it says whether a manual
    catch-up is still worth showing. The summary rows (``kind: "summary"``)
    follow the archive sources, one per category.
    """
    from src.cache.metadata_cache import MetadataCache
    owns = cache is None
    if owns:
        cache = MetadataCache()
    try:
        entries = _live_raw_entries(cache)
        total = len(entries)
        sources = []
        for key, spec in SOURCES.items():
            try:
                done = sum(1 for raw in entries if spec["done"](raw))
            except Exception as e:
                # The predicates are pure dict checks: raising here is a bug.
                logger.warning("[backfill] coverage for %s failed: %r", key, e)
                continue
            pct = (100.0 * done / total) if total else 100.0
            sources.append({
                "key": key,
                "label": i18n_spec(f"kb.source.{key}.label"),
                "blurb": i18n_spec(f"kb.source.{key}.blurb"),
                "done": done,
                "missing": total - done,
                "pct": round(pct, 1),
                "offer": total > 0 and pct < THRESHOLD_PCT,
            })
        try:
            sources.extend(summary_coverage(cache))
        except Exception as e:
            logger.warning("[backfill] summary coverage failed: %r", e)
        return {"total": total, "threshold_pct": THRESHOLD_PCT,
                "sources": sources,
                "any_offer": any(s["offer"] for s in sources)}
    finally:
        if owns:
            cache.close()


def pending(source: str, cache=None) -> list[dict]:
    """The titles still missing ``source``, as top-up arguments."""
    spec = SOURCES.get(source)
    if not spec:
        return []
    from src.cache.metadata_cache import MetadataCache
    owns = cache is None
    if owns:
        cache = MetadataCache()
    try:
        return [{
            "title": raw["title"],
            "media_type": raw["_media_type"],
            "tmdb_id": raw.get("tmdb_id"),
            "tvdb_id": raw.get("tvdb_id"),
            "imdb_id": raw.get("imdb_id"),
            "year": raw.get("year"),
            "cache_id": raw.get("_cache_id"),
            "anilist_id": raw.get("anilist_id"),
            "anidb_id": raw.get("anidb_id"),
        } for raw in _live_raw_entries(cache) if not spec["done"](raw)]
    finally:
        if owns:
            cache.close()


async def run_source(source: str, *, limit: int = 0, cache=None,
                     task=None, should_stop=None, on_progress=None,
                     width: int = WIDTH) -> dict:
    """Catch one source up. ``limit=0`` means no ceiling.

    ``should_stop`` is polled between titles so a UI cancel or a signal lands
    within one title rather than at the end of a multi-hour run; everything
    written so far stays written, and re-running resumes.

    ``width`` is how many titles are in flight at once — see WIDTH.

    ``on_progress(done, total, added)`` is for callers with no Activity view to
    write to. The significance walk is seven hours long on a full library, and
    with the app stopped — which is the right way to run it — ``task`` is None
    and the run is completely silent. A caller that prints cannot tell a slow
    job from a hung one; this lets it.
    """
    from src.services.media_enricher import topup_significance, topup_omdb
    from src.services.reception import topup_reception
    from src.services.wikidata import topup_wikidata

    owns = cache is None
    try:
        if source == "external_ids":
            # Bulk by nature: one library fetch answers thousands of titles,
            # so it does not walk the per-title path below.
            from src.services.external_ids import harvest
            # Without a handle passed in, harvest opens its own on the
            # worker thread its walk runs on.
            return await harvest(cache, limit=limit, task=task,
                                 should_stop=should_stop,
                                 on_progress=on_progress)
        if source not in ("significance", "reception", "wikidata", "omdb"):
            return error_of("err.backfill.unknown_source", source=repr(source))
        # Without a handle passed in, the scan and every top-up open their
        # own on the worker thread their cache work runs on.
        todo = await asyncio.to_thread(pending, source, cache=cache)
        if limit:
            todo = todo[:limit]

        async def _one(t):
            # cache_id first: the key the row is actually filed under beats any
            # key rebuilt from its contents.
            ids = dict(tmdb_id=t["tmdb_id"], tvdb_id=t["tvdb_id"],
                       anilist_id=t.get("anilist_id"),
                       anidb_id=t.get("anidb_id"),
                       cache_id=t.get("cache_id"))
            if source == "significance":
                return await topup_significance(t["title"], t["media_type"],
                                                cache=cache, year=t["year"], **ids)
            if source == "reception":
                return await topup_reception(t["title"], t["media_type"],
                                             cache=cache, year=t["year"], **ids)
            if source == "wikidata":
                return await topup_wikidata(t["title"], t["media_type"],
                                            imdb_id=t["imdb_id"], cache=cache, **ids)
            if not t["imdb_id"]:
                return False      # OMDb is keyed on the IMDb id, nothing to ask
            return await topup_omdb(t["title"], t["media_type"],
                                    imdb_id=t["imdb_id"], cache=cache, **ids)

        added = seen = 0
        remaining = iter(todo)

        def _tick(n, t):
            if n % 10 and n != len(todo):
                return
            if task is not None:
                from src.services.task_monitor import task_monitor
                task_monitor.update(task, processed=n, total=len(todo),
                                    message=i18n_spec("task.backfill.progress", title=t["title"][:40],
                                                      added=num(added)))
            if on_progress is not None:
                on_progress(n, len(todo), added)

        # A few titles in flight at once. On the significance walk a
        # title took a fraction of a second of Wikipedia and seconds of model, strictly alternating,
        # so the GPU idled through every fetch and the network through every
        # distillation. Overlapping them hides the smaller behind the larger —
        # what an offline Wikipedia copy would buy, without the copy.
        #
        # Deliberately small. Ollama serialises requests for one model on one
        # card, so a wider pool would not distil any faster; it would only
        # queue, and press harder on services that asked us to be gentle.
        async def _worker():
            nonlocal added, seen
            while True:
                if should_stop and should_stop():
                    return
                try:
                    t = next(remaining)   # single-threaded, no await: no race
                except StopIteration:
                    return
                try:
                    added += bool(await _one(t))
                except Exception as e:
                    log_topup_failure(logger, f"[backfill] {source}", t["title"], e)
                seen += 1
                _tick(seen, t)

        await asyncio.gather(*(_worker() for _ in range(max(1, width))))
        return {"source": source, "visited": seen, "added": added}
    finally:
        if owns and cache is not None:
            cache.close()
