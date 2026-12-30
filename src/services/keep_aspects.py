"""
Curatarr — the owner's keep and delete REASONS as typed aspects.

The night job reads what the
owner said - keep-memories, delete reasons, and the deletion debates whose
memory holds no reason of its own - asks the curator model
for the reasons in it, checks the answer, and stores one KeepAspect row per
reason (Phase A). The deletion scan applies the title, franchise, person
and genre reasons to the score - a keep reason down, a delete reason up -
names them under "Why?" with where they were said, and hands them to the
judge as owner signals (Phase B, aspect_points).

Why aspects: a keep-memory is one sentence, and matching that sentence
against a synopsis compared two kinds of text. A person, a franchise, a
genre are matched here against data of their own kind instead - the
credits (cast, crew and characters), the Radarr collection or the series
title, the arr genres. Themes and styles are stored and matched later
(Phase C), through the judge.

What the check fixes, as seen with the curator model on a sample of
statements: empty values, quality judgements posing as
reasons ("well made", "high quality"), "lacks X" turned into a drop of X,
two names in one person, a role ("lead actor") instead of a name.

"Lacks X" is the prompt's job alone: a code rule that turned
every drop after "lacks / without / no" into a keep also turned "glad it
has no gore" into a reason to keep gore. The model made the same mistake
on its own: it took polarity for the title's fate ("Keeping it: no gore"
came out as keep gore). The prompt now defines polarity by the aspect and
keeps the absence out of the value ("no laugh track" -> drop "laugh track").
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Optional
from src.services.i18n import num, spec, word
from src.services.name_script import name_key

logger = logging.getLogger(__name__)

KINDS = ("title", "franchise", "person", "theme", "style", "genre", "format", "social")
SCOPES = ("this_title", "franchise", "general")
POLARITIES = ("keep", "drop")
INTENSITIES = ("mild", "clear", "strong")
# Kinds the shadow matcher checks against item data in Phase A.
MATCHED_KINDS = ("title", "franchise", "person", "genre")
# Matched against the title's theme phrases when the scan hands them over
# (Phase C: topic_context).
TOPIC_KINDS = ("theme", "style")

_BATCH = 25                 # sources per run; the custodian comes back while more is left
# A long debate gave so many aspects that 450 tokens cut the JSON off, and
# the cut answer read as "model away": the job stopped there for good.
# Six aspects fit in 700 tokens.
_MAX_ASPECTS = 6
_NUM_PREDICT = 700
# How long one run may read (seconds). "Keep working" (the sprint) passes
# deep=True.
RUN_BUDGET_S = 15 * 60
RUN_BUDGET_DEEP_S = 60 * 60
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
  "genre"     a plain genre (comedy, horror, sci-fi, documentary)
  "format"    length, runtime, episode count, short-form, live-action vs animation, concert film
  "social"    who it is watched with or for (partner, friends, household)
- value: the name or phrase in English, without the subject title in it. Never empty.
- scope: "this_title" (only the subject), "franchise" (the subject's franchise), "general" (any title with this aspect)
- polarity: "keep" if the owner wants media WITH this aspect, "drop" if they want media WITHOUT it. It is about the aspect, not about whether this title is kept
- intensity: "mild" (likes, prefers, seems), "clear" (values, wants, finds), "strong" (loves, hates, always, never, insists, swearing)
- qualifier: a limit on the reason if the statement gives one ("only the original", "not this version"), else ""

Rules:
- A quality judgement is not a reason: "well made", "high quality", "good story", "great acting", "boring", "bad" alone are kind "title".
- The value names the thing itself, never its absence: "no laugh track" is value "laugh track". Something the owner misses or is glad to be without is a general reason (scope "general").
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
    "depth", "substance",
}
_NAME_SPLIT = re.compile(r"\s*(?:,|&|\band\b|\bund\b|\+)\s*", re.I)
_ROLE_ONLY = re.compile(r"^(?:the\s+)?(?:lead|main|supporting|secondary)?\s*"
                        r"(?:actor|actress|actors|cast|director|characters?|voice|singer|band|artist)s?$", re.I)


def key(text: str) -> str:
    """Lower-case words without accents, for comparing names and phrases."""
    return name_key(text, accents=False)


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


def pending_count() -> int:
    """How many statements are still to read (memories and debates; a
    debate the owner said nothing in counts too, it is marked in passing).
    For the Activity card's "N of M". Blocking: run_read."""
    from src.database.connection import get_db_session
    from src.database.models import CuratorResolutionLog as L, EpisodicMemory as E, KeepAspect as K
    from src.services.episodic_memory import (_CONSIDERATION_NEGATIVE_RE as NEG,
                                              _CONSIDERATION_POSITIVE_RE as POS, _is_superseded)
    with get_db_session() as db:
        done_mem = {i for (i,) in db.query(K.source_id).filter(K.source_kind == "memory").distinct()}
        done_deb = {i for (i,) in db.query(K.source_id).filter(K.source_kind == "debate").distinct()}
        n = 0
        for mid, mtype, content, md in db.query(E.id, E.memory_type, E.content, E.metadata_json):
            if mid in done_mem or _is_superseded(md):
                continue
            text = content or ""
            reason = _reason_of(text)
            if ((POS.search(text) and not NEG.search(text))
                    or (mtype == "feedback" and reason and not reason.lower().startswith(_PLAIN_DELETE))):
                n += 1
        n += sum(1 for (rid,) in db.query(L.id).filter(L.thread_id.isnot(None)) if rid not in done_deb)
    return n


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


async def run_keep_reasons(task=None, deep: bool = False) -> bool:
    """The custodian job: read statements batch after batch until the time
    budget is spent, nothing is left, or the model cannot be asked. True when
    nothing is left.

    One batch of 25 per run, with the custodian back every 30 minutes, would
    have taken days for a large set of sources, while the reading itself
    takes a few hours on the curator model. The model gate still decides every call: a chat turn or
    a game stops the run, and the next tick goes on where it stopped."""
    import time
    from src.database.runner import run_read, run_write
    from src.services.task_monitor import task_monitor
    budget = RUN_BUDGET_DEEP_S if deep else RUN_BUDGET_S
    started = time.monotonic()
    from src.services.comment_memories import merge_repeated
    await run_write(merge_repeated)                # before retire: it retires the copies' reasons
    await run_write(retire_superseded)
    total = await run_read(pending_count)
    got = asked = marked = 0
    stopped = False
    while time.monotonic() - started < budget and not stopped:
        sources = await run_read(pending_sources, _BATCH)
        if not sources:
            break
        for src in sources:
            if task is not None:
                task_monitor.update(task, processed=asked + marked, total=total,
                                    message=spec("task.reasons.reading", done=num(asked + marked),
                                                 total=num(total)))
            if not src["statement"]:
                await run_write(store, src, [])
                marked += 1
                continue
            aspects = await extract(src["statement"], src.get("subject") or "", src.get("category"))
            if aspects is None:
                stopped = True                     # the model is not available: next tick
                break
            asked += 1
            got += await run_write(store, src, aspects)
            if time.monotonic() - started >= budget:
                break
    left = await run_read(pending_count)
    if asked or marked:
        logger.info("[aspects] read %d statement(s) (%d aspect(s)), marked %d without words; "
                    "%d left", asked, got, marked, left)
    return not left


# ── matching ──────────────────────────

def retire_superseded(memory_id: Optional[int] = None) -> int:
    """Retire the active aspects read from superseded memories (all of them,
    or one memory's): the memory keeps its text for the audit trail, but its
    old reason must stop moving scores. Idempotent. Blocking: run_write."""
    from src.database.connection import get_db_session
    from src.database.models import EpisodicMemory as E, KeepAspect as K
    from src.services.episodic_memory import not_superseded_sql
    with get_db_session() as db:
        ids = db.query(E.id).filter(~not_superseded_sql(E.metadata_json))
        if memory_id is not None:
            ids = ids.filter(E.id == memory_id)
        n = (db.query(K).filter(K.source_kind == "memory", K.status == "active",
                                K.source_id.in_(ids.scalar_subquery()))
             .update({K.status: "superseded", K.invalid_at: datetime.utcnow()},
                     synchronize_session=False))
        db.commit()
    return n


def consolidated(user_id: int, category: Optional[str] = None) -> list[dict]:
    """The active aspects of one user, one entry per (kind, value, polarity),
    with how many statements gave it and its strongest intensity. Blocking."""
    from src.database.connection import get_db_session
    from src.database.models import EpisodicMemory as E, KeepAspect as K
    from src.services.comment_memories import _meta, titles_of
    groups: dict = {}
    rank = {i: n for n, i in enumerate(INTENSITIES)}
    with get_db_session() as db:
        q = db.query(K).filter(K.user_id == user_id, K.status == "active", K.kind != "none")
        if category:
            q = q.filter((K.category == category) | (K.category.is_(None)))
        rows = list(q)
        # comments given to several titles at once (services/comment_memories)
        several = {("memory", i) for i, md in db.query(E.id, E.metadata_json).filter(
            E.user_id == user_id, E.metadata_json.like('%"titles"%')) if len(titles_of(_meta(md))) > 1}
        # "I don't like these, but I don't live here alone": a household
        # reason in the same statement keeps its drops to their own title
        # (a franchise drop like that came out of a dry run).
        household = {(a.source_kind, a.source_id) for a in rows
                     if a.kind == "social" and a.polarity == "keep"}
        for a in rows:
            scope = a.scope
            if a.polarity == "drop" and (a.source_kind, a.source_id) in household:
                scope = "this_title"
            k = (a.kind, key(a.value), a.polarity)
            g = groups.setdefault(k, {"kind": a.kind, "value": a.value, "polarity": a.polarity,
                                      "scope": scope, "intensity": a.intensity, "support": 0,
                                      "several": False,
                                      "subjects": set(), "qualifiers": set(), "sources": set()})
            g["support"] += 1
            g["sources"].add((a.source_kind, a.source_id))
            g["several"] = g["several"] or (a.source_kind, a.source_id) in several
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


# Guards, from dry runs on a backup copy: a genre named for
# ONE title spread to whole genres - "keep anime" reached nearly all
# anime, "drop comedy" a huge share of the library - and "documentary"
# came out once to keep and once to drop.
# A genre counts only when two or more statements give it, or one strong
# statement does, or one about several titles; the category's own name is no genre in it; an aspect
# given both ways cancels; and nothing that reaches more than
# BROAD_SHARE of the titles at hand counts at all (it says nothing about
# THIS title).
BROAD_SHARE = 0.10
_BREADTH_MIN = 20           # fewer titles at hand say nothing about breadth
# What the last deletion run found too broad, per user and category: one
# title asked alone is held to the same measure (signals_for).
_breadth: dict = {}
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
            if a["support"] < 2 and a["intensity"] != "strong" and not a.get("several"):
                continue
        if (a["kind"] in TOPIC_KINDS and a["scope"] != "this_title" and a["intensity"] != "strong"
                and len(a.get("sources") or ()) < 2
                and all(s[0] == "debate" for s in a.get("sources") or ())):
            # Said once, in the discussion of one title: "X is no reason
            # to keep THIS" came out as "no X, anywhere" and pushed several
            # unrelated anime. It stays with that
            # title unless said strongly or said again.
            a = dict(a, scope="this_title")
        out.append(a)
    return out


def _breadth_key(user_id: int, category: Optional[str]) -> str:
    return f"aspect_breadth:{user_id}:{category or '-'}"


def _too_broad(user_id: int, category: Optional[str]) -> set:
    """The reasons the last deletion run found too broad. Blocking."""
    from src.services.app_state import get_state
    k = _breadth_key(user_id, category)
    if k not in _breadth:
        try:
            _breadth[k] = set(json.loads(get_state(k) or "[]"))
        except (TypeError, ValueError):
            _breadth[k] = set()
    return _breadth[k]


def forget(user_id: int) -> None:
    """Delete data: the stored rows go with app_state, this is the memory."""
    for k in list(_breadth):
        if k.startswith(f"aspect_breadth:{user_id}:"):
            _breadth.pop(k, None)


async def store_breadth(user_id: int, category: Optional[str]) -> None:
    """Keep what the run just measured, for single titles after a restart."""
    from src.database.runner import run_write
    from src.services.app_state import set_state
    k = _breadth_key(user_id, category)
    if k in _breadth:
        try:
            await run_write(set_state, k, json.dumps(sorted(_breadth[k])))
        except Exception as e:  # noqa: BLE001 - this process still knows them; the run goes on
            logger.warning("[aspects] breadth not stored: %s", e)


def shadow_matches(user_id: int, category: Optional[str], items: list,
                   topics: Optional[dict] = None) -> dict:
    """{item index: [aspect, ...]} for the identity-grade kinds and genre,
    and with ``topics`` (topic_context) for themes and styles too: a stated
    theme against the title's own theme phrases, phrase against phrase.
    Blocking (credits lookups): run_read."""
    import numpy as np
    from src.database.connection import get_db_session
    kinds = MATCHED_KINDS + (TOPIC_KINDS if topics else ())
    aspects = usable([a for a in consolidated(user_id, category) if a["kind"] in kinds], category)
    if not aspects or not items:
        return {}
    titles = [key(it.get("title") or "") for it in items]
    coll_of_title = {t: it.get("collection_id") for t, it in zip(titles, items) if it.get("collection_id")}
    people: dict = {}
    if any(a["kind"] == "person" for a in aspects):
        with get_db_session() as db:
            people = _people(db, items)
    out: dict = {}
    measured = len(items) >= _BREADTH_MIN
    broad = set() if measured else _too_broad(user_id, category)
    for a in aspects:
        v = key(a["value"])
        name = f"{a['kind']}:{v}"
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
            elif a["kind"] in TOPIC_KINDS:
                vec, phr = topics["vec"].get(v), topics["phr"].get(i)
                hit = bool(vec is not None and phr is not None and len(phr)
                           and float(np.max(phr @ vec)) >= topics["thr"])
            if hit:
                reached.append(i)
        # a title reason reaches its own title, however few items there are
        if measured and a["kind"] != "title" and len(reached) > BROAD_SHARE * len(items):
            broad.add(name)
        if name in broad:
            continue                                   # too broad to say anything about one title
        for i in reached:
            out.setdefault(i, []).append(a)
    if measured:
        _breadth[_breadth_key(user_id, category)] = broad
    return out


# ── Phase B: the identity-grade reasons move the deletion score ──────────────
# Points off (keep) or on (drop) the deletion score, before intensity. A
# reason the owner gave for one title protects that title like a keep-memory
# did (45, the old keep-value cap); a franchise or a person carries further
# but weaker; a genre only nudges.
WEIGHTS = {"title": 45.0, "franchise": 30.0, "person": 20.0, "genre": 8.0,
           # Phase C: a theme or style is a
           # small nudge, but a strong statement ("hates sports anime") counts
           # like a person: 8, x2.5 when strong.
           "theme": 8.0, "style": 8.0}
INTENSITY_FACTOR = {"mild": 0.5, "clear": 1.0, "strong": 1.5}
TOPIC_INTENSITY = {"mild": 0.5, "clear": 1.0, "strong": 2.5}
POINTS_CAP = 45.0
SCORED_KINDS = tuple(WEIGHTS)


def _source_notes(db, sources: set) -> dict:
    """{(source_kind, source_id): (when, how)}: when the owner said it and
    where, for the "Why?" line."""
    from src.database.models import CuratorResolutionLog as L, EpisodicMemory as E
    out: dict = {}
    mem = [i for k, i in sources if k == "memory"]
    deb = [i for k, i in sources if k == "debate"]
    for mid, when, md in (db.query(E.id, E.created_at, E.metadata_json).filter(E.id.in_(mem)) if mem else []):
        try:
            src = (json.loads(md or "{}") or {}).get("source") or ""
        except (TypeError, ValueError):
            src = ""
        out[("memory", mid)] = (when, "deletion_comment" if src == "deletion_comment" else "chat")
    for rid, when in (db.query(L.id, L.created_at).filter(L.id.in_(deb)) if deb else []):
        out[("debate", rid)] = (when, "debate")
    return out


# kind -> (keep key, drop key) under del.aspect.*; any other kind is a
# reason to keep it in the owner's words.
_LABEL_KEYS = {"person": ("person_keep", "person_drop"),
               "franchise": ("franchise_keep", "franchise_drop"),
               "genre": ("value_keep", "value_drop"), "theme": ("value_keep", "value_drop"),
               "style": ("style_keep", "value_drop")}


def label(a: dict, when=None, how: str = ""):
    """The "Why?" line for one reason, a spec (del.aspect.*) in the reader's
    language: plain words, the owner's own value. ``how``: where it was
    said, a key of del.aspect.said_in.*."""
    keys = _LABEL_KEYS.get(a["kind"])
    head = spec(f"del.aspect.{keys[0 if a['polarity'] == 'keep' else 1]}" if keys else "del.aspect.other",
                v=a["value"])
    if not how:
        return head
    where = spec(f"del.aspect.said_in.{how}")
    if not when:
        return [head, spec("del.aspect.said", how=where)]
    day = spec("common.date_dmy", d=f"{when:%d}", m=spec(f"common.month_short.{when.month}"), y=when.year)
    return [head, spec("del.aspect.said_on", how=where, date=day)]


def aspect_points(user_id: int, category: Optional[str], items: list,
                  topics: Optional[dict] = None) -> dict:
    """{item index: {"points": signed points (drop +, keep -), "factors":
    [{"key", "points", "label"}]}} for the items the reasons reach.
    A title-only drop moves nothing: a title the owner judged is decided
    by that judgement (a Keep, a Delete), not by its score. Each direction
    is capped at POINTS_CAP. Blocking: run_read."""
    from src.database.connection import get_db_session
    hits = shadow_matches(user_id, category, items, topics)
    if not hits:
        return {}
    srcs = set()
    for aa in hits.values():
        for a in aa:
            srcs |= a.get("sources") or set()
    with get_db_session() as db:
        notes = _source_notes(db, srcs) if srcs else {}
    out: dict = {}
    for i, aa in hits.items():
        rows = {"keep": [], "drop": []}
        for a in aa:
            if a["kind"] not in SCORED_KINDS or (a["kind"] == "title" and a["polarity"] == "drop"):
                continue
            factor = TOPIC_INTENSITY if a["kind"] in TOPIC_KINDS else INTENSITY_FACTOR
            pts = WEIGHTS[a["kind"]] * factor.get(a["intensity"], 1.0)
            latest = max((notes[s] for s in a.get("sources") or () if s in notes),
                         key=lambda n: n[0] or datetime.min, default=(None, ""))
            rows[a["polarity"]].append((pts, label(a, *latest)))
        factors, total = [], 0.0
        for pol, sign in (("keep", -1.0), ("drop", 1.0)):
            raw = sum(p for p, _ in rows[pol])
            if not raw:
                continue
            scale = min(1.0, POINTS_CAP / raw)
            for p, text in sorted(rows[pol], key=lambda r: -r[0]):
                factors.append({"key": "keep_reason" if pol == "keep" else "drop_reason",
                                "points": round(sign * p * scale, 1), "label": text})
            total += sign * raw * scale
        if factors:
            out[i] = {"points": round(total, 1), "factors": factors}
    return out


def signals_for(user_id: int, category: Optional[str], item: dict,
                topics: Optional[dict] = None) -> list[str]:
    """The reasons that reach this title, as lines for the judge's OWNER
    SIGNALS - in English, the prompt's language. Blocking: run_read."""
    got = aspect_points(user_id, category, [item], topics).get(0) or {}
    return [word(f["label"], "en") for f in got.get("factors") or []]


# ── Phase C: themes and styles against the title's theme phrases ────────────
# A stated theme ("political satire") and a title's own theme phrases are
# the same kind of text, so they are compared phrase against phrase (the
# phrase index of services/facet_index), not sentence against synopsis.
# At 0.80 (nomic) a theme found its topic;
# the breadth guard keeps one that reaches a tenth of the titles at hand out.
_topic_vec_cache: dict = {}


async def topic_context(user_id: int, category: Optional[str], items: list) -> Optional[dict]:
    """What shadow_matches needs for themes and styles: the stated phrases'
    vectors, each title's theme phrase vectors (by its doc id), the
    threshold. None when there is nothing to compare (no topic reasons, no
    phrase index, the embedder away) - the identity-grade reasons still
    count."""
    import asyncio
    import numpy as np
    from src.database.runner import run_read
    values = {key(a["value"]): a["value"] for a in await run_read(consolidated, user_id, category)
              if a["kind"] in TOPIC_KINDS}
    parents = {i: str(it.get("plex_rating_key") or "") for i, it in enumerate(items)}
    if not values or not any(parents.values()):
        return None
    try:
        from src.services import embed_models
        from src.services.embed_service import embed_documents, get_profile
        model = (await asyncio.to_thread(get_profile)).get("model")
        missing = [v for k, v in values.items() if (model, k) not in _topic_vec_cache]
        if missing:
            vecs = await embed_documents(missing)
            for v, e in zip(missing, vecs or []):
                if e:
                    a = np.asarray(e, dtype=np.float64)
                    _topic_vec_cache[(model, key(v))] = a / max(np.linalg.norm(a), 1e-12)
        vec = {k: _topic_vec_cache[(model, k)] for k in values if (model, k) in _topic_vec_cache}
        from src.vector_store.chromadb_wrapper import get_chroma_db, run_chroma
        by_parent = await run_chroma(lambda: get_chroma_db().facets_of_parents(
            [p for p in parents.values() if p]))
        phr = {}
        for i, p in parents.items():
            rows = by_parent.get(p) or []
            if rows:
                m = np.asarray([e for _, e in rows], dtype=np.float64)
                phr[i] = m / np.maximum(np.linalg.norm(m, axis=1), 1e-12)[:, None]
        thr = await embed_models.athreshold("aspect_phrase")
    except Exception as e:  # noqa: BLE001 - no topics this run; titles, franchises, people still count
        logger.warning("[aspects] themes not matched this run: %s", e)
        return None
    if not vec or not phr:
        return None
    return {"vec": vec, "phr": phr, "thr": thr}
