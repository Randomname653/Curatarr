"""One-tap actions under a chat reply and on recommendation cards (stage 2 of
docs/UX_RETENTION_DESIGN.md, 2.1 / 2.2, C4-C6): the reply's **bold** library
titles get Open on the server, + Watchlist and Keep; an owned recommendation
opens on the member's server. Deterministic: exact library names, the
ledger's server key, no model.

Every title here is invented.

    python tests/test_title_actions.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import logging
from datetime import datetime
from types import SimpleNamespace

conn = app_db()

from src.database.models import CachedRecommendation, LibraryItem, ProtectedMedia, User  # noqa: E402
from src.services import title_actions as ta  # noqa: E402

# ── finding the titles ──────────────────────────────────────────────────────

reply = ("**Film AQ** fits best, the same patient mystery. Or **Film BO**, lighter. "
         "**Film AQ** again, and **Signal** on its own, and **Not In The Library**.")
check("the bold spans, in order, once each",
      ta.bold_titles(reply) == ["Film AQ", "Film BO", "Signal", "Not In The Library"])
INDEX = [("film aq", "Film AQ", "movie"), ("film bo", "Film BO", "show"),
         ("film bi", "Film BI", "movie"), ("artist ae", "Artist AE", "music")]
check("a span must BE a library title - 'Signal' is not 'Film BI', unknown names get nothing",
      ta.match(ta.bold_titles(reply), INDEX) == [("Film AQ", "movie"), ("Film BO", "show")])
check("a name held as a film and as a series gives both, each with its own category",
      ta.match(["**Series AQ**".strip("*")], [("series aq", "Series AQ", "movie"),
                                                    ("series aq", "Series AQ", "show")])
      == [("Series AQ", "movie"), ("Series AQ", "show")])
check("at most four rows", len(ta.match([f"t{i}" for i in range(9)],
                                        [(f"t{i}", f"T{i}", "movie") for i in range(9)])) == ta.MAX_TITLES)
check("no bold, no rows", ta.for_reply(1, "Plain words about Film AQ.", lambda: INDEX) == [])

with conn.get_db_session() as db:
    u = User(plex_user_id="ta-1", plex_username="Member")
    other = User(plex_user_id="ta-2", plex_username="Owner", is_admin=True)
    db.add_all([u, other])
    db.commit()
    UID, OWNER = u.id, other.id
    db.add(LibraryItem(plex_rating_key="1234", media_type="movie", title="Film AQ"))
    db.add(LibraryItem(plex_rating_key="77", media_type="movie", title="Film BI"))
    db.add(LibraryItem(plex_rating_key="999", media_type="movie", title="Film BO",
                       gone_at=datetime(2026, 1, 1)))                     # left the library
    db.add(ProtectedMedia(user_id=UID, identifier="Film BO", title="Film BO", category="show",
                          source="manual"))
    db.commit()

got = ta.for_reply(UID, reply, lambda: INDEX)
check("each match carries the ledger's server key and whether the member keeps it already",
      got == [{"title": "Film AQ", "category": "movie", "key": "1234", "protected": False},
              {"title": "Film BO", "category": "show", "key": None, "protected": True}], got)
check("music has no ledger key, a title the ledger lost has none either",
      ta.for_reply(UID, "**Artist AE**", lambda: INDEX)[0]["key"] is None)

# ── Keep, in one tap ────────────────────────────────────────────────────────

from src.routers import home  # noqa: E402
from src.services import pillars  # noqa: E402

first = asyncio.run(home.keep(home.KeepBody(title="Film AQ", category="movie"),
                              user=SimpleNamespace(id=UID)))
again = asyncio.run(home.keep(home.KeepBody(title="Film AQ", category="movie"),
                              user=SimpleNamespace(id=UID)))
with conn.get_db_session() as db:
    rows = [(r.source, r.category) for r in db.query(ProtectedMedia).filter(
        ProtectedMedia.user_id == UID, ProtectedMedia.identifier == "Film AQ")]
    judge_sees = pillars._other_users_keeps(db, OWNER, {"title": "Film AQ"}, "movie")
check("Keep writes one protection, as the chat's keep-detector does, and is idempotent",
      first == {"ok": True, "already": False} and again == {"ok": True, "already": True}
      and rows == [("manual", "movie")], rows)
check("the deletion judge reads a member's Keep as the household's", judge_sees == ["Member"], judge_sees)

# A film and a series of one name: keeping the one is not keeping the other.
DUO = [("series aq", "Series AQ", "movie"), ("series aq", "Series AQ", "show")]
asyncio.run(home.keep(home.KeepBody(title="Series AQ", category="movie"), user=SimpleNamespace(id=UID)))
duo = {r["category"]: r["protected"] for r in ta.for_reply(UID, "**Series AQ**", lambda: DUO)}
check("Keep on the film shows the film as kept, not the series of the same name",
      duo == {"movie": True, "show": False}, duo)
series = asyncio.run(home.keep(home.KeepBody(title="Series AQ", category="show"), user=SimpleNamespace(id=UID)))
duo = {r["category"]: r["protected"] for r in ta.for_reply(UID, "**Series AQ**", lambda: DUO)}
check("...and the series is kept with its own tap, a protection of its own",
      series == {"ok": True, "already": False} and duo == {"movie": True, "show": True}, (series, duo))
with conn.get_db_session() as db:
    db.add(ProtectedMedia(user_id=UID, identifier="Placeholder EU", title="Placeholder EU", category=None, source="manual"))
    db.commit()
both = ta.for_reply(UID, "**Placeholder EU**", lambda: [("placeholder eu", "Placeholder EU", "movie"), ("placeholder eu", "Placeholder EU", "show")])
check("a keep without a category (the chat's keep-detector) holds for both",
      [r["protected"] for r in both] == [True, True]
      and asyncio.run(home.keep(home.KeepBody(title="Placeholder EU", category="show"), user=SimpleNamespace(id=UID)))
      == {"ok": True, "already": True}, both)

# ── links: the chat frame and the recommendation cards ──────────────────────

import src.services.media_server as media_server  # noqa: E402
import src.services.plex_playlists as plex_playlists  # noqa: E402
from src.services import server_links  # noqa: E402


async def _mid(force=False):
    return "MACHINE"

_saved = (plex_playlists.get_machine_identifier, media_server.active_kind)
plex_playlists.get_machine_identifier = _mid
media_server.active_kind = lambda settings=None: "plex"
try:
    items = [{"key": "1234"}, {"key": None}, {"key": "radarr:12"}]
    asyncio.run(server_links.attach_links(items))
    row = asyncio.run(ta.title_row(UID, "**Film BI** or **Artist AE**, **Film BO** too", lambda: INDEX))
    with conn.get_db_session() as db:
        db.add_all([CachedRecommendation(user_id=UID, category="movie", lane="library", title="Film AQ",
                                         confidence=0.9, plex_rating_key="1234"),
                    CachedRecommendation(user_id=UID, category="movie", lane="discovery", title="Placeholder ES",
                                         confidence=0.8, plex_rating_key="5150")])
        db.commit()
    from src.routers import recommendations as recs_router
    out = asyncio.run(recs_router._get_recommendations_impl("movie", 8, False, "cache", None,
                                                            SimpleNamespace(id=UID, is_admin=False)))
finally:
    plex_playlists.get_machine_identifier, media_server.active_kind = _saved
check("a Plex key links through app.plex.tv; no key, or an arr key, no link",
      items[0]["link"] == server_links.PLEX_WEB.format(mid="MACHINE", key="1234")
      and "link" not in items[1] and "link" not in items[2], items)
check("a reply's row: a link where the ledger has a key, never the key itself",
      row == [{"title": "Film BI", "category": "movie", "protected": False,
               "link": server_links.PLEX_WEB.format(mid="MACHINE", key="77")},
              {"title": "Artist AE", "category": "music", "protected": False},
              {"title": "Film BO", "category": "show", "protected": True}], row)
by = {r["title"]: r for r in out["recommendations"]}
check("an owned recommendation opens on the server; a discovery pick has no link; no key leaks",
      by["Film AQ"]["link"].endswith("key=%2Flibrary%2Fmetadata%2F1234")
      and "link" not in by["Placeholder ES"] and all("_key" not in r for r in out["recommendations"]), by)

# A failed machine-id lookup is remembered briefly: Plex away must not make
# every link-wanting GET wait for the /identity timeout again.
asked = []


async def _gone(force=False):
    asked.append(1)
    return None

_saved = (plex_playlists.get_machine_identifier, media_server.active_kind)
plex_playlists.get_machine_identifier = _gone
media_server.active_kind = lambda settings=None: "plex"
server_links._miss["until"] = 0.0
try:
    for _ in range(3):
        asyncio.run(server_links.attach_links([{"key": "1234"}]))
    server_links._miss["until"] = 0.0           # the window over: it asks again
    asyncio.run(server_links.attach_links([{"key": "1234"}]))
finally:
    plex_playlists.get_machine_identifier, media_server.active_kind = _saved
    server_links._miss["until"] = 0.0
check("no machine id: asked once, then remembered until the window passes", len(asked) == 2, asked)

# ── the row never costs the turn ────────────────────────────────────────────

warned = []


class _Grab(logging.Handler):
    def emit(self, record):
        warned.append((record.levelname, record.getMessage()))


def _down():
    raise ValueError("fake outage")


grab = _Grab()
ta.logger.addHandler(grab)
try:
    none = asyncio.run(ta.title_row(UID, "**Not In The Library**", lambda: INDEX))
    check("a reply without a library title: no row, no warning", none == [] and warned == [], (none, warned))
    broken = asyncio.run(ta.title_row(UID, "**Film AQ**", _down))
    check("a library that cannot be read: no row, one warning",
          broken == [] and warned == [("WARNING", "[chat] title actions unavailable: fake outage")], (broken, warned))
finally:
    ta.logger.removeHandler(grab)

check.done()
