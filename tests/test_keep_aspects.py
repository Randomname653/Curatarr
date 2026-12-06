"""Keep and delete reasons as typed aspects, Phase A (shadow only).

The night job reads keep-memories, delete reasons and deletion debates,
asks the curator model for the reasons, checks them and stores aspects; the
deletion scan logs what they would match. Nothing is scored yet. The check
covers what the curator model got wrong on real statements (2026-12-02):
empty values, quality words as reasons, "lacks X" turned into a drop of X,
two names in one person, a role instead of a name.

    python tests/test_keep_aspects.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json

conn = app_db()

import src.services.curator_principles as cp  # noqa: E402
import src.services.keep_aspects as ka  # noqa: E402
from src.database.models import (ConversationMessage, CuratorResolutionLog, EpisodicMemory,  # noqa: E402
                                 KeepAspect, MediaCredit, MediaWork, User)

run = asyncio.run


def asp(kind, value, scope="general", polarity="keep", intensity="clear", qualifier=""):
    return {"kind": kind, "value": value, "scope": scope, "polarity": polarity,
            "intensity": intensity, "qualifier": qualifier}


# ── the check ───────────────────────────────────────────────────────────────
print("checking the model's answer")
v = ka.validate({"aspects": [asp("franchise", ""), asp("style", "well made"),
                             asp("style", "high quality"), asp("style", "satirical dark humour")]}, "x")
check("an empty value is dropped", all(a["value"] for a in v))
check("a quality word is no general reason: it stays with its title",
      [a["kind"] for a in v if a["value"] in ("well made", "high quality")] == ["title", "title"])
check("a real style stays general", any(a["value"] == "satirical dark humour" and a["scope"] == "general" for a in v))

v = ka.validate({"aspects": [asp("theme", "gore", polarity="drop")]},
                "Keeping it: no gore at all, which I appreciate")
check("a drop of what the owner is glad to miss stays a drop (the prompt decides, not a regex)",
      v and v[0]["polarity"] == "drop")
v = ka.validate({"aspects": [asp("theme", "suspense", polarity="keep")]},
                "The user finds it lacking suspense from start to end")
check("...and a keep of what the owner misses stays a keep", v and v[0]["polarity"] == "keep")
check("the prompt defines polarity by the aspect, not by the title's fate, and keeps absence out of the value",
      "media WITH this aspect" in ka.SYSTEM and "never its absence" in ka.SYSTEM)
v = ka.validate({"aspects": [asp("theme", "depth"), asp("style", "substance")]}, "Lacks depth and substance")
check("'depth' and 'substance' alone are quality words, not general reasons",
      all(a["scope"] == "this_title" for a in v))
v = ka.validate({"aspects": [asp("theme", "courtroom melodrama", polarity="drop")]},
                "endless courtroom melodrama, I agree")
check("...a plain drop stays a drop", v and v[0]["polarity"] == "drop")

v = ka.validate({"aspects": [asp("person", "Ann Example and Bo Sample"), asp("person", "lead actor"),
                             asp("person", "the main cast")]}, "x")
check("two names are two people", sorted(a["value"] for a in v) == ["Ann Example", "Bo Sample"])
check("a role without a name is no person", not any("actor" in a["value"] or "cast" in a["value"] for a in v))

v = ka.validate({"aspects": [asp("franchise", "Starfall", scope="this_title"),
                             asp("genre", "comedy", intensity="strongly", scope="this title"),
                             asp("genre", "Comedy", intensity="mild")]}, "x")
check("a franchise reaches its franchise, not only the title",
      any(a["kind"] == "franchise" and a["scope"] == "franchise" for a in v))
check("loose labels are read ('strongly' -> strong, 'this title' -> this_title)",
      any(a["kind"] == "genre" and a["intensity"] == "strong" and a["scope"] == "this_title" for a in v))
check("the same aspect twice in one statement counts once",
      sum(1 for a in v if a["kind"] == "genre") == 1)
check("anything that is not a dict reads as no aspect", ka.validate("nonsense", "x") == [])

# ── what is still to read ───────────────────────────────────────────────────
print("what is still to read")
with conn.get_db_session() as db:
    if not db.get(User, 1):
        db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
        db.commit()


def memory(content, mtype="explicit_statement", title="", meta=None, cat="movie"):
    with conn.get_db_session() as db:
        m = EpisodicMemory(user_id=1, memory_type=mtype, content=content, media_category=cat,
                           importance=0.6, metadata_json=json.dumps(meta or {"title": title}))
        db.add(m)
        db.commit()
        return m.id


KEEP = memory("The user values Ann Example's quiet performances.", title="Harbour Lights")
REASON = memory("The user agreed to delete 'Mirror Lake'. Reason: space opera excess", "feedback", "Mirror Lake")
PLAIN = memory("The user agreed to delete 'Slow Tide'. Reason: User deleted via in-chat discussion thread",
               "feedback", "Slow Tide")
GONE = memory("The user values long road movies.", meta={"title": "", "superseded_by": 1})
CHAT = memory("Asked about: Copper Bay", "verification_asked")
with conn.get_db_session() as db:
    log = CuratorResolutionLog(user_id=1, title="Slow Tide", category="movie", outcome="deleted",
                               resolution_type="consensus", thread_id="deletion_proposal:77")
    quiet = CuratorResolutionLog(user_id=1, title="Paper Moons", category="movie", outcome="kept",
                                 resolution_type="override", thread_id="deletion_proposal:78")
    db.add_all([log, quiet])
    db.flush()
    LOG, QUIET = log.id, quiet.id
    db.add_all([
        ConversationMessage(user_id=1, role="assistant", content="It takes 40 GB for one season.",
                            thread_id="deletion_proposal:77"),
        ConversationMessage(user_id=1, role="user", content="i never watch cooking competitions, bin it",
                            thread_id="deletion_proposal:77"),
    ])
    db.commit()

src = ka.pending_sources(50)
ids = {(s["source_kind"], s["source_id"]) for s in src}
check("a keep-memory is read", ("memory", KEEP) in ids)
check("a delete reason with its own text is read", ("memory", REASON) in ids)
check("'deleted via in-chat discussion' is not read as a memory (the debate is)", ("memory", PLAIN) not in ids)
check("a superseded memory and a plain question are not read",
      ("memory", GONE) not in ids and ("memory", CHAT) not in ids)
deb = next(s for s in src if s["source_kind"] == "debate" and s["source_id"] == LOG)
check("a debate is read in the owner's own words, not the curator's",
      "cooking competitions" in deb["statement"] and "40 GB" not in deb["statement"]
      and "deleted 'Slow Tide'" in deb["statement"])
check("a debate where the owner said nothing has no statement",
      next(s for s in src if s["source_kind"] == "debate" and s["source_id"] == QUIET)["statement"] == "")

# ── the night job ───────────────────────────────────────────────────────────
print("the night job")
asked = []


async def fake_curator(system, user, schema, num_predict=800, host=None):
    asked.append(user)
    if "Ann Example" in user:
        return {"subject": "Harbour Lights", "aspects": [asp("person", "Ann Example", intensity="strong")]}
    if "space opera excess" in user:
        return {"subject": "Mirror Lake", "aspects": [asp("style", "space opera excess", polarity="drop")]}
    if "cooking competitions" in user:
        return {"subject": "Slow Tide", "aspects": [asp("genre", "cooking competition", polarity="drop",
                                                        intensity="strong")]}
    return {"subject": "", "aspects": []}


real_curator = cp._curator_json
cp._curator_json = fake_curator
try:
    done = run(ka.run_keep_reasons())
finally:
    cp._curator_json = real_curator
class _Row:
    def __init__(self, r):
        self.kind, self.polarity, self.subject_title = r.kind, r.polarity, r.subject_title


with conn.get_db_session() as db:
    by_src = {(r.source_kind, r.source_id): _Row(r) for r in db.query(KeepAspect).all()}
check("each statement was asked once; the silent debate was not asked",
      len(asked) == 3 and not any("Paper Moons" in u for u in asked))
check("the aspects are stored with their source and subject",
      by_src[("memory", KEEP)].kind == "person" and by_src[("memory", KEEP)].subject_title == "Harbour Lights"
      and by_src[("debate", LOG)].polarity == "drop")
check("a statement with nothing to say is marked, never asked again", by_src[("debate", QUIET)].kind == "none")
check("the job says when nothing is left", done is True and ka.pending_sources(5) == [])

memory("The user loves Bo Sample's films.", title="")


async def gate_says_no(*a, **k):
    raise RuntimeError("the chat has the card")


cp._curator_json = gate_says_no
try:
    done = run(ka.run_keep_reasons())
finally:
    cp._curator_json = real_curator
check("a model that cannot be asked leaves the statement pending, the job not done",
      done is False and len(ka.pending_sources(5)) == 1)


async def cut_answer(*a, **k):
    # a long debate's answer cut off by the token budget (backup copy, 2026-12-02)
    return json.loads('{"subject": "x", "aspects": [{"kind": "theme", "value": "unterminat')


cp._curator_json = cut_answer
try:
    done = run(ka.run_keep_reasons())
finally:
    cp._curator_json = real_curator
check("an answer that cannot be read marks the statement as read: one odd answer never holds the queue",
      done is True and ka.pending_sources(5) == [])
check("...and the model is asked for at most six aspects", ka.SCHEMA["properties"]["aspects"]["maxItems"] == 6)

print("the run's budget")
for n in range(30):
    memory(f"The user values quiet harbour stories number {n}.", title="")
cp._curator_json = fake_curator
try:
    done = run(ka.run_keep_reasons())
finally:
    cp._curator_json = real_curator
check("one run reads batch after batch, not only the first 25 (the backlog would have taken 30 hours)",
      done is True and ka.pending_sources(5) == [])
for n in range(3):
    memory(f"The user values slow harbour stories number {n}.", title="")
saved_budget = ka.RUN_BUDGET_S
ka.RUN_BUDGET_S = 0
cp._curator_json = fake_curator
try:
    done = run(ka.run_keep_reasons())
finally:
    cp._curator_json, ka.RUN_BUDGET_S = real_curator, saved_budget
check("...until its time budget is spent; what is left waits for the next tick",
      done is False and len(ka.pending_sources(5)) == 3)
check("the Activity card can say how many are left", ka.pending_count() == 3)
cards = []
import src.services.task_monitor as tmod  # noqa: E402
saved_upd = tmod.task_monitor.update
tmod.task_monitor.update = lambda task, **kw: cards.append(kw)
cp._curator_json = fake_curator
try:
    run(ka.run_keep_reasons(task=object()))
finally:
    cp._curator_json, tmod.task_monitor.update = real_curator, saved_upd
check("...and shows 'N of M' while it reads",
      cards and cards[-1]["total"] == 3 and "of 3" in cards[-1]["message"], cards[-1:] )
# ── shadow matching ─────────────────────────────────────────────────────────
print("shadow matching")
with conn.get_db_session() as db:
    for i, (kind, value, scope, pol, subj, inten) in enumerate([
            ("franchise", "Starfall", "franchise", "keep", "Starfall: Origins", "clear"),
            ("franchise", "Starfall", "franchise", "keep", "Starfall II", "strong"),
            ("franchise", "Copper Saga", "franchise", "drop", "Copper Saga 3", "strong"),
            ("person", "Cleo Character", "general", "keep", "", "clear")]):
        db.add(KeepAspect(user_id=1, source_kind="memory", source_id=1000 + i, kind=kind, value=value,
                          scope=scope, polarity=pol, intensity=inten, subject_title=subj, category="movie"))
    w = MediaWork(category="movie", id_source="tmdb", work_id="501", title="Low Lanterns")
    db.add(w)
    db.flush()
    db.add_all([MediaCredit(work_ref=w.id, role="cast", name="Ann Example", name_key="ann example", ord=0),
                MediaCredit(work_ref=w.id, role="voice", name="Someone", name_key="someone", ord=1,
                            character="Cleo Character")])
    db.commit()

cons = {(a["kind"], ka.key(a["value"]), a["polarity"]): a for a in ka.consolidated(1, "movie")}
st = cons[("franchise", "starfall", "keep")]
check("two statements of the same reason are one aspect with support 2, its strongest intensity",
      st["support"] == 2 and st["intensity"] == "strong")

items = [
    {"title": "Starfall: Origins", "collection_id": 42, "collection": "Starfall Collection"},
    {"title": "Starfall Returns", "collection_id": 42, "collection": "Starfall Collection"},
    {"title": "Copper Saga 4", "collection_id": 7, "collection": "The Copper Saga Collection"},
    {"title": "Low Lanterns", "tmdb_id": 501, "genres": "Drama, Cooking Competition"},
    {"title": "Unrelated", "tmdb_id": 999, "genres": "Comedy"},
    {"title": "Starfall Tales", "genres": "Animation"},         # a series: no collection, title prefix
]
hits = ka.shadow_matches(1, "movie", items)
names = {i: sorted(f"{a['polarity']}:{a['kind']}:{a['value']}" for a in v) for i, v in hits.items()}
check("a franchise reaches another film of the same collection", "keep:franchise:Starfall" in names.get(1, []))
check("...and a drop franchise by its collection name", "drop:franchise:Copper Saga" in names.get(2, []))
check("a series without a collection is reached by its title", "keep:franchise:Starfall" in names.get(5, []))
check("a person is found in the credits, a character too",
      "keep:person:Ann Example" in names.get(3, []) and "keep:person:Cleo Character" in names.get(3, []))
check("a genre reason reaches the genre", "drop:genre:cooking competition" in names.get(3, []))
check("an unrelated title is untouched", 4 not in hits)


print("guards from the dry run")


def cons_(kind, value, polarity="keep", support=1, intensity="clear"):
    return {"kind": kind, "value": value, "polarity": polarity, "support": support,
            "intensity": intensity, "scope": "general", "subjects": set(), "qualifiers": set()}


u = ka.usable([cons_("genre", "comedy", "drop"), cons_("genre", "anime", support=5),
               cons_("genre", "documentary", "keep", 2), cons_("genre", "documentary", "drop", 2),
               cons_("genre", "horror", "drop", 3), cons_("genre", "western", "keep", 1, "strong"),
               cons_("person", "Ann Example")], "anime")
vals = sorted(f"{a['polarity']}:{a['value']}" for a in u)
check("a genre from one plain statement does not count (one title's 'comedy' reached 1,231 anime)",
      "drop:comedy" not in vals)
check("the category's own name is no genre in it ('anime' reached 2,073 of 2,440 anime)",
      "keep:anime" not in vals)
check("an aspect given both ways cancels", not any("documentary" in v for v in vals))
check("a genre given by several statements, or one strong one, counts; a person always",
      vals == ["drop:horror", "keep:Ann Example", "keep:western"], vals)
broad = [{"title": f"Title {i}", "genres": "Horror" if i < 10 else "Drama"} for i in range(30)]
real_cons = ka.consolidated
ka.consolidated = lambda uid, cat=None: [cons_("genre", "horror", "drop", 3)]
try:
    wide = ka.shadow_matches(1, "movie", broad)
    narrow = ka.shadow_matches(1, "movie", broad[:2] + [{"title": f"X{i}", "genres": "Drama"} for i in range(28)])
finally:
    ka.consolidated = real_cons
check("an aspect that reaches more than a tenth of the titles at hand counts for none of them",
      wide == {} and sorted(narrow) == [0, 1])


print("scope and household")
with conn.get_db_session() as db:
    db.add_all([
        KeepAspect(user_id=1, source_kind="debate", source_id=2001, kind="person", value="Dee Writer",
                   scope="this_title", polarity="keep", intensity="clear", subject_title="Velvet Night",
                   category="movie"),
        KeepAspect(user_id=1, source_kind="debate", source_id=2002, kind="franchise", value="Moonrise Saga",
                   scope="franchise", polarity="drop", intensity="clear", subject_title="Moonrise Saga 4",
                   category="movie"),
        KeepAspect(user_id=1, source_kind="debate", source_id=2002, kind="social", value="partner",
                   scope="general", polarity="keep", intensity="clear", subject_title="Moonrise Saga 4",
                   category="movie"),
    ])
    w2 = MediaWork(category="movie", id_source="tmdb", work_id="777", title="Other Film")
    db.add(w2)
    db.flush()
    db.add(MediaCredit(work_ref=w2.id, role="writer", name="Dee Writer", name_key="dee writer", ord=0))
    db.commit()
items2 = [{"title": "Other Film", "tmdb_id": 777}, {"title": "Moonrise Saga 2", "collection": "Moonrise Saga Collection"},
          {"title": "Moonrise Saga 4", "collection": "Moonrise Saga Collection"}]
h2 = ka.shadow_matches(1, "movie", items2)
check("a reason said about one title reaches no other title (a question about one film made its writer a keep)",
      not any(a["value"] == "Dee Writer" for a in h2.get(0, [])))
check("'I don't like them, but I don't live alone': the drop stays with its own title",
      not any(a["value"] == "Moonrise Saga" for a in h2.get(1, []))
      and any(a["value"] == "Moonrise Saga" for a in h2.get(2, [])))


# ── Phase B: the reasons move the score ─────────────────────────────────────
print("phase B: points and Why?")
from datetime import datetime as _dt  # noqa: E402

with conn.get_db_session() as db:
    m1 = EpisodicMemory(user_id=1, memory_type="explicit_statement", content="The user loves Pia Lead's films.",
                        media_category="show", importance=0.6, created_at=_dt(2026, 10, 14),
                        embedding_json=json.dumps([0.1] * 8),
                        metadata_json=json.dumps({"title": "", "source": "chat"}))
    m2 = EpisodicMemory(user_id=1, memory_type="explicit_statement", content="The user loves slow detective shows.",
                        media_category="show", importance=0.6, embedding_json=json.dumps([0.2] * 8),
                        metadata_json=json.dumps({"title": "", "source": "chat"}))
    db.add_all([m1, m2])
    db.flush()
    lg = CuratorResolutionLog(user_id=1, title="Glass Harbor 3", category="show", outcome="deleted",
                              resolution_type="consensus", created_at=_dt(2026, 11, 2))
    db.add(lg)
    db.flush()
    db.add_all([
        KeepAspect(user_id=1, source_kind="memory", source_id=m1.id, kind="person", value="Pia Lead",
                   scope="general", polarity="keep", intensity="strong", category="show"),
        KeepAspect(user_id=1, source_kind="debate", source_id=lg.id, kind="franchise", value="Glass Harbor",
                   scope="franchise", polarity="drop", intensity="clear", subject_title="Glass Harbor 3",
                   category="show"),
        KeepAspect(user_id=1, source_kind="debate", source_id=lg.id + 1000, kind="title", value="sounds dull",
                   scope="this_title", polarity="drop", intensity="clear", subject_title="Quiet Rooms",
                   category="show"),
    ])
    w3 = MediaWork(category="show", id_source="tmdb", work_id="9001", title="Night Ward")
    db.add(w3)
    db.flush()
    db.add(MediaCredit(work_ref=w3.id, role="cast", name="Pia Lead", name_key="pia lead", ord=0))
    db.commit()
    M1, M2 = m1.id, m2.id

items3 = [{"title": "Night Ward", "tmdb_id": 9001}, {"title": "Glass Harbor 4"}, {"title": "Quiet Rooms"},
          {"title": "Unrelated Show"}]
pts = ka.aspect_points(1, "show", items3)
check("a person the owner loves takes 30 points off (20, strong x1.5)",
      pts.get(0, {}).get("points") == -30.0, pts.get(0))
check("a franchise the owner no longer wants adds 30", pts.get(1, {}).get("points") == 30.0, pts.get(1))
check("a title-only drop moves nothing: that title was judged by a Keep or a Delete", 2 not in pts)
check("an unrelated title is untouched", 3 not in pts)
why = pts[0]["factors"][0]["label"]
check("'Why?' names the reason, where and when it was said",
      why == "You value Pia Lead's work (you said so in a chat, 14 Oct 2026)", why)
check("...a debate says so too",
      pts[1]["factors"][0]["label"] == "You don't want more of the Glass Harbor franchise "
                                      "(you said so in a deletion discussion, 02 Nov 2026)",
      pts[1]["factors"][0]["label"])
big = ka.aspect_points(1, "movie", [{"title": "Starfall Returns", "collection_id": 42,
                                     "collection": "Starfall Collection", "tmdb_id": 501}])
check("each direction is capped at 45, the factors scaled to add up",
      big and abs(sum(f["points"] for f in big[0]["factors"] if f["points"] < 0)) <= 45.0001)

import src.services.recommendations_engine as reng  # noqa: E402
fac = reng.deletion_score_factors(
    mismatch=0.7, taste_src="embedding", size_pts=0, size_gb=1, size_ratio=None, rating=None,
    rating_swing=0, user_rating=None, user_rating_swing=0, feedback_swing=0, drop_penalty=0,
    play_prot=0, aspect_factors=pts[0]["factors"])
check("the card's 'Why?' lists the reason with its points",
      any(f["key"] == "keep_reason" and f["points"] == -30.0 and "Pia Lead" in f["label"] for f in fac))
check("the judge reads the same reason as an owner signal",
      ka.signals_for(1, "show", items3[0]) == [why])

import src.services.episodic_memory as em  # noqa: E402
loaded = em._load_consideration_rows(1, "show")
pos = {r[0]: n for n, r in enumerate(loaded["rows"])}
check("a memory that became a person reason no longer goes through the sentence matching",
      M1 in pos and pos[M1] not in loaded["keep"])
check("...one that did not still does", M2 in pos and pos[M2] in loaded["keep"])

# ── Phase C: themes and styles against the title's theme phrases ──────────
print("phase C: themes")
import numpy as np  # noqa: E402

with conn.get_db_session() as db:
    for i, (kind, value, pol, inten) in enumerate([
            ("theme", "courtroom drama", "drop", "strong"),
            ("style", "slow burn", "keep", "clear"),
            ("theme", "space travel", "keep", "mild")]):
        db.add(KeepAspect(user_id=1, source_kind="memory", source_id=3000 + i, kind=kind, value=value,
                          scope="general", polarity=pol, intensity=inten, category="show"))
    db.commit()


def unit(*xs):
    a = np.asarray(xs, dtype=np.float64)
    return a / np.linalg.norm(a)


topics = {"vec": {"courtroom drama": unit(1, 0, 0), "slow burn": unit(0, 1, 0), "space travel": unit(0, 0, 1)},
          "phr": {0: np.vstack([unit(0.95, 0.05, 0.0), unit(0, 0, 1)]),     # a courtroom title
                  1: np.vstack([unit(0.2, 1, 0)]),                         # a slow-burn title
                  2: np.vstack([unit(0.5, 0.5, 0.7)])},                    # near nothing
          "thr": 0.80}
items4 = [{"title": "Docket Nine"}, {"title": "Long Winter"}, {"title": "Middle Ground"}]
pts = ka.aspect_points(1, "show", items4, topics)
f0 = {f["label"].split(" (")[0]: f["points"] for f in pts.get(0, {}).get("factors", [])}
check("a strongly stated theme counts like a person: +20 for the title whose phrases carry it",
      f0.get("You don't want courtroom drama") == 20.0, pts.get(0))
check("...and a mildly stated one beside it is half a nudge: -4 (the title carries both)",
      f0.get("You value space travel") == -4.0 and pts[0]["points"] == 16.0)
check("a clear style is a small nudge: -8", pts.get(1, {}).get("points") == -8.0
      and pts[1]["factors"][0]["label"].startswith("You like slow burn"), pts.get(1))
check("phrases below the threshold match nothing", 2 not in pts)
check("without the phrase context themes are left out (titles, franchises, people still count)",
      0 not in ka.aspect_points(1, "show", items4) and 1 not in ka.aspect_points(1, "show", items4))
wide = [{"title": f"T{i}"} for i in range(30)]
wide_topics = dict(topics, phr={i: np.vstack([unit(1, 0, 0)]) for i in range(30)})
check("a theme every title carries says nothing about one title (breadth guard)",
      not any(f["label"].startswith("You don't want courtroom") for v in ka.aspect_points(1, "show", wide, wide_topics).values()
              for f in v["factors"]))
check("the judge reads a matched theme too", any("courtroom drama" in x for x in ka.signals_for(1, "show", items4[0], topics)))


def topic(value, pol, inten, sources, subjects=()):
    return {"kind": "theme", "value": value, "polarity": pol, "scope": "general", "intensity": inten,
            "support": len(sources), "subjects": set(subjects), "qualifiers": set(), "sources": set(sources)}


got = {a["value"]: a["scope"] for a in ka.usable([
    topic("team spirit", "drop", "clear", [("debate", 1)], ["Shuttle Days"]),
    topic("loud mascots", "drop", "strong", [("debate", 2)], ["Mascot Cup"]),
    topic("slow cooking", "keep", "clear", [("debate", 3), ("debate", 4)], ["Pan A", "Pan B"]),
    topic("tidal myths", "keep", "clear", [("memory", 5)])], "anime")}
check("a theme said once in the discussion of one title stays with that title",
      got["team spirit"] == "this_title", got)
check("...said strongly it counts everywhere", got["loud mascots"] == "general", got)
check("...and so does one said in two discussions", got["slow cooking"] == "general", got)
check("a theme from a chat statement counts everywhere as before", got["tidal myths"] == "general", got)
check("no topic reasons: no phrase context to build",
      run(ka.topic_context(1, "music", [{"title": "x", "plex_rating_key": "lidarr:1"}])) is None)

import src.services.embed_models as emm  # noqa: E402
check("the phrase threshold travels with the embedding model",
      emm.thresholds({"model": "nomic-embed-text-v2-moe"})["aspect_phrase"] == 0.80
      and emm.thresholds({"model": "embeddinggemma"})["aspect_phrase"] < 0.80)

from src.vector_store.chromadb_wrapper import get_chroma_db  # noqa: E402
db_ = get_chroma_db()
dim = 768
e1 = list(unit(*([1.0] + [0.0] * (dim - 1))))
e2 = list(unit(*([0.0, 1.0] + [0.0] * (dim - 2))))
ok = db_.facets_replace("sonarr:77", ["courtroom drama", "legal thriller"], [e1, e2],
                        [{"title": "Docket Nine", "domain": "show", "genres": "", "facet": "theme", "emb_model": "x"}] * 2,
                        ["sonarr:77::f0", "sonarr:77::f1"]) if hasattr(db_, "facets_replace") else False
got = db_.facets_of_parents(["sonarr:77", "sonarr:78"])
check("a title's theme phrases come back with their vectors, by its doc id",
      sorted(p for p, _ in got.get("sonarr:77", [])) == ["courtroom drama", "legal thriller"]
      and len(got["sonarr:77"][0][1]) == dim and "sonarr:78" not in got, (ok, list(got)))

# ── wiring ──────────────────────────────────────────────────────────────────
print("wiring")
import src.services.data_custodian as dc  # noqa: E402
task = next((t for t in dc._registry() if t.job_id == "keep_reasons"), None)
check("the night job is a model task that waits for a free card",
      task is not None and task.needs_llm and task.llm_role == "curator" and task.takes_task
      and task.takes_deep)

import src.routers.recommendations as rr  # noqa: E402


class _Resp:
    status_code = 200

    def json(self):
        return [{"id": 3, "title": "Starfall Returns", "hasFile": True, "tmdbId": 9,
                 "titleSlug": "starfall-returns", "genres": ["Drama"], "sizeOnDisk": 1,
                 "collection": {"title": "Starfall Collection", "tmdbId": 42}}]


class _Client:
    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, *a, **k):
        return _Resp()


saved = (rr.httpx.AsyncClient, rr.settings.RADARR_URL, rr.settings.RADARR_API_KEY,
         rr.settings.SONARR_URL)
rr.httpx.AsyncClient = _Client
rr.settings.RADARR_URL, rr.settings.RADARR_API_KEY, rr.settings.SONARR_URL = "http://radarr:7878", "k", ""
rr._ARR_CACHE.pop("radarr", None)
try:
    got = run(rr._fetch_arr_candidates("movie"))
finally:
    rr.httpx.AsyncClient, rr.settings.RADARR_URL, rr.settings.RADARR_API_KEY, rr.settings.SONARR_URL = saved
    rr._ARR_CACHE.pop("radarr", None)
movie = next((m for m in got if m.get("title") == "Starfall Returns"), {})
check("Radarr candidates carry their collection, as the franchise match needs",
      movie.get("collection_id") == 42 and movie.get("collection") == "Starfall Collection", got)

# ── reasons read under the old prompt are read again, once ──────────────────
print("the re-read")
from sqlalchemy.orm import sessionmaker  # noqa: E402

from _checks import memory_engine  # noqa: E402
from src.database.models import Base  # noqa: E402
_real_engine = conn.engine
eng = memory_engine()
conn.engine = eng
try:
    Base.metadata.create_all(bind=eng)
    S = sessionmaker(bind=eng)

    def _seed_and_migrate(version):
        with eng.begin() as c:
            c.exec_driver_sql(f"PRAGMA user_version = {version}")
        db = S()
        if not db.get(User, 1):
            db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
            db.commit()
        db.add(KeepAspect(user_id=1, source_kind="memory", source_id=7, kind="theme", value="gore",
                          scope="general", polarity="keep"))
        db.commit()
        db.close()
        conn._migrate_columns()
        db = S()
        n = db.query(KeepAspect).count()
        db.close()
        return n

    check("aspects stored before the polarity fix are gone, so the night job reads them again",
          _seed_and_migrate(5) == 0)
    check("...only once: a later boot keeps what was read since", _seed_and_migrate(6) == 1)
finally:
    conn.engine = _real_engine

check.done()
