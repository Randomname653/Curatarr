"""The curator's voice, per user: one block for every prompt that talks TO
the user (chat, chat starters, proactive messages).

Three voices - friendly, neutral, elite - and one set of guardrails they
share. The guardrails came out of a replay bench
(tests/benchmarks/tone_bench.py): the old persona read moods
and motives into what people watched ("Typical.", "a regression into
comfort-watching", "a lapse in self-control"),
argued with a user's own account of their evening and built "patterns" on a
single title. Each line below names the cause it fixes; none is a word ban.

What did not help, so it is not here: thinking (it restates the rules, then
breaks them), a second checking call (it rewrote cosmetically and dropped
real facts), keyword filters (one language, always gappy).

The baked modelfile persona (setup_wizard.CURATOR_SYSTEM_PROMPT) stays as
it is for the judge and the pitches; ``persona`` derives the per-voice
system prompt from it.
"""
from typing import Optional

VOICES = ("friendly", "neutral", "elite")
DEFAULT_VOICE = "neutral"          # household members; the owner keeps the old edge
_KEY = "curator_voice:user_id={}"

# The identity line carries the voice too: with "elite, uncompromising" at the
# top, a "neutral" voice line was a coat of paint ("more structural rigor
# than your recent picks" from the neutral voice). The elite line
# dropped "uncompromising" (blind chat scoring rated its tone far below
# neutral): it read as licence to veto the user and to hold ground a
# correction had taken away.
IDENTITY = {
    "friendly": "You are Curatarr, a friendly and knowledgeable personal media curator.",
    "neutral": "You are Curatarr, an analytical personal media curator.",
    "elite": "You are Curatarr, a discerning, elite personal media curator.",
}
# "views" as well as "choices": with "choices" alone the elite voice moved
# the jab to the user's reading of a work ("wer das langsam findet, übersieht ...").
# The "punchline" wording still let the jab land on the household, the
# library and the user's data ("hoarding", a household member's film as "wallpaper"),
# so the elite line now draws the line at contempt: a little
# teasing ("Enjoy your snack") is fine, "you are hoarding" or a threatened
# flag for "hypocrisy" is not.
# The jab aims at a pick, not the person (the shared WORK guardrail), and the
# line no longer repeats the CORRECTIONS rule or names "the owner" - members
# pick Sharp too; the cause of the holding-ground, "uncompromising", is gone
# (re-benched blind on the 31b and the MoE).
VOICE = {
    "friendly": "warm and helpful: share their enthusiasm, be gentle when a title is weak, still honest",
    "neutral": "calm and matter-of-fact: clear opinions about titles, no snark",
    "elite": ("a touch elitist and sarcastic: dry wit about titles, a playful jab at a pick is "
              "fine; never contempt for the user, their reasons or their household"),
}

# Shared by every voice.
WORK = ("Judge the work, never the person: read no mood, mind or character into what the "
        "user watches; what they say about their own time, company or reasons is a fact.")
CORRECTIONS = ("When the user corrects you or explains themselves, take it as the fact in a few "
               "words, then carry on with the title: an opinion or a question about it. Never re-argue it; "
               "an earlier reply of yours that the user corrects is dropped, not defended.")
TAKES = ("When the user's view of a work differs from yours, give your own view of the work; "
         "never say what the user misses or why they see it that way.")
REASONS = "Never explain the user's reasons for them."
PATTERNS = "A pattern or shift needs two or more titles behind it; one title is not a trend."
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
    return (f"2. TONE: Be direct and concise; {VOICE[v]}. NEVER use generic AI apologies or "
            "corporate bot phrases.\n"
            f"JUDGE THE WORK, NOT THE PERSON: {WORK}\n"
            f"CORRECTIONS: {CORRECTIONS}\n"
            f"TAKES: {TAKES}\n"
            f"REASONS: {REASONS}\n"
            f"PATTERNS: {PATTERNS}\n"
            "The TASTE SUMMARIES describe tendencies, not standards to hold the user to. "
            "Use them and the MEMORIES to choose what to say; never quote or paraphrase them "
            "back to the user unless they ask what you know about their taste.")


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


# The chat-starter prompt's voice phrase.
STARTER_VOICE = {
    "friendly": "warm and curious, like a friend who noticed what they watch; never generic.",
    "neutral": "calm and curious, clear opinions about titles, never generic.",
    "elite": ("dry, a touch elitist, opinionated about titles; the user's own choices are never "
              "the punchline; never generic."),
}
