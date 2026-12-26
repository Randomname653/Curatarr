"""
Curatarr - Library sorting / config audit (Sonarr anime ↔ TV).

Checks every Sonarr series against the rules for its *true* category and
surfaces anything mis-filed or mis-configured:

  True category is decided by: on the anime-lists **AniDB** mapping, OR an
  **Asian** TMDB origin (JP/CN/KR/TW/HK) → ``anime``; a Western TMDB origin
  → ``tv``; neither (no origin, not on AniDB) → ``uncertain`` (left for the
  admin — usually an old JP OVA the databases just don't list).

Per-category expected settings (typical setup):
  * **anime** → the anime root folder, ``seriesType=anime``, quality profile
    = the one with "anime" in its name (e.g. ``Anime HD``). ``Any`` /
    ``Any - 4K`` are NOT anime profiles.
  * **tv**    → root ``…/tv``, ``seriesType`` standard (daily ok), quality
    profile = anything that is NOT the anime profile (``Any`` / ``Any - 4K``).

A series with any field off its expected value becomes a candidate, grouped:
  * ``to_tv``        — Western cartoon in the Anime library (root move)
  * ``to_anime``     — AniDB/Asian title in the TV library (root move)
  * ``fix_settings`` — right library, wrong seriesType and/or quality profile
  * ``uncertain``    — couldn't determine origin (in the anime root) — review

Read-only scan. The actual Sonarr write (PUT root/seriesType/qualityProfile +
``moveFiles``) lives in the router so the write path stays explicit + gated.
"""

import json
import logging
import time
from typing import Optional

import httpx

from src.services.i18n import error_of
from src.config import settings
from src.database.runner import run_read, run_write
from src.services.anime_mapping import get_anime_mapping
from src.services.app_state import get_state, set_state
from src.services.enrichment_state import is_transient_error
from src.services.http_client import tls_context

logger = logging.getLogger(__name__)

ASIAN_ORIGINS = {"JP", "CN", "KR", "TW", "HK"}


def _poster_url(series: dict) -> Optional[str]:
    for im in series.get("images", []) or []:
        if im.get("coverType") == "poster":
            return im.get("remoteUrl") or im.get("url")
    return None


def _pick_roots(series: list, rootfolders: list) -> tuple[Optional[str], Optional[str]]:
    """(anime_root, tv_root) — by where each seriesType mostly lives, with a
    path-name hint as tie-break.

    anime_root is None unless anime has a root folder of its own: one that
    holds anime-type series or says "anime" in its path, next to another
    root for TV. One root for everything, or no anime anywhere, is no split:
    nothing gets moved, and the scan does not take the only root for an
    anime library (that asked TMDB about every series in it, and offered to
    move a second, unrelated root's series "to TV")."""
    paths = [rf.get("path") for rf in rootfolders if rf.get("path")]
    if not paths:
        return None, None
    anime_count = {p: 0 for p in paths}
    std_count = {p: 0 for p in paths}
    for s in series:
        p = s.get("rootFolderPath")
        if p not in anime_count:
            continue
        (anime_count if s.get("seriesType") == "anime" else std_count)[p] += 1

    def tv_key(p):
        return (std_count[p], "tv" in p.lower() or "show" in p.lower())
    anime_root = max(paths, key=lambda p: (anime_count[p], "anime" in p.lower()))
    tv_candidates = [p for p in paths if p != anime_root]
    if not tv_candidates or not (anime_count[anime_root] or "anime" in anime_root.lower()):
        return None, max(paths, key=tv_key)
    return anime_root, max(tv_candidates, key=tv_key)


def saved_anime_defaults() -> dict:
    """What the owner chose under Settings → Arr apps → Sonarr (the
    ``lib_default:sonarr:*`` rows the add path reads too). None = never
    saved, so Curatarr guesses; "" (root) or "0" (profile) = same as TV."""
    def get(key):
        return get_state(f"lib_default:sonarr:{key}")
    return {"tv_root": get("root_folder_path"), "tv_qp": get("quality_profile_id"),
            "anime_root": get("anime_root_folder_path"), "anime_qp": get("anime_quality_profile_id")}


def _int(v) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _resolve(series: list, rootfolders: list, qps: list, saved: Optional[dict] = None) -> dict:
    """Where anime and TV go: the owner's saved choice first, Curatarr's
    guess (``_pick_roots``, a profile named "anime") where nothing is saved.
    A saved choice that Sonarr no longer has (a removed folder or profile)
    counts as "same as TV": nothing is moved on a stale setting. A saved TV
    default that is the guessed anime folder or profile doesn't win over the
    guess: the add path used to put anime there too, before anime had a
    setting of its own."""
    saved = saved or {}
    anime_root, tv_root = _pick_roots(series, rootfolders)
    anime_pid, anime_pname, tv_default_pid, pname, anime_pids = _profiles(qps)
    paths = {rf.get("path") for rf in rootfolders if rf.get("path")}

    saved_tv_root = saved.get("tv_root")
    if saved.get("anime_root") is not None:
        anime_root = saved["anime_root"] if saved["anime_root"] in paths else None
        if saved_tv_root in paths:
            tv_root = saved_tv_root
    elif saved_tv_root in paths and saved_tv_root != anime_root:
        tv_root = saved_tv_root
    if anime_root == tv_root:
        anime_root = None

    tv_qp = _int(saved.get("tv_qp"))
    if saved.get("anime_qp") is not None:
        aq = _int(saved["anime_qp"])
        if tv_qp in pname:
            tv_default_pid = tv_qp
        anime_pids = {aq} if aq in pname and aq != tv_default_pid else set()
        anime_pid = next(iter(anime_pids), None)
        anime_pname = pname.get(anime_pid)
    elif tv_qp in pname and tv_qp not in anime_pids:
        tv_default_pid = tv_qp
    return {"anime_root": anime_root, "tv_root": tv_root, "anime_pid": anime_pid,
            "anime_pname": anime_pname, "tv_default_pid": tv_default_pid,
            "pname": pname, "anime_pids": anime_pids}


def layout(series: list, rootfolders: list, qps: list, saved: Optional[dict] = None) -> dict:
    """What the audit has to work with. ``split``: anime has a root folder
    of its own; ``has_anime_profile``: anime has a quality profile of its
    own. ``applicable``: either one, so there is something to sort. With
    neither the sidebar hides Reclassify. ``has_anime``: anything says this
    Sonarr holds anime at all (Settings shows the anime fields then)."""
    r = _resolve(series, rootfolders, qps, saved)
    split, has_qp = r["anime_root"] is not None, bool(r["anime_pids"])
    return {"split": split, "has_anime_profile": has_qp, "applicable": split or has_qp,
            "has_anime": split or has_qp or any(s.get("seriesType") == "anime" for s in series),
            "anime_root": r["anime_root"], "tv_root": r["tv_root"], "anime_profile_id": r["anime_pid"]}


def _anime_library_mapped() -> bool:
    """A media-server library is sorted as anime (Settings → libraries)."""
    from src.database.connection import get_db_session
    from src.database.models import LibraryConfig
    with get_db_session() as db:
        return db.query(LibraryConfig).filter(LibraryConfig.media_category == "anime").first() is not None


async def _fetch_sonarr(client: httpx.AsyncClient, sonarr: str, key: str) -> tuple[list, list, list]:
    """Series, root folders and quality profiles; raises on an HTTP error.
    Sonarr sends errors as JSON too, and those must not pass for a list."""
    async def read(what: str) -> list:
        r = await client.get(f"{sonarr}/api/v3/{what}", headers={"X-Api-Key": key})
        r.raise_for_status()
        return r.json()
    return await read("series"), await read("rootfolder"), await read("qualityprofile")


def _fetch_error(e: Exception) -> dict:
    """What the page says about a failed ``_fetch_sonarr``."""
    if isinstance(e, httpx.HTTPStatusError):
        return error_of("err.svc.http", service="Sonarr", code=e.response.status_code)
    return error_of("err.svc.unreachable", service="Sonarr")


# The sidebar asks on every admin page load; the answer needs Sonarr's whole
# series list and changes only when Sonarr's roots or profiles do. Keyed by
# Sonarr and the saved anime choice, so saving either asks Sonarr again.
# A failed read is never kept; a scan refreshes it, an apply drops it.
LAYOUT_TTL_S = 600.0
_layout_memo: dict = {}   # key -> (monotonic time, layout)
_layout_gen = [0]         # bumped by forget_layout: a fetch from before a move stores nothing


def _layout_key(sonarr: str, key: str, saved: Optional[dict]) -> tuple:
    return (sonarr, key, json.dumps(saved, sort_keys=True, default=str))


def _remember_layout(k: tuple, shape: dict) -> None:
    _layout_memo.clear()
    _layout_memo[k] = (time.monotonic(), dict(shape))


def forget_layout() -> None:
    _layout_gen[0] += 1
    _layout_memo.clear()


async def reclassify_layout() -> dict:
    """``layout`` for the configured Sonarr, for the sidebar. No Sonarr: not
    applicable. Sonarr not answering: ``applicable`` None (unknown), and the
    sidebar keeps the entry so the page can say what went wrong."""
    sonarr = settings.effective_sonarr_url
    key = settings.SONARR_API_KEY
    if not sonarr or not key:
        return {"split": False, "has_anime_profile": False, "applicable": False, "sonarr": False}
    saved = await run_read(saved_anime_defaults)
    k = _layout_key(sonarr, key, saved)
    hit = _layout_memo.get(k)
    if hit and time.monotonic() - hit[0] < LAYOUT_TTL_S:
        shape = dict(hit[1])
    else:
        gen = _layout_gen[0]
        try:
            async with httpx.AsyncClient(verify=tls_context(), timeout=30) as client:
                series, rootfolders, qps = await _fetch_sonarr(client, sonarr, key)
        except Exception as e:  # noqa: BLE001 - unknown, said in the log and the answer
            logger.warning("[lib-sort] Sonarr fetch for the layout failed: %s", e)
            return {"applicable": None, **_fetch_error(e)}
        shape = layout(series, rootfolders, qps, saved)
        if gen == _layout_gen[0]:
            _remember_layout(k, shape)
    out = {**shape, "sonarr": True}
    if not out["has_anime"]:
        try:
            out["has_anime"] = await run_read(_anime_library_mapped)
        except Exception as e:  # noqa: BLE001 - the fields show; hiding them on a read error would hide a setting
            logger.warning("[lib-sort] library mapping unreadable: %s", e)
            out["has_anime"] = True
    return out


def _profiles(qps: list) -> tuple[Optional[int], Optional[str], Optional[int], dict, set]:
    """(anime_pid, anime_pname, tv_default_pid, name_by_id, anime_pids).

    Anime profile = any whose name contains "anime". TV default = a profile
    named exactly "any" if present, else the first non-anime profile."""
    by_id = {p["id"]: p.get("name") for p in qps}
    anime_pids = {p["id"] for p in qps if "anime" in (p.get("name") or "").lower()}
    anime_pid = min(anime_pids) if anime_pids else None
    tv_ids = [p["id"] for p in qps if p["id"] not in anime_pids]
    tv_default = next((p["id"] for p in qps if (p.get("name") or "").strip().lower() == "any"),
                      tv_ids[0] if tv_ids else None)
    return anime_pid, by_id.get(anime_pid), tv_default, by_id, anime_pids


async def _tmdb_meta(client: httpx.AsyncClient, tvdb_id: int) -> tuple[list, bool]:
    """(origin_country list, is_animated) for a tvdbId via TMDB /find.

    ``is_animated`` = TMDB carries the Animation genre (id 16). That flag is
    what separates real anime from Japanese **live-action** (dramas,
    live-action adaptations): both are Asian-origin, but only animation
    belongs in the anime library. Cached together in app_state.
    """
    ck = f"tvdb_meta:{tvdb_id}"
    cached = await run_read(get_state, ck)
    if cached is not None:
        o, _, a = cached.partition("#")
        return [c for c in o.split(",") if c], a == "1"
    origin: list = []
    animated = False
    # Only a 200 is an answer worth caching. An exception or a 429/5xx used
    # to be cached as "#0" (no origin, not animated) with no expiry, so one
    # TMDB hiccup classified a series as non-anime for good.
    from src.services.media_enricher import TMDBTransientError, _tmdb_get
    try:
        found = await _tmdb_get(client, f"/find/{tvdb_id}", {"external_source": "tvdb_id"})
        if not found:
            logger.debug("[lib-sort] TMDB meta lookup for tvdb %s -> no answer", tvdb_id)
            return origin, animated
        res = found.get("tv_results") or []
        if res:
            origin = res[0].get("origin_country") or []
            animated = 16 in (res[0].get("genre_ids") or [])
    except TMDBTransientError as e:
        logger.debug("[lib-sort] TMDB meta lookup for tvdb %s: %s", tvdb_id, e)
        return origin, animated
    except Exception as e:
        logger.log(logging.DEBUG if is_transient_error(e) else logging.WARNING,
                   "[lib-sort] TMDB meta lookup failed for tvdb %s: %r", tvdb_id, e)
        return origin, animated
    await run_write(set_state, ck, f"{','.join(origin)}#{'1' if animated else '0'}")
    return origin, animated


async def scan_misclassified() -> dict:
    sonarr = settings.effective_sonarr_url
    key = settings.SONARR_API_KEY
    if not sonarr or not key:
        return error_of("err.svc.not_configured", service="Sonarr")

    async with httpx.AsyncClient(verify=tls_context(), timeout=30) as client:
        try:
            series, rootfolders, qps = await _fetch_sonarr(client, sonarr, key)
        except Exception as e:
            logger.warning("[lib-sort] Sonarr fetch failed: %s", e)
            return _fetch_error(e)

        saved = await run_read(saved_anime_defaults)
        shape = layout(series, rootfolders, qps, saved)
        _remember_layout(_layout_key(sonarr, key, saved), shape)
        if not shape["applicable"]:
            # No anime root of its own and no anime profile: nothing to sort,
            # and no TMDB lookup for a single series.
            return {**shape, "to_tv": [], "to_anime": [], "fix_settings": [], "uncertain": [],
                    "counts": {"to_tv": 0, "to_anime": 0, "fix_settings": 0, "uncertain": 0}}
        mapping = await get_anime_mapping()
        r = _resolve(series, rootfolders, qps, saved)
        anime_root, tv_root = r["anime_root"], r["tv_root"]
        anime_pid, anime_pname, tv_default_pid = r["anime_pid"], r["anime_pname"], r["tv_default_pid"]
        pname, anime_pids = r["pname"], r["anime_pids"]

        def _lib(root):
            return "Anime" if root == anime_root else ("TV Shows" if root == tv_root else "?")

        def _card(s, cat, cur_root, cur_type, cur_pid,
                  exp_root, exp_type, exp_pid, issues, origin, on_anidb):
            slug = s.get("titleSlug")
            card = {
                "sonarr_id":   s.get("id"),
                "title":       s.get("title"),
                "tvdb_id":     s.get("tvdbId"),
                "poster":      _poster_url(s),
                "sonarr_link": f"{sonarr.rstrip('/')}/series/{slug}" if slug else None,
                "true_category": cat,
                "origin":      origin,
                "on_anidb":    on_anidb,
                "current": {"library": _lib(cur_root), "root": cur_root,
                            "series_type": cur_type, "profile": pname.get(cur_pid)},
            }
            if cat != "uncertain":
                card["expected"] = {"library": _lib(exp_root), "root": exp_root,
                                    "series_type": exp_type, "profile": pname.get(exp_pid)}
                card["issues"] = issues
                card["fix"] = {"rootFolderPath": exp_root, "seriesType": exp_type,
                               "qualityProfileId": exp_pid, "moveFiles": cur_root != exp_root}
            return card

        to_tv, to_anime, fix_settings, uncertain = [], [], [], []

        for s in series:
            tvdb = s.get("tvdbId")
            on_anidb = bool(tvdb and tvdb in mapping.tvdb_to_anidb)
            stype = s.get("seriesType")
            cur_root = s.get("rootFolderPath")
            cur_pid = s.get("qualityProfileId")

            # ── true category — TMDB origin only where it can change the answer ──
            # AniDB membership alone settles most anime (incl. anime mis-filed in
            # the TV library). We only spend a TMDB /find when origin is the
            # deciding factor: an anime-library title not on AniDB (Western? → TV),
            # or a TV-library title carrying anime-ish settings (a possible
            # mis-file). Everything else in the TV library is TV without a lookup —
            # that's what kept the full sweep from hammering every series.
            origin, animated = [], False
            if on_anidb:
                cat = "anime"                       # AniDB is anime-only → trust it
            elif anime_root and cur_root == anime_root:
                origin, animated = (await _tmdb_meta(client, tvdb)) if tvdb else ([], False)
                genres = s.get("genres") or []
                if origin and (set(origin) & ASIAN_ORIGINS) and animated:
                    cat = "anime"                   # Asian + animated → real anime, keep
                elif origin:
                    cat = "tv"                      # Western, or Asian live-action → TV
                elif "Anime" in genres:
                    cat = "anime"                   # no TMDB origin, but TVDB tags it Anime → trust it
                elif "Animation" not in genres:
                    cat = "tv"                      # not animated at all → live-action mis-file → TV
                else:
                    cat = "uncertain"               # animated but origin unknown → JP-anime vs Western, admin decides
            elif tvdb and (stype == "anime" or cur_pid in anime_pids):
                origin, animated = await _tmdb_meta(client, tvdb)
                cat = ("anime" if (origin and (set(origin) & ASIAN_ORIGINS) and animated)
                       else "tv")                   # Asian live-action stays TV (fix profile)
            else:
                cat = "tv"

            if cat == "uncertain":   # only ever set for an anime-library title
                card = _card(s, "uncertain", cur_root, stype, cur_pid,
                             None, None, None, [], origin, on_anidb)
                # No confident origin → let the admin pick the direction. Attach
                # both ready-made fixes so the UI can apply either with one click.
                card["fix_to_anime"] = {"rootFolderPath": anime_root, "seriesType": "anime",
                                        "qualityProfileId": anime_pid,
                                        "moveFiles": cur_root != anime_root}
                card["fix_to_tv"] = {"rootFolderPath": tv_root, "seriesType": "standard",
                                     "qualityProfileId": tv_default_pid,
                                     "moveFiles": cur_root != tv_root}
                uncertain.append(card)
                continue

            # ── expected settings for the true category ────────────────────
            # No split (anime and TV share a root): the root stays, only the
            # series type and the quality profile are checked.
            if cat == "anime":
                exp_root, exp_type, exp_pid = anime_root or cur_root, "anime", anime_pid
            else:
                exp_root = tv_root if anime_root else cur_root
                exp_type = stype if stype in ("standard", "daily") else "standard"
                exp_pid = cur_pid if cur_pid not in anime_pids else tv_default_pid

            issues = []
            if anime_root and tv_root and cur_root != exp_root:
                issues.append("root")
            if exp_type and stype != exp_type:
                issues.append("type")
            if exp_pid and cur_pid != exp_pid:
                issues.append("profile")
            if not issues:
                continue

            card = _card(s, cat, cur_root, stype, cur_pid, exp_root, exp_type, exp_pid,
                         issues, origin, on_anidb)
            if "root" in issues:
                (to_tv if cat == "tv" else to_anime).append(card)
            else:
                fix_settings.append(card)

    for lst in (to_tv, to_anime, fix_settings, uncertain):
        lst.sort(key=lambda c: (c["title"] or "").lower())
    return {
        **shape,
        "anime_root": anime_root,
        "tv_root": tv_root,
        "anime_profile": anime_pname,
        "to_tv": to_tv,
        "to_anime": to_anime,
        "fix_settings": fix_settings,
        "uncertain": uncertain,
        "counts": {
            "to_tv": len(to_tv),
            "to_anime": len(to_anime),
            "fix_settings": len(fix_settings),
            "uncertain": len(uncertain),
        },
    }


# ── Stage 2: apply selected reclassifications (the only write path) ──────────

def _recategorize_local(sonarr_id: int, new_cat: str,
                        errors: Optional[list] = None) -> Optional[str]:
    """Re-file one item's category inside Curatarr WITHOUT re-enriching.

    Four cheap, best-effort updates that keep ``(title, category)`` aligned so
    the next enrichment scan SKIPS the item (no TMDB re-fetch, no re-embed, no
    LLM): the two persisted category columns, the MetadataCache profile key,
    and the ChromaDB vector's domain/media_type quarantine metadata. Returns
    the previous category (for the result log). A step that fails is named
    in ``errors`` (when given) so the caller can report a partial apply.
    """
    errors = errors if errors is not None else []
    key = f"sonarr:{sonarr_id}"
    old_cat = None
    try:
        from src.database.connection import get_db_session
        from src.database.models import (EnrichmentStatus, ArrEnrichmentStatus,
                                         ProtectedMedia)
        with get_db_session() as db:
            es = db.query(EnrichmentStatus).filter(
                EnrichmentStatus.plex_rating_key == key).first()
            if es:
                old_cat = es.media_category
                es.media_category = new_cat       # leave enriched/vector_ready/error intact
            arr = db.query(ArrEnrichmentStatus).filter(
                ArrEnrichmentStatus.service == "sonarr",
                ArrEnrichmentStatus.arr_id == sonarr_id).first()
            if arr:
                old_cat = old_cat or arr.category
                arr.category = new_cat
            # Protections are category-scoped (the deletion scan loads only
            # category == cat OR NULL), so a protection left under the old
            # category silently stopped shielding the item: protect a show,
            # re-file it as anime, and it came back as a deletion pitch.
            # Every household member's rows move — the item moved, not a user.
            if old_cat and old_cat != new_cat:
                idents = {t for t in (getattr(es, "title", None),
                                      getattr(arr, "title", None)) if t}
                if arr is not None and arr.tmdb_id is not None:
                    idents.add(str(arr.tmdb_id))
                if idents:
                    db.query(ProtectedMedia).filter(
                        ProtectedMedia.category == old_cat,
                        ProtectedMedia.identifier.in_(idents),
                    ).update({"category": new_cat}, synchronize_session=False)
            db.commit()
    except Exception as e:
        logger.warning("[lib-sort] DB recategorize failed for %s: %s", key, e)
        errors.append(f"db: {e}"[:120])

    if not old_cat or old_cat == new_cat:
        return old_cat

    # MetadataCache: copy the already-built profile to the new category key
    # (the skip-filter and the taste/recs lookups are both category-keyed).
    try:
        from src.cache.metadata_cache import MetadataCache
        mc = MetadataCache()
        try:
            prof = mc.get_cache(f"enriched:{old_cat}:{key}")
            if prof is not None:
                # get_cache returns the row wrapper — unwrap to the profile itself,
                # otherwise the new key stores {response: {...}} double-nested and
                # every reader misses plot_summary/themes at the top level.
                payload = prof.get("response") if isinstance(prof, dict) and "response" in prof else prof
                # No time expiry — change-based invalidation (see enrichment.py).
                mc.set_cache(f"enriched:{new_cat}:{key}", payload, days=3650)
                # Then drop the old-category copy: left behind, it was an orphan
                # profile the audit and the KB counted under the wrong category.
                from src.cache.metadata_cache import _CACHE_VERSION
                mc.conn.execute("DELETE FROM api_cache WHERE cache_key = ?",
                                (f"{_CACHE_VERSION}:enriched:{old_cat}:{key}",))
                mc.conn.commit()
        finally:
            mc.close()
    except Exception as e:
        logger.warning("[lib-sort] cache re-key failed for %s: %s", key, e)
        errors.append(f"cache: {e}"[:120])

    # ChromaDB: flip the vector's domain/media_type so gated retrieval files it
    # under the new category. Metadata-only — the embedding itself is untouched.
    try:
        from src.vector_store.chromadb_wrapper import call_chroma, get_chroma_db

        def _flip() -> None:
            # on the Chroma thread: an idle release swaps the client there
            chroma = get_chroma_db()
            doc = chroma.get_by_id(key)
            if doc and doc.get("metadata"):
                meta = dict(doc["metadata"])
                meta["domain"] = new_cat
                meta["media_type"] = new_cat
                chroma.update_metadata(key, meta)
        call_chroma(_flip)
            # Facet re-write happens in the ASYNC caller (apply_reclassify)
            # after the run_write hop: this helper runs on the writer thread
            # where create_task has no loop — an external eval caught the
            # original fire-and-forget here as a silent no-op.
    except Exception as e:
        logger.warning("[lib-sort] vector re-categorize failed for %s: %s", key, e)
        errors.append(f"vector: {e}"[:120])
    return old_cat


async def apply_reclassify(items: list) -> dict:
    """Execute the selected reclassifications — Sonarr write + local re-file.

    Each item: ``{"sonarr_id": int, "fix": {rootFolderPath, seriesType,
    qualityProfileId, moveFiles}}``. PUTs the series back to Sonarr (``moveFiles``
    queues Sonarr's physical relocation when the root changes), then re-files it
    inside Curatarr via ``_recategorize_local``. Nothing here re-fetches
    metadata, re-embeds, or calls an LLM.
    """
    sonarr = settings.effective_sonarr_url
    key = settings.SONARR_API_KEY
    if not sonarr or not key:
        return error_of("err.svc.not_configured", service="Sonarr")
    forget_layout()   # a move can change what the sidebar answer is built on
    from src.services.arr_client import classify_sonarr_category
    headers = {"X-Api-Key": key}
    results = []
    async with httpx.AsyncClient(verify=tls_context(), timeout=60) as client:
        for it in items or []:
            sid = it.get("sonarr_id")
            fix = it.get("fix") or {}
            title = None
            try:
                # Title + genres for the result log and classify (genres feed
                # classify_sonarr_category alongside the new seriesType).
                r = await client.get(f"{sonarr}/api/v3/series/{sid}", headers=headers)
                series = r.json() if r.status_code == 200 else {}
                title = series.get("title")
                move = bool(fix.get("moveFiles"))
                # Use the series-EDITOR endpoint, not PUT /series/{id}. A plain
                # PUT updates ``rootFolderPath`` but leaves ``path`` (the
                # authoritative on-disk location) untouched, so files never move.
                # The editor recomputes ``path`` from the new root and performs
                # the physical relocation when ``moveFiles`` is set.
                payload = {"seriesIds": [sid], "moveFiles": move}
                if move and fix.get("rootFolderPath"):
                    payload["rootFolderPath"] = fix["rootFolderPath"]
                if fix.get("seriesType"):       payload["seriesType"]       = fix["seriesType"]
                if fix.get("qualityProfileId"): payload["qualityProfileId"] = fix["qualityProfileId"]
                put = await client.put(f"{sonarr}/api/v3/series/editor",
                                       headers=headers, json=payload)
                if put.status_code not in (200, 202):
                    results.append({"sonarr_id": sid, "title": title, "ok": False,
                                    **error_of("err.sorting.editor", code=put.status_code, body=put.text[:140])})
                    continue
                # New category = new seriesType + the (unchanged) genres.
                sim = dict(series)
                sim["seriesType"] = fix.get("seriesType", series.get("seriesType"))
                new_cat = classify_sonarr_category(sim) if series else (
                    "anime" if fix.get("seriesType") == "anime" else "show")
                # Sonarr has accepted the change at this point. A local step
                # that fails used to be swallowed and the row still said
                # ok:True, so Curatarr kept filing the series under the old
                # category with nothing telling the owner.
                local_errors: list = []
                try:
                    # a read-update-commit of three tables: the single writer,
                    # not a free worker racing it
                    old_cat = await run_write(_recategorize_local, sid,
                                              new_cat, local_errors)
                except Exception as _le:
                    old_cat = None
                    local_errors.append(f"local: {_le}"[:120])
                # Facet points carry their own domain copy — rewrite them in
                # THIS async context (the sync helper runs in a worker
                # thread where a fire-and-forget task has no loop).
                try:
                    from src.services.facet_index import write_facets
                    from src.vector_store.chromadb_wrapper import get_chroma_db, run_chroma
                    _doc = await run_chroma(get_chroma_db().get_by_id, f"sonarr:{sid}")
                    _meta = (_doc or {}).get("metadata") or {}
                    await write_facets(f"sonarr:{sid}", _meta.get("title", ""),
                                       new_cat, _meta.get("genres", ""),
                                       _meta.get("themes", ""))
                except Exception as _fe:
                    # The facet points keep the old domain until the next re-index.
                    logger.warning("[lib-sort] facet re-categorize failed for %s: %s",
                                   sid, _fe)
                row = {"sonarr_id": sid, "title": title, "ok": True, "moved": move,
                       "old_category": old_cat, "new_category": new_cat}
                if local_errors:
                    logger.warning("[lib-sort] %s: Sonarr updated but local re-file "
                                   "incomplete: %s", sid, local_errors)
                    row.update(ok="partial", partial=True,
                               message="Sonarr updated; Curatarr's local re-file failed ("
                                       + "; ".join(local_errors) + ")")
                results.append(row)
            except Exception as e:
                logger.warning("[lib-sort] apply failed for %s: %s", sid, e)
                results.append({"sonarr_id": sid, "title": title, "ok": False,
                                "error": str(e)[:200]})
    forget_layout()   # again: a sidebar read during the moves saw the old layout
    ok = sum(1 for r in results if r.get("ok"))
    partial = sum(1 for r in results if r.get("partial"))
    return {"applied": ok, "failed": len(results) - ok, "partial": partial,
            "results": results}
