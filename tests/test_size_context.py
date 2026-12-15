"""The SIZE CONTEXT line the curator gets for a title (services/size_norms).

Size argues the FILE, never the WORK: a genuinely oversized file earns a
downscale note on a keep, and the line says so in the words the curator
reads. Everything else (normal, lean, a high ratio on a small file, no class
norm) stays silent unless the title is kept twice. The deletion talk's
pillar framework carries the same rule.

Runs size_context_for on the app's own migrated database with invented
profiles and class norms.

    python tests/test_size_context.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

conn = app_db()

import src.services.size_norms as sn  # noqa: E402
from src.database.models import MediaSizeNorm, MediaTechProfile  # noqa: E402
from src.services.pillars import PILLAR_FRAMEWORK  # noqa: E402


def _profile(key, tmdb_id, mb_per_min, duration_min, **kw):
    base = dict(plex_rating_key=key, media_type="movie", title=f"Film {key}",
                tmdb_id=tmdb_id, resolution="1080", codec="h264",
                mb_per_min=mb_per_min, duration_min=duration_min,
                size_mb=mb_per_min * duration_min)
    base.update(kw)
    return MediaTechProfile(**base)


with conn.get_db_session() as db:
    db.add(MediaSizeNorm(class_key="movie|1080|h264", media_type="movie",
                         median=60.0, p75=80.0, p90=100.0, std=20.0, sample_count=40))
    db.add_all([
        _profile("fat", 501, 200.0, 120.0),      # 3.3x the median, ~16 GB above it
        _profile("small", 502, 150.0, 20.0),     # bloated ratio, under 2 GB to win
        _profile("normal", 503, 60.0, 120.0),
        _profile("lean", 504, 20.0, 120.0),
        _profile("dup", 505, 60.0, 120.0, versions=2, redundant_mb=4096.0),
        _profile("remux", 506, 300.0, 120.0, is_remux=True),   # no remux norm
        _profile("nores", 507, 200.0, 120.0, resolution=None),
    ])
    db.commit()
sn.invalidate_norms_cache()


def ctx(tmdb_id):
    return sn.size_context_for(tmdb_id=tmdb_id, media_type="movie")


fat = ctx(501)
check("a genuinely oversized file gets the full line with its numbers", fat.startswith(
    "SIZE CONTEXT: 23 GB — 1080 h264, 200 MB/min vs class median 60 "
    "(3.3×, ~16 GB reclaimable above the class norm) — GENUINELY oversized for its class."),
    fat)
check("...which argues a downscale of the file on a keep, never deleting the work",
      "This argues a DOWNSCALE of the FILE on a keep, never deletion of the WORK" in fat)
check("...is no reason, tiebreaker or closer for a delete",
      "not a reason, tiebreaker, or closer for a delete" in fat)
check("...and names 'delete now, re-acquire leaner later' as no path to offer",
      "'delete now, re-acquire leaner later' is not a path to offer: "
      "the downscale flag IS the lean path." in fat)
check("...and never licenses size as a secondary deletion argument",
      "SECONDARY" not in fat)

check("a high ratio on a small file reclaims too little to mention", ctx(502) == "")
check("a normal file says nothing", ctx(503) == "")
check("a lean file says nothing (it wastes no storage)", ctx(504) == "")
check("a remux without a remux norm is not judged against encodes", ctx(506) == "")
check("no resolution, no class, no verdict", ctx(507) == "")
check("no profile, no line", ctx(599) == "" and sn.size_context_for() == "")

dup = ctx(505)
check("a normal file kept twice is still flagged, without a size verdict",
      dup == "SIZE CONTEXT: 7 GB. DUPLICATE: keeps 2 versions of this title — "
             "~4.0 GB is redundant; the lower-quality copy can be removed "
             "without losing it.", dup)

check("the film id does not pick up a series profile of the same number",
      sn.size_context_for(tmdb_id=501, media_type="show") == "")

# The deletion talk gets the pillar framework as its law; it carries the same
# rule in the judge's terms.
check("the pillar framework names the tiebreaker / most-importantly dodges",
      "never a reason, tiebreaker, or \"most importantly\" for deletion" in PILLAR_FRAMEWORK)
check("...and why the downscale flag is the path: deletion loses the work",
      "the downscale flag IS that path: it replaces the file; deletion loses the work"
      in PILLAR_FRAMEWORK)

check("...and a bitrate outlier never demotes a keep to a lower verdict tier",
      "nor does an outlier LOWER a verdict tier: a hard keep does not become \"gray zone\" "
      "because the file is fat" in PILLAR_FRAMEWORK)

check.done()
