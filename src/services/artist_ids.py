"""Curatarr — which MusicBrainz artist a played name is.

The plays carry an ``artist_mbid`` that feeds MusicBrainz genres into the
taste profile, the artist pictures (MBID -> Deezer), SoulSync and similar
artists. It came from a MusicBrainz NAME search that took the first artist
of that name, so namesakes got each other's ids: a rapper an author's, an
artist their tribute band's, a British band a German dance trio's. In a
library a noticeable share of the artists the media server has an id for
disagree with it.

The media server knows better for what is in the library: Plex files an
``mbid://`` guid per artist (nearly all of them), Jellyfin a
MusicBrainzArtist id, both kept in the music index (services/lyrics
``plex_artists``). It is not always right either (one artist can carry
another artist's id), so an id counts only when MusicBrainz knows it by the
played name (music_metadata.mbid_fits: its name, sort name or an alias).

``repair`` walks the played artists, most played first, a budget of
MusicBrainz look-ups per run (1 a second), and:

* takes the library's id where it fits the name and the plays carry another;
* drops an id that does not fit the name at all (the tribute band), so the
  stricter name search (music_metadata.mb_pick_artist: no guess between
  namesakes) can look again - or the name keeps none;
* swaps the genres the wrong id brought (the plays whose genres are exactly
  that artist's MusicBrainz genres) for the right one's, or clears them for
  Last.fm to fill.

A name and id once checked are not checked again (cached a year). Never
raises.
"""
from __future__ import annotations

import logging
from collections import Counter
from typing import Optional

logger = logging.getLogger(__name__)

BUDGET = 300            # MusicBrainz look-ups per run, about five minutes


def library_mbids(names: list) -> dict:
    """{played name: mbid} from the media server's own artists, for names
    the library has exactly one id for. Blocking."""
    from src.services.lyrics import plex_artists
    from src.services.music_metadata import _fold
    exact: dict = {}
    folded: dict = {}
    for a in plex_artists():
        if a.get("mbid") and a.get("name"):
            exact.setdefault(a["name"].casefold(), set()).add(a["mbid"])
            folded.setdefault(_fold(a["name"]), set()).add(a["mbid"])
    out = {}
    for n in names:
        # The name as written first: folding accents away made one artist of
        # two library entries a letter apart, and neither got its id.
        ids = exact.get(n.casefold()) or folded.get(_fold(n)) or set()
        if len(ids) == 1:
            out[n] = next(iter(ids))
    return out


def _played(user_id: int) -> list:
    """[(name, current mbid or None, plays)] - every played artist name of
    the member, most played first, with the id most of its plays carry.
    Blocking."""
    from sqlalchemy import func
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    with get_db_session() as db:
        rows = (db.query(W.series_title, W.artist_mbid, func.count(W.id))
                .filter(W.user_id == user_id, W.media_type == "music", W.series_title.isnot(None))
                .group_by(W.series_title, W.artist_mbid).all())
    per: dict = {}
    for name, mbid, n in rows:
        c = per.setdefault(name, Counter())
        c[mbid] += n
    out = []
    for name, c in per.items():
        ids = Counter({k: v for k, v in c.items() if k})
        out.append((name, ids.most_common(1)[0][0] if ids else None, sum(c.values())))
    return sorted(out, key=lambda r: -r[2])


def _rewrite(user_id: int, name: str, old: Optional[str], new: Optional[str],
             old_genres: Optional[str], new_genres: Optional[str]) -> int:
    """Every play of ``name`` gets ``new`` (None: no id); the plays whose
    genres are the old id's MusicBrainz genres get the new one's ("" lets
    Last.fm fill them; None: MusicBrainz did not answer, genres stay).
    Returns the plays changed. Blocking (writer)."""
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    with get_db_session() as db:
        q = db.query(W).filter(W.user_id == user_id, W.media_type == "music", W.series_title == name)
        n = q.update({"artist_mbid": new}, synchronize_session=False)
        if old_genres and new_genres is not None:
            (db.query(W).filter(W.user_id == user_id, W.media_type == "music", W.series_title == name,
                                W.genres == old_genres)
             .update({"genres": new_genres}, synchronize_session=False))
        db.commit()
    return n


async def _genres(name: str, mbid: Optional[str]) -> Optional[str]:
    from src.services.music_matcher import _mb_genres
    from src.services.music_metadata import TRANSIENT, fetch_musicbrainz_artist
    if not mbid:
        return ""
    p = await fetch_musicbrainz_artist(name, mbid=mbid)
    return None if p is TRANSIENT else _mb_genres(p)   # None: not known this time


def _checked_key(name: str, mbid: Optional[str]) -> str:
    from src.services.music_metadata import _fold
    return f"artist_ids:checked:{mbid or '-'}:{_fold(name)[:60]}"


async def repair(user_id: int, budget: int = BUDGET) -> dict:
    """One budgeted pass over the member's played artists (see the module
    docstring). Returns {checked, fixed, dropped, kept, left}."""
    import asyncio

    from src.database.runner import run_read, run_write
    from src.services.music_metadata import _cache_get, _cache_set, mbid_fits
    out = {"checked": 0, "fixed": 0, "dropped": 0, "kept": 0, "left": 0}
    try:
        played = await run_read(_played, user_id)
        lib = await asyncio.to_thread(library_mbids, [n for n, _m, _p in played])
    except Exception as e:  # noqa: BLE001 - no index yet: nothing to compare with
        logger.warning("[artist_ids] could not read the plays or the library: %s", e)
        return out
    # Where the library disagrees first (the
    # mismatches that are certain), then the rest by plays: a check of every
    # other id takes weeks at one a second.
    played.sort(key=lambda r: (not (lib.get(r[0]) and lib[r[0]] != r[1]), -r[2]))
    away = 0                                # MusicBrainz unanswered in a row
    for name, cur, _plays in played:
        if away >= 3:
            out["left"] += 1                # it is away: the next run goes on
            continue
        want = lib.get(name)
        if not cur and not want:
            continue
        key = _checked_key(name, cur)
        if (await asyncio.to_thread(_cache_get, key)) and (not want or want == cur):
            continue
        if out["checked"] >= budget:
            out["left"] += 1
            continue
        out["checked"] += 1
        try:
            if want and want != cur:
                fits = await mbid_fits(name, want)
                if fits is None:
                    away += 1
                    continue
                away = 0
                if fits:
                    n = await run_write(_rewrite, user_id, name, cur, want,
                                        await _genres(name, cur), await _genres(name, want))
                    out["fixed"] += 1
                    logger.info("[artist_ids] %s: the library's id %s replaces %s (%d plays)",
                                name, want, cur, n)
                    await asyncio.to_thread(_cache_set, _checked_key(name, want), True, 365)
                    continue
            if cur:
                fits = await mbid_fits(name, cur)
                if fits is None:
                    away += 1
                    continue
                away = 0
                if not fits:
                    n = await run_write(_rewrite, user_id, name, cur, None, await _genres(name, cur), "")
                    out["dropped"] += 1
                    logger.info("[artist_ids] %s: id %s is another artist - dropped (%d plays)",
                                name, cur, n)
                    continue
                out["kept"] += 1
            await asyncio.to_thread(_cache_set, key, True, 365)
        except Exception as e:  # noqa: BLE001 - one artist: the next run tries again
            logger.warning("[artist_ids] %s not checked: %s", name, e)
    logger.info("[artist_ids] user %d: %s", user_id, out)
    return out
