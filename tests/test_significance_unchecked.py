"""No verdict on data we don't have yet: the significance tri-state.

The metadata cache tells "checked, and there is no article" apart from
"never successfully checked". build_evidence carries that difference to the
judge: a never-checked significance sets ``significance_unchecked`` and
names the gap in the verified block as missing data, while a checked-empty
one is judgeable (that IS evidence) and adds no such line. The deletion
loop's side of the gate (the unchecked candidate deferred, logged and
counted in the run report) is pinned in test_deletion_run_characterisation.

    python tests/test_significance_unchecked.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

app_db()

import src.services.episodic_memory as em  # noqa: E402
import src.services.media_enricher as me  # noqa: E402
import src.services.recommendations_engine as reng  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.subtitle_signals as ss  # noqa: E402
from src.config import settings  # noqa: E402
from src.services import pillars  # noqa: E402

# ── stubs: nothing below reaches the network, a model or a real database ────
BASE = {"title": "Film Q", "year": 1999, "genres": ["Drama"],
        "overview": "A short synopsis of the film.",
        "ratings": {"tmdb": {"value": 7.1, "votes": 900}}}
verified: dict = {}


async def _verified(*a, **k):
    return dict(verified)


async def _no_considerations(*a, **k):
    return []


async def _wiki(*a, **k):
    return ""


em.retrieve_considerations = _no_considerations
me.ensure_verified_data = _verified
me.fetch_wikipedia_summary = _wiki
ss.subtitle_facts = lambda *a, **k: ""
sn.tech_profile_for = lambda **k: None
reng._get_cached_rating = lambda *a, **k: (None, None, [])
settings.PRINCIPLES_ENABLED = False
pillars._read_db_facts = lambda *a, **k: {
    "ow": None, "ow_unknown": False, "others": [], "taste_summary": "",
    "taste_unknown": False, "fb_blob": None, "fb_unknown": False}

GAP = "Significance: NOT YET CHECKED — missing data, not evidence of absence"


def evidence(**vd):
    verified.clear()
    verified.update(BASE, **vd)
    return asyncio.run(pillars.build_evidence(
        {"title": "Film Q", "year": 1999, "genres": ["Drama"]}, 1, "movie", db=object()))


ev = evidence()
check("never checked: the title is flagged significance_unchecked",
      ev["flags"]["significance_unchecked"] is True, ev["flags"])
check("...and the gap is named in the verified block as missing data",
      GAP in ev["facts"], ev["facts"])
check("...with the rule that no verdict may rest on it",
      "no verdict may be built on the lack of documented stature" in ev["facts"])

ev = evidence(significance="", significance_checked=False)
check("an explicit not-checked marker reads the same",
      ev["flags"]["significance_unchecked"] is True and GAP in ev["facts"], ev["flags"])

ev = evidence(significance="   ")
check("whitespace is no significance",
      ev["flags"]["significance_unchecked"] is True and GAP in ev["facts"], ev["flags"])

ev = evidence(significance="", significance_checked=True)
check("checked and empty is evidence: judgeable, no unchecked flag",
      ev["flags"]["significance_unchecked"] is False, ev["flags"])
check("...and no missing-data line", "NOT YET CHECKED" not in ev["facts"], ev["facts"])

ev = evidence(significance="A landmark of late-90s cinema.")
check("significance on record without the marker is judgeable",
      ev["flags"]["significance_unchecked"] is False
      and "NOT YET CHECKED" not in ev["facts"], ev["flags"])

ev = evidence(significance="A landmark of late-90s cinema.", significance_checked=True)
check("checked with an article: judgeable, the article reaches the judge",
      ev["flags"]["significance_unchecked"] is False
      and "A landmark of late-90s cinema." in ev["facts"]
      and "NOT YET CHECKED" not in ev["facts"], ev["facts"])

check.done()
