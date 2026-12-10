"""Tested-model catalog + VRAM-aware recommendations for the setup wizard.

NOT a place for guesses. Every entry marked ``verified`` mirrors a row of
``tests/benchmarks/model_baselines.csv`` — the benchmark harness's own
output — and ``tests/test_model_catalog.py`` fails the moment catalog and
CSV drift apart (a model dropped, disqualified, or re-roled by a newer
bench run must be reflected here, deliberately). The wizard therefore only
ever *recommends* models that earned it on the bench; anything the user
types beyond the catalog is shown with an explicit "untested" banner.

Fit is judged on the VRAM the hardware-matrix bench MEASURED at the role's
context window (``need_gb`` / model_matrix.json footprints). Without a
measurement the fallback is an ESTIMATE, labelled as such: the
q4 weight file as installed on the bench host
(``ollama list`` — the earlier 15 GB for gemma4:26b was
3.6 GB short and let the wizard recommend it to 18 GB cards it spills on);
the recommender adds context/KV headroom on top (the qwen3.6 lesson: 22 GB of
weights on a 24 GB card starved the KV cache into 600-second answers, so
"it fits" must mean weights + context, not weights alone). The figures
stay approximate on purpose — the wizard's post-pull warm-up check
(``setup_wizard.warmup_check``) measures the real GPU/CPU split and is the
enforcement; this catalog only steers the choice.
"""
from __future__ import annotations

import json
from pathlib import Path

from src.services.i18n import spec

# Context/KV headroom the recommender demands ON TOP of the weight footprint.
VRAM_HEADROOM_GB = 3.0

# ── the catalog ────────────────────────────────────────────────────────────
# role: what the wizard is picking for. verified: backed by a CSV row.
# fallback_for: appears only when the preferred entry of the role doesn't fit.
CURATOR_MODELS = [
    {
        "model": "gemma4:31b",
        "vram_gb": 19.9,
        "verified": True,
        "label": spec("model.label.recommended_production"),
        "notes": ("The benchmarked default: best chat spine (pushback without "
                  "sycophancy) and format discipline. Needs a 24 GB GPU."),
    },
    {
        "model": "gemma4:26b",
        "vram_gb": 18.6,
        "verified": True,
        "label": spec("model.label.low_vram"),
        "notes": ("Fast and format-solid, but noticeably flatter arguments "
                  "than the 31b — verdicts read more generic. The verified "
                  "floor before the hardware matrix."),
    },
    # The hardware-matrix packages (tests/benchmarks/hwbench): the
    # wizard offers them through model_matrix.json for the card it detects.
    {
        "model": "gemma4:31b-it-qat",
        "vram_gb": 19.0,
        "verified": True,
        "label": spec("model.label.package", gb="24"),
        "notes": ("The quantisation-aware twin of the production model: the same "
                  "reasoning quality on the bench, at the same speed."),
    },
    {
        "model": "gemma4:26b-a4b-it-qat",
        "vram_gb": 16.0,
        "verified": True,
        "label": spec("model.label.package", gb="6-20"),
        "notes": ("Mixture-of-experts: only ~4B parameters work per token, so it "
                  "stays fast when part of it runs on the CPU - 96 tok/s on a "
                  "16 GB card, still ~35 on 6 GB. Reasoning a step below the 31b."),
    },
    {
        "model": "gemma4:e4b-it-qat",
        "vram_gb": 6.1,
        "verified": True,
        "label": spec("model.label.package", gb="4"),
        "notes": ("The smallest curator that still judges soundly; its card notes "
                  "read more generic."),
    },
]

# The summariser bench (frozen production calls, blind pairwise
# comparisons against granite4.1:8b, ties excluded) and its hwbench sweep at the summariser's
# 8192 window. ``measured_gb`` is that sweep's footprint plus desktop reserve
# and margin (the matrix export has no row for the two small ones yet).
# ``offload``: the tier also runs on a card it does not fit whole, with the
# rest in system RAM - from ``offload_min_vram_gb`` up, when the host has
# ``offload_ram_gb`` of RAM for it (the RSS measured on a 4 GB card). The
# wizard then writes SUMMARIZER_NUM_GPU=-1 so llama.cpp may split it.
# ``bench_pct``: how often blind graders preferred it over granite4.1:8b in
# pairwise comparisons (ties excluded); the switch notice quotes it.
SUMMARIZER_MODELS = [
    {
        "model": "gemma4:12b",
        "vram_gb": 9.2,
        "measured_gb": 10.7,
        "bench_pct": 63,
        "verified": True,
        "label": spec("model.label.recommended"),
        "notes": ("Current production summarizer: preferred over granite4.1:8b in "
                  "63 % of blind pairwise comparisons on the summariser bench, with half "
                  "the errors, and it keeps to the English-default language line. "
                  "Needs a 12 GB card."),
    },
    {
        "model": "gemma4:e4b",
        "vram_gb": 5.0,
        "measured_gb": 6.5,
        "offload": {"min_vram_gb": 4.0, "ram_gb": 6.8},
        "bench_pct": 62,
        "verified": True,
        "label": spec("model.label.small_cards"),
        "notes": ("Preferred over granite4.1:8b in 62 % of blind pairwise comparisons, "
                  "weaker than the 12b at memory extraction and studio notes. Whole on "
                  "an 8 GB card; on 4-6 GB it runs partly in RAM (simulated on the "
                  "bench, not yet tried on a real card that size)."),
    },
    {
        "model": "qwen3.5:4b",
        "vram_gb": 4.2,
        "measured_gb": 5.7,
        "offload": {"min_vram_gb": 4.0, "ram_gb": 4.1},
        "bench_pct": 50,
        "verified": True,
        "label": spec("model.label.low_ram"),
        "notes": ("Level with granite4.1:8b on the bench (50 % of blind pairwise "
                  "comparisons). Needs less system RAM than gemma4:e4b when the card "
                  "is too small for either, at about half its speed there."),
    },
]

def _norm_name(name: str | None) -> str:
    n = (name or "").strip()
    return n[:-len(":latest")] if n.endswith(":latest") else n


def is_benched_summarizer(model: str | None) -> bool:
    """A summariser the bench measured the current prompts on: the v10
    re-summarise is offered only on these (archive_backfill), and the bell
    offers the switch away from anything else (summariser_switch)."""
    return _norm_name(model) in {_norm_name(e["model"]) for e in SUMMARIZER_MODELS}


EMBEDDING_MODELS = [
    {
        "model": "embeddinggemma",
        "vram_gb": 0.7,
        "verified": True,
        "label": spec("model.label.recommended"),
        "notes": ("Ahead of nomic on every measure of the embedding bench: "
                  "theme search, German queries, telling a match from a near miss. "
                  "Runs on the CPU like every embedder here."),
    },
    {
        "model": "nomic-embed-text-v2-moe",
        "vram_gb": 1.0,
        "verified": True,
        "label": spec("model.label.previous_default"),
        "notes": "The vector store's embedder before embeddinggemma.",
    },
]

# Models a bench run explicitly DISQUALIFIED — the wizard must never offer
# these even as custom entries without a warning naming the reason.
# Two-bake split: a dedicated deletion-judge bake. It never co-resides with
# the curator (llm_priority evicts one for the other), so "fits" is judged
# alone, exactly like the curator - but it is an OPTION, never a floor.
PITCHER_MODELS = [
    {
        "model": "gemma4:12b",
        "vram_gb": 8.0,
        "verified": True,
        "label": spec("model.label.recommended_split"),
        "notes": ("Closest to the 31b reference on the 103-title judge bench "
                  "(80 % same verdicts, one cut of a title the 31b keeps hard), "
                  "no rule breaks in the blind pass, 2.2 s a verdict. Fails the "
                  "chat bench, so it judges deletions ONLY and never chats."),
    },
    {
        "model": "qwen3.8:27b",
        "vram_gb": 17.7,
        "verified": True,
        "label": spec("model.label.previous_default"),
        "notes": ("The earlier pipeline-bench winner. On the 103-title judge "
                  "bench it cuts more than the 12b and four times "
                  "a title the 31b keeps hard, at twice the VRAM."),
    },
]

DISQUALIFIED = {
    "qwen3.6:latest": "KV starvation on 24 GB (2s->600s escalation), timeout pitches",
    "muse-glimmer:30b": "never emits valid schema JSON; persona breaks",
}


# What a real card loses before any model loads (desktop, compositor), and
# the margin a measured footprint still gets — the bench's own numbers
# (hwbench.matrix FIT_MARGIN_MIB, the desktop reserve it measured).
DESKTOP_RESERVE_GB = 1.0
MEASURED_MARGIN_GB = 0.5
# The context each role runs at by default (LLM_PROFILE "large").
ROLE_CTX = {"curator": 16384, "pitcher": 16384, "summarizer": 8192, "embedding": 2048}


def measured_need_gb(model: str, num_ctx: int, matrix: dict | None) -> float | None:
    """VRAM the bench MEASURED for ``model`` at ``num_ctx`` (the smallest
    swept window that covers it, default server settings), plus desktop
    reserve and margin. None when the model was never swept."""
    fp = ((matrix or {}).get("footprints") or {}).get(model, {}).get("fa-auto_kv-f16")
    if not fp:
        return None
    windows = sorted((int(c), mib) for c, mib in fp["mib_by_ctx"].items() if int(c) >= num_ctx)
    if not windows:
        return None    # never fit at that window on the bench card
    return round(windows[0][1] / 1024 + DESKTOP_RESERVE_GB + MEASURED_MARGIN_GB, 1)


def need_gb(entry: dict, role: str = "curator", matrix: dict | None = None) -> tuple[float, str]:
    """(GB a card must have, "measured" | "estimated"). The estimate is the
    weight file plus a flat context headroom — what the catalog did before
    the bench measured anything, and still the fallback."""
    m = measured_need_gb(entry["model"], ROLE_CTX.get(role, 16384), matrix)
    if m is None:
        m = entry.get("measured_gb")
    if m is not None:
        return m, "measured"
    return round(entry["vram_gb"] + VRAM_HEADROOM_GB, 1), "estimated"


def _fits(entry: dict, vram_gb: float, role: str = "curator", matrix: dict | None = None) -> bool:
    return vram_gb >= need_gb(entry, role, matrix)[0]


def recommend_models(vram_gb: float | None,
                     installed: set[str] | None = None,
                     gpu_name: str | None = None,
                     ram_gb: float | None = None) -> dict:
    """VRAM-aware wizard recommendation.

    Returns ``{"curator": [...], "summarizer": [...], "embedding": [...],
    "floor_note": spec|None}`` where each list holds catalog entries extended
    with ``fits`` / ``tight`` / ``installed`` flags, preferred-first. With
    ``vram_gb=None`` (no GPU probe) every entry is listed with fits=None —
    the frontend then shows the manual VRAM picker instead of verdicts.
    ``installed`` (normalized Ollama tags) marks zero-download choices; an
    installed model that fits outranks a not-installed one of the same role
    tier, because no download is the smoothest setup there is.
    ``package`` is the hardware matrix's measured recommendation for this
    card (``hardware_package``), None until a bench run exported one.
    """
    installed = installed or set()

    def _norm(n: str) -> str:
        return n.split(":", 1)[0] if n.endswith(":latest") else n

    inst = {_norm(m) for m in installed}
    matrix = load_matrix()

    def _mark(entries: list[dict], role: str) -> list[dict]:
        out = []
        for e in entries:
            row = dict(e)
            row["need_gb"], row["fit_basis"] = need_gb(e, role, matrix)
            row["fits"] = None if vram_gb is None else vram_gb >= row["need_gb"]
            row["tight"] = bool(row["fits"]) and vram_gb < row["need_gb"] + 2.0
            off = row.pop("offload", None)
            row["offload"] = False
            if off and row["fits"] is False and vram_gb >= off["min_vram_gb"]:
                # Not whole on the card, but it may split with RAM: fits when
                # the host has the RAM for the rest (unknown RAM: trusted).
                row["fits"] = ram_gb is None or ram_gb + 0.25 >= off["ram_gb"]
                row["offload"] = True
                row["offload_ram_gb"] = off["ram_gb"]
            row["installed"] = _norm(e["model"]) in inst
            out.append(row)
        if vram_gb is not None:
            # fitting before non-fitting; inside that, installed first,
            # catalog order (= bench preference) last word.
            out.sort(key=lambda r: (not r["fits"], not r["installed"]))
        return out

    curator = _mark(CURATOR_MODELS, "curator")
    floor_note = None
    if vram_gb is not None and not any(r["fits"] for r in curator):
        smallest = min(r["need_gb"] for r in curator)
        floor_note = spec("model.note.floor", gb=f"{vram_gb:.0f}", need=f"{smallest:.0f}")

    pitcher = _mark(PITCHER_MODELS, "pitcher")
    pitcher_note = None
    if vram_gb is not None and not any(r["fits"] for r in pitcher):
        pitcher_note = spec("model.note.pitcher_floor", need=f"{pitcher[0]['need_gb']:.0f}",
                            gb=f"{vram_gb:.0f}")
    return {
        "curator": curator,
        "summarizer": _mark(SUMMARIZER_MODELS, "summarizer"),
        "embedding": _mark(EMBEDDING_MODELS, "embedding"),
        "pitcher": pitcher,
        "pitcher_note": pitcher_note,
        "floor_note": floor_note,
        "package": hardware_package(vram_gb, gpu_name, installed, matrix=matrix, ram_gb=ram_gb),
    }


# ── the hardware matrix (tests/benchmarks/hwbench) ─────────────────────────
# model_matrix.json is exported by the hardware-matrix bench: per VRAM tier,
# the measured best curator PACKAGE — model, LLM_PROFILE, num_ctx, num_gpu,
# Ollama server settings — and the speed it ran at. Until a bench run has
# exported it the file is absent and the wizard falls back to the fit
# verdicts above. tests/test_model_catalog.py keeps every matrix model inside
# CURATOR_MODELS, so a model reaches the wizard only through a deliberate
# catalog entry.
MATRIX_PATH = Path(__file__).resolve().parent / "model_matrix.json"

# Generation speed is bound by memory bandwidth, so a speed measured on the
# bench card is scaled by the bandwidth ratio for the user's card — and
# labelled an estimate. Datasheet GB/s; unknown cards get no estimate.
GPU_BANDWIDTH_GBPS = {
    "RTX 5090": 1792, "RTX 5080": 960, "RTX 5070 Ti": 896, "RTX 5070": 672,
    "RTX 5060 Ti": 448, "RTX 5060": 448,
    "RTX 4090": 1008, "RTX 4080 SUPER": 736, "RTX 4080": 717,
    "RTX 4070 Ti SUPER": 672, "RTX 4070 Ti": 504, "RTX 4070 SUPER": 504,
    "RTX 4070": 504, "RTX 4060 Ti": 288, "RTX 4060": 272,
    "RTX 3090 Ti": 1008, "RTX 3090": 936, "RTX 3080 Ti": 912, "RTX 3080": 760,
    "RTX 3070 Ti": 608, "RTX 3070": 448, "RTX 3060 Ti": 448, "RTX 3060": 360,
    "RTX 2080 Ti": 616, "RTX 2080": 448, "RTX 2070": 448, "RTX 2060": 336,
    "GTX 1080 Ti": 484,
}


# How each curator the matrix hands out judges one example title for a
# FICTIONAL owner (tests/benchmarks/hwbench/examples.py; the full comparison
# is docs/CURATOR_EXAMPLES.md). The wizard shows it next to the package.
EXAMPLES_PATH = Path(__file__).resolve().parent / "curator_examples.json"


def load_examples(path: Path = EXAMPLES_PATH) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def model_example(model: str, examples: dict | None = None) -> dict | None:
    ex = examples if examples is not None else load_examples()
    if not ex or model not in (ex.get("models") or {}):
        return None
    return {"title": ex.get("title"), "setup": ex.get("setup"), "law": ex.get("law"),
            "owner": ex.get("owner"), **ex["models"][model]}


def load_matrix(path: Path = MATRIX_PATH) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _norm_model(name: str | None) -> str:
    n = (name or "").strip()
    return n[:-len(":latest")] if n.endswith(":latest") else n


def judge_score(model: str | None, profile: str | None, matrix: dict | None = None) -> float | None:
    """The bench's quality score (of 25) for ``model`` judging with
    ``profile``: the best scored package of it anywhere in the matrix
    (curator, alternative or pitcher), None when the bench never scored it.
    Quality does not depend on the card; only speed does."""
    matrix = matrix if matrix is not None else load_matrix()
    want, best = _norm_model(model), None
    for row in ((matrix or {}).get("tiers") or {}).values():
        for e in [row.get("recommended"), row.get("pitcher"), *(row.get("alternatives") or [])]:
            q = (e or {}).get("quality") or {}
            if (e and e.get("model") == want and e.get("profile") == profile
                    and q.get("score25") is not None and not q.get("provisional")):
                best = q["score25"] if best is None else max(best, q["score25"])
    return best


def bandwidth(gpu_name: str | None) -> int | None:
    """Datasheet bandwidth for a card name as nvidia-smi spells it; the
    longest matching key wins ("RTX 4070 Ti SUPER" before "RTX 4070")."""
    if not gpu_name:
        return None
    name = gpu_name.upper()
    hits = [k for k in GPU_BANDWIDTH_GBPS if k.upper() in name]
    return GPU_BANDWIDTH_GBPS[max(hits, key=len)] if hits else None


def tier_for(vram_gb: float | None, tiers) -> str | None:
    """The largest bench tier the card reaches. nvidia-smi reports a 12 GB
    card as 11.99 GB, so a quarter GB of slack."""
    if vram_gb is None:
        return None
    fits = [int(t) for t in tiers if int(t) <= vram_gb + 0.25]
    return str(max(fits)) if fits else None


def profiles_by_model(entries: list) -> dict:
    """{model: {"profile", "num_ctx", "num_gpu"}} for every package the bench
    measured at one card size: the wizard and Settings fill the curator
    profile for the model actually chosen, not only for the recommended one
    (on 16 GB gemma4:e4b runs small / 8192 / 99, the MoE large / 16384 / -1)."""
    out = {}
    for e in entries:
        model = (e or {}).get("model")
        if model and model not in out and e.get("profile"):
            out[model] = {"profile": e["profile"], "num_ctx": e.get("num_ctx"),
                          "num_gpu": e.get("num_gpu")}
    return out


def hardware_package(vram_gb: float | None, gpu_name: str | None = None,
                     installed: set[str] | None = None,
                     matrix: dict | None = None,
                     ram_gb: float | None = None) -> dict | None:
    """The bench-measured package for this card, or None (no matrix, no
    VRAM figure, or no tier this small).

    ``ram_gb``: the host's system RAM. A package that offloads most of its
    model needs the rest in RAM (``expected.ram_need_gb``); when the host has
    less, the first alternative that fits is recommended instead and the
    answer says why (the MoE on a 4 GB card needs ~19 GB, e4b ~10)."""
    matrix = matrix if matrix is not None else load_matrix()
    if not matrix or vram_gb is None:
        return None
    tiers = matrix.get("tiers") or {}
    tier = tier_for(vram_gb, tiers)
    if tier is None:
        return {"tier_gb": None, "recommended": None,
                "note": spec("model.note.no_tier", gb=min(int(t) for t in tiers))} if tiers else None
    row = tiers[tier]
    rec = row.get("recommended")
    if not rec:
        return {"tier_gb": int(tier), "recommended": None,
                "note": spec("model.note.nothing_at", gb=tier)}
    alts = list(row.get("alternatives") or [])
    ram_fallback = None
    need = (rec.get("expected") or {}).get("ram_need_gb")
    if ram_gb is not None and need is not None and need > ram_gb + 0.25:
        fits = [a for a in alts
                if ((a.get("expected") or {}).get("ram_need_gb") or 0) <= ram_gb + 0.25]
        if fits:
            ram_fallback = {"instead_of": rec["model"], "needs_gb": need, "host_gb": ram_gb}
            alts = [rec] + [a for a in alts if a is not fits[0]]
            rec = fits[0]
        else:
            ram_fallback = {"instead_of": None, "needs_gb": need, "host_gb": ram_gb}
    out = {"tier_gb": int(tier), "recommended": dict(rec),
           "alternatives": alts, "ram_fallback": ram_fallback,
           "by_model": profiles_by_model([rec, *alts]),
           "bench": {"generated": matrix.get("generated"),
                     "bench_version": matrix.get("bench_version")}}
    measured_on = (rec.get("measured_on") or {}).get("gpu")
    mine, theirs = bandwidth(gpu_name), bandwidth(measured_on)
    gen = (rec.get("expected") or {}).get("gen_tok_s")
    if gen and mine and theirs and (rec.get("expected") or {}).get("gpu_share_pct") == 100:
        out["estimate"] = {"gen_tok_s": round(gen * mine / theirs, 1),
                           "basis": f"measured {gen} tok/s on {measured_on}, "
                                    f"scaled by memory bandwidth ({mine} vs {theirs} GB/s)"}
    # The bench's dedicated deletion judge for this card, when one judges
    # better than the curator (hwbench.matrix.pick_pitcher). It is measured
    # against the matrix's own recommendation, so a RAM fallback curator
    # gets none, and neither does a host without RAM for its offload.
    pitcher = row.get("pitcher") if not ram_fallback else None
    p_need = ((pitcher or {}).get("expected") or {}).get("ram_need_gb")
    if pitcher and ram_gb is not None and p_need is not None and p_need > ram_gb + 0.25:
        pitcher = None
    out["pitcher"] = dict(pitcher) if pitcher else None
    if installed is not None:
        norm = {m.split(":", 1)[0] if m.endswith(":latest") else m for m in installed}
        out["recommended"]["installed"] = rec["model"] in norm
        if out["pitcher"]:
            out["pitcher"]["installed"] = out["pitcher"]["model"] in norm
    out["example"] = model_example(rec["model"])
    return out
