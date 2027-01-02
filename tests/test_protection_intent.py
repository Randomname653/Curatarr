"""Protection-intent detection on a chat turn: the keep-cue gate, the
delete-intent backstops, the classifier prompt, and which classifier lines
reach the protection write (and with which resolution).

    python tests/test_protection_intent.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import src.services.protection_intent as pi


# ── the keep-cue gate and the question pre-gate ─────────────────────────────
check.table("protection_worth_checking", [
    ("named keep", "please keep Show B", "Show B", True),
    ("thanks only", "thanks!", "Show B", False),
    ("bare yes with an anchor", "yes", "Show B", True),
    ("bare yes without an anchor", "yes", None, False),
    ("liking is not keeping", "I liked season one", "Show B", False),
    ("keeping this show", "we are keeping this show", "Show B", True),
    ("don't delete", "don't delete it, I love it", "Show A", True),
    ("question", "tell me all you know about it", "Show A", False),
    ("protect without an anchor", "protect Show A please", None, True),
], pi.protection_worth_checking)

check.table("_check_protection_pre_gate", [
    ("a question with no keep verb", "tell me all you know about it", True),
    ("a keep directive", "please keep Show B", False),
    ("thanks", "thanks!", False),
    ("English 'was' is no German question word", "that was great, I will finish it", False),
    ("German 'was' opens a question", "was weißt du darüber", True),
    ("a plan to watch it after a question word", "that's what I need, put it on my watchlist", False),
    ("a German plan to watch it", "ok, wie du sagst, das will ich noch sehen", False),
    ("a question about the watchlist", "what is on my watchlist?", True),
    ("a request about the watchlist", "show me my watchlist", True),
    ("a question word in the middle", "ok, tell me more about it", True),
], pi._check_protection_pre_gate)

check("the pre-gate is log-only: a turn without a keep cue still runs",
      pi.PROTECTION_PREGATE_ENFORCED is False
      and pi.protection_gate("thanks!", "Show B", log=False) is True)

from src.services.i18n import t  # noqa: E402
check("the Reconsider button's own text, in either language, never runs the check",
      pi.protection_gate(t("disc.level2", "en"), "Show B", log=False) is False
      and pi.protection_gate(" " + t("disc.level2", "de") + " ", "Show B", log=False) is False)
check("...a message that adds the user's own words to it still does",
      pi.protection_gate(t("disc.level2", "en") + " I want to keep it", "Show B", log=False) is True)

check.table("_user_delete_intent", [
    ("dispose idiom", "no, away with it already", True),
    ("bare delete it is not a veto", "fine, delete it then", False),
    ("German dispose", "weg damit", True),
    ("negated German", "nicht weg damit", False),
    ("first-person delete", "relax, i'm deleting it anyway :D", True),
    ("negated English", "don't get rid of it", False),
    ("keep context", "don't delete it, I love it", False),
], pi._user_delete_intent)


# ── the classifier prompt ───────────────────────────────────────────────────
with_anchor = pi._build_protection_prompt("keep it", "Fine.", "Show A", "")
no_anchor = pi._build_protection_prompt("keep Show A", "Fine.", None, "User: x\nAssistant: y")
check("the anchor title is in the prompt when there is one", "Show A" in with_anchor)
check("the recent turns are in the prompt", "User: x\nAssistant: y" in no_anchor)
check("both turns of the exchange are in the prompt",
      "keep it" in with_anchor and "Fine." in with_anchor)


# ── grounding ───────────────────────────────────────────────────────────────
two = ("ACTION: PROTECT_MEDIA | TITLE: Show A | REASON: r\n"
       "ACTION: PROTECT_MEDIA | TITLE: Other | REASON: r")
check("a title the user never meant is dropped",
      pi._ground_protection_actions(two, "keep Show A", None)
      == "ACTION: PROTECT_MEDIA | TITLE: Show A | REASON: r")


# ── detect_and_handle_protection end to end (classifier and write faked) ────
calls = {"classifier": 0, "handle": []}
reply = {"text": ""}


async def fake_classifier(prompt, left=None):
    calls["classifier"] += 1
    return reply["text"]


async def fake_handle(user_id, llm_output, category=None,
                      assistant_held_delete_line=False, thread_id=None):
    calls["handle"].append((user_id, llm_output, category, assistant_held_delete_line, thread_id))
    return "protected"


pi._call_protection_classifier = fake_classifier
pi.handle_protection_intent = fake_handle


def detect(user, assistant, anchor="Show A", category="show"):
    calls["classifier"], calls["handle"] = 0, []
    return asyncio.run(pi.detect_and_handle_protection(
        7, user, assistant, anchor_title=anchor, anchor_category=category))


KEEP = "ACTION: PROTECT_MEDIA | TITLE: Show A | REASON: comfort | RESOLUTION: consensus"

reply["text"] = KEEP
res = detect("tell me all you know about it", "Sure.")
check("a question never reaches the classifier",
      res is None and calls["classifier"] == 0 and calls["handle"] == [])

res = detect("please keep Show A", "Fair enough, it stays.")
check("a keep directive is written with its category, no held delete line",
      res == "protected" and calls["classifier"] == 1
      and calls["handle"] == [(7, KEEP, "show", False, None)])

res = detect("keep it, it is staying", "Delete it. The deletion stands.")
check("a curator that held the delete line marks the keep as held",
      res == "protected" and len(calls["handle"]) == 1 and calls["handle"][0][3] is True)

# Whatever the model would say, a message that agrees to the deletion protects
# nothing, so it is not asked.
asked, written = [], []
for text in ("no, keep it? away with it already", "relax, i'm deleting it anyway :D", "ok delete it",
             "weg damit", "Nicht schlecht. Weg damit."):
    for said in (KEEP, "NO_ACTION", ""):
        reply["text"] = said
        detect(text, "Then delete it.")
        # the write only acts on a PROTECT line (handle_protection_intent)
        written += [(text, said) for h in calls["handle"] if "ACTION: PROTECT_MEDIA" in h[1]]
        asked += [text] * calls["classifier"]
check("a user delete-intent protects nothing, whatever the classifier would answer", written == [], written)
check("...so the classifier is not asked", asked == [], f"{len(asked)} calls")

reply["text"] = KEEP
asked = [text for text in ("don't get rid of it", "nicht löschen", "lösch das nicht", "fine, delete it then")
         if detect(text, "Fine.") == "protected" and calls["classifier"] == 1]
check("a negated delete, or one the word list leaves open, still is", len(asked) == 4, asked)

reply["text"] = "NO_ACTION"
res = detect("please keep Show A", "Fine.")
check("no PROTECT line from the classifier is passed on as-is",
      res == "protected" and calls["handle"] == [(7, "NO_ACTION", "show", False, None)])

reply["text"] = ""
res = detect("please keep Show A", "Fine.")
check("an empty classifier answer writes nothing", res is None and calls["handle"] == [])

check.done()
