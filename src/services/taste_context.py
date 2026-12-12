"""The owner's taste in words: the per-category taste summary the curator
writes on recompute, and the taste block the chat reads from the stored
vectors (scoped to the categories a message is about)."""

import json
import logging
from typing import Optional

import httpx

from src.config import settings
from src.database.connection import get_db_session
from src.database.models import TasteVectorEntry
from src.database.runner import run_read
from src.services.episodic_memory import format_memories_for_context, retrieve_memories
from src.services.llm_utils import detect_user_language, language_directive, strip_think_tags
from src.services.ollama_hosts import ollama_for
from src.services.pc_guard import ollama_client

logger = logging.getLogger(__name__)

MEDIA_TYPE_GROUPS = {
    "music":  {"track", "album"},
    "movie":  {"movie"},
    "show":   {"episode", "season", "show"},
    "anime":  {"anime"},
}


TYPE_LABELS = {
    "music": "music (artists, albums, tracks)",
    "movie": "movies",
    "show":  "TV series",
    "anime": "anime",
    "other": "other media",
}

async def _generate_taste_summary(
    user_id: int,
    genre_affinity: dict,
    top_titles: list,
    watch_count: int,
    avg_completion: float,
    themes: list = None,
    moods: list = None,
    media_type: str = "movie",
    genre_aversion: dict = None,
    dropped_titles: list = None,
    binges: list = None,
) -> str:
    """Ask Ollama to write a concise per-type taste summary using the CURATOR model."""
    top_genres = sorted(genre_affinity.items(), key=lambda x: x[1], reverse=True)[:8]
    genres_str = ", ".join(g for g, _ in top_genres)
    titles_str = ", ".join(top_titles[:12])
    themes_str = ", ".join(themes or [])
    moods_str  = ", ".join(moods or [])
    type_label = TYPE_LABELS.get(media_type, media_type)

    # Build aversion context strings
    aversion_str = ", ".join(list((genre_aversion or {}).keys())[:8]) or "None detected"
    dropped_titles_str = ", ".join((dropped_titles or [])[:5]) or "None detected"

    # Volume line: completion percentages are meaningless for music (every
    # play row is "completed") — plays only there, plays + completion for video.
    if media_type == "music":
        volume_str = f"{watch_count} plays"
    else:
        volume_str = f"{watch_count} plays, {avg_completion:.0%} avg completion"
    binge_line = ""
    if binges:
        binge_bits = ", ".join(f"{b['series']} ({b['episodes']} eps in {b['hours']}h)"
                               for b in binges[:3] if b.get("series"))
        if binge_bits:
            binge_line = f"- Recent Binges: {binge_bits}\n"

    # Load domain-filtered memories so music profiles never pull film memories
    memories = await retrieve_memories(
        user_id,
        f"general taste rules exceptions for {media_type}",
        top_k=5,
        media_category=media_type,
    )
    memory_context = format_memories_for_context(memories)

    # The taste summary is downstream fuel for every pitch, deletion
    # proposal, and chat opener — if it's written in English it acts as a
    # hidden English anchor in the system. Detect the user's chat language
    # and pass the directive in so the summary lands in the same language as
    # the other LLM surfaces.
    from src.database.connection import get_db_session

    def _lang():
        with get_db_session() as _db:
            return detect_user_language(user_id, _db)

    user_lang = await run_read(_lang)
    lang_line = language_directive(user_lang)

    # The canonical BLACKLISTED_PITCH_PHRASES list via ``_blacklist_rule``:
    # an inline copy drifts out of sync with the pitch surfaces.
    from src.services.recommendations_engine import _blacklist_rule

    prompt = f"""[MODE: USER TASTE PROFILE GENERATION]
{lang_line}

You are Curatarr, an analytical media curator. Write a 4-6 sentence summary (one tight paragraph, no essay) of the user's taste in the '{type_label}' category.

DATA:
- Volume: {volume_str}
- Top Watched / Favorite Titles: {titles_str}
- Top Genres: {genres_str}
- Top Moods/Themes: {moods_str} | {themes_str}
- Abandoned / Dropped Genres: {aversion_str}
- Dropped Titles (abandoned early): {dropped_titles_str}
{binge_line}- User Memories: {memory_context if memory_context else "None"}

CRITICAL RULES (YOU MUST OBEY):
1. ABSTRACTION OVER ANCHORING: DO NOT explicitly name the 'Top Watched' titles in your text. Instead, synthesize the *aesthetic, thematic, and structural qualities* those titles share.
{_blacklist_rule(2)}
3. LEXICAL DIVERSITY: Use precise, sophisticated cinematic or literary vocabulary.
4. EMBRACE CONTRADICTIONS: If the data shows conflicting patterns (e.g., heavy drama vs. light sitcoms), highlight this contrast playfully without forcing a unifying theory.
5. NEGATIVE SPACE: One sentence on what the user rejects or abandons, from the Abandoned/Dropped data only; when that data says none, leave the sentence out.
6. TONE: Perceptive and precise. Describe what they watch and how, never their character, mood or a decline. Speak directly to the user in the second person.
7. DOMAIN LOCK: This profile covers {type_label} ONLY — never mention other media domains or rules from them (an anime rule does not belong in a music profile).
"""

    try:
        ollama_url = ollama_for("curator")

        # CURATOR (27B) first: the taste summary is the justification base
        # for every pitch, every judge verdict (OWNER TASTE line) and the
        # chat opener — quality beats speed here, and it only runs on
        # recompute. The 8B stays as fallback (it half-inverted memories: a
        # kept title came out as an abandoned one).
        model_order = [
            settings.CURATOR_MODEL,    settings.BASE_CURATOR_MODEL,
            settings.SUMMARIZER_MODEL, settings.BASE_SUMMARIZER_MODEL,
        ]
        # Curator-tier attempts run through background_curator_call, so a
        # chat turn never queues inside Ollama behind a 700-token summary;
        # the 8B fallback first makes room (quiet window + idle-curator evict).
        from src.services.llm_priority import (background_curator_call,
                                               make_room_for_summarizer)
        from src.services.llm_utils import is_curator_model, keep_alive_for, options_for
        # Evict the embedding model BEFORE the 27B call. The recompute's
        # embedding phase leaves nomic resident (keep_alive 2m), and the
        # packed curator then runs in partial CPU offload — measured 0.5 t/s
        # instead of 15, which is what actually blew the 300s timeouts
        # (125 tokens took 257s). Two seconds of unload buys a 30x speedup.
        try:
            from src.services.embed_service import evict_embedder
            await evict_embedder()
        except Exception as _e:  # noqa: BLE001 - speed only; the summary still runs
            logger.debug("Taste summary: embedder evict failed: %s", _e)
        for model in model_order:
            if not model:
                continue
            # Timeout PER MODEL, not around the whole chain: a queued/cold
            # curator must not abort straight to the rule-based stats dump
            # without ever trying the 8B (an anime profile would ship as
            # the plain "You've watched N items. Top genres: …" line).
            try:
                # num_predict 700: the 27B writes ~15 t/s on the packed
                # 4090, so an output allowed to run to a 2000 cap plus a
                # cold load blows the timeout.
                # 4-6 sentences need <300 tokens; 700 is generous.
                # 420s: cold large-model load + eval headroom.
                # options_for / keep_alive_for: the curator's runner options
                # on the curator, the summariser bake's on the 8B — one shared
                # set reloaded the 8B at the curator's 16k window, and the
                # missing keep_alive cut the curator's 1h residency to 5m.
                async def _post(model=model):
                    async with ollama_client(timeout=420) as client:
                        return await client.post(
                            f"{ollama_url}/api/chat",
                            json={
                                "model": model,
                                "messages": [{"role": "user", "content": prompt}],
                                "stream": False,
                                "keep_alive": keep_alive_for(model),
                                **options_for(model, temperature=0.8, num_predict=700),
                            },
                        )
                if is_curator_model(model):
                    resp = await background_curator_call("taste summary", _post)
                else:
                    await make_room_for_summarizer()
                    resp = await _post()
            except httpx.TimeoutException:
                logger.warning("Taste summary: %r timed out after 420s — trying next model", model)
                continue
            d = resp.json() if resp.status_code == 200 else {}
            if d.get("eval_count"):
                logger.info("Taste summary: %r generated %d tokens in %.0fs",
                            model, d["eval_count"],
                            (d.get("eval_duration") or 0) / 1e9)
            if resp.status_code == 200:
                return strip_think_tags((d.get("message") or {}).get("content", "").strip())
            if resp.status_code == 404:
                logger.info("Taste summary: model %r not found, trying next...", model)
                continue
            logger.warning("Taste summary: Ollama returned %s for model %r", resp.status_code, model)
            break
    except Exception as e:
        logger.warning("Taste summary generation failed: %s", e)

    # Fallback without LLM
    return (
        f"You've watched {watch_count} items ({avg_completion:.0%} avg completion). "
        f"Top genres: {genres_str}. "
        + (f"Recurring themes: {themes_str}. " if themes_str else "")
        + f"Frequently watched: {titles_str}."
    )


async def get_user_taste_context(user_id: int, query: str = "",
                                 category: str = None) -> str:
    """
    Return taste context for the LLM system prompt.
    When a query is provided, injects only the relevant categories
    to save tokens and reduce noise.

    ``category`` pins the scope outright and skips the keyword guess. A
    deletion discussion KNOWS what it is about; the keyword detector only
    sees the user's reply — and a short reply about a detail
    names no category, so the fallback handed a movie discussion
    the full profile, music included. That music section could then supply the
    material for an invented motive when the curator was asked about an
    unrelated topic. The judge has been category-scoped all
    along (pillars builds its OWNER TASTE line per category); a discussion
    defending the judge's verdict reasons from the same base.
    """
    def _load() -> Optional[tuple]:
        with get_db_session() as db:
            tv = db.query(TasteVectorEntry).filter(TasteVectorEntry.user_id == user_id).first()
            if not tv:
                return None
            return (json.loads(tv.genre_affinity or "{}"),
                    json.loads(tv.top_titles or "{}"),
                    tv.summary_text or "", tv.watch_count or 0, tv.computed_at)

    loaded = await run_read(_load)
    if loaded is None:
        return ""
    type_data, top_titles_by_type, summary_text, watch_count, computed_at = loaded

    # Detect which categories are relevant to the query — unless the caller
    # already knows (an active discussion carries its item's category).
    if category and category in type_data:
        relevant_cats = [category]
    else:
        relevant_cats = _detect_relevant_categories(query, type_data)

    type_labels = {
        "music": "🎵 Music", "movie": "🎬 Movies",
        "show": "📺 TV Series", "anime": "⛩️ Anime",
    }

    lines = [
        f"USER TASTE PROFILE — {watch_count} items total, "
        f"updated {computed_at.strftime('%Y-%m-%d') if computed_at else 'unknown'}",
        "",
    ]

    for mtype, ts in type_data.items():
        if mtype not in relevant_cats:
            continue
        if not isinstance(ts, dict) or ts.get("watch_count", 0) < 5:
            continue

        label = type_labels.get(mtype, mtype.upper())
        top_genres = sorted(
            (ts.get("genre_affinity") or {}).items(),
            key=lambda x: x[1], reverse=True
        )[:6]
        genres_str = ", ".join(g for g, _ in top_genres)
        top_themes = list((ts.get("themes") or {}).keys())[:5]
        titles = (top_titles_by_type.get(mtype) or ts.get("top_titles") or [])[:8]

        completion = ts.get("avg_completion", 0)
        lines.append(f"{label} ({ts['watch_count']} items, {completion:.0%} avg completion):")
        if genres_str:
            lines.append(f"  Genres/styles: {genres_str}")
        if top_themes:
            lines.append(f"  Themes: {', '.join(top_themes)}")
        if titles:
            lines.append(f"  Top titles: {', '.join(titles)}")
        lines.append("")

    # Add per-category LLM summaries for relevant cats only
    if summary_text:
        import re
        summary_parts = []
        for cat in relevant_cats:
            match = re.search(rf'\[{cat.upper()}\]([^\[]*)', summary_text)
            if match:
                summary_parts.append(f"[{cat.upper()}] {match.group(1).strip()}")
        if summary_parts:
            lines.append("TASTE SUMMARIES:")
            lines.extend(summary_parts)

    return "\n".join(lines)


def _detect_relevant_categories(query: str, type_data: dict) -> list:
    """
    Detect which media categories are relevant to the user's message.
    Falls back to all categories if query is general.
    """
    if not query:
        return list(type_data.keys())

    q = query.lower()

    # Explicit category keywords
    signals = {
        "music":  ["music", "song", "album", "artist", "track", "listen", "band",
                   "playlist", "spotify", "metal", "rock", "pop", "jazz", "hip hop",
                   "rap", "classical", "concert", "genre", "last.fm"],
        "movie":  ["movie", "film", "cinema", "watch", "director", "actor",
                   "box office", "netflix", "streaming", "sequel", "prequel",
                   "radarr", "imdb", "rotten tomatoes"],
        "anime":  ["anime", "manga", "episode", "season", "shonen", "shojo",
                   "isekai", "mecha", "crunchyroll", "funimation", "subtitles",
                   "dub", "sub", "anilist", "myanimelist"],
        "show":   ["series", "show", "episode", "season", "binge", "sonarr",
                   "tv", "television", "netflix", "hbo", "disney", "streaming"],
    }

    matched = set()
    for cat, keywords in signals.items():
        if any(kw in q for kw in keywords):
            matched.add(cat)

    # Title matching — check if query mentions titles from any category
    # (simple check, not exhaustive)
    if not matched:
        return list(type_data.keys())  # general query → all categories

    # Always include a category if it has significant history
    # and the query is somewhat general
    general_words = {"recommend", "suggest", "what should", "something", "anything",
                     "good", "like", "similar", "more", "next", "watch", "listen"}
    is_general = any(w in q for w in general_words)
    if is_general and len(matched) <= 1:
        # Include all well-populated categories for general recommendations
        for cat, ts in type_data.items():
            if isinstance(ts, dict) and ts.get("watch_count", 0) >= 5:
                matched.add(cat)

    return list(matched) if matched else list(type_data.keys())
