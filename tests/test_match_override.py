"""Owner match overrides — durable entity pins (SoulSync port, MIT).

The same-name-twins / wrong-entity-profile class: automatic guards shrink
wrong-entity resolutions, only an owner pin CLOSES a case. Pin semantics
(mirroring SoulSync core/sync/match_overrides.py): one mapping per
(service, arr_id) via UNIQUE constraint; read at the very START of
fetch_and_prepare_raw, before arr ids, MediaIdentity and every title
search; applying purges the item's cached rows + flips enrichment
status so the pipeline rebuilds on the pin.

    python tests/test_match_override.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from pathlib import Path


from src.database.models import MediaMatchOverride

cols = {c.name for c in MediaMatchOverride.__table__.columns}
check("model carries every pinnable external id",
      {"tmdb_id", "tvdb_id", "anilist_id", "mal_id", "imdb_id", "mbid"} <= cols)
uqs = [c for c in MediaMatchOverride.__table__.constraints
       if getattr(c, "name", "") == "uq_match_override_item"]
check("ONE pin per (service, arr_id) — unique constraint",
      uqs and {col.name for col in uqs[0].columns} == {"service", "arr_id"})

root = Path(__file__).resolve().parents[1]
me = (root / "src/services/media_enricher.py").read_text(encoding="utf-8")
check("fetch_and_prepare_raw reads the pin FIRST (highest authority)",
      "OWNER MATCH OVERRIDE" in me
      and me.index("OWNER MATCH OVERRIDE") < me.index("Resolve IDs from MediaIdentity"))
# Pinned ids override, unset ids leave resolution alone, both paths honour
# the pin and the tvdb authority never overrules it: run through both entry
# points in tests/test_enrichment_identity.py.

# The candidate search, the pin, the unpin, the purge and the category
# derivation run end to end in tests/test_match_override_routes.py.

from tests.frontend_files import everything
fe = everything()
check("Fix match button on deletion cards + pin/unpin handlers",
      "onFixMatch" in fe and "openMatchPicker" in fe and "removeFixMatch" in fe
      and "/api/enrichment/match-override" in fe)

ser = (root / "src/routers/recommendations.py").read_text(encoding="utf-8")
check("proposal serializer carries media_id for the pin",
      '"media_id": p.media_id' in ser)

# ── healing 2026-09: negative pin + generalized picker ───────────────────────
check("negative pin column on the override (\"Not this one\")",
      "rejected_ids" in cols)
check("rejected ids ride into ALL four resolvers; a rejected arr id is treated as absent",
      'ctx["rejected"]' in me
      and 'rejected=rejected.get("tmdb_id")' in me and 'rejected=rejected.get("anilist_id")' in me
      and 'rejected=rejected.get("mal_id")' in me and 'rejected=rejected.get("mbid")' in me
      and '_ok("tmdb_id", ctx.get("tmdb_id"))' in me)
mm = (root / "src/services/music_metadata.py").read_text(encoding="utf-8")
check("MusicBrainz name search widened to 10 and skips excluded mbids",
      '"limit": 10, "fmt": "json"' in mm and 'a.get("id") in rejected' in mm)
check("the picker is shared: deletion cards open the same renderMatchPicker",
      "renderMatchPicker(box" in fe and fe.count("renderMatchPicker(") >= 2
      and "p.category||'movie'" not in fe)

check.done()
