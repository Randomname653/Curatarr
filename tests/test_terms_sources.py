"""What the outside services' terms changed in what Curatarr reads and keeps.

2026-12-02, the owner's review:

* plots: where OMDb has one, TMDB's stays out of the curator's reading
  (TMDB's terms bar using its content with AI); MyAnimeList's synopsis only
  when no other source has a text (its agreement forbids altering it);
* an anime MyAnimeList alone knew finds AniList through the offline
  database's cross-reference (252 of 258 on the owner's data);
* nothing from TMDB older than six months: profiles on TMDB data go back
  into the enrichment queue after 150 days, credit entries no raw answer
  confirmed for 180 days are removed.

Titles here are made up.

    python tests/test_terms_sources.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta

app_db()

from src.services import media_enricher as me  # noqa: E402

# ── which plot the curator reads ─────────────────────────────────────────────
TMDB_PLOT = "A lighthouse keeper finds a message in a bottle and follows it across the sea, " * 2
OMDB_PLOT = "A keeper of a lighthouse sets out to find who wrote the letter."
merged = me._merge_raw_metadata({"source": "tmdb", "title": "Harbour Lights", "overview": TMDB_PLOT},
                                {"source": "omdb", "plot_full": OMDB_PLOT})
check("OMDb's plot is the one the curator reads, though TMDB's is longer",
      merged.get("overview_extended") == OMDB_PLOT)
check("...and TMDB's text is not handed over as another plot",
      TMDB_PLOT not in (merged.get("alt_plot_sources") or {}).values())
alone = me._merge_raw_metadata({"source": "tmdb", "title": "Harbour Lights", "overview": TMDB_PLOT})
check("without OMDb, TMDB's plot stays (nothing else to read)",
      (alone.get("overview_extended") or alone.get("overview")) == TMDB_PLOT)

AL = "Two sisters run a tea house on a floating island."
MAL_TEXT = "On a floating island, two sisters keep a tea house going."
anime = me._merge_raw_metadata({"source": "anilist", "title": "Quiet Field", "overview": AL},
                               {"source": "mal", "synopsis": MAL_TEXT})
check("an anime with AniList's text: MyAnimeList's synopsis is left out",
      MAL_TEXT not in [anime.get("overview_extended"), anime.get("overview")]
      and MAL_TEXT not in (anime.get("alt_plot_sources") or {}).values())
only_mal = me._merge_raw_metadata({"source": "mal", "title": "Quiet Field", "synopsis": MAL_TEXT,
                                   "overview": MAL_TEXT})
check("...and kept when it is the only text there is",
      MAL_TEXT in [only_mal.get("overview_extended"), only_mal.get("overview")])

# ── AniList found through the MyAnimeList id ────────────────────────────────
import src.services.anime_offline as ao  # noqa: E402
real = (ao.lookup, ao.anilist_for_title)
asked: list = []
ao.lookup = lambda **kw: (asked.append(("mal", kw.get("mal_id"))) or {"anilist_id": 9001}) if kw.get("mal_id") else None
ao.anilist_for_title = lambda t, y: asked.append(("title", t)) or None
try:
    got = asyncio.run(me._offline_anilist_id("Quiet Field", 2019, mal_id=4242))
    by_title = asyncio.run(me._offline_anilist_id("Quiet Field", 2019))
finally:
    ao.lookup, ao.anilist_for_title = real
check("an anime MyAnimeList alone knew finds its AniList id by the MAL id",
      got == 9001 and asked[0] == ("mal", 4242))
check("...without a MAL id the names are asked as before", by_title is None and asked[-1] == ("title", "Quiet Field"))

# ── nothing from TMDB older than six months ─────────────────────────────────
from src.database.connection import get_db_session  # noqa: E402
from src.database.models import EnrichmentStatus, MediaCredit, MediaWork  # noqa: E402
from src.services import tmdb_freshness as tf  # noqa: E402


class _Cache:
    def __init__(self, rows):
        self.rows = rows

    def get_cache(self, key):
        return {"response": self.rows[key]} if key in self.rows else None

    def delete_cache(self, key):
        return self.rows.pop(key, None) is not None

    def close(self):
        pass


old = datetime.utcnow() - timedelta(days=160)
with get_db_session() as db:
    for prk, cat, when in (("101", "movie", old), ("102", "anime", old), ("103", "movie", datetime.utcnow())):
        db.add(EnrichmentStatus(plex_rating_key=prk, title=f"T{prk}", media_category=cat,
                                enriched=True, enriched_at=when))
    db.commit()
cache = _Cache({"enriched:movie:101": {"source": "omdb+tmdb+llm"},
                "enriched:anime:102": {"source": "anilist+llm"},
                "enriched:movie:103": {"source": "tmdb+llm"}})
due = tf.due()
check("profiles older than 150 days are due, a fresh one is not",
      ("101", "movie") in due and ("102", "anime") in due and ("103", "movie") not in due)
n = tf.requeue(due, cache=cache)
with get_db_session() as db:
    state = {r.plex_rating_key: r.enriched for r in db.query(EnrichmentStatus)}
check("a profile built on TMDB goes back into the queue: its copy dropped, its row not enriched",
      n == 1 and "enriched:movie:101" not in cache.rows and state["101"] is False)
check("...one built on AniList alone is left as it is",
      "enriched:anime:102" in cache.rows and state["102"] is True and state["103"] is True)

with get_db_session() as db:
    stale = MediaWork(category="movie", id_source="tmdb", work_id=1, title="Old", indexed_at=datetime.utcnow() - timedelta(days=200))
    fresh = MediaWork(category="movie", id_source="tmdb", work_id=2, title="New", indexed_at=datetime.utcnow())
    al = MediaWork(category="anime", id_source="anilist", work_id=3, title="Al", indexed_at=datetime.utcnow() - timedelta(days=400))
    db.add_all([stale, fresh, al])
    db.flush()
    db.add(MediaCredit(work_ref=stale.id, role="director", name="X", name_key="x", ord=0))
    db.commit()
removed = tf.prune_credits()
with get_db_session() as db:
    left = {w.title for w in db.query(MediaWork)}
    credits = db.query(MediaCredit).count()
check("credit entries filed under TMDB and unconfirmed for 180 days are removed, with their people",
      removed == 1 and left == {"New", "Al"} and credits == 0)

# the credits walker stamps a title it sees again, so a live one never ages out
from src.services import credits_index as ci  # noqa: E402
with get_db_session() as db:
    w = db.query(MediaWork).filter_by(title="New").one()
    w.indexed_at, fp = datetime.utcnow() - timedelta(days=100), w.fingerprint
    db.commit()
ci.persist([{"category": "movie", "id_source": "tmdb", "work_id": 2, "fingerprint": fp, "title": "New",
             "year": None, "people": [], "companies": []}])
with get_db_session() as db:
    seen = db.query(MediaWork).filter_by(title="New").one().indexed_at
check("a title seen again in a live raw answer gets a fresh stamp", seen > datetime.utcnow() - timedelta(minutes=5))

check.done()
