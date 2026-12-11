"""Verified block: vote mass rides the Rating line.

TMDB vote_count / OMDb imdbVotes were harvested since forever but never
reached the judge — 7.4/10 read identically at 51 votes and at 500k.
Contract: numeric rating + positive votes -> "7.4/10 (24,193 votes)";
no votes / garbage votes -> plain "7.4/10"; content-rating strings stay
on their own line untouched.

    python tests/test_verified_block_votes.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from pathlib import Path


from src.cache.metadata_cache import MetadataCache
from src.services.media_enricher import build_verified_data, format_verified_block

out = format_verified_block({"title": "X", "rating": 7.4, "vote_count": 24193})
check("votes fold into the Rating line", "Rating: 7.4/10 (24,193 votes)" in out)

out = format_verified_block({"title": "X", "rating": 7.4})
check("no votes -> plain score", "Rating: 7.4/10" in out and "votes" not in out)

out = format_verified_block({"title": "X", "rating": 7.4, "vote_count": 0})
check("zero votes -> no empty suffix", "Rating: 7.4/10" in out and "votes" not in out)

out = format_verified_block({"title": "X", "rating": 7.4, "vote_count": "N/A"})
check("garbage vote_count -> plain score", "Rating: 7.4/10" in out and "votes" not in out)

out = format_verified_block({"title": "X", "rating": "PG-13 - Teens",
                             "vote_count": 24193})
check("content-rating strings stay untouched",
      "Content rating: PG-13 - Teens" in out and "votes" not in out)

# ── harvest sweep: the other dropped fields ────────────────────────────────

out = format_verified_block({"title": "X", "rating": 6.2, "scored_by": 41322})
check("MAL scored_by is the vote fallback", "Rating: 6.2/10 (41,322 votes)" in out)

out = format_verified_block({"title": "X", "rating": 6.2, "vote_count": 100,
                             "scored_by": 41322})
check("TMDB/OMDb votes win over scored_by", "(100 votes)" in out)

out = format_verified_block({"title": "X", "rating": 6.2,
                             "anilist_popularity": 45231})
check("AniList popularity gets honest list wording, not fake votes",
      "Rating: 6.2/10 (on 45,231 AniList lists)" in out)

out = format_verified_block({"title": "X", "rating": 6.2, "scored_by": 41322,
                             "anilist_popularity": 45231})
check("real votes beat list-adds", "(41,322 votes)" in out
      and "AniList lists" not in out)

out = format_verified_block({"title": "X", "runtime_min": 122})
check("movie runtime finally prints", "Runtime: 122 min" in out)

out = format_verified_block({"title": "X", "runtime_min": 24,
                             "episodes_total": 12})
check("episodic titles keep the Format line, no duplicate Runtime",
      "12 episodes x 24 min" in out and "Runtime:" not in out)

out = format_verified_block({"title": "X", "listeners": 61234,
                             "playcount": 5470000})
check("artist playcount rides the Community line",
      "Community: 61,234 Last.fm listeners, 5,470,000 plays" in out)

out = format_verified_block({"title": "X", "listeners": 61234})
check("no playcount -> listeners only",
      "Community: 61,234 Last.fm listeners" in out and "plays" not in out)

out = format_verified_block({"title": "X", "disambiguation": "UK rock band"})
check("MB disambiguation renders", "Disambiguation: UK rock band" in out)

out = format_verified_block({"title": "X", "rating": 7.4,
                             "content_rating": "R"})
check("OMDb Rated renders next to the numeric score",
      "Rating: 7.4/10" in out and "Content rating: R" in out)

_cache = MetadataCache()
_cache.set_cache("raw:movie:77", {"title": "X", "rating": 7.4, "vote_count": 24193})
_cache.set_cache("enriched:movie:78", {"title": "Y", "vote_count": 51})
check("build_verified_data passes vote_count through",
      build_verified_data("X", "movie", tmdb_id=77, cache=_cache)["vote_count"] == 24193
      and build_verified_data("Y", "movie", tmdb_id=78, cache=_cache)["vote_count"] == 51)
_cache.close()

src = "".join((Path(__file__).resolve().parents[1] / "src/services" / f).read_text(encoding="utf-8")
              for f in ("media_enricher.py", "anilist_client.py"))
check("fetchers harvest the sweep fields",
      '"anilist_popularity": media.get("popularity")' in src
      and '"playcount":       data.get("playcount")' in src
      and '"disambiguation": data.get("disambiguation", "")' in src)
check("chat fast profile reads the real runtime key",
      '"runtime":       raw.get("runtime_min")' in src)

check.done()
