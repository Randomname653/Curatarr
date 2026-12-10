"""The long view of a member's plays, for the curator's messages.

The message detectors read the rows of the last 120 days: enough for a
night, a binge or a new genre, not for "you played this band from 2023 to
2024 and then stopped" or "rock is your oldest love". This module adds the
long view without loading the history: SQL rolls every play up per artist,
series or film (and per genre family), once a day, into a small JSON in
app_state; and one indexed query answers "how long, how much, when" for the
single subject a message is about.

Built for a large history (hundreds of thousands of plays); the
daily rollup takes a few seconds there, one subject well under a second.

The SQL is plain text with :named parameters, so the proactive bench runs
the same queries on a read-only database copy, as of an old message's time.
"""
import json
from collections import Counter
from datetime import datetime, timedelta
from typing import Optional

from src.services.genre_families import genre_keys

STATE_KEY = "play_digest:user_id={}"
MAX_AGE = timedelta(hours=24)
PHASES = 150                 # the biggest stretches kept for the history question
FAMILIES = 40
MUSIC_PHASE_PLAYS = 20       # an artist needs this many plays to be a "stretch"
# A genre tag that was big and went quiet: a return of it is news, a new one
# for a listener of everything rarely is (a long-quiet
# genre coming back reads well, a sub-tag of one album reads odd).
DORMANT_MIN_PLAYS = 100
DORMANT_SHARE = 20          # the last year holds at most 1/20 of its plays
DORMANT_TAGS = 200

# The one subject expression of every query below. It is a constant, so the
# f-strings that splice it in carry `nosec B608`; every value is a bound :param.
_SUBJECT = "coalesce(nullif(series_title, ''), title)"

SUBJECT_MONTHS_SQL = (
    f"select media_type, {_SUBJECT}, strftime('%Y-%m', viewed_at), count(*), max(viewed_at) "  # nosec B608
    f"from watch_history where user_id = :uid and viewed_at < :before group by 1, 2, 3")
VIDEO_SQL = (
    f"select media_type, {_SUBJECT}, "  # nosec B608
    f"count(distinct coalesce(season, '') || 'x' || coalesce(episode, '')), sum(completed) "
    f"from watch_history where user_id = :uid and viewed_at < :before "
    f"and media_type in ('movie', 'show', 'anime') group by 1, 2")
GENRE_SQL = (
    f"select genres, media_type, {_SUBJECT}, count(*), max(viewed_at), "  # nosec B608
    f"sum(case when viewed_at >= :year_ago then 1 else 0 end) "
    f"from watch_history where user_id = :uid and viewed_at < :before "
    f"and genres is not null and genres != '' group by 1, 2, 3")
SUBJECT_SQL = (
    "select viewed_at, season, episode, completed from watch_history "
    "where user_id = :uid and media_type in (:k1, :k2) and viewed_at < :before "
    "and (series_title = :subject or ((series_title is null or series_title = '') and title = :subject))")


def _dt(v) -> datetime:
    if isinstance(v, datetime):
        return v
    return datetime.fromisoformat(str(v).replace("T", " ")[:26])


def _first_name(s: str) -> str:
    return (s or "").split(";")[0].strip() or (s or "")


def digest_from_rows(subject_months, video, genres, now: datetime) -> dict:
    """The digest from the three rollups (pure, for the tests and the bench)."""
    subj: dict = {}
    for kind, name, month, n, last in subject_months:
        key = (kind, _first_name(name))
        d = subj.setdefault(key, {"plays": 0, "months": Counter(), "last": None})
        d["plays"] += n
        d["months"][month] += n
        last = _dt(last)
        d["last"] = max(d["last"] or last, last)
    episodes = {(k, _first_name(s)): (eps, done or 0) for k, s, eps, done in video}

    phases = []
    for (kind, name), d in subj.items():
        if not name or not d["months"]:
            continue
        eps, done = episodes.get((kind, name), (0, 0))
        if kind == "music" and d["plays"] < MUSIC_PHASE_PLAYS:
            continue
        if kind in ("show", "anime") and eps < 3:
            continue
        if kind == "movie" and not done:
            continue
        months = sorted(d["months"])
        peak, peak_n = d["months"].most_common(1)[0]
        phases.append({"kind": kind, "subject": name, "plays": d["plays"], "episodes": eps,
                       "first": months[0], "until": months[-1], "peak": peak, "peak_plays": peak_n,
                       "last": d["last"].isoformat(timespec="seconds")})
    phases.sort(key=lambda p: p["plays"], reverse=True)

    fam: dict = {}
    tag: dict = {}
    for tags, kind, name, n, last, *rest in genres:
        last = _dt(last)
        year = int(rest[0] or 0) if rest else 0
        for leaf in {g.strip().lower() for g in (tags or '').split(',')} - {''}:
            t = tag.setdefault(leaf, {"plays": 0, "year": 0, "subjects": Counter()})
            t["plays"] += n
            t["year"] += year
            t["subjects"][_first_name(name)] += n - year
        for key in genre_keys(tags):
            f = fam.setdefault(key, {"plays": 0, "subjects": Counter(), "last": last, "kinds": set()})
            f["plays"] += n
            f["subjects"][_first_name(name)] += n
            f["last"] = max(f["last"], last)
            f["kinds"].add(kind)
    families = {
        k: {"plays": f["plays"], "subjects": len(f["subjects"]),
            "top": [[s, c] for s, c in f["subjects"].most_common(3)],
            "last": f["last"].isoformat(timespec="seconds"), "kinds": sorted(f["kinds"])}
        for k, f in sorted(fam.items(), key=lambda kv: kv[1]["plays"], reverse=True)[:FAMILIES]}
    dormant = {
        k: {"plays": t["plays"], "year": t["year"],
            "top": [s for s, c in t["subjects"].most_common(3) if c > 0]}
        for k, t in sorted(tag.items(), key=lambda kv: kv[1]["plays"], reverse=True)
        if t["plays"] >= DORMANT_MIN_PLAYS and t["year"] * DORMANT_SHARE <= t["plays"]}
    return {"built": now.isoformat(timespec="seconds"), "phases": phases[:PHASES], "families": families,
            "dormant": dict(list(dormant.items())[:DORMANT_TAGS])}


def build(execute, user_id: int, now: datetime) -> dict:
    """``execute(sql, params) -> rows``: a session's or a sqlite3 copy's."""
    p = {"uid": user_id, "before": str(now), "year_ago": str(now - timedelta(days=365))}
    return digest_from_rows(execute(SUBJECT_MONTHS_SQL, p), execute(VIDEO_SQL, p),
                            execute(GENRE_SQL, p), now)


def subject_line(execute, user_id: int, kind: str, subject: str, now: datetime) -> Optional[str]:
    """One line of the long view of one artist, series or film, or None.
    A series is looked up as a show and an anime alike (the series triggers
    do not say which)."""
    if kind in ("show", "anime", "series"):
        kind, kinds = "show", ("show", "anime")
    else:
        kinds = (kind, kind)
    rows = execute(SUBJECT_SQL, {"uid": user_id, "k1": kinds[0], "k2": kinds[1], "subject": subject,
                                 "before": str(now)})
    if not rows:
        return None
    times = [_dt(r[0]) for r in rows]
    first, last = min(times), max(times)
    months = Counter(t.strftime("%Y-%m") for t in times)
    d90 = sum(1 for t in times if t >= now - timedelta(days=90))
    if kind == "movie":
        return (f"watched {len(rows)} time{'s' if len(rows) != 1 else ''}"
                + (f", first {first:%Y-%m-%d}" if len(rows) > 1 else "") + f", last {last:%Y-%m-%d}")
    if kind == "show":
        eps = len({(r[1], r[2]) for r in rows})
        return f"{eps} episodes watched between {first:%Y-%m} and {last:%Y-%m-%d}"
    peak, peak_n = months.most_common(1)[0]
    line = f"{len(rows)} plays since {first:%Y-%m}"
    if len(months) > 2:
        line += f", most in {peak} ({peak_n})"
    return line + f", {d90} in the last 90 days"


# ── the app's side: the session, the daily cache ─────────────────────────────

def _session_execute(db):
    from sqlalchemy import text
    return lambda sql, params: db.execute(text(sql), params).fetchall()


def load(user_id: int, now: Optional[datetime] = None) -> dict:
    """The member's digest, rebuilt when it is a day old. Blocking (run_read)."""
    from src.database.connection import get_db_session
    from src.services.app_state import get_state
    now = now or datetime.utcnow()
    try:
        cached = json.loads(get_state(STATE_KEY.format(user_id)) or "{}")
        if cached and now - _dt(cached["built"]) < MAX_AGE:
            return cached
    except (KeyError, TypeError, ValueError):
        pass
    with get_db_session() as db:
        return build(_session_execute(db), user_id, now)


def save(user_id: int, digest: dict) -> None:
    """Blocking (run_write)."""
    from src.services.app_state import set_state
    set_state(STATE_KEY.format(user_id), json.dumps(digest, ensure_ascii=False))


def line_for(user_id: int, kind: str, subject: str, now: Optional[datetime] = None) -> Optional[str]:
    """subject_line on the app's database. Blocking (run_read)."""
    from src.database.connection import get_db_session
    with get_db_session() as db:
        return subject_line(_session_execute(db), user_id, kind, subject, now or datetime.utcnow())
