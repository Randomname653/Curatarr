"""The embedding bench's scoring (tests/benchmarks/embed_bench.py): it decides
whether Curatarr re-embeds its whole library, so its numbers must be right.

    python tests/test_embed_bench.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import json  # noqa: E402

from tests.benchmarks import embed_bench as eb  # noqa: E402

doc = {"themes": "time-loop paradox, found family, warrior code, vampires", "genres": "Drama, Sci-Fi"}
check("a label is a whole word or phrase in themes or genres, plural allowed",
      eb.label_hit(["time-loop"], doc) and eb.label_hit(["sci-fi"], doc) and eb.label_hit(["vampire"], doc)
      and not eb.label_hit(["war"], doc) and not eb.label_hit(["paradoxes"], doc))
check("...a trailing * makes it a prefix",
      eb.label_hit(["warri*"], doc) and eb.label_hit(["sorcer*"], {"themes": "sorcery", "genres": ""}))

docs = [{"themes": "zombie", "genres": ""}] * 6 + [{"themes": "romance", "genres": ""}] * 60
rel = eb.relevant_sets([{"id": "z", "labels": ["zombie"]}, {"id": "rare", "labels": ["vampire"]},
                        {"id": "common", "labels": ["romance"]}], docs)
check("queries with too few or too many relevant documents are not measured",
      set(rel) == {"z"} and rel["z"] == set(range(6)))

m = eb.ranking_metrics([5, 9, 0, 1, 2, 3, 4, 7, 8, 6], {0, 1})
check("ranking metrics: recall@20, MRR of the first hit, nDCG against the ideal order",
      m["recall20"] == 1.0 and abs(m["mrr10"] - 1 / 3) < 1e-9 and 0 < m["ndcg10"] < 1)
check("...a perfect ranking scores 1 everywhere",
      eb.ranking_metrics([0, 1, 2], {0, 1}) == {"recall20": 1.0, "ndcg10": 1.0, "mrr10": 1.0})

check("AUC: share of positive-negative pairs in the right order, ties half",
      eb.auc([0.9, 0.8], [0.7, 0.85]) == 0.75 and eb.auc([0.5], [0.5]) == 0.5)
check("rank sorts by cosine", eb.rank([1.0, 0.0], [[0.0, 1.0], [1.0, 0.0], [0.6, 0.8]]) == [1, 2, 0])

check("each model family gets its documented input format",
      eb.fmt_for("nomic-embed-text-v2-moe")[0] == "search_query: {}"
      and eb.fmt_for("embeddinggemma:latest")[1] == "title: none | text: {}"
      and eb.fmt_for("qwen3-embedding:0.6b")[0].startswith("Instruct: ")
      and eb.fmt_for("unknown:1b") == ("{}", "{}", "{}"))

cases = json.loads(eb.CASES.read_text(encoding="utf-8"))
check("public cases: every query has a German twin and labels; triples have both sides",
      all(q["en"] and q["de"] and q["labels"] for q in cases["queries"])
      and all(t["en"] and t["de"] and t["pos"] and t["neg"] and t["pos"] != t["neg"] for t in cases["triples"])
      and len({q["id"] for q in cases["queries"]}) == len(cases["queries"]))
check("...and no query names its own label (the bench tests paraphrase)",
      not [q["id"] for q in cases["queries"] if any(lab.lower().rstrip("*") in q["en"].lower() for lab in q["labels"])])

check.done()
