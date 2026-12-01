"""Summariser bench: candidate base models through the PRODUCTION summariser.

Replaces the 2026-05 tournament (tournament_bench.py, local only), which
carried its own copies of prompt versions v5-v10. This one copies nothing:
every call goes through ``media_enricher.summarize_with_small_llm`` - the
production SUMMARIZE_PROMPT / SUMMARIZE_MUSIC_PROMPT, the untrusted-source
fences, the archetype-tag filter, the title-number retry, the truncated-JSON
recovery and the rule-based fallback - against a bake built the way the
setup builds ``curatarr-summarizer`` (setup_wizard.create_bake with
SUMMARIZER_SYSTEM_PROMPT). Only the model, the Ollama endpoint and the
GPU/CPU placement are swapped in.

    snapshot  freeze N raw cache entries (stratified: movie / show / anime /
              music, plus titles with numbers) from the local enrichment
              cache, read-only. Real library data: the snapshot lives in
              hwbench_data/ (gitignored) and never leaves this machine.
    run       every model over the snapshot; one JSONL per model plus a
              summary table, both in hwbench_data/summarizer/.
    report    the summary table again from the JSONL files.

Checks are automatic and need no judge: did the model's JSON hold, which
fields came back usable, did the moods come from the prompt's list, did
cast_top3 stay inside the source cast, did title numbers survive, how many
capitalised names appear that are nowhere in the source (an invention
heuristic), editorial words rule 6 forbids, and speed. A written-quality
pass (blind sheets) can follow on the same JSONL.

    python -m tests.benchmarks.summarizer_bench snapshot --n 60
    python -m tests.benchmarks.summarizer_bench run --models granite4.1:8b,granite4.2:8b
    python -m tests.benchmarks.summarizer_bench run --models granite4.1:8b --cpu --limit 2 \
        --endpoint http://127.0.0.1:11436      # smoke test on a CPU-only server

Same house rules as hwbench: Curatarr must not use this Ollama while it
runs, and the GPU must be free unless --cpu.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sqlite3
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

import os  # noqa: E402

# Private data stays in the main checkout's hwbench_data (a worktree has an
# empty one): CURATARR_BENCH_DATA points there when the script runs elsewhere.
DATA = Path(os.environ.get("CURATARR_BENCH_DATA") or Path(__file__).resolve().parent / "hwbench_data")
OUT = DATA / "summarizer"
SNAPSHOT_GLOB = "summarizer_items_*.json"
STRATA = {"movie": 0.35, "show": 0.15, "anime": 0.30, "music": 0.20}
NUMBERED_SHARE = 0.1          # of the non-music picks: titles with digits
BAKE_PREFIX = "bench-summarizer-"
PROSE = {"video": ("plot_summary", "why_watch", "embedding_text"),
         "music": ("artist_summary", "why_listen", "embedding_text")}
# Rule 6 of SUMMARIZE_PROMPT: labels the summariser must not project.
EDITORIAL = ("siscon", "incest-coded", "problematic", "edgy", "heteronormative", "male gaze",
             "subver", "deconstruct", "interrogat", "late-capitalist", "psychoanalytic")
_STOP_CAPS = {"The", "A", "An", "In", "On", "At", "As", "Its", "It", "His", "Her", "Their", "This",
              "That", "When", "While", "After", "Before", "With", "From", "But", "And", "Or", "Set",
              "Through", "Following", "Amid", "During", "Despite", "Featuring", "Blending", "Combining",
              "Told", "Known", "Drawing", "Exploring", "Centered", "Centred", "Fans", "Viewers",
              "Anime", "Manga", "Japan", "Japanese", "American", "British", "English", "French",
              "German", "Korean", "Chinese", "TV", "Earth", "God", "Christmas", "Western", "Eastern",
              "Gothic", "Victorian", "Renaissance", "Medieval", "Hollywood", "Europe", "European"}


# ── snapshot ──────────────────────────────────────────────────────────────
def _cache_rows(cat: str, path: Path) -> list[tuple[str, dict]]:
    """Every raw entry of a category, read without touching the live file:
    immutable read-only (a stale -wal is never replayed)."""
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro&immutable=1", uri=True)
    try:
        rows = conn.execute("SELECT cache_key, response FROM api_cache WHERE cache_key LIKE ?",
                            (f"v2:raw:{cat}:%",)).fetchall()
    finally:
        conn.close()
    out = []
    for key, blob in rows:
        try:
            out.append((key, json.loads(blob)))
        except (TypeError, ValueError):
            continue
    return out


def _usable(d: dict) -> bool:
    if d.get("media_type") == "music":
        return bool((d.get("name") or d.get("title")) and (d.get("genres") or d.get("bio")))
    return bool(d.get("title") and (d.get("overview_extended") or d.get("overview")))


def cmd_snapshot(args) -> None:
    from src.config import settings
    cache = Path(args.cache or settings.ENRICHMENT_CACHE)
    if not cache.is_absolute():
        cache = REPO / cache
    if not cache.is_file():
        raise SystemExit(f"no enrichment cache at {cache} - pass --cache (a worktree has none)")
    rng = random.Random(args.seed)
    items = []
    for cat, share in STRATA.items():
        rows = [(k, d) for k, d in _cache_rows(cat, cache) if _usable(d)]
        want = max(1, round(args.n * share))
        numbered = [r for r in rows if cat != "music" and re.search(r"\d", r[1].get("title") or "")]
        take = rng.sample(numbered, min(len(numbered), round(want * NUMBERED_SHARE))) if numbered else []
        rest = [r for r in rows if r not in take]
        take += rng.sample(rest, min(len(rest), want - len(take)))
        items += [{"key": k, "category": cat, "raw": d} for k, d in take]
        print(f"  {cat}: {len(take)} of {len(rows)} usable")
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / f"summarizer_items_{datetime.now():%Y-%m-%d}.json"
    path.write_text(json.dumps({"id": path.stem, "seed": args.seed, "items": items},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(items)} items -> {path} (local only, never commit)")


def latest_snapshot() -> Path:
    snaps = sorted(DATA.glob(SNAPSHOT_GLOB))
    if not snaps:
        raise SystemExit("no snapshot - run `snapshot` first")
    return snaps[-1]


# ── checks (pure: tests/test_summarizer_bench.py) ─────────────────────────
def mood_vocabulary() -> set[str]:
    """The moods the production prompts offer, read from the prompts."""
    from src.services.media_enricher import SUMMARIZE_MUSIC_PROMPT, SUMMARIZE_PROMPT
    found = set()
    for prompt in (SUMMARIZE_PROMPT, SUMMARIZE_MUSIC_PROMPT):
        block = prompt.split("MOOD REFERENCE", 1)[-1]
        found |= {m.strip().lower() for m in re.findall(r"^- ([a-z][a-z ]+):", block, re.M)}
    return found


def source_text(raw: dict) -> str:
    parts = [raw.get(k) for k in ("title", "name", "original_title", "overview", "overview_extended",
                                  "extra_context", "tone_hints", "director", "writer", "bio", "tagline")]
    for k in ("cast", "genres", "keywords", "tags", "similar_artists"):
        parts += [str(x) for x in (raw.get(k) or [])]
    parts += [str(v) for v in (raw.get("alt_plot_sources") or {}).values()]
    return " ".join(str(p) for p in parts if p)


def invented_names(text: str, source: str) -> list[str]:
    """Capitalised words in the output (not opening a sentence) that appear
    nowhere in the source: names from the model's own memory, which the
    NO-FILL rule forbids. A heuristic - it counts, it does not judge."""
    src = source.lower()
    out = []
    for m in re.finditer(r"(?<![.!?]\s)(?<!^)\b([A-Z][a-zA-Z'\-]{2,})\b", text or ""):
        w = re.sub(r"['’]s$", "", m.group(1))      # "Name's" is "Name"
        if w in _STOP_CAPS or w.lower() in src:
            continue
        out.append(w)
    return sorted(set(out))


def check(raw: dict, profile: dict | None, moods: set[str]) -> dict:
    """Machine checks of one profile against its source."""
    from src.services.media_enricher import _extract_title_numbers, _numbers_preserved_in_profile
    kind = "music" if raw.get("media_type") == "music" else "video"
    p = profile if isinstance(profile, dict) else {}
    llm = str(p.get("source", "")).endswith("+llm")
    prose = {f: p.get(f) for f in PROSE[kind]}
    prose_ok = all(isinstance(v, str) and len(v.strip()) >= 20 for v in prose.values())
    themes, keywords, mood = (p.get(f) if isinstance(p.get(f), list) else [] for f in ("themes", "keywords", "mood"))
    mood_l = [str(m).strip().lower() for m in mood]
    out = {
        "llm": llm,
        "prose_ok": llm and prose_ok,
        "themes_ok": llm and 4 <= len(themes) <= 8,
        "keywords_ok": llm and 8 <= len(keywords) <= 12,     # asked: 10 (video), 8-12 (music)
        "mood_ok": llm and 1 <= len(mood_l) <= 3 and all(m in moods for m in mood_l),
        "mood_off_list": [m for m in mood_l if m not in moods],
    }
    text = " ".join(str(v or "") for v in prose.values())
    src = source_text(raw)
    out["invented"] = invented_names(text, src) if llm else []
    low = (text + " " + " ".join(map(str, themes + keywords))).lower()
    out["editorial"] = [w for w in EDITORIAL if w in low] if llm else []
    if kind == "video":
        cast = {str(c).strip().lower() for c in raw.get("cast") or []}
        top3 = [str(c).strip().lower() for c in p.get("cast_top3") or []]
        out["cast_ok"] = (not llm) or (len(top3) <= 3 and all(c in cast for c in top3))
        nums = _extract_title_numbers(raw.get("title", ""))
        out["numbers_ok"] = None if not nums or not llm else _numbers_preserved_in_profile(nums, p)
    return out


def summarize_rows(rows: list[dict]) -> dict:
    """Aggregate one model's rows."""
    n = len(rows)
    pct = (lambda xs: round(100 * sum(1 for x in xs if x) / len(xs), 1) if xs else None)
    c = [r["checks"] for r in rows]
    num = [x["numbers_ok"] for x in c if x.get("numbers_ok") is not None]
    walls = [r["wall_s"] for r in rows]
    gen = [r["eval_count"] / r["eval_s"] for r in rows if r.get("eval_count") and r.get("eval_s")]
    return {
        "n": n,
        "llm_pct": pct([x["llm"] for x in c]),
        "retry_pct": pct([r["calls"] > 1 for r in rows]),
        "prose_ok_pct": pct([x["prose_ok"] for x in c]),
        "themes_ok_pct": pct([x["themes_ok"] for x in c]),
        "keywords_ok_pct": pct([x["keywords_ok"] for x in c]),
        "mood_ok_pct": pct([x["mood_ok"] for x in c]),
        "cast_ok_pct": pct([x["cast_ok"] for x in c if "cast_ok" in x]),
        "numbers_ok": f"{sum(num)}/{len(num)}" if num else "-",
        "invented_items_pct": pct([bool(x["invented"]) for x in c]),
        "invented_per_item": round(sum(len(x["invented"]) for x in c) / n, 2) if n else None,
        "editorial_hits": sum(len(x["editorial"]) for x in c),
        "wall_s_median": round(statistics.median(walls), 1) if walls else None,
        "gen_tok_s_median": round(statistics.median(gen), 1) if gen else None,
    }


COLUMNS = [("llm_pct", "LLM %"), ("retry_pct", "retry %"), ("prose_ok_pct", "prose %"),
           ("themes_ok_pct", "themes %"), ("keywords_ok_pct", "keywords %"), ("mood_ok_pct", "mood %"),
           ("cast_ok_pct", "cast %"), ("numbers_ok", "numbers"), ("invented_items_pct", "invented names %"),
           ("invented_per_item", "names/item"), ("editorial_hits", "rule-6 hits"),
           ("wall_s_median", "s/item"), ("gen_tok_s_median", "tok/s")]


def render(summaries: dict) -> str:
    head = "| model | " + " | ".join(h for _, h in COLUMNS) + " |"
    sep = "|---" * (len(COLUMNS) + 1) + "|"
    lines = [head, sep]
    for model, s in summaries.items():
        lines.append(f"| {model} | " + " | ".join(str(s.get(k, "-")) for k, _ in COLUMNS) + " |")
    return "\n".join(lines)


# ── run ───────────────────────────────────────────────────────────────────
def _patch(endpoint: str, bake: str, cpu: bool, threads: int, stats: list) -> None:
    """Point the production summariser at the bench: its model, its server,
    a fixed placement (the lane would read the GPU's state), and a client
    that records Ollama's token counts."""
    import httpx

    from src.services import media_enricher as me
    me.SUMMARIZER_MODEL = bake
    me.ollama_for = lambda role: endpoint
    place = {"num_gpu": 0, "num_thread": threads} if cpu else {"num_gpu": 99}

    def options(temperature: float = 0.7, num_predict: int = 1024, **extra):
        return {"think": False, "options": {"temperature": temperature, "num_predict": num_predict,
                                            **place, **extra}}

    async def record(resp):
        await resp.aread()
        try:
            body = resp.json()
            stats.append({"eval_count": body.get("eval_count"),
                          "eval_s": (body.get("eval_duration") or 0) / 1e9,
                          "prompt_count": body.get("prompt_eval_count")})
        except ValueError:
            stats.append({})

    me.ollama_options = options
    me.ollama_client = lambda timeout, **kw: httpx.AsyncClient(
        timeout=max(timeout, 900 if cpu else timeout), event_hooks={"response": [record]}, **kw)


async def _run_model(model: str, items: list[dict], args, moods: set[str]) -> list[dict]:
    from src.services import media_enricher as me
    from src.services.setup_wizard import SUMMARIZER_SYSTEM_PROMPT, create_bake
    bake = BAKE_PREFIX + re.sub(r"[^a-z0-9.]+", "-", model.lower())
    if not await create_bake(args.endpoint, bake, model, SUMMARIZER_SYSTEM_PROMPT, num_ctx=args.num_ctx):
        raise SystemExit(f"could not bake {bake} from {model} on {args.endpoint} (is it pulled?)")
    stats: list = []
    _patch(args.endpoint, bake, args.cpu, args.threads, stats)
    rows = []
    try:
        for i, it in enumerate(items, 1):
            raw = it["raw"]
            before = len(stats)
            t0 = time.perf_counter()
            profile = await me.summarize_with_small_llm(dict(raw))
            wall = round(time.perf_counter() - t0, 2)
            calls = stats[before:]
            row = {"key": it["key"], "category": it["category"], "model": model, "wall_s": wall,
                   "calls": len(calls),
                   "eval_count": sum(c.get("eval_count") or 0 for c in calls),
                   "eval_s": round(sum(c.get("eval_s") or 0 for c in calls), 2),
                   "profile": profile, "checks": check(raw, profile, moods)}
            rows.append(row)
            ck = row["checks"]
            print(f"  {model} {i}/{len(items)} {it['category']:5s} {wall:6.1f} s "
                  f"{'LLM' if ck['llm'] else 'FALLBACK'} invented {len(ck['invented'])}", flush=True)
    finally:
        try:
            import httpx
            async with httpx.AsyncClient(timeout=60) as c:
                await c.request("DELETE", f"{args.endpoint}/api/delete", json={"model": bake})
        except Exception as e:     # a leftover bench bake is harmless, but say so
            print(f"  (could not delete {bake}: {e})")
    return rows


def cmd_run(args) -> None:
    snap = json.loads((Path(args.snapshot) if args.snapshot else latest_snapshot()).read_text(encoding="utf-8"))
    items = snap["items"][: args.limit] if args.limit else snap["items"]
    moods = mood_vocabulary()
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d-%H%M}"
    summaries = {}
    for model in [m.strip() for m in args.models.split(",") if m.strip()]:
        print(f"{model}: {len(items)} items from {snap['id']} on {args.endpoint}"
              f"{' (CPU)' if args.cpu else ''}", flush=True)
        rows = asyncio.run(_run_model(model, items, args, moods))
        path = OUT / f"{stamp}_{re.sub(r'[^a-z0-9.]+', '-', model.lower())}.jsonl"
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        summaries[model] = summarize_rows(rows)
    table = render(summaries)
    (OUT / f"{stamp}_summary.md").write_text(
        f"# Summariser bench {stamp}\n\nsnapshot {snap['id']}, {len(items)} items, "
        f"{'CPU' if args.cpu else 'GPU'}, num_ctx {args.num_ctx}\n\n{table}\n", encoding="utf-8")
    print("\n" + table)


def cmd_report(args) -> None:
    summaries = {}
    for path in sorted(OUT.glob(f"{args.stamp}_*.jsonl")):
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if rows:
            summaries[rows[0]["model"]] = summarize_rows(rows)
    print(render(summaries))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("--n", type=int, default=60)
    s.add_argument("--seed", type=int, default=20261201)
    s.add_argument("--cache", default="", help="enrichment.db (default: this checkout's ENRICHMENT_CACHE)")
    r = sub.add_parser("run")
    r.add_argument("--models", required=True)
    r.add_argument("--endpoint", default="http://127.0.0.1:11434")
    r.add_argument("--snapshot", default="")
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--num-ctx", type=int, default=8192, help="the setup's summariser bake window")
    r.add_argument("--cpu", action="store_true", help="num_gpu 0 - a smoke test that leaves the GPU alone")
    r.add_argument("--threads", type=int, default=6)
    p = sub.add_parser("report")
    p.add_argument("stamp", help="the run's yyyymmdd-hhmm prefix")
    args = ap.parse_args(argv)
    {"snapshot": cmd_snapshot, "run": cmd_run, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    main()
