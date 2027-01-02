"""What keeps a title: one rule for the deletion scan (recommendations_engine)
and Reconsider (scan_verdict), so the same data gives the same label in both.

The judge says whether a title fits the owner. Code adds what is on record:

* KEEP: the highest prize of its kind, two independent sources in the top
  twentieth, or another household member who really watched it;
* DELETE: the judge cuts it, at least one usable score is on record and none
  is above its median; or its scores are bad;
* OWNER CALL: everything else, with the reason.

Scores are read from the verified data's own fields, never from prose. The
limits come from public datasets, never from a user's library.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from src.services.clock import utc_now

# Lowest tenth / lowest quarter / median / top tenth / top twentieth per
# source and kind of work. IMDb: title.basics and title.ratings, titles with
# 1,000 votes and more. Anime: anime-offline-database's median scores.
# Metacritic (7 reviews and more) and Rotten Tomatoes (20 and more): public
# datasets from March 2025 and April 2023. None: not calculated.
LIMITS_AS_OF = "2026-12"


class Limits(NamedTuple):
    low: float
    quarter: Optional[float]
    median: float
    tenth: Optional[float]
    top: float


IMDB_FILM = Limits(4.7, 5.6, 6.4, 7.5, 7.8)
IMDB_SERIES = Limits(6.0, 6.7, 7.3, 8.3, 8.6)
METACRITIC_FILM = Limits(36, None, 61, 81, 85)
TOMATOES_FILM = Limits(25, None, 74, None, 98)
ANIME = {
    "TV": Limits(5.5, 6.1, 6.8, 7.9, 8.2),
    "MOVIE": Limits(4.7, 5.4, 6.2, 7.7, 8.0),
    "OVA": Limits(4.9, 5.6, 6.1, 7.3, 7.6),
    "ONA": Limits(5.1, 5.7, 6.4, 7.7, 8.0),
    "SPECIAL": Limits(5.0, 5.6, 6.3, 7.2, 7.5),
}
# Films only: a series' genre hardly moves its median. Lowest tenth, median
# and top twentieth of IMDb, Metacritic, Rotten Tomatoes.
FILM_GENRES = {
    "drama": ((5.2, 6.6, 7.9), (40, 63, 86), (33, 77, 97)),
    "comedy": ((4.7, 6.3, 7.7), (33, 56, 82), (19, 66, 96)),
    "action": ((4.3, 6.1, 7.7), (30, 51, 78), (16, 53, 94)),
    "thriller": ((4.2, 5.9, 7.6), (33, 56, 82), (19, 65, 95)),
    "horror": ((3.7, 5.3, 7.0), (30, 54, 80), (18, 65, 95)),
    "sci-fi": ((3.6, 5.6, 7.4), (32, 55, 82), (20, 64, 94)),
    "animation": ((5.4, 6.8, 8.0), (40, 65, 88), (29, 77, 98)),
    "documentary": ((6.3, 7.3, 8.2), (55, 71, 86), (68, 90, 100)),
}
_GENRE_NAMES = {"science fiction": "sci-fi"}      # TMDB's name -> IMDb's

MIN_IMDB_VOTES = 1000

# The highest prize of its kind: for the whole work, judged by a jury or peers
# and known beyond its own scene. Matched against a whole award name as
# Wikidata spells it; an award named without its category is none.
_TOP_PRIZES = {
    "movie": (
        r"academy award for best (picture|international feature film|foreign language film)",
        r"academy award for best (animated|documentary) feature( film)?",
        r"palme d['’]or", r"golden bear", r"golden lion", r"national film registry",
        r"(bafta|césar|goya|european film|hong kong film|blue dragon film) award for best film",
        r"(golden horse|national film) award for best (feature film|narrative feature)",
        r"german film award for best (feature|fiction) film",
        r"david di donatello( award)? for best film",
        r"japan academy (film )?prize for (best film|picture of the year|animation of the year)",
        r"annecy cristal for a feature film", r"crunchyroll anime award for (best film|film of the year)",
        r"(japan media arts festival )?animation division grand prize",
        r"tokyo anime award for animation of the year"),
    "series": (
        r"(?:(?!daytime)[a-z]+ )?emmy award for outstanding (drama|comedy|limited|limited or anthology) series",
        r"(?:(?!daytime)[a-z]+ )?emmy award for outstanding (miniseries|miniseries or movie|animated program)",
        r"international emmy award for best (drama series|comedy( series)?|tv movie or miniseries|animation|documentary)",
        r"(bafta|british academy) television award for best (drama series|scripted comedy|mini-?series|limited drama)",
        r"(japan media arts festival )?animation division grand prize",
        r"tokyo anime award for animation of the year", r"crunchyroll anime award for anime of the year",
        r"(adolf[- ])?grimme[- ](preis|prize|award)"),
    "music": (
        r"grammy award for (album|record|song) of the year",
        r"mercury (music )?prize", r"polar music prize", r"pulitzer prize for music",
        r"brit award for (best |mastercard )?british album( of the year)?",
        r"juno award for album of the year", r"rock and roll hall of fame"),
}
_TOP = {kind: re.compile("|".join(f"(?:{rx})" for rx in rows), re.I) for kind, rows in _TOP_PRIZES.items()}


# The one honour read from the distilled significance: a selection is always
# the film's own.
_REGISTRY = re.compile(r"\b(?:selected|chosen|added|inducted|preserv\w+)\b[^.\n]{0,100}\bNational Film Registry", re.I)


def top_prizes(awards: Optional[Sequence[Any]], kind: str) -> list[str]:
    """The names among ``awards`` that are the highest prize for a ``kind``
    of work ("movie", "series" or "music")."""
    return [a for a in awards or [] if isinstance(a, str) and _TOP[kind].fullmatch(a.strip())]


@dataclass(frozen=True)
class Score:
    source: str
    shown: str               # "IMDb 7.2/10"
    value: float
    limits: Limits
    family: str              # independent sources: audience, anime sites, critics
    among: str               # what it is measured against

    @property
    def above(self) -> bool:
        return self.value > self.limits.median

    @property
    def top(self) -> bool:
        return self.value >= self.limits.top

    @property
    def low(self) -> bool:
        return self.value <= self.limits.low

    @property
    def word(self) -> str:
        v, x = self.value, self.limits
        if v <= x.low:
            return "bad"
        if v <= x.median:
            return "weak" if x.quarter is not None and v <= x.quarter else "middling"
        if v >= x.top:
            return "outstanding"
        return "strong" if x.tenth is not None and v >= x.tenth else "good"

    @property
    def line(self) -> str:
        return f"{self.shown} ({self.word} for {self.among}, whose median is {self.limits.median:g})"


@dataclass(frozen=True)
class Standing:
    """A title's scores and highest prize, as far as they are on record."""
    scores: tuple[Score, ...] = ()
    prize: str = ""
    settled: bool = False    # out for a year: only then do scores praise or condemn

    @property
    def outstanding(self) -> bool:
        return (self.settled and len({s.family for s in self.scores if s.top}) >= 2
                and not any(s.value < s.limits.median for s in self.scores))

    @property
    def bad(self) -> bool:
        return (self.settled and any(s.low for s in self.scores)
                and not any(s.above for s in self.scores))

    @property
    def none_above(self) -> bool:
        return bool(self.scores) and not any(s.above for s in self.scores)


def _film_limits(base: Limits, column: int, genres: Sequence[str]) -> Limits:
    """The limits for a film of these genres: the average of its genres, but
    for "bad" the mildest one, and bad among all films as well."""
    cells = [FILM_GENRES[g][column] for g in genres if g in FILM_GENRES]
    if not cells:
        return base
    n = len(cells)
    return base._replace(low=min(base.low, *(c[0] for c in cells)),
                         median=round(sum(c[1] for c in cells) / n, 2),
                         top=round(sum(c[2] for c in cells) / n, 2))


def _number(value: Any) -> Optional[float]:
    m = re.match(r"\s*(\d+(?:\.\d+)?)", str(value if value is not None else ""))
    return float(m.group(1)) if m else None


def _genres(vd: Mapping) -> list[str]:
    raw = vd.get("imdb_genres") or vd.get("genres") or []
    names = raw.split(",") if isinstance(raw, str) else raw
    low = [str(g).strip().lower() for g in names]
    return list(dict.fromkeys(_GENRE_NAMES.get(g, g) for g in low))


def _scores(vd: Mapping, category: str) -> list[Score]:
    fmt = str(vd.get("anime_format") or "").upper()
    film = category == "movie" or fmt == "MOVIE"
    genres = _genres(vd) if film else []
    known = [g for g in genres if g in FILM_GENRES]
    among = f"{'/'.join(known)} films" if known else "films" if film else "series"
    out = []
    im = vd.get("imdb_score")
    rating = _number(im.get("rating")) if isinstance(im, dict) else None
    if rating is not None and isinstance(im, dict) and (_number(im.get("votes")) or 0) >= MIN_IMDB_VOTES:
        out.append(Score("IMDb", f"IMDb {rating:g}/10", round(rating, 1),
                         _film_limits(IMDB_FILM, 0, genres) if film else IMDB_SERIES, "audience", among))
    anime = _number(vd.get("anime_score"))
    if anime is not None and fmt in ANIME:
        out.append(Score("Anime sites", f"Anime sites {anime:.1f}/10", round(anime, 1), ANIME[fmt],
                         "anime sites", "anime films" if film else "anime of this format"))
    if film:
        for source, field, base, column, scale in (
                ("Metacritic", "metacritic", METACRITIC_FILM, 1, "/100"),
                ("Rotten Tomatoes", "rt_score", TOMATOES_FILM, 2, "%")):
            value = _number(vd.get(field))
            if value is not None:
                out.append(Score(source, f"{source} {value:g}{scale}", value,
                                 _film_limits(base, column, genres), "critics", among))
    return out


def standing(vd: Optional[Mapping], category: str, *, today: Optional[date] = None) -> Standing:
    """What the verified data ``vd`` says about a title's rank."""
    if not isinstance(vd, Mapping):
        return Standing()
    if category == "music" or vd.get("media_type") == "music":
        won = top_prizes((vd.get("wd_music") or {}).get("prizes"), "music")
        return Standing(prize=", ".join(won[:3]))
    awards = [*((vd.get("wikidata") or {}).get("awards") or []), *(vd.get("anime_prizes") or [])]
    film = category == "movie" or str(vd.get("anime_format") or "").upper() == "MOVIE"
    won = top_prizes(awards, "movie" if film else "series")
    if film and not won and _REGISTRY.search(str(vd.get("significance") or "")):
        won = ["National Film Registry"]
    year = _number(vd.get("year"))
    # Only the year is on record: a full year has passed for sure once the next one is over.
    this_year = (today or utc_now().date()).year
    return Standing(tuple(_scores(vd, category)), ", ".join(won[:3]),
                    settled=year is not None and year + 1 < this_year)


def owner_finished(watch: Optional[Mapping], category: str, episodes_total: Any) -> bool:
    """Whether the owner saw a film to its end, or nearly all of a series. One
    finished episode is no finished series, a played song no verdict on an artist."""
    if not watch or category == "music":
        return False
    if category in ("show", "anime"):
        total = _number(episodes_total)
        return bool(total) and (watch.get("episodes") or 0) >= 0.9 * (total or 0)
    return bool(watch.get("completed"))


def add_flags(flags: dict, vd: Any, category: str, owner_watch: Optional[Mapping]) -> None:
    """Put the title's ``standing`` and what speaks for it from the owner's own
    viewing (``owner_for``) into the evidence flags."""
    flags["standing"] = standing(vd, category)
    total = vd.get("episodes_total") if isinstance(vd, Mapping) else None
    if owner_finished(owner_watch, category, total):
        flags["owner_for"] = "watched it to the end"


def liked(feedback: Mapping) -> str:
    """What a recorded word of the owner on this title says for it, or ""."""
    return "said they liked it" if str(feedback.get("sentiment") or "").lower() == "positive" else ""


class Decision(NamedTuple):
    label: str               # KEEP, DELETE or OWNER CALL
    guard: str = ""          # why code changed or held back the judge's verdict
    detail: str = ""


def label(verdict: str, flags: Mapping) -> Decision:
    """The label for the judge's ``verdict`` on these evidence flags
    (pillars.build_evidence): CUT or STAGNANT, or a keep that the owner's own
    low rating of the artist (``owner_low``) overrules."""
    st: Standing = flags.get("standing") or Standing()
    member = flags.get("household_claim")
    if member:
        return Decision("KEEP", "household_floor", str(member))
    if flags.get("owner_low") and (st.prize or st.outstanding or "KEEP" in verdict):
        return Decision("OWNER CALL", "owner_rating", "one star or less")
    if st.prize:
        return Decision("KEEP", "top_prize", st.prize)
    if st.outstanding:
        return Decision("KEEP", "outstanding", ", ".join(s.shown for s in st.scores if s.top))
    wants_delete = st.bad or verdict == "CUT"
    if not wants_delete:
        return Decision("OWNER CALL")
    if flags.get("owner_for"):
        return Decision("OWNER CALL", "owner_finished", str(flags["owner_for"]))
    honours = flags.get("major_honours")
    if honours:
        return Decision("OWNER CALL", "stature_floor", ", ".join(honours))
    if not st.scores:
        return Decision("OWNER CALL", "no_scores")
    if not st.none_above:
        return Decision("OWNER CALL", "score_above", ", ".join(s.shown for s in st.scores if s.above))
    return Decision("DELETE", "" if verdict == "CUT" else "bad_scores")


def ruling(verdict: str, flags: Mapping) -> dict:
    """What a card stores of its label, so Reconsider starts from the same
    judgement and can say what changed: the judge's own verdict and the lines
    on record."""
    keep, against = lines(flags)
    return {"judge": verdict, "owner_low": bool(flags.get("owner_low")), "keep": keep, "against": against}


def lines(flags: Mapping) -> tuple[list[str], list[str]]:
    """What is on record (for keeping, against), as Reconsider tells it."""
    st: Standing = flags.get("standing") or Standing()
    keep, against = [], []
    if flags.get("household_claim"):
        keep.append(f"Household: {flags['household_claim']}")
    if st.prize:
        keep.append(f"Won: {st.prize}")
    elif flags.get("major_honours"):
        keep.append("Honours: " + ", ".join(flags["major_honours"]))
    if flags.get("owner_for"):
        keep.append(f"Owner: {flags['owner_for']}")
    for s in st.scores:
        (keep if s.above else against).append(s.line)
    return keep, against
