"""The owner's own words in the Reconsider verdict.

The automatic taste text was as good as chance as a reason to delete, so it
no longer decides alone. What the owner said about another title counts when
it names the same thing this title has: with nothing for keeping it is
DELETE, and the curator quotes it. Comments are quoted, memories are told as
memories.

    python tests/test_owner_said.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import types
from datetime import datetime

conn = app_db()
from src.database.models import DeletionProposal, EpisodicMemory, User  # noqa: E402
from src.services import owner_said as os_  # noqa: E402
from src.services import pillars, scan_verdict as sv  # noqa: E402
from src.prompts.deletion import reconsider_frame  # noqa: E402

# ── which statements are read ───────────────────────────────────────────────
VEC = {"near": [1.0, 0.0, 0.0], "mid": [0.8, 0.6, 0.0], "far": [0.0, 0.0, 1.0]}


def memory(content, vec="near", cat="movie", mtype="feedback", at=datetime(2026, 5, 4), uid=1, **meta):
    meta = {"source": "deletion_comment", **meta}
    return EpisodicMemory(user_id=uid, memory_type=mtype, content=content, media_category=cat,
                          embedding_json=json.dumps(VEC[vec]), created_at=at, importance=0.8,
                          metadata_json=json.dumps(meta))


def deleted(title, reason):
    return f"The user agreed to delete '{title}'. Reason: {reason}"


with conn.get_db_session() as db:
    db.add_all([User(id=1, plex_user_id="p1", plex_username="owner", is_admin=True),
                User(id=2, plex_user_id="p2", plex_username="member")])
    db.flush()
    db.add_all([
        DeletionProposal(user_id=1, media_id="1", title="Film B", service="radarr", category="movie",
                         status="deleted", user_comment="Deleted: too many courtroom films here"),
        DeletionProposal(user_id=1, media_id="2", title="Film C", service="radarr", category="movie",
                         status="deleted", user_comment="ist mir zu langsam"),
    ])
    db.add_all([
        memory(deleted("Film B", "too many courtroom films here"), title="Film B"),
        memory(deleted("Film C", "The film is too slow for the user"), "mid", title="Film C"),
        memory("The user enjoys heist films with a clever crew", "mid", mtype="preference", source="chat"),
        memory(deleted("Film D", "deleted via the discussion"), title="Film D"),
        memory(deleted("Film A", "no interest in this one at all"), title="Film A"),
        memory(deleted("Film E", "an old opinion that changed"), title="Film E", superseded_by=9),
        memory(deleted("Series B", "too many courtroom shows as well"), cat="show", title="Series B"),
        memory(deleted("Film F", "a member's own words"), uid=2, title="Film F"),
        memory("Asked about the ending of a film", mtype="feedback", source="chat"),
    ])
    db.commit()


async def _title_vectors(texts, **kw):
    return [[1.0, 0.0, 0.0] for _ in texts]
os_.title_vectors = _title_vectors
ITEM = {"title": "Film A (2019)", "genres": "Drama", "overview": "A trial."}
got = asyncio.run(os_.statements(1, ITEM, "movie"))
check("the owner's statements on other titles of the category, nearest first",
      [s.about for s in got] == ["Film B", "Film C", ""], got)
check("a comment kept word for word is a quote, a summed-up one and a memory are not",
      [s.quote for s in got] == [True, False, False], got)
check("a statement reads with its date, title and words",
      got[0].line == "2026-05-04: Deleted 'Film B': too many courtroom films here", got[0].line)
check("a member's statements are the member's",
      [s.about for s in asyncio.run(os_.statements(2, ITEM, "movie"))] == ["Film F"])


async def _no_vectors(texts, **kw):
    return [None for _ in texts]
os_.title_vectors = _no_vectors
check("without the embedder there are none", asyncio.run(os_.statements(1, ITEM, "movie")) == [])

# ── which of them count ─────────────────────────────────────────────────────
FACTS = ("TITLE: Film A (2019) - movie, Drama\nIMDb: 6.4/10 (2,345 votes)\n"
         "  Themes: courtroom, family\nOWNER TASTE: tires of courtroom drama.")
AGAINST = {"said_against_line": "too many courtroom films here", "against_trait_line": "Themes: courtroom, family"}
FOR = {"said_for_line": "enjoys heist films", "for_trait_line": "Themes: courtroom, family"}
NO = dict.fromkeys(os_.FIELDS, "none")


def match(**sig):
    against, liked = sv.matched({**NO, **sig}, got, FACTS)
    return (against.about if against else None, bool(liked))


check.table("a statement counts with both sides quoted", [
    ("both", AGAINST, ("Film B", False)),
    ("the whole line quoted", {**AGAINST, "said_against_line": got[0].line}, ("Film B", False)),
    ("no trait of this title", {**AGAINST, "against_trait_line": "none"}, (None, False)),
    ("an invented trait", {**AGAINST, "against_trait_line": "Themes: heist, crew"}, (None, False)),
    ("invented words", {**AGAINST, "said_against_line": "hates every trial ever filmed"}, (None, False)),
    ("only the other title's name", {**AGAINST, "said_against_line": "Deleted 'Film B'"}, (None, False)),
    ("the taste line is no trait", {**AGAINST, "against_trait_line": "tires of courtroom drama"}, (None, False)),
    ("a liking", FOR, (None, True)),
    ("a score is no trait", {**AGAINST, "against_trait_line": "IMDb: 6.4/10 (2,345 votes)"}, (None, False)),
], lambda sig, want=None: match(**sig))

# ── the verdict ─────────────────────────────────────────────────────────────
NONE = dict.fromkeys(("acclaim_line", "owner_record_line", "weak_reception_line",
                      "taste_line", "clashing_trait_line"), "none")
CLASH = {"taste_line": "tires of courtroom drama", "clashing_trait_line": "Themes: courtroom, family"}
STRONG = "IMDb: 8.2/10 (5,000 votes)\n"
PRIZE = "Notable: Awards: Won 1 BAFTA Award. 3 wins total\n"
SMALL = "Notable: Awards: 1 win total\n"
check.table("the verdict", [
    ("the taste text alone is the owner's call", "", CLASH, False, False, "OWNER CALL"),
    ("the owner's words against it, nothing for it", "", {}, True, False, "DELETE"),
    ("a summed-up memory against it does not delete", "", {}, "memory", False, "OWNER CALL"),
    ("... but stops a strong score", STRONG, {}, "memory", False, "OWNER CALL"),
    ("the owner's words both ways", "", {}, True, True, "OWNER CALL"),
    ("a liking alone keeps nothing", "", {}, False, True, "OWNER CALL"),
    ("a liking stops a weak score", "IMDb: 4.0/10 (900 votes)\n", {}, False, True, "OWNER CALL"),
    ("a strong score against the owner's words", STRONG, {}, True, False, "OWNER CALL"),
    ("a small prize against the owner's words", SMALL, {"acclaim_line": "Awards: 1 win total"}, True, False,
     "OWNER CALL"),
    ("a big prize still keeps", PRIZE, {}, True, False, "KEEP"),
    ("a strong score against the taste text", STRONG, CLASH, False, False, "OWNER CALL"),
    ("a strong score alone", STRONG, {}, False, False, "KEEP"),
], lambda extra, sig, against, liked, want=None: sv.decide(
    {**NONE, **sig}, (extra + FACTS).replace("IMDb: 6.4/10 (2,345 votes)\n", "") if "IMDb" in extra else extra + FACTS,
    {True: got[0], "memory": got[2]}.get(against), liked)[0])
check("the taste text is no listed reason", sv.decide({**NONE, **CLASH}, FACTS)[2] == [])

# ── what the curator is told ────────────────────────────────────────────────
quote, note = got[0], got[2]
block = sv.result_block("DELETE", [], [], against=quote)
check("a comment is quoted with date and title",
      'The owner wrote on 2026-05-04 about Film B: "too many courtroom films here"' in block, block)
check("a DELETE that rests on the comment alone has to name it",
      "leave it out" not in block and "rests on" in block
      and "leave it out" in sv.result_block("DELETE", [], ["Metacritic 31/100"], against=quote), block)
check("a memory is told as one", "you once told me" in sv.result_block("OWNER CALL", [], [], liked=note)
      and '"The user enjoys' not in sv.result_block("OWNER CALL", [], [], liked=note))
check("later turns still know the owner's words", "courtroom films here" in sv.carried_block(block))
check("no words, no line about them", "owner wrote" not in sv.result_block("OWNER CALL", [], []))
call = reconsider_frame("OWNER CALL", sv.result_block("OWNER CALL", ["Critics: Metacritic 70/100"], ["Metacritic 40"]))
check("at the owner's call the points come before the view",
      call.index("speaks against the title") < call.index("speaks for it") < call.index('"I would delete it"'))
check("only the last paragraph holds the view", call.count("I would keep it") == 1 and "never both" in call)
check("scores and popularity never carry the view alone",
      "ratings, prizes, charts" in call.lower() and "never carry it alone" in call)
check("DELETE and KEEP leave no choice of side",
      '"I would keep it"' not in reconsider_frame(sv.verdict_of(block), block)
      and '"I would delete it"' not in reconsider_frame("KEEP", sv.result_block("KEEP", ["Won 1 Oscar"], [])))

# ── the whole check ─────────────────────────────────────────────────────────
asked = []


async def _ev(item, user_id, category, db=None, host=None):
    return {"facts": state["facts"]}


async def _none(facts, host=None):
    return dict(NONE)


async def _statements(user_id, item, category):
    return list(got)


async def _fields(facts, said, host=None):
    asked.append([s.about for s in said])
    if isinstance(state["said"], Exception):
        raise state["said"]
    return {**NO, **state["said"]}


async def _item(proposal):
    return dict(ITEM)

pillars.build_evidence, sv.scan_signals, sv.judge_item = _ev, _none, _item
sv.owner_said.statements, sv.said_signals = _statements, _fields
PROPOSAL = types.SimpleNamespace(id=7, user_id=1, title="Film A", category="movie")


def scan(facts, said):
    state.update(facts=facts, said=said)
    asked.clear()
    return asyncio.run(sv.scan_result(PROPOSAL))


state: dict = {}
out = scan(FACTS, AGAINST)
check("the check reads the owner's words", "VERDICT: DELETE" in out and "too many courtroom films here" in out, out)
out = scan(PRIZE + FACTS, AGAINST)
check("a title a big prize keeps is not asked about", "VERDICT: KEEP" in out and asked == [], out)
out = scan(FACTS, sv.ScanFailed("timeout"))
check("without an answer the verdict stands on the data", "VERDICT: OWNER CALL" in out, out)

check.done()
