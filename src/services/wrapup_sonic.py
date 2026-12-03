"""Curatarr — what the member's music sounded like, measured.

The media server analyses every track it holds: how loud it is (integrated
loudness, LUFS), how far its quiet and loud passages lie apart (loudness
range, LU) and the year of its album. Plex carries all three on an analysed track; "sonic neighbours" answered with
nothing and are not used.

From those the Wrap-Up says two things about a period's music:

* its sound by the time of day - louder or quieter, compressed or dynamic -
  with the loudest and the most dynamic of the most played songs;
* its year: the play-time-weighted median album year, to stand next to the
  viewing age of what was watched.

Where the values come from: one song's are asked once and kept (the
enrichment cache, ``sound:<id>``). A year of listening is spread over tens of
thousands of tracks, so they are collected in the
night by the custodian's warm-up, most played first (``collect``) - never
when a page opens. What is said always carries the share of the music time
it was measured on, and under a third nothing is said.

Kept in the facts' ``extras`` (outside the hash): the coverage grows night
by night, and a story is not "out of date" for it.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)

PREFIX = "sound:"
KEEP_DAYS = 3650            # a track's loudness does not change
MISS_DAYS = 14              # an id the server no longer has, a track not analysed yet
NIGHT_BUDGET = 25000        # songs asked per nightly pass: fifty a request, ~0.1 s each on a live server
BATCH = 50
COVERAGE_MIN = 1 / 3        # of the music time, else the sound says too little
MIN_HOURS = 2.0
DAYPART_MIN_H = 1.0
POOL = 50                   # the most played measured songs the loudest / widest are picked from
GAP_MIN = 1.5               # dB between the loudest and the quietest part of the day worth a card
AGE_GAP_MIN = 5             # years between the music's and the video's


def _f(x) -> Optional[float]:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _cached(keys: list) -> dict:
    """{id: stored sound} for the ids the cache knows (a miss is {})."""
    from src.cache.metadata_cache import MetadataCache
    with MetadataCache() as cache:
        got = cache.get_cache_many([PREFIX + k for k in keys])
    return {k[len(PREFIX):]: ((e or {}).get("response") or {}) for k, e in got.items()}


def _store(found: dict, asked: list) -> None:
    from src.cache.metadata_cache import MetadataCache
    with MetadataCache() as cache:
        for k in asked:
            s = found.get(k) or {}
            cache.set_cache(PREFIX + k, s, days=KEEP_DAYS if s.get("loudness") is not None else MISS_DAYS)


def wanted(limit: int = NIGHT_BUDGET, now: Optional[datetime] = None) -> list:
    """The ids worth asking next: the household's most played songs of this
    year and the last, by the id of their newest play, that the cache does
    not know yet. Blocking."""
    from sqlalchemy import func
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    from src.services.wrapup_facts import played_ms_sql
    from src.services.wrapup_sound import _newest, _newest_key_sql, song_key
    now = now or datetime.utcnow()
    total = func.sum(played_ms_sql(W))
    with get_db_session() as db:
        rows = (db.query(W.title, W.series_title, func.max(_newest_key_sql(W)), total)
                .filter(W.media_type == "music", W.viewed_at >= datetime(now.year - 1, 1, 1))
                .group_by(W.title, W.series_title).order_by(total.desc()).limit(limit * 4).all())
    # by the id the library gives the song today (wrapup_sound.library_songs)
    keys = [k for k in dict.fromkeys(song_key(t, a, _newest(v)) for t, a, v, _ms in rows) if k]
    known = _cached(keys)
    return [k for k in keys if k not in known][:limit]


async def collect(budget: int = NIGHT_BUDGET, adapter=None) -> int:
    """Ask the media server for the next ``budget`` songs' sound and keep
    it; the number asked. A server without the analysis (no ``tracks_sound``
    on its adapter) or one that is away: nothing, quietly."""
    from src.database.runner import run_read
    try:
        if adapter is None:
            from src.services.media_server import get_adapter
            adapter = get_adapter()
        if not hasattr(adapter, "tracks_sound"):
            return 0
        keys = await run_read(wanted, budget)
        done = 0
        async with adapter._client() as client:
            for i in range(0, len(keys), BATCH):
                batch = keys[i:i + BATCH]
                found = await adapter.tracks_sound(client, batch)
                await run_read(_store, found, batch)
                done += len(batch)
        if done:
            logger.info("[wrapup-sonic] %d songs' sound read from the media server", done)
        return done
    except Exception as e:  # noqa: BLE001 - the server is away: tomorrow night
        logger.info("[wrapup-sonic] sound not collected: %s", e)
        return 0


LOUD_FROM, QUIET_TO = -10.0, -14.0      # LUFS: modern loud masters sit above -10, quiet ones under -14
TIGHT_TO, WIDE_FROM = 7.0, 10.0         # LU: compressed below 7, dynamic from 10
SPREAD_MIN = 1.0                        # dB or LU between the parts of the day, for the field to be drawn


def character(loudness, lra) -> str:
    """The sound in a word pair: loud_tight, loud_wide, quiet_tight,
    quiet_wide, or loud / quiet / tight / wide / balanced where only one
    side stands out. Pure."""
    vol = "loud" if loudness is not None and loudness >= LOUD_FROM else \
        "quiet" if loudness is not None and loudness <= QUIET_TO else ""
    rng = "tight" if lra is not None and lra <= TIGHT_TO else "wide" if lra is not None and lra >= WIDE_FROM else ""
    return "_".join(x for x in (vol, rng) if x) or "balanced"


def _median(points: list) -> Optional[int]:
    """The weighted median of [(value, weight)]."""
    points = sorted(points)
    half, acc = sum(w for _v, w in points) / 2, 0.0
    for v, w in points:
        acc += w
        if acc >= half:
            return v
    return None


def sound_facts(db, W, ms, base, local, lookup=_cached) -> dict:
    """The period's music as it sounded (the module's two things), or {}
    under a third of the music time measured. ``base``: the facts' filters
    (user and window are its first three). Blocking."""
    from sqlalchemy import func
    from src.services.wrapup_facts import _daypart, _h
    from src.services.wrapup_sound import _server_key
    hr = func.strftime("%H", local)
    songs: dict = {}
    for key, title, artist, h, v in (db.query(W.plex_item_id, W.title, W.series_title, hr, func.sum(ms))
                                     .filter(*base[:3], W.media_type == "music")
                                     .group_by(W.plex_item_id, W.title, W.series_title, hr)):
        if not v or not title:
            continue
        s = songs.setdefault((title, artist), {"keys": set(), "ms": 0, "parts": defaultdict(int)})
        s["ms"] += int(v)
        if h is not None:
            s["parts"][_daypart(int(h))] += int(v)
        if _server_key(key):
            s["keys"].add(str(key))
    total = sum(s["ms"] for s in songs.values())
    if not total:
        return {}
    # the id the library gives each song today, beside the ids of its plays
    from src.services.wrapup_sound import song_key
    for (title, artist), s in songs.items():
        k = song_key(title, artist)
        if k:
            s["keys"].add(k)
    known = lookup(sorted({k for s in songs.values() for k in s["keys"]}))
    measured, years = [], []
    for (title, artist), s in songs.items():
        got = [known[k] for k in s["keys"] if known.get(k)]
        loud = next((g for g in got if _f(g.get("loudness")) is not None), None)
        year = next((int(g["year"]) for g in got if str(g.get("year") or "").isdigit()), None)
        if year:
            years.append((year, s["ms"]))
        if loud:
            measured.append({"track": title, "artist": artist, "ms": s["ms"], "parts": s["parts"],
                             "loudness": _f(loud["loudness"]), "lra": _f(loud.get("lra"))})
    got_ms = sum(m["ms"] for m in measured)
    out: dict = {}
    year_ms = sum(w for _y, w in years)
    if year_ms / total >= COVERAGE_MIN and _h(year_ms) >= MIN_HOURS:
        out["year"] = _median(years)
        out["year_coverage"] = round(year_ms / total, 2)
    if got_ms / total < COVERAGE_MIN or _h(got_ms) < MIN_HOURS:
        return out

    def mean(rows, field, weight):
        pts = [(r[field], weight(r)) for r in rows if r[field] is not None and weight(r)]
        w = sum(x for _v, x in pts)
        return round(sum(v * x for v, x in pts) / w, 1) if w else None

    out.update({"coverage": round(got_ms / total, 2), "hours": _h(got_ms),
                "loudness": mean(measured, "loudness", lambda r: r["ms"]),
                "lra": mean(measured, "lra", lambda r: r["ms"])})
    parts = {}
    for part in ("morning", "afternoon", "evening", "night"):
        ms_part = sum(m["parts"].get(part, 0) for m in measured)
        if _h(ms_part) >= DAYPART_MIN_H:
            parts[part] = {"loudness": mean(measured, "loudness", lambda r: r["parts"].get(part, 0)),
                           "lra": mean(measured, "lra", lambda r: r["parts"].get(part, 0)), "hours": _h(ms_part)}
    out["character"] = character(out["loudness"], out["lra"])
    if parts:
        out["by_daypart"] = parts
    if len(parts) >= 2:
        # how far the parts of the day lie apart at all: over a whole year
        # the means can lie a tenth of a decibel apart - the same sound at
        # every hour, and four points on one spot say nothing
        loud_all = [p["loudness"] for p in parts.values() if p["loudness"] is not None]
        wide_all = [p["lra"] for p in parts.values() if p["lra"] is not None]
        out["spread"] = {"db": round(max(loud_all) - min(loud_all), 1),
                         "lu": round(max(wide_all) - min(wide_all), 1) if wide_all else 0.0}
    if len(parts) >= 2:
        loud = max(parts, key=lambda p: parts[p]["loudness"])
        quiet = min(parts, key=lambda p: parts[p]["loudness"])
        gap = round(parts[loud]["loudness"] - parts[quiet]["loudness"], 1)
        if gap > 0:
            out["gap"] = {"loud": loud, "quiet": quiet, "db": gap}
    top = sorted(measured, key=lambda m: -m["ms"])[:POOL]
    if len(top) >= 5:
        a = max(top, key=lambda m: m["loudness"])
        out["loudest"] = {"track": a["track"], "artist": a["artist"], "loudness": round(a["loudness"], 1)}
        wide = [m for m in top if m["lra"] is not None]
        if wide:
            b = max(wide, key=lambda m: m["lra"])
            if (b["track"], b["artist"]) != (a["track"], a["artist"]):
                out["widest"] = {"track": b["track"], "artist": b["artist"], "lra": round(b["lra"], 1)}
    return out


def sound_for(user_id: int, scope: str, period_key: str, now=None) -> dict:
    """sound_facts for a stored wrap-up (routers/wrapup adds it and renews it
    while the coverage grows; the facts are not rebuilt). {} outside music.
    Blocking."""
    from src.database import orphaned
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    from src.services.user_time import local_sql, user_zone, user_zone_by_id
    from src.services.wrapup_facts import played_ms_sql, resolve_period, scope_types
    if "music" not in scope_types(scope):
        return {}
    period = resolve_period(period_key, now, user_zone_by_id(user_id))
    with get_db_session() as db:
        orphaned.include(db)
        base = (W.user_id == user_id, W.viewed_at >= period.start, W.viewed_at < period.end)
        from sqlalchemy import func
        first = db.query(func.min(W.viewed_at)).filter(*base, W.media_type == "music").scalar()
        local = local_sql(W.viewed_at, user_zone(db, user_id), max(period.start, first or period.start), period.end)
        return sound_facts(db, W, played_ms_sql(W), base, local)
