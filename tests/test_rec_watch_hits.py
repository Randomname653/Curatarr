"""Pure tests for the rec-watch matching core (_match_hits_to_recs).

    python tests/test_rec_watch_hits.py
"""
from _harness import check  # noqa: I001 - first: temp stores


from src.services.plex_sync import _match_hits_to_recs  # noqa: E402


RECS = [
    {"id": 1, "user_id": 1, "title": "Anime A", "category": "anime",
     "tmdb_id": None, "plex_rating_key": "900101"},
    {"id": 2, "user_id": 1, "title": "Film KD", "category": "movie",
     "tmdb_id": 900102, "plex_rating_key": None},
    {"id": 3, "user_id": 2, "title": "Duskwood", "category": "show",
     "tmdb_id": 900103, "plex_rating_key": "12345"},
]

# episode row carries the SERIES rating key as identity_key
m = _match_hits_to_recs(
    [{"user_id": 1, "identity_key": "900101", "title": "Episode 4",
      "series_title": "Anime A", "tmdb_id": None}], RECS)
check("episode hit matches series rec via rating key",
      len(m) == 1 and m[0]["rec_id"] == 1 and m[0]["category"] == "anime")

# tmdb match with a retitled item
m = _match_hits_to_recs(
    [{"user_id": 1, "identity_key": "999999", "title": "Film KD (1991)",
      "series_title": None, "tmdb_id": 900102}], RECS)
check("tmdb id match despite retitle", len(m) == 1 and m[0]["rec_id"] == 2)

# normalized-title fallback (no ids at all)
m = _match_hits_to_recs(
    [{"user_id": 1, "identity_key": None, "title": "anime-a",
      "series_title": None, "tmdb_id": None}], RECS)
check("normalized title fallback", len(m) == 1 and m[0]["rec_id"] == 1)

# user scoping: user 1's play must not match user 2's rec
m = _match_hits_to_recs(
    [{"user_id": 1, "identity_key": "12345", "title": "Duskwood",
      "series_title": "Duskwood", "tmdb_id": 900103}], RECS)
check("cross-user rec is not matched", len(m) == 0)

# non-recommended play matches nothing
m = _match_hits_to_recs(
    [{"user_id": 1, "identity_key": "555", "title": "Some Film HQ",
      "series_title": None, "tmdb_id": 42}], RECS)
check("unrelated play matches nothing", len(m) == 0)

check.done()
