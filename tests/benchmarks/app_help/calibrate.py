"""Calibrate services/app_help: the name match and the meaning cut-off per
embedding model, on the invented questions in questions.json.

    python tests/benchmarks/app_help/calibrate.py [model ...]

Needs an Ollama with the embedding model(s) pulled (OLLAMA_ENDPOINT or
localhost). Prints, per model: name-only hits, then per cut-off the app
questions answered (a wanted section picked), the non-app questions that
got a section they should not, and the mean help characters per turn.
The cut-off is chosen on one half of the questions and checked on the
other half (both ways), so a number that only fits this list shows up.
"""
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from src.services import app_help  # noqa: E402
from src.services.app_context import APP_HELP_TEMPLATES, render  # noqa: E402

CASES = json.loads((Path(__file__).parent / "questions.json").read_text(encoding="utf-8"))["cases"]
SIZE = {k: len(render(v)) for k, v in APP_HELP_TEMPLATES.items()}


def score(rows, cutoff):
    hit = app = noise = calm = chars = 0
    for c, named, scored in rows:
        picked = app_help.pick(named, scored, cutoff)
        chars += sum(SIZE[s] for s in picked)
        allowed = set(c["want"]) | set(c.get("ok", []))
        if c["want"]:
            app += 1
            hit += bool(set(picked) & set(c["want"]))
        else:
            calm += 1
            noise += bool(set(picked) - allowed)
    return hit, app, noise, calm, chars / max(1, len(rows))


async def main(models):
    for model in models:
        prof = {"model": model, "prefixes": True, "num_ctx": 512}
        rows = []
        for c in CASES:
            rows.append((c, app_help.by_name(c["q"]), await app_help.by_meaning(c["q"], prof)))
        if not rows[0][2]:
            print(f"{model}: no embeddings (not pulled?)")
            continue
        h, a, n, k, ch = score(rows, None)
        print(f"\n== {model}\nname only: app {h}/{a}  noise {n}/{k}  {ch:.0f} chars/turn")
        cuts = [x / 100 for x in range(20, 81, 2)]
        for cut in cuts:
            h, a, n, k, ch = score(rows, cut)
            print(f"  cut {cut:.2f}: app {h}/{a}  noise {n}/{k}  {ch:.0f} chars/turn")
        # pick on one half, check on the other
        halves = (rows[0::2], rows[1::2])
        for i, (fit, check) in enumerate((halves, halves[::-1])):
            best = max(cuts, key=lambda c: (score(fit, c)[0] - 2 * score(fit, c)[2], c))
            h, a, n, k, ch = score(check, best)
            print(f"  half {i}: cut {best:.2f} chosen -> other half app {h}/{a} noise {n}/{k}")
        misses = [c["q"] for c, nm, sc in rows if c["want"] and not set(app_help.pick(nm, sc, None)) & set(c["want"])]
        print("  name-only misses:", len(misses))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or ["embeddinggemma", "nomic-embed-text-v2-moe"]))
