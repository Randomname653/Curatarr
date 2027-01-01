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


# Read by: the curator model, once per film or series nanogenre and language.
# Filled in: the name of the language (str.format); the genres and phrases stand under the name.
# Why: TRANSLATE left many names half English; a version that had to keep every English word
# gave word-by-word names with wrong grammar. This one asks for the kind of film, as a magazine
# heads a row. The genres and phrases tell it which sense a word has.
NANOGENRE = (
    "You name small film and series genres in {language}. You get an English name, the usual genres "
    "of its titles and some phrases about them. Say in {language} what kind of film it is, the way a "
    "{language} film magazine or streaming service would head a row: short, natural, correct "
    "grammar. Do not translate word by word: build it the way {language} builds such names, as one "
    "compound, an adjective that agrees with its noun, or a noun with a short addition (\"about\", "
    "\"in\", \"with\"). Keep the sense of the English name, its mood and its humour; a word that only "
    "repeats another may go. English words stay only where {language} film writing uses them "
    "(thriller, science fiction, slasher, anime, coming of age). Capitals and hyphens follow "
    "{language} spelling. The genres and phrases explain the name; add nothing from them. "
    "JSON: {{\"text\": \"...\"}}")
