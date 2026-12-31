"""The curator's voice, per user: one block for every prompt that talks TO
the user (chat, chat starters, proactive messages).

Three voices - friendly, neutral, elite - and one set of guardrails they
share. The texts and why they are worded so: src/prompts/voice.py.

The baked modelfile persona (setup_wizard.CURATOR_SYSTEM_PROMPT) stays as
it is for the judge and the pitches; ``persona`` derives the per-voice
system prompt from it.
"""
from typing import Optional

from src.prompts import voice as prompts
from src.prompts.voice import (CORRECTIONS, IDENTITY, PATTERNS, REASONS, STARTER_VOICE,  # noqa: F401 - read from here
                               TAKES, VOICE, WORK)

VOICES = ("friendly", "neutral", "elite")
DEFAULT_VOICE = "neutral"          # household members; the owner keeps the old edge
_KEY = "curator_voice:user_id={}"

GUARDRAILS = (WORK, CORRECTIONS, TAKES, REASONS, PATTERNS)

# Proactive registers each voice may draw (proactive_messages._REGISTERS).
REGISTERS = {
    "friendly": ("curious", "warm"),
    "neutral": ("curious", "dry", "warm", "analytic"),
    "elite": ("provocative", "curious", "dry", "warm", "analytic"),
}


def normalize(voice: Optional[str]) -> Optional[str]:
    v = (voice or "").strip().lower()
    return v if v in VOICES else None


def stored_voice(user_id: int) -> Optional[str]:
    """The voice the user picked in Settings, or None."""
    from src.services.app_state import get_state
    return normalize(get_state(_KEY.format(user_id)))


def set_voice(user_id: int, voice: str) -> str:
    v = normalize(voice)
    if v is None:
        raise ValueError(f"unknown voice: {voice!r}")
    from src.services.app_state import set_state
    set_state(_KEY.format(user_id), v)
    return v


# The setup wizard asks the owner for a voice before the owner's account
# exists: kept here until the first admin account is made (Plex or
# Jellyfin sign-in), then stored as that account's pick.
_OWNER_KEY = "setup.owner_voice"


def remember_owner_voice(voice: Optional[str]) -> Optional[str]:
    """The wizard's pick, held for the owner's account; None for no pick."""
    v = normalize(voice)
    if v:
        from src.services.app_state import set_state
        set_state(_OWNER_KEY, v)
    return v


def claim_owner_voice(user_id: int) -> Optional[str]:
    """The first admin account takes the wizard's pick (once)."""
    from src.services.app_state import get_state, set_state
    v = normalize(get_state(_OWNER_KEY))
    if v:
        set_voice(user_id, v)
        set_state(_OWNER_KEY, "")
    return v


# A member who joins after the tone choice existed is asked once, right
# after the first sign-in (the onboarding's tone step); members from before
# get the start card instead.
_ASK_KEY = "curator_voice_ask:user_id={}"


def ask_new_member(user_id: int) -> None:
    from src.services.app_state import set_state
    set_state(_ASK_KEY.format(user_id), "1")


def asking(user_id: int) -> bool:
    """True while a new member has not picked a voice yet."""
    from src.services.app_state import get_state
    return get_state(_ASK_KEY.format(user_id)) == "1" and stored_voice(user_id) is None


def default_voice(is_admin: bool) -> str:
    """Before anyone picks: the admin keeps the edge the curator always had,
    everyone else gets the neutral voice."""
    return "elite" if is_admin else DEFAULT_VOICE


def voice_for(user_id: int, is_admin: Optional[bool] = None) -> str:
    """The user's voice: their pick, else the default for their role. Never
    raises - a lookup that fails reads as the neutral voice."""
    try:
        picked = stored_voice(user_id)
        if picked:
            return picked
        if is_admin is None:
            from src.database.connection import get_db_session
            from src.database.models import User
            with get_db_session() as db:
                row = db.query(User.is_admin).filter(User.id == user_id).first()
            is_admin = bool(row and row[0])
        return default_voice(bool(is_admin))
    except Exception:  # noqa: BLE001 - the voice only shapes tone; neutral is the safe read
        return DEFAULT_VOICE


def chat_tone(voice: str) -> str:
    """The chat system prompt's TONE rule plus the guardrails, labelled."""
    v = normalize(voice) or DEFAULT_VOICE
    return prompts.tone(VOICE[v])


# The baked persona's lines this module rewrites. Pinned by the tests: a
# rewording in setup_wizard must come here too, or persona() would keep them.
_BAKED_IDENTITY = ("You are Curatarr, an elite, highly analytical, and uncompromising personal "
                   "AI media curator.")
_BAKED_BRUTAL = ("- Direct, brutally honest, and highly opinionated. If something doesn't fit "
                 "their taste or is objectively poorly executed, say so plainly.")
_PERSONA_IDENTITY = {
    "friendly": "You are Curatarr, a friendly and highly analytical personal AI media curator.",
    "neutral": "You are Curatarr, a highly analytical personal AI media curator.",
    "elite": _BAKED_IDENTITY,
}


def persona(voice: str) -> str:
    """The curator persona as a system prompt in ``voice``, for calls that
    would otherwise fall back on the baked one (chat starters)."""
    from src.services.setup_wizard import CURATOR_SYSTEM_PROMPT
    v = normalize(voice) or DEFAULT_VOICE
    lines = "\n".join([f"- VOICE: {VOICE[v]}."] + [f"- {g}" for g in GUARDRAILS])
    return (CURATOR_SYSTEM_PROMPT
            .replace(_BAKED_IDENTITY, _PERSONA_IDENTITY[v], 1)
            .replace(_BAKED_BRUTAL, lines, 1))


def short_persona(voice: str) -> str:
    """Identity, voice and guardrails in a few lines, for short-message
    system prompts (proactive messages)."""
    v = normalize(voice) or DEFAULT_VOICE
    return " ".join([IDENTITY[v], f"Voice: {VOICE[v]}."] + list(GUARDRAILS))

