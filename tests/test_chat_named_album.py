"""The album a chat message names: which dossier the reply gets, by what goes
in and what comes out. Lidarr's album list and the dossier itself are faked.

    python tests/test_chat_named_album.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
import logging

import src.services.album_dossier as album_dossier
import src.services.enrichment_state as enrichment_state

ALBUMS = [{"title": "Opus Two"}, {"title": "Opus Two Live"}, {"title": "Opus One"},
          {"title": "Duo"}, {"title": None}]
asked = []


def lists(albums, artist=True):
    async def fake(name):
        asked.append(("albums", name))
        return ({"id": 1} if artist else None), albums
    return fake


def builds(text):
    async def fake(user_id, artist, title, *, owner):
        asked.append(("dossier", user_id, artist, title, owner))
        return text
    return fake


def down(error):
    async def fake(*args, **kwargs):
        raise error
    return fake


def named(message, albums=lists(ALBUMS), dossier=builds("DOSSIER-D")):
    """(the text, [(level, log line)]) for a message about Artist A."""
    asked.clear()
    enrichment_state._CRASH_TRACEBACKS.clear()
    records = []
    grab = logging.Handler(logging.DEBUG)
    grab.emit = records.append
    log = album_dossier.logger
    saved = album_dossier._lidarr_artist_albums, album_dossier.build_album_dossier, log.level
    album_dossier._lidarr_artist_albums, album_dossier.build_album_dossier = albums, dossier
    log.addHandler(grab)
    log.setLevel(logging.DEBUG)
    try:
        text = asyncio.run(album_dossier.named_album_block(7, "Artist A", message, owner=True))
    finally:
        album_dossier._lidarr_artist_albums, album_dossier.build_album_dossier = saved[:2]
        log.removeHandler(grab)
        log.setLevel(saved[2])
    return text, [(r.levelno, r.getMessage()) for r in records]


ASK = "Is opus one worth keeping?"
LISTED = [("albums", "Artist A")]

got = named(ASK)
check("a named album: its dossier on lines of its own", got[0] == "\nDOSSIER-D\n", got)
check("...logged with album and artist",
      got[1] == [(logging.INFO, "[chat] album dossier attached: 'Opus One' (Artist A)")], got)
check("...asked for this user, this artist and the title as Lidarr writes it",
      asked == LISTED + [("dossier", 7, "Artist A", "Opus One", True)], asked)

for name, message, title in (
        ("the longest title wins", "opus two live, or not?", "Opus Two Live"),
        ("punctuation around it does not matter", 'Keep "Opus Two"?', "Opus Two")):
    named(message)
    check(name, asked[1:] == [("dossier", 7, "Artist A", title, True)], asked)

for name, message in (("no album named", "Is this artist any good?"),
                      ("only part of a word", "The opus oneself wrote"),
                      ("a title under four characters", "What about Duo?")):
    got = named(message)
    check(f"{name}: nothing, and no dossier is built", got == ("", []) and asked == LISTED, (got, asked))

for name, albums in (("the artist has no albums", lists([])), ("Lidarr does not know the artist", lists([], False))):
    got = named(ASK, albums)
    check(f"{name}: nothing", got == ("", []) and asked == LISTED, (got, asked))
for text in (None, ""):
    got = named(ASK, dossier=builds(text))
    check(f"the dossier is {text!r}: nothing, not logged as attached", got == ("", []), got)

CRASH = [(logging.WARNING, "[chat] album dossier top-up crashed for 'Artist A': ValueError('fake outage')")]
for name, fakes in (("the album list", {"albums": down(ValueError("fake outage"))}),
                    ("the dossier", {"dossier": down(ValueError("fake outage"))})):
    got = named(ASK, **fakes)
    check(f"{name} fails: the reply does without it, with a warning", got == ("", CRASH), got)

check.done()
