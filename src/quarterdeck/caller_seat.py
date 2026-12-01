"""Whether the process running qd is a seat's, by the strongest evidence it has: QD_SEAT and its process ancestry.

The ancestry is read from /proc: a seat's launch records its pane process's pid and start time, and a process that
descends from one runs in that seat. This tells a seat's process from an ordinary terminal; it does not
authenticate anyone. A process that left the ancestry (detached, or started outside the pane) and has no QD_SEAT
looks like an ordinary terminal, and a deliberate process can pretend to be one.
"""

from __future__ import annotations

from dataclasses import dataclass
import os

from .ship import ShipError


@dataclass(frozen=True)
class Caller:
    kind: str  # 'terminal', 'seat' or 'uncertain'
    name: str | None = None  # the seat, for 'seat'
    why: str = ''


def _ancestry() -> set[tuple[int, str]] | None:
    """(pid, start) of this process and every ancestor, or None where a link cannot be read."""
    from .request_queue import ANCESTRY_HOPS, _parent
    from .seat import process_start
    found, hop = set(), os.getpid()
    for _ in range(ANCESTRY_HOPS):
        if hop == 1:
            return found
        try:
            if os.stat(f'/proc/{hop}').st_uid != os.getuid():
                return found  # every seat's pane is this user's: nothing above another user's process is a seat
        except OSError:
            return None
        start = process_start(hop)
        if start is None:
            return None
        found.add((hop, start))
        parent = _parent(hop)
        if parent is None or parent <= 0:
            return None
        hop = parent
    return None


def read(ship, seats) -> Caller:
    """The caller of this qd. ``seats`` are the ship's Seat objects, whose recorded launches name their panes."""
    claimed = os.environ.get('QD_SEAT') or None
    ancestry = _ancestry()
    proved = []
    if ancestry is not None:
        for seat in seats:
            try:
                launched = seat.launched()
            except (OSError, ValueError, ShipError):
                continue  # a launch that cannot be read proves no seat here; the claim, if any, still counts
            if launched is not None and (launched.pid, getattr(launched, 'start', None)) in ancestry:
                proved.append(seat.name)
    if len(proved) > 1:
        return Caller('uncertain', why=f'this process descends from more than one seat ({", ".join(proved)})')
    if claimed is not None and claimed not in getattr(ship, 'seats', ()):
        return Caller('uncertain', why=f'QD_SEAT names {claimed!r}, which is no seat of this ship')
    if proved and claimed is not None and proved[0] != claimed:
        return Caller('uncertain', why=f'QD_SEAT names {claimed} but this process runs in {proved[0]}\'s pane')
    if proved:
        return Caller('seat', proved[0], 'its process descends from that seat\'s pane')
    if claimed is not None:
        return Caller('seat', claimed, 'QD_SEAT names it')
    if ancestry is None:
        return Caller('uncertain', why="this process's ancestry cannot be read")
    return Caller('terminal', why='no QD_SEAT and no seat\'s pane above this process')
