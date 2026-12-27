"""The owner's free chat knows who else in the household watches a title
(services/chat_title_knowledge.household_use_block).

The deletion judge and the proposal cards had the other members' use
(pillar III); free chat did not, and could call a show another member
watches regularly a deletion candidate. The owner gets the raw counts; a
member's chat does not (household compare stays opt-in; pinned in
test_chat_title_knowledge and test_chat_turn_characterisation).

    python tests/test_chat_household.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from datetime import datetime

from sqlalchemy.orm import sessionmaker  # noqa: E402

from src.database.models import Base, User, WatchHistoryEntry as W  # noqa: E402
from src.services.chat_title_knowledge import household_use_block  # noqa: E402


from _checks import memory_engine  # noqa: E402
engine = memory_engine()
Base.metadata.create_all(engine)
db = sessionmaker(bind=engine)()
db.add(User(id=1, plex_user_id="1", plex_username="Jane Doe", is_admin=True))
db.add(User(id=2, plex_user_id="2", plex_username="Sam"))
for i in range(5):
    db.add(W(user_id=2, plex_user_id="2", plex_item_id=f"e{i}", title=f"Ep {i}", series_title="Series A",
             media_type="show", season=1, episode=i + 1, viewed_at=datetime(2026, 3, i + 1), completed=True))
db.add(W(user_id=2, plex_user_id="2", plex_item_id="e0", title="Ep 0", series_title="Series A",
         media_type="show", season=1, episode=1, viewed_at=datetime(2026, 3, 8), completed=True))
db.add(W(user_id=1, plex_user_id="1", plex_item_id="x", title="Ep 0", series_title="Series A",
         media_type="show", season=1, episode=1, viewed_at=datetime(2026, 2, 1), completed=True))
db.add(W(user_id=2, plex_user_id="2", plex_item_id="k", title="Film A", media_type="movie",
         viewed_at=datetime(2026, 8, 29), completed=True))
db.add(W(user_id=2, plex_user_id="2", plex_item_id="s", title="Title T", series_title="Artist A", media_type="music",
         viewed_at=datetime(2026, 8, 30), completed=True))
db.commit()

b = household_use_block(1, "Series A", db)
check("the other member's episodes, plays and last play, not the owner's own",
      "HOUSEHOLD USE of 'Series A'" in b and "Sam: 5 distinct episodes (6 plays, last 2026-03-08)" in b
      and "Jane" not in b)
check("...with the rule that the household outranks the owner's taste", "outranks the owner's taste" in b)
check("a film a member finished", "Sam: finished it (1 plays" in household_use_block(1, "Film A", db))
check("nobody else watched it: nothing", household_use_block(1, "Film J", db) == "")
check("a song of the same name is no use of the title", household_use_block(1, "Title T", db) == "")
db.close()

check.done()
