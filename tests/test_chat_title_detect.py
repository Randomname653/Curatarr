"""Chat title detection (services/chat_title_detect): which title a chat
message names, before any metadata is fetched.

  * typo normalising: a "ß" next to a digit reads as "0", German words keep it
  * the hint gate: follow-ups ("yes", "tell me more") do not trigger detection,
    hint phrases, media words, quoted and mid-sentence capitalised titles do
  * the year hint (1950-2049 only) and the regex fallback with its quote,
    year, "by Y" and trailing-filler trimming
  * the LLM output shapes accepted (flat keys, wrappers, a one-item list)
  * the full detector: library pass first, then the LLM, then the regex;
    filler trimming, the anaphora guard, and the library's spelling for a
    whole-name match

Every title here is invented.

    python tests/test_chat_title_detect.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import json
import time

from src.services import chat_entity
import src.services.chat_title_detect as td

LIBRARY = ["Placeholder Anime KT", "Marker Film QZ", "Iron Series WV"]
chat_entity._LIB_TITLE_INDEX.update(ts=time.time() + 3600, items=[
    (chat_entity._norm_for_match(t), t, "anime" if "Anime" in t else "movie") for t in LIBRARY])

# ── typo normalising ─────────────────────────────────────────────────────────
check("a ß between digits reads as 0", td._normalize_typos("a show from 202ß") == "a show from 2020")
check("...also before a digit", td._normalize_typos("ß9 lives") == "09 lives")
check("German words keep their ß", td._normalize_typos("die Straße ist weiß") == "die Straße ist weiß")
check("empty and None pass through", td._normalize_typos("") == "" and td._normalize_typos(None) is None)

# ── the hint gate ────────────────────────────────────────────────────────────
for q in ("yes", "tell me more", "no I disagree", "ok", ""):
    check(f"no title hint: {q!r}", td._looks_like_title_introduction(q) is False)
for q in ("tell me about duskwood", "what about it", "kennst du das", "is that a movie?",
          'I liked "Grey Harbour" a lot', "then I watched Grey Harbour Nights"):
    check(f"title hint: {q!r}", td._looks_like_title_introduction(q) is True)
check("a capitalised phrase at the very start is not a hint",
      td._looks_like_title_introduction("Grey Harbour was fine") is False)
for q in ("Did Marker Person QZ ever tour?", "Mit wem hat Gruppe QX zusammengearbeitet?",
          "Hat Gruppe QX einen Musikpreis gewonnen?", "who has gruppe qx worked with"):
    check(f"a question about a musician is a hint: {q!r}", td._looks_like_title_introduction(q) is True)
check("a word opening the message is not half of a phrase",
      td._looks_like_title_introduction("Okay Thanks") is False)
check("a shouted message is no title phrase",
      td._looks_like_title_introduction("THAT SOUNDS VERY GOOD INDEED") is False)

# ── year hint ────────────────────────────────────────────────────────────────
check("year in range", td._extract_year_hint("Film QZ from 2019") == 2019)
check("a typo year is normalised first", td._extract_year_hint("Film QZ 202ß") == 2020)
check("years outside 1950-2049 are no hint",
      td._extract_year_hint("in 1949 and 2050") is None and td._extract_year_hint("none") is None)

# ── regex fallback ───────────────────────────────────────────────────────────
for q, want in (
    ('I loved "Grey Harbour"', "Grey Harbour"),
    ("tell me about grey harbour from 2019", "grey harbour"),
    ("the album Copper Tide by Artist QV, any good?", "Copper Tide"),
    ("a show called Lantern Row", "Lantern Row"),
    ("a show called Lantern Row, any good?", "Lantern Row"),
    ("an anime titled Lantern Row and its sequel", "Lantern Row"),
    ("a show named Lantern Row from 2019", "Lantern Row"),
    ('a show called "Lantern Row" but older', "Lantern Row"),
    ("ein Film namens Lantern Row und mehr", "Lantern Row"),
    ("eine Serie namens Lantern Row aber alt", "Lantern Row"),
    ("a show called Lantern Row?", "Lantern Row"),
    ("what do you think about lantern row then please", "lantern row"),
    ("what's lantern row", "lantern row"),
    ("tell me everything you know about lantern row", "lantern row"),
    ("have you heard of copper tide?", "copper tide"),
    ("kennst du lantern row", "lantern row"),
    ("erzähl mir über lantern row", "lantern row"),
    ("hmm", None),
    ("I am tired", None),
    # what follows "the film" is the rest of the sentence, not a name
    ("What is the movie about?", None),
    ("What's the movie about?", None),
    ("What is the film rated?", None),
    ("Is the film any good?", None),
    ("Is the show still running?", None),
    ("Isn't the show finished?", None),
    ("Did the movie win anything?", None),
    ("How long is the film going to be?", None),
    ("What year was the movie released?", None),
    ("The show was great", None),
    ("I think the film is boring", None),
    # ... and a name in the same message is still found
    ('Is the movie like "Grey Harbour"?', "Grey Harbour"),
    ("Is the show still called Lantern Row?", "Lantern Row"),
    ("The show was great, like the film Copper Tide", "Copper Tide"),
    ("What is the film copper tide?", "copper tide"),
    ("who is the band copper tide", "copper tide"),
    ("What is the movie About Copper?", "About Copper"),
    ("my favourite is the film copper tide", "copper tide"),
    ("Did you see the film copper tide?", "copper tide"),
):
    check(f"regex fallback {q!r} -> {want!r}", td._extract_title_via_regex(q) == want)

# ── LLM output shapes ────────────────────────────────────────────────────────
for parsed, want in (
    ({"title": " Grey Harbour "}, "Grey Harbour"),
    ({"media_title": "A"}, "A"), ({"name": "B"}, "B"), ({"entity": "C"}, "C"), ({"value": "D"}, "D"),
    ({"output": {"title": "E"}}, "E"), ({"result": {"data": {"name": "F"}}}, "F"),
    ([{"title": "G"}], "G"), ([], None), ({"title": "  "}, None), ("plain", None), ({}, None),
):
    check(f"dict shape {parsed!r} -> {want!r}", td._extract_title_from_dict(parsed) == want)

for t, want in (("it", True), ("The Show", True), ("the studio behind it", True),
                ("the director of that", True), ("Grey Harbour", False), ("behind the it crowd", False)):
    check(f"anaphoric {t!r} -> {want}", td._looks_anaphoric(t) is want)

# ── the full detector ────────────────────────────────────────────────────────
LLM = {"out": "", "calls": []}


async def fake_llm(q):
    LLM["calls"].append(q)
    return LLM["out"]


td._extract_entity_llm = fake_llm


def detect(q, llm_out=""):
    LLM["out"], LLM["calls"] = llm_out, []
    return asyncio.run(td._detect_media_in_query(q))


check("a library title in the message wins without the LLM",
      detect("i rewatched placeholder anime kt in 202ß") == ("Placeholder Anime KT", 2020)
      and LLM["calls"] == [])
check("the LLM's JSON title is used, with the year hint",
      detect("tell me about grey harbour 2019", json.dumps({"title": "Grey Harbour"}))
      == ("Grey Harbour", 2019) and LLM["calls"] == ["tell me about grey harbour 2019"])
check("the LLM sees the typo-normalised message",
      detect("grey harbour 201ß", json.dumps({"title": "Grey Harbour"})) == ("Grey Harbour", 2010)
      and LLM["calls"] == ["grey harbour 2010"])
check("a plain-text LLM answer is accepted", detect("lantern?", "Lantern Row") == ("Lantern Row", None))
check("a plain-text refusal is no title",
      detect("what should i watch tonight", "Sorry, no title found.")[0] != "Sorry, no title found.")
check("a bare JSON string is the title", detect("lantern?", '"Lantern Row"') == ("Lantern Row", None))
check("an empty JSON string falls through", detect("lantern?", '""') == (None, None))
check("an empty LLM answer falls back to the regex",
      detect("tell me about copper tide") == ("copper tide", None))
check("an unknown LLM shape falls back to the regex",
      detect("tell me about copper tide", '{"foo": 1}') == ("copper tide", None))
check("trailing fillers are trimmed from the LLM's title",
      detect("hm", '{"title": "Copper Tide actually please"}') == ("Copper Tide", None))
check("an anaphoric extraction keeps the current anchor",
      detect("tell me about the studio behind it", '{"title": "the studio behind it"}') == (None, None))
check("the library's spelling replaces the member's for the whole name",
      detect("hm", '{"title": "marker film qz"}') == ("Marker Film QZ", None))
check("a longer name that only contains a library title stays as named",
      detect("hm", '{"title": "Iron Series WV Returns"}') == ("Iron Series WV Returns", None))
check("nothing found answers (None, year)", detect("hmm 2001") == (None, 2001))

# ── a message that names no title but means the thread's ─────────────────────

for text, want in (
        ("Tell me about the director of it", True), ("Tell me more about that movie", True),
        ("Who is in the film?", True), ("Is this series finished?", True),
        ("What awards did they win?", True), ("Other films by the director", True),
        ("Tell me about that", True), ("Wie viele Staffeln hat die Serie?", True),
        ("Wer spielt in diesem Film mit?", True), ("Welche Preise hat er gewonnen?", True),
        ("What is the movie about?", True), ("Is the film any good?", True),
        ("Is the show still running?", True), ("The show was great", True),
        ("What is the film copper tide?", False), ("Is the film Copper Tide any good?", False),
        ("Is the album by Artist QV any good?", False),
        ("Recommend me a good movie", False), ("I want a film that is funny", False),
        ("A movie for this evening", False), ("Is there a good show on this weekend?", False),
        ("Any more films like the ones I own?", False), ("Welchen Film soll ich sehen?", False),
        ("Can you find the film with a talking dog?", False), ("", False)):
    check(f"points back {text!r} -> {want}", td.points_back(text) is want)

check.done()
