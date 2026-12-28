"""
Curatarr — Album dossier: album-level evidence for music debates.

Music proposals and chat anchors are ARTIST-level; albums only ever
appeared as bare names inside debates (one album discussion argued
"definitive version" with zero album facts). Design validated by a
probe before wiring: everything is deterministic — no LLM.

  Type        Lidarr albumType + secondaryTypes (Compilation/Live/Remix —
              the "definitive version" signal), release year, monitored
  Stock       trackFileCount/trackCount + sizeOnDisk
  Community   Last.fm album.getInfo listeners/playcount + tags, plus the
              album's ListenBrainz rank within the artist's own catalogue
              by global listens (one token-authed call, 30 d-cached per
              artist — needs LISTENBRAINZ_TOKEN)
  Listener    the album's TRACKS matched against the listening history of
              the user who asks: "3/10 tracks played, 12 plays — top: Track G
              (9)" (the typical case: many artist plays but barely THIS
              album); the owner also gets the other members' sum
  Styles      per-work Discogs styles from the offline snapshot, if any

Two LAN calls + one Last.fm call + one ListenBrainz call per dossier;
used on demand when a chat or discussion names an album of the active
artist.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

import httpx

from src.config import settings
from src.services.enrichment_state import log_topup_failure
from src.database.loop_guard import sqlite_connect
from src.services import lastfm_budget, lyrics
from src.services.http_client import tls_context
from src.services.name_script import name_key

logger = logging.getLogger(__name__)

_norm = name_key


async def _lidarr_artist_albums(artist_name: str) -> tuple[Optional[dict], list]:
    """(artist_obj, albums) from Lidarr, or (None, [])."""
    base = (settings.LIDARR_URL or "").rstrip("/")
    key = settings.LIDARR_API_KEY
    if not base or not key:
        return None, []
    try:
        # The artist from the cached library, not a fresh full /artist list
        # (large and slow on a big Lidarr) per dossier (find_lidarr_artist).
        from src.services.lidarr_discography import find_lidarr_artist
        async with httpx.AsyncClient(verify=tls_context(), timeout=20) as c:
            artist = await find_lidarr_artist(
                c, base, key, name=artist_name,
                same_name=lambda a, b: _norm(a) == _norm(b))
            if not artist:
                return None, []
            albums = (await c.get(f"{base}/api/v1/album",
                                  params={"artistId": artist["id"]},
                                  headers={"X-Api-Key": key})).json()
            return artist, albums or []
    except Exception as e:
        log_topup_failure(logger, "[album] lidarr fetch", artist_name, e)
        return None, []


def _plex_album(artist_name: str, album_title: str) -> tuple:
    """(artist_obj, album_obj, track titles) from the Plex music index in the
    keys the Lidarr objects carry, or (None, None, [])."""
    try:
        a = lyrics.plex_artist_lookup(name=artist_name)
        if not a:
            return None, None, []
        want = _norm(album_title)
        alb = next((x for x in lyrics.plex_artist_albums(a["artist_key"]) if _norm(x.get("album")) == want), None)
        if not alb:
            return None, None, []
        tracks = lyrics.plex_album_tracks(alb["album_key"])
    except Exception as e:
        logger.warning("[album] plex index failed for %r / %r: %s", artist_name,
                       album_title, e, exc_info=True)
        return None, None, []
    artist_obj = {"id": a["artist_key"], "artistName": a.get("name"), "foreignArtistId": a.get("mbid")}
    album_obj = {"id": alb["album_key"], "title": alb.get("album"),
                 "releaseDate": f"{alb['year']}-01-01" if alb.get("year") else "",
                 "albumType": "Album", "secondaryTypes": [], "monitored": True,
                 "statistics": {"trackFileCount": alb.get("tracks") or 0, "trackCount": alb.get("tracks") or 0,
                                "sizeOnDisk": alb.get("size_bytes") or 0}}
    return artist_obj, album_obj, [t.get("title") for t in tracks if t.get("title")]


def find_album(albums: list, album_title: str) -> Optional[dict]:
    want = _norm(album_title)
    return next((a for a in albums if _norm(a.get("title")) == want), None)


def mb_album_line(rg: dict) -> str:
    """One release group from the MusicBrainz dump as a dossier line."""
    bits = []
    for key in ("genres", "tags"):
        names = [g["name"] for g in sorted(rg.get(key) or [], key=lambda g: -g.get("count", 0))[:6]]
        if names:
            bits.append(f"{key} " + ", ".join(names))
    r = rg.get("rating") or {}
    from src.services.verified_data import MB_MIN_VOTES
    if r.get("value") and int(r.get("votes-count") or 0) >= MB_MIN_VOTES:
        bits.append(f"rating {float(r['value']):g}/5 ({int(r['votes-count'])} votes)")
    if rg.get("first-release-date"):
        bits.append(f"first released {rg['first-release-date']}")
    from src.services.mb_offline import is_list
    lists = [n for n in rg.get("lists") or [] if is_list(n)]
    if lists:
        bits.append("on the lists " + ", ".join(lists[:6]))
    if rg.get("wikidata"):
        from src.services.wikidata_music_facts import awards_line, facts_for
        won = awards_line(None, [(rg.get("title"), facts_for(rg["wikidata"]))])
        if won:
            bits.append(won)
    return "MusicBrainz: " + "; ".join(bits) if bits else ""


async def build_album_dossier(user_id: int, artist_name: str, album_title: str,
                              *, owner: bool = False) -> Optional[str]:
    """One evidence block for a single album, or None when neither Lidarr nor
    the Plex index has it under this artist. Deterministic — every number has
    a source.

    The plays are those of ``user_id``. ``owner``: they curate for the
    household and also read what the others played, as a sum without names."""
    tnames_plex = None
    artist, albums = await _lidarr_artist_albums(artist_name)
    if artist:
        alb = find_album(albums, album_title)
    else:
        # Lidarr optional: the Plex music index in the same shape
        artist, alb, tnames_plex = await asyncio.to_thread(_plex_album, artist_name, album_title)
    if not artist or not alb:
        return None

    lines = []
    year = (alb.get("releaseDate") or "")[:4]
    a_type = alb.get("albumType") or "Album"
    secondary = [s for s in (alb.get("secondaryTypes") or []) if s]
    type_str = a_type + (f" ({', '.join(secondary)})" if secondary else "")
    lines.append(f"[ALBUM DOSSIER] '{alb.get('title')}' by "
                 f"{artist.get('artistName')} ({year or '?'}) — {type_str}"
                 + ("" if alb.get("monitored") else ", not monitored"))

    st = alb.get("statistics") or {}
    files, total_t = st.get("trackFileCount") or 0, st.get("trackCount") or 0
    size = (st.get("sizeOnDisk") or 0) / 1e9
    lines.append(f"On disk: {files}/{total_t} tracks, {size:.2f} GB")

    # album tracklist -> plays (LAN + one history query)
    tnames: list[str] = list(tnames_plex or [])
    # Tracklist already known (Plex), or no Lidarr to ask.
    if not tnames and settings.LIDARR_URL:
        try:
            base = settings.LIDARR_URL.rstrip("/")
            async with httpx.AsyncClient(verify=tls_context(), timeout=15) as c:
                tracks = (await c.get(f"{base}/api/v1/track",
                                      params={"albumId": alb["id"]},
                                      headers={"X-Api-Key": settings.LIDARR_API_KEY})).json()
            tnames = [t.get("title") for t in tracks if t.get("title")]
        except Exception as e:
            log_topup_failure(logger, "[album] tracklist", album_title, e)
    if tnames:
        def _plays():
            from sqlalchemy import func
            from src.database.connection import get_db_session
            from src.database.models import WatchHistoryEntry as W
            with get_db_session() as db:
                return [tuple(r) for r in (db.query(W.title, W.user_id == user_id, func.count(W.id))
                        .filter(W.media_type == "music",
                                W.series_title == artist.get("artistName"),
                                W.title.in_(tnames))
                        .group_by(W.title, W.user_id == user_id).all())]

        try:
            from src.database.runner import run_read
            rows = await run_read(_plays)
            played = {t: n for t, own, n in rows if own}
            others = {t: n for t, own, n in rows if not own}
            if played:
                top = sorted(played.items(), key=lambda x: -x[1])[:3]
                top_s = ", ".join(f"{t} ({n})" for t, n in top)
                lines.append(f"User's plays: {len(played)}/{len(tnames)} tracks "
                             f"played, {sum(played.values())} plays — top: {top_s}")
            else:
                lines.append(f"User's plays: NONE of the {len(tnames)} tracks "
                             "appear in their listening history")
            if owner and others:
                lines.append(f"Other members' plays: {sum(others.values())} plays of "
                             f"{len(others)}/{len(tnames)} tracks")
        except Exception as e:
            logger.warning("[album] history match failed: %s", e, exc_info=True)

    # Last.fm community numbers + tags
    # Lyrics on file for this album (Plex sidecars, src/services/lyrics.py) and
    # the artist's profile sentence: the one place the curator may quote a line.
    try:
        ll = await asyncio.to_thread(lyrics.album_lyrics_line, artist.get("artistName") or artist_name,
                                     alb.get("title") or album_title)
        if ll:
            lines.append(ll)
    except Exception as e:
        logger.warning("[album] lyrics line failed: %s", e, exc_info=True)

    if settings.lastfm_key:
        try:
            async with httpx.AsyncClient(verify=tls_context(), timeout=15) as c:
                lf = lastfm_budget.read(await lastfm_budget.get(c, {
                    "method": "album.getinfo",
                    "api_key": settings.lastfm_key,
                    "artist": artist.get("artistName"),
                    "album": alb.get("title"), "format": "json"})) or {}
            a = lf.get("album") if isinstance(lf.get("album"), dict) else {}
            bits = []
            if a.get("listeners"):
                bits.append(f"{int(a['listeners']):,} listeners")
            if a.get("playcount"):
                bits.append(f"{int(a['playcount']):,} plays")
            tags = lastfm_budget.names(a.get("tags"), "tag")[:6]
            if bits or tags:
                line = "Community (Last.fm): " + ", ".join(bits)
                if tags:
                    line += f"; tags: {', '.join(tags)}"
                lines.append(line)
        except Exception as e:
            log_topup_failure(logger, "[album] lastfm", album_title, e)

    # ListenBrainz: rank THIS album inside the artist's own catalogue by
    # global listens. Resolved independently of the judge's raw:music:*
    # doc (the dossier doesn't route through it); fetch_artist_popularity's
    # own 30 d cache keeps repeat dossiers to one network call per artist.
    mbid = artist.get("foreignArtistId")
    if not mbid:
        def _cached_artist():
            from src.cache.metadata_cache import MetadataCache
            with MetadataCache() as _c:
                return _c.get_cache(
                    f"mb:artist:{(artist.get('artistName') or '')[:60].lower()}")

        try:
            _hit = await asyncio.to_thread(_cached_artist)
            if _hit and isinstance(_hit.get("response"), dict):
                mbid = _hit["response"].get("mbid")
        except Exception as e:
            logger.warning("[album] mb:artist cache fallback failed: %s", e)
    if mbid:
        try:
            from src.services.listenbrainz import (fetch_artist_popularity,
                                                   norm_album_title)
            lb = await fetch_artist_popularity(mbid)
            if lb is None:
                pass  # transient — silent, like every other absent-data line
            elif not lb:
                # definitive: LB tracks nothing for this artist — distinct
                # from "merely obscure" (below the digest cap) on purpose
                lines.append("Community (ListenBrainz): artist has no "
                             "release groups tracked")
            else:
                want = norm_album_title(alb.get("title"))
                pool = lb.get("albums") or []
                idx = next((i for i, a in enumerate(pool)
                            if a.get("norm_name") == want), None)
                if idx is not None:
                    a = pool[idx]
                    lines.append(
                        f"Community (ListenBrainz): #{idx + 1} of "
                        f"{lb['n_release_groups']} releases by global listens "
                        f"— {a['listens']:,} listens, {a['listeners']:,} listeners")
                else:
                    lines.append(
                        f"Community (ListenBrainz): outside the top {len(pool)} "
                        f"of {lb['n_release_groups']} releases by global listens")
        except Exception as e:
            log_topup_failure(logger, "[album] listenbrainz rank", album_title, e)

    # MusicBrainz's own facts for this release group ("Lighten API load" dump)
    if mbid:
        try:
            from src.services.mb_offline import albums_of
            hit = await asyncio.to_thread(albums_of, mbid, alb.get("title") or album_title)
            line = await asyncio.to_thread(mb_album_line, hit[0]) if hit else ""
            if line:
                lines.append(line)
        except Exception as e:  # noqa: BLE001 - a missing line, not a failed dossier
            logger.debug("[album] MusicBrainz dump read failed: %s", e)

    # per-work Discogs styles from the offline snapshot
    def _styles_row():
        from src.services.discogs_offline import STYLES_DB_PATH
        if not STYLES_DB_PATH.exists():
            return None
        con = sqlite_connect(str(STYLES_DB_PATH))
        row = con.execute(
            "SELECT styles, year FROM master_styles WHERE artist_norm=? "
            "AND title = ? COLLATE NOCASE LIMIT 1",   # a % or _ in a title is no wildcard
            (_norm(artist.get("artistName")), alb.get("title"))).fetchone()
        con.close()
        return row

    try:
        import json as _json
        row = await asyncio.to_thread(_styles_row)
        if row and row[0]:
            styles = _json.loads(row[0])
            if styles:
                lines.append(f"Styles (Discogs): {', '.join(styles[:8])}")
    except Exception as e:
        logger.warning("[album] discogs styles failed: %s", e)

    # SoulSync (LAN neighbour): aggregated per-album metadata from its
    # enrichment workers — genres/style/tags/label fill in over time as the
    # workers progress; silently absent when unconfigured or unreachable.
    try:
        from src.services.soulsync_client import album_info
        ss = await album_info(artist.get("artistName"), alb.get("title"))
        if ss:
            bits = []
            # join only real lists — a raw JSON string ('["rock", ...]')
            # would otherwise render character-wise
            if isinstance(ss.get("genres"), list) and ss["genres"]:
                bits.append("genres: " + ", ".join(map(str, ss["genres"][:6])))
            if ss.get("style"):
                bits.append(f"style: {ss['style']}")
            if isinstance(ss.get("lastfm_tags"), list) and ss["lastfm_tags"]:
                bits.append("tags: " + ", ".join(map(str, ss["lastfm_tags"][:6])))
            if ss.get("label"):
                bits.append(f"label: {ss['label']}")
            if ss.get("record_type"):
                bits.append(str(ss["record_type"]))
            if bits:
                lines.append("SoulSync: " + "; ".join(bits))
    except Exception as e:
        log_topup_failure(logger, "[album] soulsync", album_title, e)

    return "\n".join(lines)


def detect_album_in_message(albums: list, message: str) -> Optional[dict]:
    """The longest album title of the active artist contained verbatim
    (normalized, word-bounded) in the user's message, or None. Mirrors the
    library-title scan; >=4 chars to dodge one-word collisions."""
    msg = f" {_norm(message)} "
    best = None
    for a in albums:
        n = _norm(a.get("title"))
        if len(n) >= 4 and f" {n} " in msg:
            if best is None or len(n) > len(_norm(best.get("title"))):
                best = a
    return best


def _plex_albums(artist_name: str) -> list:
    """The artist's album titles in the Plex music index, keyed as Lidarr's."""
    a = lyrics.plex_artist_lookup(name=artist_name)
    return [{"title": x.get("album")} for x in lyrics.plex_artist_albums(a["artist_key"])] if a else []


async def named_album_block(user_id: int, artist_name: str, message: str, *, owner: bool) -> str:
    """The dossier of the album of ``artist_name`` a chat message names, as the
    text that follows the artist's record. "" when it names none, neither
    Lidarr nor Plex has the artist, or a lookup fails: the reply does without
    it."""
    try:
        artist, albums = await _lidarr_artist_albums(artist_name)
        if not artist:   # build_album_dossier falls back the same way
            albums = await asyncio.to_thread(_plex_albums, artist_name)
        album = detect_album_in_message(albums, message)
        if not album:
            return ""
        dossier = await build_album_dossier(user_id, artist_name, album["title"], owner=owner)
    except Exception as e:
        log_topup_failure(logger, "[chat] album dossier", artist_name, e)
        return ""
    if not dossier:
        return ""
    logger.info("[chat] album dossier attached: %r (%s)", album["title"], artist_name)
    return f"\n{dossier}\n"
