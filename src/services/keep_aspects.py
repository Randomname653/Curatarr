"""
Curatarr — the owner's keep and delete REASONS as typed aspects.

Phase A of docs/MEMORY_ASPECTS_DESIGN.md (2026-12): shadow only. The night
job reads what the owner said - keep-memories, delete reasons, and the
deletion debates whose memory only says "deleted via in-chat discussion" -
asks the curator model for the reasons in it, checks the answer, and stores
one KeepAspect row per reason. The deletion scan then logs what the aspects
WOULD have matched; nothing here touches a score yet.

Why aspects: a keep-memory is one sentence, and matching that sentence
against a synopsis compared two kinds of text. A person, a franchise, a
genre are matched here against data of their own kind instead - the
credits (cast, crew and characters), the Radarr collection or the series
title, the arr genres. Themes and styles are stored and matched later
(Phase C), through the judge.

What the check fixes, measured on the owner's data with the curator model
(100 statements, 2026-12-02): empty values, quality judgements posing as
reasons ("well made", "high quality"), "lacks X" turned into a drop of X,
two names in one person, a role ("lead actor") instead of a name.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from typing import Optional

logger = logging.getLogger(__name__)

KINDS = ("title", "franchise", "person", "theme", "style", "genre", "format", "social")
SCOPES = ("this_title", "franchise", "general")
POLARITIES = ("keep", "drop")
INTENSITIES = ("mild", "clear", "strong")
# Kinds the shadow matcher checks against item data in Phase A.
MATCHED_KINDS = ("title", "franchise", "person", "genre")

_BATCH = 25                 # sources per run; the custodian comes back while more is left
# A long debate gave so many aspects that 450 tokens cut the JSON off, and
# the cut answer read as "model away": the job stopped there for good
# (backup copy, 2026-12-02). Six aspects fit in 700 tokens.
_MAX_ASPECTS = 6
_NUM_PREDICT = 700
_STATEMENT_CHARS = 1500
_DEBATE_TURN_CHARS = 400
_DEBATE_MAX_TURNS = 8

SYSTEM = """You turn one statement of a media-library owner into the REASONS it gives for keeping or dropping media, as typed aspects. Answer JSON only.

One aspect per distinct reason:
- kind:
  "title"     a reason that is about this one title only and carries to no other (a gift, a family tradition, keep it for now, already watched, a plain verdict like "sounds dull")
  "franchise" a franchise, film series, universe or collection, by its name
  "person"    a NAMED actor, director, author, band, artist or a named character. Never a role without a name ("the lead actor")
  "theme"     what works are about: subject, setting, motif (2-6 words)
  "style"     how works are made: tone, humour type, visual style, pacing (2-6 words)
  "genre"     a plain genre (comedy, horror, ecchi, documentary)
  "format"    length, runtime, episode count, short-form, live-action vs animation, concert film
  "social"    who it is watched with or for (partner, friends, household)
- value: the name or phrase in English, without the subject title in it. Never empty.
- scope: "this_title" (only the subject), "franchise" (the subject's franchise), "general" (any title with this aspect)
- polarity: "keep" or "drop"
- intensity: "mild" (likes, prefers, seems), "clear" (values, wants, finds), "strong" (loves, hates, always, never, insists, swearing)
- qualifier: a limit on the reason if the statement gives one ("only the original", "not this version"), else ""

Rules:
- A quality judgement is not a reason: "well made", "high quality", "good story", "great acting", "boring", "bad" alone are kind "title".
- What a title LACKS is a reason for that quality: "lacks suspense" -> theme "suspense", polarity "keep", scope "general".
- One person per aspect: "A and B" are two aspects.
- Do not invent reasons the statement does not give. A question ("is it any good?") is no reason.
- At most 6 aspects: the clearest reasons first.

Also give:
- subject: the title the statement is about, if it names or clearly means one, else ""."""

SCHEMA = {
    "type": "object",
    "properties": {
        "subject": {"type": "string"},
        "aspects": {"type": "array", "maxItems": _MAX_ASPECTS, "items": {
            "type": "object",
            "properties": {"kind": {"type": "string"}, "value": {"type": "string"},
                           "scope": {"type": "string"}, "polarity": {"type": "string"},
                           "intensity": {"type": "string"}, "qualifier": {"type": "string"}},
            "required": ["kind", "value", "scope", "polarity", "intensity", "qualifier"]}},
    },
    "required": ["subject", "aspects"],
}

# Quality words: a general reason made only of these says nothing about
# which other titles it fits (a third of the general style aspects in the
# test were such words).
_VAGUE = {
    "well", "made", "good", "great", "high", "quality", "best", "available", "excellent", "exceptional",
    "story", "storytelling", "acting", "performance", "performances", "brilliant", "masterpiece",
    "technical", "bad", "poor", "boring", "terrible", "awful", "mediocre", "mid", "interesting",
    "uninteresting", "entertaining", "enjoyable", "fun", "nice", "solid", "strong", "weak",
    "lame", "trash", "horrible", "low", "generic", "overall", "experience", "content", "movie",
    "movies", "film", "films", "show", "shows", "series", "title", "titles", "a", "an", "the",
    "and", "of", "it", "very", "really", "so", "too", "quite", "is", "sounds", "looks", "seems",
}
_LACK = re.compile(r"\b(?:lack(?:s|ing)?(?:\s+of)?|without|missing|no)\s+(?:any\s+|the\s+|a\s+)?", re.I)
_NAME_SPLIT = re.compile(r"\s*(?:,|&|\band\b|\bund\b|\+)\s*", re.I)
_ROLE_ONLY = re.compile(r"^(?:the\s+)?(?:lead|main|supporting|secondary)?\s*"
                        r"(?:actor|actress|actors|cast|director|characters?|voice|singer|band|artist)s?$", re.I)


def key(text: str) -> str:
    """Lower-case ASCII words, for comparing names and phrases."""
    s = unicodedata.normalize("NFKD", text or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _enum(value, allowed: tuple, default: str) -> str:
    """``value`` as one of ``allowed``: exact, else by its first four
    letters ("strongly" -> strong, "this title" -> this_title), else
    ``default``."""
    v = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if v in allowed:
        return v
    for a in allowed:
        if len(v) >= 4 and v[:4] == a[:4]:
            return a
    return default


def _vague(value: str) -> bool:
    words = key(value).split()
    return not words or all(w in _VAGUE for w in words)


def _lacked(value: str, statement: str) -> bool:
    """The statement says the title LACKS ``value`` ("lacks suspense"): a
    reason to want that quality, not to drop it."""
    v = key(value)
    if not v:
        return False
    for m in _LACK.finditer(statement or ""):
        if key(statement[m.end():m.end() + len(value) + 40]).startswith(v):
            return True
    return False


def validate(parsed, statement: str) -> list[dict]:
    """The model's aspects, checked. Pure: no database."""
    out: list[dict] = []
    for a in ((parsed or {}).get("aspects") or []) if isinstance(parsed, dict) else []:
        if not isinstance(a, dict):
            continue
        kind = _enum(a.get("kind"), KINDS, "")
        value = " ".join(str(a.get("value") or "").split())[:200]
        if not kind or not value:
            continue                                   # empty: says nothing
        scope = _enum(a.get("scope"), SCOPES, "this_title")
        polarity = _enum(a.get("polarity"), POLARITIES, "keep")
        intensity = _enum(a.get("intensity"), INTENSITIES, "clear")
        qualifier = " ".join(str(a.get("qualifier") or "").split())[:120] or None
        if kind in ("style", "theme") and scope != "this_title" and _vague(value):
            kind, scope = "title", "this_title"        # a quality word, not a reason
        if polarity == "drop" and kind in ("theme", "style") and _lacked(value, statement):
            polarity, scope = "keep", "general"        # "lacks X" = wants X
        values = [value]
        if kind == "person":
            if _ROLE_ONLY.match(value):
                continue                               # a role without a name
            values = [v for v in _NAME_SPLIT.split(value) if v.strip()]
        if kind == "franchise" and scope == "this_title":
            scope = "franchise"
        for v in values:
            out.append({"kind": kind, "value": v.strip(), "scope": scope, "polarity": polarity,
                        "intensity": intensity, "qualifier": qualifier})
    # the same aspect twice in one statement counts once
    seen, unique = set(), []
    for a in out:
        k = (a["kind"], key(a["value"]), a["polarity"])
        if k not in seen:
            seen.add(k)
            unique.append(a)
    return unique


# ── what is still to read ────────────────────────────────────────────────────

_PLAIN_DELETE = ("user deleted via", "deleted via", "deleted after", "deleted following",
                 "removed following", "already discussed", "user agreed")


def _reason_of(content: str) -> str:
    m = re.search(r"Reason:\s*(.*)$", content or "", re.S)
    return (m.group(1).strip() if m else "").strip()


def pending_sources(limit: int = _BATCH) -> list[dict]:
    """Statements no aspect row exists for yet, oldest first:
    keep-leaning memories, delete reasons with their own text, and the
    deletion debates (the owner's own turns). Blocking: run_read."""
    from src.database.connection import get_db_session
    from src.database.models import (ConversationMessage as M, CuratorResolutionLog as L,
                                     EpisodicMemory as E, KeepAspect as K)
    from src.services.episodic_memory import (_CONSIDERATION_NEGATIVE_RE as NEG,
                                              _CONSIDERATION_POSITIVE_RE as POS, _is_superseded)
    out: list[dict] = []
    with get_db_session() as db:
        done_mem = {i for (i,) in db.query(K.source_id).filter(K.source_kind == "memory").distinct()}
        done_deb = {i for (i,) in db.query(K.source_id).filter(K.source_kind == "debate").distinct()}
        for mid, uid, mtype, content, md, cat in (
                db.query(E.id, E.user_id, E.memory_type, E.content, E.metadata_json, E.media_category)
                .order_by(E.id)):
            if len(out) >= limit:
                break
            if mid in done_mem or _is_superseded(md):
                continue
            text = content or ""
            reason = _reason_of(text)
            keepish = bool(POS.search(text)) and not NEG.search(text)
            told_why = mtype == "feedback" and reason and not reason.lower().startswith(_PLAIN_DELETE)
            if not (keepish or told_why):
                continue
            try:
                subject = (json.loads(md or "{}") or {}).get("title") or ""
            except (TypeError, ValueError):
                subject = ""
            out.append({"source_kind": "memory", "source_id": mid, "user_id": uid,
                        "subject": subject, "category": cat, "statement": text[:_STATEMENT_CHARS]})
        for rid, uid, title, cat, outcome, tid in (
                db.query(L.id, L.user_id, L.title, L.category, L.outcome, L.thread_id)
                .filter(L.thread_id.isnot(None)).order_by(L.id)):
            if len(out) >= limit:
                break
            if rid in done_deb:
                continue
            said = [(c or "").strip()[:_DEBATE_TURN_CHARS] for (c,) in
                    db.query(M.content).filter(M.user_id == uid, M.thread_id == tid, M.role == "user")
                    .order_by(M.id).limit(_DEBATE_MAX_TURNS)]
            said = [s for s in said if s]
            if not said:
                db_mark = {"source_kind": "debate", "source_id": rid, "user_id": uid,
                           "subject": title, "category": cat, "statement": ""}
                out.append(db_mark)               # nothing said: marked, never asked
                continue
            verb = "deleted" if outcome == "deleted" else "kept"
            text = (f"The owner {verb} '{title}' after a discussion. The owner's own words: "
                    + " / ".join(said))
            out.append({"source_kind": "debate", "source_id": rid, "user_id": uid,
                        "subject": title, "category": cat, "statement": text[:_STATEMENT_CHARS]})
    return out


def store(source: dict, aspects: list[dict]) -> int:
    """One row per aspect, or one "none" row when the statement gave none.
    Blocking: run_write."""
    from src.database.connection import get_db_session
    from src.database.models import KeepAspect
    rows = aspects or [{"kind": "none", "value": "", "scope": "this_title", "polarity": "keep",
                        "intensity": "clear", "qualifier": None}]
    with get_db_session() as db:
        for a in rows:
            db.add(KeepAspect(
                user_id=source["user_id"], source_kind=source["source_kind"],
                source_id=source["source_id"], kind=a["kind"], value=a["value"][:256],
                scope=a["scope"], polarity=a["polarity"], intensity=a["intensity"],
                qualifier=a.get("qualifier"), subject_title=(source.get("subject") or None),
                category=source.get("category")))
        db.commit()
    return len(aspects)


async def extract(statement: str, subject: str = "", category: Optional[str] = None) -> Optional[list]:
    """The checked aspects of one statement; None when the model could not
    be asked (the source stays pending). An answer that cannot be read is
    [] - the statement is marked as read, so one odd answer never holds the
    whole queue."""
    from src.services.curator_principles import _curator_json
    user = (f"Category: {category or 'any'}\nStored title: {subject or '(none)'}\n"
            f"Statement: {statement}")
    try:
        parsed = await _curator_json(SYSTEM, user, SCHEMA, num_predict=_NUM_PREDICT)
    except ValueError as e:                        # json: a cut or broken answer
        logger.warning("[aspects] unreadable answer, statement marked as read: %s", e)
        return []
    except Exception as e:  # noqa: BLE001 - the gate refused or the model is away: next run
        logger.info("[aspects] not asked this run: %s", e)
        return None
    if not isinstance(parsed, dict):
        logger.warning("[aspects] unreadable answer, statement marked as read")
        return []
    return validate(parsed, statement)[:_MAX_ASPECTS]


async def run_keep_reasons(task=None) -> bool:
    """The custodian job: read the next batch of statements. True when
    nothing is left."""
    from src.database.runner import run_read, run_write
    from src.services.task_monitor import task_monitor
    sources = await run_read(pending_sources, _BATCH)
    got = asked = 0
    for i, src in enumerate(sources):
        if task is not None:
            task_monitor.update(task, processed=i, total=len(sources),
                                message="Reading your keep and delete reasons…")
        if not src["statement"]:
            await run_write(store, src, [])
            continue
        aspects = await extract(src["statement"], src.get("subject") or "", src.get("category"))
        if aspects is None:
            break                                  # the model is not available: try later
        asked += 1
        got += await run_write(store, src, aspects)
    if sources:
        logger.info("[aspects] read %d statement(s), %d aspect(s)", asked, got)
    left = await run_read(pending_sources, 1)
    return not left


# ── shadow matching (Phase A: logged, never scored) ──────────────────────────

def consolidated(user_id: int, category: Optional[str] = None) -> list[dict]:
    """The active aspects of one user, one entry per (kind, value, polarity),
    with how many statements gave it and its strongest intensity. Blocking."""
    from src.database.connection import get_db_session
    from src.database.models import KeepAspect as K
    groups: dict = {}
    rank = {i: n for n, i in enumerate(INTENSITIES)}
    with get_db_session() as db:
        q = db.query(K).filter(K.user_id == user_id, K.status == "active", K.kind != "none")
        if category:
            q = q.filter((K.category == category) | (K.category.is_(None)))
        rows = list(q)
        # "I don't like these, but I don't live here alone": a household
        # reason in the same statement keeps its drops to their own title
        # (a franchise drop like that came out of the dry run, 2026-12-02).
        household = {(a.source_kind, a.source_id) for a in rows
                     if a.kind == "social" and a.polarity == "keep"}
        for a in rows:
            scope = a.scope
            if a.polarity == "drop" and (a.source_kind, a.source_id) in household:
                scope = "this_title"
            k = (a.kind, key(a.value), a.polarity)
            g = groups.setdefault(k, {"kind": a.kind, "value": a.value, "polarity": a.polarity,
                                      "scope": scope, "intensity": a.intensity, "support": 0,
                                      "subjects": set(), "qualifiers": set()})
            g["support"] += 1
            if rank.get(a.intensity, 1) > rank.get(g["intensity"], 1):
                g["intensity"] = a.intensity
            if scope == "general" or (scope == "franchise" and g["scope"] == "this_title"):
                g["scope"] = scope
            if a.subject_title:
                g["subjects"].add(a.subject_title)
            if a.qualifier:
                g["qualifiers"].add(a.qualifier)
    return list(groups.values())


def _people(db, items: list) -> dict:
    """{item index: set of name keys (people and characters)} from the
    credits index, by the item's TMDB id (AniList for anime)."""
    from src.database.models import MediaCredit, MediaWork
    want: dict = {}
    for i, it in enumerate(items):
        for src, field in (("anilist", "anilist_id"), ("tmdb", "tmdb_id")):
            if it.get(field):
                want.setdefault((src, str(it[field])), []).append(i)
    out: dict = {}
    if not want:
        return out
    for src in ("tmdb", "anilist"):
        ids = [w for s, w in want if s == src]
        for chunk in (ids[n:n + 400] for n in range(0, len(ids), 400)):
            works = {w.id: w.work_id for w in db.query(MediaWork.id, MediaWork.work_id)
                     .filter(MediaWork.id_source == src, MediaWork.work_id.in_(chunk))}
            if not works:
                continue
            for ref, nk, ch in (db.query(MediaCredit.work_ref, MediaCredit.name_key, MediaCredit.character)
                                .filter(MediaCredit.work_ref.in_(list(works)))):
                for i in want.get((src, works[ref]), []):
                    s = out.setdefault(i, set())
                    s.add(nk)
                    if ch:
                        s.add(key(ch))
    return out


# Guards, from the dry run on a backup copy (2026-12-02): a genre named for
# ONE title spread to whole genres - "keep anime" reached 2,073 of 2,440
# anime, "drop comedy" 1,231, "keep action" 172 shows - and "documentary"
# came out once to keep and once to drop.
# A genre counts only when two or more statements give it, or one strong
# statement does; the category's own name is no genre in it; an aspect
# given both ways cancels; and nothing that reaches more than
# BROAD_SHARE of the titles at hand counts at all (it says nothing about
# THIS title).
BROAD_SHARE = 0.10
_CATEGORY_WORDS = {"anime": {"anime", "animation", "japanese animation"},
                   "show": {"tv", "series", "tv series", "anime"}, "movie": {"movie", "film", "anime"}}


def usable(aspects: list, category: Optional[str]) -> list:
    """The consolidated aspects the matcher may use. Pure."""
    by = {}
    for a in aspects:
        by.setdefault((a["kind"], key(a["value"])), set()).add(a["polarity"])
    out = []
    for a in aspects:
        k = key(a["value"])
        if len(by[(a["kind"], k)]) > 1:
            continue                                   # given both ways: cancels
        if a["kind"] == "genre":
            if k in _CATEGORY_WORDS.get(category or "", set()):
                continue
            if a["support"] < 2 and a["intensity"] != "strong":
                continue
        out.append(a)
    return out


def shadow_matches(user_id: int, category: Optional[str], items: list) -> dict:
    """{item index: [aspect, ...]} for the identity-grade kinds and genre.
    Blocking (credits lookups): run_read."""
    from src.database.connection import get_db_session
    aspects = usable([a for a in consolidated(user_id, category) if a["kind"] in MATCHED_KINDS], category)
    if not aspects or not items:
        return {}
    titles = [key(it.get("title") or "") for it in items]
    coll_of_title = {t: it.get("collection_id") for t, it in zip(titles, items) if it.get("collection_id")}
    people: dict = {}
    if any(a["kind"] == "person" for a in aspects):
        with get_db_session() as db:
            people = _people(db, items)
    out: dict = {}
    for a in aspects:
        v = key(a["value"])
        subj_colls = {coll_of_title.get(key(s)) for s in a["subjects"]} - {None}
        reached = []
        own = {key(s) for s in a["subjects"]}
        for i, it in enumerate(items):
            hit = False
            if a["scope"] == "this_title" and titles[i] not in own:
                continue                               # said about one title: that title only
            if a["kind"] == "title":
                hit = titles[i] in own
            elif a["kind"] == "franchise":
                coll = it.get("collection_id")
                cname = key(it.get("collection") or "")
                hit = bool((coll and coll in subj_colls) or (len(v) >= 4 and v in cname)
                           or (len(v) >= 4 and not coll and titles[i].startswith(v)))
            elif a["kind"] == "person":
                hit = v in people.get(i, ())
            elif a["kind"] == "genre":
                hit = v in {key(g) for g in str(it.get("genres") or "").split(",")}
            if hit:
                reached.append(i)
        # a title reason reaches its own title, however few items there are
        if a["kind"] != "title" and len(items) >= 20 and len(reached) > BROAD_SHARE * len(items):
            continue                                   # too broad to say anything about one title
        for i in reached:
            out.setdefault(i, []).append(a)
    return out


async def log_shadow(user_id: int, category: Optional[str], candidates: list) -> None:
    """One log line per scan: what the aspects WOULD have done to this
    ranking. Never raises, never scores."""
    from src.database.runner import run_read
    try:
        items = [c.get("item") or {} for c in candidates]
        hits = await run_read(shadow_matches, user_id, category, items)
    except Exception as e:  # noqa: BLE001 - shadow only: a failure costs a log line
        logger.warning("[aspects] shadow match failed for %s: %s", category, e)
        return
    if not hits:
        logger.info("[aspects] shadow %s: no aspect matches %d candidate(s)", category, len(candidates))
        return
    keep = sum(1 for v in hits.values() if any(a["polarity"] == "keep" for a in v))
    drop = sum(1 for v in hits.values() if any(a["polarity"] == "drop" for a in v))
    kinds: dict = {}
    for v in hits.values():
        for a in v:
            kinds[a["kind"]] = kinds.get(a["kind"], 0) + 1
    sample = "; ".join(
        f"{(candidates[i].get('item') or {}).get('title')!r} <- "
        + ", ".join(f"{a['polarity']} {a['kind']} {a['value']!r}" for a in v[:2])
        for i, v in list(hits.items())[:6])
    logger.info("[aspects] shadow %s: %d of %d candidate(s) touched (%d keep, %d drop; %s). %s",
                category, len(hits), len(candidates), keep, drop,
                ", ".join(f"{k} {n}" for k, n in sorted(kinds.items())), sample)
