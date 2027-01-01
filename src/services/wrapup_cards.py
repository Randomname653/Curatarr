"""Curatarr — the Wrap-Up's small moments on the chat landing (UX design
record, stages 3.3 / 3.4).

The Wrap-Up had one door, the sidebar; a week or a month never came to the
member. These cards do, at the moments they belong to, on the member's
clock, and say only what the facts say:

* "Your week" - Sunday from 17:00 to the end of Monday: the week's hours,
  the days with something on, what most of it was, a genre new to them.
  Deterministic; no model; only when the week reached the Wrap-Up's own
  threshold (five plays, three hours), so a quiet week gets no card rather
  than a small number;
* "Your month is ready" - the first seven days of a month, once the month's
  story is written (the custodian writes it ahead on the 1st, a mini story;
  services/wrapup_story.due_wrapups). Loading the page never writes one;
* "Your year is ready" - from 1 December to 14 January, once the year's story
  is written.

No streaks, no "you missed", nothing about a gap: a card is either there to
enjoy or not there. Every card can be hidden. The words come in the language
the member writes to the curator in (en/de, services/user_language).
"""
import time
from datetime import datetime, timedelta
from typing import Optional

from src.services.i18n import genre, table, word

_WEEK_TTL_S = 1800
_week_cache: dict = {}          # (user id, week key) -> (monotonic, card or None)

_TEXT = table("wrapup.bell", ("week", "week_line", "most", "new", "month_ready", "month_line",
                              "year_ready", "year_line"))
_MONTHS = table("common.month", size=12)


def _t(lang: str) -> dict:
    return _TEXT.get(lang) or _TEXT["en"]


_BUTTONS = table("wrapup.bell_btn", ("play", "later"))


def button_words(lang: str) -> dict:
    """The bell's buttons for a ready wrap-up (services/wrapup_shelf)."""
    return _BUTTONS.get(lang) or _BUTTONS["en"]


def _num(h: float, lang: str = "en") -> str:
    """8.4 → '8.4' / '8,4'; 12.6 → '13': a card rounds to whole hours from ten."""
    from src.services.wrapup_claims import num
    return num(round(h) if h >= 10 else round(h, 1), lang)


def week_due(local: datetime) -> Optional[datetime]:
    """The week the card is about at this wall-clock moment: Sunday from
    17:00 the week now ending, Monday the week just ended; None otherwise."""
    wd = local.weekday()
    if wd == 6 and local.hour >= 17:
        return local
    if wd == 0:
        return local - timedelta(days=1)
    return None


def week_card(user_id: int, now: Optional[datetime] = None, zone=None,
              lang: Optional[str] = None) -> Optional[dict]:
    """{"kind": "week", "key", "label", "lines": [...]} or None. Blocking."""
    from src.services.chat_starters import local_now
    from src.services.user_language import user_language
    from src.services.user_time import user_zone_by_id
    from src.services.wrapup_facts import card_facts, week_key
    now = now or datetime.utcnow()
    local = local_now(zone or user_zone_by_id(user_id), now)
    day = week_due(local)
    if day is None:
        return None
    key = week_key(day)
    hit = _week_cache.get((user_id, key))
    if hit and time.monotonic() - hit[0] < _WEEK_TTL_S:
        facts = hit[1]
    else:
        facts = card_facts(user_id, "all", key, now=now)
        _week_cache[(user_id, key)] = (time.monotonic(), facts)
    if facts.get("empty") or not facts.get("eligible"):
        return None
    lang = lang or user_language(user_id)
    tx = _t(lang)
    tempo = facts.get("tempo") or {}
    lines = [tx["week_line"].format(hours=_num(tempo.get("hours") or 0, lang), days=tempo.get("active_days") or 0)]
    top = (facts.get("top") or [None])[0]
    if top and top.get("hours"):
        lines.append(tx["most"].format(title=top["title"], hours=_num(top["hours"], lang)))
    new = ((facts.get("genres") or {}).get("first_time") or [None])[0]
    if new:
        lines.append(tx["new"].format(genre=word(genre(new), lang)))
    return {"kind": "week", "key": key, "label": tx["week"], "lines": lines}


def _written(user_id: int, key: str) -> bool:
    """Whether the member's "all" wrap-up for ``key`` has a story stored."""
    from src.services.wrapup_store import load
    row = load(user_id, "all", key)
    return bool(row and row.get("story"))


def month_card(user_id: int, now: Optional[datetime] = None, zone=None,
               lang: Optional[str] = None) -> Optional[dict]:
    """"Your October is ready": the first days of a month on the member's
    clock, once the month just ended has its story (wrapup_story writes it
    ahead on the 1st). None otherwise. Blocking."""
    from src.services.chat_starters import local_now
    from src.services.user_language import user_language
    from src.services.user_time import user_zone_by_id
    from src.services.wrapup_story import MONTH_STORY_DAYS
    local = local_now(zone or user_zone_by_id(user_id), now or datetime.utcnow())
    if local.day > MONTH_STORY_DAYS:
        return None
    y, m = (local.year, local.month - 1) if local.month > 1 else (local.year - 1, 12)
    key = f"month:{y}-{m:02d}"
    if not _written(user_id, key):
        return None
    lang = lang or user_language(user_id)
    tx = _t(lang)
    name = (_MONTHS.get(lang) or _MONTHS["en"])[m - 1]
    return {"kind": "month", "key": key, "label": tx["month_ready"].format(label=name),
            "lines": [tx["month_line"]]}


def year_card(user_id: int, now: Optional[datetime] = None, zone=None,
              lang: Optional[str] = None) -> Optional[dict]:
    """"Your 2026 is ready": from 1 December (the year's story is written
    ahead from then) to 14 January, once the year has its story. Blocking."""
    from src.services.chat_starters import local_now
    from src.services.user_language import user_language
    from src.services.user_time import user_zone_by_id
    local = local_now(zone or user_zone_by_id(user_id), now or datetime.utcnow())
    if local.month == 12:
        year = local.year
    elif local.month == 1 and local.day <= 14:
        year = local.year - 1
    else:
        return None
    key = f"year:{year}"
    if not _written(user_id, key):
        return None
    tx = _t(lang or user_language(user_id))
    return {"kind": "year", "key": key, "label": tx["year_ready"].format(year=year),
            "lines": [tx["year_line"]]}


def moments(user_id: int, now: Optional[datetime] = None, zone=None,
            lang: Optional[str] = None) -> list:
    """Every card that belongs to this moment, the year first. Blocking."""
    return [c for c in (year_card(user_id, now, zone, lang), month_card(user_id, now, zone, lang),
                        week_card(user_id, now, zone, lang)) if c]
