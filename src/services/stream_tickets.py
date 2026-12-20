"""
Curatarr - Stream Ticket Service

Provides short-lived, one-time tickets for SSE streams.
This allows us to avoid passing JWT tokens in URL query parameters.
"""

import uuid
import time
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# In-memory ticket store: {ticket_id: {"user_id": int, "ver": int, "expires": float}}
_tickets: dict[str, dict] = {}

TICKET_TTL = 60  # seconds


def create_ticket(user_id: int, token_version: int = 0) -> str:
    """Create a short-lived ticket for a user. It carries the token version
    of the session that asked for it, so a sign-out in the ticket's 60 s
    also kills the ticket."""
    # Clean up expired tickets
    _cleanup_expired()

    ticket_id = str(uuid.uuid4())
    _tickets[ticket_id] = {
        "user_id": user_id,
        "ver": int(token_version or 0),
        "expires": time.time() + TICKET_TTL
    }
    logger.debug("Created stream ticket for user %d: %s", user_id, ticket_id)
    return ticket_id


def redeem_ticket(ticket_id: str) -> Optional[tuple[int, int]]:
    """Validate and redeem a ticket, returning (user_id, token_version) if
    valid. The caller still checks the account: a ticket only says who."""
    _cleanup_expired()

    ticket = _tickets.pop(ticket_id, None)
    if not ticket:
        return None

    if time.time() > ticket["expires"]:
        return None

    return ticket["user_id"], ticket["ver"]


def _cleanup_expired():
    """Remove expired tickets from the store."""
    now = time.time()
    # a list() copy: /ticket adds from the threadpool while /stream pops on the loop
    expired = [tid for tid, data in list(_tickets.items()) if now > data["expires"]]
    for tid in expired:
        _tickets.pop(tid, None)
