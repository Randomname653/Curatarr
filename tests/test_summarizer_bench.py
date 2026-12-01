"""The summariser bench's machine checks (tests/benchmarks/summarizer_bench.py):
they decide which base model writes the enrichment, so they must not miscount.

    python tests/test_summarizer_bench.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from tests.benchmarks import summarizer_bench as sb  # noqa: E402

moods = sb.mood_vocabulary()
check("the mood list is read from the production prompts",
      {"bleak", "darkly comedic", "informative", "romantic"} <= moods and len(moods) >= 15)

raw = {"title": "Squad 7", "year": 2020, "media_type": "movie", "cast": ["Ada Lane", "Bo Kim"],
       "overview": "Captain Mara Holt leads squad 7 through a flooded city.", "genres": ["Action"]}
good = {"source": "tmdb+llm", "plot_summary": "Mara Holt leads Squad 7 through a flooded city in a race.",
        "why_watch": "A tense survival story told at street level.",
        "embedding_text": "Holt's squad crosses a drowned city; survival action with a tense tone.",
        "themes": ["survival", "flood", "squad loyalty", "urban ruin"],
        "keywords": ["action", "flood", "city", "squad", "survival", "tense", "rescue", "modern"],
        "mood": ["tense", "intense"], "cast_top3": ["Ada Lane"]}
c = sb.check(raw, good, moods)
check("a faithful profile passes every check",
      c["llm"] and c["prose_ok"] and c["themes_ok"] and c["keywords_ok"] and c["mood_ok"]
      and c["cast_ok"] and c["numbers_ok"] is True and c["invented"] == [] and c["editorial"] == [])

bad = dict(good, plot_summary="Mara Holt and Sergeant Dekker lead the squad; a subversive, edgy tale.",
           mood=["gloomy"], cast_top3=["Ada Lane", "Karl Vos"], embedding_text="A squad in a flood.")
c = sb.check(raw, bad, moods)
check("a name from nowhere is counted; a possessive of a source name is not",
      c["invented"] == ["Dekker", "Sergeant"] and sb.invented_names("Holt's men wait.", "Mara Holt") == [])
check("a mood off the prompt's list, an actor not in the cast, rule-6 words, a lost number",
      not c["mood_ok"] and c["mood_off_list"] == ["gloomy"] and not c["cast_ok"]
      and set(c["editorial"]) == {"subver", "edgy"} and c["numbers_ok"] is False)

c = sb.check(raw, {"source": "tmdb", "plot_summary": "x"}, moods)
check("the rule-based fallback counts as a failure, not as a clean profile",
      not c["llm"] and not c["prose_ok"] and c["invented"] == [])

rows = [{"wall_s": 10, "calls": 1, "eval_count": 100, "eval_s": 2, "checks": sb.check(raw, good, moods)},
        {"wall_s": 30, "calls": 2, "eval_count": 100, "eval_s": 4, "checks": sb.check(raw, bad, moods)}]
s = sb.summarize_rows(rows)
check("the summary counts per item: retries, invented names, speed",
      s["n"] == 2 and s["retry_pct"] == 50.0 and s["invented_items_pct"] == 50.0
      and s["invented_per_item"] == 1.0 and s["wall_s_median"] == 20.0 and s["gen_tok_s_median"] == 37.5
      and s["numbers_ok"] == "1/2")
check("the table renders every column", sb.render({"m": s}).count("|") > 2 * len(sb.COLUMNS))

check.done()
