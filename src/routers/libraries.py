"""
ARR Suite LLM - Library Setup Router

Discovers Plex library sections and lets the admin configure
what each library contains (music / anime / show / movie).
"""

import logging
from datetime import datetime

import httpx
from src.services.media_server.plex_http import plex_headers
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from src.config import settings
from src.database import get_db
from src.database.models import LibraryConfig, User
from src.routers.auth import get_current_user, require_admin
from src.services.ttl_memo import ttl_response
from src.services.http_client import tls_context

logger = logging.getLogger(__name__)
router = APIRouter()

VALID_CATEGORIES = {"music", "anime", "show", "movie", "ignore"}

PLEX_TYPE_DEFAULTS = {
    "artist": "music",
    "movie":  "movie",
    "show":   "show",   # will be overridden by title heuristic
}

ANIME_TITLE_HINTS = {"anime", "アニメ", "animation"}


def _guess_category(section: dict) -> str:
    """Heuristic guess based on library type and title."""
    ptype = section.get("type", "").lower()
    title = section.get("title", "").lower()

    if ptype == "artist":
        return "music"
    if ptype == "movie":
        return "movie"
    if ptype == "show":
        if any(hint in title for hint in ANIME_TITLE_HINTS):
            return "anime"
        return "show"
    return "ignore"


# ── DISCOVER ─────────────────────────────────────────────────────────────────

async def _plex_sections() -> tuple[list, list]:
    """The Plex server's sections and their item counts."""
    plex_url = settings.effective_plex_url
    plex_token = settings.effective_plex_token

    if not plex_url or not plex_token:
        raise HTTPException(status_code=503, detail="Plex not configured")

    headers = plex_headers(plex_token)

    async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
        resp = await client.get(f"{plex_url}/library/sections", headers=headers)

    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Plex returned {resp.status_code}")

    sections = resp.json().get("MediaContainer", {}).get("Directory", []) or []

    # Fetch item counts per section from Plex (one call per section, parallel)
    async def _fetch_section_count(client: httpx.AsyncClient, key: str) -> int:
        try:
            r = await client.get(
                f"{plex_url}/library/sections/{key}/all",
                params={"X-Plex-Container-Size": "0", "X-Plex-Container-Start": "0"},
                headers=headers,
            )
            if r.status_code == 200:
                return r.json().get("MediaContainer", {}).get("totalSize", 0)
        except Exception as e:
            from src.services.enrichment_state import log_topup_failure
            log_topup_failure(logger, "[libraries] section count", key, e)
        return 0

    import asyncio as _asyncio
    async with httpx.AsyncClient(verify=tls_context(), timeout=15) as client:
        counts = await _asyncio.gather(
            *[_fetch_section_count(client, s.get("key", "")) for s in sections],
            return_exceptions=True,
        )
    return sections, counts


async def _jellyfin_sections() -> tuple[list, list]:
    """The Jellyfin server's libraries in the shape the Plex sections have
    (key / title / type / Location), so the mapping below reads both. Item
    counts are the top-level titles: films, series, album artists."""
    from src.services.media_server import MediaServerNotConfigured, get_adapter
    try:
        adapter = get_adapter()
        libs = await adapter.libraries()
    except MediaServerNotConfigured:
        raise HTTPException(status_code=503, detail="Jellyfin not configured")
    except Exception as e:  # noqa: BLE001 - the admin sees a 502, the log keeps the cause
        logger.warning("[libraries] Jellyfin libraries not read: %s", e)
        raise HTTPException(status_code=502, detail="Jellyfin did not answer")
    plex_type = {"movie": "movie", "show": "show", "music": "artist"}
    sections = [{"key": lib.key, "title": lib.title, "type": plex_type[lib.kind],
                 "Location": [{"path": r} for r in lib.roots]} for lib in libs]
    counts = []
    for lib in libs:
        try:
            counts.append(await adapter.count_items(lib))
        except Exception as e:  # noqa: BLE001 - a count is decoration; the mapping works without it
            logger.warning("[libraries] Jellyfin count for %s not read: %s", lib.title, e)
            counts.append(0)
    return sections, counts



@router.get("/discover")
@ttl_response(30, shared=True)   # the Plex server's own sections
async def discover_libraries(user: User = Depends(require_admin)):
    """
    Fetch all Plex library sections with stats: item count, size, scan time, paths.

    Admin-only: the section filesystem paths and the household-wide play
    counts are the admin's, and only the admin's library mapping (settings
    pane, first-run onboarding) reads this.
    """
    from src.services.media_server import active_kind
    if active_kind() == "jellyfin":
        sections, counts = await _jellyfin_sections()
    else:
        sections, counts = await _plex_sections()

    # DB counts per media category (WatchHistoryEntry has no section_id column)
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry, EnrichmentStatus
    from src.database.runner import run_read
    from sqlalchemy import func as _func

    def _load_counts():
        with get_db_session() as db:
            db_counts = dict(
                db.query(WatchHistoryEntry.media_type, _func.count(WatchHistoryEntry.id))
                .group_by(WatchHistoryEntry.media_type)
                .all()
            )
            # Pass 91b: exclude Spotify-imported rows (plex_rating_key prefix
            # ``ext-script:``) from the music enriched count. The Plex denominator
            # in this view (``plex_item_count``) only counts artists that live in
            # the Plex section — but the numerator was including the much larger
            # Spotify-history artist set, so the percentage blew past 100% (we saw
            # 332% in production: 12,502 enriched / 3,768 Plex artists).
            # ``ext-script:`` prefix is set by ``scripts/music_enricher.py::seed_missing``
            # when seeding artists from Lidarr / Spotify watch-history that
            # aren't tied to a real Plex item; filtering those keeps the metric
            # honest as "% of your Plex library that's enriched". The aggregate
            # cross-source count is still available on the /enrichment/status
            # endpoint for users who want the bigger picture.
            enriched_counts = dict(
                db.query(EnrichmentStatus.media_category,
                         _func.count(EnrichmentStatus.id))
                .filter(
                    EnrichmentStatus.enriched == True,
                    ~EnrichmentStatus.plex_rating_key.like("ext-script:%"),
                )
                .group_by(EnrichmentStatus.media_category)
                .all()
            )
            return db_counts, enriched_counts

    db_counts, enriched_counts = await run_read(_load_counts)

    result = []
    for i, s in enumerate(sections):
        key = s.get("key")
        cat = _guess_category(s)
        plex_count = counts[i] if not isinstance(counts[i], Exception) else 0

        # Parse timestamps
        def _ts(unix):
            if not unix:
                return None
            try:
                return datetime.utcfromtimestamp(int(unix)).isoformat() + "Z"
            except (ValueError, TypeError, OverflowError, OSError):
                return None

        locations = [loc.get("path", "") for loc in (s.get("Location") or [])]

        result.append({
            "key": key,
            "title": s.get("title"),
            "type": s.get("type"),
            "suggested_category": cat,
            "plex_item_count": plex_count,
            "db_entry_count": db_counts.get(cat, 0),
            "enriched_count": enriched_counts.get(cat, 0),
            "scanned_at": _ts(s.get("scannedAt")),
            "updated_at": _ts(s.get("updatedAt")),
            "created_at": _ts(s.get("createdAt")),
            "locations": locations,
            "agent": s.get("agent", ""),
            "language": s.get("language", ""),
        })

    return {"sections": result}


# ── SAVE CONFIG ───────────────────────────────────────────────────────────────

class LibraryConfigItem(BaseModel):
    key: str
    title: str
    plex_type: str
    category: str   # music / anime / show / movie / ignore


class LibraryConfigRequest(BaseModel):
    libraries: list[LibraryConfigItem]


@router.post("/configure")
def configure_libraries(
    req: LibraryConfigRequest,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Save library category mappings (admin only). A library that starts
    being followed (new, or no longer "ignore") gets its whole history on the
    next sync (plex_sync.follow_libraries), not only what was played since."""
    newly_followed: list = []
    for item in req.libraries:
        if item.category not in VALID_CATEGORIES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid category '{item.category}'. Must be one of {VALID_CATEGORIES}"
            )
        existing = db.query(LibraryConfig).filter(
            LibraryConfig.plex_section_key == item.key
        ).first()
        if item.category != "ignore" and (existing is None or existing.media_category == "ignore"):
            newly_followed.append(item.key)
        if existing:
            existing.media_category = item.category
            existing.plex_section_title = item.title
            existing.configured_at = datetime.utcnow()
            existing.configured_by = user.id
        else:
            db.add(LibraryConfig(
                plex_section_key=item.key,
                plex_section_title=item.title,
                plex_section_type=item.plex_type,
                media_category=item.category,
                configured_by=user.id,
            ))
    db.commit()
    # A first setup has no sync yet: its first sync reads everything anyway.
    from src.services.app_state import get_state
    if newly_followed and get_state("last_sync_at"):
        from src.services.plex_sync import follow_libraries
        follow_libraries(newly_followed)
    return {"status": "ok", "configured": len(req.libraries), "read_whole": newly_followed}


@router.get("/config")
def get_library_config(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return current library configuration."""
    configs = db.query(LibraryConfig).all()
    return {
        "configured": len(configs) > 0,
        "libraries": [
            {
                "key": c.plex_section_key,
                "title": c.plex_section_title,
                "plex_type": c.plex_section_type,
                "category": c.media_category,
            }
            for c in configs
        ]
    }


# ── ORPHAN REPAIR ─────────────────────────────────────────────────────────────

@router.get("/orphaned")
async def get_orphaned_sections(_admin: User = Depends(require_admin)):
    """Detect history entries from unknown library sections."""
    from src.services.orphan_repair import detect_orphaned_sections
    sections = await detect_orphaned_sections()
    return {"orphaned": sections, "has_orphans": len(sections) > 0}


class OrphanMapping(BaseModel):
    section_id: str
    title: str
    category: str
    plex_type: str = "show"


class OrphanRepairRequest(BaseModel):
    mappings: list[OrphanMapping]


@router.post("/repair-orphans")
async def repair_orphans(
    req: OrphanRepairRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_admin),
):
    """Apply the owner's choices for orphaned sections: left out for good,
    mapped (a section Plex still has), or read in once (one it no longer has)."""
    from src.services.orphan_repair import apply_orphan_mapping
    result = await apply_orphan_mapping([m.dict() for m in req.mappings])
    return result
