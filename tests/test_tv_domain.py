"""tv-domain epoch: normalized writes + unioned reads.

External eval catch: the old sync let TMDB's raw media_type 'tv' become
the chroma quarantine key — the series docs (all watched history) lived
outside every domain='show' filter; show taste calibrated against the
the arr-era docs only. The rule: assign correctly instead of
union-reading history forever → scripts/migrate_tv_domain.py
migrates every parent (most to show, some to anime; part via Sonarr, part via
genre fallback) and its facet points. This suite guards
the DURABLE parts: no writer can mint 'tv' again, and domain filters
keep the 'show'+'tv' union as a safety net.

    python tests/test_tv_domain.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from pathlib import Path


from src.services.media_enricher import _domain_for_write
from src.vector_store.chromadb_wrapper import domain_where

# ── writer normalization ─────────────────────────────────────────────────────

check("'tv' + anime genres -> anime",
      _domain_for_write("tv", ["Animation", "Anime", "Action"]) == "anime")
check("'tv' + western genres -> show (this shape)",
      _domain_for_write("tv", "Animation, Action & Adventure, Sci-Fi & Fantasy") == "show")
check("real domains pass through untouched",
      _domain_for_write("movie", []) == "movie"
      and _domain_for_write("music", None) == "music"
      and _domain_for_write("anime", []) == "anime"
      and _domain_for_write(None, None) == "movie")

# ── read-side union (safety net after the migration) ─────────────────────────

check("show unions the legacy tv epoch",
      domain_where("show") == {"domain": {"$in": ["show", "tv"]}})
check("other domains filter plainly; None stays None",
      domain_where("anime") == {"domain": "anime"}
      and domain_where(None) is None)

# ── wiring ───────────────────────────────────────────────────────────────────

root = Path(__file__).resolve().parents[1]
me = (root / "src/services/media_enricher.py").read_text(encoding="utf-8")
check("the one chroma writer derives domain via _domain_for_write "
      "(raw media_type never reaches the quarantine key again)",
      me.count("get_chroma_db().upsert_documents") == 1)   # store_profile_vector, which calls it

ss = (root / "src/services/semantic_search.py").read_text(encoding="utf-8")
check("all semantic-search domain filters route through domain_where",
      ss.count("where=_domain_where(domain)") == 4
      and '{"domain": domain}' not in ss)

fi = (root / "src/services/facet_index.py").read_text(encoding="utf-8")
check("facet probe routes through domain_where",
      "where=domain_where(domain)" in fi)

cw = (root / "src/vector_store/chromadb_wrapper.py").read_text(encoding="utf-8")
check("taste calibration (embeddings_for_domain) uses domain_where",
      "self.collection.get(where=domain_where(domain)" in cw)

check("migration script exists for provenance",
      (root / "scripts/migrate_tv_domain.py").exists())

check.done()
