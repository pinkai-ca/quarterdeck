"""An uncounted rehearsal of a verified program release beside the release in use, from start to finish.

It counts for nothing. It spends no one-use entry, makes no daily claim, writes no qualification state, moves no seat
and changes no declaration: the fixed qualification (release_qualification) and the moves stay where they are, and
nothing here calls their driver or their state writers. A program plugs in through an adapter
(harness.release_sources.rehearsal), which shares the fixed cases' own predicates, so every case gets a verdict of
its own: passed, failed with its reason, or not reached, with the prerequisite that was missing.

Each run binds, by identity, the two bundles it compares (version, the verified tree's manifest digest, and the
archive digest where a signature receipt holds one) and the clean code it runs from (commit and tree). Each bundle is
verified whole again just before every launch, and a changed byte holds the run. It runs only in private disposable
ships: an account-free start at the fleet's measured geometry, and, live and only on request, one plain turn and one
tool turn per version on the ship's own leased subscription path (daily_live.invoke), unchanged. It never fetches.

What it keeps is structure only (classes, labels, booleans, bounded counts and lengths), in a private folder of the
ship's runtime, bounded. Cleanup runs on every path, and the run proves after it that no process it started is left,
that none of its listeners is left and that its disposable folders are gone; a sweep at the next start removes any
disposable a cut left. The ship file, the release claims and the fleet's declarations are digested before and after,
and a difference fails the run. The report is written on every path, and posted where the caller names a recipient.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext, suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import time

from .ship import ProgramPin, ProgramPinError, ShipError

EVIDENCE = 'release-rehearsals'  # under the origin's runtime: never tracked by git, never a worktree
ROOT_PREFIX = 'qd-rehearsal-'  # the disposable root, under the system's temporary folder: never ~/dev or ~/data
STARTUP_PREFIX = 'startup-'  # an account-free disposable the rehearsal made itself
LIVE_PREFIX = 'qd-daily-live-'  # a disposable ship daily_live.invoke made inside the rehearsal's root
FILE_BYTES = 256 * 1024
RUN_BYTES = 4 * 1024 * 1024
HELD_RESERVE = 64 * 1024  # kept back inside RUN_BYTES for the held record, its report and the delivery note
OVERSIZED = 'the result exceeded its evidence bound; only its held record was kept'
VERDICTS = ('passed', 'failed', 'not-reached')
LABELS = ('shared', 'differs', 'unknown')
PAID_TURNS = 4  # a hard cap across both versions, failures included: at most one plain and one tool turn each
TURN_KINDS = ('plain', 'tool')
SERVERS = '.servers'  # in the root: one record per disposable of each private tmux server it started
SWEEP_UNIT = 'harness-sweep'  # the old system's release sweep: a real sign-in holds while it runs or is near
SWEEP_MARGIN = timedelta(minutes=5)
LABEL = re.compile(r'[a-z0-9][a-z0-9.+-]{0,63}')
SHA256 = re.compile(r'[0-9a-f]{64}')


class Refused(ShipError):
    """The rehearsal cannot establish what it needs, and nothing of it starts or continues."""


class ServerUnproved(Refused):
    """A private server whose identity cannot be recorded (no process, or one whose start cannot be read), or a recorded
    socket that now answers as another process: nothing goes on, and the run holds."""


class HeldBeforeLaunch(Refused):
    """An adapter's start refused before anything was launched, for a reason that holds the whole run (its offline
    prerequisite is missing, or its program no longer verifies): the start is never counted as launched or read, and
    no comparison is made."""


def adapter(program: str):
    """The program's rehearsal adapter (harness.release_sources.rehearsal), or a refusal."""
    from .harness.release_sources import rehearsal
    found = rehearsal(program)
    if found is None:
        raise Refused(f'no rehearsal adapter for {program!r}')
    return found


# -- identity: the bundles and the code ------------------------------------------------------------------------------

@dataclass(frozen=True)
class Bundle:
    program: str
    version: str
    target: str
    digest: str  # the verified tree's manifest digest (program_bundle.bundle_digest)
    archive_sha256: str | None  # from the signature receipt that staged it, where one holds it
    source: str  # 'signature-verified' or 'retained-pin'
    pin: ProgramPin

    def identity(self) -> dict:
        return dict(program=self.program, version=self.version, target=self.target, manifest_digest=self.digest,
                    archive_sha256=self.archive_sha256, source=self.source,
                    path=str(self.pin.path.relative_to(self.pin.bundle.parent.parent.parent)))


def bind_bundle(ship, program: str, digest: str, rehearsal=None) -> Bundle:
    """The one staged bundle of PROGRAM whose tree has DIGEST, verified whole now. Nothing is fetched or staged."""
    rehearsal = rehearsal or adapter(program)
    if (bind := getattr(rehearsal, 'bind', None)) is not None:
        return bind(ship, digest)  # the adapter's own sources and checks (a one-file executable, by its SHA-256)
    if not SHA256.fullmatch(digest or ''):
        raise Refused('a bundle is named by its full manifest digest')
    programs = ship.runtime / 'programs'
    found = [name for name in sorted(os.listdir(programs))
             if (match := rehearsal.RELEASE_DIRECTORY.fullmatch(name)) and match[3] == digest]
    if len(found) != 1:
        raise Refused(f'{program}: no single staged bundle has the digest {digest[:12]}')
    match = rehearsal.RELEASE_DIRECTORY.fullmatch(found[0])
    folder = programs / found[0]
    pin = ProgramPin(program, folder / rehearsal.ENTRY, digest, folder)
    try:
        pin.check_entry()
        pin.verified()
    except (ProgramPinError, OSError) as error:
        raise Refused(f'{program} {match[1]}: the bundle does not verify ({type(error).__name__})') from None
    archive = rehearsal.receipts(ship).get(digest)
    return Bundle(program, match[1], match[2], digest, archive, 'signature-verified' if archive else 'retained-pin', pin)


def recheck(bundle: Bundle) -> None:
    """Just before a launch: the tree is the bound one, byte for byte, or the run holds."""
    try:
        bundle.pin.verified()
    except (ProgramPinError, OSError):
        raise Refused(f'{bundle.program} {bundle.version}: the bundle changed before its launch; the run holds') from None


@dataclass(frozen=True)
class Code:
    kind: str  # 'worktree' or 'installed'
    commit: str
    tree: str | None
    where: str


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(folder), *args], capture_output=True, text=True, check=True,
                          timeout=60).stdout


def bind_code(package: Path | None = None, *, git=_git) -> Code:
    """The code this process runs, by identity: a clean git worktree at its exact commit, or an installed copy by
    the commit its copy record proves. Anything else, or a worktree with any change, refuses."""
    package = (package or Path(__file__).parent).resolve()
    try:
        top = Path(git(package, 'rev-parse', '--show-toplevel').strip())
    except (OSError, subprocess.SubprocessError):
        top = None
    if top is not None:
        if git(top, 'status', '--porcelain', '--untracked-files=all', '--ignored=no').strip():
            raise Refused('the chosen code has changes: commit them or choose a clean tip')
        commit = git(top, 'rev-parse', 'HEAD').strip()
        tree = git(top, 'rev-parse', 'HEAD^{tree}').strip()
        return Code('worktree', commit, tree, str(top))
    from . import copy_state
    for parent in package.parents:
        if (parent / 'pyvenv.cfg').is_file() and parent.name == 'venv':
            fact = copy_state.current(copy_state.read(parent.parent))
            if fact and isinstance(fact.get('commit'), str):
                return Code('installed', fact['commit'], None, str(parent))
    raise Refused('the code this rehearsal runs from has no identity: run it from a clean worktree')


# -- the ship's own state, unchanged -------------------------------------------------------------------------------

def _digest_files(paths) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths, key=str):
        digest.update(os.fsencode(str(path)) + b'\0')
        try:
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        except FileNotFoundError:
            digest.update(b'absent')
    return digest.hexdigest()


def fence(origin) -> dict:
    """Digests of the ship file, the release claims and the fleet's declarations: equal after a run, or it failed."""
    claims = origin.runtime / 'program-releases'
    claimed = [path for path in claims.rglob('*') if path.is_file() and not path.is_symlink()] if claims.is_dir() else []
    ships = origin.folder.parent
    fleet = sorted(ships.glob('*/ship.toml')) if ships.name == 'ships' else [origin.file]
    return dict(ship=_digest_files([origin.file]), claims=_digest_files(claimed), fleet=_digest_files(fleet))


def refuse_origin(origin, copied) -> None:
    """The disposable is never the real ship, its folder or its declaration."""
    real, made = origin.folder.resolve(), copied.folder.resolve()
    if made == real or made.is_relative_to(real) or real.is_relative_to(made) or copied.file.resolve() == origin.file.resolve():
        raise Refused('the rehearsal refuses the real ship as its target')


def _systemctl(unit: str, prop: str) -> str:
    return subprocess.run(['systemctl', '--user', 'show', '--timestamp=unix', unit, '-p', prop, '--value'],
                          capture_output=True, text=True, check=True, timeout=30).stdout.strip()


def sweep_hold(now: datetime | None = None, *, show=_systemctl) -> str | None:
    """Why a real sign-in holds for the old system's release sweep, or None: it runs, or it is due within five
    minutes. A reading that fails, or that this cannot read, holds too."""
    now = now or datetime.now(UTC)
    try:
        active = show(f'{SWEEP_UNIT}.service', 'ActiveState')
        due = show(f'{SWEEP_UNIT}.timer', 'NextElapseUSecRealtime')
    except (OSError, subprocess.SubprocessError):
        return 'old-sweep-unreadable'
    if active not in ('inactive', 'failed'):
        return 'old-sweep-running' if active in ('active', 'activating', 'reloading', 'deactivating') \
            else 'old-sweep-unreadable'
    if due in ('', 'n/a'):
        return None  # the timer is stopped: nothing is due
    if not re.fullmatch(r'@[0-9]{1,12}', due):
        return 'old-sweep-unreadable'
    return 'old-sweep-due' if datetime.fromtimestamp(int(due[1:]), UTC) - now <= SWEEP_MARGIN else None


# -- evidence: structure only, private, bounded ----------------------------------------------------------------------

class Evidence:
    """One run's private folder under the origin's runtime: directories 0700, files 0600, each file and the whole
    run bounded. Only structure is written here; a caller passes classes, labels, booleans, counts and lengths."""

    def __init__(self, runtime: Path, program: str, run: str):
        if not LABEL.fullmatch(program) or not LABEL.fullmatch(run):
            raise Refused('invalid rehearsal label')
        self.folder = runtime / EVIDENCE / program / run
        for part in (runtime / EVIDENCE, runtime / EVIDENCE / program):
            part.mkdir(mode=0o700, parents=True, exist_ok=True)
            _private_directory(part)
        self.folder.mkdir(mode=0o700)
        self.written = 0

    @staticmethod
    def encoded(value) -> bytes:
        return (value if isinstance(value, str) else json.dumps(value, sort_keys=True, indent=1, default=str)).encode()

    def fits(self, *values) -> bool:
        """Whether every value fits its file's bound, and all of them the run's ordinary bound together."""
        sizes = [len(self.encoded(value)) for value in values]
        return all(size <= FILE_BYTES for size in sizes) and self.written + sum(sizes) <= RUN_BYTES - HELD_RESERVE

    def write(self, name: str, value, *, reserved: bool = False) -> Path:
        """Write one bounded file. Every write but the held record's own stays out of HELD_RESERVE, so that record,
        its report and the delivery note always have room within RUN_BYTES."""
        if not LABEL.fullmatch(name.removesuffix('.json').removesuffix('.txt')):
            raise Refused('invalid evidence name')
        raw = self.encoded(value)
        if len(raw) > FILE_BYTES or self.written + len(raw) > RUN_BYTES - (0 if reserved else HELD_RESERVE):
            raise Refused('rehearsal evidence exceeded its bound')
        path = self.folder / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
        self.written += len(raw)
        return path


def _private_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise Refused(f'{path} is not a private folder of this user')
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(path, 0o700)


# -- the disposable root, its sweep and the proof that nothing is left -----------------------------------------------

def _log_home(origin, program, run) -> None:
    """The live part's private-home verdicts, by stage, in fixed words, into the service's log. A 'not private' stage
    has already made the live part fail (daily_live.invoke), which its teardown reading shows."""
    from .servicectl import append_log
    runtime = getattr(origin, 'runtime', None)
    if runtime is None:
        return  # no runtime to log in: nothing of the rehearsal's own reading depends on this line
    try:
        append_log(runtime, 'rehearsal-home', program=program, home=getattr(run, 'home', None),
                   operator_home=bool(getattr(run, 'operator_home', False)))
    except OSError:
        pass


def disposable_root(base: Path | None = None) -> Path:
    """The rehearsal's own folder under the system's temporary folder, private: never ~/dev, ~/data or a scratch
    disk. Everything in it is the rehearsal's."""
    root = (base or Path('/tmp')) / f'{ROOT_PREFIX}{os.getuid()}'
    home = Path.home().resolve()
    for forbidden in (home / 'dev', home / 'data', Path('/mnt/scratch')):
        if root.resolve().is_relative_to(forbidden.resolve()) if root.exists() else root.is_relative_to(forbidden):
            raise Refused('the disposable root may not lie under ~/dev, ~/data or the scratch disk')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private_directory(root)
    return root


@contextmanager
def owned_root(root: Path):
    """One rehearsal at a time owns the root; a second is refused, never queued."""
    fd = os.open(root / '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused('another rehearsal owns its disposable root') from None
        yield root
    finally:
        os.close(fd)


def _tree_bytes(path: Path) -> tuple[int, int]:
    files = size = 0
    for folder, _, names in os.walk(path):
        for name in names:
            try:
                size += os.lstat(os.path.join(folder, name)).st_size
                files += 1
            except OSError:
                pass
    return files, size


def remove_disposable(path: Path) -> dict:
    """Remove one disposable of the root whole: a live ship through scratch_teardown, which carries every renewal of
    its pool copy home first; an account-free one as it is. Records what went, in counts."""
    files, size = _tree_bytes(path)
    if path.name.startswith(LIVE_PREFIX):
        from . import scratch_teardown
        _, retained = scratch_teardown.remove(path)
    else:
        try:
            shutil.rmtree(path)
            retained = None
        except OSError as error:
            retained = f'not removed whole ({type(error).__name__})'
    return dict(name=path.name, files=files, bytes=size, removed=not os.path.lexists(path), retained=retained)


class Servers:
    """The record of each private tmux server one disposable started: its socket, its process and that process's
    start time, written the moment the server exists, so a later sweep can prove a server is the rehearsal's own
    before it ends it."""

    def __init__(self, root: Path, disposable: Path):
        self.folder, self.path = root / SERVERS, root / SERVERS / f'{disposable.name}.json'
        self.written: set[tuple] = set()

    def started(self, socket: str | None, pid: int | None) -> None:
        """Record SOCKET's server, once and for good: a missing identity, or a recorded socket answering as another
        process, raises ServerUnproved and is never written over."""
        if not socket or type(pid) is not int or pid <= 0:
            raise ServerUnproved('a private server has no process to record')
        if (start := _start_time(pid)) is None:
            raise ServerUnproved("a private server's process identity could not be read")
        if (str(socket), pid, start) in self.written:
            return  # recorded already: an unchanged server is never written again
        entries = _server_records(self.path)
        for entry in entries:
            if entry['socket'] == str(socket):
                if (entry['pid'], entry['start']) != (pid, start):
                    raise ServerUnproved('a recorded server socket now answers as another process')
                self.written.add((str(socket), pid, start))
                return
        self.folder.mkdir(mode=0o700, exist_ok=True)
        _private_directory(self.folder)
        entries.append(dict(socket=str(socket), pid=pid, start=start))
        temporary = self.path.with_suffix('.new')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        # Written whole and renamed, with no sync (DECISIONS.md, ordinary writes): the record proves a private server
        # ended to cleanup after a process stops, when the system still holds the write; a power cut ends the server
        # with every other process, so there is then nothing left for the record to find.
        with os.fdopen(fd, 'w') as stream:
            json.dump(entries, stream)
        os.replace(temporary, self.path)
        self.written.add((str(socket), pid, start))


def _server_records(path: Path) -> list[dict]:
    """A disposable's server records; none where it started none. An unreadable record raises."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return []
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise Refused('a server record is not a private file of this user')
    entries = json.loads(path.read_text())
    if not isinstance(entries, list) or not all(
            isinstance(entry, dict) and isinstance(entry.get('socket'), str) and type(entry.get('pid')) is int
            and isinstance(entry.get('start'), str) for entry in entries):
        raise Refused('a server record is malformed')
    return entries


def _sockets_in(path: Path) -> set[str]:
    """Every socket file inside a disposable, found without following links."""
    found = set()
    for folder, dirs, names in os.walk(path, followlinks=False):
        for name in names + dirs:
            try:
                if stat.S_ISSOCK(os.lstat(os.path.join(folder, name)).st_mode):
                    found.add(os.path.join(folder, name))
            except OSError:
                pass
    return found


def _tmux(socket: str, *words: str) -> subprocess.CompletedProcess:
    """One tmux command on the named private server alone (law-abiding: -S, never the ship's own or a default)."""
    env = {key: value for key, value in os.environ.items() if key not in ('TMUX', 'TMUX_PANE')}
    return subprocess.run(['tmux', '-S', socket, *words], capture_output=True, text=True, timeout=10, env=env)


def close_servers(root: Path, path: Path, *, wait: float = 5.0) -> str | None:
    """End every private server a cut left in one disposable, through its own socket, once it is proved to be the one
    the rehearsal recorded (the same process and start time); None when the disposable may go. Any doubt (a socket it
    never recorded, a record it cannot read, a server that answers as another process, or one that will not end)
    returns why, and the disposable is kept whole."""
    try:
        entries = _server_records(root / SERVERS / f'{path.name}.json')
    except (Refused, OSError, ValueError):
        return 'its server record cannot be read'
    recorded = {entry['socket']: entry for entry in entries}
    if _sockets_in(path) - set(recorded):
        return 'it holds a server socket the rehearsal never recorded'
    for socket, entry in recorded.items():
        state = process_state(entry['pid'], entry['start'])  # the recorded process itself, by pid and start time
        if state == 'unreadable':
            return "a recorded server's process could not be read, so its end is not proved"
        alive = state == 'alive'
        if not os.path.lexists(socket):
            if alive:
                return 'a recorded server is still running though its socket is gone'
            continue  # ended: proved by its process, never by a missing socket alone
        try:
            asked = _tmux(socket, 'display-message', '-p', '#{pid}')
        except (OSError, subprocess.TimeoutExpired):
            return 'its server could not be asked who it is'
        if asked.returncode != 0:
            if ('no server running' in asked.stderr or 'error connecting' in asked.stderr) and not alive:
                continue  # its process has ended and left its socket behind
            return 'its server could not be asked who it is'
        if asked.stdout.strip() != str(entry['pid']) or _start_time(entry['pid']) != entry['start']:
            return 'a server at its socket is not the one the rehearsal recorded'
        try:
            _tmux(socket, 'kill-server')
        except (OSError, subprocess.TimeoutExpired):
            return 'its server would not end'
        deadline = time.monotonic() + wait
        while process_state(entry['pid'], entry['start']) == 'alive' and time.monotonic() < deadline:
            time.sleep(0.1)
        if (ended := process_state(entry['pid'], entry['start'])) != 'gone':
            return 'its server would not end' if ended == 'alive' else "its server's end could not be read"
    return None


def sweep(root: Path) -> list[dict]:
    """Every disposable a cut left in the root: its private servers ended through their own sockets once proved the
    rehearsal's, then removed. A disposable in doubt is kept whole and named. Only the root's owner sweeps it."""
    found = []
    for name in sorted(os.listdir(root)):
        if name.startswith((STARTUP_PREFIX, LIVE_PREFIX)):
            if (doubt := close_servers(root, root / name)) is not None:
                found.append(dict(name=name, removed=False, retained=f'kept whole: {doubt}'))
                continue
            found.append(remove_disposable(root / name))
            if found[-1]['removed']:
                with suppress(FileNotFoundError):
                    (root / SERVERS / f'{name}.json').unlink()
    # A record whose disposable is already gone (its own cleanup removed it): its servers are proved and ended the
    # same way, and the record goes only once they are settled.
    with suppress(FileNotFoundError):
        for record in sorted((root / SERVERS).iterdir()):
            name = record.name.removesuffix('.json')
            if record.suffix != '.json' or os.path.lexists(root / name):
                continue
            if (doubt := close_servers(root, root / name)) is not None:
                found.append(dict(name=name, removed=False, retained=f'its record kept: {doubt}'))
                continue
            record.unlink()
    with suppress(FileNotFoundError, OSError):
        (root / SERVERS).rmdir()  # only when empty: a kept disposable's record stays with it
    return found


def process_state(pid: int, start: str) -> str:
    """A recorded process, by pid and start time: 'alive', 'gone' (no such process, or its pid now names another),
    or 'unreadable' (it may still run, and nothing proves it ended)."""
    try:
        text = Path(f'/proc/{pid}/stat').read_text()
    except (FileNotFoundError, ProcessLookupError):
        return 'gone'
    except OSError:
        return 'unreadable'
    try:
        now = text.rsplit(')', 1)[1].split()[19]
    except IndexError:
        return 'unreadable'
    return 'alive' if now == start else 'gone'


def _start_time(pid: int) -> str | None:
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def descendants(root_pid: int) -> dict[int, str]:
    """Every live process under ROOT_PID, with its start time, so a reused pid is never taken for one of them."""
    children: dict[int, list[int]] = {}
    for entry in os.listdir('/proc'):
        if entry.isdigit():
            try:
                parent = int(Path(f'/proc/{entry}/stat').read_text().rsplit(')', 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
            children.setdefault(parent, []).append(int(entry))
    found, queue = {}, [root_pid]
    while queue:
        pid = queue.pop()
        if (started := _start_time(pid)) is not None:
            found[pid] = started
            queue += children.get(pid, [])
    return found


def _listening_inodes() -> set[str]:
    inodes = set()
    for table, state in (('tcp', '0A'), ('tcp6', '0A'), ('udp', '07'), ('udp6', '07')):
        try:
            rows = Path(f'/proc/net/{table}').read_text().splitlines()[1:]
        except OSError:
            continue
        inodes |= {row.split()[9] for row in rows if len(row.split()) > 9 and row.split()[3] == state}
    try:
        for row in Path('/proc/net/unix').read_text().splitlines()[1:]:
            parts = row.split()
            if len(parts) > 6 and parts[5] == '01' and parts[3] == '00010000':  # listening
                inodes.add(parts[6])
    except OSError:
        pass
    return inodes


def listeners(pids: dict[int, str]) -> int:
    """How many listening sockets the processes PIDS still hold."""
    listening, held = _listening_inodes(), 0
    for pid, started in pids.items():
        if _start_time(pid) != started:
            continue
        try:
            links = [os.readlink(f'/proc/{pid}/fd/{fd}') for fd in os.listdir(f'/proc/{pid}/fd')]
        except OSError:
            continue
        held += sum(1 for link in links if link.startswith('socket:[') and link[8:-1] in listening)
    return held


def ran(pids: dict[int, str], pattern) -> list[str]:
    """The manifest digests the live processes PIDS actually run, read from each one's executable path: the bundle
    folder it lies in, named by PATTERN (whose third group is the digest). Never assumed from what was asked."""
    found = set()
    for pid, started in pids.items():
        if _start_time(pid) != started:
            continue
        try:
            executable = Path(os.readlink(f'/proc/{pid}/exe'))
        except OSError:
            continue
        for part in executable.parts:
            if (match := pattern.fullmatch(part)) is not None:
                found.add(match[3])
    return sorted(found)


def left(pids: dict[int, str], folders, sockets=()) -> dict:
    """What a run left: its processes still alive (same pid and start), their listeners, its folders and its tmux
    sockets. All zero is the proof."""
    alive = {pid: started for pid, started in pids.items() if _start_time(pid) == started}
    return dict(processes=len(alive), listeners=listeners(alive),
                folders=sum(1 for folder in folders if os.path.lexists(folder)),
                sockets=sum(1 for socket in sockets if socket and os.path.lexists(socket)))


# -- the run ---------------------------------------------------------------------------------------------------------

@dataclass
class Result:
    run: str
    program: str
    live: bool
    code: dict | None = None
    versions: dict = field(default_factory=dict)  # 'candidate' / 'baseline' -> identity, startup, cases, captures
    observations: dict = field(default_factory=dict)
    paid_turns: int = 0
    cleanup: dict = field(default_factory=dict)
    swept: list = field(default_factory=list)
    fence: dict = field(default_factory=dict)
    pool: dict = field(default_factory=dict)
    held: str | None = None
    evidence: str | None = None
    delivered: bool | None = None  # the report reached its recipients: True, False, or None where none was named
    bound: str | None = None  # OVERSIZED where the whole result did not fit its evidence bound: a held record instead
    input_limit: int | None = None  # an adapter may forbid even the first paid input


def compare(observed: dict, names) -> dict:
    """Each observation labelled 'shared' or 'differs' by its evidence on both versions; 'unknown' where either
    version gave no reading. Nothing is expected of any observation."""
    found = {}
    for name in names:
        a, b = (observed.get(side, {}).get(name) for side in ('candidate', 'baseline'))
        label = 'unknown' if a is None or b is None else 'shared' if a == b else 'differs'
        found[name] = dict(label=label, candidate=a, baseline=b)
    return found


def rehearse(origin, program: str, candidate: str, baseline: str, *, live: bool = False, root: Path | None = None,
             invoke=None, now=None, code: Code | None = None, rehearsal=None, deliver=None,
             manual: bool = False) -> Result:
    """Rehearse CANDIDATE beside BASELINE (both manifest digests). Account-free startup always; live turns only
    with LIVE, and only after both account-free grids passed whole, once per ship, candidate digest and installed
    code (_claim), never retried by itself: MANUAL is the crew's GO, the one entry that may use a changed key. Returns
    the result; the report is written and delivered on every path."""
    rehearsal = rehearsal or adapter(program)
    run = datetime.now(UTC).strftime('%Y%m%d-%H%M%S-') + secrets.token_hex(2)
    result = Result(run, program, live, input_limit=getattr(rehearsal, 'INPUT_LIMIT', None))
    evidence = Evidence(origin.runtime, program, run)
    result.evidence = str(evidence.folder)
    before = fence(origin)
    gates: list[LiveGate] = []  # the run's one live gate, once live turns are admitted to begin
    try:
        root = disposable_root(root)
        with owned_root(root):  # refused: nothing of the root is swept, removed or read further
            try:
                result.swept = sweep(root)
                work = getattr(rehearsal, 'work', None)
                with work(result) if work else nullcontext():
                    _run(origin, program, candidate, baseline, live, root, invoke, now, code, rehearsal, result,
                         evidence, gates, manual)
            finally:  # still under the lock: the root is swept only by its owner
                try:
                    result.cleanup['after'] = sweep(root)
                except Exception as error:
                    result.cleanup['after'] = [dict(error=type(error).__name__)]
    except Refused as error:
        result.held = result.held or str(error)
    except Exception as error:  # the report names it; the report still runs
        result.held = result.held or f'rehearsal did not finish ({type(error).__name__})'
    except BaseException:
        result.held = result.held or 'rehearsal interrupted'
        raise
    finally:
        result.cleanup['left'] = _left_total(result)
        after = fence(origin)
        result.fence = dict(unchanged=after == before, **{key: before[key] == after[key] for key in before})
        if not result.fence['unchanged'] and result.held is None:
            result.held = 'the ship file, the claims or the fleet changed during the rehearsal'
        if gates and gates[0].started:  # the pool is read, and alarmed, only after a real live start
            result.pool['after'] = _pool_reading(origin, rehearsal)
            if result.pool['after'] not in ('valid', 'renewable'):
                rehearsal.alarm_signed_out(origin, result.pool['after'])
        # A stricter adapter may require both full verdicts, including the last side's completed teardown.
        validate = getattr(rehearsal, 'validate', None)
        if validate and result.held is None:
            try:
                validate(result)
            except Refused as error:
                result.held = str(error)
            except Exception:
                result.held = 'the final rehearsal evidence could not be verified'
        _report(evidence, result, deliver, turn_evidence=getattr(rehearsal, 'turn_evidence', None))
    return result


def _run(origin, program, candidate, baseline, live, root, invoke, now, code, rehearsal, result, evidence, gates,
         manual=False):
    """The rehearsal itself, inside the owned root: bind, the account-free grids, then the live parts."""
    result.code = asdict(code or bind_code())
    bundles = {'candidate': bind_bundle(origin, program, candidate, rehearsal),
               'baseline': bind_bundle(origin, program, baseline, rehearsal)}
    if bundles['candidate'].digest == bundles['baseline'].digest:
        raise Refused('a rehearsal compares two different bundles')
    for side, bundle in bundles.items():
        result.versions[side] = dict(identity=bundle.identity())
    samples = rehearsal.geometry(origin)
    evidence.write('geometry.json', [dict(vars(sample)) for sample in samples])
    settings = getattr(rehearsal, 'SETTINGS', (None,))
    for side, bundle in bundles.items():
        starts = result.versions[side]['startup'] = []
        for setting in settings:
            for sample in samples:
                starts.append(_startup(rehearsal, bundle, sample, root, result, setting))
                if starts[-1].get('launched') is False:
                    raise Refused(f"{bundle.program} {bundle.version}: held before its launch "
                                  f"({starts[-1]['reason']})")
                if 'left' in starts[-1] and (why := cleanup_unresolved(starts[-1])) is not None:
                    raise Refused(f"{bundle.program} {bundle.version}: a start's cleanup is unresolved ({why}); "
                                  'held, no further start and no live turn')
    if live:
        if (why := grids_incomplete(result)) is not None:
            raise Refused(f'live turns hold: {why}')
        gate = LiveGate(origin, rehearsal, result, bundles['candidate'], now, manual=manual)
        gates.append(gate)
        for side, bundle in bundles.items():
            if side == 'baseline' and not gate.claimed:
                result.versions[side]['live'] = dict(held='the candidate\'s live part never started; nothing typed')
                continue
            gate.bind(side, bundle)
            result.versions[side]['live'] = live = _live(origin, rehearsal, bundle, root, result, invoke, gate)
            if side == 'candidate' and (why := live_cleanup_unresolved(live)) is not None:
                raise Refused(f"live turns hold: the candidate's live teardown is unresolved ({why}); no baseline")
    observed = {side: rehearsal.observations(version) for side, version in result.versions.items()}
    result.observations = compare(observed, (*rehearsal.OBSERVATIONS,
                                             *getattr(rehearsal, 'SETTING_OBSERVATIONS', ())))
    for name, note in getattr(rehearsal, 'SETTING_NOTES', {}).items():
        if f'setting:{name}' in result.observations:
            result.observations[f'setting:{name}']['prerequisite'] = note
    for setting in settings:
        if setting is not None and setting.prerequisite and f'setting:{setting.name}' in result.observations:
            result.observations[f'setting:{setting.name}']['prerequisite'] = setting.prerequisite
    for name, needs in getattr(rehearsal, 'PREREQUISITES', {}).items():  # what an unread one lacked
        if result.observations.get(name, {}).get('label') == 'unknown':
            result.observations[name]['prerequisite'] = needs
    for name, why in getattr(rehearsal, 'incomplete', lambda versions: {})(result.versions).items():
        if name in result.observations:  # read, but not on every sample or not from the bound program
            result.observations[name].update(label='unknown', incomplete=why)


def live_cleanup_unresolved(live: dict) -> str | None:
    """Why a live part's teardown is not proved, or None: its disposable gone, nothing of it left."""
    if (live.get('teardown') or {}).get('retained'):
        return 'its disposable was kept'
    if live.get('server_unproved'):
        return live['server_unproved']
    if any((live.get('left') or {}).values()):
        return 'something of it was left: ' + ', '.join(f'{key} {value}' for key, value in live['left'].items() if value)
    return None


def grids_incomplete(result: Result) -> str | None:
    """Why the account-free grids do not admit live turns, or None: every start that was launched, on both versions,
    passed and ran the bound bundle. A setting never launched by design (its prerequisite named) is no gap."""
    for side, version in result.versions.items():
        launched = [reading for reading in version.get('startup', []) if 'left' in reading]
        if not launched:
            return f'the {side} account-free grid launched nothing'
        if any(cleanup_unresolved(reading) for reading in launched):
            return f'the {side} account-free grid left a cleanup unresolved'
        if any(reading.get('verdict') != 'passed' for reading in launched):
            return f'the {side} account-free grid did not pass whole'
        if any(reading.get('ran_matches') is not True for reading in launched):
            return f'the {side} account-free grid did not show the bound bundle running'
    return None


class LiveGate:
    """What every paid input of a live part passes through. admit(ran): once the adapter has the actual launch, it
    holds unless what runs is exactly the bound bundle, then takes the current preflight (the old sweep quiet, the
    pool signed in, read at that moment) and, the first time in a run, the candidate's one attempt under the installed
    code's key, claimed (O_EXCL, _claim) before any paid input. take(kind): immediately before each paid input,
    one plain and one tool turn per version at most, four in all, failures included."""

    def __init__(self, origin, rehearsal, result: Result, candidate: Bundle, now, *, manual: bool = False):
        self.origin, self.rehearsal, self.result, self.candidate, self.now = origin, rehearsal, result, candidate, now
        self.manual = manual  # the crew's GO, given outside the code: the one entry that may use a changed key
        self.side = self.bundle = None
        self.started = self.claimed = False
        self.taken: dict[str, set] = {}
        self.spent = 0

    def bind(self, side: str, bundle: Bundle) -> None:
        self.side, self.bundle, self.admitted = side, bundle, False

    def admit(self, ran) -> None:
        if self.bundle is None:
            raise Refused('a live part admits only its bound version')
        self.started = True  # a program started on the leased path: the pool is read after the run
        if list(ran or ()) != [self.bundle.digest]:
            raise Refused('live turns hold: the launched program is not shown to be the bound bundle')
        if (hold := sweep_hold(self.now)) is not None:
            raise Refused(f'live turns hold: {hold}')
        reading = _pool_reading(self.origin, self.rehearsal)
        self.result.pool.setdefault('before', reading)
        self.result.pool.setdefault('at_use', {})[self.side] = reading
        if reading not in ('valid', 'renewable'):
            raise Refused(f'live turns hold: the pool reads {reading}')
        if not self.claimed:
            _claim(self.origin, self.result, self.candidate, manual=self.manual)
            self.claimed = True
        self.admitted = True

    def take(self, kind: str) -> None:
        if self.result.input_limit == 0:
            raise Refused('this rehearsal permits no inputs')
        if kind not in TURN_KINDS:
            raise Refused(f'no paid turn of kind {kind!r}')
        if not (self.claimed and getattr(self, 'admitted', False)):
            raise Refused('no paid input before the live part is admitted and its attempt claimed')
        taken = self.taken.setdefault(self.side, set())
        if kind in taken:
            raise Refused(f'one {kind} turn per version')
        if self.spent >= PAID_TURNS:
            raise Refused(f'the {PAID_TURNS} paid turns are spent')
        taken.add(kind)
        self.spent += 1
        self.result.paid_turns = self.spent  # reserved before the input, so a failed turn still counts


# -- the live attempt: one per candidate digest and the installed code its verdict rests on --------------------------

ATTEMPTS = 'attempts'  # under EVIDENCE/<program>: <digest>.json (before the key, kept as it is) and <digest>.<key>.json
SPENT = 'this candidate digest has had its one live attempt on this ship; it is never retried by itself'
SAME_READER = 'This candidate already had its live attempt with the installed reader'
UNVERIFIED = "The earlier attempt's reader could not be verified"
INSTALLED_UNVERIFIED = 'The installed reader could not be verified'
COMMIT = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')
SOURCE = 'src/quarterdeck/'  # where a module lies in a commit of the framework's repository

# The code a program's rehearsal verdict rests on, beside its record readers (harness.reader_stamp.MODULES): shared,
# the rehearsal itself, the background admission (idle.py) and the registry that keeps each program's own set beside
# its rehearsal adapter (harness.release_sources.REHEARSAL_VERDICT), so that no program is named outside the harness.
# A program the rehearsal tests has a set there, or no live attempt.
VERDICT_COMMON = ('release_rehearsal.py', 'idle.py', 'harness/release_sources.py')
# The modules whose text defines every set: VERDICT_COMMON here, each program's own set in harness.release_sources and
# reader_stamp.MODULES. The sets this code uses are its own, so these bytes must be the installed copy's, or a checkout
# could change a key on an unchanged copy.
MEMBERSHIP = ('release_rehearsal.py', 'harness/release_sources.py', 'harness/reader_stamp.py')
# The key's limit, by the captain's ruling: the key is what reads a release and decides its verdict, so a mend outside
# it, in the service for one, does not by itself reopen a release; where one ever should, its retest is a change of
# its own. door.py stands by name in every rehearsed program's own set, so a mend to the door moves every key;
# service.py stands in none.
_RUNNING = Path(__file__).resolve().parent  # the package this code was loaded from


def attempt_modules(program: str) -> tuple[str, ...]:
    """The sorted, unique modules a live attempt's key covers for PROGRAM: its record readers, its verdict's code and the
    harness modules that code imports."""
    from .harness.reader_stamp import MODULES
    from .harness.release_sources import REHEARSAL_CLOSURE, REHEARSAL_VERDICT
    if program not in REHEARSAL_VERDICT or program not in REHEARSAL_CLOSURE or program not in MODULES:
        raise Refused(INSTALLED_UNVERIFIED)
    return tuple(sorted({*MODULES[program], *VERDICT_COMMON, *REHEARSAL_VERDICT[program], *REHEARSAL_CLOSURE[program]}))


def attempt_key(program: str, files: dict[str, bytes]) -> str:
    """The key of a set of module bytes, framed as reader_stamp frames its sets (name, NUL, bytes, NUL, in sorted
    order) with no interpreter, path, sync or time in it. A module missing from FILES holds."""
    digest = hashlib.sha256()
    for name in attempt_modules(program):
        if not isinstance(files.get(name), bytes):
            raise Refused(INSTALLED_UNVERIFIED)
        digest.update(name.encode() + b'\0' + files[name] + b'\0')
    return digest.hexdigest()


def installed_key(origin, program: str) -> str:
    """The key of the ship's installed copy, from its bytes once they are proved to be the package its good recorded
    proof names; never the code that runs this. A copy pending (or with no pending field to rule it out), unproved,
    unusable, differing from its recorded digest or missing a module holds, whichever checkout asks. So does a running
    copy whose set definitions (MEMBERSHIP) are not byte for byte the installed ones: nothing installed is run."""
    from . import copy_state, journal_generation
    runtime = origin.runtime
    try:
        data = copy_state.read(runtime)
        fact = copy_state.current(data)
        if (data is None or 'pending' not in data or data['pending'] is not None or fact is None
                or fact.get('proof') != 'good'
                or 'instance' not in fact or copy_state.usable(runtime / 'venv', fact) is not None):
            raise Refused(INSTALLED_UNVERIFIED)
        package = journal_generation._package(runtime / 'venv')
        files, digest = {}, hashlib.sha256()
        for path in sorted(package.rglob('*.py')):  # read once: the digest proved and the key are of the same bytes
            name = path.relative_to(package).as_posix()
            files[name] = path.read_bytes()
            digest.update(name.encode() + b'\0' + files[name] + b'\0')
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, UnicodeError):
        raise Refused(INSTALLED_UNVERIFIED) from None
    if digest.hexdigest() != fact['package_digest']:
        raise Refused(INSTALLED_UNVERIFIED)
    for name in MEMBERSHIP:
        try:
            same = isinstance(files.get(name), bytes) and (_RUNNING / name).read_bytes() == files[name]
        except OSError:
            same = False
        if not same:
            raise Refused(INSTALLED_UNVERIFIED)
    return attempt_key(program, files)


def commit_key(repository: Path, program: str, commit: str) -> str:
    """The key of PROGRAM's modules as they stand at COMMIT in the local repository, read from git and never run.
    A commit or a module git cannot give holds."""
    import io
    import tarfile
    if not COMMIT.fullmatch(commit or ''):
        raise Refused(UNVERIFIED)
    names = attempt_modules(program)
    try:
        done = subprocess.run(['git', '-C', str(repository), 'archive', '--format=tar', f'{commit}^{{commit}}',
                               *(SOURCE + name for name in names)], capture_output=True, timeout=60)
        if done.returncode:
            raise Refused(UNVERIFIED)
        files = {}
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
            for member in archive.getmembers():
                if member.isfile() and member.name.startswith(SOURCE):
                    files[member.name[len(SOURCE):]] = archive.extractfile(member).read()
    except (OSError, subprocess.SubprocessError, tarfile.TarError, ValueError):
        raise Refused(UNVERIFIED) from None
    try:
        return attempt_key(program, files)
    except Refused:
        raise Refused(UNVERIFIED) from None


def _bounded_json(path: Path):
    """A private regular file of this user, within FILE_BYTES, as JSON; anything else raises. A file that is not
    regular is refused before it is opened, and opened without waiting, so a FIFO or a device never blocks."""
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError('not a regular file')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > FILE_BYTES:
            raise ValueError('not a private bounded file')
        return json.loads(stream.read(FILE_BYTES + 1))


def _names_digest(identity: dict, digest: str) -> bool:
    """Whether a saved candidate identity is DIGEST's: by its manifest digest, or a one-file executable's SHA-256."""
    return (identity.get('manifest_digest') == digest
            or identity.get('digest_kind') == 'executable-sha256' and identity.get('executable_sha256') == digest)


def legacy_key(origin, program: str, digest: str, *, repository=None) -> str | None:
    """The key of the attempt made before attempts were keyed, or None where there is none. Its file is read and never
    changed. Its run's saved result must be this program's live run of this candidate, from an installed copy at a
    full commit; the key is then that commit's, from local git. Anything missing, unreadable or ambiguous holds."""
    path = origin.runtime / EVIDENCE / program / ATTEMPTS / f'{digest}.json'
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise Refused(UNVERIFIED) from None
    try:
        claim = _bounded_json(path)
        run = claim.get('run') if isinstance(claim, dict) else None
        if not isinstance(run, str) or not LABEL.fullmatch(run) or not isinstance(claim.get('at'), str):
            raise ValueError('no run')
        saved = _bounded_json(origin.runtime / EVIDENCE / program / run / 'result.json')
        code = saved.get('code') if isinstance(saved, dict) else None
        identity = (((saved.get('versions') or {}).get('candidate') or {}).get('identity')
                    if isinstance(saved, dict) else None)
        if (saved.get('run') != run or saved.get('program') != program or saved.get('live') is not True
                or not isinstance(identity, dict) or not _names_digest(identity, digest)
                or not isinstance(code, dict) or code.get('kind') != 'installed'
                or not isinstance(code.get('commit'), str) or not COMMIT.fullmatch(code['commit'])):
            raise ValueError('not bound')
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, UnicodeError):
        raise Refused(UNVERIFIED) from None
    if repository is None:
        from .install import source_repo
        try:
            repository = source_repo(origin)
        except (ShipError, OSError):
            raise Refused(UNVERIFIED) from None
    return commit_key(repository, program, code['commit'])


def _attempt_names(runtime: Path, program: str, digest: str) -> list[str]:
    """Every entry of the attempts folder that names DIGEST, in any form. A folder that cannot be read raises OSError:
    it proves nothing absent."""
    try:
        names = os.listdir(runtime / EVIDENCE / program / ATTEMPTS)
    except FileNotFoundError:
        return []
    return sorted(name for name in names if name == f'{digest}.json' or name.startswith(f'{digest}.'))


def attempted(runtime: Path, program: str, digest: str) -> bool:
    """Whether any live attempt of this candidate digest stands on the ship, whatever its key: what a daily or other
    automatic entry holds on. A folder that cannot be read raises OSError, and is never read as no attempt."""
    return bool(_attempt_names(runtime, program, digest))


def _claim(origin, result: Result, candidate: Bundle, *, manual: bool = False) -> None:
    """The candidate's live attempt under the installed code's key, claimed exclusively before any paid input: a cut
    after it spends that key, never repeats it, and a rollback to that code finds it again. Automatic entries (the
    default) hold on any earlier attempt of the digest; only a MANUAL one, the crew's GO, may use a changed key."""
    digest, program = candidate.digest, result.program
    attempts = origin.runtime / EVIDENCE / program / ATTEMPTS
    try:
        names = _attempt_names(origin.runtime, program, digest)
    except OSError:
        raise Refused(UNVERIFIED if manual else SPENT) from None
    if not manual and names:
        raise Refused(SPENT)
    key = installed_key(origin, program)
    if manual:
        keyed = re.compile(re.escape(digest) + r'\.[0-9a-f]{64}\.json')
        if any(name != f'{digest}.json' and not keyed.fullmatch(name) for name in names):
            raise Refused(UNVERIFIED)
        if f'{digest}.{key}.json' in names or legacy_key(origin, program, digest) == key:
            raise Refused(SAME_READER)
    for folder in (origin.runtime / EVIDENCE, origin.runtime / EVIDENCE / program, attempts):
        folder.mkdir(mode=0o700, exist_ok=True)
    try:
        fd = os.open(attempts / f'{digest}.{key}.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        raise Refused(SAME_READER if manual else SPENT) from None
    with os.fdopen(fd, 'w') as stream:
        json.dump(dict(run=result.run, at=datetime.now(UTC).isoformat(timespec='seconds'), key=key), stream)
    if not manual:
        try:
            beside = _attempt_names(origin.runtime, program, digest) != [f'{digest}.{key}.json']
        except OSError:
            beside = True
        if beside:
            raise Refused(SPENT)  # another attempt came beside this one: this key is spent, and nothing is typed


def _pool_reading(origin, rehearsal) -> str:
    try:
        return rehearsal.pool_sign_in(origin)
    except Exception:
        return 'unreadable'


def _startup(rehearsal, bundle: Bundle, sample, root: Path, result: Result, setting=None) -> dict:
    reading = dict(sample=dict(vars(sample)))
    if setting is not None:
        reading['setting'] = setting.name
        if setting.prerequisite:  # never launched: what it needs is named instead
            return dict(reading, verdict='not-reached', reason=setting.prerequisite)
    place = root / f'{STARTUP_PREFIX}{result.run}-{secrets.token_hex(3)}'
    place.mkdir(mode=0o700)
    tracked: dict[int, str] = {}
    sockets: list[str] = []
    try:
        recheck(bundle)
        reading.update(rehearsal.startup(bundle, sample, place, tracked=tracked, sockets=sockets,
                                         servers=Servers(place.parent, place),
                                         **({'setting': setting} if setting is not None else {})))
    except HeldBeforeLaunch as error:
        reading.update(verdict='held', reason=str(error), launched=False)
    except ServerUnproved as error:  # its server is not the one recorded, or could not be: the run holds
        reading.update(verdict='not-reached', reason=str(error), server_unproved=str(error))
    except Refused as error:
        reading.update(verdict='not-reached', reason=str(error))
    except Exception as error:
        reading.update(verdict='not-reached', reason=f'startup did not finish ({type(error).__name__})')
    finally:
        # The folder and its server record go only once the start's shutdown is proved: its own close answered
        # yes, and every server it recorded has ended by its process. Otherwise both are kept whole and named.
        if reading.get('closed') is False:
            doubt = "the start's own server close did not finish"
        else:
            try:
                doubt = close_servers(root, place)
            except Exception as error:
                doubt = f'its servers could not be proved ended ({type(error).__name__})'
        if doubt is None:
            removed = remove_disposable(place) if os.path.lexists(place) else dict(removed=True)
            if removed.get('removed'):
                with suppress(FileNotFoundError):
                    (root / SERVERS / f'{place.name}.json').unlink()
        else:
            removed = dict(name=place.name, removed=False, retained=f'kept whole: {doubt}')
        reading['left'] = left(tracked, [place], sockets)
        reading['removed'] = removed
    reading['ran_matches'] = _ran_matches(reading, bundle)
    return reading


def cleanup_unresolved(reading: dict) -> str | None:
    """Why a start's cleanup is not proved, or None: its folder removed and nothing of it left."""
    if reading.get('server_unproved'):
        return reading['server_unproved']
    removed = reading.get('removed') or {}
    if removed.get('removed') is False:
        return removed.get('retained') or 'its folder was not removed'
    if any((reading.get('left') or {}).values()):
        return 'something of it was left: ' + ', '.join(f'{key} {value}' for key, value in reading['left'].items()
                                                        if value)
    return None


def _ran_matches(reading: dict, bundle: Bundle) -> bool | None:
    """Whether the process that ran was the bound bundle, by its executable's own path; None where none was read."""
    found = reading.get('ran') or []
    return None if not found else found == [bundle.digest]


def _live(origin, rehearsal, bundle: Bundle, root: Path, result: Result, invoke, gate: LiveGate) -> dict:
    from . import daily_live
    invoke = invoke or daily_live.invoke
    reading: dict = {}
    tracked: dict[int, str] = {}
    sockets: list[str] = []
    try:
        recheck(bundle)
        exercise = rehearsal.exercise(origin, bundle, reading, tracked=tracked, sockets=sockets,
                                      guard=lambda copied: refuse_origin(origin, copied), gate=gate,
                                      servers=lambda copied: Servers(root, _disposable_of(root, copied)))
        declared = origin.program_pins.get(bundle.program)
        if declared is not None and declared.sha256 == bundle.digest:
            run = invoke(origin, bundle.program, root, exercise=exercise, artifact=declared)  # the release in use
        else:
            run = invoke(origin, bundle.program, root, exercise=exercise, artifact=bundle.pin, discovered=True)
        reading['teardown'] = dict(exit=run.exit_code, retained=run.retained is not None, not_tested=run.not_tested)
        _log_home(origin, bundle.program, run)  # the evidence keeps its own shape; the verdicts go to the log
    except Refused as error:
        reading.setdefault('held', str(error))
    except Exception as error:
        reading.setdefault('held', f'live part did not finish ({type(error).__name__})')
    finally:
        reading['ran_matches'] = _ran_matches(reading, bundle)
        if reading.get('held') and result.held is None:
            result.held = f"{gate.side} live part held: {reading['held']}"
        reading['left'] = left(tracked, [path for path in root.iterdir() if path.name.startswith(LIVE_PREFIX)], sockets)
    return reading


def _disposable_of(root: Path, copied) -> Path:
    """The live disposable of ROOT that holds the copied ship."""
    folder = Path(copied.folder).resolve()
    for part in [folder, *folder.parents]:
        if part.parent == root.resolve() and part.name.startswith(LIVE_PREFIX):
            return part
    raise Refused('the live ship lies in no disposable of the rehearsal\'s root')


def _left_total(result: Result) -> dict:
    """What every disposable of the run left after its own cleanup, summed, and what the final sweep found."""
    total = dict(processes=0, listeners=0, folders=0, sockets=0)
    for version in result.versions.values():
        for reading in [*version.get('startup', []), version.get('live') or {}]:
            for key, value in (reading.get('left') or {}).items():
                total[key] += value
    total['swept_after'] = sum(1 for entry in result.cleanup.get('after', []) if entry.get('name'))
    return total


def _held_record(result: Result) -> None:
    """Cut RESULT down, in place, to its held record: what was bound and spent and why it holds. An earlier hold is
    kept, and OVERSIZED is recorded beside it. No startup, case, observation or cleanup reading is kept, so nothing
    of it can read as a pass or a clean teardown."""
    result.bound = OVERSIZED
    result.held = result.held or OVERSIZED
    result.versions = {side: dict(identity=version.get('identity', {})) for side, version in result.versions.items()}
    result.observations, result.cleanup, result.swept = {}, {}, []


def _report(evidence: Evidence, result: Result, deliver, *, turn_evidence=None) -> None:
    """Written on every path, then delivered where a recipient is named; neither may undo the other. A result too
    large for its bounds, by its file or by the run's total, becomes its held record before anything is written, so
    the saved result, the returned one, the report, its delivery and the command's outcome all say the same."""
    # Separate optional adapter detail before sizing the original result. It cannot displace any of it.
    extra = {}
    if turn_evidence is not None:
        for side, version in result.versions.items():
            record = (version.get('live') or {}).get('record')
            if isinstance(record, dict) and 'turn_facts' in record:
                extra[side] = record.pop('turn_facts')
    try:
        whole = evidence.fits(asdict(result), report_text(result))
    except Exception:
        whole = True  # an unreadable size is no bound: the writes below refuse or write as before
    if not whole:
        _held_record(result)
    text = report_text(result)
    reserved = result.bound is not None
    saved = True
    try:
        evidence.write('result.json', asdict(result), reserved=reserved)
    except Exception:
        saved = False
    try:
        evidence.write('report.txt', text, reserved=reserved)
    except Exception:
        saved = False
    if deliver is not None:
        try:
            deliver(text)
            result.delivered = True
        except Exception:
            result.delivered = False
        try:
            evidence.write('delivery.json', dict(delivered=result.delivered), reserved=True)
        except Exception:
            saved = False
    if extra and saved and not reserved:
        try:
            pending = evidence.write('turn-facts.pending', turn_evidence(result, extra))
            pending.rename(evidence.folder / 'turn-facts.json')
        except Exception:
            pass  # secondary observation and storage cannot change the required receipt or its delivery


def report_text(result: Result) -> str:
    lines = [f'Release rehearsal {result.run} of {result.program}: '
             + ('held: ' + result.held if result.held else 'finished') + ('' if result.live else ' (account-free only)')]
    if result.code:
        lines.append(f"Code: {result.code['kind']} {result.code['commit'][:12]}"
                     + (f" tree {result.code['tree'][:12]}" if result.code.get('tree') else ''))
    if result.bound:
        lines.append(f'Evidence bound: {result.bound}; startup, cases, observations and cleanup are not kept')
    for side, version in result.versions.items():
        identity = version.get('identity', {})
        lines.append(f"{side}: {identity.get('version')} {_named(identity)} "
                     f"({identity.get('source')}" + (f", archive {identity['archive_sha256']}" if identity.get('archive_sha256')
                                                     else '') + ")")
        if result.bound:
            continue
        starts = version.get('startup', [])
        launched = [s for s in starts if 'left' in s and s.get('launched') is not False]
        held = [s for s in starts if s.get('launched') is False]
        never = sorted({s.get('setting') for s in starts if 'left' not in s and s.get('setting')})
        lines.append(f"  startup: {sum(s.get('verdict') == 'passed' for s in launched)} of {len(launched)} launched starts "
                     "read" + (f"; held before launch, not counted: {len(held)}" if held else '')
                     + (f"; never launched, unobservable: {', '.join(never)}" if never else ''))
        checked = [reading.get('ran_matches') for reading in [*launched, version.get('live') or {}] if reading]
        lines.append('  ran: ' + _ran_summary(checked))
        cases = version.get('live', {}).get('cases', {})
        for verdict in VERDICTS:
            names = [name for name, case in cases.items() if case.get('verdict') == verdict]
            if names:
                lines.append(f"  {verdict}: {', '.join(names)}")
    for name, observation in result.observations.items():
        lines.append(f"{name}: {observation['label']}"
                     + (f" (incomplete: {observation['incomplete']})" if observation.get('incomplete') else
                        f" (not reached: {observation['prerequisite']})" if observation.get('prerequisite')
                        and observation['label'] == 'unknown' else
                        f" ({observation['prerequisite']})" if observation.get('prerequisite') else ''))
    if result.input_limit == 0:
        lines.append(f'Input limit 0. Reserved turns {result.paid_turns}. Provider spend unmeasured.')
    else:
        lines.append(f'Paid turns: {result.paid_turns} of at most {PAID_TURNS} (each reserved before its input; a failed one counts)')
    left_total = result.cleanup.get('left') or {}
    lines.append('Left after cleanup: ' + (', '.join(f'{key} {value}' for key, value in left_total.items())
                                           if left_total else 'not kept'))
    lines.append('Ship file, claims and fleet: ' + ('unchanged' if result.fence.get('unchanged') else 'CHANGED'))
    if result.pool:
        lines.append(f"Pool sign-in: before {result.pool.get('before', 'not read')}, after {result.pool.get('after')}")
    lines.append(f'Evidence: {result.evidence}')
    return '\n'.join(lines) + '\n'


def _named(identity: dict) -> str:
    """What a version is bound by, under its own label: a tree's manifest digest, or a one-file executable's SHA-256
    with the signed release manifest that named it, where a receipt holds one."""
    if identity.get('digest_kind') == 'executable-sha256':
        return (f"executable sha256 {identity.get('executable_sha256')}"
                + (f", release manifest sha256 {identity['manifest_sha256']}" if identity.get('manifest_sha256') else ''))
    return f"manifest {identity.get('manifest_digest')}"


def _ran_summary(checked: list) -> str:
    """What the launched processes ran, never more than was read: one start read from the process is not all."""
    if False in checked:
        return 'a different bundle'
    if checked and all(value is True for value in checked):
        return 'the bound bundle'
    if True in checked:
        return (f'the bound bundle in {checked.count(True)} of {len(checked)} launched readings; '
                f'{len(checked) - checked.count(True)} not read from the process')
    return 'not read from the process'
