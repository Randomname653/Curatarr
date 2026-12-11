"""Both enrichment entry points resolve an item to the same ids.

The nightly walk (``fetch_and_prepare_raw``) and the on-demand path
(``enrich_media_item``: judge, chat, re-eval) must agree on which work an
item is, or they write their caches under that disagreement and whichever
ran last wins. Three steps decide it, in this order:

  1. the owner's pin ("Fix match") outranks every other id;
  2. MediaIdentity fills the ids the arr did not hand over;
  3. for a series, TMDB's own tvdb index overrules the arr's tmdbId, but
     never a pinned tmdb id, and never for a movie (Radarr is TMDB-native).

Every scenario runs through both entry points with the lookups stubbed: the
bulk path's resolved ids are read off the context its source runner gets,
the on-demand path's off the id its first fetch is made with.

    python tests/test_enrichment_identity.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import logging

from src.services import media_enricher as me

_IDS = ("tmdb_id", "tvdb_id", "imdb_id", "anilist_id", "mal_id", "mbid")


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _run(path, *, pin=None, identity=None, identity_raises=False,
         authority=lambda tvdb, tmdb: tmdb, **item):
    """One enrichment call with every lookup stubbed. Returns what the
    resolution produced: the ids, which lookups ran and what was logged."""
    seen = {"identity_calls": 0, "authority_calls": [], "fetch": None,
            "ctx": None, "warnings": []}

    def _pin(key):
        return dict(pin or {})

    def _identity(key):
        seen["identity_calls"] += 1
        if identity_raises:
            raise RuntimeError("identity table unreadable")
        return identity

    async def _authority(tvdb_id, tmdb_id=None, **_k):
        seen["authority_calls"].append((tvdb_id, tmdb_id))
        return authority(tvdb_id, tmdb_id)

    async def _runner(ctx, expected):
        seen["ctx"] = dict(ctx)
        return None, None, {}

    async def _tmdb_full(tmdb_id, kind):
        seen["fetch"] = ("tmdb", tmdb_id, kind)
        return None

    async def _anilist_full(anilist_id):
        seen["fetch"] = ("anilist", anilist_id)
        return None

    async def _search(title, endpoint, year=None):
        seen["fetch"] = ("tmdb_search", title, endpoint)
        return None

    async def _artist(title, mbid=None):
        seen["fetch"] = ("artist", mbid)
        return None

    saved = {n: getattr(me, n) for n in (
        "_match_override_ids", "_identity_ids", "authoritative_tv_tmdb_id",
        "_streaming_fetch_runner", "fetch_tmdb_full", "fetch_anilist_full",
        "_tmdb_search_and_fetch")}
    import src.services.music_metadata as mm
    saved_artist = mm.enrich_artist
    me._match_override_ids = _pin
    me._identity_ids = _identity
    me.authoritative_tv_tmdb_id = _authority
    me._streaming_fetch_runner = _runner
    me.fetch_tmdb_full = _tmdb_full
    me.fetch_anilist_full = _anilist_full
    me._tmdb_search_and_fetch = _search
    mm.enrich_artist = _artist
    cap = _Capture()
    me.logger.addHandler(cap)
    try:
        fn = me.fetch_and_prepare_raw if path == "bulk" else me.enrich_media_item
        result = asyncio.run(fn(**item))
    finally:
        me.logger.removeHandler(cap)
        for n, v in saved.items():
            setattr(me, n, v)
        mm.enrich_artist = saved_artist
    seen["result"] = result
    seen["warnings"] = [r.getMessage() for r in cap.records
                        if r.levelno == logging.WARNING]
    return seen


def both(**kw):
    return _run("bulk", **kw), _run("single", **kw)


# ── 1. the owner's pin ────────────────────────────────────────────────────

bulk, single = both(title="Show A", media_type="show", plex_rating_key="sonarr:5",
                    tmdb_id=100, tvdb_id=50, imdb_id="tt0000001",
                    pin={"tmdb_id": 200, "imdb_id": "tt0000002"})
check("pin: the pinned ids replace the arr's on the bulk path",
      bulk["ctx"]["tmdb_id"] == 200 and bulk["ctx"]["imdb_id"] == "tt0000002")
check("pin: ids the owner did not pin keep the arr's value",
      bulk["ctx"]["tvdb_id"] == 50)
check("pin: the on-demand path fetches the pinned entity",
      single["fetch"] == ("tmdb", 200, "tv"))
check("pin: a pinned tmdb id is never overruled by the tvdb authority (both paths)",
      bulk["authority_calls"] == [] and single["authority_calls"] == [])

bulk, single = both(title="Show A", media_type="show", plex_rating_key="sonarr:5",
                    tmdb_id=100, tvdb_id=50, pin={"tvdb_id": 60},
                    authority=lambda tvdb, tmdb: 900 + tvdb)
check("pin: a pinned tvdb id still goes through the authority, with the pinned id",
      bulk["authority_calls"] == [(60, 100)] and single["authority_calls"] == [(60, 100)])
check("pin: the authority's answer is the id both paths use",
      bulk["ctx"]["tmdb_id"] == 960 and single["fetch"] == ("tmdb", 960, "tv"))

bulk, single = both(title="Artist A", media_type="music", plex_rating_key="lidarr:9",
                    mbid="mbid-arr", pin={"mbid": "mbid-pinned"})
check("pin: a pinned MusicBrainz id wins on both paths",
      bulk["ctx"]["mbid"] == "mbid-pinned" and single["fetch"] == ("artist", "mbid-pinned"))

bulk = _run("bulk", title="Film A", media_type="movie", plex_rating_key="radarr:3",
            tmdb_id=10, pin={"_rejected": {"tmdb_id": [11]}})
check("pin: a negative pin rides into the bulk path's source context",
      bulk["ctx"]["rejected"] == {"tmdb_id": [11]} and bulk["ctx"]["tmdb_id"] == 10)

# ── 2. MediaIdentity ──────────────────────────────────────────────────────

_MI = {"tmdb_id": 300, "anilist_id": None, "anidb_id": None, "tvdb_id": 70,
       "imdb_id": "tt0000003", "mal_id": 7}
bulk, single = both(title="Film B", media_type="movie", plex_rating_key="42",
                    identity=_MI)
check("identity: fills every id the arr did not hand over (bulk)",
      {k: bulk["ctx"][k] for k in _IDS}
      == {"tmdb_id": 300, "tvdb_id": 70, "imdb_id": "tt0000003",
          "anilist_id": None, "mal_id": 7, "mbid": None})
check("identity: the on-demand path fetches the identity's tmdb id",
      single["fetch"] == ("tmdb", 300, "movie"))
check("identity: a movie never consults the tvdb authority (both paths)",
      bulk["authority_calls"] == [] and single["authority_calls"] == [])

bulk, single = both(title="Film B", media_type="movie", plex_rating_key="42",
                    tmdb_id=1, identity=_MI)
check("identity: an id the arr handed over is not replaced",
      bulk["ctx"]["tmdb_id"] == 1 and bulk["ctx"]["tvdb_id"] == 70
      and single["fetch"] == ("tmdb", 1, "movie"))

bulk, single = both(title="Film B", media_type="movie", plex_rating_key="42",
                    tmdb_id=1, anilist_id=2, identity=_MI)
check("identity: not read when the item already has a tmdb and an AniList id",
      bulk["identity_calls"] == 0 and single["identity_calls"] == 0)

bulk, single = both(title="Film B", media_type="movie", tmdb_id=1, identity=_MI)
check("identity: not read without a library key",
      bulk["identity_calls"] == 0 and single["identity_calls"] == 0)

bulk, single = both(title="Film B", media_type="movie", plex_rating_key="42",
                    tmdb_id=1, identity_raises=True)
_warn = "[enricher] MediaIdentity merge failed for 42"
check("identity: an unreadable table is a WARNING on both paths, and resolution goes on",
      any(w.startswith(_warn) for w in bulk["warnings"])
      and any(w.startswith(_warn) for w in single["warnings"])
      and bulk["ctx"]["tmdb_id"] == 1 and single["fetch"] == ("tmdb", 1, "movie"))

# ── 3. the tvdb authority ─────────────────────────────────────────────────

bulk, single = both(title="Show C", media_type="show", tmdb_id=100, tvdb_id=50,
                    authority=lambda tvdb, tmdb: 101)
check("authority: a series asks TMDB's tvdb index with the arr's ids (both paths)",
      bulk["authority_calls"] == [(50, 100)] and single["authority_calls"] == [(50, 100)])
check("authority: its answer overrules the arr's tmdbId (both paths)",
      bulk["ctx"]["tmdb_id"] == 101 and single["fetch"] == ("tmdb", 101, "tv"))

bulk, single = both(title="Show C", media_type="show", tmdb_id=100)
check("authority: no tvdb id, no lookup",
      bulk["authority_calls"] == [] and single["authority_calls"] == [])

bulk, single = both(title="Show D", media_type="show", plex_rating_key="43",
                    identity=dict(_MI, tmdb_id=None, tvdb_id=80),
                    authority=lambda tvdb, tmdb: 555)
check("authority: runs on a tvdb id that MediaIdentity supplied",
      bulk["authority_calls"] == [(80, None)] and single["authority_calls"] == [(80, None)]
      and bulk["ctx"]["tmdb_id"] == 555 and single["fetch"] == ("tmdb", 555, "tv"))

check.done()
