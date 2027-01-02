"""The talk about a deletion proposal: how much the curator is told, and what.

One short text (prompts.DELETION_TALK) says what keeps a title and how to answer
each kind of remark; the general chat rules that say the same again stay out of
this talk only. The household's use and the owner's own close titles
(services/own_titles) stand in the block instead of the general taste text.

Every title here is invented.

    python tests/test_deletion_talk.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np

conn = app_db()

from src.database.models import (  # noqa: E402
    DeletionProposal, PostWatchVerdict, ProtectedMedia, SwipeRating, TasteVectorEntry, User, WatchHistoryEntry as W)
from src.prompts import chat as chat_prompts, deletion as prompts, principles  # noqa: E402
from src.prompts.shared import UNTRUSTED_RULE  # noqa: E402
from src.services import app_context, chat_prompt, embed_models, own_titles, scan_verdict as sv, talk_note  # noqa: E402
from src.services.chat_title_knowledge import proposal_household  # noqa: E402


def words(text):
    return len(text.split())


# ── how much ────────────────────────────────────────────────────────────────
UI = app_context.render(app_context.DISCUSSION_UI_TEMPLATE, "en")
YOUR_CALL = app_context.render(app_context.STAGNANT_VERDICT_TEMPLATE, "en")
CARRIED = prompts.carried_result(["VERDICT: KEEP"], keep=True)


def system(layout="classic", **over):
    return chat_prompt.build_system_prompt(**{
        "layout": layout, "voice": "elite", "user_lang": "de", "active_title": "Film A",
        "discuss_block": UI + YOUR_CALL + CARRIED, "pillar_framework": prompts.DELETION_TALK,
        "deletion_talk": True, **over})


for layout in chat_prompt.LAYOUTS:
    check(f"{layout}: a talk with every note in it stays under 1,700 words of instructions",
          words(system(layout)) <= 1700, words(system(layout)))
check("the text about the talk itself stays short", words(prompts.DELETION_TALK) <= 480, words(prompts.DELETION_TALK))

AGAIN = (chat_prompts.USER_TESTIMONY, chat_prompt.NO_LIBRARY_ACTIONS_RULE, chat_prompt.ANALYTICAL_INTEGRITY_RULE,
         chat_prompt.CONVERSATION_RULE, chat_prompts.SIZE_SENSE)
talk, normal = system(), system(deletion_talk=False)
check("general rules the talk has its own line for stay out of it", not [r[:30] for r in AGAIN if r in talk])
check("...and stay in every other talk", not [r[:30] for r in AGAIN if r not in normal])
check("the rules on facts and outside text stay in both", all(
    r in t for r in (chat_prompts.EVIDENCE_HONESTY, chat_prompt.NO_INVENTION_RULE, UNTRUSTED_RULE)
    for t in (talk, normal)))
check("no general taste text, and no line that it is missing",
      "No taste profile yet" not in talk and "No taste profile yet" in normal)

# ── what: one line per kind of remark ───────────────────────────────────────
T = " ".join(prompts.DELETION_TALK.split())
for name, parts in {
        "the household counts most and is pointed to": ("HOUSEHOLD USE", "another member"),
        "the owner's own viewing is believed": ("believe it", "give in"),
        "a claim that is not in the data: neither fact nor false": ("cannot confirm", "do not call it wrong"),
        "a new fact from the data changes the opinion, with the reason": ("change your opinion", "say why"),
        "undecided: once, then leave it": ("undecided", "push neither way"),
        "worth the time: an honest answer that holds": ("worth their time", "first word is yes or no", "stay with it"),
        "content with less: the title stays, no better one is held against it": ("content with less", "no better title"),
        "no reason given: none is made up": ("Without one, only confirm",),
        "the button only after the owner chose to delete": ("Name the button only then",),
        "the app protects, not the curator": ("never \"I\"",),
        "wants to watch it: the topic is over": ("still wants to watch", "is over"),
        "decided: the owner's reason in one sentence, then stop": ("ONE short sentence", "the owner's own reason", "then stop", "never hand their sentence back"),
        "what was conceded stays conceded": ("stays conceded",),
        "a smaller file is offered once, for an oversized one that stays": ("oversized", "once", "not when it says lean"),
        "sharp about the work, never about the owner": ("sharp about the work", "never about the owner"),
        "a wrong record is no reason": ("our record",),
        "only the listed titles are compared with": ("OWNER'S CLOSE TITLES",)}.items():
    check(name, all(p in T for p in parts), [p for p in parts if p not in T])
check("no smaller file and no watchlist entry is announced", "never announce" in UI, UI)
check("no rule is offered any more", "shall I record" not in T and "do not offer" in T.lower())
check("the old law and the old rules of the talk are gone",
      not hasattr(prompts, "PILLAR_FRAMEWORK") and not hasattr(prompts, "OWNER_TESTIMONY"))
check("the stored result stays, the owner may decide otherwise", "the owner" in CARRIED and "stays as it was" in CARRIED)
check("the rule reader knows the closing sentence and still quotes the user only",
      "closing sentence" in principles.EXTRACT and "Never the curator's words" in principles.EXTRACT)

# ── the household ───────────────────────────────────────────────────────────
NOW = datetime(2026, 6, 1)


def play(user, title, kind="movie", done=True, at=NOW, offset=None, series=None, ep=None):
    return W(user_id=user, plex_user_id=str(user), plex_item_id=f"{user}-{title}-{ep}", title=title, media_type=kind,
             series_title=series, season=1 if ep else None, episode=ep, viewed_at=at, completed=done,
             duration_ms=100_000, view_offset_ms=offset)


with conn.get_db_session() as db:
    db.add_all([User(id=1, plex_user_id="1", plex_username="Owner", is_admin=True),
                User(id=2, plex_user_id="2", plex_username="Sam"), User(id=3, plex_user_id="3", plex_username="Kim")])
    db.commit()
    db.add_all([play(2, f"Ep {i}", "show", series="Series A", ep=i) for i in range(1, 6)])
    db.add(ProtectedMedia(user_id=3, identifier="Film K", title="Film K", category="movie"))
    db.commit()
    used = proposal_household(1, "Series A", "show", None, db)
    kept = proposal_household(1, "Film K", "movie", None, db)
    nobody = proposal_household(1, "Film N", "movie", None, db)
check("who watches it and how far", "Sam: 5 distinct episodes" in used, used)
check("who asked to keep it", "Kim" in kept and "keep" in kept, kept)
opened = prompts.proposal_opened("Film A", "R", 60, 3.0, "pending")
check("the size stands there as a figure, not as a gain", "3.0 GB" in opened and "to free" not in opened, opened)
check("nobody: said, so nobody is made up", "HOUSEHOLD USE" in nobody and "nobody" in nobody, nobody)

# ── the note in front of the owner's message ────────────────────────────────
with conn.get_db_session() as db:
    for n, (title, kind) in enumerate((("Series A", "show"), ("Film K", "movie"), ("Film N", "movie"),
                                       ("Series T", "show"), ("Film D", "movie"), ("Film H", "movie")), 1):
        db.add(DeletionProposal(id=n, user_id=1, title=title, category=kind, service="radarr", media_id=str(n)))
    db.add_all([play(2, "Ep 1", "show", series="Series T", ep=1), play(2, "Film D"), play(2, "Film H", done=False)])
    db.commit()


def note(n, text="Why should this go?", **over):
    return asyncio.run(talk_note.note_for(1, f"deletion_proposal:{n}", text, **over))


check("somebody really watched it: said right at the question", "Sam" in note(1) and "5 distinct" in note(1), note(1))
check("...a finished film and a wish to keep count as well", "Sam" in note(5) and "Kim" in note(2), (note(5), note(2)))
check("...one episode, a film left early or nobody: no note", [note(n) for n in (3, 4, 6)] == ["", "", ""])
check("another member's proposal is not read", asyncio.run(talk_note.note_for(2, "deletion_proposal:1", "why")) == "")
check("a Reconsider has the household in its result", note(1, reconsider=True) == "")
check("any other talk gets none", asyncio.run(talk_note.note_for(1, "general", "ok delete it")) == "")
for text in ("alright we delete it then", "ok, delete it", "okay we keep it then", "Ja, lösch das.", "Gut, dann behalten wir ihn"):
    check(f"{text!r}: told that no reason was given", "no reason" in note(3, text), note(3, text))
for text in ("Weg damit, so Kitsch mag ich nicht", "it still sounds bad so we delete it", "ok", "why delete it?",
             "should we keep it?", "do not delete it", "we keep it, it is an era"):
    check(f"{text!r}: nothing claimed about a missing reason", note(3, text) == "", note(3, text))

real_read = talk_note.proposal_others
talk_note.proposal_others = lambda *a: 1 / 0
check("an unreadable household costs the note, not the talk", note(1) == "")
talk_note.proposal_others = real_read

# ── the owner's close titles ────────────────────────────────────────────────
OLD = NOW - timedelta(days=200)
with conn.get_db_session() as db:
    db.add_all([
        TasteVectorEntry(user_id=1, top_titles='{"movie": ["Film Top", "Film A"]}', genre_affinity="{}"),
        PostWatchVerdict(user_id=1, title="Film Loved", category="movie", verdict="loved"),
        PostWatchVerdict(user_id=1, title="Film Nope", category="movie", verdict="not_for_me"),
        PostWatchVerdict(user_id=2, title="Film Sam", category="movie", verdict="loved"),
        SwipeRating(user_id=1, category="movie", doc_id="radarr:1", title="Film Nine", seen=True, stars=9),
        SwipeRating(user_id=1, category="movie", doc_id="radarr:2", title="Film Three", seen=True, stars=3),
        SwipeRating(user_id=1, category="movie", doc_id="radarr:3", title="Film Want", seen=False, want=True),
        play(1, "Film Stopped", done=False, at=OLD, offset=10_000),
        play(1, "Film Paused", done=False, at=NOW, offset=10_000),
        play(1, "Film Twice", done=False, at=OLD, offset=10_000), play(1, "Film Twice", at=OLD),
    ])
    db.commit()
liked, left = own_titles.known_titles(1, "movie", now=NOW)
check("liked: said so, rated high or played most, nobody else's",
      {"Film Loved", "Film Nine", "Film Top"} <= set(liked) and not {"Film Sam", "Film Want"} & set(liked), liked)
check("dropped: said so, rated low or stopped early", {"Film Nope", "Film Three", "Film Stopped"} <= set(left), left)
check("...not what is still running or was finished another time", not {"Film Paused", "Film Twice"} & set(left), left)
check("each says what it rests on", liked["Film Loved"] != liked["Film Top"] and left["Film Nope"] != left["Film Stopped"])

VEC = {"radarr:5": [1.0, 0.0], "k-Film Loved": [0.9, 0.1], "k-Film Top": [-1.0, 0.0], "k-Film Nine": [0.0, 1.0],
       "k-Film Stopped": [0.95, 0.05], "k-Film Nope": [-0.5, 0.5]}


async def vectors(ids):
    return {i: {"embedding": VEC[i]} for i in ids if i in VEC}


async def mean(category):
    return np.zeros(2)


asked = []


async def least(name):
    asked.append(name)
    return 0.5
saved = own_titles._vectors, own_titles.corpus_mean, own_titles._anchor_keys, embed_models.athreshold, own_titles.known_titles
own_titles._vectors, own_titles.corpus_mean, embed_models.athreshold = vectors, mean, least
own_titles._anchor_keys = lambda category, titles: {t.lower(): f"k-{t}" for t in titles}
own_titles.known_titles = lambda user_id, category: (liked, left)
proposal = SimpleNamespace(user_id=1, title="Film A", category="movie", service="radarr", media_id="5")
try:
    line = asyncio.run(own_titles.close_titles(proposal))
    check("only what is close to the title is named",
          "Film Loved" in line and "Film Stopped" in line
          and not [t for t in ("Film Top", "Film Nine", "Film Nope") if t in line], line)
    check("the title is never compared with itself", "'Film A'" not in line, line)
    check("close means closer than on a Swipe card", set(asked) == {"close_title"}, asked)
    for model in ("nomic-embed-text-v2-moe", "no such model"):
        limits = embed_models.thresholds({"model": model})
        check(f"{model}: the limit is stricter", limits["close_title"] > limits["lift_min"] > limits["hook_min"], limits)
    VEC["radarr:5"] = [0.0, -1.0]
    check("nothing close: nothing, no comparison", asyncio.run(own_titles.close_titles(proposal)) == "")
    del VEC["radarr:5"]
    check("no vector of the title: nothing", asyncio.run(own_titles.close_titles(proposal)) == "")

    async def down(ids):
        raise RuntimeError("store away")
    own_titles._vectors = down
    check("an unreadable store costs the line, not the talk", asyncio.run(own_titles.close_titles(proposal)) == "")
finally:
    (own_titles._vectors, own_titles.corpus_mean, own_titles._anchor_keys, embed_models.athreshold,
     own_titles.known_titles) = saved

# ── the copying calls of a Reconsider ───────────────────────────────────────
sent = []


async def copied(messages, schema, host):
    sent.append(messages)
    return {}
real, sv._copied_lines = sv._copied_lines, copied
try:
    asyncio.run(sv.scan_signals("TITLE: Film A"))
    asyncio.run(sv.said_signals("TITLE: Film A", []))
finally:
    sv._copied_lines = real
check("both calls bring a system message of their own, so the built-in persona does not speak",
      [m[0]["role"] for m in sent] == ["system", "system"], sent)
check("...with the rule on outside text", all(UNTRUSTED_RULE in m[0]["content"] for m in sent))

check.done()
