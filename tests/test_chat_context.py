"""Chat hidden context (services/chat_context): what a recognised title turns
into before the curator sees it.

  * the domain guess for RAG filtering and the enrichment cascade order
    (discuss category first, keyword hits ranked, music last or dropped on
    a year hint, promoted on a music keyword)
  * the fuzzy-match guard: strict for music, half the tokens elsewhere
  * the cascade: skip_llm_summary, a timeout or crash moves on, a fuzzy
    mismatch is rejected, the first plausible hit wins
  * the cache-only verified block: sibling video categories are tried,
    music is not, a crash gives ""
  * the per-domain block (movie/tv, anime, music), its year note and its
    "(not in our database)" fallbacks, and the no-metadata anchor
  * the Shoko tag and band-member top-ups, and the RAG wrapper

Every title here is invented.

    python tests/test_chat_context.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
from types import SimpleNamespace

import src.services.chat_context as cx
from src.services import media_enricher, music_metadata, semantic_search, shoko_meta


def run(coro):
    return asyncio.run(coro)


# ── domain guess ─────────────────────────────────────────────────────────────
check.table("infer domain", [
    ("discuss category wins", "a song by them", SimpleNamespace(category="show"), "show"),
    ("single domain", "is this anime any good", None, "anime"),
    ("no signal", "what should I pick tonight", None, None),
    ("two domains, strong winner", "a movie with an actor and a song", None, "movie"),
    ("two domains, one hit each", "a movie with a song", None, None),
    ("empty discuss category is ignored", "an album please", SimpleNamespace(category=""), "music"),
], lambda m, ctx: cx._infer_domain(m, ctx))

check.table("cascade order", [
    ("discuss category only", "film", SimpleNamespace(category="anime"), None, ["anime"]),
    ("no signal: music last", "Marker Title QZ", None, None, ["movie", "show", "anime", "music"]),
    ("year hint drops music", "Marker Title QZ", None, 2019, ["movie", "show", "anime"]),
    ("music keyword promotes music", "the album Marker QZ", None, 2019, ["music", "movie", "show", "anime"]),
    ("hits ranked by count", "the anime series, season two episode", None, None,
     ["show", "anime", "movie", "music"]),
], lambda m, ctx, y: cx._domain_cascade(m, ctx, year_hint=y))

# ── fuzzy-match guard ────────────────────────────────────────────────────────
check.table("profile matches query", [
    ("music needs every token", "Placeholder Anime KT", "KT Collective", "music", False),
    ("music exact", "The Marker Band", "Marker Band", "music", True),
    ("others need half", "Iron Series WV", "Iron Series", "show", True),
    ("others: one of three is too few", "Iron Series WV", "Copper WV", "movie", False),
    ("nothing to compare trusts the API", "The", "Anything", "music", True),
    ("empty profile trusts the API", "Film QZ", "", "movie", True),
], lambda q, p, d: cx._profile_matches_query(q, p, d))

# ── cascade ──────────────────────────────────────────────────────────────────
calls = []


async def fake_enrich(title, media_type, year=None, skip_llm_summary=False):
    calls.append((media_type, year, skip_llm_summary))
    if media_type == "movie":
        raise asyncio.TimeoutError()
    if media_type == "show":
        raise ValueError("boom")
    if media_type == "anime":
        return {"title": "Something Else Entirely"}
    return {"name": "Marker Band QZ", "artist": "Marker Band QZ"}

_real_enrich = cx.enrich_media_item
cx.enrich_media_item = fake_enrich
try:
    data, dom = run(cx._enrich_with_cascade("Marker Band QZ", 2001, ["movie", "show", "anime", "music"]))
    check("cascade: first plausible hit wins", dom == "music" and data["name"] == "Marker Band QZ")
    check("cascade: every domain asked in order without the LLM summary",
          calls == [(d, 2001, True) for d in ("movie", "show", "anime", "music")])
    calls.clear()
    check("cascade: exhausted gives (None, None)",
          run(cx._enrich_with_cascade("Marker Band QZ", None, ["movie", "anime"])) == (None, None))
    check("cascade: empty list asks nothing", run(cx._enrich_with_cascade("X", None, [])) == (None, None)
          and calls == [("movie", None, True), ("anime", None, True)])
finally:
    cx.enrich_media_item = _real_enrich

# ── cache-only verified block ────────────────────────────────────────────────
tried = []


def fake_build(title, dom, tmdb_id=None, tvdb_id=None, anilist_id=None):
    tried.append((dom, tmdb_id, tvdb_id, anilist_id))
    return {"title": title, "media_type": dom} if dom == "show" else None

_rb, _rf = media_enricher.build_verified_data, media_enricher.format_verified_block
media_enricher.build_verified_data = fake_build
media_enricher.format_verified_block = lambda vd: f"BLOCK {vd['title']} {vd['media_type']}"
try:
    out = cx._verified_block_for("Iron Series WV", "anime", {"tmdb_id": 5, "anilist_id": 9})
    check("verified block: framed by newlines", out == "\nBLOCK Iron Series WV show\n")
    check("verified block: anime tries anime then show, ids passed",
          tried == [("anime", 5, None, 9), ("show", 5, None, 9)])
    tried.clear()
    cx._verified_block_for("Iron Series WV", None)
    check("verified block: no domain starts at movie", [t[0] for t in tried] == ["movie", "anime", "show"])
    tried.clear()
    check("verified block: music tries only music",
          cx._verified_block_for("Marker Band QZ", "music") == "" and [t[0] for t in tried] == ["music"])
    media_enricher.format_verified_block = lambda vd: ""
    check("verified block: an empty format gives up on that domain only",
          cx._verified_block_for("Iron Series WV", "movie") == "")

    def boom(*a, **k):
        raise RuntimeError("cache gone")
    media_enricher.build_verified_data = boom
    check("verified block: a crash gives ''", cx._verified_block_for("Iron Series WV", "show") == "")
finally:
    media_enricher.build_verified_data, media_enricher.format_verified_block = _rb, _rf

# ── per-domain block ─────────────────────────────────────────────────────────
check.table("field formatting", [
    ("None", None, "(not in our database)"),
    ("empty string", "", "(not in our database)"),
    ("empty list", [], "(not in our database)"),
    ("list joined, blanks dropped", ["a", "", "b"], "a, b"),
    ("newlines folded", "one\n two", "one two"),
    ("zero is a value", 0, "0"),
], lambda v: cx._fmt_field(v))

movie = cx._build_hidden_context("Marker Film QZ", {
    "year": 2014, "rating": 7.1, "genres": ["Drama"], "director": "Name A",
    "cast": ["C1", "C2", "C3", "C4", "C5", "C6"], "overview": "A plot."}, domain="movie", year_hint=2013)
check("movie: header and item line", "[VERIFIED METADATA - USE THIS, IT IS REAL DATA" in movie
      and "Item: 'Marker Film QZ' (2014)\n⚠ YEAR NOTE: User asked about year 2013" in movie)
check("movie: top five cast only", "- Cast (top 5): C1, C2, C3, C4, C5\n" in movie)
check("movie: rating and missing fields", "- Rating: 7.1/10" in movie
      and "- Runtime: (not in our database)" in movie)
check("movie: no series lines without seasons", "- Seasons:" not in movie)
check("movie: synopsis fenced", "- Synopsis: " in movie and "A plot." in movie)
check("movie: same year gives no note",
      "YEAR NOTE" not in cx._build_hidden_context("X", {"year": 2014}, year_hint=2014))
show = cx._build_hidden_context("Iron Series WV", {"seasons": 3, "creator": "Name B"}, domain="show")
check("show: seasons bring episodes", "- Seasons: 3\n- Episodes: (not in our database)" in show
      and "- Director/Creator: Name B" in show)
check("tv: series lines even without seasons",
      "- Seasons: (not in our database)" in cx._build_hidden_context("X", {}, domain="tv"))
check("no rating and no synopsis", "- Rating: (no rating)" in show and "- Synopsis: (no synopsis)" in show)

anime = cx._build_hidden_context("Placeholder Anime KT", {
    "year": 2020, "studios": ["Studio Q"], "episodes": 12, "source": "Manga", "rating": 0}, domain="anime")
check("anime: item line and fields", "Item: 'Placeholder Anime KT' (2020, anime)" in anime
      and "- Studio: Studio Q" in anime and "- Episodes: 12" in anime and "- Source material: Manga" in anime)
check("anime: zero rating reads as none", "- Rating: (no rating)" in anime)

music = cx._build_hidden_context("Marker Band QZ", {
    "name": "Marker Band QZ", "similar_artists": list("abcdefg"), "top_albums": ["A1", "A2", "A3", "A4"],
    "tags": ["t"] * 10, "album": "Record R", "listeners": 120, "bio": "Formed somewhere."}, domain="music")
check("music: item line", "Item: 'Marker Band QZ' (music)" in music and "- Artist: Marker Band QZ" in music)
check("music: five similar, three albums", "- Similar artists: a, b, c, d, e\n" in music
      and "- Top albums: A1, A2, A3\n" in music)
check("music: track lines", "- Last.fm tags: " + ", ".join(["t"] * 8) in music
      and "- Album: Record R" in music and "- Last.fm listeners: 120" in music
      and "playcount" not in music)
check("music: artist-only payload has no track lines",
      "Last.fm" not in cx._build_hidden_context("A", {"name": "A"}, domain="music"))

anchor = cx._build_no_metadata_anchor("Unknown Title ZZ")
check("no-metadata anchor", anchor.startswith("\n[HIDDEN METADATA CONTEXT]\nItem: 'Unknown Title ZZ'\n")
      and "CRITICAL: You MUST NOT invent" in anchor)

# ── top-ups ──────────────────────────────────────────────────────────────────
_rt = shoko_meta.series_tags_for
seen = []
shoko_meta.series_tags_for = lambda anidb_id, title: seen.append((anidb_id, title)) or ["tag a"]
try:
    out = run(cx._with_shoko_tags({"anidb_id": 77}, "Placeholder Anime KT"))
    check("shoko tags added by id and title", out == {"anidb_id": 77, "shoko_tags": ["tag a"]}
          and seen == [(77, "Placeholder Anime KT")])
    check("shoko tags already present: untouched",
          run(cx._with_shoko_tags({"shoko_tags": []}, "X")) == {"shoko_tags": []} and len(seen) == 1)
    check("shoko: empty data passes through", run(cx._with_shoko_tags({}, "X")) == {})
    shoko_meta.series_tags_for = lambda anidb_id, title: []
    check("shoko: no tags, nothing added", run(cx._with_shoko_tags({"a": 1}, "X")) == {"a": 1})

    def broken(anidb_id, title):
        raise RuntimeError("shoko down")
    shoko_meta.series_tags_for = broken
    check("shoko: a crash keeps the data", run(cx._with_shoko_tags({"a": 1}, "X")) == {"a": 1})
finally:
    shoko_meta.series_tags_for = _rt

_rm = music_metadata.fetch_band_members
try:
    async def no_members(name):
        return None
    music_metadata.fetch_band_members = no_members
    check("members: None leaves the data", run(cx._with_members({"artist": "A"}, "A")) == {"artist": "A"})
    check("members: no artist, no lookup", run(cx._with_members({"artist": "A"}, "")) == {"artist": "A"})
finally:
    music_metadata.fetch_band_members = _rm

# ── RAG wrapper ──────────────────────────────────────────────────────────────
_rh, _rr = semantic_search.semantic_hits, semantic_search.format_rag_context
got = {}


async def fake_hits(query, n_results=5, domain=None, user_id=None):
    got.update(query=query, n=n_results, domain=domain, user_id=user_id)
    return ["h"]

semantic_search.semantic_hits = fake_hits
semantic_search.format_rag_context = lambda hits: f"RAG {hits}"
try:
    check("rag: shared retrieval, chat format",
          run(cx._get_rag_context("q", domain="anime", user_id=3)) == "RAG ['h']"
          and got == {"query": "q", "n": 5, "domain": "anime", "user_id": 3})
finally:
    semantic_search.semantic_hits, semantic_search.format_rag_context = _rh, _rr

check.done()
