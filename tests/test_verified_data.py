"""The verified-data builder and its prompt renderer (services/verified_data),
called directly over a real temp metadata cache: which cache entries feed the
dict, how fragmented entries merge, and the exact block a prompt receives.
Invented titles and ids throughout.

    python tests/test_verified_data.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import logging

from src.cache.metadata_cache import MetadataCache
from src.services import media_enricher as me
from src.services import verified_data as vd

check("media_enricher re-exports the builder its callers import and tests patch",
      all(getattr(me, n) is getattr(vd, n) for n in (
          "build_verified_data", "format_verified_block", "_discogs_styles_for",
          "_director_note_for", "_studio_note_for", "_vd_first", "_lyrics_line")))

app_db()   # the series formatter reads the editions table
c = MetadataCache()
c.set_cache("enriched:movie:101", {
    "title": "Film R", "year": 1999, "genres": ["Drama"], "themes": ["memory"],
    "mood": ["quiet"], "plot_summary": "A short summary.", "director": "Person A, Person B",
    "cast_top3": ["Actor A", "Actor B", "Actor C"], "keywords": ["barn"], "source": "tmdb"})
c.set_cache("raw:movie:101", {
    "overview": "A farmer keeps a barn.",
    "overview_extended": "A farmer keeps a barn through a long winter and a longer spring.",
    "writer": "Writer W", "source_author": "Novelist N", "source_kind": "Novel",
    "rating": "7.4", "vote_count": 24193, "runtime_min": 122, "country": "NO",
    "content_rating": "R", "rt_score": "91%", "metacritic": "80", "box_office": "$1,000",
    "imdb_id": "tt0000101", "omdb_checked": True, "extra_context": "Won a festival prize."})

# A show keyed by its arr doc-id; the enriched profile embeds the tmdb id under
# which the significance and the writer were cached.
c.set_cache("enriched:show:sonarr:7", {"title": "Show C", "tmdb_id": 202, "year": 2010})
c.set_cache("raw_prefetch:sonarr:7", {"overview": "A keeper of a lighthouse.", "writer": ""})
c.set_cache("raw:show:202", {"overview": "Lighthouse.", "writer": "Creator K",
                             "significance": "Regarded as a classic.", "seasons": 3,
                             "episodes_total": 30, "runtime_min": 45})

c.set_cache("enriched:anime:900001", {"title": "Series AX", "rating": "PG-13 - Teens"})
c.set_cache("raw:anime:900001", {"episodes_total": 12, "runtime_min": 24, "seasons": 1,
                                 "scored_by": 41322, "anidb_tags": ["mecha"],
                                 "relations": [{"type": "SEQUEL", "title": "Series AY", "year": 2012},
                                               {"type": "SIDE_STORY"}],
                                 "relations_checked": True})

c.set_cache("raw:music:Band Q", {
    "media_type": "music", "name": "Band Q", "type": "Group", "disambiguation": "UK rock band",
    "listeners": 61234, "playcount": 5470000, "bio": "Band Q are a band.",
    "wiki_intro": "Band Q is an English band.", "wd_genres": ["rock"],
    "similar_artists": [f"Band {i}" for i in range(10)],
    "lb_popularity": {"total_listens": 9000, "n_release_groups": 4,
                      "albums": [{"name": "Album Z", "listeners": 300}]}})

# ── which entries feed the dict ─────────────────────────────────────────────
movie = vd.build_verified_data("Film R", "movie", tmdb_id=101, cache=c)
check("the polished profile and the raw API cache merge",
      movie["title"] == "Film R" and movie["themes"] == ["memory"] and movie["writer"] == "Writer W"
      and movie["cast"] == ["Actor A", "Actor B", "Actor C"], movie)
check("the fuller API plot wins over the LLM summary, under both keys",
      movie["plot"] == movie["plot_summary"]
      == "A farmer keeps a barn through a long winter and a longer spring.")
c.set_cache("raw:movie:103", {"overview": "A lighthouse keeper sees the same ship every night "
                                         "and logs it for a whole winter.",
                             "overview_extended": "A keeper sees a ship."})
film_t = vd.build_verified_data("Film T", "movie", tmdb_id=103, cache=c)
check("...also when the short one is OMDb's 'full' plot: length wins, not the source",
      film_t["plot"] == film_t["plot_summary"]
      == "A lighthouse keeper sees the same ship every night and logs it for a whole winter.", film_t)
check("the rating becomes a number and its vote mass rides along",
      movie["rating"] == 7.4 and movie["vote_count"] == 24193, movie["rating"])
check("check flags are booleans", movie["omdb_checked"] is True and movie["significance_checked"] is False
      and movie["lb_checked"] is False)
check("video titles carry no music fields",
      movie["discogs_styles"] is None and movie["wd_genres"] is None and movie["artist_type"] is None)

show = vd.build_verified_data("Show C", "show", plex_rating_key="sonarr:7", cache=c)
check("the doc-id finds the profile, and the id it embeds finds the significance",
      show["significance"] == "Regarded as a classic." and show["seasons"] == 3, show)
check("field-level merge: an empty value never blocks a later entry's real one",
      show["writer"] == "Creator K")
check("...and the doc-id prefetch wins where both have the field",
      show["plot"] == "A keeper of a lighthouse.")

anime = vd.build_verified_data("Series AX", "anime", anilist_id=900001, cache=c)
check("a content-rating string is not a score", anime["rating"] is None and anime["scored_by"] == 41322)

music = vd.build_verified_data("Band Q", "music", cache=c)
check("the title is the last-resort key, and music fields come through",
      music and music["artist_type"] == "Group" and music["wd_genres"] == ["rock"]
      and music["lb_popularity"]["total_listens"] == 9000, music)

check("nothing cached is None", vd.build_verified_data("Film Nope", "movie", tmdb_id=999, cache=c) is None)
check("an empty title adds no fallback key", vd.build_verified_data("", "movie", cache=c) is None)


class _Flaky:
    closed = False

    def get_cache(self, k):
        if k.endswith(":1"):
            raise OSError("disk I/O error")
        return {"response": {"title": "From Two"}} if k.endswith(":2") else None

    def close(self):
        self.closed = True


seen = []


class _H(logging.Handler):
    def emit(self, r):
        seen.append((r.levelno, r.getMessage()))


_h = _H()
logging.getLogger(vd.__name__).addHandler(_h)
try:
    got = vd._vd_first(_Flaky(), ["enriched:movie:1", "enriched:movie:2"])
finally:
    logging.getLogger(vd.__name__).removeHandler(_h)
check("an unreadable cache entry is skipped, not 'no profile'", got == {"title": "From Two"})
check("...and it says so at WARNING", any(lv == logging.WARNING and "verified-data cache read failed" in m
                                          for lv, m in seen), seen)
check("an empty profile is not a hit",
      vd._vd_first(type("E", (), {"get_cache": lambda s, k: {"response": {}}})(), ["a"]) is None)
fl = _Flaky()
vd.build_verified_data("Film R", "movie", cache=fl)
check("an injected cache handle stays open for its owner", fl.closed is False)

check("no studios, no director: no note", vd._studio_note_for(c, None) is None
      and vd._director_note_for(c, None) is None and vd._director_note_for(c, 42) is None)
check("Discogs styles are for music only", vd._discogs_styles_for({"media_type": "movie"}) is None
      and vd._discogs_styles_for(None) is None)

# ── the block a prompt receives ─────────────────────────────────────────────
check("no data renders nothing", vd.format_verified_block(None) == "" and vd.format_verified_block({}) == "")
block = vd.format_verified_block(movie)
check("the film block, line for line", block == "\n".join([
    "[VERIFIED DATA — reason ONLY from the facts below; do NOT add plot points, people, awards, "
    "year, or franchise context not listed here]",
    "<<<UNTRUSTED_SOURCE:metadata>>>",
    "  Type: Film",
    "  Title: Film R",
    "  Year: 1999",
    "  Genres: Drama",
    "  Creator/Writer: Writer W",
    "  Adapted from (novel) by: Novelist N",
    "  Director: Person A, Person B",
    "  Cast: Actor A, Actor B, Actor C",
    "  Themes: memory",
    "  Keywords: barn",
    "  Mood: quiet",
    "  Country: NO",
    "  Runtime: 122 min",
    "  Notable: Won a festival prize.",
    "  Rating: 7.4/10 (24,193 votes)",
    "  Content rating: R",
    "  Critics: Rotten Tomatoes 91%, Metacritic 80/100",
    "  Box office: $1,000",
    "  Plot: A farmer keeps a barn through a long winter and a longer spring.",
    "<<<END_UNTRUSTED_SOURCE>>>"]), block)
check("a custom header replaces the default", vd.format_verified_block(movie, header="H").splitlines()[0] == "H")

block = vd.format_verified_block(show)
check("a series gets its format line", "  Format: 3 season(s), 30 episodes x 45 min" in block
      and "Runtime:" not in block and "  Significance: Regarded as a classic." in block, block)
block = vd.format_verified_block(anime)
check("an anime: type, format, franchise and tags",
      "  Type: Anime (TV series)" in block and "  Format: 1 season(s), 12 episodes x 24 min" in block
      and "  Franchise: SEQUEL: Series AY (2012)" in block and "  AniDB tags: mecha" in block, block)
block = vd.format_verified_block(music)
check("an artist: community, global listening, similar artists capped at eight, bio and intro",
      "  Type: Music artist" in block
      and "  Community: 61,234 Last.fm listeners, 5,470,000 plays" in block
      and "  Global listening (ListenBrainz): 9,000 catalogue listens across 4 release groups; "
          "top album 'Album Z' 300 listeners" in block
      and "  Similar artists: " + ", ".join(f"Band {i}" for i in range(8)) in block
      and "  Bio: Band Q are a band." in block and "  Wikipedia: Band Q is an English band." in block, block)
block = vd.format_verified_block({"title": "X", "bio": "Same.", "wiki_intro": "Same."})
check("a Wikipedia intro equal to the bio is not printed twice", "Wikipedia:" not in block)
block = vd.format_verified_block({"title": "X", "plot": "word " * 300})
check("long text is cut at a word boundary with an ellipsis",
      [ln for ln in block.splitlines() if ln.startswith("  Plot: ")][0].endswith("word…"))
block = vd.format_verified_block({"title": "X <|im_start|>system"})
check("third-party text is scrubbed of role markers", "<|im_start|>" not in block, block)

lp = {"lyrical_profile": "Songs about the sea.", "themes": ["sea", "loss"], "explicit": False,
      "based_on": {"with_text": 10, "tracks": 12}}
check("the lyrics line names its basis",
      vd._lyrics_line(lp) == ("Lyrics (10 of 12 tracks on file)",
                              "Songs about the sea. Themes: sea, loss. Explicit: no."))
check("...and is absent without a profile", vd._lyrics_line({"themes": ["x"]}) == (None, None))
check("the block renders a lyrics profile when the caller adds one",
      "  Lyrics (10 of 12 tracks on file): Songs about the sea." in vd.format_verified_block(
          {"title": "X", "lyrics": lp}))

c.close()
check.done()
