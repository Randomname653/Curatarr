"""Per-user watch status from Plex playback history (`watch_history`).

Shared by the chat layer (discussion + RAG neighbours) and the deletion pitch so
the curator never confuses "the user is curious about this unseen title" with
"proven dead weight they watched and moved on from". NOT Tautulli; this is the Plex-synced history (completed + viewed_at per play).
"""
from __future__ import annotations

import logging

from src.services.i18n import Said, said_text, spec
from src.services.viewing_sessions import episode_id

logger = logging.getLogger("curatarr")


# MusicBrainz names use typographic dashes (U+2010 in e.g. "Band‐Name") while
# the Plex/Spotify history carries ASCII "-" — an exact match finds NOTHING
# for such artists. Fold every dash variant before comparing.
_DASHES = str.maketrans({c: "-" for c in "‐‑‒–—−"})


def _artist_variants(name: str) -> list[str]:
    base = (name or "").strip().lower()
    folded = base.translate(_DASHES)
    return list({base, folded})


def music_listening_stats(user_id: int, artist: str,
                          artist_mbid: str | None = None) -> dict | None:
    """The owner's REAL listening record for one artist, from watch_history:
    {plays, tracks, last, top:[(track, plays)…]} or None when never played.
    Matches by dash-folded artist name OR artist_mbid (the robust key).

    A failed read RAISES. None means "never played", which the deletion judge
    reads as the strongest CUT signal there is; a locked or broken database
    must not say that. The callers decide what unreadable means for them."""
    if not user_id or not (artist or artist_mbid):
        return None
    from sqlalchemy import func, or_
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    conds = []
    variants = _artist_variants(artist) if artist else []
    if variants:
        conds.append(func.lower(W.series_title).in_(variants))
    if artist_mbid:
        conds.append(W.artist_mbid == artist_mbid)
    with get_db_session() as db:
        base = db.query(W).filter(W.user_id == user_id,
                                  W.media_type == "music", or_(*conds))
        # one read for the three aggregates (an aggregate always returns a row)
        plays, tracks, last = base.with_entities(
            func.count(W.id),
            func.count(func.distinct(W.title)),
            func.max(W.viewed_at)
        ).one()
        if not plays:
            return None
        top = (db.query(W.title, func.count(W.id).label("n"))
               .filter(W.user_id == user_id, W.media_type == "music", or_(*conds))
               .group_by(W.title).order_by(func.count(W.id).desc())
               .limit(5).all())
        return {"plays": plays, "tracks": tracks, "last": last,
                "top": [(t, n) for t, n in top]}


def format_listening_line(stats: dict | None) -> str:
    """One evidence line from music_listening_stats — honest about silence."""
    if not stats:
        return "NO recorded plays in the owner's listening history."
    when = f", last {stats['last'].strftime('%b %Y')}" if stats.get("last") else ""
    top = "; top tracks: " + ", ".join(
        f"{t} ({n} plays)" for t, n in (stats.get("top") or [])[:3])
    return (f"{stats['plays']} plays across {stats['tracks']} distinct "
            f"tracks{when}{top}")


def watched_lookup(user_id: int, titles: list, category: str = None) -> dict:
    """Map each title → {count, completed, last, episodes, media_type, tracks}
    from watch_history, in ONE query. Absent from the result = never played.

    Music rows are plays of tracks, never episodes: Plex/Spotify rows carry
    season=1 and episode=<track index>, so an artist matched by series_title
    read "15 episodes played" in the curator's chat. Episodes are counted from video rows only, tracks
    from music rows, and ``media_type`` says which family the plays are.

    ``category`` adds the MEDIA-FAMILY guard (same rule as pillars._watch_filters):
    a video title must match a non-music row, an artist a music row's artist
    (``series_title``; the row's title is a song). Without
    it, a title-only match against a large Spotify history turned a song of
    Artist E into "you watched Track G 17×" — poisoning the discussion watch-status and the RAG
    watch-tags. ``None`` skips the guard (unknown context)."""
    titles = [t for t in titles if t]
    if not user_id or not titles:
        return {}
    tset = set(titles)
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry
    from sqlalchemy import or_
    agg: dict = {}
    try:
        with get_db_session() as db:
            q = db.query(
                WatchHistoryEntry.title, WatchHistoryEntry.series_title,
                WatchHistoryEntry.completed, WatchHistoryEntry.viewed_at,
                WatchHistoryEntry.season, WatchHistoryEntry.episode,
                WatchHistoryEntry.media_type, WatchHistoryEntry.source,
            ).filter(
                WatchHistoryEntry.user_id == user_id,
                WatchHistoryEntry.series_title.in_(titles) if category == "music"
                else or_(WatchHistoryEntry.title.in_(titles),
                         WatchHistoryEntry.series_title.in_(titles)),
            )
            if category:
                q = q.filter(WatchHistoryEntry.media_type == "music"
                             if category == "music"
                             else WatchHistoryEntry.media_type != "music")
            rows = q.all()
    except Exception as e:
        # {} reads as "none of these were watched" to every caller, so a DB
        # error made watched titles look unwatched (deletion/discovery bias).
        logger.warning("[watch] lookup failed: %r", e)
        return {}
    for r in rows:
        key = r.title if r.title in tset and category != "music" else (
            r.series_title if r.series_title in tset else None)
        if not key:
            continue
        a = agg.setdefault(key, {"count": 0, "completed": False, "last": None,
                                 "_eps": set(), "_tracks": set(), "_music": 0,
                                 "_main": set(), "_seen": set(), "_marks": []})
        a["count"] += 1
        a["completed"] = a["completed"] or bool(r.completed)
        if getattr(r, "media_type", None) == "music":
            a["_music"] += 1
            a["_tracks"].add(r.title)
        elif episode_id(r.season, r.episode, r.title, r.series_title) is not None:
            ep = episode_id(r.season, r.episode, r.title, r.series_title)
            a["_eps"].add(ep)
            (a["_marks"].append(ep) if r.source == "marked" else a["_seen"].add(ep))
            if r.season and r.season >= 1 and r.episode is not None:
                a["_main"].add((r.season, r.episode))
        slot = "_last_mark" if r.source == "marked" else "last"
        if r.viewed_at and (a.get(slot) is None or r.viewed_at > a[slot]):
            a[slot] = r.viewed_at
    for key, a in agg.items():
        # Marked as played after watching it: the mark is no second viewing
        # (a bulk mark of a finished series read as a replay of every episode).
        # a mark's moment is when it was marked, not watched
        mark_at = a.pop("_last_mark", None)
        a["last"] = a["last"] or mark_at
        seen = a.pop("_seen")
        a["count"] -= sum(1 for ep in a.pop("_marks") if ep in seen)
        a["episodes"] = len(a.pop("_eps"))
        a["main_episodes"] = len(a.pop("_main"))
        a["tracks"] = len(a.pop("_tracks"))
        music = a.pop("_music")
        a["media_type"] = ("music" if music == a["count"] else
                           "video" if not music else "mixed")
        if a["media_type"] == "video" and a["episodes"] >= 2:
            a["sonarr"] = _sonarr_stats(key, category)
    return agg


def _sonarr_stats(title: str, category: str = None):
    """The library's Sonarr counts for a series, or None."""
    try:
        from src.services.proactive_messages import _resolve_sonarr_stats
        from src.services.tonight import sonarr_index
        return _resolve_sonarr_stats(sonarr_index(), None, title,
                                     category if category in ("anime", "show") else "show")
    except Exception as e:  # noqa: BLE001 - optional: the tag reads as before
        logger.debug("[watch] Sonarr counts for %r not read: %s", title, e)
        return None


def viewing_pattern(user_id: int, title: str, category: str = None) -> str | None:
    """Derive the SIGNALS from episode-level history that raw counts hide:
    watched in order vs scattered, where the user stopped (down to the
    abandon-point inside an episode via view_offset), entry-loop rewatches
    (E1 three times, never further), and binge vs slow-drip pacing. One
    compact line for the curator, None for movies / no episode rows."""
    if not user_id or not title:
        return None
    # Episode semantics NEVER apply to music: Spotify rows carry
    # season=1/episode=1 per play, so a band anchor produced "played S1E1
    # many times" and a fake binge line. Music is
    # excluded unconditionally — its depth line is music_listening_stats.
    if category == "music":
        return None
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    try:
        with get_db_session() as db:
            # series rows carry the EPISODE name in ``title`` — matching it
            # made the movie "Film B" inherit some series' episode rows.
            # Only series_title identifies the series.
            q = db.query(W.season, W.episode, W.completed, W.viewed_at,
                         W.view_offset_ms, W.duration_ms, W.source).filter(
                W.user_id == user_id,
                W.series_title == title,
                W.episode.isnot(None),
                W.media_type != "music",
            )
            rows = q.all()
    except Exception as e:
        from src.services.enrichment_state import log_topup_failure
        log_topup_failure(logger, "[watch] viewing_pattern", title, e)
        return None
    if not rows:
        return None

    per_ep: dict = {}
    # A mark made after watching is no viewing: it counts only for an
    # episode with none (marked rows come last).
    for r in sorted(rows, key=lambda r: r.source == "marked"):
        key = (r.season or 1, r.episode)
        if r.source == "marked" and key in per_ep:
            continue
        d = per_ep.setdefault(key, {"plays": 0, "completed": False,
                                    "pct": None, "last": None, "at": set()})
        # one viewing stored twice is one play, not a replay
        if r.viewed_at is None or r.viewed_at not in d["at"]:
            d["plays"] += 1
            d["at"].add(r.viewed_at)
        d["completed"] = d["completed"] or bool(r.completed)
        if r.duration_ms and r.view_offset_ms is not None:
            pct = r.view_offset_ms / max(r.duration_ms, 1)
            d["pct"] = max(d["pct"] or 0.0, min(pct, 1.0))
        if r.viewed_at and (d["last"] is None or r.viewed_at > d["last"]):
            d["last"] = r.viewed_at

    keys = sorted(per_ep)
    parts = []
    # order vs gaps (per lowest season with plays; simple and honest)
    seasons = sorted({s for s, _ in keys})
    if len(seasons) == 1:
        s = seasons[0]
        eps = sorted(e for _, e in keys)
        if len(eps) == 1:
            # "only S1E4; stopped after S1E4" came back as "stopped after
            # episode 4": one episode played reads as the first four
            parts.append(f"one episode played: S{s}E{eps[0]}, no other episode of the series")
        elif eps == list(range(1, len(eps) + 1)):
            parts.append(f"S{s}E1-E{eps[-1]} in order")
        else:
            parts.append(f"{len(eps)} episodes of season {s}, with gaps")
    else:
        parts.append(f"{len(keys)} episodes scattered across seasons "
                     f"{seasons[0]}-{seasons[-1]}")
    # stop point + abandon position — TIME-AWARE. An unconditional "stopped
    # after S1E2" the morning after two episodes reads as abandonment: the
    # curator offered deletion for a series the user discovered YESTERDAY.
    # People sleep and go to work between episodes; only dormancy is a stop.
    from datetime import datetime
    stop = keys[-1]
    stop_d = per_ep[stop]
    last_any = max((d["last"] for d in per_ep.values() if d["last"]), default=None)
    days_since = (datetime.utcnow() - last_any).days if last_any else None
    if days_since is not None and days_since <= 7:
        when = ("today" if days_since == 0 else
                "yesterday" if days_since == 1 else f"{days_since} days ago")
        stop_txt = (f"CURRENTLY WATCHING — at S{stop[0]}E{stop[1]} so far, "
                    f"last episode played {when}")
    elif days_since is not None and days_since <= 60:
        stop_txt = f"paused at S{stop[0]}E{stop[1]}, last played {days_since} days ago"
    else:
        stop_txt = ("nothing played since" if len(keys) == 1
                    else f"stopped after S{stop[0]}E{stop[1]}")
        if days_since is not None:
            stop_txt += f" ({max(days_since // 30, 2)} months without activity)"
        if not stop_d["completed"] and stop_d["pct"] and 0.02 < stop_d["pct"] < 0.95:
            stop_txt += f" (abandoned that episode at {stop_d['pct']:.0%})"
    parts.append(stop_txt)
    # pacing
    dates = [d["last"] for d in per_ep.values() if d["last"]]
    if len(dates) >= 2:
        span = (max(dates) - min(dates)).days
        if span <= 1 and len(per_ep) >= 20:
            # dozens of "episodes" in one day is a Plex bulk-mark import, not viewing
            parts.append("likely bulk-marked as watched, not real-time viewing")
        elif span <= 14 and len(per_ep) >= 3:
            # >= 3: two episodes in an evening is just watching, not a binge
            parts.append(f"binged in {max(span, 1)} day(s)")
        elif span > 90:
            parts.append(f"slow drip over {span // 30} months")
    # entry-loop / rewatched episodes
    re_eps = sorted(((k, d["plays"]) for k, d in per_ep.items() if d["plays"] > 1),
                    key=lambda x: -x[1])[:2]
    if re_eps:
        parts.append("re-played " + ", ".join(
            f"S{k[0]}E{k[1]} x{n}" for k, n in re_eps))
    return "; ".join(parts)


def viewing_stop_point(user_id: int, title: str) -> tuple[int, int] | None:
    """The coordinates behind viewing_pattern's stop line: the highest
    (season, episode) the user played for this series, or None."""
    if not user_id or not title:
        return None
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    try:
        with get_db_session() as db:
            rows = (db.query(W.season, W.episode)
                    .filter(W.user_id == user_id, W.series_title == title,
                            W.episode.isnot(None),
                            W.media_type != "music").all())
        if not rows:
            return None
        return max((r.season or 1, r.episode) for r in rows)
    except Exception as e:
        from src.services.enrichment_state import log_topup_failure
        log_topup_failure(logger, "[watch] stop point", title, e)
        return None


def watch_tag(status: dict) -> Said:
    """One-line watch tag for a status dict (or None → never watched),
    English for the prompt; ``i18n.read`` gives the reader's language.

    Series honesty: 9 watch-history ROWS are 9 EPISODE plays, not 9 series
    rewatches — "watched 9x" made the curator theorize about a title the
    user had merely started ("you've watched Series A nine times")."""
    if not status:
        return said_text("tag.watch.none")
    n = status["count"]
    if status.get("media_type") == "music":
        base = spec("tag.watch.music", plays=spec("tag.watch.music_plays", n=n),
                    tracks=spec("tag.watch.music_tracks", n=status.get("tracks") or 0))
        return _last_seen(base, status)
    eps = status.get("episodes") or 0
    son = status.get("sonarr") or {}
    lib = son.get("total_episodes") or 0
    if eps >= 2 and lib:
        # Sonarr counts what the library holds (monitored episodes): "all 24"
        # for a series of six seasons is only season 1, never "finished".
        main = status.get("main_episodes") or eps
        whole = son.get("series_episodes") or lib
        if main < lib:
            base = spec("tag.watch.part", main=main, lib=lib)
        elif whole > lib:
            base = spec("tag.watch.library", lib=lib, whole=whole)
        elif son.get("status") == "ended":
            base = spec("tag.watch.ended", lib=lib)
        else:
            base = spec("tag.watch.running", lib=lib)
    elif eps >= 2:
        base = spec("tag.watch.episodes", eps=eps)
    elif status["completed"]:
        base = spec("tag.watch.times", count=n) if n > 1 else spec("tag.watch.once")
    else:
        base = spec("tag.watch.started")
    if eps >= 2 and n > eps:
        base = spec("tag.watch.plays", base=base, count=n)
    return _last_seen(base, status)


def _last_seen(base: dict, status: dict) -> Said:
    last = status.get("last")
    if last:
        base = spec("tag.watch.last", base=base, month=spec(f"tag.month.{last.month}"), year=last.year)
    return said_text(base["i18n"], **base.get("vars", {}))


def was_seen(status: dict) -> bool:
    """False for a title never played, or started and left."""
    return bool(status) and (status.get("media_type") == "music" or (status.get("episodes") or 0) >= 2
                             or bool(status["completed"]))
