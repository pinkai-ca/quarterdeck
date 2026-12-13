"""Who may take a release check's reviewed retry, and the record of each one with its caller (law: identity).

The reviewed retry (attempt 2, or the one reviewed third attempt) is taken from an operator shell, as ever, or by the
seat this ship declares with role ``first-officer``, running in that seat. The captain's review message stays
required with every check of the qualification's own, so the act always needs two parties. Every other seat is
refused, and so is a tended ship's admitted actor.

A seat is read as ``qd post`` reads its sender (post_sender): QD_SEAT, and the session this process runs in, by its
pane ancestry, a program's marker beside a seat's home, or its jail. A process in a seat's session with QD_SEAT unset
is that seat, so unsetting it gains nothing; QD_SEAT naming a seat this process is not proved to run in is refused.

Each act is appended to ``runtime/program-releases/<program>/retry-callers.jsonl`` before it is taken: its caller and
how that caller was read, the digest, the attempt and the review; then once more with its outcome. Nothing is taken
when that line cannot be written. The record is its own file, beside the attempts and never inside one: no attempt's
claim, result, admission or ticket changes.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from datetime import datetime, timezone

from .ship import ShipError

ROLE = 'first-officer'
JOURNAL = 'retry-callers.jsonl'
OUTCOME_CHARS = 300  # the command's own answer, bounded
REFUSED = "a release check's reviewed retry is taken from an operator shell or by the first officer in that seat"


@dataclass(frozen=True)
class Caller:
    seat: str | None  # None: an operator shell
    how: str


def admit(ship) -> Caller:
    """The caller this retry is taken for, or ShipError naming why this process may not take it."""
    from . import post_sender, tended_access
    if tended_access.actor() is not None:
        raise ShipError(f"{REFUSED}; a tended ship's actor is refused")
    claimed = os.environ.get('QD_SEAT') or None
    session = post_sender.seat_session(ship)
    if claimed is None and session is None:
        return Caller(None, 'an operator shell: no QD_SEAT and no seat session')
    seat = claimed or session.seat
    if session is None:
        raise ShipError(f"{REFUSED}; QD_SEAT names {seat}, but this process is not proved to run in its session")
    if os.path.realpath(session.ship) != os.path.realpath(ship.folder):
        raise ShipError(f"{REFUSED}; this process runs in seat {session.seat} of ship {session.ship.name}")
    if session.seat != seat:
        raise ShipError(f"{REFUSED}; QD_SEAT names {seat}, but this process runs in seat {session.seat}'s session")
    officers = [name for name, spec in ship.seats.items() if spec.role == ROLE]
    if officers != [seat]:
        spec = ship.seats.get(seat)
        role = spec.role if spec is not None else 'undeclared'
        why = (f'{seat} is a {role} seat' if seat not in officers
               else f'this ship declares more than one {ROLE} seat ({", ".join(officers)})')
        raise ShipError(f"{REFUSED}; {why}")
    return Caller(seat, 'QD_SEAT and its session' if claimed else 'its session, with QD_SEAT unset')


def record(ship, program: str, entry: dict) -> None:
    """Append one complete line to the program's retry caller record; raises ShipError when it cannot be written."""
    from . import release_discovery as discovery
    line = json.dumps({'at': datetime.now(timezone.utc).isoformat(), **entry}, sort_keys=True) + '\n'
    try:
        with (discovery.directory(ship.runtime / 'program-releases', 0o700, create=True) as parent,
              discovery.directory(parent.path / program, 0o700, create=True) as folder):
            fd = os.open(JOURNAL, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                         dir_fd=folder.fd)
            try:
                os.write(fd, line.encode())
            finally:
                os.close(fd)
    except (OSError, discovery.UnownedFile) as error:
        raise ShipError(f'the retry caller record cannot be written ({error.__class__.__name__}); nothing was taken')
