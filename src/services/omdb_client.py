"""OMDb: the per-day call budget and the title lookup.

``fetch_omdb_data`` answers ``{}`` for a definitive "no record", ``None`` for
anything transient (no key, a refused key, the day's budget spent, an
outage) — callers stamp only the former.
"""
import asyncio
import logging
import re
import time
from datetime import datetime
from typing import Optional

import httpx

from src.config import settings
from src.database.runner import run_read, run_write
from src.services import key_health
from src.services.enrichment_state import log_topup_failure
from src.services.http_client import UA, tls_context

logger = logging.getLogger(__name__)

# OMDb is a PRIMARY source for movie/show on a supporter key (100k/day), so
# ten lookups may run at once. Created on first use, inside a running loop.
_SEM_OMDB: "asyncio.Semaphore | None" = None


def _omdb_semaphore() -> asyncio.Semaphore:
    global _SEM_OMDB
    if _SEM_OMDB is None:
        _SEM_OMDB = asyncio.Semaphore(10)
    return _SEM_OMDB


# OMDb's free tier is 1,000 calls per UTC day. Nothing counted them: a
# backfill could spend the day in an hour, and every lookup after that got
# "Request limit reached!" until midnight — a transient that was at least
# not stamped, but the semaphore, the HTTP round trip and the log line were
# paid for each. The day's calls live in app_state (omdb_calls:<date>); at
# the budget the request is skipped (None = transient, nothing stamped), and
# OMDb's own limit answer marks the day spent so the rest waits at once.
def _omdb_day() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d")


_omdb_count_warned_at = None    # monotonic() is seconds since boot: 0.0 hid the first warning on a fresh host
_omdb_refused: tuple = ("", 0.0)  # (key, monotonic until): a refused key rests ten minutes, not one call per title
_OMDB_REFUSED_REST_S = 600.0


def omdb_calls_today() -> int:
    """Calls spent today. A missing key/table (fresh DB) is zero; any other
    read failure counts the day as spent - reading it as 0 let a locked or
    broken app_state hand out calls past OMDB_DAILY_LIMIT."""
    from sqlalchemy.exc import OperationalError
    from src.services.app_state import get_state
    try:
        return int(get_state(f"omdb_calls:{_omdb_day()}") or 0)
    except OperationalError as e:
        if "no such table" in str(e).lower():
            return 0   # no app_state yet (fresh DB): count from zero
        return _omdb_count_unreadable(e)
    except Exception as e:
        return _omdb_count_unreadable(e)


def _omdb_count_unreadable(err: BaseException) -> int:
    """The day's count could not be read: report the budget as spent."""
    global _omdb_count_warned_at
    now = time.monotonic()
    if _omdb_count_warned_at is None or now - _omdb_count_warned_at > 60:   # checked per title: once a minute
        _omdb_count_warned_at = now
        logger.warning("[omdb] calls-used-today unreadable - treating today's budget "
                       "as spent: %s", err)
    return int(getattr(settings, "OMDB_DAILY_LIMIT", 1000) or 0)


def omdb_quota_left() -> int:
    """Calls left today; a huge number when no budget is configured."""
    limit = int(getattr(settings, "OMDB_DAILY_LIMIT", 1000) or 0)
    if limit <= 0:
        return 10 ** 9
    return limit - omdb_calls_today()


def _omdb_note_call(spent: bool = False) -> None:
    from src.services.app_state import get_state, set_state
    key = f"omdb_calls:{_omdb_day()}"
    try:
        n = int(get_state(key) or 0) + 1
        if spent:
            n = max(n, int(getattr(settings, "OMDB_DAILY_LIMIT", 1000) or 0))
        set_state(key, str(n))
    except Exception as e:  # noqa: BLE001 - reported; the call itself already happened
        # An unrecorded call is budget the next check does not see.
        logger.warning("[omdb] budget note failed: %s", e)


async def fetch_omdb_data(imdb_id: str) -> Optional[dict]:
    """
    Fetch additional metadata from OMDB (free, 1000 req/day).
    Returns plot, awards, Rotten Tomatoes score, Metacritic.
    Requires OMDB_API_KEY in .env — silently returns None if unavailable,
    and None (transient, never stamped) once the day's budget is spent.
    """
    global _omdb_refused
    omdb_key = settings.omdb_key
    if not omdb_key or not imdb_id:
        return None
    if _omdb_refused[0] == omdb_key and time.monotonic() < _omdb_refused[1]:
        return None    # the key was refused a moment ago; a new key is tried at once
    if await run_read(omdb_quota_left) <= 0:
        logger.debug("[omdb] daily budget spent — %s waits for tomorrow", imdb_id)
        return None
    try:
        async with _omdb_semaphore(), httpx.AsyncClient(verify=tls_context(), timeout=8) as client:   # caps the concurrency
            r = await client.get("https://www.omdbapi.com/", headers=UA, params={
                "apikey": omdb_key,
                "i": imdb_id,
                "plot": "full",
            })
        await run_write(_omdb_note_call)
        # OMDb sends "Request limit reached!" and "Invalid API key!" with a
        # 401 and the usual JSON body: reading the status first made the
        # limit branch below dead code, so a spent day kept calling, and a
        # bad key was a silent blip for ever.
        try:
            d = r.json()
        except ValueError:
            return None            # not JSON (an outage page): transient
        if not isinstance(d, dict) or (r.status_code != 200 and d.get("Response") != "False"):
            return None
        if d.get("Response") == "False":
            # OMDb answers "False" for two OPPOSITE reasons, and they must not
            # share a value. "Movie not found!" is a definitive statement about
            # the id — treating it as transient meant the title stayed pending
            # for ever, was re-queried on every walk, and the backfill button
            # could never finish its own job. "Request limit reached!" is a
            # statement about TODAY, and stamping it would freeze a quota
            # hiccup into a permanent "nothing there".
            err = (d.get("Error") or "").lower()
            if "not found" in err or "incorrect imdb" in err:
                await key_health.accepted("omdb")
                return {}          # definitive — this id has no OMDb record
            if "limit" in err:
                await run_write(_omdb_note_call, spent=True)   # the rest of today waits at once
                logger.info("[omdb] OMDb reports the daily limit — lookups resume tomorrow")
            elif "api key" in err:  # "Invalid API key!", "No API key provided."
                _omdb_refused = (omdb_key, time.monotonic() + _OMDB_REFUSED_REST_S)
                await key_health.refused("omdb", d.get("Error") or "")
            return None            # transient — quota, bad key, anything else

        await key_health.accepted("omdb")
        # Extract Rotten Tomatoes and Metacritic scores
        ratings = {}
        for rating in d.get("Ratings", []):
            src = rating.get("Source", "")
            val = rating.get("Value", "")
            if "Rotten Tomatoes" in src:
                ratings["rt"] = val
            elif "Metacritic" in src:
                ratings["metacritic"] = val.replace("/100", "")

        # OMDb's CORE fields too, so OMDb can serve as a
        # PRIMARY source for movie/show (not just a plot/ratings supplement) —
        # this offloads TMDB, which 429-aborts under the parallel lanes. When
        # OMDb is used as a supplement, _merge_raw_metadata only reads the
        # plot/genre/awards/ratings keys, so these extra fields are inert there.
        def _omdb_int(v):
            try:
                return int(str(v).replace(",", "").split()[0])
            except (ValueError, IndexError, AttributeError):
                return None
        def _omdb_float(v):
            try:
                return float(v)
            except (ValueError, TypeError):
                return None
        _na = lambda s: "" if s in ("N/A", None) else s
        _yr = re.search(r"\d{4}", str(d.get("Year") or ""))
        actors_str = _na(d.get("Actors", "")) or ""
        genre_str  = _na(d.get("Genre", "")) or ""

        return {
            "source": "omdb",
            # ── core fields (OMDb-as-primary) ──
            "title": _na(d.get("Title")) or None,
            "year": int(_yr.group()) if _yr else None,
            "media_type": "movie" if d.get("Type") == "movie" else "tv",
            "genres": [g.strip() for g in genre_str.split(",") if g.strip()],
            "overview": _na(d.get("Plot", "")),
            "director": _na(d.get("Director", "")),
            "cast": [a.strip() for a in actors_str.split(",") if a.strip()],
            "runtime_min": _omdb_int(d.get("Runtime")),
            "rating": _omdb_float(d.get("imdbRating")),
            "vote_count": _omdb_int(d.get("imdbVotes")),
            "imdb_id": d.get("imdbID"),
            # ── supplement fields (OMDb-as-supplement to TMDB) ──
            "plot_full": _na(d.get("Plot", "")),
            "awards": d.get("Awards", ""),
            "ratings": ratings,
            "metacritic": d.get("Metascore"),
            "box_office": d.get("BoxOffice"),
            "writer": d.get("Writer", ""),
            "country": d.get("Country", ""),
            "language": d.get("Language", ""),
            # MPAA/TV content rating — evidence for the household pillar
            # (the kids-content hard-skip finally gets a source).
            "content_rating": _na(d.get("Rated")) or None,
        }
    except Exception as e:
        log_topup_failure(logger, "[omdb]", imdb_id, e)
        return None
