"""Fixed sentences the server stores in the database as English, shown in the
UI language when they are read.

A deletion proposal's ``reason`` and a protection's ``reason`` are mostly the
curator's own words (and feed its prompts), but a few are fixed sentences
Curatarr writes itself: "Back in the library after it was deleted on …",
"Kept from the chat", … They are stored in English, from the en dictionary
(``english``), so the prompts read them as before and rows written before
this module are the same text. ``on_read`` turns a stored text
that is one of them back into its key, for the card to show in the UI
language (services/i18n.word, js/i18n.word); anything else comes back as it
is.
"""
import re
from functools import lru_cache

from src.services.i18n import dictionary, spec, t

# The keys a stored text can be read back as (frontend/i18n/<lang>.json).
KEYS = (
    "stored.no_note",            # DeletionProposal.reason, the note could not be written
    "stored.back_on",            # DeletionProposal.reason, deleted again
    "stored.back_earlier",
    "stored.kept_after_return",  # DeletionProposal.reason, kept after it came back
    "stored.kept_after_return_note",  # ... its user_comment / a protection's reason
    "stored.kept_from_chat",     # ProtectedMedia.reason
    "stored.kept_from_deletions",
    "stored.rule_merged",        # CuratorPrinciple.related
    "stored.rule_superseded",
)


def english(key: str, **values) -> str:
    """The sentence to store: English, from the en dictionary."""
    return t(key, "en", **values)


@lru_cache(maxsize=None)
def _patterns() -> tuple:
    out = []
    en = dictionary("en")
    for key in KEYS:
        rx = re.escape(en[key])
        rx = re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>.+?)", rx)
        out.append((key, re.compile(rf"^{rx}$")))
    return tuple(out)


def _date(iso: str):
    """2026-05-14 as the UI language writes a date (common.date_dmy)."""
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", iso)
    if not m:
        return iso
    y, mo, d = (int(x) for x in m.groups())
    return spec("common.date_dmy", d=d, m=spec(f"common.month_short.{mo}"), y=y)


def on_read(text):
    """``text`` as a key when it is one of the fixed sentences, else ``text``."""
    if not isinstance(text, str):
        return text
    s = text.strip()
    for key, rx in _patterns():
        m = rx.match(s)
        if not m:
            continue
        values = m.groupdict()
        if key == "stored.back_on":
            # Older rows wrote "deleted on earlier." without a date.
            if values.get("date") == "earlier":
                return spec("stored.back_earlier")
            values["date"] = _date(values["date"])
        return spec(key, **values)
    return text
