"""A library whose shelves the model could not design keeps last week's.

The weekly collections task designs the shelves library by library and then
pushes them. A library the model gave no usable answer for (a timeout, cut
JSON, themes in another shape) is not an emptied one: its shelves stay, and
the other libraries still get their new ones.

    python tests/test_collection_unanswered.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json

import src.services.data_custodian as dc
import src.services.media_server as ms
import src.services.media_server.jellyfin_writes as jw
import src.services.plex_playlists as pp
import src.services.recommendations_engine as eng
from src.database.models import LibraryConfig, MediaTechProfile, User
from src.services.app_state import get_state, set_state
from src.services.plex_collections import COLLECTION_PREFIX

SECTIONS = {"movie": "10", "show": "11", "anime": "12"}

with app_db().get_db_session() as db:
    db.add(User(plex_user_id="1", plex_username="owner", is_admin=True))
    for cat, sec in SECTIONS.items():
        db.add(LibraryConfig(plex_section_key=sec, plex_section_title=cat, media_category=cat,
                             plex_section_type="movie" if cat == "movie" else "show"))
        for i in range(12):
            db.add(MediaTechProfile(title=f"{cat} {i}", media_type=cat, plex_rating_key=f"{sec}{i:02d}"))
    db.commit()


def themes(cat: str) -> list:
    return [{"title": f"New {cat}", "description": "One line.", "items": [f"{cat} {i}" for i in range(6)]}]


answers: dict = {}


async def _llm(prompt, max_tokens=800, **_kw):
    cat = next(c for c in SECTIONS if f"OWNED {c} library" in prompt)
    return answers[cat]


async def _no_poster(*_a, **_kw):
    return None


class Server:
    """Both adapters' collection calls, over one dict {key: (section, title)}."""

    def __init__(self):
        self.shelves = {f"old-{c}": (s, f"{COLLECTION_PREFIX}Old {c}") for c, s in SECTIONS.items()}

    async def collections(self, prefix="", *, library_key=None):
        return [{"key": k, "title": t} for k, (s, t) in self.shelves.items()
                if library_key in (None, s)]

    async def write_collection(self, lib, title, keys, *, summary="", reuse_key=None, sort_title=None):
        key = reuse_key or f"new-{title}"
        self.shelves[key] = (lib.key, title)
        return key

    async def show_collection(self, *_a, **_kw):
        pass

    async def upsert_collection(self, _lib, title, keys, **_kw):
        self.shelves[f"new-{title}"] = (None, title)
        return f"new-{title}"

    async def collections_view_ready(self):
        return True

    async def remove_collection(self, key):
        del self.shelves[key]

    def names(self) -> list:
        return sorted(t.removeprefix(COLLECTION_PREFIX) for _s, t in self.shelves.values())


eng._call_llm = _llm
pp.push_poster = _no_poster
dc._collections_ready = lambda: (True, 300, 200)


def week(kind: str, **odd) -> tuple:
    """One run with last week's three shelves in place: (outcome, the shelves
    after it, the titles in the snapshot). ``odd``: raw answers by category."""
    server = Server()
    ms.active_kind = lambda: kind
    ms.get_adapter = lambda: server
    jw._adapter = lambda _a=None: server
    set_state("curatarr_collections", json.dumps({"designs": [
        {"title": t, "section_key": s, "rating_key": k} for k, (s, t) in server.shelves.items()]}))
    answers.update({c: json.dumps(themes(c)) for c in SECTIONS})
    answers.update(odd)
    try:
        outcome = asyncio.run(dc._run_collections())
    except Exception as e:  # noqa: BLE001 - the outcome under test
        outcome = type(e).__name__
    snap = json.loads(get_state("curatarr_collections"))["designs"]
    return outcome, server.names(), sorted(d["title"].removeprefix(COLLECTION_PREFIX) for d in snap)


KEPT = ["New anime", "New movie", "Old show"]
for kind in ("plex", "jellyfin"):
    out = week(kind)
    check(f"{kind}: every library answered, every shelf is new",
          out == (True, ["New anime", "New movie", "New show"], ["New anime", "New movie", "New show"]), out)
    for what, raw in (
        ("no answer", None),
        ("cut JSON", json.dumps(themes("show"))[:-20]),
        ("an object instead of a list", json.dumps({"themes": "none"})),
        ("themes that are bare names", json.dumps(["Quiet Nights"])),
        ("a theme without known titles", json.dumps([{"title": "X", "items": ["Film A", "Film B"]}])),
        ("titles as objects", json.dumps([{"title": "X", "items": [{"name": "Film A"}]}])),
        ("a shelf name that is no text", json.dumps([{**themes("show")[0], "title": {"en": "X"}}])),
    ):
        out = week(kind, show=raw)
        check(f"{kind}, {what} for the series: their shelf stays, the others are new",
              out == (True, KEPT, KEPT), out)
    out = week(kind, show=json.dumps(["Quiet Nights", *themes("show")]))
    check(f"{kind}: one odd theme next to a good one costs only itself",
          out[:2] == (True, ["New anime", "New movie", "New show"]), out)
    out = week(kind, movie=None, show=None, anime=None)
    check(f"{kind}: no library answered, the run fails and nothing changes",
          out[:2] == ("TaskFailed", ["Old anime", "Old movie", "Old show"]), out)

check.done()
