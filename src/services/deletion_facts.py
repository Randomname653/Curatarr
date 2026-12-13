"""The fact line on a Deletions card: the year, when it came in, the file's
quality and path, how much of it the library holds, and who in the
household played it how often - what the owner checks before trusting a
"delete". Path and import date come from the arr at analysis time and are
stored on the proposal; the rest is read here.

Read when a page of proposals is served, not stored with the proposal: a play
from last night counts on the next page load, not after the next analysis.
Everything comes from tables the Plex/Jellyfin sync already fills (the media
identity, the tech profile, the watch history); nothing goes out.

Plays are matched the way the judge matches them (pillars._watch_filters):
title, series title, TMDB id or artist MBID, and the right media family, so
a film never counts a same-named song. A series counts distinct episodes, a
film or an artist counts plays."""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_RESOLUTIONS = ("4k", "1080", "720", "sd")


def arr_time(raw):
    """An arr ``added`` stamp ("2024-05-01T12:00:00Z") as a naive UTC
    datetime; None for a missing, unreadable or placeholder value (Sonarr
    and Lidarr write 0001-01-01 for "never")."""
    from datetime import datetime
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        from datetime import timezone
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt if dt.year > 1900 else None


def proposal_place(p: dict) -> dict:
    """The DeletionProposal columns for where a candidate lives: its path,
    the arr's import date and how it was downloaded (``grab_protocols``)."""
    path = p.get("path")
    via = p.get("via")
    return {"file_path": (path[:1024] if isinstance(path, str) and path else None),
            "added_at": arr_time(p.get("added")),
            "download_via": via if via in _VIA else None}


# The arrs' DownloadProtocol enum in a grab's history data: 1 usenet, 2 torrent
# (Radarr and Sonarr v3; older installs write the name).
_PROTOCOLS = {"1": "usenet", "2": "torrent", "usenet": "usenet", "torrent": "torrent"}
_VIA = ("usenet", "torrent", "mixed")
_GRAB = 1                       # history eventType "grabbed" in Radarr and Sonarr
_HISTORY_PATH = {"radarr": ("/api/v3/history/movie", "movieId"),
                 "sonarr": ("/api/v3/history/series", "seriesId")}


def protocol_of(records: list) -> str | None:
    """usenet, torrent or mixed from an item's grab records; None when none
    says. A torrent grab is what matters on a Deletions card: its file can
    be a hardlink the torrent client still seeds, and deleting it in the arr
    frees no space until the torrent goes too."""
    seen = set()
    for r in records or []:
        data = (r or {}).get("data") or {}
        proto = _PROTOCOLS.get(str(data.get("protocol", "")).lower())
        if proto is None and data.get("torrentInfoHash"):
            proto = "torrent"
        if proto:
            seen.add(proto)
    if not seen:
        return None
    return seen.pop() if len(seen) == 1 else "mixed"


async def grab_protocols(proposals: list[dict], concurrency: int = 4) -> None:
    """Set ``via`` on each Radarr/Sonarr proposal from its grab history, one
    small history call per item (only the proposals, not the whole pool).
    An unreadable history leaves ``via`` unset: unknown, not usenet."""
    import asyncio
    from src.config import settings
    from src.services.arr_client import RadarrClient, SonarrClient
    conf = {"radarr": (RadarrClient, settings.RADARR_URL, settings.RADARR_API_KEY),
            "sonarr": (SonarrClient, settings.SONARR_URL, settings.SONARR_API_KEY)}
    gate = asyncio.Semaphore(concurrency)

    async def one(client, svc, p):
        path, key = _HISTORY_PATH[svc]
        try:
            async with gate:
                body = await client.request("GET", path, timeout=20, max_timeout_retries=0,
                                            params={key: int(p["arr_id"]), "eventType": _GRAB})
        except Exception as e:  # noqa: BLE001 - the card shows no hint, nothing else changes
            logger.info("[deletions] %s grab history for %r unreadable: %s", svc, p.get("title"), e)
            return
        records = body if isinstance(body, list) else (body or {}).get("records") or []
        p["via"] = protocol_of(records)

    for svc, (cls, url, api_key) in conf.items():
        mine = [p for p in proposals if p.get("service") == svc and str(p.get("arr_id") or "").isdigit()]
        if not mine or not url or not api_key:
            continue
        try:
            async with cls(url, api_key) as client:
                await asyncio.gather(*(one(client, svc, p) for p in mine))
        except Exception as e:  # noqa: BLE001 - as above
            logger.info("[deletions] %s grab history unreadable: %s", svc, e)


def _quality(prof) -> dict | None:
    if prof is None:
        return None
    res = (prof.resolution or "").lower()
    out = {
        "resolution": res if res in _RESOLUTIONS else None,
        "codec": (prof.codec or "").upper() or None,
        "hdr": bool(prof.hdr),
        "remux": bool(prof.is_remux),
        "items": int(prof.item_count or 0) or None,
    }
    return out if any(out.values()) else None


def _plays(db, p, names: dict) -> list[dict]:
    """[{name, plays, episodes, last}] per member who played it, most first."""
    from src.database.models import WatchHistoryEntry as W
    from src.services.pillars import _watch_filters
    from src.services.viewing_sessions import episode_id
    item = {"title": p.title, "tmdb_id": p.tmdb_id}
    filters = _watch_filters(item, p.category or "")
    if not filters:
        return []
    rows = (db.query(W.user_id, W.season, W.episode, W.viewed_at, W.title, W.series_title)
              .filter(*filters).all())
    by_user: dict[int, list] = {}
    for r in rows:
        by_user.setdefault(r.user_id, []).append(r)
    out = []
    for uid, urows in by_user.items():
        if uid not in names:          # a removed member's plays stay, the name is gone
            continue
        eps = {k for r in urows if (k := episode_id(r.season, r.episode, r.title, r.series_title)) is not None}
        last = max((r.viewed_at for r in urows if r.viewed_at), default=None)
        out.append({"name": names[uid], "plays": len(urows), "episodes": len(eps),
                    "last": last.date().isoformat() if last else None})
    return sorted(out, key=lambda m: (-m["plays"], m["name"].lower()))


def attach_facts(db, rows: list, dicts: list[dict]) -> list[dict]:
    """Give each served proposal dict a ``facts`` block. ``rows`` and
    ``dicts`` are the same proposals in the same order. One bad row loses its
    facts, never the page."""
    from sqlalchemy import or_
    from src.database.models import MediaIdentity, MediaTechProfile, User
    if not rows:
        return dicts
    tmdb = {p.tmdb_id for p in rows if p.tmdb_id}
    tvdb = {p.tvdb_id for p in rows if p.tvdb_id}
    titles = {p.title for p in rows if p.title}

    def _index(model):
        conds = [model.title.in_(titles)]
        if tmdb:
            conds.append(model.tmdb_id.in_(tmdb))
        if tvdb:
            conds.append(model.tvdb_id.in_(tvdb))
        by_id, by_title = {}, {}
        for r in db.query(model).filter(or_(*conds)).all():
            kind = "music" if r.media_type == "music" else "video"
            if r.tmdb_id:
                by_id.setdefault(("tmdb", kind, r.tmdb_id), r)
            if r.tvdb_id:
                by_id.setdefault(("tvdb", kind, r.tvdb_id), r)
            if r.title:
                by_title.setdefault((kind, r.title.lower()), r)
        return by_id, by_title

    def _find(index, p):
        by_id, by_title = index
        kind = "music" if p.category == "music" else "video"
        # A film is found by its TMDB id, a series by its TVDB id first.
        keys = ([("tvdb", kind, p.tvdb_id), ("tmdb", kind, p.tmdb_id)] if p.category in ("show", "anime")
                else [("tmdb", kind, p.tmdb_id), ("tvdb", kind, p.tvdb_id)])
        for k in keys:
            if k[2] and k in by_id:
                return by_id[k]
        return by_title.get((kind, (p.title or "").lower()))

    idents, techs = _index(MediaIdentity), _index(MediaTechProfile)
    names = {u.id: u.plex_username or f"user {u.id}"
             for u in db.query(User.id, User.plex_username).filter(User.is_active.isnot(False)).all()}
    for p, d in zip(rows, dicts):
        try:
            ident = _find(idents, p)
            d["facts"] = {
                "year": (ident.year if ident is not None and p.category != "music" else None),
                "quality": _quality(_find(techs, p)),
                "plays": _plays(db, p, names),
                "path": getattr(p, "file_path", None) or None,
                "added": (p.added_at.date().isoformat() if getattr(p, "added_at", None) else None),
                "via": getattr(p, "download_via", None) or None,
            }
        except Exception as e:
            logger.warning("[deletions] facts for %r failed: %s", p.title, e, exc_info=True)
    return dicts
