"""The credits index: who made what, queryable and durable.

Directors, writers, cast, voice actors, studios and companies lived only as
JSON inside the raw API cache (90-day TTL), and TMDB's production
companies, networks, collection and person ids were fetched and dropped.
The TMDB fetch now keeps them, and a daily walker files every live raw
document into durable tables.

    python tests/test_credits_index.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import tempfile
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.orm import sessionmaker  # noqa: E402

import src.services.credits_index as ci  # noqa: E402
import src.services.tmdb_client as tc  # noqa: E402
from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.database.models import Base, MediaCompany, MediaCredit, MediaWork  # noqa: E402


# ── the TMDB fetch keeps what it used to drop ───────────────────────────────
PAYLOADS = {
    "/movie/900001": {"title": "Film D", "release_date": "1990-06-01", "genres": [],
                   "production_companies": [{"id": 7001, "name": "Studio AA"},
                                            {"id": 7002, "name": "Studio A"}],
                   "belongs_to_collection": None},
    "/movie/900001/credits": {
        "cast": [{"id": 5001, "name": "Person AO", "character": "Person BE"},
                 {"id": 5002, "name": "Person AT", "character": "Person JS"}],
        "crew": [{"id": 5003, "name": "Person A", "job": "Director"},
                 {"id": 5003, "name": "Person A", "job": "Screenplay"},
                 {"id": 2, "name": "Person AJ", "job": "Original Music Composer"},
                 {"id": 3, "name": "Gaffer Guy", "job": "Gaffer"}]},
    "/movie/900001/keywords": {"keywords": []},
    "/movie/900001/external_ids": {"imdb_id": "tt0000002"},
}


async def fake_tmdb_get(client, path, params=None):
    # As TMDB answers append_to_response: each sub-request under its own key.
    out = dict(PAYLOADS.get(path, {}))
    for sub in filter(None, ((params or {}).get("append_to_response") or "").split(",")):
        out[sub] = PAYLOADS.get(f"{path}/{sub}", {})
    return out


tc._tmdb_get = fake_tmdb_get
raw = asyncio.run(tc.fetch_tmdb_full(900001, "movie"))
roles = {(c["role"], c["name"]) for c in raw["credits"]}
check("the fetch keeps directors, writers, the composer and the billed cast, with ids",
      {("director", "Person A"), ("writer", "Person A"), ("composer", "Person AJ"),
       ("cast", "Person AO"), ("cast", "Person AT")} <= roles
      and ("cast", "Person AO") in roles and all(c["id"] for c in raw["credits"]))
check("...a crew job nobody asks about stays out", not any(c["name"] == "Gaffer Guy" for c in raw["credits"]))
check("...the cast with billing order and character",
      [(c["name"], c["ord"], c["character"]) for c in raw["credits"] if c["role"] == "cast"]
      == [("Person AO", 0, "Person BE"), ("Person AT", 1, "Person JS")])
check("...production companies with ids", raw["companies"] == [
    {"kind": "production", "id": 7001, "name": "Studio AA"},
    {"kind": "production", "id": 7002, "name": "Studio A"}])
check("...and the flat fields stay as they were", raw["director"] == "Person A"
      and raw["cast"] == ["Person AO", "Person AT"])
PAYLOADS["/tv/900099"] = {"name": "Show", "created_by": [{"id": 9, "name": "Creator One"}],
                        "networks": [{"id": 49, "name": "HBO"}],
                        "belongs_to_collection": {"id": 7, "name": "Saga"}}
tv = asyncio.run(tc.fetch_tmdb_full(900099, "tv"))
check("a show keeps its creators, its networks and a collection",
      {"role": "creator", "id": 9, "name": "Creator One"} in tv["credits"]
      and {"kind": "network", "id": 49, "name": "HBO"} in tv["companies"]
      and tv["collection"] == {"id": 7, "name": "Saga"})

# ── what one raw document says ──────────────────────────────────────────────
check("names join across spellings", ci.name_key("Hayáo  Miyazaki") == ci.name_key("hayao miyazaki"))
legacy = ci.extract("movie", {"tmdb_id": 900002, "title": "Film A", "year": 2001,
                              "director": "Person AX",
                              "writer": "Person BG (screenplay), Person AX (screenplay), N/A",
                              "cast": ["Person AH", "Person AZ"], "source_author": "Person AW"})
check("an older row's names become credits, OMDb's parentheses and N/A dropped",
      [(p["role"], p["name"]) for p in legacy["people"]] == [
          ("director", "Person AX"), ("writer", "Person BG"), ("writer", "Person AX"),
          ("author", "Person AW"), ("cast", "Person AH"), ("cast", "Person AZ")]
      and not legacy["structured"])
anime = ci.extract("anime", {"anilist_id": 800001, "tmdb_id": 800002, "cast": ["Person AQ"],
                             "studios": ["Studio B"]})
check("anime is filed under AniList first; its cast is the voice cast; studios are companies",
      anime["ids"][0] == ("anilist", "800001") and anime["people"][0]["role"] == "voice"
      and anime["companies"] == [{"kind": "studio", "company_id": None, "name": "Studio B"}])
check("a row without an id, or without people and companies, says nothing",
      ci.extract("movie", {"title": "x", "cast": ["A"]}) is None
      and ci.extract("movie", {"tmdb_id": 5, "overview": "..."}) is None
      and ci.extract("music", {"tmdb_id": 5, "cast": ["A"]}) is None)

# ── the walk over a real cache file ─────────────────────────────────────────
tmp = Path(tempfile.mkdtemp()) / "enrichment.db"
cache = MetadataCache(tmp)
cache.set_cache("raw:movie:900001", dict(raw, tmdb_id=900001), days=90)
cache.set_cache("raw:movie:Film D", {"tmdb_id": 900001, "title": "Film D", "cast": ["Person AO"],
                                   "director": "Person A"}, days=90)
cache.set_cache("raw:anime:800001", {"anilist_id": 800001, "title": "Anime A", "studios": ["Studio B"]}, days=90)
cache.set_cache("raw:anime:sonarr:12", {"tmdb_id": 800002, "anilist_id": 800001, "title": "Anime A",
                                        "cast": ["Person AQ", "Person AE"]}, days=90)
cache.set_cache("raw:show:old", {"tmdb_id": 77, "title": "Expired", "cast": ["X"]}, days=-1)
cache.set_cache("raw:music:artist", {"tmdb_id": 1, "cast": ["Y"]}, days=90)
works = {(w["category"], w["id_source"], w["work_id"]): w for w in ci.scan_cache(cache)}
check("one entry per title: the id row and the title row of Film D merge",
      ("movie", "tmdb", "900001") in works and len([k for k in works if k[0] == "movie"]) == 1)
check("...the structured row's credits win over bare names",
      works[("movie", "tmdb", "900001")]["structured"] and any(
          p["person_id"] == 5001 for p in works[("movie", "tmdb", "900001")]["people"]))
anime_a = works.get(("anime", "anilist", "800001"))
check("an anime's AniList studio row and TMDB voice-cast row join through the shared id",
      anime_a is not None and [c["name"] for c in anime_a["companies"]] == ["Studio B"]
      and [p["name"] for p in anime_a["people"]] == ["Person AQ", "Person AE"]
      and ("tmdb", "800002") in anime_a["aliases"])
check("expired rows and music stay out",
      not any(k[0] == "show" for k in works) and not any(k[0] == "music" for k in works))

# ── persisted, durable, written only when it moved ──────────────────────────
from _checks import memory_engine  # noqa: E402
engine = memory_engine()
Base.metadata.create_all(engine)
Session = sessionmaker(bind=engine, autoflush=False)


@contextmanager
def fake_session():
    db = Session()
    try:
        yield db
        db.commit()          # the contract of get_db_session: commit on a clean exit
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


ci.get_db_session = fake_session
# an earlier walk filed Anime A under its TMDB id, before the bridging row existed
ci.persist([ci.merge([ci.extract("anime", {"tmdb_id": 800002, "title": "Anime A",
                                            "cast": ["Person AQ"]})])])
first = ci.persist(list(works.values()))
with fake_session() as db:
    film_a = ci.credits_of(db, "movie", "tmdb", 900001)
    anime_a_rows = [(w.id_source, w.work_id) for w in db.query(MediaWork).filter_by(category="anime")]
check("the index answers who made it, by role and in billing order",
      film_a["people"]["director"] == ["Person A"]
      and film_a["people"]["cast"][:2] == ["Person AO", "Person AT"]
      and film_a["companies"]["production"] == ["Studio AA", "Studio A"])
check("a title filed earlier under its other id is folded into one entry",
      first["folded"] == 1 and anime_a_rows == [("anilist", "800001")])
again = ci.persist(list(works.values()))
check("an unchanged walk writes nothing", again == {"new": 0, "updated": 0, "unchanged": 2, "folded": 0})
w = dict(works[("movie", "tmdb", "900001")])
w["people"] = w["people"][:1]
w["fingerprint"] = "changed"
ci.persist([w])
with fake_session() as db:
    n = db.query(MediaCredit).join(MediaWork, MediaCredit.work_ref == MediaWork.id).filter(
        MediaWork.work_id == "900001").count()
    comp = db.query(MediaCompany).count()
check("a changed title replaces its credits instead of piling them up", n == 1 and comp == 3)


def _registry_job():
    from src.services.data_custodian import _registry
    return next((t for t in _registry() if t.job_id == "credits_index"), None)


job = _registry_job()
check("the custodian walks it daily, no model needed",
      job is not None and not job.needs_llm and job.takes_task and job.cadence_h == 24.0)

check.done()
