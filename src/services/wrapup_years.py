"""Curatarr — a year's Wrap-Up against the years before it.

A year alone says what was played; next to the years before it, it says who
stayed and what came and went (Steam's and Last.fm's year over year, Apple's
"loyalty", Spotify's "phases"):

* by year: each year's hours and its number one;
* staying: the title in the top five of its medium every year, for the
  longest unbroken run up to this year;
* newcomer: the title first played this year that took the most hours;
* loyal: the title played in the most months of this year;
* obsession: the title whose year fell almost wholly inside three weeks -
  and was over by the time the year was read.

Like every Wrap-Up fact these are decided here, in SQL and plain Python over
the member's own rows; the curator only phrases the cards they become
(services/wrapup_insights._years). Titles are ranked inside their own
medium: an artist's hours and a film's are not the same measure.

Where music is most of the listening, by hours an artist leads every year,
the title "always there" is that artist every month, and the newcomer and
the three weeks tend to be one and the same series. So: a year's row names the number
one of each medium; where there is film and series next to music, "always
there" is asked of those first; and the four tell four different titles.

Presentation and story material, kept in the facts' ``extras`` (outside the
hash, like the per-medium tops): a story written before these existed is
not "out of date". Blocking - the caller holds the session.
"""
from collections import defaultdict
from datetime import datetime, timedelta

TOP_N = 5                   # "in your top five", per medium
MAX_YEARS = 8               # rows of "your years"
MIN_YEAR_HOURS = 1.0        # a year with less is no year of the story
NEWCOMER_MIN_HOURS = 2.0
LOYAL_MIN_MONTHS = 4
LOYAL_MIN_OF = 6            # months of the year with any play, before "loyal" says anything
OBSESSION_DAYS = 21
OBSESSION_SHARE = 0.8       # of the title's year inside the window
OBSESSION_MIN_HOURS = 3.0
OBSESSION_MIN_DAYS = 5      # a film watched once, a series binged in a weekend: no obsession
VIDEO = ("anime", "show", "movie")
OBSESSION_POOL = 40         # the year's most played titles are looked at


def _h(ms) -> float:
    return round((ms or 0) / 3_600_000, 1)


def year_extras(db, W, ms, user_id: int, types, year: int, now: datetime) -> dict:
    """The year ``year`` against the member's earlier years, as the module
    says. Keys without enough behind them are left out; {} when nothing
    stands."""
    from sqlalchemy import func
    from src.services.wrapup_facts import a_play
    from src.services.user_time import local_sql, to_utc, user_zone
    key = func.coalesce(W.series_title, W.title)
    # Years, months and days on the member's own clock, as the wrap-up's own
    # window is: counted in UTC, the hour before a Berlin New Year belonged
    # to the old year here and to the new one on the page.
    zone = user_zone(db, user_id)
    end = to_utc(datetime(year + 1, 1, 1), zone)
    first = db.query(func.min(W.viewed_at)).filter(W.user_id == user_id).scalar()
    at = local_sql(W.viewed_at, zone, first, end) if first and first < end else W.viewed_at
    mine = (W.user_id == user_id, W.media_type.in_(types), a_play(W), W.viewed_at < end)
    yr = func.strftime("%Y", at)
    per: dict = defaultdict(dict)                       # year -> {(title, medium): ms}
    for y, k, mt, v in db.query(yr, key, W.media_type, func.sum(ms)).filter(*mine).group_by(yr, key, W.media_type):
        if y and k and v:
            per[int(y)][(k, mt)] = int(v)
    this = per.get(year) or {}
    if not this:
        return {}
    out: dict = {}

    def ranked(y, mt=None):
        return sorted((kv for kv in (per.get(y) or {}).items() if mt is None or kv[0][1] == mt),
                      key=lambda kv: -kv[1])

    years = sorted(y for y, d in per.items() if _h(sum(d.values())) >= MIN_YEAR_HOURS)
    if len(years) >= 2 and year in years:
        rows = []
        for y in years[-MAX_YEARS:]:
            (k, mt), v = ranked(y)[0]
            row = {"year": y, "hours": _h(sum(per[y].values())),
                   "top": {"title": k, "media_type": mt, "hours": _h(v)}}
            if len(types) > 1:
                # each medium's own number one: by hours an artist leads every year
                row["tops"] = {m: {"title": r[0][0][0], "hours": _h(r[0][1])}
                               for m in types for r in [ranked(y, m)] if r}
            rows.append(row)
        out["by_year"] = rows

        top = {y: {mt: [k for (k, _mt), _v in ranked(y, mt)[:TOP_N]] for mt in types} for y in years}
        best = None
        for mt in types:
            for k in top[year].get(mt, []):
                run = 1
                while (year - run) in top and k in top[year - run].get(mt, []):
                    run += 1
                if run >= 2 and (best is None or (run, this[(k, mt)]) > best[0]):
                    best = ((run, this[(k, mt)]), k, mt)
        if best:
            (run, v), k, mt = best
            out["staying"] = {"title": k, "media_type": mt, "years": run, "since": year - run + 1, "hours": _h(v)}
    told = {(out["staying"]["title"], out["staying"]["media_type"])} if out.get("staying") else set()

    # ── inside the year: who was always there, what burned out ──────────────
    start = to_utc(datetime(year, 1, 1), zone)
    inside = (*mine, W.viewed_at >= start)
    mo = func.strftime("%m", at)
    months: dict = defaultdict(set)
    all_months = set()
    for m, k, mt in db.query(mo, key, W.media_type).filter(*inside).group_by(mo, key, W.media_type):
        if m and k:
            months[(k, mt)].add(m)
            all_months.add(m)
    if len(all_months) >= LOYAL_MIN_OF and months:
        # film, series and anime first where there are any: an artist played
        # every month is true of every listener and says little
        for group in ([m for m in VIDEO if m in types], list(types)):
            cands = [x for x in months if x[1] in group and x not in told and len(months[x]) >= LOYAL_MIN_MONTHS]
            if cands:
                kv = max(cands, key=lambda x: (len(months[x]), this.get(x, 0)))
                told.add(kv)
                out["loyal"] = {"title": kv[0], "media_type": kv[1], "months": len(months[kv]),
                                "of_months": len(all_months), "hours": _h(this.get(kv, 0))}
                break

    pool = [kv for kv, v in ranked(year)[:OBSESSION_POOL] if _h(v) >= OBSESSION_MIN_HOURS and kv not in told]
    if pool:
        names = list({k for k, _mt in pool})
        day = func.date(at)
        days: dict = defaultdict(dict)
        for d, k, mt, v in (db.query(day, key, W.media_type, func.sum(ms))
                            .filter(*inside, W.series_title.in_(names) | (W.series_title.is_(None) & W.title.in_(names)))
                            .group_by(day, key, W.media_type)):
            if d and v and (k, mt) in this:
                days[(k, mt)][datetime.strptime(str(d)[:10], "%Y-%m-%d")] = int(v)
        over_by = min(now, end) - timedelta(days=OBSESSION_DAYS)     # still running is no "and then never again"
        best = None
        for kv in pool:
            ds = sorted(days.get(kv, {}).items())
            total = sum(v for _d, v in ds)
            if len(ds) < OBSESSION_MIN_DAYS or not total:
                continue
            lo, run = 0, 0
            for hi, (d, v) in enumerate(ds):
                run += v
                while (d - ds[lo][0]).days >= OBSESSION_DAYS:
                    run -= ds[lo][1]
                    lo += 1
                if run / total >= OBSESSION_SHARE and ds[-1][0] <= over_by and (best is None or run > best[0]):
                    best = (run, kv, ds[lo][0], d, run / total, hi - lo + 1)
        if best:
            run, (k, mt), first, last, share, n = best
            told.add((k, mt))
            out["obsession"] = {"title": k, "media_type": mt, "hours": _h(run), "share": round(share, 2),
                                "start": first.date().isoformat(), "end": last.date().isoformat(), "days": n}

    # the newcomer last: the most played title first played this year that the
    # other three did not already tell
    before = {key_ for y in per if y < year for key_ in per[y]}
    if before and "by_year" in out:
        new = [(kv, v) for kv, v in ranked(year)
               if kv not in before and kv not in told and _h(v) >= NEWCOMER_MIN_HOURS]
        if new:
            (k, mt), v = new[0]
            place = [kk for (kk, _mt), _v in ranked(year, mt)].index(k) + 1
            out["newcomer"] = {"title": k, "media_type": mt, "hours": _h(v), "rank": place}
    return out


def year_extras_for(user_id: int, scope: str, period_key: str, now=None) -> dict:
    """year_extras for a stored wrap-up that was built before they existed
    (routers/wrapup adds them, the facts are not rebuilt). {} for a period
    that is no year. Blocking."""
    from src.database import orphaned
    from src.database.connection import get_db_session
    from src.database.models import WatchHistoryEntry as W
    from src.services.wrapup_facts import played_ms_sql, scope_types
    if not str(period_key).startswith("year:"):
        return {}
    with get_db_session() as db:
        orphaned.include(db)
        return year_extras(db, W, played_ms_sql(W), user_id, scope_types(scope), int(period_key[5:]),
                           now or datetime.utcnow())
