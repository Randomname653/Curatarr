"""
Curatarr — SoulSync client (LAN neighbour; read-only but for the blocklist
and the users' wishes).

SoulSync (github.com/Nezreka/SoulSync) runs on the user's own server and
aggregates music metadata through 10 background enrichment workers
(MusicBrainz, Deezer, iTunes, Qobuz, AudioDB, Genius, Last.fm, Spotify, …).
Its /api/v1/library endpoints expose that per-artist and per-album: genres,
last.fm tags/bio/similar, mood/style/label and every external id.

Curatarr CONSUMES this as an extra metadata source: we never call
/api/v1/request (download trigger); acquisition stays SoulSync's
domain. Every reader degrades to None when SoulSync is
unconfigured or unreachable, so callers can treat it as a best-effort bonus.
Two writes, neither from a test process (writes_allowed):
- block_artist: an artist Curatarr deleted goes
  on SoulSync's blocklist, so its playlist sync, watchlist and backfill
  cannot fetch it again. It blocks downloads, never starts one.
- wishlist_tracks: the user's "Wish" puts the
  tracks they streamed on Spotify onto SoulSync's wishlist, which SoulSync's
  own Auto-Process Wishlist fetches. Still never /api/v1/request; the
  blocklist gate on SoulSync's side refuses a banned artist.

Field notes: ``genres`` arrives as a list of
JSON-ENCODED strings (['["Electronic"]']); per-album ``lastfm_tags`` arrives
as one BARE JSON-encoded string ('["rock", ...]') —
_norm_genres flattens both.
The instance is young; lastfm_* fields fill in as the workers progress.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Optional

import httpx

from src.services.i18n import num, spec, error_of
from src.config import settings
from src.services.enrichment_state import log_topup_failure
from src.services.http_client import tls_context
from src.services.name_script import name_key

logger = logging.getLogger(__name__)

_TIMEOUT = 10.0
# A catalogue page is the whole artist record times the page size. Warm,
# 200 come back in a few seconds; the first page of a cold SoulSync can take
# far longer, so with 10 s a daily read would stop at page 1 and the bulk
# run never see the catalogue.
_CATALOG_TIMEOUT = 60.0
# A ban makes SoulSync look the artist up at Spotify, iTunes, Deezer and
# MusicBrainz before it answers, so the ban holds on every source at once.
_BAN_TIMEOUT = 60.0


def _configured() -> bool:
    return bool(settings.SOULSYNC_URL and settings.SOULSYNC_API_KEY)


def _root() -> str:
    return (settings.SOULSYNC_URL or "").rstrip("/")


def _base() -> str:
    return _root() + "/api/v1"


def _headers() -> dict:
    return {"Authorization": f"Bearer {settings.SOULSYNC_API_KEY}"}


def _norm(s: str) -> str:
    return name_key(s, accents=False)


norm_name = _norm


def _unfragment(piece: str, names: bool) -> str:
    """One piece of a JSON array that was cut at its commas, without the
    brackets and quotes at its ends. A name keeps quotes that are its own
    ("Doc" Example): only a bracket and the quote next to it go."""
    s = piece.strip()
    if not names:
        return s.strip('[]"').strip()
    if s.startswith('["'):
        s = s[2:]
    elif s.startswith("["):
        s = s[1:]
    if s.endswith('"]'):
        s = s[:-2]
    elif s.endswith("]"):
        s = s[:-1]
    return s.strip()


def _norm_genres(raw, names: bool = False) -> list[str]:
    """Flatten SoulSync's genre/tag fields: a list whose elements may
    themselves be JSON-encoded arrays ('["Electronic"]'), plain strings, or —
    per-album lastfm_tags arrive this way — a BARE JSON-encoded array string
    ('["rock", "punk"]'). A bare string must not hit the for-loop directly:
    iterating it walks character-wise and yields ['[', '"', 'r', ...].

    Artist genres also arrive as a JSON array cut at its commas and merged
    with clean values ('["Genre A',
    'Genre B"]', '"Genre C/Genre D'); every piece loses the brackets and
    quotes at its ends. One string can also hold several genres ("Pop, Rock").
    ``names`` is for the similar-artists list, whose entries may be records
    ({"name": ..., "match": ...})."""
    if isinstance(raw, str):
        raw = [raw]
    out: list[str] = []
    for g in (raw or []):
        if names and isinstance(g, dict):
            g = g.get("name")
        if isinstance(g, str) and g.startswith("["):
            try:
                out.extend(x for x in json.loads(g) if isinstance(x, str))
                continue
            except (ValueError, TypeError):
                pass
        if isinstance(g, str):
            piece = _unfragment(g, names)
            if piece:
                out.append(piece)
    if not names:                    # "Folk, World, & Country" is one Discogs genre
        out = [p.strip().removeprefix("& ") for g in out for p in g.split(", ") if p.strip()]
    seen = set()
    return [g for g in out if not (g.lower() in seen or seen.add(g.lower()))]


# Every failure used to log at DEBUG and read as "no data", so a configured
# but broken SoulSync was invisible (and the follow veto quietly lapsed). Warn
# on the first failure after a success, then stay at DEBUG until it recovers.
_healthy = True


def _note_failure(msg: str, *args) -> None:
    global _healthy
    logger.log(logging.WARNING if _healthy else logging.DEBUG, msg, *args)
    _healthy = False


async def _get(path: str, params: dict = None, *, away=None) -> Optional[dict]:
    """GET one API path; the ``data`` payload, or None on any failure.
    A 404 is an answer ("not there"); anything else is logged as a failure
    and returns ``away`` (None unless the caller must tell the two apart)."""
    global _healthy
    if not _configured():
        return None
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=_TIMEOUT) as c:
            r = await c.get(_base() + path, headers=_headers(), params=params)
        if r.status_code == 404:
            logger.debug("[soulsync] %s -> HTTP 404", path)
            return None
        if r.status_code in (401, 403):
            from src.services import key_health
            await key_health.refused("soulsync", f"HTTP {r.status_code}")
        if r.status_code != 200:
            _note_failure("[soulsync] %s -> HTTP %d", path, r.status_code)
            return away
        body = r.json()
    except Exception as e:
        _note_failure("[soulsync] %s failed: %r", path, e)
        return away
    _healthy = True
    from src.services import key_health
    await key_health.accepted("soulsync")
    return body.get("data") if isinstance(body, dict) and "data" in body else body


async def list_artists_page(page: int = 1, limit: int = 100) -> Optional[dict]:
    """One page of the FULL artist catalogue, WITH pagination metadata
    (the plain _get strips the data wrapper and loses it). Returns
    {"artists": [raw dicts], "pagination": {page, total, total_pages,
    has_next}} or None. Used by the catalog-sync job to enumerate all
    artists page by page (the API paginates by *page*, not offset)."""
    if not _configured():
        return None
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=_CATALOG_TIMEOUT) as c:
            r = await c.get(_base() + "/library/artists", headers=_headers(),
                            params={"page": page, "limit": limit})
        if r.status_code != 200:
            return None
        body = r.json()
        data = body.get("data") or {}
        return {"artists": data.get("artists") or [],
                "pagination": body.get("pagination") or {}}
    except Exception as e:
        log_topup_failure(logger, "[soulsync] list_artists_page", page, e)
        return None


def _artist_view(hit: dict) -> dict:
    """SoulSync's raw artist record, normalised (artist_info's shape)."""
    tags = _norm_genres(hit.get("lastfm_tags"))
    similar = _norm_genres(hit.get("lastfm_similar"), names=True)
    ext = {k: hit.get(k) for k in
           ("musicbrainz_id", "deezer_id", "itunes_artist_id", "qobuz_id",
            "audiodb_id", "genius_url", "lastfm_url") if hit.get(k)}
    return {
        "id": hit.get("id"),
        "name": hit.get("name"),
        "genres": _norm_genres(hit.get("genres")),
        "lastfm_tags": tags,
        # Last.fm's bio, else Discogs' profile text (SoulSync carries both)
        "lastfm_bio": hit.get("lastfm_bio") or hit.get("discogs_bio") or None,
        "lastfm_listeners": hit.get("lastfm_listeners"),
        "similar_artists": similar,
        "mood": hit.get("mood") or None,
        "musicbrainz_id": hit.get("musicbrainz_id") or None,
        "external_ids": ext,
        "album_count": hit.get("album_count"),
        "is_watched": hit.get("is_watched"),
    }


# ── the whole catalogue, read once a day ───────────────────────────
# Enriching a whole Plex music library asked SoulSync one search
# per artist: thousands of calls for what a few dozen pages return. The
# catalogue is read page by page into the metadata cache, one entry per
# artist name; artist_info answers from there first. While the catalogue
# read is fresh, a name it does not hold is not in SoulSync - no call.
CATALOG_PAGE = 100
CATALOG_DAYS = 8                        # outlives a missed daily run
_CATALOG_MARK = "soulsync:catalog"


def _artist_key(name: str) -> str:
    return f"soulsync:artist:{_norm(name)}"


def _cached_artist(name: str):
    """(hit, catalog_fresh): the catalogue's entry for this name, and
    whether the catalogue read is recent enough to trust a miss. Blocking."""
    from src.cache.metadata_cache import MetadataCache
    with MetadataCache() as cache:
        hit = cache.get_cache(_artist_key(name))
        mark = cache.get_cache(_CATALOG_MARK)
    return ((hit or {}).get("response"), bool((mark or {}).get("response")))


def cached_deezer_ids(names, cache) -> dict:
    """{name: Deezer artist id} for the names the cached catalogue holds
    (load_catalog), in one batched read on an open MetadataCache. The Music
    page's pictures without Lidarr: an artist's enrichment profile hardly
    ever carries the id, the catalogue nearly always does. Blocking."""
    names = [n for n in dict.fromkeys(names) if n]
    ids = {}
    for key, entry in cache.get_cache_many(_artist_key(n) for n in names).items():
        ext = ((entry or {}).get("response") or {}).get("external_ids") or {}
        try:
            dz = int(ext.get("deezer_id") or 0)
        except (TypeError, ValueError):
            continue
        if dz > 0:
            ids[key] = dz
    return {n: ids[_artist_key(n)] for n in names if _artist_key(n) in ids}


def _store_catalog(views: list) -> int:
    """Write the catalogue's artists into the metadata cache, then the mark
    that says the read is complete. Blocking."""
    from datetime import datetime as _dt
    from src.cache.metadata_cache import MetadataCache
    n = 0
    with MetadataCache() as cache:
        for v in views:
            if v.get("name"):
                cache.set_cache(_artist_key(v["name"]), v, days=CATALOG_DAYS)
                n += 1
        cache.set_cache(_CATALOG_MARK, {"at": _dt.utcnow().isoformat(timespec="seconds"),
                                        "artists": n}, days=2)
    return n


async def load_catalog(task=None, max_pages: int = 200) -> Optional[int]:
    """Read SoulSync's whole artist catalogue into the cache. The number of
    artists stored, or None when SoulSync is not set up or a page failed
    (then the mark is not written, and artist_info keeps asking live)."""
    import asyncio
    if not _configured():
        return None
    views: list = []
    page = 1
    while page <= max_pages:
        body = await list_artists_page(page=page, limit=CATALOG_PAGE)
        if body is None:
            logger.warning("[soulsync] catalogue read stopped at page %d - kept live lookups", page)
            return None
        views += [_artist_view(a) for a in body["artists"] if isinstance(a, dict)]
        if task is not None:
            from src.services.task_monitor import task_monitor
            total = (body.get("pagination") or {}).get("total")
            task_monitor.update(task, processed=len(views), total=total or len(views),
                                message=spec("task.soulsync.reading", count=num(len(views))))
        if not (body.get("pagination") or {}).get("has_next") or not body["artists"]:
            break
        page += 1
    n = await asyncio.to_thread(_store_catalog, views)
    logger.info("[soulsync] catalogue read: %d artists in %d page(s)", n, page)
    return n


async def artist_info(name: str) -> Optional[dict]:
    """SoulSync's aggregated view of one artist (exact name match after
    normalisation), None, or TRANSIENT when SoulSync did not answer - an
    outage read as "not in SoulSync" cached the thinner profile for 30
    days. Normalised fields:
    {name, genres[], lastfm_tags[], lastfm_bio, lastfm_listeners,
     similar_artists[], mood, musicbrainz_id, external_ids{}, album_count}

    From the cached catalogue first (load_catalog); live only when the
    catalogue has not been read lately."""
    import asyncio
    if not name:
        return None
    if _configured():
        try:
            hit, fresh = await asyncio.to_thread(_cached_artist, name)
        except Exception as e:  # noqa: BLE001 - the cache is a shortcut; the live search still works
            logger.debug("[soulsync] catalogue cache unreadable: %s", e)
            hit, fresh = None, False
        if hit:
            return hit
        if fresh:
            return None                     # the catalogue was read: SoulSync has no such artist
    from src.services.enrichment_state import TRANSIENT
    data = await _get("/library/artists", {"search": name, "limit": 5}, away=TRANSIENT)
    if data is TRANSIENT:
        return TRANSIENT
    want = _norm(name)
    hit = next((a for a in (data or {}).get("artists") or []
                if _norm(a.get("name")) == want), None)
    if not hit:
        return None
    return _artist_view(hit)


async def album_info(artist_name: str, album_title: str) -> Optional[dict]:
    """SoulSync's aggregated view of one album of one artist, or None.
    Normalised: {title, genres[], lastfm_tags[], style, mood, label,
    record_type, year, track_count, musicbrainz_release_id}"""
    if not artist_name or not album_title:
        return None
    art = await artist_info(artist_name)
    if not art or not art.get("id"):
        return None
    data = await _get(f"/library/artists/{art['id']}/albums")
    want = _norm(album_title)
    hit = next((a for a in (data or {}).get("albums") or []
                if _norm(a.get("title")) == want), None)
    if not hit:
        return None
    year = None
    for k in ("year", "release_date", "created_at"):
        v = str(hit.get(k) or "")
        m = re.match(r"(\d{4})", v)
        if m and k != "created_at":
            year = m.group(1)
            break
    return {
        "id": hit.get("id"),
        "title": hit.get("title"),
        "genres": _norm_genres(hit.get("genres")),
        "lastfm_tags": _norm_genres(hit.get("lastfm_tags")),
        "style": hit.get("style") or None,
        "mood": hit.get("mood") or None,
        "label": hit.get("label") or None,
        "record_type": hit.get("record_type") or None,
        "year": year,
        "track_count": hit.get("track_count"),
        "musicbrainz_release_id": hit.get("musicbrainz_release_id") or None,
    }


async def watchlist_artists() -> Optional[list[str]]:
    """Names of the artists the user follows in SoulSync (its watchlist
    picks up their new releases), or None when SoulSync is not set up or did
    not answer; an empty list is a real answer."""
    if not _configured():
        return None
    data = await _get("/watchlist")
    if not isinstance(data, dict):
        return None
    return [a.get("artist_name") for a in data.get("artists") or [] if a.get("artist_name")]


LIKED_SONGS = "Liked Songs"


async def liked_song_artists(max_pages: int = 25) -> Optional[list[str]]:
    """Artists of the user's likes that SoulSync still has on its
    wishlist (liked, not in the library yet), one name per track, or None
    when SoulSync did not answer. Only "Liked Songs" counts, also from another
    service ("Liked Songs (Qobuz)"): the rest of the
    wishlist is SoulSync's own retry batches ("Wishlist (Auto - ...)", the
    first source is lost) and its discovery mixes, which are its picks."""
    if not _configured():
        return None
    names: list[str] = []
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=_TIMEOUT) as c:
            for page in range(1, max_pages + 1):
                r = await c.get(_base() + "/wishlist", headers=_headers(),
                                params={"page": page, "limit": 200})
                if r.status_code != 200:
                    return None
                body = r.json() or {}
                for t in (body.get("data") or {}).get("tracks") or []:
                    if (t.get("source_type") == "playlist"
                            and str((t.get("source_info") or {}).get("playlist_name")).startswith(LIKED_SONGS)
                            and t.get("artist_name")):
                        names.append(t["artist_name"])
                if not (body.get("pagination") or {}).get("has_next"):
                    break
    except Exception as e:
        log_topup_failure(logger, "[soulsync] wishlist read", LIKED_SONGS, e)
        return None
    return names


def writes_allowed() -> bool:
    """SoulSync is set up and this is the app, not a test: a battery run on
    a machine whose .env points at the real SoulSync must never ban anything
    there (a test injects its own client instead)."""
    from src.log_setup import is_test_process
    return _configured() and not is_test_process()


async def _banned_artist_id(c: httpx.AsyncClient, name: str) -> tuple[Optional[int], int]:
    """(the blocklist row id of this artist or None, SoulSync's HTTP status).
    Raises when SoulSync does not answer at all."""
    r = await c.get(_root() + "/api/blocklist", headers=_headers(),
                    params={"entity_type": "artist"})
    if r.status_code != 200:
        return None, r.status_code
    want = _norm(name)
    for e in (r.json() or {}).get("entries") or []:
        if _norm(e.get("name")) == want:
            return e.get("id"), 200
    return None, 200


async def block_artist(name: str, musicbrainz_id: Optional[str] = None, *,
                       client: Optional[httpx.AsyncClient] = None) -> dict:
    """Put an artist on SoulSync's blocklist and read it back.

    The blocklist sits where every automatic wishlist add passes (watchlist,
    discography backfill, repair jobs, playlist sync), and an artist entry
    matches by any source id OR the name, so a name alone holds at once.
    The route belongs to SoulSync's web UI, not its documented v1 API; the
    API key is accepted there (profile 1, the only one), and the read-back
    is what tells us it still works after a SoulSync update.

    Returns {"ok", "id", "error"}; "skipped": True when no write may happen
    (writes_allowed) and no client was injected. The error is a fixed
    sentence: it reaches the browser, an exception's text only the log
    (CodeQL py/stack-trace-exposure)."""
    if not name:
        return {"ok": False, "id": None, **error_of("err.soulsync.no_name")}
    if client is None and not writes_allowed():
        return {"ok": False, "id": None, **error_of("err.soulsync.writes_off"), "skipped": True}
    own = client is None
    c = client or httpx.AsyncClient(verify=tls_context(), timeout=_BAN_TIMEOUT)
    try:
        banned, status = await _banned_artist_id(c, name)
        if status != 200:
            return {"ok": False, "id": None, **error_of("err.svc.http", service="SoulSync", code=status)}
        if banned:
            return {"ok": True, "id": banned, "error": None}
        body = {"entity_type": "artist", "name": name}
        bodies = [body]
        if musicbrainz_id:
            # SoulSync keeps one entry per id: banned under another name, this
            # name is still free and goes in alone.
            bodies.insert(0, {**body, "source": "musicbrainz", "source_id": musicbrainz_id})
        for body in bodies:
            r = await c.post(_root() + "/api/blocklist", headers=_headers(), json=body)
            if r.status_code != 200 or not (r.json() or {}).get("success"):
                return {"ok": False, "id": None,
                        **error_of("err.soulsync.refused", code=r.status_code)}
            banned, _status = await _banned_artist_id(c, name)
            if banned:
                break
        if not banned:
            return {"ok": False, "id": None,
                    **error_of("err.soulsync.not_listed")}
        logger.info("[soulsync] %r is on the blocklist (entry %s)", name, banned)
        return {"ok": True, "id": banned, "error": None}
    except httpx.HTTPError as e:
        logger.info("[soulsync] ban of %r: no answer (%s)", name, e)
        return {"ok": False, "id": None, **error_of("err.svc.unreachable", service="SoulSync")}
    except Exception as e:  # noqa: BLE001
        logger.warning("[soulsync] ban of %r: unreadable answer (%s)", name, e)
        return {"ok": False, "id": None, **error_of("err.soulsync.unreadable")}
    finally:
        if own:
            await c.aclose()


def spotify_track_data(uri: str, name: str, artist: str, album: Optional[str] = None) -> Optional[dict]:
    """SoulSync's wishlist entry for one streamed Spotify track, or None
    without a track id. The id is the row's key; SoulSync searches by track,
    artist and album name, and its blocklist gate reads the artist."""
    track_id = (uri or "").rsplit(":", 1)[-1] if (uri or "").startswith("spotify:track:") else ""
    if not track_id or not name:
        return None
    data = {"id": track_id, "name": name, "artists": [{"name": artist}], "uri": uri,
            "provider": "spotify"}
    if album:
        data["album"] = {"name": album}
    return data


async def wishlist_tracks(tracks: list, *, client: Optional[httpx.AsyncClient] = None) -> dict:
    """Put tracks on SoulSync's wishlist (POST /api/v1/wishlist, one per
    track; read from SoulSync's source).

    201 is a new row, 200 one SoulSync already had (refreshed), 409 one its
    gate refused - the blocklist, the ignore list or a duplicate - and 400
    one it rejected. The first track SoulSync does not answer, or answers
    403 (a read-only API key), ends the batch. Returns counts and a fixed
    error sentence (the browser sees it, never an exception's text)."""
    out = {"ok": False, "sent": 0, "added": 0, "already": 0, "refused": 0, "rejected": 0,
           "error": None}
    tracks = [t for t in tracks if t]
    if not tracks:
        out.update(error_of("err.soulsync.no_tracks"))
        return out
    if client is None and not writes_allowed():
        out.update(error_of("err.soulsync.writes_off"), skipped=True)
        return out
    own = client is None
    c = client or httpx.AsyncClient(verify=tls_context(), timeout=_TIMEOUT)
    try:
        for t in tracks:
            body = {"track_data": t, "source_type": "curatarr",
                    "failure_reason": "Wished in Curatarr (Spotify backlog)"}
            for attempt in range(2):         # a 429 waits once, then the batch ends
                r = await c.post(_base() + "/wishlist", headers=_headers(), json=body)
                if r.status_code != 429 or attempt:
                    break
                try:
                    wait = min(30.0, max(1.0, float(r.headers.get("Retry-After") or 5)))
                except ValueError:
                    wait = 5.0
                await asyncio.sleep(wait)
            if r.status_code == 429 or r.status_code >= 500:
                # SoulSync is busy or broken: not a rejected track (it was
                # counted as one and never sent again)
                out.update(error_of("err.soulsync.busy", code=r.status_code))
                break
            if r.status_code in (401, 403):
                out.update(error_of("err.soulsync.key_refused", code=r.status_code))
                break
            out["sent"] += 1
            if r.status_code == 201:
                out["added"] += 1
            elif r.status_code == 200:
                out["already"] += 1
            elif r.status_code == 409:
                out["refused"] += 1
            else:
                out["rejected"] += 1
                logger.info("[soulsync] wishlist: %r rejected (HTTP %s)", t.get("name"), r.status_code)
    except httpx.HTTPError as e:
        logger.info("[soulsync] wishlist: no answer (%s)", e)
        out.update(error_of("err.svc.unreachable", service="SoulSync"))
    finally:
        if own:
            await c.aclose()
    out["ok"] = out["sent"] > 0 and out["error"] is None
    logger.info("[soulsync] wishlist: %d sent - %d new, %d already there, %d refused, %d rejected",
                out["sent"], out["added"], out["already"], out["refused"], out["rejected"])
    return out
