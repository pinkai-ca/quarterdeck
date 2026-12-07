"""One certain start (F1): an attempt with one decision, 'go' or 'cancel', the first made never replaced.

A start makes a private attempt, ``runtime/trusted/<seat>/attempts/<id>/`` (no jail sees the trusted folder), with an
id no one can guess. Its window runs only a small gate (start_gate), which waits, from a script of the attempt's own
(``launch.sh`` in its folder), so a shell that reads it late runs no other attempt's gate. The launch record is written whole,
as today; then exactly ONE decision is made: ``decision`` is created by link(), which fails if the name exists, so the
first word made, 'go' or 'cancel', can never be replaced. 'go' names that launch record by its identity, the gate's
exact pane, pid and start with the launch's time, which qd's own updates in place never change; with the boot, and
the record's digest as evidence only. The gate becomes the program by exec, with the same pid, only on that
exact 'go'. A start cut short before 'go' is settled by the next one, which links 'cancel': if 'cancel' wins, that
attempt's program can never start.

Every file is created exclusively, without following a link, written whole, then synced with its folder; a write or a
sync that fails stops the start before 'go'. After a power cut, a missing or unreadable file is a hold, not proof.

``latest`` names the newest attempt (replaced, and synced, before its window opens): launched() reads it and that one
attempt alone, never a scan. Every start settles every earlier attempt before it makes its own, so at most the
newest can be undecided. A launch retired by proof first gets ``retired``, naming its identity, in the attempt whose
'go' names it; a 'go' whose record is not on file and whose own process has ended is retired by that same proof.

A module that reads launch.json itself, not through Seat.launched(), relies on three facts: before 'go' nothing runs
beneath a gate's pid but the gate; a start begins only once the seat's earlier launch is retired; a cancelled gate
exits. A new direct reader that would type, signal, start, stop, deliver, claim or count on a record goes through
launched() instead.

The gate (start_gate) imports nothing of this module or the framework; it reads the same files by itself.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets

from . import trusted_files

ATTEMPTS = 'attempts'
LATEST = 'latest'
ATTEMPT = 'attempt.json'
COMMAND = 'command'
DECISION = 'decision'
OPENED = 'opened'  # the gate's exact pane, pid and start, written right after its window opens
RETIRED = 'retired'
GO, CANCEL = 'go', 'cancel'
VERSION = 1
LIMIT = 64 * 1024  # an attempt's own files are small; a larger one is not its own
LAUNCH_LIMIT = 64 * 1024 * 1024  # a launch record holds its argv, a brief and an opening included: read whole


class Damaged(Exception):
    """An attempt's file exists but is not whole, not its own form, or is reached through a link: a hold."""


def boot_id() -> str | None:
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip() or None
    except OSError:
        return None


def folder(trusted: Path) -> Path:
    return Path(trusted) / ATTEMPTS


def _sync_folder(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _create(path: Path, data: bytes, mode: int = 0o600) -> None:
    """A new file, whole and synced with its folder; FileExistsError if the name is taken, never replacing it."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(descriptor, view):]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    _sync_folder(path.parent)


def _read(path: Path, limit: int = LIMIT) -> bytes | None:
    """A file's bytes, read without following a link; None if it does not exist; Damaged otherwise."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise Damaged(f'{path.name} cannot be read ({type(error).__name__})') from None
    try:
        data, chunk = b'', b'.'
        while chunk and len(data) <= limit:
            chunk = os.read(descriptor, 1 << 20)
            data += chunk
    finally:
        os.close(descriptor)
    if len(data) > limit:
        raise Damaged(f'{path.name} is larger than its form')
    return data


def _json(path: Path, required: tuple[str, ...]) -> dict | None:
    raw = _read(path)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        raise Damaged(f'{path.name} is not whole') from None
    if not isinstance(data, dict) or data.get('version') != VERSION or any(key not in data for key in required):
        raise Damaged(f'{path.name} is not its form')
    return data


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# The words a seat shows, written directly after its name (each carries its own ': ' or ' held: '); none names a next
# step. The desk's words (G1 to G5), used exactly; evidence follows in brackets.
NOT_DECIDED = ': its start is recorded but not yet given its go; nothing is typed into it'
NOT_CANCELLED = (' held: an earlier start of it was cut short before it was given its go, and could not be cancelled; '
                 'nothing was started')
UNREADABLE = ' held: the record of an earlier start of it cannot be read; nothing more is started'
CANCELLED = ': its undecided start was cancelled; it never started'
MISMATCHED = (' held: an earlier start of it was given its go, but its launch record does not match; a program of it '
              'may be running; nothing more is started')
CHANGING = ': its start was changing while read'  # launched(): a mismatch whose launch or attempt kept moving

IDENTITY = ('pane', 'pid', 'start', 'at')  # a launch's identity: qd may update its record in place (an answered
# question, an opening's notice), which changes its digest but never these


def ended(made: dict) -> bool:
    """The process a 'go' allowed (its pid and start) has ended: no process of this user's has that pid and start.
    The same proof a normal retirement rests on."""
    from .seat import process_alive
    try:
        return not process_alive(int(made['pid']), str(made['start']))
    except (KeyError, TypeError, ValueError):
        return False  # not proven


def drop_ended_command(attempt: 'Attempt', made: dict) -> None:
    """A 'go' retired by proof whose process has ended: its gate can never take its command now, and the file may
    hold a launcher's values (an unjailed seat's proxy settings), so it goes. A process not proved ended keeps it."""
    if ended(made):
        attempt.drop_command()


def identity_of(data) -> tuple | None:
    if not isinstance(data, dict):
        return None
    return tuple(data.get(key) for key in IDENTITY)


def launch_identity(trusted: Path) -> tuple | None:
    """The identity of the launch record on file, or None when there is none; Damaged when it is not whole."""
    raw = _read(Path(trusted) / trusted_files.LAUNCH, LAUNCH_LIMIT)
    if raw is None:
        return None
    try:
        return identity_of(json.loads(raw))
    except ValueError:
        raise Damaged('launch.json is not whole') from None


def launch_digest(trusted: Path) -> str | None:
    """The digest of the launch record on file, or None when there is none."""
    raw = _read(Path(trusted) / trusted_files.LAUNCH, LAUNCH_LIMIT)
    return None if raw is None else digest(raw)


class Attempt:
    """One attempt's folder. Its id is its folder's name."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.id = self.path.name

    def attempt(self) -> dict | None:
        return _json(self.path / ATTEMPT, ('id', 'seat', 'boot', 'at'))

    def decision(self) -> dict | None:
        data = _json(self.path / DECISION, ('word', 'attempt'))
        if data is not None and (data['word'] not in (GO, CANCEL) or data['attempt'] != self.id):
            raise Damaged('decision is not this attempt\'s')
        if data is not None and data['word'] == GO and any(
                key not in data for key in ('launch', 'pane', 'pid', 'start', 'at', 'boot')):
            raise Damaged('decision is not its form')
        return data

    def retired(self) -> dict | None:
        return _json(self.path / RETIRED, ('attempt', 'launch', 'identity'))

    def decide(self, word: str, facts: dict | None = None) -> dict:
        """Make the one decision, or meet the one already made; the decision on file, read back.

        The word is written whole to a name of its own in this attempt's existing folder, then linked to
        ``decision``: link() fails if that name exists, so a decision is never replaced. An attempt whose folder is
        gone gets no decision at all (FileNotFoundError): a late wake-up cannot let an old program go."""
        if word not in (GO, CANCEL):
            raise ValueError(word)
        data = dict(version=VERSION, word=word, attempt=self.id, **(facts or {}))
        own = self.path / f'.{word}-{secrets.token_hex(8)}'
        _create(own, (json.dumps(data, sort_keys=True) + '\n').encode())
        try:
            os.link(own, self.path / DECISION, follow_symlinks=False)
        except FileExistsError:
            pass  # the other word won
        finally:
            own.unlink(missing_ok=True)
        _sync_folder(self.path)
        made = self.decision()
        if made is None:
            raise Damaged('decision vanished after it was made')
        return made

    def mark_opened(self, pane: str, pid: int, start: str | None) -> None:
        """Right after the window opens, before the launch record: which pane, pid and start are this gate's."""
        _create(self.path / OPENED, (json.dumps(dict(version=VERSION, attempt=self.id, pane=pane, pid=pid,
                                                     start=start), sort_keys=True) + '\n').encode())

    def opened(self) -> dict | None:
        return _json(self.path / OPENED, ('attempt', 'pane', 'pid', 'start'))

    def mark_retired(self, launch: str, identity: tuple) -> None:
        """Before a retirement removes the launch record: this attempt's launch was retired by proof."""
        _create(self.path / RETIRED, (json.dumps(dict(version=VERSION, attempt=self.id, launch=launch,
                                                      identity=list(identity)), sort_keys=True) + '\n').encode())

    def take_command(self) -> bytes | None:
        """The command, read and removed: once 'go' is used or 'cancel' has won it is not needed again."""
        raw = _read(self.path / COMMAND)
        (self.path / COMMAND).unlink(missing_ok=True)
        return raw

    def drop_command(self) -> None:
        (self.path / COMMAND).unlink(missing_ok=True)

    def write_command(self, command: bytes) -> None:
        """The words the gate execs on this attempt's 'go': created once, 0600, whole and synced, before the window
        opens; a gate that finds none starts nothing."""
        _create(self.path / COMMAND, command)

    def write_script(self, text: str) -> None:
        """The script this attempt's window runs, which starts its gate: created once in this attempt's own folder,
        before the window opens. A window whose shell reads it late, after the next start began, still runs this
        attempt's gate, never the next one's."""
        _create(self.path / trusted_files.LAUNCH_SCRIPT, text.encode())


def begin(trusted: Path, seat: str, *, server: dict | None, copy: str | None, command: bytes | None = None) -> Attempt:
    """A new attempt, whole and synced, then named in ``latest``. Nothing is opened yet. Its command is written here
    when given, and otherwise by the window's opener (Seat._open_window), from the words it opens, before it opens."""
    base = folder(trusted)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    attempt = Attempt(base / secrets.token_hex(16))
    attempt.path.mkdir(mode=0o700)  # never an existing one
    _sync_folder(base)
    _create(attempt.path / ATTEMPT, (json.dumps(dict(
        version=VERSION, id=attempt.id, seat=seat, boot=boot_id(), at=_now(), server=server, copy=copy),
        sort_keys=True) + '\n').encode())
    if command is not None:
        _create(attempt.path / COMMAND, command)
    own = base / f'.{LATEST}-{secrets.token_hex(8)}'
    _create(own, (attempt.id + '\n').encode())
    os.replace(own, base / LATEST)
    _sync_folder(base)
    return attempt


def latest(trusted: Path) -> Attempt | None:
    """The newest attempt, as ``latest`` names it; None when the seat has never had one (an old launch)."""
    raw = _read(folder(trusted) / LATEST)
    if raw is None:
        return None
    name = raw.decode(errors='replace').strip()
    if len(name) != 32 or any(c not in '0123456789abcdef' for c in name):
        raise Damaged('latest names no attempt')
    path = folder(trusted) / name
    if not path.is_dir() or path.is_symlink():
        raise Damaged('latest names no attempt')
    return Attempt(path)


def every(trusted: Path) -> list[Attempt]:
    """Every attempt's folder of the seat (a start's own settling only, never launched())."""
    base = folder(trusted)
    try:
        names = sorted(entry.name for entry in os.scandir(base) if not entry.name.startswith('.'))
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        if name == LATEST:
            continue
        path = base / name
        if path.is_symlink() or not path.is_dir():
            raise Damaged(f'{name} is not an attempt folder')
        found.append(Attempt(path))
    return found


def settle(trusted: Path) -> list[str]:
    """Settle every attempt of the seat before a new start: why the seat holds, or [] when none does.

    An undecided attempt gets 'cancel'; when 'cancel' wins, its program can never start. A 'go' is settled by its
    launch: retired by proof (its ``retired`` mark), or the very launch on file (its digest). An attempt of an earlier
    boot, both boot ids readable, is settled whatever it decided: no program outlives a restart. A 'go' settled as retired whose
    process is proved ended loses its command file, which no gate can take any more. Nothing else settles
    one: a closed pane, a missing pid, another server, a name, a newer launch or time. An attempt folder whose
    attempt.json is missing was never named in ``latest`` (which is written only after it is synced), so no window of
    it opened: it gets 'cancel' too."""
    holds = []
    boot = boot_id()
    try:
        on_file = launch_identity(trusted)
        attempts = every(trusted)
    except (Damaged, OSError) as error:
        return [f'{UNREADABLE} ({error})']
    for attempt in attempts:
        short = attempt.id[:8]
        try:
            meta = attempt.attempt()
            if meta is not None and boot and meta.get('boot') and meta['boot'] != boot:
                attempt.drop_command()
                continue  # an earlier boot: nothing of it runs
            made = attempt.decision()
            if made is None:
                try:
                    made = attempt.decide(CANCEL)
                except OSError as error:
                    holds.append(f'{NOT_CANCELLED} ({short}: {type(error).__name__})')
                    continue
            if made['word'] == CANCEL:
                attempt.drop_command()
                continue
            if attempt.retired() is not None:
                drop_ended_command(attempt, made)  # a retirement recorded before its command went
                continue
            if on_file == identity_of(made):
                continue  # its launch is the one on file: the recorded launch, read as ever
            if ended(made):
                # Its record is gone (or another stands in its place) and its program has ended: retired, by the same
                # proof a retirement rests on (after a rollback, older code retires without the mark).
                attempt.mark_retired(made['launch'], identity_of(made))
                attempt.drop_command()  # ended, as just proved: no gate is left to take it
                continue
            holds.append(f'{MISMATCHED} ({short}: its launch record is '
                         + ('missing without its retirement)' if on_file is None else 'no longer the one on file)'))
        except Damaged as error:
            holds.append(f'{UNREADABLE} ({short}: {error})')
        except OSError as error:
            holds.append(f'{UNREADABLE} ({short}: {type(error).__name__})')
    return holds


def prune(trusted: Path, newest: Attempt) -> list[str]:
    """Once ``newest`` has its own 'go': remove older attempts that are settled for good (cancel won, retired, or
    an earlier boot). Never an undecided or unreadable one, and never one whose launch is the one on file."""
    import shutil
    removed = []
    boot = boot_id()
    try:
        made = newest.decision()
        if made is None or made['word'] != GO:
            return removed
        on_file = launch_identity(trusted)
        attempts = every(trusted)
    except (Damaged, OSError):
        return removed
    for attempt in attempts:
        if attempt.id == newest.id:
            continue
        try:
            meta, decision = attempt.attempt(), attempt.decision()
            earlier_boot = bool(meta and boot and meta.get('boot') and meta['boot'] != boot)
            done = (decision is not None and (decision['word'] == CANCEL
                                              or (attempt.retired() is not None and identity_of(decision) != on_file)))
            if done or (earlier_boot and decision is not None):
                shutil.rmtree(attempt.path)
                removed.append(attempt.id)
        except (Damaged, OSError):
            continue  # never removed: it stays, and holds where it must
    return removed


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _clock():
    """Now, for undecided_wait: replaced by a test's own clock."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)


def undecided_wait(trusted: Path, seat: str, attempt: str) -> float | None:
    """Seconds left of the gate's own bound for a decision (start_gate.LIMIT_SECONDS) while ``attempt``, the seat's
    newest start, is undecided; None when that is not proved, or the bound has passed.

    Proved from the attempt's own trusted files alone, never from a refusal's words: ``latest`` still names it; its
    record is whole and names this seat, this attempt and this boot; it has no decision; its time is not in the future;
    and a launch record on file is the one its gate's window opened (pane, pid and start), since nothing else may stand
    on file while it is undecided. The bound runs from the attempt's own time, which comes before its gate starts."""
    from datetime import datetime
    from .start_gate import LIMIT_SECONDS
    try:
        newest = latest(trusted)
        if newest is None or newest.id != attempt or newest.decision() is not None:
            return None
        record = newest.attempt()
        if record is None or record['id'] != attempt or record['seat'] != seat:
            return None
        if record['boot'] is None or record['boot'] != boot_id():
            return None
        at = datetime.fromisoformat(record['at'])
        raw = _read(Path(trusted) / trusted_files.LAUNCH, LAUNCH_LIMIT)  # None only when no launch is on file
        if raw is not None:
            launch = json.loads(raw)
            opened = newest.opened()
            if not isinstance(launch, dict) or opened is None or (
                    tuple(launch.get(key) for key in ('pane', 'pid', 'start'))
                    != (opened['pane'], opened['pid'], opened['start'])):
                return None
        age = (_clock() - at).total_seconds()
    except (Damaged, OSError, TypeError, ValueError):
        return None
    if not 0 <= age < LIMIT_SECONDS:
        return None
    return LIMIT_SECONDS - age


def decided_since(trusted: Path, attempt: str) -> bool:
    """Whether ``attempt``, which a reading refused as undecided (G1), has its one decision now, read from its own
    folder: that G1 is stale, and the seat is read again rather than held on it. A folder or a decision that cannot be
    read is no proof."""
    if len(attempt) != 32 or any(c not in '0123456789abcdef' for c in attempt):
        return False
    path = folder(trusted) / attempt
    try:
        if path.is_symlink() or not path.is_dir():
            return False
        return Attempt(path).decision() is not None
    except (Damaged, OSError):
        return False
