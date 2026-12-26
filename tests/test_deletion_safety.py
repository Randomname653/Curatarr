"""Deletion safety: nothing the owner kept may be deleted, nothing deleted
may be "kept" afterwards, and an unclear outcome is never a dead end.

Covers the race / protection / timeout fixes on the delete path:
  * a Keep, a chat keep (ProtectedMedia) or a second approve that lands
    while a delete is in flight (Lidarr freshness guard: up to ~120 s) wins;
  * two concurrent approvals send exactly ONE DELETE (atomic claim);
  * the chat protection path closes LIMBO proposals too;
  * Plex-music proposals get a real reachability probe;
  * a delete that times out is verified by GET instead of marked "error";
  * Keep on a closed (deleted) proposal is refused;
  * the protection classifier only acts on titles the USER meant.

In-memory SQLite shared by several sessions (StaticPool) so "another
request" really is another session; arr/Plex HTTP via httpx.MockTransport.

    python tests/test_deletion_safety.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio
from contextlib import contextmanager
from pathlib import Path


import httpx
from fastapi import HTTPException
from sqlalchemy.orm import sessionmaker

import src.routers.recommendations as recs
import src.services.deletion_candidates as dc
import src.services.deletion_actions as da
import src.services.deletion_stance as ds
import src.services.episodic_memory as em
import src.services.protection_intent as pi
from src.config import settings
from src.database.models import (
    Base, CuratorResolutionLog, DeletionProposal, ProtectedMedia,
)


from _checks import memory_engine, with_users  # noqa: E402
engine = memory_engine()
Base.metadata.create_all(engine)
with_users(engine, 1)
Session = sessionmaker(bind=engine)


@contextmanager
def fake_db_session():
    s = Session()
    try:
        yield s
        s.commit()          # the contract of get_db_session: commit on a clean exit
    except BaseException:
        s.rollback()
        raise
    finally:
        s.close()


_real_probe = dc._probe_arr
_real_exec = da._execute_arr_delete
recs.get_db_session = fake_db_session
da.get_db_session = fake_db_session
em.get_db_session = fake_db_session
pi.get_db_session = fake_db_session
ds._latest_curator_stance_for_proposal = (
    lambda db, uid, pid, fallback_pitch=None: (fallback_pitch or "s", "CONFIRMED"))

_next_id = [100]


def delete_and_commit(pid):
    """_delete_one_and_log + _commit_outcome on a fresh copy of the row, as
    approve does (the delete path carries a copy, not a session-bound row)."""
    p = da._load_proposal(1, pid)
    ok = asyncio.run(da._delete_one_and_log(1, p))
    asyncio.run(da._commit_outcome(p))
    return ok


def seed(title, service="radarr", status="pending", tmdb_id=None, category="movie"):
    _next_id[0] += 1
    with fake_db_session() as s:
        s.add(DeletionProposal(id=_next_id[0], user_id=1, title=title,
                               service=service, media_id=str(_next_id[0]),
                               reason="pitch", confidence=0.8, storage_mb=1024,
                               status=status, category=category, tmdb_id=tmdb_id))
        s.commit()
    return _next_id[0]


def status_of(pid):
    with fake_db_session() as s:
        return s.get(DeletionProposal, pid).status


exec_calls = []


async def fake_exec(p):
    exec_calls.append(p.title)
    return True


da._execute_arr_delete = fake_exec

# ── 1. Keep / protection landing DURING the Lidarr freshness guard ───────────

pid = seed("Guard Keep Band", service="lidarr", category="music")


async def guard_then_keep(p):
    # the owner clicks Keep (another request / session) while we wait —
    # another request is another thread, not a statement on this loop
    def _keep():
        with fake_db_session() as s:
            s.query(DeletionProposal).filter_by(id=p.id).update({"status": "rejected"})
            s.commit()
    await asyncio.to_thread(_keep)
    return None


da._lidarr_freshness_guard = guard_then_keep
ok = delete_and_commit(pid)
check("Keep during freshness guard -> NOT deleted, arr never called",
      ok is False and exec_calls == [] and status_of(pid) == "rejected")

pid = seed("Guard Protect Band", service="lidarr", category="music")


async def guard_then_protect(p):
    # a chat "keep X" writes ProtectedMedia while we wait (it used to only
    # reject status=="pending"; here the row is still pending in the DB)
    def _protect():
        with fake_db_session() as s:
            s.add(ProtectedMedia(user_id=1, identifier="Guard Protect Band",
                                 title="Guard Protect Band", source="discussion"))
            s.commit()
    await asyncio.to_thread(_protect)
    return None


da._lidarr_freshness_guard = guard_then_protect
ok = delete_and_commit(pid)
check("protection added during guard -> NOT deleted, proposal closed as rejected",
      ok is False and exec_calls == [] and status_of(pid) == "rejected")

# judge protections are keyed by TMDB id (per category)
pid = seed("Judge Kept", tmdb_id=4242)
with fake_db_session() as s:
    s.add(ProtectedMedia(user_id=1, identifier="4242", category="movie",
                         source="judge", verdict="HARD_KEEP"))
    s.commit()
ok = delete_and_commit(pid)
check("tmdb-id protection (judge) blocks the delete",
      ok is False and exec_calls == [] and status_of(pid) == "rejected")

pid = seed("Other Type Same Id", tmdb_id=4242, category="show", service="sonarr")
ok = delete_and_commit(pid)
check("tmdb-id protection does not leak across categories (movie 4242 != tv 4242)",
      ok is True and status_of(pid) == "deleted")
exec_calls.clear()

# ── 1b. two concurrent approvals -> exactly one DELETE ───────────────────────

pid = seed("Double Click")
slow_calls = []


async def slow_exec(p):
    slow_calls.append(p.title)
    await asyncio.sleep(0.05)
    return True


da._execute_arr_delete = slow_exec


async def _two_approvals():
    p1, p2 = da._load_proposal(1, pid), da._load_proposal(1, pid)
    results = await asyncio.gather(da._delete_one_and_log(1, p1),
                                   da._delete_one_and_log(1, p2))
    await da._commit_outcome(p1)
    await da._commit_outcome(p2)
    return results


results = asyncio.run(_two_approvals())
check("concurrent approvals: exactly one DELETE sent", slow_calls == ["Double Click"])
check("...one wins, the loser reports failure without touching status",
      sorted(results) == [False, True] and status_of(pid) == "deleted")
with fake_db_session() as s:
    n_logs = s.query(CuratorResolutionLog).filter_by(title="Double Click").count()
check("...and only one resolution-log row", n_logs == 1)
da._execute_arr_delete = fake_exec

# approve endpoint on an already-claimed / closed proposal -> 409, no probe
probed = []


async def fake_probe(svc):
    probed.append(svc)
    return True


dc._probe_arr = fake_probe
pid = seed("Mid Delete", status="deleting")


class _U:
    id = 1


try:
    asyncio.run(recs.approve_deletion(pid, user=_U()))
    code = None
except HTTPException as e:
    code = e.status_code
check("approve on a row already being deleted -> 409, arr not probed",
      code == 409 and probed == [])

# approve endpoint on a protected pending row -> not deleted, clear error
pid = seed("Endpoint Protected")
with fake_db_session() as s:
    s.add(ProtectedMedia(user_id=1, identifier="endpoint protected",
                         title="Endpoint Protected", source="manual"))
    s.commit()
r = asyncio.run(recs.approve_deletion(pid, user=_U()))
check("approve on a protected title -> ok False + error, nothing deleted",
      r["ok"] is False and r["status"] == "rejected" and "error" in r
      and exec_calls == [])

# ── 2. chat protection closes LIMBO proposals too ────────────────────────────

pid_limbo = seed("Limbo Show", status="limbo")
pid_pend = seed("Limbo Show")
asyncio.run(em.handle_protection_intent(
    1, "ACTION: PROTECT_MEDIA | TITLE: Limbo Show | REASON: keep"))
check("protection rejects the limbo proposal (was still approvable)",
      status_of(pid_limbo) == "rejected")
check("protection still rejects the pending proposal",
      status_of(pid_pend) == "rejected")


def chat_keep(title, proposal_id):
    """The keep check of a proposal's thread, finishing now: (protected, logged as kept)."""
    asyncio.run(em.handle_protection_intent(
        1, f"ACTION: PROTECT_MEDIA | TITLE: {title} | REASON: keep | RESOLUTION: consensus",
        thread_id=f"deletion_proposal:{proposal_id}"))
    with fake_db_session() as s:
        return (s.query(ProtectedMedia).filter_by(title=title).count(),
                s.query(CuratorResolutionLog).filter_by(title=title, outcome="kept").count())


for state in ("deleted", "deleting"):
    name = f"Film A {state}"
    check(f"a keep check that finishes once the title is {state} protects and logs nothing",
          chat_keep(name, seed(name, status=state)) == (0, 0))
pid_done = seed("Film B", status="deleted")
check("another title kept in a deleted title's thread is still protected",
      chat_keep("Film C", pid_done) == (1, 1))
check("a keep in an open proposal's thread is protected and logged",
      chat_keep("Film D", seed("Film D")) == (1, 1))

# ── HTTP-level fixes (probe / delete timeouts) via MockTransport ─────────────

_RealClient = httpx.AsyncClient


@contextmanager
def mock_http(handler):
    def factory(*a, **kw):
        kw.pop("transport", None)
        return _RealClient(*a, transport=httpx.MockTransport(handler), **kw)
    httpx.AsyncClient = factory
    try:
        yield
    finally:
        httpx.AsyncClient = _RealClient


# ── 3. Plex probe ────────────────────────────────────────────────────────────

recs_fresh = recs                     # from here on: the REAL http paths
dc._probe_arr = _real_probe
da._execute_arr_delete = _real_exec
da._DELETE_VERIFY_INTERVAL_S = 0
da._DELETE_VERIFY_POLLS = 3

settings.PLEX_URL = None
settings.PLEX_TOKEN = None
settings.PLEX_BASE_URL = "http://plex.test:32400"
settings.PLEX_AUTH_TOKEN = "tok"
seen = []


def plex_ok(req):
    seen.append((req.url.path, req.headers.get("X-Plex-Token")))
    return httpx.Response(200, json={"MediaContainer": {}})


with mock_http(plex_ok):
    up = asyncio.run(dc._probe_arr("plex"))
check("Plex probe: reachable Plex -> True (was always False -> limbo)",
      up is True and seen == [("/identity", "tok")])


def plex_down(req):
    raise httpx.ConnectError("refused", request=req)


with mock_http(plex_down):
    check("Plex probe: unreachable -> False", asyncio.run(dc._probe_arr("plex")) is False)
settings.PLEX_AUTH_TOKEN = ""
with mock_http(plex_ok):
    check("Plex probe: no token -> False", asyncio.run(dc._probe_arr("plex")) is False)

# ── 4. delete timeouts ───────────────────────────────────────────────────────

settings.RADARR_URL = "http://radarr.test"
settings.RADARR_API_KEY = "k"


class _P:
    service = "radarr"
    media_id = "7"
    title = "Big Movie"


check("delete read timeout is generous (the old flat 15 s marked NAS deletes error)",
      da._DELETE_TIMEOUT.read >= 120)

gets = []


def timeout_then_gone(req):
    if req.method == "DELETE":
        raise httpx.ReadTimeout("slow NAS", request=req)
    gets.append(req.url.path)
    return httpx.Response(404 if len(gets) >= 2 else 200)


with mock_http(timeout_then_gone):
    res = asyncio.run(da._execute_arr_delete(_P()))
check("timed-out DELETE + item later 404s -> counted as deleted",
      res is True and gets == ["/api/v3/movie/7", "/api/v3/movie/7"])


def timeout_still_there(req):
    if req.method == "DELETE":
        raise httpx.ReadTimeout("slow NAS", request=req)
    return httpx.Response(200, json={"id": 7})


with mock_http(timeout_still_there):
    res = asyncio.run(da._execute_arr_delete(_P()))
check("timed-out DELETE + item still present -> unknown (None), not False",
      res is None)


def refused(req):
    return httpx.Response(500, text="boom")


with mock_http(refused):
    check("arr answers 500 -> False (real failure)",
          asyncio.run(da._execute_arr_delete(_P())) is False)


def ok204(req):
    return httpx.Response(200)


with mock_http(ok204):
    check("arr answers 200 -> True", asyncio.run(da._execute_arr_delete(_P())) is True)

# end to end: unknown outcome parks in limbo (listed + retryable), not error
pid = seed("Unknown Outcome")
with mock_http(timeout_still_there):
    ok = delete_and_commit(pid)
check("unknown delete outcome -> limbo (retryable), not a dead-end error",
      ok is False and status_of(pid) == "limbo")

# ── 5. Keep on a closed proposal ─────────────────────────────────────────────

pid = seed("Already Gone", status="deleted")
db = Session()
try:
    (recs_fresh.reject_deletion(pid, user=_U(), db=db))
    code = None
except HTTPException as e:
    code = e.status_code
db.close()
with fake_db_session() as s:
    kept_logs = s.query(CuratorResolutionLog).filter_by(title="Already Gone").count()
check("Keep on a deleted proposal -> 409, status stays deleted, no false log",
      code == 409 and status_of(pid) == "deleted" and kept_logs == 0)

pid = seed("Keep Me", status="limbo")
db = Session()
r = (recs_fresh.reject_deletion(pid, user=_U(), db=db))
db.close()
with fake_db_session() as s:
    kept_logs = s.query(CuratorResolutionLog).filter_by(title="Keep Me", outcome="kept").count()
check("Keep on an open (limbo) proposal still works + logs",
      r.get("ok") and status_of(pid) == "rejected" and kept_logs == 1)

db = Session()
r = (recs_fresh.reject_deletion(pid, user=_U(), db=db))
db.close()
check("Keep twice stays idempotent", r.get("already_rejected") is True)

# stale card comment on a deleted proposal must not trigger the keep analysis
analyzed = []


async def fake_analyze(*a, **kw):
    analyzed.append(a)
    return True


em.analyze_deletion_comment = fake_analyze
pid = seed("Stale Comment", status="deleted")
r = asyncio.run(recs_fresh.update_comment(pid, "Keeping: love it", user=_U()))
check("Keeping-comment on a deleted proposal is not analysed (no false keep)",
      analyzed == [] and r["is_kept"] is False)

# ── 7. protection classifier grounding ───────────────────────────────────────

g = em._ground_protection_actions
L = "ACTION: PROTECT_MEDIA | TITLE: {} | REASON: r | RESOLUTION: override"

out = g(L.format("Evil Title") + "\n" + L.format("Some Show"), "keep it", "Some Show")
check("injected title (not anchor, not in user msg) is dropped",
      "Evil Title" not in out and "TITLE: Some Show" in out)
out = g(L.format("anime bi"), "sounds good, I'll watch it", "Anime BI!")
check("anchor match is normalised and rewritten to the anchor's spelling",
      "TITLE: Anime BI!" in out)
out = g(L.format("Series AW"), "please keep series aw", None)
check("free-chat: title literally in the user's message is kept",
      "TITLE: Series AW" in out)
out = g(L.format("Breaking"), "keep breakingbad", None)
check("partial-word match is rejected", "PROTECT_MEDIA" not in out)
many = "\n".join(L.format(t) for t in ["A1", "B2", "C3", "D4", "E5"])
out = g(many, "keep a1 b2 c3 d4 e5", None)
check("per-turn cap on protection actions",
      out.count("ACTION: PROTECT_MEDIA") == em._MAX_PROTECT_ACTIONS_PER_TURN)
check("NO_ACTION passes through untouched", g("NO_ACTION", "hi", None) == "NO_ACTION")

# end to end through detect_and_handle_protection with a planted title
pid_evil = seed("Planted Title")
pid_anchor = seed("Anchor Show")


async def fake_classifier(prompt, left=None):
    return (L.format("Anchor Show") + " | WATCHLIST: -\n"
            + L.format("Planted Title") + " | WATCHLIST: yes")


pi._call_protection_classifier = fake_classifier
pi._fetch_recent_thread_turns = lambda uid, tid: ""
res = asyncio.run(em.detect_and_handle_protection(
    1, "ok fine, keep it", "It stays.", anchor_title="Anchor Show",
    anchor_category="show", thread_id="deletion_proposal:1"))
with fake_db_session() as s:
    planted_prot = s.query(ProtectedMedia).filter_by(identifier="Planted Title").count()
from src.services.i18n import word  # noqa: E402
check("detector: anchor keep applied",
      status_of(pid_anchor) == "rejected" and res and "Anchor Show" in word(res, "en"))
check("detector: planted title NOT protected, its proposal untouched",
      planted_prot == 0 and status_of(pid_evil) == "pending"
      and "Planted Title" not in (res or ""))

# ── wiring: boot reset for claims interrupted by a crash ─────────────────────

mn = (Path(__file__).resolve().parents[1] / "src/main.py").read_text(encoding="utf-8")
check("boot parks interrupted 'deleting' claims in limbo",
      '_DP.status == "deleting"' in mn and '{"status": "limbo"}' in mn)

check.done()
