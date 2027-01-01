"""
Curatarr - Recommendation art

Poster, synopsis and artist picture for a recommendation or deletion card:
TMDB for films, shows and anime (by id, by tvdb id through /find, or by title
and year), Deezer for music artists (by MusicBrainz id, or by name). Answers
are kept for 14 days, in memory and in the enrichment cache so a restart
starts with them. Only the links are kept; the pictures themselves pass
through the image proxy (Deezer's are never written to disk). An outage or
a throttled call is not kept, so the next view asks again.
"""

import asyncio
import hashlib
import logging
import re
import time
from datetime import datetime
from typing import Optional

import httpx

from src.config import settings
from src.services.bg_tasks import track_task
from src.services.enrichment_state import log_topup_failure
from src.services.http_client import UA, tls_context

logger = logging.getLogger(__name__)

# ── TMDB / DEEZER POSTER CACHE ────────────────────────────────────────────────
# Poster paths and synopses are stable for months; cache them for 14 days so
# repeated card refreshes don't re-hit TMDB or Deezer. One entry per title and language
# seen, a few hundred bytes each. Each new answer (a link and a plot, never
# a picture) is also written to the enrichment cache under ``art:`` (TMDB
# allows six months), and load_persisted() brings the live ones back at
# startup: after a restart every poster otherwise queued behind the
# enrichment's TMDB calls again.
_TMDB_CACHE: dict[str, tuple] = {}  # {cache key: (poster_url, synopsis, monotonic time)}
_TMDB_CACHE_TTL = 14 * 86_400       # 14 days
_TMDB_CACHE_MAX = 5000
_ART_PREFIX = "art:"


def _persist(cache_key: str, poster, synopsis) -> None:
    from src.cache.metadata_cache import MetadataCache
    mc = MetadataCache()
    try:
        mc.set_cache(_ART_PREFIX + cache_key, {"poster": poster, "synopsis": synopsis},
                     days=_TMDB_CACHE_TTL // 86_400)
    finally:
        mc.close()


async def _keep(cache_key: str, poster, synopsis) -> None:
    """Remember an answer in memory and on disk. A failed disk write only
    costs the next restart a lookup."""
    _TMDB_CACHE[cache_key] = (poster, synopsis, time.monotonic())
    if len(_TMDB_CACHE) > _TMDB_CACHE_MAX:   # the disk copy keeps the rest
        _TMDB_CACHE.pop(next(iter(_TMDB_CACHE)), None)
    try:
        await asyncio.to_thread(_persist, cache_key, poster, synopsis)
    except Exception as e:  # noqa: BLE001 - the memory copy serves until the restart
        logger.debug("[recs] poster not kept on disk: %s", e)


def load_persisted() -> int:
    """Fill the memory cache from the enrichment cache, each entry with its
    real age. Blocking; at startup. Returns how many came back."""
    from src.cache.metadata_cache import MetadataCache
    mc = MetadataCache()
    try:
        keys = mc.live_key_set(_ART_PREFIX)
        rows = mc.get_cache_many(keys)
    finally:
        mc.close()
    now_mono, now = time.monotonic(), datetime.utcnow()
    n = 0
    for k, row in rows.items():
        resp = row.get("response") or {}
        try:
            age = (now - datetime.fromisoformat(str(row.get("created_at")))).total_seconds()
        except (TypeError, ValueError):
            continue
        key = k[len(_ART_PREFIX):]
        if age < 0 or age >= _TMDB_CACHE_TTL or key in _TMDB_CACHE:
            continue
        _TMDB_CACHE[key] = (resp.get("poster"), resp.get("synopsis"), now_mono - age)
        n += 1
    return n


# ── POSTER / SYNOPSIS FETCHING ───────────────────────────────────────────────

_YEAR_SUFFIX = re.compile(r"^(.*\S)\s*\((\d{4})\)\s*$")


def poster_query(title: str, category: str) -> tuple:
    """(search title, year) for a recommendation's title as the curator
    wrote it. A discovery pick comes as "Film B (2020)" and an arr title
    as "Show C (2021)": searched with the year in it, TMDB found nothing and
    the card showed a "?". The year becomes the hint instead. A
    music pick names "Artist - Track"; the picture is the artist's."""
    t = (title or "").strip()
    year = None
    m = _YEAR_SUFFIX.match(t)
    if m:
        t, year = m.group(1), int(m.group(2))
    if category == "music" and " - " in t:
        t = t.split(" - ", 1)[0].strip()
    return t, year


async def fetch_rec_art(title: str, category: str, year=None) -> tuple:
    """(poster_url, synopsis) for one recommendation title."""
    t, y = poster_query(title, category)
    return await fetch_tmdb(t, category, year=year or y)


async def _plot_by_name(title: str, category: str, year, english: str, lang: str) -> Optional[str]:
    """The plot in ``lang`` for a card without an id: of the entry under that
    name whose English plot is the card's own, None without one. The first hit
    alone was another work of the name in some cases."""
    if not settings.tmdb_key:
        return None
    from src.services.media_enricher import TMDBTransientError, _tmdb_get
    key = f"plot:{hashlib.sha256(english.encode()).hexdigest()[:16]}:{category}:{lang}"
    hit = _TMDB_CACHE.get(key)
    if hit and (time.monotonic() - hit[2]) < _TMDB_CACHE_TTL:
        return hit[1]
    kind = "movie" if category == "movie" else "tv"
    params = {"query": title, "page": 1}
    if year:
        params["year" if kind == "movie" else "first_air_date_year"] = year
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=8) as client:
            found = ((await _tmdb_get(client, f"/search/{kind}", params)) or {}).get("results") or []
            same = next((r for r in found if (r.get("overview") or "").strip() == english.strip()), None)
            entry = await _tmdb_get(client, f"/{kind}/{same['id']}", {"language": lang}) if same else {}
    except TMDBTransientError:
        return None                    # asked again next time
    except Exception as e:  # noqa: BLE001 - the English plot stays
        log_topup_failure(logger, "[recs] plot by name", title, e)
        return None
    plot = ((entry or {}).get("overview") or "").strip() or None
    await _keep(key, None, plot)
    return plot


async def localise_synopses(cards: list, lang: str, *, wait: float = 2.5) -> None:
    """Put the plots of ``cards`` (title, category, synopsis, poster_url; the
    ids and year where known) in ``lang``. A card keeps its English plot where
    TMDB has none in that language or needs longer than ``wait`` seconds: the
    lookup goes on and the next view has it. No poster means the English
    lookup found or trusted no entry, so none is asked for."""
    if lang == "en":
        return

    async def one(c: dict) -> None:
        title, year = poster_query(c.get("title") or "", c["category"])
        year = c.get("year") or year
        if c.get("tmdb_id") or c.get("tvdb_id"):
            _, plot = await fetch_tmdb(title, c["category"], tmdb_id=c.get("tmdb_id"),
                                       year=year, tvdb_id=c.get("tvdb_id"), lang=lang)
        else:
            plot = await _plot_by_name(title, c["category"], year, c["synopsis"], lang)
        if plot:
            c["synopsis"] = plot

    tasks = [track_task(one(c), name="synopsis") for c in cards
             if c.get("category") in ("movie", "show", "anime") and c.get("synopsis") and c.get("poster_url")]
    if tasks:
        await asyncio.wait(tasks, timeout=wait)


async def textless_poster(title: str, category: str) -> Optional[str]:
    """A poster without words for a film or series (the shelf posters):
    TMDB's language-less posters first, then fanart.tv's ("00"); None when
    neither has one. Found by title, as the shelves know only titles."""
    if category not in ("movie", "show", "anime") or not settings.tmdb_key:
        return None
    cache_key = f"textless:{title}:{category}"
    hit = _TMDB_CACHE.get(cache_key)
    if hit and (time.monotonic() - hit[2]) < _TMDB_CACHE_TTL:
        return hit[0]
    media_type = "movie" if category == "movie" else "tv"
    t, year = poster_query(title, category)
    from src.services import fanart_tv
    from src.services.media_enricher import TMDBTransientError, _tmdb_get
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=8) as client:
            params = {"query": t, "page": 1}
            if year:
                params["year" if media_type == "movie" else "first_air_date_year"] = year
            res = ((await _tmdb_get(client, f"/search/{media_type}", params)) or {}).get("results") or []
            tid = res[0].get("id") if res else None
            if not tid:
                return None
            imgs = await _tmdb_get(client, f"/{media_type}/{tid}/images",
                                   {"include_image_language": "null"})
            plain = [p for p in (imgs or {}).get("posters") or []
                     if not p.get("iso_639_1") and p.get("file_path")]
            plain.sort(key=lambda p: (-(p.get("vote_average") or 0), -(p.get("vote_count") or 0)))
            url = f"https://image.tmdb.org/t/p/w500{plain[0]['file_path']}" if plain else None
            if url is None and media_type == "movie":
                url = (await fanart_tv.title("movies", tid)).get("poster")
            elif url is None:
                ext = await _tmdb_get(client, f"/tv/{tid}/external_ids")
                url = (await fanart_tv.title("tv", (ext or {}).get("tvdb_id"))).get("poster")
    except TMDBTransientError:
        return None                    # asked again next time
    except Exception as e:
        log_topup_failure(logger, "[recs] textless poster", title, e)
        return None
    await _keep(cache_key, url, None)
    return url


async def _fetch_poster(title: str, category: str) -> Optional[str]:
    """Fetch poster URL from TMDB (w500). Returns URL or None."""
    poster, _ = await fetch_rec_art(title, category)
    return poster


async def fetch_tmdb(
    title: str,
    category: str,
    tmdb_id: int | None = None,
    year: int | None = None,
    tvdb_id: int | None = None,
    mbid: str | None = None,
    lang: str = "en",
) -> tuple:
    """
    Return (poster_url, synopsis).
    Uses Deezer for music, TMDB for everything else.
    Results are cached in-memory for 14 days — poster paths are stable.

    When ``tmdb_id`` is supplied (Radarr items always carry it), TMDB is
    queried by ID — deterministic, no title-match ambiguity. ``results[0]``
    of a bare title search is the WRONG entry for franchise titles: a search
    for "Film B" returns both the original and its more-popular sequel,
    popularity-sorted, so the original would get the sequel's synopsis and
    poster. ``year`` disambiguates the title-search fallback for items
    without an ID (e.g. Sonarr).

    The other two ARR sources are resolved by ID as well —
      - ``mbid`` (Lidarr ``foreignArtistId``) → deterministic Deezer
        artist via the MusicBrainz url-relationship bridge.
      - ``tvdb_id`` (Sonarr always provides one even when tmdbId is null)
        → resolved through TMDB's ``/find`` endpoint before the fuzzy
        title search is tried.

    ``lang``: the plot's language, each kept under its own key; None where
    TMDB has no plot in it.
    """
    if not title:
        return None, None

    # ID-keyed cache entry when we have any stable ID — prevents two
    # franchise / same-name entries from colliding on a shared title key.
    if tmdb_id:
        cache_key = f"id:{tmdb_id}:{category}"
    elif mbid:
        cache_key = f"mbid:{mbid}:{category}"
    elif tvdb_id:
        cache_key = f"tvdb:{tvdb_id}:{category}"
    else:
        cache_key = f"{title}:{category}"
    if lang != "en" and category != "music":
        cache_key += f":{lang}"
    said = {} if lang == "en" else {"language": lang}
    hit = _TMDB_CACHE.get(cache_key)
    if hit and (time.monotonic() - hit[2]) < _TMDB_CACHE_TTL:
        return hit[0], hit[1]

    if category == "music":
        try:
            poster = await _fetch_deezer_artist(title, mbid=mbid)
        except _DeezerAway:
            return None, None      # no answer: not kept, the next view asks again
        await _keep(cache_key, poster, None)
        return poster, None

    tmdb_key = settings.tmdb_key
    if not tmdb_key:
        return None, None
    media_type = "movie" if category == "movie" else "tv"

    # The arr's tmdbId is a SECONDARY cross-reference and Sonarr's comes
    # from TheTVDB, where it is sometimes mistyped — an id one digit short
    # points at the poster and plot of an unrelated show.
    # TMDB's own tvdb index is the primary record; consult it first.
    if tvdb_id and media_type == "tv":
        try:
            from src.services.media_enricher import authoritative_tv_tmdb_id
            tmdb_id = await authoritative_tv_tmdb_id(tvdb_id, tmdb_id)
        except Exception as e:
            log_topup_failure(logger, "[recs] tvdb id authority", title, e)

    def _from_entry(data: dict) -> tuple:
        """Pull (poster, synopsis) out of a full TMDB movie/tv object."""
        # w500: the cards are large, a smaller source upscales to mush. One
        # size for every card; the only place in src/ that turns a TMDB image
        # path into a URL.
        poster = (
            f"https://image.tmdb.org/t/p/w500{data['poster_path']}"
            if data.get("poster_path") else None
        )
        synopsis = (data.get("overview") or "").strip() or None
        return poster, synopsis

    def _wrong_work(data: dict) -> bool:
        """The entry we fetched by ID cannot be this title.

        An arr id can point at another work (a documentary wearing an
        unrelated drama's plot on its deletion card), so ``year`` checks the
        by-ID answer as well as narrowing the title search — the same delta
        check the enricher makes. Returning nothing here is the right answer:
        enrich_proposal then falls back to the ARR overview, which is
        correct for this exact entry by construction.
        """
        if not year:
            return False
        d = data.get("release_date") or data.get("first_air_date") or ""
        try:
            got = int(str(d)[:4])
        except (TypeError, ValueError):
            return False
        if not got or abs(got - int(year)) <= 5:
            return False
        logger.warning("[recs] TMDB id %s is %r (%s) but the arr says %r (%s) "
                       "— refusing the mismatched entry",
                       tmdb_id, data.get("name") or data.get("title"), got,
                       title, year)
        return True

    # Through the enricher's _tmdb_get: its 16-call cap, 429/5xx read as
    # transient, a refused key told to the bell.
    from src.services.media_enricher import TMDBTransientError, _tmdb_get
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=8) as client:
            if tmdb_id:
                # Deterministic path — query the exact entry by ID.
                _entry = await _tmdb_get(client, f"/{media_type}/{tmdb_id}", said)
                if not _entry:
                    return None, None
                if _wrong_work(_entry):
                    return None, None
                poster, synopsis = _from_entry(_entry)
                await _keep(cache_key, poster, synopsis)
                return poster, synopsis

            # No tmdb_id but a tvdb_id (Sonarr). Resolve it via
            # TMDB's /find before falling back to the fuzzy title search.
            # /find returns the TMDB entry directly — still deterministic.
            if tvdb_id and media_type == "tv":
                found = await _tmdb_get(client, f"/find/{tvdb_id}", {"external_source": "tvdb_id", **said})
                if found:
                    tv_results = found.get("tv_results", [])
                    if tv_results:
                        poster, synopsis = _from_entry(tv_results[0])
                        await _keep(cache_key, poster, synopsis)
                        return poster, synopsis
                # /find whiffed — fall through to the title search.

            # Fallback path — title search. Year-aware when available so
            # franchise entries don't collapse onto results[0].
            params = {"query": title, "page": 1, **said}
            if year:
                params["year" if media_type == "movie" else "first_air_date_year"] = year
            hits = await _tmdb_get(client, f"/search/{media_type}", params)
        results = (hits or {}).get("results", [])
        if not results:
            return None, None
        poster, synopsis = _from_entry(results[0])
        await _keep(cache_key, poster, synopsis)
        return poster, synopsis
    except TMDBTransientError:
        return None, None              # throttled, down or key refused: not kept, asked again
    except Exception as e:
        log_topup_failure(logger, "[recs] tmdb poster", title, e)
        return None, None


# Deezer's stand-ins for an artist without a photo: the "default_artist"
# silhouette, and a picture path named by the MD5 of an empty string - a
# blank grey square on a wrap-up chapter.
_DEEZER_BLANK = ("default_artist", "/images/artist//", "d41d8cd98f00b204e9800998ecf8427e")


def _deezer_pic(pic: Optional[str]) -> Optional[str]:
    return pic if pic and not any(b in pic for b in _DEEZER_BLANK) else None


class _DeezerAway(Exception):
    """Deezer gave no answer: an outage, or an ``error`` in a 200 (its quota
    of 50 calls in 5 s answers that way). It is not kept as "no picture":
    that would hide the artist's picture for the whole cache life."""


def _deezer_body(r) -> dict:
    if r.status_code != 200:
        raise _DeezerAway(f"HTTP {r.status_code}")
    d = r.json()
    if not isinstance(d, dict):
        raise _DeezerAway("unexpected answer")
    err = d.get("error")
    if err:
        # code 800 "no data" is Deezer's own not-found; everything else is no answer
        if isinstance(err, dict) and err.get("code") == 800:
            return {}
        raise _DeezerAway(str(err)[:120])
    return d


async def _fetch_deezer_artist(artist_name: str, mbid: str | None = None) -> Optional[str]:
    """Fetch artist image from Deezer (free, no key). Returns picture_medium URL or None.

    When ``mbid`` is supplied (Lidarr items carry the MusicBrainz
    artist MBID as ``foreignArtistId``), resolve the EXACT Deezer artist
    via MusicBrainz url-relationships and hit ``/artist/{id}`` directly —
    deterministic, no popularity-sorted ``/search/artist`` guess. This is
    the music-domain equivalent of the TMDB-by-ID lookup. Falls back
    to the name search when there's no MBID or no linked Deezer profile.
    """
    # Deterministic path: MBID → Deezer ID → exact artist.
    if mbid:
        try:
            from src.services.music_metadata import fetch_deezer_id_via_mbid
            deezer_id = await fetch_deezer_id_via_mbid(mbid)
            if deezer_id:
                async with httpx.AsyncClient(verify=tls_context(), timeout=8) as client:
                    r = await client.get(f"https://api.deezer.com/artist/{deezer_id}", headers=UA)
                d = _deezer_body(r)
                pic = _deezer_pic(d.get("picture_medium") or d.get("picture"))
                if pic:
                    return pic
            # No Deezer link / lookup whiffed — fall through to name search.
        except _DeezerAway as e:
            log_topup_failure(logger, "[recs] deezer mbid", artist_name, e)
        except Exception as e:
            log_topup_failure(logger, "[recs] deezer mbid", artist_name, e)

    # Fallback path: name search (popularity-sorted — best-effort).
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=8) as client:
            r = await client.get(
                "https://api.deezer.com/search/artist", headers=UA,
                params={"q": artist_name, "limit": 1},
            )
        data = _deezer_body(r).get("data", [])
        if not data:
            return None
        # Deezer returns a generic silhouette or a blank for unknown artists — skip it
        pic = _deezer_pic(data[0].get("picture_medium") or data[0].get("picture"))
        if pic:
            return pic
    except _DeezerAway:
        raise
    except Exception as e:
        log_topup_failure(logger, "[recs] deezer search", artist_name, e)
        raise _DeezerAway(type(e).__name__) from e
    return None
