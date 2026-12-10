"""
Curatarr — enrichment state: the ONE vocabulary for "how far is this item".

Before this module three places classified an EnrichmentStatus row three
different ways (a SQL CASE in the since-removed /library/breakdown, an if-chain in
kb_overview, ad-hoc string tests in the producer) and none of them agreed:
the KB tile reported a fresh not-found sentinel as "enriched" while its
3-day cache entry was live, and "Not found" rows as "retry queued".

Everything here is pure and import-light so the router, the KB overview,
the producer and the tests can share it without cycles:

  * ``classify_enrichment_row``  — status-derived state FIRST, cache
    liveness only for the enriched branch.
  * ``STATE_DEFINITIONS``        — label / explainer / next step per state;
    served to the frontend so the UI never carries its own copy.
  * backoff                       — attempt counter → next retry (SoulSync's
    ``wishlist_backoff`` shape, MIT): two free tries, then 3 → 6 → 12 → 24
    days, capped at 30 days, forever (owner decision: never give up).
  * ``TRANSIENT``                 — the falsy marker a fetcher returns when the
    upstream was unavailable (429 / 5xx / network), so a wave of API trouble
    is never written down as "this title does not exist".
  * ``open_reason``               — one sentence that says WHY an item is
    still open, built from the persisted per-source evidence.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Any, Optional

from src.services.i18n import joined, spec, t, word

# ── transient marker ──────────────────────────────────────────────────────────

class TransientMiss(dict):
    """Falsy, empty, identity-checked. Fetchers return the ``TRANSIENT``
    singleton instead of ``None`` when the API did not answer properly.
    Legacy callers that test truthiness (``if raw:``) see exactly what they
    saw before; ``_merge_source_into_raw`` checks identity and stamps the
    source ``"transient"`` instead of ``"miss"``."""
    __slots__ = ()

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "<TRANSIENT>"


TRANSIENT = TransientMiss()

# ── error-string vocabulary (EnrichmentStatus.error) ─────────────────────────

NOT_FOUND_PREFIX = "Not found"
IGNORED_ERROR = "ignored by owner"
PROCESSING_FAILED_ERROR = "Processing failed"
RULE_BASED_ERROR = "rule_based — LLM upgrade pending"

REASON_NO_SOURCE = "no_source_data"     # every consulted source missed
REASON_YEAR = "year_mismatch"           # found a same-named work, wrong year
REASON_LOW_CONFIDENCE = "low_confidence"  # title-search hit too far off
NOT_FOUND_REASONS = (REASON_NO_SOURCE, REASON_YEAR, REASON_LOW_CONFIDENCE)


def not_found_error(reason: Optional[str] = None) -> str:
    reason = reason if reason in NOT_FOUND_REASONS else REASON_NO_SOURCE
    return f"{NOT_FOUND_PREFIX}: {reason}"


def is_not_found_error(error: Optional[str]) -> bool:
    return (error or "").strip().lower().startswith(NOT_FOUND_PREFIX.lower())


def not_found_reason(error: Optional[str]) -> Optional[str]:
    """Reason code behind a not-found error string. Legacy rows carry
    ``"Not found in metadata APIs"`` → ``no_source_data``."""
    if not is_not_found_error(error):
        return None
    tail = (error or "").split(":", 1)
    if len(tail) == 2 and tail[1].strip() in NOT_FOUND_REASONS:
        return tail[1].strip()
    return REASON_NO_SOURCE


# ── backoff (SoulSync core/video/wishlist_backoff.py shape, MIT) ─────────────

FREE_ATTEMPTS = 2        # attempts 1-2: due again on the very next run
BASE_DELAY_DAYS = 3.0    # attempt 3 waits 3 d, then 6, 12, 24 …
MAX_DELAY_DAYS = 30.0    # … capped at 30 d, forever (never give up)


def retry_delay_days(attempts: int) -> float:
    """Days to wait after the ``attempts``-th miss. 0 while inside the free
    attempts; doubles from BASE_DELAY_DAYS afterwards; capped."""
    attempts = int(attempts or 0)
    if attempts <= FREE_ATTEMPTS:
        return 0.0
    return float(min(MAX_DELAY_DAYS, BASE_DELAY_DAYS * (2 ** (attempts - FREE_ATTEMPTS - 1))))


def next_retry_at(attempts: int, now: Optional[datetime] = None) -> Optional[datetime]:
    """When the item becomes due again; ``None`` = due on the next run."""
    delay = retry_delay_days(attempts)
    if delay <= 0:
        return None
    return (now or datetime.utcnow()) + timedelta(days=delay)


def sentinel_cache_days(attempts: int) -> int:
    """Cache TTL for a not-found sentinel — never shorter than the retry
    wait, so the cache and the DB row agree on when the item is due."""
    return max(3, int(math.ceil(retry_delay_days(attempts))))


def due_clause(model, now: Optional[datetime] = None):
    """SQLAlchemy predicate: the row is due for another attempt. Mirrors
    ``is_due`` so the scheduler filters in SQL instead of in Python."""
    from sqlalchemy import or_
    now = now or datetime.utcnow()
    return or_(model.next_retry_at.is_(None), model.next_retry_at <= now)


def is_due(next_retry: Optional[datetime], now: Optional[datetime] = None) -> bool:
    return next_retry is None or next_retry <= (now or datetime.utcnow())


# ── states ────────────────────────────────────────────────────────────────────

STATES = (
    "enriched", "enriched_provisional", "credit", "enriched_dead",
    "rule_based", "awaiting_llm",
    "retry_due", "not_found",
    "queued", "processing_error",
    "ignored", "never_processed",
)

# The states that count as "done" for a percentage.
DONE_STATES = ("enriched", "enriched_provisional")

# label / explainer / next_step per state, from the dictionaries
# (kb.state.<state>.*): the Knowledge Base page reads them by key in the
# UI's language; this English copy is for the server's own readers.
STATE_DEFINITIONS: dict[str, dict[str, str]] = {
    s: {part: t(f"kb.state.{s}.{part}") for part in ("label", "explainer", "next_step")} for s in STATES}

assert tuple(STATE_DEFINITIONS) == STATES, "STATE_DEFINITIONS must list every state in order"


def classify_enrichment_row(row: Any, has_live_cache: Optional[bool] = None,
                            now: Optional[datetime] = None) -> str:
    """Map one EnrichmentStatus row (or any object with ``enriched``,
    ``error``, ``provisional``, ``next_retry_at``) to exactly one state.

    Status-derived states come FIRST; cache liveness is consulted only for
    the enriched branch. This is what stops a live not-found sentinel from
    reading as "enriched" (the fresh-miss bug). ``has_live_cache=None``
    means the caller has no cache information (SQL-only callers) — then an
    enriched row is simply "enriched"."""
    if row is None:
        return "never_processed"
    error = (getattr(row, "error", None) or "").strip()
    el = error.lower()
    if el.startswith("ignored"):
        return "ignored"
    if not getattr(row, "enriched", False):
        return "processing_error" if error else "queued"
    if el.startswith(NOT_FOUND_PREFIX.lower()):
        nra = getattr(row, "next_retry_at", None)
        return "retry_due" if is_due(nra, now) else "not_found"
    if el.startswith("api_cached"):
        return "awaiting_llm"
    if el.startswith("rule_based"):
        return "rule_based"
    if error:
        return "processing_error"
    if has_live_cache is False:
        return "enriched_dead"
    if getattr(row, "provisional", False):
        return "enriched_provisional"
    return "enriched"


# ── why is it still open? ─────────────────────────────────────────────────────

SOURCE_LABELS = {
    "tmdb": "TMDB", "omdb": "OMDb", "anilist": "AniList", "jikan": "MyAnimeList",
    "mb": "MusicBrainz", "lastfm": "Last.fm",
}
CONTEXT_KEY = "_context"   # reserved key inside the sources_state JSON


def parse_sources_state(value: Any) -> dict:
    """``sources_state`` column (JSON text or dict) → dict; never raises."""
    if not value:
        return {}
    if isinstance(value, dict):
        return dict(value)
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def source_outcomes(state: dict) -> dict[str, str]:
    """Per-source status map without the reserved context entry."""
    out = {}
    for src, entry in (state or {}).items():
        if src.startswith("_"):
            continue
        status = entry.get("status") if isinstance(entry, dict) else entry
        if status:
            out[src] = str(status)
    return out


def _day(dt: Optional[datetime]):
    """12 Sep / 12. Sept. - a spec, read in the reader's language."""
    if not isinstance(dt, datetime):
        return "?"
    return spec("kb.why.day", d=dt.day, m=spec(f"common.month_short.{dt.month}"))


def open_reason(error: Optional[str], sources_state: Any = None, *,
                attempt_count: int = 0, next_retry_at: Optional[datetime] = None,
                title: str = "", category: str = "", now: Optional[datetime] = None) -> str:
    """``open_reason_spec`` in English (the log, the server's own readers)."""
    return word(open_reason_spec(error, sources_state, attempt_count=attempt_count,
                                 next_retry_at=next_retry_at, title=title, category=category,
                                 now=now), "en")


def open_reason_spec(error: Optional[str], sources_state: Any = None, *,
                     attempt_count: int = 0, next_retry_at: Optional[datetime] = None,
                     title: str = "", category: str = "", now: Optional[datetime] = None) -> list:
    """ONE sentence a user can act on (SoulSync ``exhausted_reason`` idea):
    which sources said what, what the wrong hit was, how often we tried and
    when the next try is - by key (kb.why.*), read with i18n.word."""
    state = parse_sources_state(sources_state)
    ctx = state.get(CONTEXT_KEY) if isinstance(state.get(CONTEXT_KEY), dict) else {}
    reason = not_found_reason(error)
    if reason is None:
        # Not a not-found row: explain the state itself.
        pseudo = type("R", (), {"enriched": True, "error": error, "provisional": False,
                                "next_retry_at": None})()
        st = classify_enrichment_row(pseudo, now=now) if error else "enriched"
        return [spec(f"kb.state.{st if st in STATE_DEFINITIONS else 'enriched'}.explainer")]

    resolved = ctx.get("resolved") if isinstance(ctx.get("resolved"), dict) else {}
    arr_year = ctx.get("arr_year")
    label_year = f" ({arr_year})" if arr_year else ""
    hit = {"title": resolved.get("title") or "?", "year": resolved.get("year") or "?"}
    parts: list = []
    if reason == REASON_YEAR and resolved:
        parts.append(spec("kb.why.wrong_year", **hit, arr_year=arr_year) if arr_year
                     else spec("kb.why.wrong_year_unknown", **hit))
    elif reason == REASON_LOW_CONFIDENCE and resolved:
        parts.append(spec("kb.why.too_far", **hit, arr_title=title or "?", arr_year=label_year))
    else:
        outcomes = source_outcomes(state)
        said: list = []
        for src, status in outcomes.items():
            key = {"miss": "kb.why.miss", "transient": "kb.why.transient",
                   "skipped": "kb.why.skipped", "ok": "kb.why.thin"}.get(status)
            if key:
                said.append(spec(key, source=SOURCE_LABELS.get(src, src)))
        had = set(ctx.get("had_ids") or [])
        if category in ("movie", "show") and "omdb" not in outcomes and "imdb_id" not in had:
            said.append(spec("kb.why.no_omdb"))
        if not said:
            said.append(spec("kb.why.nobody"))
        parts.append(joined(said, "; "))
    tries = int(attempt_count or 0)
    if tries:
        parts.append(spec("kb.why.tried_next", n=tries, day=_day(next_retry_at))
                     if next_retry_at and not is_due(next_retry_at, now)
                     else spec("kb.why.tried_due", n=tries))
    return [x for part in parts for x in ("·", part)][1:]


# ── match quality (SoulSync: score it, store it, three outcomes) ──────────────

import re as _re
from difflib import SequenceMatcher as _SM

REVIEW_THRESHOLD = 0.8     # below: accepted, but flagged for the owner
REFUSE_THRESHOLD = 0.5     # below (and the year disagrees or is unknown): refused

MATCH_BASES = ("pin", "arr_id", "identity", "title_search")

# Which ids make a resolution id-based (authoritative) per category.
ID_KEYS_BY_CATEGORY = {
    "movie": ("tmdb_id", "imdb_id"),
    "show":  ("tmdb_id", "tvdb_id", "imdb_id"),
    "anime": ("anilist_id", "mal_id", "tvdb_id"),
    "music": ("mbid",),
}

# The source whose hit decides a title-search resolution, per category.
RESOLVING_SOURCE = {
    "movie": ("tmdb", "omdb"), "show": ("tmdb", "omdb"),
    "anime": ("anilist", "jikan"), "music": ("mb", "soulsync", "lastfm"),
}


def normalize_title(s: Optional[str]) -> str:
    return _re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def title_similarity(a: Optional[str], b: Optional[str]) -> float:
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return 0.0
    return _SM(None, na, nb).ratio()


def years_agree(arr_year, hit_year) -> Optional[bool]:
    """True / False when both years are known, None when either is not."""
    try:
        ay, hy = int(arr_year or 0), int(hit_year or 0)
    except (TypeError, ValueError):
        return None
    if not ay or not hy:
        return None
    return abs(ay - hy) <= 1


def match_score(arr_title, arr_year, hit_title, hit_year, alt_titles=()) -> float:
    """0..1 — title similarity (best over the hit's names), nudged by the
    year: agreement (±1 y) adds 0.15, disagreement takes 0.2."""
    best = max([title_similarity(arr_title, t) for t in (hit_title, *alt_titles) if t] or [0.0])
    agree = years_agree(arr_year, hit_year)
    if agree is True:
        best = min(1.0, best + 0.15)
    elif agree is False:
        best = max(0.0, best - 0.2)
    return round(best, 3)


def match_decision(score: float, arr_year=None, hit_year=None) -> str:
    """``accept`` / ``review`` / ``refuse``. No match is better than a wrong
    match — but a same-year hit with an odd name (localised title) is kept
    for review rather than refused."""
    if score >= REVIEW_THRESHOLD:
        return "accept"
    if score >= REFUSE_THRESHOLD:
        return "review"
    return "review" if years_agree(arr_year, hit_year) is True else "refuse"


def resolve_match_basis(category: str, pin: Optional[dict], caller_ids: Optional[dict],
                        resolved_ids: Optional[dict]) -> str:
    """Which authority resolved the entity: the owner's pin, an id the arr
    handed over, an id we resolved ourselves (MediaIdentity / cross-ref),
    or nothing but the title."""
    keys = ID_KEYS_BY_CATEGORY.get(category, ID_KEYS_BY_CATEGORY["movie"])
    if any((pin or {}).get(k) for k in keys):
        return "pin"
    if any((resolved_ids or {}).get(k) for k in keys):
        return "arr_id" if any((caller_ids or {}).get(k) for k in keys) else "identity"
    return "title_search"


_INT_ID_KINDS = ("tmdb_id", "tvdb_id", "anilist_id", "mal_id")


def parse_rejected_ids(value: Any) -> dict[str, set]:
    """Negative pins — ``'[{"tmdb_id": 1}, {"mbid": "x"}]'`` (or the parsed
    list) → ``{"tmdb_id": {1}, "mbid": {"x"}}``. Never raises."""
    if not value:
        return {}
    entries = value
    if isinstance(value, str):
        try:
            entries = json.loads(value)
        except (TypeError, ValueError):
            return {}
    out: dict[str, set] = {}
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        for k, v in e.items():
            if v in (None, ""):
                continue
            if k in _INT_ID_KINDS:
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    continue
            else:
                v = str(v).strip()
            out.setdefault(k, set()).add(v)
    return out


# ── needs attention ───────────────────────────────────────────────────────────

# label / explainer per reason from the dictionaries (kb.attention.<reason>.*),
# the severity here.
_ATTENTION_SEVERITY = {
    "pin_violated": "error",
    "wrong_entity": "error",
    "id_conflict": "error",
    "year_mismatch": "error",
    "low_confidence": "error",
    "needs_review": "warning",
    "not_found_repeatedly": "info",
    "no_external_id": "info",
}
ATTENTION_REASONS: dict[str, dict[str, str]] = {
    r: {"label": t(f"kb.attention.{r}.label"), "severity": severity,
        "explainer": t(f"kb.attention.{r}.explainer")} for r, severity in _ATTENTION_SEVERITY.items()}
ATTENTION_ORDER = tuple(ATTENTION_REASONS)


def attention_reasons(state: str, error: Optional[str], attempt_count: int = 0,
                      match_basis: Optional[str] = None,
                      match_confidence: Optional[float] = None,
                      has_external_id: bool = True, findings=()) -> list[str]:
    """Why an item belongs on the Needs-attention page (empty = it doesn't).
    ``findings``: the item's pending EnrichmentFinding rows (or dicts) — only
    error/warning ones count; info-level data-quality findings stay in the
    findings list."""
    reasons: list[str] = []
    for f in findings or ():
        kind = f.get("kind") if isinstance(f, dict) else getattr(f, "kind", None)
        sev = f.get("severity") if isinstance(f, dict) else getattr(f, "severity", None)
        base = finding_base(kind)
        if base in ATTENTION_REASONS and sev in ("error", "warning") and base not in reasons:
            reasons.append(base)
    if state in ("not_found", "retry_due"):
        r = not_found_reason(error)
        if r in (REASON_YEAR, REASON_LOW_CONFIDENCE):
            reasons.append(r)
        elif int(attempt_count or 0) >= 2:
            reasons.append("not_found_repeatedly")
    if (state in DONE_STATES and match_basis == "title_search"
            and match_confidence is not None and float(match_confidence) < REVIEW_THRESHOLD):
        reasons.append("needs_review")
    if not has_external_id and state not in DONE_STATES and state != "ignored":
        reasons.append("no_external_id")
    return reasons


# ── findings inbox (SoulSync repair_findings contract, MIT) ──────────────────

RESOLVED_GRACE_DAYS = 7      # a fixed finding is not re-raised for a week

# The label is the dictionary's: kb.attention.<kind>.label for the three the
# Needs attention list shares, kb.finding.<kind> for the other two.
FINDING_KINDS: dict[str, dict[str, str]] = {
    "wrong_entity": {"severity": "warning", "auto_requeue": "once"},
    "id_conflict":  {"severity": "warning", "auto_requeue": "once"},
    "pin_violated": {"severity": "error",   "auto_requeue": "never"},
    "zero_rating":  {"severity": "info",    "auto_requeue": "once"},
    "malformed":    {"severity": "info",    "auto_requeue": "once"},
}


def finding_label(base: str) -> dict:
    """A finding kind's name as a spec (read in the reader's language)."""
    return spec(f"kb.attention.{base}.label" if base in ATTENTION_REASONS else f"kb.finding.{base}")


def finding_base(kind: Optional[str]) -> str:
    """``wrong_entity:title`` → ``wrong_entity``."""
    return (kind or "").split(":", 1)[0]


def _parse_detail(value: Any) -> dict:
    return parse_sources_state(value)   # same tolerant JSON-or-dict reader


def _merge_detail(old: Any, new: Optional[dict]) -> str:
    merged = _parse_detail(old)
    merged.update(new or {})
    return json.dumps(merged, default=str, sort_keys=True)


def _fill_identity(row, service, arr_id, category, title) -> None:
    if service and not row.service:
        row.service = service
    if arr_id is not None and row.arr_id is None:
        row.arr_id = arr_id
    if category and not row.category:
        row.category = category
    if title:
        row.title = title


def record_finding(db, *, plex_rating_key: str, kind: str, service: Optional[str] = None,
                   arr_id: Optional[int] = None, category: Optional[str] = None,
                   title: Optional[str] = None, detail: Optional[dict] = None,
                   now: Optional[datetime] = None, supersede: bool = False):
    """Upsert one finding under the recurrence contract. Returns
    ``(row, action)`` with action in created | refreshed | reopened |
    silenced_dismissed | silenced_grace. ``supersede`` forces a re-raise
    when the caller knows the world changed."""
    from src.database.models import EnrichmentFinding as F
    now = now or datetime.utcnow()
    sev = FINDING_KINDS.get(finding_base(kind), {}).get("severity", "info")
    row = db.query(F).filter(F.plex_rating_key == plex_rating_key, F.kind == kind).first()
    if row is None:
        # The app's sessions run with autoflush=False: a finding added earlier
        # in this same session is invisible to the query above, and a second
        # record_finding for the same (key, kind) inserted a duplicate — the
        # audit's IntegrityError on a duplicate finding. Unflushed
        # rows count as existing.
        row = next((o for o in db.new if isinstance(o, F)
                    and o.plex_rating_key == plex_rating_key and o.kind == kind), None)
    if row is None:
        row = F(plex_rating_key=plex_rating_key, kind=kind, service=service, arr_id=arr_id,
                category=category, title=title,
                detail=json.dumps(detail or {}, default=str, sort_keys=True),
                severity=sev, status="pending", first_seen=now, last_seen=now)
        db.add(row)
        return row, "created"
    if row.status == "dismissed" and not supersede:
        row.last_seen = now
        return row, "silenced_dismissed"
    if row.status == "resolved":
        if (not supersede and row.resolved_at
                and row.resolved_at > now - timedelta(days=RESOLVED_GRACE_DAYS)):
            row.last_seen = now
            return row, "silenced_grace"
        row.status, row.resolved_at, row.resolved_by, row.dismissed_at = "pending", None, None, None
        row.last_seen = now
        row.detail = _merge_detail(row.detail, detail)
        _fill_identity(row, service, arr_id, category, title)
        return row, "reopened"
    row.status = "pending"
    row.last_seen = now
    row.detail = _merge_detail(row.detail, detail)
    _fill_identity(row, service, arr_id, category, title)
    return row, "refreshed"


def was_requeued(row) -> bool:
    return bool(_parse_detail(row.detail).get("requeued_at"))


def mark_requeued(row, now: Optional[datetime] = None) -> None:
    row.detail = _merge_detail(row.detail, {"requeued_at": (now or datetime.utcnow()).isoformat() + "Z"})


def unmark_requeued(db, keys) -> int:
    """Take the one automatic requeue back from findings whose requeue never
    happened (the purge or the status flip failed after triage committed).
    Without this the next audit saw "already requeued" and escalated a
    finding the pipeline never got to retry. ``keys`` = [(plex_rating_key,
    kind)]. Returns how many were restored."""
    from src.database.models import EnrichmentFinding as F
    n = 0
    for prk, kind in keys:
        row = db.query(F).filter(F.plex_rating_key == prk, F.kind == kind).first()
        if row is None:
            continue
        d = _parse_detail(row.detail)
        if d.pop("requeued_at", None) is not None:
            row.detail = json.dumps(d, default=str, sort_keys=True)
            n += 1
    return n


def resolve_stale_findings(db, seen: set, kinds, now: Optional[datetime] = None) -> int:
    """Pending findings of the scanned ``kinds`` that this pass did NOT detect
    → resolved ("no longer detected"). ``seen`` = {(plex_rating_key, kind)}."""
    from src.database.models import EnrichmentFinding as F
    now = now or datetime.utcnow()
    n = 0
    for row in db.query(F).filter(F.status == "pending").all():
        if finding_base(row.kind) not in kinds or (row.plex_rating_key, row.kind) in seen:
            continue
        row.status, row.resolved_at, row.resolved_by = "resolved", now, None
        row.note = "no longer detected"
        n += 1
    return n


def resolve_item_findings(db, plex_rating_key: str, now: Optional[datetime] = None,
                          note: str = "settled by the owner", by: Optional[int] = None) -> int:
    """A human settled the item (pin / unpin): its pending findings close."""
    from src.database.models import EnrichmentFinding as F
    now = now or datetime.utcnow()
    n = 0
    for row in db.query(F).filter(F.plex_rating_key == plex_rating_key,
                                  F.status == "pending").all():
        row.status, row.resolved_at, row.resolved_by, row.note = "resolved", now, by, note
        n += 1
    return n


def pending_findings(db, prks=None) -> dict[str, list]:
    """Pending findings grouped by plex_rating_key (optionally only ``prks``)."""
    from src.database.models import EnrichmentFinding as F
    out: dict[str, list] = {}
    q = db.query(F).filter(F.status == "pending")
    if prks is None:
        rows = q.all()
    else:
        prks = list(prks)
        rows = []
        for i in range(0, len(prks), 500):
            rows += q.filter(F.plex_rating_key.in_(prks[i:i + 500])).all()
    for r in rows:
        out.setdefault(r.plex_rating_key, []).append(r)
    return out


def finding_to_dict(row) -> dict:
    base = finding_base(row.kind)
    return {
        "id": row.id, "plex_rating_key": row.plex_rating_key,
        "service": row.service, "arr_id": row.arr_id, "category": row.category, "title": row.title,
        "kind": row.kind, "base": base,
        "label": word(finding_label(base), "en") if base in FINDING_KINDS else base,
        "label_i18n": finding_label(base) if base in FINDING_KINDS else None,
        "severity": row.severity, "status": row.status,
        "detail": _parse_detail(row.detail),
        "first_seen": row.first_seen.isoformat() + "Z" if row.first_seen else None,
        "last_seen": row.last_seen.isoformat() + "Z" if row.last_seen else None,
        "resolved_at": row.resolved_at.isoformat() + "Z" if row.resolved_at else None,
        "dismissed_at": row.dismissed_at.isoformat() + "Z" if row.dismissed_at else None,
        "note": row.note,
    }


# ── walker top-up failures: outage vs. bug ───────────────────────────────────
# The walkers' top-ups caught every exception, logged it at DEBUG and offered
# the title again next pass. Right for an outage, invisible for a bug: the
# reception walker's 2-vs-4 unpacking error failed on every film and show for
# months this way, and the fixed-order walk kept the same rows at the front.
# Outages stay quiet; anything else is logged as the crash it is (with the
# traceback for the first few per walker, so a systematic bug is one line
# per title after that, not a wall).

_TRANSIENT_NAMES = frozenset({"TransientSourceError", "TMDBTransientError",
                              "LastfmTransient", "LastfmBudgetSpent",
                              "TransientFetchError", "TimeoutError",
                              "CancelledError"})
_CRASH_TRACEBACKS: dict[str, int] = {}


def is_transient_error(exc: BaseException) -> bool:
    """A network/outage failure (retry later), as opposed to a bug."""
    try:
        import httpx
        if isinstance(exc, httpx.HTTPError):
            return True
    except ImportError:          # pragma: no cover - httpx is a dependency
        pass
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    return any(c.__name__ in _TRANSIENT_NAMES for c in type(exc).__mro__)


def log_topup_failure(logger, tag: str, title, exc: BaseException) -> None:
    """Log a walker top-up failure at the level it deserves."""
    if is_transient_error(exc):
        logger.debug("%s transient for %r: %s", tag, title, exc)
        return
    n = _CRASH_TRACEBACKS.get(tag, 0)
    _CRASH_TRACEBACKS[tag] = n + 1
    logger.warning("%s top-up crashed for %r: %r", tag, title, exc,
                   exc_info=exc if n < 3 else None)


# ── walker attempt stamps: failing rows go to the back ───────────────────────
# A walker that takes the first ``limit`` unsettled rows in a fixed order
# offers the same failing rows first on every pass. Stamping each attempt
# lets the walker order never-tried rows first, then the least recently
# tried, so one stuck title cannot starve the rest of the queue.

def load_walker_attempts(key: str) -> dict:
    """{row id: ISO time of the last attempt} for one walker ({} when none)."""
    import logging
    try:
        from src.services.app_state import get_state
        data = json.loads(get_state(key) or "{}")
        return data if isinstance(data, dict) else {}
    except Exception as e:
        logging.getLogger(__name__).warning("[walker] %s unreadable - fixed order "
                                            "this pass: %s", key, e)
        return {}


def save_walker_attempts(key: str, attempts: dict, keep=None) -> None:
    """Store the stamps, dropping ids no longer waiting (``keep``)."""
    import logging
    if keep is not None:
        attempts = {k: v for k, v in attempts.items() if k in keep}
    try:
        from src.services.app_state import set_state
        set_state(key, json.dumps(attempts, separators=(",", ":")))
    except Exception as e:
        logging.getLogger(__name__).warning("[walker] could not store %s: %s", key, e)
