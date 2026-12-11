"""A library title named with one misspelled word is still found (services/chat_entity).

A member typed a series with one letter swapped; the exact scan found
nothing, and the curator said there was no record of a series that was in the
library with the member's plays. Now one typo in one word of a
multi-word title is forgiven - only when the exact scan finds nothing, never in
a word under six letters, never in a title whose other words are fillers.

Every title here is invented.

    python tests/test_chat_title_typo.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import time

from src.services import chat_entity

LIBRARY = ["The Placeholder Anime AF", "Marker Film AJ", "Iron Series BL", "The Film BF",
           "The Film BF Returns", "Film JN", "Placeholder Film AE"]
chat_entity._LIB_TITLE_INDEX.update(ts=time.time() + 3600, items=[
    (chat_entity._norm_for_match(t), t, "anime" if "Anime" in t else "movie") for t in LIBRARY])


def match(msg):
    hit = chat_entity._match_library_title(msg)
    return hit[0] if hit else None


check("a swapped pair of letters in one word finds the title",
      match("what do you know about the palceholder anime af?") == "The Placeholder Anime AF")
check("...also without the article, and with an inserted letter",
      match("did I finish placeeholder anime af") == "The Placeholder Anime AF")
check("the exact title still wins over a near one",
      match("is The Film BF Returns any good") == "The Film BF Returns")
check("a word under six letters must be spelt right: 'Irn' is not forgiven",
      match("tell me about irn series bl") is None)
check("...a six-letter word may carry one typo",
      match("tell me about markr film aj") == "Marker Film AJ")
check("a title whose other word is only a filler is never guessed",
      match("the kettles in my flat") is None)
check("two typos in one long word are within budget, three are not",
      match("plcaeholdre film ae") == "Placeholder Film AE"
      and match("plcaehodlre film ae") is None)
check("ordinary talk names nothing",
      match("recommend something calm for a long evening please") is None)
check("a sentence with a misspelt word and no title stays empty",
      match("the anime was clear and the placeholdre were long") is None)

check.done()
