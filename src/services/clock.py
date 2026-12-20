"""The server's one clock.

``utc_now()`` is for every time that is stored, compared or sent: naive UTC,
the form the database and the caches hold. ``household_now()`` is the wall
clock of the house (the process zone: ``TZ`` in Docker, the system zone on
Windows), only for what a person sets by the clock: night windows, the
scheduler's hours, "today" in a Wrap-Up. ``to_household()`` turns a stored
UTC time into that wall clock for wording.

Nothing else in src/ reads the system clock as a datetime
(tests/test_clock_ratchet.py); tests stop or move time here.
"""
from __future__ import annotations

from datetime import datetime, timezone


def utc_now() -> datetime:
    """Now as naive UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utc_now_aware() -> datetime:
    """Now as aware UTC, for the few APIs that need a zone attached."""
    return datetime.now(timezone.utc)


def utc_from_timestamp(ts: float) -> datetime:
    """A Unix timestamp as naive UTC."""
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None)


def household_now() -> datetime:
    """Now on the household's wall clock, naive."""
    return datetime.now()


def to_household(utc: datetime) -> datetime:
    """A naive UTC time on the household's wall clock, naive."""
    return utc.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
