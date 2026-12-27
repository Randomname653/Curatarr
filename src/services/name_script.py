"""Name keys for names without a Latin letter.

Most name keys here keep a-z and 0-9 only. A Cyrillic, Japanese or
symbol-only name came out empty (or as its bare number), so it matched no
name, itself included, or every other such name.
"""
from __future__ import annotations

import re
import unicodedata

_LATIN = re.compile(r"[a-z]")


def with_own_script(key: str, name: str | None) -> str:
    """``key``, the a-z0-9 key of ``name``, unless no letter of the name is
    left in it: then the name in its own script, case and punctuation folded.
    A name of symbols only stays as written. "" for a blank name."""
    if _LATIN.search(key):
        return key
    text = unicodedata.normalize("NFKC", name or "").casefold()
    own = " ".join("".join(c if unicodedata.category(c)[0] in "LNM" else " " for c in text).split())
    if key and not any(c.isalpha() for c in own):
        return key                               # a number is its own name
    return own or " ".join(text.split())
