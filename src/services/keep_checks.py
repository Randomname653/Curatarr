"""Keep checks of chat turns that are still waiting to run.

A check (services/protection_intent) waits for the user to be quiet, so it
does not slow the next message of the same talk. Once the talk is left there
is nothing to wait for: ``release`` lets it run at once. ``pending`` names
the proposals whose keep is not decided yet, for the Deletions list.
"""
import asyncio
from contextlib import contextmanager
from typing import Iterator, Optional

from src.services.debate_outcome import proposal_id_of


class _Check:
    def __init__(self, user_id: int, thread_id: Optional[str], shown: bool):
        self.user_id, self.thread_id, self.shown = user_id, thread_id, shown
        self.left = asyncio.Event()
        self.loop = asyncio.get_running_loop()

    def release(self) -> None:
        # callers may sit on a pool thread; an Event belongs to its loop
        self.loop.call_soon_threadsafe(self.left.set)


_checks: list[_Check] = []


@contextmanager
def waiting(user_id: int, thread_id: Optional[str], *, shown: bool) -> Iterator[asyncio.Event]:
    """Registers a check while it runs; yields the event set when the user
    leaves. ``shown``: the message reads like a keep, so its card says so."""
    c = _Check(user_id, thread_id, shown)
    _checks.append(c)
    try:
        yield c.left
    finally:
        _checks.remove(c)


def release(user_id: int, thread_id: Optional[str] = None) -> None:
    """The user left this talk (or, without one, all of them)."""
    for c in list(_checks):
        if c.user_id == user_id and thread_id in (None, c.thread_id):
            c.release()


def entered(user_id: int, thread_id: str) -> None:
    """The user opened or wrote in this talk: they left all the others."""
    for c in list(_checks):
        if c.user_id == user_id and c.thread_id != thread_id:
            c.release()


def list_opened(user_id: int) -> list[int]:
    """Whoever looks at the Deletions list has left the chat: the waiting
    checks run now. Returns the proposals they are about."""
    release(user_id)
    return pending(user_id)


def pending(user_id: int) -> list[int]:
    ids = {proposal_id_of(c.thread_id) for c in list(_checks) if c.user_id == user_id and c.shown}
    return sorted(i for i in ids if i)
