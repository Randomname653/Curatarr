"""Name keys that work in every script.

Most name keys here keep a-z and 0-9 only. A Cyrillic, Japanese or
symbol-only name came out empty (or as its bare number), so it matched no
name, itself included, or every other such name.
"""
from __future__ import annotations

import re
import unicodedata

_LATIN = re.compile(r"[a-z]")


def drop_accents(text: str) -> str:
    """``text`` in lower case, letters without their accents."""
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def name_key(name: str | None, *, accents: bool = True) -> str:
    """One key per name: a-z and 0-9, everything else a space. With
    ``accents`` off, an accented letter counts as its plain one."""
    text = (name or "").lower() if accents else drop_accents(name or "")
    return with_own_script(re.sub(r"[^a-z0-9]+", " ", text).strip(), name)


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
