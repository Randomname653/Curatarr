"""
Curatarr - Owner match overrides

The owner's durable entity pins (SoulSync-ported). The same-name-twins /
wrong-entity-profile class: automatic guards shrink wrong-entity resolutions,
an owner PIN closes a case for good. The pin is read at the top of
fetch_and_prepare_raw (highest authority); applying it purges the item's
cached rows + flips enrichment status so the pipeline rebuilds on the pin.
The routes in ``src/routers/enrichment.py`` call in here.
"""

import json
import logging
from typing import Optional

from src.config import settings
from src.database.connection import get_db_session
from src.database.runner import run_read
from src.database.models import EnrichmentStatus
from src.services.i18n import spec, error_of
from src.services import enrichment_state as _ES
from src.services.http_client import tls_context

logger = logging.getLogger(__name__)

_SERVICES = ("radarr", "sonarr", "lidarr")
_CATEGORIES = ("movie", "show", "anime", "music")


def _derive_category(service: str, arr_id: int, hint: Optional[str] = None) -> str:
    """The item's category from what we KNOW — never a bare "movie" default
    for a series (that keyed the purge on the wrong cache rows). Order: a
    valid hint, the arr-keyed status row, the enrichment row, then the
    service's own domain (sonarr → show; the purge covers anime as well)."""
    if hint in _CATEGORIES:
        return hint
    from src.database.models import ArrEnrichmentStatus as _AES
    prk = f"{service}:{arr_id}"
    try:
        with get_db_session() as db:
            a = db.query(_AES.category).filter(
                _AES.service == service, _AES.arr_id == arr_id).first()
            if a and a.category in _CATEGORIES:
                return a.category
            e = db.query(EnrichmentStatus.media_category).filter(
                EnrichmentStatus.plex_rating_key == prk).first()
            if e and e.media_category in _CATEGORIES:
                return e.media_category
    except Exception as _e:
        logger.warning("[match] category lookup failed for %s - guessing from "
                       "service: %s", prk, _e)
    return {"radarr": "movie", "lidarr": "music"}.get(service, "show")


async def match_candidates(title: str, category: str, year: Optional[int],
                           service: Optional[str], arr_id: Optional[int]) -> dict:
    """Candidates for a manual re-match (no scoring — the owner is the
    matcher): the arr's own lookup (tvdb / tmdb / imdb / mbid — what Sonarr
    or Lidarr would resolve to), TMDB for movies and shows, AniList for
    anime. Each carries id kind, title, year and overview so same-named
    twins are distinguishable at a glance. With ``service`` + ``arr_id`` the
    category (and a missing title / year) come from the item itself."""
    import httpx as _hx
    from src.database.models import ArrEnrichmentStatus as _AES
    title = (title or "").strip()
    category = (category or "").strip().lower()
    if service and arr_id is not None:
        if service not in _SERVICES:
            return {"candidates": [], **error_of("err.match.service")}
        category = await run_read(_derive_category, service, arr_id, category or None)
        if not title or year is None:
            prk = f"{service}:{arr_id}"

            # Column rows, not ORM instances: safe to read after the session.
            def _load_item():
                with get_db_session() as db:
                    a = db.query(_AES.title).filter(
                        _AES.service == service, _AES.arr_id == arr_id).first()
                    e = db.query(EnrichmentStatus.title, EnrichmentStatus.sources_state).filter(
                        EnrichmentStatus.plex_rating_key == prk).first()
                return a, e

            a, e = await run_read(_load_item)
            title = title or (a.title if a else None) or (e.title if e else "") or ""
            if year is None and e:
                _ctx = _ES.parse_sources_state(e.sources_state).get(_ES.CONTEXT_KEY) or {}
                year = _ctx.get("arr_year") if isinstance(_ctx, dict) else None
    if not title:
        return {"candidates": [], **error_of("err.match.title")}
    if category not in _CATEGORIES:
        category = {"lidarr": "music", "sonarr": "show"}.get(service or "", "movie")

    out: list = []
    # 1. The arr's own lookup — the ids the arr itself would resolve to.
    if service in _SERVICES:
        try:
            from src.routers.library import (_get_arr_url_key, _make_client,
                                             _normalise_lookup_result)
            url, key = _get_arr_url_key(service)
            if url and key:
                client = _make_client(service, url, key)
                async with client:
                    if service == "sonarr":
                        raw = await client.lookup_series(title)
                    elif service == "radarr":
                        raw = await client.lookup_movie(title)
                    else:
                        raw = await client.lookup_artist(title)
                for m in (raw or [])[:8]:
                    n = _normalise_lookup_result(service, m)
                    n["kind"] = service
                    out.append(n)
        except Exception as e:
            _ES.log_topup_failure(logger, f"[match] {service} lookup", title, e)
    # 2. TMDB for movies and shows (anime too — many are on TMDB as tv).
    mt = "movie" if category == "movie" else "tv"
    if settings.tmdb_key and category != "music":
        params = {"query": title, "page": 1}
        if year:
            params["year" if mt == "movie" else "first_air_date_year"] = year
        try:
            from src.services.media_enricher import _tmdb_get
            async with _hx.AsyncClient(verify=tls_context(), timeout=10) as c:
                hits = await _tmdb_get(c, f"/search/{mt}", params)
            results = ((hits or {}).get("results") or [])[:8]
        except Exception as e:
            logger.warning("[match] candidate search failed for %r: %s", title, e)
            results = []
        for res in results:
            date = res.get("release_date") or res.get("first_air_date") or ""
            out.append({
                "kind": "tmdb",
                "tmdb_id": res.get("id"),
                "title": res.get("title") or res.get("name") or "",
                "year": int(date[:4]) if date[:4].isdigit() else None,
                "overview": (res.get("overview") or "")[:180],
            })
    # 3. AniList for anime.
    if category == "anime":
        try:
            from src.services.media_enricher import anilist_candidates
            out += await anilist_candidates(title)
        except Exception as e:
            _ES.log_topup_failure(logger, "[match] anilist candidates", title, e)
    if not out and category != "music" and not settings.tmdb_key:
        return {"candidates": [], "category": category, "media_type": mt,
                **error_of("err.match.no_tmdb")}
    return {"candidates": out, "category": category, "media_type": mt}


def _purge_and_requeue_item(service: str, arr_id: int, category: str) -> dict:
    """Delete the item's cached raw/prefetch/enriched rows and flip its
    enrichment status so the next cycle rebuilds — with the override active,
    on the pinned ids.

    Every key shape the item may live under is purged, both key epochs: the
    ``svc:id`` key, the ``title[:40]`` key a title-search resolution stores
    its polished profile under (the one a NEGATIVE pin must clear, or the
    wrong profile is simply reconciled back), and the arr's tmdb/tvdb ids;
    for series both the show and the anime category."""
    from src.cache.metadata_cache import MetadataCache, _CACHE_VERSION
    from src.database.models import ArrEnrichmentStatus as _AES
    prk = f"{service}:{arr_id}"
    keys = {prk}
    with get_db_session() as db:
        es = db.query(EnrichmentStatus.title).filter(
            EnrichmentStatus.plex_rating_key == prk).first()
        arr_s = db.query(_AES.title, _AES.tmdb_id, _AES.tvdb_id).filter(
            _AES.service == service, _AES.arr_id == arr_id).first()
    for t in ((es.title if es else None), (arr_s.title if arr_s else None)):
        if t:
            keys.add(t[:40])
    for v in ((arr_s.tmdb_id if arr_s else None), (arr_s.tvdb_id if arr_s else None)):
        if v:
            keys.add(str(v))
    cats = {category} | ({"show", "anime"} if category in ("show", "anime") else set())
    purged = 0
    mc = MetadataCache()
    try:
        pats = []
        for v in ("", f"{_CACHE_VERSION}:"):
            pats.append(f"{v}raw_prefetch:{prk}")
            for c in sorted(cats):
                for k in sorted(keys):
                    pats += [f"{v}raw:{c}:{k}", f"{v}enriched:{c}:{k}"]
        for p in pats:
            cur = mc.conn.execute("DELETE FROM api_cache WHERE cache_key = ?", (p,))
            purged += cur.rowcount
        mc.conn.commit()
    finally:
        mc.close()
    flipped = 0
    with get_db_session() as db:
        flipped += db.query(EnrichmentStatus).filter(
            EnrichmentStatus.plex_rating_key == prk,
        ).update({"enriched": False, "enriched_at": None, "error": None,
                  "attempt_count": 0, "next_retry_at": None},   # fresh start for the backoff
                 synchronize_session=False)
        flipped += db.query(_AES).filter(
            _AES.service == service, _AES.arr_id == arr_id,
        ).update({"enriched": False, "enriched_at": None, "error": None},
                 synchronize_session=False)
        db.commit()
    return {"purged_cache_rows": purged, "status_rows_flipped": flipped}


def apply_match_override(payload: dict, user_id: int) -> dict:
    """Pin the entity an arr item really is (positive pin: any of tmdb /
    tvdb / imdb / anilist / mal / mbid) and/or exclude wrong candidates
    (``rejected``: list of ``{"tmdb_id": 123}``-shaped dicts — the negative
    pin, "Not this one"). Category is derived from the item when absent."""
    from src.database.models import MediaMatchOverride
    from src.services import kb_overview as _kb
    service = str(payload.get("service") or "").strip().lower()
    try:
        arr_id = int(payload.get("arr_id"))
    except (TypeError, ValueError):
        return {"success": False, **error_of("err.match.arr_id")}
    if service not in _SERVICES:
        return {"success": False, **error_of("err.match.service")}
    category = _derive_category(
        service, arr_id, str(payload.get("category") or "").strip().lower() or None)
    ids = {}
    for f in ("tmdb_id", "tvdb_id", "anilist_id", "mal_id"):
        v = payload.get(f)
        if v not in (None, ""):
            try:
                ids[f] = int(v)
            except (TypeError, ValueError):
                return {"success": False, **error_of("err.match.numeric", field=f)}
    for f in ("imdb_id", "mbid"):
        if payload.get(f):
            ids[f] = str(payload[f]).strip()
    rejected_new = _ES.parse_rejected_ids(payload.get("rejected") or [])
    if not ids and not rejected_new:
        return {"success": False, **error_of("err.match.one_id")}
    with get_db_session() as db:
        row = db.query(MediaMatchOverride).filter(
            MediaMatchOverride.service == service,
            MediaMatchOverride.arr_id == arr_id).first()
        if not row:
            row = MediaMatchOverride(service=service, arr_id=arr_id)
            db.add(row)
        row.category = category
        row.title = payload.get("title") or row.title
        row.note = payload.get("note") or row.note
        row.created_by = user_id
        for f, v in ids.items():
            setattr(row, f, v)
        if rejected_new:
            merged = _ES.parse_rejected_ids(row.rejected_ids)
            for k, vals in rejected_new.items():
                merged.setdefault(k, set()).update(vals)
            row.rejected_ids = json.dumps(
                [{k: v} for k in sorted(merged) for v in sorted(merged[k], key=str)])
        # A human settled the item: its pending findings close (the weekly
        # audit re-raises after the grace week if the pin did not fix it).
        _ES.resolve_item_findings(db, f"{service}:{arr_id}", by=user_id,
                                  note="pinned by the owner" if ids else "candidate excluded by the owner")
        db.commit()
    res = _purge_and_requeue_item(service, arr_id, category)
    _kb.invalidate()
    logger.info("[match] owner pinned %s:%s -> %s rejected=%s (%s)",
                service, arr_id, ids, {k: sorted(v, key=str) for k, v in rejected_new.items()}, res)
    return {"success": True, **res, "category": category,
            "message": spec("picker.pinned" if ids else "picker.excluded")}


def delete_match_override(service: str, arr_id: int) -> dict:
    """Drop the item's pin and rebuild it from the automatic resolution."""
    from src.database.models import MediaMatchOverride
    with get_db_session() as db:
        row = db.query(MediaMatchOverride).filter(
            MediaMatchOverride.service == service,
            MediaMatchOverride.arr_id == arr_id).first()
        if not row:
            return {"success": False, **error_of("err.match.no_override")}
        hint = row.category
        db.delete(row)
        db.commit()
    from src.services import kb_overview as _kb
    category = _derive_category(service, arr_id, hint)
    res = _purge_and_requeue_item(service, arr_id, category)
    _kb.invalidate()
    return {"success": True, **res, "message": spec("picker.unpinned")}
