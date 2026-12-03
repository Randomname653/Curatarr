"""Same-named titles all get a profile, and a shared-id finding lands on
the holder that is wrong.

The run's one-per-title step went by the name alone. 115 of the owner's
films and 10 series were never enriched (2026-12-03): a remake behind the
original of the same name, a series behind a film of its name, a watched
series' Sonarr entry whose row then sat at "queued" for good. The audit
flagged every holder of a shared id, so the right one landed on Needs
attention, the owner's pin closed it, the wrong holder kept the id and the
next audit opened it again. All titles here are invented.

    python tests/test_enrich_same_name.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

conn = app_db()

import src.routers.enrichment as en  # noqa: E402
import src.services.anime_offline as ao  # noqa: E402
from src.cache.metadata_cache import MetadataCache  # noqa: E402
from src.database.models import EnrichmentFinding, MediaMatchOverride  # noqa: E402


# ── the run's one-per-work step ──────────────────────────────────────────────
print("dedupe")


def run_items(watched, arr):
    """Steps 2 and 3 of a run, through the run's own helpers."""
    watch_keys = {(w.get("series_title") or w["title"]).lower().strip() for w in watched}
    items = list(watched) + [a for a in arr if not en._twin_of_watched(a, watch_keys)]
    out, seen = [], set()
    for it in items:
        k = en._run_dedupe_key(it)
        if k is not None and k not in seen:
            seen.add(k)
            out.append(it)
    return {i["plex_rating_key"] for i in out}


def arr(prk, cat, title, tmdb=None):
    return {"plex_rating_key": prk, "media_type": cat, "title": title,
            "series_title": title if cat != "movie" else None, "tmdb_id": tmdb, "source": "arr"}


def watched(prk, cat, title, tmdb=None):
    return {"plex_rating_key": prk, "media_type": cat, "title": title,
            "series_title": title if cat != "movie" else None, "tmdb_id": tmdb, "source": "watch_history"}


got = run_items([], [arr("radarr:1", "movie", "Lantern Bay", 11), arr("radarr:2", "movie", "Lantern Bay", 12)])
check("a remake and the original of the same name both run", got == {"radarr:1", "radarr:2"})
got = run_items([watched("5001", "movie", "Lantern Bay", 11)], [arr("radarr:2", "movie", "Lantern Bay", 12)])
check("a watched original does not keep the remake out", "radarr:2" in got, got)
got = run_items([watched("5002", "movie", "Copper Sky", 30)], [arr("sonarr:7", "show", "Copper Sky")])
check("a series runs although a film carries its name", "sonarr:7" in got, got)
got = run_items([], [arr("radarr:3", "movie", "Copper Sky", 30), arr("sonarr:8", "show", "Copper Sky")])
check("...also when both come from the arr apps", got == {"radarr:3", "sonarr:8"}, got)
got = run_items([watched("5003", "anime", "Moon Relay")], [arr("sonarr:9", "anime", "Moon Relay")])
check("a watched series' Sonarr entry runs under its own key (its row no longer stays 'queued')",
      got == {"5003", "sonarr:9"}, got)
got = run_items([watched("5004", "movie", "Tin Harbour"), watched("5005", "movie", "Tin Harbour")], [])
check("two plays of one film without an id are still one item", len(got) == 1, got)
got = run_items([watched("5006", "music", "Velvet Static")], [arr("lidarr:4", "music", "Velvet Static")])
check("music keeps its rule: the played artist stands in for the index entry", got == {"5006"}, got)

# ── the audit: whose finding is a shared id ──────────────────────────────────
print("audit")
with MetadataCache() as mc:
    for prk, cat, title, ids in [
            ("sonarr:11", "anime", "Spark Girl Ohm", {"tmdb_id": 501}),
            ("900", "anime", "Ohm Charge Girl", {"tmdb_id": 501}),
            ("sonarr:12", "anime", "Side Tale Record", {"tmdb_id": 601, "anilist_id": 7001}),
            ("901", "anime", "Main Magic Story", {"tmdb_id": 602, "anilist_id": 7001}),
            ("radarr:5", "movie", "Night Harbor", {"tmdb_id": 333}),
            ("radarr:6", "movie", "Glass Orchard", {"tmdb_id": 333}),
            ("radarr:8", "movie", "Paper Comet", {"tmdb_id": 444}),
            ("radarr:9", "movie", "Iron Lullaby", {"tmdb_id": 444})]:
        mc.set_cache(f"enriched:{cat}:{prk}", {"source": "tmdb+llm", "title": title, "rating": 7.5,
                                               "plex_rating_key": prk, **ids}, days=30)
with conn.get_db_session() as db:
    db.add(MediaMatchOverride(service="radarr", arr_id=5, category="movie", tmdb_id=333))
    db.commit()


async def no_arr(cats):
    return []


real_collect, real_names = en._collect_arr_items, ao.names_for
en._collect_arr_items = no_arr
ao.names_for = lambda aid: ({"side tale record"}, 2020) if int(aid) == 7001 else None
try:
    out = asyncio.run(en._audit_enrichments(dry_run=False))
finally:
    en._collect_arr_items, ao.names_for = real_collect, real_names

with conn.get_db_session() as db:
    found = {(f.plex_rating_key, f.kind) for f in db.query(EnrichmentFinding).all()}
check("an anime's TMDB id (the arr's, handed in) in two languages is no conflict",
      not any(k[0] in ("sonarr:11", "900") for k in found), found)
check("AniList's own names tell the right holder: only the wrong one is a finding",
      ("901", "id_conflict:anilist_id") in found and not any(k[0] == "sonarr:12" for k in found), found)
check("the owner's pin tells the right holder: the pinned film stays off Needs attention",
      ("radarr:6", "id_conflict:tmdb_id") in found and not any(k[0] == "radarr:5" for k in found), found)
check("when nothing can tell, both holders are still findings",
      {("radarr:8", "id_conflict:tmdb_id"), ("radarr:9", "id_conflict:tmdb_id")} <= found, found)

check.done()
