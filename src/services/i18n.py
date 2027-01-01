"""Curatarr — the UI's words, read by the server too (UX design record 3.8).

The dictionaries are ``frontend/i18n/en.json`` and ``de.json``: flat keys
("nav.deletions") to text, a plural as {"one": ..., "other": ...}, ``{name}``
for a value. The front end draws the UI from them (``js/i18n.js``); the
server reads the same files where it names the UI - the curator's app map
(services/app_context) says the button the user sees, in the user's
language, and the two can never drift apart. Pure reads, cached per process.

Text the server writes for the user goes by key too (the goal:
one file per language, no English left in the code):

* a refusal is ``raise UserError(409, "err.hosts.away", node=name)``: the
  app answers {"detail": <the text in the request's language>, "key",
  "vars"}; ``str(e)`` and ``e.detail`` stay English for logs and tests;
* the request's language is what the UI is drawn in right now: the front
  end sends ``X-UI-Language`` on every call (``request_language``), so a
  login page or the setup wizard, with no user yet, speaks it too;
* text a request does not carry (the bell, background jobs) names its key
  and values and is filled in per user (notifications.localise).

tests/test_i18n_ratchet.py counts the English still written in the code
and lets that number only go down.
"""
import json
import re
from functools import lru_cache
from typing import Optional

try:
    from fastapi import HTTPException
except ImportError:  # the tray reads the dictionaries before it knows its dependencies are there
    HTTPException = Exception  # type: ignore[misc,assignment]

LANGUAGES = ("en", "de")
_VAR = re.compile(r"\{(\w+)\}")
LANGUAGE_HEADER = "X-UI-Language"


@lru_cache(maxsize=None)
def dictionary(lang: str) -> dict:
    """The dictionary for ``lang`` ({} for a language without one)."""
    from src.paths import frontend_root
    if lang not in LANGUAGES:
        return {}
    path = frontend_root() / "i18n" / f"{lang}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _plural(value, n) -> str:
    if isinstance(value, dict):
        return value.get("one" if n == 1 else "other") or value.get("other") or ""
    return value


def t(key: str, lang: str = "en", **values) -> str:
    """The text of ``key`` in ``lang``, English where that language lacks it,
    the key itself where both do. ``n`` picks a plural form; ``{name}`` slots
    take ``values``."""
    raw: Optional[object] = dictionary(lang).get(key)
    if raw is None:
        raw = dictionary("en").get(key, key)
    text = _plural(raw, values.get("n"))
    return _VAR.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)


def table(prefix: str, keys=None, size: Optional[int] = None) -> dict:
    """A per-language table read from the dictionaries, for code that picks
    its words by language: ``{lang: {k: text of "prefix.k"}}`` for ``keys``,
    ``{lang: (text of "prefix.1" … "prefix.size")}`` for ``size``, else
    ``{lang: text of "prefix"}``; one entry for every language there is, so
    a new language is a new dictionary file, never an edit here. ``{name}``
    slots stay for the caller's own ``.format``."""
    def one(lang):
        if keys is not None:
            return {k: t(f"{prefix}.{k}", lang) for k in keys}
        if size is not None:
            return tuple(t(f"{prefix}.{i}", lang) for i in range(1, size + 1))
        return t(prefix, lang)
    return {lang: one(lang) for lang in LANGUAGES}


def spec(key: str, **values) -> dict:
    """A text named by key, filled in where it is read: in the reader's
    language (``word``, the browser's ``word`` in js/i18n.js). A value may
    be a spec itself, a list of them (sentences in a row) or ``num(n)``."""
    return {"i18n": key, "vars": values} if values else {"i18n": key}


def num(n) -> dict:
    """A count written the reader's way: 130,000 / 130.000. ``n`` (the
    plural pick) stays a plain number."""
    return {"num": int(n or 0)}


def dec(x, digits: Optional[int] = None) -> dict:
    """A decimal written the reader's way: 8.0 / 8,0. ``digits``: fixed
    places; None writes it as short as it goes (45, 2.5)."""
    return {"dec": float(x or 0), "digits": digits}


# A library category by its UI name, the way the browser's CAT_LABELS says it.
_CATEGORY_KEYS = {"music": "nav.music", "movie": "nav.movies", "show": "nav.shows",
                  "anime": "common.anime"}


def category(cat: str):
    """``cat`` ("movie", …) as a spec of its UI name; an unknown one as it came."""
    key = _CATEGORY_KEYS.get(cat)
    return spec(key) if key else cat


@lru_cache(maxsize=None)
def _genre_keys() -> dict:
    return {text.lower(): key for key, text in dictionary("en").items() if key.startswith("genre.")}


def genre(name):
    """A genre as a spec of its name in the reader's language; one the
    dictionary does not hold (a style like "Hardstyle", a free tag) as it came."""
    key = _genre_keys().get(str(name or "").strip().lower())
    return spec(key) if key else name


def joined(items, sep: str = ", ") -> dict:
    """A list read as one value ("Movies, Shows"), each item translated."""
    return {"join": list(items), "sep": sep}


def word(value, lang: str):
    """``value`` in ``lang``: a spec ({"i18n": key, "vars"}) is translated,
    each value in it too; a list is sentences in a row (the empty ones left
    out); ``num()`` and ``dec()`` are formatted; anything else is the server's own text
    and stays."""
    if isinstance(value, list):
        return " ".join(s for s in (str(word(v, lang)).strip() for v in value) if s)
    if isinstance(value, dict) and "join" in value:
        return str(value.get("sep", ", ")).join(str(word(v, lang)) for v in value["join"])
    if isinstance(value, dict) and "num" in value:
        text = f"{int(value['num']):,}"
        return text.replace(",", ".") if lang == "de" else text
    if isinstance(value, dict) and "dec" in value:
        d = value.get("digits")
        text = f"{float(value['dec']):.{d}f}" if d is not None else f"{float(value['dec']):g}"
        return text.replace(".", ",") if lang == "de" else text
    if isinstance(value, dict) and "i18n" in value:
        return t(value["i18n"], lang, **{k: word(v, lang) for k, v in (value.get("vars") or {}).items()})
    return value


def failed(key: str, **values) -> dict:
    """A check that failed, for a JSON answer: ``{"ok": False, "error":
    <English, for the log and the code that reads it>, "error_i18n": <the
    spec, drawn in the UI's language (ui.resultError)>}``."""
    s = spec(key, **values)
    return {"ok": False, "error": word(s, "en"), "error_i18n": s}


def said(field: str, key: str, /, **values) -> dict:
    """One text of a JSON answer: ``{field: <English, for the log and the
    code that reads it>, field + "_i18n": <the spec>}``, spread into the
    answer (``**said("message", "rec.none")``). js/api.js draws it in the
    UI's language for every reader of ``r.<field>``. Positional-only, so a
    text's own variable may be called ``field`` or ``key``."""
    s = spec(key, **values)
    return {field: word(s, "en"), f"{field}_i18n": s}


def error_of(key: str, **values) -> dict:
    """``failed`` without the ``ok`` flag, for an answer that marks failure
    its own way (``success``, ``synced``, an empty list)."""
    return said("error", key, **values)


def refuse(out: dict, key: str, **values) -> dict:
    """``out`` with why it cannot go on: ``reason`` in English (the log,
    an older reader) and ``reason_i18n``, the spec the UI reads in its
    language (self_update, a node's agent). Returns ``out``."""
    s = spec(key, **values)
    out["reason"], out["reason_i18n"] = word(s, "en"), s
    return out


def pick_language(*candidates) -> str:
    """The first candidate the UI is written in ("de-DE" counts as "de"),
    else English."""
    for c in candidates:
        tag = str(c or "").strip().lower().replace("_", "-").split("-")[0]
        if tag in LANGUAGES:
            return tag
    return "en"


def request_language(request) -> str:
    """The language of the UI that sent ``request``: its X-UI-Language
    header, else the browser's Accept-Language, else English."""
    headers = getattr(request, "headers", None) or {}
    accept = [part.split(";")[0] for part in str(headers.get("accept-language") or "").split(",")]
    return pick_language(headers.get(LANGUAGE_HEADER.lower()), *accept)


def keyed(exc_type, key: str, /, **values):
    """An exception of ``exc_type`` whose message is ``key``'s English text
    and which carries the key: callers catch the type they always caught,
    the log reads as before, and a router answers it in the reader's
    language (``UserError.of``)."""
    s = spec(key, **values)
    e = exc_type(word(s, "en"))
    e.i18n = s
    return e


class Said(str):
    """English text that remembers its key: a reason a service returns as a
    sentence (``said_text``). ``UserError.of`` reads the key."""
    i18n: dict


def said_list(parts: list, sep: str) -> Said:
    """Several ``Said`` texts in a row as one."""
    out = Said(sep.join(parts))
    out.i18n = joined([getattr(p, "i18n", p) for p in parts], sep)
    return out


def said_text(key: str, **values) -> Said:
    s = spec(key, **values)
    out = Said(word(s, "en"))
    out.i18n = s
    return out


def read(text, lang: str):
    """A ``Said`` text in ``lang``; any other text as it is."""
    return word(getattr(text, "i18n", text), lang)


class UserError(HTTPException):
    """A refusal the user reads, named by its dictionary key. An
    HTTPException, so every ``except HTTPException`` and every test that
    reads ``.detail`` keeps working (the detail is the English text); the
    app's handler (main.py) answers in the request's language."""

    def __init__(self, status_code: int, key: str, headers: Optional[dict] = None, **values):
        # The values travel in the JSON body: an exception or a list there is
        # the text it printed as before; a spec (a node's refusal by key) is
        # read in the answer's language.
        values = {k: v if isinstance(v, (str, int, float, bool)) or v is None or _is_spec(v) else str(v)
                  for k, v in values.items()}
        self.key, self.values = key, values
        super().__init__(status_code=status_code, detail=self.text("en"), headers=headers)

    @classmethod
    def of(cls, status_code: int, cause, key: str, **values) -> "UserError":
        """A refusal for ``cause`` (an exception or a text): its own key when
        a service gave it one (``keyed``, ``said_text``), else ``key`` with
        the cause's text as ``{error}`` - the sentence is translated, the
        technical detail inside it stays as it came."""
        own = getattr(cause, "i18n", None)
        if isinstance(own, dict) and isinstance(own.get("i18n"), str):
            return cls(status_code, own["i18n"], **(own.get("vars") or {}))
        return cls(status_code, key, error=str(cause) or type(cause).__name__, **values)

    def text(self, lang: str) -> str:
        return word(spec(self.key, **self.values), lang)

    def body(self, lang: str) -> dict:
        return {"detail": self.text(lang), "key": self.key, "vars": self.values}


def _is_spec(v) -> bool:
    return isinstance(v, dict) and isinstance(v.get("i18n"), str)
