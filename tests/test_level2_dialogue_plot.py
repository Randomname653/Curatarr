"""Level-2 scan: the dialogue is read apart, the plot comes whole.

The scan pasted a 12,000-character subtitle sample into a prompt that was
already near its 16k window (squeezed answers, the window's front cut off),
and the long raw text outweighed the plot. The discussion also carried two
plots: the metadata teaser (the setup) and the article's full plot inside a
long excerpt, and the curator judged a film from the teaser. Now the dialogue
gets its own call and only a short description enters the discussion, kept
per title; the article's plot section is its own block and the teaser goes.

    python tests/test_level2_dialogue_plot.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio

app_db()

from src.services import dialogue_findings as df  # noqa: E402
from src.services import subtitle_signals  # noqa: E402
from src.prompts.deletion import wikipedia_plot
from src.services.wikipedia_client import split_wiki_plot  # noqa: E402

# -- the plot section --------------------------------------------------------
ARTICLE = ("Film A is a 1970 comedy thriller.\n\n"
           "== Plot ==\nA researcher interviews Person PA in prison.\n"
           "=== Later ===\nPerson PA walks free and frames the researcher.\n\n"
           "== Cast ==\nPerson PB as Person PA\n\n"
           "== Reception ==\nMixed.")
plot, rest, whole = split_wiki_plot(ARTICLE)
check("the plot section is found, subsections included",
      plot.startswith("A researcher") and "frames the researcher" in plot)
check("a plot followed by another section is complete", whole is True)
check("the rest keeps lead, cast and reception, without the plot",
      "comedy thriller" in rest and "== Cast ==" in rest and "== Reception ==" in rest
      and "frames the researcher" not in rest)

cut = "Lead.\n\n== Plot ==\n" + "word " * 1300
p2, _, w2 = split_wiki_plot(cut, max_chars=len(cut))
check("a plot that runs into the extract's cut is marked incomplete", p2 and w2 is False)
p3, r3, w3 = split_wiki_plot("Just a lead, no sections.")
check("no plot section: nothing split off", p3 == "" and r3.startswith("Just") and w3 is False)
p4, _, _ = split_wiki_plot("Lead.\n\n== Synopsis ==\nThe story.\n\n== Music ==\nScore.")
check("Synopsis counts as the plot section", p4 == "The story.")

# -- chat wiring --------------------------------------------------------------
chat = open("src/services/chat_discuss.py", encoding="utf-8").read()
check("the discussion adds a PLOT block from the article",
      "split_wiki_plot(_wiki)" in chat and "prompts.wikipedia_plot(" in chat
      and wikipedia_plot(True, "P").startswith("\nPLOT (Wikipedia, complete, ending included;")
      and "cut off before the end" in wikipedia_plot(False, "P"))
check("the teaser goes when the full plot is there",
      "dict(verified_payload, plot=None)" in chat)

# -- the dialogue read --------------------------------------------------------
calls = {"tx": 0, "llm": 0, "max_chars": None, "user": None}


async def fake_tx(rk, max_chars=12000):
    calls["tx"] += 1
    calls["max_chars"] = max_chars
    return "Line one here. Line two there."


async def fake_describe(user, host):
    calls["llm"] += 1
    calls["user"] = user
    return "Register: dry.\nTempo: quick."


orig_tx, orig_desc = subtitle_signals.fetch_subtitle_transcript, df._describe
subtitle_signals.fetch_subtitle_transcript = fake_tx
df._describe = fake_describe
try:
    out1 = asyncio.run(df.dialogue_findings("9001", "Film A"))
    out2 = asyncio.run(df.dialogue_findings("9001", "Film A"))
finally:
    subtitle_signals.fetch_subtitle_transcript, df._describe = orig_tx, orig_desc

check("the findings come back", out1 == "Register: dry.\nTempo: quick.")
check("the second scan reads them from the cache, no new call",
      out2 == out1 and calls["llm"] == 1 and calls["tx"] == 1)
check("the transcript is sized to the window, beyond the old 12,000 sample",
      calls["max_chars"] and calls["max_chars"] > 12000)
check("the call sees title and dialogue", "Film A" in calls["user"] and "Line two" in calls["user"])
check("the transcript size leaves room for the answer",
      df.transcript_chars(16384) < (16384 - df._PREDICT) * 3.2)
check("the instructions describe, never judge", "never judge" in df.prompts.DIALOGUE_SYSTEM)


async def no_tx(rk, max_chars=12000):
    return ""

subtitle_signals.fetch_subtitle_transcript = no_tx
try:
    check("no usable subtitles: empty findings, no call",
          asyncio.run(df.dialogue_findings("9002", "Film B")) == "")
finally:
    subtitle_signals.fetch_subtitle_transcript = orig_tx


async def boom(user, host):
    raise RuntimeError("model gone")

subtitle_signals.fetch_subtitle_transcript, df._describe = fake_tx, boom
try:
    check("a failed call gives empty findings, never raises",
          asyncio.run(df.dialogue_findings("9003", "Film C")) == "")
finally:
    subtitle_signals.fetch_subtitle_transcript, df._describe = orig_tx, orig_desc

check.done()
