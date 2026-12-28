"""The line of counts that stands in for a taste text no model could write."""
from __future__ import annotations

import re

_STATS_LINE = re.compile(r"You've watched \d+ items \(\d+% avg completion\)\. Top genres: ")


def stats_line(watch_count: int, avg_completion: float, genres: str, themes: str, titles: str) -> str:
    return (
        f"You've watched {watch_count} items ({avg_completion:.0%} avg completion). "
        f"Top genres: {genres}. "
        + (f"Recurring themes: {themes}. " if themes else "")
        + f"Frequently watched: {titles}."
    )


def is_stats_line(text: str) -> bool:
    return bool(_STATS_LINE.match(text or ""))
