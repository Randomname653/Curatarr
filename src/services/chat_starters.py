"""Conversation starters: a pooled, expiring, variety-enforced opener supply.

The three hardcoded prompts on the landing page were placeholders. This
replaces them with the proactive-messages pattern — background generation
into a pool, consumption with decay — plus the lesson learned from that
pattern's weakness: the bubbles all sound the same, because every trigger
writes in the same register and nothing ever forces variety.

The anti-sameness rules therefore live in CODE, on the output:

* every starter in a batch must use a DIFFERENT form (question /
  observation / challenge / callback / tonight_pick) — a JSON field the
  parser enforces, not a prose wish;
* every starter must be anchored to a concrete FACT handed to the model
  (a title, a count, a time gap) — generic candidates are dropped;
* candidates that open with the same words as a recent starter are
  dropped (the model repeats its favourite openings otherwise);
* the pool decays: TTL, an impression cap for starters nobody clicks,
  and one-shot retirement on click. Ignored is a signal.

Starters are CURATOR OPENERS: clicking a chip makes the curator SAY the
line and the user replies — the proactive-message stage direction, not
the suggested-prompt one. (The design went the other way twice first:
curator-voiced text sent as the USER'S message swapped the roles on
stage — observed live, the user "analysing" their own Psycho-Pass stall
while the curator read the "you" as itself — and rewriting the voice to
first person fixed the grammar but wasted the register. The MECHANIC
moved instead; the voice was right all along.) The reply turn re-injects
the opener via the ``starter`` discuss context: a server-owned row with
an ownership check, never a persisted fake assistant turn.

Dayparts make "time-of-day dependent" cheap: starters are TAGGED at
generation (a tonight-pick is an evening starter), and selection filters
by the current hour — no per-request LLM anywhere. The hour, the weekday
and "today" are the MEMBER's (``users.timezone``, services/user_time): the
machine's clock put a Berlin evening in UTC on a Docker install.

Batch surfaces speak English by the deterministic-language law
(llm_utils.detect_user_language rule 3); the reply follows whatever
language the user answers in, as always.
"""

import json
import logging
import re
from datetime import datetime, timedelta, tzinfo
from typing import Optional

import httpx

from src.config import settings
from src.services.ollama_hosts import host_for
from src.services.pc_guard import ollama_client
from src.database.connection import get_db_session
from src.database.runner import run_read, run_write
from src.database.models import ChatStarter, WatchHistoryEntry
from src.services.llm_utils import strip_think_tags, curator_options, CURATOR_KEEP_ALIVE
from src.services.viewing_sessions import rhythm as _viewing_rhythm, sittings as _sittings
from src.services.http_client import tls_context
from src.services.user_time import to_local, to_utc, user_zone_by_id

logger = logging.getLogger(__name__)

STARTER_TTL_HOURS = 48
# The landing page loads often; ~a dozen visits over two days without a
# click means the starter did not land. Move on.
MAX_IMPRESSIONS = 12
POOL_TARGET = 8          # generation tops the pool up to about this many
FORMS = ("question", "observation", "challenge", "callback", "tonight_pick")

# A weekday name anchors an opener to one calendar day: "It is Wednesday
# evening" surfacing on Thursday reads like a broken clock. So a day-named
# starter expires at local midnight instead of the 48h TTL, and pick time
# retires any survivor whose day no longer matches (covers old pool rows).
# \b keeps habitual plurals ("on Sundays") out — those are day-agnostic.
_DAY_RE = re.compile(r"\b(monday|tuesday|wednesday|thursday|friday|saturday"
                     r"|sunday|montag|dienstag|mittwoch|donnerstag|freitag"
                     r"|samstag|sonntag)\b", re.IGNORECASE)
_DAY_NAMES = {0: ("monday", "montag"), 1: ("tuesday", "dienstag"),
              2: ("wednesday", "mittwoch"), 3: ("thursday", "donnerstag"),
              4: ("friday", "freitag"), 5: ("saturday", "samstag"),
              6: ("sunday", "sonntag")}


def _named_day(text: str) -> Optional[str]:
    m = _DAY_RE.search(text or "")
    return m.group(1).lower() if m else None


def _zone(user_id: int, zone: Optional[tzinfo]) -> tzinfo:
    return zone if zone is not None else user_zone_by_id(user_id)


def local_now(zone: tzinfo, now_utc: Optional[datetime] = None) -> datetime:
    """The member's wall clock (naive) for a naive-UTC moment, default now."""
    return to_local(now_utc or datetime.utcnow(), zone)


def _end_of_local_day_utc(zone: tzinfo, now_utc: Optional[datetime] = None) -> datetime:
    """The member's next local midnight, in the naive-UTC terms the pool
    compares with."""
    local = local_now(zone, now_utc)
    nxt = (local + timedelta(days=1)).replace(hour=0, minute=0,
                                              second=0, microsecond=0)
    return to_utc(nxt, zone)


def current_daypart(local: datetime) -> str:
    """The daypart of a wall-clock time - the member's (``local_now``)."""
    h = local.hour
    if 5 <= h < 11:
        return "morning"
    if 11 <= h < 17:
        return "day"
    if 17 <= h < 23:
        return "evening"
    return "night"


# ── facts: deterministic, cheap, per user ──────────────────────────────────

# Days a stalled series stays out of the facts once an opener was about it.
STALLED_REST_DAYS = 14
# A series left after a weak first episode is a fact from two weeks on (no
# longer just started) to a year (still worth a second look).
WEAK_OPENER_DAYS = (14, 365)

def _pause(video: list[dict], title: str, now: datetime) -> str:
    """How the gap since ``title``'s last play compares with the user's own
    pace, in words the model may repeat. Only "longer than usual" is news.

    The openers scolded the owner for pauses that were his normal pace (a
    series he watches one episode a fortnight, "untouched for a week") or
    no pause from the title at all (nothing else watched since: a break from
    everything). The facts gave only "N days ago" (2026-10-29)."""
    mine = [x for x in video if (x["series_title"] or x["title"]) == title]
    last = max((x["viewed_at"] for x in mine if x["viewed_at"]), default=None)
    if last is None:
        return ""
    since = (now - last).days
    # One play, the first episode: a start. "normal: 1 day" let the model
    # spin it into "one episode before you left it hanging" (2026-11-07).
    if (len(mine) == 1 and mine[0].get("episode") == 1
            and mine[0].get("season") in (None, 0, 1)):
        when = {0: "today", 1: "yesterday"}.get(since, f"{since} days ago")
        return f"just started: the first episode, {when}"
    starts = [s["start"] for s in _sittings(mine, now, window_days=365)]
    gaps = sorted((b - a).total_seconds() / 86400 for a, b in zip(starts, starts[1:]))
    usual = gaps[len(gaps) // 2] if gaps else None
    if since <= max(7, 2 * (usual or 0)):
        return (f"normal for this user: usually every {max(1, round(usual))} days"
                if usual else f"normal: {since} day{'s' if since != 1 else ''}")
    if not any(x["viewed_at"] and x["viewed_at"] > last
               and (x["series_title"] or x["title"]) != title for x in video):
        return (f"nothing at all watched since ({since} days): a break from everything, "
                "not from this title")
    return (f"longer than usual: {since} days"
            + (f", usually every {max(1, round(usual))} days" if usual else "")
            + ", other titles watched since")


def active_series(video: list[dict], now: datetime) -> list[tuple]:
    """The series the user is in the middle of: three or more plays, the last
    within a week. [(title, {"plays", "last", "media_type"})], most played
    first. ``video`` is newest-first play dicts with series_title / title /
    media_type / viewed_at. The openers' active_series fact and the chat's
    [TONIGHT CANDIDATES] (services/tonight) read the same rule."""
    series: dict = {}
    for r in video:
        if (r["media_type"] not in ("show", "anime")
                or not (r["series_title"] or r["title"])):
            continue
        key = r["series_title"] or r["title"]
        agg = series.setdefault(key, {"plays": 0, "last": None,
                                      "media_type": r["media_type"]})
        agg["plays"] += 1
        if agg["last"] is None or (r["viewed_at"] and r["viewed_at"] > agg["last"]):
            agg["last"] = r["viewed_at"]
    active = [(k, v) for k, v in series.items()
              if v["last"] and (now - v["last"]).days <= 7 and v["plays"] >= 3]
    return sorted(active, key=lambda kv: -kv[1]["plays"])


def collect_facts(user_id: int, now: Optional[datetime] = None,
                  zone: Optional[tzinfo] = None) -> list[dict]:
    """Concrete hooks from the user's own watch log. No LLM, one query.
    ``now`` is naive UTC; the weekday and daypart are read on the member's
    clock (``zone``, default their stored one).

    Every fact is something a starter can NAME — the specificity is what
    keeps ten starters from sounding like one starter ten times.
    """
    now = now or datetime.utcnow()
    facts: list[dict] = []
    # Two queries, plain dicts, everything read INSIDE the session — the
    # first cut read ORM rows after the session closed (DetachedInstanceError,
    # swallowed by the background refill: zero starters, zero log lines).
    # And it took "the last 400 rows" of a history where music outnumbers
    # video 300:1, so the video facts never made the window: a Spotify
    # afternoon erased the weekend's binge. Video gets its own window.
    # Recap specials, credits, trailers: plays Shoko placed on no regular
    # episode count neither as progress nor as a stall (Shoko phase 2).
    try:
        from src.services.shoko_meta import non_regular_play_ids
        not_episodes = non_regular_play_ids(user_id)
    except Exception as e:  # noqa: BLE001 - the history stands as it is
        logger.warning("[starters] Shoko episode types unreadable: %s", e)
        not_episodes = set()
    with get_db_session() as db:
        vq = db.query(
            WatchHistoryEntry.title, WatchHistoryEntry.series_title,
            WatchHistoryEntry.media_type, WatchHistoryEntry.season,
            WatchHistoryEntry.episode, WatchHistoryEntry.viewed_at,
            WatchHistoryEntry.completed).filter(
            WatchHistoryEntry.user_id == user_id,
            WatchHistoryEntry.media_type.in_(("movie", "show", "anime")))
        if not_episodes:
            vq = vq.filter(~WatchHistoryEntry.id.in_(not_episodes))
        video = [
            {"title": r.title, "series_title": r.series_title,
             "media_type": r.media_type, "season": r.season,
             "episode": r.episode, "viewed_at": r.viewed_at,
             "completed": bool(r.completed)}
            for r in vq.order_by(WatchHistoryEntry.viewed_at.desc()).limit(200).all()]
        music = [
            {"series_title": r.series_title, "viewed_at": r.viewed_at}
            for r in (db.query(WatchHistoryEntry.series_title,
                               WatchHistoryEntry.viewed_at)
                      .filter(WatchHistoryEntry.user_id == user_id,
                              WatchHistoryEntry.media_type == "music",
                              WatchHistoryEntry.viewed_at
                              >= now - timedelta(days=14))
                      .limit(4000).all())]
        # The series the openers already asked about (their anchor_title): a
        # stalled one rests, or every batch asks it again - one stalled
        # series was the anchor of most openers for six weeks.
        asked = {t for (t,) in db.query(ChatStarter.anchor_title)
                 .filter(ChatStarter.user_id == user_id,
                         ChatStarter.anchor_title.isnot(None),
                         ChatStarter.created_at >= now - timedelta(days=STALLED_REST_DAYS))
                 .all()}

    if video:
        r = video[0]
        days = max(0, (now - r["viewed_at"]).days) if r["viewed_at"] else None
        facts.append({
            "kind": "last_watched",
            "title": r["series_title"] or r["title"],
            "media_type": r["media_type"],
            "episode": (f"S{r['season']}E{r['episode']}"
                        if r["season"] is not None and r["episode"] is not None
                        else None),
            "days_ago": days,
            # Was "completed": the model read it as the series finished
            # ("You finished <the series> in five episodes", 2026-10-30).
            "episode_finished": r["completed"],
            "pause": _pause(video, r["series_title"] or r["title"], now),
        })

    # Per-series aggregates over the recent window: momentum and abandonment.
    series: dict[str, dict] = {}
    for r in video:
        if (r["media_type"] not in ("show", "anime")
                or not (r["series_title"] or r["title"])):
            continue
        key = r["series_title"] or r["title"]
        agg = series.setdefault(key, {"plays": 0, "last": None,
                                      "media_type": r["media_type"]})
        agg["plays"] += 1
        if agg["last"] is None or (r["viewed_at"] and r["viewed_at"] > agg["last"]):
            agg["last"] = r["viewed_at"]
    active = active_series(video, now)
    stalled = [(k, v) for k, v in series.items()
               if v["last"] and 21 <= (now - v["last"]).days <= 120 and v["plays"] >= 3
               and k not in asked]
    if active:
        k, v = active[0]
        # Sittings from the plays' own timestamps. The fact used to be named
        # current_binge for any series with three plays in a week, and the
        # model obliged: an episode or two an evening became "your Tokyo
        # Ghoul binge" (2026-09-22). Now the rhythm is spelled out and
        # "binge" is a flag one sitting has to earn.
        r = _viewing_rhythm([x for x in video if (x["series_title"] or x["title"]) == k], now)
        facts.append({"kind": "active_series", "title": k,
                      "media_type": v["media_type"],
                      "episodes_7d": r["episodes"], "sittings_7d": r["sittings"],
                      "max_in_one_sitting": r["max_in_one_sitting"],
                      "binge": r["binge"], "rhythm": r["phrase"],
                      "pause": _pause(video, k, now)})
    if stalled:
        k, v = max(stalled, key=lambda kv: kv[1]["plays"])
        fact = {"kind": "stalled_series", "title": k,
                "media_type": v["media_type"],
                "days_since": (now - v["last"]).days,
                "plays_before_stall": v["plays"],
                "pause": _pause(video, k, now)}
        # Shoko phase 2: the episode they left it at, when AniDB rates it
        # among the season's weakest (on enough votes) - "the weakest
        # episode of the season is the one you stopped at".
        try:
            from src.services.shoko_meta import stop_point
            low = stop_point(user_id, k)
        except Exception as e:  # noqa: BLE001 - the fact stands without it
            logger.warning("[starters] Shoko stop point for %r unreadable: %s", k, e)
            low = None
        if low:
            fact["stopped_at_weakest_episode"] = low
        facts.append(fact)

    # Shoko phase 2: a series left after episode 1 or 2 whose first episode
    # is among the season's weakest - the season gets better past where they
    # turned back. Not while they might still be starting (WEAK_OPENER_DAYS),
    # and it rests like a stalled series once an opener was about it.
    weak = [(k, v) for k, v in series.items()
            if v["last"] and WEAK_OPENER_DAYS[0] <= (now - v["last"]).days <= WEAK_OPENER_DAYS[1]
            and v["plays"] <= 3 and k not in asked
            and not any(f["kind"] == "stalled_series" and f["title"] == k for f in facts)]
    for k, v in sorted(weak, key=lambda kv: kv[1]["last"], reverse=True)[:15]:
        try:
            from src.services.shoko_meta import weak_opener
            low = weak_opener(user_id, k)
        except Exception as e:  # noqa: BLE001 - no fact then
            logger.warning("[starters] Shoko opener for %r unreadable: %s", k, e)
            break
        if low:
            facts.append({"kind": "weak_opener", "title": k, "media_type": v["media_type"],
                          "days_since": (now - v["last"]).days,
                          "left_after_episode": low["left_after_episode"],
                          "episode_1_is": ("the season's weakest" if low["rank_from_bottom"] == 1
                                           else "the season's second weakest") + " by AniDB rating",
                          "episode_1_rating": low["anidb_rating"],
                          "season_median": low["season_median"],
                          "rating_after_it": low["after_median"]})
            break

    if music:
        artists: dict[str, int] = {}
        for r in music:
            if r["series_title"]:
                artists[r["series_title"]] = artists.get(r["series_title"], 0) + 1
        if artists:
            top, plays = max(artists.items(), key=lambda kv: kv[1])
            if plays >= 10:
                facts.append({"kind": "music_rotation", "artist": top,
                              "plays_14d": plays})

    # A milestone reached in the last two weeks, offered until an opener
    # took it (services/milestones); the ones a first run finds are history.
    from src.services.milestones import pending_announcements, phrase
    for m in pending_announcements(user_id)[:2]:
        facts.append({"kind": "milestone", "milestone": phrase(m), "title": m.get("title"),
                      "reached_on": str(m.get("reached_at"))[:10]})
    # The member's wall clock, not the UTC `now` of the query windows:
    # between local midnight and 2am the UTC weekday is still yesterday's.
    local = local_now(_zone(user_id, zone), now)
    facts.append({"kind": "now", "weekday": local.strftime("%A"),
                  "daypart": current_daypart(local)})
    return facts


# ── generation: one LLM batch → enforced-diverse pool rows ────────────────

def _extract_json_array(text: str) -> list[dict]:
    t = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", t, re.DOTALL)
    if fenced:
        t = fenced.group(1).strip()
    if not t.startswith("["):
        s, e = t.find("["), t.rfind("]")
        if s != -1 and e > s:
            t = t[s:e + 1]
    data = json.loads(t)
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []


# Talk of pace, pauses or giving up. The facts now say when a gap is the
# user's own rhythm, and the prompt says to leave those alone, yet the
# curator's pointed voice still read "two episodes, last night" as "already
# paused" and a series watched once a fortnight as "glacial" (PC replay on
# the owner's data, 2026-10-29). So, like the other rules here, in code: such
# an opener stays only when it is about a title whose pause really is
# longer than usual.
_PACE_RE = re.compile(
    r"\b(paus\w*|stall\w*|stagnat\w*|abandon\w*|drift\w*|glacial|crawl\w*|erratic|"
    r"flatlin\w*|hiatus|dead for|losing interest|lost interest|lose interest|half-finished|"
    r"(have|has)n'?t touched|barely touch\w*|skipp\w*|slow(ed|ing)? down|"
    r"pac(e|ing)|rhythm|momentum|lost steam|gave up|give up|giving up)\b", re.IGNORECASE)


def _pace_ok(text: str, anchor: Optional[str], facts: list[dict]) -> bool:
    """False for an opener that talks pace or pauses about a title whose
    fact does not say "longer than usual"."""
    if not _PACE_RE.search(text or ""):
        return True
    low = (text or "").lower()
    for f in facts:
        title = f.get("title")
        if not title or not str(f.get("pause", "")).startswith("longer than usual"):
            continue
        short = title.split(":")[0].strip().lower()
        if anchor == title or (short and short in low):
            return True
    return False


def _opening(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", "", text.lower()).split()[:3])


# The voice phrase and the persona sent with it come from the user's voice
# (services/curator_voice). The forms are defined by what they point at:
# "a pattern of theirs" invited one-title "shifts" ("pivoting from <a fantasy
# epic> to <a satire>" - 2026-11 replay), "provoke a defence" invited
# "defend your binge", and a tonight-pick with no target turned the wit on
# the user's own viewing ("more rigor than your recent picks").
_PROMPT = """You are Curatarr, a personal media curator. You write OPENERS: short first messages FROM YOU TO THE USER, shown as clickable chips on your chat page. Clicking one makes you SAY it — the conversation begins with your line, and the user replies to you. Write in YOUR voice, addressed to the user: {voice}

FACTS about this user's recent watching (use them — an opener that names a real title, number or gap beats any clever generality):
{facts}

Write {n} openers as a JSON array. Each element:
{{"text": "...", "form": "...", "daypart": "...", "fact": "...",
  "anchor_title": "... or null", "anchor_media_type": "movie|show|anime|music or null"}}

Rules:
- "form" must be one of {forms} and every opener must use a DIFFERENT form
  (question: you ask the user something; observation: you point out one
  concrete thing from the facts (a number, a rhythm, a title); challenge:
  you put a pointed take on a title and invite them to argue it; callback:
  you pick an earlier thread back up; tonight_pick: you offer to pick for
  tonight - more like a title from the facts, or a genre you name).
- "text": max 140 characters, no emoji, no quotes around titles needed.
- "fact": which fact anchored it, in a few words. An opener with no
  anchoring fact is invalid.
- "anchor_title"/"anchor_media_type": copied VERBATIM from the fact's
  title/media_type when the opener is about one specific title; null when
  it is not (a general tonight-pick, a weekday observation).
- "daypart": morning|day|evening|night|any — when this opener fits best
  (a tonight-pick is evening; most others are any).
- No two openers may open with the same words.
- "binge" means three or more episodes in ONE sitting: the active_series fact
  says so ("binge": true) or it was not one. An episode or two an evening is a
  routine; repeat the rhythm the fact gives, never inflate it.
- Name today's weekday only when it genuinely matters — such openers are shown today only.
- A gap, a slowdown or lost interest is news only where the fact's "pause" says longer than usual; otherwise it is the user's own pace, so leave it out. No habit ("your usual Thursday session") the facts do not state.
- Opinions are about titles; the user's choices, mood and discipline are not yours to grade.
- Numbers and spans exactly as the facts give them (days stay days).
- A pattern or shift needs two or more titles behind it; one title is not a trend.

Return ONLY the JSON array."""


# User silence a starters refill waits for before taking the GPU.
_REFILL_QUIET_S = 60.0


async def generate_starters(user_id: int, n: int = 5) -> int:
    """One LLM batch → validated, deduped pool rows. Returns inserted count."""
    facts = await run_read(collect_facts, user_id)
    if len(facts) <= 1:          # only the clock fact → nothing to anchor on
        return 0

    from src.services import curator_voice
    voice = await run_read(curator_voice.voice_for, user_id)
    prompt = _PROMPT.format(facts=json.dumps(facts, ensure_ascii=False, indent=1),
                            n=n, forms=list(FORMS), voice=curator_voice.STARTER_VOICE[voice])
    # Sent, not left to the bake: the baked persona is the elite one.
    system = curator_voice.persona(voice)
    # Through the priority gate, never past it: a deletion run holding the
    # pitcher must not get the curator loaded on top by a background refill.
    # BACKGROUND priority and a quiet window: GET /starters fires this refill
    # when the chat view OPENS — under the old FIFO gate the user's first
    # message queued behind 900 tokens of openers ("Curatarr is busy (chat
    # starters)"). Now it waits until the user is idle, and a message sent
    # while it decodes aborts it (re-run afterwards).
    from src.services.llm_priority import background_curator_call

    async def _generate() -> str | None:
        host = host_for("curator")
        for model in [settings.CURATOR_MODEL, settings.BASE_CURATOR_MODEL]:
            if not model:
                continue
            try:
                async with ollama_client(timeout=90) as client:
                    resp = await client.post(
                        f"{host.url}/api/chat",
                        json={
                            "model": model,
                            "messages": [{"role": "system", "content": system},
                                         {"role": "user", "content": prompt}],
                            "stream": False,
                            "keep_alive": CURATOR_KEEP_ALIVE,
                            **curator_options(temperature=0.9, num_predict=900, host=host),
                        },
                    )
                if resp.status_code == 200:
                    out = strip_think_tags(
                        resp.json().get("message", {}).get("content", "").strip())
                    if out:
                        return out
            except Exception as e:
                logger.warning("[starters] %s failed: %s", model, e)
        return None

    content = await background_curator_call("chat starters", _generate,
                                            quiet_s=_REFILL_QUIET_S)
    if not content:
        return 0

    try:
        candidates = _extract_json_array(content)
    except Exception as e:
        logger.warning("[starters] unparseable batch for user %d: %s", user_id, e)
        return 0

    # Enforcement — in code, where it cannot be sweet-talked.
    def _recent_texts() -> list:
        with get_db_session() as db:
            return [r.text for r in (db.query(ChatStarter.text)
                                     .filter(ChatStarter.user_id == user_id)
                                     .order_by(ChatStarter.created_at.desc())
                                     .limit(30).all())]

    seen_openings = {_opening(t) for t in await run_read(_recent_texts)}
    seen_forms: set = set()
    now = datetime.utcnow()
    zone = await run_read(user_zone_by_id, user_id)
    today = _DAY_NAMES[local_now(zone, now).weekday()]
    accepted = []
    for c in candidates:
        text = (c.get("text") or "").strip()
        form = (c.get("form") or "").strip()
        fact = (c.get("fact") or "").strip()
        daypart = (c.get("daypart") or "any").strip()
        if not (15 <= len(text) <= 200):
            continue
        if form not in FORMS or form in seen_forms:
            continue                          # different form per starter
        if not fact:
            continue                          # unanchored = generic = dropped
        if _opening(text) in seen_openings:
            continue                          # the model repeats openings
        if not _pace_ok(text, (c.get("anchor_title") or "").strip() or None, facts):
            continue                          # a pause that is the user's own pace
        if daypart not in ("morning", "day", "evening", "night", "any"):
            daypart = "any"
        day = _named_day(text)
        if day is not None and day not in today:
            continue                          # names a day that isn't today
        anchor = (c.get("anchor_title") or "").strip() or None
        anchor_mt = (c.get("anchor_media_type") or "").strip() or None
        if anchor_mt not in (None, "movie", "show", "anime", "music"):
            anchor_mt = None
        seen_forms.add(form)
        seen_openings.add(_opening(text))
        accepted.append(ChatStarter(
            user_id=user_id, text=text, form=form, daypart=daypart,
            fact_used=fact[:200], created_at=now,
            anchor_title=anchor[:512] if anchor else None,
            anchor_media_type=anchor_mt,
            expires_at=(_end_of_local_day_utc(zone, now) if day
                        else now + timedelta(hours=STARTER_TTL_HOURS)),
        ))

    if accepted:
        # Read before the insert: its commit expires the rows and closes
        # their session, and a detached row cannot load its own text again
        # (2026-11-09: every accepted batch raised here, and the custodian
        # never reached the next member).
        used = " ".join(f"{r.fact_used} {r.text}" for r in accepted).lower()

        def _insert():
            with get_db_session() as db:
                for row in accepted:
                    db.add(row)
                db.commit()

        await run_write(_insert)
        # A milestone an opener took is offered once, never again.
        from src.services.milestones import _mkey, mark_announced, pending_announcements, phrase
        taken = [_mkey(m) for m in await run_read(pending_announcements, user_id)
                 if f"{int(m['value']):,}" in used and m["kind"].rstrip("s") in used
                 or phrase(m).lower() in used]
        if taken:
            await run_write(mark_announced, user_id, taken)
    logger.info("[starters] user %d: %d/%d candidates accepted",
                user_id, len(accepted), len(candidates))
    return len(accepted)


# ── user-voiced chips: no model, the member's own words ───────────────────
#
# The openers above are the CURATOR's lines. Beside them the landing shows
# chips the USER can send (or edit first): before 2026-11-08 three fixed
# placeholders, one of them the owner's ("What can I clean up in my
# library?") for members who cannot open Deletions at all (UX audit H1,
# C3). These are filled from the same facts as the openers, in the
# language the member writes to the curator in (services/user_language),
# and need nothing generated: a brand-new member gets the clock chips and
# the mood chip from the first second. Only en and de are written; any
# other language reads the English ones.

_CHIPS = {
    "en": {
        "short_tonight": "Something under 30 minutes for tonight",
        "film_tonight": "A film for tonight - surprise me",
        "before_bed": "Something short before bed",
        "for_later": "Something to put on later today",
        "like_series": "Something in the spirit of {title}",
        "like_title": "More like {title}",
        "music": "More music like {artist}",
        "mood": "I'm in the mood for ",
        "taste": "What does my watch history say about my taste?",
        "cleanup": "What can I clean up in my library?",
    },
    "de": {
        "short_tonight": "Etwas unter 30 Minuten für heute Abend",
        "film_tonight": "Ein Film für heute Abend - überrasch mich",
        "before_bed": "Etwas Kurzes vor dem Schlafen",
        "for_later": "Etwas für später am Tag",
        "like_series": "Etwas in der Art von {title}",
        "like_title": "Mehr in der Art von {title}",
        "music": "Mehr Musik wie {artist}",
        "mood": "Ich habe Lust auf ",
        "taste": "Was sagt mein Verlauf über meinen Geschmack?",
        "cleanup": "Was kann ich in meiner Bibliothek aufräumen?",
    },
}
# Weekday() of Friday and Saturday: the evenings with room for a film.
_FILM_EVENINGS = (4, 5)


def user_chips(facts: list[dict], lang: str, is_admin: bool, limit: int = 3) -> list[dict]:
    """Up to ``limit`` user-voiced chips from ``collect_facts`` output, in
    ``lang``. Each is {"text": what goes into the input, "label": what the
    chip shows}, plus ``kind`` "tonight" for a chip that asks what to put
    on; text and label differ only where the text is a sentence to finish
    (the mood chip ends in a space, its label in an ellipsis). Pure."""
    t = _CHIPS.get(lang) or _CHIPS["en"]
    by_kind: dict = {}
    for f in facts:
        by_kind.setdefault(f.get("kind"), f)
    out: list[str] = []

    clock = by_kind.get("now") or {}
    part = clock.get("daypart")
    weekday = _WEEKDAYS.get(str(clock.get("weekday", "")).lower())
    if part == "evening":
        out.append(t["film_tonight"] if weekday in _FILM_EVENINGS else t["short_tonight"])
    elif part == "night":
        out.append(t["before_bed"])
    elif part in ("morning", "day"):
        out.append(t["for_later"])

    series = (by_kind.get("active_series") or {}).get("title")
    last = by_kind.get("last_watched") or {}
    if series:
        out.append(t["like_series"].format(title=series))
    elif last.get("title"):
        key = "like_series" if last.get("media_type") in ("show", "anime") else "like_title"
        out.append(t[key].format(title=last["title"]))

    artist = (by_kind.get("music_rotation") or {}).get("artist")
    if artist and len(out) < limit:
        out.append(t["music"].format(artist=artist))
    if is_admin and len(out) < limit:
        out.append(t["cleanup"])
    if len(out) < limit:
        out.append(t["mood"])
    if len(out) < limit:
        out.append(t["taste"])

    # The clock chips ask what to put on: sent, they start the turn as the
    # evening question (kind "tonight"), which alone carries [TONIGHT
    # CANDIDATES] (routers/chat._send_message_guarded).
    asks = {t[k] for k in ("short_tonight", "film_tonight", "before_bed", "for_later")}
    return [{"text": s, "label": (s.rstrip() + " …") if s.endswith(" ") else s,
             **({"kind": "tonight"} if s in asks else {})}
            for s in out[:limit]]


_WEEKDAYS = {name: wd for wd, names in _DAY_NAMES.items() for name in names}


def chips_for(user_id: int, is_admin: bool, now: Optional[datetime] = None,
              zone: Optional[tzinfo] = None) -> list[dict]:
    """``user_chips`` for a member, from their facts and language. Blocking.
    Never raises: a failed read leaves the clock and mood chips."""
    from src.services.user_language import user_language
    try:
        facts = collect_facts(user_id, now=now, zone=zone)
    except Exception as e:  # noqa: BLE001 - chips are a nicety; the clock alone still fills them
        logger.warning("[starters] chip facts for user %d unreadable: %s", user_id, e)
        local = local_now(_zone(user_id, zone), now)
        facts = [{"kind": "now", "weekday": local.strftime("%A"), "daypart": current_daypart(local)}]
    return user_chips(facts, user_language(user_id), is_admin)


# ── consumption ────────────────────────────────────────────────────────────

def _fresh_filter(q, user_id: int, now: datetime):
    return (q.filter(ChatStarter.user_id == user_id,
                     ChatStarter.used_at.is_(None),
                     ChatStarter.impressions < MAX_IMPRESSIONS)
            .filter((ChatStarter.expires_at.is_(None))
                    | (ChatStarter.expires_at > now)))


def pool_fresh_count(user_id: int) -> int:
    now = datetime.utcnow()
    with get_db_session() as db:
        from sqlalchemy import func
        return _fresh_filter(db.query(func.count(ChatStarter.id)), user_id, now).scalar()


def pick_starters(user_id: int, limit: int = 3, now: Optional[datetime] = None,
                  zone: Optional[tzinfo] = None) -> list[dict]:
    """Up to ``limit`` fresh starters for the member's current daypart, forms
    as distinct as the pool allows, least-shown first. Counts the impression.
    ``now`` is naive UTC (default now), ``zone`` the member's (default stored)."""
    now = now or datetime.utcnow()
    local = local_now(_zone(user_id, zone), now)
    dp = current_daypart(local)
    with get_db_session() as db:
        pool = (_fresh_filter(db.query(ChatStarter), user_id, now)
                .filter((ChatStarter.daypart.in_((dp, "any")))
                        | (ChatStarter.daypart.is_(None)))
                .order_by(ChatStarter.impressions.asc(),
                          ChatStarter.created_at.desc())
                .limit(limit * 4).all())
        # Day-named rows from before the midnight-expiry rule (or from a
        # DST edge) get retired here instead of shown a day late.
        today = _DAY_NAMES[local.weekday()]
        alive = []
        for row in pool:
            d = _named_day(row.text)
            if d is not None and d not in today:
                row.expires_at = now           # frees the slot for a refill
            else:
                alive.append(row)
        pool = alive
        picked, forms_used = [], set()
        for row in pool:                       # unique forms first…
            if row.form not in forms_used:
                picked.append(row)
                forms_used.add(row.form)
            if len(picked) == limit:
                break
        for row in pool:                       # …then fill up regardless
            if len(picked) == limit:
                break
            if row not in picked:
                picked.append(row)
        # SQL-side increment: two tabs loading starters at once both read
        # the same count, and a Python-side +1 kept only one impression.
        from sqlalchemy import func
        for row in picked:
            row.impressions = func.coalesce(ChatStarter.impressions, 0) + 1
        db.commit()
        return [{"id": r.id, "text": r.text} for r in picked]


def mark_used(user_id: int, starter_id: int) -> bool:
    with get_db_session() as db:
        row = db.query(ChatStarter).filter(
            ChatStarter.id == starter_id,
            ChatStarter.user_id == user_id).first()
        if not row:
            return False
        row.used_at = datetime.utcnow()
        db.commit()
        return True
