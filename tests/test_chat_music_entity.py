"""A chat question about a musician lands on the musician (services/chat_entity,
services/chat_context): without Lidarr the household's artists come from the
Plex music index, a name written as the artist writes it counts as naming a
title, and German music words put music first in the cascade.

Every name and message here is invented.

    python tests/test_chat_music_entity.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import time

from src.services import chat_context as cx
from src.services import chat_entity as ce
from src.services import lyrics

PLEX = [{"name": "Band QX"}, {"name": "Love"}, {"name": "Artist Z"}, {"name": "Artist Z Trio"},
        {"name": "Abc"}, {"name": "QXZ"}, {"name": ""}, {"name": "1991"}, {"name": "thrown"}]
reads = []


def fake_plex():
    reads.append(1)
    return PLEX


lyrics.plex_artists = fake_plex


def fresh(items):
    ce._LIB_TITLE_INDEX.update(ts=time.time() + 3600, items=items)
    ce._MUSIC_NAMES.update(ts=0.0, names={})


# ── the names: Plex when Lidarr has none, Lidarr's when it has ──────────────
fresh([("film qz", "Film QZ", "movie")])
names = ce.music_artist_names()
check("without Lidarr the Plex music index names the artists",
      names.get("band qx") == "Band QX" and "abc" not in names and "" not in names
      and "1991" not in names and "thrown" not in names, names)
check("a short name written in capitals is kept", names.get("qxz") == "QXZ", names)
ce.music_artist_names()
check("the names are kept for a while, not read per message", len(reads) == 1, reads)

fresh([("artist ly", "Artist LY", "music")])
check("with Lidarr its artists are the names", ce.music_artist_names() == {"artist ly": "Artist LY"})

# ── naming an artist in a message ───────────────────────────────────────────
fresh([])
check.table("artist named in a message", [
    ("a question with no title pattern", "Did Band QX ever win a major award?", "Band QX"),
    ("German", "Mit wem hat Band QX zusammengearbeitet?", "Band QX"),
    ("the longer name wins", "Which Artist Z Trio album is best?", "Artist Z Trio"),
    ("a one-word name in its own spelling", "What do you think of Love?", "Love"),
    ("the same word in lower case is no mention", "I love this one", None),
    ("a one-word name opening the message is sentence case", "Love it, thanks", None),
    ("a name in lower case is no mention", "did band qx win anything", None),
    ("a short name in capitals", "Did QXZ ever win a music award?", "QXZ"),
    ("the short name in normal case is a word", "Did Qxz ever win a music award?", None),
    ("an all-caps message names no short artist", "DID QXZ EVER WIN AN AWARD?", None),
    ("nothing named", "What should I watch tonight?", None),
], ce.music_artist_in)
check.table("which title the turn takes", [
    ("a longer name over a model miss", (None, "Artist Z Trio", "Was Artist Z Trio good?"), "Artist Z Trio"),
    ("a longer name over a part of it", ("Artist Z", "Artist Z Trio", ""), "Artist Z Trio"),
    ("the model's other title stays", ("Film QZ", "Artist Z Trio", ""), "Film QZ"),
    ("a one-word name next to a music word", (None, "Love", "Did Love win a prize?"), "Love"),
    ("a one-word name next to a German music word", (None, "Love", "Welches Album von Love?"), "Love"),
    ("a one-word name alone is left to the model", (None, "Love", "What do you think of Love?"), None),
    ("no artist, the model's answer", ("Film QZ", None, "a prize"), "Film QZ"),
], lambda a: ce.prefer_artist(*a))
check("an artist of the household is music", ce.is_music_artist("band qx")
      and not ce.is_music_artist("Film QZ"))

# ── the cascade hears German music words ────────────────────────────────────
check.table("cascade order", [
    ("Musikpreis", "Hat Band QX einen Musikpreis gewonnen?", ["music", "movie", "show", "anime"]),
    ("Sänger", "Mit wem hat der Sänger zusammengearbeitet?", ["music", "movie", "show", "anime"]),
    ("no music word, no change", "Mit wem hat Gruppe QX zusammengearbeitet?",
     ["movie", "show", "anime", "music"]),
], lambda m: cx._domain_cascade(m))

check.done()
