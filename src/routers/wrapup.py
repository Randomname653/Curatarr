"""
Curatarr - Wrap-Up Router

Every household member's own wrap-up (replaces the admin Curation Report).
Facts are computed live — cheap SQL, reused for 15 minutes, frozen for a
closed year — and the curator's story is written in a background task and
replayed from the wrapups table (services/wrapup_story).
"""
import asyncio
import logging
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Request
from src.services.i18n import UserError, spec

from src.database.models import User
from src.routers.auth import get_current_user
from src.services.translations import nanogenres_shown

logger = logging.getLogger(__name__)
router = APIRouter()

_FRESH = timedelta(minutes=15)
# Stored facts older than _FRESH are still shown at once, and made new behind
# the answer (the page asks again): a medium's first open computed for
# minutes on a busy server. Older than this they are computed first.
_STALE_OK = timedelta(hours=36)
_refreshing: set = set()
_computing: dict = {}      # (user, scope, period) -> the one computation running for it
_POSTER_MAX = 36           # the top five, each medium's five, the chapters' titles


def _period(scope: str, period: str, zone=None):
    """The period, its window on the member's clock (``zone``: week and
    month run midnight to midnight there); 400 for an unknown one."""
    from src.services.wrapup_facts import SCOPES, resolve_period
    if scope not in SCOPES:
        raise UserError(400, "err.wrapup.bad_scope")
    try:
        return resolve_period(period, zone=zone)
    except ValueError:
        raise UserError(400, "err.wrapup.bad_period")


async def _zone(user):
    from src.database.runner import run_read
    from src.services.user_time import user_zone_by_id
    return await run_read(user_zone_by_id, user.id)


def period_label(p, lang: str = "en") -> str:
    """A period's name in ``lang`` (the page's own words, frontend/i18n
    "wrapup.period.*"); the English label where there is none. Pure."""
    from src.services.i18n import t
    key = str(p.key)
    if key.startswith("year:"):
        return t("wrapup.period.year", lang, y=key[5:])
    if key in ("30d", "6m", "all"):
        return t(f"wrapup.period.{key}", lang)
    return p.label


def poster_wants(facts: dict) -> dict:
    """{(title, media_type): tmdb_id} for every title a tile or chapter may
    show artwork for, most important first. By title AND medium: a film and
    an artist of one name are two pictures (by title alone the second took
    the first's)."""
    want: dict = {}

    def add(title, media_type, tmdb_id=None):
        if title and media_type and (title, media_type) not in want:
            want[(title, media_type)] = tmdb_id

    for t in facts.get("top") or []:
        add(t["title"], t["media_type"], t.get("tmdb_id"))
    for items in ((facts.get("extras") or {}).get("top_by_type") or {}).values():
        for t in items:
            add(t["title"], t["media_type"], t.get("tmdb_id"))
    for key in ("contrarian", "dismissal", "comfort"):
        x = facts.get(key) or {}
        add(x.get("title"), x.get("media_type"))
    d = (facts.get("consensus") or {}).get("duel") or {}     # the "you and the crowd" slide
    add(d.get("title"), d.get("media_type"))
    for key in ("in_48h", "deepest_sitting"):
        x = (facts.get("binge") or {}).get(key) or {}
        add(x.get("series"), x.get("media_type"))
    # the year against the years before it (services/wrapup_years)
    yx = (facts.get("extras") or {}).get("years") or {}
    for x in (*[r.get("top") for r in (yx.get("by_year") or [])[-6:]], yx.get("staying"), yx.get("newcomer"),
              yx.get("loyal"), yx.get("obsession")):
        add((x or {}).get("title"), (x or {}).get("media_type"))
    # the narrative cards' titles (services/wrapup_narrative): their slides
    for x in (facts.get("ritual"), facts.get("night_shift"), *(facts.get("of_the_month") or [])):
        add((x or {}).get("title"), (x or {}).get("media_type"))
    cu = facts.get("curatarr") or {}
    d = cu.get("dust_collector") or {}
    add(d.get("title"), d.get("media_type"), d.get("tmdb_id"))
    for c in facts.get("comebacks") or []:
        add(c.get("title"), c.get("media_type"))
    v = (facts.get("court") or {}).get("vindicated") or {}
    add(v.get("title"), v.get("media_type"))
    for x in ((facts.get("music") or {}).get("depth") or {}).values():
        add(x.get("artist"), "music")
    return dict(list(want.items())[:_POSTER_MAX])


def artist_mbids(names: list) -> dict:
    """{artist name: MusicBrainz id} from the plays' own artist_mbid, else the
    artist's raw enrichment profile. Blocking — call via ``run_read``.
    A name alone picks Deezer's most popular artist of that name; the id
    picks the one in the library."""
    from collections import Counter
    from src.database import orphaned
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    out: dict = {}
    if not names:
        return out
    with get_db_session() as db:
        orphaned.include(db)        # plays of media gone from Plex count
        seen: dict = {}
        for name, mbid in (db.query(W.series_title, W.artist_mbid)
                           .filter(W.media_type == "music", W.series_title.in_(names),
                                   W.artist_mbid.isnot(None))):
            seen.setdefault(name, Counter())[mbid] += 1
        out = {n: c.most_common(1)[0][0] for n, c in seen.items()}
    missing = [n for n in names if n not in out]
    if missing:
        from src.cache.metadata_cache import MetadataCache
        mc = MetadataCache()
        try:
            for n in missing:
                raw = (mc.get_cache(f"raw:music:{n[:40]}") or {}).get("response") or {}
                if isinstance(raw, dict) and raw.get("mbid"):
                    out[n] = raw["mbid"]
        finally:
            mc.close()
    return out


async def attach_posters(facts: dict) -> None:
    """facts["posters"] = {title: url} through the recommendations poster path
    (14-day in-memory cache, id-first). Rows that already carry a poster (a
    deletion proposal, a cached recommendation) keep their own."""
    from src.services.rec_art import fetch_tmdb
    from src.services.enrichment_state import log_topup_failure

    from src.database.runner import run_read

    from collections import Counter
    posters = dict(facts.get("posters") or {})
    # by medium and title ("anime:Title") beside the page's {title: url}
    by_type = dict(facts.get("posters_mt") or {})
    wants = poster_wants(facts)
    names = Counter(t for t, _mt in wants)
    want = {}
    for (title, mt), tmdb in wants.items():
        if f"{mt}:{title}" in by_type:
            continue
        if title in posters and names[title] == 1:
            by_type[f"{mt}:{title}"] = posters[title]     # the row's own picture, or one fetched before
        else:
            want[(title, mt)] = tmdb
    try:
        mbids = await run_read(artist_mbids, [t for (t, mt) in want if mt == "music"])
    except Exception as e:  # noqa: BLE001 - a name search is the fallback
        logger.debug("[wrapup] artist ids not read: %s", e)
        mbids = {}
    sem = asyncio.Semaphore(4)

    async def one(title, media_type, tmdb_id):
        async with sem:
            try:
                poster, _ = await fetch_tmdb(title, media_type, tmdb_id=tmdb_id,
                                              mbid=mbids.get(title) if media_type == "music" else None)
                return title, media_type, poster
            except Exception as e:
                log_topup_failure(logger, "[wrapup] poster", title, e)
                return title, media_type, None

    for title, mt, url in await asyncio.gather(*(one(t, mt, tid) for (t, mt), tid in want.items())):
        if url:
            by_type[f"{mt}:{title}"] = url
            posters.setdefault(title, url)
    facts["posters"] = posters
    facts["posters_mt"] = by_type


def _final(p, row: dict) -> bool:
    """Whether stored facts are the closed period's for good: the period is
    over AND they were computed after it ended. A week opened on Wednesday
    is closed by Monday, but its Wednesday facts are not the week's."""
    at = (row or {}).get("facts_at")
    return bool(p.closed and at and at >= p.end)


def late_plays(user_id: int, p, facts: dict) -> bool:
    """Whether a play inside the period arrived after its facts were built
    (a row above their watermark): an import of last year's listening must
    reach last year's wrap-up. False for facts without a watermark (built
    before it existed). Blocking."""
    mark = (facts or {}).get("watermark")
    if mark is None:
        return False
    from src.database import orphaned
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    with get_db_session() as db:
        orphaned.include(db)
        return db.query(W.id).filter(W.user_id == user_id, W.id > int(mark), W.viewed_at >= p.start,
                                     W.viewed_at < p.end).first() is not None


_SOUND_EVERY = timedelta(hours=20)
_SOUND_IDLE = timedelta(days=7)
_SOUND_FULL = 0.95


def _sound_due(scope: str, facts: dict) -> bool:
    """Whether stored facts should have their music's sound read again: a
    medium with music, not (nearly) fully measured, and not asked in the
    last hours. Pure."""
    from src.services.wrapup_facts import scope_types
    if "music" not in scope_types(scope) or not (facts.get("music") or {}):
        return False
    ex = facts.get("extras") or {}
    if ((ex.get("sound") or {}).get("coverage") or 0) >= _SOUND_FULL:
        return False
    try:
        wait = _SOUND_IDLE if ex.get("sound_idle") else _SOUND_EVERY
        return datetime.utcnow() - datetime.fromisoformat(ex["sound_at"]) > wait
    except (KeyError, TypeError, ValueError):
        return True


def _years_off(facts: dict, period: str) -> bool:
    """Whether a year's stored facts lack "your years", or carry another
    year's (its last row is not this year). Pure."""
    ex = facts.get("extras") or {}
    if "years" not in ex:
        return True
    rows = (ex["years"] or {}).get("by_year") or []
    return bool(rows) and str(rows[-1].get("year")) != period[5:]


_STORY_KEEPS = timedelta(days=7)


def story_moved(p, row, facts: dict, now=None) -> bool:
    """Whether the page says "numbers moved" over a story. A closed period's
    story is for exactly its numbers. A period still running moves with
    every play and every day (a rolling window, "days on the server"): its
    story stands for a week, as the nightly pass keeps it (wrapup_story
    _REFRESH_DAYS) - a story rewritten a minute ago said "numbers moved"
    again. Pure."""
    if not (row or {}).get("story") or row.get("story_hash") == facts.get("facts_hash"):
        return False
    if p.closed:
        return True
    try:
        at = row["story_at"] if isinstance(row["story_at"], datetime) else datetime.fromisoformat(row["story_at"])
    except (KeyError, TypeError, ValueError):
        return True
    return (now or datetime.utcnow()) - at > _STORY_KEEPS


def refreshing(user_id: int, scope: str, period: str) -> bool:
    """Whether this wrap-up's facts are being made new behind the answer."""
    return (int(user_id), scope, period) in _refreshing


async def _refresh_behind(user_id: int, is_admin: bool, scope: str, period: str) -> None:
    from types import SimpleNamespace
    try:
        await _compute(SimpleNamespace(id=user_id, is_admin=is_admin), scope, period)
    except Exception as e:  # noqa: BLE001 - the stored facts stay; the next open tries again
        logger.info("[wrapup] facts of %s/%s not refreshed: %s", scope, period, e)
    finally:
        _refreshing.discard((int(user_id), scope, period))


_NEIGHBOURS_EVERY = timedelta(minutes=30)
_neighbours_at: dict = {}


def _warm_neighbours(user, scope: str, period: str, zone) -> None:
    """While the member reads this period, the others they open next (the
    year, the last 30 days, the month just ended - wrapup_story.warm_periods)
    are computed behind the page, one after another: after an update every
    stored wrap-up is rebuilt, and the click on "2026 in review" waited a
    second time. Once per member and medium in half an
    hour; facts the page would answer with at once are left alone."""
    from src.services.bg_tasks import track_task
    from src.services.wrapup_story import warm_periods
    key, now = (int(user.id), scope), datetime.utcnow()
    if now - _neighbours_at.get(key, datetime.min) < _NEIGHBOURS_EVERY:
        return
    _neighbours_at[key] = now
    local = now
    try:
        from datetime import timezone
        local = now.replace(tzinfo=timezone.utc).astimezone(zone).replace(tzinfo=None) if zone else now
    except Exception:  # noqa: BLE001 - an unknown zone: the server's day decides which periods
        local = now
    todo = [p for p in warm_periods(local) if p != period]
    uid, admin = int(user.id), bool(user.is_admin)

    async def run():
        from types import SimpleNamespace
        from src.database.runner import run_read
        from src.services.wrapup_facts import FACTS_VERSION
        from src.services.wrapup_store import load
        who = SimpleNamespace(id=uid, is_admin=admin)
        for p in todo:
            try:
                row = await run_read(load, uid, scope, p)
                facts = row and row.get("facts")
                if (facts and facts.get("facts_version") == FACTS_VERSION and row.get("facts_at")
                        and datetime.utcnow() - row["facts_at"] < _STALE_OK):
                    continue        # the page answers with these at once (stale_ok)
                await current_facts(who, scope, p)
            except Exception as e:  # noqa: BLE001 - the member's own open computes it then
                logger.debug("[wrapup] %s/%s not made ready: %s", scope, p, e)
    if todo:
        track_task(run(), name=f"wrapup-neighbours-{uid}-{scope}")


async def _compute(user, scope: str, period: str) -> dict:
    """The period's facts computed and saved, once at a time: a page open,
    the computation behind an answer and the neighbours made ready all join
    the one already running for the same member and period. After a restart
    the click on "2026 in review" computed the year a second time beside the
    one the page had started behind the month - each took the other's CPU,
    and the year took very long. The computation
    outlives a page that gave up (shielded), so whoever asks next finds it
    done."""
    from src.services.bg_tasks import track_task
    key = (int(user.id), scope, period)
    task = _computing.get(key)
    if task is None or task.done():
        task = track_task(_build(user, scope, period), name=f"wrapup-compute-{key[0]}-{scope}-{period}")
        _computing[key] = task
        task.add_done_callback(lambda t: _computing.pop(key, None) if _computing.get(key) is t else None)
    return await asyncio.shield(task)


async def _build(user, scope: str, period: str) -> dict:
    from src.database.runner import run_read, run_write
    from src.services.wrapup_facts import build_wrapup_facts
    from src.services.wrapup_store import save_facts
    facts = await run_read(build_wrapup_facts, user.id, scope, period, is_admin=bool(user.is_admin))
    if not facts.get("empty"):
        facts.setdefault("extras", {})["sound_at"] = datetime.utcnow().isoformat()
        await _with_tops(user, scope, period, facts)
        await attach_posters(facts)
        await run_write(save_facts, user.id, scope, period, facts)
    return facts


async def current_facts(user: User, scope: str, period: str, stale_ok: bool = False) -> tuple:
    """(facts, stored row) — the stored facts while fresh, else recomputed,
    decorated with artwork and saved. ``stale_ok`` (the page): stored facts
    up to _STALE_OK old are answered at once and recomputed behind the
    answer (``refreshing``)."""
    from src.database.runner import run_read, run_write
    from src.services.wrapup_facts import FACTS_VERSION
    from src.services.wrapup_store import load, save_facts

    p = _period(scope, period, await _zone(user))
    if period.startswith("season:"):
        # the anime season's "finished" reads the series' aired episodes
        from src.services.proactive_messages import _get_sonarr_index
        await _get_sonarr_index()
    row = await run_read(load, user.id, scope, period)
    facts = row and row.get("facts")
    if facts and facts.get("facts_version") != FACTS_VERSION:
        facts = None          # built on older watch data: a closed year thaws once
    final = bool(facts) and _final(p, row)
    if final and await run_read(late_plays, user.id, p, facts):
        final, facts = False, None      # plays arrived inside a closed period: it thaws
    age = facts and row.get("facts_at") and datetime.utcnow() - row["facts_at"]
    if facts and not facts.get("empty") and period.startswith("year:") and _years_off(facts, period):
        # stored before the year was read against the years before it, or
        # read as the year before (a member east of UTC): added, not rebuilt
        # (a closed year's numbers and its story stay as they are)
        from src.services.wrapup_years import year_extras_for
        try:
            facts.setdefault("extras", {})["years"] = await run_read(year_extras_for, user.id, scope, period)
        except Exception as e:  # noqa: BLE001 - no year over year, the story stands
            logger.debug("[wrapup] years: %s", e)
            facts.setdefault("extras", {})["years"] = {}
        await attach_posters(facts)
        await run_write(save_facts, user.id, scope, period, facts)
    if final and not facts.get("empty") and _sound_due(scope, facts):
        # A closed period's sound is renewed while the nightly collection
        # still adds to it (services/wrapup_sonic): added, not rebuilt.
        from src.services.wrapup_sonic import sound_for
        ex = facts.setdefault("extras", {})
        try:
            sound = await run_read(sound_for, user.id, scope, period)
        except Exception as e:  # noqa: BLE001 - no sound, the story stands
            logger.debug("[wrapup] sound: %s", e)
            sound = None
        before = (ex.get("sound") or {}).get("coverage") or 0
        if sound:
            ex["sound"] = sound
        # nothing added since the last look (a song only ever imported is
        # never measured): the next one waits a week, not a night
        ex["sound_idle"] = ((ex.get("sound") or {}).get("coverage") or 0) <= before
        ex["sound_at"] = datetime.utcnow().isoformat()
        await run_write(save_facts, user.id, scope, period, facts)
    if facts and (final or (age is not None and age < _FRESH)):
        if not facts.get("empty") and "top_by_type" not in (facts.get("extras") or {}):
            # stored before the per-medium tops existed: added, not rebuilt
            # (a rebuild would change nothing the story was written for)
            await _with_tops(user, scope, period, facts)
            await attach_posters(facts)
            await run_write(save_facts, user.id, scope, period, facts)
        return facts, row
    if (stale_ok and facts and not facts.get("empty") and age is not None and age < _STALE_OK
            and "top_by_type" in (facts.get("extras") or {})):
        key = (int(user.id), scope, period)
        if key not in _refreshing:
            from src.services.bg_tasks import track_task
            _refreshing.add(key)
            track_task(_refresh_behind(user.id, bool(user.is_admin), scope, period),
                       name=f"wrapup-facts-{user.id}-{scope}-{period}")
        return facts, row
    return await _compute(user, scope, period), row


async def _with_tops(user: User, scope: str, period: str, facts: dict) -> None:
    """facts["extras"]["top_by_type"]: each medium's top five (presentation
    only, outside facts_hash - services/wrapup_facts.top_by_type)."""
    from src.database.runner import run_read
    from src.services.wrapup_facts import top_by_type
    try:
        tops = await run_read(top_by_type, user.id, scope, period)
    except Exception as e:  # noqa: BLE001 - no per-medium moments, the story stands
        logger.debug("[wrapup] tops per medium: %s", e)
        tops = {}
    facts.setdefault("extras", {})["top_by_type"] = tops


@router.get("")
async def get_wrapup(scope: str = "all", period: str = "30d",
                     user: User = Depends(get_current_user)):
    from src.database.runner import run_read
    from src.services.wrapup_facts import available
    from src.services.wrapup_insights import mine

    from src.services.household_compare import compare

    from src.services.user_language import ui_language, user_language

    facts, row = await current_facts(user, scope, period, stale_ok=True)
    zone = await _zone(user)
    _warm_neighbours(user, scope, period, zone)
    story = row and row.get("story")
    # One medium without a story of its own: the all-media story's slides of
    # that medium (services/wrapup_story.slice_story) - written once, sliced.
    if not story and scope != "all":
        from src.services.wrapup_store import load
        from src.services.wrapup_story import slice_story
        whole = await run_read(load, user.id, "all", period)
        story = slice_story(whole and whole.get("story"), scope)
        if story:
            row = {**(row or {}), "story_at": whole.get("story_at"), "story_source": whole.get("story_source"),
                   "story_hash": facts.get("facts_hash")}
    # The page's words in the user's language (UX design record 3.8): the
    # insights' claims, the traits' evidence, the milestones' phrases. The
    # stored facts stay English - the curator reads them.
    lang = await run_read(ui_language, user.id)
    return {
        "facts": await run_read(_in_language, facts, lang, user.id),
        # what is worth saying, ranked (services/wrapup_insights)
        "insights": mine(facts, lang=lang),
        "story": story,
        "story_stale": bool(story) and story_moved(_period(scope, period, zone), row, facts),
        # the language the story was written in, and the user's now: a
        # rewrite brings it into the new one
        "story_lang": (story or {}).get("lang"),
        "user_lang": await run_read(user_language, user.id),
        "story_at": row and row.get("story_at"),
        "story_source": row and row.get("story_source"),
        "generating": _running_task(user.id, scope, period),
        # the numbers shown are the stored ones and are being made new: the
        # page asks again in a moment
        "refreshing": refreshing(user.id, scope, period),
        "quotes": await run_read(_quotes_allowed, user.id),
        # opt-in, worked out on every open and never stored
        # (services/household_compare)
        "household": await run_read(compare, user.id, scope, period, facts),
        "milestones": await run_read(_milestones, user.id, period, lang),
        "decades_prev": await run_read(_decades_prev, user.id, scope, period),
        # every written story of a named period, and the one whose "ready"
        # moment it is and that was not played yet (services/wrapup_shelf)
        "shelf": await run_read(_shelf, user.id),
        "fresh": await run_read(_fresh_key, user.id),
        **(await run_read(available, user.id)),
    }


def _shelf(user_id: int) -> list:
    from src.services.wrapup_shelf import archive
    return archive(user_id)


def _fresh_key(user_id: int):
    from src.services.wrapup_shelf import fresh
    cards = fresh(user_id)
    return cards[0]["key"] if cards else None


@router.get("/soundtrack")
async def soundtrack(scope: str = "all", period: str = "30d", user: User = Depends(get_current_user)):
    """What plays under the story (services/wrapup_sound): the hero track and
    the music of each title, as signed same-origin URLs with where to start.
    Empty when the server has nothing - the story then plays silent."""
    from src.services import wrapup_sound as ws
    _period(scope, period, await _zone(user))
    sound = await ws.plan_for(user.id, scope, period)
    try:
        return ws.public(user.id, sound)
    except RuntimeError:            # no signing key yet: no links to hand out
        return {"hero": None, "titles": {}}


@router.get("/audio/{kind}/{key}")
async def audio(kind: str, key: str, request: Request, u: int = 0, exp: int = 0, sig: str = ""):
    """One track or theme of a member's story, streamed from the media
    server. No Bearer header (an <audio> element sends none): the signature
    names the member, the item and the hour it ends; the member must still
    be active. 404 for anything else, so the route says nothing about what
    exists."""
    from fastapi.responses import StreamingResponse
    from src.database.runner import run_read
    from src.services import wrapup_sound as ws
    if not ws.verify(u, kind, key, exp, sig) or not await run_read(_active, u):
        raise UserError(404, "err.not_found")
    try:
        opened = await ws.open_stream(kind, key, request.headers.get("range"))
    except Exception as e:  # noqa: BLE001 - the server is away: no music, not a 500
        logger.info("[wrapup] audio %s %s not streamed: %s", kind, key, e)
        opened = None
    if not opened:
        raise UserError(404, "err.not_found")
    status, headers, body, close = opened

    async def chunks():
        try:
            async for chunk in body:
                yield chunk
        finally:
            await close()      # the browser moved on: let the media server go too
    return StreamingResponse(chunks(), status_code=status, headers=headers)


def _active(user_id: int) -> bool:
    from src.database.connection import get_db_session
    with get_db_session() as db:
        row = db.query(User.is_active).filter(User.id == int(user_id)).first()
        return bool(row and row[0])


@router.post("/seen")
async def mark_seen(body: dict, user: User = Depends(get_current_user)):
    """A story was played, or its bell item put off: that period is off the
    bell and the sidebar opens on the member's own selection again."""
    from src.database.runner import run_write
    from src.services.wrapup_shelf import mark_seen as _mark
    try:
        await run_write(_mark, user.id, str(body.get("period") or ""))
    except ValueError:
        raise UserError(400, "err.wrapup.bad_period")
    return {"ok": True}


def _decades_prev(user_id: int, scope: str, period: str):
    """The decade shares of the year before, for a year's wrap-up whose
    previous year was built; None otherwise."""
    import re
    from src.services.wrapup_store import load
    m = re.fullmatch(r"year:(\d{4})", period or "")
    if not m:
        return None
    f = (load(user_id, scope, f"year:{int(m.group(1)) - 1}") or {}).get("facts") or {}
    return (f.get("eras") or {}).get("decades") or None


def _in_language(facts: dict, lang: str, user_id: int) -> dict:
    """The facts as the page shows them: the traits' evidence and the
    nanogenres in ``lang``. A copy; the stored facts are not touched. Blocking."""
    if lang == "en":
        return facts
    if facts.get("nanogenres"):
        facts = {**facts, "nanogenres": nanogenres_shown(user_id, facts["nanogenres"], lang)}
    if not facts.get("traits"):
        return facts
    from src.services.wrapup_facts import derive_traits
    said = {x["key"]: x["evidence"] for x in derive_traits(facts, datetime.utcnow(), lang=lang)}
    return {**facts, "traits": [{**x, "evidence": said.get(x["key"], x.get("evidence"))}
                                for x in facts["traits"]]}


def _milestones(user_id: int, period: str, lang: str = "en") -> dict:
    """The member's milestones (services/milestones): those reached in this
    period (the story's slide), the whole history (the page's timeline),
    with each one's phrase, and the kinds and the ones switched off."""
    from src.services import milestones as ms
    from src.services.user_time import user_zone_by_id
    from src.services.wrapup_facts import resolve_period
    p = resolve_period(period, zone=user_zone_by_id(user_id))

    def dress(m):
        return {**m, "phrase": ms.phrase(m, lang)}
    span = "year" if period.startswith("year:") else "month" if period.startswith("month:") else "period"
    marks = ms.in_period(user_id, p.start, p.end)
    if period != "all":             # "in the period" of all time says nothing new
        marks = sorted(marks + ms.period_marks(user_id, p.start, p.end, span),
                       key=lambda m: str(m["reached_at"]))
    return {"period": [dress(m) for m in marks],
            "history": [dress(m) for m in ms.history(user_id)],
            "kinds": list(ms.KINDS), "off": sorted(ms.kinds_off(user_id))}


@router.post("/milestones/kinds")
async def set_milestone_kind(body: dict, user: User = Depends(get_current_user)):
    """Switch one kind of milestone on or off for this member."""
    from src.database.runner import run_write
    from src.services import milestones as ms
    kind = str(body.get("kind") or "")
    if kind not in ms.KINDS:
        raise UserError(400, "err.wrapup.bad_milestone")
    off = await run_write(ms.set_kind, user.id, kind, bool(body.get("on")))
    return {"off": sorted(off)}


def _quotes_allowed(user_id: int) -> bool:
    from src.services.wrapup_writer import quotes_allowed
    return quotes_allowed(user_id)


def _task_id(user_id: int, scope: str, period: str) -> str:
    return f"wrapup-{user_id}-{scope}-{period}"


def _running_task(user_id: int, scope: str, period: str):
    from src.services.task_monitor import task_monitor
    tid = _task_id(user_id, scope, period)
    return next((t["id"] for t in task_monitor.get_running() if t["id"] == tid), None)


@router.post("/generate")
async def start_wrapup(body: dict, user: User = Depends(get_current_user)):
    """Have the curator write (or rewrite) this wrap-up in the background.
    One generation per (user, scope, period) at a time; the page follows it
    through /status/{task_id}."""
    from src.services.bg_tasks import track_task
    from src.services.task_monitor import task_monitor
    from src.services.wrapup_story import PHASES, generate_wrapup

    scope = str(body.get("scope") or "all")
    period = str(body.get("period") or "30d")
    _period(scope, period, await _zone(user))
    # No await between this check and create(): on the one event loop the
    # check-and-claim is atomic, and the task registry dies with the process,
    # so a crash leaves no stale claim behind (an app_state lock would).
    running = _running_task(user.id, scope, period)
    if running:
        return {"task_id": running}
    # Per-member budget: one generation per period at a time does not bound
    # a script that walks every week, month and year of five scopes.
    from src.services import rate_limit as _rl
    _rl.enforce("wrapup", user.id, _rl.WRAPUP_GENERATIONS_PER_10MIN, 600)
    tid = _task_id(user.id, scope, period)
    task = task_monitor.create(spec("task.wrapup.name", scope=scope, period=period), "wrapup",
                               total=len(PHASES), task_id=tid)
    task_monitor.start(task)

    track_task(generate_wrapup(user.id, scope, period, bool(user.is_admin), task), name=tid)
    return {"task_id": tid}


@router.get("/status/{task_id}")
def status(task_id: str, user: User = Depends(get_current_user)):
    """Where the generation is: the phase index the ticker lights up."""
    from src.services.task_monitor import task_monitor
    if not task_id.startswith(f"wrapup-{user.id}-"):
        raise UserError(404, "err.wrapup.no_task")
    t = next((x for x in task_monitor.get_all() if x["id"] == task_id), None)
    if t is None:
        raise UserError(404, "err.wrapup.no_task")
    logs = t.get("logs") or []
    return {"status": t["status"], "phase": t["processed"], "total": t["total"],
            "message": logs[-1]["msg"] if logs else None, "error": t["error"]}



@router.post("/prefs")
async def set_prefs(body: dict, user: User = Depends(get_current_user)):
    from src.database.runner import run_read, run_write
    from src.services.household_compare import consented, set_consent
    from src.services.wrapup_writer import quotes_allowed, set_quotes_allowed
    if "quotes" in body:
        await run_write(set_quotes_allowed, user.id, bool(body["quotes"]))
    if "household" in body:
        await run_write(set_consent, user.id, bool(body["household"]))
    return {"quotes": await run_read(quotes_allowed, user.id),
            "household": await run_read(consented, user.id)}


@router.post("/playlist")
async def push_playlist(body: dict, user: User = Depends(get_current_user)):
    """Put this wrap-up's titles into a playlist on the user's own account,
    on whichever media server this install runs (Plex or Jellyfin), and
    answer a link that plays it. A week's and a month's playlist is one
    rolling playlist each, named in the member's language
    (services/playlist_names), so a tap on the "Your week" card replaces last
    week's instead of piling up."""
    from src.database.runner import run_read
    from src.services.media_server import active_kind
    from src.services.playlist_names import name as playlist_name, names as playlist_names
    from src.services.plex_playlists import push_wrapup_playlist
    from src.services.server_links import attach_links
    from src.services.user_language import user_language

    scope = str(body.get("scope") or "all")
    period = str(body.get("period") or "30d")
    p = _period(scope, period, await _zone(user))
    # The stored facts, or fresh ones: a card's tap can come before the page
    # was ever opened for that week.
    facts, _row = await current_facts(user, scope, period)
    if not facts or facts.get("empty"):
        raise UserError(404, "err.wrapup.nothing_played")
    videos, seen = [], set()
    for t in facts.get("top") or []:
        if t["media_type"] != "music" and t["title"] not in seen:
            seen.add(t["title"])
            videos.append({"title": t["title"], "media_type": t["media_type"]})
    for key in ("comfort", "contrarian"):
        x = facts.get(key) or {}
        if x.get("title") and x.get("media_type") and x["title"] not in seen:
            seen.add(x["title"])
            videos.append({"title": x["title"], "media_type": x["media_type"]})
    # The period's most played songs, a hundred of them (services/wrapup_sound
    # .playlist_tracks) - it was the five the page lists.
    from src.services import wrapup_sound as ws
    tracks = await run_read(ws.playlist_tracks, user.id, scope, period)
    if not videos and not tracks:
        raise UserError(404, "err.wrapup.no_playlist_items")
    server = "Jellyfin" if active_kind() == "jellyfin" else "Plex"
    slot = {"week:": "wrapup_week", "month:": "wrapup_month"}.get(period[:period.find(":") + 1])
    name, aliases = None, ()
    if slot:
        name = playlist_name(slot, await run_read(user_language, user.id))
        aliases = tuple(sorted(playlist_names(slot) - {name}))
    if not slot:
        # "Curatarr Wrap-Up · 2026 in review" was English for everybody. In
        # the member's language now; the name in the other languages is
        # replaced with it, so nobody is left with two.
        from src.services.i18n import LANGUAGES
        from src.services.plex_playlists import WRAPUP_PLAYLIST_PREFIX
        lang = await run_read(user_language, user.id)
        name = WRAPUP_PLAYLIST_PREFIX + period_label(p, lang)
        aliases = tuple(sorted(({WRAPUP_PLAYLIST_PREFIX + period_label(p, x) for x in LANGUAGES}
                                | {WRAPUP_PLAYLIST_PREFIX + p.label}) - {name}))
    try:
        out = await push_wrapup_playlist(user, p.label, videos, tracks, name=name, aliases=aliases)
    except Exception as e:
        logger.warning("[wrapup] playlist push for %s failed: %s", user.plex_username, e)
        raise UserError(502, "err.wrapup.playlist_refused", server=server)
    if out.get("skipped") == "no_token":
        raise UserError(409, "err.wrapup.plex_relogin")
    if out.get("skipped") == "no_jellyfin_account":
        # It fell through to "not found in Plex" (UX audit).
        raise UserError(409, "err.wrapup.jf_unlinked")
    if out.get("skipped") == "no_server_access":
        raise UserError(409, "err.wrapup.no_write", server=server)
    if not out.get("pushed"):
        raise UserError(404, "err.wrapup.none_found", server=server)
    # A link that plays it (services/server_links); the key is the client's no longer.
    await attach_links(out["pushed"], playlist=True)
    for pl in out["pushed"]:
        pl.pop("key", None)
    return out
