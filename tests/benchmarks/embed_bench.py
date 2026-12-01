"""Embedding bench: candidate embedders on the tasks Curatarr uses them for.

The embedder runs on the CPU in production (embed_service: num_gpu 0), so
this bench needs no GPU block. Three tasks:

  search    paraphrased theme queries (embed_cases_public.json) against
            the library's own documents - the texts media_knowledge_v2
            holds, read from a COPY of the local Chroma file. A document
            is relevant when a label starts a word in its themes or genres.
            Recall@20, nDCG@10, MRR@10; every query also in German.
  crossling the German query's top 10 against the English one's (overlap).
  evidence  semantic_search's tag evidence: constraint vs tag phrases,
            symmetric and document side. Pair accuracy (positive above the
            related negative), the global pos/neg separation (AUC) and the
            mean cosines: the evidence thresholds in semantic_search
            (_EV_FLOOR 0.72 ...) are calibrated on nomic and move with any
            other model.

Each model gets its own documented input format (nomic's search_* prefixes,
EmbeddingGemma's task prompts, Qwen3's instruction); a wrong format would
measure the format, not the model.

    python -m tests.benchmarks.embed_bench corpus --n 4000
    python -m tests.benchmarks.embed_bench run --endpoint http://127.0.0.1:11436 \
        --models nomic-embed-text-v2-moe,embeddinggemma,qwen3-embedding:0.6b,granite-embedding:278m

The corpus is real library data: it lives in hwbench_data/ (gitignored)
and never leaves this machine. Results go to hwbench_data/embed/.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sqlite3
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("CURATARR_BENCH_DATA") or HERE / "hwbench_data")
OUT = DATA / "embed"
CASES = HERE / "embed_cases_public.json"
NUM_CTX = 512                 # production: embedding_migration.V2_PROFILE
BATCH = 32                    # production: embed_service._BATCH
MIN_REL, MAX_REL_SHARE = 5, 0.15
QWEN_TASK = "Retrieve movies and series that match what a viewer describes"

# Input format per model family: (query, document, symmetric phrase).
FORMATS = {
    "nomic-embed-text": ("search_query: {}", "search_document: {}", "search_document: {}"),
    "embeddinggemma": ("task: search result | query: {}", "title: none | text: {}",
                       "task: sentence similarity | query: {}"),
    "qwen3-embedding": (f"Instruct: {QWEN_TASK}\nQuery:{{}}", "{}", "{}"),
    "granite-embedding": ("{}", "{}", "{}"),
}


def fmt_for(model: str) -> tuple[str, str, str]:
    base = model.split(":")[0]
    for family, f in FORMATS.items():
        if base.startswith(family):
            return f
    return ("{}", "{}", "{}")


# ── corpus ────────────────────────────────────────────────────────────────
def read_chroma_docs(path: Path) -> list[dict]:
    """media_knowledge_v2's live (not merged-away) video documents with
    their themes and genres, from an immutable read of the sqlite file."""
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro&immutable=1", uri=True)
    try:
        seg = conn.execute(
            "SELECT s.id FROM segments s JOIN collections c ON s.collection = c.id "
            "WHERE c.name = 'media_knowledge_v2' AND s.scope = 'METADATA'").fetchone()
        if not seg:
            raise SystemExit("no media_knowledge_v2 in this Chroma file")
        rows = conn.execute(
            "SELECT e.embedding_id, m.key, COALESCE(m.string_value, m.int_value, m.float_value) "
            "FROM embeddings e JOIN embedding_metadata m ON m.id = e.id WHERE e.segment_id = ?",
            (seg[0],)).fetchall()
    finally:
        conn.close()
    docs: dict = defaultdict(dict)
    for doc_id, key, val in rows:
        docs[doc_id][key] = val
    out = []
    for doc_id, d in docs.items():
        if d.get("media_type") == "music" or d.get("merged_into") or not d.get("chroma:document"):
            continue
        out.append({"id": doc_id, "text": d["chroma:document"],
                    "themes": str(d.get("themes") or "").replace("‑", "-"),
                    "genres": str(d.get("genres") or "")})
    return out


def cmd_corpus(args) -> None:
    src = Path(args.chroma)
    if not src.is_file():
        raise SystemExit(f"no Chroma file at {src} - pass --chroma")
    docs = read_chroma_docs(src)
    random.Random(args.seed).shuffle(docs)
    docs = docs[: args.n]
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / f"embed_corpus_{datetime.now():%Y-%m-%d}.json"
    path.write_text(json.dumps({"id": path.stem, "docs": docs}, ensure_ascii=False), encoding="utf-8")
    print(f"{len(docs)} documents -> {path} (local only, never commit)")


def latest_corpus() -> Path:
    found = sorted(DATA.glob("embed_corpus_*.json"))
    if not found:
        raise SystemExit("no corpus - run `corpus` first")
    return found[-1]


# ── scoring (pure: tests/test_embed_bench.py) ─────────────────────────────
def _label_rx(label: str) -> str:
    """A whole word or phrase, plural allowed; a trailing * makes it a
    prefix ("sorcer*": sorcerer, sorcery). "war" must not hit "warrior"."""
    lab = label.lower()
    if lab.endswith("*"):
        return r"\b" + re.escape(lab[:-1])
    return r"\b" + re.escape(lab) + r"(?:s|es)?\b"


def label_hit(labels: list[str], doc: dict) -> bool:
    """A label in the doc's themes or genres (see _label_rx)."""
    field = f"{doc.get('themes', '')}, {doc.get('genres', '')}".lower()
    return any(re.search(_label_rx(lab), field) for lab in labels)


def relevant_sets(queries: list[dict], docs: list[dict]) -> dict:
    """query id -> set of relevant doc indices, keeping only queries with
    enough relevant documents to measure and not so many that any list is
    a hit."""
    out = {}
    for q in queries:
        rel = {i for i, d in enumerate(docs) if label_hit(q["labels"], d)}
        if MIN_REL <= len(rel) <= MAX_REL_SHARE * len(docs):
            out[q["id"]] = rel
    return out


def ranking_metrics(ranked: list[int], rel: set[int]) -> dict:
    top10, top20 = ranked[:10], ranked[:20]
    dcg = sum(1 / math.log2(i + 2) for i, d in enumerate(top10) if d in rel)
    idcg = sum(1 / math.log2(i + 2) for i in range(min(10, len(rel))))
    first = next((i for i, d in enumerate(top10) if d in rel), None)
    return {"recall20": len(rel & set(top20)) / min(20, len(rel)),
            "ndcg10": dcg / idcg if idcg else 0.0,
            "mrr10": 1 / (first + 1) if first is not None else 0.0}


def auc(pos: list[float], neg: list[float]) -> float:
    """Share of (positive, negative) pairs ordered right: a threshold-free
    separation of evidence from near-misses."""
    if not pos or not neg:
        return float("nan")
    wins = sum(1.0 if p > n else 0.5 if p == n else 0.0 for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _unit(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def rank(qvec: list[float], dvecs: list[list[float]]) -> list[int]:
    sims = [_dot(qvec, d) for d in dvecs]
    return sorted(range(len(sims)), key=lambda i: -sims[i])


# ── run ───────────────────────────────────────────────────────────────────
class Embedder:
    def __init__(self, endpoint: str, model: str):
        self.endpoint, self.model = endpoint.rstrip("/"), model
        self.client = httpx.Client(timeout=900)

    def __call__(self, texts: list[str]) -> list[list[float]]:
        out = []
        for i in range(0, len(texts), BATCH):
            r = self.client.post(f"{self.endpoint}/api/embed", json={
                "model": self.model, "input": texts[i:i + BATCH], "keep_alive": "5m", "truncate": True,
                "options": {"num_gpu": 0, "num_ctx": NUM_CTX}})
            r.raise_for_status()
            out += [_unit(v) for v in r.json()["embeddings"]]
        return out


def run_model(model: str, endpoint: str, docs: list[dict], cases: dict, rel: dict) -> dict:
    qf, df, sf = fmt_for(model)
    emb = Embedder(endpoint, model)
    emb([df.format("warm up")])
    t0 = time.perf_counter()
    dvecs = emb([df.format(d["text"]) for d in docs])
    docs_s = len(docs) / (time.perf_counter() - t0)
    qs = [q for q in cases["queries"] if q["id"] in rel]
    per = {}
    tops = {}
    for lang in ("en", "de"):
        qvecs = emb([qf.format(q[lang]) for q in qs])
        for q, v in zip(qs, qvecs):
            ranked = rank(v, dvecs)
            per[(q["id"], lang)] = ranking_metrics(ranked, rel[q["id"]])
            tops[(q["id"], lang)] = set(ranked[:10])

    def mean(lang, key):
        return round(statistics.mean(per[(q["id"], lang)][key] for q in qs), 3)

    overlap = round(statistics.mean(len(tops[(q["id"], "en")] & tops[(q["id"], "de")]) / 10 for q in qs), 3)
    ev = {}
    for lang in ("en", "de"):
        trip = cases["triples"]
        c = emb([sf.format(t[lang]) for t in trip])
        p = emb([sf.format(t["pos"]) for t in trip])
        n = emb([sf.format(t["neg"]) for t in trip])
        ps = [_dot(a, b) for a, b in zip(c, p)]
        ns = [_dot(a, b) for a, b in zip(c, n)]
        ev[lang] = {"pair_acc": round(sum(a > b for a, b in zip(ps, ns)) / len(trip), 3),
                    "auc": round(auc(ps, ns), 3),
                    "pos_mean": round(statistics.mean(ps), 3), "neg_mean": round(statistics.mean(ns), 3)}
    return {"model": model, "dims": len(dvecs[0]), "docs_per_s": round(docs_s, 1),
            "queries": len(qs),
            "en": {k: mean("en", k) for k in ("recall20", "ndcg10", "mrr10")},
            "de": {k: mean("de", k) for k in ("recall20", "ndcg10", "mrr10")},
            "de_en_overlap10": overlap, "evidence": ev,
            "per_query": {f"{qid}/{lang}": m for (qid, lang), m in per.items()}}


def render(results: list[dict]) -> str:
    head = ("| model | dims | docs/s (CPU) | EN R@20 | EN nDCG@10 | EN MRR | DE R@20 | DE nDCG@10 | "
            "DE↔EN top-10 | evidence EN acc / AUC | evidence DE acc / AUC | pos / neg cos (EN) |")
    lines = [head, "|---" * 12 + "|"]
    for r in results:
        e, d, v = r["en"], r["de"], r["evidence"]
        lines.append(f"| {r['model']} | {r['dims']} | {r['docs_per_s']} | {e['recall20']} | {e['ndcg10']} | "
                     f"{e['mrr10']} | {d['recall20']} | {d['ndcg10']} | {r['de_en_overlap10']} | "
                     f"{v['en']['pair_acc']} / {v['en']['auc']} | {v['de']['pair_acc']} / {v['de']['auc']} | "
                     f"{v['en']['pos_mean']} / {v['en']['neg_mean']} |")
    return "\n".join(lines)


def cmd_run(args) -> None:
    corpus = json.loads((Path(args.corpus) if args.corpus else latest_corpus()).read_text(encoding="utf-8"))
    docs = corpus["docs"]
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    rel = relevant_sets(cases["queries"], docs)
    dropped = [q["id"] for q in cases["queries"] if q["id"] not in rel]
    print(f"{len(docs)} docs, {len(rel)} queries measurable"
          + (f" (dropped, too few/many relevant: {', '.join(dropped)})" if dropped else ""), flush=True)
    results = []
    for model in [m.strip() for m in args.models.split(",") if m.strip()]:
        print(f"{model} ...", flush=True)
        try:
            results.append(run_model(model, args.endpoint, docs, cases, rel))
        except httpx.HTTPError as e:
            print(f"  {model} failed: {e} (pulled?)", flush=True)
            continue
        print(render(results[-1:]).splitlines()[-1], flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d-%H%M}"
    (OUT / f"{stamp}_results.json").write_text(json.dumps(
        {"corpus": corpus["id"], "queries": sorted(rel), "dropped": dropped, "results": results},
        ensure_ascii=False, indent=1), encoding="utf-8")
    table = render(results)
    (OUT / f"{stamp}_summary.md").write_text(
        f"# Embedding bench {stamp}\n\ncorpus {corpus['id']} ({len(docs)} docs), {len(rel)} queries, "
        f"{len(cases['triples'])} evidence triples, num_ctx {NUM_CTX}, CPU\n\n{table}\n", encoding="utf-8")
    print("\n" + table)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("corpus")
    c.add_argument("--n", type=int, default=4000)
    c.add_argument("--seed", type=int, default=20261201)
    c.add_argument("--chroma", default=str(REPO / "data" / "chromadb" / "chroma.sqlite3"))
    r = sub.add_parser("run")
    r.add_argument("--models", required=True)
    r.add_argument("--endpoint", default="http://127.0.0.1:11434")
    r.add_argument("--corpus", default="")
    args = ap.parse_args(argv)
    {"corpus": cmd_corpus, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    main()
