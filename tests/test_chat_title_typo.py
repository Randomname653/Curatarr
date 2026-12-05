"""A library title named with one misspelled word is still found (routers/chat).

A member typed a series with one letter swapped; the exact scan found
nothing, and the curator said there was no record of a series that was in the
library with the member's plays (2026-12-05). Now one typo in one word of a
multi-word title is forgiven - only when the exact scan finds nothing, never in
a word under six letters, never in a title whose other words are fillers.

Every title here is invented.

    python tests/test_chat_title_typo.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import time

from src.routers import chat

LIBRARY = ["The Lantern Coast Diaries", "Copper Harbour", "Iron Harbour", "The Dark Meridian",
           "The Dark Meridian Returns", "The Kettle", "Glass Orchard Requiem"]
chat._LIB_TITLE_INDEX.update(ts=time.time() + 3600, items=[
    (chat._norm_for_match(t), t, "anime" if "Coast" in t else "movie") for t in LIBRARY])


def match(msg):
    hit = chat._match_library_title(msg)
    return hit[0] if hit else None


check("a swapped pair of letters in one word finds the title",
      match("what do you know about the lantren coast diaries?") == "The Lantern Coast Diaries")
check("...also without the article, and with an inserted letter",
      match("did I finish lanntern coast diaries") == "The Lantern Coast Diaries")
check("the exact title still wins over a near one",
      match("is The Dark Meridian Returns any good") == "The Dark Meridian Returns")
check("a word under six letters must be spelt right: 'Irn' is not forgiven",
      match("tell me about irn harbour") is None)
check("...a six-letter word may carry one typo",
      match("tell me about coppr harbour") == "Copper Harbour")
check("a title whose other word is only a filler is never guessed",
      match("the kettles in my flat") is None)
check("two typos in one long word are within budget, three are not",
      match("glass orcherd reqiuem") is None
      and match("glass orchard reqiuem") == "Glass Orchard Requiem")
check("ordinary talk names nothing",
      match("recommend something calm for a long evening please") is None)
check("a sentence with a misspelt word and no title stays empty",
      match("the coast was clear and the diareis were long") is None)

check.done()
