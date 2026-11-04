"""Which slot does a caller get? Pure logic, no I/O, so every rule has a unit test."""

from dataclasses import dataclass
from datetime import datetime
from typing import Optional


@dataclass(frozen=True)
class MeetingRequest:
    """What the caller asked for. Exact time: requested_start. Otherwise a window."""

    requested_start: Optional[datetime] = None
    window_start: Optional[datetime] = None
    window_end: Optional[datetime] = None


def choose_slot(slots, request: MeetingRequest, recorded_at: datetime, excluded=frozenset()):
    """Return the slot dict to book, or None when nothing fits.

    The reference time is when the call took place, never the wall clock: a call
    from 30 October must book the same slot whenever the system happens to run.
    Slots already in the past at the time of the call are never offered.
    """
    available = sorted(
        (s for s in slots if s["available"] and s["start"] not in excluded),
        key=lambda s: datetime.fromisoformat(s["start"]),
    )
    for slot in available:
        start = datetime.fromisoformat(slot["start"])
        end = datetime.fromisoformat(slot["end"])
        if start < recorded_at:
            continue
        if request.requested_start is not None:
            # The requested slot sorts first if free; otherwise the next one after it.
            if start >= request.requested_start:
                return slot
            continue
        if request.window_start is not None and start < request.window_start:
            continue
        if request.window_end is not None and end > request.window_end:
            continue
        return slot
    return None
