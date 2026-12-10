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

from src.services.i18n import spec
from src.database.connection import get_db_session
from src.services import embed_models
from src.database.runner import run_read, run_write
from src.services.household import is_admin_user
from src.database.models import EpisodicMemory
from src.services.taste_vectors import merge_feedback_into_vector
from src.config import settings
from src.services.ollama_hosts import host_for, ollama_for
from src.services.pc_guard import ollama_client
from src.services.llm_utils import (
    clean_llm_text, parse_llm_json, strip_think_tags, ollama_options, object_schema,
    SUMMARIZER_KEEP_ALIVE,
)

logger = logging.getLogger(__name__)

# JSON schemas sent as Ollama's "format" on the free-JSON summariser calls: the
# runner then emits exactly this object (benched: no parse fails, the
# conflict known-answer set equal or better than prompt-only JSON).
_SENTIMENT3 = {"type": "string", "enum": ["positive", "negative", "neutral"]}
_ASPECTS = {"type": "array", "items": {"type": "string"}}
_CONFLICT_SCHEMA = object_schema(
    status={"type": "string",
            "enum": ["CONTRADICTION", "REAFFIRMATION", "NUANCE", "UNRELATED"]},
    reason={"type": "string"},
)
_DELETION_COMMENT_SCHEMA = object_schema(
    action={"type": "string", "enum": ["KEEP", "DELETE"]},
    reason={"type": "string"},
    sentiment=_SENTIMENT3,
    aspects=_ASPECTS,
)
_REC_FEEDBACK_SCHEMA = object_schema(
    sentiment=_SENTIMENT3,
    reason={"type": "string"},
    aspects=_ASPECTS,
)


# Pass 50: post-LLM guard for the protection detector. If the assistant
# response is in clear delete-stance, the title is NOT protected this
# turn — regardless of what the detector LLM concluded from the user
# message. Real-world failure mode: user writes "halt the deletion on X"
# as the opener for a stress-test argument; detector latches the bare
# imperative and emits PROTECT_MEDIA even though the curator answered
# "Delete it." in the same turn. The detector prompt does carry a
# Negotiation-Check rule but the LLM doesn't apply it reliably under
# strong imperative cues — this list is the deterministic backstop.
#
# Tokens are restrictive on purpose: only clear curator verdicts, not
# pitch-style "for deletion" mentions. False negatives (real curator
# delete-stance missed → spurious protection passes through) are the
# expected failure mode, false positives (blocking a legitimate protect
# when curator actually agreed to keep) would be the bad case.
_ASSISTANT_DELETE_STANCE_TOKENS: tuple[str, ...] = (
    "verdict: delete", "verdict:delete",
    "delete it.", "delete it,",
    "i stand by the deletion", "i stand by deleting",
    "the deletion stands", "deletion stands.",
    "free the",                # "free the 40 GB"
    "i'm sticking with delete", "i'll stick with delete",
    "it's filler", "it is filler",
)


# Pass 79: deterministic USER-side delete-intent backstop. The Pass-50
# guard catches "curator still arguing for delete" but NOT the symmetric
# failure: "user is agreeing to delete" → small LLM still classifies as
# PROTECT_MEDIA and the deletion proposal gets auto-rejected. Failure
# shape: the user writes "no, away with it already", the classifier returns
# PROTECT_MEDIA + RESOLUTION: override, the deletion proposal is
# rejected and a bogus "kept (override)" row lands in
# CuratorResolutionLog. With this veto, an explicit user delete-intent in
# the same message vetoes any PROTECT_MEDIA the LLM might emit.
#
# Tokens are intentionally directional (first-person commitments to delete,
# affirmations of the curator's pitch, strong dispose idioms). Bare "delete
# it" is NOT in the list because it appears in legitimate keep contexts
# like "don't delete it, I love it" — a false veto there would be the bad
# case. False NEGATIVES (real delete-intent slips past the list, classifier
# still mis-PROTECTs) are the acceptable failure mode — the prompt's own
# DELETE-INTENT NO_ACTION rule (below) is the first line of defense; this
# token list is the deterministic backstop for when the LLM ignores it.
_USER_DELETE_INTENT_TOKENS: tuple[str, ...] = (
    # First-person commitments
    "i'll delete", "i will delete", "ill delete",
    "i'm deleting", "im deleting",
    "i'm gonna delete", "im gonna delete", "gonna delete it",
    "i'll remove", "i will remove",
    # Affirmations of the deletion pitch
    "yeah delete", "yes delete", "yep delete", "ok delete",
    "sure delete", "fine delete", "agreed delete",
    "go ahead delete", "go ahead and delete",
    # Strong dispose idioms (rarely appear negated)
    "away with",         # "no, away with it already"
    "get rid of",
    "good riddance",
    "trash it", "kill it", "nuke it",
    # German
    "lösche", "lösch das", "lösch es", "löschen",
    "weg damit", "weg mit",
    "raus damit", "raus mit",
)

# A token right after a negation ("nicht löschen", "don't get rid of it") or
# followed by "nicht" ("lösch das nicht") is a KEEP, not a delete-intent.
# Bare "no" is left out on purpose: "no, away with it already" is the case the
# veto exists for.
_NEGATIONS = frozenset({
    "not", "don't", "dont", "never", "won't", "wont", "shouldn't", "shouldnt",
    "nicht", "nie", "niemals", "keinesfalls", "bloß", "bloss",
})
_WORD_RE = re.compile(r"[\w']+")
_CLAUSE_RE = re.compile(r"[.,;:!?\n]")


def _user_delete_intent(user_message: str) -> bool:
    """True when the user's words carry an un-negated delete-intent token."""
    text = (user_message or "").lower().replace("’", "'")
    for tok in _USER_DELETE_INTENT_TOKENS:
        start = text.find(tok)
        while start != -1:
            # same clause only: "Nicht schlecht. Weg damit." is still a delete
            before = _WORD_RE.findall(_CLAUSE_RE.split(text[:start])[-1])[-3:]
            after = _WORD_RE.findall(_CLAUSE_RE.split(text[start + len(tok):])[0])[:2]
            if not (_NEGATIONS.intersection(before) or "nicht" in after or "not" in after):
                return True
            start = text.find(tok, start + 1)
    return False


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
                if (json.loads(meta) or {}).get("title") == title:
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


def _apply_conflict_verdict(user_id: int, new_memory_id: int, old_id: int, status: str) -> bool:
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
            try:
                meta = json.loads(old_mem.metadata_json or "{}") or {}
            except (ValueError, TypeError):
                meta = {}
            meta["superseded_by"] = new_memory_id
            meta["superseded_at"] = datetime.utcnow().isoformat()
            old_mem.metadata_json = json.dumps(meta)
            old_mem.importance = _SUPERSEDED_IMPORTANCE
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
            if new_mem:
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
                               new_memory_id, old_id, status):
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
) -> list:
    """retrieve_considerations for many candidates at once: one list per
    profile, in order, scored exactly as the single call scores them.

    The deletion scan used to call the single version once per candidate
    (60 at JUDGE_CAP): 60 serial /api/embed round-trips and 60 full reads +
    json.loads of every memory embedding. Here the queries go out in
    _BATCH-sized /api/embed calls, the memories are read and decoded ONCE
    into a matrix, and each candidate costs one matrix-vector product."""
    profiles = [p if (p and p.strip()) else "" for p in item_profiles]
    want = [i for i, p in enumerate(profiles) if p]
    out: list = [[] for _ in profiles]
    if not want:
        return out
    embs = await _embed_queries([profiles[i] for i in want])
    if not any(embs):
        return out
    loaded = await run_read(_load_consideration_rows, user_id, media_category)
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
    """Query-side embeddings for many texts; [None]*n when the service fails
    (the same "no lookup" the single _embed reports as None)."""
    from src.services.embed_service import embed_queries, get_profile
    try:
        # the profile read can hit the DB on a cold cache: off the loop
        vecs = await embed_queries(texts, await asyncio.to_thread(get_profile))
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


# ── AUTO-EXTRACT FROM CHAT ────────────────────────────────────────────────────

async def _run_memory_extraction(
    user_id: int,
    prompt: str,
    media_category: str = None,
    quiet_s: float = 0.0,
) -> None:
    """Shared core of memory extraction: send a prepared extraction prompt to
    the summarizer, parse the JSON, write the resulting memories and run
    conflict resolution on each.

    Pass 61: prompt-agnostic. The caller builds the prompt (thread-level
    extraction builds it from the whole user-message sequence) and hands it
    here. The summarizer never sees the assistant's replies — Pass 42 (A5):
    the assistant sometimes hallucinates facts and we don't want those in
    long-term memory.
    """
    # Pass 14.13: yield to any active curator BEFORE we hammer the summarizer
    # endpoint. Without this, a chat turn that's still streaming would force
    # the summarizer load into a contested-VRAM situation, and the resulting
    # Ollama call would frequently httpx.ReadTimeout (~30s).
    #
    # make_room_for_summarizer: the debounced / catch-up runs (quiet_s > 0)
    # also wait until the user has gone quiet, and the idle curator is
    # evicted before the 8B loads — on a 24 GB card the load would otherwise
    # unload it under the user's next message. The synchronous flushes (New
    # chat, clear history, shutdown) pass 0: a request is waiting on them.
    try:
        from src.services.llm_priority import make_room_for_summarizer
        await make_room_for_summarizer(quiet_s)
    except Exception as e:
        # wait_for_curator already proceeds after its own timeout; a raise
        # here is a bug, so say so and carry on the same way.
        logger.warning("[memory] curator priority wait failed: %s", e)

    try:
        # Timeout raised from 30s → 90s (Pass 14.13). With the curator
        # potentially eviction-cycling and the summarizer cold-loading
        # 14GB, 30s clipped legitimate slow runs as ReadTimeout.
        async with ollama_client(timeout=90) as client:
            r = await client.post(
                f"{ollama_for("enrich")}/api/chat",
                json={
                    "model": settings.SUMMARIZER_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": False,
                    "format": "json", # <--- HIER: Zwingt Ollama zu 100% validem JSON!
                    "keep_alive": SUMMARIZER_KEEP_ALIVE,
                    **ollama_options(temperature=0.1, num_predict=1000), # Mehr Tokens geben
                },
            )
        if r.status_code != 200:
            logger.warning(f"⚠️ [MEMORY EXTRACTION] API returned status code {r.status_code}")
            return False

        raw_text = r.json().get("message", {}).get("content", "").strip()
        logger.debug(f"🤖 [MEMORY EXTRACTION] LLM Raw Output: {raw_text}")
        
        # With format="json" clean_llm_text is usually unnecessary, but harmless as a fallback.
        text = clean_llm_text(raw_text) 

        # Pass 36: handle empty / null output gracefully. With format="json"
        # set, Ollama sometimes returns "" or "null" when the small
        # summarizer model concludes "no memory worth extracting" instead
        # of emitting the literal "[]" the prompt asks for. That's the
        # SUCCESS path for arguments / chat actions / corrections (rules
        # 2, 5, 6) — but the old code logged it as a JSON parse error,
        # filling the log with red noise during normal operation.
        stripped = (text or "").strip()
        if stripped in ("", "null", "[]"):
            logger.debug("[memory extraction] no memory to extract (output=%r) — treating as []", stripped)
            return True    # the model answered; its answer was "nothing"
        try:
            facts = json.loads(text)
        except json.JSONDecodeError as je:
            logger.warning(
                "[memory extraction] JSON parse failed (likely model went off-rails): %s. Raw: %r",
                je, text[:200],
            )
            return False

        if isinstance(facts, dict):
            # Empty dict / "no extractable memory" cases — silently skip.
            # Many summarizer modelfiles emit `{}` or `{"facts": []}` when
            # they correctly conclude there's nothing timeless to store
            # (e.g. user just asked "tell me about X" — that's not a
            # preference). Treating that as a warning floods the logs and
            # hides actual problems.
            if not facts:
                logger.debug("[memory] LLM returned empty dict — nothing to extract")
                return True

            # Wrapper shapes: {"facts": [...]}, {"memories": [...]}, etc.
            for wrapper_key in ("facts", "memories", "items", "data",
                                "results", "extracted", "output", "preferences"):
                inner = facts.get(wrapper_key)
                if isinstance(inner, list):
                    if not inner:
                        # {"facts": []} → also a "nothing to extract" signal
                        logger.debug("[memory] LLM returned empty list under %r", wrapper_key)
                        return True
                    facts = inner
                    break
            else:
                # Bare single-fact dict — wrap if it has the right shape, else bail.
                if facts.get("content"):
                    facts = [facts]
                else:
                    # Genuinely unknown shape — debug-level only, not warning.
                    # Log the keys so we can extend the wrapper list if a new
                    # modelfile starts using a different schema.
                    logger.debug(
                        "[memory] LLM returned dict with unknown shape; keys=%s; skipping",
                        list(facts.keys())[:8],
                    )
                    return True

        if not isinstance(facts, list):
            logger.debug("[memory] LLM did not return a list; type=%s; skipping",
                         type(facts).__name__)
            return True

        if not facts:
            logger.debug("[memory] LLM returned empty list — nothing to extract")
            return True

    except Exception as e:
        # Pass 14.13: include exception class — httpx timeouts often have
        # an empty str(e), making logs unhelpful ("ERROR: 💥 [...]: " with
        # nothing after).
        logger.error(
            "💥 [MEMORY EXTRACTION ERROR]: %s: %s",
            type(e).__name__, e or "(no message)",
        )
        return False

    # Writing phase. A False return makes the caller re-offer the whole
    # window on the next flush — right when nothing was stored, but once a
    # memory has been written a retry would store it AGAIN (duplicates that
    # accumulate on every flush while a later item keeps failing). So a
    # malformed item is skipped instead of raising, and a failure after the
    # first write reports success: the window is consumed, the written
    # memories stand.
    wrote_any = False
    try:
        for fact in facts[:2]: # Max 2 Items verarbeiten
            # Small models occasionally emit a bare string or a nested list
            # inside the JSON list — not a memory, and fact.get() on it used
            # to raise and fail the whole window.
            if not isinstance(fact, dict) or not isinstance(fact.get("content"), str):
                logger.debug("[memory] skipping malformed extraction item: %r",
                             fact if not isinstance(fact, str) else fact[:80])
                continue
            if fact.get("content"):
                # Pass 80c: backstop against pronoun-only memories. Even with
                # the extraction prompt's rule 11 in place, the summarizer
                # sometimes still emits content like "The user wants to keep
                # the series" with title="" — a memory that names no specific
                # title is functionally useless for downstream recommendation
                # ranking (no embedding anchor, no taste-vector merge target)
                # and just pollutes the memory bank. Drop these on the way in.
                content_lc = fact["content"].lower()
                title_field = str(fact.get("title") or "").strip()
                if not title_field and any(
                    ref in content_lc
                    for ref in (
                        "the series", "the show", "the movie", "the film",
                        "the artist", "the album", "the track", "the song",
                        "this series", "this show", "this movie", "this film",
                        "this artist", "this album", "this track", "this song",
                        "this title", "this one", "this item",
                    )
                ):
                    logger.info(
                        "🧠 [MEMORY REJECTED] pronoun-only without title: %r",
                        fact["content"],
                    )
                    continue
                mem_id = await write_memory(
                    user_id=user_id,
                    memory_type=fact.get("type", "preference"), # Fallback auf preference
                    content=fact["content"],
                    metadata={"title": fact.get("title", ""), "source": "chat"},
                    # domain-less chats used to mint NULL memories that leak
                    # into every taste profile — classify from the content
                    # (in a thread: a DB lookup plus the 25k-name library
                    # index rebuild per fact)
                    media_category=media_category
                    or await asyncio.to_thread(classify_memory_category,
                                               fact["content"], title_field),
                )
                if mem_id:
                    wrote_any = True
                    logger.info(f"🧠 [MEMORY SAVED] ID: {mem_id} | Type: {fact.get('type')} | Content: {fact['content']}")
                    await resolve_memory_conflicts(
                        user_id=user_id,
                        new_memory_id=mem_id,
                        new_content=fact["content"],
                        metadata={"title": fact.get("title", "")}
                    )
        return True
    except Exception as e:
        logger.error(
            "💥 [MEMORY EXTRACTION ERROR]: %s: %s",
            type(e).__name__, e or "(no message)",
        )
        return wrote_any


# ── DEBOUNCED THREAD-LEVEL MEMORY EXTRACTION (Pass 61) ───────────────────────
#
# The old model extracted memories after EVERY chat exchange, seeing only the
# single user message. In a multi-turn conversation the user often develops or
# revises their position (defends a title → realises they only watch the clips
# of it → agrees to delete it). Per-exchange extraction latched each
# intermediate stance as a memory and ran conflict-resolution on half-formed
# ideas.
#
# Now extraction is DEBOUNCED per thread. Each chat turn (re)schedules an
# extract task ~90 s out; a follow-up turn cancels and reschedules it. When the
# conversation goes quiet the task fires ONCE over the whole thread's user-
# message sequence, so the LLM sees the final settled position. Explicit
# end-of-conversation signals (New chat, Exit discussion, Delete & exit) and
# app shutdown flush the pending task immediately.

# 300s, was 90: in a slow-paced debate (user reading reviews, composing long
# replies) 90s elapsed BETWEEN turns, so extraction fired mid-conversation and
# latched intermediate stances — one album debate wrote two defensive
# memories before the user flipped to "delete it". Five minutes matches human
# deliberation pace; explicit exits (New chat / Exit / Delete & exit) still
# flush immediately, and the custodian's catch-up covers killed debounces.
_THREAD_EXTRACT_DEBOUNCE_S = 300.0
# Debounced / catch-up runs additionally wait for this much user silence
# (llm_priority.wait_quiet) — the user may have moved on to another thread.
_POST_TURN_QUIET_S = 45.0
# keyed by f"{user_id}:{thread_id}" → the pending asyncio debounce task
_pending_thread_extracts: dict[str, asyncio.Task] = {}
# The media_category each pending extraction was scheduled with, same key.
# A flush (New chat / Exit / shutdown) cancels the debounce task and runs
# the extraction itself — without this it ran category-less, so memories
# from a music discussion fell back to content classification.
_pending_thread_categories: dict[str, str | None] = {}
# strong refs to in-flight principle-capture tasks (fire-and-forget would


def _extract_key(user_id: int, thread_id: str) -> str:
    return f"{user_id}:{thread_id}"


async def _carded(coro, name: str, task_id: str) -> None:
    """Run a fire-and-forget coroutine under an Activity card. The post-chat
    curator calls (principle capture, rec-feedback analysis) are 27B/31B runs
    that used to occupy the GPU with zero trace in the Activity view."""
    from src.services.task_monitor import task_monitor
    t = task_monitor.create(name=name, category="memory", task_id=task_id)
    task_monitor.start(t)
    try:
        await coro
    except Exception as e:
        task_monitor.error(t, str(e))
        raise
    task_monitor.done(t)


# Preference / judgement cues for the extraction pre-gate. Recall-leaning on
# purpose — a false hit costs one LLM call, a miss costs a memory — so it
# also matches stance verbs (keep / delete), evaluative adjectives and
# reasons. A thread of pure questions and acknowledgements matches nothing.
_PREF_CUES = re.compile(
    r"\b(?:lov(?:e|ed|es|ing)|lik(?:e|ed|es|ing)|enjoy\w*|hat(?:e|ed|es|ing)|dislike\w*"
    r"|can'?t stand|favou?rite\w*|prefer\w*|because|since|cause|bor(?:ing|ed)|annoy\w*"
    r"|overrated|underrated|masterpiece|brilliant|amazing|awesome|great|good|bad|awful"
    r"|terrible|trash|garbage|cringe|meh|mid|fun|funny|beautiful|gorgeous|ugly|dumb"
    r"|stupid|smart|clever|slow|tedious|never again|always|never|rewatch\w*|binge\w*"
    r"|guilty pleasure|comfort|nostalgi\w*|keep\w*|kept|delete|deleting|get rid"
    r"|wonderful|excellent|fantastic|incredible|perfect|best|worst|hilarious|dull"
    r"|not (?:really |quite )?(?:for me|my thing)|obsessed"
    r"|weil|mag|mochte|liebe|hasse|lieblings\w*|langweil\w*|gut|schlecht"
    r"|gefäll\w*|gefiel\w*|genial|super|schön\w*|geil\w*|klasse|grandios|gro(?:ß|ss)artig"
    r"|meisterwerk|mies|öde|scheiß\w*|lieber|gern\w*|nicht mein ding|spannend|witzig"
    r"|lustig|nervig|nervt"
    r"|toll|furchtbar|behalt\w*|lösch\w*)\b", re.I)


async def extract_memories_from_thread(
    user_id: int,
    thread_id: str,
    media_category: str = None,
    quiet_s: float = 0.0,
) -> bool:
    """Extract long-term memories from the user-message SEQUENCE of one chat
    thread, picking up where the last extraction left off (AppState cursor).

    Sees the whole conversation rather than a single exchange, so a position
    the user developed or revised across turns is captured as its final form.

    Returns False when the window was NOT extracted (runner failed — the
    cursor stays put), True when it was or there was nothing to do.
    """
    from src.database.models import ConversationMessage
    from src.services.app_state import get_state, set_state

    cursor_key = f"mem_extract_cursor:{user_id}:{thread_id}"
    try:
        since_id = int(await run_read(get_state, cursor_key) or 0)
    except (TypeError, ValueError):
        since_id = 0

    def _new_rows() -> list:
        with get_db_session() as db:
            q = db.query(ConversationMessage.id, ConversationMessage.content).filter(
                ConversationMessage.user_id == user_id,
                ConversationMessage.role == "user",
                ConversationMessage.id > since_id,
            )
            # "general" also covers legacy rows written before thread_id existed.
            if thread_id == "general":
                q = q.filter(
                    (ConversationMessage.thread_id == "general")
                    | (ConversationMessage.thread_id.is_(None))
                )
            else:
                q = q.filter(ConversationMessage.thread_id == thread_id)
            return [(r[0], r[1]) for r in q.order_by(ConversationMessage.id.asc()).all()]

    rows = await run_read(_new_rows)

    if not rows:
        logger.debug(
            "[memory] thread %s: no new user messages since cursor %d", thread_id, since_id
        )
        return True

    max_id = rows[-1][0]
    user_msgs = [r[1] for r in rows if r[1]]
    if not user_msgs:
        # Rows existed but all empty — still advance the cursor so we don't
        # re-scan the same window every flush.
        await run_write(set_state, cursor_key, str(max_id))
        return True

    logger.info(
        "🔍 [MEMORY EXTRACTION] thread=%s user=%d — %d new message(s) since id %d",
        thread_id, user_id, len(user_msgs), since_id,
    )

    # Thread ANCHOR line. The user-only view is deliberate (assistant replies
    # hallucinate), but it made short conversational answers contextless:
    # "the rest of the discography is triggering the same" carries ZERO
    # extractable meaning without knowing the conversation was about one
    # artist's album — the extractor returned [] and the user's
    # "most-listened artist of all time" statement was lost. The anchor names
    # WHAT the thread is about (from trusted DB rows, not assistant prose)
    # without exposing any assistant claims.
    anchor_line = ""
    followup_ctx = None   # set for recommendation_followup threads (see below)
    # Plain columns, read INSIDE the session: get_db_session commits on exit
    # (expire_on_commit) and closes, so reading an ORM row's attributes after
    # the block raised DetachedInstanceError on every discussion thread. The
    # DEBUG except below swallowed it: no thread ever got its anchor line, and
    # recommendation follow-up verdicts never reached analyze_recommendation_
    # feedback - the same class of bug as the taste-cluster one.
    try:
        if thread_id.startswith("proactive_message:"):
            from src.database.models import ProactiveMessage as _PM

            def _pm():
                with get_db_session() as db:
                    # user_id filter: the thread id comes from the client's
                    # discuss_context, so without it any user could anchor their
                    # extraction on (and have the summarizer read) another
                    # user's message.
                    return db.query(_PM.message, _PM.trigger_type, _PM.trigger_data).filter(
                        _PM.id == int(thread_id.split(":", 1)[1]),
                        _PM.user_id == user_id).first()

            pm = await run_read(_pm)
            if pm and pm.message:
                anchor_line = ("CONVERSATION SUBJECT (the assistant's opening that the "
                               "user is replying to — context ONLY, extract nothing "
                               f"from it): {pm.message[:300]}\n\n")
            if pm and pm.trigger_type == "recommendation_followup":
                try:
                    td = json.loads(pm.trigger_data or "{}")
                    if td.get("title"):
                        followup_ctx = {"title": td["title"],
                                        "category": td.get("category")}
                except (ValueError, TypeError, AttributeError) as e:
                    logger.warning("[memory] follow-up trigger data unreadable "
                                   "for %s: %s", thread_id, e)
        elif thread_id.startswith("deletion_proposal:"):
            from src.database.models import DeletionProposal as _DP

            def _dp():
                with get_db_session() as db:
                    return db.query(_DP.title, _DP.category).filter(
                        _DP.id == int(thread_id.split(":", 1)[1]),
                        _DP.user_id == user_id).first()

            dp = await run_read(_dp)
            if dp and dp.title:
                anchor_line = (f"CONVERSATION SUBJECT: the deletion of "
                               f"'{dp.title}' ({dp.category or 'title'}).\n\n")
    except Exception as e:
        logger.warning("[memory] anchor line failed for %s: %s", thread_id, e)

    numbered = "\n".join(f"{i}. {m[:600]}" for i, m in enumerate(user_msgs, 1))
    prompt = f"""[MODE: LONG-TERM MEMORY EXTRACTION]
{anchor_line}Below is the sequence of the USER's messages from one conversation, oldest first.
The assistant's replies are intentionally NOT shown — the assistant sometimes
hallucinates facts (wrong director, wrong year, invented plots) and we don't
want those polluting long-term memory.

IMPORTANT — the user may DEVELOP or REVISE their position across the
conversation: they might start by defending a title, then realise they only
ever watched clips of it, then agree it should go. Extract the user's FINAL,
SETTLED preference — the position they land on by the LAST message — NOT the
intermediate stances they moved through on the way there.

Output ONLY a valid JSON list. If there is no timeless memory to extract, output: []

Each item must be exactly: {{"content": "...", "type": "...", "title": "..."}}

CRITICAL RULES FOR EXTRACTION:
1. ATOMIC & CONSOLIDATED: Condense the core preference into a single punchy sentence.
   Do NOT split related thoughts into multiple list items. Combine them.
2. NO TRANSIENT ACTIONS: Never extract current actions, chat requests, or arguments
   with the AI ("you are wrong", "stop saying", etc.).
3. NO PLOT SUMMARIES: Do not explain the plot or premise of titles.
4. USER WORDS ONLY: Only extract what the user explicitly typed. Tolerate typos and
   informal grammar — extract the INTENT, not a verbatim quote.
5. NO 'WHY' = NO MEMORY: If the user names titles without saying *why* they like or
   dislike them, output [].
6. NO FACTUAL CORRECTIONS: A correcting frame ("actually it's from 2019 not 2001",
   "that's wrong, X is actually Y") is a fact-check on something previously
   discussed, NOT a taste signal. Skip it unless the user ALSO explicitly
   expresses a stable like/dislike about the title in the same conversation.
7. THIRD PERSON & ENGLISH: Write 'content' in English ("The user values...").
8. TITLE USAGE: General preference → 'title' EMPTY ("").
9. MAX ITEMS: Never output more than 2 items.
10. WHEN IN DOUBT: prefer [] over a vague memory. Memories are forever; bad
    memories accumulate and pollute future recommendations.
11. NO PRONOUN MEMORIES: If the content uses a vague reference like "the
    series", "the show", "the movie", "the artist", "the album", "the
    track", "this title", "it", "this", then the 'title' field MUST be
    non-empty AND must name the specific title the reference points to.
    If you cannot identify the specific title (e.g. the user only said
    "keep it" without naming the show), output []. A memory like "The
    user wants to keep the series" with title="" is USELESS — it tells
    future recommendations nothing actionable. Better no memory than a
    pronoun-only one.

USER MESSAGES (oldest → newest):
{numbered}

JSON:"""

    if not any(_PREF_CUES.search(m) for m in user_msgs):
        # Lexical pre-gate: no preference / judgement cue in any of the
        # user's messages (rule 5 of the prompt: no WHY = no memory). The
        # extractor would answer [] — skip the 1000-token call and its model
        # load; the cursor still advances and the hooks below still run.
        logger.info("[memory] thread %s: no preference cue in %d message(s) — "
                    "extraction LLM skipped", thread_id, len(user_msgs))
    else:
        # Activity card: this is a real LLM run firing minutes after a chat goes
        # quiet — GPU work the Activity view showed nothing for. Work-gated (the
        # early-outs above return before this) so idle catch-up ticks stay silent.
        # task_id per thread: a re-extraction replaces its old card.
        from src.services.task_monitor import task_monitor
        from src.services.i18n import spec
        _mt = task_monitor.create(name=spec("task.memx.name"), category="memory",
                                  task_id=f"memx-{user_id}-{thread_id}")
        task_monitor.start(_mt)
        try:
            ok = await _run_memory_extraction(user_id, prompt,
                                              media_category=media_category,
                                              quiet_s=quiet_s)
        except Exception as e:
            task_monitor.error(_mt, str(e))
            raise
        if not ok:
            # The runner converts every failure — API non-200, JSON that would
            # not parse, an Ollama outage — into a normal return, so "no
            # exception" never meant "successful run". Leaving the cursor put
            # re-offers this window on the next flush; advancing it would
            # silently drop these messages from memory extraction for ever.
            task_monitor.error(_mt, spec("task.memx.failed"))
            return False
        task_monitor.done(_mt, spec("task.memx.done", n=len(user_msgs)))

    # Advance the cursor only AFTER a successful run — a crash mid-extract
    # then re-tries the same window on the next flush instead of silently
    # dropping it.
    await run_write(set_state, cursor_key, str(max_id))

    # Autonomous self-learning (P3): mine this thread's DEBATE for lasting
    # curation principles. Gated to deletion discussions — that's where the
    # owner and curator actually argue taste into rules, and it bounds the extra
    # curator call. Fire-and-forget on purpose: this function ALSO runs inside
    # the synchronous "New chat" flush (chat.py) and the app-shutdown flush
    # (main.py) — awaiting two 31B curator calls there would hang the user's
    # request / the shutdown for 30-60s+. Capture has no cursor (it re-reads the
    # whole thread), so a run lost to a shutdown is self-healing: the next
    # extraction on that thread mines it again, and the novelty check turns
    # re-captures into reinforcement instead of duplicates.
    try:
        # Owner only: principles feed the owner's judge, and /principles (the
        # only place to review one) is admin-only — a member naming any
        # deletion_proposal:{id} thread bought two curator calls per flush
        # and left principles nobody could ever see.
        if getattr(settings, "PRINCIPLES_ENABLED", False) and \
                (thread_id or "").startswith("deletion_proposal:") and \
                await run_read(is_admin_user, user_id):
            from src.services.curator_principles import capture_principles_from_thread
            # track_task instead of a silent set: one album debate's capture
            # died without a trace (done-callbacks swallow exceptions, and the
            # internal failures logged at debug) — the thread's principle only
            # surfaced when re-run manually. track_task logs any exception.
            from src.services.bg_tasks import track_task
            track_task(
                _carded(
                    capture_principles_from_thread(user_id, thread_id, media_category),
                    spec("task.mem.principles"), f"princ-{thread_id}"),
                name=f"principle_capture:{thread_id}",
            )
    except Exception as e:
        logger.warning("[principles] thread capture scheduling failed for %s: %s",
                       thread_id, e)

    # Recommendation-followup verdict bridge: the GENERIC extraction path
    # above deliberately never writes taste-vector feedback (only the
    # deletion-comment analyzer does) — so the "you watched what I
    # recommended, how was it?" thread needs its own analyzer to turn the
    # user's verdict into an ELEVATED-WEIGHT feedback entry. Fire-and-forget
    # like the principle capture: this also runs inside synchronous flushes.
    try:
        if followup_ctx:
            from src.services.bg_tasks import track_task
            track_task(
                _carded(
                    analyze_recommendation_feedback(
                        user_id, followup_ctx["title"], followup_ctx.get("category"),
                        user_msgs),
                    spec("task.mem.rec_feedback"), f"recfb-{thread_id}"),
                name=f"rec_feedback:{thread_id}",
            )
    except Exception as e:
        logger.warning("[rec-feedback] scheduling failed for %s: %s", thread_id, e)
    return True


async def _debounced_thread_extract(
    user_id: int, thread_id: str, media_category: str = None
) -> None:
    """Sleep out the debounce window, then run the thread extraction.
    Cancelled + rescheduled by ``schedule_thread_extraction`` on every new
    turn within the window."""
    key = _extract_key(user_id, thread_id)
    try:
        await asyncio.sleep(_THREAD_EXTRACT_DEBOUNCE_S)
        await extract_memories_from_thread(user_id, thread_id, media_category=media_category,
                                           quiet_s=_POST_TURN_QUIET_S)
    except asyncio.CancelledError:
        # Rescheduled by a newer turn (or flushed) — expected, not an error.
        raise
    except Exception as e:
        logger.error("💥 [MEMORY EXTRACTION] debounced thread extract failed: %s", e)
    finally:
        # Only clear the registry slot if WE are still the registered task —
        # a reschedule may have replaced us between the sleep ending and here.
        if _pending_thread_extracts.get(key) is asyncio.current_task():
            _pending_thread_extracts.pop(key, None)
            _pending_thread_categories.pop(key, None)


def schedule_thread_extraction(
    user_id: int, thread_id: str, media_category: str = None
) -> None:
    """Called after each chat turn. (Re)schedules a debounced extraction for
    the thread — a follow-up turn within the debounce window cancels the
    pending task and starts a fresh timer, so extraction fires only once the
    conversation goes quiet."""
    key = _extract_key(user_id, thread_id)
    existing = _pending_thread_extracts.get(key)
    if existing and not existing.done():
        existing.cancel()
    try:
        task = asyncio.create_task(
            _debounced_thread_extract(user_id, thread_id, media_category)
        )
    except RuntimeError:
        # No running loop (sync test harness) — skip silently.
        return
    _pending_thread_extracts[key] = task
    _pending_thread_categories[key] = media_category


async def flush_thread_extraction(user_id: int, thread_id: str,
                                  media_category: str = None) -> bool:
    """Fire a thread's pending extraction NOW instead of waiting out the
    debounce. Called on explicit end-of-conversation signals (New chat,
    Exit discussion, Delete & exit). Safe to call when nothing is pending —
    the cursor means a no-op extraction just returns immediately.
    ``media_category`` defaults to the one the pending run was scheduled with.

    Returns True when the thread's memories are saved (or there was nothing
    to save), False when extraction failed. It returned None on every path,
    so "New chat" deleted threads whose memories were never extracted.
    """
    key = _extract_key(user_id, thread_id)
    pending = _pending_thread_extracts.pop(key, None)
    scheduled_category = _pending_thread_categories.pop(key, None)
    if pending and not pending.done():
        pending.cancel()
    try:
        ok = await extract_memories_from_thread(
            user_id, thread_id,
            media_category=media_category or scheduled_category)
    except Exception as e:
        logger.error("💥 [MEMORY EXTRACTION] flush failed for thread %s: %s", thread_id, e)
        return False
    return ok is not False


async def extract_catchup(min_quiet_minutes: int = 15) -> dict:
    """Custodian task: finish extraction for threads whose debounce task died
    (app restart, crash, killed console). The debounce lives only in RAM — a
    thread whose USER messages are newer than its persisted cursor and that
    has been quiet for a while is unfinished business. Cheap when there is
    nothing to do (one grouped query)."""
    from src.services.app_state import get_state
    from src.database.models import ConversationMessage
    from sqlalchemy import func
    cutoff = datetime.utcnow() - timedelta(minutes=min_quiet_minutes)
    def _threads() -> list:
        with get_db_session() as db:
            return (db.query(ConversationMessage.user_id, ConversationMessage.thread_id,
                             func.max(ConversationMessage.id).label("max_uid"),
                             func.max(ConversationMessage.created_at).label("last"))
                    .filter(ConversationMessage.role == "user",
                            ConversationMessage.thread_id.isnot(None))
                    .group_by(ConversationMessage.user_id, ConversationMessage.thread_id)
                    .all())

    rows = await run_read(_threads)
    done = 0
    for uid, tid, max_uid, last in rows:
        if last and last > cutoff:
            continue   # recent activity — the live debounce owns this thread
        try:
            cur = int(await run_read(get_state, f"mem_extract_cursor:{uid}:{tid}") or 0)
        except (TypeError, ValueError):
            cur = 0
        if max_uid and max_uid > cur:
            logger.info("[memory] catch-up: %s has unextracted messages "
                        "(cursor %d < %d)", tid, cur, max_uid)
            try:
                await extract_memories_from_thread(uid, tid, quiet_s=_POST_TURN_QUIET_S)
                done += 1
            except Exception as e:
                logger.warning("[memory] catch-up failed for %s: %s", tid, e)
    return {"threads_caught_up": done}


async def flush_all_pending_extractions() -> None:
    """App-shutdown hook: flush every pending thread extraction so a restart
    inside the debounce window doesn't drop the last conversation."""
    keys = list(_pending_thread_extracts.keys())
    if not keys:
        return
    logger.info("[memory] shutdown flush: %d pending thread extraction(s)", len(keys))
    for key in keys:
        pending = _pending_thread_extracts.pop(key, None)
        category = _pending_thread_categories.pop(key, None)
        if pending and not pending.done():
            pending.cancel()
        try:
            uid_str, _, tid = key.partition(":")
            await extract_memories_from_thread(int(uid_str), tid,
                                               media_category=category)
        except Exception as e:
            logger.error("💥 [MEMORY EXTRACTION] shutdown flush failed for %s: %s", key, e)


# ── PROTECTION INTENT (MODE 2: MEMORY EXTRACTION) ────────────────────────────

# The classifier's action line is "ACTION: PROTECT_MEDIA | TITLE: … |
# REASON: … | …". A bare split on "|" cut titles that carry one ("Title A
# | Title B") into a title and a nameless field, so
# the wrong title was protected: a pipe only separates fields where the next
# field's label follows. Done without a regex:
# the first version, whitespace runs on both sides of the pipe plus a
# lookahead, was quadratic on long runs of spaces (CodeQL
# py/polynomial-redos; 16,000 spaces took a third of a second). Split on
# every pipe, then glue a piece that does not open with a label back onto
# the one before — linear, and every piece keeps its text exactly.
_ACTION_FIELDS = ("TITLE", "REASON", "RESOLUTION", "CURATOR_STANCE",
                  "OVERRIDE_REASON", "WATCHLIST")


def _opens_with_field_label(piece: str) -> bool:
    head = piece.lstrip().upper()
    for label in _ACTION_FIELDS:
        if head.startswith(label) and head[len(label):].lstrip().startswith(":"):
            return True
    return False


def _split_action_line(text: str) -> list:
    groups: list = []
    for piece in text.split("|"):
        if groups and not _opens_with_field_label(piece):
            groups[-1].append(piece)
        else:
            groups.append([piece])
    return ["|".join(g) for g in groups]



async def handle_protection_intent(
    user_id: int,
    llm_output: str,
    category: Optional[str] = None,
    assistant_held_delete_line: bool = False,
    thread_id: Optional[str] = None,
) -> Optional[str]:
    """
    Parse LLM output for PROTECT_MEDIA action and write to ProtectedMedia.
    Handles multiple titles in a single output.

    Pass 66: the detector's output line now carries three extra fields —
    RESOLUTION (consensus|override), CURATOR_STANCE, OVERRIDE_REASON. When
    they are present we ALSO append a ``CuratorResolutionLog`` row — the
    append-only history that feeds the year-in-review recap. ``ProtectedMedia``
    is the current-state whitelist; the log is the history; they stay
    separate. Synthetic callers that don't classify (``analyze_deletion_comment``)
    omit those fields and simply get no log row — their ProtectedMedia write
    is unchanged.

    ``category`` is the anchor's media category, threaded onto the log row.
    ``assistant_held_delete_line`` is the Pass 50 backstop, repurposed: a
    curator whose same-turn reply was a hard delete verdict cannot have
    reached a *consensus* this exchange, so a parsed ``consensus`` is
    corrected to ``override``. ``thread_id`` is the discussion the keep came
    from: the log row's link to its proposal and debate (services/debate_outcome).
    """
    if "ACTION: PROTECT_MEDIA" not in llm_output:
        return None

    protected_titles = []
    watchlist_titles = []
    try:
        from src.database.models import ProtectedMedia, DeletionProposal, CuratorResolutionLog
        # The whole read-decide-write pass (protect, reject open proposals,
        # resolution log) is one transaction on the writer thread.
        def _protect() -> None:
            with get_db_session() as db:
                # Split on line breaks for multi-title support
                lines = llm_output.strip().split("\n")
            
                for line in lines:
                    line = line.strip()
                    if not line.startswith("ACTION: PROTECT_MEDIA"):
                        continue
                    
                    parts = _split_action_line(line)
                    title = parts[1].replace("TITLE:", "").strip() if len(parts) > 1 else ""
                    reason = parts[2].replace("REASON:", "").strip() if len(parts) > 2 else "User requested"

                    if not title:
                        continue

                    # Pass 66: extended classification fields. Absent on synthetic
                    # callers — they stay empty and no resolution-log row is
                    # written for that title (see docstring).
                    resolution_type = ""
                    curator_stance = ""
                    override_reason = ""
                    watchlist_flag = False
                    for extra in parts[3:]:
                        key, _, val = extra.partition(":")
                        key = key.strip().upper()
                        val = val.strip()
                        if key == "RESOLUTION":
                            resolution_type = val.lower()
                        elif key == "CURATOR_STANCE":
                            curator_stance = val
                        elif key == "OVERRIDE_REASON":
                            override_reason = val
                        elif key == "WATCHLIST":
                            watchlist_flag = val.lower() == "yes"
                    if resolution_type not in ("consensus", "override"):
                        resolution_type = ""   # unrecognised → don't log a guess
                    # A curator that verdicted "delete" THIS turn did not concede —
                    # correct an over-eager "consensus" to "override".
                    if resolution_type == "consensus" and assistant_held_delete_line:
                        logger.info(
                            "[protection] '%s': assistant held delete-line this turn "
                            "— correcting RESOLUTION consensus→override", title,
                        )
                        resolution_type = "override"
                    # "-" / "—" / empty sentinels → real NULLs.
                    if override_reason in ("-", "—", ""):
                        override_reason = ""
                    if curator_stance in ("-", "—"):
                        curator_stance = ""

                    # The downscale flag the curator ANNOUNCES in a discussion
                    # must be the flag the work list actually shows. Before
                    # this, discussion keeps wrote verdict=NULL and the
                    # /downscale list (KEEP_WITH_FLAG only) never saw them —
                    # "I am flagging X for a downscale" was pure prose.
                    # Deterministic: the tech profile decides, never the LLM.
                    bloated = False
                    try:
                        from src.services.size_norms import is_bloated_by_title
                        bloated = is_bloated_by_title(title, media_type=category)
                    except Exception as _be:
                        # Unflagged is the safe side: the keep stands, no downscale.
                        logger.warning("[protection] bloat probe failed for %r: %s",
                                       title, _be)

                    # Avoid duplicate entries — update reason if already protected
                    existing = db.query(ProtectedMedia).filter(
                        ProtectedMedia.user_id == user_id,
                        ProtectedMedia.identifier == title,
                    ).first()

                    if not existing:
                        db.add(ProtectedMedia(
                            user_id=user_id,
                            identifier=title,
                            title=title,
                            category=category,
                            reason=reason,
                            source="discussion",
                            verdict="KEEP_WITH_FLAG" if bloated else None,
                        ))
                        logger.info(f"🛡️ [PROTECTED MEDIA ADDED] User {user_id} protected '{title}'. Reason: {reason}")
                    else:
                        existing.reason = reason
                        if bloated and not existing.verdict:
                            existing.verdict = "KEEP_WITH_FLAG"
                        logger.info(f"🛡️ [PROTECTED MEDIA UPDATED] User {user_id} updated protection for '{title}'. New Reason: {reason}")

                    # Pass 35: mark pending deletion proposals as REJECTED
                    # instead of destructively deleting them. The proposals
                    # router already filters out protected titles at display
                    # time (recommendations.py line 277-283), so they don't
                    # clutter the UI either way — but keeping the rows lets
                    # the user recover state if a false-positive auto-protect
                    # ever happens. Pre-fix, a wrongly-fired protection-intent
                    # detector (rhetorical argument misread as keep-directive)
                    # wiped the proposal entirely — Pass 34 tightens the
                    # detector but legacy rows already destroyed data; this
                    # ensures it never happens again going forward.
                    # limbo too: a limbo row is still approvable (Retry Delete),
                    # so leaving it open let a protected title be deleted anyway.
                    rejected = (
                        db.query(DeletionProposal)
                        .filter(
                            DeletionProposal.user_id == user_id,
                            DeletionProposal.title == title,
                            DeletionProposal.status.in_(["pending", "limbo"]),
                        )
                        .update({
                            "status":      "rejected",
                            "resolved_at": datetime.utcnow(),
                            "user_comment": "Auto-rejected by ProtectedMedia entry",
                        }, synchronize_session=False)
                    )
                    if rejected > 0:
                        logger.info("🛡️ [PROTECTION] Marked %d open proposals as rejected for '%s' (non-destructive)",
                                    rejected, title)

                    # Pass 66: append a resolution-log row (history; distinct from
                    # the ProtectedMedia state row written above). Only when the
                    # detector actually classified the keep — synthetic callers
                    # (analyze_deletion_comment) omit RESOLUTION and get no row.
                    if resolution_type:
                        from src.services.debate_outcome import proposal_id_of, safe_fields_for
                        prop = None
                        if not proposal_id_of(thread_id):
                            # A keep said outside the proposal's own thread: the
                            # proposal is the one this pass just rejected.
                            try:
                                prop = (db.query(DeletionProposal)
                                        .filter(DeletionProposal.user_id == user_id,
                                                DeletionProposal.title == title,
                                                DeletionProposal.status == "rejected",
                                                DeletionProposal.resolved_at
                                                >= datetime.utcnow() - timedelta(minutes=5))
                                        .order_by(DeletionProposal.resolved_at.desc()).first())
                            except Exception as e:  # noqa: BLE001 - the keep is logged either way
                                logger.warning("[debates] proposal of the %r keep not found: %s",
                                               title, e)
                        debate = safe_fields_for(db, user_id, "kept", resolution_type, prop, thread_id)
                        # One debate = one history row. The detector fires on EVERY
                        # turn of a keep-discussion, so a two-turn debate logged the
                        # same keep twice (Show F: turn 1 "Sentimental/
                        # Partner", turn 2 "Comfort"). A re-affirmation within 24h
                        # UPDATES the existing row instead — the later turn's
                        # classification is the settled one and should win.
                        recent = (
                            db.query(CuratorResolutionLog)
                            .filter(
                                CuratorResolutionLog.user_id == user_id,
                                CuratorResolutionLog.title == title,
                                CuratorResolutionLog.outcome == "kept",
                                CuratorResolutionLog.created_at
                                >= datetime.utcnow() - timedelta(hours=24),
                            )
                            .order_by(CuratorResolutionLog.created_at.desc())
                            .first()
                        )
                        if recent:
                            recent.resolution_type = resolution_type
                            for k, v in debate.items():
                                if v is not None or k in ("persuader", "persuader_basis"):
                                    setattr(recent, k, v)
                            if curator_stance:
                                recent.curator_stance = curator_stance
                            recent.override_reason = (
                                (override_reason or recent.override_reason)
                                if resolution_type == "override" else None
                            )
                            logger.info(
                                "📒 [RESOLUTION LOG] user=%d '%s' kept (%s) — refreshed "
                                "same-debate row instead of double-counting",
                                user_id, title, resolution_type,
                            )
                        else:
                            db.add(CuratorResolutionLog(
                                user_id=user_id,
                                title=title,
                                category=category,
                                outcome="kept",
                                resolution_type=resolution_type,
                                curator_stance=curator_stance or None,
                                override_reason=(
                                    (override_reason or None)
                                    if resolution_type == "override" else None
                                ),
                                **debate,
                            ))
                            logger.info(
                                "📒 [RESOLUTION LOG] user=%d '%s' kept (%s)%s",
                                user_id, title, resolution_type,
                                f" — reason={override_reason}" if (
                                    resolution_type == "override" and override_reason
                                ) else "",
                            )
                
                    protected_titles.append(title)
                    if watchlist_flag:
                        watchlist_titles.append(title)
            
                db.commit()

        await run_write(_protect)

        # DECLARED intention to watch -> the title actually lands on THIS
        # user's plex.tv watchlist (their own OAuth token, so it shows in
        # their Plex clients). Outside the db session - it's a network
        # call - and strictly best-effort: a Discover miss or a missing
        # token is logged and reported, never raised, and the protection
        # above stands regardless.
        watchlisted, watchlist_fails = [], []
        for wtitle in watchlist_titles:
            try:
                from src.services.plex_watchlist import add_to_watchlist
                res = await add_to_watchlist(user_id, wtitle,
                                             media_type=category)
                if res.get("ok"):
                    watchlisted.append(res.get("matched") or wtitle)
                else:
                    watchlist_fails.append((wtitle, res.get("error", "")))
                    logger.info("[watchlist] %r not added: %s",
                                wtitle, res.get("error"))
            except Exception as we:
                watchlist_fails.append((wtitle, str(we)))
                logger.debug("[watchlist] add failed for %r: %s", wtitle, we)

        if protected_titles:
            # Sentences by key (services/i18n.word): the chat stores them in
            # the member's UI language as a bell note.
            from src.services.i18n import joined, spec
            titles = joined([spec("common.quoted", text=t) for t in protected_titles])
            n = len(protected_titles)
            # A member's keep is a Pillar III claim on the owner's deletion
            # run (pillars._other_users_keeps): never cut, but the owner
            # still decides — "permanently protected" promised more.
            owner = await run_read(is_admin_user, user_id)
            msg = [spec("bell.protect.kept_owner" if owner else "bell.protect.kept_member",
                        n=n, titles=titles)]
            if watchlisted:
                msg.append(spec("bell.protect.watchlisted", titles=joined(watchlisted)))
            if watchlist_fails:
                msg.append(spec("bell.protect.watchlist_failed",
                                items=joined([f"{t} ({err})" for t, err in watchlist_fails], "; ")))
            return msg
            
        return None

    except Exception as e:
        # Pass 82e: bare ``{e}`` formats to empty for httpx timeouts and
        # several other exception classes — include the class name so
        # the failure mode is identifiable from the log alone.
        logger.error(
            "💥 [PROTECTION INTENT ERROR]: %s: %s",
            type(e).__name__, e or "(no message)",
            exc_info=True,
        )
    return None


def _fetch_recent_thread_turns(user_id: int, thread_id: str) -> str:
    """
    Pass 66: the last few turns of this thread, so the classifier can judge
    consensus vs override against the actual back-and-forth — the curator's
    settled stance may have been set a turn or two before the exchange we
    were handed. Best-effort: a failed fetch just means the classifier
    works off the single exchange like it did pre-Pass-66.
    """
    try:
        from src.database.models import ConversationMessage
        with get_db_session() as db:
            q = db.query(
                ConversationMessage.role, ConversationMessage.content
            ).filter(ConversationMessage.user_id == user_id)
            # "general" also covers legacy rows written before thread_id.
            if thread_id == "general":
                q = q.filter(
                    (ConversationMessage.thread_id == "general")
                    | (ConversationMessage.thread_id.is_(None))
                )
            else:
                q = q.filter(ConversationMessage.thread_id == thread_id)
            rows = q.order_by(ConversationMessage.id.desc()).limit(6).all()
        if rows:
            turns = [
                f"{role.upper()}: {(content or '').strip()[:280]}"
                for role, content in reversed(rows)
            ]
            return (
                "\nRECENT CONVERSATION (oldest → newest — use this to judge\n"
                "consensus vs override; the LAST exchange is the one to classify):\n"
                + "\n".join(turns) + "\n"
            )
    except Exception as e:
        logger.warning("[protection] recent-thread fetch failed: %s", e)
    return ""


def _build_protection_prompt(
    user_message: str,
    assistant_response: str,
    anchor_title: Optional[str],
    recent_block: str,
) -> str:
    # Anchor block — only injected when we actually have one. Free-chat
    # turns without an anchor still require the literal title in the
    # message (no false positives from "I keep all my files").
    anchor_block = (
        f"\nCURRENT DISCUSSION ANCHOR: {anchor_title}\n"
        f"(The user and assistant are CURRENTLY discussing this title.\n"
        f"If the user says \"keep it\", \"behalten\", \"this show stays\", or\n"
        f"otherwise expresses protection without naming a title, treat the\n"
        f"anchor as the implicit subject and emit\n"
        f"  ACTION: PROTECT_MEDIA | TITLE: {anchor_title} | REASON: ...)\n"
    ) if anchor_title else ""

    return f"""[MODE: PROTECTION INTENT SCANNER]
Analyze the user's message and determine if they DECISIVELY direct a
specific title to be protected from deletion / kept in their library — and
if so, HOW that keep was reached.
{anchor_block}{recent_block}
EVIDENCE SOURCE: only the USER's own words count. NOTHING the assistant
said — including claims like "we've already aligned on its value" — is
evidence of a user directive. An information request is ALWAYS NO_ACTION.

STEP 1 — PROTECT_MEDIA vs NO_ACTION
Output PROTECT_MEDIA only when BOTH hold:
1. DECISIVE KEEP-DIRECTIVE: the user has SETTLED on keeping the title and
   says so as a directive — "keep it", "I'm keeping X", "behalten", "nicht
   löschen", "X stays", "yeah, keep it then". Not a question, not "hear me
   out", not a rhetorical "wouldn't you agree". The user has stopped
   negotiating and made the call.
2. A SPECIFIC TITLE — named in the user message OR resolved from the
   CURRENT DISCUSSION ANCHOR above.

A DECLARED INTENTION TO WATCH is a decisive keep-directive: "I'll put it
on my watchlist", "I want to watch this", "I'll give it a shot", "den
will ich sehen", "kommt auf die Watchlist" — the user has settled the
deletion question in favour of watching. Emit PROTECT_MEDIA with
WATCHLIST: yes. (A mere preference — "I enjoy X", "X sounds interesting" —
or a QUESTION — "is it worth watching?" — is still NOT a directive.)

Output NO_ACTION when the user has NOT settled — they are still negotiating:
- Rhetorical questions: "doesn't X fit my philosophy?", "isn't this
  transgressive?", "wouldn't you agree X is good?".
- Persuasive argument WITHOUT a keep verb: "Hear me out on X. We need to
  re-examine X as transgressive art." Making a CASE is not a directive.
- Reframings of the title's themes: "this is actually about X, not Y".
- "Tell me about X" / "what about X?" — questions.
- "I enjoy X", "X is great" — a preference, not a keep-directive.
- "Add X to my library" — an addition request, not protection.

Output NO_ACTION when the user POSTPONES the decision — parking is not
keeping: "let it simmer", "we'll talk about this later / in another chat",
"lass uns das später klären", "park it for now". The proposal simply stays
pending; do NOT protect.

Output NO_ACTION when the user is AGREEING to delete (NOT a keep-directive,
the OPPOSITE of one):
- "delete it", "remove it", "i'll delete this", "i will delete this",
  "go ahead delete", "away with this", "weg damit", "lösche", "get rid of
  it", "trash it", "kill it" — these are DELETE-directives, NOT keep.
- The user accepting the curator's pitch ("ok delete", "fine delete it",
  "agreed", "yeah good riddance") — agreement to DELETE, not protect.
- Sarcastic or terse refusal of the title ("no, away with it already",
  "yeah no, that's gone") — the user wants it GONE.

IMPORTANT: the curator/assistant still arguing for deletion does NOT by
itself make it NO_ACTION. If the USER has decisively said keep, it is
PROTECT_MEDIA — it just gets logged as an override (see STEP 2).

STEP 2 — RESOLUTION: consensus vs override  (only when PROTECT_MEDIA)
Judge from the RECENT CONVERSATION how the keep was reached:
- RESOLUTION: consensus — the curator and the user ENDED UP AGREEING. The
  curator's latest substantive stance conceded the title has real merit, OR
  the user accepted the curator's framing and they landed together.
- RESOLUTION: override — the curator NEVER conceded merit. Its latest
  substantive stance was still dismissive / delete-leaning, but the user is
  keeping it anyway for their own reason. The user overruled the curator.

CURATOR_STANCE — the curator's FINAL take in 3-10 words, quoting its actual
sentiment. On override: the objection it never dropped ("disposable
franchise noise", "shallow nostalgia bait"). On consensus: where it landed
("agreed — genuinely strong", "fair point, it earns its place").

OVERRIDE_REASON — only on override; the CATEGORY of the user's reason, not
a free-text quote. Pick the closest:
  Sentimental/Partner  — someone else watches it / shared / emotional tie
  Completionism        — "I need the whole set / franchise / discography"
  Nostalgia            — "I grew up with this"
  Comfort              — rewatch / background-noise comfort viewing
  Practical            — hosting it for someone, off-site / external reason
  Other                — a real reason that fits none of the above
On consensus, write OVERRIDE_REASON: -

WATCHLIST — yes ONLY when the keep came via a declared intention to watch
(the watchlist/watch-it declaration above); every other keep writes -.

OUTPUT FORMAT
- NO_ACTION                → exactly: NO_ACTION
- a protected title        → one line per title, all fields, pipe-separated:
ACTION: PROTECT_MEDIA | TITLE: <title> | REASON: <short why> | RESOLUTION: <consensus|override> | CURATOR_STANCE: <short> | OVERRIDE_REASON: <category or -> | WATCHLIST: <yes or ->

EXAMPLES

User: "Tell me about Track AA"
→ NO_ACTION

User: "Hear me out on X. Doesn't X actually execute my philosophical mandate?"
Assistant: "No, X is lazy writing. Delete it."
→ NO_ACTION  (user is ARGUING / rhetorical — has not settled)

User: "I want to keep Anime AX — don't delete it"
Assistant: "Fine. It earns its place — the arc is genuinely tight."
→ ACTION: PROTECT_MEDIA | TITLE: Anime AX | REASON: explicit keep directive | RESOLUTION: consensus | CURATOR_STANCE: agreed — the arc earns its place | OVERRIDE_REASON: -

User: "OK fine, let's keep it then"  (anchor: Some Show; curator argued it down all thread, then conceded)
Assistant: "You're right — I was underrating the cinematography. It stays."
→ ACTION: PROTECT_MEDIA | TITLE: Some Show | REASON: keep-directive after debate | RESOLUTION: consensus | CURATOR_STANCE: conceded — underrated the craft | OVERRIDE_REASON: -

User: "it stays, a friend loves it"  (anchor: Film B)
Assistant: "It's a contaminant in your library. But it's your shelf."
→ ACTION: PROTECT_MEDIA | TITLE: Film B | REASON: kept for a friend | RESOLUTION: override | CURATOR_STANCE: a contaminant in the library | OVERRIDE_REASON: Sentimental/Partner

User: "behalten, ich brauche die komplette reihe"  (anchor: Show C)
Assistant: "Show C is dated filler. Deleting it would be a mercy."
→ ACTION: PROTECT_MEDIA | TITLE: Show C | REASON: completionist keep | RESOLUTION: override | CURATOR_STANCE: dated filler, deleting it would be a mercy | OVERRIDE_REASON: Completionism

User: "what about Film E"
→ NO_ACTION  (question)

User: "sounds good, i'll put that one on my watchlist"  (anchor: Anime D; curator's scan conceded a taste fit)
Assistant: "That is a declared intention. The deletion proposal is dead."
→ ACTION: PROTECT_MEDIA | TITLE: Anime D | REASON: declared intention to watch | RESOLUTION: consensus | CURATOR_STANCE: conceded — strong taste-fit case | OVERRIDE_REASON: - | WATCHLIST: yes

User: "no, away with it already"
Assistant: "Then delete it."
→ NO_ACTION  (user wants it GONE — explicit delete-intent, NOT protection)

User: "relax, i'm deleting it anyway :D"
Assistant: "Good. 2.4 GB reclaimed."
→ NO_ACTION  (user is confirming the deletion, NOT asking to keep)

User: "fine, delete it then"  (anchor: Some Show, curator pushed delete)
→ NO_ACTION  (user is accepting the deletion pitch, NOT a keep-directive)

Output ONLY the line(s) OR exactly: NO_ACTION

THE EXCHANGE TO CLASSIFY:
User said: {user_message[:400]}
Assistant said: {assistant_response[:300]}

Output:"""


# The scanner prompt carries its whole instruction set inline, so it runs on
# the curator as well as on the summariser bake; this replaces the baked
# persona for the call (the judge does the same).
_PROTECTION_SYSTEM = ("You are a precise intent classifier. Follow the instructions "
                      "in the user message exactly and output only the lines they ask for.")


async def _call_protection_classifier(prompt: str) -> Optional[str]:
    """
    Runs right after a chat reply, so the curator the user is talking to is
    resident. Loading the 8B summariser for this scan unloaded it on a 24 GB
    card (the two do not fit side by side), and the user's next message paid
    a full curator reload. So: when the curator is resident, the scan runs ON
    it — through background_curator_call, i.e. queued behind any interactive
    turn and aborted (then re-run) the moment the user sends one. Only when
    no curator is resident does it take the summariser, after making room.
    """
    from src.services import llm_priority as lp
    host = host_for("chat")
    try:
        resident = await lp.curator_resident(host.url)
    except Exception as e:  # noqa: BLE001 - residency is a routing hint only
        logger.debug("[protection] residency probe failed: %s", e)
        resident = False
    if resident:
        from src.services.llm_utils import curator_payload

        async def _post() -> dict:
            async with ollama_client(timeout=90) as client:
                r = await client.post(
                    f"{host.url}/api/chat",
                    json=curator_payload(
                        [{"role": "system", "content": _PROTECTION_SYSTEM},
                         {"role": "user", "content": prompt}],
                        temperature=0.1, num_predict=700, host=host))
            r.raise_for_status()
            return r.json()
        try:
            data = await lp.background_curator_call("protection check", _post, quiet_s=3,
                                                    role="chat")
            return strip_think_tags((data.get("message") or {}).get("content", "").strip())
        except Exception as e:
            logger.error("💥 [PROTECTION CHECK ERROR] (curator): %s: %s",
                         type(e).__name__, e or "(no message)")
            return None

    try:
        await lp.make_room_for_summarizer()
    except Exception as e:
        logger.warning("[protection] curator priority wait failed: %s", e)

    try:
        # Timeout 20s → 90s (Pass 14.13). The summariser runs where
        # enrichment does (on a split install the remote node, next to its queue).
        async with ollama_client(timeout=90) as client:
            r = await client.post(
                f"{ollama_for("enrich")}/api/chat",
                json={
                    "model": settings.SUMMARIZER_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": False,
                    "keep_alive": SUMMARIZER_KEEP_ALIVE,
                    **ollama_options(temperature=0.1, num_predict=700),
                },
            )
        if r.status_code != 200:
             return None

        return strip_think_tags(r.json().get("message", {}).get("content", "").strip())
    except Exception as e:
        logger.error(
            "💥 [PROTECTION CHECK ERROR]: %s: %s",
            type(e).__name__, e or "(no message)",
        )
    return None


# Positive pre-gate for the protection scanner. The scanner exists to catch a
# DECISIVE keep directive in the user's own words; without a keep cue (or a
# bare yes answering a question about the anchored title) there is nothing
# for it to find, and "thanks!" / "lol fair" / "I liked season one" each cost
# a 700-token LLM call — on the 24 GB card, also the curator's residency.
_KEEP_CUES = re.compile(
    r"\b(?:keep(?:ing|s)?|kept|stays?|staying|protect\w*|retain\w*|hold(?:ing)? on to"
    r"|hang(?:ing)? on to|not (?:getting rid|deleting|removing|letting (?:it|this) go)"
    r"|don'?t (?:delete|remove|touch|cut)|do not (?:delete|remove|touch|cut)"
    r"|leave (?:it|this|them)|override|my call|veto|save (?:it|this)|spare (?:it|this)"
    r"|never (?:delete|remove)|hands off|not done with|still (?:watching|want)"
    r"|behalt\w*|bleib\w*|schütz\w*|nicht lösch\w*|lass(?:en)? (?:wir )?(?:es|ihn|sie|das)"
    r"|lösch\w*\s+(?:\S+\s+){0,4}?nicht|auf keinen fall|blo(?:ß|ss) nicht|finger weg"
    r"|nicht (?:weg|entfern\w*|raus)|hände weg)\b", re.I)
_AFFIRM_ONLY = re.compile(
    r"^\s*(?:yes|yeah|yep|yup|sure|agreed|deal|exactly|fine|ok(?:ay)?|ja|jo|jep|genau"
    r"|einverstanden|passt)\b[\s.!]*$", re.I)


# Log-only: the pre-gate below decides
# nothing yet, it only logs the turns it WOULD have skipped. A missed keep
# costs a protection; the spared call is not worth that until the log shows
# the cues catch every real keep. Set True to let it skip.
PROTECTION_PREGATE_ENFORCED = False


def protection_gate(user_message: str, anchor_title: Optional[str] = None, *,
                    log: bool = True) -> bool:
    """Whether the post-turn protection check runs for this turn."""
    if protection_worth_checking(user_message, anchor_title):
        return True
    if log:
        logger.info("[protection] pre-gate %s - no keep cue in %r",
                    "skipped the check" if PROTECTION_PREGATE_ENFORCED
                    else "would skip it (log-only)", (user_message or "")[:80])
    return not PROTECTION_PREGATE_ENFORCED


def protection_worth_checking(user_message: str, anchor_title: Optional[str] = None) -> bool:
    """True when the user's OWN words could hold a keep directive: a keep cue
    anywhere, or a bare affirmative inside a thread anchored on a title (the
    "Shall we keep it?" → "yes" case, where the subject is the anchor)."""
    msg = (user_message or "").strip()
    if not msg:
        return False
    if _KEEP_CUES.search(msg):
        return True
    return bool(anchor_title) and bool(_AFFIRM_ONLY.match(msg))


def _check_protection_pre_gate(user_message: str) -> bool:
    """
    Deterministic pre-gate: an information request is never a directive.
    "tell me all you know about it" can fire PROTECT twice in a row — the
    8B classifier read the ASSISTANT's "we've already aligned on its value"
    from the recent-turns block as a settled keep. No keep-verb in the
    user's own words + question shape -> skip the classifier entirely.
    """
    _msg = (user_message or "").strip().lower()
    _keep_verbs = ("keep", "behalt", "stays", "bleibt", "protect", "schütz",
                   "nicht löschen", "don't delete", "dont delete",
                   "do not delete", "hände weg")
    if not any(v in _msg for v in _keep_verbs):
        _info_starts = ("tell me", "what", "why", "how", "who", "when",
                        "give me", "show me", "explain", "erzähl", "was ",
                        "wie ", "warum", "wer ", "kennst", "zeig")
        if (_msg.endswith("?")
                or any(_msg.startswith(s) for s in _info_starts)
                or any(f" {s}" in _msg[:48] for s in _info_starts)):
            logger.debug("[protection] info-request pre-gate — NO_ACTION for %r",
                         user_message[:60])
            return True
    return False


# Per-turn ceiling on protections one classifier reply may apply. A real
# user names one title, occasionally two or three ("keep X and Y"); a reply
# listing a dozen is a runaway model or injected text.
_MAX_PROTECT_ACTIONS_PER_TURN = 3


def _ground_protection_actions(
    llm_output: str,
    user_message: str,
    anchor_title: Optional[str],
) -> str:
    """Keep only PROTECT_MEDIA lines whose TITLE the USER actually meant.

    The classifier is a small model whose prompt also carries curator
    replies and recent turns — text built from third-party metadata
    (synopses, reviews). Every line it emits protects a title, closes its
    deletion proposals and may add it to the plex.tv watchlist, so a title
    planted in that text must not become an action. A title is grounded
    when it is the discussion's anchor (the "keep it" pronoun case) or
    occurs, as whole words, in the user's OWN message (the free-chat "keep
    Series AW" case) — both compared via normalize_title (case,
    punctuation, trailing "(year)"). Anchor matches are rewritten to the
    anchor's exact spelling so the DB title lookups hit. Capped at
    _MAX_PROTECT_ACTIONS_PER_TURN. Non-action lines pass through."""
    from src.services.library_memory import normalize_title

    anchor_norm = normalize_title(anchor_title) if anchor_title else ""
    msg_norm = f" {normalize_title(user_message)} "
    kept, accepted, seen = [], 0, set()
    for raw in (llm_output or "").split("\n"):
        line = raw.strip()
        if not line.startswith("ACTION: PROTECT_MEDIA"):
            kept.append(raw)
            continue
        parts = _split_action_line(line)
        title = parts[1].replace("TITLE:", "").strip() if len(parts) > 1 else ""
        t_norm = normalize_title(title)
        if not t_norm:
            continue
        if anchor_norm and t_norm == anchor_norm:
            parts[1] = f" TITLE: {anchor_title} "
        elif f" {t_norm} " not in msg_norm:
            logger.warning(
                "[protection] dropping ungrounded PROTECT_MEDIA for %r — not the "
                "anchor (%r) and not in the user's message", title, anchor_title)
            continue
        if t_norm in seen:
            continue
        if accepted >= _MAX_PROTECT_ACTIONS_PER_TURN:
            logger.warning("[protection] per-turn cap (%d) reached — dropping %r",
                           _MAX_PROTECT_ACTIONS_PER_TURN, title)
            continue
        seen.add(t_norm)
        accepted += 1
        kept.append("|".join(parts))
    return "\n".join(kept)


async def detect_and_handle_protection(
    user_id: int,
    user_message: str,
    assistant_response: str,
    anchor_title: Optional[str] = None,
    anchor_category: Optional[str] = None,
    thread_id: Optional[str] = None,
) -> Optional[str]:
    """
    Ask the summarizer model whether the user wants to protect a title from
    deletion — and, when they do, HOW the keep was reached (Pass 66).

    Pass 23: ``anchor_title`` is the title currently being discussed in the
    chat thread (e.g. the deletion-proposal target). When the user says
    "I'm keeping it" / "we are keeping this show" without naming the title,
    the anchor resolves the pronoun.

    Pass 66 (override logging): the detector no longer treats "the curator is
    still arguing for deletion" as an automatic NO_ACTION. That conflated two
    very different situations:
      * the USER is still arguing (rhetorical, reframing, "hear me out") —
        genuinely unsettled, still NO_ACTION;
      * the user has DECISIVELY settled on keep while the curator never
        conceded — that is not an open negotiation, it is an OVERRIDE, and
        recording it is the whole point of this feature.
    So protect-vs-no-action now hinges on whether the USER issued a decisive
    keep-directive; the curator's stance only decides whether the keep is
    logged as ``consensus`` or ``override``. ``thread_id`` lets us pull the
    last few turns so the classifier judges that with the real back-and-forth
    in view, not one isolated exchange. ``anchor_category`` is threaded
    through to the resolution-log row (state vs history — see
    ``CuratorResolutionLog``).
    """
    if not protection_gate(user_message, anchor_title, log=False):
        logger.debug("[protection] no keep cue in the user's words — NO_ACTION for %r",
                     (user_message or "")[:60])
        return None
    if _check_protection_pre_gate(user_message):
        return None

    logger.info(f"🛡️ [PROTECTION CHECK] Scanning for protection intents (anchor=%r)...", anchor_title)

    recent_block = (await run_read(_fetch_recent_thread_turns, user_id, thread_id)
                    if thread_id else "")
    prompt = _build_protection_prompt(user_message, assistant_response, anchor_title, recent_block)

    llm_output = await _call_protection_classifier(prompt)
    if not llm_output:
        return None
    llm_output = _ground_protection_actions(llm_output, user_message, anchor_title)

    # Pass 79: user-side delete-intent VETO. Symmetric to the Pass-50
    # curator-side backstop. If the user's message contains an explicit
    # delete-intent token AND the classifier still emitted PROTECT_MEDIA,
    # the classification is wrong — the user is agreeing to delete, not
    # asking to keep. Failure shape: user writes "no,
    # away with it already", LLM returns PROTECT_MEDIA + override, deletion
    # proposal gets auto-rejected. With this veto, the bogus PROTECT is
    # dropped before ``handle_protection_intent`` writes any row.
    if "ACTION: PROTECT_MEDIA" in llm_output:
        if _user_delete_intent(user_message):
            logger.info(
                "[protection] user_message has explicit delete-intent — "
                "vetoing PROTECT_MEDIA (anchor=%r). Snippet: %r",
                anchor_title, (user_message or "")[:120],
            )
            return None

    # Pass 66: the Pass 50 guard is repurposed. It used to VETO the whole
    # protection when the curator's same-turn reply was a hard delete
    # verdict ("the negotiation isn't resolved"). But a decisive user
    # keep-directive against a curator that just held the delete line is
    # exactly an OVERRIDE — vetoing it would drop the headline case this
    # feature exists to capture. So the guard no longer blocks; it just
    # forces the resolution classification to ``override``: a curator
    # that verdicted "delete" THIS turn demonstrably did not concede, so
    # any "consensus" the classifier emitted for this exchange is wrong.
    # See ``_ASSISTANT_DELETE_STANCE_TOKENS`` for the gated token set.
    assistant_held_delete_line = any(
        tok in (assistant_response or "").lower()
        for tok in _ASSISTANT_DELETE_STANCE_TOKENS
    )

    return await handle_protection_intent(
        user_id, llm_output,
        category=anchor_category,
        assistant_held_delete_line=assistant_held_delete_line,
        thread_id=thread_id,
    )


# ── NEW: DELETION COMMENT ANALYSIS (Replaces Frontend Regex) ─────────────────

def _build_protection_intent_line(
    user_id: int,
    title: str,
    user_reason: str,
) -> str:
    """Build the full ``ACTION: PROTECT_MEDIA | …`` protocol line for
    ``handle_protection_intent``, including the Pass-66 classification
    fields (``RESOLUTION``, ``CURATOR_STANCE``, ``OVERRIDE_REASON``).

    Pass 87b: ``analyze_deletion_comment`` used to pass only the bare
    ``ACTION | TITLE | REASON`` triple, which made it a "synthetic
    caller" per ``handle_protection_intent``'s contract — no
    ``CuratorResolutionLog`` row was written, so card-button Keeps with
    a typed comment never made it into the year-in-review / stats.
    This helper assembles the full protocol so the CRL-write fires.

    Polarity is read from the latest assistant message in the proposal's
    chat thread (same heuristic as Pass 81e's
    ``_latest_curator_stance_for_proposal``):

      REVERSED  in latest curator message → ``consensus``
      otherwise (CONFIRMED, no chat at all, ambiguous) → ``override``
      with reason ``"Card-button keep with comment"``.

    Curator stance text is the latest curator message capped at 200
    chars (CuratorResolutionLog.curator_stance is Text but we keep the
    line readable for the year-in-review template). Falls back to the
    proposal's original pitch when no chat history exists.
    """
    from src.database.models import DeletionProposal, ConversationMessage

    polarity   = None
    stance_txt = ""
    with get_db_session() as db:
        p = (
            db.query(DeletionProposal)
            .filter(
                DeletionProposal.user_id == user_id,
                DeletionProposal.title == title,
                DeletionProposal.status.in_(["pending", "limbo"]),
            )
            .order_by(DeletionProposal.id.desc())
            .first()
        )
        if p:
            stance_txt = (p.reason or "").strip()
            # Same lookup as Pass 81e's helper — latest assistant message
            # in the proposal's discuss thread.
            msg = (
                db.query(ConversationMessage)
                .filter(
                    ConversationMessage.user_id == user_id,
                    ConversationMessage.thread_id == f"deletion_proposal:{p.id}",
                    ConversationMessage.role == "assistant",
                )
                .order_by(ConversationMessage.id.desc())
                .first()
            )
            if msg and (msg.content or "").strip():
                content = msg.content.strip()
                upper = content.upper()
                if "REVERSED" in upper:
                    polarity = "REVERSED"
                elif "CONFIRMED" in upper or "CONFIRM DELETION" in upper:
                    polarity = "CONFIRMED"
                stance_txt = content[:200]

    if polarity == "REVERSED":
        resolution = "consensus"
        override_reason = "-"
    else:
        resolution = "override"
        override_reason = "Card-button keep with comment"

    # Sanitise: the protocol uses ``|`` as a delimiter, so any pipe in the
    # user-typed reason or curator stance would break parts splitting.
    def _strip_pipes(s: str) -> str:
        return (s or "").replace("|", "/").strip()

    return (
        f"ACTION: PROTECT_MEDIA | TITLE: {title}"
        f" | REASON: {_strip_pipes(user_reason)}"
        f" | RESOLUTION: {resolution}"
        f" | CURATOR_STANCE: {_strip_pipes(stance_txt)[:200] or '-'}"
        f" | OVERRIDE_REASON: {override_reason}"
    )


async def analyze_deletion_comment(user_id: int, title: str, comment: str, media_category: str = "show") -> bool:
    logger.info(f"🧠 [COMMENT ANALYSIS] Evaluating note for '{title}'...")

    # Pass 87: short-circuit obvious auto-prefixed comments — no LLM
    # needed when the action is already unambiguous from the prefix
    # alone. Covers all three frontend paths that submit auto-comments:
    #   - ``deleteFromDiscussion()``: exact "Deleted after in-chat discussion"
    #   - ``approveDelete()``: "Deleted: <user reason>"
    #   - ``rejectDelete()``: "Keeping: <user reason>"
    # The Summarizer-LLM call this replaces was the source of the
    # Pass-82e timeout (summarizer cold + curator using VRAM → 20 s
    # httpx.ReadTimeout). Aspect extraction is sacrificed on these
    # paths — but the auto-prefix strings either have no user-typed
    # reason at all (in-chat case) or carry a single short sentence
    # that the LLM rarely got useful aspects from anyway. The Taste-
    # vector / Memory / Protection-intent downstream calls still fire
    # with the minimal payload.
    comment_norm = (comment or "").strip()
    comment_lower = comment_norm.lower()
    short_circuit_action: Optional[str] = None
    short_circuit_reason: str = ""

    if comment_lower == "deleted after in-chat discussion":
        short_circuit_action = "DELETE"
        short_circuit_reason = "User deleted via in-chat discussion thread"
    elif comment_lower.startswith("deleted:"):
        short_circuit_action = "DELETE"
        short_circuit_reason = comment_norm[len("Deleted:"):].strip() or "User deleted"
    elif comment_lower.startswith("keeping:"):
        short_circuit_action = "KEEP"
        short_circuit_reason = comment_norm[len("Keeping:"):].strip() or "User keeping"

    if short_circuit_action:
        is_kept = short_circuit_action == "KEEP"
        logger.info(
            "🧠 [COMMENT ANALYSIS] Short-circuit: prefix-based action=%s "
            "(no Summarizer call) — reason=%r",
            short_circuit_action, short_circuit_reason[:80],
        )
        verb = "decided to keep" if is_kept else "agreed to delete"
        content = f"The user {verb} '{title}'. Reason: {short_circuit_reason}"
        try:
            mem_id = await write_memory(
                user_id=user_id,
                memory_type="explicit_statement" if is_kept else "feedback",
                content=content,
                metadata={"title": title, "source": "deletion_comment"},
                media_category=media_category,
            )
            if mem_id:
                await resolve_memory_conflicts(
                    user_id=user_id,
                    new_memory_id=mem_id,
                    new_content=content,
                    metadata={"title": title},
                )
            await update_taste_profile_from_memory(
                user_id=user_id,
                title=title,
                sentiment="positive" if is_kept else "negative",
                aspects=[],
                reason=short_circuit_reason,
                media_category=media_category,
            )
            if is_kept:
                # Pass 87b: include RESOLUTION + CURATOR_STANCE +
                # OVERRIDE_REASON so handle_protection_intent writes a
                # ``CuratorResolutionLog`` row. Previously the synthetic
                # bare-triple form left card-button Keeps invisible to
                # the year-in-review / stats.
                await handle_protection_intent(
                    user_id,
                    await run_read(_build_protection_intent_line,
                                   user_id, title, short_circuit_reason),
                )
        except Exception as e:
            # Mirror the Pass-82e logger contract — class + safe str.
            logger.error(
                "💥 [COMMENT ANALYSIS ERROR] (short-circuit path): %s: %s",
                type(e).__name__, e or "(no message)",
                exc_info=True,
            )
        return is_kept

    prompt = f"""[MODE: DELETION COMMENT ANALYSIS]
The user left a note on a deletion proposal for '{title}'.
Comment: "{comment}"

Task 1: Determine if the user intends to KEEP or DELETE the item. 
*NOTE: If the user mentions hosting it for someone else, or that someone else watches it, that is ALWAYS a "KEEP" action, even if the user personally dislikes the show.*
Task 2: Translate the core reason into ENGLISH.
Task 3: Extract the genres, themes or qualities of the work the user explicitly likes or dislikes in this comment (e.g., ["sitcom", "dark narrative", "nostalgia"]); never the verdict words themselves ("awful", "boring"); [] when the comment names none.

Output ONLY valid JSON:
{{
  "action": "KEEP" | "DELETE", 
  "reason": "Brief reason in English",
  "sentiment": "positive" | "negative" | "neutral",
  "aspects": ["..."]
}}"""

    try:
        async with ollama_client(timeout=20) as client:
            r = await client.post(
                f"{ollama_for("enrich")}/api/chat",
                json={
                    "model": settings.SUMMARIZER_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": False,
                    "keep_alive": SUMMARIZER_KEEP_ALIVE,
                    "format": _DELETION_COMMENT_SCHEMA,
                    **ollama_options(temperature=0.1, num_predict=700),
                },
            )

        if r.status_code == 200:
            text = r.json().get("message", {}).get("content", "").strip()
            data = parse_llm_json(text)
            is_kept = data.get("action") == "KEEP"
            reason_en = data.get("reason", "")
            sentiment = data.get("sentiment", "positive" if is_kept else "negative")
            aspects = data.get("aspects", [])
            
            # 1. Speichere die Konversation im Episodic Memory
            mem_id = await write_memory(
                user_id=user_id,
                memory_type="explicit_statement" if is_kept else "feedback",
                content=f"The user {'decided to keep' if is_kept else 'agreed to delete'} '{title}'. Reason: {reason_en}",
                metadata={"title": title, "source": "deletion_comment"},
                media_category=media_category,
            )
            
            # 1.5 NEU: Check auf Konflikte mit alten Erinnerungen
            if mem_id:
                await resolve_memory_conflicts(
                    user_id=user_id,
                    new_memory_id=mem_id,
                    new_content=f"The user {'decided to keep' if is_kept else 'agreed to delete'} '{title}'. Reason: {reason_en}",
                    metadata={"title": title}
                )
            
            # 2. NEU: Update den harten Taste-Vektor!
            await update_taste_profile_from_memory(
                user_id=user_id,
                title=title,
                sentiment=sentiment,
                aspects=aspects,
                reason=reason_en,
                media_category=media_category
            )
            
            if is_kept:
                # Pass 87b: same enrichment as the short-circuit branch
                # above — pass the full Pass-66 protocol so the CRL row
                # gets written instead of being silently dropped.
                await handle_protection_intent(
                    user_id,
                    await run_read(_build_protection_intent_line,
                                   user_id, title, reason_en),
                )

            return is_kept

    except Exception as e:
        # Pass 82e: same Pass-14.13 pattern as music_metadata / the
        # MEMORY-EXTRACTION-ERROR branch above — bare ``{e}`` formats to
        # an empty string for httpx timeouts (the most common cause when
        # the summarizer is cold or overloaded), making the log line
        # useless. Include the exception class so the failure mode is
        # identifiable, and ``exc_info=True`` so the traceback shows
        # WHICH step in this long try block actually raised (LLM POST,
        # JSON parse, write_memory, resolve_memory_conflicts, taste
        # vector update, or protection intent — they all sit under this
        # single handler).
        logger.error(
            "💥 [COMMENT ANALYSIS ERROR]: %s: %s",
            type(e).__name__, e or "(no message)",
            exc_info=True,
        )

    return False

async def analyze_recommendation_feedback(
    user_id: int, title: str, category: str, user_msgs: list,
) -> None:
    """Turn the user's verdict from a recommendation-followup thread into an
    ELEVATED-WEIGHT taste signal. Mirrors analyze_deletion_comment's
    summarizer branch minus the KEEP/DELETE action — here the only question
    is: did the recommendation land? Neutral/empty sentiment writes nothing
    (better no signal than noise)."""
    if not user_msgs:
        return
    joined = "\n".join(f"- {m[:400]}" for m in user_msgs[-6:])
    prompt = f"""[MODE: RECOMMENDATION FEEDBACK ANALYSIS]
The curator recommended '{title}' ({category or 'title'}) and the user watched it.
Below are the user's messages from the follow-up conversation.

Task 1: Their overall verdict on THIS title: positive / negative / neutral.
Task 2: The core reason, in ENGLISH, one sentence.
Task 3: Aspects they explicitly liked or disliked (genres, themes, qualities).

Output ONLY valid JSON:
{{"sentiment": "positive" | "negative" | "neutral", "reason": "...", "aspects": ["..."]}}

USER MESSAGES:
{joined}"""
    try:
        # Background 8B call: wait out the user and clear the idle curator
        # first (the extraction that schedules this may have skipped its own
        # LLM call — and with it, this same make-room step).
        from src.services.llm_priority import make_room_for_summarizer
        await make_room_for_summarizer(_POST_TURN_QUIET_S)
    except Exception as e:  # noqa: BLE001 - courtesy yield; the analysis still runs
        logger.warning("[rec-feedback] curator yield failed: %s", e)
    try:
        async with ollama_client(timeout=30) as client:
            r = await client.post(
                f"{ollama_for("enrich")}/api/chat",
                json={
                    "model": settings.SUMMARIZER_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": False,
                    "keep_alive": SUMMARIZER_KEEP_ALIVE,
                    "format": _REC_FEEDBACK_SCHEMA,
                    **ollama_options(temperature=0.1, num_predict=400),
                },
            )
        if r.status_code != 200:
            return
        data = parse_llm_json(r.json().get("message", {}).get("content", "") or "")
        sentiment = (data.get("sentiment") or "").lower()
        if sentiment not in ("positive", "negative"):
            logger.info("[rec-feedback] %r: neutral/unclear verdict — no signal stored.",
                        title)
            return
        reason = data.get("reason") or ""
        aspects = data.get("aspects") or []
        content = (f"The user {'liked' if sentiment == 'positive' else 'disliked'} "
                   f"the recommended title '{title}'. Reason: {reason}")
        mem_id = await write_memory(
            user_id=user_id,
            memory_type="feedback",
            content=content,
            metadata={"title": title, "source": "curatarr_recommendation"},
            media_category=category,
        )
        if mem_id:
            await resolve_memory_conflicts(
                user_id=user_id, new_memory_id=mem_id,
                new_content=content, metadata={"title": title},
            )
            logger.info("🧠 [REC FEEDBACK] %s: %s — %s", title, sentiment, reason[:80])
        # Asymmetric elevation (owner-approved after the feedback-loop
        # review): NEGATIVE verdicts on our own recommendations stay ×2 —
        # they are self-correcting. Positive ones clamp to ×1: the system
        # caused the exposure itself, and amplifying its own hits is the
        # textbook degenerate-feedback-loop pattern (Chaney 2018).
        await update_taste_profile_from_memory(
            user_id=user_id, title=title, sentiment=sentiment,
            aspects=aspects, reason=reason,
            media_category=category or "show",
            weight=2.0 if sentiment == "negative" else 1.0,
            source="curatarr_recommendation",
        )
    except Exception as e:
        logger.error("💥 [REC FEEDBACK ERROR]: %s: %s", type(e).__name__,
                     e or "(no message)")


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