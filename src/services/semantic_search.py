"""Curatarr — semantic library search core.

Extracted from chat's ``_get_rag_context`` so the SAME retrieval serves
both the hidden chat-RAG injection and the user-facing
``GET /api/library/semantic-search`` endpoint. The chat path keeps its
line format via ``format_rag_context()``.

The endpoint runs ``curated_search()`` on top: query parse (LLM) →
anchor-aware dual-probe retrieval → **deterministic constraint-evidence
scoring**. History of that last stage: a granite listwise rerank was
tried and removed — it collapsed on 20-40 candidate lists (positional
boilerplate, hallucinated constraint matches), and its tag input was
starved anyway by a doc-id bug (title-key cache lookups hit 3-4% while
doc-id lookups hit 87%). "Does a tag evidence this constraint?" is a
similarity question, not a generation task: embedding cosine between a
parsed constraint and each individual tag cannot overlook a literal
"Heist", cannot invent evidence, and produces an honest machine-built
fit note. The only LLM left in the loop is the query parse, which
proved reliable in every review round.
"""

import asyncio
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict

from src.database.runner import run_read
from src.services.watch_status import watched_lookup, watch_tag
from src.services.llm_utils import scrub_untrusted
from src.services.pc_guard import ollama_client
from src.services.ollama_hosts import ollama_for

logger = logging.getLogger(__name__)

# Interactive-search keep_alive: the summarizer default of 30s means every
# follow-up search pays a cold load; 5m keeps it warm across a search
# session without squatting on VRAM (curator_start evicts it anyway).
_SEARCH_KEEP_ALIVE = "5m"
_PARSE_TIMEOUT = 12.0


def _log_search_failure(what: str, e: BaseException) -> None:
    """An embedder / network outage stays at DEBUG (search degrades, chat
    answers); anything else is a bug and is logged so it can be found."""
    from src.services.enrichment_state import is_transient_error
    if is_transient_error(e):
        logger.debug("[search] %s failed: %s", what, e)
    else:
        logger.warning("[search] %s failed: %r", what, e, exc_info=True)

# ── Evidence-scoring constants — calibrated on tests/test_search_fixtures.py
# (two manual review rounds), do not tweak by feel. Constraint↔tag
# comparison is SYMMETRIC document-side embedding: the asymmetric
# search_query:/search_document: prefixes are tuned for query→long-document
# retrieval and collapse short-phrase similarity (short-phrase pairs
# collapse under asymmetric prefixes compared with symmetric document-side
# embeddings). Literal substring
# matches short-circuit to 1.0 BEFORE any embedding — a tag that says the
# constraint outright can never be missed again. ─────────────────────────────
# The four cosine cut-offs - evidence floor and ceiling, the positive cap
# (fit <= 5 below it) and the negation cap (fit <= 2 at or above it) - live
# with the embedding model: embed_models.SPECS, keys ev_floor / ev_ceil /
# t_low / t_neg. On nomic they are 0.72 / 0.95 / 0.78 / 0.85 (short
# unrelated tags cluster in a ~0.65-0.76 noise band); another model has
# its own, mapped on the same fixtures.
_W_RETRIEVAL = 0.35  # weight of the vector-retrieval score in fit
_W_EVIDENCE = 0.65   # weight of the constraint-evidence mean in fit
_TAG_CAP = 20        # tags per candidate fed into scoring
_NEG_PREFIXES = ("no ", "not ", "without ", "non-", "kein ", "keine ", "ohne ")
# Cast-demographic words form an ANTONYM family embeddings cannot separate
# ("adult cast"↔"Primarily Teen Cast" embeds near-identical). When both the
# constraint and a tag name a demographic and they DIFFER, that tag is
# counter-evidence — its similarity is forced to 0 for this constraint.
_DEMO_WORDS = ("adult", "teen", "child", "kid")

# Structure nouns that appear in BOTH constraints and tags without carrying
# the constraint's meaning. Example: "slow-burn family DYNAMICS"
# lexically matched "School club DYNAMICS" and "teacher-student DYNAMICS"
# at 1.00 — the shared word is scaffolding, not evidence. These words never
# count as a single-word match and cannot be the sole carrier of an
# all-words match.
_GENERIC_WORDS = frozenset({
    "dynamics", "dynamic", "setting", "settings", "elements", "element",
    "tone", "tones", "theme", "themes", "story", "stories", "narrative",
    "structure", "style", "styles", "school", "comedy", "drama",
    "character", "characters", "protagonist", "antagonist", "cast",
    "series", "anime", "show", "content",
})

# Curated concept families over the CLOSED AniList tag vocabulary (a few
# hundred tags). Embeddings can put a narrow tag and its umbrella phrase
# around 0.71 — inside the 0.65-0.76 short-tag noise band — so semantic-field membership
# is encoded explicitly: a constraint containing the trigger word treats any
# family member tag as literal evidence. Small on purpose; extend only with
# vocabulary actually observed in the library.
_CONCEPT_FAMILIES = {
    "fetish": ("femdom", "bondage", "sadism", "masochism", "vore", "bdsm",
               "psychosexual", "pain as pleasure", "yandere"),
    "kink": ("femdom", "bondage", "sadism", "masochism", "vore", "bdsm",
             "psychosexual", "pain as pleasure", "yandere"),
    "dark": ("gore", "body horror", "horror", "tragedy", "grim", "bleak",
             "dark", "psychological", "suicide", "death game"),
    # NB: no bare "sexual" member — it substring-matched "Heterosexual"
    # (an orientation tag, not a maturity marker) in calibration.
    "mature": ("seinen", "josei", "ecchi", "nudity", "explicit",
               "adult", "large breasts"),
}

# Mature TONE is a separate axis from the mature RATING: Seinen/Josei/
# Psychological/Gore synthesize "mature tone" (serious register) while
# slapstick nudity must NOT (the age-rating trap). Ordered by precision — best-match picks the earliest.
_TONE_FAMILY = ("seinen", "josei", "psychological", "noir", "gore", "tragedy")

# Comedy markers DAMPEN dark evidence found in the same tag: a tag like
# "Darkly comedic satire of genre tropes" would score a literal 1.00 for
# "darker" on a harmless light short. The tag names darkness
# and immediately laughs it off; cap such matches below the evidence
# threshold so they show as honest near-misses.
_COMEDY_MARKERS = ("comedic", "comedy", "slapstick", "parody", "gag",
                   "lighthearted", "light-hearted")
_COMEDY_DAMP = 0.60
_DARK_TRIGGERS = ("dark", "grim", "bleak")


def _families_for(ckey: str) -> tuple:
    """Family member tuples whose trigger appears in the constraint. The
    'mature'/'adult' trigger is skipped for CAST constraints — those are
    the demographic-guard's domain ("adult cast" must not be evidenced by
    Seinen/Explicit) — and for TONE constraints: the family encodes the
    content RATING (nudity/explicit), but "mature TONE" means serious
    register — "slapstick nudity" must not score a 1.00 for it.
    Tone constraints fall through to embeddings and stay honestly
    'unbelegt' rather than FSK-confused."""
    fams = []
    for trigger, members in _CONCEPT_FAMILIES.items():
        if trigger in ckey:
            if trigger == "mature" and ("cast" in ckey or "tone" in ckey):
                continue
            fams.append(members)
    if "adult" in ckey and "cast" not in ckey and "tone" not in ckey:
        fams.append(_CONCEPT_FAMILIES["mature"])
    if "tone" in ckey and any(w in ckey for w in ("mature", "adult",
                                                  "serious", "grim")):
        fams.append(_TONE_FAMILY)
    return tuple(fams)

_PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "anchor_title": {"type": ["string", "null"]},
        "constraints": {"type": "array", "items": {"type": "string"}},
        "search_text": {"type": "string"},
    },
    "required": ["anchor_title", "constraints", "search_text"],
}

_PARSE_SYS = (
    "You parse ONE media-library search query. "
    "anchor_title: the specific title referenced via like/similar-to, else null. "
    "Titles are often lowercase mid-sentence ('like series a but …' "
    "references the title Series A). "
    "constraints: hard requirements or exclusions results must satisfy, as short phrases. "
    "search_text: a dense content description of what is wanted, WITHOUT the anchor title."
)

# Deterministic net under the LLM parse: "like <X> but/with/except …" — a
# tonal query can make the parser miss a lowercase mid-sentence title
# (anchor null → no anchor vector, no self-filter, duplicate anchor cards).
# A wrong regex guess is harmless: _anchor_vector verifies the candidate
# against actual library titles and returns None on a miss.
_ANCHOR_RE = re.compile(
    r"\b(?:like|similar to|wie)\s+(.{3,80}?)\s+(?:but|with|without|except|aber|nur)\b",
    re.IGNORECASE)


async def semantic_hits(query: str, n_results: int = 5, domain: str = None,
                        user_id: int = None) -> list:
    """Ranked semantic hits over the ChromaDB vector store.

    When *domain* is given, only vectors tagged with that domain are
    considered — eliminating cross-media-type contamination. Each hit
    carries the watched-status tag (per *user_id*) and the size tag the
    chat context has always shown. This is the fast, LLM-free path the
    chat RAG rides; the search endpoint layers ``curated_search`` on top.
    """
    try:
        from src.services.embed_service import embed_query
        from src.vector_store.chromadb_wrapper import (
            get_chroma_db, run_chroma_first, domain_where as _domain_where)
        # QUERY side of the Nomic prefix schema — the one place the missing
        # prefixes measurably hurt retrieval (asymmetric search).
        t0 = time.monotonic()
        embedding = await embed_query(query)
        if not embedding:
            return []
        t1 = time.monotonic()
        chroma = get_chroma_db()
        results = await run_chroma_first(chroma.query, query_embeddings=[embedding],
                                         n_results=n_results,
                                         where=_domain_where(domain))
        t2 = time.monotonic()
    except Exception as e:
        # Embedder / Chroma outage: chat answers without library context.
        _log_search_failure("semantic search", e)
        return []
    # Outside the outage try: a bug in watched_lookup / short_size_tag used
    # to empty chat's library context at DEBUG, indistinguishable from an
    # outage. Still [] (chat must answer), but visible.
    try:
        hits = await run_read(_hits_from_results, results,
                              user_id=user_id, domain=domain)
    except Exception as e:
        logger.warning("semantic search: building hits failed: %s", e, exc_info=True)
        return []
    # which part a slow chat search waited on
    t3 = time.monotonic()
    if t3 - t0 >= 5:
        logger.info("[search] slow semantic search %.1f s: embed %.1f, chroma %.1f, hits %.1f",
                    t3 - t0, t1 - t0, t2 - t1, t3 - t2)
    return hits


def _hits_from_results(results: dict, user_id: int = None,
                       domain: str = None) -> list:
    """Chroma result dict → hit dicts (keeps vector rank, score AND doc id).

    The doc id is load-bearing: the enrichment cache keys most entries by
    the arr doc-id ("sonarr:123"), and title-keyed lookups only hit 3-4%
    of titles — the original cause of the search judging candidates with
    empty tag lists.

    Sync: watched_lookup plus one tech-profile query per hit read the main
    DB, so async callers run it via run_read.
    """
    ids = (results.get("ids") or [[]])[0]
    docs = results.get("documents", [[]])[0]
    metas = results.get("metadatas", [[]])[0]
    dists = (results.get("distances") or [[]])[0]
    from src.services.size_norms import short_size_tag
    watched = watched_lookup(user_id, [m.get("title", "") for m in metas],
                             category=domain)
    hits = []
    seen_titles = set()
    for idx, (doc, meta) in enumerate(zip(docs, metas)):
        title = meta.get("title", "Unknown")
        # The index can hold two docs for one title (id-keyed + title-keyed
        # from the writer's doc_id cascade) — the same series would show
        # twice in one result list. First (closest) doc wins.
        tkey = _norm_title(title)
        if tkey and tkey in seen_titles:
            continue
        seen_titles.add(tkey)
        dist = dists[idx] if idx < len(dists) else None
        hits.append({
            "title": title,
            "year": meta.get("year") or None,
            "genres": meta.get("genres", ""),
            "themes": meta.get("themes", ""),
            "doc": doc or "",
            "doc_id": str(ids[idx]) if idx < len(ids) and ids[idx] else None,
            "watch_tag": watch_tag(watched.get(title)),
            # The index never wrote tmdb/tvdb/plex keys into metadata, so the
            # size lookup has always resolved by title — call it that way.
            "size_tag": short_size_tag(title=title),
            "score": round(1.0 - dist, 4) if isinstance(dist, (int, float)) else None,
        })
    return hits


def _decorate_hits(new_hits: list, user_id: int = None,
                   domain: str = None) -> None:
    """Watched + size tags onto facet-probe hits, in place (main-DB reads:
    run it via run_read). The dicts are this search's own, not shared."""
    titles_new = [h["title"] for h in new_hits]
    watched = watched_lookup(user_id, titles_new, category=domain)
    from src.services.size_norms import short_size_tag
    for h in new_hits:
        h["watch_tag"] = watch_tag(watched.get(h["title"]))
        h["size_tag"] = short_size_tag(title=h["title"])


def format_rag_context(hits: list) -> str:
    """The exact line format the chat prompt has always injected: one line
    per hit. Titles, tags and texts come from media servers and metadata
    sites, so each is scrubbed and kept on that line."""
    def one_line(value) -> str:
        return " ".join(scrub_untrusted(value).split())

    lines = []
    for h in hits:
        stag = h.get("size_tag") or ""
        themes = one_line(h.get("themes"))
        lines.append(f"- {one_line(h['title'])} [{h['watch_tag']}]{(' ' + stag) if stag else ''} "
                     f"({one_line(h.get('genres'))}{', '+themes if themes else ''}): "
                     f"{one_line(h.get('doc'))[:200]}")
    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
# Curated search: parse → anchor-aware retrieve → constraint-evidence scoring
# ─────────────────────────────────────────────────────────────────────────────

def _norm_title(t: str) -> str:
    return "".join(c for c in (t or "").lower() if c.isalnum())


def _norm_tag(t: str) -> str:
    """Display-preserving normalization key: the index themes carry U+2011
    non-breaking hyphens ("Gore‑heavy") and casing collisions."""
    return re.sub(r"\s+", " ", (t or "").replace("‑", "-").strip()).lower()


async def _summarizer_json(system: str, user: str, schema: dict,
                           num_predict: int, timeout: float):
    """One summarizer-tier JSON call (granite) — used ONLY for the query
    parse. None on any failure; callers fall back to the plain vector
    order. Deliberately NOT curator-tier: an interactive search must never
    evict the summarizer mid-enrichment or wait behind the chat gate."""
    import httpx
    from src.config import settings
    from src.services.llm_utils import ollama_options, strip_think_tags
    # Deliberately no summariser_switch.wait_while_switching: a search must not hang
    # for a switch; a failed call during one falls back like any other.
    for model in (settings.SUMMARIZER_MODEL, settings.BASE_SUMMARIZER_MODEL):
        if not model:
            continue
        try:
            async with ollama_client(timeout=timeout) as client:
                r = await client.post(f"{ollama_for("enrich")}/api/chat", json={
                    "model": model,
                    "messages": [{"role": "system", "content": system},
                                 {"role": "user", "content": user}],
                    "stream": False,
                    "format": schema,
                    "keep_alive": _SEARCH_KEEP_ALIVE,
                    **ollama_options(temperature=0.1, num_predict=num_predict),
                })
            if r.status_code != 200:
                continue
            raw = strip_think_tags(r.json().get("message", {}).get("content", "") or "")
            return json.loads(raw)
        except (httpx.HTTPError, TimeoutError, ValueError) as e:
            # down, slow, or not JSON: try the next model
            logger.debug("[search] summarizer json via %s failed: %s", model, e)
        except Exception as e:
            logger.warning("[search] summarizer json via %s failed: %r", model, e,
                           exc_info=True)
    return None


async def _parse_query(query: str, domain: str = None):
    """Query → {anchor_title, constraints, search_text} or None."""
    hint = f" (library category: {domain})" if domain else ""
    parsed = await _summarizer_json(
        _PARSE_SYS, f"QUERY{hint}: {query}", _PARSE_SCHEMA,
        num_predict=220, timeout=_PARSE_TIMEOUT)
    if not isinstance(parsed, dict) or "search_text" not in parsed:
        return None
    anchor = parsed.get("anchor_title")
    return {
        "anchor_title": anchor.strip() if isinstance(anchor, str) and anchor.strip() else None,
        "constraints": [c for c in (parsed.get("constraints") or [])
                        if isinstance(c, str) and c.strip()][:6],
        "search_text": str(parsed.get("search_text") or "").strip() or query,
    }


async def _anchor_vector(anchor_title: str, domain: str = None):
    """Resolve an anchor title to its STORED index vector.

    The index ids follow the plex-key→tmdb→anilist→title cascade, so a
    direct get_by_id(title) misses id-keyed docs. Instead: a tiny vector
    probe for the title, then a normalized-title match against the top
    hits, then get_by_id on the MATCHED id for the stored embedding.
    Returns (vector|None, matched_title|None, genres_str).
    """
    try:
        from src.services.embed_service import embed_query
        from src.vector_store.chromadb_wrapper import get_chroma_db, run_chroma, domain_where as _domain_where
        probe = await embed_query(anchor_title)
        if not probe:
            return None, None, ""
        chroma = get_chroma_db()
        res = await run_chroma(chroma.query, query_embeddings=[probe], n_results=3,
                               where=_domain_where(domain))
        ids = (res.get("ids") or [[]])[0]
        metas = (res.get("metadatas") or [[]])[0]
        want = _norm_title(anchor_title)
        for cid, meta in zip(ids, metas):
            got = _norm_title(meta.get("title", ""))
            if got and (got == want or want in got or got in want):
                doc = await run_chroma(chroma.get_by_id, str(cid))
                emb = doc.get("embedding") if doc else None
                if emb is not None and len(emb):
                    return (list(emb), meta.get("title", ""),
                            meta.get("genres", "") or "")
    except Exception as e:
        _log_search_failure("anchor resolve", e)
    return None, None, ""


# ── Tag acquisition (doc-id first — the 87% path) ────────────────────────────

def _candidate_tags(hits: list, domain: str = None) -> list:
    """Per candidate: raw AniList tags (doc-id keyed — the truth source; the
    LLM-enriched keyword rewrite DROPS critical tags like a literal Heist)
    ∪ the Chroma themes phrases already on the hit. Cache-only, one handle.
    Returns a list[str] per hit, display casing preserved, deduped, capped.
    """
    from src.cache.metadata_cache import MetadataCache
    cache = None
    try:
        cache = MetadataCache()
    except Exception as e:
        logger.warning("[search] cache open failed - ranking without tags: %s", e)
    out = []
    read_warned: list = []     # once per call: this runs per hit, per key
    for h in hits:
        tags, seen = [], set()

        def _add(items):
            for t in items or []:
                s = str(t).replace("‑", "-").strip()
                k = _norm_tag(s)
                if s and k not in seen:
                    seen.add(k)
                    tags.append(s)

        if cache is not None and domain:
            def _read(key):
                try:
                    hit = cache.get_cache(key)
                except Exception as e:
                    # read as a miss: the hit ranks on its Chroma themes alone
                    if not read_warned:
                        read_warned.append(True)
                        logger.warning("[search] tag cache read failed: %s", e)
                    hit = None
                return (hit or {}).get("response") or {}

            # RAW entries are external-id keyed (raw:anime:12345) while the
            # chroma doc id is the arr doc id (sonarr:123) — a direct
            # raw:{doc_id} read misses, which starved a candidate of its
            # Seinen/Noir/Gore raw tags (only the lossy enriched keywords
            # + themes arrived). The enriched entry DOES hit on the doc id
            # and embeds the resolved external ids: read it first, follow
            # its ids to the raw entry, and only then fall back.
            enriched = {}
            if h.get("doc_id"):
                enriched = _read(f"enriched:{domain}:{h['doc_id']}")
            raw = {}
            for rid in (enriched.get("anilist_id"), enriched.get("tmdb_id"),
                        h.get("doc_id"), (h.get("title") or "")[:40]):
                if rid:
                    raw = _read(f"raw:{domain}:{rid}")
                    if raw.get("tags") or raw.get("keywords"):
                        break
            _add(raw.get("tags") or raw.get("keywords"))
            if not tags:
                _add(enriched.get("keywords"))
            if not tags:
                _add(_read(f"enriched:{domain}:{(h.get('title') or '')[:40]}")
                     .get("keywords"))
        _add((h.get("themes") or "").split(","))
        out.append(tags[:_TAG_CAP])
    try:
        if cache is not None:
            cache.close()
    except Exception:  # noqa: BLE001 - releasing a handle; the tags are already read
        pass
    return out


# ── Embedding with a persistent per-text cache ───────────────────────────────

# In-process: norm_text -> unit vector (for _vec_memo_model), least recently
# used first. Bounded: the keys are open vocabulary (query constraints and the
# LLM-written theme phrases on every hit, not just the closed AniList set) and
# each 768-float list costs ~25 KB, so an unbounded memo grew to hundreds of
# MB over months of searching. One search resolves
# at most ~810 texts (40 hits x _TAG_CAP + constraints); the cap leaves room
# for several in flight, and an evicted text is one api_cache read away.
_VEC_MEMO_CAP = 4096
_vec_memo: "OrderedDict[str, list]" = OrderedDict()
# The model the memo's vectors came from. Effectively a (model, text) key with
# one model resident: the memo used to be keyed by text alone, so after an
# embedding-profile flip old-model vectors were compared against new-model
# ones. A model change empties it. (Readers keep their text-keyed lookups.)
_vec_memo_model: dict = {"model": None}
_dot_mismatch_warned: set = set()


async def _texts_to_vectors(texts: list) -> dict:
    """norm_text -> unit vector for every distinct text, via nomic (CPU).

    ALWAYS document-side (symmetric): constraints and tags are compared as
    short phrases against each other, and the asymmetric prefix schema is
    a retrieval tool that collapses short-phrase cosines (see the constants
    block). Two cache layers: an in-process memo and the api_cache sqlite
    (``tagemb:{model}:{sha1}`` — the taste_engine emb:* pattern). The raw
    AniList vocabulary is a CLOSED set of a few hundred tags, so after warm-up almost
    every search scores fully from cache. Misses are embedded batched.
    """
    from src.services.embed_service import (get_profile, _post_embed, _l2)
    prof = get_profile()
    model = prof.get("model") or ""
    if _vec_memo_model["model"] != model:
        _vec_memo.clear()
        _vec_memo_model["model"] = model
    want = {}
    for t in texts:
        k = _norm_tag(t)
        if k:
            want.setdefault(k, t)
    result, misses = {}, []
    warned: list = []     # once per call: this runs per tag

    def _ck(k: str) -> str:
        return f"tagemb2:{model}:{hashlib.sha1(k.encode(), usedforsecurity=False).hexdigest()[:16]}"

    # The api_cache file has its own lock: both cache passes run on a worker
    # thread, each with its own handle (handles are per thread).
    def _open():
        try:
            from src.cache.metadata_cache import MetadataCache
            return MetadataCache()
        except Exception as e:
            # no cache pass: every tag is embedded afresh, nothing stored
            if not warned:
                warned.append(True)
                logger.warning("[search] tag-vector cache open failed: %s", e)
            return None

    def _release(cache) -> None:
        try:
            if cache is not None:
                cache.close()
        except Exception:  # noqa: BLE001 - releasing a handle; the vectors are computed
            pass

    def _read_cached(keys: list):
        """(cache usable, {k: vec}) for the keys with a stored vector."""
        cache = _open()
        found: dict = {}
        if cache is None:
            return False, found
        try:
            for k in keys:
                try:
                    hit = cache.get_cache(_ck(k))
                    vec = ((hit or {}).get("response") or {}).get("v")
                    if vec:
                        found[k] = vec
                except Exception as e:
                    # read as a miss: the tag is embedded afresh
                    if not warned:
                        warned.append(True)
                        logger.warning("[search] tag-vector cache read failed: %s", e)
        finally:
            _release(cache)
        return True, found

    def _write_cached(items: list) -> None:
        cache = _open()
        if cache is None:
            return
        try:
            for k, unit in items:
                try:
                    cache.set_cache(_ck(k), {"v": unit}, days=90)
                except Exception as e:
                    if not warned:
                        warned.append(True)
                        logger.warning("[search] tag-vector cache write "
                                       "failed: %s", e)
        finally:
            _release(cache)

    cache_ok, cached = await asyncio.to_thread(
        _read_cached, [k for k in want if k not in _vec_memo])
    for k, orig in want.items():
        if k in _vec_memo:
            _vec_memo.move_to_end(k)
            result[k] = _vec_memo[k]
            continue
        vec = cached.get(k)
        if vec:
            _vec_memo[k] = vec
            result[k] = vec
            continue
        misses.append((k, orig))
    if misses:
        from src.services import embed_models
        sym = embed_models.formats(prof)["symmetric"]
        num_ctx = int(prof.get("num_ctx") or 512)
        texts_in = [embed_models.apply(sym, orig) for _, orig in misses]
        vecs = []
        for i in range(0, len(texts_in), 32):
            vecs.extend(await _post_embed(model, texts_in[i:i + 32], num_ctx))
        if len(vecs) == len(misses):
            fresh = []
            for (k, _orig), v in zip(misses, vecs):
                unit = _l2(v)
                if unit:
                    _vec_memo[k] = unit
                    result[k] = unit
                    fresh.append((k, unit))
            if cache_ok and fresh:
                await asyncio.to_thread(_write_cached, fresh)
    # Trimmed after this call's inserts, oldest first: every text resolved
    # here is now among the most recent, so _evidence_scores still finds
    # them all. (A call that raised mid-embed is trimmed by the next one.)
    _trim_vec_memo(len(want))
    return result


def _trim_vec_memo(protect: int = 0) -> None:
    """Drop least-recently-used vectors past the cap — never below
    *protect*, the number of texts the call that just ran needs."""
    limit = max(_VEC_MEMO_CAP, protect)
    while len(_vec_memo) > limit:
        _vec_memo.popitem(last=False)


def _dot(a: list, b: list) -> float:
    """Cosine of two unit vectors. Different lengths (vectors from two
    embedding models) score 0.0 — no evidence — with a one-time WARNING per
    length pair; zip() used to truncate silently to a meaningless number."""
    if len(a) != len(b):
        pair = (len(a), len(b))
        if pair not in _dot_mismatch_warned:
            _dot_mismatch_warned.add(pair)
            logger.warning("[semantic] vector length mismatch %d vs %d — "
                           "mixed embedding models? scored as no evidence", *pair)
        return 0.0
    return sum(x * y for x, y in zip(a, b))


def _split_negation(constraint: str):
    """'no gore' → ('gore', True); 'darker' → ('darker', False)."""
    c = constraint.strip()
    low = c.lower()
    for p in _NEG_PREFIXES:
        if low.startswith(p):
            return c[len(p):].strip() or c, True
    return c, False


def _family_priority(tkey: str, families: list) -> int | None:
    """Rank of the first concept-family member this tag carries, or None.

    Families are curated in preference order, so the first family to match
    wins and the member's position inside it becomes the rank — a later
    family never outranks an earlier one.
    """
    for fam in families:
        for member_rank, member in enumerate(fam):
            if member in tkey:
                return 1 + member_rank
    return None


def _lexical_evidence(ckey: str, tags: list, negated: bool,
                      used_tags: set) -> str | None:
    """The most PRECISE tag literally carrying this constraint, or None.

    Literal containment is evidence by definition — no model involved. This
    is the hard guarantee that a tag spelling out "Heist" can never be
    overlooked again. Deliberately strict: the whole constraint core as a
    substring, ALL its words (at least one of them a carrier), or one
    DISTINCTIVE word of >= 6 chars — never "cast" or "tone", which matched
    Teen/Female Cast during calibration.

    PRECISION decides, not tag order: a candidate may cite "slow-burn
    romance" while its tags literally say "found family heist".
    Direct containment wins (priority 0), then family members in their
    curated order.
    """
    cwords = [w for w in ckey.split() if len(w) >= 4]
    carriers = [w for w in cwords if w not in _GENERIC_WORDS]
    families = _families_for(ckey)
    best = None   # (priority, tag)
    for t in tags:
        tkey = _norm_tag(t)
        if not tkey or (not negated and tkey in used_tags):
            continue
        # All-words counts only when at least one CARRIER word is among the
        # matches (a tag matching nothing but scaffolding words is no evidence).
        all_words_hit = (cwords and all(w in tkey for w in cwords)
                         and any(w in tkey for w in carriers))
        prio = None
        if (len(ckey) >= 4 and (ckey in tkey or tkey in ckey))                 or all_words_hit                 or any(w in tkey for w in carriers if len(w) >= 6):
            prio = 0
        else:
            prio = _family_priority(tkey, families)
        if prio is not None and (best is None or prio < best[0]):
            best = (prio, t)
            if prio == 0:
                break
    return best[1] if best is not None else None


def _semantic_evidence(ckey: str, tags: list, negated: bool, used_tags: set,
                       best_sim: float, best_tag) -> tuple:
    """Closest tag by embedding cosine — only ever IMPROVES on what lexical
    matching already found, so a literal hit is never argued away.

    Returns the incoming pair unchanged when the constraint has no vector.
    """
    cvec = _vec_memo.get(ckey)
    if not cvec:
        return best_sim, best_tag
    c_demo = {w for w in _DEMO_WORDS if w in ckey}
    dark_c = any(d in ckey for d in _DARK_TRIGGERS)
    for t in tags:
        tkey = _norm_tag(t)
        if not negated and tkey in used_tags:
            continue
        # Demographic antonym guard: a DIFFERING cast-age tag is
        # counter-evidence, not near-evidence.
        if c_demo:
            t_demo = {w for w in _DEMO_WORDS if w in tkey}
            if t_demo and t_demo != c_demo:
                continue
        tvec = _vec_memo.get(tkey)
        if tvec:
            s = _dot(cvec, tvec)
            if dark_c and not negated and any(
                    cm in tkey for cm in _COMEDY_MARKERS):
                s = min(s, _COMEDY_DAMP)
            if s > best_sim:
                best_sim, best_tag = s, t
    return best_sim, best_tag


def _best_constraint_match(text: str, negated: bool, tags: list,
                           used_tags: set) -> tuple:
    """Strongest evidence one candidate's tags offer for ONE constraint.

    Lexical first (a literal match is a certainty at 1.0), then embeddings
    for the fuzzy rest. Returns (similarity, tag | None); the caller decides
    what that similarity is worth and records the tag as spent.
    """
    ckey = _norm_tag(text)
    best_sim, best_tag = 0.0, None

    lex_tag = _lexical_evidence(ckey, tags, negated, used_tags)
    if lex_tag is not None:
        best_sim, best_tag = 1.0, lex_tag

    # Comedy dampener for dark constraints: a tag that names the darkness
    # while laughing it off is a near-miss, not evidence. Applied before the
    # semantic pass so a damped literal can still be beaten by a real match.
    if (best_tag is not None and not negated
            and any(d in ckey for d in _DARK_TRIGGERS)
            and any(cm in _norm_tag(best_tag) for cm in _COMEDY_MARKERS)):
        best_sim = min(best_sim, _COMEDY_DAMP)

    if best_sim < 1.0:
        best_sim, best_tag = _semantic_evidence(
            ckey, tags, negated, used_tags, best_sim, best_tag)
    return best_sim, best_tag


def _embed_profile() -> dict:
    """The live embedding profile (cached in embed_service)."""
    from src.services.embed_service import get_profile
    return get_profile()


def _evidence_scores(constraints: list, cand_tags: list, hits: list) -> list:
    """Deterministic fit per candidate from constraint↔tag cosine evidence.

    Returns a list of (fit_int_0_10, note_str) aligned with *hits*. The
    caller has already resolved all needed vectors into _vec_memo via
    _texts_to_vectors — this function is pure math and cannot hallucinate:
    every claim in the note quotes the argmax tag and its cosine.
    """
    cons = [_split_negation(c) for c in constraints]
    from src.services import embed_models
    _cal = embed_models.thresholds(_embed_profile())
    ev_floor, ev_ceil, t_low, t_neg = (_cal[k] for k in ("ev_floor", "ev_ceil", "t_low", "t_neg"))
    # Batch-relative retrieval normalization (scores are cosine-similarity
    # derived and shift with the query — the ORDER carries the signal).
    scores = [h.get("score") for h in hits]
    known = [s for s in scores if isinstance(s, (int, float))]
    lo, hi = (min(known), max(known)) if known else (0.0, 1.0)
    span = (hi - lo) or 1.0

    out = []
    for hi_idx, (h, tags) in enumerate(zip(hits, cand_tags)):
        r = scores[hi_idx]
        r_norm = ((r - lo) / span) if isinstance(r, (int, float)) else 0.5
        # Constraint-probe hits are tone matches from OUTSIDE the anchor's
        # genre neighbourhood — welcome, but at equal evidence
        # they should rank behind actual neighbours (a thriller must not
        # stroll into a slice-of-life query on one "Psychological
        # manipulation" tag). Half retrieval weight.
        if h.get("_probe") == "constraint":
            r_norm *= 0.5
        evs, notes = [], []
        met = 0
        capped5 = capped2 = False
        # Tag exclusivity across POSITIVE constraints: one
        # tag could otherwise carry half the query ("Body horror and gore"
        # evidencing darker AND mature tone at 1.00 each; "Psychological
        # manipulation" double-billing the same way). Each
        # tag may evidence at most ONE positive constraint; negation checks
        # are exempt (a used tag can still violate an exclusion).
        used_tags: set = set()
        for text, negated in cons:
            best_sim, best_tag = _best_constraint_match(
                text, negated, tags, used_tags)
            if (not negated and best_tag is not None
                    and best_sim >= t_low):
                used_tags.add(_norm_tag(best_tag))
            if negated:
                # A satisfied exclusion is FULL evidence — "no gore" met is
                # as good as a positive constraint met, not a 1-sim penalty
                # that punishes benign vocabulary proximity.
                if best_sim >= t_neg:
                    capped2 = True
                    evs.append(0.0)
                    notes.append(f"violates '{text}' ↔ {best_tag} ({best_sim:.2f})")
                else:
                    evs.append(1.0)
                    met += 1
                    notes.append(f"free of '{text}' ✓")
            else:
                ev = max(0.0, min(1.0, (best_sim - ev_floor) / (ev_ceil - ev_floor)))
                evs.append(ev)
                if best_sim < t_low:
                    capped5 = True
                    notes.append(
                        f"{text}: unbelegt"
                        + (f" (best: {best_tag} {best_sim:.2f})" if best_tag else ""))
                else:
                    met += 1
                    notes.append(f"{text} ↔ {best_tag} ({best_sim:.2f})")
        ev_mean = sum(evs) / len(evs) if evs else 0.5
        fit = 10.0 * (_W_RETRIEVAL * r_norm + _W_EVIDENCE * ev_mean)
        if capped5:
            fit = min(fit, 5.0)
        if capped2:
            fit = min(fit, 2.0)
        # met = constraints actually evidenced (counted at the note sites:
        # positives at/above threshold, satisfied exclusions). Surfaced so
        # a CONTRAST query ("cute pastel" + "psychological warfare") whose
        # halves no single library title carries reads as the partial-match
        # list it is, instead of masquerading as recommendations.
        out.append((int(round(fit)), " · ".join(notes)[:220], met))
    return out


async def curated_search(query: str, n_results: int = 10, domain: str = None,
                         user_id: int = None) -> dict:
    """Parse → anchor-aware dual-probe retrieval → deterministic
    constraint-evidence scoring. ``mode`` reports the serving path:
    "evidence" (scored against parsed constraints) or "vector" (plain
    similarity order — parse failed or the query stated no constraints)."""
    limit = max(1, min(int(n_results or 10), 25))
    parsed = await _parse_query(query, domain)
    if parsed and not parsed["anchor_title"]:
        m = _ANCHOR_RE.search(query)
        if m:
            parsed["anchor_title"] = m.group(1).strip(" .,;:'\"")
    anchor_used = None
    anchor_genres = ""

    # Retrieval vector: the anchor item's stored embedding when the query
    # references a library title (similar-to-item), else the query text.
    vec = None
    if parsed and parsed["anchor_title"]:
        vec, anchor_used, anchor_genres = await _anchor_vector(
            parsed["anchor_title"], domain)
    try:
        if vec is None:
            from src.services.embed_service import embed_query
            vec = await embed_query((parsed or {}).get("search_text") or query)
        if not vec:
            return {"results": [], "mode": "vector", "anchor": None}
        from src.vector_store.chromadb_wrapper import get_chroma_db, run_chroma, domain_where as _domain_where
        fetch_n = min(40, max(3 * limit, 24))
        results = await run_chroma(
            get_chroma_db().query, query_embeddings=[vec], n_results=fetch_n,
            where=_domain_where(domain))
        hits = await run_read(_hits_from_results, results,
                              user_id=user_id, domain=domain)
    except Exception as e:
        _log_search_failure("curated retrieval", e)
        return {"results": await semantic_hits(query, limit, domain, user_id),
                "mode": "vector", "anchor": None}

    # "like X but …" wants neighbours of X, not X itself.
    if anchor_used:
        want = _norm_title(anchor_used)
        hits = [h for h in hits if _norm_title(h["title"]) != want]

    # FACET probe (multi-vector items, stage 1): each positive constraint
    # searches the theme-point collection; parents whose DIFFERENT facets
    # hit DIFFERENT constraints are the contrast-resolution this stage
    # exists for and keep full retrieval weight. Falls through to the
    # legacy constraint-text probe while the facet backfill is young.
    facet_found = False
    if parsed and parsed["constraints"]:
        try:
            from src.services.facet_index import facet_probe
            # Positive constraints ONLY: probing a negated constraint ("no
            # gore" → probe for gore) would actively pull anti-matches into
            # the pool (external eval catch).
            cons_split = [_split_negation(c) for c in parsed["constraints"]]
            cons_core = [text for text, neg in cons_split if not neg]
            cvmap = await _texts_to_vectors(cons_core)
            cvecs = [cvmap.get(_norm_tag(c)) for c in cons_core]
            probe = await facet_probe(cvecs, domain) if cvecs else {}
            if probe:
                facet_found = True
                ag = {g.strip().lower()
                      for g in (anchor_genres or "").split(",") if g.strip()}
                seen = {_norm_title(h["title"]) for h in hits}
                if anchor_used:
                    seen.add(_norm_title(anchor_used))
                from src.vector_store.chromadb_wrapper import get_chroma_db as _g, run_chroma
                chroma = _g()
                ranked = sorted(probe.items(),
                                key=lambda kv: -max(kv[1]["sims"].values(),
                                                    default=0.0))
                added = 0
                for parent, rec in ranked:
                    if added >= 12 or len(hits) >= 40:
                        break
                    if _norm_title(rec.get("title", "")) in seen:
                        continue
                    hg = {g.strip().lower()
                          for g in (rec.get("genres") or "").split(",")
                          if g.strip()}
                    if ag and hg and not (hg & ag):
                        continue
                    doc = await run_chroma(chroma.get_by_id, parent)
                    meta = (doc or {}).get("metadata") or {}
                    h = {
                        "title": rec.get("title") or meta.get("title", "?"),
                        "year": meta.get("year") or None,
                        "genres": meta.get("genres", rec.get("genres", "")),
                        "themes": meta.get("themes", ""),
                        "doc": (doc or {}).get("document") or "",
                        "doc_id": parent,
                        "watch_tag": "",
                        "size_tag": "",
                        "score": max(rec["sims"].values(), default=0.0),
                    }
                    # Contrast bonus: >=2 distinct constraints hit by
                    # distinct facets → full retrieval weight; single-facet
                    # hits get the probe damping like the legacy probe.
                    if rec.get("hits", 0) < 2:
                        h["_probe"] = "constraint"
                    seen.add(_norm_title(h["title"]))
                    hits.append(h)
                    added += 1
                if added:
                    try:
                        await run_read(_decorate_hits, hits[-added:],
                                       user_id, domain)
                    except Exception as e:
                        logger.warning("[search] facet hit decoration failed: %s", e)
        except Exception as e:
            _log_search_failure("facet probe", e)

    # LEGACY constraint-text probe — transitional fallback while the facet
    # collection is empty/young: the anchor/search-text vector stays glued
    # to the anchor's genre neighbourhood ("slice of life …"), so
    # cross-genre titles that nail the TONE
    # never enter the pool. A probe embedded from
    # the constraints alone widens it; evidence scoring sorts the union.
    if parsed and parsed["constraints"] and not facet_found:
        try:
            from src.services.embed_service import embed_query as _eq
            cvec = await _eq(", ".join(parsed["constraints"]))
            if cvec:
                cres = await run_chroma(
                    get_chroma_db().query, query_embeddings=[cvec], n_results=max(12, fetch_n // 2),
                    where=_domain_where(domain))
                extra = await run_read(_hits_from_results, cres,
                                       user_id=user_id, domain=domain)
                seen = {_norm_title(h["title"]) for h in hits}
                if anchor_used:
                    seen.add(_norm_title(anchor_used))
                # Genre-coherence gate: with a known anchor, a
                # probe hit sharing NO genre with it is a tonal stray from
                # another world — e.g. a thriller walking into a
                # slice-of-life query on one "Psychological
                # manipulation" tag. Hits with some genre overlap
                # (Action/Drama) survive; without an anchor the probe stays
                # genre-free by design.
                ag = {g.strip().lower()
                      for g in (anchor_genres or "").split(",") if g.strip()}
                if ag:
                    kept = []
                    for h in extra:
                        hg = {g.strip().lower()
                              for g in (h.get("genres") or "").split(",")
                              if g.strip()}
                        if hg and not (hg & ag):
                            logger.debug("[search] probe hit %r dropped — "
                                         "no genre overlap with anchor",
                                         h.get("title"))
                            continue
                        kept.append(h)
                    extra = kept
                for h in extra:
                    h["_probe"] = "constraint"
                hits += [h for h in extra
                         if _norm_title(h["title"]) not in seen][:max(0, 40 - len(hits))]
        except Exception as e:
            _log_search_failure("constraint probe", e)

    if not hits:
        return {"results": [], "mode": "vector", "anchor": anchor_used}

    if parsed and parsed["constraints"]:
        try:
            cand_tags = await asyncio.to_thread(_candidate_tags, hits, domain)
            cons_core = [_split_negation(c)[0] for c in parsed["constraints"]]
            await _texts_to_vectors(
                cons_core + [t for tags in cand_tags for t in tags])
            # pure-Python cosine over every constraint × candidate tag
            scored = await asyncio.to_thread(
                _evidence_scores, parsed["constraints"], cand_tags, hits)
            order = sorted(range(len(hits)),
                           key=lambda i: (-scored[i][0], i))
            out = []
            for i in order[:limit]:
                h = dict(hits[i])
                h.pop("_probe", None)
                h["fit"], h["fit_note"], h["met"] = scored[i]
                out.append(h)
            # Coverage honesty: tell the UI how much of the
            # profile the BEST candidate actually carries, so a split
            # contrast query renders as "partial matches", not as
            # recommendations.
            coverage = {"best_met": max((s[2] for s in scored), default=0),
                        "constraints": len(parsed["constraints"])}
            return {"results": out, "mode": "evidence",
                    "anchor": anchor_used, "coverage": coverage}
        except Exception as e:
            logger.warning("[search] evidence scoring failed — vector order: %s", e)

    out = []
    for h in hits[:limit]:
        h = dict(h)
        h.pop("_probe", None)
        out.append(h)
    return {"results": out, "mode": "vector", "anchor": anchor_used}
