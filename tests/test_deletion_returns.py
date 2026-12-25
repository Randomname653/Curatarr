"""Deleted items that came back, and the SoulSync ban of a deleted artist.

A read-only check of the deletions so far. Radarr and Sonarr deletes carry an
import-list exclusion, so an id match is rare. A title match can be real (an
item back after its delete, its proposal without a TMDb id) or another work
of the same name, in the library long before the delete. Hence: an id match
counts whenever the item is there, a title match only when the title is
unique and the item was added after the delete.

    python tests/test_deletion_returns.py
"""
import _harness  # noqa: F401,I001 - first: temp stores

import asyncio
import json
import pathlib
import sys
import types
from datetime import datetime

_ROOT = pathlib.Path(__file__).resolve().parents[1]

from contextlib import contextmanager  # noqa: E402

from sqlalchemy.orm import sessionmaker  # noqa: E402

from _checks import memory_engine, with_users  # noqa: E402
import src.routers.recommendations as recs  # noqa: E402
import src.services.deletion_candidates as dc  # noqa: E402
import src.services.deletion_actions as da  # noqa: E402
import src.services.deletion_returns as dr  # noqa: E402
import src.services.deletion_stance as ds  # noqa: E402
from src.database.models import Base, DeletionProposal  # noqa: E402

DELETED_AT = datetime(2026, 4, 3, 12, 0)


def _db():
    # StaticPool: the code under test opens its own sessions on worker threads
    engine = memory_engine()
    Base.metadata.create_all(engine)
    with_users(engine, 1, 2)
    return sessionmaker(bind=engine)()


@contextmanager
def _bound(db):
    """get_db_session (dr's lazy import and recs' module name) on db's engine."""
    import src.database.connection as conn
    make = sessionmaker(bind=db.get_bind())

    @contextmanager
    def session():
        s = make()
        try:
            yield s
            s.commit()
        finally:
            s.close()
    real = (conn.get_db_session, recs.get_db_session, da.get_db_session)
    conn.get_db_session = recs.get_db_session = da.get_db_session = session
    try:
        yield
    finally:
        conn.get_db_session, recs.get_db_session, da.get_db_session = real


def _p(db, i, title, cat, service, **kw):
    p = DeletionProposal(id=i, user_id=kw.pop("user_id", 1), title=title, category=cat,
                         service=service, media_id=str(i), reason="r", confidence=0.6,
                         storage_mb=100, status=kw.pop("status", "deleted"),
                         resolved_at=kw.pop("resolved_at", DELETED_AT), **kw)
    db.add(p)
    return p


def _movie(i, title, tmdb, added):
    return {"id": i, "title": title, "tmdbId": tmdb, "added": added,
            "statistics": {"sizeOnDisk": 2 * 1048576 * 1024}}


def _radarr(*items):
    return {"radarr": dr._Index("radarr", list(items)), "sonarr": None, "lidarr": None}


def test_an_id_match_counts_and_says_whether_it_ever_left():
    db = _db()
    back = _p(db, 1, "Film A", "movie", "radarr", tmdb_id=900001)
    stayed = _p(db, 2, "Film C", "movie", "radarr", tmdb_id=900002)
    new = dr.apply_matches([back, stayed], _radarr(
        _movie(501, "Film A", 900001, "2026-04-10T08:00:00Z"),
        _movie(77, "Film C", 900002, "2024-01-01T00:00:00Z")))
    assert new == ["Film A", "Film C"], new
    a, b = json.loads(back.returned_info), json.loads(stayed.returned_info)
    assert a["kind"] == "returned" and a["match"] == "id" and a["media_id"] == "501", a
    assert a["state"] == "open" and a["size_mb"] == 2048.0 and a["service"] == "radarr"
    assert back.returned_at == datetime(2026, 4, 10, 8, 0)
    assert b["kind"] == "still_there", b


def test_a_title_match_needs_a_unique_title_added_after_the_delete():
    db = _db()
    meridian = _p(db, 1, "Film D", "movie", "radarr")              # legacy: no tmdb id
    skin = _p(db, 2, "Film E", "movie", "radarr")
    twins = _p(db, 3, "Film B", "movie", "radarr")
    other = _p(db, 4, "Film F", "movie", "radarr", tmdb_id=900003)
    idx = _radarr(
        _movie(10, "Film D", 900004, "2026-04-04T09:00:00Z"),
        _movie(11, "Film E", 1, "2025-05-11T00:00:00Z"),            # another film, older
        _movie(12, "Film B", 900007, "2026-06-10T00:00:00Z"),
        _movie(13, "Film B", 900008, "2026-06-11T00:00:00Z"),
        _movie(14, "Film F", 900005, "2026-06-01T00:00:00Z"))           # a later film of the same name
    new = dr.apply_matches([meridian, skin, twins, other], idx)
    assert new == ["Film D"], new
    assert json.loads(meridian.returned_info)["match"] == "title"
    assert skin.returned_info is None and twins.returned_info is None and other.returned_info is None


def test_kept_and_deleted_again_are_never_reopened_and_a_gone_return_clears():
    db = _db()
    kept = _p(db, 1, "Film A", "movie", "radarr", tmdb_id=900001,
              returned_info=json.dumps({"state": "kept"}))
    again = _p(db, 2, "Film C", "movie", "radarr", tmdb_id=900002,
               returned_info=json.dumps({"state": "deleted_again", "new_proposal_id": 9}))
    gone = _p(db, 3, "Film G", "movie", "radarr", tmdb_id=900006,
              returned_at=datetime(2026, 6, 1), returned_info=json.dumps({"state": "open"}))
    new = dr.apply_matches([kept, again, gone], _radarr(
        _movie(1, "Film A", 900001, "2026-06-01T00:00:00Z"),
        _movie(2, "Film C", 900002, "2026-06-01T00:00:00Z")))
    assert new == []
    assert json.loads(kept.returned_info)["state"] == "kept"
    assert json.loads(again.returned_info)["state"] == "deleted_again"
    assert gone.returned_info is None and gone.returned_at is None, "left the library again"


def test_an_unreadable_library_leaves_its_returns_alone():
    db = _db()
    p = _p(db, 1, "Series A", "show", "sonarr", tvdb_id=900066,
           returned_at=datetime(2026, 6, 1), returned_info=json.dumps({"state": "open"}))
    assert dr.apply_matches([p], {"sonarr": None}) == []
    assert json.loads(p.returned_info)["state"] == "open"


def test_shows_and_anime_match_on_tvdb_music_on_the_plex_index():
    db = _db()
    show = _p(db, 1, "Series A", "anime", "sonarr", tvdb_id=900066)
    art = _p(db, 2, "Artist A", "music", "plex",
             resolved_at=datetime(2026, 3, 9, 18, 30))
    mbid = _p(db, 3, "Artist B", "music", "lidarr",
              soulsync_ban=json.dumps({"ok": True, "mbid": "m-1"}))
    idx = {
        "sonarr": dr._Index("sonarr", [{"id": 5, "title": "Series A", "tvdbId": 900066,
                                        "added": "2026-07-01T00:00:00Z"}]),
        "lidarr": dr._Index("lidarr", [
            {"id": "910001", "artistName": "Artist A", "foreignArtistId": None,
             "added": "2026-03-10T04:00:00", "_source": "plex",
             "statistics": {"sizeOnDisk": 300 * 1048576}},
            {"id": "77", "artistName": "Artist B (Live)", "foreignArtistId": "m-1",
             "added": "2026-01-01T00:00:00", "_source": "plex"}]),
    }
    new = dr.apply_matches([show, art, mbid], idx)
    assert sorted(new) == ["Artist A", "Artist B", "Series A"], new
    b = json.loads(art.returned_info)
    assert b["service"] == "plex" and b["media_id"] == "910001" and b["match"] == "title", b
    m = json.loads(mbid.returned_info)
    assert m["match"] == "id" and m["kind"] == "still_there", m


def test_open_returns_lists_only_the_owners_open_ones():
    db = _db()
    _p(db, 1, "Film A", "movie", "radarr", returned_at=datetime(2026, 6, 2),
       returned_info=json.dumps({"state": "open", "kind": "returned", "service": "radarr",
                                 "match": "id", "size_mb": 2048}))
    _p(db, 2, "Film C", "movie", "radarr", returned_at=datetime(2026, 6, 3),
       returned_info=json.dumps({"state": "kept"}))
    _p(db, 3, "Film G", "movie", "radarr", user_id=2, returned_at=datetime(2026, 6, 4),
       returned_info=json.dumps({"state": "open"}))
    _p(db, 4, "Series A", "show", "sonarr", returned_at=datetime(2026, 6, 5),
       returned_info=json.dumps({"state": "open", "kind": "still_there"}))
    db.commit()
    out = dr.open_returns(db, 1)
    assert [o["title"] for o in out] == ["Series A", "Film A"], out
    assert out[1]["size_gb"] == 2.0 and out[1]["deleted_at"].startswith("2026-04-03")
    assert [o["title"] for o in dr.open_returns(db, 1, "movie")] == ["Film A"]


def _patch_ss(writes=True, info=None, result=None):
    calls = []

    async def artist_info(name):
        calls.append(("info", name))
        return info

    async def block_artist(name, mbid=None, *, client=None):
        calls.append(("ban", name, mbid))
        return result or {"ok": True, "id": 41, "error": None}
    real = (dr_ss.writes_allowed, dr_ss.artist_info, dr_ss.block_artist)
    dr_ss.writes_allowed = lambda: writes
    dr_ss.artist_info, dr_ss.block_artist = artist_info, block_artist
    return calls, real


def _unpatch(real):
    dr_ss.writes_allowed, dr_ss.artist_info, dr_ss.block_artist = real


import src.services.soulsync_client as dr_ss  # noqa: E402


def test_a_deleted_artist_is_banned_with_its_musicbrainz_id():
    db = _db()
    p = _p(db, 1, "Artist A", "music", "plex")
    calls, real = _patch_ss(info={"musicbrainz_id": "mb-9"})
    try:
        asyncio.run(dr.ban_deleted_artist(p))
    finally:
        _unpatch(real)
    assert calls == [("info", "Artist A"), ("ban", "Artist A", "mb-9")], calls
    ban = json.loads(p.soulsync_ban)
    assert ban["ok"] and ban["id"] == 41 and ban["mbid"] == "mb-9" and ban["error"] is None
    assert dr.ban_held(p) and dr.ban_warning(p) is None


def test_a_failed_ban_is_recorded_and_worded_for_the_owner():
    db = _db()
    p = _p(db, 1, "Artist AX", "music", "lidarr")
    calls, real = _patch_ss(result={"ok": False, "id": None, "error": "SoulSync refused the ban (HTTP 401)"})
    try:
        asyncio.run(dr.ban_deleted_artist(p))
    finally:
        _unpatch(real)
    assert not dr.ban_held(p)
    from src.services.i18n import word
    w = word(dr.ban_warning(p), "en")
    assert "HTTP 401" in w and "Artist AX" in w and "SoulSync" in w, w


def test_an_exception_in_the_ban_never_reaches_the_browser():
    """CodeQL py/stack-trace-exposure : the recorded error goes
    out through ban_warning, so it is a fixed sentence."""
    db = _db()
    p = _p(db, 1, "Artist AX", "music", "lidarr")
    calls, real = _patch_ss()

    async def broken(name):
        raise RuntimeError(r"C:\secret\path\soulsync.json is unreadable")
    dr_ss.artist_info = broken
    try:
        asyncio.run(dr.ban_deleted_artist(p))
    finally:
        _unpatch(real)
    ban = json.loads(p.soulsync_ban)
    assert not ban["ok"] and ban["error"] == "the ban failed inside Curatarr (see the log)", ban
    from src.services.i18n import word
    assert "secret" not in word(dr.ban_warning(p), "en")


def test_no_ban_for_films_or_without_soulsync_writes():
    db = _db()
    film = _p(db, 1, "Film A", "movie", "radarr")
    art = _p(db, 2, "Artist AX", "music", "lidarr")
    calls, real = _patch_ss()
    try:
        asyncio.run(dr.ban_deleted_artist(film))
        dr_ss.writes_allowed = lambda: False
        asyncio.run(dr.ban_deleted_artist(art))
    finally:
        _unpatch(real)
    assert calls == [] and film.soulsync_ban is None and art.soulsync_ban is None


def test_retry_bans_sets_only_the_bans_that_never_held():
    db = _db()
    _p(db, 1, "Artist AX", "music", "lidarr")
    _p(db, 2, "Track AF", "music", "lidarr",
       soulsync_ban=json.dumps({"ok": False, "error": "down"}))
    _p(db, 3, "Artist B", "music", "lidarr", soulsync_ban=json.dumps({"ok": True, "id": 3}))
    _p(db, 4, "Film A", "movie", "radarr")
    _p(db, 5, "Artist BP", "music", "plex", status="pending")
    db.commit()
    calls, real = _patch_ss()
    try:
        with _bound(db):
            out = asyncio.run(dr.retry_bans())
    finally:
        _unpatch(real)
    assert out == {"tried": 2, "held": 2, "failed": []}, out
    assert [c[1] for c in calls if c[0] == "ban"] == ["Artist AX", "Track AF"], calls


def test_the_daily_run_retries_the_bans_first_then_checks():
    """A ban that did not hold (SoulSync down, a rotated
    key) is retried every day, before the returns check, and a failure is a
    warning on the Activity card."""
    from contextlib import contextmanager
    import src.database.connection as conn
    from src.services.task_monitor import task_monitor
    order, cards = [], []

    @contextmanager
    def fake_session():
        yield "db"

    async def bans():
        order.append("bans")
        return {"tried": 2, "held": 1, "failed": ["Artist AX"]}

    async def check():
        order.append("check")
        return {"checked": 9, "open": 1, "new": [], "unreadable": []}
    real = (conn.get_db_session, dr.retry_bans, dr.check_returns, task_monitor.update)
    conn.get_db_session, dr.retry_bans, dr.check_returns = fake_session, bans, check
    task_monitor.update = lambda task, **kw: cards.append(kw)
    try:
        out = asyncio.run(dr.run_daily(task="card"))
    finally:
        conn.get_db_session, dr.retry_bans, dr.check_returns, task_monitor.update = real
    assert order == ["bans", "check"], order
    assert out["ok"] and out["bans"]["failed"] == ["Artist AX"] and out["open"] == 1
    assert cards and cards[-1]["level"] == "warn", cards
    assert "SoulSync bans: 1/2 set" in cards[-1]["message"] and "not blocked: Artist AX" in cards[-1]["message"]
    import src.services.data_custodian as dc
    t = next(t for t in dc._registry() if t.job_id == "deletion_returns")
    assert t.cadence_h == 24.0 and not t.needs_llm and t.takes_task


def test_keep_and_delete_again_endpoints():
    db = _db()
    info = {"state": "open", "kind": "returned", "service": "radarr", "media_id": "501",
            "title": "Film A", "size_mb": 2048, "match": "id"}
    _p(db, 1, "Film A", "movie", "radarr", tmdb_id=900001, returned_at=datetime(2026, 6, 2),
       returned_info=json.dumps(info), arr_url="http://radarr.test/movie/film-a",
       latest_activity_at=datetime(2026, 3, 1))
    _p(db, 2, "Film C", "movie", "radarr", returned_info=json.dumps({**info, "title": "Film C"}))
    db.commit()
    user = types.SimpleNamespace(id=1)
    assert (recs.keep_returned(2, user=user, db=db)) == {"ok": True}
    assert json.loads(db.get(DeletionProposal, 2).returned_info)["state"] == "kept"

    seen = {}

    async def fake_approve(proposal_id, exclude=True, user=None):
        seen["id"] = proposal_id
        seen["exclude"] = exclude
        return {"ok": True, "limbo": False, "status": "deleted"}
    real = recs.approve_deletion
    recs.approve_deletion = fake_approve
    try:
        with _bound(db):
            out = asyncio.run(recs.delete_returned(1, user=user))
    finally:
        recs.approve_deletion = real
    assert out["ok"] and seen["exclude"] is True   # no choice sent: re-import stays blocked
    db.expire_all()
    new = db.get(DeletionProposal, seen["id"])
    assert (new.media_id, new.service, new.title, new.status, new.tmdb_id) == \
        ("501", "radarr", "Film A", "pending", 900001)
    assert "deleted on 2026-04-03" in new.reason and new.storage_mb == 2048
    # outside review 2026-12-18: the reopened card keeps its arr link and activity sort
    assert new.arr_url == "http://radarr.test/movie/film-a"
    assert new.latest_activity_at == datetime(2026, 3, 1)
    old = json.loads(db.get(DeletionProposal, 1).returned_info)
    assert old["state"] == "deleted_again" and old["new_proposal_id"] == new.id

    from fastapi import HTTPException
    try:
        (recs.keep_returned(1, user=user, db=db))
        raise AssertionError("a closed return is not open any more")
    except HTTPException as e:
        assert e.status_code == 404


def test_dismiss_closes_the_return_and_leaves_the_title_to_the_next_analysis():
    db = _db()
    info = {"state": "open", "kind": "returned", "service": "radarr", "media_id": "501",
            "title": "Film A", "size_mb": 2048, "match": "id"}
    p = _p(db, 1, "Film A", "movie", "radarr", tmdb_id=900001, returned_info=json.dumps(info))
    db.commit()
    assert recs.dismiss_returned(1, user=types.SimpleNamespace(id=1), db=db) == {"ok": True}
    assert json.loads(p.returned_info)["state"] == "dismissed"
    assert db.query(DeletionProposal).count() == 1, "no keep row: no cooldown"
    assert dr.apply_matches([p], _radarr(_movie(1, "Film A", 900001, "2026-06-01T00:00:00Z"))) == []
    assert json.loads(p.returned_info)["state"] == "dismissed", "never reported again"
    assert dr.open_returns(db, 1) == []


def test_keep_on_a_return_starts_the_keep_cooldown():
    db = _db()
    info = {"state": "open", "kind": "returned", "service": "radarr", "media_id": "501",
            "title": "Film A", "size_mb": 2048, "match": "id"}
    _p(db, 1, "Film A", "movie", "radarr", tmdb_id=900001, returned_info=json.dumps(info))
    _p(db, 2, "Film C", "movie", "radarr", returned_info=json.dumps({**info, "title": "Film C"}))
    # the engine already re-proposed Film C; a same-named show is another title
    _p(db, 3, "Film C", "movie", "radarr", status="pending", resolved_at=None)
    _p(db, 4, "Film C", "show", "sonarr", status="pending", resolved_at=None)
    db.commit()
    user = types.SimpleNamespace(id=1)
    recs.keep_returned(1, user=user, db=db)
    row = (db.query(DeletionProposal)
           .filter(DeletionProposal.title == "Film A", DeletionProposal.status == "rejected").one())
    # the shape the engine's keep cooldown reads: rejected, recent, category, tmdb id
    assert (row.category, row.tmdb_id, row.media_id) == ("movie", 900001, "501")
    assert (datetime.utcnow() - row.resolved_at).total_seconds() < 60
    recs.keep_returned(2, user=user, db=db)
    assert db.get(DeletionProposal, 3).status == "rejected", "the open proposal is the keep"
    assert db.get(DeletionProposal, 4).status == "pending", "another category is untouched"
    assert db.query(DeletionProposal).count() == 5, "one new row (Film A), none for Film C"


def test_a_successful_music_delete_bans_and_warns_when_the_ban_failed():
    db = _db()
    _p(db, 1, "Artist A", "music", "plex", status="pending", resolved_at=None)
    db.commit()

    async def reachable(service):
        return True

    async def deleted(p):
        return True

    async def failed_ban(p):
        p.soulsync_ban = json.dumps({"ok": False, "error": "SoulSync could not be reached (ConnectError)"})
    real = (dc._probe_arr, da._execute_arr_delete, dr.ban_deleted_artist,
            ds._latest_curator_stance_for_proposal)
    dc._probe_arr, da._execute_arr_delete, dr.ban_deleted_artist = reachable, deleted, failed_ban
    ds._latest_curator_stance_for_proposal = lambda *a, **k: ("pitch", "CONFIRMED")
    try:
        with _bound(db):
            out = asyncio.run(recs.approve_deletion(1, user=types.SimpleNamespace(id=1)))
    finally:
        (dc._probe_arr, da._execute_arr_delete, dr.ban_deleted_artist,
         ds._latest_curator_stance_for_proposal) = real
    assert out["ok"] and out["status"] == "deleted", out
    from src.services.i18n import word
    w = word(out["warning"], "en")
    assert "could not be reached" in w and "Artist A" in w, out


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"  FAIL  {name}: {type(e).__name__}: {e}")
    sys.exit(1 if fails else 0)
