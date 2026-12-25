"""Views in Plex that the incremental sync never asks for.

Plex gives a title that was removed and added again its old view date back.
The sync asks for dates since its last run, so such a title read as never
started. Once a day the owner's whole video listing is compared with the
watch history, and what is missing under any key is added. A series can carry
a view while none of its episodes does: it is stored as started, episode
unknown. All rows are ``source="marked"``: seen, but not when exactly or how
long (services/wrapup_facts.a_play).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

import httpx

from src.database import orphaned
from src.database.connection import get_db_session
from src.database.models import User, WatchHistoryEntry as W
from src.database.runner import run_read, run_write
from src.services.app_state import get_state, set_state
from src.services.clock import utc_from_timestamp, utc_now
from src.services.http_client import tls_context
from src.services.library_memory import normalize_title
from src.services.media_server.plex_http import page_listing, plex_headers

logger = logging.getLogger(__name__)

STATE_KEY = "plex_catchup_at"
EVERY = timedelta(hours=24)
# Newer views belong to the normal sync, which knows their play events.
RECENT = timedelta(days=1)


def _name(title) -> str:
    # a title without Latin letters normalises to nothing
    return normalize_title(title) or (title or "").strip().lower()


def _tmdb(item: dict) -> Optional[int]:
    for guid in item.get("Guid") or []:
        gid = str(guid.get("id") or "")
        if gid.startswith("tmdb://") and gid[7:].isdigit():
            return int(gid[7:])
    return None


def _int(value) -> Optional[int]:
    return int(value) if value is not None and str(value).isdigit() else None


async def _listing(client, plex_url: str, headers: dict, section: str, **params) -> list:
    resp = await page_listing(client, f"{plex_url}/library/sections/{section}/all",
                              headers=headers, params={"includeGuids": "1", **params})
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}")
    return resp.items


async def _read(plex_url: str, token: str, lib_configs: dict) -> tuple[list, bool]:
    """([(category, films, shows, episodes)], every library answered)."""
    out, whole = [], True
    headers = plex_headers(token)
    async with httpx.AsyncClient(verify=tls_context(), timeout=60) as client:
        for section, (category, _type, title) in lib_configs.items():
            if category not in ("movie", "show", "anime"):
                continue
            try:
                if category == "movie":
                    films = await _listing(client, plex_url, headers, section, type="1", **{"viewCount>>": "0"})
                    out.append((category, films, [], []))
                else:
                    shows = await _listing(client, plex_url, headers, section, type="2")
                    eps = await _listing(client, plex_url, headers, section, type="4", **{"viewCount>>": "0"})
                    out.append((category, [], shows, eps))
            except Exception as e:  # noqa: BLE001 - asked again with the next sync
                whole = False
                logger.warning("Plex catch-up: library %r not read: %s", title, e)
    return out, whole


class _Known:
    """What the owner's history already holds, under any key."""

    def __init__(self, rows: list, listed: list):
        """``listed``: every episode Plex lists as viewed."""
        # "Episode 1" exists in every season: a title Plex lists under several
        # numbers does not say which episode a numbered play was.
        numbers: dict = {}
        for e in listed:
            number = (_int(e.get("parentIndex")), _int(e.get("index")))
            if None not in number:
                numbers.setdefault((_name(e.get("grandparentTitle")), _name(e.get("title"))), set()).add(number)
        shared = {title for title, found in numbers.items() if len(found) > 1}
        self.keys = {str(r.plex_item_id) for r in rows}
        self.names, self.ids, self.episodes = set(), set(), set()
        for r in rows:
            film = r.media_type == "movie"
            name = _name(r.title if film else r.series_title or r.title)
            self.names.add((film, name))
            if r.tmdb_id:
                self.ids.add((film, int(r.tmdb_id)))
            if not film:
                self.episodes.add((name, r.season, r.episode))
                # an imported play names its episode, not its number, and a
                # re-added series can come back numbered differently
                titled = (name, _name(r.title))
                if r.season is None or r.episode is None or titled not in shared:
                    self.episodes.add(titled)

    def title(self, item: dict, film: bool) -> bool:
        return (str(item["ratingKey"]) in self.keys or (film, _name(item.get("title"))) in self.names
                or (film, _tmdb(item)) in self.ids)

    def episode(self, e: dict) -> bool:
        name = _name(e.get("grandparentTitle"))
        return (str(e["ratingKey"]) in self.keys
                or (name, _int(e.get("parentIndex")), _int(e.get("index"))) in self.episodes
                or (name, _name(e.get("title"))) in self.episodes)


def _row(user: User, item: dict, category: str, **kw) -> W:
    duration = _int(item.get("duration"))
    fields = {
        "user_id": user.id, "plex_user_id": str(user.plex_user_id or ""),
        "plex_item_id": str(item["ratingKey"]), "title": item.get("title") or "",
        "media_type": category, "viewed_at": utc_from_timestamp(int(item["lastViewedAt"])),
        "duration_ms": duration, "view_offset_ms": duration, "completed": True,
        "genres": ",".join(g.get("tag", "") for g in item.get("Genre") or [] if g.get("tag")),
        "tmdb_id": _tmdb(item), "source": "marked",
    }
    return W(**{**fields, **kw})


def _store(libraries: list, before: datetime) -> int:
    from src.services.plex_sync import drop_switch_marks
    switch = get_state("switch_plex_marks")
    views: set = set()

    def old(items: list) -> list:
        """The items viewed before ``before``, one per view: Plex keeps a view
        per guid, so a title held in two libraries carries it on both copies."""
        keep = [i for i in items if i.get("ratingKey") and i.get("lastViewedAt")
                and utc_from_timestamp(int(i["lastViewedAt"])) < before]
        drop_switch_marks(keep, switch)
        once = []
        for i in keep:
            guid = i.get("guid")
            if guid and guid in views:
                continue
            views.add(guid)
            once.append(i)
        return once

    with get_db_session() as db:
        orphaned.include(db)       # a hidden play is a known one
        owner = db.query(User).filter(User.is_admin.is_(True)).order_by(User.id).first()
        if owner is None:
            return 0
        rows = db.query(W.id, W.plex_item_id, W.media_type, W.title, W.series_title, W.season, W.episode,
                        W.tmdb_id, W.source).filter(
            W.user_id == owner.id, W.media_type.in_(("movie", "show", "anime"))).all()
        # The series' own row has served once an episode of it is stored.
        played = {_name(r.series_title) for r in rows if r.media_type != "movie" and r.episode is not None}
        served = [r.id for r in rows if r.source == "marked" and r.media_type != "movie" and r.episode is None
                  and r.title == r.series_title and _name(r.series_title) in played]
        if served:
            db.query(W).filter(W.id.in_(served)).delete(synchronize_session=False)
        known = _Known(rows, [e for _, _, _, episodes in libraries for e in episodes])
        new: list = []
        for category, films, shows, episodes in libraries:
            new += [_row(owner, f, category) for f in old(films) if not known.title(f, True)]
            by_key = {str(s.get("ratingKey")): s for s in shows}
            with_episode = {str(e.get("grandparentRatingKey")) for e in episodes}
            for e in old(episodes):
                if known.episode(e):
                    continue
                show = by_key.get(str(e.get("grandparentRatingKey"))) or {}
                new.append(_row(owner, {**e, "Genre": e.get("Genre") or show.get("Genre")}, category,
                                series_title=e.get("grandparentTitle"), season=_int(e.get("parentIndex")),
                                episode=_int(e.get("index")), tmdb_id=_tmdb(show)))
            new += [_row(owner, s, category, series_title=s.get("title"), completed=False,
                         duration_ms=None, view_offset_ms=None)
                    for s in old(shows) if str(s["ratingKey"]) not in with_episode and not known.title(s, False)]
        db.add_all(new)
        db.commit()
        return len(new)


async def catch_up(plex_url: str, token: str, lib_configs: dict) -> int:
    """Add the owner's views the history lacks; how many. At most once a day."""
    now = utc_now()
    last = await run_read(get_state, STATE_KEY)
    if last and now - datetime.fromisoformat(last) < EVERY:
        return 0
    libraries, whole = await _read(plex_url, token, lib_configs)
    added = await run_write(_store, libraries, now - RECENT)
    if whole:
        await run_write(set_state, STATE_KEY, now.isoformat())
    if added:
        logger.info("Plex catch-up: %d view(s) older than the last sync added", added)
    return added
