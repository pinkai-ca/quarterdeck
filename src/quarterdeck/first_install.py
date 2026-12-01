"""What a ship's first install accepts in its runtime: today's absence of launch history, and two proved leftovers.

A ship's first copy records provider routes from its first launch on, so its install must find no trace of a seat that
launched before it. ``route_cutover.require_virgin`` is that check, and every one of its other callers keeps it. A
first install (the parent's ``check_transition`` and its staged copy's ``--version`` proof) calls ``require`` here
instead. ``require`` accepts every runtime ``require_virgin`` accepts, a ``.moved`` mark alone and empty folders
included, and in addition only these two leftovers of work that launched no crew seat:

- ``runtime/tmux`` holding exactly one entry, ``server``: a socket by lstat, of this user, to which a connection is
  refused (ECONNREFUSED), and the same inode when read again afterwards. Setup's live check leaves it, since tmux
  keeps the socket file when its server exits. The proof starts no tmux and types nothing; the socket stays.
- in ``runtime/locks/lifecycle``: regular files by lstat, of this user, with zero bytes, named for a seat declared
  in the ship file or for one of the check's two seats (check-<program>-<run>, check-wake-<program>-<run>). An
  exclusive non-blocking flock on that inode succeeds, and inode and size are the same afterwards. A ``qd down`` of
  a crew that never started leaves them. The flock is let go at once: nothing is held.

Any other entry or answer, and any error, refuses, by kind and path, with what to do. Nothing is deleted.

The order of reading is history (trusted, seats, evidence), then the leftovers, then history again, so that a launch
which ends between the first two readings is seen in the last. No lock is taken against a start, and none was before:

- A start that begins after the last reading is today's window, the same as ``require_virgin``'s.
- A start that begins after a leftover's own probe (a claim of a lock once its flock is let go, a tmux server bound
  after the socket's re-read) and has written nothing history reads (trusted/<seat> files, seats/) by the last reading
  also passes. This window is new only for a ship with a leftover, which today's check refused whatever its state: it
  opens when that leftover's probe ends, a few system calls before the last reading.

Declared seat names come from the ship file's own ``[seats]`` table, the very keys ``Ship.seats`` is built from, read
only when a leftover lock needs a name other than a check seat's. The parent and the staged proof, which has no loaded
ship, so read the same names from the same file.
"""

from __future__ import annotations

import errno
import fcntl
import os
import socket
import stat
from pathlib import Path

from .ship import ShipError

ISSUES = 'https://github.com/pinkai-ca/quarterdeck/issues'
SOCKET = 'server'
CHECK_RUN_BYTES = 2  # check.py: secrets.token_hex(CHECK_RUN_BYTES) names both of a check's seats
REPORT = (f'this ship cannot prove that no seat ran before its first install; nothing needs deleting: report it at '
          f'{ISSUES} with this line')
BUSY = 'a qd command for this ship may be at work; let it finish, then run qd up again'


def check_seat_names(program: str, run: str) -> tuple[str, str]:
    """A check's two seats: the check's own, and the seat of its human-session waking line."""
    return f'check-{program}-{run}', f'check-wake-{program}-{run}'


def is_check_seat_name(name: str) -> bool:
    """Either of a check's seat names: a registered program and a run of CHECK_RUN_BYTES bytes in lower hex."""
    from .harness import NAMES

    for prefix in ('check-wake-', 'check-'):
        if name.startswith(prefix):
            program, dash, run = name[len(prefix):].rpartition('-')
            if (dash and program in NAMES and len(run) == 2 * CHECK_RUN_BYTES
                    and all(c in '0123456789abcdef' for c in run)):
                return True
    return False


def _refuse(ship, kind: str, path: Path, remedy: str = REPORT) -> ShipError:
    folder = Path(ship.folder)
    where = path.relative_to(folder) if path.is_relative_to(folder) else path
    return ShipError(f'{folder.name}: first install refused: {where} is {kind}; {remedy}')


def _lstat(ship, path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise _refuse(ship, 'unreadable', path) from None


def _entries(ship, folder: Path) -> list[Path]:
    """As route_cutover._entries: absent is empty, anything but a plain folder refuses."""
    info = _lstat(ship, folder)
    if info is None:
        return []
    if not stat.S_ISDIR(info.st_mode):
        raise _refuse(ship, 'not a plain folder', folder)
    try:
        return sorted(folder.iterdir())
    except OSError:
        raise _refuse(ship, 'unreadable', folder) from None


def _history(ship) -> None:
    """Exactly what require_virgin accepts of trusted, seats and the seat-move evidence."""
    from . import seat_migration, trusted_files

    runtime = Path(ship.runtime)
    for seat in _entries(ship, trusted_files.root(runtime)):
        for path in _entries(ship, seat):
            if path.name != seat_migration.MARK:
                raise _refuse(ship, "a seat's retained launch file", path)
    for folder, kind in ((runtime / 'seats', "a seat's launch folder"),
                         (runtime / 'evidence/seat-move', "a seat move's evidence")):
        for path in _entries(ship, folder):
            raise _refuse(ship, kind, path)


def _dead_socket(ship, path: Path) -> None:
    try:
        _prove_dead_socket(ship, path)
    except OSError:  # making, using or closing the probe: no answer, so nothing proved
        raise _refuse(ship, 'a socket whose server could not be proved absent', path) from None


def _prove_dead_socket(ship, path: Path) -> None:
    info = _lstat(ship, path)
    if info is None:  # gone since listed: tmux removes a dead socket when it starts a server
        raise _refuse(ship, 'a socket that changed while read', path, BUSY)
    if not stat.S_ISSOCK(info.st_mode):
        raise _refuse(ship, 'not a socket', path)
    if info.st_uid != os.getuid():
        raise _refuse(ship, 'a socket of another user', path)
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
    probe.settimeout(2)
    try:
        probe.connect(str(path))
    except ConnectionRefusedError:
        refused = True
    except OSError:
        refused = False
    else:
        refused = None
    finally:
        probe.close()
    if refused is None:
        raise _refuse(ship, 'the socket of a running tmux server', path,
                      f'{BUSY}; nothing needs deleting; if it stays, report it at {ISSUES} with this line')
    if not refused:
        raise _refuse(ship, 'a socket whose server could not be proved absent', path)
    after = _lstat(ship, path)
    if after is None or (after.st_dev, after.st_ino) != (info.st_dev, info.st_ino):
        raise _refuse(ship, 'a socket that changed while read', path)


def _declared(ship, path: Path) -> set[str]:
    from .ship import toml_table

    try:
        data, _ = toml_table((Path(ship.folder) / 'ship.toml').read_text())
    except (OSError, UnicodeDecodeError):
        data = None
    seats = data.get('seats') if isinstance(data, dict) else None
    if not isinstance(seats, dict):
        raise _refuse(ship, 'a lifecycle lock whose seat the ship file could not name', path)
    return set(seats)


def _unheld_empty_lock(ship, path: Path) -> None:
    try:
        _prove_unheld_empty_lock(ship, path)
    except OSError:  # fstat or close of the opened lock: nothing proved
        raise _refuse(ship, "a seat's lifecycle lock whose holder could not be read", path) from None


def _prove_unheld_empty_lock(ship, path: Path) -> None:
    kind = "a seat's lifecycle lock"
    info = _lstat(ship, path)
    if info is None:
        raise _refuse(ship, f'{kind} that changed while read', path, BUSY)
    if not stat.S_ISREG(info.st_mode):
        raise _refuse(ship, f'{kind} that is not a regular file', path)
    if info.st_uid != os.getuid():
        raise _refuse(ship, f'{kind} of another user', path)
    if info.st_size:
        raise _refuse(ship, f'{kind} that is not empty', path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOCTTY)
    except OSError:
        raise _refuse(ship, f'{kind} that could not be opened', path) from None
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise _refuse(ship, f'{kind} that changed while read', path)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                raise _refuse(ship, f'{kind} held by a running process', path, BUSY) from None
            raise _refuse(ship, f'{kind} whose holder could not be read', path) from None
        after = _lstat(ship, path)
        if after is None or (after.st_dev, after.st_ino, after.st_size) != (info.st_dev, info.st_ino, 0):
            raise _refuse(ship, f'{kind} that changed while read', path)
    finally:
        os.close(fd)  # the flock ends with it: nothing is held past the proof


def _leftovers(ship) -> None:
    runtime = Path(ship.runtime)
    tmux = _entries(ship, runtime / 'tmux')
    for path in tmux:
        if path.name != SOCKET:
            raise _refuse(ship, 'an entry the ship never makes there', path)
        _dead_socket(ship, path)
    declared = None
    for path in _entries(ship, runtime / 'locks/lifecycle'):
        stem, dot, suffix = path.name.rpartition('.')
        if not (dot and suffix == 'lock' and stem):
            raise _refuse(ship, 'a lifecycle lock of no declared or check seat', path)
        if not is_check_seat_name(stem):
            if declared is None:
                declared = _declared(ship, path)
            if stem not in declared:
                raise _refuse(ship, 'a lifecycle lock of no declared or check seat', path)
        _unheld_empty_lock(ship, path)


def require(ship) -> None:
    """require_virgin for a ship's first install: its acceptances, plus a dead tmux socket and unheld empty locks."""
    # Every read refuses at its own proof, by kind and path: no error reaches here unnamed.
    _history(ship)
    _leftovers(ship)
    _history(ship)  # a launch that ended while the leftovers were read is seen here
