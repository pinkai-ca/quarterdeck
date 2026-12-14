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
SYSTEMS = 'systems'
SETTLE_REFUSED = "a reviewed retry's outcome is settled from an operator shell or by a systems seat in that seat"
FINDINGS = ('unclaimed', 'held', 'evidence')  # what a settlement may record, each read from the attempt's own files


@dataclass(frozen=True)
class Caller:
    seat: str | None  # None: an operator shell
    how: str


def admit(ship) -> Caller:
    """The caller this retry is taken for, or ShipError naming why this process may not take it."""
    def officer(seat):
        officers = [name for name, spec in ship.seats.items() if spec.role == ROLE]
        if officers == [seat]:
            return None
        return (f'{seat} is a {_role(ship, seat)} seat' if seat not in officers
                else f'this ship declares more than one {ROLE} seat ({", ".join(officers)})')
    return _admitted(ship, REFUSED, officer)


def admit_systems(ship) -> Caller:
    """The caller a reviewed retry's settlement is recorded for: an operator shell, or any seat this ship declares
    with role ``systems``, running in that seat, read as ``admit`` reads one; ShipError otherwise."""
    return _admitted(ship, SETTLE_REFUSED,
                     lambda seat: None if _role(ship, seat) == SYSTEMS else f'{seat} is a {_role(ship, seat)} seat')


def _role(ship, seat) -> str:
    spec = ship.seats.get(seat)
    return spec.role if spec is not None else 'undeclared'


def _admitted(ship, refused: str, fits) -> Caller:
    """An operator shell, or the seat this process is proved to run in, of this ship, when ``fits(seat)`` names no
    reason against it; ShipError(``refused``; why) otherwise."""
    from . import post_sender, tended_access
    if tended_access.actor() is not None:
        raise ShipError(f"{refused}; a tended ship's actor is refused")
    claimed = os.environ.get('QD_SEAT') or None
    session = post_sender.seat_session(ship)
    if claimed is None and session is None:
        return Caller(None, 'an operator shell: no QD_SEAT and no seat session')
    seat = claimed or session.seat
    if session is None:
        raise ShipError(f"{refused}; QD_SEAT names {seat}, but this process is not proved to run in its session")
    if os.path.realpath(session.ship) != os.path.realpath(ship.folder):
        raise ShipError(f"{refused}; this process runs in seat {session.seat} of ship {session.ship.name}")
    if session.seat != seat:
        raise ShipError(f"{refused}; QD_SEAT names {seat}, but this process runs in seat {session.seat}'s session")
    if (why := fits(seat)) is not None:
        raise ShipError(f"{refused}; {why}")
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
    another invocation of the same act settles nothing of an earlier one. In the retry's record a settlement (settle)
    closes its own invocation too; the publication's record has none."""
    path = ship.runtime / 'program-releases' / program / journal
    try:
        raw = path.read_bytes() if path.is_file() and not path.is_symlink() else b''
    except OSError:
        return [UNREADABLE]
    try:
        entries = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
    except (UnicodeError, ValueError):
        return [UNREADABLE]
    if not all(isinstance(entry, dict) for entry in entries):
        return [UNREADABLE]
    if journal == JOURNAL:
        return [UNRECORDED] if any(_ended(entry) for entry in _unsettled(entries)) else []
    open_acts = {}
    for entry in entries:
        key = (entry.get('pid'), entry.get('start'))
        if entry.get('act') == 'asked':
            open_acts[key] = entry
        elif entry.get('act') == 'outcome':
            open_acts.pop(key, None)
    return [UNRECORDED] if any(_ended(entry) for entry in open_acts.values()) else []


def _identity(entry) -> tuple:
    """A reviewed retry invocation, whole: its process (pid and start, None for a line written before starts were
    kept), its digest, attempt and review."""
    return tuple(entry.get(name) for name in ('pid', 'start', 'digest', 'attempt', 'review'))


def _unsettled(entries) -> list[dict]:
    """The retry record's asked lines with no outcome or settlement of their own, paired by the whole identity, in
    order. Two asked lines of one identity (a pid used again, before starts were kept) are both kept, and a closing
    line closes the latest still open before it: a process writes its outcome after its own asked line."""
    unsettled = []
    for entry in entries:
        if entry.get('act') == 'asked':
            unsettled.append(entry)
        elif entry.get('act') in ('outcome', 'settled'):
            same = [at for at, asked in enumerate(unsettled) if _identity(asked) == _identity(entry)]
            if same:
                del unsettled[same[-1]]
    return unsettled


def _digest_of(path):
    import hashlib
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        return hashlib.sha256(stream.read()).hexdigest()


def settle(ship, qualification, caller: Caller, *, digest: str, attempt: int, review: str, pid: int,
           start: str | None, found: str) -> str:
    """Record, for one reviewed retry invocation whose process ended without its outcome line, the outcome its
    attempt's own files prove, as the caller (admit_systems) attests it. The invocation is matched exactly (its pid,
    its start or, for a line written before starts were kept, none, its digest, attempt and review) among the asked
    lines with no outcome or settlement of their own, and only one may match. ``found`` must be what the
    qualification's own proof (settlement_finding, under the attempt lock) shows: 'unclaimed', 'held' or
    'evidence'. The record is read, matched and appended under that lock, so a concurrent settlement waits its turn
    and then finds the invocation settled. One 'settled' line is appended; nothing is rewritten or removed."""
    if found not in FINDINGS:
        raise ShipError(f'a settlement records one of {", ".join(FINDINGS)}; nothing was settled')
    program = qualification.forms.PROGRAM
    path = ship.runtime / 'program-releases' / program / JOURNAL

    def locked(shown: str, folder) -> str:
        try:
            raw = path.read_bytes() if path.is_file() and not path.is_symlink() else b''
            entries = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
            if not all(isinstance(entry, dict) for entry in entries):
                raise ValueError('not a record line')
        except (OSError, UnicodeError, ValueError):
            raise ShipError('the retry caller record cannot be read whole; nothing was settled') from None
        wanted = (pid, start, digest, attempt, review)
        matches = [asked for asked in _unsettled(entries) if _identity(asked) == wanted]
        if len(matches) != 1:
            raise ShipError('no invocation without an outcome matches that pid, start, digest, attempt and review; '
                            'nothing was settled' if not matches else
                            'more than one invocation matches that identity; nothing was settled')
        if not _ended(matches[0]):
            raise ShipError("that invocation's process still runs: its act may still be settling; nothing was settled")
        if shown != found:
            raise ShipError(f"the attempt's own files show {shown}, not {found}; nothing was settled")
        record(ship, program, {
            'act': 'settled', 'pid': pid, 'start': start, 'digest': digest, 'attempt': attempt, 'review': review,
            'caller': caller.seat or 'operator', 'how': caller.how, 'found': found,
            'started_sha256': _digest_of(folder / 'started.json'), 'result_sha256': _digest_of(folder / 'result.json'),
        })
        return (f"settled: that invocation is recorded as {found}, as its attempt's own files show; "
                'its alert is cleared')
    return qualification.settlement_finding(ship, digest, attempt, review, locked)
