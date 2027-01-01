"""A subtitle file is written by a stranger: reading one takes time in step
with its length, whatever is in it. ``re`` holds the GIL, so a slow pattern
stops every request, also from a worker thread.

    python tests/test_subtitle_hostile_file.py
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _harness import check  # noqa: E402

from src.services import subtitle_signals as ss  # noqa: E402

LIMIT_S = 1.0


def _stamp(s: int) -> str:
    return f"{s // 3600:02}:{s // 60 % 60:02}:{s % 60:02}"


def _srt(extra: str) -> str:
    """A full track of 200 cues, one of them with ``extra`` in it."""
    return "\n".join(
        f"{i + 1}\n{_stamp(i * 25)},000 --> {_stamp(i * 25 + 3)},000\nhello there my friend\n"
        + (extra + "x\n" if i == 100 else "") for i in range(200))


def _ass(extra: str) -> str:
    return ("[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            + "\n".join(f"Dialogue: 0,{_stamp(i * 25)}.00,{_stamp(i * 25 + 3)}.00,Default,,0,0,0,,"
                        "hello there my friend" + (extra if i == 100 else "") for i in range(200)))


def _measure(text: str) -> tuple:
    async def track(key, **hints):
        return text, {"duration_min": 84.0, "language": "en", "source": "opensubtitles"}

    saved, ss.acquire_subtitle_text = ss.acquire_subtitle_text, track
    try:
        t = time.perf_counter()
        got = asyncio.run(ss.fetch_subtitle_metrics("1"))
        return time.perf_counter() - t, got
    finally:
        ss.acquire_subtitle_text = saved


# Lengths that take seconds where the time grows faster than the file.
for name, text in {
    "blank lines": _srt(" \n" * 1000),
    "a line of spaces": _srt(" " * 60_000 + "\n"),
    "open round brackets": _srt("(" * 90_001),
    "open square brackets": _srt("[" * 90_001),
    "open tags": _srt("<" * 90_001),
    "open style tags": _ass("{\\" * 60_000),
    "open drawings": _ass("{\\p1 " * 3_000),
}.items():
    took, got = _measure(text)
    check(f"{name}: read in under {LIMIT_S:.0f} s ({took:.2f})", took < LIMIT_S)
    check(f"{name}: the dialogue around it is still measured", (got or {}).get("cue_count") == 200)

# What the cleaning removes stays the same.
for raw, left in {
    "<i>Hello</i> there": "Hello there",
    "{\\an8}Hello there": "Hello there",
    "[door slams] Hello there": "Hello there",
    "(sighs) Hello there": "Hello there",
    "MARY: Hello there": "Hello there",
    "- MARY: Hello there": "Hello there",
    "  \n  - MARY:\nHello there": "Hello there",
    "MARY: Hello\nJOHN: there": "Hello there",
}.items():
    check(f"cleaned: {raw!r}", " ".join(ss.strip_non_dialogue(raw).split()) == left)
check("a drawing is no dialogue", len(ss.parse_ass(_ass("").replace(
    "hello there my friend", "{\\an7\\p1}m 0 0 l 100 0{\\p0}", 1))) == 199)

check.done()
