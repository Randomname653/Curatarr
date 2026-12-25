"""Proposals of a switched-off service are retired, not parked in limbo.

When Lidarr has been switched off, a proposal from its last scan ("Album F")
can still be approved in chat; _probe_arr found
no Lidarr URL, reported "Lidarr is currently unreachable" and parked it in
limbo, where it would have stayed: the daily scan only supersedes pending
rows of the categories it proposes again. Nothing was deleted, and the
delete path follows the proposal's own service, so a Lidarr id never
reaches Plex.

    python tests/test_switched_off_service.py
"""
import _harness  # noqa: F401,I001 - first: temp stores

import asyncio
import pathlib
import sys
import types

_ROOT = pathlib.Path(__file__).resolve().parents[1]

from sqlalchemy.orm import sessionmaker  # noqa: E402

from _checks import memory_engine, with_users  # noqa: E402
import src.routers.recommendations as recs  # noqa: E402
import src.services.deletion_candidates as dc  # noqa: E402
import src.services.deletion_actions as da  # noqa: E402
from src.database.models import Base, DeletionProposal  # noqa: E402

_LIVE = types.SimpleNamespace(
    effective_plex_url="http://plex", effective_plex_token="t",
    RADARR_URL="http://radarr", RADARR_API_KEY="k",
    SONARR_URL="http://sonarr", SONARR_API_KEY="k",
    LIDARR_URL=None, LIDARR_API_KEY=None)


def _db():
    # StaticPool: approve_deletion opens its own sessions on worker threads
    engine = memory_engine()
    Base.metadata.create_all(engine)
    with_users(engine, 1)
    db = sessionmaker(bind=engine)()
    for i, (svc, status) in enumerate((("lidarr", "pending"), ("lidarr", "limbo"),
                                       ("lidarr", "deleted"), ("radarr", "pending"),
                                       ("plex", "pending")), 1):
        db.add(DeletionProposal(id=i, user_id=1, title=f"T{i}", service=svc, media_id=str(i),
                                reason="r", confidence=0.8, storage_mb=10, status=status,
                                category="music" if svc in ("lidarr", "plex") else "movie",
                                user_comment="Deleted after in-chat discussion" if i == 2 else None))
    db.commit()
    return db


def _with_settings(fn, db=None):
    """fn under the test settings (the router's and deletion_actions'); with db,
    their own sessions open on its engine."""
    from contextlib import contextmanager
    make = sessionmaker(bind=db.get_bind()) if db is not None else None

    @contextmanager
    def session():
        s = make()
        try:
            yield s
            s.commit()
        finally:
            s.close()
    real = (recs.settings, da.settings, recs.get_db_session, da.get_db_session)
    recs.settings = da.settings = _LIVE
    if make is not None:
        recs.get_db_session = da.get_db_session = session
    try:
        return fn()
    finally:
        recs.settings, da.settings, recs.get_db_session, da.get_db_session = real


def test_which_services_are_set_up():
    def run():
        assert da._service_configured("plex") and da._service_configured("radarr")
        assert not da._service_configured("lidarr")
        assert not da._service_configured("whatever")
    _with_settings(run)


def test_the_scan_retires_open_proposals_of_a_switched_off_arr():
    db = _db()
    n = _with_settings(lambda: recs._retire_switched_off(db, 1))
    db.commit()
    status = {p.id: p.status for p in db.query(DeletionProposal).all()}
    assert n == 2
    assert status == {1: "superseded", 2: "superseded", 3: "deleted",
                      4: "pending", 5: "pending"}, status


def test_a_delete_says_switched_off_and_retires_the_proposal():
    db = _db()

    async def unreachable(service):
        return False

    async def never(*a, **k):
        raise AssertionError("nothing may be deleted")

    real = (dc._probe_arr, da._delete_one_and_log)
    dc._probe_arr, da._delete_one_and_log = unreachable, never
    try:
        out = _with_settings(lambda: asyncio.run(recs.approve_deletion(
            2, user=types.SimpleNamespace(id=1))), db)
    finally:
        dc._probe_arr, da._delete_one_and_log = real
    p = db.query(DeletionProposal).get(2)
    assert out["ok"] is False and out["limbo"] is False and out["status"] == "superseded"
    assert "switched off" in out["error"] and "Nothing was deleted" in out["error"]
    # the refusal carries its key, so a German UI reads it in German
    assert out["error_i18n"]["i18n"].startswith("err.del.switched_off")
    assert p.status == "superseded" and p.resolved_at is not None
    assert p.user_comment == "Deleted after in-chat discussion", "the user's note stays"


def test_a_set_up_but_unreachable_arr_still_parks_in_limbo():
    db = _db()

    async def unreachable(service):
        return False

    real = dc._probe_arr
    dc._probe_arr = unreachable
    try:
        out = _with_settings(lambda: asyncio.run(recs.approve_deletion(
            4, user=types.SimpleNamespace(id=1))), db)
    finally:
        dc._probe_arr = real
    assert out["ok"] is False and out["limbo"] is True and out["status"] == "limbo"
    assert "unreachable" in out["error"]


def test_the_wiring():
    src = (_ROOT / "src" / "routers" / "recommendations.py").read_text(encoding="utf-8")
    da_src = (_ROOT / "src" / "services" / "deletion_actions.py").read_text(encoding="utf-8")
    bulk = da_src[da_src.index("ONE reachability probe per distinct arr"):]
    assert "if not reachable.get(p.service) and not _service_configured(p.service):" in bulk
    assert "_retire_switched_off(dbs, user.id)" in src
    sched = (_ROOT / "src" / "services" / "scheduler.py").read_text(encoding="utf-8")
    assert "_retire_switched_off(db, user_id)" in sched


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
