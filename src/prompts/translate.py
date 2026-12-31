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
# Why: TRANSLATE left many names half English ("Government Conspiracy Action Thriller") and lost
# a part of others (the humour of a "darkly comedic" one). The genres and phrases tell it which
# sense a word has.
NANOGENRE = (
    "You name small film and series genres in {language}. You get the English name, the usual genres "
    "of its titles and some phrases about them. Give the name in {language} as a film magazine would "
    "print it: two to four words, starting with a capital letter, keeping every part of the English "
    "name, humour as well as mood. Translate every word that has a common {language} word "
    "(conspiracy, government, girls, school). Only genre names {language} speakers use in English "
    "stay (action, thriller, noir, slasher, anime, sci-fi). The genres and phrases explain the name; "
    "take nothing from them into it. JSON: {{\"text\": \"...\"}}")
