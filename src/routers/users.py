"""
ARR Suite LLM - User Management Router
Admin-only: activate/deactivate users and view list (no sensitive data).
Self-service: the account itself and notification preferences.

The "encryption passphrase" (PIN) endpoints are gone (2026-10-10): nothing
was ever encrypted with it, so it only suggested a protection that did not
exist while storing a hash a short PIN cannot survive offline.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from src.database import get_db
from src.database.models import User
from src.routers.auth import get_current_user, require_admin
from src.schemas.user import UserUpdate, UserResponse

router = APIRouter()


# ─────────────────────────────────────────────────────────────────────────────
# ADMIN ENDPOINTS
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/", response_model=list[UserResponse])
def list_users(
    skip: int = 0,
    limit: int = 100,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    users = db.query(User).offset(skip).limit(limit).all()
    return [UserResponse.from_orm(u) for u in users]


@router.patch("/{user_id}", response_model=UserResponse)
def update_user(
    user_id: int,
    update: UserUpdate,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    db_user = db.query(User).filter(User.id == user_id).first()
    if not db_user:
        raise HTTPException(status_code=404, detail="User not found")
    # Same guards as DELETE: a deactivated sole admin cannot sign in, and
    # first-run setup stays closed because an (inactive) admin row exists —
    # recovery would take a hand edit of the database.
    if update.is_active is False and db_user.is_admin:
        if user_id == _admin.id:
            raise HTTPException(
                status_code=400,
                detail="Admins cannot deactivate themselves. Promote another user first.",
            )
        others = (db.query(User.id)
                  .filter(User.is_admin == True, User.is_active == True,  # noqa: E712
                          User.id != user_id)
                  .first())
        if others is None:
            raise HTTPException(
                status_code=400,
                detail="Cannot deactivate the last active admin. Promote another user first.",
            )
    if update.is_active is not None:
        db_user.is_active = update.is_active
        if not update.is_active:
            # Every token this user holds dies now, not at its 7-day expiry.
            db_user.token_version = (db_user.token_version or 0) + 1
    db.commit()
    db.refresh(db_user)
    return UserResponse.from_orm(db_user)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(
    user_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Soft-delete (deactivate) a user.

    A hard ``DELETE`` would orphan FK-referencing rows (watch_history,
    taste_vectors, memories, etc.) since the schema has no
    ``ondelete="CASCADE"``. Soft-disabling preserves the data so the same
    Plex account can be re-enabled (or re-attributed) later.
    """
    if user_id == _admin.id:
        raise HTTPException(
            status_code=400,
            detail="Admins cannot delete themselves. Promote another user first.",
        )
    db_user = db.query(User).filter(User.id == user_id).first()
    if not db_user:
        raise HTTPException(status_code=404, detail="User not found")
    if db_user.is_admin:
        raise HTTPException(
            status_code=400,
            detail="Cannot delete an admin account. Demote them first.",
        )
    db_user.is_active = False
    # Same as PATCH deactivation: every token this user holds dies now. The
    # is_active check alone would lapse the moment the account is re-enabled,
    # reviving whatever tokens were out there when it was deleted.
    db_user.token_version = (db_user.token_version or 0) + 1
    db.commit()


@router.post("/{user_id}/delete-data")
def delete_user_data(
    user_id: int,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Delete everything Curatarr stored about a member and switch the
    account off (services/member_wipe). Not for admins, not for yourself:
    an admin's history is what the household's curation stands on."""
    from src.services.member_wipe import wipe_member
    if user_id == _admin.id:
        raise HTTPException(status_code=400, detail="You can't delete your own data here.")
    try:
        counts = wipe_member(db, user_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="User not found")
    except PermissionError:
        raise HTTPException(status_code=400, detail="Cannot delete an admin's data. Demote them first.")
    db.commit()
    return {"ok": True, "deleted": counts}


# ─────────────────────────────────────────────────────────────────────────────
# SELF-SERVICE ENDPOINTS
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/me", response_model=UserResponse)
def get_me(user: User = Depends(get_current_user)):
    return UserResponse.from_orm(user)


@router.get("/me/avatar")
async def get_my_avatar(user: User = Depends(get_current_user)):
    """The caller's own Plex or Jellyfin picture (services/user_avatar), or
    404: the page then keeps their initial. Only ever the caller's own."""
    from fastapi import Response
    from src.services.user_avatar import picture
    found = await picture(user.id)
    if not found:
        raise HTTPException(status_code=404, detail="No picture")
    body, content_type = found
    return Response(body, media_type=content_type,
                    headers={"Cache-Control": "private, max-age=3600",
                             "Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff"})


class TimezoneUpdate(BaseModel):
    timezone: str


@router.post("/me/timezone")
def set_timezone(
    body: TimezoneUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The IANA zone the user's browser reports: their hours and days in the
    Wrap-Up run on it (services/user_time). An unknown name is refused, so a
    typo never silently falls back to the server's clock."""
    from src.services.user_time import valid_zone
    name = valid_zone(body.timezone)
    if not name:
        raise HTTPException(status_code=400, detail=f"Unknown time zone: {body.timezone[:64]}")
    row = db.get(User, user.id)
    row.timezone = name
    db.commit()
    return {"timezone": name}


class UiLanguageUpdate(BaseModel):
    language: str


@router.get("/me/ui-language")
def get_ui_language(user: User = Depends(get_current_user)):
    """The language setting (Settings → Account): what was picked ("auto",
    "en", "de"), what "Automatic" detects, and what the UI is drawn in. A
    plain def: FastAPI runs it on a worker thread."""
    from src.services import user_language as ul
    return {"setting": ul.stored_setting(user.id), "detected": ul.detected_language(user.id),
            "language": ul.ui_language(user.id), "choices": list(ul.SETTINGS)}


@router.post("/me/ui-language")
def set_ui_language(body: UiLanguageUpdate, user: User = Depends(get_current_user)):
    """Pick the UI language: "auto" (the language the user writes to the
    curator in), "en" or "de". It sets the UI and every text the server
    writes for this user - never the language of a chat answer."""
    from src.services import user_language as ul
    try:
        ul.set_setting(user.id, body.language)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"language must be one of {', '.join(ul.SETTINGS)}")
    return {"setting": body.language, "language": ul.ui_language(user.id),
            "locale": ul.user_locale(user.id)}


class CuratorVoiceUpdate(BaseModel):
    voice: str


@router.get("/me/curator-voice")
def get_curator_voice(user: User = Depends(get_current_user)):
    """The voice the curator talks to this user in - chat, chat starters,
    proactive messages (services/curator_voice) - and whether it was picked."""
    from src.services import curator_voice
    picked = curator_voice.stored_voice(user.id)
    return {"voice": picked or curator_voice.default_voice(user.is_admin),
            "picked": picked is not None, "voices": list(curator_voice.VOICES)}


@router.post("/me/curator-voice")
def set_curator_voice(body: CuratorVoiceUpdate, user: User = Depends(get_current_user)):
    from src.services import curator_voice
    try:
        voice = curator_voice.set_voice(user.id, body.voice)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Unknown voice: {body.voice[:32]}")
    return {"voice": voice, "picked": True, "voices": list(curator_voice.VOICES)}


@router.get("/me/notification-preferences")
def get_notification_preferences(user: User = Depends(get_current_user)):
    """Return the catalogue of proactive triggers + this user's enabled state.

    UI renders one toggle per item; ``enabled`` defaults to ``True`` for any
    trigger the user hasn't explicitly disabled.
    """
    from src.services.proactive_messages import TRIGGER_TYPES, get_disabled_triggers
    disabled = get_disabled_triggers(user.id)
    return {
        "triggers": [
            {**t, "enabled": t["type"] not in disabled}
            for t in TRIGGER_TYPES
        ],
    }


class NotificationPreferenceUpdate(BaseModel):
    trigger_type: str
    enabled: bool


@router.post("/me/notification-preferences")
def set_notification_preference(
    body: NotificationPreferenceUpdate,
    user: User = Depends(get_current_user),
):
    """Toggle a single proactive-trigger on or off for the current user.

    The set of disabled triggers lives in app_state under the per-user key
    ``notif_disabled:user_id=<id>``. Returns the same structure as
    ``GET /me/notification-preferences`` so the UI can re-sync without a
    second round-trip.
    """
    from src.services.proactive_messages import (
        TRIGGER_TYPES, TRIGGER_TYPE_NAMES,
        get_disabled_triggers, set_disabled_triggers,
    )
    if body.trigger_type not in TRIGGER_TYPE_NAMES:
        raise HTTPException(status_code=400, detail=f"Unknown trigger_type: {body.trigger_type}")
    disabled = get_disabled_triggers(user.id)
    if body.enabled:
        disabled.discard(body.trigger_type)
    else:
        disabled.add(body.trigger_type)
    set_disabled_triggers(user.id, disabled)
    return {
        "triggers": [
            {**t, "enabled": t["type"] not in disabled}
            for t in TRIGGER_TYPES
        ],
    }
