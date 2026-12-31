"""The stored taste text: "[MOVIE] …" per category, always in English
(services/translations shows it in the member's language), and the line of
counts that stands in for a text no model could write."""
from __future__ import annotations

import re

from src.services.i18n import genre, t, word

_STATS_LINE = re.compile(r"You've watched (?P<count>\d+) items \((?P<pct>\d+%) avg completion\)\. "
                         r"Top genres: (?P<genres>.*?)\. (?:Recurring themes: (?P<themes>.*?)\. )?"
                         r"Frequently watched: (?P<titles>.*)\.", re.DOTALL)
_PART = re.compile(r"(?:^|\n\n)\[([A-Z]+)\] ")


def _line(lang: str, *, themes, **values) -> str:
    return t("taste.counts", lang, **values, themes=t("taste.counts_themes", lang, themes=themes) if themes else "")


def stats_line(watch_count: int, avg_completion: float, genres: str, themes: str, titles: str) -> str:
    return _line("en", count=watch_count, pct=f"{avg_completion:.0%}", genres=genres, titles=titles, themes=themes)


def is_stats_line(text: str) -> bool:
    return bool(_STATS_LINE.match(text or ""))


def read_stats_line(text: str, lang: str) -> str:
    """A line of counts in ``lang``; any other text as it is."""
    m = _STATS_LINE.fullmatch(text or "")
    if not m:
        return text
    genres = ", ".join(word(genre(g), lang) for g in m["genres"].split(", "))
    return _line(lang, **{**m.groupdict(), "genres": genres})


def split_parts(stored) -> list:
    """[("MOVIE", its text)] of a stored taste text."""
    bits = _PART.split(stored or "")
    return list(zip(bits[1::2], bits[2::2]))


def join_parts(parts: list) -> str:
    return "\n\n".join(f"[{tag}] {text}" for tag, text in parts)
