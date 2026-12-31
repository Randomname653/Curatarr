"""A declared intention to watch must ACT, not just talk.

    python tests/test_watchlist_hook.py

The declaration doctrine ("I'll put that one on my watchlist" ends the
proposal in favour of Keep) rests on two honesty gaps being closed: the curator's announced downscale flag never
reached the /downscale work list (discussion keeps wrote verdict=NULL,
the list filtered source=='judge'), and the watchlist existed only as
prose. This suite pins the fixes: the deterministic post-turn scanner
recognises declarations, the flag it writes is profile-driven and
verdict-gated into the work list, and the watchlist write goes to the
DISCUSSING user's own plex.tv account — backend code, never the chat LLM.
"""
from _harness import check  # noqa: I001 - first: temp stores

from pathlib import Path


# ── the Discover matcher: unambiguous or nothing ───────────────────────────

from src.prompts import protection
from src.services.plex_watchlist import pick_discover_match

HITS = [
    {"title": "Anime BW!", "year": 2012, "type": "show", "ratingKey": "a1"},
    {"title": "Show C", "year": 2018, "type": "movie", "ratingKey": "a2"},
]
m = pick_discover_match(HITS, "Anime BW!", media_type="anime")
check("the right series is picked for an anime declaration",
      m is not None and m["ratingKey"] == "a1")
check("the live-action film of the same name is not confused in",
      pick_discover_match(HITS, "Show C", media_type="movie")["ratingKey"] == "a2")

REORDER = [{"title": "Person AC Anime AK", "year": 2021, "type": "show",
            "ratingKey": "r1"}]
check("reordered romanised names still match (a swapped given and family name)",
      pick_discover_match(REORDER, "Anime AK Person AC",
                          media_type="show") is not None)

TWINS = [
    {"title": "Film F", "year": 2025, "type": "movie", "ratingKey": "g1"},
    {"title": "Film F", "year": 2026, "type": "movie", "ratingKey": "g2"},
]
check("same-name different-year twins without a year are refused, not guessed",
      pick_discover_match(TWINS, "Film F", media_type="movie") is None)
check("...and the year disambiguates them",
      pick_discover_match(TWINS, "Film F", year=2026,
                          media_type="movie")["ratingKey"] == "g2")
check("different words never match",
      pick_discover_match(HITS, "Anime D", media_type="anime") is None)

# ── the wiring: scanner → row → work list → watchlist ──────────────────────

_em = (Path(__file__).resolve().parents[1]
       / "src/services/protection_intent.py").read_text(encoding="utf-8")
_scan = protection.scan("", "", "", "")
check("the scanner knows a watch-declaration is a keep-directive",
      "DECLARED INTENTION TO WATCH" in _scan
      and "WATCHLIST: yes" in _scan)
check("...and a preference or question still is not",
      "is it worth watching?" in _scan and "still NOT a directive" in _scan)
check("the parser reads the WATCHLIST field",
      'key == "WATCHLIST"' in _em and "watchlist_flag" in _em)
check("the downscale flag is decided by the tech profile, not the LLM",
      "is_bloated_by_title" in _em
      and '"KEEP_WITH_FLAG" if bloated else None' in _em)
check("a discussion keep names its source honestly",
      'source="discussion"' in _em)
check("an existing protection upgrades to the flag, never downgrades",
      "if bloated and not existing.verdict" in _em)
check("the watchlist write happens outside the db session, best-effort",
      "add_to_watchlist(user_id, wtitle" in _em
      and "watchlist_fails" in _em)

_rec = (Path(__file__).resolve().parents[1]
        / "src/routers/recommendations.py").read_text(encoding="utf-8")
check("the /downscale work list is verdict-gated, not source-gated",
      'ProtectedMedia.verdict == "KEEP_WITH_FLAG")' in _rec
      and 'ProtectedMedia.source == "judge",\n                ProtectedMedia.verdict' not in _rec)

_pw = (Path(__file__).resolve().parents[1]
       / "src/services/plex_watchlist.py").read_text(encoding="utf-8")
check("the watchlist uses the DISCUSSING user's own token, not the server's",
      "user.plex_token" in _pw and "settings.PLEX_TOKEN" not in _pw)
check("the token is never logged",
      all("token" not in ln.lower() for ln in _pw.splitlines()
          if "logger." in ln))

# The router, the discussion context builder and its texts are read as one.
_ch = "\n".join((Path(__file__).resolve().parents[1] / p).read_text(encoding="utf-8")
                for p in ("src/routers/chat.py", "src/services/chat_discuss.py", "src/prompts/deletion.py"))
check("the curator announces the protection and claims nothing the app has not done",
      "the app then acts: it protects" in _ch
      and "never\npresent them as done" in _ch
      and "You execute nothing yourself" in _ch)
from src.services import chat_prompt as _cp  # noqa: E402
check("the chat LLM still executes no library actions itself",
      _cp.NO_LIBRARY_ACTIONS_RULE in _cp.build_system_prompt(voice="neutral", user_lang="en")
      and _cp.NO_LIBRARY_ACTIONS_RULE in _cp.build_prompt_parts(
          voice="neutral", user_lang="en", layout="cache")[0])

# ── size_norms: the deterministic bloat probe ──────────────────────────────

_sn = (Path(__file__).resolve().parents[1]
       / "src/services/size_norms.py").read_text(encoding="utf-8")
check("the bloat probe exists and answers False on unknown data",
      "def is_bloated_by_title" in _sn
      and 'return False' in _sn.split("def is_bloated_by_title")[1][:900])

check.done()
