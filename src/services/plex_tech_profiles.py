"""
Curatarr - Plex technical profiles (size-outlier intelligence)

Collect per-item resolution / codec / HDR / size / runtime from Plex so the
size-norm engine can learn "normal MB-per-minute" per class and the curator
can flag genuine bloat instead of blanket file size. Distinct from the watch
sync in plex_sync: covers the WHOLE library (no viewCount filter) and reads the
Media/Part/Stream tree the watch sync ignores. Movies = one row each; shows =
episodes (Plex type 4) aggregated per series incl. specials, with series ids
merged from the show items (type 2); music = tracks (type 10) per artist.
"""

import logging
from datetime import datetime
from typing import Optional

import httpx

from src.config import settings
from src.database.connection import get_db_session
from src.database.runner import run_read, run_write
from src.services.app_state import get_datetime, set_datetime
from src.services.http_client import tls_context
from src.services.i18n import error_of, num, spec
from src.services.library_ledger import note_arrival, persist_ledger
from src.services.media_server.plex_http import plex_headers
from src.services.task_monitor import task_monitor

logger = logging.getLogger(__name__)

_PLEX_TECH_TYPE = {"movie": "1", "show": "4", "anime": "4", "music": "10"}


def _res_bucket(res: str) -> Optional[str]:
    """Normalise Plex videoResolution → a coarse bucket for class grouping."""
    r = (res or "").lower().strip()
    if not r:
        return None
    if r in ("4k", "2160", "2160p"):
        return "4k"
    if r.startswith("1080"):
        return "1080"
    if r.startswith("720"):
        return "720"
    if r in ("sd", "480", "480p", "576", "576p", "240", "360"):
        return "sd"
    return r


def _parse_guids(item: dict) -> dict:
    """Pull tmdb_id / tvdb_id ints out of a Plex item's Guid[] array."""
    out = {"tmdb_id": None, "tvdb_id": None}
    for g in (item.get("Guid") or []):
        gid = (g.get("id") or "")
        if gid.startswith("tmdb://"):
            v = gid[7:].split("?")[0]
            if v.isdigit():
                out["tmdb_id"] = int(v)
        elif gid.startswith("tvdb://"):
            v = gid[7:].split("?")[0]
            if v.isdigit():
                out["tvdb_id"] = int(v)
    return out


def _parse_media(item: dict) -> dict:
    """Extract size / duration / resolution / codec / HDR / langs from a Plex
    item's Media[]/Part[]/Stream[] tree. Reads ALL Media entries (a title kept in
    several qualities — 4K Remux + 1080p Bluray — has multiple Media): total size
    sums every version (real footprint), but resolution/codec/HDR and the
    bitrate basis come from the PRIMARY (largest) version, so a duplicate doesn't
    masquerade as bitrate bloat. ``versions`` = how many copies, ``primary_bytes``
    = the main copy's size (for mb_per_min). Best-effort; missing → None/0."""
    medias = item.get("Media") or []
    duration_ms = item.get("duration") or 0
    if not medias:
        return {"size_bytes": 0, "primary_bytes": 0, "duration_ms": duration_ms,
                "resolution": None, "codec": None, "hdr": False,
                "audio": set(), "subs": set(), "versions": 0}
    total_size = 0
    primary = medias[0]
    primary_size = 0
    for media in medias:
        part = (media.get("Part") or [{}])[0] or {}
        sz = part.get("size") or 0
        total_size += sz
        duration_ms = max(duration_ms, media.get("duration") or 0)
        if sz >= primary_size:
            primary_size, primary = sz, media

    ppart = (primary.get("Part") or [{}])[0] or {}
    streams = ppart.get("Stream") or primary.get("Stream") or []
    hdr = False
    audio, subs = set(), set()
    for s in streams:
        st = s.get("streamType")
        if st == 1:  # video
            trc = (s.get("colorTrc") or "").lower()
            disp = ((s.get("displayTitle") or "") + " "
                    + (s.get("extendedDisplayTitle") or "")).lower()
            if (s.get("DOVIPresent") or trc in ("smpte2084", "arib-std-b67")
                    or "hdr" in disp or "dolby vision" in disp):
                hdr = True
        elif st == 2 and s.get("languageCode"):
            audio.add(s["languageCode"])
        elif st == 3 and s.get("languageCode"):
            subs.add(s["languageCode"])
    vdr = (primary.get("videoDynamicRange") or "").lower()
    if vdr and vdr != "sdr":
        hdr = True
    # Remux detection from the primary part's file path (Radarr/Sonarr naming
    # carries the quality title, e.g. "…Bluray.REMUX.AVC…"). Untouched disc
    # streams are legitimately several times an encode's bitrate — they need
    # their own size class or every remux reads as "bloated".
    is_remux = "remux" in ((ppart.get("file") or "").lower())
    return {
        "size_bytes": total_size, "primary_bytes": primary_size,
        "duration_ms": duration_ms,
        "resolution": _res_bucket(primary.get("videoResolution")),
        "codec": (primary.get("videoCodec") or "").lower() or None,
        "hdr": hdr, "audio": audio, "subs": subs, "versions": len(medias),
        "remux": is_remux,
    }


_LAST_FETCH_COMPLETE: dict = {}   # (section key, type) -> did the paginated fetch finish cleanly


def _prune_stale_tech_profiles(live_keys: set, categories: set) -> int:
    """Delete MediaTechProfile rows whose rating key Plex no longer has.

    A Plex re-add, a library move (anime <-> TV reclassify) or a rebuilt
    section hands the same title a new rating key; the profile row of the old
    key stayed for ever and the redundancy audit counted it as a second copy.
    In a large library this made over a thousand phantom groups - the
    curator would report "two separate copies" of a series that exists once. Only categories whose sections
    were fetched COMPLETELY and non-empty are pruned: a Plex outage or an
    aborted page walk must never read as an emptied library."""
    if not categories:
        return 0
    from src.database.models import MediaTechProfile
    live = {str(k) for k in live_keys}
    with get_db_session() as db:
        rows = (db.query(MediaTechProfile.id, MediaTechProfile.plex_rating_key)
                  .filter(MediaTechProfile.media_type.in_(sorted(categories))).all())
        stale_ids = [r.id for r in rows if str(r.plex_rating_key) not in live]
        for i in range(0, len(stale_ids), 500):
            (db.query(MediaTechProfile)
               .filter(MediaTechProfile.id.in_(stale_ids[i:i + 500]))
               .delete(synchronize_session=False))
        db.commit()
    if stale_ids:
        logger.info("[tech] pruned %d stale profiles in %s", len(stale_ids), sorted(categories))
    return len(stale_ids)


async def _iter_section_pages(client, plex_url, headers, sec_key, type_num):
    """Paginated walk of every item of a Plex type in a section (no view
    filter), one page (400 raw items) at a time. The tech sync folds each
    page into its accumulator and drops it: collecting the whole section
    first held every episode's raw Media/Part/Guid tree at once (hundreds
    of MB on a big show library). Completeness lands in _LAST_FETCH_COMPLETE
    once the walk ends."""
    PAGE = 400
    params = {"type": type_num, "includeGuids": "1"}
    if type_num in ("1", "4"):
        params["includeElements"] = "Stream"   # HDR and languages; a listing omits them otherwise
    start = 0
    complete = True
    try:
        while True:
            try:
                r = await client.get(
                    f"{plex_url}/library/sections/{sec_key}/all",
                    headers={**headers, "X-Plex-Container-Start": str(start),
                             "X-Plex-Container-Size": str(PAGE)},
                    params=params,
                )
            except Exception as e:
                logger.warning("[tech] fetch %s/%s failed: %s", sec_key, type_num, e)
                complete = False
                break
            if r.status_code != 200:
                complete = False
                break
            items = r.json().get("MediaContainer", {}).get("Metadata", []) or []
            if items:
                yield items
            if len(items) < PAGE:
                break
            start += len(items)
    finally:
        _LAST_FETCH_COMPLETE[(str(sec_key), str(type_num))] = complete


async def _fetch_section_all(client, plex_url, headers, sec_key, type_num) -> list:
    """The whole walk as one list (small sections and tests)."""
    return [it async for page in _iter_section_pages(client, plex_url, headers, sec_key, type_num)
            for it in page]


def _persist_tech_profiles(agg: dict) -> int:
    """Upsert MediaTechProfile rows from the accumulator (by plex_rating_key)."""
    from src.database.models import MediaTechProfile
    written = 0
    with get_db_session() as db:
        for ck, a in agg.items():
            dur_min = round((a["duration_ms"] or 0) / 60000.0, 2)
            size_mb = round((a["size_bytes"] or 0) / (1024 * 1024), 2)
            primary_mb = round((a.get("primary_bytes", 0) or 0) / (1024 * 1024), 2)
            redundant_mb = round((a.get("redundant_bytes", 0) or 0) / (1024 * 1024), 2)
            # bitrate from the PRIMARY (largest) version so a kept duplicate copy
            # doesn't inflate mb_per_min into a false "bloated" reading.
            mb_per_min = (round(primary_mb / dur_min, 2)
                          if dur_min >= 1 and primary_mb else None)
            res = a["res"].most_common(1)[0][0] if a["res"] else None
            codec = a["codec"].most_common(1)[0][0] if a["codec"] else None
            row = db.query(MediaTechProfile).filter(
                MediaTechProfile.plex_rating_key == ck).first()
            if not row:
                row = MediaTechProfile(plex_rating_key=ck)
                db.add(row)
            row.media_type = a["media_type"]
            row.title = (a["title"] or "")[:512] or None
            row.tmdb_id = a["tmdb_id"]
            row.tvdb_id = a["tvdb_id"]
            row.size_mb = size_mb
            row.duration_min = dur_min
            row.mb_per_min = mb_per_min
            row.resolution = res
            row.codec = codec
            row.hdr = bool(a["hdr"])
            row.audio_langs = (",".join(sorted(a["audio"]))[:200]) or None
            row.sub_langs = (",".join(sorted(a["subs"]))[:200]) or None
            row.item_count = a["count"]
            row.versions = a.get("versions", 1)
            row.redundant_mb = redundant_mb
            # series = majority-of-episodes; movies = the one file
            row.is_remux = (a.get("remux_files", 0) * 2) > (a["count"] or 1)
            row.updated_at = datetime.utcnow()
            written += 1
        db.commit()
    return written


async def sync_tech_profiles(force: bool = False, include_music: bool = False) -> dict:
    """Whole-library technical-metadata sync → MediaTechProfile rows.

    Music is OFF by default: a large library is hundreds of thousands of tracks
    (≈one fetch page per 400), and the size pain the curator hits is video
    (4K/specials). The norms + scoring + curator context all work per media_type,
    so music can be switched on later via include_music without other changes."""
    from collections import Counter
    plex_url = settings.effective_plex_url
    plex_token = settings.effective_plex_token
    if not plex_url or not plex_token:
        return error_of("err.plex.no_token")

    last = await run_read(get_datetime, "last_tech_sync_at")
    if not force and last and (datetime.utcnow() - last).total_seconds() < 12 * 3600:
        return {"skipped": True, "last": last.isoformat()}

    headers = plex_headers(plex_token)
    from src.database.models import LibraryConfig

    def _load_configs() -> dict:
        with get_db_session() as db:
            return {c.plex_section_key: (c.media_category, c.plex_section_title)
                    for c in db.query(LibraryConfig).all()}

    lib_configs = await run_read(_load_configs)

    _task = task_monitor.create(name=spec("task.plex.tech"), category="sync")
    task_monitor.start(_task)
    agg: dict = {}
    scanned, incomplete = set(), set()   # categories safe to prune vs. never
    from src.services.media_server.plex_adapter import to_media_item
    id_items: list = []                  # the same walk, for the id memory (server_id_map)

    async with httpx.AsyncClient(verify=tls_context(), timeout=90) as client:
        for sec_key, (category, sec_title) in lib_configs.items():
            type_num = _PLEX_TECH_TYPE.get(category)
            if not type_num:
                continue
            if category == "music" and not include_music:
                continue
            n_items = 0
            async for page in _iter_section_pages(client, plex_url, headers, sec_key, type_num):
                n_items += len(page)
                for it in page:
                    mi = to_media_item(it, str(sec_key))
                    if mi is not None:
                        id_items.append(mi)
                    if category == "movie":
                        ck = str(it.get("ratingKey"))
                        title = it.get("title")
                        ids = _parse_guids(it)
                    else:
                        ck = str(it.get("grandparentRatingKey")
                                 or it.get("parentRatingKey") or it.get("ratingKey"))
                        title = it.get("grandparentTitle") or it.get("title")
                        ids = {"tmdb_id": None, "tvdb_id": None}
                    if not ck or ck == "None":
                        continue
                    a = agg.setdefault(ck, {
                        "rating_key": ck, "media_type": category, "title": title,
                        "tmdb_id": ids["tmdb_id"], "tvdb_id": ids["tvdb_id"],
                        "size_bytes": 0, "primary_bytes": 0, "redundant_bytes": 0,
                        "duration_ms": 0, "res": Counter(), "codec": Counter(),
                        "hdr": False, "audio": set(), "subs": set(),
                        "count": 0, "versions": 1, "remux_files": 0})
                    m = _parse_media(it)
                    note_arrival(a.setdefault("arrivals", {}), it.get("addedAt"), m["size_bytes"])
                    a["size_bytes"] += m["size_bytes"] or 0           # total footprint
                    a["primary_bytes"] += m["primary_bytes"] or 0     # bitrate basis
                    a["redundant_bytes"] += (m["size_bytes"] or 0) - (m["primary_bytes"] or 0)
                    a["versions"] = max(a["versions"], m["versions"])
                    a["duration_ms"] += m["duration_ms"] or 0
                    if m["resolution"]:
                        a["res"][m["resolution"]] += 1
                    if m["codec"]:
                        a["codec"][m["codec"]] += 1
                    a["hdr"] = a["hdr"] or m["hdr"]
                    a["audio"] |= m["audio"]
                    a["subs"] |= m["subs"]
                    a["count"] += 1
                    if m.get("remux"):
                        a["remux_files"] += 1

            if n_items and _LAST_FETCH_COMPLETE.get((str(sec_key), str(type_num)), False):
                scanned.add(category)
            else:
                incomplete.add(category)   # partial or empty: this category is not pruned
            task_monitor.log(_task, spec("task.tech.section", section=sec_title, n=n_items))
            # Shows: merge series ids/title from the show items (type 2).
            if category in ("show", "anime"):
                for sh in await _fetch_section_all(client, plex_url, headers, sec_key, "2"):
                    mi = to_media_item(sh, str(sec_key))
                    if mi is not None:
                        id_items.append(mi)
                    rk = str(sh.get("ratingKey"))
                    if rk in agg:
                        gids = _parse_guids(sh)
                        agg[rk]["tmdb_id"] = agg[rk]["tmdb_id"] or gids["tmdb_id"]
                        agg[rk]["tvdb_id"] = agg[rk]["tvdb_id"] or gids["tvdb_id"]
                        agg[rk]["title"] = agg[rk]["title"] or sh.get("title")

    written = await run_write(_persist_tech_profiles, agg)
    try:
        # The same walk, filed in the id memory a server switch runs on
        # (docs/JELLYFIN_DESIGN.md §8.2). Additive: it never deletes a row.
        from src.services.media_server import active_kind, id_map
        if active_kind() == "plex":
            ids = await id_map.record_walk("plex", id_items)
            task_monitor.log(_task, spec("task.plex.ids", added=num(ids["added"]), updated=num(ids["updated"]),
                                         verified=num(ids["verified"])))
    except Exception as e:  # noqa: BLE001 - the profiles stand without it; the next walk files the ids
        logger.warning("[id-map] server ids not filed this walk (%s)", e)
    arr_cov = None
    try:
        # The arrs' own record first (services/arr_ledger): what they imported
        # since their last read, so this walk's size changes are not counted
        # a second time. The titles they cover get no addedAt arrivals here.
        from src.services import arr_ledger
        await arr_ledger.run_arr_ledger(since_only=True)
        arr_cov = await run_read(arr_ledger.covered)
    except Exception as e:  # noqa: BLE001 - the walk goes on without it
        logger.warning("[ledger] arr history not read before the walk (%s)", e)
    try:
        # The same walk, kept: titles that left, and the arrivals of what no
        # arr covers. Its own transaction — a ledger fault never costs the profiles.
        await run_write(persist_ledger, agg, scanned - incomplete, None, arr_cov)
    except Exception as e:
        logger.warning("[ledger] library ledger not written this walk (%s) - the next walk "
                       "catches up, arrivals are back-dated", e)
    pruned = await run_write(_prune_stale_tech_profiles, set(agg.keys()), scanned - incomplete)
    if pruned:
        task_monitor.log(_task, spec("task.plex.pruned", count=num(pruned)))
        from src.services.size_norms import invalidate_norms_cache
        invalidate_norms_cache()
    await run_write(set_datetime, "last_tech_sync_at", datetime.utcnow())
    task_monitor.done(_task, spec("task.plex.tech_done", n=written, count=num(written)))
    logger.info("[tech] wrote %d MediaTechProfile rows across %d items", written, len(agg))
    return {"profiles": written, "items": len(agg), "pruned": pruned}
