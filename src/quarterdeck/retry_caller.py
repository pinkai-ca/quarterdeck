"""Who may take a release check's reviewed retry, and the record of each one with its caller (law: identity).

The reviewed retry (attempt 2, or the one reviewed third attempt) is taken from an operator shell, as ever, or by the
seat this ship declares with role ``first-officer``, running in that seat. The captain's review message stays
required with every check of the qualification's own, so the act always needs two parties. Every other seat is
refused, and so is a tended ship's admitted actor.

A seat is read as ``qd post`` reads its sender (post_sender): QD_SEAT, and the session this process runs in, by its
pane ancestry, a program's marker beside a seat's home, or its jail. A process in a seat's session with QD_SEAT unset
is that seat, so unsetting it gains nothing; QD_SEAT naming a seat this process is not proved to run in is refused.

Each act is appended to ``runtime/program-releases/<program>/retry-callers.jsonl`` before it is taken: its caller and
how that caller was read, the digest, the attempt, the review and its process; then once more with its outcome.
Nothing is taken when the first line cannot be written. The line after the act never raises past it (record_after):
the act's own answer, exit code or exception stands, one fixed warning says the outcome was not recorded, and the
status line shows a content-free alert (unrecorded) once that process has ended; only its own outcome line settles it.
A line written short is a failure, never an append. The record is its own file, beside the attempts and never inside
one: no attempt's claim, result, admission or ticket changes.

The commands taken from an operator shell alone (a release move or catch-up, a route qualification, an authorized
qualification and a wave's review) guard through ``operator_only``, the same reading as ``admit``'s operator branch:
no QD_SEAT, no tended ship's actor and no seat's session is the operator; anything else is a seat, refused.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from datetime import datetime, timezone

from .ship import ShipError

ROLE = 'first-officer'
JOURNAL = 'retry-callers.jsonl'
PUBLICATIONS = 'publish-callers.jsonl'  # the reviewed publication's and its revert's acts, beside it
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


def operator_only(ship, refused: str) -> None:
    """ShipError(``refused``) unless this process is an operator shell, read as ``admit`` reads one: QD_SEAT or a
    tended ship's admitted actor is a seat, and so is a process in a seat's session with QD_SEAT unset."""
    from . import post_sender, tended_access
    if tended_access.caller() is not None:
        raise ShipError(refused)
    if (session := post_sender.seat_session(ship)) is not None:
        raise ShipError(f"{refused}; this process runs in seat {session.seat}'s session")


def record(ship, program: str, entry: dict, *, journal: str = JOURNAL) -> None:
    """Append one complete line to the program's retry caller record (or another of its act records, ``journal``);
    raises ShipError when it cannot be written."""
    from . import release_discovery as discovery
    line = json.dumps({'at': datetime.now(timezone.utc).isoformat(), **entry}, sort_keys=True) + '\n'
    try:
        with (discovery.directory(ship.runtime / 'program-releases', 0o700, create=True) as parent,
              discovery.directory(parent.path / program, 0o700, create=True) as folder):
            fd = os.open(journal, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                         dir_fd=folder.fd)
            data = line.encode()
            try:
                if (written := os.write(fd, data)) != len(data):  # a short append is not a whole line
                    raise OSError(f'{written} of {len(data)} bytes written')
            finally:
                os.close(fd)
    except (OSError, discovery.UnownedFile) as error:
        kind = 'retry caller' if journal == JOURNAL else 'publication caller'
        raise ShipError(f'the {kind} record cannot be written ({error.__class__.__name__}); nothing was taken')


UNRECORDED_WARNING = 'qd: warning: the outcome of this act could not be recorded; the status line shows it'
UNRECORDED = 'a reviewed release act has no recorded outcome'
UNREADABLE = 'the reviewed release act record cannot be read'


def record_after(ship, program: str, entry: dict, *, journal: str = PUBLICATIONS) -> bool:
    """The line after an act: True when written. It never raises past the act, so the act's own answer, exit code or
    exception stands; on failure the caller prints UNRECORDED_WARNING alone, and the status line reads the asked line
    without its outcome (unrecorded)."""
    try:
        record(ship, program, entry, journal=journal)
        return True
    except ShipError:
        return False


def _ended(entry) -> bool:
    from .servicectl import process_start
    pid, start = entry.get('pid'), entry.get('start')
    if type(pid) is not int or pid <= 0:
        return True
    current = process_start(pid)
    return current is None or (isinstance(start, str) and current != start)


def unrecorded(ship, program: str, *, journal: str = PUBLICATIONS) -> list[str]:
    """The status line's alert, content-free: an act asked whose process has ended without its outcome line, or the
    record unreadable. Nothing of the act is shown. Each outcome line settles only its own asked line, by its process:
    another invocation of the same act settles nothing of an earlier one."""
    path = ship.runtime / 'program-releases' / program / journal
    try:
        raw = path.read_bytes() if path.is_file() and not path.is_symlink() else b''
    except OSError:
        return [UNREADABLE]
    try:
        entries = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
    except (UnicodeError, ValueError):
        return [UNREADABLE]
    open_acts = {}
    for entry in entries:
        if not isinstance(entry, dict):
            return [UNREADABLE]
        key = (entry.get('pid'), entry.get('start'))
        if entry.get('act') == 'asked':
            open_acts[key] = entry
        elif entry.get('act') == 'outcome':
            open_acts.pop(key, None)
    return [UNRECORDED] if any(_ended(entry) for entry in open_acts.values()) else []
