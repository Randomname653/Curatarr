"""The line of counts that stands in for a taste text no model could write."""
from __future__ import annotations

import re

from src.services.i18n import t

_STATS_LINE = re.compile(r"You've watched \d+ items \(\d+% avg completion\)\. Top genres: "
                         r"|Du hast \d+ Titel gesehen oder gehört \(im Schnitt \d+% davon\)")


def stats_line(watch_count: int, avg_completion: float, genres: str, themes: str, titles: str,
               lang: str = "en") -> str:
    return t("taste.counts", lang, count=watch_count, pct=f"{avg_completion:.0%}", genres=genres, titles=titles,
             themes=t("taste.counts_themes", lang, themes=themes) if themes else "")


def is_stats_line(text: str) -> bool:
    return bool(_STATS_LINE.match(text or ""))
