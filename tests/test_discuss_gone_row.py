"""A play discussed from the history page whose row is gone still anchors.

The sync deletes stored copies of one viewing (services/reused_keys
.drop_copies). A history page loaded before that hands the chat the id of a
copy; the discussion then started with no title at all. Now the anchor falls
back to the title the page sent, still only among the member's own rows.

Every title here is invented.

    python tests/test_discuss_gone_row.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
from datetime import datetime
from types import SimpleNamespace

conn = app_db()

import src.routers.chat as chat  # noqa: E402
import src.services.media_enricher as me  # noqa: E402
from src.database.models import User, WatchHistoryEntry  # noqa: E402

with conn.get_db_session() as db:
    a, b = User(plex_user_id="g-1", plex_username="One"), User(plex_user_id="g-2", plex_username="Two")
    db.add_all([a, b])
    db.commit()
    A, B = a.id, b.id
    row = WatchHistoryEntry(user_id=A, plex_user_id="g-1", plex_item_id="k1", title="Paper Lanterns",
                            series_title="Lantern Coast", media_type="anime", season=1, episode=4,
                            viewed_at=datetime(2026, 11, 2, 20, 0), completed=True)
    db.add_all([row, WatchHistoryEntry(user_id=B, plex_user_id="g-2", plex_item_id="k9",
                                       title="Other Thing", series_title="Copper Sky",
                                       media_type="show", season=1, episode=1,
                                       viewed_at=datetime(2026, 11, 3), completed=True)])
    db.commit()
    KEPT = row.id

me.build_verified_data = lambda *a, **kw: None


def ctx(history_id, series="Lantern Coast"):
    return SimpleNamespace(kind="watched_title", type=None, action=None, category="anime",
                           history_id=history_id, series_title=series, title=None,
                           tmdb_id=None, message_id=None, proposal_id=None)


block, anchor, _ = asyncio.run(chat._build_discuss_context_block(ctx(KEPT), A))
check("the row's own id anchors as before", anchor == "Lantern Coast" and "S1E4" in block,
      (anchor, block[:200]))
block, anchor, _ = asyncio.run(chat._build_discuss_context_block(ctx(KEPT + 500), A))
check("a deleted copy's id falls back to the title the page sent",
      anchor == "Lantern Coast" and "S1E4" in block, anchor)
block, anchor, _ = asyncio.run(chat._build_discuss_context_block(ctx(KEPT + 500, "Copper Sky"), A))
check("...and only among the member's own plays", not block and not anchor, (anchor, block[:80]))

check.done()
