"""Curatarr — the Wrap-Up's shelf: every written story kept, the fresh one
announced until it was seen.

* ``archive`` - the member's written wrap-ups of a named period (a week, a
  month, an anime season, a year), newest period first: the page's "Your
  wrap-ups" row. Nothing is ever taken off it (Spotify, YouTube and
  PlayStation close their windows in January; a self-hosted shelf does not
  have to).
* ``fresh`` - the month or year whose "is ready" moment it is now
  (services/wrapup_cards: the month in its first days, the year from
  1 December) and that the member has neither played nor put off. It is what
  the bell announces and what the sidebar opens on, instead of the member's
  last selection, while it lasts.
* ``mark_seen`` - played, or "Not now": the period is off the bell for good.
  Kept by period key, not by story version, so the year rewritten every week
  in December does not come back each Monday.

Kept per member in app_state ``wrapup_seen:user_id=N`` (a list of period
keys). Blocking - run_read / run_write.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Optional

_SEEN = "wrapup_seen:user_id={uid}"
_SEEN_MAX = 60                  # a few years of months; older keys are long past their moment
_NAMED = re.compile(r"(week|month|season|year):(\d{4})(?:-(W?\d{2}|winter|spring|summer|fall))?")
_SEASON_MONTH = {"winter": 1, "spring": 4, "summer": 7, "fall": 10}


def _sort_key(key: str) -> tuple:
    """(year, month, rank) of a named period, for newest-first: a year sorts
    after its last month, a week inside its month."""
    m = _NAMED.fullmatch(key or "")
    if not m:
        return (0, 0, 0)
    kind, year, rest = m.group(1), int(m.group(2)), m.group(3) or ""
    if kind == "year":
        return (year, 13, 0)
    if kind == "month":
        return (year, int(rest), 2)
    if kind == "season":
        return (year, _SEASON_MONTH.get(rest, 0) + 2, 3)
    week = int(rest.lstrip("W") or 0)
    return (year, min(12, (week * 7) // 31 + 1), 1)


def seen(user_id: int) -> set:
    from src.services.app_state import get_state
    try:
        keys = json.loads(get_state(_SEEN.format(uid=user_id)) or "[]")
        return {k for k in keys if isinstance(k, str)}
    except (ValueError, TypeError):
        return set()


def mark_seen(user_id: int, period_key: str) -> None:
    from src.services.app_state import get_state, set_state
    if not _NAMED.fullmatch(period_key or ""):
        raise ValueError(f"not a named period: {period_key!r}")
    try:
        keys = [k for k in json.loads(get_state(_SEEN.format(uid=user_id)) or "[]") if isinstance(k, str)]
    except (ValueError, TypeError):
        keys = []
    if period_key not in keys:
        keys.append(period_key)
    set_state(_SEEN.format(uid=user_id), json.dumps(keys[-_SEEN_MAX:]))


def archive(user_id: int) -> list:
    """[{"key", "kind", "story_at"}] - the member's written wrap-ups of
    named periods (all media), newest period first."""
    from src.database.connection import get_db_session
    from src.database.models import Wrapup
    with get_db_session() as db:
        rows = (db.query(Wrapup.period_key, Wrapup.story_at)
                .filter(Wrapup.user_id == user_id, Wrapup.scope == "all",
                        Wrapup.story_json.isnot(None)).all())
    out = [{"key": k, "kind": k.split(":", 1)[0], "story_at": at.isoformat() if at else None}
           for k, at in rows if _NAMED.fullmatch(k or "")]
    return sorted(out, key=lambda r: _sort_key(r["key"]), reverse=True)


def fresh(user_id: int, now: Optional[datetime] = None, zone=None,
          lang: Optional[str] = None) -> list:
    """The month and year cards of this moment whose story the member has
    not played or put off yet, the month first (it is the closed one; the
    year in December is still "so far"). [{"key", "kind", "label", "lines"}]."""
    from src.services.wrapup_cards import month_card, year_card
    done = seen(user_id)
    cards = [month_card(user_id, now, zone, lang), year_card(user_id, now, zone, lang)]
    return [c for c in cards if c and c["key"] not in done]


def bell_items(user) -> list:
    """The bell's "Your November is ready" items (services/notifications):
    Play opens the story, Not now puts it off for good."""
    from src.services.user_language import user_language
    from src.services.wrapup_cards import button_words
    lang = user_language(user.id)
    words = button_words(lang)
    return [{"id": f"wrapup:{c['key']}", "kind": "wrapup", "severity": "info",
             "title": c["label"], "text": " ".join(c.get("lines") or []),
             "action": {"key": "wrapup_play", "label": words["play"], "arg": c["key"]},
             "secondary": {"key": "wrapup_later", "label": words["later"], "arg": c["key"]}}
            for c in fresh(user.id, lang=lang)]
