"""A played song says nothing about an artist of the same name.

Music rows keep the song in ``title`` and the artist in ``series_title``.
Matching an artist against both hid "Artist A" from discovery, shielded it
from deletion and gave it plays, because a song called "Artist A" had played.

    python tests/test_music_song_title_artist.py
"""
from _harness import check  # noqa: I001 - first: temp stores

from datetime import datetime, timedelta

from _checks import memory_engine
from sqlalchemy.orm import sessionmaker

import src.database.connection as conn
from src.database.models import Base, User, WatchHistoryEntry as W

engine = memory_engine()
Base.metadata.create_all(engine)
conn.engine = engine
conn.SessionLocal.configure(bind=engine)

from src.services import pillars, recommendations_engine as eng  # noqa: E402
from src.services.library_memory import seen_index  # noqa: E402
from src.services.watch_status import watched_lookup  # noqa: E402

NOW = datetime.utcnow()


def row(key, title, parent, kind):
    return W(user_id=1, plex_user_id="1", plex_item_id=key, title=title, series_title=parent,
             media_type=kind, viewed_at=NOW - timedelta(days=3), completed=True)


with sessionmaker(bind=engine)() as db:
    db.add(User(id=1, plex_user_id="1", plex_username="owner"))
    db.add_all([row("1", "Artist A", "Artist B", "music"),     # a song named like an artist
                row("2", "Film A", None, "movie"),
                row("3", "Series A part 1", "Series A", "show")])
    db.commit()

seen = seen_index(1, "music")["titles"]
check("discovery: the played artist is known", "artist b" in seen)
check("discovery: the song's namesake is not", "artist a" not in seen, seen)
all_titles = seen_index(1)["titles"]
check("without a category the same holds", "artist b" in all_titles and "artist a" not in all_titles, all_titles)
check("films and series still match by title", {"film a", "series a"} <= all_titles, all_titles)

recent = eng._load_deletion_inputs(1, "music", [])["recent_watched"]
check("deletion: only the played artist is in use", recent == {"Artist B"}, recent)
recent = eng._load_deletion_inputs(1, "movie", [])["recent_watched"]
check("deletion: a film played lately still is", "Film A" in recent, recent)

from src.services.user_language import set_setting  # noqa: E402
for lang, name in (("de", "German"), ("en", "English")):
    set_setting(1, lang)
    check(f"deletion: the note on a card is written in {name}, the owner's setting",
          f"Respond in {name}" in eng._load_deletion_inputs(1, "movie", [])["lang_directive_str"])

with sessionmaker(bind=engine)() as db:
    check("judge: the namesake has no plays", pillars._owner_watch(db, 1, {"title": "Artist A"}, "music") is None)
    check("judge: the played artist has one",
          (pillars._owner_watch(db, 1, {"title": "Artist B"}, "music") or {}).get("count") == 1)
    check("judge: a film matches by its title",
          (pillars._owner_watch(db, 1, {"title": "Film A"}, "movie") or {}).get("count") == 1)

got = watched_lookup(1, ["Artist A", "Artist B"], category="music")
check("chat: plays go to the artist, not the namesake", set(got) == {"Artist B"} and got["Artist B"]["count"] == 1, got)
check("chat: a film is found by its title", "Film A" in watched_lookup(1, ["Film A"], category="movie"))
check.done()
