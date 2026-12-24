"""The library lane's order for films: how widely known a film is, next to
the taste.

The taste order alone rarely offers the film somebody starts next. IMDb's
vote count does better, both as it is and against films of the same age, so
the two are mixed. Of every six places four go to that mix, one to pure
taste, so the lists stay personal, and one to a new film, which has few
votes yet. Disliked films stay last.

Films only, and this lane only. Without IMDb's file the taste order stands.
"""
from __future__ import annotations

import asyncio

import numpy as np

from src.services.clock import utc_now

PLACES = ("known", "known", "taste", "known", "known", "new")
W_TASTE, W_KNOWN, W_KNOWN_FOR_AGE = 0.25, 1.0, 1.5
NEW_YEARS = 2                # this release year and the one before
MIN_KNOWN_SHARE = 0.5        # votes for fewer films than this: the file does not fit
MIN_FOR_AGE = 20             # fewer films say nothing about a release year


def _z(values: np.ndarray) -> np.ndarray:
    """Standard scores; an unknown value counts as the middle."""
    known = np.isfinite(values)
    if not known.any():
        return np.zeros(len(values))
    spread = values[known].std()
    return np.where(known, (values - values[known].mean()) / spread, 0.0) if spread > 1e-9 else np.zeros(len(values))


def _year(item: dict) -> float:
    try:
        return float(item.get("year") or np.nan)
    except (TypeError, ValueError):
        return np.nan


def _mix(films: list, votes: np.ndarray) -> np.ndarray:
    cosine = np.array([np.nan if (c := i["_rec_fit"].get("cosine")) is None else c for i in films], dtype=float)
    years = np.array([_year(i) for i in films])
    known = np.log1p(votes)
    for_age = np.full(len(films), np.nan)
    both = np.isfinite(known) & np.isfinite(years)
    if both.sum() >= MIN_FOR_AGE and len(set(years[both])) > 2:
        x = (years - 2000) / 20
        # the usual count for a release year, as a curve over the years
        curve = np.polynomial.Polynomial.fit(x[both], known[both], 2)
        for_age[both] = known[both] - curve(x[both])
    return W_TASTE * _z(cosine) + W_KNOWN * _z(known) + W_KNOWN_FOR_AGE * _z(for_age)


def film_order(ranked: list, votes: dict, this_year: int) -> list:
    """``ranked`` (score_arr_items, in taste order) in the mixed order, as
    copies whose ``_rec_fit`` says which place each got and its rank by
    votes; ``ranked`` itself when there is too little to mix. Pure."""
    if not ranked or any("_rec_fit" not in i for i in ranked):
        return ranked
    films = [i for i in ranked if not i["_rec_fit"].get("disliked")]
    counts = np.array([votes.get(i.get("imdb_id"), np.nan) for i in films], dtype=float)
    if not films or np.isfinite(counts).mean() < MIN_KNOWN_SHARE:
        return ranked

    by_votes = [int(n) for n in np.argsort(-counts, kind="stable") if np.isfinite(counts[n])]
    known_rank = {n: place for place, n in enumerate(by_votes, 1)}
    by_mix = [int(n) for n in np.argsort(-_mix(films, counts), kind="stable")]
    queues = {"known": iter(by_mix), "taste": iter(range(len(films))),
              "new": iter([n for n in by_mix if _year(films[n]) > this_year - NEW_YEARS])}
    out, used = [], set()
    while len(out) < len(films):
        slot = PLACES[len(out) % len(PLACES)]
        n = next((n for n in queues[slot] if n not in used), None)
        if n is None:                                     # no new film left
            slot = "known"
            n = next(n for n in queues[slot] if n not in used)
        used.add(n)
        out.append({**films[n], "_rec_fit": {**films[n]["_rec_fit"], "slot": slot,
                                             "known_rank": known_rank.get(n)}})
    return out + [i for i in ranked if i["_rec_fit"].get("disliked")]


async def library_order(category: str, ranked: list, top_n: int) -> list:
    """The first ``top_n`` for the library lane: films mixed, everything
    else in the taste order it came in."""
    if category != "movie":
        return ranked[:top_n]
    from src.services.imdb_ratings import votes_of
    votes = await asyncio.to_thread(votes_of, [i.get("imdb_id") for i in ranked])
    return (await asyncio.to_thread(film_order, ranked, votes, utc_now().year))[:top_n]
