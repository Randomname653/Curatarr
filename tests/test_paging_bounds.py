"""Paging bounds on read endpoints that took ``limit`` / ``offset`` raw.

    python tests/test_paging_bounds.py

SQLite reads a negative LIMIT as "no limit", so ``limit=-1`` turned a page
into the whole table:

* /api/chat/history returned the whole thread;
* /api/library/spotify-backlog read every artist, dropped the last one
  (``rows[:-1]``) and put every name into one IN();
* /api/enrichment/profiles sliced its list with a negative offset/limit,
  and leaked its cache connection when a profile row raised.

Each now clamps like its siblings (/items, /findings): a bad value gives a
sane page, never a 422 a caller did not get before.
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

from datetime import datetime, timedelta
from types import SimpleNamespace

app_db()

from src.database.connection import get_db_session  # noqa: E402
from src.database.models import (  # noqa: E402
    ConversationMessage, EnrichmentStatus, User, WatchHistoryEntry,
)

T0 = datetime(2026, 11, 1, 20, 0, 0)

with get_db_session() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner", is_admin=True))
    db.flush()
    for i in range(5):
        db.add(ConversationMessage(user_id=1, thread_id="general", role="user",
                                   content=f"m{i}", created_at=T0 + timedelta(minutes=i)))
        for n in range(i + 1):          # artist i has i+1 plays: a stable order
            db.add(WatchHistoryEntry(
                user_id=1, plex_user_id="1", plex_item_id=f"spotify:{i}:{n}", title=f"Song {n}",
                series_title=f"Artist {i}", media_type="music", source="spotify",
                viewed_at=T0 + timedelta(hours=i, minutes=n)))
        db.add(EnrichmentStatus(plex_rating_key=f"rk{i}", title=f"Film {i}",
                                media_category="movie", enriched=True,
                                enriched_at=T0 + timedelta(days=i)))

owner = SimpleNamespace(id=1, is_admin=True)

# ── chat history ────────────────────────────────────────────────────────────
from src.routers.chat import get_chat_history  # noqa: E402

with get_db_session() as db:
    full = get_chat_history(limit=-1, thread_id="general", user=owner, db=db)
    two = get_chat_history(limit=2, thread_id="general", user=owner, db=db)
check("chat history: limit=-1 is one message, not the whole thread",
      len(full["messages"]) == 1, len(full["messages"]))
check("...a normal page is unchanged", len(two["messages"]) == 2)

# ── spotify backlog ─────────────────────────────────────────────────────────
import src.routers.library as lib  # noqa: E402
import src.services.lyrics as lyrics  # noqa: E402

lyrics.plex_artists = lambda: []          # no Plex music index in a test
neg = lib.spotify_backlog(limit=-1, user=owner)
page = lib.spotify_backlog(limit=3, user=owner)


def _names(res):
    return [a.get("artist_name") for a in res.get("artists", [])]


check("spotify backlog: limit=-1 is one artist, not every artist minus the last",
      len(neg.get("artists", [])) == 1, neg)
check("...and it is the most played one", _names(neg) == ["Artist 4"], _names(neg))
check("...a normal page is unchanged", len(page.get("artists", [])) == 3)

# ── enrichment profiles ─────────────────────────────────────────────────────
import src.routers.enrichment as enr  # noqa: E402

res = enr.browse_profiles(category="movie", limit=-5, offset=-3, source="watch_history", user=owner)
check("profiles: negative limit/offset give the first page of one",
      [p["title"] for p in res["profiles"]] == ["Film 4"] and res["total"] == 5, res)
res = enr.browse_profiles(category="movie", limit=2, offset=1, source="watch_history", user=owner)
check("...a normal page is unchanged", [p["title"] for p in res["profiles"]] == ["Film 3", "Film 2"])

closed = []
real_rows = enr._profile_rows
import src.cache.metadata_cache as mc  # noqa: E402
_RealMC = mc.MetadataCache


class _TrackedCache(_RealMC):
    def __del__(self):                 # count the explicit close, not GC's
        pass

    def close(self):
        closed.append(True)
        return super().close()


def _boom(cache, page, profiles):
    raise RuntimeError("a malformed profile")


mc.MetadataCache = _TrackedCache
enr._profile_rows = _boom
raised = False
try:
    enr.browse_profiles(category="movie", limit=2, offset=0, source="watch_history", user=owner)
except RuntimeError:
    raised = True
finally:
    mc.MetadataCache, enr._profile_rows = _RealMC, real_rows
check("profiles: an error on the page still closes the cache connection",
      raised and closed, (raised, closed))


class _Cache:
    def get_cache(self, key):
        return {"response": {"overview": None, "genres": []}}

    def close(self):
        pass


out: list = []
enr._profile_rows(_Cache(), [("k", "Film", None, "watch_history")], out)
check("profiles: a stored overview of None is an empty summary, not a TypeError",
      out[0]["plot_summary"] == "")

check.done()
