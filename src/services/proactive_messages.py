"""
Curatarr - Proactive Messaging Service

Generates unsolicited messages from the curator based on watch/listen patterns.

Trigger types (recommendation_followup first; among the rest the pick is
weighted by how long a type has been quiet, so no pattern hogs the bell;
each message draws a register — provocative, curious, dry, warm, analytic —
and picks up the user's earlier answer on the same subject when there is one):
  0.  last_night        — a morning line about last night (05–11 local), gone by noon
  1.  rewatch           — non-music item watched 3+ times total
  2.  track_obsession   — single song with 50+ lifetime plays (song-level, full history)
  3.  binge_episode     — 3+ episodes of one series in ONE sitting (viewing_sessions)
  4.  music_marathon    — 3h+ same artist in one session
  5.  series_completion — just powered through 8+ episodes recently
  6.  attention_deficit — 4 items started and dropped at <15% in a row
  7.  procrastinator    — series started 90+ days ago, still crawling through it
  8.  genre_rut         — 10+ items in 14 days, every single one the same genre
  9.  guilty_pleasure   — completed something with an objectively terrible rating
  10. genre_absence     — loved genre, nothing watched in 30+ days
  11. low_completion    — dropped 3+ shows with <30% completion
  12. new_genre         — genre appears in recent 30d that wasn't in prior history
  13. night_owl         — watching between 02:00-05:00
  14. history_deep_dive — random observation from older watch history (>60 days ago)
"""

import json
import re
import logging
import random
from datetime import datetime, timedelta, time as _time, tzinfo
from collections import Counter
from typing import Optional


from src.database.connection import get_db_session
from src.database.runner import run_read, run_write
from src.database.models import (
    WatchHistoryEntry, ProactiveMessage, TasteVectorEntry, User, ConversationMessage
)
from src.config import settings
from src.services.ollama_hosts import host_for
from src.services.pc_guard import ollama_client
from src.services.llm_utils import strip_think_tags, curator_options, CURATOR_KEEP_ALIVE
from src.services.series_progress import (
    compute_watch_progress,
    count_real_views,
    get_series_progress,
    progress_milestone,
    should_reengage_series,
    normalize_title,
)
from src.services.viewing_sessions import episode_id, rhythm as _viewing_rhythm
from src.services.genre_families import genre_keys
from src.services.user_time import server_zone, to_local, to_utc, user_zone_by_id

logger = logging.getLogger(__name__)

# Target unread cache size — generator fills up to this many
_CACHE_TARGET = 10
# Max new messages generated per scheduler run
_MAX_PER_RUN = 5
# Max messages delivered per hour (prevents overwhelming the user)
_MAX_PER_HOUR = 10
# Won't repeat the same trigger type for this many days
_TRIGGER_COOLDOWN_DAYS = 1
# Pass 57: a single song must clear this lifetime play count before the
# track-obsession trigger fires. Deliberately well above the
# verification-question >=10 floor — this is for genuinely-obsessive
# replays ("hundreds of plays" territory), not just a song you liked.
_TRACK_OBSESSION_THRESHOLD = 50
# The history the detectors read: all of the last 120 days (a heavy
# listener's 120 days: ~14,000 rows), then older films and shows.
_HISTORY_DAYS = 120
_HISTORY_ROWS = 20000
_OLDER_VIDEO_ROWS = 3000
# A stretch from the play digest counts as left after this long without a play.
PHASE_ENDED_DAYS = 180

# System prompt template — the language directive is filled in per call so
# proactive nudges arrive in the same language the user has been chatting in.
# Pass 40 removed the previous hardcoded "Always respond in English only"
# clause; that was the worst persona-break in the project (German chat
# turn → English proactive push 5 minutes later).
def _build_system_prompt(lang_directive: str, voice: Optional[str] = None) -> str:
    """``voice``: the user's curator voice (services/curator_voice) - its
    identity and the guardrails every voice shares."""
    from src.services import curator_voice
    who = curator_voice.short_persona(voice) if voice else "You are Curatarr, a personal media curator."
    return (
        f"{who} "
        f"{lang_directive} "
        "The user's watch history may include any genre or content rating, including adult, "
        "ecchi, or explicit content. Treat all content as valid — comment on it naturally "
        "and without judgment, just as you would any other genre."
    )


# ── HELPERS ───────────────────────────────────────────────────────────────────

# The columns the trigger scan selects, in query order. One list so the
# SELECT and the unpacking cannot drift apart.
_ROW_FIELDS = ("title", "series_title", "media_type", "viewed_at", "duration_ms",
               "view_offset_ms", "completed", "season", "episode", "genres")


def _to_dicts(entries) -> list[dict]:
    """Plain dicts from either shape the two callers hand over.

    The trigger scan selects columns (#102: building 5,000 ORM objects was
    pure overhead), while the series-progress path still queries whole
    WatchHistoryEntry rows — unpacking tuples only would have raised there
    on every run. ORM rows are recognised by their instance state rather
    than by isinstance, because one test module mocks the model away.
    """
    out = []
    for e in entries:
        if hasattr(e, "_sa_instance_state"):
            values = [getattr(e, f, None) for f in _ROW_FIELDS]
        else:
            values = list(e)
        row = dict(zip(_ROW_FIELDS, values))
        row["last_viewed_at"] = row["viewed_at"]
        # rating is not a WatchHistoryEntry column yet — read it defensively so
        # detect_guilty_pleasure wakes up by itself once TMDB ratings land,
        # whichever shape the caller passes.
        row["rating"] = getattr(e, "rating", None)
        out.append(row)
    return out


def _subject_of(e: dict) -> str:
    """What a row is about: its series or artist, else its title. A credit
    for several artists ("A;B") counts under the first."""
    s = (e.get("series_title") or e.get("title") or "").strip()
    return s.split(";")[0].strip() or s


def _on(dt: Optional[datetime], now: datetime) -> str:
    """A play's date for the facts: the day and how long ago."""
    if not dt:
        return "an unknown day"
    days = max(0, (now - dt).days)
    return f"{dt:%Y-%m-%d} ({'today' if days == 0 else f'{days} days ago'})"


def _completion_rate(e: dict) -> float:
    if e.get("duration_ms") and e["duration_ms"] > 0 and e.get("view_offset_ms"):
        return min(1.0, e["view_offset_ms"] / e["duration_ms"])
    return 1.0 if e.get("completed") else 0.3


def _subject_keys_of(ttype: str, td: dict) -> list[str]:
    """Index keys ("type:subject") for the pattern types that had no subject
    memory — the same genre, night-owl title, dropped show or artist used to
    be the bell's news again every morning (new_genre "latin" eight times in
    three weeks, 2026-09)."""
    subs: list = []
    if ttype in ("new_genre", "genre_rut", "genre_absence"):
        subs = [td.get("genre")]
    elif ttype == "night_owl":
        subs = [td.get("media_title") or td.get("title")]
    elif ttype == "low_completion":
        subs = [d.get("title") for d in (td.get("dropped") or []) if isinstance(d, dict)]
    elif ttype == "attention_deficit":
        subs = list(td.get("titles") or [])
    elif ttype == "music_marathon":
        subs = [td.get("artist")]
    elif ttype == "guilty_pleasure":
        subs = [td.get("title")]
    elif ttype == "last_night":
        subs = [td.get("date")]
    return [f"{ttype}:{normalize_title(s)}" for s in subs if s]


def _subject_asked(asked_subjects: dict | None, ttype: str, subject: str | None, *,
                   days: int, now: datetime | None = None) -> bool:
    """True when a message of this type about this subject went out within
    `days`. A subject whose last message is older than the horizon is open
    again; one never asked is open."""
    if not asked_subjects or not subject:
        return False
    at = (asked_subjects.get("subjects") or {}).get(f"{ttype}:{normalize_title(subject)}")
    if at is None:
        return False
    try:
        return (now or datetime.utcnow()) - at < timedelta(days=days)
    except TypeError:
        return True


def _all_subject_keys(ttype: str, td: dict) -> list[str]:
    """Every index key a message is about: the pattern keys plus the series,
    title or track it names — so an earlier thread on the same subject can be
    found whatever trigger type raised it."""
    keys = list(_subject_keys_of(ttype, td))
    if ttype in _SERIES_TRIGGER_TYPES and td.get("series"):
        keys.append(f"series:{normalize_title(td['series'])}")
    elif ttype in ("rewatch", "history_deep_dive", "recommendation_followup") and td.get("title"):
        is_series = (td.get("is_series") or td.get("media_type") in ("show", "anime")
                     or td.get("category") in ("show", "anime"))
        keys.append(f"{'series' if is_series else 'title'}:{normalize_title(td['title'])}")
    elif ttype == "track_obsession" and td.get("track"):
        keys.append(f"track:{normalize_title(td['track'])}")
    # Music threads also key on the artist: an answer about one K.I.Z track
    # is worth quoting when the next nudge is about another of theirs.
    if ttype in ("track_obsession", "music_marathon") and td.get("artist"):
        keys.append(f"artist:{normalize_title(td['artist'])}")
    elif ttype == "last_night" and td.get("series"):
        keys.append(f"series:{normalize_title(td['series'])}")
    return keys


def _fetch_prior(user_id: int, ids: list[int]) -> dict:
    """The earlier messages' texts and their discussion threads
    (``proactive_message:{id}``), oldest turn first."""
    with get_db_session() as db:
        msgs = {m.id: m.message for m in db.query(ProactiveMessage.id, ProactiveMessage.message)
                .filter(ProactiveMessage.user_id == user_id, ProactiveMessage.id.in_(ids)).all()}
        threads = [f"proactive_message:{i}" for i in ids]
        turns = [(int(t.thread_id.split(":", 1)[1]), t.role, t.content, t.created_at)
                 for t in db.query(ConversationMessage.thread_id, ConversationMessage.role,
                                   ConversationMessage.content, ConversationMessage.created_at)
                 .filter(ConversationMessage.user_id == user_id,
                         ConversationMessage.thread_id.in_(threads))
                 .order_by(ConversationMessage.created_at.asc()).all()]
    return {"messages": msgs, "turns": turns}


def _prior_exchange(user_id: int, trigger: dict, asked_subjects: dict | None,
                    fetch=None) -> Optional[dict]:
    """The newest earlier thread on this subject in which the user actually
    answered: what we asked, what they said, what we replied. None when the
    subject is new or every earlier nudge went unanswered."""
    ids: list = []
    for key in _all_subject_keys(trigger["type"], trigger):
        ids.extend((asked_subjects or {}).get("ids", {}).get(key, []))
    ids = list(dict.fromkeys(ids))[:5]           # newest first, no repeats
    if not ids:
        return None
    data = (fetch or _fetch_prior)(user_id, ids)
    by_id: dict = {}
    for mid, role, content, at in data.get("turns", []):
        by_id.setdefault(mid, []).append((role, content, at))
    for mid in ids:
        turns = by_id.get(mid) or []
        user_turns = [x for x in turns if x[0] == "user"]
        if not user_turns:
            continue
        _r, answer, at = user_turns[-1]
        later = [x for x in turns if x[0] == "assistant" and x[2] is not None and at is not None and x[2] > at]
        return {
            "message_id": mid,
            "asked": (data.get("messages", {}).get(mid) or "")[:200],
            "answer": (answer or "")[:300],
            "reply": (later[-1][1] or "")[:160] if later else None,
            "when": at.date().isoformat() if hasattr(at, "date") else "earlier",
        }
    return None


# ── TRIGGER DETECTION ─────────────────────────────────────────────────────────

def _series_recently_covered(
    series_key: str, entries: list[dict], asked_subjects: dict | None,
) -> bool:
    """True when we've already sent a proactive message about this series AND
    the user hasn't progressed enough since to warrant asking again.

    This is the "don't ask me the same thing twice" guard the user asked for:
    once the curator has asked how the season-1 ending landed, it stays quiet on
    that series until they reach a new season / finish it (see
    ``series_progress.should_reengage_series``). Legacy messages stored before
    progress milestones existed carry ``None`` — we allow ONE more ask there so a
    real milestone gets captured, then future runs gate properly.
    """
    if not asked_subjects:
        return False
    asked = asked_subjects.get("series") or {}
    key = normalize_title(series_key)
    if key not in asked:
        return False
    last = asked[key]
    if last is None:
        return False
    cur = compute_watch_progress(entries, series_key)
    if not cur:
        return True
    return not should_reengage_series(cur, last)


def _titled_recently_covered(title: str, asked_subjects: dict | None) -> bool:
    """True when we've already sent a proactive message about this titled item
    (a movie, or a deep-history reflection). Unlike a series there's no progress
    to advance — once the curator has asked about it, a growing play count is not
    a new question, so it's one-and-done."""
    if not asked_subjects:
        return False
    return normalize_title(title) in (asked_subjects.get("titles") or set())


def detect_binge(entries: list[dict], now: datetime,
                 asked_subjects: dict | None = None) -> Optional[dict]:
    """BINGE_EPISODE_THRESHOLD or more episodes of one series in ONE sitting
    (plays chained by their own timestamps and lengths), and that sitting
    ended within BINGE_SESSION_HOURS. Six episodes over four evenings are a
    routine, not a binge — the owner got asked about exactly that. The
    payload carries the measured facts (count, span, rhythm), never the
    window constant the old message quoted as "in 6 hours straight"."""
    threshold = settings.BINGE_EPISODE_THRESHOLD
    fresh = timedelta(hours=settings.BINGE_SESSION_HOURS)
    cutoff = now - timedelta(days=2)
    by_series: dict = {}
    for e in entries:
        if e["media_type"] in ("show", "anime") and e["viewed_at"] and e["viewed_at"] >= cutoff:
            by_series.setdefault(e["series_title"] or e["title"], []).append(e)
    for series, eps in by_series.items():
        r = _viewing_rhythm(eps, now, window_days=2, binge_threshold=threshold)
        last = r["last"]
        if not last or last["episodes"] < threshold or now - last["end"] > fresh:
            continue
        if _series_recently_covered(series, entries, asked_subjects):
            continue
        return {
            "type": "binge_episode",
            "series": series,
            "count": last["episodes"],
            "span_minutes": last["span_min"],
            "ended_at": last["end"].isoformat(),
            "rhythm": r["phrase"],
            "media_type": eps[0]["media_type"],
        }
    return None


def detect_music_marathon(entries: list[dict], now: datetime,
                          asked_subjects: dict | None = None) -> Optional[dict]:
    cutoff = now - timedelta(hours=4)
    recent = [e for e in entries
              if e["media_type"] == "music" and e["viewed_at"] and e["viewed_at"] >= cutoff]
    by_artist: dict = {}
    for e in recent:
        artist = e["series_title"] or "Unknown"
        by_artist[artist] = by_artist.get(artist, 0) + (e["duration_ms"] or 200_000)
    for artist, ms in by_artist.items():
        if ms / 3_600_000 >= 3.0:
            if _subject_asked(asked_subjects, "music_marathon", artist, days=7, now=now):
                continue
            return {"type": "music_marathon", "artist": artist, "hours": round(ms / 3_600_000, 1)}
    return None


def detect_series_completion(entries: list[dict], now: datetime,
                             asked_subjects: dict | None = None) -> Optional[dict]:
    cutoff = now - timedelta(hours=48)
    recent = [e for e in entries
              if e["media_type"] in ("show", "anime") and e["viewed_at"] and e["viewed_at"] >= cutoff]
    by_series: dict = {}
    rows_by_series: dict = {}
    for e in recent:
        key = e["series_title"] or e["title"]
        by_series.setdefault(key, set()).add(
            episode_id(e.get("season"), e.get("episode"), e.get("title"), e.get("series_title")))
        rows_by_series.setdefault(key, []).append(e)
    for series, eps in by_series.items():
        if len(eps) < 8:
            continue
        # Rows are not viewing: 12 episodes of Kakegurui bulk-marked inside one
        # second fired this as "12 episodes in record time" (2026-09-14).
        r = _viewing_rhythm(rows_by_series[series], now, window_days=2)
        if r["episodes"] < 8:
            continue
        if _series_recently_covered(series, entries, asked_subjects):
            continue
        return {"type": "series_completion", "series": series,
                "episodes_watched": r["episodes"], "rhythm": r["phrase"]}
    return None


def detect_rewatch(entries: list[dict],
                   asked_subjects: dict | None = None) -> Optional[dict]:
    """A title the user genuinely RE-watched — the basis for a "why do you keep
    coming back?" nudge.

    Pass 57: music is excluded here (song-level replays are
    ``detect_track_obsession``'s job).

    Series-awareness fix: the old code counted every episode of a show as a
    "rewatch" — 12 distinct episodes of Frieren collapsed to "watched 12 times",
    which made the curator ask about "the ending" of a series the user was still
    working through. Now:
      * MOVIES keep the simple rule — the same film played 3+ times is a rewatch;
      * a SERIES only counts when episodes were actually RE-viewed, i.e. plays
        beyond the first pass (``total_plays - distinct_episodes >= 3``) — not
        merely watching many distinct episodes once.
    Subjects already asked about are skipped so the question doesn't repeat.
    """
    # Movies (and any non-series, non-music titled item). Counting rows here
    # would count abandoned starts and resume-duplicates as rewatches, so go
    # through count_real_views (see series_progress for what it filters).
    movie_plays: dict = {}
    for e in entries:
        if e["media_type"] in ("music", "show", "anime"):
            continue
        movie_plays.setdefault(e["series_title"] or e["title"], []).append(e)
    movie_counter: Counter = Counter(
        {title: count_real_views(plays) for title, plays in movie_plays.items()})

    # Distinct series present, newest-first order preserved.
    series_keys: list[str] = []
    seen: set = set()
    for e in entries:
        if e["media_type"] not in ("show", "anime"):
            continue
        key = e["series_title"] or e["title"]
        if key not in seen:
            seen.add(key)
            series_keys.append(key)

    # Collect eligible candidates from both pools; pick the strongest one. The
    # score is the rewatch intensity (play count for movies, episode-replays for
    # series) so the most-rewatched thing wins regardless of media type.
    candidates: list[tuple[int, dict]] = []

    for title, count in movie_counter.most_common(10):
        if count < 3 or _titled_recently_covered(title, asked_subjects):
            continue
        sample = next(
            e for e in entries
            if e["media_type"] not in ("music", "show", "anime")
            and (e["series_title"] or e["title"]) == title
        )
        candidates.append((count, {
            "type": "rewatch",
            "title": title,
            "count": count,
            "media_type": sample["media_type"],
            "genres": sample.get("genres", ""),
            "is_series": False,
        }))

    for key in series_keys:
        prog = compute_watch_progress(entries, key)
        if not prog:
            continue
        # NOT total_plays - distinct_episodes: that counted an episode logged
        # once partially and once finished as a replay, and counted four
        # abandoned starts of episode 1 as three replays.
        replays = prog["replays"]
        if replays < 3 or _series_recently_covered(key, entries, asked_subjects):
            continue
        sample = next(
            e for e in entries
            if e["media_type"] in ("show", "anime")
            and (e["series_title"] or e["title"]) == key
        )
        candidates.append((replays, {
            "type": "rewatch",
            "title": key,
            "count": prog["total_plays"],   # raw rows, for context only
            "replays": replays,
            "media_type": sample["media_type"],
            "genres": sample.get("genres", ""),
            "is_series": True,
        }))

    if not candidates:
        return None
    candidates.sort(key=lambda c: c[0], reverse=True)
    return candidates[0][1]


def detect_track_obsession(user_id: int,
                           asked_tracks: set | None = None) -> Optional[dict]:
    """A single SONG played far more than the rest — surfaced at song
    granularity, not collapsed to the artist.

    Pass 57: unlike the other detectors this runs a SQL aggregate over
    the user's FULL music history, not the shared 5000-row in-memory
    window. Spotify libraries blow past 5000 plays fast, so a long-tail
    favourite played hundreds of times over years would be undercounted
    (or invisible) in the windowed view.

    Rotation: once the curator has asked "why this song on repeat?", the answer
    doesn't change because the play count climbed higher — so we never re-ask the
    same track. ``asked_tracks`` holds the songs already surfaced; we pull the
    top obsessions and return the first one NOT yet asked about, rotating to the
    next-most-played fresh track each time the trigger fires.

    Returns a hybrid payload: the obsession track + its play count, AND
    the artist's total across all their songs — so the message can pivot
    between "this song specifically" and "this artist generally".
    """
    asked = asked_tracks or set()
    from sqlalchemy import func as _func
    with get_db_session() as db:
        rows = (
            db.query(
                WatchHistoryEntry.title,
                WatchHistoryEntry.series_title,
                _func.count(WatchHistoryEntry.id).label("plays"),
            )
            .filter(
                WatchHistoryEntry.user_id == user_id,
                WatchHistoryEntry.media_type == "music",
                WatchHistoryEntry.title.isnot(None),
            )
            .group_by(WatchHistoryEntry.title, WatchHistoryEntry.series_title)
            .having(_func.count(WatchHistoryEntry.id) >= _TRACK_OBSESSION_THRESHOLD)
            .order_by(_func.count(WatchHistoryEntry.id).desc())
            .limit(25)
            .all()
        )
        if not rows:
            return None
        # First track we haven't already asked about — rotate past the ones we
        # have. If every top obsession has been covered, fire nothing (another
        # trigger gets its turn).
        row = next((r for r in rows if normalize_title(r.title) not in asked), None)
        if row is None:
            return None
        # Artist total across ALL their tracks — the hybrid context that
        # lets the message say "you play this artist a lot, but THIS song
        # is N of those plays".
        artist_total = row.plays
        if row.series_title:
            artist_total = (
                db.query(_func.count(WatchHistoryEntry.id))
                .filter(
                    WatchHistoryEntry.user_id == user_id,
                    WatchHistoryEntry.media_type == "music",
                    WatchHistoryEntry.series_title == row.series_title,
                )
                .scalar()
            ) or row.plays
    return {
        "type": "track_obsession",
        "track": row.title,
        "artist": row.series_title or "an unknown artist",
        "track_plays": row.plays,
        "artist_total": artist_total,
    }


def detect_genre_absence(entries: list[dict], now: datetime,
                         asked_subjects: dict | None = None,
                         digest: dict | None = None) -> Optional[dict]:
    """A genre the user played steadily - 10+ plays from 3+ artists or
    titles before the last 30 days - with nothing of it since, while its own
    kind of media went on (a quiet source is no absence: Electronic "silent
    for thirty days" after six weeks without one music play, 2026-11-14).

    Compared by family (services/genre_families): techno all month left
    "Electronic" silent by name, and "Latin" with 3 plays was a loved genre
    gone (2026-11). The facts name what carried it, the last play and what
    played instead, so the message has something to say besides a guess.
    With the play digest (services/play_digest) the totals are the whole
    history's, not the 120 days loaded."""
    if not entries:
        return None
    cutoff = now - timedelta(days=30)
    total: Counter = Counter()
    subjects: dict = {}               # family -> Counter(subject)
    last: dict = {}                   # family -> newest play before the window
    kinds: dict = {}                  # family -> media types that carried it
    recent_keys: set = set()
    recent_kinds: set = set()
    recent_mix: Counter = Counter()   # (kind, family) played in the window
    recent_subjects: set = set()
    for e in entries:
        t = e.get("viewed_at")
        if not t:
            continue
        kind = e.get("media_type") or ""
        keys = genre_keys(e.get("genres"))
        if t >= cutoff:
            recent_kinds.add(kind)
            recent_keys |= keys
            recent_subjects.add(_subject_of(e))
            for k in keys:
                recent_mix[(kind, k)] += 1
            continue
        for k in keys:
            total[k] += 1
            subjects.setdefault(k, Counter())[_subject_of(e)] += 1
            last[k] = max(last.get(k, t), t)
            kinds.setdefault(k, set()).add(kind)

    fams = {k: {"plays": n, "subjects": len(subjects[k]), "top": subjects[k].most_common(3),
                "last": last[k], "kinds": kinds[k]} for k, n in total.items()}
    if digest and digest.get("families"):
        fams = {k: {"plays": f["plays"], "subjects": f["subjects"], "top": f["top"],
                    "last": datetime.fromisoformat(f["last"]), "kinds": set(f["kinds"])}
                for k, f in digest["families"].items()}
    for genre, f in sorted(fams.items(), key=lambda kv: kv[1]["plays"], reverse=True)[:5]:
        n = f["plays"]
        if genre in recent_keys or n < 10 or f["subjects"] < 3:
            continue
        if not f["kinds"] & recent_kinds:
            continue
        # Its artists still playing under other tags is no gap: a language
        # tag with tens of thousands of plays was "gone" while its top artists played on
        # (an older source tagged them so, 2026-12-03).
        if any(s in recent_subjects for s, _c in f["top"]):
            continue
        if _subject_asked(asked_subjects, "genre_absence", genre, days=60, now=now):
            continue
        top = ", ".join(f"{s} ({c})" for s, c in f["top"])
        instead = [k for (kd, k), _c in recent_mix.most_common() if kd in f["kinds"]][:2]
        facts = [f"{n} plays of {genre} from {f['subjects']} artists or titles, most of them: {top}",
                 f"the last one on {_on(f['last'], now)}, nothing of it since"]
        if instead:
            facts.append("what they played since instead: " + ", ".join(instead))
        return {
            "type": "genre_absence",
            "genre": genre,
            "total_watched": n,
            "days_absent": (now - f["last"]).days,
            "facts": facts,
        }
    return None


def detect_low_completion(entries: list[dict], now: datetime,
                          asked_subjects: dict | None = None) -> Optional[dict]:
    """Two or more shows or films started and left: a series with one or
    two episodes, or a film stopped before 30%, last played 14 to 90 days
    ago and not picked up since. Read per row, one episode stopped early
    made a long run "dropped", and the same three anime came back in every
    message (2026-09/10); a title asked about stays out for 90 days."""
    lo, hi = now - timedelta(days=90), now - timedelta(days=14)
    by_title: dict = {}
    for e in entries:
        if e["media_type"] not in ("show", "anime", "movie") or not e["viewed_at"]:
            continue
        by_title.setdefault((_subject_of(e), e["media_type"]), []).append(e)
    def _since(title: str, after) -> str:
        # "nineteen days of nothing" reads true only if other things were watched
        others = {_subject_of(r) for r in entries if r["viewed_at"] and r["viewed_at"] > after
                  and r["media_type"] in ("show", "anime", "movie") and _subject_of(r) != title}
        return (f"; since then {len(others)} other shows or films watched" if others
                else "; nothing else watched since either")

    dropped = []
    for (title, kind), rows in by_title.items():
        newest = max(r["viewed_at"] for r in rows)
        if not lo <= newest <= hi:
            continue
        if _subject_asked(asked_subjects, "low_completion", title, days=90, now=now):
            continue
        if kind == "movie":
            rate = max(_completion_rate(r) for r in rows)
            if rate >= 0.3:
                continue
            fact = (f"\"{title}\" (film): stopped at {round(rate * 100)}%, on {_on(newest, now)}"
                    + _since(title, newest))
        else:
            episodes = {(r.get("season"), r.get("episode")) for r in rows}
            if len(episodes) > 2:
                continue
            fact = (f"\"{title}\" ({kind}): {len(episodes)} episode{'s' if len(episodes) != 1 else ''} "
                    f"watched, the last on {_on(newest, now)}" + _since(title, newest))
        dropped.append((newest, {"title": title, "media_type": kind}, fact))
    if len(dropped) < 2:
        return None
    dropped.sort(key=lambda d: d[0], reverse=True)
    return {
        "type": "low_completion",
        "dropped": [d[1] for d in dropped[:3]],
        "count": len(dropped),
        "facts": [d[2] for d in dropped[:3]],
    }


def detect_history_deep_dive(entries: list[dict], now: datetime,
                             asked_subjects: dict | None = None, rng=random,
                             digest: dict | None = None) -> Optional[dict]:
    """Something the user was into more than 60 days ago and has not played
    since: an artist with five or more plays then, a series with three or
    more episodes, a film they finished. The facts say how much and when,
    so the message asks about that stretch instead of "do you still think
    about it?" over a single old play (2026-11).

    Skips subjects already reflected on (series gated by progress, movies/music
    one-and-done) so the curator rotates to fresh memories instead of dredging
    up the same title. With the play digest (services/play_digest) the
    stretches come from the whole history: "N plays from 2021-02 to
    2022-11, most in 2022-05", not just what the 120 days loaded hold."""
    cutoff = now - timedelta(days=60)
    played_since: set = set()
    then: dict = {}                   # (subject, kind) -> rows before the cutoff
    for e in entries:
        t = e["viewed_at"]
        if not t:
            continue
        key = (_subject_of(e), e["media_type"])
        if t >= cutoff:
            played_since.add(key)
        else:
            then.setdefault(key, []).append(e)

    def _covered(subject: str, kind: str) -> bool:
        if kind in ("show", "anime"):
            return _series_recently_covered(subject, entries, asked_subjects)
        return _titled_recently_covered(subject, asked_subjects)

    if digest and digest.get("phases"):
        # Over the whole history a stretch has ended after half a year: an
        # artist played for ten years and paused for two months has not
        # been left (2026-12-03, the bench's first pass).
        ended = now - timedelta(days=PHASE_ENDED_DAYS)
        phases = [ph for ph in digest["phases"]
                  if (ph["subject"], ph["kind"]) not in played_since
                  and datetime.fromisoformat(ph["last"]) < ended
                  and not _covered(ph["subject"], ph["kind"])]
        if phases:
            ph = rng.choice(phases[:20])
            last = datetime.fromisoformat(ph["last"])
            span = f"{ph['first']} to {ph['until']}" if ph["first"] != ph["until"] else f"in {ph['first']}"
            if ph["kind"] == "music":
                fact = f"{ph['plays']} plays {span}" + (
                    f", most in {ph['peak']} ({ph['peak_plays']})" if ph["first"] != ph["until"] else "")
            elif ph["kind"] == "movie":
                fact = f"watched {ph['plays']} time{'s' if ph['plays'] != 1 else ''}, the last on {last:%Y-%m-%d}"
            else:
                fact = f"{ph['episodes']} episodes {span}"
            return {
                "type": "history_deep_dive",
                "title": ph["subject"],
                "media_type": ph["kind"],
                "viewed_at": ph["last"],
                "genres": "",
                "facts": [fact, f"nothing of it since ({(now - last).days} days)"],
            }

    pool = []
    for (subject, kind), rows in then.items():
        if not subject or (subject, kind) in played_since:
            continue
        if kind == "music":
            enough = len(rows) >= 5
        elif kind in ("show", "anime"):
            enough = len({(r.get("season"), r.get("episode")) for r in rows}) >= 3
        else:
            enough = any(r.get("completed") or _completion_rate(r) >= 0.9 for r in rows)
        if enough and not _covered(subject, kind):
            pool.append((len(rows), subject, kind, rows))
    if not pool:
        return None
    pool.sort(key=lambda p: p[0], reverse=True)
    _n, subject, kind, rows = rng.choice(pool[:20])
    first = min(r["viewed_at"] for r in rows)
    newest = max(r["viewed_at"] for r in rows)
    unit = {"music": "plays", "movie": "views"}.get(kind, "episodes")
    count = (len({(r.get("season"), r.get("episode")) for r in rows})
             if kind in ("show", "anime") else len(rows))
    span = (f"{count} {unit} between {first:%Y-%m-%d} and {newest:%Y-%m-%d}"
            if (newest - first).days >= 1 else f"{count} {unit} on {first:%Y-%m-%d}")
    genres = next((r.get("genres") for r in rows if r.get("genres")), "")
    return {
        "type": "history_deep_dive",
        "title": subject,
        "media_type": kind,
        "viewed_at": newest.isoformat(),
        "genres": genres or "",
        "facts": [span, f"nothing of it since ({(now - newest).days} days)"],
    }


def detect_new_genre(entries: list[dict], now: datetime,
                     asked_subjects: dict | None = None,
                     digest: dict | None = None) -> Optional[dict]:
    """A genre family three or more different artists or titles brought
    into the last 30 days, with no play of it in the 90 days before.

    By leaf tag and by plays, four plays of one album were a "new genre"
    nearly every day ("rock (indie / alternative)" in a library full of
    rock), and the model got no titles: it invented one or wrote
    "[INSERT TITLE]" (2026-11). Now by family (services/genre_families),
    by distinct subjects, and the facts name them."""
    cutoff_recent = now - timedelta(days=30)
    cutoff_prior_start = now - timedelta(days=120)
    recent: dict = {}                 # family -> Counter(subject)
    prior: set = set()
    for e in entries:
        t = e["viewed_at"]
        if not t or t < cutoff_prior_start:
            continue
        keys = genre_keys(e.get("genres"))
        if t >= cutoff_recent:
            for k in keys:
                recent.setdefault(k, Counter())[_subject_of(e)] += 1
        else:
            prior |= keys

    for genre, subjects in sorted(recent.items(), key=lambda kv: len(kv[1]), reverse=True):
        if genre in prior or len(subjects) < 3:
            continue
        if _subject_asked(asked_subjects, "new_genre", genre, days=90, now=now):
            continue
        top = ", ".join(f"{s} ({c})" for s, c in subjects.most_common(3))
        return {
            "type": "new_genre",
            "genre": genre,
            "count": sum(subjects.values()),
            "facts": [f"{len(subjects)} different artists or titles of {genre} in the last 30 days, "
                      f"none in the 90 days before",
                      f"played most: {top}"],
        }
    return _genre_return(entries, now, asked_subjects, digest)


_RETURN_QUIET_PLAYS = 12      # the eleven months before: about one play a month at most


def _genre_return(entries: list[dict], now: datetime, asked_subjects: dict | None,
                  digest: dict | None) -> Optional[dict]:
    """A genre tag that was big once and nearly silent for a year, played
    again this month (play_digest's ``dormant``): for a member who plays
    every family every month, the return is what reads as news."""
    dormant = (digest or {}).get("dormant") or {}
    if not dormant:
        return None
    recent: dict = {}
    for e in entries:
        if not e["viewed_at"] or e["viewed_at"] < now - timedelta(days=30):
            continue
        for leaf in {g.strip().lower() for g in (e.get("genres") or "").split(",")} - {""}:
            if leaf in dormant:
                recent.setdefault(leaf, Counter())[_subject_of(e)] += 1
    for tag, subjects in sorted(recent.items(), key=lambda kv: sum(kv[1].values()), reverse=True):
        n = sum(subjects.values())
        if n < 3 or _subject_asked(asked_subjects, "new_genre", tag, days=90, now=now):
            continue
        d = dormant[tag]
        if d["year"] - n > _RETURN_QUIET_PLAYS:
            continue                  # it never went quiet: 16 a month is no pause
        now_top = ", ".join(f"{s} ({c})" for s, c in subjects.most_common(3))
        before = ", ".join(d.get("top") or []) or "various"
        return {
            "type": "new_genre",
            "genre": tag,
            "comeback": True,
            "count": n,
            "facts": [f"{tag}: {n} plays in the last 30 days: {now_top}",
                      f"the year before that: {max(0, d['year'] - n)} plays",
                      f"earlier: {d['plays'] - d['year']} plays, most by {before}"],
        }
    return None


def detect_night_owl(entries: list[dict], now: datetime,
                     asked_subjects: dict | None = None,
                     zone: Optional[tzinfo] = None) -> Optional[dict]:
    """Plays between 1 and 5 at night, on the member's clock, on two or more
    of the last seven nights. One play at 04:00 UTC (05:00 in Berlin, a
    playlist running on) was enough before, and the message guessed at
    insomnia (2026-11/12). The facts give the nights, the hour and what
    played; what it means is the member's to say."""
    zone = zone or server_zone()
    cutoff = now - timedelta(days=7)
    nights: dict = {}                 # night (local date it began) -> its last play
    by_subject: dict = {}             # artist / series / film -> Counter(what played)
    rows: dict = {}                   # subject -> a row naming it
    for e in entries:
        t = e.get("last_viewed_at")
        if not t or t < cutoff:
            continue
        local = to_local(t, zone)
        if not 1 <= local.hour < 5:
            continue
        night = (local - timedelta(hours=5)).date()
        nights[night] = max(nights.get(night, local), local)
        # The subject is the artist or series: by track, the same artist came
        # back three mornings running, one song at a time.
        subject = _subject_of(e) or "something"
        title = e.get("title") or subject
        shown = f"{subject} – {title}" if e.get("media_type") == "music" and title != subject else title
        by_subject.setdefault(subject, Counter())[shown] += 1
        rows.setdefault(subject, e)
    if len(nights) < 2:
        return None
    ranked = sorted(by_subject.items(), key=lambda kv: sum(kv[1].values()), reverse=True)
    for subject, played in ranked:
        if _subject_asked(asked_subjects, "night_owl", subject, days=30, now=now):
            continue
        e = rows[subject]
        mt = e.get("media_type")
        last = nights[max(nights)]
        verb = "listening to" if mt == "music" else "watching"
        top = ", ".join(f"{d} ({c})" for d, c in played.most_common(3))
        return {
            "type": "night_owl",
            "trigger_type": "night_owl",
            "media_title": subject,
            "title": e.get("title") or subject,
            "artist": subject if mt == "music" else None,
            "media_type": mt,
            "context": f"Up late {verb} {subject}",
            "facts": [f"plays between 1 and 5 at night on {len(nights)} of the last 7 nights",
                      f"the most recent: {last:%A} at {last:%H:%M}",
                      f"played most then: {top}"],
        }
    return None


def detect_genre_rut(entries: list[dict], now: datetime,
                     asked_subjects: dict | None = None) -> Optional[dict]:
    """10+ items in the last 14 days, every single one from the exact same primary genre."""
    cutoff = now - timedelta(days=14)
    recent = [
        e for e in entries
        if e["viewed_at"] and e["viewed_at"] >= cutoff
        and e["media_type"] in ("show", "anime", "movie")
    ]
    if len(recent) < 10:
        return None

    genres_seen: set = set()
    subjects: Counter = Counter()
    for e in recent:
        primary = (e.get("genres") or "").split(",")[0].strip().lower()
        if primary:
            genres_seen.add(primary)
        subjects[_subject_of(e)] += 1

    # Ten episodes of one show are one title, not a run of a genre.
    if len(genres_seen) == 1 and len(subjects) >= 4:
        genre = next(iter(genres_seen))
        if _subject_asked(asked_subjects, "genre_rut", genre, days=30, now=now):
            return None
        return {
            "type": "genre_rut",
            "genre": genre,
            "count": len(subjects),
            "facts": [f"{len(subjects)} different titles in the last 14 days, all {genre}",
                      "most watched: " + ", ".join(f"{s} ({c})" for s, c in subjects.most_common(3))],
        }
    return None


def detect_attention_deficit(entries: list[dict], now: datetime,
                             asked_subjects: dict | None = None) -> Optional[dict]:
    """The last 4 distinct titles watched were all dropped at <15% completion."""
    # Only consider unique titles in recency order (entries are newest-first)
    seen: set = set()
    recent_4: list[dict] = []
    for e in entries:
        key = e["series_title"] or e["title"]
        if key not in seen and e["media_type"] in ("show", "anime", "movie"):
            seen.add(key)
            recent_4.append(e)
        if len(recent_4) == 4:
            break

    if len(recent_4) < 4:
        return None

    dropped = [e for e in recent_4 if _completion_rate(e) < 0.15]
    if len(dropped) == 4:
        titles = [e["series_title"] or e["title"] for e in dropped[:2]]
        if all(_subject_asked(asked_subjects, "attention_deficit", t, days=14, now=now) for t in titles):
            return None
        return {"type": "attention_deficit", "titles": titles,
                "facts": [f"\"{e['series_title'] or e['title']}\": stopped at "
                          f"{round(_completion_rate(e) * 100)}%, on {_on(e['viewed_at'], now)}"
                          for e in dropped]}
    return None


def detect_procrastinator(entries: list[dict], now: datetime,
                          asked_subjects: dict | None = None) -> Optional[dict]:
    """Series actively watched within the last 7 days but started 90+ days ago, <20 episodes total."""
    by_series: dict = {}
    for e in entries:
        if e["media_type"] not in ("show", "anime"):
            continue
        key = e["series_title"] or e["title"]
        by_series.setdefault(key, []).append(e)

    for series, eps in by_series.items():
        if len(eps) < 3:
            continue
        times = [e["viewed_at"] for e in eps if e["viewed_at"]]
        if not times:
            continue
        first_watch = min(times)
        last_watch  = max(times)
        still_active  = last_watch  >= now - timedelta(days=7)
        started_long  = first_watch <= now - timedelta(days=90)
        if still_active and started_long and len(eps) < 20:
            if _series_recently_covered(series, entries, asked_subjects):
                continue
            return {
                "type": "procrastinator",
                "series": series,
                "days": (last_watch - first_watch).days,
                "episodes": len(eps),
            }
    return None


def detect_guilty_pleasure(entries: list[dict], now: datetime,
                           asked_subjects: dict | None = None) -> Optional[dict]:
    """Completed something with an objectively terrible TMDB rating (<5.0) in the last 7 days.

    Dormant until WatchHistoryEntry gains a `rating` column populated from TMDB.
    """
    cutoff = now - timedelta(days=7)
    recent = [e for e in entries if e["viewed_at"] and e["viewed_at"] >= cutoff]
    for e in recent:
        rating = e.get("rating")
        if rating is not None and rating < 5.0 and _completion_rate(e) > 0.8:
            if _subject_asked(asked_subjects, "guilty_pleasure", e["series_title"] or e["title"], days=90, now=now):
                continue
            return {
                "type": "guilty_pleasure",
                "title": e["series_title"] or e["title"],
                "rating": rating,
                "media_type": e["media_type"],
            }
    return None


_MUSIC_PART = re.compile(r"^\d+ min of ")


def detect_last_night(entries: list[dict], now: datetime,
                      asked_subjects: dict | None = None,
                      zone: Optional[tzinfo] = None) -> Optional[dict]:
    """A morning line: between 05:00 and 11:00 local, what the user watched
    between 17:00 yesterday and 04:00 today, once per day. Series come with
    their sitting rhythm, films by title, music as minutes per artist. Timely
    or nothing: the message expires at local noon (see _expiry_for).

    "Local" is the member's own clock (``zone``, services/user_time), with
    the offset in force at each moment: the machine's current offset put a
    Berlin morning in UTC on a Docker install, and an hour off across DST."""
    zone = zone or server_zone()
    local_now = to_local(now, zone)
    if not (5 <= local_now.hour < 11):
        return None
    key = local_now.date().isoformat()
    if _subject_asked(asked_subjects, "last_night", key, days=1, now=now):
        return None
    start = to_utc(datetime.combine(local_now.date() - timedelta(days=1), _time(17, 0)), zone)
    end = to_utc(datetime.combine(local_now.date(), _time(4, 0)), zone)
    rows = [e for e in entries if e.get("viewed_at") and start <= e["viewed_at"] < end]
    if not rows:
        return None
    series: dict = {}
    films: list = []
    music: dict = {}
    for e in rows:
        mt = e.get("media_type")
        if mt in ("show", "anime"):
            series.setdefault(e.get("series_title") or e.get("title"), []).append(e)
        elif mt == "movie":
            if _completion_rate(e) >= 0.5 and e.get("title") not in films:
                films.append(e.get("title"))
        elif mt == "music":
            artist = e.get("series_title") or "Unknown"
            music[artist] = music.get(artist, 0) + (e.get("duration_ms") or 200_000)
    parts: list = []
    named: list = []                   # (title, category) per title part, in order
    first_series = None
    for name, eps in series.items():
        r = _viewing_rhythm(eps, end, window_days=1)
        if r["episodes"]:
            first_series = first_series or name
            parts.append(f"\"{name}\": {r['phrase']}")      # the phrase already counts the episodes
            named.append((name, eps[0].get("media_type")))
    for title in films[:2]:
        parts.append(f"the film \"{title}\"")
        named.append((title, "movie"))
    for artist, ms in sorted(music.items(), key=lambda kv: -kv[1])[:1]:
        mins = int(ms // 60_000)
        if mins >= 20:
            parts.append(f"{mins} min of {artist}")
    if not parts:
        return None
    last = max(rows, key=lambda e: e["viewed_at"])
    shown = parts[:4]
    return {
        "type": "last_night",
        "date": key,
        "weekday": local_now.strftime("%A"),
        "summary": "; ".join(shown),
        # How many things the line sums up, and how many are titles (series,
        # films; music minutes are not): the landing's one-tap verdict fits a
        # line about exactly one title only (followup_card).
        "parts": len(shown),
        "titles": sum(1 for p in shown if not _MUSIC_PART.match(p)),
        # The one title, when the line is about exactly one (post_watch.subject_of).
        **({"subject": named[0][0], "subject_type": named[0][1]}
           if len(shown) == 1 and len(named) == 1 else {}),
        "ended": to_local(last["viewed_at"], zone).strftime("%H:%M"),
        "series": first_series,
        "media_type": last.get("media_type"),
    }


# ── TRIGGER RUNNER ────────────────────────────────────────────────────────────

# Canonical list of proactive-message triggers with user-facing copy. Each
# trigger is independently togglable in Settings → Notifications. Order here
# matches priority in _run_all_triggers below.
#
# The labels and descriptions judge the work and the watching, never the
# person (curator_voice.WORK): "Attention deficit", "Procrastinator",
# "Guilty pleasures", "Genre rut", "Low completion" and "Night owl" graded the
# member, and the bell badge showed them on every message (UX audit
# 2026-11-08, L2). The internal type names stay - they key the stored
# messages, the cooldowns and every member's switches.
TRIGGER_TYPES: list[dict] = [
    {"type": "recommendation_followup", "label": "Recommendation follow-up",
     "description": "When you watch something from your Curatarr Recommended playlist, ask how it landed — your verdict feeds back with extra weight."},
    {"type": "last_night",        "label": "Morning line",
     "description": "A short line about last night's watching, delivered in the morning and gone by noon."},
    {"type": "rewatch",           "label": "Rewatch suggestions",
     "description": "When you've watched a title several times, surface a thought about coming back to it."},
    {"type": "binge_episode",     "label": "Binge detection",
     "description": "Notice and comment on heavy back-to-back episode watching."},
    {"type": "music_marathon",    "label": "Music marathon",
     "description": "Notice when you spent hours on one artist or album."},
    {"type": "track_obsession",   "label": "Song on repeat",
     "description": "Surface a single song you've played dozens or hundreds of times — at song level, not just the artist."},
    {"type": "series_completion", "label": "Series completion",
     "description": "Acknowledge when you finish an entire series."},
    {"type": "attention_deficit", "label": "Started, not finished",
     "description": "Notices when several new titles were started and left after an episode or two."},
    {"type": "procrastinator",    "label": "Waiting on your list",
     "description": "Brings back titles you started months ago and never finished."},
    {"type": "genre_rut",         "label": "Same lane lately",
     "description": "Notices when one genre has filled the last few weeks."},
    {"type": "guilty_pleasure",   "label": "Comfort picks",
     "description": "Titles you rated low but keep coming back to anyway."},
    {"type": "genre_absence",     "label": "Genre absence",
     "description": "Suggest a genre you used to love but haven't touched in a while."},
    {"type": "low_completion",    "label": "Left halfway",
     "description": "Notices when more than half of what you start stays unfinished."},
    {"type": "new_genre",         "label": "New genre discovery",
     "description": "Celebrate (or interrogate) when you start exploring a brand-new genre."},
    {"type": "night_owl",         "label": "Late-night viewing",
     "description": "A word about what you watch after midnight, once that is a habit."},
    {"type": "history_deep_dive", "label": "Deep-history reflection",
     "description": "Occasionally pull a memorable old play forward for reflection."},
]
TRIGGER_TYPE_NAMES: set[str] = {t["type"] for t in TRIGGER_TYPES}
# Messages the bell shows that no switch governs (the chat's keep outcome).
_OTHER_LABELS = {"protection_intent": "Keep request"}


def trigger_label(trigger_type: str, lang: str = "en") -> str:
    """The user-facing name of a message's trigger, for the bell badge: the
    Settings label, never the internal type - in the user's UI language
    (frontend/i18n bell.trigger.<type>, services/i18n), English as written
    here where the dictionary has none."""
    from src.services.i18n import dictionary
    key = f"bell.trigger.{trigger_type}"
    if lang != "en" and key in dictionary(lang):
        return dictionary(lang)[key]
    for t in TRIGGER_TYPES:
        if t["type"] == trigger_type:
            return t["label"]
    return _OTHER_LABELS.get(trigger_type) or (trigger_type or "").replace("_", " ").capitalize()


def get_disabled_triggers(user_id: int) -> set[str]:
    """Return the set of trigger types this user has switched off in Settings.

    Stored as JSON in app_state under the per-user key
    ``notif_disabled:user_id=<id>``. Empty / missing = all triggers enabled.
    An unreadable value counts as EVERY trigger disabled: it holds the
    user's opt-outs, and "unreadable" must not switch them all back on.
    Re-saving any toggle in Settings rewrites it cleanly.
    """
    from src.services.app_state import get_state
    raw = get_state(f"notif_disabled:user_id={user_id}")
    if not raw:
        return set()
    try:
        items = json.loads(raw)
    except (ValueError, TypeError):
        items = None
    if isinstance(items, list):
        return {str(x) for x in items if isinstance(x, str)}
    logger.warning("[proactive] notification preferences for user %s unreadable "
                   "- treating every trigger as disabled", user_id)
    return set(TRIGGER_TYPE_NAMES)


def set_disabled_triggers(user_id: int, disabled: set[str]) -> None:
    """Persist the set of disabled trigger types for ``user_id``."""
    from src.services.app_state import set_state
    # Drop unknown trigger names so a stale UI can't poison the storage.
    cleaned = sorted(t for t in disabled if t in TRIGGER_TYPE_NAMES)
    set_state(f"notif_disabled:user_id={user_id}", json.dumps(cleaned))


def detect_recommendation_followup(user_id: int,
                                   asked_subjects: dict | None = None) -> Optional[dict]:
    """The user watched something the curator put on their Curatarr-
    Recommended playlist (queued by plex_sync._process_rec_watch_hits).
    Returns the OLDEST hit not yet asked about.

    PEEKS, never consumes: de-dup comes from asked_subjects (the message we
    send indexes the title), so a failed LLM generation can't lose the hit;
    stale hits age out via the queue's 30-day prune. Feedback given in the
    follow-up thread is stored with elevated weight — this is the highest-
    value trigger, which is why it runs FIRST in the candidates list."""
    from src.services.app_state import get_state
    try:
        queue = json.loads(get_state(f"rec_watch_hits:user_id={user_id}") or "[]")
    except Exception as e:
        logger.warning("[proactive] rec_watch_hits for user %d unreadable - "
                       "no follow-up this pass: %s", user_id, e)
        return None
    asked = asked_subjects or {}
    asked_titles = asked.get("titles") or set()
    asked_series = asked.get("series") or {}
    for hit in queue:                      # oldest first
        title = hit.get("title") or ""
        n = normalize_title(title)
        if not n or n in asked_titles or n in asked_series:
            continue
        return {
            "type": "recommendation_followup",
            "trigger_type": "recommendation_followup",
            "title": title,
            "category": hit.get("category"),
            "rec_id": hit.get("rec_id"),
            "watched_at": hit.get("watched_at"),
        }
    return None


def _pick_trigger(hits: list, last_fired: dict, now: datetime, rng=random) -> Optional[dict]:
    """recommendation_followup wins outright; otherwise a weighted draw in
    which a type's weight grows with the days it has been quiet (1 + days,
    capped at 15; never fired = 15). The first detector in the list used to
    win every morning, so the same three patterns filled the bell for weeks."""
    if not hits:
        return None
    for ttype, result in hits:
        if ttype == "recommendation_followup":
            return result
    for ttype, result in hits:
        if ttype == "last_night":          # timely: worth nothing after noon
            return result
    weights = []
    for ttype, _r in hits:
        at = last_fired.get(ttype)
        days = 14 if at is None else min(14, max(0, (now - at).days))
        weights.append(1 + days)
    return rng.choices([r for _t, r in hits], weights=weights, k=1)[0]


def _run_all_triggers(entries: list[dict], now: datetime, user_id: int,
                      recently_fired: set[str],
                      disabled: set[str] | None = None,
                      asked_subjects: dict | None = None,
                      last_fired: dict | None = None,
                      rng=random, zone: Optional[tzinfo] = None,
                      digest: dict | None = None) -> Optional[dict]:
    """
    Run every trigger that is neither cooling down nor disabled by the user,
    then let _pick_trigger choose among the hits.

    Pass 57: ``user_id`` is now threaded through because
    ``detect_track_obsession`` runs its own SQL aggregate over the full
    history rather than the shared ``entries`` window.

    ``asked_subjects`` (tracks / titles / series we've already messaged about)
    is threaded into the subject-bearing detectors so they rotate to fresh
    subjects instead of repeating a song / series the user already answered on.
    """
    disabled = disabled or set()
    _tracks = (asked_subjects or {}).get("tracks")
    candidates = [
        # FIRST on purpose: the runner returns the first hit, and a watched-
        # recommendation follow-up (elevated-weight feedback) outranks
        # rewatch/binge chatter. The shared 1-day type cooldown paces it to
        # max one per day — deliberate; the hit queue holds the rest.
        ("recommendation_followup",
         lambda: detect_recommendation_followup(user_id, asked_subjects)),
        ("last_night",        lambda: detect_last_night(entries, now, asked_subjects, zone)),
        ("rewatch",           lambda: detect_rewatch(entries, asked_subjects)),
        ("track_obsession",   lambda: detect_track_obsession(user_id, _tracks)),
        ("binge_episode",     lambda: detect_binge(entries, now, asked_subjects)),
        ("music_marathon",    lambda: detect_music_marathon(entries, now, asked_subjects)),
        ("series_completion", lambda: detect_series_completion(entries, now, asked_subjects)),
        ("attention_deficit", lambda: detect_attention_deficit(entries, now, asked_subjects)),
        ("procrastinator",    lambda: detect_procrastinator(entries, now, asked_subjects)),
        ("genre_rut",         lambda: detect_genre_rut(entries, now, asked_subjects)),
        ("guilty_pleasure",   lambda: detect_guilty_pleasure(entries, now, asked_subjects)),
        ("genre_absence",     lambda: detect_genre_absence(entries, now, asked_subjects, digest)),
        ("low_completion",    lambda: detect_low_completion(entries, now, asked_subjects)),
        ("new_genre",         lambda: detect_new_genre(entries, now, asked_subjects, digest)),
        ("night_owl",         lambda: detect_night_owl(entries, now, asked_subjects, zone)),
        ("history_deep_dive", lambda: detect_history_deep_dive(entries, now, asked_subjects, rng, digest)),
    ]
    hits = []
    for ttype, fn in candidates:
        if ttype in recently_fired or ttype in disabled:
            continue
        try:
            result = fn()
        except Exception as e:  # noqa: BLE001 — one broken detector must not silence the bell
            logger.warning("[proactive] detector %s failed: %s", ttype, e)
            continue
        if result:
            hits.append((ttype, result))
    return _pick_trigger(hits, last_fired or {}, now, rng)


# ── SUBJECT MEMORY (don't repeat the same question) ───────────────────────────

# Subject-bearing trigger types and where their subject title lives in the
# trigger payload. Used to index what we've already asked about.
_SERIES_TRIGGER_TYPES = {"binge_episode", "series_completion", "procrastinator"}


def _handle_rewatch_deep_dive(td: dict, titles: set, series: dict) -> None:
    title = td.get("title")
    if not title:
        return
    if td.get("is_series") or td.get("media_type") in ("show", "anime"):
        series.setdefault(normalize_title(title), td.get("milestone"))
    else:
        titles.add(normalize_title(title))


def _handle_recommendation_followup(td: dict, titles: set, series: dict) -> None:
    # once asked about a recommended title, never re-ask it — the
    # detector peeks its queue and relies on THIS index for de-dup
    title = td.get("title")
    if not title:
        return
    if td.get("category") in ("show", "anime"):
        series.setdefault(normalize_title(title), None)
    else:
        titles.add(normalize_title(title))


def _load_asked_subjects(user_id: int, limit: int = 400) -> dict:
    """Index WHAT the curator has already asked this user about, from the
    proactive-message history, so generation rotates to fresh subjects.

      tracks  — normalized song titles (track_obsession): never re-ask a song.
      titles  — normalized movie / deep-dive titles: never re-ask (no progress).
      series  — normalized series key -> the progress ``milestone`` we asked at
                (or None for pre-milestone messages); re-ask only once advanced.
      subjects — "type:subject" -> created_at of the last message about it, for
                the pattern types (genre, night-owl title, dropped show, artist).

    Most-recent message wins (``setdefault`` over a newest-first scan), so the
    stored milestone reflects the last position we asked about.
    """
    with get_db_session() as db:
        rows = (
            db.query(ProactiveMessage.trigger_type, ProactiveMessage.trigger_data,
                     ProactiveMessage.created_at, ProactiveMessage.id)
            .filter(ProactiveMessage.user_id == user_id)
            .order_by(ProactiveMessage.created_at.desc())
            .limit(limit)
            .all()
        )
    return asked_index(rows)


def asked_index(rows) -> dict:
    """The asked-subjects index from (trigger_type, trigger_data, created_at,
    id) rows, newest first. Separate so the proactive bench can build it from
    a database copy as of an old message's time."""
    tracks: set = set()
    titles: set = set()
    series: dict = {}
    subjects: dict = {}      # "type:subject" -> when it was last the message (newest wins)
    ids: dict = {}           # any subject key -> message ids, newest first (earlier threads)

    for row in rows:
        ttype, tdata_raw = row[0], row[1]
        created = row[2] if len(row) > 2 else None
        mid = row[3] if len(row) > 3 else None
        try:
            td = json.loads(tdata_raw) if tdata_raw else {}
        except (ValueError, TypeError):
            continue

        if not isinstance(td, dict):
            continue

        for key in _subject_keys_of(ttype, td):
            subjects.setdefault(key, created)
        if mid is not None:
            for key in _all_subject_keys(ttype, td):
                ids.setdefault(key, []).append(mid)

        if ttype == "track_obsession" and td.get("track"):
            tracks.add(normalize_title(td["track"]))
            continue

        if ttype in ("rewatch", "history_deep_dive"):
            _handle_rewatch_deep_dive(td, titles, series)
            continue

        if ttype in _SERIES_TRIGGER_TYPES and td.get("series"):
            series.setdefault(normalize_title(td["series"]), td.get("milestone"))
            continue

        if ttype == "recommendation_followup":
            _handle_recommendation_followup(td, titles, series)
            continue

    return {"tracks": tracks, "titles": titles, "series": series, "subjects": subjects, "ids": ids}


def _series_key_of(trigger: dict) -> Optional[str]:
    """The series title a trigger is about, or None if it isn't a series subject."""
    if trigger["type"] in _SERIES_TRIGGER_TYPES:
        return trigger.get("series")
    if trigger["type"] in ("rewatch", "history_deep_dive"):
        if trigger.get("is_series") or trigger.get("media_type") in ("show", "anime"):
            return trigger.get("title")
    return None


# Sonarr season-statistics index, fetched once per generation run and cached
# briefly so a multi-user scheduler sweep reuses it.
_SONARR_INDEX_TTL_S = 300.0
_sonarr_index_cache: dict = {"at": None, "data": None}


def _sonarr_series_stats(s: dict) -> Optional[dict]:
    """Reduce a Sonarr series object to the per-season AIRED episode counts we
    need. Season 0 (specials) is excluded. Returns None if nothing usable."""
    per_season: dict = {}
    whole = 0
    for se in (s.get("seasons") or []):
        num = se.get("seasonNumber")
        if num is None or num < 1:
            continue
        st = se.get("statistics") or {}
        aired = st.get("episodeCount")
        if aired is None:
            aired = st.get("totalEpisodeCount") or 0
        per_season[int(num)] = int(aired or 0)
        whole += int(st.get("totalEpisodeCount") or aired or 0)
    if not per_season:
        return None
    return {
        "title": s.get("title"),
        "tvdb_id": s.get("tvdbId"),
        "series_type": s.get("seriesType"),
        "status": s.get("status"),
        "total_seasons": sum(1 for v in per_season.values() if v > 0),
        "total_episodes": sum(per_season.values()),
        # every episode Sonarr knows of, unmonitored seasons too: only
        # monitored ones count above, so a library holding season 1 of 6
        # showed a 24-episode series
        "series_episodes": max(whole, sum(per_season.values())),
        "per_season": per_season,
    }


async def _get_sonarr_index() -> dict:
    """Build (and briefly cache) an index of Sonarr season statistics, keyed by
    tvdbId and by normalized title, for marrying with the Plex watch history.

    Returns ``{"by_tvdb": {id: stats}, "by_title": {norm: [stats]}}``. Empty on
    any failure (Sonarr down / unconfigured) — series progress then degrades to
    watch-data-only framing."""
    now_ts = datetime.utcnow()
    cached = _sonarr_index_cache
    if (cached["data"] is not None and cached["at"] is not None
            and (now_ts - cached["at"]).total_seconds() < _SONARR_INDEX_TTL_S):
        return cached["data"]

    index: dict = {"by_tvdb": {}, "by_title": {}}
    try:
        from src.services.arr_client import SonarrClient
        url, key = settings.SONARR_URL, settings.SONARR_API_KEY
        if url and key:
            client = SonarrClient(url, key)
            async with client:
                series = await client.get_series()
            for s in (series or []):
                stats = _sonarr_series_stats(s)
                if not stats:
                    continue
                tv = s.get("tvdbId")
                if tv:
                    index["by_tvdb"][int(tv)] = stats
                nt = normalize_title(s.get("title"))
                if nt:
                    index["by_title"].setdefault(nt, []).append(stats)
            logger.debug("[proactive] Sonarr index: %d series by tvdb",
                         len(index["by_tvdb"]))
    except Exception as e:
        from src.services.enrichment_state import log_topup_failure
        log_topup_failure(logger, "[proactive] Sonarr index", "series", e)
    _sonarr_index_cache.update(at=now_ts, data=index)
    return index


def _resolve_sonarr_stats(sonarr_index: dict | None, tvdb_id,
                          series_title: str, media_type: str) -> Optional[dict]:
    """Match a watched series to its Sonarr stats.

    Title-first: Plex and Sonarr both name series from TVDB metadata, so titles
    align in practice — whereas ``MediaIdentity.tvdb_id`` has proven NOT to be
    Sonarr's ``tvdbId`` (different id namespace), so using it as the primary key
    silently mismatched. Collisions on a normalized title (Death Note 2006 anime
    vs the 2015 live-action) are disambiguated by anime-vs-show. tvdbId is kept
    only as a last-resort fallback for genuinely renamed / translated titles."""
    if not sonarr_index:
        return None
    cands = (sonarr_index.get("by_title") or {}).get(normalize_title(series_title)) or []
    if len(cands) == 1:
        return cands[0]
    if len(cands) > 1:
        for st in cands:
            cat = "anime" if st.get("series_type") == "anime" else "show"
            if cat == media_type:
                return st
        return cands[0]
    # No title match — fall back to tvdbId (renamed/translated titles only).
    if tvdb_id:
        try:
            return (sonarr_index.get("by_tvdb") or {}).get(int(tvdb_id))
        except (TypeError, ValueError):
            return None
    return None


def _attach_series_progress(trigger: dict, user_id: int,
                            sonarr_index: dict | None = None) -> None:
    """For series-bearing triggers, resolve full progress and stamp the trigger
    with a human ``phrase``, the ``milestone`` (persisted in trigger_data for
    future de-dup) and ``finished`` — so the prompt frames to the user's actual
    position instead of assuming an ending.

    Progress is computed from the user's COMPLETE history for this series via a
    single targeted query — NOT the in-memory 5000-row window. For a music-heavy
    user that window is dominated by Spotify plays and holds only the latest
    episode or two of any series, which would mislabel "finished season 1, now in
    season 2" as "only watched one episode". Season/episode totals come from the
    Sonarr index (matched by tvdbId via MediaIdentity, title fallback)."""
    series_key = _series_key_of(trigger)
    if not series_key:
        return
    mt = trigger.get("media_type") or "show"
    try:
        from sqlalchemy import or_ as _or, and_ as _and
        from src.database.models import MediaIdentity
        tvdb_id = None
        with get_db_session() as db:
            rows = (
                db.query(WatchHistoryEntry)
                .filter(
                    WatchHistoryEntry.user_id == user_id,
                    WatchHistoryEntry.media_type.in_(("show", "anime")),
                    _or(
                        WatchHistoryEntry.series_title == series_key,
                        _and(
                            WatchHistoryEntry.series_title.is_(None),
                            WatchHistoryEntry.title == series_key,
                        ),
                    ),
                )
                .all()
            )
            # Materialise to plain dicts WHILE the session is open — the rows are
            # detached once the `with` closes.
            full = _to_dicts(rows)
            mi = (
                db.query(MediaIdentity.tvdb_id)
                .filter(
                    MediaIdentity.title == series_key,
                    MediaIdentity.media_type == mt,
                )
                .first()
            )
            if mi:
                tvdb_id = mi[0]
        sonarr_stats = _resolve_sonarr_stats(sonarr_index, tvdb_id, series_key, mt)
        prog = get_series_progress(
            full, series_key, mt, sonarr=sonarr_stats, now=datetime.utcnow(),
        )
    except Exception as e:
        logger.warning("[proactive] progress attach failed for %r: %s", series_key, e,
                       exc_info=True)
        return
    if not prog:
        return
    trigger["progress_phrase"] = prog["phrase"]
    trigger["milestone"] = progress_milestone(prog)
    trigger["finished"] = prog["finished"]
    if prog.get("total_episodes"):
        trigger["episodes_total"] = prog["total_episodes"]
    if prog.get("furthest_season") is not None:
        trigger["furthest_season"] = prog["furthest_season"]
    if prog.get("furthest_episode") is not None:
        trigger["furthest_episode"] = prog["furthest_episode"]


def long_view_target(trigger: dict) -> Optional[tuple[str, str]]:
    """(media type, subject) of the one artist, series or film a message is
    about, for its long-view line; None when it is about several things or
    already carries the long view (history)."""
    t = trigger.get("type")
    if t in ("track_obsession", "music_marathon") and trigger.get("artist"):
        return "music", trigger["artist"]
    if t == "night_owl" and trigger.get("media_title"):
        return trigger.get("media_type") or "music", trigger["media_title"]
    if t in _SERIES_TRIGGER_TYPES and trigger.get("series"):
        return trigger.get("media_type") or "show", trigger["series"]
    if t in ("rewatch", "guilty_pleasure", "recommendation_followup") and trigger.get("title"):
        kind = trigger.get("media_type") or trigger.get("category") or "movie"
        return ("show" if kind == "series" else kind), trigger["title"]
    return None


def _mark_asked(asked_subjects: dict, trigger: dict) -> None:
    """Record a just-generated subject in the in-memory index so the NEXT slot in
    the same generation run doesn't pick it again."""
    t = trigger["type"]
    for key in _subject_keys_of(t, trigger):
        asked_subjects.setdefault("subjects", {})[key] = datetime.utcnow()
    if t == "track_obsession":
        if trigger.get("track"):
            asked_subjects["tracks"].add(normalize_title(trigger["track"]))
        return
    series_key = _series_key_of(trigger)
    if series_key:
        asked_subjects["series"][normalize_title(series_key)] = trigger.get("milestone")
    elif t in ("rewatch", "history_deep_dive") and trigger.get("title"):
        asked_subjects["titles"].add(normalize_title(trigger["title"]))


# ── MESSAGE GENERATION ────────────────────────────────────────────────────────

# ── REGISTERS ────────────────────────────────────────────────────────────────
# One curator, several registers. Every message used to be "provocative,
# teasing, confrontational" plus a random "No filter." suffix — one voice on
# loop (owner, 2026-09-22: "sehr statisch"). The register is drawn per
# message by weight, never the same twice in a row, and persisted in
# trigger_data so the next generation run knows what the last voice was.
_REGISTERS: list[tuple[str, int, str]] = [
    ("provocative", 3, "Register: pointed and a little teasing, a challenge they will want to answer. Don't hold back."),
    ("curious", 3, "Register: genuinely curious. Ask like someone who wants to know; no edge, no verdict."),
    ("dry", 2, "Register: dry and laconic. One understated observation; let the fact do the work."),
    ("warm", 2, "Register: warm. Notice it kindly, like a friend who pays attention; no teasing."),
    ("analytic", 2, "Register: analytic. Connect it to a pattern in their taste; precise, no judgement."),
]
_REGISTER_LINES = {name: line for name, _w, line in _REGISTERS}


def _pick_register(previous: str | None = None, rng=random, allowed=None) -> str:
    """``allowed``: the registers the user's voice may draw
    (curator_voice.REGISTERS); None = all of them."""
    pool = [(n, w) for n, w, _l in _REGISTERS if allowed is None or n in allowed]
    pick = rng.choices([n for n, _w in pool], weights=[w for _n, w in pool], k=1)[0]
    rest = [(n, w) for n, w in pool if n != previous]
    if pick == previous and rest:
        pick = rng.choices([n for n, _w in rest], weights=[w for _n, w in rest], k=1)[0]
    return pick


def _register_line(trigger: dict) -> str:
    return _REGISTER_LINES.get(trigger.get("register") or "", _REGISTER_LINES["curious"])


def _register_of(tdata_raw) -> Optional[str]:
    """The register stored in a message's trigger_data, or None."""
    try:
        td = json.loads(tdata_raw) if tdata_raw else {}
    except (ValueError, TypeError):
        return None
    return td.get("register") if isinstance(td, dict) else None


def _expiry_for(trigger: dict, now: datetime, zone: Optional[tzinfo] = None) -> datetime:
    """A week for most nudges; a morning line is worth nothing after the
    member's local noon, so it retires then (at least half an hour from now)."""
    if trigger.get("type") == "last_night":
        zone = zone or server_zone()
        noon = to_utc(datetime.combine(to_local(now, zone).date(), _time(12, 0)), zone)
        return noon if noon > now + timedelta(minutes=30) else now + timedelta(hours=1)
    # A week is the whole shelf life: a nudge about last weekend's binge is
    # stale by the next one, and the same trigger re-fires after the cooldown.
    return now + timedelta(days=7)


def _prior_block(trigger: dict) -> str:
    """The user's own words from an earlier thread on this subject, for the
    prompt: the next message builds on the answer instead of asking again."""
    p = trigger.get("prior") or {}
    if not p.get("answer"):
        return ""
    block = (f"\nEARLIER EXCHANGE about this ({p.get('when', 'earlier')}): you wrote \"{p.get('asked', '')[:200]}\" "
             f"and they answered \"{p['answer'][:300]}\"")
    if p.get("reply"):
        block += f"; you replied \"{p['reply'][:160]}\""
    block += ". Build on what they said — refer to it, never ask the same thing again.\n"
    return block


def _compose_prompt(trigger: dict, taste_blurb: str) -> Optional[str]:
    """The user-turn prompt for one trigger: the facts, the ask, the subject
    rule, the register, and the earlier exchange if there is one. Sync and
    pure so the tests can read what the model would be asked."""
    t = trigger["type"]
    taste = f"\nUSER TASTE CONTEXT:\n{taste_blurb[:400]}" if taste_blurb else ""

    # Series-progress framing. When the trigger carries a progress phrase
    # (attached by ``_attach_series_progress``), hand it to the LLM so it asks
    # about the user's ACTUAL position instead of assuming they reached the end.
    prog_phrase = trigger.get("progress_phrase")
    prog_line = (
        f"\nIMPORTANT — where the user actually is in this series: {prog_phrase}. "
        f"Only ask about the ending, their final verdict, or a rewatch if they have "
        f"FINISHED it; otherwise ask about their current point, never the ending.\n"
    ) if prog_phrase else ""

    if t == "recommendation_followup":
        prompt = (
            f"You put \"{trigger['title']}\" ({trigger.get('category', 'title')}) on the "
            f"user's Curatarr Recommended playlist — and they actually watched into it."
            f"{taste}\n\n"
            f"Write ONE short message (max 2 sentences): you recommended it, they tried "
            f"it — ask how it landed. Invite a real verdict, good or bad."
        )

    elif t == "last_night":
        prompt = (
            f"It is {trigger.get('weekday', 'this')} morning. Last night the user watched: "
            f"{trigger['summary']}; the last play ended at {trigger.get('ended', 'late')}.{taste}\n\n"
            f"Write ONE short morning line (max 2 sentences) about last night specifically: "
            f"an observation or a question, no recap of everything, name one title."
        )

    elif t == "binge_episode":
        _how = trigger.get("rhythm") or f"{trigger['count']} episodes in one sitting"
        prompt = (
            f"The user just watched {trigger['count']} episodes of \"{trigger['series']}\" "
            f"in one sitting: {_how}.{taste}{prog_line}\n\n"
            f"Write a single short message (max 2 sentences). "
            f"Ask something specific about the show or their reaction. Reference their taste if relevant."
        )

    elif t == "music_marathon":
        prompt = (
            f"The user just listened to {trigger['hours']}h of {trigger['artist']} non-stop.{taste}\n\n"
            # Was "Ask what's going on — mood, obsession, nostalgia?": it asked
            # for the diagnosis ("a physiological dependency", 2026-07).
            f"Write ONE short message. Ask about the artist or the record itself."
        )

    elif t == "series_completion":
        _how = trigger.get("rhythm") or "over the last two days"
        prompt = (
            f"The user got through {trigger['episodes_watched']} episodes of "
            f"\"{trigger['series']}\" in the last two days: {_how}.{taste}{prog_line}\n\n"
            f"Write a short message about THAT pace: repeat the rhythm as given and "
            f"call it a binge only if it says 'in one sitting'. Ask if they finished it or just "
            f"cleared their evenings. Max 2 sentences."
        )

    elif t == "rewatch":
        if trigger.get("is_series"):
            # Series: count is play count, not "times watched". Frame on the
            # genuine episode-replays so we never say "watched it 31 times".
            replays = trigger.get("replays", "several")
            prompt = (
                f"The user keeps going back to RE-watch episodes of "
                f"\"{trigger['title']}\" (a {trigger['media_type']}) — "
                f"{replays} episode-replays beyond a first watch.{taste}{prog_line}\n\n"
                f"Write one question about WHY this one specifically pulls "
                f"them back for repeat viewings — comfort, a character, a particular "
                f"scene or episode? Max 2 sentences."
            )
        else:
            prompt = (
                f"The user has watched \"{trigger['title']}\" {trigger['count']} times total. "
                f"It's a {trigger['media_type']}.{taste}\n\n"
                f"Write one question about WHY they keep coming back. "
                f"Is it comfort? A specific character? Nostalgia? Fan service? "
                f"Max 2 sentences."
            )

    elif t == "track_obsession":
        # Pass 57: hybrid framing — lead with the SONG, but hand the LLM
        # the artist total so it can pivot between "this track" and "this
        # artist". The whole point of this trigger is song-level detail,
        # so the prompt explicitly steers away from generic artist talk.
        _track  = trigger["track"]
        _artist = trigger["artist"]
        _tp     = trigger["track_plays"]
        _at     = trigger["artist_total"]
        _ctx = f"\"{_track}\" by {_artist} — played {_tp} times."
        if _at and _at > _tp:
            _ctx += (
                f" (You play {_artist} a lot — {_at} plays across all their songs — "
                f"but THIS one track is {_tp} of them.)"
            )
        prompt = (
            f"The user has a specific song on heavy repeat: {_ctx}{taste}\n\n"
            f"Write ONE short question about THIS SONG specifically — "
            f"not the artist in general. What is it about this exact track? A "
            f"mood it locks in, a memory attached to it, a hook they can't "
            f"shake? Max 2 sentences."
        )

    elif t == "genre_absence":
        prompt = (
            f"The user played a lot of {trigger['genre']} and nothing of it for "
            f"{trigger['days_absent']} days.{taste}\n\n"
            f"Write one short message: name the gap with one of the titles, and ask whether "
            f"they want it back or have moved on. Max 2 sentences."
        )

    elif t == "low_completion":
        dropped_titles = ", ".join(f"\"{d['title']}\"" for d in trigger["dropped"][:3])
        prompt = (
            f"The user started {trigger['count']} shows or films recently and left them early: "
            f"{dropped_titles}.{taste}\n\n"
            f"Write one question about one of them: what about it did not hold them, "
            f"or is it only paused? Max 2 sentences."
        )

    elif t == "history_deep_dive":
        ago = ""
        if trigger.get("viewed_at"):
            try:
                dt = datetime.fromisoformat(trigger["viewed_at"])
                days = (datetime.utcnow() - dt).days
                ago = f" about {days} days ago"
            except (ValueError, TypeError):
                pass
        prompt = (
            f"Looking back at the user's history: \"{trigger['title']}\" "
            f"({trigger['media_type']}, genres: {trigger['genres'] or 'unknown'}), last{ago}.{taste}{prog_line}\n\n"
            f"Write one short message about that stretch, saying when it was (the years "
            f"from the facts): ask what it was about it then, "
            f"or how it holds up now. Genuine interest, not a questionnaire. Max 2 sentences."
        )

    elif t == "new_genre" and trigger.get("comeback"):
        prompt = (
            f"{trigger['genre'].capitalize()} is back in the user's plays after a long "
            f"quiet stretch (see the facts).{taste}\n\n"
            f"Write a short message noticing the return with one of the titles, and ask "
            f"what brought them back to it. Max 2 sentences."
        )

    elif t == "new_genre":
        prompt = (
            f"{trigger['genre'].capitalize()} is new in the user's plays: it was not there in "
            f"the 90 days before this month.{taste}\n\n"
            f"Write a short message noticing it with one of the titles, and ask what drew "
            f"them to it. Max 2 sentences."
        )

    elif t == "night_owl":
        prompt = (
            f"The user has been up late with \"{trigger['media_title']}\" this week.{taste}\n\n"
            f"Write one short message about what they played at night, not about their "
            f"sleep or why they are awake. Max 2 sentences."
        )

    elif t == "genre_rut":
        prompt = (
            f"The user has watched {trigger['count']} different titles in the last two weeks, "
            f"all of them {trigger['genre']}.{taste}\n\n"
            f"Write a short message about the run: one title that stood out, or whether "
            f"they want something else next. Max 2 sentences."
        )

    elif t == "attention_deficit":
        prompt = (
            f"The user just started and immediately quit 4 different things in a row "
            f"(including {', '.join(trigger['titles'])}), barely making it past the 10-minute mark "
            f"on any of them.{taste}\n\n"
            f"Write a short message asking what put them off, about one of the titles. "
            f"Max 2 sentences."
        )

    elif t == "procrastinator":
        prompt = (
            f"The user has been dragging out watching \"{trigger['series']}\". "
            f"They started it {trigger['days']} days ago but have only managed to watch "
            f"{trigger['episodes']} episodes.{taste}{prog_line}\n\n"
            f"Write a short message. Why are they still on it after all this time — "
            f"is it worth finishing, or is it fine to drop it? Max 2 sentences."
        )

    elif t == "guilty_pleasure":
        prompt = (
            f"The user just watched \"{trigger['title']}\" all the way through, even though it has "
            f"a terrible global rating of {trigger['rating']}/10.{taste}\n\n"
            f"Write a short message. Hate-watching, a guilty pleasure, or does the rating "
            f"miss something? Max 2 sentences."
        )

    else:
        return None

    # NAME THE SUBJECT — appended to every trigger prompt. A message that only
    # gestures at a mood ("a bit of whimsical escapism?") is unanswerable: the
    # user asked "what exactly are we talking about?" and the follow-up chat
    # couldn't say either. The concrete entity is what makes the ping useful.
    prompt += (
        "\nIMPORTANT: NAME the specific title/artist/track this message is "
        "about, verbatim, inside the message itself — never allude to it "
        "only as a mood or category."
    )
    # THE FACTS - what the detector actually saw. Given only "new genre:
    # horrorcore, 5", the model filled in an artist or "[INSERT TITLE]" and
    # a reason ("a mid-life crisis"); with the plays in hand it has
    # something true to say (2026-12-03).
    if trigger.get("facts"):
        prompt += ("\nFACTS (all that is known):\n"
                   + "\n".join(f"- {f}" for f in trigger["facts"])
                   + "\nUse only these facts and the ones above; add no other titles, artists, "
                     "numbers or reasons.")
    prompt += _prior_block(trigger)
    prompt += "\n" + _register_line(trigger)
    return prompt


async def generate_proactive_message(
    trigger: dict, taste_blurb: str, lang_directive: str = "", voice: Optional[str] = None,
) -> Optional[str]:
    """Generate one personalised proactive message via the curator model.

    Pass 40: ``lang_directive`` is a 1-line string from
    ``llm_utils.language_directive(...)`` injected into the system
    prompt. Empty default keeps backwards compatibility for any internal
    callers that don't yet pass it. The prompt itself comes from
    ``_compose_prompt`` (register, earlier exchange, subject rule).
    """
    prompt = _compose_prompt(trigger, taste_blurb)
    if prompt is None:
        return None

    # Proactive messages use the big curator model — route the generation
    # through the curator gate so a scheduled message can't collide with a
    # user's chat on the single GPU (it queues for the slot like the rest).
    # BACKGROUND + interruptible (background_curator_call): queued behind
    # every chat turn, aborted and re-run when a user sends one mid-decode,
    # and only after the user has been quiet a moment.
    from src.services.llm_priority import background_curator_call

    async def _generate() -> Optional[str]:
        host = host_for("curator")
        for model in [settings.CURATOR_MODEL, settings.BASE_CURATOR_MODEL]:
            if not model:
                continue
            try:
                async with ollama_client(timeout=60) as client:
                    resp = await client.post(
                        f"{host.url}/api/chat",
                        json={
                            "model": model,
                            "messages": [
                                {"role": "system", "content": _build_system_prompt(
                                    lang_directive or "Respond in English.", voice
                                )},
                                {"role": "user", "content": prompt},
                            ],
                            "stream": False,
                            "keep_alive": CURATOR_KEEP_ALIVE,
                            **curator_options(temperature=0.85, num_predict=800, host=host),
                        },
                    )
                if resp.status_code == 200:
                    content = strip_think_tags(
                        resp.json().get("message", {}).get("content", "").strip()
                    )
                    if content:
                        return content
                    # Empty content — try the fallback model rather than store an empty message.
                    logger.debug("Proactive message empty response from %s, trying fallback", model)
                    continue
                # Any non-200 (404, 500, 502, 503, …) → try the next model.
                logger.debug("Proactive message HTTP %s from %s, trying fallback",
                             resp.status_code, model)
                continue
            except Exception as e:
                # Includes timeouts, connection errors — try the next model.
                logger.warning("Proactive message LLM failed (%s): %s", model, e)
        return None

    return await background_curator_call("proactive message", _generate, quiet_s=30.0)


# ── MAIN SCHEDULER FUNCTION ───────────────────────────────────────────────────

# Users whose generation is running right now. The boot-time run and the
# 30-minute interval job are separate entry points; both read the same
# cooldowns and asked-subject index before several slow LLM calls, so two
# overlapping runs could each add a full batch — on the same subjects. The
# check-and-add has no await between, so it is atomic on the event loop.
_GENERATING: set = set()


async def check_and_generate_messages(user_id: int) -> int:
    """
    Fill the unread message cache up to _CACHE_TARGET.
    Called by the background scheduler every 30 min.
    Returns number of new messages generated (0 when a run for this user is
    already in progress — that run fills the cache).
    """
    if user_id in _GENERATING:
        logger.info("[proactive] generation already running for user %d — skipped",
                    user_id)
        return 0
    _GENERATING.add(user_id)
    try:
        return await _generate_messages(user_id)
    finally:
        _GENERATING.discard(user_id)


async def _generate_messages(user_id: int) -> int:
    now = datetime.utcnow()

    def _load():
        from sqlalchemy import func as _func
        with get_db_session() as db:
            user_obj = db.query(User).filter(User.id == user_id, User.is_active == True).first()
            if not user_obj:
                return None

            # Count unread cached messages — don't generate more if cache is full
            unread_count = db.query(_func.count(ProactiveMessage.id)).filter(
                ProactiveMessage.user_id == user_id,
                ProactiveMessage.read == False,
                ProactiveMessage.trigger_type.notin_(NOT_A_MESSAGE),
            ).scalar()

            if unread_count >= _CACHE_TARGET:
                logger.debug("[proactive] Cache full (%d unread), skipping generation", unread_count)
                return None
            # The hourly cap was declared and never applied.
            last_hour = db.query(_func.count(ProactiveMessage.id)).filter(
                ProactiveMessage.user_id == user_id,
                ProactiveMessage.created_at >= now - timedelta(hours=1),
            ).scalar() or 0
            if last_hour >= _MAX_PER_HOUR:
                logger.debug("[proactive] %d message(s) in the last hour, skipping", last_hour)
                return None

            # Which trigger types fired recently (avoid same trigger repeating)?
            cooldown_cutoff = now - timedelta(days=_TRIGGER_COOLDOWN_DAYS)
            recent_triggers = {
                r[0]
                for r in db.query(ProactiveMessage.trigger_type)
                .filter(
                    ProactiveMessage.user_id == user_id,
                    ProactiveMessage.created_at >= cooldown_cutoff,
                )
                .all()
            }
            # When each type was last the message: the pick weights quiet types up.
            last_fired = {
                t: at
                for t, at in db.query(ProactiveMessage.trigger_type,
                                      _func.max(ProactiveMessage.created_at))
                .filter(ProactiveMessage.user_id == user_id)
                .group_by(ProactiveMessage.trigger_type)
                .all()
            }

            tv = db.query(TasteVectorEntry).filter(TasteVectorEntry.user_id == user_id).first()
            taste_blurb = (tv.summary_text or "") if tv else ""
            # The newest message's register, so the next one is not the same voice again.
            _newest = (db.query(ProactiveMessage.trigger_data)
                       .filter(ProactiveMessage.user_id == user_id)
                       .order_by(ProactiveMessage.created_at.desc()).first())
            prev_register = _register_of(_newest[0] if _newest else None)

            # ⚡ Bolt: Query specific columns instead of full ORM objects.
            # Instantiating 5000 WatchHistoryEntry objects adds significant overhead.
            # Fetching tuples reduces execution time by ~50%.
            cols = (WatchHistoryEntry.title, WatchHistoryEntry.series_title,
                    WatchHistoryEntry.media_type, WatchHistoryEntry.viewed_at,
                    WatchHistoryEntry.duration_ms, WatchHistoryEntry.view_offset_ms,
                    WatchHistoryEntry.completed, WatchHistoryEntry.season,
                    WatchHistoryEntry.episode, WatchHistoryEntry.genres)
            # Everything of the last 120 days, then older films and shows. The
            # newest 5000 rows reached back 57 days for a music listener and
            # held 32 videos (2026-12-03): "the 90 days before" was half
            # empty, so nearly every genre was new, and the video triggers
            # saw almost nothing. Newest first throughout.
            since = now - timedelta(days=_HISTORY_DAYS)
            recent_rows = (db.query(*cols)
                           .filter(WatchHistoryEntry.user_id == user_id,
                                   WatchHistoryEntry.viewed_at >= since)
                           .order_by(WatchHistoryEntry.viewed_at.desc())
                           .limit(_HISTORY_ROWS).all())
            older_video = (db.query(*cols)
                           .filter(WatchHistoryEntry.user_id == user_id,
                                   WatchHistoryEntry.viewed_at < since,
                                   WatchHistoryEntry.media_type.in_(("movie", "show", "anime")))
                           .order_by(WatchHistoryEntry.viewed_at.desc())
                           .limit(_OLDER_VIDEO_ROWS).all())
            entries = _to_dicts(list(recent_rows) + list(older_video))
        return (unread_count, recent_triggers, last_fired, taste_blurb,
                prev_register, entries, last_hour)

    loaded = await run_read(_load)
    if loaded is None:
        return 0
    (unread_count, recent_triggers, last_fired, taste_blurb,
     prev_register, entries, last_hour) = loaded

    if not entries:
        return 0

    # The user's curator voice: the system prompt's identity and which
    # registers the messages may draw (services/curator_voice).
    from src.services import curator_voice
    voice = await run_read(curator_voice.voice_for, user_id)

    # Read user's per-trigger notification preferences once before the loop.
    disabled_triggers = await run_read(get_disabled_triggers, user_id)
    if disabled_triggers:
        logger.debug("[proactive] User %d has %d trigger(s) disabled: %s",
                     user_id, len(disabled_triggers), sorted(disabled_triggers))

    # What have we already asked about? Index it so the generator rotates to
    # fresh subjects instead of repeating a song / series already answered.
    asked_subjects = await run_read(_load_asked_subjects, user_id)
    # The member's clock for the morning line and its noon expiry.
    zone = await run_read(user_zone_by_id, user_id)

    # Sonarr season/episode totals, fetched once per run (TTL-cached across the
    # scheduler sweep) and married with the Plex watch history for "season X of
    # Y" framing. Empty on any failure -> watch-data-only framing.
    sonarr_index = await _get_sonarr_index()

    # The long view (services/play_digest): rebuilt once a day from the
    # whole history, stored for the next runs. A failure costs the long
    # view, never the run.
    from src.services import play_digest
    try:
        digest = await run_read(play_digest.load, user_id, now)
        if digest.get("built") == now.isoformat(timespec="seconds"):
            await run_write(play_digest.save, user_id, digest)
    except Exception as e:  # noqa: BLE001 - the detectors fall back on the rows loaded
        logger.warning("[proactive] play digest failed for user %d: %s", user_id, e)
        digest = None

    slots = min(_CACHE_TARGET - unread_count, _MAX_PER_RUN, _MAX_PER_HOUR - last_hour)
    generated = 0

    for _ in range(slots):
        # The detectors read the DB (track_obsession's aggregate, the
        # recommendation queue in app_state): a worker, not the loop.
        trigger = await run_read(
            _run_all_triggers, entries, now, user_id,
            recently_fired=recent_triggers,
            disabled=disabled_triggers,
            asked_subjects=asked_subjects,
            last_fired=last_fired,
            zone=zone,
            digest=digest,
        )
        if not trigger:
            break
        # The long view of the one subject the message is about.
        target = long_view_target(trigger)
        if target:
            try:
                line = await run_read(play_digest.line_for, user_id, target[0], target[1], now)
            except Exception as e:  # noqa: BLE001 - the message goes out without it
                logger.debug("[proactive] long view failed: %s", e)
                line = None
            if line:
                trigger.setdefault("facts", []).append(f"long view of {target[1]}: {line}")

        # Frame series triggers to the user's actual position and stamp the
        # progress milestone (persisted in trigger_data for future de-dup).
        await run_read(_attach_series_progress, trigger, user_id, sonarr_index=sonarr_index)
        # One voice per message, never the same twice in a row; and the
        # user's earlier answer on this subject, when there is one.
        trigger["register"] = _pick_register(prev_register, allowed=curator_voice.REGISTERS[voice])
        prev_register = trigger["register"]
        try:
            trigger["prior"] = await run_read(_prior_exchange, user_id, trigger, asked_subjects)
        except Exception as e:  # noqa: BLE001 - the prior answer only flavours the nudge; None sends it without the callback
            logger.debug("[proactive] prior exchange lookup failed: %s", e)
            trigger["prior"] = None

        logger.info("[proactive] Trigger '%s' (%s) for user %d", trigger["type"], trigger["register"], user_id)
        # Pass 40: detect the user's chat language so the proactive nudge
        # arrives in the same language they've been writing in. Falls back
        # to English when no recent user chat exists.
        from src.services.llm_utils import detect_user_language, language_directive

        def _lang():
            with get_db_session() as _ld_db:
                return detect_user_language(user_id, _ld_db)

        lang = await run_read(_lang)
        directive = language_directive(lang)
        message = await generate_proactive_message(trigger, taste_blurb, lang_directive=directive,
                                                   voice=voice)
        if not message:
            recent_triggers.add(trigger["type"])
            continue

        def _save():
            with get_db_session() as db:
                db.add(ProactiveMessage(
                    user_id=user_id,
                    trigger_type=trigger["type"],
                    trigger_data=json.dumps(trigger, default=str),
                    message=message,
                    read=False,
                    created_at=now + timedelta(seconds=generated),
                    expires_at=_expiry_for(trigger, now, zone),
                ))
                db.commit()

        await run_write(_save)

        recent_triggers.add(trigger["type"])
        last_fired[trigger["type"]] = now
        _mark_asked(asked_subjects, trigger)
        generated += 1

    if generated:
        logger.info("[proactive] Generated %d messages for user %d", generated, user_id)
    return generated


# Old "orphaned Plex sections" lines from before Settings > Health: a library
# setting, never a conversation. Never shown, retired on the next read, and
# never counted against the unread cache (36 of them would have held it full
# and stopped every new message for the admin).
NOT_A_MESSAGE = ("orphan_sections",)


async def get_unread_messages(user_id: int, seen: bool = False,
                              skip_id: Optional[int] = None) -> dict:
    """
    Returns the next unread message and the total unread count.
    Only one message is surfaced at a time — the user reads or skips it,
    then the next one becomes visible. Skipping (mark_message_read) removes
    it from the queue; the same trigger type can re-fire after the cooldown.

    ``seen`` is True only when the user actually has the notification panel
    open. The bell badge polls this every minute in the background, and
    counting those polls as impressions retired every message after ~40
    minutes of an open tab — unread, never shown to anyone. Since
    2026-12-03 the chat landing shows it (seen: the card is on screen);
    ``skip_id`` is the message the landing's follow-up card already shows.
    """
    now = datetime.utcnow()

    # The badge's words in the user's UI language, read before the write.
    from src.services.user_language import ui_language
    lang = await run_read(ui_language, user_id)

    # Retiring stale bubbles and counting the impression write: one
    # read-modify-write on the writer thread.
    def _next():
        with get_db_session() as db:
            # Ignored bubbles decay: a message past its TTL, or surfaced past
            # the impression cap without ever being clicked, is retired (marked
            # read) instead of squatting at the head of the queue for days —
            # the owner's words: the same bubble he hasn't clicked in three
            # days serves nobody.
            stale = (
                db.query(ProactiveMessage)
                .filter(ProactiveMessage.user_id == user_id,
                        ProactiveMessage.read == False)
                .filter((ProactiveMessage.expires_at != None)
                        & (ProactiveMessage.expires_at < now)
                        | (ProactiveMessage.impressions >= 40)
                        | ProactiveMessage.trigger_type.in_(NOT_A_MESSAGE))
                .all()
            )
            for m in stale:
                m.read = True
            if stale:
                db.commit()

            q = (db.query(ProactiveMessage)
                 .filter(ProactiveMessage.user_id == user_id, ProactiveMessage.read == False,
                         ProactiveMessage.trigger_type.notin_(NOT_A_MESSAGE)))
            if skip_id is not None:
                q = q.filter(ProactiveMessage.id != skip_id)
            all_unread = q.order_by(ProactiveMessage.created_at.asc()).all()
            total = len(all_unread)
            if not all_unread:
                return {"message": None, "total": 0}

            m = all_unread[0]
            if seen:
                m.impressions = (m.impressions or 0) + 1
                db.commit()
            return {
                "message": {
                    "id": m.id,
                    "message": m.message,
                    "trigger_type": m.trigger_type,
                    "label": trigger_label(m.trigger_type, lang),
                    "created_at": m.created_at.isoformat(),
                },
                "total": total,
            }

    return await run_write(_next)


# ── the follow-up card on the chat landing (UX audit 2026-11-08, L2 / 1.6) ──
#
# The two messages that ask about something the member just watched - a
# watched recommendation and the morning line - reached them only behind the
# bell, and answering meant typing. The landing shows the newest unread one
# about exactly one film or series as a card with one-tap answers in the
# member's language; an answer is a verdict on that play
# (services/post_watch, POST /api/messages/{id}/verdict). Music follow-ups
# and morning lines about several things stay in the bell.

FOLLOWUP_TYPES = ("recommendation_followup", "last_night")


def followup_card(user_id: int, now: Optional[datetime] = None) -> Optional[dict]:
    """The newest unread, unexpired follow-up message a verdict can answer,
    with its one-tap answers, or None. Read only: showing the card is no
    impression (the curator card below it counts those). Blocking."""
    from src.services import post_watch
    from src.services.user_language import ui_language, user_language
    now = now or datetime.utcnow()
    with get_db_session() as db:
        rows = (db.query(ProactiveMessage)
                .filter(ProactiveMessage.user_id == user_id,
                        ProactiveMessage.read == False,  # noqa: E712 - SQL comparison
                        ProactiveMessage.trigger_type.in_(FOLLOWUP_TYPES))
                .filter((ProactiveMessage.expires_at == None)  # noqa: E711 - SQL comparison
                        | (ProactiveMessage.expires_at > now))
                .order_by(ProactiveMessage.created_at.desc())
                .limit(20).all())
        # Only what a verdict can land on: a message whose title has no play
        # to weigh (NoPlay) would come back on every load, unanswerable.
        found = next(((r, sub) for r in rows
                      if (sub := post_watch.subject_of(r.trigger_type, r.trigger_data))
                      and post_watch.has_play(db, user_id, sub)), None)
        if found is None:
            return None
        m, subject = found
        card = {"id": m.id, "message": m.message, "trigger_type": m.trigger_type,
                "label": trigger_label(m.trigger_type, ui_language(user_id)), "title": subject["title"],
                "created_at": m.created_at.isoformat() if m.created_at else None}
    card["answers"] = post_watch.answers(user_language(user_id))
    return card


async def mark_message_read(message_id: int, user_id: int) -> bool:
    def _mark():
        with get_db_session() as db:
            msg = db.query(ProactiveMessage).filter(
                ProactiveMessage.id == message_id,
                ProactiveMessage.user_id == user_id,
            ).first()
            if msg:
                msg.read = True
                db.commit()
                return True
        return False

    return await run_write(_mark)
