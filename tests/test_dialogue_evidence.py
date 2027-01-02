"""The DIALOGUE line on the judge's side: asked for, budgeted, and bound by the law.

build_evidence reads the stored subtitle metrics as one budget section, the
first to go on a short window (the weakest evidence the judge gets), and flags
whether one was there. The law that travels with the numbers (sparse dialogue
is never a defect) sits in the pillars body both the judge and the discussion
read, and the monologue strip keeps the line, since it is execution evidence
the pitch may cite.

    python tests/test_dialogue_evidence.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import dataclasses

app_db()

import src.services.episodic_memory as em  # noqa: E402
import src.services.media_enricher as me  # noqa: E402
import src.services.recommendations_engine as reng  # noqa: E402
import src.services.size_norms as sn  # noqa: E402
import src.services.subtitle_signals as ss  # noqa: E402
from src.config import settings  # noqa: E402
from src.prompts import deletion as prompts  # noqa: E402
from src.services import pillars  # noqa: E402
from src.services.ollama_hosts import main_host  # noqa: E402

# ── stubs: nothing below reaches the network, a model or a real database ────
VERIFIED = {"title": "Film D", "year": 2004, "genres": ["Drama"],
            "overview": "A quiet film about a lighthouse keeper.",
            "ratings": {"tmdb": {"value": 7.4, "votes": 1200}},
            "significance": "", "significance_checked": True}


async def _verified(*a, **k):
    return dict(VERIFIED)


async def _no_considerations(*a, **k):
    return []


async def _wiki(*a, **k):
    return ""


em.retrieve_considerations = _no_considerations
me.ensure_verified_data = _verified
me.fetch_wikipedia_summary = _wiki
sn.tech_profile_for = lambda **k: None
reng._get_cached_rating = lambda *a, **k: (None, None, [])
settings.PRINCIPLES_ENABLED = False
pillars._read_db_facts = lambda *a, **k: {
    "ow": None, "ow_unknown": False, "others": [], "taste_summary": "",
    "taste_unknown": False, "fb_blob": None, "fb_unknown": False}

LINE = ("DIALOGUE: 38 words/min, 22 min without dialogue (indicative, never "
        "decisive: subtitles are condensed by design).\n")
ITEM = {"title": "Film D", "year": 2004, "genres": ["Drama"], "tmdb_id": 4242}
asked: list = []


def _facts_returning(value):
    def _fake(item, media_type):
        asked.append((item, media_type))
        if isinstance(value, Exception):
            raise value
        return value
    return _fake


transcript_calls: list = []


async def _transcript_tripwire(*a, **k):
    transcript_calls.append(a)
    return "RAW TRANSCRIPT"


# The batch judge never reads the subtitle text: a feature runs ~13k tokens.
ss.fetch_subtitle_transcript = _transcript_tripwire
topup_calls: list = []


async def _topup_tripwire(*a, **k):
    topup_calls.append(a)
    return True


# build_evidence runs inside the GPU gate: it reads stored metrics, the fetch
# belongs to the pre-judge warm-up.
ss.topup_subtitle_metrics = _topup_tripwire


def evidence(value, host=None):
    asked.clear()
    ss.subtitle_facts = _facts_returning(value)
    return asyncio.run(pillars.build_evidence(dict(ITEM), 1, "movie", db=object(),
                                              host=host))


# ── the evidence block asks for the line ────────────────────────────────────
ev = evidence(LINE)
check("the stored metrics are read for this title and media type",
      len(asked) == 1 and asked[0][0].get("tmdb_id") == 4242 and asked[0][1] == "movie",
      asked)
check("the DIALOGUE line reaches the judge's facts", LINE.strip() in ev["facts"], ev["facts"])
check("...and sets the dialogue_signal flag", ev["flags"]["dialogue_signal"] is True,
      ev["flags"])
check("a large window trims nothing", ev["trimmed"] == [], ev["trimmed"])
check("the judge's evidence never fetches the subtitle transcript",
      transcript_calls == [] and "RAW TRANSCRIPT" not in ev["facts"], transcript_calls)
check("...nor tops up the dialogue metrics (a pure read of what is stored)",
      topup_calls == [], topup_calls)

ev = evidence("")
check("no stored metrics: no DIALOGUE line", "DIALOGUE" not in ev["facts"], ev["facts"])
check("...and the flag stays False", ev["flags"]["dialogue_signal"] is False, ev["flags"])

ev = evidence(RuntimeError("db locked"))
check("a failing read costs only the line: the facts are still built",
      "TITLE: Film D" in ev["facts"] and "DIALOGUE" not in ev["facts"], ev["facts"])
check("...and the flag stays False", ev["flags"]["dialogue_signal"] is False, ev["flags"])

# ── the weakest evidence goes first on a short window ───────────────────────
base = main_host()


def trimmed_at(num_ctx):
    return evidence(LINE, host=dataclasses.replace(base, num_ctx=num_ctx))


hi = 65536
lo = 512
check("premise: the full facts fit a large window", trimmed_at(hi)["trimmed"] == [])
check("premise: a tiny window trims something", trimmed_at(lo)["trimmed"] != [])
while hi - lo > 1:                  # largest window that still trims anything
    mid = (hi + lo) // 2
    if trimmed_at(mid)["trimmed"]:
        lo = mid
    else:
        hi = mid
edge = trimmed_at(lo)
check("the first section a short window costs is the dialogue line",
      edge["trimmed"] == ["dialogue"], edge["trimmed"])
check("...and the rest of the facts survive it",
      "DIALOGUE" not in edge["facts"] and "TECH:" in edge["facts"]
      and "TITLE: Film D" in edge["facts"], edge["facts"])

# ── the law that travels with the numbers ───────────────────────────────────
for name, text in (("the judge (large)", pillars.judge_system_prompt(profile="large")),):
    check(f"{name}: sparse dialogue is not thin writing",
          "Sparse dialogue is not thin writing" in text)
    check(f"{name}: the line is never a defect", "NEVER a defect" in text)
    check(f"{name}: the track is condensed by design", "condensed by design" in text)
check("the judge (small): sparse dialogue is never a defect",
      "Sparse dialogue is never a defect" in pillars.judge_system_prompt(profile="small"))

check("the talk: sparse dialogue never speaks against a title",
      "Sparse dialogue" in prompts.DELETION_TALK and "never speak against a title" in prompts.DELETION_TALK)

# ── the monologue strip keeps it ────────────────────────────────────────────
facts = ("TITLE: Film D (2004) — movie, Drama\n"
         "OWNER TASTE: slow cinema\n"
         "OWNER SIGNAL: kept the director's other films\n"
         "TECH: 1080p h264, 9.1 GB\n" + LINE)
lean = pillars._lean_facts(facts)
check("the prose pass keeps the DIALOGUE line", LINE.strip() in lean, lean)
check("...while taste, owner signal and tech are stripped",
      "OWNER TASTE" not in lean and "OWNER SIGNAL" not in lean and "TECH:" not in lean, lean)

COUNT = "Awards: 2 wins & 5 nominations total (a count only, no big prize named)"
check.table("the prose pass does not read what says nothing about the title", [
    ("files missing from the library",
     "OWNER: not watched by the owner. Availability: 24 episodes known, 24 aired, 24 monitored, "
     "4 on disk — 20 monitored & aired but MISSING: S1E5, S1E6, S1E7 (+17 more).",
     "OWNER: not watched by the owner."),
    ("...the viewing pattern before it stays",
     "OWNER: 3 episodes played. Pattern: stopped after S1E3. Availability: 12 episodes known.",
     "OWNER: 3 episodes played. Pattern: stopped after S1E3."),
    ("small prizes alone", f"  Notable: {COUNT}", ""),
    ("small prizes among other facts", f"  Notable: Studio A | {COUNT} | Box office: 3M",
     "  Notable: Studio A | Box office: 3M"),
    ("...at the start", f"  Notable: {COUNT} | Box office: 3M", "  Notable: Box office: 3M"),
    ("a big prize stays", "  Notable: Awards: Won 1 Oscar. 3 wins total",
     "  Notable: Awards: Won 1 Oscar. 3 wins total"),
    ("small prizes on record", "  On record: 3 recorded awards (none major)", ""),
    ("...the source work stays", "  On record: adapted from Book A by Author A; 3 recorded awards (none major)",
     "  On record: adapted from Book A by Author A"),
    ("no acclaim on record", "  Acclaim on record: none — no awards, critic scores or encyclopedia "
     "significance documented, which is common for niche works.", ""),
], pillars._lean_facts)

check.done()
