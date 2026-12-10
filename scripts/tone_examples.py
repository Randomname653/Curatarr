"""Write the tone example's answers (services/tone_examples) with the
curator models, one per model, voice and UI language, into their own file
(frontend/examples/tone_examples.json). The app shows whichever models the file
holds: a new model is a new run of this script, no code.

    python scripts/tone_examples.py --missing --draws 3 --save d.json   # catalog models without current answers
    python scripts/tone_examples.py --models gemma4:26b --draws 3 --save d.json
    python scripts/tone_examples.py --from d.json --pick en.elite=2,gemma4:26b/de.neutral=3 --write

Run it when a voice changes or the catalog gains a curator model
(tests/test_tone_examples.py says which), with no game running: one call
per model, voice and language, the models one after another. The base tags
are called with the curator bake's sampling, the way the chat calls the
bake. Read every answer before --write; draw again when one reads wrong.
--write stores the picked draws for the models in the run (the others stay),
each with the voice hash it was written with.
"""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import httpx  # noqa: E402

from src.services import curator_voice as cv  # noqa: E402
from src.services import tone_examples as te  # noqa: E402
from src.services.i18n import LANGUAGES, dictionary  # noqa: E402


def answer(url: str, model: str, voice: str, lang: str) -> str:
    msgs = te.messages(voice, lang, dictionary(lang)["tone.example.ask"])
    r = httpx.post(f"{url.rstrip('/')}/api/chat", timeout=900, json={
        "model": model, "messages": msgs, "stream": False, "keep_alive": "2m", "think": False,
        "options": {"temperature": te.TEMPERATURE, "top_k": te.TOP_K, "top_p": te.TOP_P,
                    "num_predict": te.NUM_PREDICT, "num_ctx": 8192, "num_gpu": 99}})
    r.raise_for_status()
    return r.json()["message"]["content"].strip()


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("--ollama", default=os.environ.get("OLLAMA_ENDPOINT") or "http://localhost:11434")
    a.add_argument("--models", default="", help="comma list of model tags")
    a.add_argument("--missing", action="store_true", help="the catalog models the file has no answers for")
    a.add_argument("--draws", type=int, default=1, help="answers per model, voice and language")
    a.add_argument("--save", default="", help="keep every draw in this JSON file (stays local)")
    a.add_argument("--write", action="store_true")
    a.add_argument("--from", dest="src", default="", help="write from a --save file instead of new calls")
    a.add_argument("--pick", default="", help="which draw per answer, e.g. en.elite=2,de.friendly=1 "
                                             "or gemma4:26b/en.elite=2 (1-based; default the first)")
    a = a.parse_args()
    have = te.examples()["models"]
    if a.src:
        draws = json.loads(Path(a.src).read_text(encoding="utf-8"))
    else:
        wanted = [m.strip() for m in a.models.split(",") if m.strip()]
        if a.missing:   # no answers yet, or written with an older voice text
            wanted += [m for m in te.models() if m not in wanted
                       and (have.get(m) or {}).get("voice_hash") != te.voice_hash()]
        if not wanted:
            sys.exit("nothing to write: name --models, or --missing (the file has every catalog model)")
        draws = {}
        for model in wanted:
            draws[model] = {lang: {v: [] for v in cv.VOICES} for lang in LANGUAGES}
            for n in range(a.draws):
                for lang in LANGUAGES:
                    for v in cv.VOICES:
                        text = answer(a.ollama, model, v, lang)
                        draws[model][lang][v].append(text)
                        print(f"\n=== {model} / {lang} / {v} / draw {n + 1}\n{text}", flush=True)
            if a.save:   # after each model: a stop keeps what is done
                Path(a.save).write_text(json.dumps(draws, indent=1, ensure_ascii=False), encoding="utf-8")
    picks = dict(p.split("=") for p in a.pick.split(",") if "=" in p)

    def pick(model: str, lang: str, v: str) -> int:
        return int(picks.get(f"{model}/{lang}.{v}") or picks.get(f"{lang}.{v}") or 1) - 1

    out = {model: {"voice_hash": te.voice_hash(),
                   **{lang: {v: by_lang[lang][v][pick(model, lang, v)] for v in cv.VOICES}
                      for lang in LANGUAGES}} for model, by_lang in draws.items()}
    if not a.write:
        print("\n(nothing written: --write stores them)")
        return
    merged = {**have, **out}
    # catalog order first, then any model off the catalog
    order = [m for m in te.models() if m in merged] + [m for m in merged if m not in te.models()]
    data = {"models": {m: merged[m] for m in order}}
    te.EXAMPLES_FILE.parent.mkdir(parents=True, exist_ok=True)
    te.EXAMPLES_FILE.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nwritten: {', '.join(out)} -> {te.EXAMPLES_FILE.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
