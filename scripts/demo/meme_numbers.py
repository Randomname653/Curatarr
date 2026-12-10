"""Joke numbers for the README frames (scripts/capture_screenshots.py).

The demo runs on a real library, so every count and size the app draws
(titles in the Knowledge Base, gigabytes on a poster, reclaimable space,
badge counters) would be real ones. Before each shot the capture script
hands every visible text to a ``Masker``, which swaps those numbers for
obvious meme values (69 %, 420, 1,337, 9,001, 404, 80.08 GB ...) and writes
the result back into the page. Nobody can take a frame for real data.

What stays as it is:

* numbers below 10 (except sizes and percentages);
* four-digit years 1900-2099 (``1968``), unless a count word follows;
* dates (``2026-10-25``, ``10/25/2026``, ``Oct 25``), clock times
  (``21:00``, ``9 PM``) and durations (``45 min``, ``3 h``, ``30 days``);
* version strings (``v1.3.0``, ``1.3.0``);
* episode and position markers (``S01E03``, ``E3``, ``Season 2``,
  ``Episode 12``, ``Top 10``, ``#3``);
* ratings (``7.8``, ``8.1/10``) and anything glued to a letter
  (``1080p``, ``x265``, ``HDR10``, ``4K``, ``Band H-7``);
* 0 and 100 %, 0 GB.

One ``Masker`` per frame: the same original number gets the same joke
number everywhere in that frame, and "N of M" stays plausible (N <= M:
"420 of 690", "690 of 690"). The tables below are the whole rule set;
tests/test_demo_meme_numbers.py runs them on sample strings.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

# ── the meme set ────────────────────────────────────────────────────────────
COUNTS = (420, 69, 1337, 9001, 666, 404, 2077, 8008, 42, 67, 690, 670, 6967,
          4200, 6900, 13370, 42069, 69420)
# a count word after the number picks its own joke where it can
NOUN_HINTS = (
    (re.compile(r"(?:movies?|films?)\b", re.I), 690),
    (re.compile(r"(?:shows?|series)\b", re.I), 670),
    (re.compile(r"(?:music|tracks?|songs?|albums?)\b", re.I), 6967),
    (re.compile(r"artists?\b", re.I), 1337),
    (re.compile(r"(?:needs?\s+attention|to\s+review|pending)\b", re.I), 42),
    (re.compile(r"(?:not\s+found|missing|failed|errors?)\b", re.I), 404),
)
# "N of M": M from the tops, N from the lows below it
PAIR_TOPS = (690, 1337, 9001, 6967, 670, 2077, 8008, 4200, 6900, 420)
PAIR_LOWS = (420, 69, 42, 404, 67, 666, 13)
PERCENTS = ("69", "42", "67", "13.37", "4.20")
SIZES = {
    "B": ("404", "420"),
    "KB": ("420", "69", "1337"),
    "MB": ("420", "69", "666", "404", "80.08"),
    "GB": ("69.0", "42", "80.08", "4.20", "420", "13.37"),
    "TB": ("4.20", "6.9", "13.37", "42"),
    "PB": ("4.20", "6.9"),
    "bps": ("42", "69", "420"),
}
COMPACT = ("69", "4.20", "13.37", "42", "80.08")       # 1.2K plays -> 4.20K plays

# Values that are already jokes: a second pass leaves them alone, so
# masking a masked frame changes nothing (the capture checks that).
_LEAVE_COUNTS = set(COUNTS) | set(PAIR_TOPS) | set(PAIR_LOWS)

# ── the shapes ──────────────────────────────────────────────────────────────
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_MON = (r"(?:January|February|March|April|May|June|July|August|September|October|November|December"
        r"|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)\.?(?![a-z])")
_UNIT = r"[KMGTP]i?B|[kKMG]bps|[kKMG]b/s|B"
_DUR = (r"ms|s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?|d|days?|wk|weeks?|mo|months?|"
        r"yrs?|years?|fps|Hz|kHz|bit|ch|px|x|×|°")
_COUNT_WORD = re.compile(
    r"\s*(?:titles?|movies?|films?|shows?|series|episodes?|seasons?|tracks?|songs?|albums?|artists?|"
    r"items?|rows?|vectors?|plays?|files?|proposals?|candidates?|entries|entry|matches|findings?|"
    r"records?|members?|users?|genres?|need|downloaded|missing|pending|left|total|in\s+library)\b", re.I)

_RX = re.compile(
    r"(?P<keep>"
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?"                 # ISO date
    r"|\d{1,2}[./]\d{1,2}[./]\d{2,4}"                                   # 10/25/2026
    r"|\d{1,2}:\d{2}(?::\d{2})?(?:\s?[AaPp]\.?[Mm]\.?)?"                # 21:00, 9:41 PM
    r"|\d{1,2}\s?[AaPp]\.?[Mm]\b\.?"                                    # 9 PM
    r"|v?\d+(?:\.\d+){2,}(?:[-+][\w.]+)?"                               # 1.3.0
    r"|\bv\d+(?:\.\d+)?"                                                # v2
    r"|" + _MON + r"\s\d{1,2}(?:st|nd|rd|th)?(?:,?\s\d{4})?"             # Oct 25, 2026
    r"|\d{1,2}(?:st|nd|rd|th)?\.?\s" + _MON + r"(?:\s\d{4})?"            # 25 Oct 2026
    r"|(?:" + _NUM + r")\s?/\s?(?:5|10|100)(?![\d,.])"                   # 8.1/10
    r"|\b(?i:season|episode|ep\.?|part|vol\.?|chapter|top|page|no\.|staffel|folge)\s?\d+"
    r"|\#\d+"
    r"|(?:" + _NUM + r")\s?(?:" + _DUR + r")(?![A-Za-z])"              # 45 min, 3 h
    r")"
    r"|(?P<n>" + _NUM + r")\s?(?:of|out\s+of|/)\s?(?P<m>" + _NUM + r")"     # 3,000 of 5,000
    r"|(?P<s>" + _NUM + r")(?P<ssp>[   ]?)(?P<unit>" + _UNIT + r")(?![A-Za-z])"
    r"|(?P<p>" + _NUM + r")(?P<psp>[   ]?)%"
    r"|(?P<k>\d+(?:\.\d+)?)(?P<kunit>[KMB])(?![A-Za-z])"                 # 1.2K (compact)
    r"|(?P<c>" + _NUM + r")"
)


def _val(s: str) -> float:
    return float(s.replace(",", ""))


def _glued(text: str, start: int, end: int, trailing: bool = True) -> bool:
    """A number that is part of a word or a code: 1080p, x265, HDR10,
    H.264, Band H-7, 3840×2160."""
    before = text[start - 1] if start else ""
    if before and (before.isalpha() or before in "._×"):
        return True
    if before in "-–" and start >= 2 and text[start - 2].isalpha():
        return True
    after = text[end] if end < len(text) else ""
    return trailing and bool(after) and (after.isalpha() or after in "×_")


def _fmt(meme: int, original: str) -> str:
    return f"{meme:,}" if ("," in original or meme >= 10000) else str(meme)


class Masker:
    """One frame's mapping. ``mask(text)`` returns the text with its
    household numbers swapped; ``title=True`` is for a text that may be a
    library title ("12 Film BA"): there only numbers that are clearly
    counts or sizes are swapped."""

    def __init__(self):
        self.counts: dict = {}
        self.used: set = set()
        self.pct: dict = {}
        self.sizes: dict = {}
        self.compact: dict = {}

    # ── mappings ────────────────────────────────────────────────────────────
    def _pick(self, options: Iterable[int], below: Optional[int] = None) -> Optional[int]:
        for o in options:
            if o not in self.used and (below is None or o < below):
                return o
        return None

    def _count(self, v: float, hint: Optional[int] = None) -> Optional[int]:
        if v in self.counts:
            return self.counts[v]
        if v < 10:
            return None
        if v in _LEAVE_COUNTS:
            meme = int(v)
        else:
            meme = (hint if hint is not None and hint not in self.used else None) \
                or self._pick(COUNTS) or COUNTS[len(self.counts) % len(COUNTS)]
        self.counts[v] = meme
        self.used.add(meme)
        return meme

    def _pair(self, n: float, m: float, hint: Optional[int]) -> tuple:
        if m < 10 or n > m:
            return self._count(n), self._count(m, hint)
        if m in self.counts:
            mm = self.counts[m]
        elif m in _LEAVE_COUNTS:
            mm = self._count(m)
        else:
            top = hint if hint is not None and hint not in self.used and hint >= 42 else self._pick(PAIR_TOPS)
            mm = self._count(m, top)
        if n == m:
            return mm, mm
        if n < 10:
            return None, mm
        if n in self.counts:
            return self.counts[n], mm
        if n in _LEAVE_COUNTS and n < mm:
            return self._count(n), mm
        low = self._pick(PAIR_LOWS, below=mm) or self._pick(COUNTS, below=mm) or 13
        self.counts[n] = low
        self.used.add(low)
        return low, mm

    @staticmethod
    def _hint(text: str, end: int) -> Optional[int]:
        tail = text[end:end + 24].lstrip()
        for rx, meme in NOUN_HINTS:
            if rx.match(tail):
                return meme
        return None

    def _rotate(self, table: dict, key, options: tuple, original: str) -> Optional[str]:
        if original in options:
            return None
        if key not in table:
            free = [o for o in options if o not in table.values()]
            table[key] = free[0] if free else options[len(table) % len(options)]
        return table[key]

    # ── the pass ────────────────────────────────────────────────────────────
    def mask(self, text: str, title: bool = False) -> str:
        if not text or not any(ch.isdigit() for ch in text):
            return text
        return _RX.sub(lambda mt: self._one(text, mt, title), text)

    def prime(self, contexts: Iterable[str]) -> None:
        """Read the frame's surrounding texts first (a row, a card), so a
        pair split over two elements ("<b>3,000</b> of 5,000") gets its
        plausible mapping before either half is masked alone."""
        for ctx in dict.fromkeys(c for c in contexts if c):
            self.mask(ctx)

    def _one(self, text: str, mt: re.Match, title: bool) -> str:
        whole = mt.group(0)
        if mt.group("keep") is not None:
            return whole
        start, end = mt.span()
        if mt.group("n") is not None:
            if _glued(text, start, end):
                return whole
            n_s, m_s = mt.group("n"), mt.group("m")
            nn, mm = self._pair(_val(n_s), _val(m_s), self._hint(text, end))
            out = whole
            # rebuild from the right so the left offsets stay valid
            ms, me = mt.span("m")
            out = out[:ms - start] + (_fmt(mm, m_s) if mm is not None else m_s) + out[me - start:]
            ns, ne = mt.span("n")
            out = out[:ns - start] + (_fmt(nn, n_s) if nn is not None else n_s) + out[ne - start:]
            return out
        if mt.group("s") is not None:
            if _glued(text, start, end, trailing=False):
                return whole
            s, unit = mt.group("s"), mt.group("unit")
            if _val(s) == 0:
                return whole
            key = "bps" if unit.endswith(("bps", "b/s")) else unit.replace("i", "").upper()
            meme = self._rotate(self.sizes, (key, _val(s)), SIZES.get(key, SIZES["GB"]), s)
            return whole if meme is None else meme + mt.group("ssp") + unit
        if mt.group("p") is not None:
            if _glued(text, start, end, trailing=False):
                return whole
            p = mt.group("p")
            if _val(p) in (0, 100):
                return whole
            meme = self._rotate(self.pct, _val(p), PERCENTS, p)
            return whole if meme is None else meme + mt.group("psp") + "%"
        if mt.group("k") is not None:
            k, unit = mt.group("k"), mt.group("kunit")
            if _glued(text, start, end, trailing=False) or (unit == "K" and k in ("4", "8")):
                return whole                                       # 4K, 8K: resolutions
            meme = self._rotate(self.compact, (unit, _val(k)), COMPACT, k)
            return whole if meme is None else meme + unit
        c = mt.group("c")
        if _glued(text, start, end):
            return whole
        v = _val(c)
        counted = bool(_COUNT_WORD.match(text, end))
        if "," not in c and "." not in c and len(c) == 4 and 1900 <= v <= 2099 and not counted:
            return whole                                           # a year
        if title and not counted:
            # a title keeps its numbers ("12 Film BA"); a badge "(12)" or
            # a count followed by a plain word ("6000 titles") is swapped
            boxed = text[start - 1:start] == "(" and text[end:end + 1] == ")"
            nxt = text[end:].lstrip()
            if not boxed and (not nxt or not nxt[0].islower()):
                return whole
        meme = self._count(v, self._hint(text, end))
        return whole if meme is None else _fmt(meme, c)
