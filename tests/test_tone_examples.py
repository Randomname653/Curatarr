"""The tone example (services/tone_examples): the curator's answers in each
voice are written once per curator model (scripts/tone_examples.py) into
their own file, frontend/examples/tone_examples.json. This pins every model's
answers to the voice text they were written with, asks for every catalog
model, and checks the case the script feeds the model."""
from _harness import check  # noqa: I001 - first: temp stores

import json
import re

from src.services import curator_voice as cv
from src.services import tone_examples as te
from src.services.i18n import LANGUAGES, dictionary

data = json.loads(te.EXAMPLES_FILE.read_text(encoding="utf-8"))
have = data["models"]
REDO = "run scripts/tone_examples.py --missing, read every answer, then --write"

missing = [m for m in te.models() if m not in have]
check(f"every catalog curator model has answers - a model was added? {REDO}", not missing, missing)
stale = [m for m, by in have.items() if by.get("voice_hash") != te.voice_hash()]
check(f"every model's answers were written with today's voices - a voice changed? {REDO}",
      not stale, stale)
holes = [f"{m}/{lang}.{v}" for m, by in have.items() for lang in LANGUAGES for v in cv.VOICES
         if not ((by.get(lang) or {}).get(v) or "").strip()]
check("each model answers in every voice and every UI language", not holes, holes)
check("the default model is in the catalog and in the file",
      te.DEFAULT_MODEL in te.models() and te.DEFAULT_MODEL in have)
check("the service reads the file as it is", te.examples() == data)
check("a model the file has shows its own answers; any other the default's",
      te.example_model("gemma4:31b") == "gemma4:31b" and te.example_model("my-own-model:7b") == te.DEFAULT_MODEL
      and te.example_model(None) == te.DEFAULT_MODEL)
check("en: the answers talk to the member, about nobody else (no he/she)",
      not any(re.search(r"\b(he|she|his|her|him)\b", by["en"][v], re.I)
              for by in have.values() for v in cv.VOICES))

for lang in LANGUAGES:
    d = dictionary(lang)
    check(f"{lang}: the question and the title line are UI text, the answers are not",
          d.get("tone.example.ask") and te.TITLE in (d.get("tone.example.who") or "")
          and not any(re.fullmatch(r"tone\.example\..+\.(friendly|neutral|elite)", k) for k in d))

msgs = te.messages("elite", "de", dictionary("de")["tone.example.ask"])
system = msgs[0]["content"]
check("the case carries its own metadata and watch line (the chat refuses to invent a film)",
      "[VERIFIED METADATA" in system and f"Item: '{te.TITLE}' (1983)" in system and te.WATCH in system)
check("...in the voice and language asked for, with the member's question last",
      cv.chat_tone("elite") in system and msgs[-1] == {"role": "user", "content": dictionary("de")["tone.example.ask"]})
check("every voice changes the system prompt",
      len({te.messages(v, "en", "q")[0]["content"] for v in cv.VOICES}) == len(cv.VOICES))

check.done()
