"""
Curatarr — the collection DESIGNER: the curator invents rotating themed
shelves from the household's OWNED library.

Where Kometa builds collections from static rules, this asks the 27B to
design them: pick themes that fit the household taste ("Winter Noir",
"Absurd Action Nights"), select 6-12 owned titles each, rotate weekly.
Candidates come straight from MediaTechProfile (whole-library sweep incl.
unwatched, keys already attached) — the LLM only ever picks FROM the list,
and anything it invents is dropped at the mapping step.

Collections are household-global (see plex_collections.py), so the taste
input is the ADMIN's per-category summary.

Every library also gets a SEASON shelf, always its first design and so its
oldest slot: it keeps its place on the home screens while the moment
changes (services/season_calendar: Advent, Karneval, Easter, the summer
holidays ... in the household's language, the owner's). The household's
own same-month history from earlier years (taste_snapshots) is the hint.
"""
from __future__ import annotations

import json
import logging
from datetime import date
from typing import Optional

from src.database.runner import run_read
from src.services.clock import household_now
from src.services.llm_utils import parse_llm_json, seasonal_context

logger = logging.getLogger(__name__)

THEMES_PER_CATEGORY = {"movie": 2, "show": 1, "anime": 1}
PLEX_TYPE = {"movie": 1, "show": 2, "anime": 2}
_CANDIDATE_CAP = 150
MIN_ITEMS = 4          # a shelf with fewer resolved titles is discarded
MAX_ITEMS = 12


def map_designs(themes: list, by_title: dict, by_norm: dict,
                section_key: str, plex_type: int, category: str = "") -> list:
    """Pure mapping step: LLM theme JSON -> pushable designs.

    Titles resolve exact-first then normalized; unknown titles are dropped
    silently (the LLM occasionally reformats punctuation or hallucinates),
    and a theme that keeps fewer than MIN_ITEMS resolved keys, or is not in
    the asked shape, is discarded.
    """
    from src.services.library_memory import normalize_title
    from src.services.plex_collections import COLLECTION_PREFIX

    designs = []
    for t in themes or []:
        if not isinstance(t, dict) or not isinstance(t.get("title"), str):
            continue
        name = t["title"].strip()
        items = t.get("items") or []
        if not name or not isinstance(items, list):
            continue
        keys, names, seen = [], [], set()
        for title in items[:MAX_ITEMS * 2]:
            if isinstance(title, (dict, list)):
                continue
            item = by_title.get(title) or by_norm.get(normalize_title(str(title)))
            key = item and str(item.get("plex_rating_key") or "")
            if key and key not in seen:
                seen.add(key)
                keys.append(key)
                names.append(str(item.get("title") or title))
        if len(keys) < MIN_ITEMS:
            logger.info("[collections] theme %r dropped — only %d/%d titles "
                        "resolved", name, len(keys), len(items))
            continue
        # Shelf names and blurbs are LLM prose pushed into every household
        # member's Plex — keep them printable text, no angle brackets.
        _plain = lambda s: "".join(ch for ch in str(s or "") if ch.isprintable() and ch not in "<>")
        designs.append({
            "section_key": str(section_key),
            "plex_type": plex_type,
            "title": _plain(f"{COLLECTION_PREFIX}{name}")[:120],
            "keys": keys[:MAX_ITEMS],
            "titles": names[:MAX_ITEMS],   # for the shelf's poster
            "category": category,
            "description": _plain(t.get("description"))[:300],
        })
    return designs


def _design_prompt(cat: str, n: int, taste: str, titles: list,
                   prev_names: list, season: Optional[dict] = None,
                   language: str = "English") -> str:
    """``season``: {"label", "before"} - the season shelf's moment and what
    they watched in this month before. ``language``: the household's (the
    owner's) - every shelf is named and described in it, since a shelf has
    one name for every account."""
    prev = ", ".join(prev_names) if prev_names else "—"
    total = n + (1 if season else 0)
    season_line = ""
    if season:
        before = "; ".join(season.get("before") or []) or "—"
        season_line = (f"\nSEASON SHELF: theme 1 is the household's shelf for {season['label']}. "
                       f"Watched in this month in earlier years (the mood, not titles to repeat): {before}.")
    return f"""[MODE: COLLECTION DESIGNER]
You design {total} themed collection shelves from the household's OWNED {cat} library for their media server.
HOUSEHOLD TASTE: {taste or "broad, adventurous"}
{seasonal_context()}{season_line}
CANDIDATES (owned — pick ONLY from this list, exact spelling): {"; ".join(titles)}
RULES: exactly {total} theme(s); {MIN_ITEMS + 2}-{MAX_ITEMS} titles each; shelf names short and evocative (2-4 words), names and descriptions in {language}; a one-sentence description each; do NOT reuse last rotation's shelf names: {prev}.
JSON ONLY: [{{"title": "Winter Noir", "description": "one sentence", "items": ["Exact Title", "..."]}}]"""


def same_month_before(user_id: int, category: str, today: date, years: int = 3) -> list:
    """Titles the user watched most in this calendar month of earlier years
    (taste_snapshots' top titles), newest year first, at most 8. Blocking."""
    from src.database.connection import get_db_session
    from src.database.models import TasteSnapshot as S
    months = [f"{today.year - k:04d}-{today.month:02d}" for k in range(1, years + 1)]
    out: list = []
    with get_db_session() as db:
        rows = (db.query(S.month, S.top_titles)
                .filter(S.user_id == user_id, S.category == category, S.month.in_(months))
                .order_by(S.month.desc()).all())
    for _m, raw in rows:
        try:
            titles = json.loads(raw or "[]")
        except (ValueError, TypeError):
            continue
        for t in titles if isinstance(titles, list) else []:
            if isinstance(t, str) and t and t not in out:
                out.append(t)
    return out[:8]


async def design_collections() -> tuple[list, set]:
    """One design pass over all video categories: (pushable designs, the
    section keys the model was asked about and gave no usable design for).
    The push leaves the shelves of those sections as they are."""
    from src.database.connection import get_db_session
    from src.database.models import LibraryConfig, MediaTechProfile, TasteVectorEntry, User
    from src.services.app_state import get_state
    from src.services.recommendations_engine import _call_llm, _taste_section

    def _load():
        with get_db_session() as db:
            sections = {lc.media_category: lc.plex_section_key
                        for lc in db.query(LibraryConfig).all()}
            admin = db.query(User).filter(User.is_admin == True).first()  # noqa: E712
            admin_id = admin.id if admin else None
            tv = admin and db.query(TasteVectorEntry).filter(
                TasteVectorEntry.user_id == admin.id).first()
            summary_text = (tv.summary_text or "") if tv else ""
            cands = {}
            for cat in ("movie", "show", "anime"):
                rows = (db.query(MediaTechProfile.title, MediaTechProfile.plex_rating_key)
                        .filter(MediaTechProfile.media_type == cat,
                                MediaTechProfile.plex_rating_key.isnot(None))
                        .order_by(MediaTechProfile.id.desc())
                        .limit(_CANDIDATE_CAP).all())
                cands[cat] = [{"title": t, "plex_rating_key": k} for t, k in rows if t]
        return sections, summary_text, cands, admin_id

    sections, summary_text, cands, admin_id = await run_read(_load)

    # The season shelf speaks the household's language: the owner's.
    from src.services.season_calendar import language_name, moment
    from src.services.user_language import user_language
    today = household_now().date()
    lang = (await run_read(user_language, admin_id)) if admin_id else "en"
    now = moment(today, lang)

    from src.services.plex_collections import COLLECTION_PREFIX
    try:
        prev = json.loads(await run_read(get_state, "curatarr_collections") or "{}")
        prev_names = [d.get("title", "").removeprefix(COLLECTION_PREFIX)
                      for d in prev.get("designs", [])]
    except (ValueError, TypeError, AttributeError):
        prev_names = []   # unparseable earlier run: nothing to avoid repeating
    except Exception as e:
        logger.warning("[collections] previous designs unreadable - names may repeat: %s", e)
        prev_names = []

    from src.services.library_memory import normalize_title
    designs: list = []
    undesigned: set = set()
    for cat, n in THEMES_PER_CATEGORY.items():
        section = sections.get(cat)
        pool = cands.get(cat) or []
        if not section or len(pool) < MIN_ITEMS * 2:
            logger.info("[collections] %s skipped (section=%s, pool=%d)",
                        cat, section, len(pool))
            continue
        taste = _taste_section(summary_text, cat)
        before = (await run_read(same_month_before, admin_id, cat, today)) if admin_id else []
        season = {"label": now["label"], "before": before}
        prompt = _design_prompt(cat, n, taste, [c["title"] for c in pool],
                                prev_names, season=season, language=language_name(lang))
        undesigned.add(str(section))      # until the answer holds a shelf
        raw = await _call_llm(prompt, max_tokens=900)
        if not raw:
            logger.warning("[collections] designer LLM returned nothing for %s", cat)
            continue
        try:
            themes = parse_llm_json(raw)
        except Exception as e:
            logger.warning("[collections] designer JSON parse failed for %s: %s",
                           cat, e)
            continue
        by_title = {c["title"]: c for c in pool}
        by_norm = {normalize_title(c["title"]): c for c in pool}
        mapped = map_designs(themes if isinstance(themes, list) else [],
                             by_title, by_norm, section, PLEX_TYPE[cat], cat)
        if not mapped:
            logger.warning("[collections] no usable theme in the designer's answer for %s", cat)
            continue
        undesigned.discard(str(section))
        designs.extend(mapped)
    return designs, undesigned
