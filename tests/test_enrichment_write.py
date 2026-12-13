"""The enrichment DB writer: what one finished item leaves behind.

A profile, a rule-based fallback, a not-found sentinel or a failed polish
each land as one status row with its own error text and retry bookkeeping,
mirror onto the *arr-keyed row, fan out to the series' other play rows and
into the metadata cache with their own lifetime. Pinned through
``_write_enrichment_db`` and its helpers on the real app database and a real
metadata cache.

    python tests/test_enrichment_write.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import hashlib
import json
from datetime import datetime, timezone

from src.cache.metadata_cache import MetadataCache
from src.database.connection import get_db_session
from src.database.models import ArrEnrichmentStatus, EnrichmentStatus, User, WatchHistoryEntry
from src.services import enrichment_state as es

app_db()
with get_db_session() as _db:
    _db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    _db.commit()

from src.routers import enrichment as en  # noqa: E402
from src.services import enrichment_write as ew  # noqa: E402


def run(coro):
    return asyncio.run(coro)


def status(key):
    with get_db_session() as db:
        r = db.query(EnrichmentStatus).filter_by(plex_rating_key=key).one_or_none()
        if r is None:
            return None
        return {c: getattr(r, c) for c in (
            "title", "media_category", "enriched", "enriched_at", "error", "attempt_count",
            "last_attempt_at", "next_retry_at", "match_basis", "match_confidence",
            "fetch_tier", "sources_state", "provisional")}


def arr_row(service, arr_id):
    with get_db_session() as db:
        r = db.query(ArrEnrichmentStatus).filter_by(service=service, arr_id=arr_id).one_or_none()
        return None if r is None else {c: getattr(r, c) for c in (
            "category", "title", "tmdb_id", "tvdb_id", "enriched", "enriched_at", "error")}


def cached(key):
    with MetadataCache() as mc:
        return mc.get_cache(key)


def ttl_days(key):
    exp = datetime.fromisoformat(cached(key)["expires_at"])
    return round((exp - datetime.now()).total_seconds() / 86400)


def plays(pids, series, media_type):
    with get_db_session() as db:
        for pid in pids:
            db.add(WatchHistoryEntry(user_id=1, plex_user_id="1", plex_item_id=pid,
                                     title=f"{series} {pid}", series_title=series,
                                     media_type=media_type,
                                     viewed_at=datetime.now(timezone.utc)))
        db.commit()


# ── which profiles count as "no LLM" ───────────────────────────────────────
check.table("_is_rule_based", [
    ("LLM polish", {"source": "tmdb+llm"}, False),
    ("rule-based fallback", {"source": "tmdb+rule_based"}, True),
    ("bare rule_based", {"source": "rule_based"}, True),
    ("not-found sentinel", {"source": "not_found"}, True),
    ("not_found inside a longer source", {"source": "tmdb+not_found"}, False),
    ("no source", {}, False),
    ("source None", {"source": None}, False),
], ew._is_rule_based)

# ── a failed polish: profile None ──────────────────────────────────────────
r = run(ew._write_enrichment_db({"plex_rating_key": "radarr:1", "title": "Failed Film",
                                 "service": "radarr", "arr_id": 1}, None, "movie",
                                fresh_attempt=True))
s = status("radarr:1")
check("profile None → returns False", r is False)
check("profile None → row written un-enriched with 'Processing failed'",
      s and s["enriched"] is False and s["enriched_at"] is None
      and s["error"] == es.PROCESSING_FAILED_ERROR and s["title"] == "Failed Film"
      and s["media_category"] == "movie")
check("profile None → no attempt counted", not s["attempt_count"])
check("profile None → no arr row created", arr_row("radarr", 1) is None)
check("profile None → nothing cached", cached("enriched:movie:radarr:1") is None)

# ── a rule-based fallback on an arr item ───────────────────────────────────
item = {"plex_rating_key": "radarr:2", "title": "Rule Film", "service": "radarr",
        "arr_id": 2, "tmdb_id": 9002, "tvdb_id": None}
prof = {"source": "tmdb+rule_based", "title": "Rule Film", "match_basis": "tmdb_id_from_arr_long",
        "match_confidence": "0.75", "fetch_tier": "fast", "provisional": True,
        "sources_state": {"tmdb": "ok", "omdb": "skipped"}}
r = run(ew._write_enrichment_db(item, prof, "movie", fresh_attempt=True))
s = status("radarr:2")
a = arr_row("radarr", 2)
check("rule-based → returns False", r is False)
check("rule-based → enriched with the rule-based error",
      s["enriched"] is True and s["enriched_at"] is not None and s["error"] == es.RULE_BASED_ERROR)
check("match_basis is cut to 16 chars, confidence parsed from a string",
      s["match_basis"] == "tmdb_id_from_arr" and s["match_confidence"] == 0.75)
check("tier, provisional and sources_state are persisted (state as compact sorted JSON)",
      s["fetch_tier"] == "fast" and s["provisional"] is True
      and s["sources_state"] == '{"omdb":"skipped","tmdb":"ok"}')
check("rule-based → the arr row is created, NOT enriched, error mirrored",
      a == {"category": "movie", "title": "Rule Film", "tmdb_id": 9002, "tvdb_id": None,
            "enriched": False, "enriched_at": None, "error": es.RULE_BASED_ERROR})
check("rule-based → cached for one day", ttl_days("enriched:movie:radarr:2") == 1)

# ── the LLM polish of the same item: upgrades both rows in place ───────────
with MetadataCache() as mc:
    mc.set_cache("raw:movie:radarr:2", {"tmdb": {"id": 9002}, "title": "Rule Film"}, days=30)
good = {"source": "tmdb+llm", "title": "Rule Film", "match_confidence": "high?"}
r = run(ew._write_enrichment_db(dict(item, title="Renamed Film"), good, "movie",
                                fresh_attempt=True))
s = status("radarr:2")
a = arr_row("radarr", 2)
want_hash = hashlib.sha1(json.dumps({"tmdb": {"id": 9002}, "title": "Rule Film"},
                                    sort_keys=True, default=str).encode(),
                         usedforsecurity=False).hexdigest()
check("LLM → returns False", r is False)
check("LLM → same row, title refreshed, no error",
      s["enriched"] is True and s["error"] is None and s["title"] == "Renamed Film")
check("LLM → an unparsable confidence keeps the old value", s["match_confidence"] == 0.75)
check("LLM → columns the profile lacks are left alone",
      s["fetch_tier"] == "fast" and s["provisional"] is True)
check("LLM → the arr row flips to enriched", a["enriched"] is True and a["error"] is None
      and a["enriched_at"] is not None)
c = cached("enriched:movie:radarr:2")
check("LLM → cached for ~10 years", ttl_days("enriched:movie:radarr:2") == 3650)
check("LLM → the profile carries the raw payload's source hash",
      c["response"].get("_source_hash") == want_hash)

# ── an unarr'd item mirrors onto an un-enriched arr row by title ───────────
with get_db_session() as db:
    db.add(ArrEnrichmentStatus(service="radarr", arr_id=30, category="movie",
                               title="Plex Film", enriched=False))
    db.add(ArrEnrichmentStatus(service="radarr", arr_id=31, category="show",
                               title="Plex Film", enriched=False))
    db.commit()
run(ew._write_enrichment_db({"plex_rating_key": "777", "title": "Plex Film"},
                            {"source": "tmdb+llm"}, "movie"))
check("mirror by title + category: the movie arr row is marked enriched",
      arr_row("radarr", 30)["enriched"] is True and arr_row("radarr", 30)["error"] is None)
check("mirror by title + category: another category's row is untouched",
      arr_row("radarr", 31)["enriched"] is False)
check("mirror: no source hash without a live raw entry",
      "_source_hash" not in cached("enriched:movie:777")["response"])

# ── a not-found sentinel: counted only on a fresh attempt ──────────────────
nf_item = {"plex_rating_key": "radarr:40", "title": "Ghost", "service": "radarr", "arr_id": 40}
sentinel = ew._build_not_found_sentinel("Ghost", "movie", {"_reason": es.REASON_YEAR})
r1 = run(ew._write_enrichment_db(nf_item, dict(sentinel), "movie", fresh_attempt=True))
s1 = status("radarr:40")
check("not-found fresh → counted (returns True)", r1 is True)
check("not-found fresh → attempt 1, timestamps set, error carries the reason",
      s1["attempt_count"] == 1 and s1["last_attempt_at"] is not None
      and s1["error"] == es.not_found_error(es.REASON_YEAR) and s1["enriched"] is True)
check("not-found fresh → next retry follows the backoff",
      s1["next_retry_at"] == es.next_retry_at(1, s1["last_attempt_at"]))
check("not-found → cache lives as long as the backoff wait",
      ttl_days("enriched:movie:radarr:40") == es.sentinel_cache_days(1))
check("not-found → the arr row mirrors the miss",
      arr_row("radarr", 40)["enriched"] is False
      and arr_row("radarr", 40)["error"] == es.not_found_error(es.REASON_YEAR))
r2 = run(ew._write_enrichment_db(nf_item, dict(sentinel), "movie", fresh_attempt=False))
check("not-found reconcile → not counted, counter unchanged",
      r2 is False and status("radarr:40")["attempt_count"] == 1)
check("rollback undoes one attempt and clears the retry",
      ew._rollback_attempts(["radarr:40", None, "", "radarr:none"]) == 1
      and status("radarr:40")["attempt_count"] == 0 and status("radarr:40")["next_retry_at"] is None)
# the same unknown title aborting the category again keeps its attempt
run(ew._write_enrichment_db(nf_item, dict(sentinel), "movie", fresh_attempt=True))
check("a second abort over the same key keeps the attempt counted",
      ew._rollback_attempts(["radarr:40"]) == 0 and status("radarr:40")["attempt_count"] == 1)
run(ew._write_enrichment_db(nf_item, {"source": "tmdb+llm"}, "movie", fresh_attempt=True))
check("a later polish resets the counter", status("radarr:40")["attempt_count"] == 0
      and status("radarr:40")["next_retry_at"] is None)

# ── series fan-out: shows mark episodes, music only caches ─────────────────
plays(["s1", "s2", "s3"], "Brookfall", "show")
plays(["s9"], "Brookfall", "music")
with get_db_session() as db:
    for pid in ("s2", "s3"):
        db.add(EnrichmentStatus(plex_rating_key=pid, title="Brookfall", media_category="show",
                                enriched=False))
    db.commit()
show_item = {"plex_rating_key": "sonarr:5", "title": "Brookfall S1", "series_title": "Brookfall"}
run(ew._write_enrichment_db(show_item, {"source": "tmdb+rule_based"}, "show"))
check("show rule-based → episodes cached, NOT marked enriched",
      cached("enriched:show:s1") is not None and status("s2")["enriched"] is False)
check("show rule-based → the status row takes the series title", status("sonarr:5")["title"] == "Brookfall")
run(ew._write_enrichment_db(show_item, {"source": "tmdb+llm"}, "show"))
check("show LLM → the series' other episodes are marked enriched",
      status("s2")["enriched"] is True and status("s3")["enriched"] is True)
check("show fan-out stays inside the media type", cached("enriched:show:s9") is None)

plays(["m1", "m2"], "Ashen Choir", "music")
with get_db_session() as db:
    db.add(EnrichmentStatus(plex_rating_key="m2", title="Ashen Choir", media_category="music",
                            enriched=False))
    db.commit()
run(ew._write_enrichment_db({"plex_rating_key": "lidarr:8", "title": "Ashen Choir",
                             "series_title": "Ashen Choir"}, {"source": "lastfm+llm"}, "music"))
check("music → every track of the artist gets the profile",
      cached("enriched:music:m1") is not None and cached("enriched:music:m2") is not None)
check("music → track rows are not marked enriched", status("m2")["enriched"] is False)
check("movie without series_title → no fan-out", cached("enriched:movie:s1") is None)

# ── helpers ────────────────────────────────────────────────────────────────
plays([f"c{i}" for i in range(5)], "Capped", "show")
check("_related_play_keys caps and filters by media type",
      len(ew._related_play_keys("Capped", "show", 3)) == 3
      and ew._related_play_keys("Capped", "music", 10) == []
      and sorted(ew._related_play_keys("Brookfall", "show", 10)) == ["s1", "s2", "s3"])

with MetadataCache() as mc:
    mc.set_cache("raw:anime:k2", {"b": 2, "a": [1]}, days=1)
    mc.set_cache("raw:anime:k3", {"z": 1}, days=1)
    mc.set_cache("raw:anime:empty", {}, days=1)
    mc.set_cache("raw:anime:old", {"old": 1}, days=-1)
    want = hashlib.sha1(json.dumps({"b": 2, "a": [1]}, sort_keys=True).encode(),
                        usedforsecurity=False).hexdigest()
    check.table("_raw_source_hash", [
        ("no keys", [], None),
        ("only blanks", [None, "", 0], None),
        ("missing", ["nope"], None),
        ("expired", ["old"], None),
        ("empty payload is no anchor", ["empty"], None),
        ("first live key wins, skipping blanks and misses", [None, "nope", "empty", "k2", "k3"], want),
        ("other category", ["k2"], want),
    ], lambda keys: ew._raw_source_hash(mc, "anime", keys))
    check("_raw_source_hash is per category",
          ew._raw_source_hash(mc, "movie", ["k2"]) is None)

    class _Broken:
        def get_cache(self, key):
            raise RuntimeError("cache gone")
    check("_raw_source_hash survives a failing read", ew._raw_source_hash(_Broken(), "anime", ["k2"]) is None)

keys = ew._emb_cache_item_keys(["show"])
check("_emb_cache_item_keys: watch-history ids + enrichment keys of the category",
      {"s1", "s2", "s3", "sonarr:5", "c0"} <= keys and "m1" not in keys and "radarr:2" not in keys)
check("_emb_cache_item_keys: music uses the enrichment row's key",
      {"lidarr:8", "m1", "m2"} <= ew._emb_cache_item_keys(["music"]))
check("_emb_cache_item_keys: no categories → empty", ew._emb_cache_item_keys([]) == set())

with MetadataCache() as mc:
    for k in ("emb:nomic:s1", "emb_ts:s1", "emb:nomic:radarr:s1", "emb:x:s2", "embedder:s1"):
        mc.set_cache(k, {"v": 1}, days=1)
    mc.conn.commit()
    check("_clear_emb_caches deletes by pid suffix (emb, emb_ts)",
          ew._clear_emb_caches(mc.conn, {"s1"}) == (2, 1))
    mc.conn.commit()
    check("_clear_emb_caches leaves other pids and non-emb keys",
          mc.get_cache("emb:x:s2") is not None and mc.get_cache("embedder:s1") is not None)

# ── the router keeps its names for the pipeline, raw_refresh and tests ─────
check("router re-exports the writer and its helpers",
      all(getattr(en, n) is getattr(ew, n) for n in (
          "_write_enrichment_db", "_is_rule_based", "_build_not_found_sentinel",
          "_rollback_attempts", "_related_play_keys", "_raw_source_hash",
          "_emb_cache_item_keys", "_clear_emb_caches")))

check.done()
