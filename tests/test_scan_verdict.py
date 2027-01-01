"""The Reconsider scan verdict is decided in code from quoted data lines.

The model only copies lines into fields; code checks each quote against the
facts and decides. A field left "none" is no vote, so missing acclaim can
never count against a title.
"""
from _harness import check  # noqa: I001 - first: temp stores

from src.prompts import deletion as prompts
from src.services import prizes, scan_verdict as sv

FACTS = """TITLE: Film A (2019) - movie, Drama
OWNER: watched 2x, last Mar 2025, completed.
OTHER HOUSEHOLD USERS:
  none have watched it.
ACCLAIM & METADATA:
  Notable: Awards: 2 nominations total
  IMDb: 6.4/10 (2,345 votes)
  Community reception: Viewers call it slow and forgettable.
  Themes: courtroom, family
OWNER TASTE: favours fast heists and space opera; tires of courtroom drama."""

check.table("a quote counts only when it stands in the facts", [
    ("exact line", "Awards: 2 nominations total", True),
    ("case and spacing aside", "awards:  2 NOMINATIONS total", True),
    ("invented", "Won the top prize at a festival", False),
    ("none", "none", False),
    ("too short to mean anything", "Drama", False),
], lambda q: bool(sv.quoted(q, FACTS)))

check.table("the score band needs enough votes", [
    ("strong", "IMDb: 8.1/10 (12,000 votes)", "strong"),
    ("weak", "IMDb: 4.2/10 (480 votes)", "weak"),
    ("middling", "IMDb: 6.4/10 (2,345 votes)", ""),
    ("weak but a handful of votes", "IMDb: 3.9/10 (12 votes)", ""),
    ("strong but a handful of votes", "Rating: 9.0/10 (40 votes)", ""),
    ("no score line", "Plot: a quiet story.", ""),
], lambda f: sv.score_band(f)[0])

NONE = dict.fromkeys(("acclaim_line", "owner_record_line", "weak_reception_line",
                      "taste_line", "clashing_trait_line"), "none")
CLASH = {"taste_line": "tires of courtroom drama", "clashing_trait_line": "Themes: courtroom, family"}
THIN = """TITLE: Film B
OWNER: watched 1x, last Apr 2026, not completed
Notable: Awards: 1 nomination total
Ratings: RT: 67% | METACRITIC: 58
Genres: Musical
OWNER TASTE: tires of musicals."""
THIN_CLASH = {"taste_line": "tires of musicals", "clashing_trait_line": "Genres: Musical"}
NICHE = "TITLE: Series A\nIMDb: 6.8/10 (91 votes)\nOWNER TASTE: likes quiet slice of life."

check.table("the verdict", [
    ("all none on niche titles: the owner's call, never delete", NICHE, {}, "OWNER CALL"),
    ("a big prize keeps, even against a taste clash",
     FACTS.replace("2 nominations total", "Won 1 BAFTA Award. 3 wins & 5 nominations total"),
     {"acclaim_line": "Awards: Won 1 BAFTA Award. 3 wins & 5 nominations total", **CLASH}, "KEEP"),
    ("small prizes against a taste clash are the owner's call",
     FACTS.replace("2 nominations total", "3 wins & 5 nominations total"),
     {"acclaim_line": "Awards: 3 wins & 5 nominations total", **CLASH}, "OWNER CALL"),
    ("small prizes alone do not keep",
     FACTS.replace("2 nominations total", "3 wins & 5 nominations total"),
     {"acclaim_line": "Awards: 3 wins & 5 nominations total"}, "OWNER CALL"),
    ("a critic score next to small prizes still counts",
     THIN, {"acclaim_line": "RT: 67% | METACRITIC: 58"}, "KEEP"),
    ("a finished, rewatched title keeps", FACTS, {"owner_record_line": "watched 2x, last Mar 2025, completed"}, "KEEP"),
    ("a single nomination against a taste clash is the owner's call",
     THIN, {"acclaim_line": "Awards: 1 nomination total", **THIN_CLASH}, "OWNER CALL"),
    ("a single nomination does not keep either", THIN, {"acclaim_line": "Awards: 1 nomination total"}, "OWNER CALL"),
    ("a middling critic score against a clash is the owner's call",
     THIN, {"acclaim_line": "RT: 67% | METACRITIC: 58", **THIN_CLASH}, "OWNER CALL"),
    ("an unfinished watch against a clash is the owner's call",
     THIN, {"owner_record_line": "watched 1x, last Apr 2026, not completed", **THIN_CLASH}, "OWNER CALL"),
    ("'none have watched it' is no record", FACTS, {"owner_record_line": "none have watched it."}, "OWNER CALL"),
    ("the taste text alone does not delete", FACTS, CLASH, "OWNER CALL"),
    ("a clash with only one side quoted is no clash", FACTS, {"taste_line": "tires of courtroom drama"}, "OWNER CALL"),
    ("weak reception text deletes", FACTS, {"weak_reception_line": "Viewers call it slow and forgettable."}, "DELETE"),
    ("an invented award does not keep", FACTS, {"acclaim_line": "Best Picture winner",
     "weak_reception_line": "Viewers call it slow and forgettable."}, "DELETE"),
    ("a strong critic line keeps even when the signals call skipped it",
     "TITLE: Film C\n  Critics: Rotten Tomatoes 94%, Metacritic 72/100\nOWNER TASTE: tires of musicals.\nGenres: Musical",
     {"taste_line": "tires of musicals", "clashing_trait_line": "Genres: Musical"}, "KEEP"),
    ("a strong score alone keeps", "IMDb: 8.2/10 (5,000 votes)", {}, "KEEP"),
    ("a strong score against a clash is the owner's call",
     "IMDb: 8.2/10 (5,000 votes)\nOWNER TASTE: tires of musicals.\nGenres: Musical",
     {"taste_line": "tires of musicals", "clashing_trait_line": "Genres: Musical"}, "OWNER CALL"),
    ("a weak score with enough votes deletes", "IMDb: 4.0/10 (900 votes)", {}, "DELETE"),
], lambda facts, sig, want=None: sv.decide({**NONE, **sig}, facts)[0])

check.table("acclaim tiers", [
    ("a win without a name", "Awards: 1 win & 2 nominations total", False),
    ("many wins without a name", "Awards: 14 wins & 70 nominations total", False),
    ("a big prize won", "Awards: Won 2 BAFTA Awards. 9 wins & 20 nominations total", True),
    ("an Oscar won", "Won 1 Oscar. 3 wins total", True),
    ("a big prize on record", "On record: won Palme d'Or, César Award for Best Film", True),
    ("an animation prize", "Significance: It won the Cristal at the Annecy festival.", True),
    ("a big music prize", "On record: album Album T won Mercury Prize (2001)", True),
    ("only nominated for a big one", "Nominated for 1 BAFTA Award. 2 wins & 3 nominations total", False),
    ("nominated for a big one, won a small one",
     "Significance: It was nominated for a Golden Globe and won an audience award in Town A.", False),
    ("won a small one, nominated for a big one",
     "Significance: It won an audience award in Town A and was nominated for a Golden Globe.", False),
    ("a prize-winning film", "Significance: The Academy Award-winning film drew crowds.", True),
    ("an Oscar nomination", "Nominated for 1 Oscar. 3 nominations total", True),
    ("a high critic score", "RT: 91% | METACRITIC: 71", True),
    ("a high Metacritic", "METACRITIC: 80", True),
    ("the Critics line's spelling", "Critics: Rotten Tomatoes 91%, Metacritic 70/100", True),
    ("the Critics line, Metacritic only", "Critics: Metacritic 78/100", True),
    ("a middling Critics line", "Critics: Rotten Tomatoes 62%, Metacritic 55/100", False),
    ("one nomination", "Awards: 1 nomination total", False),
    ("middling scores", "RT: 80% | METACRITIC: 58", False),
], sv.acclaim_strong)
check.table("record tiers", [
    ("completed", "watched 1x, last Jul 2023, completed.", True),
    ("seen twice", "watched 2x, last Mar 2025", True),
    ("the owner said so", "enjoyed it (you said so in a chat, 04 Dec 2026)", True),
    ("not completed", "watched 1x, last Apr 2026, not completed.", False),
    ("a few episodes", "2 episodes played, last Jun 2025.", False),
], sv.record_strong)

block = sv.result_block("OWNER CALL", [], [])
check("an empty result says nothing decides it, naming nothing missing",
      "Nothing on record decides it" in block and "award" not in block.lower(), block)
v, keep, delete = sv.decide({**NONE, "weak_reception_line": "Viewers call it slow and forgettable."}, FACTS)
from src.services.verified_data import format_verified_block  # noqa: E402


def _notable(text):
    block = format_verified_block({"title": "Film A", "media_type": "movie", "extra_context": text})
    return next(ln for ln in block.splitlines() if "Notable:" in ln)


MARK = "(a count only, no big prize named)"
check.table("the data line says when prizes are only counted", [
    ("a bare count", "Awards: 2 wins & 5 nominations total", True),
    ("a count before other facts", "Awards: 1 win total | Box office: 3M", True),
    ("a big prize", "Awards: Won 1 Oscar. 3 wins total", False),
    ("a nomination for a big one", "Awards: Nominated for 1 BAFTA Award. 2 wins total", False),
    ("no prizes", "Box office: 3M", False),
], lambda t: MARK in _notable(t))
check("the mark stands with the count, not at the line's end",
      f"1 win total {MARK} | Box office" in _notable("Awards: 1 win total | Box office: 3M"))
small = sv.small_prizes("Awards: 2 wins & 5 nominations total | METACRITIC: 46")
check("only the count is a small prize, a review score is not",
      small == "Awards: 2 wins & 5 nominations total", small)
said = sv.result_block("OWNER CALL", [], [], small)
check("small prizes are listed apart, as no proof of quality",
      "Small prizes only" in said and "On record for keeping" not in said
      and "Nothing on record" not in said and "Small prizes only" in sv.carried_block(said), said)
check("the result lists the quoted lines and the VERDICT line",
      "VERDICT: DELETE" in sv.result_block(v, keep, delete)
      and "slow and forgettable" in sv.result_block(v, keep, delete))


def _framed(result: str) -> str:
    return prompts.reconsider_frame(sv.verdict_of(result), result)


framed = _framed(block)
check("with a result the weighing steps give way to explaining it",
      "EVIDENCE BOTH WAYS" not in framed and "4. VERDICT" not in framed
      and framed.endswith(block) and "UNVERIFIED TESTIMONY" in framed)
kept = _framed(sv.result_block("KEEP", ["Won 1 Oscar"], []))
check("a KEEP asks for no confession: a mistake only where the proposal said something false",
      "CLAIM CHECK" not in kept and "name what the proposal missed" not in kept
      and "only if the proposal stated something the verified data contradicts" in kept, kept)
gone = _framed(sv.result_block("DELETE", [], ["Metacritic 31/100"]))
check("a DELETE asks for a point for the title only where the data holds one",
      "Against that:" not in gone and "only if the data holds one" in gone, gone)
check("every answer goes beyond the card, and is shorter where little is known",
      all("more than the card" in f and "name what is missing" in f for f in (framed, kept, gone)))
check("storage space is no reason, for no verdict",
      all("storage space" in f and "neither for keeping nor for deleting" in f for f in (framed, kept, gone)))
check("the owner may be told that the title was looked at again",
      all("Never mention data, a scan, a re-evaluation" not in f for f in (framed, kept, gone)))
check("the verdict stands: the owner's own viewing counts for the decision, not for the result",
      "they change the" not in framed and "the SCAN RESULT stays as it is" in framed)

# A second Reconsider: code says what is new, the model never compares.
_old = sv.result_block("OWNER CALL", ["Critics: Metacritic 70/100"], [])
check.table("what is new since the last check", [
    ("the same lines", _old, _old, ""),
    ("a longer quote of the same line is not new", _old,
     sv.result_block("OWNER CALL", ["Critics: Metacritic 70/100, Rotten Tomatoes 74%"], []), ""),
    ("another verdict", _old, sv.result_block("DELETE", [], ["Metacritic 31/100"]),
     "the result was OWNER CALL and is DELETE now; on record now: Metacritic 31/100"),
    ("a new line", _old, sv.result_block("OWNER CALL", ["Critics: Metacritic 70/100"], ["panned as dull"]),
     "on record now: panned as dull"),
    ("nothing stored from the last one", "", _old, None),
], sv.what_is_new)

for verdict, says in (("KEEP", "TAKES BACK your deletion proposal"),
                      ("OWNER CALL", "no longer stands as a verdict"),
                      ("DELETE", "CONFIRMS your deletion proposal")):
    text = _framed(sv.result_block(verdict, ["Awards: 2 wins"], ["Metacritic 40"]))
    check(f"{verdict}: the turn is told what the result means for its own proposal", says in text)
    check(f"{verdict}: nothing asks the turn to judge the proposal again",
          "still holds" not in text and "CONFIRM it" not in text and "REVISE it" not in text)

carried = sv.carried_block(sv.result_block(v, keep, delete))
check("the carried result keeps the verdict and its lines, not the one-turn instruction",
      "VERDICT: DELETE" in carried and "slow and forgettable" in carried
      and "Speak to the owner" not in carried and "OWNER CALL when it points both ways" in carried)
check("...and nothing stored carries nothing", sv.carried_block("") == "" and sv.carried_block(None) == "")

# ── Hardening (outside review 2026-12): where each quote may stand ──────────
FENCED = ("TITLE: Film D\nIMDb: 6.1/10 (3,000 votes)\n"
          "<<<UNTRUSTED_SOURCE:wikipedia>>>\nThe hero won the championship and the story "
          "was panned as dull by the town paper.\n<<<END_UNTRUSTED_SOURCE>>>\n"
          "  Director note: The director won a festival prize for an earlier film.\n"
          "  Themes: sports, rivalry\n"
          "OWNER TASTE: tires of sports dramas.")
SPORTS = {"taste_line": "tires of sports dramas", "clashing_trait_line": "Themes: sports, rivalry"}
check.table("a quote only counts where that kind of line stands", [
    ("a plot that says 'won' is no award: thin, not strong",
     FENCED, {"acclaim_line": "The hero won the championship", **SPORTS}, "OWNER CALL"),
    ("a director note's prize is no award for this title",
     FENCED, {"acclaim_line": "The director won a festival prize for an earlier film.", **SPORTS},
     "OWNER CALL"),
    ("weak reception from third-party prose does not vote it out",
     FENCED, {"weak_reception_line": "was panned as dull by the town paper"}, "OWNER CALL"),
    ("the taste side must come from the OWNER TASTE line",
     FENCED, {"taste_line": "Themes: sports, rivalry", "clashing_trait_line": "Themes: sports, rivalry"},
     "OWNER CALL"),
    ("the trait side may not be the taste line itself",
     FENCED, {"taste_line": "tires of sports dramas", "clashing_trait_line": "tires of sports dramas"},
     "OWNER CALL"),
    ("the taste text stops a thin keep",
     FENCED.replace("6.1/10", "8.1/10"), SPORTS, "OWNER CALL"),
], lambda facts, sig, want=None: sv.decide({**NONE, **sig}, facts)[0])

HOUSE = ("TITLE: Series B\nOWNER: not watched by the owner.\n"
         "OWNER FEEDBACK (chat): never gets old, I rewatch it every winter (you said so in a chat)\n"
         "OTHER HOUSEHOLD USERS:\n  Member B: watched 3x, completed.\n"
         "IMDb: 6.0/10 (800 votes)")
check.table("a negated part drops only itself", [
    ("the owner's 'not watched' next to a member who finished it",
     {"owner_record_line": "not watched by the owner."}, "OWNER CALL"),
    ("a member's record after a negated line still keeps",
     {"owner_record_line": "OTHER HOUSEHOLD USERS:\n  Member B: watched 3x, completed."}, "KEEP"),
    ("'never gets old' is praise, not a negation",
     {"owner_record_line": "never gets old, I rewatch it every winter (you said so in a chat)"}, "KEEP"),
], lambda sig, want=None: sv.decide({**NONE, **sig}, HOUSE)[0])
check("a quote holding both parts keeps the member's",
      sv._drop_negated("not watched by the owner.\n  Member B: watched 3x, completed.")
      == "Member B: watched 3x, completed.")

check.table("the score band reads the best-voted line", [
    ("a thin line first does not hide a strong IMDb", "Rating: 6.0/10 (40 votes)\nIMDb: 8.3/10 (20,000 votes)", "strong"),
    ("a thin line first does not hide a weak IMDb", "Rating: 7.9/10 (12 votes)\nIMDb: 4.1/10 (2,000 votes)", "weak"),
    ("the better-voted source wins a disagreement", "IMDb: 8.0/10 (90,000 votes)\nRating: 4.0/10 (300 votes)", "strong"),
], lambda f: sv.score_band(f)[0])

check.table("Oscar nominations in their common spellings", [
    ("OMDb's count", "Nominated for 2 Oscars. 5 wins total", True),
    ("an Oscar", "Significance: nominated for an Oscar for its score", True),
    ("the Academy Award", "Significance: nominated for the Academy Award for Best Picture", True),
    ("Academy Awards in words", "nominated for two Academy Awards", True),
    ("Oscar-nominated", "an Oscar-nominated screenplay", True),
    ("another prize", "nominated for a Golden Globe", False),
], sv.acclaim_strong)


# ── Fail-closed and the judge's context ────────────────────────────────────
import asyncio  # noqa: E402
import types  # noqa: E402
from datetime import datetime  # noqa: E402

from src.services import deletion_candidates as dc  # noqa: E402
from src.services import pillars  # noqa: E402


def _proposal(**kw):
    base = dict(id=7, user_id=1, title="Film E", category="movie", service="radarr",
                media_id="42", tmdb_id=900001, tvdb_id=None, genres="Drama",
                synopsis="A quiet story.", added_at=datetime(2025, 3, 1))
    return types.SimpleNamespace(**{**base, **kw})


_listing = {"items": [{"service": "radarr", "arr_id": 42, "title": "Film E", "year": 2011,
                       "imdb_id": "tt0000042", "overview": "The arr's overview.",
                       "plex_rating_key": "radarr:42", "genres": "Drama, Crime"}]}


async def _fake_fetch(category=None):
    if isinstance(_listing["items"], Exception):
        raise _listing["items"]
    return _listing["items"]
_saved = (dc.fetch_arr_candidates, pillars.build_evidence, sv.scan_signals)
dc.fetch_arr_candidates = _fake_fetch
try:
    it = asyncio.run(sv.judge_item(_proposal()))
    check("Reconsider reads the judge's item: year, imdb id, arr overview, key",
          it["year"] == 2011 and it["imdb_id"] == "tt0000042"
          and it["overview"] == "The arr's overview." and it["plex_rating_key"] == "radarr:42"
          and it["tmdb_id"] == 900001 and it["added"] == "2025-03-01T00:00:00", it)
    _listing["items"] = RuntimeError("arr down")
    it = asyncio.run(sv.judge_item(_proposal()))
    check("...an unreachable arr still leaves the proposal's own fields",
          it["plex_rating_key"] == "radarr:42" and it["overview"] == "A quiet story."
          and it["tmdb_id"] == 900001 and "year" not in it, it)
    it = asyncio.run(sv.judge_item(_proposal(service="plex", media_id="555", category="music")))
    check("...a media-server music proposal keys on the server's own key",
          it["plex_rating_key"] == "555", it)

    async def _ev(item, user_id, category, db=None, host=None):
        return {"facts": "TITLE: Film E\nIMDb: 8.4/10 (50,000 votes)"}
    pillars.build_evidence = _ev

    async def _sig_timeout(facts, host=None):
        raise sv.ScanFailed(sv._reason(TimeoutError()))
    sv.scan_signals = _sig_timeout
    out = asyncio.run(sv.scan_result(_proposal()))
    check("a failed signals call gives no verdict, and says why",
          "DID NOT RUN" in out and "did not answer in time" in out
          and not sv.is_verdict(out) and "VERDICT: KEEP" not in out, out)

    async def _ev_boom(*a, **k):
        raise RuntimeError("evidence broke")
    pillars.build_evidence = _ev_boom
    out = asyncio.run(sv.scan_result(_proposal()))
    check("...so does a broken evidence build", "DID NOT RUN" in out and not sv.is_verdict(out), out)

    pillars.build_evidence = _ev

    async def _sig_ok(facts, host=None):
        return dict(NONE)
    sv.scan_signals = _sig_ok
    out = asyncio.run(sv.scan_result(_proposal()))
    check("a check that ran gives its verdict", sv.is_verdict(out) and "VERDICT: KEEP" in out, out)

    # The live turn sees the check as a step: run, then done or why it failed.
    from src.services import turn_progress

    def _steps(sig):
        sv.scan_signals = sig

        async def run():
            tp = turn_progress.TurnProgress(say=lambda k, **v: f"{k}|{v.get('reason', '')}")
            tok = turn_progress.current.set(tp)
            try:
                await sv.scan_result(_proposal())
            finally:
                turn_progress.current.reset(tok)
            return [tp.queue.get_nowait() for _ in range(tp.queue.qsize())]
        return asyncio.run(run())
    ok = _steps(_sig_ok)
    check("the check reports itself as a running step, then done",
          [(f["step"], f["state"]) for f in ok] == [("scan", "run"), ("scan", "done")], ok)
    bad = _steps(_sig_timeout)
    check("...and a failed one names its reason in the user's words",
          bad[-1]["state"] == "fail"
          and bad[-1]["status"] == "chat.status.scan_failed|chat.scan_reason.timeout|", bad)
finally:
    dc.fetch_arr_candidates, pillars.build_evidence, sv.scan_signals = _saved


from src.services import turn_progress as _tpm  # noqa: E402
check("outside a turn a step report does nothing", _tpm.step("scan", "run", "x") is None)
_tp = _tpm.TurnProgress(say=lambda k, **v: k)
check("a frame carries step, state, words and time; machine numbers only with the dev switch",
      set(_tp.frame("read", "run", "r", prompt_tokens=5)) == {"step", "state", "status", "t"}
      and _tpm.TurnProgress(say=str, dev=True).frame("read", "run", "r", prompt_tokens=5)["dev"]
      == {"prompt_tokens": 5})
check("red is the GPU on this prompt: reading and writing only", _tpm.GPU_STEPS == ("read", "write"))

# ── answers and wording that must not pass as signals ───────────────────────
check("'never completed' and 'not yet completed' are no finished record",
      not sv.record_strong("Owner: never completed") and not sv.record_strong("not yet completed")
      and sv.record_strong("Owner: completed in 2024"))
check("'no Oscar nominations' is no nomination",
      not prizes.OSCAR_NOM.search("Notable: no Oscar nominations")
      and prizes.OSCAR_NOM.search("Notable: two Oscar nominations"))


def _answer(content):
    async def fake_post(url, payload, read_timeout=None):
        return {"message": {"content": content}}
    return fake_post


import asyncio  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import src.services.llm_errors as _le  # noqa: E402

_real_post, _real_payload = _le.post_chat, sv.curator_payload
sv.curator_payload = lambda *a, **k: {}
try:
    for label, content in (("an empty answer", ""), ("broken JSON", "{\"acclaim_line\": "),
                           ("an empty object", "{}")):
        _le.post_chat = _answer(content)
        try:
            asyncio.run(sv.scan_signals("Critics: fine", host=SimpleNamespace(url="http://x.test")))
            got = None
        except sv.ScanFailed as e:
            got = str(e)
        check(f"{label} from the model fails the scan as unreadable", got == "unreadable", got)
finally:
    _le.post_chat, sv.curator_payload = _real_post, _real_payload

check.done()
