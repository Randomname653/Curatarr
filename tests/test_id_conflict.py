"""Corrupt-source-id detector (SoulSync dedupe_source_ids port, MIT).

The poison class: ONE external id (tmdb/anilist) held by differently-
named entities — a wrong resolution leaked across items (a profile that
carries a foreign work's identity). The audit
now collects (category, id_field, id_value) -> rows during its normal
scan and requeues WHOLE clusters whose titles genuinely diverge;
re-resolution runs with today's guards plus any owner pin.

    python tests/test_id_conflict.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import difflib
import re
from pathlib import Path


def _norm_ct(t):
    t = re.sub(r"\s*\(\d{4}\)\s*$", "", (t or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _conflict(a, b):
    return difflib.SequenceMatcher(None, _norm_ct(a), _norm_ct(b)).ratio() < 0.8


check("genuinely different works on one id -> conflict",
      _conflict("Series A (2003)", "Anime D"))
check("year suffix is not a conflict",
      not _conflict("Film B (2002)", "Film B"))
check("regional variant is not a conflict",
      not _conflict("Film JM", "Film JM (US)"))
check("punctuation drift is not a conflict",
      not _conflict("Show C", "SHOW C!"))

en = (Path(__file__).resolve().parents[1] / "src/routers/enrichment.py").read_text(encoding="utf-8")
check("audit collects id->rows during its normal scan (no extra pass)",
      "_id_rows.setdefault((category, _src, str(_v))" in en)
check("clusters requeue through the EXISTING hits machinery",
      'reason = f"id_conflict:{_src}"' in en
      # hits carry a detail dict (the colliding names) for
      # the findings inbox — same machinery, one more element
      and "hits.append((cache_key, prk, title, _cat, reason," in en
      and "_triage_audit_hit(db, hit, _now, fstats)" in en)
check("similar titles are guarded (ratio >= 0.8 = alternate form, not a leak)",
      ".ratio() >= 0.8" in en)
check("conflicts are logged with the colliding names",
      "corrupt source id" in en)

check.done()
