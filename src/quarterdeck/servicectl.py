"""Control of the service process: its heartbeat, its lock, start and stop, and requests to it.

One service owns a ship, held by an exclusive lock for its whole life, and the lock is the
one fact about whether it exists: the kernel drops it the moment the process dies. The
heartbeat only says how recently it ticked; a service that holds the lock and has not
ticked lately is busy, never dead. The CLI never types or relaunches a working seat itself:
it files a request here and waits for the service's answer.
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
import stat
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from . import durable, lock_holders, stop_barrier
from .ship import Ship, ShipError
from . import request_answers  # loaded with this process's own code, before any sync replaces it
from .procstat import EXITED

STALE_SECONDS = 10.0  # a tick longer than this reads as busy
# A main loop with no new stamp for this long is stuck: the line alerts. Above the longest legitimate duty in the
# service log's timings, deliveries at 56.8 s (and the longest whole pass, 184.7 s, is a run of many duties, each
# stamped as it begins), by a margin of five times.
LOOP_STUCK_SECONDS = 300.0
# The main loop's stamp reads busy only past this. The routine status work between duties, the longest stretch a
# healthy loop stamps, ran a median 4.5 s a call, 12.7 s at the 90th percentile and 17.6 s at the 99th, over 2,699
# timing rows of 15 to 17 November (its longest call 35.7 s): 30 s sits above the routine run, so an ordinary pass reads
# ok and only an unusual one reads busy, by its own name. The beat's own staleness stays STALE_SECONDS.
BUSY_SECONDS = 30.0
JAILED_HEARTBEAT_SECONDS = 120.0  # inside a jail, which cannot see the lock: a service that ticked this recently is up
ANSWER_SECONDS = 8.0
EXIT_SETTLE = 2.0  # after the lock frees, how long stop waits for the kernel to mark the process gone
START_SECONDS = 30.0
LIFECYCLE_REQUESTS = frozenset({'relaunch', 'stop', 'select', 'control'})


HEARTBEAT_FOLDER = "heartbeat"


def heartbeat_path(runtime: Path) -> Path:
    """In a folder of its own, which a jail shows read-only: a replace inside it never races a jail's mount, and a
    running jail sees every beat. A single-file bind pinned the inode a jail started with, so a jail read its
    launch-time beat for ever, and a replace during bwrap's mount of the file stopped the launch.

    runtime/heartbeat is shown to every jail, so nothing but the service's two beats (this one, from a thread of
    its own, and the main loop's pass stamp, pass_path), and each one's own hidden temporary while it is written
    (post_dir.temporary_name), may ever be written there."""
    return runtime / HEARTBEAT_FOLDER / "service.heartbeat"


def pass_path(runtime: Path) -> Path:
    """The main loop's own stamp, beside the beat: the process may be alive while its loop is stuck in one duty."""
    return runtime / HEARTBEAT_FOLDER / "service.pass"


# Where the heartbeat lay before it moved into its folder. The copy that moved it (11ca0ea6) beat here too, for the
# installers before it; this code never writes or reads it, and only clears what that copy left.
EARLIER_HEARTBEAT = "service.heartbeat"


def remove_heartbeat(runtime: Path) -> None:
    """The beat and the pass stamp, with any temporary a write cut short left (each writer's own, named after its
    target; and the one temporary the earlier code shared), and what a copy that also beat at the earlier place left
    there. A service's start and a stop both run it, so a temporary a crash left never outlives the next start."""
    for path in (heartbeat_path(runtime), pass_path(runtime), runtime / EARLIER_HEARTBEAT):
        path.unlink(missing_ok=True)
        path.with_suffix(".tmp").unlink(missing_ok=True)
    folder = heartbeat_path(runtime).parent
    for name in (heartbeat_path(runtime).name, pass_path(runtime).name):
        for leftover in folder.glob(f".{name}.*.tmp"):
            leftover.unlink(missing_ok=True)


def lock_path(runtime: Path) -> Path:
    """The service's lock, under runtime/locks, which every jail hides: a jailed seat cannot hold it."""
    from . import ship_locks
    return ship_locks.path(runtime, "service.lock")


def legacy_lock_path(runtime: Path) -> Path:
    """Where the lock lay before it moved. A service of the earlier code may still hold it during a sync, so it
    counts as held while it exists; the first service of this code to start removes it."""
    return runtime / "service.lock"


def write_heartbeat(runtime: Path) -> None:
    """One beat, whole by rename, in the heartbeat's folder."""
    path = heartbeat_path(runtime)
    path.parent.mkdir(exist_ok=True)
    _beat(path)


def write_pass(runtime: Path, duty: str, *, now: datetime | None = None, pid: int | None = None) -> None:
    """The main loop's stamp, whole by rename: its pid, the time it began this duty, and the duty's name."""
    path = pass_path(runtime)
    path.parent.mkdir(exist_ok=True)
    from .post_dir import temporary_name
    tmp = path.with_name(temporary_name(path.name))  # its own: the beat thread writes beside it at any moment
    moment = (now or datetime.now(timezone.utc)).isoformat()
    tmp.write_text(json.dumps(dict(pid=pid or os.getpid(), at=moment, duty=duty)) + "\n")
    os.replace(tmp, path)


def read_pass(runtime: Path, *, now: datetime | None = None) -> tuple[int, float, str] | None:
    """The main loop's pid, the age of its last stamp in seconds, and the duty it was in; None when unreadable."""
    try:
        data = json.loads(pass_path(runtime).read_text())
        moment = datetime.fromisoformat(data["at"])
        if (type(data["pid"]) is not int or data["pid"] <= 0 or moment.tzinfo is None
                or not isinstance(data["duty"], str) or not data["duty"]):
            return None
        age = (now or datetime.now(timezone.utc)).timestamp() - moment.timestamp()
        return data["pid"], age, data["duty"]
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None


def _beat(path: Path) -> None:
    from .post_dir import temporary_name
    tmp = path.with_name(temporary_name(path.name))  # its own: the main loop stamps its pass beside it at any moment
    tmp.write_text(f"{os.getpid()} {datetime.now(timezone.utc).isoformat()}\n")
    os.replace(tmp, path)


def read_heartbeat(runtime: Path, *, now: datetime | None = None) -> tuple[int, float] | None:
    """The service's pid and the age of its last tick in seconds, or None when none was written.

    Only the folder is read. Every copy a sync can return to beats there: the copy that moved the beat (11ca0ea6) and
    every later one; a service clears a beat it did not write at its start (Service.first_beat)."""
    return _read_beat(heartbeat_path(runtime), now=now)


def _read_beat(path: Path, *, now: datetime | None = None) -> tuple[int, float] | None:
    try:
        pid, stamp = path.read_text().split()
        moment = datetime.fromisoformat(stamp)
        if int(pid) <= 0 or moment.tzinfo is None:
            return None
        age = (now or datetime.now(timezone.utc)).timestamp() - moment.timestamp()
        return int(pid), age
    except (OSError, ValueError, OverflowError):
        return None


TAKE_SECONDS = 1.0  # how long a start keeps trying a lock that a reader of an earlier copy may hold for an instant


def _take(descriptor: int) -> None:
    """Take an exclusive flock without waiting on it, trying again for up to TAKE_SECONDS while it is held.

    This code's readers never take the lock (``lock_holders``), but a reader of an earlier copy still probes by taking it
    for an instant, and a start that met such a probe would otherwise refuse a lock nobody keeps. A lock still held
    at the end raises BlockingIOError, as one attempt does; any other error is raised at once."""
    deadline = time.monotonic() + TAKE_SECONDS
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise
        time.sleep(0.02)


def acquire_lock(runtime: Path):
    """Take the ship's service lock for this process's life, or refuse.

    The lock lies under runtime/locks. Its earlier place is taken too while it exists, and removed once held:
    no service of the earlier code can then be running, and no jail can make that file again."""
    from . import ship_locks
    path = lock_path(runtime)
    ship_locks.prepare(path)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    handle = os.fdopen(descriptor, "a")
    try:
        _take(handle.fileno())
    except OSError:
        handle.close()
        raise ShipError(f"another service holds {path}") from None
    try:
        _retire_legacy(runtime)
    except BaseException:
        handle.close()
        raise
    return handle


def _retire_legacy(runtime: Path) -> None:
    legacy = legacy_lock_path(runtime)
    try:
        descriptor = os.open(legacy, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return
    except OSError as error:
        raise ShipError(f"the earlier service lock {legacy} cannot be opened ({error.strerror}); retained") from None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ShipError(f"the earlier service lock {legacy} is not a regular file; retained")
        try:
            _take(descriptor)
        except BlockingIOError:
            raise ShipError(f"a service of the earlier code, or a seat that can see it, holds {legacy}; "
                            "stop that service (or that seat) and start again") from None
        legacy.unlink()
    finally:
        os.close(descriptor)


def hold_legacy(runtime: Path) -> int:
    """Hold the service lock's earlier place as well, for an installer of the earlier code that started this service.

    That installer confirms its service by the earlier place alone (``runtime/service.lock``), and rolls back a
    service it cannot see. So the service it started holds that place too, without waiting, until the installer has
    exited. Held by anything else, the start is refused, as the earlier lock's holder is refused at any start.
    """
    legacy = legacy_lock_path(runtime)
    try:
        descriptor = os.open(legacy, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as error:
        raise ShipError(f"the earlier service lock {legacy} cannot be opened ({error.strerror}); retained") from None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ShipError(f"the earlier service lock {legacy} is not a regular file; retained")
        try:
            _take(descriptor)
        except BlockingIOError:
            raise ShipError(f"a service of the earlier code, or a seat that can see it, holds {legacy}; "
                            "stop that service (or that seat) and start again") from None
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def release_legacy(runtime: Path, descriptor: int) -> None:
    """Let the earlier place go once its installer has exited: the file is removed while still held, then closed.

    Any failure but the file's absence is raised with the descriptor still open and the lock still held, so the
    caller can try again on its next pass with the same descriptor.
    """
    legacy = legacy_lock_path(runtime)
    try:
        held, current = os.fstat(descriptor), os.lstat(legacy)
        if (held.st_dev, held.st_ino) == (current.st_dev, current.st_ino):
            legacy.unlink()
    except FileNotFoundError:
        pass
    os.close(descriptor)


def _probe(path: Path) -> bool | None:
    """Whether the lock is held, found by taking it for an instant: only where the kernel's table cannot say.
    True when a process holds it, False when it is free, None when there is no such file."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:
        return True
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(descriptor)


def _held(path: Path) -> bool | None:
    """True when a process holds the lock, False when it is free, None when there is no such file: read from the
    kernel's table, never by taking the lock, which would make a service starting that instant refuse it. Only where
    the table cannot say is the lock probed by taking it."""
    reading = lock_holders.reading(path)
    return _probe(path) if reading is None else reading[0]


def locked(runtime: Path) -> bool:
    """Whether a service holds the runtime's lock: the one fact that says a service owns this ship.

    Inside a jail runtime/locks is an empty folder of the jail's own, so no lock file is there to read. Where
    neither the lock nor its earlier place exists, a fresh heartbeat is the reading instead: the jail sees
    that file read-only and cannot write it."""
    found = [_held(lock_path(runtime)), _held(legacy_lock_path(runtime))]
    if True in found:
        return True
    if False in found:
        return False
    beat = read_heartbeat(runtime)
    return beat is not None and 0 <= beat[1] <= JAILED_HEARTBEAT_SECONDS


HOLDER_SECONDS = 1.0  # how long a held lock's holder may take to read the same twice in the kernel's table


def _lock_rows(path: Path) -> list[str]:
    """The kernel's lock-table rows for ``path``, for a refusal that must say what it saw."""
    try:
        info = os.stat(path, follow_symlinks=False)
        key = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
        return [" ".join(line.split()[1:]) for line in lock_holders.table().splitlines() if key in line]
    except (OSError, UnicodeError) as error:
        return [type(error).__name__]


def holder(runtime: Path) -> int | None:
    """The service: the process that holds the ship's lock, as the kernel lists it, never a heartbeat's word.

    A dead service's last beat outlives it, and a beat at a place a copy no longer writes names whoever wrote last;
    the lock is held by the live service alone. The table is read, never the lock taken (``lock_holders``). A reader of an
    earlier copy probes by taking a free lock for an instant, so a holder counts only when two readings 50 ms apart
    name the same process, and never this process itself, within HOLDER_SECONDS. None when no process holds it, or
    when the table cannot name one: inside a jail, which sees no lock, and for a row whose pid is 0 or less."""
    for path in (lock_path(runtime), legacy_lock_path(runtime)):
        deadline = time.monotonic() + HOLDER_SECONDS
        while True:
            first = lock_holders.reading(path)
            if first is None or not first[0] or first[1] is None or first[1] == os.getpid():
                break  # free, no such file, a table that cannot say, or no holder it names: none at this place
            time.sleep(0.05)
            if lock_holders.reading(path) == first:
                return first[1]
            if time.monotonic() >= deadline:  # a holder the table would not name twice: unknown, never guessed
                break
    return None


def alive(runtime: Path) -> bool:
    """A service owns the ship: its lock is held. A dead process has dropped it; a busy one keeps it."""
    return locked(runtime)


def stale(runtime: Path) -> float | None:
    """How long the owning service has gone without a tick, when longer than a tick should take; else None."""
    beat = read_heartbeat(runtime)
    return beat[1] if beat is not None and beat[1] > STALE_SECONDS else None


def started(runtime: Path) -> bool:
    """A service owns the ship and has beaten: a beat counts only when its pid is the lock's holder, so the last beat
    of a service that died is never read as the start of the next. Where the holder cannot be read (a jail), the beat
    stands alone, as it must there."""
    if not alive(runtime):
        return False
    beat = read_heartbeat(runtime)
    if beat is None:
        return False
    pid = holder(runtime)
    return (pid is None and not lock_path(runtime).exists()) or pid == beat[0]


def process_start(pid: int) -> str | None:
    """The start time of a process that has not exited: an exited one (Z, X, x) proves no identity, so None."""
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return fields[19] if fields[0] not in EXITED else None
    except (OSError, IndexError, UnicodeError):
        return None


def service_identity(runtime: Path) -> dict | None:
    """Only an acknowledgement from the current lock holder is an observed identity."""
    try:
        data = json.loads((runtime / 'service.identity.json').read_text())
        beat = read_heartbeat(runtime)
        if (not isinstance(data, dict) or type(data.get('pid')) is not int
                or not alive(runtime) or beat is None or data['pid'] != beat[0]
                or data.get('process_start') is None
                or data['process_start'] != process_start(data['pid'])):
            return None
        return data
    except (OSError, ValueError, TypeError, UnicodeError):
        return None


def acknowledge(runtime: Path, identity: dict | None, token: str | None) -> None:
    """Called after the service lock, using identity captured when its code loaded."""
    from .tended_access import PROTOCOL
    durable.replace_file(runtime / 'service.identity.json', json.dumps(dict(
        pid=os.getpid(), process_start=process_start(os.getpid()), copy=identity, startup_token=token,
        protocols=[PROTOCOL])) + '\n')  # what this service checks and records for a tended ship's actor


def append_log(runtime: Path, event: str, **data) -> None:
    """One line in the service's log, as the service writes its own, from code that holds no Service."""
    log = Path(runtime) / "log" / "service.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as stream:
        stream.write(json.dumps({"at": datetime.now().astimezone().isoformat(timespec="seconds"),
                                 "event": event, **data}) + "\n")


@stop_barrier.guard_start
def start(ship: Ship, qd: Path | None = None, *, expected: dict | None = None,
          startup_token: str | None = None) -> str:
    """Start the service detached, logging under the runtime; a proof line. It runs the ``qd`` given, else this one."""
    from .seat import qd_bin

    if alive(ship.runtime):
        if expected is not None:
            identity = service_identity(ship.runtime)
            wanted = {key: expected.get(key) for key in ('commit', 'instance', 'package_digest')}
            if identity is None or identity.get('copy') != wanted:
                raise ShipError('service already owns the ship but its loaded copy identity is unknown or different')
        beat, late = read_heartbeat(ship.runtime), stale(ship.runtime)
        return f"service alive · pid {beat[0] if beat else '?'}" + (f" · busy, last tick {int(late)}s ago" if late else "")
    from . import disposable_lease, pool_fence
    pool_fence.require(ship, "service start")
    disposable_lease.admit(ship, "service start")  # a throwaway's timer runs before its service does
    log_dir = ship.runtime / "log"
    log_dir.mkdir(parents=True, exist_ok=True)
    from .tmux import Tmux, TmuxError

    from . import jail_environment

    # Declared, never inherited: not the caller's seat (QD_SEAT) nor the desktop's secrets, nor any pool's key. Each
    # launch's own launcher reads its key from the key file (key_launch), so the service needs none, and an unjailed
    # seat of the same user could read one in its /proc/<pid>/environ.
    environment = jail_environment.service_environment(os.environ)
    environment['QD_SHIP'] = str(ship.folder)
    from .tmux_socket import private_endpoint

    if (named := os.environ.get('QD_TMUX_SOCKET')) and private_endpoint(named):
        # Declared: a test's or the drill's private namespace, where the ship's own choice of server is that one. Any
        # other binding is the caller's and stays with it: the service finds the ship's server itself.
        try:
            if Tmux.for_ship(ship).socket == named:
                environment['QD_TMUX_SOCKET'] = named
        except TmuxError:
            pass
    environment.pop('QD_COPY_START', None)
    if startup_token:
        environment['QD_COPY_START'] = startup_token
    command = [str(qd or qd_bin() / 'qd'), '--ship', str(ship.folder), 'service']
    scope, reason = _service_placement(ship, environment)
    with (log_dir / 'service.out').open('ab') as out:
        process = subprocess.Popen(
            [*scope, *command],
            stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True,
            cwd=str(ship.folder), env=environment,
        )
    record_for_test_run(ship, process.pid, scope)
    def confirmed():
        if not started(ship.runtime):
            return False
        if expected is None:
            beat = read_heartbeat(ship.runtime)
            return beat is not None and beat[0] == process.pid
        identity = service_identity(ship.runtime)
        return (identity is not None and identity.get('pid') == process.pid
                and identity.get('copy') == {key: expected.get(key) for key in ('commit', 'instance', 'package_digest')}
                and identity.get('startup_token') == startup_token)
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline and process.poll() is None and not confirmed():
        time.sleep(0.1)
    if not confirmed():
        # A bootstrap delayed before its lock must not wake after rollback and start stale code.
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
        raise ShipError(f'service startup identity/heartbeat not confirmed within {START_SECONDS:.0f}s; '
                        f'see {log_dir / "service.out"}')
    where = f"in its own scope {scope_unit(scope)}" if scope else f"in the caller's scope: {reason}"
    if scope:
        if CPU_PROPERTY in scope:
            where += f" · {weight_proof(process.pid)}"
        if reason:
            where += f" · {reason}"
    return (f"service started · pid {process.pid} · heartbeat {heartbeat_path(ship.runtime).relative_to(ship.folder)}"
            f" · {where}")


SCOPE_PROGRAM = 'systemd-run'
SERVICE_CPU_WEIGHT = 1000  # ten shares to an ordinary sibling's one, only while they contend
CPU_PROPERTY = f'--property=CPUWeight={SERVICE_CPU_WEIGHT}'
MEMORY_LOW = 'MemoryLow=8G'
MEMORY_PROPERTY = f'--property={MEMORY_LOW}'
SCOPE_ATTEMPT = 'QD_SERVICE_SCOPE_ATTEMPT'
MEMORY_ATTEMPT = 'QD_SERVICE_MEMORY_ATTEMPT'
_scoped_console = False
TEST_RUN_RECORDS = 'TESTRUN_SERVICE_RECORDS'  # tests/testrunner/services.py: a test run's folder of the services it started


def record_for_test_run(ship: Ship, pid: int, scope: list[str]) -> None:
    """Under the repository's test tool, record the service just started, so the run stops it before it deletes the
    ship: it runs in a scope and a session of its own, which no test's ending reaches. Written once, at once; the
    interpreter and package that started it are named, so its own stop can be run through them."""
    folder = os.environ.get(TEST_RUN_RECORDS)
    if not folder:
        return
    import sys
    record = dict(ship=str(ship.folder), runtime=str(ship.runtime), pid=pid, start=process_start(pid),
                  unit=scope_unit(scope) if scope else None, python=sys.executable,
                  package=str(Path(__file__).resolve().parent.parent))
    try:
        target = Path(folder)
        target.mkdir(parents=True, exist_ok=True)
        durable.replace_file(target / f'{pid}-{record["start"]}.json', json.dumps(record, sort_keys=True) + '\n')
    except OSError:
        pass  # the run's scan by the ship's path still finds it; a record never stops a start


def scope_unit(scope: list[str]) -> str:
    return next(word.partition('=')[2] for word in scope if word.startswith('--unit='))


def service_scope(pid: int) -> Path | None:
    from .service_processes import cgroup
    try:
        return cgroup(pid)
    except (OSError, ValueError, StopIteration):
        return None


def in_service_scope() -> bool:
    """Remember the console's placement even if the cgroup files become unreadable. Children can read their own."""
    return _scoped_console or service_scope(os.getpid()) is not None


def weight_proof(pid: int) -> str:
    folder = service_scope(pid)
    if folder is not None:
        try:
            weight = int((folder / 'cpu.weight').read_text())
        except (OSError, ValueError):
            pass
        else:
            if weight == SERVICE_CPU_WEIGHT:
                return f'CPUWeight={weight}'
            return f'CPUWeight={weight} (requested {SERVICE_CPU_WEIGHT})'
    return f'CPUWeight={SERVICE_CPU_WEIGHT} requested, effective weight unknown'


def memory_low(runtime: Path) -> int | None:
    """Read bytes from the current lock owner's private scope. A zero is a real reading."""
    path = lock_path(runtime)
    owner = lock_holders.reading(path)
    if not owner or not owner[0] or owner[1] is None:
        return None
    folder = service_scope(owner[1])
    if folder is None:
        return None
    try:
        value = int((folder / 'memory.low').read_text())
    except (OSError, ValueError):
        return None
    return value if value >= 0 and lock_holders.reading(path) == owner else None


def _app_memory(ship: Ship, environment: dict[str, str]) -> bool | None:
    """A user manager restart loses the runtime property. Keep tests off the host slice even after an env reset."""
    from .keyfile import in_test_scratch
    if os.environ.get(TEST_RUN_RECORDS) or in_test_scratch(ship.folder):
        return None
    try:
        result = subprocess.run(['systemctl', '--user', 'set-property', '--runtime', 'app.slice', MEMORY_LOW],
                                env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _service_placement(ship: Ship, environment: dict[str, str]) -> tuple[list[str], str | None]:
    """Both launchers make one attempt per start. Name all missing levels in one log event."""
    app = _app_memory(ship, environment)
    scope, reason = scoped(ship, environment)
    protected = MEMORY_PROPERTY in scope
    if app is False or not protected:
        try:
            append_log(ship.runtime, 'service-memory-low-unavailable', requested=MEMORY_LOW,
                       app_slice=app, service_scope=protected)
        except OSError:
            pass  # a failed warning must not prevent startup
    environment[SCOPE_ATTEMPT] = scope_unit(scope) if scope else 'caller'
    environment[MEMORY_ATTEMPT] = '1'
    return scope, reason


def enter_service_scope(ship: Ship) -> None:
    """A foreground console or an older sync parent has not requested priority. Exec once before bootstrap,
    preserving the PID, the installer's parentage and startup token. A failed probe never loops."""
    import sys

    global _scoped_console
    attempted = os.environ.pop(SCOPE_ATTEMPT, None)
    # A CPU-only installer also sets SCOPE_ATTEMPT. Its first sync into this copy needs a new scope.
    placed = os.environ.pop(MEMORY_ATTEMPT, None)
    if attempted:
        _scoped_console = attempted != 'caller'
        if placed:
            return
    # Only a real console script can be re-executed. Never replay a host embedding the console.
    if Path(sys.argv[0]).name != 'qd' or sys.argv[0] not in sys.orig_argv[1:]:
        return
    script = sys.orig_argv.index(sys.argv[0], 1)
    options = sys.orig_argv[1:script]
    if '-c' in options or '-m' in options:
        return
    environment = dict(os.environ)
    scope, reason = _service_placement(ship, environment)
    if reason:
        print(f'qd service: {reason}', file=sys.stderr, flush=True)
    if scope:
        os.execve(scope[0], [*scope, sys.executable, *options, sys.argv[0], '--ship', str(ship.folder), 'service'],
                  environment)


def scoped(ship: Ship, environment: dict[str, str], *, kind: str = 'service',
           run=subprocess.run) -> tuple[list[str], str | None]:
    """The words that start the service in a transient systemd scope of its own, named for the ship, so that a stop of
    the caller's scope (the pane that ran qd sync) leaves it running; or none, and why, where the user's service
    manager cannot be reached. systemd-run --scope execs the command itself, so the pid is the service's.

    ``kind`` names what starts there: 'service', or 'tmux-server' for the ship's own terminal server, whose unit
    (qd-tmux-server-*) the stop's service pattern never matches, or 'lifetime' for a timer. Only the service
    asks for CPU shares and memory protection. The reason names any fallback. ``run`` runs the probe."""
    import re
    import secrets
    import shutil

    program = shutil.which(SCOPE_PROGRAM, path=environment.get('PATH'))
    if program is None:
        return [], f"{SCOPE_PROGRAM} is absent"
    name = re.sub(r'[^A-Za-z0-9_.-]', '_', ship.name)[:64] or 'ship'
    unit = f"qd-{kind}-{name}-{secrets.token_hex(4)}.scope"
    what = 'tmux server' if kind == 'tmux-server' else kind
    words = [program, '--user', '--scope', '--quiet', '--collect', '--expand-environment=no',
             f'--description=qd {what} of {ship.name}']

    def rejected(properties):
        probe_unit = f'qd-probe-{name}-{secrets.token_hex(4)}.scope'
        probe = run([*words, *properties, f'--unit={probe_unit}', '--', 'true'],
                    env=environment, capture_output=True, text=True, timeout=10)
        if probe.returncode:
            return ' '.join(probe.stderr.split())[:160] or f'exit {probe.returncode}'
        return None

    # Prove CPU priority first so a rejected memory request cannot cost the service its shares.
    # Only short probes retry. The real command gets the exact properties of a successful probe.
    properties, warnings = [], []
    try:
        if kind == 'service':
            for prop in (CPU_PROPERTY, MEMORY_PROPERTY):
                if reason := rejected([*properties, prop]):
                    warnings.append(f"{prop.removeprefix('--property=')} unavailable ({reason})")
                else:
                    properties.append(prop)
        if not properties and (reason := rejected([])):
            return [], f"{SCOPE_PROGRAM} --user cannot reach the user's service manager ({reason})"
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
        reason = f"{SCOPE_PROGRAM} --user did not answer ({type(error).__name__})"
        if not properties:
            return [], reason
        warnings.append(f'{MEMORY_LOW} unavailable ({reason})')
    return [*words, *properties, f'--unit={unit}', '--'], ' · '.join(warnings) or None


def recorded_owner(runtime: Path, left: dict[int, str]) -> tuple[int, str] | None:
    """The live service's own owner, by pid and start, when an earlier stop recorded it among ``left``; else None.

    Then that stop was interrupted, or runs beside this one, while the service still lives: a stop run again owes
    it SIGTERM and its grace, as a first stop does, never the kill an earlier stop's leftovers get."""
    if not alive(runtime):
        return None
    pid = holder(runtime)
    if pid is None or pid not in left:
        return None
    from . import shutdown
    start = shutdown.process_start(pid)
    return (pid, start) if start is not None and left[pid] == start else None


class _StopProof(str):
    """The original stop proof, with an optional summary for the down command alone."""

    down_text: str


def stop(runtime: Path) -> str:
    """Signal the lock's owner; confirm its exit, ending its tree if it outlives the grace."""
    from . import shutdown, stop_record

    previous = stop_barrier.read(runtime)
    told: set[int] = set()  # the tmux servers the line already names
    observations = []
    record = stop_record.Record(runtime)
    try:
        line, summary = _stop(runtime, previous, told, observations, record)
    finally:
        if observations:
            shutdown.log_released_owner(runtime, observations[0])
        record.publish()
    words = stop_barrier.spared_words({pid: start for pid, start in (previous or {}).items() if pid not in told})
    proof = line + (f" · {words}" if words else "")
    if summary is None:
        return proof
    result = _StopProof(proof)
    result.down_text = f'{summary}\n{proof}'
    return result


def _stop(runtime: Path, previous: dict[int, str] | None, told: set[int],
          observations: list[dict], record) -> tuple[str, str | None]:
    from . import service_processes, shutdown, write_bound

    def end_tree(known):
        def observe(found):
            known.update(found)
            stop_barrier.retain(runtime, known)
        write_bound.kill(known, observe=observe, spare=service_processes.server)  # never a tmux server's panes

    leftovers_ended = ""
    if previous is not None:
        left = stop_barrier.remaining(previous)
        if left and (live := recorded_owner(runtime, left)) is not None:
            # The earlier stop never finished with the service that still holds the lock. Its own tree and scope
            # take the ordinary path below, SIGTERM and its grace first; only what the earlier stop recorded beyond
            # them, its leftovers, is ended now. A scope that cannot be read ends nothing here: the path below
            # reads it again and refuses as a first stop would.
            owner_pid, owner_start = live
            service = {owner_pid: owner_start}
            try:
                service.update(write_bound.tree(owner_pid, owner_start, spare=service_processes.server))
                service.update(service_processes.capture(owner_pid, owner_start, runtime=runtime).read())
                leftovers = {pid: start for pid, start in left.items() if pid not in service}
            except (OSError, ValueError, IndexError):
                leftovers = {}
            if leftovers:
                end_tree(dict(leftovers))
                if still := stop_barrier.remaining(leftovers):
                    raise ShipError(f"earlier stop's leftovers exit cannot be confirmed: {stop_barrier.names(still)}")
                leftovers_ended = f"an earlier stop's leftovers ended: {stop_barrier.names(leftovers)}"
        elif left:
            bound = None
            for process, began in left.items():
                try:
                    bound = service_processes.capture(process, began, owners=previous)
                    break
                except (OSError, ValueError, IndexError):
                    continue
            if bound is None:
                raise ShipError('earlier service process scope cannot be read; exit cannot be confirmed')
            try:
                previous.update(bound.read())
                stop_barrier.retain(runtime, previous)
            except (OSError, ValueError, IndexError):
                raise ShipError('earlier service process re-read failed; exit cannot be confirmed') from None
            end_tree(previous)
            try:
                previous.update(bound.read())
                stop_barrier.retain(runtime, previous)
            except (OSError, ValueError, IndexError):
                raise ShipError('earlier service process re-read failed; exit cannot be confirmed') from None
            if stop_barrier.remaining(previous):
                raise ShipError(f'earlier service exit cannot be confirmed: {stop_barrier.names(previous)}')
            stop_barrier.require_clear(runtime)
            told.update(bound.servers)
            return (f"service killed · earlier stop's tree confirmed ended: {stop_barrier.names(previous)}"
                    f" · {bound.proof}" + (f" · {bound.spared()}" if bound.servers else "")), None
        else:
            stop_barrier.require_clear(runtime)
    if not alive(runtime):
        remove_heartbeat(runtime)
        return "service was not running", None
    pid = holder(runtime)  # the lock's holder, never a beat: a dead service's beat names a pid that is not the service
    if pid is None:
        if not alive(runtime):  # it ended between the two readings
            remove_heartbeat(runtime)
            return "service was not running", None
        raise ShipError(f"a service holds {lock_path(runtime)} but its holder cannot be read"
                        f" (lock table: {_lock_rows(lock_path(runtime))}); fuser {lock_path(runtime)} names it")
    start = shutdown.process_start(pid)
    identity = dict(pid=pid, start=start)
    if start is None and not shutdown.process_gone(identity):
        raise ShipError(f"service {pid} start cannot be read; exit cannot be confirmed")
    owner = shutdown.owner(runtime, pid)
    if owner is not None and start != owner["start"]:
        owner = None
    known = {pid: start} if start is not None else {}
    try:
        known.update(write_bound.tree(pid, start, spare=service_processes.server))
    except OSError as error:
        raise ShipError(f"service {pid} tree cannot be read ({type(error).__name__}); exit cannot be confirmed") from None
    stop_barrier.retain(runtime, known)
    try:
        process_scope = service_processes.capture(pid, start, runtime=runtime)
    except (OSError, ValueError, IndexError) as error:
        raise ShipError(f'service {pid} process scope cannot be read ({type(error).__name__}); '
                        'exit cannot be confirmed') from None

    def gone(process):
        ended = shutdown.process_gone(process)
        if ended and process == identity:
            record.gone()
        return ended

    def read_scope(gone_by):
        recheck = False
        while True:
            try:
                if not recheck:
                    return process_scope.read()
                found = process_scope.read(recheck=True)
                if time.monotonic() >= gone_by:
                    raise service_processes.Uncertain('service cgroup exit recheck expired')
                return found
            except service_processes.Emptying:
                # A scope can list no members just before its population flag clears. Only a released,
                # ended owner can spend the remainder of its existing exit wait on that transition.
                if gone_by is None or not gone(identity):
                    raise
                remaining = gone_by - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(0.05, remaining))
                if time.monotonic() >= gone_by:
                    raise
                recheck = True

    def reread_processes(gone_by=None):
        try:
            found = read_scope(gone_by)
        except (OSError, ValueError, IndexError) as error:
            raise ShipError(f'service {pid} process re-read failed ({type(error).__name__}); '
                            'exit cannot be confirmed') from None
        known.update(found)
        stop_barrier.retain(runtime, known)
        return found

    reread_processes()  # before the first signal, while the owner still proves its scope
    from . import relaunch_intent

    def lock_held():
        held = locked(runtime)
        if held:
            record.sample()
        else:
            record.free(lock_path(runtime), legacy_lock_path(runtime))
        return held

    term_started = time.monotonic()
    extended = shutdown.inflight(runtime, owner) is not None
    relaunching = bool(relaunch_intent.held_by(runtime, owner))
    for sig, patience, how in ((signal.SIGTERM, shutdown.ORDINARY_GRACE, "stopped"), (signal.SIGKILL, 2.0, "killed")):
        try:
            if sig == signal.SIGKILL:
                reread_processes()
                record.killing()
                end_tree(known)
            else:
                record.prepare(pid, start)
                if not shutdown.process_gone(identity):
                    record.term()
                    os.kill(pid, sig)
                    record.sent = True
        except ProcessLookupError:
            pass
        except OSError as error:
            raise ShipError(f"service {pid} tree could not be ended ({type(error).__name__}); exit cannot be confirmed") from None
        deadline = time.monotonic() + patience
        if sig == signal.SIGTERM and extended:
            deadline = max(deadline, term_started + shutdown.DELIVERY_GRACE)
        if sig == signal.SIGTERM and relaunching:
            deadline = max(deadline, term_started + relaunch_intent.GRACE)
        while time.monotonic() < deadline and lock_held():
            if sig == signal.SIGTERM and shutdown.inflight(runtime, owner) is not None:
                extended = True
                deadline = max(deadline, term_started + shutdown.DELIVERY_GRACE)
            if sig == signal.SIGTERM and not relaunching and relaunch_intent.held_by(runtime, owner):
                relaunching = True  # a relaunch section opened as the signal arrived: it is held as well
                deadline = max(deadline, term_started + relaunch_intent.GRACE)
            time.sleep(0.05)
        if not lock_held():
            # The lock frees as the process closes its files, a moment before the kernel marks it gone: wait for
            # that event itself, within the same bound, so a slow machine is not read as an owner still alive.
            gone_by = time.monotonic() + EXIT_SETTLE
            while time.monotonic() < gone_by and not gone(identity):
                record.sample()
                time.sleep(0.05)
            members = reread_processes(gone_by)  # includes children born during SIGTERM even after their parent ended
            released_alive = how == "stopped" and not gone(identity)
            remaining = any(not gone(dict(pid=child, start=began))
                            for child, began in known.items())
            if remaining or released_alive:
                if released_alive:
                    observations.append(shutdown.released_owner_row(pid, start, members))
                    record.killing()
                try:
                    end_tree(known)
                except OSError as error:
                    raise ShipError(f"service {pid} tree could not be ended ({type(error).__name__}); exit cannot be confirmed") from None
            reread_processes(gone_by)  # a new member after the kill holds the proof too
            unconfirmed = [child for child, began in known.items()
                           if not gone(dict(pid=child, start=began))]
            if unconfirmed or not gone(identity):
                names = ', '.join(map(str, sorted(set(unconfirmed) | {pid})))
                raise ShipError(f"service {pid} exit cannot be confirmed after ending its tree; processes {names}")
            stop_barrier.require_clear(runtime)
            extended = extended or shutdown.inflight(runtime, owner) is not None
            detail = shutdown.annotate(runtime, owner, forced=how == "killed" or remaining or released_alive)
            stopped_beat = read_heartbeat(runtime)
            if stopped_beat is not None and stopped_beat[0] == pid:
                remove_heartbeat(runtime)
            # A relaunch still open when the service ended: released, logged, and on the line for the next service.
            released = relaunch_intent.release(runtime, owner) if owner is not None else []
            told.update(process_scope.servers)
            bound = max(shutdown.DELIVERY_GRACE if extended else shutdown.ORDINARY_GRACE,
                        relaunch_intent.GRACE if relaunching else 0)
            proof = (f"service {how} · pid {pid}"
                    + f" · {process_scope.proof}"
                    + (f" · {leftovers_ended}" if leftovers_ended else "")
                    + (f" · {process_scope.spared()}" if process_scope.servers else "")
                    + (" · it released its lock but did not exit; killed with its tree" if released_alive else "")
                    + (" · its remaining children were killed" if remaining and not released_alive and how == "stopped" else "")
                    + (f" · it did not answer SIGTERM within {bound:g}s" if how == "killed" else "")
                    + (f" · waited {time.monotonic() - term_started:.2f}s for delivery boundary (limit {shutdown.DELIVERY_GRACE:g}s)"
                       if extended else "")
                    + (f" · waited {time.monotonic() - term_started:.2f}s for relaunch boundary (limit {relaunch_intent.GRACE:g}s)"
                       if relaunching and not extended else "")
                    + (f" · waited {time.monotonic() - term_started:.1f}s for the service to end"
                       if how == "stopped" and not extended and not relaunching
                       and time.monotonic() - term_started > shutdown.SLOW_STOP else "")
                    + (f" · relaunch of {', '.join(released)} left unfinished for the next service" if released else "")
                    + (f" · {detail}" if detail else ""))
            # Only a confirmed service exit can carry the summary. Keep the full proof below it.
            summary = None
            if getattr(process_scope, 'used_fallback', False):
                summary = ('service stopped; no private service scope found' if process_scope.no_private
                           else 'could not read the service scope')
            # Death is already confirmed. Only that owner's empty traceback may go; the proof is unchanged.
            try:
                from . import stop_trace
                stop_trace.discard_empty(runtime, owner)
            except Exception:
                pass
            return proof, summary
    raise ShipError(f"service {pid} still holds {lock_path(runtime)} after SIGKILL")


_printed: list = []  # answers this process read: (file, identity, text), removed only once seen in its output


def answers_printed(document: str) -> None:
    """Remove each answer this process read only if its text is in the document printed in full, as text or as
    JSON, and only while its name still holds the very file read. Any other answer is kept."""
    while _printed:
        answer, identity, text = _printed.pop(0)
        if text not in document and json.dumps(text, ensure_ascii=False)[1:-1] not in document:
            continue  # not shown in this output: kept, and listed by qd status while it is recent
        try:
            request_answers.remove_if_same(answer, identity)
        except OSError:
            pass  # kept


def _answered(answer: Path, path: Path, name: str, *, final: bool):
    from . import request_queue
    read = request_answers.read(answer)
    if read is None or (read.problem and not final):
        return None  # none yet, or not yet readable: keep waiting until the last look
    if read.problem:
        return request_answers.unreadable(name, read.problem)
    _printed.append((answer, read.identity, read.text))
    request_queue.acknowledged(path)  # as before: the request's own state, never its answer
    return read.text


def unanswered(name: str, kind: str, late, row: str | None, hint: str | None = None) -> str:
    """What the caller knows when qd stops waiting: never what the service will decide."""
    from . import request_queue
    words = [f"qd stopped waiting for request {name} after {ANSWER_SECONDS:.0f}s, so its result is unknown.",
             "It may already be running, or may still be applied, held, refused or replaced.",
             "Check whether it took effect before asking again.",
             "qd status may help, but it does not show every result.",
             "After a service failure, it may never get a recorded answer."]
    if late:
        words.append(f"The service last checked in {int(late)}s ago.")
    words.append("If its answer file remains, qd status may show the request id and age for up to an hour, "
                 "without its answer.")
    if kind == 'press':
        words.append(f"Do not repeat an uncertain press. Check qd watch --press {name}")
    if kind in request_queue.SEAT_KINDS and row:
        words += ["While it is queued, qd status shows it.", f"Now: {row.rstrip('.')}."]
    return ' '.join(words) + (f'\ncancel: {hint}' if hint else '')


def request_counted(runtime: Path, data: dict, context: dict, *, join_only: str | None = None, direct: bool = False,
                    wait: float | None = None) -> str:
    """A counted fresh start, by the service alone: file it, or find the same act already filed (request_queue.
    file_counted), and wait for its answer. With the service down nothing is filed; an attempt already on file is
    only named, read only. Every answer that is not the act's own names the attempt, and qd fresh SEAT --outcome
    reads it later: the lookup grants nothing.

    ``direct``: the caller found the seat idle, where qd fresh's contract is the act's own: a start returns its proof,
    a refusal raises end_proof.Held (nothing was ended), and a failure, an unknown outcome or an unanswered wait raises
    ShipError. The same classification holds for the answer read at once, the answer a joined waiter reads, and the
    outcome the service saved where another waiter consumed the answer. Otherwise the seat was working and the
    answer is returned as the queued request's always was. ``wait``: seconds to wait, ANSWER_SECONDS by default."""
    from . import refresh_attempts, request_queue
    seat = data['seat']
    want = (seat, context.get('counted_request'), context.get('expected_handoff'), context.get('origin'))
    if not alive(runtime):
        known = [entry for entry in refresh_attempts.lookup(runtime, seat) if refresh_attempts.target(entry) == want]
        named = ''.join(f'\n{refresh_attempts.line(entry)}' for entry in known)
        raise ShipError(f'service down; qd up restarts it; nothing filed{named}')
    state, found = request_queue.file_counted(runtime, data, context, join_only=join_only)
    if state == 'settled':
        return _counted_saved(seat, found, direct, (
            f'{seat}: this counted fresh start already ended; nothing filed.\n{refresh_attempts.line(found)}\n'
            f'qd fresh {seat} --outcome {found["attempt"]} reads it again.'))
    name = found
    path = runtime / 'requests' / f'{name}.json'
    answer = path.with_suffix('.done')
    joined = (f'{seat}: attempt {name}, already filed for this counted fresh start, is the one waited on.\n'
              if state == 'pending' else '')

    def recorded():
        try:
            record = refresh_attempts._existing(runtime, seat, name)
        except (OSError, ValueError, ShipError):
            return None
        return record if record is not None and record['phase'] in refresh_attempts.SETTLED else None

    def answered(proof):
        request_queue.act_timing(path, 'relaunch', 'observed')
        return _counted_answer(seat, context.get('counted_request'), joined, proof, direct)

    deadline = time.monotonic() + (ANSWER_SECONDS if wait is None else wait)
    while time.monotonic() < deadline:
        if (proof := _answered(answer, path, name, final=False)) is not None:
            return answered(proof)
        if (record := recorded()) is not None and not answer.exists():
            # Another waiter consumed the answer: the outcome the service saved before answering stands.
            return _counted_saved(seat, record, direct, f'{joined}{seat}: {refresh_attempts.line(record)}')
        time.sleep(0.1)
    # The queue's reading is taken before the last look at the answer, so a request answered meanwhile is read as
    # answered, never described as still waiting.
    row = hint = None
    try:
        reading = request_queue.view(path)
        row = request_queue.describe(reading, cancel=False)
        hint = request_queue.cancel_hint(reading)
    except (OSError, ValueError, TypeError, KeyError, ShipError):
        row = hint = None  # gone or unreadable: the general words and the attempt's lookup stand alone
    late = stale(runtime)
    if (proof := _answered(answer, path, name, final=True)) is not None:
        return answered(proof)
    if (record := recorded()) is not None:
        return _counted_saved(seat, record, direct, f'{joined}{seat}: {refresh_attempts.line(record)}')
    request_queue.act_timing(path, 'relaunch', 'timeout')
    words = (joined + unanswered(name, 'relaunch', late, row, hint)
             + f'\nattempt: {name}; qd fresh {seat} --outcome {name} reads its outcome')
    if direct:
        raise ShipError(words)
    return words


def _counted_answer(seat, counted_request, joined, proof, direct):
    """The service's answer as qd fresh returns or raises it (request_counted's ``direct``)."""
    if not direct:
        return joined + proof
    from . import end_proof, refresh_attempts
    phase, _ = refresh_attempts.classify(proof, seat=seat, counted_request=counted_request, was_started=True)
    if phase == 'done':
        return joined + proof
    # The act's own refusal, as it raised it: less only the prefix the service adds to a refusal already worded as one.
    text = joined + (proof[len('refused: '):] if proof.startswith('refused: refused: ') else proof)
    raise end_proof.Held(text) if phase == 'refused' else ShipError(text)


def _counted_saved(seat, record, direct, text):
    """A saved outcome as qd fresh returns or raises it, by its phase: the same classification as _counted_answer."""
    if not direct or record['phase'] == 'done':
        return text
    from . import end_proof
    raise end_proof.Held(text) if record['phase'] == 'refused' else ShipError(text)


def request(runtime: Path, kind: str, **data) -> str:
    """File a request and wait for the service's answer; refuse when no service owns the ship."""
    if not alive(runtime):
        raise ShipError("service down; qd up restarts it")
    from . import request_queue
    if kind == 'select':
        from . import selection_outcome
        name = None  # reserve against the complete retained history at enqueue
    else:
        name = base = request_queue.request_name(kind, datetime.now())
        # A later request in the same second must not take an answer still waiting to be printed.
        while any(os.path.lexists(runtime / 'requests' / f'{name}{suffix}') for suffix in ('.json', '.done', '.claimed')):
            name = f'{base}-{int(name.rpartition("-")[2]) + 1 if name != base else 2}'
    path = request_queue.enqueue(runtime, kind, data, name=name)
    folder, name = path.parent, path.stem
    answer = folder / f"{name}.done"
    from .handoff_refresh import ASKER_SECONDS  # a refresh's window and its act: longer than any other answer
    deadline = time.monotonic() + (ASKER_SECONDS if kind == 'refresh' else ANSWER_SECONDS)
    while time.monotonic() < deadline:
        if (proof := _answered(answer, path, name, final=False)) is not None:
            request_queue.act_timing(path, kind, 'observed')
            return proof
        if kind == 'select':
            try:
                meta = request_queue.metadata(path)
                waiting = meta.get('waiting')
                if (isinstance(waiting, dict) and isinstance(waiting.get('reason'), str)
                        and waiting['reason'].strip() and waiting['reason'].isprintable()
                        and request_queue.claimed(path) is False):
                    # Whatever the service recorded first, an idle proof or another hold: the asker reads it now.
                    row = request_queue.view(path)
                    if row['reason'] != waiting['reason']:
                        raise ValueError('the reason changed while it was read')
                    hint = request_queue.cancel_hint(row)
                    return (f"recorded: {data['seat']} waits: {row['reason']} (request {name}); its result is "
                            "unknown: it may still move, stay held, be refused or be replaced by a later request; "
                            f"while it waits, qd status and qd watch {data['seat']} show its recorded reason; "
                            f"{selection_outcome.command(data['seat'], name)} reads its outcome; "
                            "check whether it took effect before asking again" + (f'\ncancel: {hint}' if hint else ''))
            except (OSError, ValueError, TypeError, KeyError, ShipError):
                pass  # the service's final answer or ordinary pending reading will say what is known
        time.sleep(0.1)
    late = stale(runtime)
    if (proof := _answered(answer, path, name, final=True)) is not None:
        request_queue.act_timing(path, kind, 'observed')
        return proof
    request_queue.act_timing(path, kind, 'timeout')
    row = hint = None
    if kind in request_queue.SEAT_KINDS:
        try:
            reading = request_queue.view(path)
            row = request_queue.describe(reading, cancel=False)
            hint = request_queue.cancel_hint(reading)
        except (OSError, ValueError, TypeError, KeyError, ShipError):
            row = None  # gone or unreadable: the general words stand alone
    words = unanswered(name, kind, late, row, hint)
    if kind == 'select':
        words += f"\n{selection_outcome.command(data['seat'], name)} reads this request's outcome"
    return words
