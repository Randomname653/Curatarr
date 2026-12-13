"""Our own fence markers never reach the reader.

    python tests/test_fence_markers.py

Asked for the raw data, the chat copied the metadata blocks marker lines
and all (<<<UNTRUSTED_SOURCE:metadata>>> ... <<<END_UNTRUSTED_SOURCE>>>).
The stream filter drops them, split across tokens or not; anything that
only looks like the start of one comes through unchanged.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _harness import check  # noqa: E402,I001 - first: temp stores

from src.services.llm_utils import (FenceMarkerStreamFilter, fence_untrusted,  # noqa: E402
                                    strip_fence_markers)


def stream(text: str, size: int) -> str:
    f = FenceMarkerStreamFilter()
    out = "".join(f.feed(text[i:i + size]) for i in range(0, len(text), size))
    return out + f.flush()


reply = ("Here is everything I was given:\n\n"
         + fence_untrusted("metadata", "Year: 2001\nGenres: Drama")
         + "\nThat is all.")
want = "Here is everything I was given:\n\nYear: 2001\nGenres: Drama\nThat is all."
for size in (1, 2, 3, 5, 7, 400):
    got = stream(reply, size)
    check(f"markers go, the data stays (tokens of {size} chars)", got == want, repr(got))
check("the saved reply loses them too", strip_fence_markers(reply) == want,
      repr(strip_fence_markers(reply)))

for text in ("a < b and c << d", "x <<< y", "use <b>bold</b>", "ends with <", "ends with <<<UNTR"):
    for size in (1, 3, 400):
        got = stream(text, size)
        check(f"look-alikes pass unchanged ({text!r}, {size})", got == text, repr(got))

f = FenceMarkerStreamFilter()
held = f.feed("one < two")
check("a lone '<' is held only until the line ends",
      held + f.feed(" three\nfour") == "one < two three\nfour", held)

check.done()
