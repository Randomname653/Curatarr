"""The tone example: one invented member's question about an invented film,
answered by the curator in each voice. Settings > Account > Tone and the
start card "How should I talk to you?" show it, so a member hears the three
voices before picking one (services/curator_voice).

The answers are written ONCE, on the maintainer's machine, by
``scripts/tone_examples.py`` with the real chat system prompt
(services/chat_prompt) and the real metadata block around this case, once
per curator model, and kept in their own file, ``EXAMPLES_FILE``
(frontend/examples/tone_examples.json: models -> language -> voice, and the
voice hash each model's answers were written with). Never per
install, never per page view. The app reads whichever
models the file holds: a new model needs a new run of the script
(``--missing`` writes the catalog models without current answers), no code.
The setup wizard shows the model the owner just picked, Settings and the
start card the model this install runs (``example_model``). Each model's
``voice_hash`` pins the voice text its answers were written with:
tests/test_tone_examples.py fails when a voice changes or a catalog model
has no answers, so they get written again, and read, before they ship.

Everything here is made up: the film, its people, the member. The chat
refuses to invent facts about a title it has no data for (rule 4), so the
case carries its own [VERIFIED METADATA] block and a watch line.
"""
from __future__ import annotations

import hashlib
import json
from typing import Optional

from src.paths import frontend_root
from src.services import curator_voice

EXAMPLES_FILE = frontend_root() / "examples" / "tone_examples.json"

TITLE = "Film AC"
METADATA = {
    "year": 1983,
    "director": "Person BB",
    "cast": ["Person BH", "Person AK", "Person BN"],
    "genres": ["Drama"],
    "country": "Sweden",
    "runtime": "141 min",
    "overview": ("A lighthouse keeper's last winter on a small island before the light is "
                 "automated, told almost without dialogue."),
    "rating": 7.9,
}
# What the member's own history says, in the chat's own line format.
WATCH = (f"USER WATCH STATUS for '{TITLE}': started twice, stopped at 0:48 and at 1:01 of "
         "2:21; never finished.")
TEMPERATURE = 0.7     # the chat's (tests/benchmarks/tone_bench.py)
NUM_PREDICT = 700
# The rest of the curator bake's sampling: the script calls the base tags,
# so every model answers as its bake would.
TOP_K, TOP_P = 64, 0.95
DEFAULT_MODEL = "gemma4:31b"   # a model off the catalog shows these


def models() -> list[str]:
    """Every curator model the catalog offers: each should have answers."""
    from src.services.model_catalog import CURATOR_MODELS
    return [m["model"] for m in CURATOR_MODELS]


_cache: tuple = (None, {})   # (mtime, data): a rewritten file is read again


def examples() -> dict:
    """The file: {"models": {tag: {"voice_hash", lang: {voice: text}}}};
    empty models when it is missing or broken (the UI then shows none)."""
    global _cache
    empty = {"models": {}}
    try:
        mtime = EXAMPLES_FILE.stat().st_mtime
        if _cache[0] != mtime:
            data = json.loads(EXAMPLES_FILE.read_text(encoding="utf-8"))
            _cache = (mtime, data if isinstance(data.get("models"), dict) else empty)
        return _cache[1]
    except (OSError, ValueError, AttributeError):
        return empty


def example_model(model: Optional[str]) -> str:
    """The model whose answers stand for ``model``: its own when the file
    has them, else the default model's."""
    m = (model or "").strip()
    return m if m in examples()["models"] else DEFAULT_MODEL


def voice_hash() -> str:
    """The hash of the voice text as it is now."""
    h = hashlib.sha256()
    for v in curator_voice.VOICES:
        h.update(v.encode())
        h.update(curator_voice.IDENTITY[v].encode())
        h.update(curator_voice.chat_tone(v).encode())
    return h.hexdigest()


def messages(voice: str, lang: str, question: str) -> list[dict]:
    """The chat turn the example is written from: the production system
    prompt in ``voice`` around this case's metadata and watch line, then
    the member's ``question`` (the dictionary's tone.example.ask)."""
    from src.routers.chat import _build_hidden_context
    from src.services.chat_prompt import build_system_prompt
    hidden = _build_hidden_context(TITLE, METADATA, domain="movie") + "\n" + WATCH + "\n"
    system = build_system_prompt(voice=voice, user_lang=lang, ui_lang=lang,
                                 active_title=TITLE, hidden_metadata_context=hidden)
    return [{"role": "system", "content": system}, {"role": "user", "content": question}]
