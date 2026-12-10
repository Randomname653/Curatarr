"""Which deletion candidates the curator took a position on in chat
(recommendations_engine.positioned_titles).

A plain lower-case substring test exempted every short title from the
deletion run: "Her" sits in every "other", "IF" in every "if", "10" in
any number. Over a long chat history that left hundreds of titles never proposed;
with whole titles, emphasised when they are one word, far fewer.

    python tests/test_curator_stance_match.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from src.services.recommendations_engine import positioned_titles  # noqa: E402


TEXT = ("The Series A Show is a long-running sitcom; if you ask me, the other shows in 10 years "
        "will not matter. **Her** is a different case, and \"Us\" too. Series Y Part III "
        "is the weakest of the three. Sam has binged it.")
TITLES = ["The Series A Show", "Big", "IF", "Her", "Us", "10", "The Other", "Series Y Part II",
          "Series Y Part III", "Sam", "Bang"]
got = positioned_titles(TEXT, TITLES)
check("a title of several words, whole and in its own capitalisation",
      "The Series A Show" in got and "Series Y Part III" in got)
check("...not as the start of a longer one", "Series Y Part II" not in got)
check("a one-word title only when emphasised or quoted", "Her" in got and "Us" in got)
check("prose words and numbers are no titles",
      not {"Big", "IF", "10", "Sam", "Bang"} & got)
check("the case of the title counts for a phrase", "The Other" not in got)
check("nothing in, nothing out", positioned_titles("", TITLES) == set() and positioned_titles(TEXT, []) == set())

src = (ROOT / "src/services/recommendations_engine.py").read_text(encoding="utf-8")
check("the deletion run uses it", "curator_positioned = positioned_titles(_blob, candidate_titles)" in src
      and "if t and t.lower() in _blob:" not in src)

check.done()
