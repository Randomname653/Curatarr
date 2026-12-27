"""
Curatarr - Recommendations Engine

Uses taste vectors + LLM to generate personalised recommendations
with a written pitch per item, organised by category.

Features:
  - Cache persistence: results are stored in the DB.
  - Force refresh: manual regeneration is available via the UI.
  - Context-aware recommendations from the library or discovery feed.
"""

import asyncio
import json
import logging
import math
from collections import Counter
from dataclasses import dataclass, field
from functools import partial
from datetime import datetime
from typing import Callable, Counter as CounterT, Optional

import httpx
import numpy as np

from src.config import settings
from src.services.ollama_hosts import OllamaHost, host_for
from src.services import judge_record
from src.services.pc_guard import ollama_client
from src.services.llm_utils import (clean_llm_text, strip_think_tags, curator_options, CURATOR_KEEP_ALIVE,
                                     seasonal_context, scrub_untrusted, fence_untrusted, UNTRUSTED_RULE)
from src.database.connection import get_db_session
from src.database.runner import run_read, run_write
from src.services.episodic_memory import retrieve_memories, format_memories_for_context
from src.database.models import (
    TasteVectorEntry, EncryptedTasteVector, ProtectedMedia
)
from src.services import saying_fit, score_log
from src.services.http_client import tls_context
from src.services.i18n import num, spec, joined, word, category as cat_label
# Pure deletion scoring lives in deletion_scoring; re-exported for the deletion
# run below, routers and tests.
from src.services.deletion_scoring import (  # noqa: F401
    OWNER_LOW_RATING, _judge_order, owner_rating_floor, owner_low_rated,
    owner_low_artists, _load_owner_low_artists,
    TARGET_CUTS, JUDGE_CAP, JUDGE_PER_CUT, REUSE_FACTOR, POOL_MAX_AGE_DAYS,
    RUN_JUDGE_MAX, pool_size, _run_caps, _pooled, _PROFILE_RANK, _outranked,
    _pool_plan, HOUSEHOLD_TASTE_MAX_DAMPING, HOUSEHOLD_TASTE_FULL_ITEMS,
    HOUSEHOLD_TASTE_STRONG_FIT, _deletion_taste_basis, _taste_comparators,
    _load_household_tastes, _household_fits, deletion_score_factors,
    _score_factors, _with_guard, _play_protection, _rating_cache_key,
    _rating_from_cached, _get_cached_rating, _bulk_cached_ratings,
    _aggregate_arr_rating,
)

logger = logging.getLogger(__name__)


# A title the curator wrote about, set apart from its own prose: emphasis
# or quotes around it (**Her**, "Big"), or a title of several words as a
# whole phrase in its own capitalisation.
_TITLE_MARK = r"(?:\*\*|\*|_|\"|“|”|'|‘|’)"


def positioned_titles(text: str, titles) -> set:
    """The titles the curator took a position on in ``text`` (its recent
    replies). A plain lower-case substring test exempted every short title
    from deletion: "Her" is in every "other", "IF" in every "if", "10" in
    any number, "Film B Part II" in "Part III" - many titles
    counted as positioned on that way.
    A one-word or very short title counts only when it is emphasised or
    quoted; a longer one as a whole phrase in its own capitalisation."""
    import re
    low = text.lower()
    out = set()
    for t in titles:
        t = (t or "").strip()
        if not t or t.lower() not in low:      # the cheap test first
            continue
        if " " not in t or len(t) <= 3:
            pat = _TITLE_MARK + re.escape(t) + _TITLE_MARK
        else:
            pat = r"(?<![\w'])" + re.escape(t) + r"(?![\w'])"
        if re.search(pat, text):
            out.add(t)
    return out


def _chroma_get_by_ids(ids: list) -> dict:
    """Embeddings by id, for run_chroma. The wrapper is looked up here, on
    the Chroma thread: importing this module no longer builds the client."""
    from src.vector_store.chromadb_wrapper import get_chroma_db
    return get_chroma_db().get_by_ids(ids)


# Pass 42 (A4): single source of truth for the LLM-forbidden phrases.
# Previously this list lived inline in three different prompt strings
# (recs pitch / external discovery / deletion pitch) and the three
# slowly drifted — Pass 39 extended the deletion-pitch blacklist with
# new crutch phrases the code review surfaced, but the recommendation
# pitch and discovery prompts kept the old shorter list, so banned
# words still leaked into other surfaces. One constant, one builder,
# three uses below.
BLACKLISTED_PITCH_PHRASES: tuple[str, ...] = (
    # Generic AI clichés
    "high-octane", "mind-bending", "cyber-rebellion", "adrenaline",
    "edge-of-your-seat", "relentless", "masterpiece", "epic",
    "rhythmic propulsion", "kinetic precision",
    # Curator-coined hooks that became repetitive over many pitches
    "sakuga density", "narrative propulsion", "lore economy",
    "exposition bloat", "structural discipline", "thematic depth",
    "tonal register",
)


def _blacklist_rule(rule_number: int) -> str:
    """Format the BLACKLIST rule line for a numbered-rule prompt template."""
    joined = ", ".join(f"'{p}'" for p in BLACKLISTED_PITCH_PHRASES)
    return (
        f"{rule_number}. UNIVERSAL BLACKLIST: You are STRICTLY FORBIDDEN from using "
        f"any of these crutch phrases: {joined}."
    )


# ── Anti-tunneling: domain-specific vocabulary guidelines ─────────────────────

_VOCAB_GUIDELINES: dict[str, str] = {
    "documentary": (
        "DOMAIN VOCABULARY — Documentary: Focus on information density, research depth, "
        "pedagogical value, talking-head fatigue, and the insight-to-runtime ratio. "
        "Critique whether the film earns its runtime with genuine revelation or recycles "
        "surface-level takes. Use terms like 'archival depth', 'editorial discipline', "
        "'journalistic rigour', 'expository pacing'."
    ),
    "music": (
        "DOMAIN VOCABULARY — Music: You have the artist's GENRE, scene, themes and "
        "mood tags — NOT the audio. Do NOT judge timbre, mix, production, dynamics, "
        "compression or 'sheen': you cannot hear them, so any such claim is invented. "
        "Critique instead from what the tags tell you — genre/scene fit against the "
        "user's core sound, emotional register, cultural/era placement, catalogue "
        "depth vs novelty, replay value, and whether the library already covers this "
        "lane — and whether they still earn shelf space."
    ),
    "spoken_word": (
        "DOMAIN VOCABULARY — Spoken word / cabaret: this is a LANGUAGE performer "
        "stored in the music library (Kabarett, Hörbuch, comedy readings, poetry). "
        "Music metrics — rhythm patterns, sonic friction, drops, production, and "
        "mismatch with the user's core music sound — do NOT apply and are not "
        "evidence against it. Judge the linguistic craft: rhetorical density, "
        "thematic bite, precision of delivery, and the replay value of the writing."
    ),
    "anime": (
        "DOMAIN VOCABULARY — Anime: Focus on worldbuilding coherence, animation fluidity "
        "versus static frames, trope fatigue, narrative propulsion, and pacing discipline. "
        "Use terms like 'sakuga density', 'lore economy', 'arc coherence', "
        "'tonal register', 'exposition-to-action ratio'."
    ),
    "show": (
        "DOMAIN VOCABULARY — TV Show: Focus on season-over-season quality decay, "
        "character-arc consistency, dialogue density, premise exhaustion, and whether "
        "the show still has narrative runway. Use terms like 'serialisation discipline', "
        "'character regression', 'procedural fatigue', 'showrunner vision'."
    ),
    "movie": (
        "DOMAIN VOCABULARY — Film: Focus on cinematography, character arcs, narrative "
        "economy, tonal consistency, and structural integrity. Use terms like "
        "'mise-en-scène', 'third-act collapse', 'tonal whiplash', 'screenplay economy', "
        "'directorial voice'."
    ),
}

# Spoken-word detection for music items. Deliberately NOT bare "comedy":
# musical comedy acts are still music; these markers name the language forms.
_SPOKEN_WORD_MARKERS = ("kabarett", "cabaret", "spoken word", "audiobook",
                        "hörbuch", "hörspiel", "lesung", "poetry")


def _is_spoken_word(genres_lower: str) -> bool:
    """True when a music item's genres mark it as a language work (so a
    spoken-word artist is not judged, or pitched for deletion, with music
    metrics against a listener's music sound)."""
    return any(m in genres_lower for m in _SPOKEN_WORD_MARKERS)


_FORBIDDEN_CROSS_DOMAIN = (
    "STRICTLY FORBIDDEN CROSS-DOMAIN TERMS: Never use music-related terms "
    "(rhythmic, sonic, synthetic, frequency, beat, melody, tempo, harmonic) "
    "when critiquing films, documentaries, or TV shows unless the content is "
    "explicitly about music. Never use film-specific jargon (cinematography, "
    "mise-en-scène, frame composition) when critiquing music or anime."
)

# Injected into a pitch / discussion ONLY when there is no verified-data block
# (the item isn't enriched and the on-demand fast-enrich couldn't resolve it —
# the curator has the synopsis but no verified enrichment). Without this the
# curator confabulates confident execution verdicts on zero data and dismisses
# the user's own signals as "noise" (a well-rated show trashed with an
# invented critique of its format that it could not know).
# It must hedge INTERNALLY (caution + lean-keep) — NOT narrate a data-gap excuse
# at the user. The old version scripted "I only have a one-line synopsis here"
# as the opener; it fired on every un-enriched title and was usually FALSE (the
# full synopsis is right there in the prompt — only the OMDb/Wikipedia
# enrichment is missing), so it read as a constant, inaccurate excuse.
NO_VERIFIED_DATA_HEDGE = (
    "⚠️ LIMITED DATA: you have the SYNOPSIS but no *verified* enrichment for this "
    "title (no confirmed themes, significance, critical reception, cast or "
    "production facts — it isn't enriched yet). Therefore:\n"
    "- Judge ONLY what the synopsis actually shows: premise, genre, and taste "
    "fit. Do NOT invent execution verdicts you cannot know from a synopsis — "
    "pacing, 'case of the week', 'formulaic', 'dated', 'procedural fatigue', "
    "collapse of vision, or how well it is made.\n"
    "- Do NOT dismiss the user's external signals (an IMDb/TMDB rating, their own "
    "knowledge) as 'noise' or 'irrelevant'. Without verified data of your own, "
    "THEIR signal outweighs your inference — engage it honestly.\n"
    "- Stay genuinely low-confidence and lean toward KEEPING / deferring rather "
    "than pressing for deletion.\n"
    "- Do NOT open with or pad the pitch with a disclaimer about your data gap "
    "('I only have a one-line synopsis…'). The user does not need it — let the "
    "uncertainty show in measured wording, not an excuse."
)


def _get_vocab_guideline(category: str, genres_str: str) -> str:
    """
    Return exactly one domain-specific vocabulary guideline for this item.
    Only this single string enters the prompt — not the full dict.

    Priority order mirrors your select_guideline logic:
      1. Music (category beats genre — music is never misclassified as doco)
      2. Documentary (genre tag, case-insensitive)
      3. Anime (category OR genre tag — Sonarr sometimes sets category=show)
      4. Show
      5. Movie (default)
    """
    genres_lower = (genres_str or "").lower()

    if category == "music":
        if _is_spoken_word(genres_lower):
            return _VOCAB_GUIDELINES["spoken_word"]
        return _VOCAB_GUIDELINES["music"]
    if "documentary" in genres_lower or "docuseries" in genres_lower:
        return _VOCAB_GUIDELINES["documentary"]
    if category == "anime" or "anime" in genres_lower:
        return _VOCAB_GUIDELINES["anime"]
    if category == "show":
        return _VOCAB_GUIDELINES["show"]
    return _VOCAB_GUIDELINES["movie"]


def _taste_section(summary_text: str, category: str) -> str:
    """Pick the taste-summary section matching this deletion category.

    The taste summary is authored as ``[MOVIE] … [SHOW] … [ANIME] … [MUSIC] …``
    blocks (compute_all_taste_vectors summarises all four when each has >=5
    entries — music included, e.g. "synthwave and jazz fusion, incisive
    lyricism"). The old code took ``summary_text[:400]``, which ALWAYS
    returned the [MOVIE] block — so anime/show/music pitches were judged against
    the user's FILM taste ("cerebral tension", "psychological thrillers"), not
    their actual taste in the medium (a choir pitch critiqued for lacking
    "cerebral dissonance" — a film yardstick). This returns the block
    matching THIS category. If it's genuinely absent (a user with <5 music plays,
    or one who hasn't recomputed since music was added), we return "" — never the
    film blurb — so the pitch falls back to taste-free framing, not a wrong domain.
    """
    import re
    s = summary_text or ""
    if not s:
        return ""
    tag = {"movie": "MOVIE", "show": "SHOW", "anime": "ANIME",
           "music": "MUSIC"}.get(category, (category or "").upper())
    m = re.search(rf"\[{re.escape(tag)}\]\s*(.*?)(?=\n\s*\[[A-Z]+\]|\Z)", s, re.S)
    return m.group(1).strip()[:600] if m else ""


# ── Enrichment cache lookup for rating context ────────────────────────────────

# What counts as having listened to a track, rather than having started it.
# Mirrors the rule import_spotify.py applies when it sets ``completed``
# ("trackdone", or not skipped and >= 2 min). Used to reject skips from the
# listening depth below: a track abandoned repeatedly is evidence AGAINST
# an artist, so counting it as devotion had the sign backwards.
REAL_LISTEN_MS = 120_000

# How long a Keep on a deletion card holds a title out of the proposal pool.
# The Deletions view states this number in its Keep copy;
# tests/test_keep_and_delete_feedback.py pins the two together.
KEEP_COOLDOWN_DAYS = 90

# A candidate whose deletion score lands above this goes on to the curator's
# judgement; the card's "Why?" names the number, and
# tests/test_score_factors.py pins the copy to it.
SHORTLIST_SCORE = 30

# Taste mismatch for a title with NO usable taste evidence — no embedding,
# no genre data, or a non-finite cosine. Just UNDER the shortlist bar: the
# old neutral 0.5 was 40 points and crossed SHORTLIST_SCORE on its own, so a
# new user's whole library — and every title enrichment never embedded — was
# shortlisted on the absence of evidence. Other evidence (bloat, a low
# rating, a recorded dislike, drop similarity) can still carry it over.
NO_TASTE_MISMATCH = (SHORTLIST_SCORE - 5) / 80.0

# Size never outweighs taste: the outlier path was capped at 25 points, the
# blanket log1p fallback was not (a 2 TB series scored 38).
SIZE_PTS_CAP = 25.0

# The stored proposals each category's last finished run kept (see
# pool_kept); in-memory like the summary below, which counts them.
_POOL_KEPT: dict[str, set] = {}
# This run's "Why?" breakdown for each of them (arr id -> score_factors):
# a standing proposal is not judged again, but its score is recomputed every
# run, and the card should say what the score is NOW (a wrongly
# matched keep-memory must not stay on standing cards once the matching is fixed).
_POOL_FACTORS: dict[str, dict] = {}

# A category's share of the Arr sync bar (in thousandths) that scoring fills;
# judging, the slow part (seconds per title), fills the rest.
_SCORE_SHARE = 300

# The last pillar-judging run per category, for the Deletions view's run
# banner. A judge call that FAILED (timeout, malformed JSON) used to collapse
# into the EVALUATE fallback and vanish exactly like a title the model
# genuinely could not decide — the owner saw fewer proposals and no reason.
# In-memory on purpose: it describes this server's last run, nothing to keep.
DELETION_RUN_SUMMARY: dict[str, dict] = {}


def _idx_key(item: dict) -> str:
    return f"{item.get('title') or ''}\x00{item.get('tmdb_id') or ''}"


def _member_keeps_for(user_id: int, items: list, category: str) -> dict:
    """Blocking (run_read): ``{_idx_key(item): [member names]}`` for the items
    another active household member asked to keep (pillars._other_users_keeps,
    the legacy path's Pillar III). An item whose lookup failed maps to None."""
    from src.database.connection import get_db_session
    from src.services.pillars import _other_users_keeps
    out: dict = {}
    with get_db_session() as db:
        for it in items:
            try:
                out[_idx_key(it)] = _other_users_keeps(db, user_id, it, category)
            except Exception as e:  # noqa: BLE001 — per item, logged; the item waits
                logger.warning("[deletions] member-keep lookup failed for %r: %s",
                               it.get("title"), e)
                out[_idx_key(it)] = None
    return out


def _failure_sentence(kinds: dict):
    """'Ollama is not answering (2); the answer was cut off (1)' — the causes
    behind a run's failures, most frequent first, for the Deletions banner:
    a spec (services/i18n) the banner draws in its language, "" when
    nothing failed."""
    from src.services.llm_errors import describe
    if not kinds:
        return ""
    return joined([spec("llm.fail.counted", what=describe(kind), n=n)
                   for kind, n in sorted(kinds.items(), key=lambda kv: -kv[1])], "; ")


def _distinct(values: list, sep: str = "; "):
    """The distinct non-empty values, joined: English text or specs (a spec
    is not hashable, so no dict.fromkeys)."""
    out: list = []
    for v in values:
        if v and v not in out:
            out.append(v)
    return joined(out, sep) if any(isinstance(v, dict) for v in out) else sep.join(out)


def _record_deletion_run(category: str, *, judged: int = 0, flagged: int = 0,
                         deferred: int = 0, fail_kinds: dict | None = None,
                         stopped="", degraded="",
                         kept: set | None = None, fallback: str = "") -> dict:
    """Store one category's run for the Deletions banner. ``failed`` keeps
    its old meaning (titles that got no verdict because something broke);
    ``failed_by_kind`` / ``failed_reason`` say what broke, ``stopped``
    why the run ended before its cap — a game, or an Ollama outage — and
    ``degraded`` which signal the run had to score without (an unreadable
    taste profile). ``fallback`` names the node the server judged without
    (ollama_hosts.judge_fallback)."""
    kinds = {k: n for k, n in (fail_kinds or {}).items() if n}
    run = {
        "at": datetime.utcnow().isoformat(),
        "judged": judged,
        "flagged": flagged,
        "deferred": deferred,
        "failed": sum(kinds.values()),
        "failed_by_kind": kinds,
        "failed_reason": _failure_sentence(kinds),
        "stopped": stopped,
        "degraded": degraded,
        "kept": len(kept or ()),
        "fallback": fallback,
    }
    DELETION_RUN_SUMMARY[category] = run
    if kept is None:
        _POOL_KEPT.pop(category, None)
        _POOL_FACTORS.pop(category, None)
    else:
        _POOL_KEPT[category] = set(kept)
    return run


def pool_factors(category: str) -> dict:
    """{arr id: score_factors} for the stored proposals the last finished
    run of ``category`` kept standing; {} when it did not pool."""
    if pool_kept(category) is None:
        return {}
    return {k: v for k, v in (_POOL_FACTORS.get(category) or {}).items() if v}


def pool_kept(category: str) -> set | None:
    """The stored proposals the last run of ``category`` kept, when it ran
    to its end as a pool: saving it retires every other open proposal of
    the category (no longer a candidate: watched, kept, protected, gone).
    None when the run stopped or did not pool - see run_judged_everything."""
    run = DELETION_RUN_SUMMARY.get(category)
    kept = _POOL_KEPT.get(category)   # one read: a new run on the loop may pop it
    if not run or run.get("stopped") or kept is None:
        return None
    return set(kept)


def run_judged_everything(category: str) -> bool:
    """Whether the last run of ``category`` went through to its end: only
    then may it replace the category's stored proposals wholesale. A run
    that waited for its node or stopped early judged a part (or nothing),
    and the proposals it did not reach stay (a game started
    mid-run can defer categories - and "Run analysis" for all of
    them must not replace every stored proposal with the one category that ran)."""
    run = DELETION_RUN_SUMMARY.get(category)
    if not run:
        return False
    return not run.get("stopped")


def deletion_run_summary(category: str | None = None) -> dict | None:
    """The last run for one category, or all categories summed ("All" tab)."""
    if category:
        return DELETION_RUN_SUMMARY.get(category)
    runs = list(DELETION_RUN_SUMMARY.values())
    if not runs:
        return None
    out = {k: sum(r.get(k, 0) for r in runs) for k in ("judged", "flagged", "deferred", "failed", "kept")}
    out["at"] = max(r.get("at") or "" for r in runs)
    kinds: dict = {}
    for r in runs:
        for k, n in (r.get("failed_by_kind") or {}).items():
            kinds[k] = kinds.get(k, 0) + n
    out["failed_by_kind"] = kinds
    out["failed_reason"] = _failure_sentence(kinds)
    # A stop reason / degraded note is English text or a spec (services/i18n).
    out["stopped"] = _distinct([r.get("stopped") for r in runs])
    out["degraded"] = _distinct([r.get("degraded") for r in runs])
    out["fallback"] = next((r["fallback"] for r in runs if r.get("fallback")), "")
    return out


def _judge_lane() -> tuple:
    """(may the next verdict load the model, why not).

    The same signal the game watcher evicts on (process_monitor.is_game_running:
    a game process, or another program holding the card). The deletion run
    checked it only when it started; a game launched mid-run had the watcher
    unload the pitcher every 30 s while the loop loaded it straight back with
    num_gpu=99 into the game's memory — an OOM or a 300 s timeout per title.
    A failed reading counts as free, like the lane itself does: detection
    trouble must not silently stop every deletion run."""
    try:
        # A split install judges on the node: is_game_running() reads THIS
        # machine there, so a game started on the node mid-run went unseen
        # until its calls failed as "outages".
        from src.services.ollama_hosts import judge_ready, split
        if split() and not judge_ready():
            from src.services.pc_host import node_name, status
            why = status().get("busy_reason") or status().get("reason")
            return False, spec("task.del.node_busy", node=node_name(cap=True),
                               why=why or spec("task.del.node_busy_unknown"))
        from src.services.process_monitor import is_game_running
        if not is_game_running():
            return True, ""
        from src.services.llm_errors import LLMFailure, describe
        from src.services.llm_lane import gpu_reason
        why = gpu_reason()
        closed = describe(LLMFailure.LANE_CLOSED)
        return False, spec("llm.fail.with_why", what=closed, why=why) if why else closed
    except Exception as e:
        # Runs before every verdict: say it once, not once per title.
        if not _LANE_CHECK_WARNED:
            _LANE_CHECK_WARNED.append(True)
            logger.warning("[deletions] lane check failed - judging as if the "
                           "GPU were free: %r", e, exc_info=True)
        else:
            logger.debug("[deletions] lane check failed: %s", e)
        return True, ""


_LANE_CHECK_WARNED: list = []


# Two outages in a row end the run: Ollama down, or a model that cannot load,
# is down for the next title too. Each attempt can hold the GPU gate for the
# full judge timeout, and a 60-title cap of them is five hours.
_OUTAGE_STOP_AFTER = 2


CATEGORY_LABELS = {
    "music": "🎵 Music",
    "movie": "🎬 Movies",
    "show":  "📺 TV Shows",
    "anime": "⛩️ Anime",
}


async def _call_llm(prompt: str, max_tokens: int = 800, skip_priority: bool = False,
                    model_override: Optional[str] = None, host=None) -> Optional[str]:
    """Call curator model, fall back to base model. Signals enrichment to pause.

    Pass skip_priority=True when the caller manages the curator lifecycle itself
    (e.g. a batch loop that wraps all calls in a single curator_start/done).
    model_override prepends a specific bake to the fallback chain — used ONLY
    by the legacy deletion-pitch call sites for the two-bake split; discovery,
    collections and the yearly review pass nothing and stay on the curator.
    ``host``: the deletion run passes the host it resolved for the whole run.
    """
    host = host or host_for("judge" if model_override else "curator")

    async def _chain() -> Optional[str]:
        from src.services.ollama_hosts import base_curator_model
        chain = ([model_override] if model_override else []) + [
            settings.CURATOR_MODEL, base_curator_model(host.url)]
        for model in dict.fromkeys(m for m in chain if m):
            try:
                async with ollama_client(timeout=120) as client:
                    r = await client.post(
                        f"{host.url}/api/chat",
                        json={
                            "model": model,
                            "messages": [{"role": "user", "content": prompt}],
                            "stream": False,
                            "keep_alive": CURATOR_KEEP_ALIVE,
                            **curator_options(temperature=0.7, num_predict=max_tokens,
                                              host=host),
                        },
                    )
                if r.status_code == 200:
                    content = strip_think_tags(
                        r.json().get("message", {}).get("content", "").strip()
                    )
                    logger.debug("LLM response (%d chars) from %s", len(content), model)
                    return content
                logger.warning("LLM HTTP %s from model %s", r.status_code, model)
                if r.status_code != 404:
                    return None
            except httpx.TimeoutException:
                logger.warning("LLM timeout on model %s", model)
                return None
            except Exception as e:
                logger.warning("LLM call failed (%s): %s", type(e).__name__, e)
                return None
            # only a missing model moves on: a busy or lost host fails the next one too
        return None

    if skip_priority:
        return await _chain()
    # BACKGROUND + interruptible: a chat turn arriving mid-generation aborts
    # this request (Ollama stops decoding when the connection closes), takes
    # the GPU, and the chain re-runs afterwards — instead of the user waiting
    # out up to 800 tokens behind "Curatarr is busy (recommendations)".
    from src.services.llm_priority import background_curator_call
    return await background_curator_call("recommendations", _chain,
                                         exclusive_model=model_override)


_TRENDING_TTL_H = 24


def _trending_fresh(cached: dict, now: Optional[datetime] = None,
                    ttl_h: float = _TRENDING_TTL_H) -> bool:
    """True when a cached {fetched_at, …} app_state blob is younger than ttl_h."""
    try:
        fetched = datetime.fromisoformat(cached.get("fetched_at") or "")
    except (TypeError, ValueError, AttributeError):
        return False
    return ((now or datetime.utcnow()) - fetched).total_seconds() < ttl_h * 3600


async def _get_music_neighbors(user_id: int, top_titles: list) -> list:
    """SoulSync graph neighbours of the user's favourite artists — the
    similar_artists field was fetched-and-discarded until now. Read-only
    metadata (never the download endpoint), cached 168h per user; any
    failure or an unconfigured SoulSync degrades to []."""
    from src.services.app_state import get_state, set_state
    key = f"soulsync_neighbors:{user_id}"
    try:
        raw = await run_read(get_state, key)
        cached = json.loads(raw or "{}")
        if _trending_fresh(cached, ttl_h=168):
            return cached.get("names") or []
    except Exception as e:
        logger.warning("[music-neighbors] cache unreadable - refetching: %s", e)
    names: list = []
    try:
        from src.services import soulsync_client
        seen = {(t or "").lower() for t in top_titles}
        # Five independent lookups against a LAN neighbour — no reason to
        # serialise them (adapted from Jules PR #1). return_exceptions keeps
        # one unreachable artist from discarding the other four.
        infos = await asyncio.gather(
            *(soulsync_client.artist_info(a) for a in top_titles[:5]),
            return_exceptions=True)
        failed = 0
        from src.services.enrichment_state import TRANSIENT
        for info in infos:
            if isinstance(info, BaseException) or info is TRANSIENT:
                failed += 1
                continue
            for s in (info or {}).get("similar_artists") or []:
                if s and s.lower() not in seen and s not in names:
                    names.append(s)
        names = names[:12]
        if failed:
            # Deliberately NOT cached. The sequential version aborted before
            # the cache write when a lookup raised, so a blip meant "try again
            # next run"; gathering makes partial success the norm, and caching
            # it would freeze a degraded neighbour list for the full 168 h.
            logger.debug("[music-neighbors] %d/%d lookups failed — using "
                         "partial result without caching", failed, len(infos))
        elif names:
            await run_write(set_state, key, json.dumps(
                {"fetched_at": datetime.utcnow().isoformat(), "names": names}))
    except Exception as e:
        from src.services.enrichment_state import log_topup_failure
        log_topup_failure(logger, "[music-neighbors]", user_id, e)
    return names


def _one_line(text) -> str:
    """A third-party fact (TMDB / OMDb / Wikipedia text) for a one-line
    candidate entry: scrubbed like every fenced source, and flattened, since a
    line break in an overview would otherwise start a line of the prompt."""
    return " ".join(scrub_untrusted(text).split())


def _trending_line(titles: list) -> str:
    """ONE optional discovery-prompt line. Soft by design: the taste profile
    stays the judge, and partition() strips owned/seen afterwards anyway."""
    if not titles:
        return ""
    return ("Currently trending this week — consider ONLY those that genuinely "
            "fit the taste profile: " + ", ".join(titles[:10]))


async def _get_trending(cat: str) -> list:
    """≤10 'Title (Year)' zeitgeist candidates per category from TMDB
    (trending + upcoming/on-air; anime via popular-JP-animation discover).
    Cached 24 h in app_state; ANY failure degrades to [] and the prompt
    line simply drops out. Runs inside custodian_recs, so it is already
    gated behind the weekly needs_llm tick — no extra scheduling."""
    if cat == "music":
        return []
    from src.services.app_state import get_state, set_state
    key = f"tmdb_trending:{cat}"
    try:
        raw = await run_read(get_state, key)
        cached = json.loads(raw or "{}")
        if _trending_fresh(cached):
            return cached.get("titles") or []
    except Exception as e:
        logger.warning("[trending] cache unreadable for %s - refetching: %s", cat, e)
    api_key = settings.tmdb_key
    if not api_key:
        return []
    if cat == "movie":
        paths: list[tuple[str, dict]] = [("/trending/movie/week", {}), ("/movie/upcoming", {})]
    elif cat == "anime":
        # generic tv-trending is US-network noise for this category — ask
        # TMDB for currently-popular Japanese animation instead
        paths = [("/discover/tv", {"with_genres": "16", "with_origin_country": "JP",
                                   "sort_by": "popularity.desc"})]
    else:
        paths = [("/trending/tv/week", {}), ("/tv/on_the_air", {})]
    titles: list = []
    try:
        from src.services.media_enricher import TMDBTransientError, _tmdb_get
        async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
            for path, extra in paths:
                try:
                    page = await _tmdb_get(client, path, extra)
                except TMDBTransientError:
                    continue
                for it in ((page or {}).get("results") or []):
                    name = it.get("title") or it.get("name")
                    year = (it.get("release_date") or it.get("first_air_date") or "")[:4]
                    if not name:
                        continue
                    t = f"{name} ({year})" if year else name
                    if t not in titles:
                        titles.append(t)
        titles = titles[:10]
        if titles:
            await run_write(set_state, key, json.dumps(
                {"fetched_at": datetime.utcnow().isoformat(), "titles": titles}))
    except Exception as e:
        from src.services.enrichment_state import log_topup_failure
        log_topup_failure(logger, "[trending]", cat, e)
    return titles


def _rhythm_line(ts: dict) -> str:
    """One prompt line from the taste vector's temporal distributions — only
    when a pattern is actually pronounced (>40% share), else silent."""
    t = ts.get("temporal") or {}
    tod = t.get("time_of_day_dist") or {}
    dow = t.get("day_of_week_dist") or {}
    parts = []
    if tod:
        k, v = max(tod.items(), key=lambda x: x[1])
        if v > 0.4:
            parts.append(f"mostly {k}")
    weekend = (dow.get("5") or 0) + (dow.get("6") or 0)
    if weekend > 0.4:
        parts.append("weekend-heavy")
    return f"Viewing rhythm: {', '.join(parts)}." if parts else ""


def recommendation_score_factors(*, lane: str, confidence=None, fit: dict | None = None,
                                 values: list | None = None, trending: bool = False,
                                 neighbour: bool = False, exploration: bool = False) -> dict:
    """The signals one recommendation was picked on — what its card's "Why?"
    shows. Same {"factors": [{key, label}]} shape as the deletion breakdown,
    but without ``points``: a rec has no additive score (the curator picks
    from a taste-ranked pool), so a number per factor would be invented.
    Real numbers ride along as ``rank`` / ``of`` / ``cosine`` / ``value``.

    Only the requesting user's own signals go in — never an arr address,
    path or another user's data: members see their recs and this with them."""
    out: list[dict] = []
    fit = fit or {}
    slot = fit.get("slot")                     # services/film_order
    if slot == "known" and fit.get("known_rank"):
        out.append({"key": "popularity", "rank": fit["known_rank"], "label": spec(
            "recs.why.popularity", rank=num(fit["known_rank"]), pool=num(fit.get("pool") or fit["known_rank"]))})
    elif slot in ("taste", "new"):
        out.append({"key": f"kept_{slot}", "label": spec(f"recs.why.kept_{slot}")})
    if fit.get("rank"):
        rank, pool = fit["rank"], fit.get("pool") or fit["rank"]
        basis = {"embedding": "recs.why.basis_history", "themes": "recs.why.basis_themes"}.get(
            fit.get("basis") or "", "recs.why.basis_genres")
        f = {"key": "taste", "rank": rank, "of": pool,
             "label": spec("recs.why.taste", rank=rank, pool=num(pool), basis=spec(basis))}
        if fit.get("cosine") is not None:
            f["cosine"] = fit["cosine"]
        out.append(f)
    if fit.get("genres"):
        out.append({"key": "genres", "label": spec("recs.why.genres", genres=", ".join(fit["genres"]))})
    if fit.get("disliked"):
        out.append({"key": "disliked", "label": spec("recs.why.disliked")})
    for text in values or []:
        text = (text or "").strip()
        if text:
            out.append({"key": "values", "label": spec(
                "recs.why.values", text=f"{text[:80]}{'…' if len(text) > 80 else ''}")})
            break
    if trending:
        out.append({"key": "trending", "label": spec("recs.why.trending")})
    if neighbour:
        out.append({"key": "neighbour", "label": spec("recs.why.neighbour")})
    if exploration:
        out.append({"key": "exploration", "label": spec("recs.why.exploration")})
    out.append({"key": "lane", "label": spec("recs.why.lane_library" if lane == "library"
                                             else "recs.why.lane_discovery")})
    if (isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
            and math.isfinite(confidence)):
        pct = round(max(0.0, min(1.0, float(confidence))) * 100)
        out.append({"key": "confidence", "value": pct,
                    "label": spec("recs.why.confidence", pct=pct)})
    return {"kind": "recommendation", "lane": lane, "factors": out}


async def _with_user_values(user_id: int, cat: str, drafts: list) -> list:
    """The pitch lines with the user's matching values (⭐) appended, all
    candidates embedded in one batch: 30 single queries queued a chat behind
    them. ``drafts``: (line, profile) per candidate; returns (line, values)."""
    from src.services.episodic_memory import retrieve_considerations_many
    try:
        cons_all = await retrieve_considerations_many(
            user_id, [prof for _, prof in drafts], media_category=cat,
            top_k=2, reference=False)
    except Exception as e:
        from src.services.enrichment_state import log_topup_failure
        log_topup_failure(logger, "[recs] pitch considerations", cat, e)
        cons_all = [[] for _ in drafts]
    out = []
    for (line, _), cons in zip(drafts, cons_all):
        # Precision guard for the VISIBLE ⭐ surfacing (stricter than the
        # deletion side's silent, capped score nudge — a wrong tag the
        # user reads is worse than a missed one). retrieve_considerations
        # is recall-leaning and anisotropic embeddings let a strong, broad
        # NULL-category memory match cross-domain on pure embedding alone
        # (e.g. a music memory firing on a film title). Such bleed has an
        # EMPTY lexical overlap; genuine generalisations keep a lexical
        # anchor ("franchise", "anime", a title token) or an exact-category
        # match. Require one of those before showing the user a ⭐.
        cons = [c for c in cons
                if c.get("overlap") or c.get("media_category") == cat]
        if cons:
            line += " | ⭐ USER VALUES: " + "; ".join(
                str(c.get("content") or "")[:80] for c in cons[:2])
        out.append((line, [str(c.get("content") or "") for c in cons[:2]]))
    return out


async def generate_recommendations(
    user_id: int,
    category: Optional[str] = None,
    limit: int = 10,
    arr_library: Optional[list] = None,  # list of {title, genres, year, ...} from ARR
) -> list:
    """
    Generate recommendations with an LLM pitch. Pure generator — caching is the
    caller's job (the scheduler / router own the CachedRecommendation table).

    Two lanes, derived from ``arr_library``:
      * LIBRARY  (arr_library given): pick the best owned-but-unwatched items;
        already-watched ones are filtered by stable id + normalised title.
      * DISCOVERY (no arr_library): suggest taste-fit titles the user does NOT
        own and has NOT seen. The model's output is HARD-filtered through
        library_memory.partition(), so an owned/watched title
        can never survive — soft prompt lines alone never sufficed.
    """

    # The language the member writes to the curator in (services/user_language,
    # the one the UI, the playlists' names and the Wrap-Up follow). The pitch
    # is written ahead with no conversation to read: detect_user_language
    # answers English then, so every member got English pitches.
    from src.services.llm_utils import language_directive
    from src.services.user_language import user_language

    _lang_code = await run_read(user_language, user_id)
    lang_directive_str = language_directive(_lang_code)

    # LANE: "library" when the caller hands us an owned pool to pick from,
    # "discovery" when we suggest new-to-acquire titles from taste alone.
    lane = "library" if arr_library is not None else "discovery"

    # Shared memory layer for the watched/owned filters below.
    from src.services.library_memory import (
        seen_index, owned_index, removed_index, is_seen, normalize_title,
    )

    # Taste context. No cache read here — this function always generates fresh;
    # the scheduler/router persist results to CachedRecommendation.
    def _taste():
        with get_db_session() as db:
            tv = db.query(TasteVectorEntry).filter(
                TasteVectorEntry.user_id == user_id
            ).first()
            if not tv:
                return None
            return json.loads(tv.genre_affinity or "{}"), tv.summary_text or ""

    _t = await run_read(_taste)
    if _t is None:
        return []
    type_data, summary_text = _t

    # --- Generation ---
    cats = [category] if category else list(type_data.keys())
    all_recs = []

    for cat in cats:
        ts = type_data.get(cat)
        if not ts or not isinstance(ts, dict):
            continue

        top_genres = list((ts.get("genre_affinity") or {}).keys())[:6]
        top_titles = ts.get("top_titles", [])[:8]
        # One soft context line: current season + (if pronounced) viewing rhythm.
        context_line = " ".join(x for x in (seasonal_context(), _rhythm_line(ts)) if x)
        # Multimodal pairs: show the LLM the distinct taste clusters so its
        # picks serve each interest instead of an averaged blend. The same
        # blob carries the owner's disliked titles (discovery exclusions).
        disliked_titles: list = []
        # The blob COLUMN, read inside the session: get_db_session commits on
        # exit (expire_on_commit), so reading an ORM row's attribute after the
        # block raised DetachedInstanceError — swallowed by a bare
        # ``except Exception: pass`` here, which silently dropped the cluster
        # hint from every prompt for months. Only an unreadable blob is
        # expected; anything else is a bug and is logged as one.
        _cl = []
        def _blob():
            with get_db_session() as _cdb:
                return _cdb.query(EncryptedTasteVector.encrypted_blob).filter(
                    EncryptedTasteVector.user_id == user_id,
                    EncryptedTasteVector.media_category == cat).limit(1).scalar()

        try:
            _blob_raw = await run_read(_blob)
            _cb = json.loads(_blob_raw) if _blob_raw else {}
            if isinstance(_cb, dict) and _cb.get("version") != 1:
                _cl = [c for c in (_cb.get("cluster_centroids") or [])
                       if isinstance(c, dict)]
                disliked_titles = [str(t) for t in (_cb.get("disliked_titles") or [])]
        except (ValueError, TypeError) as e:
            logger.warning("[recs] %s: taste blob unreadable — no cluster hint "
                           "or disliked titles this run: %s", cat, e)
        except Exception:
            logger.warning("[recs] %s: taste-cluster read failed", cat, exc_info=True)
        if _cl:
            context_line += ("\nTheir taste here splits into distinct "
                             "clusters — serve them ALL, not a blend: "
                             + " | ".join(
                                 f"{int(float(c.get('share') or 0) * 100)}% around "
                                 f"{', '.join(str(t) for t in (c.get('top_titles') or [])[:3])}"
                                 for c in _cl[:5]))

        import re
        match = re.search(rf'\[{re.escape(cat.upper())}\]([^\[]*)', summary_text)
        cat_summary = match.group(1).strip() if match else ""

        # Both lanes need the user's FULL seen-set for this category (no [:15]
        # cap; matched by stable id + normalised title).
        seen = await run_read(seen_index, user_id, cat)
        # Per-lane evidence the "Why?" breakdown is built from after the pick.
        _why_by_title: dict = {}
        trend_titles: list = []
        nb: list = []

        if arr_library:
            # LIBRARY LANE: owned items with already-watched dropped robustly.
            unwatched = [
                item for item in arr_library
                if not is_seen(item, seen)
            ][:50]

            if not unwatched:
                continue

            # Ground the candidate list with cached verified context (themes +
            # a short plot) — NO LLM, cache-only — so the curator selects AND
            # pitches from real data instead of just title+genres. These are the
            # user's own library items, so they're already enriched; this is just
            # fast cache reads, and the pitch the user sees is now grounded.
            # Honour the verified-data DEMAND here too (not just deletion): use
            # ensure_verified_data so each candidate gets its on-demand OMDb +
            # Wikipedia significance fetched right before the curator pitches it.
            # Concurrent + per-item time-boxed (inside ensure) + cached after the
            # first run, so a recommendation pass warms the library's significance
            # over time instead of pitching from a thin profile.
            from src.services.media_enricher import ensure_verified_data
            import asyncio as _asyncio

            async def _cand_line(i):
                line = f"- {i['title']} ({i.get('year', '?')}) — {i.get('genres', '')}"
                try:
                    # Batch path — never distill via the summarizer here (VRAM
                    # churn against the curator; see ensure_verified_data).
                    vd = await ensure_verified_data(
                        i["title"], cat,
                        tmdb_id=i.get("tmdb_id"), tvdb_id=i.get("tvdb_id"),
                        anilist_id=i.get("anilist_id"),
                        plex_rating_key=i.get("plex_rating_key"),
                        year=i.get("year"),
                        allow_summarizer=False,
                    )
                except Exception as e:
                    from src.services.enrichment_state import log_topup_failure
                    log_topup_failure(logger, "[recs] pitch verified-data", i.get("title"), e)
                    vd = None
                if vd:
                    th = vd.get("themes") or []
                    if th:
                        line += " | themes: " + ", ".join(_one_line(t) for t in th[:3])
                    sig = vd.get("significance")
                    if sig:
                        line += " | significance: " + _one_line(sig)[:160]
                    plot = vd.get("plot")
                    if plot:
                        line += " | " + _one_line(plot)[:90]
                # Learned value-considerations — the SAME bridge that protects
                # items on the deletion side, applied with the opposite sign here:
                # does the user have standing keep/value feedback (a treasured
                # franchise, a partner favourite, cultural weight) that plausibly
                # applies to THIS candidate? If so surface it so the curator can
                # give taste-fitting, user-valued items clear preference. Profile
                # built from the verified themes/plot when present (richer match)
                # else title+genres. All candidates are embedded in one batch below.
                prof_parts = [str(i.get("title") or ""), str(i.get("genres") or "")]
                if vd:
                    _th = vd.get("themes") or []
                    if _th:
                        prof_parts.append(", ".join(str(t) for t in _th[:5]))
                    _pl = vd.get("plot") or ""
                    if _pl:
                        prof_parts.append(str(_pl)[:200])
                return line, " — ".join(p for p in prof_parts if p.strip())

            offered = unwatched[:30]
            drafts = await _asyncio.gather(*[_cand_line(i) for i in offered])
            lines = await _with_user_values(user_id, cat, drafts)
            items_text = "\n".join(line for line, _ in lines)
            # The pick is matched back to its candidate for "Why?": the fit
            # score_arr_items ranked it on and the values shown beside it.
            for i, (_, vals) in zip(offered, lines):
                _why_by_title.setdefault(normalize_title(i.get("title") or ""),
                                         (i.get("_rec_fit"), vals))

            list_note = ("\nHOW THIS LIST WAS MADE: most of these are on it because they are widely known, "
                         "some for taste alone, some because they are new. Being widely known is a fair reason "
                         "to pick a film, but never present it as a taste match.\n"
                         if any((i.get("_rec_fit") or {}).get("slot") for i in offered) else "")
            prompt = f"""[MODE: ELITE RECOMMENDATION PITCH]
You are Curatarr, a highly analytical and slightly opinionated personal media curator.

{lang_directive_str}

USER'S {cat.upper()} TASTE PROFILE:
{cat_summary or f"Top genres: {', '.join(top_genres)}. Often watches: {', '.join(top_titles[:5])}."}
{context_line}

AVAILABLE {cat.upper()} LIBRARY (unwatched):
{items_text}
{list_note}
MISSION: Pick the best {min(limit, 5)} recommendations from the library above.

CRITICAL RULES AND GUARDRAILS:
1. THE PITCH: For each item, write 2-3 sentences that open on one concrete detail of the title itself (premise, creator, setting or form), then the texture/tone, then why it fits this user. Pitch only what its line above gives; no filler, no plot-summary padding.
2. SYNTHESIZE, DON'T QUOTE: Read the Taste Profile to UNDERSTAND the user, then describe the recommended item in YOUR OWN vocabulary. The profile is reference material for you, not a phrasebook to echo back at them.
{_blacklist_rule(3)}
4. NO LAZY ANCHORING: DO NOT explicitly name titles from the Taste Profile (e.g., "If you liked [Title], you'll love this"). The pitch must stand on its own merits.
5. STANDING USER VALUES: An item tagged "⭐ USER VALUES: …" carries a preference the user has TAUGHT you over time — a treasured franchise, a partner's favourite, cultural/archival weight. When such an item ALSO fits the taste profile, give it clear preference; reflecting what they value is part of the job. But the value is a booster and tie-breaker, NOT an override — do not recommend an item that plainly clashes with the taste profile just because it's flagged.
6. JSON ONLY: Output as a strictly valid JSON array.

Output format:
[{{"title": "Exact Title", "reason": "Your elite 2-3 sentence pitch.", "confidence": 0.0-1.0}}]"""

        else:
            owned = await owned_index(cat)
            # Deleted through Curatarr (usually UNWATCHED — neither seen nor
            # owned any more) or recorded as disliked: never re-pitched.
            removed = await asyncio.to_thread(removed_index, user_id, cat, disliked_titles)
            noun = "tracks/artists" if cat == "music" else "titles"
            trend_titles = await _get_trending(cat)
            trend = _trending_line(trend_titles)
            trend_block = f"\n{trend}" if trend else ""
            if cat == "music":
                from src.services.library_memory import normalize_title as _nt
                owned_t = owned.get("titles") or set()
                nb = [n for n in await _get_music_neighbors(user_id, top_titles)
                      if _nt(n) not in owned_t and n.lower() not in owned_t]
                if nb:
                    trend_block += ("\nGraph neighbours of their favourite "
                                    "artists (from the listening graph — only "
                                    "if taste-fit): " + ", ".join(nb[:12]))
            # Soft nudge: the user's prominent taste anchors are the titles the
            # model is most tempted to echo straight back. Naming them helps —
            # but the HARD guarantee is partition() after parsing, which strips
            # anything owned or seen no matter what the model returns.
            avoid_hint = ", ".join(top_titles[:8]) or "—"
            owned_near = await _owned_near_taste(user_id, cat)
            _discovery_prompt = partial(
                _discovery_prompt_text, cat=cat, noun=noun, lang=lang_directive_str,
                profile=cat_summary or f"Top genres: {', '.join(top_genres)}. Often watches: {', '.join(top_titles[:5])}.",
                context=f"{context_line}{trend_block}", avoid_hint=avoid_hint, owned_near=owned_near)
            prompt = _discovery_prompt(limit, [])

        # Richer 2-3 sentence pitches need more headroom than the old
        # 1-sentence form: ~5 items × 3 sentences ≈ 600-700 tokens of content
        # plus JSON overhead. 2600 keeps full responses from truncating
        # mid-string (which made json.loads silently fail → empty lane).
        response = await _call_llm(prompt, max_tokens=2600)
        if not response:
            continue

        # Only the model's JSON is expected to fail. The partition below is
        # the hard guarantee against owned/seen/deleted titles: a bug in it
        # must surface, not read as "the model returned junk" (empty lane).
        try:
            recs = json.loads(clean_llm_text(response))
        except ValueError as e:
            logger.warning("[recs] %s/%s: unparseable LLM answer (%d chars): %s",
                           lane, cat, len(response), e)
            continue
        if not isinstance(recs, list):
            logger.warning("[recs] %s/%s: LLM answer is not a JSON list", lane, cat)
            continue
        recs = [r for r in recs if isinstance(r, dict) and r.get("title")]
        # DISCOVERY: hard-drop anything the user owns or has already seen.
        # The model ignores soft "don't suggest" lines, so this — matching
        # on stable id + normalised title — is the real guarantee that a
        # watched/owned title never surfaces here.
        if lane == "discovery":
            recs = await _discovery_fill(cat, recs, limit, seen, owned, removed,
                                         _discovery_prompt)
        trend_n = {normalize_title(t) for t in trend_titles}
        nb_n = {normalize_title(n) for n in nb}
        for rec in recs:
            rec["category"] = cat
            rec["category_label"] = CATEGORY_LABELS.get(cat, cat)
            rec["lane"] = lane
            t_n = normalize_title(rec.get("title") or "")
            fit, vals = _why_by_title.get(t_n, (None, None))
            rec["score_factors"] = recommendation_score_factors(
                lane=lane, confidence=rec.get("confidence"), fit=fit, values=vals,
                trending=t_n in trend_n, neighbour=t_n in nb_n,
                exploration=(lane == "discovery" and str(rec.get("reason") or "")
                             .lstrip().lower().startswith("exploration pick")))
            all_recs.append(rec)

    return all_recs


def _discovery_prompt_text(n: int, also_avoid: list, *, cat: str, noun: str, lang: str,
                           profile: str, context: str, avoid_hint: str, owned_near: list) -> str:
    """The discovery lane's prompt for ``n`` picks; ``owned_near`` are the
    owned titles closest to the taste, ``also_avoid`` the titles a refill
    must not repeat."""
    owned_block = ("\nALREADY IN THEIR LIBRARY (the owned titles closest to this "
                   "taste; never suggest these): " + ", ".join(owned_near) if owned_near else "")
    again = ("\nALREADY SUGGESTED OR ALREADY THEIRS (do not repeat any): "
             + ", ".join(also_avoid) if also_avoid else "")
    return f"""[MODE: ELITE EXTERNAL DISCOVERY]
You are Curatarr, a highly analytical and slightly opinionated personal media curator.

{lang}

USER'S {cat.upper()} TASTE PROFILE:
{profile}
{context}

DO NOT suggest these (the user already knows them well) — and do NOT suggest anything they already OWN or have already SEEN. Owned/seen titles are stripped automatically, so any such pick is a wasted slot. Spend every pick on something genuinely NEW to them:
{avoid_hint}{owned_block}{again}

MISSION: Suggest {n} {cat} {noun} that are NEW to the user — not owned, not already seen/heard.

CRITICAL RULES AND GUARDRAILS:
1. THE PITCH: Each suggestion needs a 2-3 sentence pitch — the hook, the texture/tone, and why it lands for THIS user; say plainly what might put them off when the title has a clear catch. Direct and opinionated, nothing past the setup, no stock praise, no closing recap.
2. SYNTHESIZE, DON'T QUOTE: Use the Taste Profile to UNDERSTAND what fits, then describe each suggestion in YOUR OWN vocabulary. Don't narrate the profile back at the user — they wrote those signals, they don't need them echoed.
{_blacklist_rule(3)}
4. NO LAZY ANCHORING: DO NOT explicitly name titles from the Taste Profile to draw comparisons.
5. EXPLORATION QUOTA: make ~15% of the picks (1-2) deliberate stretches slightly OUTSIDE the profile — an adjacent genre, era or tone they haven't tried; start those reasons with "Exploration pick:".
6. JSON ONLY: Output as a strictly valid JSON array.

Output format:
[{{"title": "...", "reason": "Your elite 2-3 sentence pitch.", "confidence": 0.0-1.0, "genres": "..."}}]"""


_OWNED_NEAR_N = 40


async def _owned_near_taste(user_id: int, cat: str) -> list:
    """The owned titles closest to the member's taste in ``cat`` (the
    library lane's ranking); [] when unreadable."""
    try:
        from src.services.deletion_candidates import fetch_arr_candidates
        items = await fetch_arr_candidates(cat)
        if not items:
            return []
        ranked = await score_arr_items(user_id, cat, list(items), top_n=_OWNED_NEAR_N)
    except Exception as e:
        logger.warning("[recs] discovery/%s: owned titles near the taste unread: %s", cat, e)
        return []
    out: list = []
    for it in ranked:
        t = str(it.get("title") or "").strip()
        if t and t not in out:
            out.append(t)
    return out[:_OWNED_NEAR_N]


def _parse_recs(response: str, cat: str) -> list:
    try:
        recs = json.loads(clean_llm_text(response))
    except ValueError:
        return []
    return [r for r in recs if isinstance(r, dict) and r.get("title")] if isinstance(recs, list) else []


async def _discovery_fill(cat: str, recs: list, limit: int, seen, owned, removed,
                          make_prompt) -> list:
    """Discovery's hard filter, then one refill round for the shortfall with
    every title already named listed as taken."""
    from src.services.library_memory import normalize_title, partition
    kept = partition(recs, seen, owned, removed)["new"]
    dropped = len(recs) - len(kept)
    if dropped:
        logger.info("[recs] discovery/%s: dropped %d owned/seen/removed of %d "
                    "LLM suggestions", cat, dropped, len(recs))
    short = limit - len(kept)
    if short <= 0 or not recs:
        return kept[:limit]
    named = [str(r.get("title")) for r in recs]
    response = await _call_llm(make_prompt(short, named), max_tokens=2600)
    more = partition(_parse_recs(response or "", cat), seen, owned, removed)["new"]
    have = {normalize_title(r.get("title") or "") for r in kept}
    added = 0
    for r in more:
        n = normalize_title(r.get("title") or "")
        if n and n not in have and len(kept) < limit:
            kept.append(r)
            have.add(n)
            added += 1
    logger.info("[recs] discovery/%s: refill asked for %d, added %d (%d of %d)",
                cat, short, added, len(kept), limit)
    return kept


# ── Taste-mismatch (semantic distance) helpers ────────────────────────────────

def _normalize_vec(vec):
    """Unit-normalise a vector for cosine math. Returns an np array, or None if
    empty/zero. The taste vector is already ~unit, but the ChromaDB item
    embeddings are stored RAW (norm ~13) — both sides must be normalised or the
    dot product lands far outside [-1, 1] and the mismatch signal collapses."""
    if vec is None:
        return None
    try:
        a = np.asarray(vec, dtype=float)
    except (TypeError, ValueError):
        return None
    if a.ndim != 1 or not np.isfinite(a).all():
        return None
    n = np.linalg.norm(a)
    return a / n if n > 1e-12 else None


def _cosine_anchors(cos_vals: list) -> tuple:
    """p10/p90 of a batch of cosines — the stretch anchors that map the model's
    anisotropic, narrow cosine band onto a full [0, 1] mismatch range. Falls back to sensible defaults when too few
    embeddings are present, and guarantees hi > lo. Non-finite cosines are
    ignored: one NaN made both percentiles NaN, and with them every
    candidate's mismatch."""
    vals = [c for c in cos_vals if c is not None and math.isfinite(c)]
    if len(vals) >= 20:
        lo = float(np.percentile(vals, 10))
        hi = float(np.percentile(vals, 90))
    else:
        lo, hi = 0.61, 0.72
    if hi - lo < 1e-3:
        hi = lo + 1e-3
    return lo, hi


def _cosine_to_mismatch(cosine, lo: float, hi: float) -> float:
    """Map a cosine onto a 0-1 taste-mismatch: cos >= hi (best-fit) -> 0,
    cos <= lo (worst-fit) -> 1, linear between. No usable cosine (missing,
    non-finite, or broken anchors) -> NO_TASTE_MISMATCH, just under the
    shortlist bar — never "maximally foreign": Python's min(1.0, nan) is 1.0,
    so a NaN used to score the full 80 points."""
    if (cosine is None
            or not all(math.isfinite(x) for x in (cosine, lo, hi))
            or hi - lo <= 0):
        return NO_TASTE_MISMATCH
    return max(0.0, min(1.0, (hi - cosine) / (hi - lo)))


def _watch_pitch_line(status: Optional[dict]) -> str:
    """One framed line on the candidate's own Plex watch status for the pitch.

    Deliberately NEUTRAL — watch status cuts BOTH ways and must not become an
    automatic verdict (that's why it nudges no score, only the reasoning):
      • unwatched   → untested clutter OR a deliberate to-watch pick
      • watched 1×  → got the value and done (deletable) OR a one-off they loved
      • watched n×  → re-watches = real attachment (leans keep)
      • abandoned   → a bounce (supports deletion) OR merely on-hold
    The curator weighs which; the line just hands it the fact it was missing."""
    if not status:
        return ("WATCH STATUS: the user has NOT watched this yet — weigh whether it's "
                "untested clutter or a deliberate to-watch pick; 'unwatched' alone "
                "proves neither, so don't treat it as automatic justification.")
    n = status.get("count", 0)
    if status.get("completed"):
        when = f", last seen {status['last'].strftime('%b %Y')}" if status.get("last") else ""
        if n > 1:
            return (f"WATCH STATUS: the user has watched this {n}×{when} — repeat views "
                    f"signal real attachment; a deletion pitch needs a genuine case, not "
                    f"just taste-distance.")
        return (f"WATCH STATUS: the user watched this once{when} — they may have got the "
                f"value and be done (fine to delete), or it may be a one-off they loved. "
                f"Weigh which before pitching.")
    return ("WATCH STATUS: the user STARTED but never finished this — possibly a bounce "
            "(supports deletion), possibly just on-hold. Weigh, don't assume.")


def _format_pillar_reason(v: dict) -> str:
    """Human-readable Begründung from a pillar verdict — stored on the protection
    row so the admin debug view can show WHY the judge saved a title."""
    parts = []
    if v.get("pillar_3_household"):
        parts.append(f"III Household — {v['pillar_3_household']}")
    if v.get("pillar_2_custodian"):
        parts.append(f"II Custodian — {v['pillar_2_custodian']}")
    if v.get("pillar_1_resonance"):
        parts.append(f"I Resonance — {v['pillar_1_resonance']}")
    if v.get("pillar_0_ego"):
        parts.append(f"0 Ego — {v['pillar_0_ego']}")
    if v.get("bitrate_note"):
        parts.append(f"Bitrate — {v['bitrate_note']}")
    return "\n".join(parts)


def _persist_judge_protection(user_id: int, item: dict, category: str,
                              verdict_str: str, verdict_obj: dict) -> None:
    """Upsert a judge-granted protection into ProtectedMedia(source='judge').

    The identifier matches the deletion-exclusion check at the top of the
    scoring loop (``str(tmdb_id)`` or title), so the title drops out of EVERY
    future scan until the admin lifts it in the debug UI. A manual whitelist
    entry is never clobbered (the user outranks the judge)."""
    tmdb_id = item.get("tmdb_id")
    identifier = str(tmdb_id) if tmdb_id is not None else (item.get("title") or "")
    if not identifier:
        return
    reason = _format_pillar_reason(verdict_obj)
    try:
        with get_db_session() as db:
            row = (db.query(ProtectedMedia)
                     .filter(ProtectedMedia.user_id == user_id,
                             ProtectedMedia.identifier == identifier)
                     .first())
            if row:
                if (row.source or "manual") != "manual":
                    if row.verdict != verdict_str:
                        judge_record.archive_protection(db, row, "changed",
                                                        new_verdict=verdict_str)
                    row.source, row.verdict = "judge", verdict_str
                    row.reason, row.category = reason, category
                    row.title = item.get("title")
                    row.arr_url = item.get("arr_url") or row.arr_url
            else:
                db.add(ProtectedMedia(
                    user_id=user_id, identifier=identifier, category=category,
                    source="judge", verdict=verdict_str, reason=reason,
                    title=item.get("title"), arr_url=item.get("arr_url")))
            db.commit()
    except Exception as e:
        logger.warning("[deletions] persist judge protection failed for %r: %s",
                       item.get("title"), e)


FILL_DEFERRED_MAX = 10


async def fill_deferred(category: str, items: list) -> int:
    """Enrich the titles a deletion run deferred for want of data, the
    biggest files first, so the next run can judge them. Runs after the run
    has freed the GPU; the summarizer may load (significance, reception).
    Returns how many came back with data."""
    from src.services.media_enricher import ensure_verified_data
    filled = 0
    for it in sorted(items, key=lambda i: i.get("size_mb") or 0, reverse=True)[:FILL_DEFERRED_MAX]:
        try:
            vd = await asyncio.wait_for(ensure_verified_data(
                it.get("title") or "", category,
                tmdb_id=it.get("tmdb_id"), tvdb_id=it.get("tvdb_id"),
                anilist_id=it.get("anilist_id"), anidb_id=it.get("anidb_id"),
                plex_rating_key=it.get("plex_rating_key"), year=it.get("year"),
                allow_summarizer=True), timeout=180)
            filled += bool(vd)
        except Exception as e:  # noqa: BLE001 - one title; the next run defers it again
            logger.warning("[deletions] %s: filling %r failed: %s", category, it.get("title"), e)
    logger.info("[deletions] %s: filled %d of %d deferred title(s)", category, filled,
                min(len(items), FILL_DEFERRED_MAX))
    return filled


# Plex user rating (0-10 scale) from which a music artist is hard-protected:
# 8.0 is four stars.
HARD_PROTECT_THRESHOLD = 8.0


def _load_deletion_inputs(user_id: int, category: str, arr_items: list) -> dict:
    """Every DB read a deletion run scores with: the taste blob,
    protections, keep-cooldown, curator stances, the 90-day watch veto
    (tens of thousands of rows for music) and the music ratings. Runs on a
    worker thread so the reads never block the event loop, hence no awaits
    and no task_monitor calls in here."""
    # The pitch is written in the language the owner chats in.
    from src.services.llm_utils import detect_user_language, language_directive
    with get_db_session() as _ld_db:
        _lang_code = detect_user_language(user_id, _ld_db)
    lang_directive_str = language_directive(_lang_code)
    # Every veto below SHIELDS titles. One that cannot be read must stop
    # the category, not score it as if nobody had kept, discussed, played
    # or rated anything: an empty set reads as "no protection".
    guard_failures: list = []
    # Taste signals that exist but could not be read: the run goes on
    # without them, but says so (log + run banner) instead of scoring as
    # if the owner had no taste — or, with nothing left, as a cold start.
    taste_unreadable: list = []

    with get_db_session() as db:
        # Taste vector
        tv = db.query(TasteVectorEntry).filter(TasteVectorEntry.user_id == user_id).first()
        user_vector = None
        taste_blurb = ""
        disliked_lc: set = set()
        feedback_sentiment_lc: dict = {}
        cal_anchors = None
        corpus_mean = None
        drop_vector = None
        drop_anchors = None
        taste_clusters = None
        ts_genres: dict = {}
        if tv:
            # The taste section of THIS category, never another one's.
            taste_blurb = _taste_section(tv.summary_text, category)
            try:
                # genre affinity of THIS category: the taste fallback for
                # candidates without an embedding
                _td = json.loads(tv.genre_affinity or "{}")
                ts_genres = {g.lower(): s for g, s in
                             ((_td.get(category) or {}).get("genre_affinity")
                              or {}).items()}
            except (TypeError, ValueError, AttributeError) as e:
                logger.warning("[deletions] %s genre affinity unreadable — "
                               "scoring without genre stats: %r", category, e)
                taste_unreadable.append(spec("task.del.taste.genre"))
                ts_genres = {}
            encrypted = db.query(EncryptedTasteVector).filter(
                EncryptedTasteVector.user_id == user_id,
                EncryptedTasteVector.media_category == category
            ).first()
            if encrypted and encrypted.encrypted_blob:
                # A v1-encrypted blob degrades loudly, never silently zeroes
                # every taste signal.
                try:
                    _blob = json.loads(encrypted.encrypted_blob)
                    if not isinstance(_blob, dict):
                        raise ValueError(f"blob is a {type(_blob).__name__}")
                except (TypeError, ValueError) as e:
                    # same loud degrade as the v1 gate below: no taste
                    # vector, anchors or owner feedback this run
                    logger.warning("[deletions] %s taste blob is corrupt — "
                                   "scoring WITHOUT taste signals until the "
                                   "next taste rebuild rewrites it: %r", category, e)
                    taste_unreadable.append(spec("task.del.taste.vector"))
                    _blob = {}
                if _blob.get("version") == 1:
                    logger.warning("[deletions] %s taste blob is encrypted "
                                   "(v1) — scoring WITHOUT taste signals "
                                   "until the next taste rebuild rewrites it", category)
                    taste_unreadable.append(spec("task.del.taste.vector"))
                    _blob = {}
                user_vector = _blob.get("embedding")
                # Global calibration anchors from the last taste rebuild keep
                # stored scores comparable across runs.
                _p10, _p90 = _blob.get("cal_p10"), _blob.get("cal_p90")
                if _p10 is not None and _p90 is not None and (_p90 - _p10) > 1e-3:
                    cal_anchors = (float(_p10), float(_p90))
                # Corpus mean (anchors in a blob that carries it are centered
                # ones), plus the drop centroid and its anchors for the penalty.
                corpus_mean = _blob.get("corpus_mean")
                drop_vector = _blob.get("drop_embedding")
                taste_clusters, cal_anchors = _deletion_taste_basis(_blob, cal_anchors)
                _d10, _d90 = _blob.get("drop_cal_p10"), _blob.get("drop_cal_p90")
                drop_anchors = ((float(_d10), float(_d90))
                                if _d10 is not None and _d90 is not None
                                and (_d90 - _d10) > 1e-3 else None)
                # A recorded dislike nudges a candidate up the deletion list,
                # recorded praise nudges it down (soft: taste mismatch rules).
                disliked_lc = {(t or "").lower()
                               for t in _blob.get("disliked_titles") or []}
                feedback_sentiment_lc = {}
                for _fb in _blob.get("explicit_feedback") or []:
                    _ft = (_fb.get("title") or "").lower()
                    if _ft:   # chronological list — the latest statement wins
                        # (sentiment, weight): weight > 1 = a verdict on a
                        # Curatarr-recommended title; entries without it read 1.0.
                        feedback_sentiment_lc[_ft] = (
                            _fb.get("sentiment"),
                            float(_fb.get("weight") or 1.0),
                        )

        # Protections, category-scoped: they match by identifier (often a
        # bare title), so a protected band must not shield a same-named film.
        # NULL category rows protect everywhere.
        from sqlalchemy import or_ as _or
        _prot_rows = db.query(ProtectedMedia.identifier, ProtectedMedia.source).filter(
            ProtectedMedia.user_id == user_id,
            _or(ProtectedMedia.category == category,
                ProtectedMedia.category.is_(None)),
        ).all()
        protected = {p.identifier for p in _prot_rows}
        # The judge's own protections apart: an artist the owner rated down
        # outranks them (owner_low_artists); a manual one never.
        judge_protected = {p.identifier for p in _prot_rows if p.source == "judge"}

        # Keep-cooldown: a title the owner kept (proposal 'rejected') stays
        # out of the pool for a while. A cooldown, not a protection: after it
        # lapses the judge looks again. Category-scoped like the protections.
        _REJECT_COOLDOWN_DAYS = KEEP_COOLDOWN_DAYS
        rejected_recent: set[str] = set()
        try:
            from src.database.models import DeletionProposal as _DP
            from datetime import datetime as _rcdt, timedelta as _rctd
            _rc_cutoff = _rcdt.utcnow() - _rctd(days=_REJECT_COOLDOWN_DAYS)
            _rc_rows = (
                db.query(_DP.title, _DP.tmdb_id)
                .filter(_DP.user_id == user_id,
                        _DP.status == "rejected",
                        _DP.resolved_at >= _rc_cutoff,
                        (_DP.category == category) | (_DP.category.is_(None)))
                .all()
            )
            for _r in _rc_rows:
                if _r.title:
                    rejected_recent.add(_r.title)
                if _r.tmdb_id is not None:
                    rejected_recent.add(str(_r.tmdb_id))
            if rejected_recent:
                logger.info("[deletions] %s: keep-cooldown active for %d recently "
                            "rejected title(s) (%dd)", category,
                            len(_rc_rows), _REJECT_COOLDOWN_DAYS)
        except Exception as e:
            guard_failures.append(spec("task.del.guard.cooldown"))
            logger.warning("[deletions] keep-cooldown load failed: %s", e, exc_info=True)

        # Titles the curator took a position on in recent chat are not
        # proposed: the pitch does not know the discussion and would contradict
        # it. Manual deletion still works.
        from src.database.models import ConversationMessage
        from datetime import datetime as _dt, timedelta as _td
        cutoff = _dt.utcnow() - _td(days=60)
        candidate_titles = {item.get("title") for item in arr_items if item.get("title")}
        curator_positioned: set[str] = set()
        # One read of the recent assistant text, matched in Python: a query
        # per candidate would be thousands per run.
        try:
            _rows = (db.query(ConversationMessage.content)
                     .filter(ConversationMessage.user_id == user_id,
                             ConversationMessage.role == "assistant",
                             ConversationMessage.created_at >= cutoff)
                     .all())
            _blob = " | ".join((r.content or "") for r in _rows)
            if _blob:
                curator_positioned = positioned_titles(_blob, candidate_titles)
        except Exception as e:
            guard_failures.append(spec("task.del.guard.stances"))
            logger.warning("[deletions] curator-stance scan failed: %s", e, exc_info=True)
        if curator_positioned:
            logger.info(
                "[deletions] %d/%d candidates skipped — curator already positioned on them in chat: %s",
                len(curator_positioned), len(candidate_titles),
                ", ".join(sorted(curator_positioned)[:5])
                + (", ..." if len(curator_positioned) > 5 else ""),
            )

        # Any watch activity in the last 90 days vetoes a proposal: the title
        # is in use (mid-binge or just finished).
        from src.database.models import WatchHistoryEntry
        watched_cutoff = _dt.utcnow() - _td(days=90)
        recent_watched: set[str] = set()
        try:
            rows = (
                db.query(WatchHistoryEntry.title, WatchHistoryEntry.series_title)
                .filter(
                    WatchHistoryEntry.user_id == user_id,
                    WatchHistoryEntry.viewed_at >= watched_cutoff,
                    # Same media family only: a played track must not veto a
                    # same-named video candidate.
                    (WatchHistoryEntry.media_type == "music"
                     if category == "music"
                     else WatchHistoryEntry.media_type != "music"),
                )
                .all()
            )
            for r in rows:
                # a music row's title is a song, the candidates are artists
                if r.title and category != "music":
                    recent_watched.add(r.title)
                if r.series_title:
                    recent_watched.add(r.series_title)
        except Exception as e:
            guard_failures.append(spec("task.del.guard.recent_watch"))
            logger.warning("[deletions] watch-history veto check failed: %s", e,
                           exc_info=True)
        # Log the overlap with the candidates, not the whole set.
        recent_watched_in_pool = candidate_titles & recent_watched
        if recent_watched_in_pool:
            logger.info(
                "[deletions] %d/%d candidates skipped — recently watched (last 90d): %s",
                len(recent_watched_in_pool), len(candidate_titles),
                ", ".join(sorted(recent_watched_in_pool)[:5])
                + (", ..." if len(recent_watched_in_pool) > 5 else ""),
            )


    # Plex user ratings, music only: Kometa overwrites ``userRating`` on
    # movies and shows with platform ratings. Per artist (lowercase), since
    # Lidarr proposals are artist-scoped: one 4-star track protects the artist.
    user_rating_by_artist: dict[str, float] = {}
    low_artists: set[str] = set()
    if category == "music":
        try:
            from src.database.models import PlexRating
            from sqlalchemy import func as _sqlfunc
            with get_db_session() as _rdb:
                rating_rows = (
                    _rdb.query(
                        _sqlfunc.lower(PlexRating.artist_name).label("artist_lc"),
                        _sqlfunc.max(PlexRating.rating).label("max_rating"),
                    )
                    .filter(
                        PlexRating.user_id == user_id,
                        PlexRating.artist_name.isnot(None),
                    )
                    .group_by(_sqlfunc.lower(PlexRating.artist_name))
                    .all()
                )
            user_rating_by_artist = {
                (r.artist_lc or ""): float(r.max_rating)
                for r in rating_rows if r.artist_lc
            }
            if user_rating_by_artist:
                hard_protected_count = sum(
                    1 for v in user_rating_by_artist.values()
                    if v >= HARD_PROTECT_THRESHOLD
                )
                logger.info(
                    "[deletions] loaded %d artist ratings (%d at ≥4 stars → hard-protected)",
                    len(user_rating_by_artist), hard_protected_count,
                )
            low_artists = _load_owner_low_artists(user_id, user_rating_by_artist, REAL_LISTEN_MS)
        except Exception as e:
            guard_failures.append(spec("task.del.guard.artist_ratings"))
            logger.warning("[deletions] artist-rating preload failed: %s", e,
                           exc_info=True)
    try:
        household_tastes = _load_household_tastes(user_id, category)
    except Exception as e:
        logger.warning("[deletions] %s: household taste profiles unreadable - "
                       "scored on the owner's taste alone: %r", category, e)
        household_tastes = []
    return {
        "household_tastes": household_tastes,
        "guard_failures": guard_failures,
        "taste_unreadable": taste_unreadable,
        "lang_directive_str": lang_directive_str,
        "user_vector": user_vector,
        "taste_blurb": taste_blurb,
        "disliked_lc": disliked_lc,
        "feedback_sentiment_lc": feedback_sentiment_lc,
        "cal_anchors": cal_anchors,
        "corpus_mean": corpus_mean,
        "drop_vector": drop_vector,
        "drop_anchors": drop_anchors,
        "taste_clusters": taste_clusters,
        "ts_genres": ts_genres,
        "protected": protected,
        "judge_protected": judge_protected,
        "rejected_recent": rejected_recent,
        "candidate_titles": candidate_titles,
        "curator_positioned": curator_positioned,
        "recent_watched": recent_watched,
        "user_rating_by_artist": user_rating_by_artist,
        "owner_low_artists": low_artists,
        "score_log": [] if score_log.deletion_due(user_id, category) else None,
    }


async def _apply_keep_values(user_id: int, category: str, scored_candidates: list) -> list | None:
    """Move each candidate's score by what the owner wants kept or gone.

    Two sources, over every candidate, since a delete reason can lift a title
    from far down the ranking: the learned considerations (a keep principle stated about one title reaches new,
    never-discussed ones; soft and capped, never a hard protection) and the
    typed keep and delete reasons (services/keep_aspects). Returns the
    re-ranked shortlist without the titles pushed under the bar, or None
    when the considerations could not be read: no candidate is judged
    without its learned protections.
    """
    from src.services.episodic_memory import ask_about_saying, retrieve_considerations_many
    from src.services.title_vectors import title_profile
    _CONSIDER_CAP = 45.0
    _consider_slice = list(scored_candidates)       # stays put while the ranking is re-sorted
    _profiles = [title_profile(c["item"]) for c in _consider_slice]
    # One batched lookup: the memories are decoded once.
    try:
        _cons_all = await retrieve_considerations_many(
            user_id, _profiles, media_category=category, top_k=6)
        # A saying about something else moves nothing. The slice is ranked, so
        # the titles nearest to a proposal are asked about first.
        _cons_all = await saying_fit.fitting(
            category, [c["item"] for c in _consider_slice], _cons_all,
            ask=ask_about_saying)
    except Exception as e:
        # No lookup is not "no keep-value": deferred to the next scan.
        logger.warning("[deletions] considerations lookup failed — "
                       "deferred: %s", e)
        _cons_all = None
    for _ci, cand in enumerate(_consider_slice):
        if _cons_all is None:
            cand["considerations_failed"] = True
            continue
        cons = _cons_all[_ci]
        keep_pts = round(min(_CONSIDER_CAP, sum(c["strength"] for c in cons) * 30.0), 1)
        cand["considerations"] = cons
        cand["keep_value_pts"] = keep_pts
        cand["score"] = cand["score"] - keep_pts
    _cons_failed = sum(1 for c in _consider_slice if c.get("considerations_failed"))
    if _consider_slice and _cons_failed == len(_consider_slice):
        return None
    if _cons_failed:
        scored_candidates = [c for c in scored_candidates
                             if not c.get("considerations_failed")]
    if any(c.get("keep_value_pts") for c in _consider_slice):
        scored_candidates.sort(key=_judge_order, reverse=True)
        _before = len(scored_candidates)
        scored_candidates = [c for c in scored_candidates
                             if c["score"] > SHORTLIST_SCORE or c.get("owner_low")]
        _dropped = _before - len(scored_candidates)
        _protected = [(c["item"].get("title"), c["keep_value_pts"])
                      for c in _consider_slice if c.get("keep_value_pts")]
        logger.info(
            "[deletions] learned considerations nudged %d item(s); %d fell below "
            "the bar (soft-kept). Protected: %s",
            len(_protected), _dropped, _protected[:8],
        )

    # Typed reasons: a title, franchise, person, genre, theme or style the
    # owner named moves the score (a keep reason down, a delete reason up),
    # and "Why?" says which and where it was said. Memories that became such
    # reasons are skipped by the considerations above (episodic_memory).
    from src.services.keep_aspects import aspect_points, store_breadth, topic_context
    try:
        _items = [c["item"] for c in _consider_slice]
        _tp = await topic_context(user_id, category, _items)
        _ap = await run_read(aspect_points, user_id, category, _items, _tp)
        await store_breadth(user_id, category)
    except Exception as e:  # noqa: BLE001 - no reasons this run: the scan goes on without them
        logger.warning("[deletions] %s: keep reasons not applied: %s", category, e)
        _ap = {}
    if _ap:
        for _i, _hit in _ap.items():
            cand = _consider_slice[_i]
            cand["aspect_factors"] = _hit["factors"]
            cand["score"] = cand["score"] + _hit["points"]
        scored_candidates.sort(key=_judge_order, reverse=True)
        _before = len(scored_candidates)
        scored_candidates = [c for c in scored_candidates
                             if c["score"] > SHORTLIST_SCORE or c.get("owner_low")]
        logger.info(
            "[deletions] %s: keep reasons moved %d candidate(s), %d fell below the bar: %s",
            category, len(_ap), _before - len(scored_candidates),
            "; ".join(f"{_consider_slice[i]['item'].get('title')!r} {h['points']:+g}"
                      for i, h in list(_ap.items())[:8]))
    return scored_candidates


async def _soulsync_follows(category: str, candidate_titles: set) -> set[str] | None:
    """The artists the owner follows in SoulSync, normalised; other
    categories follow nobody. A followed artist is the owner's decision to
    keep it: its watchlist would fetch every new release again anyway.

    None when SoulSync is configured but not answering: the caller stops
    the run, since an empty follow list would make followed artists
    deletable.
    """
    if category != "music":
        return set()
    from src.services.soulsync_client import norm_name as _ss_norm
    from src.services.soulsync_client import watchlist_artists, _configured as _ss_on
    _names = await watchlist_artists()
    if _names is None and _ss_on():
        return None
    followed = {_ss_norm(n) for n in _names or []}
    _hit = sorted(t for t in candidate_titles if _ss_norm(t) in followed)
    if _hit:
        logger.info("[deletions] %d/%d candidates skipped — followed in SoulSync: %s",
                    len(_hit), len(candidate_titles), ", ".join(_hit[:5])
                    + (", ..." if len(_hit) > 5 else ""))
    return followed


def _comparison_space(ctx: dict, category: str) -> tuple[
        list, Optional[np.ndarray], Callable, Optional[tuple], Optional[tuple]]:
    """Where the run takes its cosines: the owner's taste vectors, the drop
    centroid and the mapping for each candidate's embedding, plus the cosine
    and drop anchors that belong to that space. ``ctx`` is the input
    loader's result and is not changed."""
    user_vector = ctx["user_vector"]
    cal_anchors = ctx["cal_anchors"]
    corpus_mean = ctx["corpus_mean"]
    drop_vector = ctx["drop_vector"]
    drop_anchors = ctx["drop_anchors"]
    taste_clusters = ctx["taste_clusters"]
    # Text embeddings share a common cone; subtracting the corpus mean widens
    # the discriminative range and makes drop repulsion real. A blob carrying
    # corpus_mean computed its anchors in that centered space; a blob without
    # it stays uncentered end-to-end, never mixed.
    # A stored mean that is non-finite or from another embedding space is not
    # used, and the blob's anchors go with it (they belong to ITS centered
    # space): the run scores uncentered against batch anchors instead.
    _mean_v = None
    if corpus_mean:
        _m = _normalize_vec(corpus_mean)   # finiteness + shape check only
        if _m is not None and (not user_vector or len(user_vector) == len(corpus_mean)):
            _mean_v = np.asarray(corpus_mean, dtype=float)
        else:
            logger.warning("[deletions] %s: stored corpus mean is unusable "
                           "(non-finite or wrong dimension) — scoring uncentered "
                           "against batch anchors until the next taste rebuild",
                           category)
            cal_anchors = drop_anchors = None

    def _cmp_vec(vec):
        vn = _normalize_vec(vec)
        if vn is None or _mean_v is None:
            return vn
        if vn.shape != _mean_v.shape:
            return None
        c = vn - _mean_v
        n = np.linalg.norm(c)
        return c / n if n > 1e-12 else None

    if taste_clusters:
        user_cmps = [v for v in (_cmp_vec(c.get("embedding"))
                                 for c in taste_clusters) if v is not None]
    else:
        _u = _cmp_vec(user_vector) if user_vector else None
        user_cmps = [_u] if _u is not None else []
    drop_cmp = _cmp_vec(drop_vector) if drop_vector else None
    return user_cmps, drop_cmp, _cmp_vec, cal_anchors, drop_anchors


async def _prelim_candidates(ctx: dict, category: str, arr_items: list, followed: set[str],
                             user_cmps: list, drop_cmp, cmp_vec: Callable,
                             step: Callable) -> list[dict]:
    """Every library item the run may propose, in library order, with what
    the score reads: rating, taste and drop-centroid cosines, household fits.
    ``ctx`` is the input loader's result; ``cmp_vec`` maps an embedding into
    the run's comparison space, ``step`` reports scoring progress."""
    from src.services.soulsync_client import norm_name as _ss_norm
    protected = ctx["protected"]
    judge_protected = ctx.get("judge_protected") or set()
    rejected_recent = ctx["rejected_recent"]
    curator_positioned = ctx["curator_positioned"]
    recent_watched = ctx["recent_watched"]
    user_rating_by_artist = ctx["user_rating_by_artist"]
    household_tastes = ctx.get("household_tastes") or []
    prelim: list[dict] = []
    hard_protect_skipped: list[str] = []   # for the post-loop log line
    cosine_failures: list[str] = []        # one WARNING per run, after the loop

    # Embeddings and cached ratings in bulk, off the event loop: one Chroma
    # get per 1000 ids and one batched cache query, not a round trip per item.
    # Deliberately unfiltered: a copy of the skip filters below would drift,
    # silently costing items their embedding; fetching skipped ones is cheap.
    from src.vector_store.chromadb_wrapper import run_chroma
    _prefetched_embeddings, _ratings_by_key = await asyncio.gather(
        run_chroma(_chroma_get_by_ids, [
            str(it.get("plex_rating_key") or it.get("tmdb_id") or it.get("title"))
            for it in arr_items
        ]),
        asyncio.to_thread(_bulk_cached_ratings, arr_items, category),
    )

    for _idx, item in enumerate(arr_items):
        # Pure CPU from here (filters, one NumPy dot per item) — yield now and
        # then so a library of thousands never holds the loop in one stretch.
        # No transaction is open across this await.
        if _idx % 250 == 0:
            step(_idx, len(arr_items), "score")
            if _idx:
                await asyncio.sleep(0)
        title = item.get("title")
        tmdb_id = str(item.get("tmdb_id")) if item.get("tmdb_id") is not None else ""
        owner_low = owner_low_rated(category, title, ctx["owner_low_artists"])

        _hits = {x for x in (title, tmdb_id) if x and x in protected}
        # A judge protection gives way to an artist the owner rated down; a
        # manual one never does.
        if _hits and not (owner_low and _hits <= judge_protected):
            continue

        if followed and _ss_norm(title) in followed:
            continue

        # Nothing on disk (a monitored Lidarr artist without files): deleting
        # frees no space, so it is no proposal and no judge call.
        if not (item.get("size_mb") or 0):
            continue

        # Keep-cooldown: the user said "Keep" recently.
        if title in rejected_recent or tmdb_id in rejected_recent:
            continue

        # A title the curator discussed in chat: a pitch would contradict it.
        if title and title in curator_positioned:
            continue

        # Consumed in the last 90 days: the strongest sign a title matters,
        # which the score cannot see. An artist the owner rated down is the
        # stronger statement (hearing an artist is how it gets rated).
        if title and title in recent_watched and not owner_low:
            continue

        # Kids/family content: judged against the owner's own taste it only
        # yields category errors; deleting it stays a manual decision.
        item_genres = item.get("genres", "")
        if isinstance(item_genres, list):
            item_genres = ", ".join(item_genres)
        gl = (item_genres or "").lower()
        if "children" in gl or "family" in gl or "kids" in gl:
            continue

        # Music: the owner's highest rating of the artist; 4 stars or more
        # (Plex 8.0) excludes it, a lower one is a score term.
        user_rating = None
        if category == "music" and title:
            user_rating = user_rating_by_artist.get(title.lower())
            if user_rating is not None and user_rating >= HARD_PROTECT_THRESHOLD:
                hard_protect_skipped.append(title)
                continue

        # Rating: every *arr source, else the enrichment cache, else neutral.
        arr_rating, rating_breakdown = _aggregate_arr_rating(item)
        _, cached_rating, _ = (_ratings_by_key.get(_rating_cache_key(item, category))
                               or (None, None, []))

        if arr_rating > 0:
            effective_rating = arr_rating
        elif cached_rating and cached_rating > 0:
            # a zero is "no rating", never a real 0/10
            effective_rating = cached_rating
            rating_breakdown = {"tmdb_cache": round(cached_rating, 2)}
        else:
            # Unrated (obscure titles, no votes yet): a neutral 5.5, so they
            # are judged on taste fit, not punished for a missing score.
            effective_rating = 5.5
            rating_breakdown = {}

        size_gb = (item.get("size_mb", 0) or 0) / 1024

        # Taste cosine of the item's embedding (keyed "{service}:{arr_id}",
        # carried as plex_rating_key) against the owner's taste. Stored
        # embeddings are raw, so both sides are normalised (cmp_vec) first;
        # the caller maps the cosine to a mismatch, calibrated on the batch.
        doc_id = str(item.get("plex_rating_key") or item.get("tmdb_id") or title)
        item_vector_res = _prefetched_embeddings.get(doc_id)
        item_vec = item_vector_res.get("embedding") if item_vector_res else None
        cosine = None
        drop_cos = None
        if item_vec is not None and user_cmps:
            try:
                iv_c = cmp_vec(item_vec)
                if iv_c is not None:
                    # MAX over centroids: one strong interest match counts,
                    # a blend of unrelated interests doesn't dilute it.
                    cosine = max(float(np.dot(u, iv_c)) for u in user_cmps)
                    if drop_cmp is not None:
                        drop_cos = float(np.dot(drop_cmp, iv_c))
            except Exception as e:
                # counted, reported once after the loop: per-item warnings
                # would flood the log on one bad shape across the library
                cosine_failures.append(f"{title!r}: {e!r}")
                cosine = None
        # A non-finite cosine is no taste evidence: it falls to the genre /
        # no-taste branch below instead of mapping to maximum mismatch.
        if cosine is not None and not math.isfinite(cosine):
            cosine = None
        if drop_cos is not None and not math.isfinite(drop_cos):
            drop_cos = None

        hh_fits = _household_fits(item_vec, household_tastes) if (
            item_vec is not None and household_tastes) else []
        prelim.append({
            "item": item,
            "cosine": cosine,
            "drop_cos": drop_cos,
            "hh_fits": hh_fits,
            "size_gb": size_gb,
            "rating": effective_rating,
            "rating_breakdown": rating_breakdown,
            "arr_rating": arr_rating,
            "cached_rating": cached_rating,
            "user_rating": user_rating,
        })

    if cosine_failures:
        logger.warning("[deletions] %s: taste cosine failed for %d candidate(s) — "
                       "scored without taste fit (first: %s)",
                       category, len(cosine_failures), cosine_failures[0])

    # Answers "why is <artist> not in the list?" without a database dig.
    if hard_protect_skipped:
        preview = ", ".join(sorted(hard_protect_skipped)[:5])
        more = f", +{len(hard_protect_skipped) - 5} more" if len(hard_protect_skipped) > 5 else ""
        logger.info(
            "[deletions] hard-protected by ≥ 4-star user rating: %d artist(s) — %s%s",
            len(hard_protect_skipped), preview, more,
        )
    return prelim


async def _music_play_maps(
        user_id: int) -> tuple[dict, dict, Callable[[str], list[str]]] | None:
    """The owner's real music listens per artist, from ONE grouped read:
    (plays by folded name, plays by artist mbid, the name-variant function).
    None when the read fails (logged); the caller stops the run."""
    plays_by_name: dict = {}
    plays_by_mbid: dict = {}
    try:
        from sqlalchemy import func as _f, or_ as _or
        from src.database.connection import get_db_session as _gds
        from src.database.models import WatchHistoryEntry as _W
        from src.services.watch_status import _artist_variants

        def _load_play_rows() -> list:
            # A GROUP BY over every music play: on a worker thread, not the loop.
            with _gds() as _pdb:
                # Skipped tracks (under REAL_LISTEN_MS) are not listening
                # depth: an artist the owner keeps skipping earns no protection.
                return (_pdb.query(_f.lower(_W.series_title),
                                   _W.artist_mbid, _f.count(_W.id))
                        .filter(_W.user_id == user_id,
                                _W.media_type == "music",
                                _or(_W.completed == True,  # noqa: E712
                                    _W.view_offset_ms >= REAL_LISTEN_MS))  # type: ignore[arg-type]  # a Column comparison is SQL, not a bool
                        .group_by(_f.lower(_W.series_title),
                                  _W.artist_mbid)
                        .all())

        for _nm, _mb, _n in await asyncio.to_thread(_load_play_rows):
            if _nm:
                plays_by_name[_nm] = plays_by_name.get(_nm, 0) + _n
            if _mb:
                plays_by_mbid[_mb] = plays_by_mbid.get(_mb, 0) + _n
    except Exception as _e:
        logger.warning("[deletions] music: play-map build failed: %s", _e, exc_info=True)
        return None
    return plays_by_name, plays_by_mbid, _artist_variants


def _cosine_calibration(category: str, prelim: list[dict],
                        cal_anchors: Optional[tuple]) -> tuple[float, float]:
    """The cosine anchors taste-mismatch is stretched between. Embedding
    cosines are anisotropic and cluster in a narrow band, so a raw
    (1 - cosine) hardly varies; mapping p10..p90 onto [0, 1] spreads the
    mismatch over the full range. Stored anchors from the last taste rebuild
    were taken over the whole category corpus, so the same item scores the
    same across runs; without them the batch's own cosines set the band."""
    _cos_vals = [p["cosine"] for p in prelim if p["cosine"] is not None]
    if cal_anchors:
        _lo, _hi = cal_anchors
        _anchor_src = "global"
    else:
        _lo, _hi = _cosine_anchors(_cos_vals)
        _anchor_src = "batch"
    logger.info(
        "[deletions] %s: %d/%d candidates have embeddings; cosine anchors "
        "p10=%.3f p90=%.3f (%s)",
        category, len(_cos_vals), len(prelim), _lo, _hi, _anchor_src,
    )
    return _lo, _hi


async def _score_candidates(ctx: dict, category: str, prelim: list[dict],
                            lo: float, hi: float, tech_idx: dict,
                            drop_anchors: Optional[tuple],
                            plays_by_name: dict, plays_by_mbid: dict,
                            variants_fn: Optional[Callable[[str], list[str]]]) -> list[dict]:
    """The shortlist: every candidate scoring above SHORTLIST_SCORE, or rated
    down by the owner, with its score terms kept apart for the card's
    "Why?". ``lo``/``hi`` are the cosine anchors, ``tech_idx`` the tech
    profiles, the play maps are empty outside music. Unsorted. A
    ``ctx["score_log"]`` list collects every scored item, also under the bar."""
    from src.services.size_norms import size_outlier
    ts_genres = ctx["ts_genres"]
    disliked_lc = ctx["disliked_lc"]
    feedback_sentiment_lc = ctx["feedback_sentiment_lc"]
    scored_candidates: list[dict] = []
    score_all: Optional[list] = ctx.get("score_log")
    _play_protected: list = []
    _taste_src_counts = {"embedding": 0, "genre": 0, "none": 0}
    for p in prelim:
        # Taste source: items lack an embedding NOT at random (enrichment
        # failures, obscure titles), so genre affinity stands in; only items
        # with neither get the neutral value, with a visible reason code.
        if p["cosine"] is not None:
            mismatch = _cosine_to_mismatch(p["cosine"], lo, hi)
            taste_src = "embedding"
        else:
            _genres = [g.strip().lower()
                       for g in (p["item"].get("genres") or "").split(",")
                       if g.strip()]
            _overlap = sum(ts_genres.get(g, 0) for g in _genres)
            if ts_genres and _genres:
                # damped to [0.3, 0.6]: coarse metadata must not produce
                # extreme verdicts either way
                mismatch = 0.6 - 0.3 * min(1.0, _overlap)
                taste_src = "genre"
            else:
                # no evidence: held under the shortlist bar (NO_TASTE_MISMATCH)
                mismatch = NO_TASTE_MISMATCH
                taste_src = "none"
        _taste_src_counts[taste_src] += 1
        # Mismatch is the dominant signal (0-80); the rating swing protects
        # above 5/10 and penalises below, the owner's own stars weigh most.
        # Size is outlier-based: only bitrate bloat for its class scores,
        # capped under the mismatch; log1p of the size without a tech profile.
        _it = p["item"]
        _tp = (tech_idx.get(("tmdb", _it.get("tmdb_id")))
               or tech_idx.get(("tvdb", _it.get("tvdb_id"))))
        # The first call loads the norms table (main DB), the rest hit its cache.
        _so = await run_read(size_outlier, _tp["media_type"], _tp["resolution"], _tp["codec"],
                             _tp["mb_per_min"],
                             is_remux=_tp.get("is_remux", False)) if _tp else None
        if _so:
            size_pts = (min(SIZE_PTS_CAP, (_so["ratio"] - 1.0) * 12.0)
                        if _so["verdict"] == "bloated" else 0.0)
        else:
            size_pts = min(SIZE_PTS_CAP, math.log1p(p["size_gb"]) * 5)
        rating_swing = (p["rating"] - 5.0) * 4
        user_rating_swing = (
            (p["user_rating"] - 5.0) * 6 if p["user_rating"] is not None else 0.0
        )
        # Explicit owner feedback (taste blob): recorded dislike pushes the
        # candidate toward a pitch, recorded praise pulls it away. Soft on
        # purpose — well below the mismatch signal and the consider cap.
        _tl = (p["item"].get("title") or "").lower()
        _sent, _fb_weight = feedback_sentiment_lc.get(_tl) or (None, 1.0)
        # Latest statement wins: recorded praise overrides the dislike list,
        # which counts only for titles without a feedback statement.
        if _sent == "negative":
            feedback_swing = 15.0 * min(_fb_weight, 2.0)
        elif _sent == "positive":
            feedback_swing = -15.0 * min(_fb_weight, 2.0)
        elif _tl in disliked_lc:
            feedback_swing = 15.0
        else:
            feedback_swing = 0.0
        # Drop centroid: similarity to the owner's ABANDONED items pushes
        # toward deletion, stretched by its own anchors and capped at 20
        # points, soft under the 80-point mismatch.
        drop_penalty = 0.0
        if p.get("drop_cos") is not None and drop_anchors:
            d_lo, d_hi = drop_anchors
            drop_penalty = 20.0 * max(0.0, min(1.0, (p["drop_cos"] - d_lo)
                                               / (d_hi - d_lo)))
        # Listening depth (music): repeated plays protect in the pre-rank.
        play_prot = 0.0
        if category == "music":
            _pl = plays_by_mbid.get(_it.get("musicbrainz_id") or "", 0)
            if not _pl and variants_fn and plays_by_name:
                for _v in variants_fn(_it.get("title") or ""):
                    _pl = max(_pl, plays_by_name.get(_v, 0))
            play_prot = _play_protection(_pl)
            if play_prot >= 10.0:
                _play_protected.append((_it.get("title"), _pl, round(play_prot, 1)))
        # Household taste: only against the owner's EMBEDDING mismatch (the
        # members' fit is an embedding measure too).
        hh_pts, hh_name = 0.0, None
        if taste_src == "embedding" and p.get("hh_fits"):
            _n, _fit, _w = max(p["hh_fits"], key=lambda f: f[1] * f[2])
            hh_pts, hh_name = mismatch * 80 * _w * _fit, _n
            _sn, _sfit, _ = max(p["hh_fits"], key=lambda f: f[1])
            if _sfit >= HOUSEHOLD_TASTE_STRONG_FIT:
                p["item"]["_household_taste"] = {"name": _sn, "fit": round(_sfit, 2)}
        del_score = mismatch * 80 + size_pts - rating_swing - user_rating_swing + feedback_swing + drop_penalty - play_prot - hh_pts
        _owner_low = owner_low_rated(category, p["item"].get("title"), ctx["owner_low_artists"])
        if del_score > SHORTLIST_SCORE or _owner_low or score_all is not None:
            _cand = {
                "item": p["item"],
                "score": del_score,
                # Rated down by the owner: shortlisted whatever the
                # score, judged first (owner_low_artists).
                "owner_low": _owner_low,
                # The same terms, kept apart for the card's "Why?" (the
                # keep-rules term is added below, once it is known).
                "score_terms": dict(
                    mismatch=mismatch, taste_src=taste_src, size_pts=size_pts,
                    size_gb=round(p["size_gb"], 1),
                    size_ratio=(_so["ratio"] if _so and _so["verdict"] == "bloated" else None),
                    rating=p["rating"], rating_swing=rating_swing,
                    user_rating=p["user_rating"], user_rating_swing=user_rating_swing,
                    feedback_swing=feedback_swing, drop_penalty=drop_penalty,
                    play_prot=play_prot,
                    plays=(_pl if category == "music" else 0),
                    household_taste_pts=hh_pts, household_name=hh_name,
                ),
                "mismatch": mismatch,
                "taste_source": taste_src,   # embedding / genre / none
                "rating_breakdown": p["rating_breakdown"],
                "rating": p["rating"],
                "arr_rating": p["arr_rating"],
                "cached_rating": p["cached_rating"],
                "user_rating": p["user_rating"],   # Plex stars (music) for the pitch
                "cosine": p["cosine"],
            }
            if del_score > SHORTLIST_SCORE or _owner_low:
                scored_candidates.append(_cand)
            if score_all is not None:
                score_all.append(_cand)

    if _taste_src_counts["genre"] or _taste_src_counts["none"]:
        logger.info(
            "[deletions] %s taste sources: %d embedding, %d genre-fallback, "
            "%d without any taste signal (neutral 0.5)",
            category, _taste_src_counts["embedding"],
            _taste_src_counts["genre"], _taste_src_counts["none"],
        )
    if _play_protected:
        logger.info(
            "[deletions] listening-depth protection on %d artist(s): %s",
            len(_play_protected),
            ", ".join(f"{t} ({n} plays, -{pts})" for t, n, pts in _play_protected[:8]),
        )
    return scored_candidates


# The legacy pitch path's critique axes (one is drawn per pitch).
_PITCH_AXES = [
    ("PACING & RHYTHM",         "sluggishness, filler, runtime waste, episodic drag"),
    ("CHARACTER AGENCY",        "passive protagonists, stagnant dynamics, motivations that don't move"),
    ("CRAFT & EXECUTION",       "static frames, low-effort production, sloppy direction, flat mixing — whatever 'low effort' looks like for the medium"),
    ("PREMISE & WORLDBUILDING", "trope reliance, broken internal logic, gimmickry, lazy lore"),
    ("THEMATIC EMPTINESS",      "no satire, no critique, no point — entertainment as wallpaper"),
    ("CULTURAL DATEDNESS",      "era-stuck assumptions, aged-poorly tropes, requires niche cultural memory"),
]
# Music has its own axes: film angles make no sense for an artist, and
# every axis must be answerable from the metadata (genre, scene, themes,
# mood), never from sound the model has not heard.
_PITCH_AXES_MUSIC = [
    ("GENRE & SCENE FIT",  "how their genre/scene sits against the user's core sound"),
    ("EMOTIONAL REGISTER", "the mood/intensity their music trades in vs the user's preferred register"),
    ("CULTURAL PLACEMENT", "era/scene baggage — dated, niche or novelty for this listener"),
    ("THEMATIC SUBSTANCE", "the themes their catalogue centres vs what the user values"),
    ("CATALOGUE DEPTH",    "a one-note / novelty act vs a substantive body of work"),
    ("LIBRARY REDUNDANCY", "whether the user's library already owns this lane, done better"),
]


async def _legacy_pitches(user_id: int, category: str, scored_candidates: list[dict],
                          pitch_model: str, judge_host: OllamaHost, lang_directive_str: str,
                          taste_blurb: str, _msg: Callable[["str | dict"], None]) -> list[dict]:
    """The deletion run without the pillar judge (PILLARS_ENABLED off): one
    taste-mismatch pitch per title for the ten best-scored candidates, all
    inside one curator gate on the run's model and host. No pool here."""
    final_proposals: list[dict] = []

    # One random critique axis per pitch, so a batch doesn't read alike; the
    # prompt lets the model pick another when the axis doesn't fit.
    import random as _rand

    # Memories of this category only.
    memories = await retrieve_memories(user_id, "deletion reasons nostalgia classics", top_k=5, media_category=category)
    memory_context = format_memories_for_context(memories)

    # One curator gate for the whole batch: the model stays loaded throughout.
    from src.services.llm_priority import curator_start, curator_done
    top_pitch_set = scored_candidates[:10]
    # Watch status of the pitched titles, in one query: neutral context the
    # curator weighs (see _watch_pitch_line), never a score nudge.
    from src.services.watch_status import watched_lookup as _watched_lookup
    watch_status_map = await run_read(
        _watched_lookup, user_id, [c["item"].get("title") for c in top_pitch_set],
        category=category)
    # A household member's keep makes it the owner's call; an unreadable
    # keep leaves the title for the next scan.
    member_keeps = await run_read(_member_keeps_for, user_id,
                                  [c["item"] for c in top_pitch_set], category)
    _msg(spec("task.del.scored_pitches", cat=cat_label(category), n=num(len(scored_candidates)),
              top=len(top_pitch_set)))
    _run_lane = await curator_start(f"deletion pitches: {category}",
                                    exclusive_model=pitch_model, role="judge")
    try:
        for _pidx, cand in enumerate(top_pitch_set, start=1):
            item = cand["item"]
            if member_keeps.get(_idx_key(item), []) is None:
                continue      # household keeps unreadable: decided next scan
            _msg(spec("task.del.pitch", cat=cat_label(category), i=_pidx, of=len(top_pitch_set),
                      title=(item.get("title") or "?")[:50]))

            overview       = item.get("overview") or item.get("description")
            overview_fenced = (fence_untrusted("arr_overview", overview, 800) if overview
                               else "No description available.")
            year           = item.get("year", "Unknown Year")

            # Genres: the enrichment cache's richer tags over the arr field.
            arr_rating_raw  = cand["arr_rating"]          # weighted-avg across all ARR sources
            rating_breakdown = cand["rating_breakdown"]   # per-source dict for the prompt
            rating_ctx, _, cached_genres = await asyncio.to_thread(
                _get_cached_rating, item, category)

            genres_raw = cached_genres or item.get("genres", [])
            genres_str = ", ".join(genres_raw) if isinstance(genres_raw, list) else str(genres_raw)

            # Every source on its own line, so the critique can be checked
            # against more than one consensus.
            if rating_breakdown:
                source_labels = {
                    "tmdb":       "TMDB",
                    "imdb":       "IMDb",
                    "rt":         "Rotten Tomatoes (audience score, 0-10)",
                    "metacritic": "Metacritic (0-10)",
                    "tmdb_cache": "TMDB (enrichment cache)",
                    "legacy":     "ARR (legacy flat)",
                    "flat":       "ARR (flat)",
                }
                breakdown_lines = "\n".join(
                    f"    · {source_labels.get(src, src)}: {val:.1f}/10"
                    for src, val in rating_breakdown.items()
                )
                rating_block = (
                    f"RATING (weighted across sources, {arr_rating_raw:.1f}/10):\n"
                    f"{breakdown_lines}"
                )
            elif rating_ctx:
                rating_block = f"RATING: {rating_ctx}"
            elif arr_rating_raw and arr_rating_raw > 0:
                rating_block = f"RATING: {arr_rating_raw:.1f}/10 (source: ARR metadata)"
            else:
                rating_block = (
                    "RATING: No external rating data available for this item. "
                    "DO NOT assume it is low quality. Base your critique ONLY on the "
                    "synopsis and taste mismatch. Defer judgment on quality entirely — "
                    "focus only on relevance fit."
                )

            # Film ratings don't apply to an artist: the owner's own stars, else
            # taste fit alone.
            if category == "music":
                _ur = cand.get("user_rating")
                if _ur and _ur > 0:
                    rating_block = (
                        f"USER RATING: {_ur / 2.0:.1f}/5 stars — the user's OWN "
                        f"rating of this artist (a strong personal signal; a low "
                        f"score means they don't care for them)."
                    )
                else:
                    rating_block = (
                        "RATING: none — the user hasn't rated this artist and no "
                        "objective music score applies. Judge ONLY on how their "
                        "sound fits the user's taste; do NOT invent or cite any "
                        "rating (no TMDB/IMDb — those are for films)."
                    )

            vocab_guideline = _get_vocab_guideline(category, genres_str)

            # Sampling with replacement: no axis is "used up" within a batch.
            axis_label, axis_hint = _rand.choice(
                _PITCH_AXES_MUSIC if category == "music" else _PITCH_AXES
            )

            # The cached verified data (no LLM), so the curator reasons from
            # facts; empty when nothing is cached (then the thin item fields).
            from src.services.media_enricher import ensure_verified_data, format_verified_block
            # Every id the item carries: the cache keys anime and shows by
            # anilist_id / tvdb_id, not tmdb_id.
            verified_block = await run_read(
                format_verified_block,
                # The curator gate is held: no summariser here.
                await ensure_verified_data(
                    item.get("title") or "", category,
                    tmdb_id=item.get("tmdb_id"),
                    tvdb_id=item.get("tvdb_id"),
                    anilist_id=item.get("anilist_id"),
                    anidb_id=item.get("anidb_id"),
                    plex_rating_key=item.get("plex_rating_key"),
                    year=item.get("year"),
                    allow_summarizer=False,
                )
            )
            if verified_block:
                item_details = verified_block
            else:
                item_details = (
                    "ITEM DETAILS:\n"
                    f"- Title: {item.get('title')} ({year})\n"
                    f"- Genres: {genres_str or 'Unknown'}\n"
                    f"- Synopsis:\n{overview_fenced}"
                )
            # Only a thin synopsis: the hedge makes the curator say so.
            data_poor_block = NO_VERIFIED_DATA_HEDGE if not verified_block else ""

            # The owner's learned considerations for this item: weighed, not obeyed.
            from src.services.episodic_memory import format_considerations_for_pitch
            considerations_block = format_considerations_for_pitch(
                cand.get("considerations") or [])

            # Candidate's own watch status — neutral context the curator weighs.
            watch_block = _watch_pitch_line(watch_status_map.get(item.get("title")))

            # Size is an argument only for a bitrate outlier of its class.
            from src.services.size_norms import size_context_for
            size_ctx_block = "" if category == "music" else await run_read(
                size_context_for,
                tmdb_id=item.get("tmdb_id"), tvdb_id=item.get("tvdb_id"),
                plex_rating_key=item.get("plex_rating_key"),
                media_type=category)

            if category == "music":
                # An artist, not a film: no synopsis, no film ratings.
                prompt = f"""[MODE: SURGICAL DELETION PITCH — MUSIC]
You are Curatarr, an uncompromising, elite MUSIC curator. Pitch the deletion of this MUSIC ARTIST from the user's library.

{lang_directive_str}

ARTIST: {item.get('title')}
GENRES / STYLE: {genres_str or 'Unknown'}
{rating_block}
{verified_block}

REASON FOR DELETION CONSIDERATION: their sound is a mismatch with the user's music taste.
{f'USER MUSIC TASTE: {taste_blurb}' if taste_blurb else ''}
{f'KNOWN EXCEPTIONS & MEMORIES: {memory_context}' if memory_context else ''}
{considerations_block}
{data_poor_block}

{vocab_guideline}
{_FORBIDDEN_CROSS_DOMAIN}

PRIMARY CRITIQUE ANGLE for this pitch: {axis_label} ({axis_hint}).
If this angle genuinely doesn't fit, pick a different one — but do NOT default to the blacklisted crutch phrases.

CRITICAL RULES AND GUARDRAILS:
1. MAX 2 SENTENCES. Concise, highly opinionated, ruthless.
2. THIS IS A MUSIC ARTIST — never a film, show, book, episode, or a single "track". Call them an artist / act / band. There is NO plot and NO synopsis. NEVER invent a biography, a film or novel of the same name, an album, a song, a release year, or a rating you were not given. A same-named movie is NOT this artist — do not describe it.
3. CRITIQUE FROM METADATA — YOU HAVE NOT HEARD THEM: you have their genre, scene, themes and mood tags, NOT the audio. Critique how their genre/scene and emotional register clash with the user's sound, using the music vocabulary above. Do NOT invent production, mix, compression, dynamics, timbre or "polish/sheen" qualities you cannot hear, and never cite a rating as proof of how they sound.
4. SYNTHESIZE, DON'T QUOTE: use the USER MUSIC TASTE to understand what they value, then critique in YOUR OWN words — don't lift phrasings.
{_blacklist_rule(5)}
6. NO ANCHORING: do not name specific artists from the user's taste summary.
7. NO ECHOING: never start with "Given your…" or "Since you like…". State why this artist fails to earn its space.
8. NO TECH TALK: no file sizes, gigabytes, or vector distances; and NO film ratings (TMDB / IMDb / Rotten Tomatoes do not apply to music).

{UNTRUSTED_RULE}"""
            else:
                prompt = f"""[MODE: SURGICAL DELETION PITCH]
You are Curatarr, an uncompromising, elite media curator. Pitch the deletion of this item.

{lang_directive_str}

{item_details}
{rating_block}

REASON FOR DELETION CONSIDERATION: Mismatch with user taste profile.
{f'USER TASTE SUMMARY: {taste_blurb}' if taste_blurb else ''}
{f'KNOWN EXCEPTIONS & MEMORIES: {memory_context}' if memory_context else ''}
{considerations_block}
{watch_block}
{data_poor_block}
{size_ctx_block}

{vocab_guideline}
{_FORBIDDEN_CROSS_DOMAIN}

PRIMARY CRITIQUE ANGLE for this pitch: {axis_label} ({axis_hint}).
If this angle genuinely doesn't fit the item, pick a different one — but do NOT default to the blacklisted crutch phrases.

CRITICAL RULES AND GUARDRAILS:
1. MAX 2 SENTENCES. Be concise, highly opinionated, and ruthless.
2. STRICT FACTUAL ACCURACY: Respect the objective qualities, genres, and synopsis. Do NOT invent false negatives to justify deletion.
3. INTRINSIC CRITIQUE: Critique the item's inherent structural or thematic flaws and explain how they clash with the user's demands. Use the domain vocabulary above.
4. SYNTHESIZE, DON'T QUOTE: Use the USER TASTE SUMMARY to UNDERSTAND what they value, then critique the item in YOUR OWN vocabulary. Do not lift adjectives, tropes, or phrasings from the summary — those are reference signals, not template fragments.
{_blacklist_rule(5)}
6. NO ANCHORING: Do not explicitly name titles from the User Taste Summary.
7. NO ECHOING: Never start with "Given your…" or "Since you like…". State why the item fails to earn its space.
8. SIZE — DOWNSCALE NOTE, NEVER A DELETE REASON: Mention file size / bitrate ONLY if a SIZE CONTEXT line is present above (it now appears solely for genuine bloat outliers + duplicates). If there is NO SIZE CONTEXT line, do NOT mention size, gigabytes, bitrate or vector distance AT ALL. When it IS present: the pitch stands or falls on taste/premise alone — size argues a DOWNSCALE of the file, never deletion of the work, so at most close with ONE factual aside that even a keep should carry a downscale flag (cite the concrete ratio from the line, "≈3.7× the typical 1080p bitrate", not a vague genre framing). NEVER call a small / low-bitrate file "wasted storage" — a small file wastes nothing.
9. PREMISE & FIT — NOT A REVIEW: You have this item's premise, themes and metadata, NOT a screening of it. Argue why its premise / genre / themes CLASH with the user's taste. Do NOT pass verdicts on execution you cannot know — no "static", "hollow", "melodramatic stalemate", "flat", "lands/doesn't land", no claims about pacing, acting or direction — unless that judgement is explicitly in the data above. For fact-based works (history, true events, documentary) a known outcome is NOT a flaw: never call it "predictable".
10. RESPECT ACCLAIM — TASTE-FIT, NOT QUALITY: If the data shows strong acclaim (high RT / Metacritic, major awards, a documented milestone), you MUST acknowledge it, and the deletion is a pure TASTE-FIT call — never a quality verdict. Frame it honestly: "acclaimed / well-made, but not your lane — it's X, you want Y." NEVER label a highly-rated or award-winning title "narrative wallpaper", "flaccid", "worthless", or low-effort: calling a 97%-rated, multi-award film garbage is a factual error that wrecks your credibility. A work can be excellent AND a poor fit for THIS user — say exactly that.

{UNTRUSTED_RULE}"""

            pitch = await _call_llm(prompt, skip_priority=True,
                                    model_override=pitch_model, host=judge_host)
            # None (a failed call) or "" (only <think> tags) would be a card
            # without reasoning: ask once more, then the honest fallback.
            if not pitch or not pitch.strip():
                logger.warning(
                    "[deletions] empty pitch for %r — retrying once", item.get("title"),
                )
                pitch = await _call_llm(prompt, skip_priority=True,
                                        model_override=pitch_model, host=judge_host)
            if not pitch or not pitch.strip():
                logger.warning(
                    "[deletions] pitch still empty for %r — using honest fallback",
                    item.get("title"),
                )
                pitch = (
                    "Curatarr flagged this as a poor fit for your taste but couldn't "
                    "write its reasoning. Use Discuss to ask why."
                )
            size_mb = item.get("size_mb") or 0
            # The score runs to about 125: /100, clamped, is the confidence.
            _keepers = member_keeps.get(_idx_key(item))
            _floor = ({"_guard": "household_floor", "_guard_detail": _keepers[0]}
                      if _keepers else None)
            final_proposals.append({
                "title": item.get("title"),
                "pitch": pitch,
                "confidence": min(0.99, max(0.10, cand["score"] / 100)),
                "score_factors": _with_guard(_score_factors(cand), cand, _floor),
                # A member asked to keep it: "Your call", never a plain cut.
                "stagnant": bool(_keepers),
                "judged_on": judge_host.profile,
                "size_mb": size_mb,
                "size_gb": round(size_mb / 1024, 1),
                "arr_id": item.get("arr_id"),
                "service": item.get("service", ""),
                "arr_url": item.get("arr_url", ""),
                "path": item.get("path"), "added": item.get("added"),
                # Resolving ids, so a discussion can enrich the title later.
                "tvdb_id": item.get("tvdb_id"),
                "tmdb_id": item.get("tmdb_id"),
                # Latest file import, stored on the proposal; None without one.
                "latest_activity_at": item.get("latest_activity_at"),
                # The scheduler groups proposals by this key.
                "category": category,
            })
    finally:
        # Gate free means VRAM free: a separate pitch model leaves with it.
        if pitch_model != (settings.CURATOR_MODEL or settings.BASE_CURATOR_MODEL):
            try:
                from src.services.llm_priority import evict_if_resident
                await evict_if_resident(pitch_model, url=_run_lane.url)
            except Exception as _ee:  # noqa: BLE001 - teardown; keep_alive frees VRAM anyway
                logger.debug("[deletions] pitcher evict failed: %s", _ee)
        curator_done(lane=_run_lane)

    return final_proposals


async def _judge_setup(category: str, _msg: Callable[["str | dict"], None]
                       ) -> Optional[tuple[OllamaHost, str, str, str]]:
    """(host, fallback node, bake, bake digest) the whole run judges and
    pitches with, or None when the node is away (the run is recorded as
    waiting). The pitcher bake when configured and installed, else the
    curator bake: resolved once per run, install probe included, so a bad
    name falls back visibly instead of turning every verdict into EVALUATE,
    and named on the card."""
    from src.services.llm_priority import resolve_pitcher_model
    from src.services.ollama_hosts import PcUnavailable
    # The host, like the bake, is resolved ONCE per run: the evidence is
    # budgeted for its window and constitution, and verdict and pitch must
    # come from the same machine - the one the bake is looked up on.
    try:
        judge_host = host_for("judge")
    except PcUnavailable as e:
        # Split install: deletion verdicts wait for the node, never
        # the NAS's small model. The callers check judge_ready() first;
        # this catches a PC that left in between. Nothing is written.
        logger.info("[deletions] %s: %s - run deferred", category, e)
        from src.services.pc_host import node_name
        _msg(spec("task.del.waiting", cat=cat_label(category), node=node_name()))
        # Recorded as a stopped run: its stored proposals must stay (the
        # callers supersede only what a run actually judged).
        _record_deletion_run(category, stopped=spec("task.del.waiting_node", node=node_name()))
        return None
    # The node away for JUDGE_FALLBACK_HOURS: the server judges with its own
    # model, and the banner says so.
    from src.services.ollama_hosts import judge_fallback
    _fallback = ""
    if judge_fallback():
        from src.services.pc_host import node_name
        _fallback = node_name()
        _msg(spec("task.del.fallback", cat=cat_label(category), node=_fallback))
    pitch_model = await resolve_pitcher_model(judge_host.url)
    from src.services import verdict_cache
    # Stored verdicts are valid only for these exact weights.
    pitch_digest = await verdict_cache.bake_digest(judge_host.url, pitch_model)
    _msg(spec("task.del.model", cat=cat_label(category), model=pitch_model))
    logger.info("[deletions] %s: run model = %s on %s (%s profile)", category,
                pitch_model, judge_host.url, judge_host.profile)
    return judge_host, _fallback, pitch_model, pitch_digest


async def _prejudge_warmup(category: str, scored_candidates: list[dict], judge_cap: int,
                           _msg: Callable[["str | dict"], None]) -> None:
    """Fetch what the judge reads for the titles about to be judged:
    significance, reception, dialogue metrics, Wikidata.

    Runs before the curator gate is taken: a summarizer call inside it would
    evict the resident judge, so there the evidence is only read from cache.
    Never raises; a title whose top-up fails is judged, or deferred by the
    evidence gates, on what is on file."""
    from collections import Counter
    try:
        from src.services.enrichment_state import log_topup_failure
        from src.services.media_enricher import topup_significance
        from src.services.reception import topup_reception
        from src.services.wikidata import topup_wikidata
        from src.services.subtitle_signals import topup_subtitle_metrics
        _warm_slice = scored_candidates[:judge_cap]
        _wc: CounterT[str] = Counter()

        def _ids_of(_it):
            return dict(tmdb_id=_it.get("tmdb_id"), tvdb_id=_it.get("tvdb_id"),
                        plex_rating_key=_it.get("plex_rating_key"),
                        year=_it.get("year"))

        async def _warm_significance():
            # Serial on purpose: the summarizer loads once and distills
            # the batch title by title.
            for _c in _warm_slice:
                _it = _c["item"]
                try:
                    if await asyncio.wait_for(topup_significance(
                            _it.get("title"), category, **_ids_of(_it)),
                            timeout=20.0):
                        _wc["sig"] += 1
                except Exception as _e:
                    # A miss stays unchecked and the judge defers the title.
                    log_topup_failure(logger, "[deletions] warm-up significance",
                                      _it.get("title"), _e)

        # Plain HTTP / Plex reads without the GPU, each patching only its own
        # cache fields (write_fields): safe next to the summarizer pass and
        # for a few titles at a time.
        _net_sem = asyncio.Semaphore(4)

        async def _warm_net(_it):
            async with _net_sem:
                _ids = _ids_of(_it)
                try:
                    if await asyncio.wait_for(topup_reception(
                            _it.get("title"), category, **_ids), timeout=20.0):
                        _wc["rec"] += 1
                except Exception as _e:
                    log_topup_failure(logger, "[deletions] warm-up reception",
                                      _it.get("title"), _e)
                # Only here can dialogue metrics be fetched: build_evidence
                # runs inside the gate and reads what is on disk.
                try:
                    if await asyncio.wait_for(topup_subtitle_metrics(
                            _it.get("title"), category,
                            tmdb_id=_it.get("tmdb_id"),
                            tvdb_id=_it.get("tvdb_id")), timeout=25.0):
                        _wc["sub"] += 1
                except Exception as _e:
                    log_topup_failure(logger, "[deletions] warm-up dialogue",
                                      _it.get("title"), _e)
                try:
                    if await asyncio.wait_for(topup_wikidata(
                            _it.get("title"), category,
                            tmdb_id=_it.get("tmdb_id"), tvdb_id=_it.get("tvdb_id"),
                            plex_rating_key=_it.get("plex_rating_key")),
                            timeout=25.0):
                        _wc["wd"] += 1
                except Exception as _e:
                    log_topup_failure(logger, "[deletions] warm-up wikidata",
                                      _it.get("title"), _e)

        await asyncio.gather(_warm_significance(),
                             *(_warm_net(_c["item"]) for _c in _warm_slice))
        _warmed, _warmed_rec, _warmed_wd, _warmed_sub = (
            _wc["sig"], _wc["rec"], _wc["wd"], _wc["sub"])
        if _warmed or _warmed_rec or _warmed_wd or _warmed_sub:
            _msg(spec("task.del.warmed", cat=cat_label(category), sig=_warmed, rec=_warmed_rec,
                      wd=_warmed_wd, sub=_warmed_sub))
            logger.info("[deletions] %s: pre-judge warm-up added %d article(s), "
                        "%d reception record(s), %d wikidata record(s), "
                        "%d dialogue profile(s)",
                        category, _warmed, _warmed_rec, _warmed_wd,
                        _warmed_sub)
    except Exception as _e:
        # Judging goes on with what is cached; the evidence gates defer
        # anything the warm-up was meant to fill.
        logger.warning("[deletions] pre-judge warm-up failed: %s", _e,
                       exc_info=True)


@dataclass
class _JudgeRun:
    """What the judge loop of one deletion run has counted so far; the run
    report and the Deletions banner are written from it."""
    judged: int = 0                # verdicts that spend the cap
    reused: int = 0                # verdicts taken from verdict_cache
    thin_skipped: int = 0
    misfiled_skipped: int = 0
    unchecked_skipped: int = 0
    watch_unknown_skipped: int = 0
    signal_unknown_skipped: int = 0
    household_floored: int = 0
    stature_floored: int = 0
    owner_floored: int = 0
    consecutive_outages: int = 0
    # Why titles got no verdict, by llm_errors.LLMFailure value. A real
    # EVALUATE is not in here: the model looked and could not decide.
    fail_kinds: CounterT[str] = field(default_factory=Counter)
    # Deferred for want of data: filled after the run, biggest first.
    fill_later: list[dict] = field(default_factory=list)
    stopped: "str | dict" = ""     # why the run ended before its cap

    @property
    def deferred(self) -> int:
        """Titles left for a later run because their data was not there."""
        return (self.thin_skipped + self.misfiled_skipped + self.unchecked_skipped
                + self.signal_unknown_skipped + self.watch_unknown_skipped)


async def generate_deletion_proposals(
    user_id: int,
    arr_items: list,
    category: str = "movie",
    monitor_task=None,
) -> list:
    """Surgical Deletion: Identifies trash, protects classics, respects whitelists.

    Pass 99-fu5: optional ``monitor_task`` enables intra-function progress
    reporting via task_monitor. Without it, the function ran for 1-3
    minutes per category showing "Analysing N items" with no inner movement
    — and ~80% of the time was actually phase B (LLM pitch generation for
    the top 10 candidates), invisible to the user. Now the message updates
    at phase boundaries and per-pitch so it's obvious what's happening.
    """
    def _msg(text: "str | dict") -> None:
        """Best-effort task_monitor message update; no-op when called outside the scheduler/API task path."""
        if monitor_task is None:
            return
        try:
            from src.services.task_monitor import task_monitor as _tm
            _tm.update(monitor_task, message=text)
        except Exception:  # noqa: BLE001 - progress card only; the run is unaffected
            pass

    def _step(done: int, total: int, phase: str = "judge") -> None:
        """Inner progress of this category within the caller's card, in
        thousandths: scoring fills the first _SCORE_SHARE of them, judging
        the rest. The bar sat at 0% through both (e.g. "0 / 9,000" for a
        minute of "scoring 3,000 candidates")."""
        if monitor_task is None:
            return
        frac = min(1.0, max(0, done) / max(1, total))
        units = (int(_SCORE_SHARE * frac) if phase == "score"
                 else _SCORE_SHARE + int((1000 - _SCORE_SHARE) * frac))
        try:
            from src.services.task_monitor import task_monitor as _tm
            _tm.substep(monitor_task, units, 1000)
        except Exception:  # noqa: BLE001 - progress card only
            pass

    # The pool's open proposals, and the most this run could have to fill:
    # what it really fills is known once the candidates are scored (below).
    pooled = await run_read(_pooled, user_id, category)
    target_cuts, judge_cap = _run_caps(pool_size())

    _ctx = await asyncio.to_thread(_load_deletion_inputs, user_id, category, arr_items)
    if _ctx["guard_failures"]:
        _why = spec("task.del.why.guard", what=joined(_ctx["guard_failures"]))
        _msg(spec("task.del.not_proposing", cat=cat_label(category), why=_why))
        logger.warning("[deletions] %s: skipped — %s", category, word(_why, "en"))
        _record_deletion_run(category, stopped=_why)
        return []
    lang_directive_str = _ctx["lang_directive_str"]
    taste_blurb = _ctx["taste_blurb"]
    ts_genres = _ctx["ts_genres"]
    candidate_titles = _ctx["candidate_titles"]
    household_tastes = _ctx.get("household_tastes") or []
    if household_tastes:
        logger.info("[deletions] %s: household taste from %s", category,
                    ", ".join(f"{h['name']} ({h['items']} titles)" for h in household_tastes))
    taste_degraded = (spec("task.del.degraded", what=joined(_ctx["taste_unreadable"]))
                      if _ctx["taste_unreadable"] else "")

    followed = await _soulsync_follows(category, candidate_titles)
    if followed is None:
        _why = spec("task.del.why.watchlist")
        _msg(spec("task.del.not_proposing", cat=cat_label(category), why=_why))
        logger.warning("[deletions] %s: skipped — %s", category, word(_why, "en"))
        _record_deletion_run(category, stopped=_why)
        return []

    _msg(spec("task.del.scoring", cat=cat_label(category), n=num(len(arr_items))))
    user_cmps, drop_cmp, _cmp_vec, cal_anchors, drop_anchors = _comparison_space(_ctx, category)

    # Cold start: with neither a taste vector nor genre stats for this
    # category, every candidate would be ranked by size and rating alone —
    # the biggest files pitched first, on no evidence about the owner.
    if not user_cmps and not ts_genres:
        if _ctx["taste_unreadable"]:
            # a profile exists but is unreadable — not a cold start
            _why = spec("task.del.why.taste_unreadable", what=joined(_ctx["taste_unreadable"]))
            logger.warning("[deletions] %s: skipped — %s", category, word(_why, "en"))
        else:
            _why = spec("task.del.why.no_taste")
            logger.info("[deletions] %s: skipped — %s", category, word(_why, "en"))
        _msg(spec("task.del.not_proposing", cat=cat_label(category), why=_why))
        _record_deletion_run(category, stopped=_why)
        return []

    prelim = await _prelim_candidates(_ctx, category, arr_items, followed,
                                      user_cmps, drop_cmp, _cmp_vec, _step)

    _lo, _hi = _cosine_calibration(category, prelim, cal_anchors)
    # Tech-profile index for outlier-based size scoring — loaded once (a DB query
    # per candidate would be thousands). Empty when the tech sync hasn't run yet,
    # in which case size_pts falls back to today's blanket log1p below.
    from src.services.size_norms import load_tech_index
    _tech_idx = await asyncio.to_thread(load_tech_index)
    # Owner listening depth (music): ONE grouped query → per-artist plays by
    # folded name and by mbid. The score needs it for every candidate — the
    # per-item music_listening_stats call would be hundreds of round trips.
    _plays_by_name: dict = {}
    _plays_by_mbid: dict = {}
    _variants_fn: Optional[Callable[[str], list[str]]] = None
    if category == "music":
        _maps = await _music_play_maps(user_id)
        if _maps is None:
            # The play map IS the listening-depth protection: without it
            # every heavily played artist would score as if never played.
            _why = spec("task.del.why.depth")
            _msg(spec("task.del.not_proposing", cat=cat_label(category), why=_why))
            _record_deletion_run(category, stopped=_why, degraded=taste_degraded)
            return []
        _plays_by_name, _plays_by_mbid, _variants_fn = _maps
    scored_candidates = await _score_candidates(
        _ctx, category, prelim, _lo, _hi, _tech_idx, drop_anchors,
        _plays_by_name, _plays_by_mbid, _variants_fn)

    scored_candidates.sort(key=_judge_order, reverse=True)
    # The yardstick for "N months in the library": the judge reads one
    # title's age against the whole category's.
    from src.services.pillars import library_age_stats
    _ages = library_age_stats(arr_items)
    if _ages:
        for _c in scored_candidates:
            _c["item"]["_library_ages"] = _ages

    # Reused verdicts let the run walk past judge_cap, up to REUSE_FACTOR x more.
    _reach = judge_cap * (1 + REUSE_FACTOR)
    _kv_scored = await _apply_keep_values(user_id, category, scored_candidates)
    if _kv_scored is None:
        _why = spec("task.del.why.considerations")
        _msg(spec("task.del.not_proposing", cat=cat_label(category), why=_why))
        _record_deletion_run(category, stopped=_why, degraded=taste_degraded)
        return []
    scored_candidates = _kv_scored
    await asyncio.to_thread(score_log.log_deletion, user_id, category, _ctx.get("score_log"))
    # The pool: a stored proposal that is still a candidate stands, unjudged;
    # one that is not (watched, kept, protected, below the bar, gone) is
    # retired when the run is saved (pool_kept). Only the open slots are
    # judged. The legacy pitch path below has no pool.
    kept: set = set()
    pooling = bool(getattr(settings, "PILLARS_ENABLED", False))
    if pooling:
        from src.services.ollama_hosts import routed_host
        _host_now = routed_host("judge")
        _all_scored = scored_candidates
        kept, scored_candidates, target_cuts, judge_cap = _pool_plan(
            scored_candidates, pooled, getattr(_host_now, "profile", None))
        _POOL_FACTORS[category] = {
            str(c["item"].get("arr_id")): _score_factors(c)
            for c in _all_scored if str(c["item"].get("arr_id")) in kept}
        _reach = judge_cap * (1 + REUSE_FACTOR)
        if not target_cuts:
            _msg(spec("task.del.pool_full", cat=cat_label(category), n=len(kept)))
            logger.info("[deletions] %s: pool full (%d kept, %d retired), no judging",
                        category, len(kept), len(pooled.keys() - kept))
            _record_deletion_run(category, degraded=taste_degraded, kept=kept)
            return []
        logger.info("[deletions] %s: pool keeps %d, retires %d, judges for %d open slot(s)",
                    category, len(kept), len(pooled.keys() - kept), target_cuts)

    final_proposals: list[dict] = []

    # ── 4-PILLAR JUDGE PATH (PILLARS_ENABLED) ─────────────────────────────────
    # The LLM is the judge; the del_score above only PRE-RANKS who gets looked
    # at. Walk the ranking and rule on each candidate:
    #   CUT / STAGNANT → a deletion proposal (lazy monologue as the pitch);
    #                    STAGNANT carries stagnant=True so the card flags it as a
    #                    "your call" review rather than a hard cut
    #   HARD_KEEP /    → persisted to ProtectedMedia(source='judge') ONLY when a
    #   KEEP_WITH_FLAG    higher pillar (Household / Custodian / Resonance) keeps
    #                     it; a bare Ego(0) taste-match is NOT persisted (the
    #                     owner's own edge — re-judged each scan, never buried).
    #                     Persisted titles drop out of every future scan (phase A
    #                     excludes ALL ProtectedMedia) — the funnel self-leans.
    #   EVALUATE       → left alone, re-judged next scan
    # Keep judging DOWN the ranking until TARGET_CUTS proposals exist OR
    # JUDGE_CAP candidates are judged (a latency bound for a clean library).
    _setup = await _judge_setup(category, _msg)
    if _setup is None:
        return []
    judge_host, _fallback, pitch_model, pitch_digest = _setup
    from src.services import verdict_cache

    if getattr(settings, "PILLARS_ENABLED", False):
        from src.services.pillars import (GUARD_STANCE_VERSION, adjudicate, build_evidence,
                                          write_monologue)
        from src.services.llm_errors import INFRA, LLMFailure, describe
        from src.services.llm_priority import (curator_start, curator_done,
                                               evict_if_resident, gate_contested,
                                               wait_quiet)
        # A game already running: no warm-up (it can load the summariser) and
        # no gate. The scheduler's own check runs once per job; a manual
        # Analyze and every category after the first land here.
        _lane_ok, _lane_why = _judge_lane()
        if not _lane_ok:
            _msg(spec("task.del.not_assessing", cat=cat_label(category), why=_lane_why))
            logger.info("[deletions] %s: lane closed before the run (%s)",
                        category, word(_lane_why, "en"))
            _record_deletion_run(category, stopped=_lane_why, degraded=taste_degraded)
            return []
        run = _JudgeRun()
        _msg(spec("task.del.scored_pillars", cat=cat_label(category), n=num(len(scored_candidates))))
        await _prejudge_warmup(category, scored_candidates, judge_cap, _msg)
        _gate_label = f"deletion scan: {category}"
        # Two-bake split: the run's model is NOT the one chat answers on, so
        # every yield to a chat swaps ~20 GB each way. Re-acquiring the
        # instant the chat turn ends evicted the curator the user was still
        # talking to — and their follow-up evicted the pitcher again, two
        # full swaps per message. After a yield the run waits for the
        # conversation to settle before it takes the GPU back.
        _split_run = pitch_model != (settings.CURATOR_MODEL or settings.BASE_CURATOR_MODEL)
        _YIELD_QUIET_S = 90.0 if _split_run else 0.0
        _run_lane = await curator_start(_gate_label, exclusive_model=pitch_model, role="judge")
        # Whether THIS run currently owns a slot. The yield below drops it and
        # re-acquires; a cancel (scan stopped) landing in that re-acquire
        # leaves us holding nothing, and an unconditional curator_done() in
        # the finally would release the slot of whoever holds it now (the
        # waiting chat) — letting a third caller onto the GPU alongside it.
        _holds_gate = True
        # Evidence for the NEXT candidate is assembled while the GPU decodes
        # this one's verdict (DB reads, two CPU-embedder calls, cache reads —
        # none of it needs the model). {index: Task}; drained in the finally.
        _ev_ahead: dict = {}
        try:
            for _ci, cand in enumerate(scored_candidates):
                if (len(final_proposals) >= target_cuts or run.judged >= judge_cap
                        or _ci >= _reach):
                    break
                # YIELD between verdicts: a funnel run holds the gate for many
                # minutes; an interactive chat queued behind it should get the
                # GPU within ONE verdict, not after the whole category. The
                # semaphore wakes waiters FIFO, so release→re-acquire puts us
                # behind the waiting chat and we resume when it finishes.
                # exclusive_model on the RE-acquire is what evicts the chat's
                # curator again after an interjection — without it the next
                # adjudicate would load the pitcher AGAINST resident gemma.
                if gate_contested(_run_lane):
                    _msg(spec("task.del.yield", cat=cat_label(category)))
                    _holds_gate = False
                    curator_done(lane=_run_lane)
                    await wait_quiet(_YIELD_QUIET_S)
                    _run_lane = await curator_start(_gate_label, exclusive_model=pitch_model, role="judge")
                    _holds_gate = True
                # Checked AFTER a yield too: the chat we waited for can take
                # minutes, and a game started meanwhile is still a game.
                _lane_ok, _lane_why = _judge_lane()
                if not _lane_ok:
                    run.stopped = _lane_why
                    _msg(spec("task.del.stopping", cat=cat_label(category), why=_lane_why))
                    logger.info("[deletions] %s: lane closed mid-run (%s) — "
                                "stopping cleanly", category, word(_lane_why, "en"))
                    break
                if run.consecutive_outages >= _OUTAGE_STOP_AFTER:
                    _top = run.fail_kinds.most_common(1)[0][0]
                    run.stopped = describe(_top)
                    _msg(spec("task.del.stopping", cat=cat_label(category), why=run.stopped))
                    logger.warning("[deletions] %s: %d outages in a row (%s) — "
                                   "stopping the run", category,
                                   run.consecutive_outages, _top)
                    break
                item = cand["item"]
                run.judged += 1
                _step(run.judged, min(judge_cap, _reach, len(scored_candidates)))
                _msg(spec("task.del.judging", cat=cat_label(category), n=num(run.judged),
                          flagged=num(len(final_proposals)), target=num(target_cuts),
                          title=(item.get("title") or "?")[:50]))
                try:
                    # No session passed: build_evidence reads the DB in a short
                    # session of its own and closes it before its network calls.
                    _pre = _ev_ahead.pop(_ci, None)
                    ev = await (_pre if _pre is not None
                                else build_evidence(item, user_id, category,
                                                    host=judge_host))
                except Exception as e:
                    # Our code, not the model: no LLM call was made, so it
                    # neither counts as judged nor resets the outage streak.
                    logger.warning("[deletions] evidence failed for %r: %s",
                                   item.get("title"), e)
                    run.fail_kinds[LLMFailure.EVIDENCE.value] += 1
                    run.judged -= 1
                    continue
                try:
                    # Start the NEXT candidate's evidence now, before the skip
                    # gates below: a skipped candidate `continue`s past the
                    # judge call, and with the prefetch placed after the gates
                    # the following candidate's evidence (DB reads, embedder,
                    # network top-ups) was then built synchronously INSIDE the
                    # GPU slot. Not while Ollama is failing: the breaker above
                    # must be able to stop the run before any new work starts.
                    _nx = _ci + 1
                    if (run.consecutive_outages == 0 and _nx < len(scored_candidates)
                            and _nx not in _ev_ahead):
                        _ev_ahead[_nx] = asyncio.ensure_future(build_evidence(
                            scored_candidates[_nx]["item"], user_id, category,
                            host=judge_host))
                    # THIN-EVIDENCE GATE: no enrichment, no Wikipedia — only
                    # the arr synopsis stub. Judging that produces confident
                    # confabulation (invented "painfully safe" verdicts on a
                    # cult film). Skip until the enrichment
                    # walker has reached the title; it re-enters the funnel
                    # on the next scan with real facts. Costs no LLM call.
                    if (ev.get("flags") or {}).get("evidence_thin"):
                        run.fill_later.append(item)
                        run.thin_skipped += 1
                        run.judged -= 1
                        logger.info("[deletions] %s: skipping %r — no "
                                    "enrichment on file yet (thin-evidence "
                                    "gate)", category, item.get("title"))
                        continue
                    # MISFILED-RECORD GATE: the profile on file belongs to a
                    # different work (a Sonarr tmdbId one digit short can
                    # resolve a documentary to an unrelated film). The judge WILL notice the
                    # contradiction — and then reason from it, which is how a
                    # documentary came to be proposed for deletion because its
                    # own metadata was wrong. Skip; the re-resolution runs with
                    # the tvdb-authoritative id and it re-enters next scan.
                    if (ev.get("flags") or {}).get("evidence_mismatched"):
                        run.misfiled_skipped += 1
                        run.judged -= 1
                        logger.warning("[deletions] %s: skipping %r — the "
                                       "profile on file is another work "
                                       "(misfiled-record gate)",
                                       category, item.get("title"))
                        continue
                    # UNCHECKED-SIGNIFICANCE GATE: the same principle one
                    # layer deeper. Partial enrichment dodges the thin gate,
                    # but if significance was never SUCCESSFULLY checked the
                    # Custodian pillar is blind and "no documented stature"
                    # is an artifact of our own pipeline, not a fact about
                    # the work. The warm-up above just tried to fetch it; a
                    # definitive "no article exists" stamps checked and IS
                    # judgeable — only the transient/unfetched case defers,
                    # and the title re-enters the funnel next scan.
                    # NO-EVIDENCE GATE: no score, votes, reception or stature
                    # on record, and the owner and household never touched
                    # it. Missing data is no reason to delete; defer until a
                    # refresh or the owner's own play gives the verdict a fact.
                    if (ev.get("flags") or {}).get("reception_unknown"):
                        run.fill_later.append(item)
                        run.unchecked_skipped += 1
                        run.judged -= 1
                        logger.info("[deletions] %s: deferring %r — nothing "
                                    "on record about the work or from the "
                                    "household", category, item.get("title"))
                        continue
                    if (ev.get("flags") or {}).get("significance_unchecked"):
                        run.unchecked_skipped += 1
                        run.judged -= 1
                        logger.info("[deletions] %s: deferring %r — "
                                    "significance never checked; not judging "
                                    "a title on data we don't have yet",
                                    category, item.get("title"))
                        continue
                    # UNREADABLE-WATCH-DATA GATE: a failed lookup of who watched
                    # it is not "nobody watched it". Pillar III is the sacred
                    # pillar, and the owner's own plays are the strongest CUT
                    # signal there is — neither is guessed at. Deferred; the
                    # title re-enters the funnel next scan.
                    _fl = ev.get("flags") or {}
                    if _fl.get("household_unknown") or _fl.get("owner_watch_unknown"):
                        run.watch_unknown_skipped += 1
                        run.judged -= 1
                        logger.warning("[deletions] %s: deferring %r — watch "
                                       "history could not be read",
                                       category, item.get("title"))
                        continue
                    # UNREADABLE-OWNER-SIGNAL GATE: the owner's recorded
                    # verdicts, keep-reasons and taught principles are what
                    # keep a valued title from being cut on taste alone. Not
                    # being able to read them is not "the owner never said".
                    if _fl.get("owner_signal_unknown"):
                        run.signal_unknown_skipped += 1
                        run.judged -= 1
                        logger.warning("[deletions] %s: deferring %r — the "
                                       "owner's feedback, keep-reasons or "
                                       "principles could not be read",
                                       category, item.get("title"))
                        continue
                    # A verdict the model already gave on these exact inputs
                    # is reused: same answer, no GPU. It does not spend the
                    # cap (up to REUSE_FACTOR x the cap), so a run reaches
                    # further down the ranking - the reserve.
                    _vkey = verdict_cache.key(ev["facts"], ev.get("law_extra", ""),
                                              pitch_model, pitch_digest, judge_host)
                    verdict = await asyncio.to_thread(verdict_cache.get_verdict, _vkey)
                    if verdict is not None:
                        run.reused += 1
                        if run.reused <= judge_cap * REUSE_FACTOR:
                            run.judged -= 1
                    else:
                        verdict = await adjudicate(ev["facts"], model=pitch_model,
                                                   skip_priority=True,
                                                   law_extra=ev.get("law_extra", ""),
                                                   host=judge_host)
                        await asyncio.to_thread(verdict_cache.put_verdict, _vkey, verdict)
                except Exception as e:
                    # adjudicate never raises by contract; this is a bug guard.
                    logger.warning("[deletions] pillar judge failed for %r: %s",
                                   item.get("title"), e)
                    run.fail_kinds["unknown"] += 1
                    continue
                # adjudicate() turns its own failures into an EVALUATE that
                # carries _error and _error_kind: count those apart from a
                # real EVALUATE, by cause.
                if (verdict or {}).get("_error"):
                    kind = verdict.get("_error_kind") or "unknown"
                    run.fail_kinds[kind] += 1
                    try:
                        outage = LLMFailure(kind) in INFRA
                    except ValueError:
                        outage = False
                    if outage:
                        # An outage judged nothing: it does not spend the cap.
                        run.consecutive_outages += 1
                        run.judged -= 1
                    else:
                        run.consecutive_outages = 0
                    continue
                run.consecutive_outages = 0
                v = (verdict or {}).get("verdict")
                _model_v = v
                # HOUSEHOLD FLOOR: Pillar III decided in Python
                # (pillars._household_claim). A model — above all a small
                # one — can miss the sacred pillar under a strong taste
                # mismatch; another household member's genuine engagement
                # never ends in a CUT. Not a keep either: the owner decides.
                _claim = (ev.get("flags") or {}).get("household_claim")
                if v == "CUT" and _claim:
                    run.household_floored += 1
                    logger.warning("[deletions] %s: CUT on %r overruled — %s "
                                   "engaged with it (household floor)",
                                   category, item.get("title"), _claim)
                    verdict = {**verdict, "verdict": "STAGNANT",
                               "_guard": "household_floor",
                               "_guard_detail": _claim}
                    v = "STAGNANT"
                # STATURE FLOOR: a major honour in the evidence (Emmy, Grammy,
                # Oscar, ...) never ends in a CUT. Replayed over many benchmarked
                # judges on frozen evidence, nearly every such
                # CUT was a title the strongest judge keeps (an Emmy winner, a
                # Grammy winner, and so on). Not a keep either: the owner decides.
                _honours = (ev.get("flags") or {}).get("major_honours")
                if v == "CUT" and _honours:
                    run.stature_floored += 1
                    logger.info("[deletions] %s: CUT on %r turned into the owner's "
                                "call - %s (stature floor)",
                                category, item.get("title"), ", ".join(_honours))
                    verdict = {**verdict, "verdict": "STAGNANT",
                               "_guard": "stature_floor",
                               "_guard_detail": ", ".join(_honours)}
                    v = "STAGNANT"
                # OWNER-RATING FLOOR (owner_rating_floor): a keep of an artist
                # the owner rated one star or less becomes the owner's call.
                elif (_floored := owner_rating_floor(verdict, cand, _claim)) is not None:
                    run.owner_floored += 1
                    logger.info("[deletions] %s: %s on %r turned into the owner's call - "
                                "rated %s by the owner (owner-rating floor)",
                                category, v, item.get("title"), _floored["_guard_detail"])
                    verdict, v = _floored, "STAGNANT"
                # Kept past the verdict cache's 30 days (services/judge_record):
                # the Wrap-Up's court record reads the whole year.
                await judge_record.keep_verdict(
                    user_id, item, category, verdict, model_verdict=_model_v,
                    score=cand.get("score"), model=pitch_model, verdict_key=_vkey)
                if v in ("CUT", "STAGNANT"):
                    # Yield between the verdict and its monologue too: they
                    # are two full generations, and a chat queued during the
                    # verdict waited out both before the loop-top yield.
                    if gate_contested(_run_lane):
                        _msg(spec("task.del.yield", cat=cat_label(category)))
                        _holds_gate = False
                        curator_done(lane=_run_lane)
                        await wait_quiet(_YIELD_QUIET_S)
                        _run_lane = await curator_start(_gate_label, exclusive_model=pitch_model, role="judge")
                        _holds_gate = True
                    _guard = verdict.get('_guard') or ''
                    _variant = (f"{lang_directive_str}|{_guard}|v{GUARD_STANCE_VERSION}"
                                if _guard else f"{lang_directive_str}|")
                    pitch = await asyncio.to_thread(verdict_cache.get_pitch, _vkey, _variant)
                    if not pitch:
                        pitch = await write_monologue(
                            ev["facts"], verdict, model=pitch_model,
                            lang_directive=lang_directive_str, skip_priority=True,
                            host=judge_host)
                        await asyncio.to_thread(verdict_cache.put_pitch, _vkey, _variant,
                                                pitch or "")
                    if not pitch or not pitch.strip():
                        pitch = ("Curatarr flagged this title but couldn't write its "
                                 "reasoning. Use Discuss to ask why.")
                    _smb = item.get("size_mb") or 0
                    final_proposals.append({
                        "title": item.get("title"),
                        "pitch": pitch,
                        "confidence": min(0.99, max(0.10, cand["score"] / 100)),
                        "score_factors": _with_guard(_score_factors(cand), cand, verdict),
                        "size_mb": _smb,
                        "size_gb": round(_smb / 1024, 1),
                        "arr_id": item.get("arr_id"),
                        "service": item.get("service", ""),
                        "arr_url": item.get("arr_url", ""),
                        "path": item.get("path"), "added": item.get("added"),
                        "tvdb_id": item.get("tvdb_id"),
                        "tmdb_id": item.get("tmdb_id"),
                        "latest_activity_at": item.get("latest_activity_at"),
                        "stagnant": (v == "STAGNANT"),
                        "judged_on": judge_host.profile,
                        # The scheduler groups proposals by this key before
                        # writing rows; without it every nightly-scan proposal
                        # fell into the "movie" bucket (wrong tab + wrong
                        # supersede scope). The router path re-derives it from
                        # item_map, so only the scheduler ever noticed.
                        "category": category,
                    })
                elif v in ("HARD_KEEP", "KEEP_WITH_FLAG"):
                    # Over-protection fix: persist ONLY when a higher pillar
                    # (Household / Custodian / Resonance) is what keeps it. A bare
                    # Ego(0) taste-match is the owner's own edge — re-judged each
                    # scan, never persisted (persisting it would bury their picks).
                    if (verdict.get("protecting_pillar") or "").upper() in (
                            "HOUSEHOLD", "CUSTODIAN", "RESONANCE"):
                        await run_write(_persist_judge_protection,
                                        user_id, item, category, v, verdict)
                # EVALUATE / bare-Ego keep / None → neither propose nor protect.
        finally:
            for _t in _ev_ahead.values():
                _t.cancel()
            if _ev_ahead:
                # Reap them: an unawaited failed task logs "exception never
                # retrieved", and a cancel must land before the gate is freed.
                await asyncio.gather(*_ev_ahead.values(), return_exceptions=True)
            # Eager pitcher eviction BEFORE releasing the gate ("gate free ⇒
            # VRAM free"): a chat right after the run loads the curator
            # without waiting out the pitcher's 10m keep_alive. Guarded +
            # best-effort — an eviction hiccup must never eat the proposals.
            # Only as the holder: without the slot the GPU belongs to someone
            # else, whose model choice is not ours to touch.
            if _holds_gate:
                if pitch_model != (settings.CURATOR_MODEL or settings.BASE_CURATOR_MODEL):
                    try:
                        await evict_if_resident(pitch_model, url=_run_lane.url)
                    except Exception as _ee:  # noqa: BLE001 - teardown; keep_alive frees VRAM anyway
                        logger.debug("[deletions] pitcher evict failed: %s", _ee)
                curator_done(lane=_run_lane)
        _more = [spec(key, n=n) for key, n in (
            ("task.del.done.reused", run.reused), ("task.del.done.thin", run.thin_skipped),
            ("task.del.done.misfiled", run.misfiled_skipped),
            ("task.del.done.unchecked", run.unchecked_skipped),
            ("task.del.done.watch_unknown", run.watch_unknown_skipped),
            ("task.del.done.signal_unknown", run.signal_unknown_skipped),
            ("task.del.done.household", run.household_floored),
            ("task.del.done.stature", run.stature_floored),
            ("task.del.done.owner", run.owner_floored)) if n]
        if run.fill_later:
            from src.services.bg_tasks import track_task
            track_task(fill_deferred(category, run.fill_later), name=f"deletions-fill-{category}")
        if run.fail_kinds:
            _more.append(spec("task.del.done.failed", n=sum(run.fail_kinds.values()),
                              why=_failure_sentence(dict(run.fail_kinds))))
        if run.stopped:
            _more.append(spec("task.del.done.stopped", why=run.stopped))
        if taste_degraded:
            _more.append(spec("task.del.done.degraded", what=taste_degraded))
        _msg(spec("task.del.done_more" if _more else "task.del.done", cat=cat_label(category),
                  flagged=len(final_proposals), judged=run.judged, more=_more))
        _record_deletion_run(
            category, judged=run.judged, flagged=len(final_proposals),
            deferred=run.deferred,
            fail_kinds=dict(run.fail_kinds), stopped=run.stopped, degraded=taste_degraded,
            kept=kept, fallback=_fallback)
        return final_proposals

    return await _legacy_pitches(user_id, category, scored_candidates, pitch_model,
                                 judge_host, lang_directive_str, taste_blurb, _msg)


# ── PASS 81: LEVEL 2 RE-EVALUATION ────────────────────────────────────────────
#
# The standard deletion pitch is built from surface metadata: genre tags,
# synopsis, ratings, taste-mismatch vector distance. That's the right
# default — fast, cheap, calibrated. But it falls over on "Trojan Horse"
# titles: shows whose generic premise is a performative mask for
# subversion, deconstruction, or political allegory. The synopsis says
# "high school comedy" but the work is actually an identity-fragmentation
# study; the curator pitches deletion, the user knows better, and the gap
# is a credibility crater.
#
# Re-evaluation is a USER-INITIATED escape hatch: the user clicks the 🔍
# button next to Discuss. The button does NOT run a parallel LLM pipeline
# — it just opens the standard deletion-discussion thread and auto-sends
# a Level-2 challenge prompt as the user's first message. The curator
# answers via the existing /api/chat/message streaming pipeline, the
# verdict shows up live in the chat, the user can immediately follow up
# ("but check director X"), and memory extraction sees the whole thread.
#
# Why this routing instead of a dedicated endpoint: zero new queue, zero
# new LLM lifecycle to manage, streaming UX instead of a 30-90 s spinner,
# and the verdict becomes searchable conversation history instead of an
# appended blob on the proposal card. The Level-2 *prompt* lives in the
# frontend (see ``onReevaluateDeletion`` in frontend/js/app.js) — it's just a
# pre-filled chat input, no server help needed: the chat backend's
# ``_build_discuss_context_block`` already injects the item title +
# original verdict + synopsis as RAG, so the user-side prompt only carries
# the *challenge framing*.


async def score_arr_items(user_id: int, category: str, items: list, top_n: int = 50) -> list:
    """Rank ARR items by taste-fit before the top slice goes to the LLM.

    Pass 70: ranks primarily by SEMANTIC similarity — cosine ``np.dot`` of
    the user's taste embedding against each item's ChromaDB embedding. This
    is the mirror of the Pass-64 deletion scoring (recommend the *closest*,
    delete the *farthest*). The embedding is the real taste signal the engine
    computes; before this it was completely unused on the recommendation
    side — items were ranked only by crude genre-tag overlap.

    Items with no embedding yet (not enriched into ChromaDB) fall back to
    genre-affinity overlap. The two scores live on different scales, so we
    do NOT mix them in one sort: enriched items rank among themselves by
    cosine, un-enriched items among themselves by genre overlap, and the
    enriched group is placed first — we have real taste-fit data for those.
    ``monitored`` breaks ties and recorded dislikes group last (rank flags,
    not score bonuses — flat bonuses drowned the narrow cosine band).

    Unlike the old version this ALWAYS ranks — no early-out for small
    libraries. ``generate_recommendations`` only feeds the LLM the first ~30
    items, so order matters even when every item survives the top_n cut.
    """
    def _taste():
        with get_db_session() as db:
            tv = db.query(TasteVectorEntry).filter(TasteVectorEntry.user_id == user_id).first()
            type_data = json.loads(tv.genre_affinity or "{}") if (tv and tv.genre_affinity) else {}
            user_vector = None
            # Assigned only inside the blob branch below — a category with genre
            # stats but no blob yet (nothing embedded) raised UnboundLocalError.
            user_clusters = None
            theme = None
            neighbours = None
            corpus_mean = None
            centre_length = None
            disliked_lc: set = set()
            encrypted = db.query(EncryptedTasteVector).filter(
                EncryptedTasteVector.user_id == user_id,
                EncryptedTasteVector.media_category == category,
            ).first()
            if encrypted and encrypted.encrypted_blob:
                try:
                    _blob = json.loads(encrypted.encrypted_blob)
                    if not isinstance(_blob, dict):
                        raise ValueError(f"blob is a {type(_blob).__name__}")
                except (TypeError, ValueError) as e:
                    logger.warning("[recs] %s taste blob is corrupt — ranking "
                                   "without the taste vector until the next "
                                   "taste rebuild: %r", category, e)
                    _blob = {}
                if _blob.get("version") == 1:
                    logger.warning("[recs] %s taste blob is encrypted (v1) — "
                                   "ranking without the taste vector", category)
                    _blob = {}
                user_vector = _blob.get("embedding")
                user_clusters = _blob.get("cluster_centroids")
                theme = _blob.get("theme_centroid") if category == "music" else None
                if category == "music" and _blob.get("neighbours"):
                    from src.services.taste_engine import unpack_neighbours
                    neighbours = unpack_neighbours(_blob["neighbours"])
                    corpus_mean = _blob.get("corpus_mean")
                if category == "movie":
                    corpus_mean, centre_length = _blob.get("corpus_mean"), _blob.get("pre_norm")
                # its own step: one odd dislike entry used to throw away the
                # taste vector parsed just above
                try:
                    disliked_lc = {str(t).lower()
                                   for t in _blob.get("disliked_titles") or [] if t}
                except TypeError as e:
                    logger.warning("[recs] %s disliked_titles unreadable — ranking "
                                   "without recorded dislikes: %r", category, e)
        return (type_data, user_vector, user_clusters, disliked_lc, theme, neighbours,
                corpus_mean, centre_length)

    (type_data, user_vector, user_clusters, disliked_lc, theme, neighbours,
     corpus_mean, centre_length) = await run_read(_taste)

    ts = type_data.get(category, {}) if isinstance(type_data, dict) else {}
    genre_affinity = {g.lower(): s for g, s in (ts.get("genre_affinity") or {}).items()}

    # No taste signal at all → nothing to rank by; preserve the old
    # "just take the first top_n" behavior.
    if not user_vector and not genre_affinity and not theme:
        return items[:top_n]

    # Music: the THEME centre (taste engine stage 3) only ranks artists
    # that have no stored vector; the profile embedding finds the artists
    # a listener keeps, the theme centre does not. Artists are matched to
    # their facets by name.
    theme_blocks: dict = {}
    if theme:
        from src.vector_store.chromadb_wrapper import get_chroma_db, run_chroma
        try:
            theme_blocks = await run_chroma(lambda: get_chroma_db().theme_vectors_by_title(
                "music", [it.get("title") for it in items if it.get("title")]))
        except Exception as e:  # noqa: BLE001 - the old order stands
            logger.warning("[recs] music theme vectors unreadable - old ranking: %s", e)
            theme_blocks = {}

    # Rank flags, not score bonuses: the cosines sit in a narrow band, so a
    # flat bonus would outweigh the taste fit. As sort-tuple components
    # they only group (dislikes last) and break ties (monitored first).
    def _dislike_rank(item: dict) -> int:
        return 0 if (item.get("title") or "").lower() in disliked_lc else 1

    def _monitored_rank(item: dict) -> int:
        return 1 if item.get("monitored") else 0

    def _genre_score(item: dict) -> float:
        genres = [g.strip().lower() for g in (item.get("genres") or "").split(",") if g.strip()]
        return sum(genre_affinity.get(g, 0) for g in genres)

    def _genres_matched(item: dict) -> list:
        """The item's genres the user's affinity rates above zero, strongest
        first — the overlap the genre fallback ranks on, named for "Why?"."""
        genres = [g.strip() for g in (item.get("genres") or "").split(",") if g.strip()]
        hits = [g for g in genres if (genre_affinity.get(g.lower()) or 0) > 0]
        return sorted(hits, key=lambda g: -genre_affinity[g.lower()])[:3]

    # Music with enough history: a candidate scores the mean cosine of its
    # NEIGHBOUR_K nearest among the listener's heaviest artists, both sides
    # centred on the corpus mean (the embedding space is anisotropic). It
    # finds what a listener keeps better than the centre or the clusters.
    knn = None
    if neighbours is not None:
        from src.services.taste_engine import NEIGHBOUR_K
        _mu = np.asarray(corpus_mean, dtype=np.float32) if corpus_mean else None
        if _mu is not None and _mu.shape != (neighbours.shape[1],):
            _mu = None
        _p = neighbours - _mu if _mu is not None else neighbours
        _p = _p / np.maximum(np.linalg.norm(_p, axis=1, keepdims=True), 1e-12)
        knn = (_p, _mu, NEIGHBOUR_K)

    # Multimodal pairs rank by MAX over cluster centroids (ComiRec) — one
    # strong interest match wins; a blend of unrelated interests can't
    # dilute it. Single-centroid pairs behave exactly as before.
    if user_clusters:
        user_vecs_n = [v for v in (_normalize_vec(c.get("embedding"))
                                   for c in user_clusters) if v is not None]
    else:
        _un = _normalize_vec(user_vector) if user_vector else None
        user_vecs_n = [_un] if _un is not None else []

    # Films: what all of them share is taken off both sides, so the cosine
    # reads what sets a film apart. The centre keeps the length its mean had.
    film_mean = None
    if category == "movie" and corpus_mean and user_vecs_n and _normalize_vec(corpus_mean) is not None:
        mean = np.asarray(corpus_mean, dtype=float)
        if all(u.shape == mean.shape for u in user_vecs_n):
            length = 1.0 if user_clusters else float(centre_length or 1.0)
            centred = [v for u in user_vecs_n if (v := _normalize_vec(u * length - mean)) is not None]
            if centred:
                user_vecs_n, film_mean = centred, mean

    # Bulk-prefetch embeddings — same N+1 rationale as the deletion loop.
    from src.vector_store.chromadb_wrapper import run_chroma
    _prefetched_embeddings = await run_chroma(_chroma_get_by_ids, [
        str(it.get("plex_rating_key") or it.get("tmdb_id") or it.get("title") or "")
        for it in items
        if (it.get("plex_rating_key") or it.get("tmdb_id") or it.get("title"))
    ])

    def _vector_score(item: dict):
        """Cosine similarity (user taste vector · item ChromaDB embedding),
        or None when either side is missing."""
        # External eval catch: P3b renamed the single vector into the
        # user_vecs_n list but left this guard on the OLD name — NameError
        # for every user with taste data (endpoint 500, scheduler swallowed
        # it silently). Guard on what actually exists.
        if not user_vecs_n and knn is None:
            return None
        doc_id = str(item.get("plex_rating_key") or item.get("tmdb_id") or item.get("title") or "")
        if not doc_id:
            return None
        res = _prefetched_embeddings.get(doc_id)
        # Pass 74: ChromaDB embeddings are numpy arrays — check
        # ``is not None``, never truthiness. ``bool(array)`` raises
        # ValueError; the old ``if res.get("embedding")`` raised inside a
        # try/except here, so it was silently swallowed and EVERY item fell
        # through to the genre fallback — the pass-70 vector ranking never
        # actually ran. No blanket except any more: the one expected
        # mismatch (an embedding from another model's space) is checked
        # and counted, anything else is a bug and surfaces.
        emb = res.get("embedding") if res else None
        if emb is None:
            return None
        # Audit #6: stored embeddings are RAW (norm ~13) -- the same
        # trap the deletion path fixed with _normalize_vec. A bare
        # dot ranked by |emb| instead of taste fit and drowned the
        # 0.1 monitored bonus.
        emb_n = _normalize_vec(emb)
        if emb_n is None:
            return None
        if knn is not None and knn[0].shape[1] == emb_n.shape[0]:
            _p, _mu, _k = knn
            x = emb_n - _mu if _mu is not None else emb_n
            nx = float(np.linalg.norm(x))
            if nx > 1e-12:
                sims = _p @ (x / nx)
                return float(np.partition(sims, -_k)[-_k:].mean())
        if not user_vecs_n:
            return None
        if any(u.shape != emb_n.shape for u in user_vecs_n):
            _dim_mismatch[0] += 1
            return None
        if film_mean is not None:
            emb_n = _normalize_vec(emb_n - film_mean)
            if emb_n is None:
                return None
        return max(float(np.dot(u, emb_n)) for u in user_vecs_n)

    # Pure CPU (normalize + dot per item, ~100 ms per 5k items) in one worker
    # thread; everything it reads was fetched above — no DB/Chroma in here.
    def _rank_all() -> list:
        from src.services.taste_engine import theme_score
        themed: list = []
        vectored: list = []
        genre_only: list = []
        for item in items:
            vs = _vector_score(item)
            if vs is not None:
                vectored.append(((_dislike_rank(item), vs, _monitored_rank(item)), item))
                continue
            blocks = theme_blocks.get(item.get("title")) if theme_blocks else None
            ts = theme_score(blocks, theme) if blocks is not None else None
            if ts is not None:
                themed.append(((_dislike_rank(item), ts, _monitored_rank(item)), item))
            else:
                genre_only.append(((_dislike_rank(item), _genre_score(item),
                                    _monitored_rank(item)), item))
        themed.sort(key=lambda t: t[0], reverse=True)
        vectored.sort(key=lambda t: t[0], reverse=True)
        genre_only.sort(key=lambda t: t[0], reverse=True)
        # Enriched items first (real semantic taste-fit); music artists
        # without a vector by their themes next; genre-only fallback last.
        ranked = ([("embedding", k, it) for k, it in vectored]
                  + [("themes", k, it) for k, it in themed]
                  + [("genres", k, it) for k, it in genre_only])
        # Copies, not the arr dicts: those are the shared library cache, and
        # the fit is this user's. "_rec_fit" feeds the rec card's "Why?".
        return [{**it, "_rec_fit": {
                    "basis": basis, "rank": n, "pool": len(ranked),
                    "cosine": round(k[1], 4) if basis in ("embedding", "themes") else None,
                    "genres": _genres_matched(it), "disliked": k[0] == 0}}
                for n, (basis, k, it) in enumerate(ranked, 1)]

    _dim_mismatch = [0]
    ranked = await asyncio.to_thread(_rank_all)
    if _dim_mismatch[0]:
        logger.warning("[recs] %d item embedding(s) have another dimension than "
                       "the taste vector (embedding model changed?) — ranked by "
                       "genre until the next taste rebuild", _dim_mismatch[0])
    return ranked[:top_n]