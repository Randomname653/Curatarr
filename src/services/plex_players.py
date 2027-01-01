"""Curatarr — the player of every Plex play.

What the Wrap-Up's "phone after midnight" needs, and nothing stored
(measured against a live server): every Plex history event names
its device (``deviceID``); Plex's ``/devices`` gives that device's name and
platform ("iPhone" / "iOS", a TV box / "Android"). The sync
writes them from now on (plex_plays.player_of); ``run_player_backfill``
fills the plays already stored, once, from the whole history Plex still
holds. No model. (An artist's moods come from services/music_tags.)
"""
import calendar
import logging
from typing import Optional

from src.database.connection import get_db_session

logger = logging.getLogger(__name__)

PLAYERS_DONE_KEY = "plex_players_backfilled"
_PAGE = 1000
_SAME_PLAY_S = 90


def _plex():
    from src.config import settings
    from src.services.media_server.plex_http import plex_headers
    from src.services.media_server import active_kind
    url, token = settings.effective_plex_url, settings.effective_plex_token
    # A Jellyfin install files each play's device as it records it
    # (jellyfin_history); a Plex still in .env is not this install's server.
    if not url or not token or active_kind() != "plex":
        return None, None
    return url, plex_headers(token)


# ── the player of the plays already stored ──────────────────────────────────

def fill_players(by_rk: dict, players: dict, by_ts: Optional[dict] = None) -> int:
    """Set player and platform on stored Plex plays that have none, from the
    history event of the same item within 90 s, else (``by_ts``: {second:
    [(device, title)]}) an event of the same title within 2 s: a track Plex
    re-added under a new key keeps its history under the new one (common
    on music plays). Blocking — call via ``run_write``.
    Returns the rows filled."""
    from sqlalchemy import func
    from src.database.models import WatchHistoryEntry as W
    filled = 0
    with get_db_session() as db:
        rows = (db.query(W.id, W.plex_item_id, W.viewed_at, W.title)
                .filter(W.platform.is_(None), func.coalesce(W.source, "").notin_(("spotify", "netflix")),
                        W.viewed_at.isnot(None)).all())
        updates = []
        for rid, rk, at, title in rows:
            ts = calendar.timegm(at.utctimetuple())
            near = [(abs(t - ts), d) for t, d in by_rk.get(str(rk), ()) if abs(t - ts) <= _SAME_PLAY_S]
            if not near and by_ts and title:
                want = title.strip().lower()
                near = [(abs(dt), d) for dt in (0, -1, 1, -2, 2)
                        for d, t in by_ts.get(ts + dt, ()) if t == want]
            if not near:
                continue
            name, platform = players.get(min(near)[1], (None, None))
            if name or platform:
                updates.append({"id": rid, "player": name, "platform": platform})
        for i in range(0, len(updates), 2000):
            db.bulk_update_mappings(W, updates[i:i + 2000])
            db.commit()
        filled = len(updates)
    return filled


async def run_player_backfill(task=None) -> bool:
    """Once: the whole history Plex holds, matched to the stored plays."""
    import httpx
    from src.database.runner import run_read, run_write
    from src.services.app_state import get_state, set_state
    from src.services.http_client import tls_context
    from src.services.plex_sync import fetch_players
    if await run_read(get_state, PLAYERS_DONE_KEY) == "1":
        return True
    url, headers = _plex()
    if not url:
        return True
    players = await fetch_players(url, headers)
    if not players:
        return False                 # Plex down or no devices: try again next tick
    by_rk: dict = {}
    by_ts: dict = {}
    start, complete = 0, False
    async with httpx.AsyncClient(verify=tls_context(), timeout=60) as client:
        while True:
            r = await client.get(f"{url}/status/sessions/history/all", params={"sort": "viewedAt:desc"},
                                 headers={**headers, "X-Plex-Container-Start": str(start),
                                          "X-Plex-Container-Size": str(_PAGE)})
            if r.status_code != 200:
                break
            items = (r.json().get("MediaContainer") or {}).get("Metadata") or []
            for h in items:
                if h.get("viewedAt") is None or h.get("deviceID") is None:
                    continue
                try:
                    vts, dev = int(h["viewedAt"]), int(h["deviceID"])
                except (TypeError, ValueError):
                    continue         # one unreadable item must not stop the once-backfill for good
                # Most track events have no ratingKey any
                # more (the track was re-added): they still name the second,
                # the title and the device.
                if h.get("ratingKey"):
                    by_rk.setdefault(str(h["ratingKey"]), []).append((vts, dev))
                by_ts.setdefault(vts, []).append((dev, (h.get("title") or "").strip().lower()))
            if len(items) < _PAGE:
                complete = True
                break
            start += len(items)
    if not complete:
        return False
    filled = await run_write(fill_players, by_rk, players, by_ts)
    await run_write(set_state, PLAYERS_DONE_KEY, "1")
    logger.info("[players] %d stored Plex play(s) got their player from %d history item(s)",
                filled, len(by_rk))
    return True

