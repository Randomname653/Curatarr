"""The deletion-comment and recommendation-feedback analysers: the keep
line built for a card-button keep, the prefix short-circuit, the
summariser call and what each verdict writes (memory, taste vector,
protection).

    python tests/test_protection_analysers.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import hashlib
import json

import src.services.episodic_memory as em
import src.services.llm_priority as lp
import src.services.protection_intent as MOD
from src.database.models import ConversationMessage, DeletionProposal, User

conn = app_db()
with conn.get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    db.commit()
    db.add(DeletionProposal(id=10, user_id=1, media_id="m1", title="Show R",
                            service="sonarr", reason="Pitch | for R", status="pending"))
    db.add(DeletionProposal(id=11, user_id=1, media_id="m2", title="Show C",
                            service="sonarr", reason="Pitch C", status="pending"))
    db.add(DeletionProposal(id=12, user_id=1, media_id="m3", title="Show P",
                            service="sonarr", reason="Plain pitch", status="pending"))
    db.add(DeletionProposal(id=13, user_id=1, media_id="m4", title="Show X",
                            service="sonarr", reason="Done", status="deleted"))
    db.add(ConversationMessage(user_id=1, role="assistant", thread_id="deletion_proposal:10",
                               content="Fine, REVERSED: keep it | for now"))
    db.add(ConversationMessage(user_id=1, role="assistant", thread_id="deletion_proposal:11",
                               content="CONFIRMED. " + "x" * 300))
    db.commit()


# ── the keep line for a card-button keep ────────────────────────────────────
line = MOD._build_protection_intent_line
check("REVERSED in the latest curator message is consensus",
      line(1, "Show R", "love | it") ==
      "ACTION: PROTECT_MEDIA | TITLE: Show R | REASON: love / it | RESOLUTION: consensus"
      " | CURATOR_STANCE: Fine, REVERSED: keep it / for now | OVERRIDE_REASON: -")
c = line(1, "Show C", "mine")
check("CONFIRMED is an override with the stance capped at 200 chars",
      c.startswith("ACTION: PROTECT_MEDIA | TITLE: Show C | REASON: mine | RESOLUTION: override"
                   " | CURATOR_STANCE: CONFIRMED. x")
      and c.endswith(" | OVERRIDE_REASON: Card-button keep with comment")
      and len(c.split(" | CURATOR_STANCE: ")[1].split(" | OVERRIDE_REASON")[0]) == 200)
check("no chat falls back to the pitch as the stance",
      line(1, "Show P", "") ==
      "ACTION: PROTECT_MEDIA | TITLE: Show P | REASON:  | RESOLUTION: override"
      " | CURATOR_STANCE: Plain pitch | OVERRIDE_REASON: Card-button keep with comment")
check("a resolved proposal is not read: stance is '-'",
      line(1, "Show X", "r").endswith(
          " | RESOLUTION: override | CURATOR_STANCE: - | OVERRIDE_REASON: Card-button keep with comment"))


# ── fakes for the collaborators ─────────────────────────────────────────────
log = []


async def fake_write(**kw):
    log.append(("write", kw))
    return 77


async def fake_resolve(**kw):
    log.append(("resolve", kw))


async def fake_taste(**kw):
    log.append(("taste", kw))


async def fake_handle(user_id, llm_output, *a, **kw):
    log.append(("protect", user_id, llm_output))
    return "protected"


async def no_wait(*a, **k):
    log.append(("yield", a))


reply = {"status": 200, "content": "", "raise": None}
sent = []


class _Resp:
    def __init__(self):
        self.status_code = reply["status"]

    def json(self):
        return {"message": {"content": reply["content"]}}


class _Client:
    def __init__(self, timeout):
        self.timeout = timeout

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, json=None):
        if reply["raise"]:
            raise reply["raise"]
        sent.append((self.timeout, url, json))
        return _Resp()


saved_em = (em.write_memory, em.resolve_memory_conflicts, em.update_taste_profile_from_memory)
saved_mod = (MOD.ollama_client, MOD.handle_protection_intent)
saved_lp = lp.make_room_for_summarizer
em.write_memory, em.resolve_memory_conflicts, em.update_taste_profile_from_memory = (
    fake_write, fake_resolve, fake_taste)
MOD.ollama_client = lambda timeout=None: _Client(timeout)
MOD.handle_protection_intent = fake_handle
lp.make_room_for_summarizer = no_wait


def run(coro):
    log.clear()
    sent.clear()
    return asyncio.run(coro)


def kinds():
    return [e[0] for e in log]


try:
    # ── the prefix short-circuit ────────────────────────────────────────────
    out = run(MOD.analyze_deletion_comment(1, "Show P", "Keeping: my kid loves it", "anime"))
    check("Keeping: is a keep without a summariser call", out is True and sent == [])
    check("a keep writes memory, conflicts, taste, protection in that order",
          kinds() == ["write", "resolve", "taste", "protect"])
    check("the keep memory",
          log[0][1] == {"user_id": 1, "memory_type": "explicit_statement",
                        "content": "The user decided to keep 'Show P'. Reason: my kid loves it",
                        "metadata": {"title": "Show P", "source": "deletion_comment"},
                        "media_category": "anime"})
    check("the keep conflicts call",
          log[1][1] == {"user_id": 1, "new_memory_id": 77,
                        "new_content": "The user decided to keep 'Show P'. Reason: my kid loves it",
                        "metadata": {"title": "Show P"}})
    check("the keep taste update",
          log[2][1] == {"user_id": 1, "title": "Show P", "sentiment": "positive", "aspects": [],
                        "reason": "my kid loves it", "media_category": "anime"})
    check("the keep protection line carries the resolution fields",
          log[3][1:] == (1, "ACTION: PROTECT_MEDIA | TITLE: Show P | REASON: my kid loves it"
                            " | RESOLUTION: override | CURATOR_STANCE: Plain pitch"
                            " | OVERRIDE_REASON: Card-button keep with comment"))

    out = run(MOD.analyze_deletion_comment(1, "Show D", "Deleted: ", "movie"))
    check("Deleted: with no reason is a delete, no protection", out is False
          and kinds() == ["write", "resolve", "taste"])
    check("the delete memory and its default reason",
          log[0][1]["memory_type"] == "feedback"
          and log[0][1]["content"] == "The user agreed to delete 'Show D'. Reason: User deleted"
          and log[2][1]["sentiment"] == "negative")

    out = run(MOD.analyze_deletion_comment(1, "Show D", "  Deleted after in-chat discussion "))
    check("the in-chat auto comment is a delete with its fixed reason",
          out is False and log[0][1]["content"].endswith(
              "Reason: User deleted via in-chat discussion thread")
          and log[0][1]["media_category"] == "show")

    em.write_memory = lambda **kw: (_ for _ in ()).throw(RuntimeError("db gone"))
    out = run(MOD.analyze_deletion_comment(1, "Show P", "Keeping: x"))
    check("a failing write on the short-circuit still returns the verdict", out is True)
    em.write_memory = fake_write

    # ── the summariser path ─────────────────────────────────────────────────
    reply.update(status=200,
                 content=json.dumps({"action": "KEEP", "reason": "Shared with my sister",
                                     "sentiment": "positive", "aspects": ["sitcom"]}))
    out = run(MOD.analyze_deletion_comment(1, "Show P", "meine Schwester schaut das", "show"))
    timeout, url, body = sent[0]
    check("a free comment asks the summariser once, 20 s, chat endpoint",
          out is True and len(sent) == 1 and timeout == 20 and url.endswith("/api/chat"))
    check("the request carries the deletion-comment schema and options",
          body["format"] == MOD._DELETION_COMMENT_SCHEMA
          and body["stream"] is False
          and body["options"]["temperature"] == 0.1
          and body["options"]["num_predict"] == 700
          and body["model"] == MOD.settings.SUMMARIZER_MODEL)
    prompt = body["messages"][0]["content"]
    check("the prompt pin", hashlib.sha256(prompt.encode()).hexdigest()[:16]
          == "177eccd8bb41c4d5")
    check("a summarised keep writes memory, conflicts, taste, protection",
          kinds() == ["write", "resolve", "taste", "protect"]
          and log[2][1]["aspects"] == ["sitcom"]
          and log[3][2].startswith(
              "ACTION: PROTECT_MEDIA | TITLE: Show P | REASON: Shared with my sister"))

    reply["content"] = json.dumps({"action": "DELETE", "reason": "Boring"})
    out = run(MOD.analyze_deletion_comment(1, "Show D", "langweilig"))
    check("a summarised delete defaults the sentiment and writes no protection",
          out is False and kinds() == ["write", "resolve", "taste"]
          and log[2][1]["sentiment"] == "negative" and log[2][1]["aspects"] == [])

    reply["status"] = 500
    out = run(MOD.analyze_deletion_comment(1, "Show D", "hmm"))
    check("a non-200 answer is not a keep and writes nothing", out is False and log == [])
    reply["status"] = 200

    reply["raise"] = TimeoutError()
    out = run(MOD.analyze_deletion_comment(1, "Show D", "hmm"))
    check("a transport error is not a keep", out is False and log == [])
    reply["raise"] = None

    # ── recommendation feedback ─────────────────────────────────────────────
    run(MOD.analyze_recommendation_feedback(1, "Film F", "movie", []))
    check("no user messages: no call, no write", sent == [] and log == [])

    reply["content"] = json.dumps({"sentiment": "Negative", "reason": "Too slow",
                                   "aspects": ["pacing"]})
    msgs = [f"msg {i}" for i in range(8)] + ["y" * 500]
    run(MOD.analyze_recommendation_feedback(1, "Film F", "movie", msgs))
    timeout, url, body = sent[0]
    check("feedback yields to the curator first, 45 s quiet",
          log[0] == ("yield", (45.0,)))
    check("feedback asks once, 30 s, with its schema",
          timeout == 30 and body["format"] == MOD._REC_FEEDBACK_SCHEMA
          and body["options"]["num_predict"] == 400)
    fprompt = body["messages"][0]["content"]
    check("only the last six messages, each capped at 400 chars",
          "- msg 2\n" not in fprompt and "- msg 3\n" in fprompt
          and "- " + "y" * 400 + "\n" not in fprompt and fprompt.endswith("y" * 400))
    check("the feedback prompt pin",
          hashlib.sha256(fprompt.encode()).hexdigest()[:16] == "99e174373d122d67")
    check("a negative verdict writes feedback memory and a doubled taste signal",
          kinds() == ["yield", "write", "resolve", "taste"]
          and log[1][1]["content"] == "The user disliked the recommended title 'Film F'. Reason: Too slow"
          and log[1][1]["metadata"] == {"title": "Film F", "source": "curatarr_recommendation"}
          and log[3][1] == {"user_id": 1, "title": "Film F", "sentiment": "negative",
                            "aspects": ["pacing"], "reason": "Too slow", "media_category": "movie",
                            "weight": 2.0, "source": "curatarr_recommendation"})

    reply["content"] = json.dumps({"sentiment": "positive", "reason": "Fun"})
    run(MOD.analyze_recommendation_feedback(1, "Film G", None, ["great"]))
    check("a positive verdict stays at weight 1, category defaults to show",
          log[-1][1]["weight"] == 1.0 and log[-1][1]["media_category"] == "show"
          and log[1][1]["content"].startswith("The user liked"))

    reply["content"] = json.dumps({"sentiment": "neutral"})
    run(MOD.analyze_recommendation_feedback(1, "Film G", "movie", ["meh"]))
    check("a neutral verdict writes nothing", kinds() == ["yield"])
finally:
    em.write_memory, em.resolve_memory_conflicts, em.update_taste_profile_from_memory = saved_em
    MOD.ollama_client, MOD.handle_protection_intent = saved_mod
    lp.make_room_for_summarizer = saved_lp

check.done()
