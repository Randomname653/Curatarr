"""Reconsider decides a card's label with the scan's own rule (title_rank).

The judge's verdict stored on the card is used again, the evidence is read
anew: the same data gives the same label, and another label names what changed.
"""
from _harness import check  # noqa: I001 - first: temp stores

from src.prompts import deletion as prompts
from src.services import prizes, scan_verdict as sv, title_rank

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

block = sv.result_block("OWNER CALL", [], [])
check("an empty result says nothing decides it, naming nothing missing",
      "Nothing on record decides it" in block and "award" not in block.lower(), block)
v, keep, delete = "DELETE", [], ["IMDb 4/10 (bad for films, whose median is 6.4)"]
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
check("a result stored with small prizes still reads in later turns",
      "Small prizes only" in sv.carried_block("VERDICT: OWNER CALL\n" + prompts.SMALL_PRIZES + "2 wins")
      )
check("the result lists the quoted lines and the VERDICT line",
      "VERDICT: DELETE" in sv.result_block(v, keep, delete)
      and "IMDb 4/10" in sv.result_block(v, keep, delete))


def _framed(result: str) -> str:
    return prompts.reconsider_frame(sv.verdict_of(result), result)


framed = _framed(block)
check("with a result the weighing steps give way to explaining it",
      "EVIDENCE BOTH WAYS" not in framed and "4. VERDICT" not in framed
      and framed.endswith(block))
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
check("the verdict stands in this turn and is carried into the next ones",
      "The verdict stands" in framed and "stays as it was" in sv.carried_block(block))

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
                      ("OWNER CALL", "The decision is the owner's"),
                      ("DELETE", "CONFIRMS your deletion proposal")):
    text = _framed(sv.result_block(verdict, ["Awards: 2 wins"], ["Metacritic 40"]))
    check(f"{verdict}: the turn is told what the result means for its own proposal", says in text)
    check(f"{verdict}: nothing asks the turn to judge the proposal again",
          "still holds" not in text and "CONFIRM it" not in text and "REVISE it" not in text)

carried = sv.carried_block(sv.result_block(v, keep, delete))
check("the carried result keeps the verdict and its lines, not the one-turn instruction",
      "VERDICT: DELETE" in carried and "IMDb 4/10" in carried
      and "Speak to the owner" not in carried and "OWNER CALL when it points both ways" in carried)
check("...and nothing stored carries nothing", sv.carried_block("") == "" and sv.carried_block(None) == "")

# ── Fail-closed and the judge's context ────────────────────────────────────
import asyncio  # noqa: E402
import json  # noqa: E402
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
_saved = (dc.fetch_arr_candidates, pillars.build_evidence, sv._owner_words)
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

    async def _no_words(*a):
        return None, None
    sv._owner_words = _no_words
    flags: dict = {}

    async def _ev(item, user_id, category, db=None, host=None):
        return {"facts": "TITLE: Film E", "flags": dict(flags)}
    pillars.build_evidence = _ev

    def rank(**vd):
        return title_rank.standing({"year": 2011, "media_type": "movie", **vd}, "movie")

    def imdb(rating):
        return {"imdb_score": {"rating": rating, "votes": 9000}}

    def card(judge, **now):
        """A card as the scan stores it for these flags."""
        d = title_rank.label(judge, now)
        factors = {"total": 50, "factors": [], "ruling": title_rank.ruling(judge, now)}
        return _proposal(stagnant=d.label == "OWNER CALL", score_factors=json.dumps(factors)), d.label

    def scanned(p, **now):
        flags.clear()
        flags.update(now)
        return asyncio.run(sv.scan_result(p))

    WEAK, FAIR, PRIZED = rank(**imdb(5.9)), rank(**imdb(7.1)), rank(wikidata={"awards": ["Golden Lion"]})
    for name, judge, now in (
            ("a cut with no rating above average", "CUT", {"standing": WEAK}),
            ("a cut a rating speaks against", "CUT", {"standing": FAIR}),
            ("a cut without ratings", "CUT", {"standing": rank()}),
            ("a merely fine title", "STAGNANT", {"standing": WEAK}),
            ("a cut the owner finished", "CUT", {"standing": WEAK, "owner_for": "watched it to the end"})):
        p, label = card(judge, **now)
        out = scanned(p, **now)
        check(f"{name}: unchanged data gives the card's own label",
              sv.verdict_of(out) == label and prompts.CHANGED not in out, out)
        check("...and says what decides it", prompts.WHY in out, out)
    BAD = rank(**imdb(3.1))
    p, label = card("STAGNANT", standing=BAD)
    out = scanned(p, standing=BAD)
    check("a merely fine title with bad scores goes for the scores, not for the owner's taste",
          label == sv.verdict_of(out) == "DELETE" and prompts.WHY + prompts.WHY_LABEL["bad_scores"] in out, out)
    p, _ = card("CUT", standing=WEAK)
    out = scanned(p, standing=FAIR)
    check("new data may change the label, and the turn is told which",
          sv.verdict_of(out) == "OWNER CALL" and prompts.CHANGED + "the card said DELETE, now it is OWNER CALL" in out
          and "on record now: IMDb 7.1/10" in out and "no longer on record: IMDb 5.9/10" in out, out)
    out = scanned(p, standing=WEAK, household_claim="Member A")
    check("a member who watched it since keeps it",
          sv.verdict_of(out) == "KEEP" and "on record now: Household: Member A" in out, out)
    check("the highest prize keeps", sv.verdict_of(scanned(p, standing=PRIZED)) == "KEEP")
    low = _proposal(stagnant=True, score_factors=json.dumps(
        {"factors": [], "ruling": {"judge": "HARD_KEEP", "owner_low": True, "keep": [], "against": []}}))
    check("an artist the owner rated down stays the owner's call, prize or not",
          sv.verdict_of(scanned(low, standing=PRIZED)) == "OWNER CALL")

    # A card from before the shared rule: no ruling stored.
    old = _proposal(stagnant=False, score_factors=json.dumps({"factors": []}))
    out = scanned(old, standing=FAIR)
    check("an older card: another label is no change of the title, and says so",
          sv.verdict_of(out) == "OWNER CALL" and prompts.OLDER_CARD in out, out)
    check.table("the judge's verdict behind an older card", [
        ("a cut", False, None, "CUT"), ("merely fine", True, None, "STAGNANT"),
        ("a cut a guard held back", True, "household_floor", "CUT"),
    ], lambda stagnant, guard: sv._judge_said(_proposal(
        stagnant=stagnant, score_factors=json.dumps({"factors": [], **({"guard": guard} if guard else {})})), {}))
    check("a card with unreadable factors is an older one",
          sv.card_ruling(_proposal(score_factors="{", stagnant=True)) == ("OWNER CALL", {}))

    for flag, words in (("evidence_mismatched", "another work"), ("household_unknown", "could not be read"),
                        ("owner_watch_unknown", "could not be read")):
        out = scanned(p, standing=WEAK, **{flag: True})
        check(f"{flag}: no verdict, and the turn says why",
              "DID NOT RUN" in out and words in out and not sv.is_verdict(out), out)

    async def _ev_slow(*a, **k):
        raise TimeoutError()

    async def _ev_boom(*a, **k):
        raise RuntimeError("evidence broke")
    pillars.build_evidence = _ev_boom
    out = asyncio.run(sv.scan_result(_proposal()))
    check("a broken evidence build gives no verdict", "DID NOT RUN" in out and not sv.is_verdict(out), out)

    # The live turn sees the check as a step: run, then done or why it failed.
    from src.services import turn_progress

    def _steps(evidence):
        pillars.build_evidence = evidence

        async def run():
            tp = turn_progress.TurnProgress(say=lambda k, **v: f"{k}|{v.get('reason', '')}")
            tok = turn_progress.current.set(tp)
            try:
                await sv.scan_result(_proposal())
            finally:
                turn_progress.current.reset(tok)
            return [tp.queue.get_nowait() for _ in range(tp.queue.qsize())]
        return asyncio.run(run())
    flags.clear()
    ok = _steps(_ev)
    check("the check reports itself as a running step, then done",
          [(f["step"], f["state"]) for f in ok] == [("scan", "run"), ("scan", "done")], ok)
    bad = _steps(_ev_slow)
    check("...and a failed one names its reason in the user's words",
          bad[-1]["state"] == "fail"
          and bad[-1]["status"] == "chat.status.scan_failed|chat.scan_reason.timeout|", bad)
finally:
    dc.fetch_arr_candidates, pillars.build_evidence, sv._owner_words = _saved


from src.services import turn_progress as _tpm  # noqa: E402
check("outside a turn a step report does nothing", _tpm.step("scan", "run", "x") is None)
_tp = _tpm.TurnProgress(say=lambda k, **v: k)
check("a frame carries step, state, words and time; machine numbers only with the dev switch",
      set(_tp.frame("read", "run", "r", prompt_tokens=5)) == {"step", "state", "status", "t"}
      and _tpm.TurnProgress(say=str, dev=True).frame("read", "run", "r", prompt_tokens=5)["dev"]
      == {"prompt_tokens": 5})
check("red is the GPU on this prompt: reading and writing only", _tpm.GPU_STEPS == ("read", "write"))

# ── answers and wording that must not pass as signals ───────────────────────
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
    for label, content in (("an empty answer", ""), ("broken JSON", "{\"said_for_line\": "),
                           ("an empty object", "{}")):
        _le.post_chat = _answer(content)
        try:
            asyncio.run(sv.said_signals("Critics: fine", [], host=SimpleNamespace(url="http://x.test")))
            got = None
        except sv.ScanFailed as e:
            got = str(e)
        check(f"{label} from the model fails the scan as unreadable", got == "unreadable", got)
finally:
    _le.post_chat, sv.curator_payload = _real_post, _real_payload

check.done()
