"""Switching an install between Plex and Jellyfin (docs/JELLYFIN_DESIGN.md §8, phase 5).

On a Plex install whose tables carry Plex keys (and *arr ids, Spotify URIs,
Netflix refs, ext-script keys and a TMDB-only doc id beside them):

- the dry run matches every title (external ids, the file below the library
  root, the double episode Jellyfin keeps as one item), the users by name,
  the libraries by kind and name - and changes NOTHING;
- an unmatched user blocks --write unless skipped;
- --write backs the database up, re-keys every server-key column, leaves
  every other value alone (a TMDB doc id that looks like a Plex key
  included), re-keys open deletion proposals with a deep link, copies the
  vectors and moves the facets, drops the app state naming old server
  objects, files both sides and the users in the id memory, flips the
  setting, writes a completed manifest; an unfinished manifest blocks the
  next run;
- --undo puts every value back exactly (the double episode's two rows too),
  vectors under their old ids with no twins left, the setting back;
- Plex -> Jellyfin -> Plex by two rebinds ends where it began, except what
  Jellyfin itself merged (both halves of a double episode come back as the
  first);
- --sync-state marks finished plays played and Plex ratings >= 8 as likes.

    python tests/test_rebind.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

import asyncio
import json
import os
import stat
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_TMP = Path(tempfile.mkdtemp())

from datetime import datetime  # noqa: E402

from sqlalchemy import text  # noqa: E402

import src.database.connection as conn_mod  # noqa: E402
from src.database.models import Base  # noqa: E402
app_db()

from media_server_fixtures import JellyfinWriteServer, plex_transport  # noqa: E402
from src.services.media_server import rebind  # noqa: E402
from src.services.media_server.jellyfin_adapter import JellyfinAdapter  # noqa: E402
from src.services.media_server.plex_adapter import PlexAdapter  # noqa: E402


JANE, SAM = "b0c1d2e3f405162738495a6b7c8d9e0f", "c1d2e3f405162738495a6b7c8d9e0fa1"
FILM_A, HOME = "4b1d2f3e5a6c7b8d9e0f1a2b3c4d5e6f", "5c2e3f4a6b7d8c9e0f1a2b3c4d5e6f70"
DUSKWOOD, SERIES_A, DOUBLE = "9a8b7c6d5e4f30211203f4e5d6c7b8a9", "2a3b4c5d6e7f80910a1b2c3d4e5f6071", "3b4c5d6e7f8091a20b1c2d3e4f506172"
ARTIST_E, TRACK_G, TRACK_H = "6d7e8f90a1b2c3d4e5f60718293a4b5c", "8f90a1b2c3d4e5f60718293a4b5c6d7e", "90a1b2c3d4e5f60718293a4b5c6d7e8f"
LIB_MOV = "f137a2dd21bbc1b99aa5c0f6bf02a805"
T = "2026-10-01 20:00:00"
SEED = """
INSERT INTO users (id, plex_user_id, plex_username, is_admin, is_active) VALUES
  (1, '12345678', 'jane', 1, 1), (2, '87654321', 'Sam', 0, 1);
INSERT INTO library_config (id, plex_section_key, plex_section_title, plex_section_type, media_category) VALUES
  (1, '1', 'Movies', 'movie', 'movie'), (2, '2', 'TV Shows', 'show', 'show'), (3, '3', 'Music', 'artist', 'music');
INSERT INTO watch_history (id, user_id, plex_user_id, plex_item_id, title, media_type, viewed_at, source) VALUES
  (1, 1, '12345678', '1001', 'Film A', 'movie', '{T}', NULL),
  (2, 1, '12345678', '1002', 'Home Movie', 'movie', '{T}', NULL),
  (3, 1, '12345678', '2003', 'Series A', 'show', '{T}', NULL),
  (4, 1, '12345678', '2004', 'Episode Two', 'show', '{T}', NULL),
  (5, 1, '12345678', '2005', 'Episode Three', 'show', '{T}', NULL),
  (6, 1, '12345678', '3003', 'Track G', 'music', '{T}', NULL),
  (7, 1, '12345678', 'spotify:track:1111AAAA2222BBBB3333cc', 'Song', 'music', '{T}', 'spotify'),
  (8, 1, '12345678', 'netflix:aaaaaaaaaaaaaaaaaaaaaaaa', 'Film NE', 'movie', '{T}', 'netflix'),
  (9, 2, '87654321', '1001', 'Film A', 'movie', '{T}', NULL),
  (10, 1, '1', '3004', 'Track H', 'music', '{T}', NULL);
INSERT INTO enrichment_status (id, plex_rating_key, title, media_category, enriched) VALUES
  (1, '1001', 'Film A', 'movie', 1), (2, '2001', 'Duskwood', 'show', 1), (3, 'radarr:12', 'Film EI', 'movie', 1),
  (4, 'ext-script:artist_e', 'Artist E', 'music', 1);
INSERT INTO media_tech_profiles (id, plex_rating_key, media_type, title) VALUES (1, '1001', 'movie', 'Film A'), (2, '2001', 'show', 'Duskwood');
INSERT INTO library_items (id, plex_rating_key, media_type, title) VALUES (1, '1001', 'movie', 'Film A');
INSERT INTO cached_recommendations (id, user_id, category, lane, title, plex_rating_key) VALUES (1, 1, 'movie', 'library', 'Film A', '1001');
INSERT INTO swipe_ratings (id, user_id, category, doc_id, seen, want) VALUES
  (1, 1, 'movie', '1001', 1, 0), (2, 1, 'movie', '1002', 1, 0), (3, 1, 'movie', 'radarr:12', 1, 0);
INSERT INTO plex_ratings (id, user_id, plex_item_id, media_type, rating) VALUES (1, 1, '3003', 'track', 10.0);
INSERT INTO deletion_proposals (id, user_id, media_id, title, service, status, arr_url) VALUES
  (1, 1, '3001', 'Artist E', 'plex', 'pending', 'http://plex/old'), (2, 1, '3001', 'Artist E', 'plex', 'deleted', 'http://plex/old'),
  (3, 1, '12', 'Film A', 'radarr', 'pending', 'http://radarr/12');
INSERT INTO app_state (key, value) VALUES ('rec_playlist_push:user_id=1', '{{"movie": {{}}}}'), ('keep_me', 'x');
""".replace("{T}", T)
with conn_mod.engine.begin() as c:
    for stmt in [s for s in SEED.split(";") if s.strip()]:
        c.execute(text(stmt))
    c.execute(text("INSERT INTO nanogenres (id, grp, idx, centroid, version, built_at) VALUES (1, 'show', 0, x'00', 1, '2026-10-01')"))
    c.execute(text("INSERT INTO title_nanogenres (id, parent, title, nanogenre_id, assigned_at) VALUES (1, '2001', 'Duskwood', 1, '2026-10-01')"))


def columns() -> dict:
    out = {}
    with conn_mod.engine.connect() as c:
        for table, col in rebind.ITEM_COLUMNS + rebind.DOC_COLUMNS + rebind.USER_COLUMNS + rebind.LIBRARY_COLUMNS:
            out[f"{table}.{col}"] = sorted(c.execute(text(f"SELECT id, {col} FROM {table}")).fetchall())
        out["proposals"] = sorted(c.execute(text("SELECT id, media_id, service, arr_url FROM deletion_proposals")).fetchall())
        out["app_state"] = sorted(c.execute(text("SELECT key, value FROM app_state WHERE key NOT LIKE 'jellyfin%'")).fetchall())
    return out


class FakeChroma:
    def __init__(self):
        self.docs = {"1001": ("v1", {"title": "Film A"}, "d1"), "2001": ("v2", {"title": "Duskwood"}, "d2"),
                     "1002": ("v3", {"title": "a TMDB-only doc"}, "d3")}
        self.facets = {"1001": 3, "2001": 2}

    def copy(self, pairs):
        done = [(o, n) for o, n in pairs if o in self.docs]
        for o, n in done:
            self.docs[n] = self.docs[o]
        return done

    def delete(self, ids):
        for i in ids:
            self.docs.pop(i, None)

    def rekey_facets(self, pairs):
        moved = 0
        for o, n in pairs:
            if o in self.facets and n not in self.facets:
                self.facets[n] = self.facets.pop(o)
                moved += 1
        return moved


flips = []
run = asyncio.run
before = columns()
plex = PlexAdapter("http://plex:32400", "plex-token", transport=plex_transport())
SRV = JellyfinWriteServer()
jf = JellyfinAdapter("http://jf:8096", "jf-key", transport=SRV.transport())

print("\n-- the dry run --")
plan = run(rebind.build_plan("plex", "jellyfin", jf, source_adapter=plex))
check("every title matched, the double episode's two Plex episodes onto Jellyfin's one item",
      plan.items == {"1001": FILM_A, "1002": HOME, "2003": SERIES_A, "2004": DOUBLE, "2005": DOUBLE,
                     "2001": DUSKWOOD, "3001": ARTIST_E, "3003": TRACK_G, "3004": TRACK_H}
      and not plan.conflicts and not plan.unmatched)
check("by external id, and the id-less film by its file", plan.methods["file"] == 1 and plan.methods["external_id"] == 8)
check("users by name, libraries by kind and name ('TV Shows' -> 'Shows', the only show library)",
      {u: t for u, (_, t, _) in plan.users.items()} == {1: JANE, 2: SAM}
      and {k: v[1] for k, v in plan.libraries.items()} == {"1": "Movies", "2": "Shows", "3": "Music"})
check("the report counts rows per table; a TMDB-only doc id is no server key",
      plan.tables["watch_history.plex_item_id"] == {"matched": 8, "unmatched": 0}
      and plan.tables["swipe_ratings.doc_id"] == {"matched": 1, "unmatched": 0})
check("the dry run changed nothing", columns() == before)

with conn_mod.engine.begin() as c:
    c.execute(text("INSERT INTO users (id, plex_user_id, plex_username, is_admin, is_active) VALUES (3, '555', 'person pc', 0, 1)"))
blocked = run(rebind.build_plan("plex", "jellyfin", jf, source_adapter=plex))
check("a user with no match blocks --write", blocked.blocking and "person pc" in blocked.blocking[0])
try:
    run(rebind.apply_plan(blocked, target_adapter=jf, chroma=FakeChroma(), backup_root=_TMP / "b0",
                          settings_writer=flips.append))
    refused = False
except RuntimeError:
    refused = True
check("...and apply refuses it", refused and columns()["users.plex_user_id"][-1] == (3, "555"))
plan = run(rebind.build_plan("plex", "jellyfin", jf, source_adapter=plex, skip_users=["Person PC"]))
check("--skip-user lets it through, person pc keeps the same Plex id", not plan.blocking and plan.users_skipped == ["person pc"])

print("\n-- --write --")
before = columns()
chroma = FakeChroma()
mpath = run(rebind.apply_plan(plan, target_adapter=jf, chroma=chroma, backup_root=_TMP / "b1",
                              settings_writer=lambda k: flips.append(k) or "plex-was-blank"))
m = json.loads(mpath.read_text(encoding="utf-8"))
after = columns()
wh = dict(after["watch_history.plex_item_id"])
check("watch history re-keyed; Spotify and Netflix rows untouched",
      wh[1] == FILM_A and wh[2] == HOME and wh[4] == DOUBLE and wh[5] == DOUBLE and wh[9] == FILM_A
      and wh[7].startswith("spotify:") and wh[8].startswith("netflix:"))
check("enrichment, profiles, ledger, recommendations, ratings re-keyed; arr and ext-script keys untouched",
      dict(after["enrichment_status.plex_rating_key"]) == {1: FILM_A, 2: DUSKWOOD, 3: "radarr:12", 4: "ext-script:artist_e"}
      and dict(after["media_tech_profiles.plex_rating_key"]) == {1: FILM_A, 2: DUSKWOOD}
      and dict(after["library_items.plex_rating_key"]) == {1: FILM_A}
      and dict(after["cached_recommendations.plex_rating_key"]) == {1: FILM_A}
      and dict(after["plex_ratings.plex_item_id"]) == {1: TRACK_G})
check("doc ids: an enrichment key moves, a TMDB-only id that looks like a Plex key does not",
      dict(after["swipe_ratings.doc_id"]) == {1: FILM_A, 2: "1002", 3: "radarr:12"}
      and dict(after["title_nanogenres.parent"])[1] == DUSKWOOD)
check("users and their plays' account ids; a Plex local account id stays",
      dict(after["users.plex_user_id"]) == {1: JANE, 2: SAM, 3: "555"}
      and dict(after["watch_history.plex_user_id"])[1] == JANE and dict(after["watch_history.plex_user_id"])[10] == "1")
check("libraries re-keyed with their new names",
      dict(after["library_config.plex_section_key"])[1] == LIB_MOV)
props = {p[0]: p for p in after["proposals"]}
check("the open Plex proposal deletes through Jellyfin now, with a Jellyfin link; history and arr ones untouched",
      props[1][1:3] == (ARTIST_E, "jellyfin") and props[1][3].startswith("http://jf:8096/web/#/details?id=")
      and props[2][1:3] == ("3001", "plex") and props[3][1:3] == ("12", "radarr"))
check("app state naming old server objects is dropped, the rest kept",
      after["app_state"] == [("keep_me", "x")])
check("vectors copied under the new ids and the old ones gone; the TMDB-only doc untouched; facets moved",
      set(chroma.docs) == {FILM_A, DUSKWOOD, "1002"} and chroma.facets == {FILM_A: 3, DUSKWOOD: 2})
check("setting flipped, backup kept, manifest completed",
      flips == ["jellyfin"] and Path(m["backup"]).exists() and m["status"] == "completed"
      and m["settings"] == "plex-was-blank")
if os.name == "posix":
    # The restore point keeps every member's Plex token: 0600 in a 0700
    # folder like the live database, whatever the umask or BACKUP_GROUP_READABLE.
    snap = Path(m["backup"])
    check("the backup is 0600 in a 0700 folder (it carries the tokens)",
          stat.S_IMODE(snap.stat().st_mode) == 0o600 and stat.S_IMODE(snap.parent.stat().st_mode) == 0o700,
          (oct(snap.stat().st_mode), oct(snap.parent.stat().st_mode)))
with conn_mod.engine.connect() as c:
    mem = dict(c.execute(text("SELECT canonical_key, jellyfin_id FROM server_id_map WHERE entity_type='user'")).fetchall())
check("users filed in the id memory", mem == {"user:1": JANE, "user:2": SAM})
(_TMP / "b1" / "rebind-zz").mkdir()
(_TMP / "b1" / "rebind-zz" / "manifest.json").write_text(json.dumps({"status": "running"}))
try:
    run(rebind.apply_plan(plan, target_adapter=jf, chroma=FakeChroma(), backup_root=_TMP / "b1",
                          settings_writer=flips.append))
    second = True
except RuntimeError as e:
    second = "unfinished" not in str(e)
check("an unfinished manifest blocks the next run", not second)
(_TMP / "b1" / "rebind-zz" / "manifest.json").unlink()

print("\n-- --undo --")
with conn_mod.engine.begin() as c:   # a play recorded on Jellyfin after the switch
    c.execute(text(f"INSERT INTO watch_history (id, user_id, plex_user_id, plex_item_id, title, media_type, viewed_at, source) "
                   f"VALUES (11, 1, '{JANE}', '{FILM_A}', 'Film A', 'movie', '2026-10-27 21:00:00', 'jellyfin_session')"))
    # a title first played on Jellyfin: not in the manifest, but the id memory knows its Plex id
    c.execute(text("INSERT INTO server_id_map (entity_type, canonical_key, plex_id, jellyfin_id, "
                   "match_method, last_verified_at) VALUES ('episode', 'tvdb-ep:999001', '7777', "
                   "'abcdefabcdefabcdefabcdefabcdef01', 'external_id', '2026-10-28 21:00:00')"))
    c.execute(text(f"INSERT INTO watch_history (id, user_id, plex_user_id, plex_item_id, title, media_type, viewed_at, source) "
                   f"VALUES (12, 1, '{JANE}', 'abcdefabcdefabcdefabcdefabcdef01', 'New', 'anime', '2026-10-28 21:00:00', 'jellyfin_session')"))
u = run(rebind.undo(mpath, chroma=chroma, settings_writer=flips.append))
back = columns()
wh_back = dict(back["watch_history.plex_item_id"])
check("every value is back, the double episode's two rows each to its own Plex episode",
      {k: v for k, v in back.items() if k != "watch_history.plex_item_id" and k != "watch_history.plex_user_id"}
      == {k: v for k, v in before.items() if k != "watch_history.plex_item_id" and k != "watch_history.plex_user_id"}
      and wh_back[4] == "2004" and wh_back[5] == "2005" and wh_back[1] == "1001")
check("...and the play recorded after the switch comes along", wh_back[11] == "1001"
      and dict(back["watch_history.plex_user_id"])[11] == "12345678")
check("...and so does a play of a title first seen after the switch, by the id memory",
      wh_back[12] == "7777")
check("vectors back under the old ids, no twins left; facets back; setting back",
      set(chroma.docs) == {"1001", "2001", "1002"} and chroma.facets == {"1001": 3, "2001": 2}
      and flips[-1] == "plex" and json.loads(mpath.read_text())["status"] == "undone")
check("undoing twice does nothing", run(rebind.undo(mpath, chroma=chroma, settings_writer=flips.append)) == {"skipped": "already undone"})

print("\n-- there and back again --")
with conn_mod.engine.begin() as c:
    c.execute(text("DELETE FROM watch_history WHERE id = 11"))
start = columns()
chroma = FakeChroma()
plan = run(rebind.build_plan("plex", "jellyfin", jf, source_adapter=plex, skip_users=["person pc"]))
run(rebind.apply_plan(plan, target_adapter=jf, chroma=chroma, backup_root=_TMP / "b2", settings_writer=flips.append))
back_plan = run(rebind.build_plan("jellyfin", "plex", plex, source_adapter=jf, skip_users=["person pc"]))
check("the way back matches every Jellyfin key (the double episode to its first Plex episode), "
      "users by the plex.tv ids the id memory kept",
      back_plan.items.get(DOUBLE) == "2004" and back_plan.items.get(FILM_A) == "1001" and not back_plan.unmatched
      and not back_plan.blocking
      and {u: (t, h) for u, (_, t, h) in back_plan.users.items()} == {1: ("12345678", "id_memory"), 2: ("87654321", "id_memory")})


async def _refused_by_plextv():
    raise RuntimeError("plex.tv /api/v2/user: HTTP 401")


_saved_acc = plex.account_users
plex.account_users = _refused_by_plextv
try:
    no_list = run(rebind.build_plan("jellyfin", "plex", plex, source_adapter=jf, skip_users=["person pc"]))
finally:
    plex.account_users = _saved_acc
check("plex.tv refusing the server token: the way back still matches every user by the id memory, and says so",
      {u: (t, h) for u, (_, t, h) in no_list.users.items()} == {1: ("12345678", "id_memory"), 2: ("87654321", "id_memory")}
      and no_list.report()["users_listed"] is False and not no_list.blocking)
run(rebind.apply_plan(back_plan, target_adapter=plex, chroma=chroma, backup_root=_TMP / "b3", settings_writer=flips.append))
end = columns()
merged_row = dict(end["watch_history.plex_item_id"])[5]
end_wh = dict(end["watch_history.plex_item_id"])
end_wh[5] = "2005"
check("Plex -> Jellyfin -> Plex ends where it began, except what Jellyfin merged (row 5 on 2004)",
      merged_row == "2004" and sorted(end_wh.items()) == start["watch_history.plex_item_id"]
      and {k: v for k, v in end.items() if k not in ("watch_history.plex_item_id", "proposals", "app_state")}
      == {k: v for k, v in start.items() if k not in ("watch_history.plex_item_id", "proposals", "app_state")})
check("the proposal came back to Plex too", dict((p[0], p[1:3]) for p in end["proposals"])[1] == ("3001", "plex"))
check("vectors under the Plex ids again", set(chroma.docs) == {"1001", "2001", "1002"})

print("\n-- --sync-state --")
st = run(rebind.sync_watched_state(plan, jf))
check("towards Jellyfin: finished plays marked, Plex 10/10 liked",
      "marked_played" in st and st["failed"] == 0)
from src.services.media_server.jellyfin_history import SWITCH_MARKS  # noqa: E402
from src.services.app_state import get_state as _gs  # noqa: E402


class _MarkingJellyfin:
    def __init__(self):
        self.marked = []

    async def user_states(self, who):
        return []

    async def mark_played(self, who, key):
        self.marked.append(key)

    async def set_like(self, who, key):
        pass


with conn_mod.engine.begin() as c:
    c.execute(text("INSERT INTO watch_history (id, user_id, plex_user_id, plex_item_id, title, media_type, "
                   "viewed_at, source, completed) VALUES (41, 1, :u, :k, 'Film A', 'movie', :t, NULL, 1)"),
              {"u": JANE, "k": FILM_A, "t": T})
to_jf = rebind.Plan(source="plex", target="jellyfin")
to_jf.users = {1: ("12345678", JANE, "name")}
mj = _MarkingJellyfin()
st_jf = run(rebind.sync_watched_state(to_jf, mj))
_note = json.loads(_gs(SWITCH_MARKS) or "{}")
check("...and the marks are noted, so Jellyfin's history tiers do not read them as plays",
      mj.marked == [FILM_A] and st_jf["marked_played"] == 1 and _note.get("keys") == [FILM_A]
      and _note["from"] <= _note["to"])
with conn_mod.engine.begin() as c:
    c.execute(text("DELETE FROM watch_history WHERE id = 41"))

# Towards Plex: the Jellyfin period's finished plays become played marks,
# per account; the next Plex sync does not read them as viewings.
now = datetime.utcnow().isoformat(sep=" ")
with conn_mod.engine.begin() as c:
    c.execute(text("UPDATE users SET plex_token = 'tok-sam' WHERE id = 2"))
    c.execute(text("INSERT INTO watch_history (id, user_id, plex_user_id, plex_item_id, title, media_type, "
                   "viewed_at, source, completed) VALUES "
                   "(31, 2, '87654321', '1002', 'Home Movie', 'movie', :now, 'jellyfin_session', 1), "
                   "(32, 2, '87654321', '1001', 'Film A', 'movie', '2020-01-01 20:00:00', 'jellyfin_session', 1), "
                   "(33, 1, '12345678', '1001', 'Film A', 'movie', :now, 'jellyfin_poll', 1), "
                   "(34, 2, '87654321', '2003', 'Series A', 'show', :now, 'jellyfin_session', 0), "
                   "(35, 2, '87654321', '1003', 'Film EI', 'movie', :now, 'plex', 1)"), {"now": now})
scrobbled = []


async def _fake_scrobble(url, token, key, *, transport=None):
    scrobbled.append((token, key))


import src.services.plex_playlists as _pp  # noqa: E402


async def _fake_server_token(user):
    # plex.tv's resources list: the server's own token for this account
    return f"srv-{user.plex_token}" if user.plex_token else None


saved_scrobble, saved_server_token = rebind._plex_scrobble, _pp.server_token
rebind._plex_scrobble, _pp.server_token = _fake_scrobble, _fake_server_token
try:
    st = run(rebind.sync_watched_state(back_plan, plex, backup_root=_TMP / "b2"))
finally:
    rebind._plex_scrobble, _pp.server_token = saved_scrobble, saved_server_token
check("towards Plex: a finished Jellyfin-period play is marked played with its member's server token "
      "(a Plex Home member's account token would mark it in the owner's account)",
      ("srv-tok-sam", "1002") in scrobbled and st["marked_played"] == len(scrobbled)
      and not any(t == "tok-sam" for t, _k in scrobbled))
check("...not a play from before the move to Jellyfin, not an unfinished one",
      not any(k in ("2003",) for _t, k in scrobbled) and scrobbled.count(("srv-tok-sam", "1001")) == 0)
check("...and a member without a Plex sign-in is counted, not marked", st["no_plex_sign_in"] == 1)
check("...and a play Plex itself recorded is not marked again", not any(k == "1003" for _t, k in scrobbled))
from src.services.app_state import get_state  # noqa: E402
from src.services.plex_sync import drop_switch_marks  # noqa: E402
note = get_state(rebind.PLEX_SWITCH_MARKS)
ts = json.loads(note)["from"]
entries = [{"ratingKey": "1002", "lastViewedAt": int(ts)}, {"ratingKey": "1002", "lastViewedAt": int(ts) - 86400},
           {"ratingKey": "2001", "lastViewedAt": int(ts)}]
check("the next Plex sync drops the marks the switch set, and nothing else",
      drop_switch_marks(entries, note) == 1 and [e["ratingKey"] for e in entries] == ["1002", "2001"]
      and drop_switch_marks(entries, None) == 0)

print("\n-- the web page's picks --")
with conn_mod.engine.begin() as c:
    c.execute(text("INSERT INTO library_config (id, plex_section_key, plex_section_title, plex_section_type, "
                   "media_category) VALUES (9, '9', 'Old Films', 'photo', 'movie')"))
p2 = run(rebind.build_plan("plex", "jellyfin", jf, source_adapter=plex, skip_users=["person pc"]))
check("a library with no counterpart by kind or name is a gap the page offers a dropdown for",
      ("9", "Old Films", "photo") in p2.library_gaps and any(k == LIB_MOV for k, _t, _kd in p2.target_libraries)
      and p2.target_users)
p3 = run(rebind.build_plan("plex", "jellyfin", jf, source_adapter=plex, skip_users=["person pc"],
                           map_library={"9": LIB_MOV}))
check("...and the admin's pick maps it", p3.libraries.get("9", (None,))[0] == LIB_MOV and not p3.library_gaps)
with conn_mod.engine.begin() as c:
    c.execute(text("DELETE FROM library_config WHERE id = 9"))

print("\n-- towards Plex: plex.tv accounts --")
acc = run(plex.account_users())
check("the plex.tv list: the owner and the Home user / friend, by plex.tv id (not /accounts' local ids)",
      [(u.key, u.name, u.is_admin) for u in acc] == [("12345678", "jane", True), ("87654321", "Sam", False)])

print("\n-- the CLI --")
cli = (ROOT / "scripts/rebind_server.py").read_text(encoding="utf-8")
check("dry run by default, --write / --undo / --map-user / --skip-user / --accept-suggestions / --sync-state",
      all(f in cli for f in ("--write", "--undo", "--map-user", "--skip-user", "--accept-suggestions", "--sync-state"))
      and "Dry run - nothing changed" in cli)
check("--write and --undo refuse while Curatarr answers on its port",
      "if (args.write or args.undo) and _server_running():" in cli)

check.done()
