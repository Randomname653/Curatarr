"""The on-demand enrich (enrich_media_item) stores a profile the way the
batch path does: vector first, then the cache, ``vector_pending`` when the
vector did not land, and a fast-tier raw entry for music so the top-ups
have something to start from.

    python tests/test_enrich_one_store.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import src.services.media_enricher as me
import src.services.music_metadata as mm
from src.cache.metadata_cache import MetadataCache

stored: list = []
vector_lands = {"ok": False}


async def _store_vector(profile, *, media_type, fallback_title=""):
    stored.append((media_type, dict(profile)))
    return vector_lands["ok"]


async def _summary(raw):
    return {"title": raw.get("title"), "genres": ["drama"], "themes": "Drama",
            "media_type": raw.get("media_type"), "embedding_text": "text",
            "source": f"{raw.get('source', 'api')}+llm"}


async def _artist(name, skip_mb=False, mbid=None):
    return {"name": name, "genres": ["rock"], "bio": "A band."}


async def _tmdb(tmdb_id, kind, *a, **k):
    return {"title": "Film A", "year": 2001, "media_type": "movie", "tmdb_id": tmdb_id,
            "genres": ["Drama"], "overview": "A plot.", "source": "tmdb"}


real_store = me.store_profile_vector
me.store_profile_vector = _store_vector
me.summarize_with_small_llm = _summary
mm.enrich_artist = _artist
me.fetch_tmdb_full = _tmdb


def cached(key):
    c = MetadataCache()
    try:
        hit = c.get_cache(key)
    finally:
        c.close()
    return (hit or {}).get("response")


# ── music ─────────────────────────────────────────────────────────────────
profile = asyncio.run(me.enrich_media_item("Artist A", "music", plex_rating_key="m1"))
check("music: the vector goes through the shared store",
      stored and stored[-1][0] == "music" and stored[-1][1]["plex_rating_key"] == "m1")
check("...a vector that did not land is marked for the next run",
      profile and profile.get("vector_pending") is True)
check("...and the cached profile carries the mark",
      (cached("enriched:music:Artist A") or {}).get("vector_pending") is True)
raw = cached("raw:music:Artist A")
check("...the fetch lands in the raw cache as a fast tier",
      raw and raw.get("cache_tier") == "fast" and raw.get("name") == "Artist A", raw)

# ── video ─────────────────────────────────────────────────────────────────
stored.clear()
vector_lands["ok"] = True
profile = asyncio.run(me.enrich_media_item("Film A", "movie", tmdb_id=900001,
                                           plex_rating_key="v1"))
check("video: the vector goes through the shared store",
      stored and stored[-1][1]["plex_rating_key"] == "v1" and stored[-1][1]["tmdb_id"] == 900001)
check("...a vector that landed is not marked", profile and "vector_pending" not in profile)
check("...and the profile is cached", bool(cached("enriched:movie:900001")))

# ── the shared store itself ───────────────────────────────────────────────
meta: dict = {}


class _Chroma:
    def upsert_documents(self, **kw):
        meta.update(kw["metadatas"][0], id=kw["ids"][0])


class _Gen:
    closed = False

    async def generate_embedding(self, text):
        return [0.1, 0.2]

    async def close(self):
        _Gen.closed = True


async def _run(fn, **kw):
    return fn(**kw)


async def _facets(doc_id, title, domain, genres, themes):
    meta["facet_domain"] = domain


import src.embeddings.embedding_generator as eg  # noqa: E402
import src.services.facet_index as fi  # noqa: E402
import src.vector_store.chromadb_wrapper as cw  # noqa: E402

eg.EmbeddingGenerator, cw.get_chroma_db, cw.run_chroma = _Gen, _Chroma, _run
fi.write_facets = _facets
ok = asyncio.run(real_store(
    {"title": "Series A", "genres": ["Drama"], "themes": "Drama", "embedding_text": "t",
     "tmdb_id": 900002}, media_type="tv"))
check("a themes string is no list of letters", ok and meta.get("themes") == "", meta)
check("the facets get the domain, not TMDB's 'tv'", meta.get("facet_domain") == "show", meta)
check("the doc id is the shared one (tmdb id without a plex key)", meta.get("id") == "900002", meta)
check("the generator is closed", _Gen.closed)

check.done()
