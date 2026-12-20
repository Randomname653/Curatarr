"""Data imports through the GUI — no scripts, no shell: Spotify listening
history and Netflix viewing history.

The upload half is open during first-run setup as well (the wizard's Import
step), because that is exactly when people have their Spotify export at hand.
Actually RUNNING an import needs a user to attach the plays to, and users only
exist after the first Plex sync — so the run half is admin-only, and the
pending files simply wait until then.
"""
import asyncio
import logging

from fastapi import APIRouter, Depends, File, Request, UploadFile
from starlette.datastructures import UploadFile as _FormFile

from src.routers.auth import require_admin, require_admin_or_first_run
from src.services import spotify_import
from src.services.bg_tasks import track_task
from src.services.i18n import UserError, num, spec

logger = logging.getLogger(__name__)

router = APIRouter()

# One import at a time, and the last outcome survives for the status card.
_running: dict = {}
_last_result: dict = {}

# A whole extended history is a few dozen MB; a single member beyond this is
# not a Spotify export, it is a mistake (or mischief on the LAN).
_MAX_FILE_MB = 200
# An extended-history export is a zip, or a handful of JSON files.
_MAX_FILES = 20
# What BodySizeLimitMiddleware lets through on the two upload routes.
UPLOAD_BODY_MAX_BYTES = _MAX_FILES * _MAX_FILE_MB * 1024 * 1024 + 1024 * 1024


async def _gated_files(request: Request, handler):
    """Parse the multipart body only after the route's gate has passed.

    A ``File(...)`` parameter makes FastAPI read the whole upload into
    temp files before any dependency runs, so a refused caller was still
    spooled to disk first."""
    form = await request.form(max_files=_MAX_FILES + 1)
    try:
        files = [f for f in form.getlist("files") if isinstance(f, _FormFile)]
        if not files:
            raise UserError(422, "err.imports.empty")
        return await handler(files=files)
    finally:
        await form.close()


@router.get("/spotify/status")
def spotify_status(_gate=Depends(require_admin_or_first_run)):
    return {
        "pending": spotify_import.pending_files(),
        "running": bool(_running),
        "last_result": _last_result or None,
    }


@router.post("/spotify/files")
async def spotify_upload_route(request: Request,
                         _gate=Depends(require_admin_or_first_run)):
    return await _gated_files(request, spotify_upload)


async def spotify_upload(files: list[UploadFile] = File(...),
                         _gate=Depends(require_admin_or_first_run)):
    if len(files) > _MAX_FILES:
        raise UserError(413, "err.imports.too_many", max=_MAX_FILES)
    saved, rejected = [], []
    cap = _MAX_FILE_MB * 1024 * 1024
    for up in files:
        # Bounded read: one byte past the cap is enough to refuse it. A
        # plain read() held every upload whole in memory before the check.
        content = await up.read(cap + 1)
        if len(content) > cap:
            rejected.append((up.filename, f"larger than {_MAX_FILE_MB} MB"))
            continue
        # Unzipping (up to 400 MB) and writing the files is blocking disk
        # work; on the loop it froze every request for the whole upload.
        result = await asyncio.to_thread(
            spotify_import.save_upload, up.filename or "upload", content)
        saved += result["saved"]
        rejected += result["rejected"]
    return {"saved": saved,
            "rejected": [{"name": n, "reason": r} for n, r in rejected],
            "pending": await asyncio.to_thread(spotify_import.pending_files)}



@router.post("/spotify/run")
async def spotify_run(payload: dict, _admin=Depends(require_admin)):
    if _running:
        raise UserError(409, "err.imports.running")
    user_id = payload.get("user_id")
    if not isinstance(user_id, int):
        raise UserError(422, "err.imports.need_user")
    if not await asyncio.to_thread(spotify_import.pending_files):
        raise UserError(400, "err.imports.no_files")
    if _running:   # a second request may have started one during the await
        raise UserError(409, "err.imports.running")

    from src.services.task_monitor import task_monitor
    card = task_monitor.create(name=spec("task.import.spotify"),
                               category="import", task_id="spotify-import")
    task_monitor.start(card)
    _running["task"] = True

    async def _job():
        try:
            # The importer is synchronous SQLAlchemy work; keep it off the
            # event loop so the UI stays responsive during a 100k-row insert.
            # Its own worker, not the one writer thread: it commits per
            # buffer, so other writers wait one buffer at most, where on the
            # writer thread every write in the app would queue behind the
            # whole import (file reads and JSON parsing included).
            stats = await asyncio.to_thread(spotify_import.run_import, user_id, None, card)
            _last_result.clear()
            _last_result.update(stats)
            if stats.get("error"):
                task_monitor.error(card, stats["error"])
            elif stats.get("filled"):
                task_monitor.done(card, spec("task.import.spotify_filled", imported=num(stats["imported"]),
                                             filled=num(stats["filled"]), skips=num(stats["skips"])))
            else:
                task_monitor.done(card, spec("task.import.spotify_done", imported=num(stats["imported"]),
                                             duplicates=num(stats["duplicates"])))
        except Exception as e:
            logger.warning("[spotify-import] failed: %s", e)
            _last_result.clear()
            _last_result.update({"error": str(e)})
            task_monitor.error(card, str(e))
        finally:
            _running.clear()

    # A bare create_task is only weakly referenced: the import could be
    # collected mid-run and vanish without a result or an error.
    track_task(_job(), name="spotify_import")
    return {"started": True}


# ── Netflix (services/netflix_import) ───────────────────────────────────────
# The same shape: upload (also during setup), then an admin run that says
# whose plays each profile's are.
_nf_running: dict = {}
_nf_last: dict = {}


@router.get("/netflix/status")
def netflix_status(_gate=Depends(require_admin_or_first_run)):
    from src.services import netflix_import
    return {"pending": netflix_import.pending_files(), "running": bool(_nf_running),
            "last_result": _nf_last or None}


@router.post("/netflix/files")
async def netflix_upload_route(request: Request,
                         _gate=Depends(require_admin_or_first_run)):
    return await _gated_files(request, netflix_upload)


async def netflix_upload(files: list[UploadFile] = File(...),
                         _gate=Depends(require_admin_or_first_run)):
    from src.services import netflix_import
    if len(files) > _MAX_FILES:
        raise UserError(413, "err.imports.too_many", max=_MAX_FILES)
    saved, rejected = [], []
    cap = _MAX_FILE_MB * 1024 * 1024
    for up in files:
        content = await up.read(cap + 1)
        if len(content) > cap:
            rejected.append((up.filename, f"larger than {_MAX_FILE_MB} MB"))
            continue
        result = await asyncio.to_thread(netflix_import.save_upload, up.filename or "upload", content)
        saved += result["saved"]
        rejected += result["rejected"]
    return {"saved": saved,
            "rejected": [{"name": n, "reason": r} for n, r in rejected],
            "pending": await asyncio.to_thread(netflix_import.pending_files)}


@router.delete("/netflix/files")
def netflix_clear(_admin=Depends(require_admin)):
    from src.services import netflix_import
    if _nf_running:   # the running import still reads these files
        raise UserError(409, "err.imports.running")
    return {"removed": netflix_import.clear_pending()}


@router.post("/netflix/run")
async def netflix_run(payload: dict, _admin=Depends(require_admin)):
    """``{"assign": {profile: user_id}}``: a full export's profile names, a
    simple export's file name. Profiles left out are not imported."""
    from src.services import netflix_import
    if _nf_running:
        raise UserError(409, "err.imports.running")
    assign = payload.get("assign")
    if not isinstance(assign, dict) or not assign or not all(
            isinstance(k, str) and isinstance(v, int) for k, v in assign.items()):
        raise UserError(422, "err.imports.need_assign")
    if not await asyncio.to_thread(netflix_import.pending_files):
        raise UserError(400, "err.imports.no_files")
    if _nf_running:
        raise UserError(409, "err.imports.running")

    from src.services.task_monitor import task_monitor
    card = task_monitor.create(name=spec("task.import.netflix"), category="import", task_id="netflix-import")
    task_monitor.start(card)
    _nf_running["task"] = True

    async def _job():
        try:
            stats = await netflix_import.run_import(assign, task=card)
            _nf_last.clear()
            _nf_last.update(stats)
            if stats.get("error"):
                task_monitor.error(card, stats.get("error_i18n") or stats["error"])
            else:
                task_monitor.done(card, spec("task.import.netflix_done", imported=num(stats["imported"]),
                                             in_library=num(stats["plays_in_library"]),
                                             plays=num(stats["plays"]),
                                             duplicates=num(stats["duplicates"])))
        except Exception as e:
            logger.warning("[netflix-import] failed: %s", e)
            _nf_last.clear()
            _nf_last.update({"error": str(e)})
            task_monitor.error(card, str(e))
        finally:
            _nf_running.clear()

    track_task(_job(), name="netflix_import")
    return {"started": True}
