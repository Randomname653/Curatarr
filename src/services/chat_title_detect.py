"""Chat title detection: which media title a chat message names.

Pure text work plus one LLM call: typo normalising, the cheap hint gate that
decides whether a turn may introduce a new title, the year hint, and the
library -> LLM -> regex detector. The thread anchor store stays in the router.
"""

import asyncio
import logging

from src.services.chat_entity import _bare_words, _extract_entity_llm, _match_library_title
from src.services.llm_utils import clean_llm_text

logger = logging.getLogger(__name__)

_YEAR_RE = __import__("re").compile(r"\b(19[5-9]\d|20[0-4]\d)\b")

# On a German keyboard "ß" sits next to "0" ("a show from 202ß"); only a ß
# next to a digit is read as 0, so words like Straße stay untouched.
_BETA_NEAR_DIGIT = __import__("re").compile(r"(\d)ß(\d?)|ß(\d)")


def _normalize_typos(text: str) -> str:
    """Fix keyboard typos (ß next to a digit → 0) in the metadata-pipeline
    copy of a message; history and the curator prompt keep what was typed."""
    if not text:
        return text
    fixed = _BETA_NEAR_DIGIT.sub(
        lambda m: (m.group(1) or "") + "0" + (m.group(2) or m.group(3) or ""),
        text,
    )
    if fixed != text:
        logger.info("[chat] typo-normalize: %r -> %r", text, fixed)
    return fixed

# Does a message likely introduce a NEW title? Regex only, so it runs every turn.
_TITLE_HINT_PATTERNS = [
    __import__("re").compile(p, __import__("re").IGNORECASE)
    for p in (
        r"\btell me about\b",
        r"\bwhat about\b",
        r"\bdo you know\b",
        r"\bwas h[äa]ltst du von\b",
        r"\bkennst du\b",
        r"\bgib mir.*(zu|über)\b",
        r"\bsuche nach\b",
        r"\blooking for\b",
        r"\b(film|movie|show|serie|series|anime|track|song|album|band|artist)\b",
        # a question about a musician's prizes or partners names one, even without a keyword
        r"\b(worked with|collaborat\w*|zusammengearbeitet|awards?|prizes?|\w*preise?)\b",
        r'"[A-Z][^"]{2,}"',           # quoted phrase starting capitalized
        r"'[A-Z][^']{2,}'",           # same with single quotes
    )
]
_CAPITAL_PHRASE_RE = __import__("re").compile(
    r"\b([A-Z][a-zA-Z0-9'-]+(?:\s+[A-Z][a-zA-Z0-9'-]+){1,})\b"
)


def _looks_like_title_introduction(query: str) -> bool:
    """True if the message likely names a new media title, so follow-ups
    ("yes", "tell me more") don't cost an LLM call."""
    if not query or len(query) < 3:
        return False
    for pat in _TITLE_HINT_PATTERNS:
        if pat.search(query):
            return True
    # A multi-word capitalised phrase counts unless it opens the message,
    # where capitals are just the start of a sentence.
    m = _CAPITAL_PHRASE_RE.search(query)
    if m and m.start() == 0 and not query.isupper():   # "Did Artist Name …": after the first word
        m = _CAPITAL_PHRASE_RE.search(query, m.start() + len(m.group(1).split()[0]) + 1)
    if m and m.start() > 0:
        return True
    return False


def _extract_year_hint(query: str) -> int | None:
    """A year (1950–2049) in the typo-normalised message, or None: it tells
    same-named titles apart in the metadata lookups."""
    m = _YEAR_RE.search(_normalize_typos(query))
    return int(m.group(1)) if m else None


_re = __import__("re")

_MEDIA_NOUN = (r"(?:film|movie|show|series|serie|anime|album|song|track|band|artist|"
               r"director|studio)")
# "the film" with no name behind it, because the sentence goes on: "is the film
# any good?", "what is the movie about?", "the show was great". A capital after
# the noun is a name. "What is the film ..." can be followed by a name in lower
# case, so only the words that end such a question count there.
_BE = r"(?:is|was|are|were)(?:n['’]t)?"
_NO_NAME_AFTER_NOUN_RE = _re.compile(
    rf"(?i:(?:^|[,.?!;:]\s*|\b(?:and|but|so)\s+)"
    rf"(?!(?:what|who|which)\s+{_BE}\s+the\b)"
    rf"(?:(?:how|why|when|where|what|which|who)\b[^\",.?!;:]*?\s)?"
    rf"(?:{_BE}|(?:does|did|has|had|would|could|should)(?:n['’]t)?|will|won['’]t|can|can['’]t)"
    rf"\s+the\s+{_MEDIA_NOUN})\s+(?!by\b)[a-zäöüß]\w*"
    rf"|(?i:\bwhat(?:['’]s|\s+{_BE})\s+the\s+{_MEDIA_NOUN})"
    r"\s+(?:about|based|rated|called|like|worth|doing|going|supposed|made|set)\b"
    rf"|(?i:\bthe\s+{_MEDIA_NOUN})\s+{_BE}(?!\w)"
)

# Title patterns by intent, used when the LLM finds nothing. Most specific
# first; captures may be lowercase ("tell me about artist za").
_TITLE_REGEX_FALLBACKS = [
    # quoted: "Film A"
    _re.compile(r'"([^"]{2,80})"'),
    _re.compile(r"'([^']{2,80})'"),
    # the album/track/song/film/movie/show/series/anime X (by Y)?
    _re.compile(
        r'\bthe\s+(?:album|track|song|film|movie|show|series|anime|band|artist)\s+([^,.?!]{2,80}?)(?:\s+by\s|$|[,.?!])',
        _re.IGNORECASE,
    ),
    # called X / titled X / named X / namens X: runs to the clause end, so a
    # multi-word title keeps all its words
    _re.compile(
        r'\b(?:called|titled|named|namens)\s+"?([^",.?!]{2,80}?)"?'
        r'(?=\s+(?:and|und|but|aber|from|von)\b|\s*[,.?!]|\s*$)',
        _re.IGNORECASE,
    ),
    # tell me about X / what (do you think) about X / what is X / what's X
    _re.compile(r'\btell me about\s+([^,.?!]{2,80})', _re.IGNORECASE),
    _re.compile(r'\bwhat\s+(?:do you think\s+)?about\s+([^,.?!]{2,80})', _re.IGNORECASE),
    _re.compile(r"\bwhat(?:'s|\s+is)\s+([^,.?!]{2,80})", _re.IGNORECASE),
    _re.compile(r'\bdo you know\s+([^,.?!]{2,80})', _re.IGNORECASE),
    # "tell me everything you know about X" / "what do you know about X"
    _re.compile(r'\bknow about\s+([^,.?!]{2,80})', _re.IGNORECASE),
    _re.compile(r'\bhave you (?:heard|seen)\s+(?:of\s+)?([^,.?!]{2,80})', _re.IGNORECASE),
    _re.compile(r'\bkennst du\s+([^,.?!]{2,80})', _re.IGNORECASE),
    _re.compile(r'\bwas h[äa]ltst du von\s+([^,.?!]{2,80})', _re.IGNORECASE),
    _re.compile(r'\berz[äa]hl(?:e|\s)+(?:mir\s+)?(?:[üu]ber\s+|von\s+)([^,.?!]{2,80})', _re.IGNORECASE),
]


def _extract_title_via_regex(query: str) -> str | None:
    """Best-effort title from the message when the LLM finds none (an
    unknown shape or an empty answer for an unfamiliar title): any anchor
    beats none. Trailing years, "by Y" and filler words are trimmed."""
    if not query or len(query) < 4:
        return None
    query = _NO_NAME_AFTER_NOUN_RE.sub(" ", query)
    for pat in _TITLE_REGEX_FALLBACKS:
        m = pat.search(query)
        if m:
            title = m.group(1).strip()
            title = title.strip("\"'")
            # Trim trailing "from YYYY" / "(YYYY)" / "YYYY"
            title = _re.sub(r'\s+(?:from\s+)?\(?(?:19|20)\d{2}\)?$', '', title).strip()
            # Cut at "by Y" — "the album Album E by Artist D" -> "Album E"
            title = _re.sub(r'\s+by\s+.*$', '', title, flags=_re.IGNORECASE).strip()
            # Trailing fillers, repeatedly: "Artist DA actually please" → "Artist DA"
            _filler_re = _re.compile(
                r'\s+(?:from|in|at|by|von|aus|then|now|actually|please|'
                r'already|recently|today|tonight|tomorrow|maybe|though|anyway)$',
                _re.IGNORECASE,
            )
            while True:
                stripped = _filler_re.sub('', title).strip()
                if stripped == title:
                    break
                title = stripped
            if 2 <= len(title) <= 100:
                return title
    return None


async def _detect_media_in_query(query: str) -> tuple[str | None, int | None]:
    """(title or None, year or None) for the typo-normalised message, in
    three passes: the longest library title in the message (phrasing-proof),
    then the LLM, then the regex patterns, which keep titles the LLM does not
    recognise working."""
    normalized_query = _normalize_typos(query)
    year = _extract_year_hint(normalized_query)

    # The member's own library is deterministic ground truth.
    lib_hit = await asyncio.to_thread(_match_library_title, normalized_query)
    if lib_hit:
        logger.info("[chat] entity matched against library: %r (%s)",
                    lib_hit[0], lib_hit[1])
        return lib_hit[0], year

    raw_output = await _extract_entity_llm(normalized_query)

    # Accept the JSON shapes in _extract_title_from_dict or a plain string.
    title = None
    if raw_output:
        content = clean_llm_text(raw_output)
        if content:
            import json as _json
            try:
                parsed = _json.loads(content)
                if isinstance(parsed, str):
                    # a bare JSON string is the title itself
                    title = parsed.strip() or None
                else:
                    title = _extract_title_from_dict(parsed)
            except _json.JSONDecodeError:
                # a model without JSON mode answers in plain text
                if 0 < len(content) < 80 and not content.startswith("{"):
                    # a title shares a word with the message; a refusal sentence does not
                    from src.services.chat_entity import _norm_for_match
                    cand = content.strip().strip("\"'")
                    asked = {w for w in _norm_for_match(normalized_query).split() if len(w) >= 3}
                    if asked & set(_norm_for_match(cand).split()):
                        title = cand

    if not title:
        title = _extract_title_via_regex(normalized_query)
        if title:
            logger.info("[chat] entity extracted via regex fallback: %r (year=%s)",
                        title, year)
        elif raw_output:
            logger.debug("[chat] entity LLM returned unparseable shape: %r",
                         raw_output[:200])

    # The LLM can keep a sentence trailer too ("artist ma then").
    if title:
        _filler_re = _re.compile(
            r'\s+(?:then|now|actually|please|already|recently|today|tonight|'
            r'tomorrow|maybe|though|anyway)$',
            _re.IGNORECASE,
        )
        while True:
            stripped = _filler_re.sub('', title).strip()
            if stripped == title:
                break
            title = stripped
        title = title.strip("\"'") or None

    # "the studio behind it" asks about the current title, not a new one:
    # None keeps the thread's anchor.
    if title and _looks_anaphoric(title):
        logger.info("[chat] extracted %r is anaphoric — keeping current anchor", title)
        return None, year

    # Use the library's spelling, but only for the WHOLE name:
    # "The Film BB Returns" contains "The Film BB".
    if title:
        lib = await asyncio.to_thread(_match_library_title, title)
        if lib and len(_bare_words(lib[0])) == len(_bare_words(title)) and lib[0] != title:
            logger.info("[chat] extracted %r is the library's %r", title, lib[0])
            title = lib[0]

    if title:
        logger.info("[chat] entity extracted: %r (year hint=%s)", title, year)
    return title, year


_ANAPHORIC_BARE = {"it", "that", "this", "them", "these", "those", "him", "her",
                   "the same", "the one", "the show", "the movie", "the anime",
                   "the film", "the series", "the album", "the band", "the studio",
                   "the director"}


def _looks_anaphoric(title: str) -> bool:
    t = _re.sub(r"\s+", " ", (title or "").strip().lower())
    if t in _ANAPHORIC_BARE:
        return True
    # "the studio behind it", "the director of that", "the sequel to this"
    return bool(_re.search(r"\b(?:behind|of|to|about|for|from)\s+"
                           r"(?:it|that|this|them|those)$", t))


# "that" and "this" need a neighbour that makes them a pointer: "a film that is
# funny" and "a movie for this evening" ask for something new.
_POINTS_BACK_RE = _re.compile(
    r"\b(?:it|its|they|them|their|he|him|his|she|her)\b"
    rf"|\b(?:that|this)\s+(?:one|{_MEDIA_NOUN})\b"
    r"|\b(?:about|behind|of|to|from|like|with)\s+(?:that|this|these|those)\s*(?:[,.?!]|$)"
    rf"|\bthe\s+(?:same\s+)?{_MEDIA_NOUN}\s*(?:[,.?!]|$)"
    rf"|\b(?:der|die|das|dem|den|des|diese[rmns]?)\s+{_MEDIA_NOUN}s?\b"
    r"|\b(?:er|ihn|ihm|davon|darüber|dazu|darin)\b",
    _re.IGNORECASE,
)


def points_back(message: str) -> bool:
    """True for a message that means the title already talked about ("who
    directed that film?"), False for one that asks for something new."""
    message = message or ""
    return bool(_POINTS_BACK_RE.search(message) or _NO_NAME_AFTER_NOUN_RE.search(message))


def _extract_title_from_dict(parsed) -> str | None:
    """Extract a title from common LLM output shapes:
    - {"title": "X"}
    - {"media_title": "X"} / {"name": "X"} / {"entity": "X"}
    - {"output": {"title": "X"}} / {"result": {"title": "X"}}
    - [{"title": "X"}] (single-item list)
    """
    if isinstance(parsed, list) and parsed:
        return _extract_title_from_dict(parsed[0])
    if not isinstance(parsed, dict):
        return None
    # Direct keys
    for key in ("title", "media_title", "name", "entity", "value"):
        v = parsed.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    # Nested wrappers
    for wrapper in ("output", "result", "data", "extracted"):
        inner = parsed.get(wrapper)
        if inner is not None:
            sub = _extract_title_from_dict(inner)
            if sub:
                return sub
    return None
