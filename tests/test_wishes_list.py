"""The Wanted list's rows: what each wish says about itself (the deleted
flag, the SoulSync note, the library state) and the list's SoulSync flag.

    python tests/test_wishes_list.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import types
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy.orm import sessionmaker

import src.database.connection as conn_mod
import src.services.lyrics as lyr
import src.services.music_catalog_sync as mcs
import src.services.soulsync_client as ss
from src.database.models import Base, MusicWish, User
from src.routers import library as lib
from src.services.soulsync_client import norm_name

from _checks import memory_engine

_engine = memory_engine()
Base.metadata.create_all(_engine)
_Session = sessionmaker(bind=_engine)


@contextmanager
def _sess():
    s = _Session()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


conn_mod.get_db_session = _sess

with _sess() as db:
    db.add_all([User(id=1, plex_user_id="1", plex_username="owner", is_admin=True),
                User(id=2, plex_user_id="2", plex_username="", is_admin=False)])
with _sess() as db:
    db.add_all([
        MusicWish(id=1, user_id=2, title="Artist DX", mbid="mb-dead", source="rec",
                  created_at=datetime(2026, 1, 2, 3, 4, 5)),
        MusicWish(id=2, user_id=1, title="Artist CX, The", source="backlog",
                  soulsync='{"sent": 3, "added": 2}', created_at=datetime(2026, 1, 1)),
        MusicWish(id=3, user_id=1, title="Artist Bad Note", soulsync="{not json",
                  created_at=datetime(2025, 12, 31)),
        MusicWish(id=4, user_id=1, title="Artist Gone", created_at=datetime(2026, 2, 1),
                  resolved_at=datetime(2026, 2, 2)),
    ])

saved = (lyr.plex_artist_lookup, mcs.music_tombstones, ss._configured)
lyr.plex_artist_lookup = lambda name=None, mbid=None: {"k": 1} if name == "Artist CX, The" else None
mcs.music_tombstones = lambda: ({"mb-dead"}, {norm_name("Artist CX, The")})
ss._configured = lambda: False
member = types.SimpleNamespace(id=2, is_admin=False)
try:
    out = lib.list_wishes(member)
    rows = {w["id"]: w for w in out["wishes"]}
    check("only open wishes, newest first", [w["id"] for w in out["wishes"]] == [1, 2, 3],
          [w["id"] for w in out["wishes"]])
    check("total counts the open wishes", out["total"] == 3)
    check("soulsync_ready answers from the SoulSync config", out["soulsync_ready"] is False)
    check("a row carries exactly the documented keys",
          set(rows[1]) == {"id", "title", "mbid", "source", "note", "created_at", "in_library",
                           "deleted", "wished_by", "own", "can_remove", "soulsync"}, sorted(rows[1]))
    check("created_at is ISO", rows[1]["created_at"] == "2026-01-02T03:04:05")
    check("deleted by MBID", rows[1]["deleted"] is True)
    check("deleted by normalised name", rows[2]["deleted"] is True and rows[3]["deleted"] is False)
    check("in_library from the Plex artist index",
          rows[2]["in_library"] is True and rows[1]["in_library"] is False)
    check("a wisher without a name reads 'user <id>'", rows[1]["wished_by"] == "user 2")
    check("own / can_remove for a member",
          rows[1]["own"] is True and rows[1]["can_remove"] is True and rows[2]["can_remove"] is False)
    check("the SoulSync note is parsed", rows[2]["soulsync"] == {"sent": 3, "added": 2})
    check("an unreadable or missing note is None",
          rows[3]["soulsync"] is None and rows[1]["soulsync"] is None)

    ss._configured = lambda: True

    def _boom():
        raise RuntimeError("db locked")
    mcs.music_tombstones = _boom
    out = lib.list_wishes(types.SimpleNamespace(id=1, is_admin=True))
    check("soulsync_ready follows the config", out["soulsync_ready"] is True)
    check("an unreadable tombstone table flags nothing",
          not any(w["deleted"] for w in out["wishes"]))
    check("the owner may remove every wish", all(w["can_remove"] for w in out["wishes"]))
finally:
    lyr.plex_artist_lookup, mcs.music_tombstones, ss._configured = saved

check.done()
