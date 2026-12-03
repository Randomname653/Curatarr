"""Curatarr — the wrap-up writer: an editor picks the story, a writer tells it.

v1 asked the curator, in one JSON-forced answer, to find the story, write it
and fill a 15-field form, then checked the result against rules that were
strict on style and loose on truth. A rounded number, a title with an "!" or
a band called Journey sent the whole story back; one repair turn named only
the first fault; the second failure threw away every good field for a
deterministic stand-in. Meanwhile a wrong number that happened to appear
elsewhere on the sheet passed, and so did a title nobody had cited.

v2 splits the work (docs/WRAPUP_V2_BLUEPRINT.md §4.1):

1. **Editor** (JSON — a choice, which constrained formats are good at): picks
   3-7 of the insight cards (services/wrapup_insights) in story order, the
   roast and the toast card, the archetype from the earned traits, a share
   line, the look-ahead pick and names for the taste clusters.
2. **Writer** (free prose): one ``## I03 | headline`` section per chosen
   card plus ROAST, TOAST and NEXT, each sentence ending with the cards it
   rests on in brackets — ``[I03]`` or ``[I03, U1]``.
3. **Checks, strict on truth and lenient on style.** Per sentence: a
   citation is required; its numerals must be the cited cards' own (values,
   claim, approved renderings) or 0-12; a library title it names must be one
   the cited cards reference. Style is fixed, never fatal: titles and artist
   names are masked first (so *Mamma Mia!* and Journey are safe), then stock
   phrases are cut and exclamation marks become full stops.
4. **Repair per slide.** The slides that failed go back once, every fault
   listed; one that fails again gets its card's deterministic template. The
   other slides stay as written.

The curator may quote the user's own debate messages back to them
("callbacks") — only in their own wrap-up, and only while they have not
turned it off (``quotes_allowed``). It writes in the user's language: their
setting under Settings → Account, else the one they write to it in most
(``main_language``; services/user_language).
"""
import logging
import re
from collections import Counter
from typing import Optional

logger = logging.getLogger(__name__)

QUOTES_OFF_KEY = "wrapup_quotes_off:{uid}"
_QUOTE_MIN, _QUOTE_MAX, _QUOTES = 20, 200, 4
_TEXT_MAX, _HEAD_MAX = 700, 70
_ARC_MIN, _ARC_MAX = 3, 7

_TEMP_EDITOR, _TEMP_WRITER = 0.4, 0.85
_PREDICT_EDITOR, _PREDICT_WRITER, _PREDICT_REPAIR = 500, 1800, 1200
_TIMEOUT = 420.0

BEAT_HEADLINES = {"open": "Your hours", "reveal": "Where the hours went",
                  "rhythm": "Your rhythm", "moment": "The day it happened",
                  "twist": "The twist", "court": "Before the court", "balance": "In and out",
                  "identity": "Your kind of thing", "music": "On repeat", "decades": "Your decades"}

# ── the template, for a slide the writer could not write (UX design record,
# stage 3.7). It used to read "<claim> <the editor's reason>." - the reason
# is a note to the editor ("the widest gap between you and everyone else"),
# cold on a slide. Now: the claim, the headline and the warm line of that
# very fact (services/wrapup_claims, by the card's key - a line chosen by
# the kind of card did not fit its claim), all in the story's language. A
# fact with no fitting warm line gets none. The beat headlines below stand
# in only for a card without a key.
_HEADLINES_DE = {"open": "Deine Stunden", "reveal": "Wohin die Stunden gingen",
                 "rhythm": "Dein Rhythmus", "moment": "Der Tag, an dem es passierte",
                 "twist": "Die Wendung", "court": "Vor Gericht", "balance": "Rein und raus",
                 "identity": "Ganz dein Ding", "music": "In Dauerschleife", "decades": "Deine Jahrzehnte"}
_CLOSERS = {
    "en": {"ROAST": "Said with love.", "TOAST": "Here's to more of that.",
           "NEXT": "Next, if you feel like it: {title}."},
    "de": {"ROAST": "Liebevoll gemeint.", "TOAST": "Auf mehr davon.",
           "NEXT": "Als Nächstes, wenn du magst: {title}."},
}


def beat_headline(slide: str, lang: str = "en") -> str:
    """A slide's headline when the writer gave none, in the story's language."""
    table = _HEADLINES_DE if lang == "de" else BEAT_HEADLINES
    return table.get(slide, "")

# ── language ────────────────────────────────────────────────────────────────

_STOPWORDS = {
    "en": "the and is it that you to of this was not but have what with for".split(),
    "de": "der die das und ist nicht ich ein eine es mit auf zu den sich auch".split(),
    "fr": "le la les et est pas je une un que des du pour avec ce".split(),
    "es": "el la los las y es no que un una de por con para lo".split(),
    "it": "il la e è non che un una di per con lo gli sono".split(),
    "nl": "de het een en is niet ik dat van met op voor maar ook".split(),
}
LANG_NAMES = {"en": "English", "de": "German", "fr": "French", "es": "Spanish",
              "it": "Italian", "nl": "Dutch"}


def detect_language(texts: list) -> str:
    """The language most of these messages are written in, by stopwords —
    no model. English when nothing tips it."""
    score = Counter()
    for t in texts:
        words = re.findall(r"[a-zà-ÿäöüß]+", (t or "").lower())
        if not words:
            continue
        per = {lang: sum(1 for w in words if w in set(sw)) for lang, sw in _STOPWORDS.items()}
        best = max(per, key=per.get)
        if per[best]:
            score[best] += 1
    return score.most_common(1)[0][0] if score else "en"


def main_language(db, user_id: int) -> str:
    """The language the user writes to the curator in most (their last 300
    messages). Blocking."""
    from src.database.models import ConversationMessage as M
    rows = (db.query(M.content).filter(M.user_id == user_id, M.role == "user")
            .order_by(M.id.desc()).limit(300).all())
    return detect_language([c for (c,) in rows])


# ── the user's own words ────────────────────────────────────────────────────

def quotes_allowed(user_id: int) -> bool:
    """Opt-out: quotes only ever reach the person who wrote them. Blocking."""
    from src.services.app_state import get_state
    return get_state(QUOTES_OFF_KEY.format(uid=user_id)) != "1"


def set_quotes_allowed(user_id: int, allowed: bool) -> None:
    from src.services.app_state import set_state
    set_state(QUOTES_OFF_KEY.format(uid=user_id), "" if allowed else "1")


def user_quotes(db, user_id: int, titles: list) -> list:
    """[{title, text}] — the user's own words from the deletion debates about
    these titles: one per title, the newest that reads as a statement."""
    from src.database.models import ConversationMessage as M, DeletionProposal as P
    out = []
    for title in titles:
        ids = [pid for (pid,) in db.query(P.id).filter(P.user_id == user_id, P.title == title)]
        if not ids:
            continue
        threads = [f"deletion_proposal:{pid}" for pid in ids]
        for (text,) in (db.query(M.content).filter(M.user_id == user_id, M.role == "user",
                                                   M.thread_id.in_(threads))
                        .order_by(M.id.desc()).limit(12)):
            t = " ".join((text or "").split())
            if _QUOTE_MIN <= len(t) <= _QUOTE_MAX and not t.endswith("?"):
                out.append({"title": title, "text": t})
                break
        if len(out) >= _QUOTES:
            break
    return out


# ── style: fixed, never fatal ───────────────────────────────────────────────

_FIX = {"en": [(r"\b(?:truly|ultimately|incredibly)\s+", ""), (r"\bultimate\s+", ""),
               (r"\bit'?s clear that\s+", ""), (r"\bit is clear that\s+", ""),
               (r"\bhere'?s to\b", "to"), (r"\bbuckle up[,.]?\s*", ""),
               (r"\bin conclusion,?\s*", ""), (r"\bwhether you'?re\b", "if you're"),
               (r"\bjourney\b", "run"), (r"\btapestry\b", "mix"), (r"\beclectic\b", "wide"),
               (r"\bdelves?\b", "digs"), (r"\btestament\b", "proof"), (r"\bembark(?:ed)?\b", "started"),
               (r"\brealm\b", "world"), (r"\brollercoaster\b", "swing"),
               (r"\benthusiast\b", "fan"), (r"\baficionado\b", "regular")],
        "de": [(r"\bwahrlich\s+", ""), (r"\bwirklich\s+", ""), (r"\beine Reise\b", "ein Lauf"),
               (r"\bFazit:?\s*", ""), (r"\bzweifellos\s+", "")]}
_MASK = "{}"


def _mask(text: str, names: list) -> tuple:
    """Titles and artist names out of the way of the style fixes."""
    kept = []
    for n in sorted({n for n in names if n and len(n) >= 3}, key=len, reverse=True):
        pat = re.compile(rf"(?<!\w){re.escape(n)}(?!\w)" if n[-1].isalnum() else re.escape(n))

        def keep(m):
            kept.append(m.group(0))
            return _MASK.format(len(kept) - 1)
        text = pat.sub(keep, text)
    return text, kept


def _unmask(text: str, kept: list) -> str:
    return re.sub("(\\d+)", lambda m: kept[int(m.group(1))], text)


def fix_style(text: str, names: list, lang: str = "en") -> str:
    masked, kept = _mask(text or "", names)
    for pat, rep in _FIX.get(lang, []):
        masked = re.sub(pat, rep, masked, flags=re.I)
    masked = re.sub(r"!+", ".", masked)
    masked = re.sub(r"\s{2,}", " ", masked).strip()
    if masked and masked[0].islower():
        masked = masked[0].upper() + masked[1:]
    return _unmask(masked, kept)


# ── the evidence a sentence may stand on ────────────────────────────────────

_NUM = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*")
# Any bracketed id list: the writer cites cards [I03] and titles [U1], and
# sometimes a fact id from inside a card as well ("[I02, F50]"). The old
# pattern knew only I and U, so a group with an F in it was neither checked
# nor stripped and stood on the page (2026-12-01). Only I/U ids count as
# citations (_cites); every group is stripped.
_CITE = re.compile(r"\[\s*((?:[A-Z]{1,2}\d{1,3})(?:\s*,\s*[A-Z]{1,2}\d{1,3})*)\s*\]")
# An id written as a word: "U1 is a dust collector" (the title's id where its
# name belongs). Titles (T/U) get their names back, other ids go.
_BARE_ID = re.compile(r"(?<![\w\[])([A-Z]{1,2})(\d{1,3})(?![\w\]])")
_SENT = re.compile(r"(?<=[.?])\s+(?=\S)")
_SECTION = re.compile(r"^##\s*(I\d{2}|ROAST|TOAST|NEXT)\s*(?:\|\s*(.*?))?\s*$", re.M)


def _norm(n: str) -> str:
    if re.fullmatch(r"\d{1,3}(,\d{3})+", n):
        n = n.replace(",", "")
    elif re.fullmatch(r"[1-9]\d{0,2}(\.\d{3})+", n):
        n = n.replace(".", "")              # German thousands: 2.100 is 2100 (no rendering has 3 decimals)
    n = n.replace(",", ".")
    return n.split(".")[0] if re.fullmatch(r"\d+\.0+", n) else n


# Spelled-out numbers are numbers: "ninety hours" is checked exactly like
# "90 hours". Writers spell numbers out often, and a check that reads only
# digits lets an invented "ninety" through.
_UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2)}
_SCALES = {"hundred": 100, "thousand": 1000, "million": 1_000_000, "billion": 1_000_000_000}
_MULT = {"twice": 2, "thrice": 3, "double": 2, "doubled": 2, "triple": 3, "tripled": 3,
         "quadruple": 4, "quadrupled": 4}
_U = "|".join(sorted(_UNITS, key=len, reverse=True))
_U9 = "|".join(w for w, i in _UNITS.items() if 1 <= i <= 9)
_D = "|".join(_TENS)
_B100 = rf"(?:(?:{_D})(?:[-\s]+(?:{_U9}))?|{_U})"
_B1000 = rf"(?:(?:{_B100}|an?)\s+hundred(?:\s+(?:and\s+)?{_B100})?|{_B100})"
_B1E6 = rf"(?:(?:{_B1000}|an?)\s+thousand(?:,?\s+(?:and\s+)?{_B1000})?|{_B1000})"
_BIG = rf"(?:(?:{_B1000}|an?)\s+(?:million|billion)(?:,?\s+(?:and\s+)?{_B1E6})?|{_B1E6})"
_WORDNUM = re.compile(
    rf"\b(?:half\s+a\s+dozen|(?:{_B100}|an?)\s+dozen|{_BIG}(?:\s+and\s+a\s+half)?)\b"
    rf"|\b(?:{'|'.join(_MULT)})\b|\b(?:{_BIG})-?fold\b", re.I)


def _word_value(phrase: str) -> float:
    words = [w for w in re.split(r"[\s,-]+", phrase.lower()) if w and w != "and"]
    if words[:3] == ["half", "a", "dozen"]:
        return 6
    if words[-1] in _MULT:
        return _MULT[words[-1]]
    if words[-1].endswith("fold"):
        words[-1] = words[-1][:-4]
    half = words[-2:] == ["a", "half"]
    if half:
        words = words[:-2]
    total = cur = 0
    for w in words:
        if w in _UNITS or w in _TENS:
            cur += _UNITS.get(w, _TENS.get(w, 0))
        elif w in ("a", "an"):
            cur = cur or 1
        elif w == "hundred":
            cur = (cur or 1) * 100
        elif w == "dozen":
            cur = (cur or 1) * 12
        elif w in _SCALES:
            total += (cur or 1) * _SCALES[w]
            cur = 0
    return total + cur + (0.5 if half else 0)


# The same in German, from thirteen up (0-12 are free anyway, and "ein" is an
# article): "neunzig Stunden", "dreihundertzwanzig", "zweitausend". A German
# story's spelled-out number went unread, so an invented one passed.
_DE_ONES = {w: i for i, w in enumerate("ein zwei drei vier fünf sechs sieben acht neun".split(), start=1)}
_DE_ONES["eins"] = 1
_DE_TEENS = {"zehn": 10, "elf": 11, "zwölf": 12, "dreizehn": 13, "vierzehn": 14, "fünfzehn": 15,
             "sechzehn": 16, "siebzehn": 17, "achtzehn": 18, "neunzehn": 19}
_DE_TENS = {"zwanzig": 20, "dreißig": 30, "dreissig": 30, "vierzig": 40, "fünfzig": 50, "sechzig": 60,
            "siebzig": 70, "achtzig": 80, "neunzig": 90}
_O = "|".join(sorted(_DE_ONES, key=len, reverse=True))
_T = "|".join(_DE_TENS)
_DE_SM = rf"(?:(?:(?:{_O})und)?(?:{_T})|{'|'.join(_DE_TEENS)}|{_O})"
_DE_H = rf"(?:(?:{_O})?hundert(?:und)?(?:{_DE_SM})?)"
_DE_WORDNUM = re.compile(
    rf"\b(?:(?:{_DE_H}|{_DE_SM})?tausend(?:{_DE_H}|{_DE_SM})?|{_DE_H}|(?:(?:{_O})und)?(?:{_T})"
    rf"|{'|'.join(w for w, i in _DE_TEENS.items() if i >= 13)})\b", re.I)


def _de_small(s: str) -> int:
    if not s:
        return 0
    if s in _DE_TEENS or s in _DE_ONES:
        return _DE_TEENS.get(s) or _DE_ONES[s]
    m = re.fullmatch(rf"(?:({_O})und)?({_T})", s)
    return (_DE_ONES.get(m.group(1), 0) + _DE_TENS[m.group(2)]) if m else 0


def _de_hundreds(s: str) -> int:
    if "hundert" not in s:
        return _de_small(s)
    head, rest = s.split("hundert", 1)
    return _DE_ONES.get(head, 1) * 100 + _de_small(rest[3:] if rest.startswith("und") else rest)


def _de_value(word: str) -> int:
    w, total = word.lower(), 0
    if "tausend" in w:
        head, w = w.split("tausend", 1)
        total = (_de_hundreds(head) or 1) * 1000
    return total + _de_hundreds(w)


def spell_out_to_digits(text: str) -> str:
    """"ninety-five hours" → "95 hours", "a hundred" → "100", "a dozen" →
    "12", "two and a half days" → "2.5 days", "twice" → "2"; German from
    thirteen up: "neunzig Stunden" → "90 Stunden"."""
    def rep(m):
        v = _word_value(m.group(0))
        return str(int(v)) if v == int(v) else str(v)
    out = _WORDNUM.sub(rep, text or "")
    return _DE_WORDNUM.sub(lambda m: str(_de_value(m.group(0))), out)


def numerals(text: str) -> set:
    return {_norm(n) for n in _NUM.findall(spell_out_to_digits(text))}


# A vague quantifier claims a bound, not a value: "over a hundred hours"
# needs a cited value above 100, "dozens of" one of at least 24. The bound is
# checked against the card's own values, never against a number that merely
# appears on it (a share of 100% does not make "over a hundred hours" true).
_OVER = re.compile(r"\b(?:just\s+)?(?:over|more\s+than|above|upwards\s+of|in\s+excess\s+of|north\s+of"
                   r"|über|mehr\s+als|oberhalb\s+von)\s+(\d+(?:[.,]\d+)*)", re.I)
_PLURAL = re.compile(r"\b(?:(dozens|hundreds|thousands|millions)\s+(?:and\s+\w+\s+)?of"
                     r"|(dutzende|hunderte|tausende)n?)\b", re.I)
_PLURAL_MIN = {"dozens": 24, "hundreds": 200, "thousands": 2000, "millions": 2_000_000,
               "dutzende": 24, "hunderte": 200, "tausende": 2000}


def _claims(text: str) -> tuple:
    """(exact numerals, [(bound, strict, phrase)]) of a sentence, number
    words read as numbers."""
    t = spell_out_to_digits(text)
    bounds = []

    def over(m):
        bounds.append((float(_norm(m.group(1))), True, m.group(0)))
        return " "
    t = _OVER.sub(over, t)

    def plural(m):
        bounds.append((_PLURAL_MIN[(m.group(1) or m.group(2)).lower()], False, m.group(0)))
        return " "
    t = _PLURAL.sub(plural, t)
    return numerals(t), bounds


def _holds(bound: float, strict: bool, values: list, allowed: set) -> bool:
    """Whether a bound stands on the card: a value past it - or the bound's
    own number is the card's ("90 hours over 26 weeks" says 26, it claims
    nothing above it)."""
    n = str(int(bound)) if bound == int(bound) else str(bound)
    return n in allowed or any(v > bound if strict else v >= bound for v in values)


_ISO_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _date_parts(slots: dict) -> set:
    """The day, month and year of every date a card carries, as numbers of
    their own: "am 14. Oktober" is the card's "2026-10-14", which a German
    claim writes "14.10.2026" - one token, so the 14 was "not on the card"."""
    out = set()
    for v in (slots or {}).values():
        for y, m, d in _ISO_DATE.findall(str(v)):
            out |= {y, str(int(m)), str(int(d))}
    return out


def _values(numbers: set) -> list:
    out = []
    for n in numbers:
        try:
            out.append(float(n))
        except ValueError:
            pass
    return out


def _strip_titles(text: str, titles) -> str:
    """A number inside a cited title is the title's ("Blade Runner 2049",
    "Seven"): out of the sentence before its numbers are read. Case-sensitive,
    so the film Seven goes and "seven hours" stays."""
    for t in sorted({t for t in titles if t}, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(t)}(?!\w)" if t[-1].isalnum() else re.escape(t), " ", text)
    return text


def evidence(cards: list, picks: dict) -> dict:
    """{id: {"numbers": set, "titles": set, "names": set}} for every card and
    pick. ``numbers`` are the card's own (claim, values, approved
    renderings) — not its titles' digits, which ``names`` (the titles as
    written) take out of a sentence instead."""
    out = {}
    for c in cards:
        blob = " ".join([_strip_titles(c["claim"], c["refs"]), *[str(v) for v in c["values"].values()],
                         *[r for v in c["say"].values() for r in v]])
        out[c["id"]] = {"numbers": numerals(blob) | _date_parts(c.get("slots")),
                        # a date's year is no amount: "over 100 episodes" stood on the 2026 of a day
                        "years": {y for v in (c.get("slots") or {}).values() for y, _m, _d in _ISO_DATE.findall(str(v))},
                        "titles": {r.lower() for r in c["refs"]},
                        "names": set(c["refs"])}
    for uid, p in picks.items():
        title = p.get("title") or ""
        blob = " ".join(str(x) for x in (p.get("year"), _strip_titles(p.get("reason") or "", [title])) if x)
        out[uid] = {"numbers": numerals(blob), "titles": {title.lower()}, "names": {title}}
    return out


def _small() -> set:
    return {str(n) for n in range(0, 13)}


def _sentences(text: str) -> list:
    """Sentences with the citations each rests on. A sentence without its
    own citation takes the next cited sentence's — models often cite once at
    the end of a two-sentence thought — and trailing ones take none here
    (the caller falls back to the section's own card)."""
    out, pending = [], []
    for sent in (s for s in _SENT.split(text.strip()) if s.strip()):
        cites = [c.strip() for m in _CITE.findall(sent) for c in m.split(",")
                 if c.strip()[:1] in ("I", "U")]
        if cites:
            out += [(p, cites) for p in pending] + [(sent, cites)]
            pending = []
        else:
            pending.append(sent)
    return out + [(p, []) for p in pending]


def stray_placeholders(text: str, names) -> list:
    """The machine names (``wrapup_insights.placeholders``) and template
    braces that ended up in a text - a slot copied in as a word ("Du
    verbringst eine new_share: 85% ...")."""
    found = sorted(n for n in names or () if re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text or ""))
    if "{" in (text or "") or "}" in (text or ""):
        found.append("{...}")
    return found


# "283 days | nine months": two renderings of one value side by side
_TWO_WAYS = re.compile(r"\S\s\|\s\S")
# A stored story written before the renderings were offered as a choice is
# written again once (wrapup_story.due_wrapups); assemble stamps the format.
STORY_FMT = 2


def check_section(text: str, headline: str, own: list, ev: dict, known_titles: list,
                  placeholders=(), free=()) -> list:
    """The faults of one written section. Strict on truth: each sentence's
    numerals must be its cited cards' (or the section's own card's), and a
    library title it names must be on one of them; no machine name of a
    card (``placeholders``) is said. ``own``: the ids the section is about
    (its card, or the pick)."""
    faults = []
    if not text.strip():
        return ["the section is empty"]
    for n in stray_placeholders(f"{headline}\n{text}", placeholders):
        faults.append(f"\"{n}\" is a field name, not a word: say the fact itself")
    if _TWO_WAYS.search(f"{headline}\n{text}"):
        faults.append("\"a | b\" gives two ways to say one fact: write one of them")
    if len(text) > _TEXT_MAX:
        faults.append(f"too long ({len(text)} characters, at most {_TEXT_MAX})")
    own_ev = [ev[i] for i in own if i in ev]
    # ``free``: numbers any sentence may say - the period's own year
    allowed_own = set().union(*(e["numbers"] for e in own_ev)) | _small() | set(free)
    own_names = set().union(*(e.get("names", ()) for e in own_ev))
    own_values = _values(set().union(*(e["numbers"] - e.get("years", set()) for e in own_ev)))
    exact, bounds = _claims(_strip_titles(headline, own_names))
    for n in exact - allowed_own:
        faults.append(f"the headline's number {n} is not on the card")
    for b, strict, phrase in bounds:
        if not _holds(b, strict, own_values, allowed_own):
            faults.append(f"the headline's \"{phrase}\" is more than the card has")
    for sent, cites in _sentences(text):
        cites = cites or [i for i in own if i in ev]
        if not cites:
            faults.append(f"no citation: \"{sent[:80]}\"")
            continue
        unknown = [c for c in cites if c not in ev]
        if unknown:
            faults.append(f"cites {', '.join(unknown)}, which is not a card")
            continue
        bare = _CITE.sub("", sent)
        allowed = set().union(*(ev[c]["numbers"] for c in cites)) | _small() | set(free)
        names = set().union(*(ev[c].get("names", ()) for c in cites)) | own_names
        exact, bounds = _claims(_strip_titles(bare, names))
        for n in exact - allowed:
            faults.append(f"the number {n} is not on {', '.join(cites)}: \"{bare.strip()[:80]}\"")
        for b, strict, phrase in bounds:
            if not _holds(b, strict, _values(set().union(
                    *(ev[c]["numbers"] - ev[c].get("years", set()) for c in cites))), allowed - set(free)):
                faults.append(f"\"{phrase.strip()}\" is more than {', '.join(cites)} has: "
                              f"\"{bare.strip()[:80]}\"")
        titles = set().union(*(ev[c]["titles"] for c in cites)) | set().union(
            *(ev[i]["titles"] for i in own if i in ev))
        # As the title is written: "the community gives it 6.4" does not name
        # the series Community, nor "lost count" the series Lost - read without
        # case, a library with such a title failed every sentence with the word.
        for t in known_titles:
            if len(t) >= 4 and t.lower() not in titles and re.search(rf"(?<!\w){re.escape(t)}(?!\w)", bare):
                faults.append(f"names {t} without citing the card that has it")
    return faults


def tuck_cites(text: str) -> str:
    """"…hours. [I03]" → "…hours [I03]." — a citation written after the full
    stop belongs to the sentence before it."""
    return re.sub(r"([.?;])\s*(" + _CITE.pattern + r")", r" \2\1", text or "")


def strip_cites(text: str, refs: Optional[dict] = None) -> str:
    """The text as the member reads it: every bracketed id group gone, and a
    title id written as a word ("U1 is a dust collector") replaced by the
    title's name when ``refs`` knows it. An id that is also a word of a
    title stays: it may be a band's or a film's own name."""
    out = re.sub(r"\s+([.,;?!])", r"\1", _CITE.sub("", text or "")).strip()
    names = {k: (v or {}).get("title") for k, v in (refs or {}).items() if (v or {}).get("title")}
    if names:
        words = {w for t in names.values() for w in re.findall(r"\w+", t)}

        def swap(m):
            rid = m.group(0)
            return names[rid] if rid in names and rid not in words else rid
        out = _BARE_ID.sub(swap, out)
    return re.sub(r"  +", " ", out)


def clean_story(story: Optional[dict]) -> Optional[dict]:
    """A stored story with its prose cleaned (strip_cites with its own
    refs): stories written before the F-id fix still carried "[I02, F50]"
    and "U1". Applied when a story is loaded; idempotent. Pure."""
    if not isinstance(story, dict):
        return story
    refs = story.get("refs") or {}

    def c(text):
        return strip_cites(text, refs) if isinstance(text, str) else text
    for s in story.get("slides") or []:
        s["text"], s["headline"] = c(s.get("text")), c(s.get("headline"))
    for ch in story.get("era_chapters") or []:
        ch["commentary"], ch["title"] = c(ch.get("commentary")), c(ch.get("title"))
    rt = story.get("roast_and_toast")
    if isinstance(rt, dict):
        rt["roast"], rt["toast"] = c(rt.get("roast")), c(rt.get("toast"))
    hook = story.get("look_ahead_hook")
    if isinstance(hook, dict):
        hook["challenge"] = c(hook.get("challenge"))
    for k in ("archetype_title", "archetype_subhead", "share_line"):
        if k in story:
            story[k] = c(story[k])
    return story


def parse_sections(raw: str) -> dict:
    """{"I03": (headline, text), "ROAST": ("", text), …} from the writer."""
    out, marks = {}, list(_SECTION.finditer(raw or ""))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(raw)
        out[m.group(1)] = ((m.group(2) or "").strip()[:_HEAD_MAX], raw[m.end():end].strip())
    return out


# ── the editor ──────────────────────────────────────────────────────────────

def editor_schema(n_cards: int) -> dict:
    card = {"type": "string", "pattern": r"^I\d{2}$"}
    return {"type": "object", "properties": {
        "arc": {"type": "array", "items": card, "minItems": min(_ARC_MIN, n_cards),
                "maxItems": _ARC_MAX},
        "roast": card, "toast": card,
        "archetype_trait": {"type": "string"},
        "archetype_title": {"type": "string", "maxLength": 44},
        "archetype_subhead": {"type": "string", "maxLength": 160},
        "share_line": {"type": "string", "maxLength": 110},
        "next_pick": {"type": "string"},
        "cluster_names": {"type": "array", "items": {"type": "object", "properties": {
            "ref": {"type": "string"}, "name": {"type": "string", "maxLength": 36}},
            "required": ["ref", "name"]}, "maxItems": 3}},
        "required": ["arc", "roast", "toast", "archetype_trait", "archetype_title",
                     "archetype_subhead", "share_line", "next_pick"]}


def default_edit(cards: list, traits: list, picks: dict, lang: str = "en") -> dict:
    """The editor's choice made by rule: the top cards in beat order, the
    strongest confession or twist as the roast, the strongest identity or
    superlative as the toast."""
    from src.services.wrapup_story import trait_title
    order = list(BEAT_HEADLINES)
    top = sorted(cards[:_ARC_MAX], key=lambda c: (order.index(c["slide"]) if c["slide"] in order else 99,
                                                  -c["score"]))
    roast = next((c["id"] for c in cards if c["kind"] in ("confession", "contrast") and _roastable(c)),
                 next((c["id"] for c in cards if _roastable(c)), cards[0]["id"]))
    toast = next((c["id"] for c in cards if c["kind"] in ("identity", "superlative") and c["id"] != roast),
                 cards[-1]["id"])
    key = traits[0] if traits else None
    title, sub = trait_title(key, lang)
    return {"arc": [c["id"] for c in top], "roast": roast, "toast": toast, "archetype_trait": key,
            "archetype_title": title, "archetype_subhead": sub, "share_line": title,
            "next_pick": next(iter(picks), ""), "cluster_names": []}


# What the editor needs to know about writing in a language. German nouns
# for a person carry a gender ("-siegerin"), and the member's is not known:
# the archetype names the way of watching, its line says what was watched.
_LANGUAGE_NOTES = {
    "de": ("\n  In German the archetype_title names a way of watching, not a person: no gendered person noun "
           "(\"Serien-Sprint\", not \"Serien-Sprintsiegerin\"), and the archetype_subhead uses no personal "
           "pronoun (er, sie) - it says what was watched."),
}
# Raw: the regex engine reads the escapes, so a scanner sees the ranges (the
# regional indicators 1F1E6-1F1FF lie inside 1F000-1FAFF; code scanning 217).
_EMOJI = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")


def no_emoji(text: str) -> str:
    """Archetype, line and share line carry no emoji (the UI's own rule)."""
    return re.sub(r"\s{2,}", " ", _EMOJI.sub("", text or "")).strip()


# Cards that say how MUCH was watched, not what was chosen: no roast. A roast
# teases a choice; "a pathetic drop from ..." (owner's read on real data) is a
# verdict on the watching itself.
NOT_FOR_ROAST = {"tempo_down", "tempo_up"}


def _roastable(c: dict) -> bool:
    return c.get("key") not in NOT_FOR_ROAST


def check_edit(e: dict, cards: list, traits: list, picks: dict, clusters: dict) -> list:
    ids = {c["id"] for c in cards}
    faults = []
    arc = e.get("arc") or []
    if len(arc) < min(_ARC_MIN, len(ids)) or len(set(arc)) != len(arc) or not set(arc) <= ids:
        faults.append(f"arc must be {min(_ARC_MIN, len(ids))}-{_ARC_MAX} distinct card ids")
    for k in ("roast", "toast"):
        if e.get(k) not in ids:
            faults.append(f"{k} must be a card id")
    if traits and e.get("archetype_trait") not in traits:
        faults.append(f"archetype_trait must be one of {', '.join(traits)}")
    if e.get("next_pick") and e["next_pick"] not in picks:
        faults.append("next_pick must be a U# pick or empty")
    if any(cn.get("ref") not in clusters for cn in e.get("cluster_names") or []):
        faults.append("cluster_names may only name the C# clusters")
    return faults


# ── the brief ───────────────────────────────────────────────────────────────

def _card_line(c: dict) -> str:
    from src.services.wrapup_insights import say_line
    say = say_line(c["say"])
    return (f"{c['id']} [{c['slide']}] {c['claim']} — why: {c['why']}."
            + (f" Say one of each: {say}." if say else ""))


from src.services.curator_voice import WORK  # noqa: E402 - the shared voice law

EDITOR_SYSTEM = """You are Curatarr's editor, planning ONE person's wrap-up from ranked insight
cards. You choose; you do not write the story yet.
- arc: 3-7 card ids in the order the story should tell them — open with a number, end on
  who they were. Prefer high scores; one card per beat is plenty.
- roast: the card that shows a blind spot or a contradiction in what they chose - never one about
  how much they watched. toast: the card that shows their strongest taste. Either may also be in
  the arc.
- archetype_trait: one of the TRAITS. archetype_title: 2-4 words, a role they earned from
  it, concrete and a little pointed ("The Midnight Completionist"); never Enthusiast, Lover,
  Fan, Buff, Aficionado. archetype_subhead: one sentence that earns it from the cards - about
  what they watched and how, never a verdict on who they are.
- share_line: under 100 characters, something they would post.
- next_pick: the U# pick to end on, or "" when there is none.
- cluster_names: a 2-4 word name for each C# taste cluster, if any.
- Write archetype_title, archetype_subhead, share_line and cluster_names in {language}, the
  language of the story, without emojis.{language_note}
- """ + WORK + """
Answer with the JSON object only."""

WRITER_SYSTEM = """You are Curatarr, the household's media curator, writing ONE person's wrap-up in {language}.
FORMAT: one section per ID in the PLAN, in that order, each headed "## <its ID> | <headline>" - never two cards in one section - then ## ROAST, ## TOAST and ## NEXT.

You know them from months of arguing about what stays on the server. Voice: a sharp critic
friend — dry, specific, affectionate underneath. Never a greeting card.
""" + WORK + """

## <ID> | <headline, under 60 characters>
<2-3 sentences about that card>

## ROAST
<1-2 sentences: the blind spot the roast card proves - tease the choice, never the person>
## TOAST
<1-2 sentences: their best taste, with respect>
## NEXT
<1-2 sentences: the challenge, around the next pick>

RULES
- A headline says what the titles and the hours did, never a verdict on the person or their choices.
- End each sentence (or each two-sentence thought) with the cards it rests on in
  brackets: [I03] or [I03, I07] or [U1]. Outside the brackets, a title by its name, never its id.
- Numbers: only the cited cards' own, written as the card writes them or as one of its
  "Say" renderings. Never compute one.
- Name a title only when a cited card has it.
- Wit comes from putting two real facts side by side, not from adjectives.
- If YOUR WORDS are given, you may quote one back to them where it fits — exactly, in quotes.
No preamble, no closing remark: only the sections."""


def build_writer_brief(plan: list, cards_by_id: dict, edit: dict, picks: dict,
                       quotes: list, sheet: str) -> str:
    lines = ["PLAN (write these, in order):"]
    lines += [_card_line(cards_by_id[i]) for i in plan]
    for k in ("roast", "toast"):
        lines.append(f"{k.upper()} card: {_card_line(cards_by_id[edit[k]])}")
    p = picks.get(edit.get("next_pick") or "")
    if p:
        lines.append(f"NEXT pick {edit['next_pick']}: {p['title']}"
                     + (f" ({p['year']})" if p.get("year") else "")
                     + (f" — {p['reason']}" if p.get("reason") else ""))
    if quotes:
        lines.append("YOUR WORDS (things they told you in debates; quote at most one, exactly):")
        lines += [f"- about {q['title']}: \"{q['text']}\"" for q in quotes]
    lines.append(f"ARCHETYPE: {edit['archetype_title']} — {edit['archetype_subhead']}")
    if sheet:
        lines.append("\nBACKGROUND FACTS (for context; cite only cards):\n" + sheet)
    # The sections to write, last, where the answer starts: the writer once put
    # every arc card in one "## I03" section and the whole story fell to the
    # templates (owner's read, three runs).
    heads = [f"## {i} |" for i in plan] + ["## ROAST", "## TOAST"] + (["## NEXT"] if p else [])
    lines.append("\nWRITE THESE SECTIONS, one each, in this order: " + "   ".join(heads))
    return "\n".join(lines)


# ── the model calls ─────────────────────────────────────────────────────────

async def _ask(messages: list, *, fmt=None, temperature: float, predict: int) -> str:
    from src.config import settings
    from src.services.llm_errors import post_chat
    from src.services.llm_priority import background_curator_call
    from src.services.llm_utils import curator_payload
    from src.services.ollama_hosts import host_for
    host = host_for("curator")
    model = settings.CURATOR_MODEL or settings.BASE_CURATOR_MODEL
    payload = curator_payload(messages, model=model, temperature=temperature, num_predict=predict,
                              fmt=fmt, repeat_penalty=1.0 if fmt else 1.1, host=host)
    data = await background_curator_call(
        "wrap-up", lambda: post_chat(host.url, payload, read_timeout=_TIMEOUT))
    return (data.get("message") or {}).get("content", "") or ""


def _model_name() -> str:
    from src.config import settings
    return settings.CURATOR_MODEL or settings.BASE_CURATOR_MODEL


# ── the pipeline ────────────────────────────────────────────────────────────

def _template(section: str, card: Optional[dict], pick: Optional[dict], lang: str = "en") -> tuple:
    """(headline, text) for a section the writer could not write: the
    card's claim with the headline and warm line of that fact, in ``lang``
    (en/de; services/wrapup_claims)."""
    from src.services import wrapup_claims as wc
    tx = _CLOSERS.get(lang) or _CLOSERS["en"]
    if section == "NEXT":
        if not pick:
            return "", ""
        why = f" {pick['reason'].rstrip('.')}." if pick.get("reason") and lang == "en" else ""
        return "", tx["NEXT"].format(title=pick["title"]) + why
    head = ""
    if section.startswith("I"):
        head = wc.headline(card, lang) or beat_headline(card["slide"], lang)
    closer = tx.get(section) or wc.warm(card, lang)
    return head, f"{wc.claim(card, lang)} {closer}".strip()


async def write(facts: dict, sheet: str, idx: dict, cards: list, *, quotes: list = (),
                lang: str = "en") -> tuple:
    """(story dict, source, model) — source llm / llm_repaired / fallback.
    Never raises on a bad answer: what fails falls back slide by slide."""
    import json
    from src.services.llm_errors import LLMCallError
    from src.services.llm_utils import parse_llm_json

    picks = idx.get("picks") or {}
    traits = idx.get("traits") or []
    clusters = idx.get("clusters") or {}
    cards_by_id = {c["id"]: c for c in cards}
    known_titles = sorted({v["title"] for v in (idx.get("items") or {}).values()}
                          | {p["title"] for p in picks.values()}, key=len, reverse=True)
    model = _model_name()
    if not cards:
        return None, "nothing worth saying", model

    # 1. the editor
    edit, edit_source = None, "fallback"
    try:
        raw = await _ask([{"role": "system", "content": EDITOR_SYSTEM.format(
                              language=LANG_NAMES.get(lang, "English"), language_note=_LANGUAGE_NOTES.get(lang, ""))},
                          {"role": "user", "content": "CARDS:\n" + "\n".join(_card_line(c) for c in cards)
                           + (f"\nTRAITS: {', '.join(traits)}" if traits else "")
                           + (f"\nPICKS: " + "; ".join(f"{k} {v['title']}" for k, v in picks.items())
                              if picks else "")
                           + (f"\nCLUSTERS: " + "; ".join(f"{k} around {', '.join(v.get('top_titles') or [])}"
                                                          for k, v in clusters.items()) if clusters else "")}],
                         fmt=editor_schema(len(cards)), temperature=_TEMP_EDITOR, predict=_PREDICT_EDITOR)
        cand = parse_llm_json(raw)
        if isinstance(cand, dict) and not check_edit(cand, cards, traits, picks, clusters):
            edit, edit_source = cand, "llm"
        else:
            logger.info("[wrapup] editor answer unusable: %s",
                        check_edit(cand, cards, traits, picks, clusters) if isinstance(cand, dict) else "no JSON")
    except LLMCallError as e:
        logger.info("[wrapup] editor unavailable: %s", e)
        return None, f"curator unavailable: {e}", model
    except (ValueError, TypeError) as e:
        logger.info("[wrapup] editor answer was not JSON: %s", e)
    edit = edit or default_edit(cards, traits, picks, lang)
    if edit["roast"] in cards_by_id and not _roastable(cards_by_id[edit["roast"]]):
        edit["roast"] = default_edit(cards, traits, picks, lang)["roast"]   # an amount is no choice
    from src.services.wrapup_insights import placeholders as _placeholders
    slots = _placeholders(cards)
    names = known_titles
    allowed_head = set().union(*(numerals(_card_line(c)) for c in cards)) | _small()
    for k in ("archetype_title", "archetype_subhead", "share_line"):
        edit[k] = no_emoji(fix_style(edit.get(k) or "", names, lang))
        if numerals(edit[k]) - allowed_head or stray_placeholders(edit[k], slots):
            edit[k] = default_edit(cards, traits, picks, lang)[k]

    sections = [*edit["arc"], "ROAST", "TOAST"] + (["NEXT"] if edit.get("next_pick") else [])
    own = {s: [s] for s in edit["arc"]}
    own.update({"ROAST": [edit["roast"]], "TOAST": [edit["toast"]],
                "NEXT": [edit["next_pick"]] if edit.get("next_pick") else []})
    ev = evidence(cards, picks)
    # "Your 2026": the year of the period is no claim of a card
    per = facts.get("period") or {}
    free = {y for y in re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)",
                                  " ".join(str(per.get(k) or "") for k in ("key", "start", "end")))}
    # The background sheet is English (facts as the code names them); a story
    # in another language gets only its cards, already in that language - an
    # English line in the brief was copied into the German text.
    brief = build_writer_brief(edit["arc"], cards_by_id, edit, picks, list(quotes),
                               sheet if lang == "en" else "")
    system = WRITER_SYSTEM.format(language=LANG_NAMES.get(lang, "English"))

    def judge(parsed: dict) -> dict:
        out = {}
        for s in sections:
            head, text = parsed.get(s, ("", ""))
            text = fix_style(tuck_cites(text), names, lang)
            head = fix_style(head, names, lang)
            faults = check_section(text, head, own[s], ev, known_titles, slots, free) if text else ["missing"]
            out[s] = (head, text, faults)
        return out

    # 2. the writer
    written, sources = {}, {}
    try:
        raw = await _ask([{"role": "system", "content": system}, {"role": "user", "content": brief}],
                         temperature=_TEMP_WRITER, predict=_PREDICT_WRITER)
        judged = judge(parse_sections(raw))
        bad = {s: f for s, (_, _, f) in judged.items() if f}
        for s, (h, t, f) in judged.items():
            if not f:
                written[s], sources[s] = (h, t), "llm"
        # 3. one repair turn for the slides that failed, every fault named
        if bad:
            logger.info("[wrapup] %d section(s) back for repair: %s", len(bad), bad)
            ask = ("These sections need fixing. Send ONLY these sections again, each as its own section "
                   "headed \"## <its ID> | <headline>\", every rule kept:\n") + "\n".join(
                f"## {s}: " + "; ".join(f) for s, f in bad.items())
            raw2 = await _ask([{"role": "system", "content": system}, {"role": "user", "content": brief},
                               {"role": "assistant", "content": raw[:4000]},
                               {"role": "user", "content": ask}],
                              temperature=_TEMP_WRITER, predict=_PREDICT_REPAIR)
            judged2 = judge(parse_sections(raw2))
            for s in bad:
                h, t, f = judged2[s]
                if not f:
                    written[s], sources[s] = (h, t), "repaired"
    except LLMCallError as e:
        logger.info("[wrapup] writer unavailable: %s", e)
    # 4. the template, for whatever is still missing
    for s in sections:
        if s not in written:
            card = cards_by_id.get(own[s][0]) if own[s] and own[s][0] in cards_by_id else None
            pick = picks.get(own[s][0]) if own[s] else None
            written[s], sources[s] = _template(s, card, pick, lang), "template"

    story = assemble(edit, written, sources, cards_by_id, idx)
    vals = set(sources.values())
    if vals == {"template"}:
        source = "fallback"
    elif vals == {"llm"} and edit_source == "llm":
        source = "llm"
    else:
        source = "llm_repaired"
    logger.info("[wrapup] story written: %s", json.dumps(Counter(sources.values())))
    return story, source, model


def assemble(edit: dict, written: dict, sources: dict, cards_by_id: dict, idx: dict) -> dict:
    """The v2 story — slides — plus the v1 shape the current page reads
    (chapters, roast and toast, the hook), so both render from one answer."""
    items = idx.setdefault("items", {})
    by_title = {v["title"].lower(): k for k, v in items.items()}

    def trefs(card):
        # Every title a card names is a title of the story: the fact sheet
        # numbers only its own lines' titles, so a ritual's, a night series'
        # or a month's title had no ref - no cover, no music, no medium.
        out, kind = [], (card or {}).get("media_type")
        for r in (card or {}).get("refs", []):
            ref = by_title.get(r.lower())
            if ref is None:
                ref = by_title[r.lower()] = f"T{len(items) + 1}"
                items[ref] = {"title": r, "media_type": kind, "poster": None}
            elif kind and len(card["refs"]) == 1 and not items[ref].get("media_type"):
                items[ref]["media_type"] = kind
            out.append(ref)
        return out

    slides = []
    for cid in edit["arc"]:
        head, text = written[cid]
        card = cards_by_id[cid]
        slides.append({"id": cid, "beat": card["slide"], "kind": card["kind"], "headline": head,
                       "text": strip_cites(text), "item_refs": trefs(card), "source": sources[cid],
                       "media_type": card.get("media_type"),
                       "score": card["score"], **({"private": True} if card.get("private") else {})})
    roast, toast = strip_cites(written["ROAST"][1]), strip_cites(written["TOAST"][1])
    nxt = strip_cites(written.get("NEXT", ("", ""))[1]) if "NEXT" in written else ""
    return {
        "version": 2, "fmt": STORY_FMT,
        "archetype_title": edit["archetype_title"], "archetype_subhead": edit["archetype_subhead"],
        "archetype_trait": edit.get("archetype_trait"), "share_line": edit["share_line"],
        "slides": slides,
        "slide_sources": sources,
        "cluster_names": [cn for cn in edit.get("cluster_names") or []
                          if cn.get("ref") in (idx.get("clusters") or {})],
        # the v1 shape, derived
        "era_chapters": [{"title": s["headline"], "kicker": cards_by_id[s["id"]]["why"][:110],
                          "commentary": s["text"], "item_refs": s["item_refs"], "fact_refs": []}
                         for s in slides],
        "roast_and_toast": {"roast": roast, "toast": toast} if roast and toast else None,
        "look_ahead_hook": ({"challenge": nxt, "item_ref": edit["next_pick"], "fact_refs": []}
                            if nxt else None),
    }
