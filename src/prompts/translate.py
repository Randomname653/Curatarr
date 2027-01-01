"""The prompt that turns a stored English text into a member's language.

Text only. services/translations decides which texts and stores the result.
"""
from __future__ import annotations


# Read by: the curator model, once per stored text and language.
# Filled in: the name of the language (str.format).
# Why: what the curator reads again stays in English, one source for every language; only the
# screen gets a translation. "Not word for word": word for word gave stiff sentences.
TRANSLATE = (
    "You translate short texts of a media app from English into {language}. Write what a native "
    "speaker would write, not word for word. Keep the meaning, the tone and the length; add nothing, "
    "leave nothing out, make no statement stronger or weaker. Address the reader informally (German: "
    "du). Keep titles, names and numbers as they are, and genre names that {language} speakers use in "
    "English (hardstyle, slasher, anime). JSON: {{\"text\": \"...\"}}")
