"""The curator's stance on a deletion proposal at the moment it is resolved.

The approve and bulk paths (``deletion_actions``) and the reject route read
it for the resolution log; tests patch ``_latest_curator_stance_for_proposal``
here, and every caller resolves it through this module at call time.
"""
import re
from typing import Optional

from sqlalchemy.orm import Session

from src.database.models import ConversationMessage

_VERDICT_LINE = re.compile(
    r"VERDICT\W{0,6}(?:IS\s+)?[*_\s]*(OWNER\s+CALL|CONFIRM(?:ED)?\s+DELET\w*|"
    r"REVERSE\w*|KEEP|DELETE)", re.I)


# A no/not/never in the few words before a legacy token, in the same clause,
# turns it around: "NOT REVERSED" is no flip, "not confirmed" no confirmation.
_NEGATED = re.compile(r"\b(?:NOT|NICHT|NEVER|NIE|NO|KEIN\w*|ISN'T|WASN'T|AREN'T)\b"
                      r"[^\w.,;:!?]+(?:\w+[^\w.,;:!?]+){0,2}$")


def _said(upper: str, token: str) -> bool:
    """``token`` stands in ``upper`` as a word at least once without a
    negation just before it."""
    return any(not _NEGATED.search(upper[max(0, m.start() - 40):m.start()])
               for m in re.finditer(rf"\b{token}\b", upper))


def stance_polarity(content: str) -> Optional[str]:
    """The curator's last verdict in a reply, as resolution polarity.

    The LAST verdict line counts: a reply that walks through "the first
    verdict was DELETE" and lands on KEEP flipped. OWNER CALL is no stance
    either way. Without a verdict line, the old tokens decide, REVERSED
    over CONFIRMED (a flip mentioned at all is the signal that matters)."""
    hits = _VERDICT_LINE.findall(content or "")
    if hits:
        v = re.sub(r"\s+", " ", hits[-1].upper())
        if v == "OWNER CALL":
            return None
        return "REVERSED" if v.startswith(("KEEP", "REVERSE")) else "CONFIRMED"
    upper = (content or "").upper()
    if _said(upper, "REVERSED"):
        return "REVERSED"
    if _said(upper, "CONFIRMED") or _said(upper, "CONFIRM DELETION"):
        return "CONFIRMED"
    return None


def _latest_curator_stance_for_proposal(
    db: Session,
    user_id: int,
    proposal_id: int,
    fallback_pitch: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """Return ``(stance_text, polarity)`` for a deletion-proposal resolution.

    The latest assistant message in the ``deletion_proposal:{id}`` thread is
    the curator's final stance (a Discuss thread or Level-2 scan can move it
    away from the proposal's static pitch); without one, the pitch stands
    and polarity is None, so the caller keeps its default (delete =
    consensus, keep = override). Polarity is "REVERSED" (curator flipped to
    keep), "CONFIRMED" (held the delete) or None (no verdict, OWNER CALL).
    Stance text is capped at 500 chars, the CuratorResolutionLog column
    convention.
    """
    msg = (
        db.query(ConversationMessage)
        .filter(
            ConversationMessage.user_id == user_id,
            ConversationMessage.thread_id == f"deletion_proposal:{proposal_id}",
            ConversationMessage.role == "assistant",
        )
        .order_by(ConversationMessage.id.desc())
        .first()
    )

    if msg and (msg.content or "").strip():
        content = msg.content.strip()
        return content[:500], stance_polarity(content)

    # No chat history — fall back to the original pitch. Polarity stays None
    # because no verdict-token reasoning happened.
    return (fallback_pitch.strip()[:500] if fallback_pitch else None), None
