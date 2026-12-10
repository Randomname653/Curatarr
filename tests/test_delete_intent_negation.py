"""The user delete-intent veto ignores negated tokens: "nicht löschen, das
bleibt" is a keep, not a delete.

    python tests/test_delete_intent_negation.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import src.services.episodic_memory as em

DELETE = [
    "no, away with it already",
    "No, away with it already.",
    "yeah delete it",
    "ok, lösch das",
    "löschen",
    "Nicht schlecht. Weg damit.",
    "Ich lösche das jetzt.",
    "get rid of it",
]
KEEP = [
    "nicht löschen, bleibt hier.",
    "Nicht löschen!",
    "lösch das bitte nicht",
    "Ich lösche das nicht, ich mag es.",
    "das will ich nicht löschen",
    "don't get rid of it, I love it",
    "I really don't want to get rid of it",
    "never trash it",
    "Don’t nuke it",
    "it stays",
    "",
]

check.table("delete-intent", [(repr(m), m, True) for m in DELETE] + [(repr(m), m, False) for m in KEEP],
            em._user_delete_intent)

check.done()
