"""
Curatarr - Deletion execution

The one DELETE per approved proposal against the service that holds it
(Radarr, Sonarr, Lidarr, Plex, Jellyfin), and the id check every such
request passes first; it says how it went: deleted, refused, or unknown.

Around it, the path from "approve one proposal" to "outcome written" that
the approve / bulk routes in routers/recommendations.py and the limbo
reconciler share: the fresh block re-check, the claim, the Lidarr
freshness guard, the outcome and its resolution-log row. And the bulk-delete
runner that replays that path per item, one run at a time.
"""

import asyncio
import logging
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional, cast

import httpx
from sqlalchemy.orm import Session

from src.config import settings
from src.database.connection import get_db_session
from src.database.models import CuratorResolutionLog, DeletionProposal
from src.database.runner import run_read, run_write
from src.services import deletion_candidates, deletion_stance
from src.services.debate_outcome import safe_fields_for
from src.services.enrichment_state import log_topup_failure
from src.services.http_client import tls_context
from src.services.i18n import num, said_text, spec
from src.services.media_server.plex_http import plex_headers

if TYPE_CHECKING:
    from src.services.media_server.base import ServerKind
    from src.services.media_server.jellyfin_adapter import JellyfinAdapter

logger = logging.getLogger(__name__)



# Arr ids are positive integers; a media server's keys have that server's own
# shape (Plex: the same integers, Jellyfin: 32 hex). Anything else - "" from
# a proposal built without an arr_id, "None", a path fragment - must never
# reach a DELETE URL: "" turns /movie/{id} into the collection path, and httpx
# collapses "../" segments into a different endpoint.
_MEDIA_ID = re.compile(r"[1-9][0-9]{0,9}")
_SERVER_SERVICES = ("plex", "jellyfin")


def _require_media_id(value, service: Optional[str] = None) -> Optional[str]:
    """The id as a canonical string, or None when it is not one. A proposal
    of a media server (``service`` plex / jellyfin) is checked against that
    server's key shape, every other id against the arr shape."""
    if service in _SERVER_SERVICES:
        from src.services.media_server.base import require_server_key
        return require_server_key(cast("ServerKind", service), value)
    s = str(value if value is not None else "").strip()
    return s if _MEDIA_ID.fullmatch(s) else None


async def _plex_delete_artist(key: str, client=None,
                              gone_ok: bool = False) -> Optional[bool]:
    """Delete a Plex artist WITH its files (Plex 'Allow media deletion' must
    be on), then re-read the item: a 200 means
    Plex kept it (deletion not allowed, or a scan raced) and that is a
    failure, never a success. On success the artist leaves the Plex music
    index at once so the next proposal run cannot re-propose it before the
    daily walk confirms."""
    base = str(settings.effective_plex_url).rstrip("/")
    token = settings.effective_plex_token
    if not base or not token:
        logger.error("[plex] delete: Plex not configured")
        return False
    checked = _require_media_id(key, "plex")
    if checked is None:
        logger.error("[plex] delete refused: malformed rating key %r", key)
        return False
    key = checked
    headers = plex_headers(token)
    owns = client is None
    client = client or httpx.AsyncClient(verify=tls_context(), timeout=30)
    try:
        r = await client.delete(f"{base}/library/metadata/{key}", headers=headers)
        if gone_ok and r.status_code in (404, 410):
            # A retry of a delete whose outcome was lost: already gone.
            logger.info("[plex] artist %s already gone — the earlier delete "
                        "went through", key)
            chk = r
        elif r.status_code not in (200, 204):
            logger.error("[plex] delete HTTP %s for artist %s — is 'Allow media deletion' "
                         "enabled on the Plex server?", r.status_code, key)
            return False
        else:
            # The DELETE was accepted: from here on the files may be gone, so
            # a check that cannot answer is "outcome unknown" (limbo,
            # retryable), never "error". And only a 404 proves the artist
            # gone - a 401/500 on the re-read is not success.
            try:
                chk = await client.get(f"{base}/library/metadata/{key}", headers=headers)
            except Exception as e:
                logger.warning("[plex] artist %s: delete accepted, check failed (%s) "
                               "— outcome unknown", key, e)
                return None
        if chk.status_code == 200:
            logger.error("[plex] artist %s is still there after the delete — files kept", key)
            return False
        if chk.status_code not in (404, 410):
            logger.warning("[plex] artist %s: delete accepted, check answered HTTP %s "
                           "— outcome unknown", key, chk.status_code)
            return None
        try:
            from src.services.lyrics import mark_artist_gone
            await asyncio.to_thread(mark_artist_gone, key)   # the lyrics index file
        except Exception as e:
            # The delete itself is confirmed; only the local index is stale.
            logger.warning("[plex] artist %s gone, index update failed: %s", key, e,
                           exc_info=True)
        return True
    except Exception as e:
        logger.error("[plex] delete failed for artist %s: %s", key, e)
        return False
    finally:
        if owns:
            await client.aclose()


# A delete with deleteFiles=true is synchronous on the arr side: it returns
# only once every file is gone, and on a NAS a big series takes minutes. A
# short read timeout marks those "error" while the arr finishes the delete —
# and "error" is not approvable, so the row is stuck. Generous read timeout,
# short connect timeout (a down arr still fails fast).
_DELETE_TIMEOUT = httpx.Timeout(300.0, connect=10.0)
# After a read timeout the arr may still be mid-delete: poll the item until
# it 404s (deleted) or give up (outcome unknown → limbo, retryable).
_DELETE_VERIFY_POLLS = 6
_DELETE_VERIFY_INTERVAL_S = 10.0


async def _verify_arr_item_gone(client, url: str, headers: dict) -> Optional[bool]:
    """True once the arr answers 404 for the item, None if that never
    happened (still present, or the arr stayed silent) — never False: a
    timed-out delete may still complete, so "still there" is not proof of
    failure either."""
    for attempt in range(_DELETE_VERIFY_POLLS):
        try:
            r = await client.get(url, headers=headers)
            if r.status_code == 404:
                return True
        except Exception as e:
            # Never proof either way — the caller treats None as limbo.
            log_topup_failure(logger, "[arr] post-timeout verify", url, e)
        if attempt < _DELETE_VERIFY_POLLS - 1:
            await asyncio.sleep(_DELETE_VERIFY_INTERVAL_S)
    return None


async def _execute_arr_delete(p: "_Proposal") -> Optional[bool]:
    """True = deleted, False = the arr refused / failed, None = outcome
    unknown (connection lost or timed out and the follow-up check could not
    confirm) — the caller parks None in limbo instead of a dead-end error.
    ``p.retry_delete`` marks a Retry from limbo, where a 404 means the first
    attempt already deleted the item."""
    retry = bool(getattr(p, "retry_delete", False))

    def _check(r, label: str) -> bool:
        if r.status_code in (200, 204):
            return True
        if retry and r.status_code == 404:
            logger.info("[%s] %r already gone — the earlier delete went through",
                        label, p.title)
            return True
        logger.error("[%s] delete HTTP %s — %s", label, r.status_code, r.text[:300])
        return False

    # A delete adds an import-list exclusion unless the owner unticked
    # "Block re-import" in the delete dialog (``p.add_exclusion``, default
    # on). Without it, an item managed by an *arr import list comes straight
    # back on the next list sync — Curatarr deletes it, the list re-adds it.
    # NOTE: the parameter name differs by service — Radarr calls it
    # ``addImportExclusion``, Sonarr and Lidarr ``addImportListExclusion``
    # (verified against each project's OpenAPI spec, not guessed).
    exclude = "true" if getattr(p, "add_exclusion", True) else "false"
    _ARRS = {
        "radarr": (settings.RADARR_URL, settings.RADARR_API_KEY,
                   settings.effective_radarr_url, "api/v3/movie",
                   {"deleteFiles": "true", "addImportExclusion": exclude}),
        "sonarr": (settings.SONARR_URL, settings.SONARR_API_KEY,
                   settings.effective_sonarr_url, "api/v3/series",
                   {"deleteFiles": "true", "addImportListExclusion": exclude}),
        "lidarr": (settings.LIDARR_URL, settings.LIDARR_API_KEY,
                   settings.effective_lidarr_url, "api/v1/artist",
                   {"deleteFiles": "true", "addImportListExclusion": exclude}),
    }
    try:
        if p.service in _ARRS:
            conf_url, api_key, base, path, params = _ARRS[p.service]
            if not (conf_url and api_key):
                return False
            media_id = _require_media_id(p.media_id)
            if media_id is None:
                # Nothing is sent: "error", never a guess at what to delete.
                logger.error("[%s] delete refused for %r: malformed media id %r",
                             p.service, p.title, p.media_id)
                return False
            url = f"{base}/{path}/{media_id}"
            headers = {"X-Api-Key": api_key}
            async with httpx.AsyncClient(verify=tls_context(), timeout=_DELETE_TIMEOUT) as client:
                try:
                    r = await client.delete(url, headers=headers, params=params)
                except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                    # never reached the arr — nothing was deleted; retryable
                    logger.error("[%s] delete could not connect: %s", p.service, e)
                    return None
                except (httpx.TimeoutException, httpx.RemoteProtocolError,
                        httpx.ReadError) as e:
                    logger.warning(
                        "[%s] delete of %r got no answer (%s) — checking "
                        "whether the arr finished it anyway",
                        p.service, p.title, type(e).__name__)
                    gone = await _verify_arr_item_gone(client, url, headers)
                    if gone:
                        logger.info("[%s] %r is gone — delete completed "
                                    "after the timeout", p.service, p.title)
                    else:
                        logger.error("[%s] %r delete outcome unknown — parked "
                                     "for retry", p.service, p.title)
                    return gone
            return _check(r, p.service)
        if p.service == "plex":
            return await _plex_delete_artist(str(p.media_id), gone_ok=retry)
        if p.service == "jellyfin":
            media_id = _require_media_id(p.media_id, "jellyfin")
            if media_id is None:
                logger.error("[jellyfin] delete refused for %r: malformed item id %r", p.title, p.media_id)
                return False
            from src.services.media_server import get_adapter
            jf = cast("JellyfinAdapter", get_adapter(kind="jellyfin"))
            if getattr(p, "category", None) == "music":
                # A music-index artist (no Lidarr): album by album, then the index.
                gone = await jf.delete_artist(media_id)
                if gone:
                    try:
                        from src.services.lyrics import mark_artist_gone
                        await asyncio.to_thread(mark_artist_gone, media_id)
                    except Exception as e:
                        logger.warning("[jellyfin] artist %s gone, index update failed: %s", media_id, e)
            else:
                gone = await jf.delete_item(media_id)
            if not gone:
                logger.error("[jellyfin] %r is still there after the delete - is media "
                             "deletion allowed for the API key's user?", p.title)
            return gone
    except Exception as e:
        logger.error("[arr] delete failed: %s", e)
    return False


# Statuses a proposal can still be acted on from (approve / keep). Every
# status write on the delete path is a CONDITIONAL update against this set:
# the Lidarr freshness guard alone can hold an item for ~120 s, and a Keep
# click, a chat "keep X" or a second approve landing in that window must not
# be silently overwritten by the in-flight delete.
_OPEN_STATUSES = ("pending", "limbo")


def _transition_if_open(db: Session, p, new_status: str, **extra) -> bool:
    """Atomically move ``p`` from an open status to ``new_status``.

    A conditional UPDATE (not an ORM attribute write) so two sessions can
    never both win — rowcount says who did. Commits at once so the claim is
    visible to every other session before anything slow or destructive runs,
    then refreshes ``p`` so the caller sees the row's REAL status either way.
    Pending ORM edits (the Lidarr guard's storage_mb true-up, a comment) are
    flushed FIRST — flushed after, a stale in-memory status would overwrite
    the claim this just made.
    """
    db.flush()
    n = (db.query(DeletionProposal)
         .filter(DeletionProposal.id == p.id,
                 DeletionProposal.status.in_(_OPEN_STATUSES))
         .update(cast(dict[Any, Any], {"status": new_status, **extra}), synchronize_session=False))
    db.commit()
    db.refresh(p)
    return n == 1


def log_kept(db: Session, user_id: int, p, *, agreed: bool = False) -> None:
    """The resolution-log row of a kept proposal (no commit). ``agreed``: the
    curator took the proposal back itself. Otherwise its last word in the
    talk decides: REVERSED is a consensus, anything else an override."""
    try:
        stance, polarity = deletion_stance._latest_curator_stance_for_proposal(
            db, user_id, p.id, fallback_pitch=p.reason,
        )
        consensus = agreed or polarity == "REVERSED"
        resolution_type = "consensus" if consensus else "override"
        db.add(CuratorResolutionLog(
            user_id=user_id,
            title=p.title,
            category=p.category,
            outcome="kept",
            resolution_type=resolution_type,
            curator_stance=stance,
            override_reason=None if consensus else "Card-button keep",
            **safe_fields_for(db, user_id, "kept", resolution_type, p),
        ))
        logger.info("📒 [RESOLUTION LOG] user=%d '%s' kept (%s)", user_id, p.title, resolution_type)
    except Exception as e:
        logger.warning("[deletion] resolution-log write failed: %s", e)


def _protection_for(db: Session, user_id: int, p):
    """The ProtectedMedia row that covers this proposal, or None.

    Identifiers are the exact title (discussion / manual keeps) or the TMDB
    id string (judge protections — see _persist_judge_protection). Title
    matches in any category: a false block costs a retry, a missed one costs
    the files. TMDB ids are per-type (movie 1399 != tv 1399), so those only
    count within the proposal's category."""
    from sqlalchemy import func, or_
    from src.database.models import ProtectedMedia
    conds = []
    if p.title:
        conds.append(func.lower(ProtectedMedia.identifier) == p.title.lower())
    if p.tmdb_id:
        conds.append((ProtectedMedia.identifier == str(p.tmdb_id))
                     & or_(ProtectedMedia.category == p.category,
                           ProtectedMedia.category.is_(None)))
    if not conds:
        return None
    return (db.query(ProtectedMedia)
            .filter(ProtectedMedia.user_id == user_id, or_(*conds))
            .first())


def _blocked_reason(db: Session, user_id: int, p) -> Optional[str]:
    """Fresh re-check right before a destructive step: None when the delete
    may proceed, else why not. A protected title's proposal is closed as
    rejected (same non-destructive outcome as the chat protection path)."""
    # commit before refresh: a bare refresh would discard pending edits
    # (the freshness guard's storage_mb true-up) along with the stale status
    db.commit()
    db.refresh(p)
    if p.status not in _OPEN_STATUSES:
        return said_text("task.bulk.why_closed", status=p.status)
    prot = _protection_for(db, user_id, p)
    if prot is not None:
        _transition_if_open(db, p, "rejected", resolved_at=datetime.utcnow(),
                            user_comment="Auto-rejected by ProtectedMedia entry")
        return said_text("task.bulk.why_protected")
    return None


# ── The delete path, off the event loop ──────────────────────────────────────
# approve / bulk await the arr, the Lidarr guard (~120 s) and SoulSync between
# their DB steps, so they carry a plain copy of the proposal instead of a
# session-bound row: each DB step runs on the DB writer thread in a session
# of its own, against a fresh read of the row, and copies the row back. Like
# the ORM row it stands in for, the copy writes back only what changed since
# it was last read (the Lidarr guard's storage_mb true-up, the outcome).
_PROPOSAL_COLS = ("id", "user_id", "title", "service", "media_id", "category", "status",
                  "resolved_at", "reason", "storage_mb", "tmdb_id", "tvdb_id",
                  "soulsync_ban", "user_comment", "arr_url", "confidence", "stagnant")


class _Proposal:
    # The columns _sync copies from the row (_PROPOSAL_COLS), declared so a
    # reader and the type check know what a proposal carries.
    id: int
    user_id: int
    title: str
    service: str
    media_id: str
    category: Optional[str]
    status: str
    resolved_at: Optional[datetime]
    reason: Optional[str]
    storage_mb: float
    tmdb_id: Optional[int]
    tvdb_id: Optional[int]
    soulsync_ban: Optional[str]
    user_comment: Optional[str]
    arr_url: Optional[str]
    confidence: float
    stagnant: bool
    # Set by the delete path: a Retry from limbo, and "the earlier attempt
    # already deleted it".
    retry_delete: bool
    already_gone: bool

    def __init__(self, row):
        self.pending_log = None    # the resolution-log row _commit_outcome writes
        self._sync(row)

    def _sync(self, row) -> None:
        vals = {c: getattr(row, c) for c in _PROPOSAL_COLS}
        self.__dict__.update(vals)
        self._read = vals

    def _revert(self) -> None:
        """What a rollback did to the ORM row: back to the last read."""
        self.__dict__.update(self._read)
        self.pending_log = None

    def changes(self) -> dict:
        return {c: getattr(self, c) for c in _PROPOSAL_COLS
                if getattr(self, c) != self._read[c]}


def _load_proposal(user_id: int, proposal_id: int) -> Optional[_Proposal]:
    with get_db_session() as db:
        row = db.query(DeletionProposal).filter(
            DeletionProposal.id == proposal_id,
            DeletionProposal.user_id == user_id,
        ).first()
        return _Proposal(row) if row else None


def _on_row(p: _Proposal, fn, *args, **kwargs):
    """``fn(db, row, *args)`` against p's row, with p's unsaved changes applied
    first (the ORM flushed them on the next commit), then the row copied back
    into p. Every ``fn`` here commits. For run_write."""
    with get_db_session() as db:
        row = db.get(DeletionProposal, p.id)
        if row is None:
            raise RuntimeError(f"deletion proposal {p.id} is gone")
        for col, val in p.changes().items():
            setattr(row, col, val)
        result = fn(db, row, *args, **kwargs)
        p._sync(row)
        return result


def _blocked(db: Session, row, user_id: int) -> Optional[str]:
    return _blocked_reason(db, user_id, row)


def _save_changes(db: Session, row) -> None:
    db.commit()


def _service_configured(service: str) -> bool:
    """Whether the service a proposal was made for is set up at all. A
    proposal from a service switched off since (e.g. Lidarr) can never be
    carried out, so it is retired instead of parked in limbo as unreachable."""
    if service == "plex":
        return bool(settings.effective_plex_url and settings.effective_plex_token)
    if service == "jellyfin":
        return bool(settings.JELLYFIN_URL and settings.JELLYFIN_API_KEY)
    url, key = {"radarr": (settings.RADARR_URL, settings.RADARR_API_KEY),
                "sonarr": (settings.SONARR_URL, settings.SONARR_API_KEY),
                "lidarr": (settings.LIDARR_URL, settings.LIDARR_API_KEY)}.get(service, (None, None))
    return bool(url and key)


def _curator_stance(user_id: int, proposal_id: int, fallback_pitch: Optional[str]):
    with get_db_session() as db:
        return deletion_stance._latest_curator_stance_for_proposal(
            db, user_id, proposal_id, fallback_pitch=fallback_pitch)


def _debate_fields(user_id: int, outcome: str, resolution_type: str, p) -> dict:
    """The resolution row's link to the proposal and who moved (services/debate_outcome)."""
    with get_db_session() as db:
        return safe_fields_for(db, user_id, outcome, resolution_type, p)


# Proposal id -> monotonic time this process claimed it ("deleting"), until
# _commit_outcome has written the outcome. A row in "deleting" that is NOT in
# here has no delete running for it — the limbo reconciler parks it in limbo
# instead of leaving it hidden until the next boot (lifecycle audit).
_DELETE_CLAIMS: dict[int, float] = {}


async def _commit_outcome(p: _Proposal) -> None:
    """Commit what ``_delete_one_and_log`` decided, AFTER the DELETE ran.

    A plain ``db.commit()`` that fails here (database locked by a writer in
    another process) leaves the row on the committed claim "deleting" -
    hidden from every list until the next boot - and the session in
    PendingRollbackError, so EVERY later item of a bulk run fails too.
    So: roll back, then write just the outcome, conditional on the claim
    this run still holds, a few times. The resolution-log row is the one
    thing a failed first commit loses, and that is logged."""
    try:
        await _commit_outcome_inner(p)
    finally:
        _DELETE_CLAIMS.pop(p.id, None)


async def _commit_outcome_inner(p: _Proposal) -> None:
    pid, title = p.id, p.title
    status, resolved_at = p.status, p.resolved_at
    try:
        await run_write(_write_outcome, p)
        return
    except Exception as e:
        p._revert()
        logger.error("[deletion] could not record %r as %s (%s) — retrying the "
                     "status alone", title, status, e)
    for attempt in range(3):
        try:
            await run_write(_write_status, p, pid, status, resolved_at)
            return
        except Exception as e:
            logger.error("[deletion] status write for %r failed (attempt %d): %s",
                         title, attempt + 1, e)
            await asyncio.sleep(2 * (attempt + 1))
    logger.error("[deletion] %r stays 'deleting' — the daily limbo reconcile (or "
                 "the next start) parks it in limbo", title)


def _write_outcome(p: _Proposal) -> None:
    """The outcome and the resolution-log row in one transaction."""
    changes = p.changes()
    if not changes and p.pending_log is None:
        return
    with get_db_session() as db:
        row = db.get(DeletionProposal, p.id)
        for col, val in changes.items():
            setattr(row, col, val)
        if p.pending_log is not None:
            db.add(CuratorResolutionLog(**p.pending_log))
        db.commit()
        p._sync(row)
    p.pending_log = None


def _write_status(p: _Proposal, pid: int, status: str, resolved_at) -> None:
    with get_db_session() as db:
        (db.query(DeletionProposal)
         .filter(DeletionProposal.id == pid, DeletionProposal.status == "deleting")
         .update({"status": status, "resolved_at": resolved_at},
                 synchronize_session=False))
        db.commit()
        p._sync(db.get(DeletionProposal, pid))


async def _delete_one_and_log(user_id: int, p: _Proposal) -> bool:
    """Execute the arr delete for ONE proposal: status/resolved_at plus the
    CuratorResolutionLog row. Shared by the single-approve endpoint and the
    bulk runner so both paths stay behaviourally identical.

    Race safety: status + ProtectedMedia are re-read from the DB right
    before the (slow) Lidarr guard AND again right before the DELETE, and
    the row is then CLAIMED ("deleting") with a conditional UPDATE that is
    committed immediately — so a Keep / chat keep / second approve that
    lands mid-run wins instead of being overwritten, and two concurrent
    approvals can never both send a DELETE. The claim commit is the only
    commit in here; the final status + log row are left for the caller.
    Returns False with ``p.status`` telling why (limbo / rejected / error /
    whatever another path set) when nothing was deleted.

    Resolution logging: after a Level-2 reevaluation the curator's last
    word can be a CONFIRM (still wants delete — consensus) or a REVERSAL
    (now wants to keep — deleting anyway is an OVERRIDE), which the static
    pitch ``p.reason`` can't represent. So the latest assistant message of
    the deletion_proposal thread is the stance and its verdict polarity
    classifies the row; no chat history → ``p.reason`` + ``"consensus"``."""
    # Catalog-mode freshness contract: SoulSync
    # OWNS the music files and may move/rename them; Lidarr is only the
    # passive index. Deleting against a stale index "succeeds" while the
    # file stays on disk — so refresh the ONE artist, wait, then require
    # actual track files. Drift parks the proposal in LIMBO (retryable
    # after a refresh), never in error.
    blocked = await run_write(_on_row, p, _blocked, user_id)
    if blocked:
        logger.info("[deletion] %r not deleted: %s", p.title, blocked)
        return False
    # A Retry from limbo: the first attempt may have deleted the item before
    # its outcome got lost. There a 404 is the answer we were waiting for,
    # not a failure — as "error" the row is a dead end that is never banned,
    # so SoulSync could fetch the artist straight back.
    # Carried on the proposal (never saved: not a column) so the guard and
    # the executor both see it.
    p.retry_delete = p.status == "limbo"
    p.already_gone = False
    if p.service == "lidarr":
        drift = await _lidarr_freshness_guard(p)
        if drift:
            logger.warning("[deletion] lidarr delete BLOCKED for %r: %s",
                           p.title, drift)
            await run_write(_on_row, p, _transition_if_open, "limbo")
            return False
        # The guard can take ~120 s — long enough for a Keep to land.
        blocked = await run_write(_on_row, p, _blocked, user_id)
        if blocked:
            logger.info("[deletion] %r not deleted (changed during the "
                        "freshness check): %s", p.title, blocked)
            return False

    if not await run_write(_on_row, p, _transition_if_open, "deleting"):
        logger.info("[deletion] %r already claimed (%s) — not deleting twice",
                    p.title, p.status)
        return False
    _DELETE_CLAIMS[p.id] = time.monotonic()
    result: Optional[bool]
    try:
        if p.already_gone:
            logger.info("[deletion] %r is already gone from Lidarr — the earlier "
                        "attempt deleted it", p.title)
            result = True
        else:
            result = await _execute_arr_delete(p)
    except Exception as e:
        # Never leave the claim hanging in "deleting" (invisible, unactionable).
        logger.error("[deletion] delete raised for %r: %s", p.title, e)
        result = False
    success = result is True
    if result is None:
        # Outcome unknown (arr accepted the connection then went silent and
        # the follow-up check could not confirm either way): limbo, which
        # the list shows with a Retry button — "error" is a dead end.
        p.status = "limbo"
    else:
        p.status = "deleted" if success else "error"
        p.resolved_at = datetime.utcnow()

    if success:
        try:
            stance, polarity = await run_read(_curator_stance, user_id, p.id, p.reason)
            if polarity == "REVERSED":
                resolution_type = "override"
                override_reason = "Deleted despite Level-2 curator reversal"
            else:
                resolution_type = "consensus"
                override_reason = None
            debate = await run_read(_debate_fields, user_id, "deleted", resolution_type, p)
            p.pending_log = dict(
                user_id=user_id,
                title=p.title,
                category=p.category,
                outcome="deleted",
                resolution_type=resolution_type,
                curator_stance=stance,
                override_reason=override_reason,
                **debate,
            )
            logger.info(
                "📒 [RESOLUTION LOG] user=%d '%s' deleted (%s)%s",
                user_id, p.title, resolution_type,
                f" — {override_reason}" if override_reason else "",
            )
        except Exception as e:
            logger.warning("[deletion] resolution-log write failed: %s", e)
        # Music: SoulSync's playlist sync compares against Plex and would
        # fetch a liked song of the artist again within the hour.
        from src.services.deletion_returns import ban_deleted_artist
        await ban_deleted_artist(p)
    return success


async def _lidarr_artist_present(p) -> Optional[bool]:
    """True when Lidarr has the proposal's artist (and then ``p.lidarr_mbid``
    holds its foreignArtistId — the SoulSync ban's MBID, which a name search
    misses for "Band, The" vs "The Band"), False on a 404, None when
    Lidarr could not say."""
    if not (settings.LIDARR_URL and settings.LIDARR_API_KEY):
        return None
    media_id = _require_media_id(p.media_id)
    if media_id is None:
        return None
    base = str(settings.effective_lidarr_url).rstrip("/")
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=20) as client:
            r = await client.get(f"{base}/api/v1/artist/{media_id}",
                                 headers={"X-Api-Key": settings.LIDARR_API_KEY})
        if r.status_code == 404:
            return False
        if r.status_code != 200:
            return None
        p.lidarr_mbid = (r.json() or {}).get("foreignArtistId") or None
        return True
    except Exception as e:
        log_topup_failure(logger, "[deletion] lidarr artist lookup", p.title, e)
        return None


async def _lidarr_freshness_guard(p) -> Optional[str]:
    """Refresh ONE artist, wait for the command, then require real track
    files (per-file API — the aggregated sizeOnDisk is exactly the field
    that lies when stale). Returns None when the delete is safe, else the
    drift reason. Also trues up storage_mb from the actual file bytes so
    the "GB freed" stats are exact. Conservative on ANY doubt: a blocked
    delete costs a retry, a stale delete silently strands files."""
    if not (settings.LIDARR_URL and settings.LIDARR_API_KEY):
        return "lidarr not configured"
    # Read the artist first: its MBID goes to the SoulSync ban, and on a
    # Retry a 404 means the earlier attempt already deleted it — refreshing
    # an artist that no longer exists would park it in limbo for good.
    present = await _lidarr_artist_present(p)
    if present is False and getattr(p, "retry_delete", False):
        p.already_gone = True
        return None
    base = str(settings.effective_lidarr_url).rstrip("/")
    headers = {"X-Api-Key": settings.LIDARR_API_KEY}
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=20) as client:
            r = await client.post(f"{base}/api/v1/command", headers=headers,
                                  json={"name": "RefreshArtist",
                                        "artistId": int(p.media_id)})
            if r.status_code not in (200, 201):
                return f"RefreshArtist rejected (HTTP {r.status_code})"
            cmd_id = r.json().get("id")
            state = "queued"
            # A small artist's refresh (MB roundtrip + disk
            # scan) ran >40 s — a short window would block every delete.
            for _ in range(60):                      # ≤ ~120 s
                await asyncio.sleep(2)
                cr = await client.get(f"{base}/api/v1/command/{cmd_id}",
                                      headers=headers)
                state = (cr.json() or {}).get("status", "?")
                if state in ("completed", "failed"):
                    break
            if state != "completed":
                return f"refresh did not complete (status={state})"
            tf = await client.get(f"{base}/api/v1/trackfile", headers=headers,
                                  params={"artistId": int(p.media_id)})
            files = tf.json() if tf.status_code == 200 else []
            if not files:
                return ("no track files after refresh — SoulSync likely "
                        "moved/renamed the folder; fix the artist Path in "
                        "Lidarr, then retry")
            true_mb = sum(f.get("size") or 0 for f in files) / 1048576
            if true_mb > 0:
                p.storage_mb = true_mb
    except Exception as e:
        # fails closed: the reason string blocks the delete
        logger.warning("[deletions] lidarr freshness check failed for %r: %r",
                       p.title, e)
        return f"freshness check failed: {e}"
    return None


# In-memory run guard for bulk delete — deliberately NOT a DB lock (same
# rationale as the OMDb-backfill guard in enrichment_jobs.py: a --reload mid-run
# would strand a DB lock forever; a module flag self-heals on reload).
_bulk_delete_running = False


def bulk_delete_running() -> bool:
    """Whether a bulk delete is under way (one at a time)."""
    return _bulk_delete_running


def start_bulk_delete(user_id: int, ids: list[int], comment: str, n: int,
                      add_exclusion: bool = True):
    """Take the run guard, open the task card and start the runner in the
    background; the runner releases the guard when it ends. Returns the task.
    ``add_exclusion``: the dialog's "Block re-import" box, for every item."""
    global _bulk_delete_running
    from src.services.bg_tasks import track_task
    from src.services.task_monitor import task_monitor
    _bulk_delete_running = True
    task = task_monitor.create(name=spec("task.bulk.name", n=n, count=num(n)),
                               category="curation", total=n)
    track_task(
        _run_bulk_delete_bg(task, user_id, ids, comment, add_exclusion),
        name="bulk-delete",
    )
    return task


async def _run_bulk_delete_bg(task, user_id: int, ids: list[int], comment: str,
                              add_exclusion: bool = True) -> None:
    """Background bulk-delete runner (wiring mirrors _run_omdb_backfill_bg).

    Per item this replays exactly what the two single-item requests do —
    optional comment via the "Deleted: " prefix fast path (NO summarizer
    call), then _delete_one_and_log — committing after each item so a
    mid-run crash loses nothing. Honors task cancellation between items."""
    global _bulk_delete_running
    from src.services.task_monitor import task_monitor, TaskStatus
    from src.services.episodic_memory import analyze_deletion_comment
    task_monitor.start(task)
    ok = failed = limbo = skipped = 0
    drift_hits = 0          # lidarr freshness-guard blocks this run
    freed_mb = 0.0
    try:
        def _load() -> list:
            with get_db_session() as db:
                return [_Proposal(r) for r in db.query(DeletionProposal).filter(
                    DeletionProposal.id.in_(ids),
                    DeletionProposal.user_id == user_id,
                    DeletionProposal.status.in_(["pending", "limbo"]),
                ).order_by(DeletionProposal.id.asc()).all()]
        props = await run_read(_load)
        task_monitor.update(task, total=len(props))

        # ONE reachability probe per distinct arr, not per item.
        reachable = {svc: await deletion_candidates.probe_arr(svc)
                     for svc in {p.service for p in props}}

        for i, p in enumerate(props, 1):
            if task.status == TaskStatus.SKIPPED:   # user hit cancel
                task_monitor.update(task, message=spec("task.bulk.cancelled"), level="warn")
                break
            title = p.title
            # Fresh re-read per item: the run can take minutes (Lidarr
            # guard ~120 s each), and a Keep / chat keep / single approve
            # that landed since the list was loaded must win.
            blocked = await run_write(_on_row, p, _blocked, user_id)
            if blocked:
                skipped += 1
                task_monitor.update(task, processed=i,
                                    message=spec("task.bulk.skipped_one", title=title, why=getattr(blocked, "i18n", blocked)),
                                    level="warn")
                continue
            if not reachable.get(p.service) and not _service_configured(p.service):
                await run_write(_on_row, p, _transition_if_open, "superseded",
                                resolved_at=datetime.utcnow())
                skipped += 1
                task_monitor.update(task, processed=i,
                                    message=spec("task.bulk.service_off", title=title, service=p.service),
                                    level="warn")
                continue
            if not reachable.get(p.service):
                await run_write(_on_row, p, _transition_if_open, "limbo")
                limbo += 1
                task_monitor.update(task, processed=i,
                                    message=spec("task.bulk.limbo_one", title=title, service=p.service),
                                    level="warn")
                continue
            # Mass-drift breaker: several file-less lidarr artists in
            # one run = a SoulSync reorganize just moved folders under
            # the index. Stop touching music, tell the owner to run a
            # full Lidarr refresh first.
            if p.service == "lidarr" and drift_hits >= 3:
                await run_write(_on_row, p, _transition_if_open, "limbo")
                limbo += 1
                task_monitor.update(task, processed=i,
                                    message=spec("task.bulk.drift", title=title),
                                    level="warn")
                continue
            try:
                if comment:
                    p.user_comment = f"Deleted: {comment}"
                    await run_write(_on_row, p, _save_changes)
                    try:
                        # Prefix fast path in analyze_deletion_comment —
                        # taste/memory learning without any LLM call.
                        await analyze_deletion_comment(
                            user_id, title, f"Deleted: {comment}",
                            media_category=p.category or "show")
                    except Exception as e:
                        log_topup_failure(logger, "[bulk-delete] comment learn",
                                          title, e)
                p.add_exclusion = add_exclusion
                success = await _delete_one_and_log(user_id, p)
                await _commit_outcome(p)
                if success:
                    ok += 1
                    freed_mb += float(p.storage_mb or 0)
                    task_monitor.update(task, processed=i, message=spec("task.bulk.deleted_one", title=title))
                elif p.status == "limbo":
                    # freshness guard parked it (stale index / drift), or
                    # the delete's outcome could not be confirmed
                    limbo += 1
                    if p.service == "lidarr":
                        drift_hits += 1
                    task_monitor.update(task, processed=i,
                                        message=spec("task.bulk.limbo", title=title),
                                        level="warn")
                elif p.status != "error":
                    # kept / protected / claimed by another approve while
                    # this run was busy — not a failure, nothing deleted
                    skipped += 1
                    task_monitor.update(task, processed=i,
                                        message=spec("task.bulk.now", title=title, status=p.status),
                                        level="warn")
                else:
                    failed += 1
                    task_monitor.update(task, processed=i,
                                        message=spec("task.bulk.failed_one", title=title),
                                        level="error")
            except Exception as e:
                failed += 1
                logger.error("[bulk-delete] %r failed: %s", title, e)
                task_monitor.update(task, processed=i,
                                    message=f"{title}: {e}", level="error")
        task_monitor.done(task, spec(
            "task.bulk.done_skipped" if skipped else "task.bulk.done", ok=num(ok),
            failed=num(failed), limbo=num(limbo), skipped=num(skipped),
            gb=f"{freed_mb / 1024:.1f}"))
    except Exception as e:
        logger.error("[bulk-delete] run failed: %s", e)
        task_monitor.done(task, spec("task.bulk.run_failed", error=str(e)))
    finally:
        _bulk_delete_running = False
