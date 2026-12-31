"""Curatarr — what each Wrap-Up card says, in English and German.

Every card the miner makes (services/wrapup_insights) has a ``key``: what
kind of fact it is ("tempo_down", "wait_longest", "first_title"). Its claim
is rendered from that key and the card's ``slots``, so the same fact can be
said in the language of the story. And when the writer could not write a
slide (services/wrapup_writer._template), the slide says the claim with the
headline and the warm line that belong to THAT fact - not to its beat or
its kind: "you watched less than before" is not "you and the crowd,
happily apart" (UX design record, stage 3.7).

A warm line is optional: where none fits a fact, there is none. Warm lines
judge the work, never the person, and know no streaks or guilt.

The English claims are exactly the miner's own sentences - the editor reads
them - so ``render(key, slots, "en")`` must not drift; the German ones
format numbers the German way ("8,4 Stunden", "44 %", "14.03.2026").
Pure: no I/O.
"""
import re
import string
from typing import Optional

from src.services.i18n import LANGUAGES, dictionary, genre, t, table, word

# headline, claim, warm line (None: none fits) - per key, per language,
# from the dictionaries (wrapup.claim.<key>.head / .text / .warm).
# Format specs: n = number, p = share as percent, d = ISO date, m = YYYY-MM
# month, mn = month name of YYYY-MM, l = list of names, w / wp / wa / wA =
# a word from the language's word table (plural compound, adverb,
# capitalised adverb), dec / decd = a decade (nominative / dative plural).
def _texts() -> dict:
    """{key: {lang: (headline, claim, warm line or None)}}, read from the
    dictionaries' wrapup.claim.<key>.head / .text / .warm."""
    out = {}
    for lang in LANGUAGES:
        d = dictionary(lang)
        for k in d:
            if k.startswith(_CLAIM) and k.endswith(".text"):
                key = k[len(_CLAIM):-len(".text")]
                out.setdefault(key, {})[lang] = tuple(d.get(f"{_CLAIM}{key}.{part}") for part in _PARTS)
    return out


_CLAIM, _PARTS = "wrapup.claim.", ("head", "text", "warm")
TEXTS = _texts()


def _word(spec: str, value, lang: str) -> str:
    """A word the facts carry in English ("movie", "evening", "TV"), said in
    ``lang`` by its wrapup.word.<spec>.<value> key (a weekday by
    common.weekday); the value as it came where the dictionary has none."""
    v = str(value)
    key = (f"common.weekday.{v.lower()}" if spec == "w" and v in _WEEKDAYS
           else f"wrapup.word.{spec}.{re.sub(r'[^a-z0-9]+', '_', v.lower()).strip('_')}")
    got = t(key, lang)
    return v if got == key else got


_WEEKDAYS = {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"}
_MONTHS = table("common.month", size=12)


def num(x, lang: str = "en") -> str:
    """58.3 → '58.3' / '58,3'; 20.0 → '20'; 2100 → '2,100' / '2.100'."""
    x = float(x or 0)
    s = f"{x:,.1f}".rstrip("0").rstrip(".") if round(x % 1, 1) else f"{int(round(x)):,}"
    return s.translate(str.maketrans(",.", ".,")) if lang == "de" else s


def pct(share, lang: str = "en") -> str:
    return f"{round(float(share or 0) * 100)}{' %' if lang == 'de' else '%'}"


class _Formatter(string.Formatter):
    def __init__(self, lang: str):
        super().__init__()
        self.lang = lang

    def format_field(self, value, spec):
        lang = self.lang
        if spec == "n":
            return num(value, lang)
        if spec == "x":                 # how often: once, twice, 14 times / einmal, zweimal, 14-mal
            n = int(value or 0)
            if lang == "de":
                return {1: "einmal", 2: "zweimal"}.get(n, f"{num(n, lang)}-mal")
            return {1: "once", 2: "twice"}.get(n, f"{num(n, lang)} times")
        if spec == "p":
            return pct(value, lang)
        if spec == "l":
            return ", ".join(str(v) for v in value or [])
        if spec == "d":
            if lang != "de" or len(str(value)) < 10:
                return str(value)
            y, m, d = str(value)[:10].split("-")
            return f"{int(d)}.{int(m)}.{y}"
        if spec in ("m", "mn"):
            y, m = str(value)[:7].split("-")
            name = _MONTHS.get(lang, _MONTHS["en"])[int(m) - 1]
            if spec == "mn":
                return name
            return str(value) if lang == "en" else f"{name} {y}"
        if spec in ("dec", "decd"):
            if lang != "de":
                return str(value)
            base = str(value).rstrip("s") + "er"
            return base + ("n" if spec == "decd" else "")
        if spec in ("w", "wp", "wa", "wA", "wd"):
            return _word(spec, value, lang)
        return super().format_field(value, spec)


def _text(key: str, lang: str) -> Optional[tuple]:
    t = TEXTS.get(key)
    return (t.get(lang) or t["en"]) if t else None


def _named(slots: dict, lang: str) -> dict:
    """The slots with a genre by its name in ``lang``; English as the miner wrote it."""
    if lang == "en" or not slots.get("genre"):
        return slots
    return {**slots, "genre": word(genre(slots["genre"]), lang)}


def render(key: str, slots: dict, lang: str = "en") -> str:
    """The claim of a ``key`` card in ``lang``."""
    return _Formatter(lang).format(_text(key, lang)[1], **_named(slots, lang))


def claim(card: dict, lang: str = "en") -> str:
    """A card's claim in ``lang``; a card without a key (older) as stored."""
    if card.get("key") in TEXTS:
        return render(card["key"], card.get("slots") or {}, lang)
    return card.get("claim", "")


def headline(card: dict, lang: str = "en") -> Optional[str]:
    """The headline that belongs to this fact; None for a card without a key."""
    if card.get("key") not in TEXTS:
        return None
    return _Formatter(lang).format(_text(card["key"], lang)[0], **_named(card.get("slots") or {}, lang))


def warm(card: dict, lang: str = "en") -> str:
    """The warm line that belongs to this fact, or '' where none fits."""
    t = _text(card.get("key") or "", lang)
    return (t[2] or "") if t else ""

# The miner's note on why a fact is worth saying ("why"), for the editor and
# the writer of a story in another language: the English note was copied
# into a German text ("about 6 times a usual day"). English keeps the
# miner's own words; wrapup.why.<key> holds the note per language (its
# English is the template a translation starts from).
WHY_KEYS = frozenset(k[len("wrapup.why."):] for k in dictionary("en")
                     if k.startswith("wrapup.why.") and k != "wrapup.why.runner_up")


def why(key: str, slots: dict, lang: str, default: str) -> str:
    """The note on why a fact matters, in ``lang``; ``default`` (the miner's
    English) where there is none."""
    note = dictionary(lang).get(f"wrapup.why.{key}") if lang != "en" else None
    if not note:
        return default
    out = _Formatter(lang).format(note, **slots)
    if key == "top_title_clear" and slots.get("runner_up"):
        out += _Formatter(lang).format(dictionary(lang).get("wrapup.why.runner_up") or "", **slots)
    return out
