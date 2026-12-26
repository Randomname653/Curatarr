"""
Curatarr - Episodic Memory Service

Gives the curator LLM the ability to actively retrieve memories
rather than stuffing everything into context.

Architecture (inspired by EM-LLM but simpler and local):

  WRITE: Any significant event → summary → embedding → stored in memory DB
         Events: chat exchange, feedback, binge, taste change, explicit statement

  READ:  LLM generates a "memory query" → semantic search → top-k memories
         returned → injected into context as [MEMORIES] block

  FORGET: Old, low-importance, superseded memories decay over time

Memory types:
  - taste_observation   "User rapidly consumed a series — suggesting high engagement"
  - explicit_statement  "User explicitly expressed disinterest in a specific genre"
  - feedback            "User provided negative feedback on a recommendation with a specific reason"
  - viewing_pattern     "User exhibits a distinct temporal viewing habit"
  - preference_shift    "User's listening for a specific genre dropped 40% this week vs avg"
  - conversation        "User asked about similar shows to X, liked suggestions"
"""

import asyncio
import json
import logging
import math
import re
from datetime import datetime, timedelta
from typing import Optional

import httpx
from sqlalchemy import case, func, literal

from src.database.connection import get_db_session
from src.services import embed_models
from src.database.runner import run_read, run_write
from src.database.models import EpisodicMemory
from src.services.taste_vectors import merge_feedback_into_vector
from src.config import settings
from src.services.ollama_hosts import ollama_for
from src.services.pc_guard import ollama_client
from src.services.llm_utils import (
    parse_llm_json, ollama_options, object_schema, scrub_untrusted,
    SUMMARIZER_KEEP_ALIVE,
)
from src.services.protection_intent import (  # noqa: F401  re-exports
    PROTECTION_PREGATE_ENFORCED, _ACTION_FIELDS, _AFFIRM_ONLY,
    _ASSISTANT_DELETE_STANCE_TOKENS, _DELETION_COMMENT_SCHEMA, _KEEP_CUES,
    _MAX_PROTECT_ACTIONS_PER_TURN, _NEGATIONS, _PROTECTION_SYSTEM,
    _REC_FEEDBACK_SCHEMA, _USER_DELETE_INTENT_TOKENS,
    _build_protection_intent_line, _build_protection_prompt,
    _call_protection_classifier, _check_protection_pre_gate,
    _fetch_recent_thread_turns, _ground_protection_actions,
    _opens_with_field_label, _split_action_line, _user_delete_intent,
    analyze_deletion_comment, analyze_recommendation_feedback,
    detect_and_handle_protection, handle_protection_intent, protection_gate,
    protection_worth_checking,
)
from src.services.memory_extraction import (  # noqa: F401  re-exports
    _POST_TURN_QUIET_S, _PREF_CUES, _THREAD_EXTRACT_DEBOUNCE_S, _carded,
    _debounced_thread_extract, _extract_key, _run_memory_extraction,
    extract_catchup, extract_memories_from_thread, flush_all_pending_extractions,
    flush_thread_extraction, schedule_thread_extraction,
)

logger = logging.getLogger(__name__)

# JSON schemas sent as Ollama's "format" on the free-JSON summariser calls: the
# runner then emits exactly this object (benched: no parse fails, the
# conflict known-answer set equal or better than prompt-only JSON).
_CONFLICT_SCHEMA = object_schema(
    status={"type": "string",
            "enum": ["CONTRADICTION", "REAFFIRMATION", "NUANCE", "UNRELATED"]},
    reason={"type": "string"},
)


# ── IMPORTANCE SCORING ────────────────────────────────────────────────────────

IMPORTANCE_WEIGHTS = {
    "explicit_statement": 1.0,   # "I strongly dislike X" — always important
    "feedback":           0.9,   # thumbs down with reason
    "taste_observation":  0.7,   # inferred from behavior
    "preference_shift":   0.8,   # significant change
    "viewing_pattern":    0.5,   # temporal habits
    "conversation":       0.4,   # general chat context
}


def compute_importance(memory_type: str, content: str, metadata: dict) -> float:
    base = IMPORTANCE_WEIGHTS.get(memory_type, 0.5)
    # Boost if user was explicit
    if any(w in content.lower() for w in ["hate", "love", "never", "always", "dislike", "boring"]):
        base = min(1.0, base + 0.2)
    # Boost if involves a specific title
    if metadata.get("title"):
        base = min(1.0, base + 0.1)
    return round(base, 3)


# ── EMBEDDING ─────────────────────────────────────────────────────────────────

async def _embed(text: str, kind: str = "document") -> Optional[list]:
    """Embed via the central embed service (CPU-only there — a GPU-resident
    embedder used to throttle every judge verdict to 0.5 t/s).

    kind: "document" for stored memories, "query" for retrieval lookups —
    the Nomic prefix schema's asymmetric sides. Stored memory embeddings
    are re-embedded document-side by the migration runner, so both sides
    stay in one space."""
    from src.services.embed_service import embed_documents, embed_query
    try:
        if kind == "query":
            return await embed_query(text)
        vecs = await embed_documents([text])
        return vecs[0] if vecs else None
    except Exception as e:
        # WARNING, not DEBUG: a None here means the memory is written without
        # an embedding and only ever ranks on the neutral score.
        logger.warning("Memory embedding failed: %s", e)
        return None


# Semantic score for a memory that cannot be compared with the query (no
# stored embedding, or one from a different embedding model): the embedding
# model's "memory_neutral" (embed_models; 0.3 on nomic).
_dim_mismatch_warned: set = set()


def _cosine_similarity(a: list, b: list) -> Optional[float]:
    """Cosine of a and b. None when the dimensions differ (vectors from two
    embedding models): callers treat that like "no embedding". It used to
    return 0.0, ranking such a memory BELOW one with no embedding at all
    (neutral 0.3). Warned once per dimension pair."""
    if not a or not b:
        return 0.0
    if len(a) != len(b):
        pair = (len(a), len(b))
        if pair not in _dim_mismatch_warned:
            _dim_mismatch_warned.add(pair)
            logger.warning("[memory] embedding dimension mismatch %d vs %d — "
                           "stored vectors from another model? treated as "
                           "no embedding", *pair)
        return None
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


# ── WRITE MEMORY ──────────────────────────────────────────────────────────────

async def write_memory(
    user_id: int,
    memory_type: str,
    content: str,
    metadata: dict = None,
    media_category: str = None,
) -> Optional[int]:
    """
    Store a new episodic memory.
    Returns the memory ID or None on failure.
    """
    if not content or len(content.strip()) < 10:
        return None

    importance = compute_importance(memory_type, content, metadata or {})
    embedding = await _embed(content)

    def _save() -> int:
        with get_db_session() as db:
            mem = EpisodicMemory(
                user_id=user_id,
                memory_type=memory_type,
                content=content,
                metadata_json=json.dumps(metadata or {}),
                media_category=media_category,
                importance=importance,
                embedding_json=json.dumps(embedding) if embedding else None,
                created_at=datetime.utcnow(),
                last_accessed=datetime.utcnow(),
                access_count=0,
            )
            db.add(mem)
            db.commit()
            db.refresh(mem)
            logger.debug("Wrote memory %d (type=%s importance=%.2f)", mem.id, memory_type, importance)
            return mem.id

    return await run_write(_save)
    
# ── CHECK MEMORIES FOR CONFLICTS ──────────────────────────────────────────────

# A CONTRADICTION no longer hard-deletes the old memory: it is marked
# superseded in its metadata (recoverable, auditable) and retrieval skips it.
# And a statement this much WEAKER than the one it contradicts (a passing
# chat remark vs an explicit, reaffirmed preference) never supersedes it —
# it is weighed as nuance instead.
_SUPERSEDE_MARGIN = 0.15
_SUPERSEDED_IMPORTANCE = 0.05


def _is_superseded(metadata_json) -> bool:
    try:
        return bool((json.loads(metadata_json or "{}") or {}).get("superseded_by"))
    except (ValueError, TypeError, AttributeError):
        return False


def _json_field(col, path: str):
    """``json_extract(col, path)``, NULL for text that is not JSON: a bare
    json_extract raises on malformed JSON and would fail the whole query,
    where _is_superseded reads garbage as "not superseded"."""
    return case((func.json_valid(col) == 1, func.json_extract(col, path)), else_=None)


def not_superseded_sql(col):
    """SQL twin of ``not _is_superseded(col)`` (same truthiness: a missing,
    null, 0 or empty ``superseded_by`` is not superseded)."""
    return func.coalesce(_json_field(col, "$.superseded_by"), 0).in_((0, ""))


# A superseded memory keeps its text (the audit trail) but nothing reads its
# vector again, and at ~15 KB of JSON per row the vectors were most of what
# superseded rows cost. Dropped this long after the supersede.
SUPERSEDED_VECTOR_DAYS = 30


def strip_superseded_vectors(now: Optional[datetime] = None) -> dict:
    """NULL the embedding of memories superseded over SUPERSEDED_VECTOR_DAYS
    ago and of superseded curator principles (no reader looks at either).
    Blocking — the writer thread."""
    from src.database.models import CuratorPrinciple
    cut = ((now or datetime.utcnow()) - timedelta(days=SUPERSEDED_VECTOR_DAYS)).isoformat()
    M = EpisodicMemory
    with get_db_session() as db:
        mems = (db.query(M)
                .filter(M.embedding_json.isnot(None),
                        ~not_superseded_sql(M.metadata_json),
                        _json_field(M.metadata_json, "$.superseded_at") < cut)
                .update({"embedding_json": None}, synchronize_session=False))
        prins = (db.query(CuratorPrinciple)
                 .filter(CuratorPrinciple.status == "superseded",
                         CuratorPrinciple.embedding_json.isnot(None))
                 .update({"embedding_json": None}, synchronize_session=False))
        db.commit()
    return {"memories": mems, "principles": prins}


def _conflict_targets(user_id: int, new_memory_id: int, title: str) -> list:
    """[(id, content)] of the older memories a new one may conflict with.
    Blocking (a full scan of the user's memories plus the similarity math) —
    run it with ``run_read``; the session closes before any LLM call."""
    import numpy as np
    from src.database.models import EpisodicMemory as M
    from src.services.comment_memories import titles_of

    # Only compare against memories older than 1 minute. Otherwise
    # two memories written in the same chat batch would cannibalise
    # each other as "duplicates" before either had a chance to land.
    cutoff_time = datetime.utcnow() - timedelta(minutes=1)
    with get_db_session() as db:
        # Superseded memories are left out in SQL: they are kept forever for
        # the audit trail, and every new memory used to load and parse ALL of
        # them, vectors included. A title-bearing memory needs no vectors.
        cols = (M.id, M.content, M.metadata_json,
                M.embedding_json if not title else literal(None))
        old_memories = db.query(*cols).filter(
            M.user_id == user_id,
            M.id != new_memory_id,
            M.created_at < cutoff_time,
            not_superseded_sql(M.metadata_json),
        ).all()
        new_emb_raw = None
        if not title:
            new_emb_raw = db.query(M.embedding_json).filter(M.id == new_memory_id).scalar()

    if title:
        # Title-bearing memory: a conflict is another memory about the SAME
        # title (a changed opinion on that one title).
        out = []
        for mid, content, meta, _emb in old_memories:
            if _is_superseded(meta):
                continue
            try:
                if title in titles_of(json.loads(meta) or {}):
                    out.append((mid, content))
            except (json.JSONDecodeError, TypeError, AttributeError):
                pass
        return out

    # Title-less GENERAL preference. The old code matched by title, so
    # "" == "" made EVERY general preference a "conflict" of every other:
    # one new statement (e.g. valuing a documentary) ran a NUANCE check
    # against dozens of unrelated memories (a hobby, franchise-keep,
    # family-keep…) and mass-decayed them — eroding the very pillars.
    # Compare only near-DUPLICATE memories by embedding similarity, so a
    # restatement reinforces its twin and unrelated preferences are never
    # touched. One NumPy matrix product instead of a pure-Python cosine per
    # memory; a vector of another dimension (an older embedding model) never
    # matches, as before.
    try:
        new_emb = json.loads(new_emb_raw) if new_emb_raw else None
    except (ValueError, TypeError):
        new_emb = None
    if not new_emb:
        return []
    ids, contents, vecs = [], [], []
    for mid, content, meta, emb in old_memories:
        if not emb or _is_superseded(meta):
            continue
        try:
            v = json.loads(emb)
        except (ValueError, TypeError):
            continue
        if isinstance(v, list) and len(v) == len(new_emb):
            ids.append(mid)
            contents.append(content)
            vecs.append(v)
    if not vecs:
        return []
    try:
        m = np.asarray(vecs, dtype=float)
        q = np.asarray(new_emb, dtype=float)
    except (TypeError, ValueError):
        return []
    qn = np.linalg.norm(q)
    norms = np.linalg.norm(m, axis=1)
    if not qn:
        return []
    with np.errstate(divide="ignore", invalid="ignore"):
        sims = (m @ q) / (norms * qn)
    dup = embed_models.threshold("memory_dup")      # 0.80 on nomic
    return [(ids[i], contents[i]) for i in np.flatnonzero(np.nan_to_num(sims) >= dup)]


def _apply_conflict_verdict(user_id: int, new_memory_id: int, old_id: int, status: str,
                            title: str = "") -> bool:
    """Write one verdict in its own short transaction (run it with
    ``run_write``). True when the new memory was consolidated into the old
    one — the caller stops there."""
    from src.database.connection import write_session
    from src.database.models import EpisodicMemory as M
    with write_session() as db:
        old_mem = db.query(M).filter(M.id == old_id, M.user_id == user_id).first()
        if old_mem is None:
            return False   # gone since the scan (another verdict, a delete)
        if status == "CONTRADICTION":
            new_mem = db.query(M).filter(M.id == new_memory_id, M.user_id == user_id).first()
            if new_mem is not None and \
                    (new_mem.importance or 0) + _SUPERSEDE_MARGIN < (old_mem.importance or 0):
                # A weaker statement never erases a stronger standing one
                # (it used to DELETE it): weigh it as a nuance shift instead.
                was = old_mem.importance or 0.5
                old_mem.importance = max(0.3, was - 0.1)
                logger.info("⚖️ [MEMORY RESOLUTION] Contradiction from a weaker memory "
                            "(%.2f vs %.2f) — easing old memory ID %d to %.2f, not superseding.",
                            new_mem.importance or 0, was, old_mem.id, old_mem.importance)
                return False
            from src.services.comment_memories import drop_title
            if drop_title(old_mem, title):
                logger.info("🧹 [MEMORY RESOLUTION] Contradiction about one title of a comment: it "
                            "leaves memory ID %d, the comment stands.", old_mem.id)
                return False
            try:
                meta = json.loads(old_mem.metadata_json or "{}") or {}
            except (ValueError, TypeError):
                meta = {}
            meta["superseded_by"] = new_memory_id
            meta["superseded_at"] = datetime.utcnow().isoformat()
            old_mem.metadata_json = json.dumps(meta)
            old_mem.importance = _SUPERSEDED_IMPORTANCE
            from src.database.models import KeepAspect
            db.query(KeepAspect).filter(
                KeepAspect.source_kind == "memory", KeepAspect.source_id == old_mem.id,
                KeepAspect.status == "active").update(
                {KeepAspect.status: "superseded", KeepAspect.invalid_at: datetime.utcnow()},
                synchronize_session=False)
            logger.info(f"🧹 [MEMORY RESOLUTION] Contradiction found — old memory ID {old_mem.id} "
                        f"superseded by {new_memory_id} (kept, no longer retrieved).")
            return False
        if status == "REAFFIRMATION":
            # The user is RESTATING a standing preference — reinforce
            # it, don't decay it. The old code had no such branch, so
            # restatements fell through to NUANCE and lost 0.4 each
            # time: the principles the user repeated MOST (their
            # "pillars") decayed to the 0.1 floor and vanished from
            # retrieval. Reinforce the old memory and drop the fresh
            # duplicate so the signal consolidates instead of
            # fragmenting into ever-weaker near-copies.
            old_mem.importance = min(1.0, (old_mem.importance or 0.5) + 0.2)
            old_mem.last_accessed = datetime.utcnow()
            old_mem.access_count = (old_mem.access_count or 0) + 1
            logger.info(f"💪 [MEMORY RESOLUTION] Reaffirmation — boosting old memory ID {old_mem.id} to importance {old_mem.importance:.2f}.")
            new_mem = db.query(M).filter(M.id == new_memory_id).first()
            from src.services.comment_memories import drop_title
            if new_mem and not drop_title(new_mem, title):   # a comment on more titles stays
                db.delete(new_mem)
            return True   # consolidated into the reinforced old memory
        if status == "NUANCE":
            # A genuine partial shift slightly ages the old memory, but
            # never below a still-retrievable floor. The old -0.4 to a
            # 0.1 floor was a sledgehammer that made memories invisible
            # (retrieval drops anything scoring < 0.1, and importance is
            # a direct multiplier).
            old_mem.importance = max(0.3, (old_mem.importance or 0.5) - 0.1)
            logger.info(f"⚖️ [MEMORY RESOLUTION] Nuance shift — easing old memory ID {old_mem.id} to importance {old_mem.importance:.2f}.")
        return False


async def resolve_memory_conflicts(user_id: int, new_memory_id: int, new_content: str, metadata: dict):
    """
    Checks if a newly added memory conflicts with older memories and resolves it.

    The scan and the similarity math run on a worker thread, no session is
    open across the up-to-20 s LLM call per candidate, and each verdict is
    written in its own short transaction on the DB writer thread.
    """
    from src.database.runner import run_read, run_write
    title = metadata.get("title", "")

    target_memories = await run_read(_conflict_targets, user_id, new_memory_id, title)
    if not target_memories:
        return

    # A title-less memory used to be framed as "regarding the title ''".
    subject = f"the title '{title}'" if title else "the user's general preferences"
    crash_logged = False
    for old_id, old_content in target_memories:
        prompt = f"""[MODE: MEMORY CONFLICT RESOLUTION]
Analyze how the NEW memory relates to the OLD memory regarding {subject}.

OLD MEMORY: "{old_content}"
NEW MEMORY: "{new_content}"

Evaluate the relationship:
- "CONTRADICTION": They are exact opposites (e.g., hating vs. loving). One must be false.
- "REAFFIRMATION": The NEW repeats, restates, or strengthens the SAME point or sentiment as the OLD — the user is reinforcing a standing preference, not changing it.
- "NUANCE": A DIFFERENT but compatible aspect, or a genuine partial shift in opinion that doesn't completely invalidate the old one.
- "UNRELATED": They talk about completely different things — OR either memory is situational or momentary (tonight, right now, this week, "in the mood for"). A passing mood never contradicts a standing taste.

Output ONLY a JSON block:
{{"status": "CONTRADICTION" | "REAFFIRMATION" | "NUANCE" | "UNRELATED", "reason": "brief explanation"}}"""

        try:
            async with ollama_client(timeout=20) as client:
                r = await client.post(
                    f"{ollama_for("enrich")}/api/chat",
                    json={
                        "model": settings.SUMMARIZER_MODEL,
                        "messages": [{"role": "user", "content": prompt}],
                        "stream": False,
                        "keep_alive": SUMMARIZER_KEEP_ALIVE,
                        "format": _CONFLICT_SCHEMA,
                        **ollama_options(temperature=0.1, num_predict=500),
                    },
                )

            if r.status_code != 200:
                continue
            text = r.json().get("message", {}).get("content", "").strip()
            status = parse_llm_json(text).get("status")
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, AttributeError) as e:
            # LLM down / unparseable verdict: expected, best-effort.
            logger.debug(f"Memory conflict resolution failed: {e}")
            continue
        except Exception as e:
            # Anything else is a bug that would hit every candidate: warn once.
            if not crash_logged:
                crash_logged = True
                logger.warning("Memory conflict resolution crashed (memory %s): %s",
                               new_memory_id, e, exc_info=True)
            continue
        if status not in ("CONTRADICTION", "REAFFIRMATION", "NUANCE"):
            continue
        # Separate from the LLM try: a bug in the ORM writer used to be logged
        # at DEBUG as an LLM hiccup, so contradicted memories silently stayed
        # live and reaffirmations never merged.
        try:
            if await run_write(_apply_conflict_verdict, user_id,
                               new_memory_id, old_id, status, title):
                return
        except Exception as e:
            logger.warning("Memory conflict verdict %s could not be applied "
                           "(memory %s vs %s): %s", status, new_memory_id,
                           old_id, e, exc_info=True)

# ── RETRIEVE MEMORIES ─────────────────────────────────────────────────────────

# ── MEMORY CATEGORY CLASSIFICATION ────────────────────────────────────────────
# Most memories were once stored with media_category=NULL, and the retrieval
# filter passes NULL into EVERY domain — a film-only preference
# surfaced in the MUSIC taste profile. Classify deterministically: explicit
# medium words first, then a library-title match; None only when genuinely
# ambiguous (an untagged memory reaches all profiles, so tag conservatively).

_CAT_PATTERNS = [
    ("anime", re.compile(r"\b(anime|manga|seiy[uū]u|isekai)\b", re.I)),
    ("music", re.compile(r"\b(album|track|song|band|musician|artist|"
                         r"discograph\w*|concert|playlist|listening)\b", re.I)),
    ("movie", re.compile(r"\b(movie|film)s?\b", re.I)),
    ("show", re.compile(r"\b(series|season|episode|sitcom|tv show|show)\b", re.I)),
]

# quoted title, tolerant of apostrophes inside ('Film ZB's Rule' must not stop
# at the possessive) — the lookahead requires a boundary AFTER the close quote
_QUOTED_TITLE = re.compile(r"[\"']([^\"']{3,80}(?:'[^\"']{1,40})*?)[\"'](?=[\s.,;:!?)]|$)")

_CATEGORY_VALUES = {"anime", "movie", "show", "music"}


def _title_category(title: str) -> Optional[str]:
    """Authoritative category for an exact title: deletion_proposals first
    (survives deletion — the title is usually GONE from the library by the
    time the memory is classified), then the live library index."""
    t = (title or "").strip()
    if len(t) < 3:
        return None
    try:
        with get_db_session() as db:
            row = db.execute(
                __import__("sqlalchemy").text(
                    "SELECT category FROM deletion_proposals WHERE title = :t "
                    "ORDER BY id DESC LIMIT 1"), {"t": t}).fetchone()
        if row and row[0] in _CATEGORY_VALUES:
            return row[0]
    except Exception as e:
        logger.warning("[memory] proposal lookup failed for %r: %s", t, e)
    try:
        from src.routers.chat import _library_title_index, _norm_for_match
        want = _norm_for_match(t)
        cats = {cat for n, _title, cat in _library_title_index() if n == want}
        if len(cats) == 1:
            return cats.pop()
    except Exception as e:
        logger.warning("[memory] library lookup failed for %r: %s", t, e)
    return None


def classify_memory_category(content: str, title: str = None) -> Optional[str]:
    """Deterministic media_category for a memory, or None when ambiguous
    (an untagged memory reaches EVERY profile, so tag conservatively).

    Order matters: named titles are authoritative — medium keywords must
    only see the content WITH titles masked out, otherwise "Anime C: The Song"
    (an anime) classifies as music. Anime beats show ("the anime series");
    any other keyword mix is ambiguous."""
    quoted = _QUOTED_TITLE.findall(content or "")
    for t in ([title] if title else []) + quoted:
        cat = _title_category(t)
        if cat:
            return cat
    masked = _QUOTED_TITLE.sub(" ", content or "")
    hits = {cat for cat, rx in _CAT_PATTERNS if rx.search(masked)}
    if hits == {"anime"} or hits == {"anime", "show"}:
        return "anime"
    if len(hits) == 1:
        return hits.pop()
    if hits:
        return None
    try:
        from src.routers.chat import _match_library_title
        m = _match_library_title(content or "")
        if m:
            return m[1]
    except Exception as e:
        logger.warning("[memory] library classify failed: %s", e)
    return None


async def retrieve_memories(
    user_id: int,
    query: str,
    top_k: int = 6,
    media_category: str = None,
    recency_boost_days: int = 7,
) -> list:
    """
    Retrieve top-k relevant memories for a query.
    Scoring: semantic_similarity * importance * recency_boost
    """
    query_embedding = await _embed(query, kind="query")
    neutral_sem = await embed_models.athreshold("memory_neutral")

    # Read, rank and stamp the access counters in one write call: the
    # stamp is decided on the rows just read.
    def _rank_and_touch() -> list:
        with get_db_session() as db:
            q = db.query(EpisodicMemory).filter(EpisodicMemory.user_id == user_id)
            if media_category:
                q = q.filter(
                    (EpisodicMemory.media_category == media_category) |
                    (EpisodicMemory.media_category.is_(None))
                )
            memories = q.all()

            if not memories:
                return []

            now = datetime.utcnow()
            scored = []

            for mem in memories:
                if _is_superseded(mem.metadata_json):
                    continue   # contradicted by a newer memory — kept, not served
                # Semantic score
                if query_embedding and mem.embedding_json:
                    try:
                        mem_emb = json.loads(mem.embedding_json)
                        sem_score = _cosine_similarity(query_embedding, mem_emb)
                    except (ValueError, TypeError):
                        sem_score = 0.0
                    if sem_score is None:
                        sem_score = neutral_sem   # other model's vector → as if none
                else:
                    sem_score = neutral_sem  # no embedding → neutral

                # Recency boost: memories from last N days get a boost
                age_days = (now - mem.created_at).days if mem.created_at else 999
                recency = max(0.0, 1.0 - (age_days / max(recency_boost_days, 1)))
                recency_factor = 1.0 + (0.3 * recency)

                # Access boost, scaled by THIS query's semantic match: it was a
                # flat +0.02 per past retrieval (up to +0.2), so a memory that had
                # been retrieved often enough ranked on habit alone — and decayed
                # memories (importance 0.1) ranked almost purely on it.
                access_boost = min(0.2, (mem.access_count or 0) * 0.02) * max(0.0, sem_score)

                score = sem_score * (mem.importance or 0.0) * recency_factor + access_boost

                scored.append((score, mem))

            scored.sort(key=lambda x: x[0], reverse=True)
            # Minimum relevance BEFORE counting access: every top-k memory used to
            # be counted as "accessed" even when the threshold then hid it, so
            # irrelevant memories accrued the boost that later surfaced them.
            top = [(s, m) for s, m in scored[:top_k] if s > 0.1]

            returned = {m.id for _, m in top}
            for mem in memories:
                if mem.id in returned:
                    mem.last_accessed = now
                    mem.access_count = (mem.access_count or 0) + 1
            db.commit()

            return [
                {
                    "id": m.id,
                    "type": m.memory_type,
                    "content": m.content,
                    "metadata": json.loads(m.metadata_json or "{}"),
                    "media_category": m.media_category,
                    "importance": m.importance,
                    "age_days": (now - m.created_at).days if m.created_at else 0,
                    "score": round(score, 3),
                }
                for score, m in top
            ]

    return await run_write(_rank_and_touch)


# ── PER-ITEM "KEEP / VALUE" CONSIDERATIONS ────────────────────────────────────

# The lowest cosine an embedding-only match may have, whatever the cluster
# looks like. Measured over a few hundred deletion candidates x every memory
# (nomic, query vs document side): mean 0.205, p99 0.335. Real matches sat at
# 0.35-0.48 (a title <-> a memory about the same franchise); the false ones the relative
# test let through sat at 0.27-0.30 (that same memory on an unrelated title). The
# lexical path keeps its own, lower bar: a shared concept the embedding misses.
# That is nomic's floor; another embedding model brings its own
# (embed_models, "consideration_floor").
CONSIDERATION_EMBED_FLOOR = embed_models.NOMIC_THRESHOLDS["consideration_floor"]

# A memory leans "keep / value" if it carries one of these and none of the
# negatives. Kept deliberately broad so it generalises to ANY feedback the user
# gives (not just the franchise/partner/cultural pillars), which is the whole
# point — the curator should learn from all of it.
_CONSIDERATION_POSITIVE = (
    "keep", "retain", "value", "valu", "enjoy", "love", "favorite", "favourite",
    "franchise", "collection", "saga", "partner", "together", "representation",
    "lgbtq", "queer", "nostalg", "rewatch", "comfort", "protect", "cherish",
    "classic", "masterpiece", "historical", "completion", "complete the",
)
_CONSIDERATION_NEGATIVE = (
    "agreed to delete", "decided to delete", "deleted via", "wants to delete",
    "sounds bad", "hate", "dislike", "boring", "not interested", "superficial",
)

# Generic words that carry no matching signal — stripped before the lexical
# distinctive-token overlap test (which catches explicit shared concepts like
# "LGBTQ"/"franchise"/"partner" that the anisotropic embedding misses).
_CONSIDERATION_STOP = {
    "the", "and", "for", "with", "user", "users", "their", "they", "them", "that",
    "this", "its", "are", "was", "movie", "movies", "film", "films", "show", "shows",
    "anime", "title", "titles", "series", "season", "episode", "prefers", "prefer",
    "values", "value", "valued", "valuing", "wants", "want", "keep", "keeps", "likes",
    "like", "liked", "enjoy", "enjoys", "enjoyed", "watch", "watches", "early",
    "portions", "featured", "original", "considers", "comprehensive", "part", "still",
}
# Function words. The list above alone was not enough, so "but",
# "from", "found", "new", "despite", "world" counted as a shared concept: a
# keep-memory with a "but" in it soft-kept every title whose synopsis said
# "but" (a sizeable share of pending proposals).
_FUNCTION_WORDS = {
    "about", "above", "across", "after", "again", "against", "all", "almost", "along",
    "already", "also", "although", "always", "among", "another", "any", "anyone",
    "anything", "around", "away", "back", "became", "because", "become", "becomes",
    "been", "before", "behind", "being", "below", "beside", "best", "better", "between",
    "beyond", "both", "but", "can", "cannot", "could", "despite", "did", "does", "doing",
    "done", "down", "during", "each", "either", "else", "even", "ever", "every", "few",
    "find", "finds", "first", "found", "from", "get", "gets", "getting", "give", "given",
    "goes", "going", "got", "had", "has", "have", "having", "her", "here", "hers",
    "herself", "him", "himself", "his", "how", "however", "into", "just", "last",
    "later", "least", "less", "let", "made", "make", "makes", "many", "may", "might",
    "more", "most", "much", "must", "near", "need", "needs", "never", "new", "next",
    "nor", "not", "nothing", "now", "off", "often", "once", "one", "only", "onto",
    "other", "others", "our", "out", "over", "own", "per", "rather", "really", "same",
    "see", "seems", "several", "she", "should", "since", "some", "something", "soon",
    "such", "take", "takes", "than", "then", "there", "these", "thing", "things",
    "those", "though", "three", "through", "throughout", "thus", "too", "toward",
    "towards", "two", "under", "until", "upon", "use", "used", "uses", "very", "was",
    "way", "well", "were", "what", "when", "where", "whether", "which", "while", "who",
    "whom", "whose", "why", "will", "with", "within", "without", "would", "yet", "you",
    "your", "world", "life", "time", "years", "year", "day", "days", "man", "woman",
    "people", "story", "high", "old", "young", "long", "great", "good", "little",
    "big", "small", "come", "comes", "came", "put", "set", "says", "said",
    "tell", "tells", "told", "went", "knows", "know", "look", "looks",
    "turn", "turns", "work", "works", "kept", "keeping", "based", "enough",
    # every anime is Japanese: no concept there
    "japanese", "japan",
    # German, for the odd German synopsis or memory
    "der", "die", "das", "und", "ist", "nicht", "mit", "auf", "für", "ein", "eine",
    "einer", "eines", "den", "dem", "des", "von", "sich", "als", "auch", "aber",
    "wie", "wird", "noch", "nach", "bei", "aus", "sein", "seine", "ihre", "sie",
}
_CONSIDERATION_STOP |= _FUNCTION_WORDS

# A shared word must be rare among a user's memories to say anything:
# one that appears in more than this share of them is common vocabulary of
# how memories are written, not a concept. Judged only with enough memories
# to count (a fresh install has a handful).
_COMMON_TOKEN_SHARE = 0.03
_COMMON_TOKEN_MIN_ROWS = 30

# Hub memories. The standout test compares one title against all
# memories, never one memory against all titles, so a memory whose text sits
# near EVERY title of a category stood out for every title: a
# couple of keep-memories could match a third of all anime each. A
# memory now also has to be close to THIS title compared with how close it
# is to titles in general - its own mean and spread over a reference of the
# category's titles (the deletion scan's candidate slice, kept per user and
# category). Measured on a backup: no memory matched more than 1-2 %
# of titles at z >= 2.5, and what stayed was mostly the franchise, the
# sequel, the spin-off a memory names.
CONSIDERATION_COLUMN_Z = 2.5
# A shared-word hit needs less: the word is the evidence, the topics only
# have to be closer than usual for this memory.
CONSIDERATION_COLUMN_Z_LEXICAL = 1.0
_COLUMN_MIN_TITLES = 30
_column_cache: dict = {}


def _word_prefix_re(terms) -> "re.Pattern":
    """Terms matched at the START of a word: stems keep their suffixes
    ("valu" → valued, "nostalg" → nostalgic) but no longer match INSIDE a
    word — plain substring tests vetoed "whatever" as a "hate" memory and
    read "glove" as "love"."""
    return re.compile(r"\b(?:" + "|".join(re.escape(t) for t in terms) + r")", re.I)


_CONSIDERATION_POSITIVE_RE = _word_prefix_re(_CONSIDERATION_POSITIVE)
_CONSIDERATION_NEGATIVE_RE = _word_prefix_re(_CONSIDERATION_NEGATIVE)

# Genre vocabulary. The item profile carries its genres, so a single shared
# genre word ("comedy", "war", "horror") let one title's memory soft-protect
# every title of that genre (up to the 45-point cap). The lexical path now
# needs two shared tokens, or one that is not a genre word.
_GENRE_TOKENS = {
    "action", "adventure", "animation", "animated", "biography", "comedy",
    "comedies", "crime", "documentary", "documentaries", "drama", "dramas",
    "family", "fantasy", "fiction", "history", "horror", "kids", "music",
    "musical", "mystery", "news", "reality", "romance", "romantic", "sci",
    "science", "scifi", "sport", "sports", "superhero", "supernatural",
    "suspense", "talk", "thriller", "thrillers", "war", "western", "sitcom",
    "sitcoms", "soap", "mecha", "shounen", "shonen", "seinen", "shoujo",
    "shojo", "josei", "isekai", "ecchi", "slice", "life", "psychological",
    "rock", "pop", "jazz", "metal", "hip", "hop", "rap", "electronic", "folk",
    "punk", "indie", "blues", "country", "soul", "ambient", "techno",
    "house", "classical", "soundtrack",
}


def _consideration_tokens(text: str) -> set:
    import re
    return {
        w for w in re.findall(r"[a-z0-9]+", (text or "").lower())
        if len(w) > 2 and w not in _CONSIDERATION_STOP
    }


async def retrieve_considerations(
    user_id: int,
    item_profile: str,
    media_category: str = None,
    top_k: int = 3,
) -> list:
    """Per-item retrieval of the user's standing 'keep / value' preferences that
    plausibly apply to THIS candidate.

    This is the bridge that lets feedback the user gave about ONE title generalise
    to new, never-discussed items: the candidate's profile (title + genres +
    overview) is embedded and matched against the user's memories, then filtered
    to the keep/value-leaning ones (a kept franchise, a partner favourite,
    cultural value) and away from "agreed to delete X". Returns up to ``top_k``
    {content, importance, score, strength} dicts, strongest first. ``strength``
    (≈[0,1]) folds in semantic match × importance × recency and drives a SOFT
    del_score reduction at the call site — it never hard-protects.

    Uses a RELATIVE standout test, not an absolute cosine threshold: the
    embedding similarities here are anisotropic (everything clusters around the
    same value), so a memory counts only when it matches THIS item clearly above
    the baseline of all the user's memories. That keeps the franchise memory for
    a franchise item while rejecting an unrelated high-importance memory that
    merely shares the cluster — importance must not masquerade as relevance.
    The relative test alone still let noise through when nothing matched, so
    an embedding-only match must also clear CONSIDERATION_EMBED_FLOOR.
    """
    if not item_profile or not item_profile.strip():
        return []
    item_emb = await _embed(item_profile, kind="query")
    if not item_emb:
        return []
    loaded = await run_read(_load_consideration_rows, user_id, media_category)
    loaded["columns"] = await _column_stats(user_id, media_category, loaded)
    # Scored in a worker: a library-sized memory set is a few ms of NumPy.
    return await asyncio.to_thread(_score_considerations, item_emb, item_profile,
                                   loaded, top_k)


async def ask_about_saying(system: str, user: str, schema: dict) -> dict:
    """The model call of services/saying_fit: the curator, behind any chat turn."""
    from src.services.curator_principles import _curator_json
    return await _curator_json(system, scrub_untrusted(user), schema, num_predict=20)


def _column_key(user_id: int, media_category: Optional[str]) -> str:
    return f"consideration_columns:{user_id}:{media_category or '-'}"


def _columns_from(embs: list, loaded: dict) -> Optional[dict]:
    """Each keep-memory's mean and spread of cosines over the given title
    embeddings: {"model", "n", "stats": {memory id: [mean, sd]}}; None with
    fewer than _COLUMN_MIN_TITLES titles (too few to call anything usual)."""
    import numpy as np
    vecs = [e for e in embs if e]
    if len(vecs) < _COLUMN_MIN_TITLES or not loaded["keep"]:
        return None
    dim = len(vecs[0])
    if dim not in loaded["mats"]:
        return None
    pos, m, norms = loaded["mats"][dim]
    q = np.asarray([v for v in vecs if len(v) == dim], dtype=np.float64)
    q /= np.maximum(np.linalg.norm(q, axis=1), 1e-12)[:, None]
    with np.errstate(divide="ignore", invalid="ignore"):
        s = (q @ m.T) / np.where(norms == 0, 1.0, norms)
    rows = loaded["rows"]
    stats = {}
    for j, p in enumerate(pos):
        if p in loaded["keep"]:
            col = s[:, j]
            stats[str(rows[p][0])] = [round(float(col.mean()), 4), round(float(col.std()), 4)]
    from src.services.embed_service import get_profile
    return {"model": get_profile().get("model"), "n": int(q.shape[0]), "stats": stats}


async def _column_stats(user_id: int, media_category: Optional[str], loaded: dict) -> dict:
    """The stored per-memory spread for this user and category (written by
    the last deletion scan), {memory id: (mean, sd)}; {} when there is none
    yet or it was made with another embedding model - then the hub test is
    off and the title-vs-memories test decides alone, as before."""
    import time
    key = _column_key(user_id, media_category)
    hit = _column_cache.get(key)
    if hit is None or time.monotonic() - hit[0] > 600:
        from src.services.app_state import get_state
        try:
            raw = await run_read(get_state, key)
            data = json.loads(raw) if raw else None
        except (ValueError, TypeError):
            data = None
        hit = (time.monotonic(), data)
        _column_cache[key] = hit
    data = hit[1]
    if not isinstance(data, dict):
        return {}
    from src.services.embed_service import get_profile
    if data.get("model") != (await asyncio.to_thread(get_profile)).get("model"):
        return {}
    out = {}
    for k, v in (data.get("stats") or {}).items():
        try:
            out[int(k)] = (float(v[0]), float(v[1]))
        except (ValueError, TypeError, IndexError):
            continue
    return out


async def _store_column_stats(user_id: int, media_category: Optional[str], data: dict) -> None:
    import time
    from src.services.app_state import set_state
    key = _column_key(user_id, media_category)
    try:
        await run_write(set_state, key, json.dumps(data))
    except Exception as e:  # noqa: BLE001 - the run uses its own stats either way
        logger.warning("[considerations] hub stats not stored: %s", e)
    _column_cache[key] = (time.monotonic(), data)


async def retrieve_considerations_many(
    user_id: int,
    item_profiles: list,
    media_category: str = None,
    top_k: int = 3,
    reference: bool = True,
) -> list:
    """retrieve_considerations for many candidates at once: one list per
    profile, in order, scored exactly as the single call scores them.

    ``reference=False``: the batch is not the category's title reference (a
    recommendation pitch, not the deletion scan), so the stored column stats
    and the principles' reference stay as they are.

    The deletion scan used to call the single version once per candidate
    (60 at JUDGE_CAP): 60 serial /api/embed round-trips and 60 full reads +
    json.loads of every memory embedding. Here the titles' vectors come from
    the store (services/title_vectors), the memories are read and decoded
    ONCE into a matrix, and each candidate costs one matrix-vector product."""
    profiles = [p if (p and p.strip()) else "" for p in item_profiles]
    want = [i for i, p in enumerate(profiles) if p]
    out: list = [[] for _ in profiles]
    if not want:
        return out
    embs = await _embed_queries([profiles[i] for i in want])
    if not any(embs):
        return out
    loaded = await run_read(_load_consideration_rows, user_id, media_category)
    if not reference:
        loaded["columns"] = await _column_stats(user_id, media_category, loaded)
        scored = await asyncio.to_thread(_score_considerations_many, embs,
                                         [profiles[i] for i in want], loaded, top_k)
        for i, cons in zip(want, scored):
            out[i] = cons
        return out
    # This batch IS a reference of the category's titles: each keep-memory's
    # spread over it is what the hub test compares against, here and in the
    # single calls until the next scan (_column_stats).
    cols = await asyncio.to_thread(_columns_from, embs, loaded)
    if cols is not None:
        await _store_column_stats(user_id, media_category, cols)
        loaded["columns"] = {int(k): (v[0], v[1]) for k, v in cols["stats"].items()}
    else:
        loaded["columns"] = await _column_stats(user_id, media_category, loaded)
    # The learned principles rank against the same reference.
    try:
        from src.services.curator_principles import note_title_reference
        await note_title_reference(user_id, media_category, embs)
    except Exception as e:  # noqa: BLE001 - the ranking falls back to the raw cosine
        logger.warning("[considerations] principle reference not noted: %s", e)
    scored = await asyncio.to_thread(_score_considerations_many, embs,
                                     [profiles[i] for i in want], loaded, top_k)
    for i, cons in zip(want, scored):
        out[i] = cons
    return out


async def _embed_queries(texts: list) -> list:
    """Query-side embeddings for many titles, stored ones reused; None where
    the service fails (the same "no lookup" the single _embed reports)."""
    from src.services.title_vectors import title_vectors
    try:
        vecs = await title_vectors(texts)
        return vecs if len(vecs) == len(texts) else [None] * len(texts)
    except Exception as e:
        logger.warning("Memory query embedding failed: %s", e)
        return [None] * len(texts)


def _load_consideration_rows(user_id: int, media_category: Optional[str]) -> dict:
    """The user's live memories for consideration scoring, decoded ONCE:
    ``rows`` [(id, content, importance, media_category, width)] in table
    order, ``keep`` {row position: content tokens} for the keep-leaning ones
    (the query-independent half of the test, done once), and ``mats`` {width: (row positions, float64 matrix, row norms)}
    so a query costs one matrix-vector product. Blocking — run it with
    run_read."""
    import numpy as np
    with get_db_session() as db:
        q = db.query(EpisodicMemory.id, EpisodicMemory.content,
                     EpisodicMemory.importance, EpisodicMemory.embedding_json,
                     EpisodicMemory.media_category, EpisodicMemory.metadata_json
                     ).filter(EpisodicMemory.user_id == user_id)
        if media_category:
            q = q.filter(
                (EpisodicMemory.media_category == media_category) |
                (EpisodicMemory.media_category.is_(None))
            )
        raw = q.all()
        # A memory the night job turned into a title, franchise or person
        # reason is matched as that reason (services/keep_aspects, by ids
        # and credits), not as a sentence any more: it stays in the rows (the
        # standout baseline) but is no keep-consideration.
        from src.database.models import KeepAspect
        typed = {sid for (sid,) in db.query(KeepAspect.source_id).filter(
            KeepAspect.user_id == user_id, KeepAspect.source_kind == "memory",
            KeepAspect.status == "active",
            KeepAspect.kind.in_(("title", "franchise", "person"))).distinct()}
    rows, by_width, keep = [], {}, {}
    for mid, content, importance, emb_json, mcat, md in raw:
        if not emb_json or _is_superseded(md):
            continue
        try:
            vec = np.asarray(json.loads(emb_json), dtype=np.float64)
        except (ValueError, TypeError):
            continue
        if vec.ndim != 1:
            continue
        width = int(vec.shape[0])
        if width:
            by_width.setdefault(width, []).append((len(rows), vec))
        c = content or ""
        if (mid not in typed and not _CONSIDERATION_NEGATIVE_RE.search(c)
                and _CONSIDERATION_POSITIVE_RE.search(c)):
            keep[len(rows)] = _consideration_tokens(content)
        rows.append((mid, content, importance, mcat, width))
    mats = {}
    for width, items in by_width.items():
        m = np.stack([v for _, v in items])
        mats[width] = ([pos for pos, _ in items], m, np.linalg.norm(m, axis=1))
    # Words common across the memories say how memories are written, not
    # what one is about (see _COMMON_TOKEN_SHARE).
    common: set = set()
    if len(rows) >= _COMMON_TOKEN_MIN_ROWS:
        df: dict = {}
        for r in rows:
            for w in _consideration_tokens(r[1]):
                df[w] = df.get(w, 0) + 1
        common = {w for w, n in df.items() if n / len(rows) > _COMMON_TOKEN_SHARE}
    return {"rows": rows, "keep": keep, "mats": mats, "common": common}


def _score_considerations_many(embs: list, profiles: list, loaded: dict,
                               top_k: int) -> list:
    """_score_considerations for each (embedding, profile) pair; [] where
    the embedding is missing. CPU-only — run it off the loop."""
    return [_score_considerations(e, p, loaded, top_k) if e else []
            for e, p in zip(embs, profiles)]


def _score_considerations(item_emb: list, item_profile: str, loaded: dict,
                          top_k: int) -> list:
    """The standout test of retrieve_considerations over pre-decoded rows.
    The cosines of every memory as wide as the query come from one
    matrix-vector product (the old per-memory pure-Python cosine was ~0.3 ms
    each); an empty stored vector scores 0.0 and one of another width is
    skipped, as _cosine_similarity decides."""
    import numpy as np
    q = np.asarray(item_emb, dtype=np.float64)
    dim = int(q.shape[0])
    rows = loaded["rows"]
    cos = {}
    if dim in loaded["mats"]:
        pos, m, norms = loaded["mats"][dim]
        denom = norms * np.linalg.norm(q)
        with np.errstate(divide="ignore", invalid="ignore"):
            vals = np.where(denom == 0, 0.0, (m @ q) / denom)
        cos = dict(zip(pos, vals.tolist()))
    sims = []
    for k, (mid, content, importance, mcat, width) in enumerate(rows):
        if width == 0:
            sem = 0.0
        elif k in cos:
            sem = cos[k]
        else:
            _cosine_similarity(item_emb, [0.0] * width)   # warns once per width pair
            continue
        sims.append((sem, k, mid, content, importance, mcat))
    if len(sims) < 3:
        return []

    vals = [s[0] for s in sims]
    mean = sum(vals) / len(vals)
    std = math.sqrt(sum((s - mean) ** 2 for s in vals) / len(vals))
    # An embedding match must sit clearly above the cluster to count - and
    # above the noise floor: when nothing truly matches, the least-unrelated
    # memory still stands out of a tight cluster.
    threshold = max(mean + max(0.08, std), embed_models.threshold("consideration_floor"))
    item_tokens = _consideration_tokens(item_profile)

    keep = loaded["keep"]
    common = loaded.get("common") or set()
    columns = loaded.get("columns") or {}
    out = []
    for sem, k, mid, content, importance, mcat in sims:
        if k not in keep:
            continue
        overlap = (item_tokens & keep[k]) - common
        embed_standout = sem >= threshold
        col = columns.get(mid)
        if col is not None:
            # The hub test: close to THIS title, measured against how close
            # this memory is to titles in general.
            col_z = (sem - col[0]) / max(col[1], 0.02)
            embed_standout = embed_standout and col_z >= CONSIDERATION_COLUMN_Z
            if col_z < CONSIDERATION_COLUMN_Z_LEXICAL:
                overlap = set()
        # lexical path: a shared distinctive concept (LGBTQ, a franchise name,
        # "partner") is a reliable signal the embedding misses — but require the
        # topics to be at least cluster-average close so a coincidental shared
        # word on unrelated items doesn't fire, and a lone GENRE word is not
        # distinctive (see _GENRE_TOKENS).
        lexical_hit = sem >= mean and (len(overlap) >= 2
                                       or bool(overlap - _GENRE_TOKENS))
        if not (embed_standout or lexical_hit):
            continue
        # relevance = the stronger of the two signals; importance only modulates.
        margin_z = (sem - mean) / max(std, 0.04)
        embed_rel = max(0.0, min(1.0, (margin_z - 1.0) / 2.0))
        lex_rel = min(1.0, 0.35 + 0.2 * len(overlap)) if lexical_hit else 0.0
        relevance = max(embed_rel, lex_rel)
        strength = round(relevance * (0.6 + 0.4 * (importance or 0.5)), 3)
        if strength <= 0.0:
            continue
        out.append({
            "id": mid,
            "content": content,
            "importance": importance,
            "sem": round(sem, 3),
            "overlap": sorted(overlap),
            "strength": strength,
            "media_category": mcat,
        })
    out.sort(key=lambda x: x["strength"], reverse=True)
    return out[:top_k]


def format_considerations_for_pitch(considerations: list) -> str:
    """Render per-item considerations as a block the curator must WEIGH (not
    obey). Empty string when there are none."""
    if not considerations:
        return ""
    lines = [
        "WHAT YOU'VE TOLD ME THAT MAY APPLY HERE (weigh these honestly — they are "
        "NOT a veto; if this specific item still doesn't earn its space despite "
        "them, say so, but acknowledge the tension instead of ignoring it):"
    ]
    for c in considerations:
        lines.append(f"- {c['content']}")
    return "\n".join(lines)


# ── FORMAT FOR CONTEXT ────────────────────────────────────────────────────────

def format_memories_for_context(memories: list) -> str:
    """Format retrieved memories as a context block for the LLM."""
    if not memories:
        return ""

    lines = ["[MEMORIES — retrieved from episodic store]"]
    for m in memories:
        age = f"{m['age_days']}d ago" if m['age_days'] > 0 else "today"
        prefix = {
            "explicit_statement": "📌 Stated preference",
            "feedback":           "👍/👎 Feedback",
            "taste_observation":  "🔍 Observed",
            "preference_shift":   "📈 Trend",
            "viewing_pattern":    "🕐 Pattern",
            "conversation":       "💬 Discussed",
        }.get(m["type"], "•")
        lines.append(f"  {prefix} ({age}): {m['content']}")

    return "\n".join(lines)


# ── TASTE VECTOR UPDATE FROM MEMORY ──────────────────────────────────────────────

async def update_taste_profile_from_memory(user_id: int, title: str, sentiment: str, aspects: list, reason: str, media_category: str = "show", weight: float = 1.0, source: str = "chat"):
    """
    Updates the structured JSON Taste Vector with explicit user feedback.
    Currently operates on unencrypted JSON (Phase A).
    """
    import json
    
    feedback_data = {
        "title": title,
        "sentiment": sentiment, # "positive" or "negative"
        "genre_aspects": aspects,
        "reason": reason,
        # weight > 1.0 = elevated signal (e.g. verdicts on titles Curatarr
        # itself recommended); source tags where the feedback came from.
        "weight": float(weight or 1.0),
        "source": source,
    }

    from src.services.taste_vectors import cas_update_blob

    def _merge() -> None:
        with get_db_session() as db:
            from src.database.models import EncryptedTasteVector

            try:
                # Optimistic RMW (eval 1.4): re-read + re-merge when another
                # writer (the minutes-long taste rebuild) got in between our
                # read and our write — before this, whoever committed last
                # silently clobbered the other side's changes.
                for attempt in (1, 2):
                    etv = db.query(EncryptedTasteVector).filter(
                        EncryptedTasteVector.user_id == user_id,
                        EncryptedTasteVector.media_category == media_category
                    ).first()
                    if not etv:
                        return

                    # We are in "Phase A" (unencrypted), so load the JSON directly.
                    current_vector = json.loads(etv.encrypted_blob)

                    # A legacy v1 (encrypted) blob cannot be merged into; the
                    # passphrase feature that wrote them is gone, and
                    # the next taste rebuild replaces the blob with plain JSON.
                    if current_vector.get("version") == 1:
                        logger.warning("[TASTE VECTOR] %s vector is a legacy encrypted blob — "
                                       "feedback not merged; the next taste rebuild replaces it",
                                       media_category)
                        return

                    old_rev = int(current_vector.get("rev") or 0)
                    # Merge the feedback (updates theme_aversion, disliked_titles, etc.)
                    updated_vector = merge_feedback_into_vector(current_vector, feedback_data)

                    if cas_update_blob(db, etv.id, old_rev, updated_vector):
                        db.commit()
                        break
                    db.rollback()
                    db.expire_all()
                    logger.info("[TASTE VECTOR] blob rev moved underneath us — "
                                "re-merging (attempt %d)", attempt)
                else:
                    logger.warning("⚠️ [TASTE VECTOR] feedback merge lost the CAS "
                                   "race twice — giving up this entry")
                    return

                logger.info(f"🧠 [TASTE VECTOR UPDATED] Added {sentiment} feedback for '{title}'. Aspects: {aspects}")

            except Exception as e:
                # Pass 82e: same fix as the sibling error handlers in this
                # module — include exception class so the log line is useful
                # when ``str(e)`` is empty.
                logger.error(
                    "💥 [TASTE VECTOR UPDATE ERROR]: %s: %s",
                    type(e).__name__, e or "(no message)",
                    exc_info=True,
                )

    await run_write(_merge)


# ── MEMORY DECAY / CLEANUP ────────────────────────────────────────────────────