"""Service-local stop at a durable delivery boundary; all state is runtime-only."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import signal
import stat
import threading
import time
import uuid

from . import durable
from .procstat import EXITED

BEFORE_PASTE = "prepared-before-paste-v1"
DELIVERY_GRACE = 30.0
# How long a stop waits for the service to end after SIGTERM: a SAFETY STOP far above any stall, the same bound as a
# delivery's. The service answers at once (Stop.signal), but on a busy machine its unwinding, or the stop's own
# reading, can take seconds; a 3-second bound read that as no answer and killed a service that was ending. A truly
# hung service is still killed, at this bound. Every stop waits on it: qd down, sync, restart and the drills.
ORDINARY_GRACE = DELIVERY_GRACE
SLOW_STOP = 3.0  # past this the stop's line says how long it waited, so a slow stop stays visible
MAX_JOURNAL_BYTES = 8 * 1024 * 1024
_controller = None
_clock = time.monotonic_ns  # the stop observations' one clock; a test injects its own
LONG_DEFERRAL_NS = int(DELIVERY_GRACE * 1e9)  # a held stop past the grace would be killed: said when its section ends
# Stop observations use fixed labels, numbers and canonical queue identifiers. No seat, message or path is written.
SIGNALLED, RELEASED, UNWOUND, LONG_DEFERRAL = 'stop-signal', 'stop-released', 'stop-unwound', 'stop-deferral-long'
OWNER_STILL_LIVE = 'stop-owner-still-live'
DEFERRALS = frozenset({'delivery', 'relaunch', 'delivery+relaunch'})
# A received stop whose direct exit was declined names the one gate that declined it, by a fixed word, on one row of
# its own (log_refused), even if a recorded refusal permits exit. Check completeness (Service.run) before the
# exit's own gates (exit_after_callbacks). Use 'unknown' only where no word can be named.
EXIT_REFUSED = 'stop-exit-refused'
INCOMPLETE_WORDS = ('not-received', 'deferred', 'observations', 'accounting', 'ledger', 'status-reader', 'sample',
                    'store', 'usage-poll', 'journals')
EXIT_WORDS = ('platform', 'status', 'threads', 'thread-exit-hooks', 'log-flush', 'callback', 'hook-changed', 'flush',
              'native-flush', 'lock-close')
REFUSAL_WORDS = frozenset((*INCOMPLETE_WORDS, *EXIT_WORDS, 'unknown'))


CHANNEL_ROWS = 64  # rows waiting for the writer; past this a row is dropped and counted, never waited for
FLUSH_SECONDS = 0.1  # the most the end of unwinding gives the writer; a stalled sink is left behind
_FLUSH, _CLOSE = 'flush', 'close'
_wait = threading.Event.wait  # the drain's one wait, bounded by its caller; a test injects its own


def _append(path: Path, data: bytes) -> None:
    """The observation writer's one write, in its own thread only."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        if os.write(fd, data) != len(data):
            raise OSError("incomplete stop observation")
    finally:
        os.close(fd)


class _Observations:
    """The stop's rows, handed off: the stop puts a finished row of numbers (SimpleQueue.put_nowait, which a signal
    handler may call) and a daemon thread of its own formats and appends it. Only that thread touches the file, so a
    sink that stalls or fails delays or loses rows, never the stop. The channel holds CHANNEL_ROWS; a row past that is
    dropped, and the next row written says how many were (dropped_before)."""

    def __init__(self, path: Path):
        self.path, self.rows, self.dropped = path, queue.SimpleQueue(), 0
        self.lost = False
        self.thread = threading.Thread(target=self._write, name='service-stop-observations', daemon=True)
        self.thread.start()

    def put(self, row: dict) -> None:
        if self.rows.qsize() >= CHANNEL_ROWS:
            self.dropped += 1
            self.lost = True
            return
        row['dropped_before'], self.dropped = self.dropped, 0
        self.rows.put_nowait(row)

    def flush(self, seconds: float, *, close: bool = False) -> bool:
        """For close, also prove all rows were written and the writer ended within the same bound."""
        deadline = time.monotonic() + seconds
        reached = threading.Event()
        self.rows.put_nowait((_CLOSE if close else _FLUSH, reached))
        drained = _wait(reached, seconds)
        if not close or not drained:
            return drained
        self.thread.join(timeout=max(0.0, deadline - time.monotonic()))
        return not self.thread.is_alive() and not self.lost

    def _write(self) -> None:
        while True:
            row = self.rows.get()
            if isinstance(row, tuple):
                row[1].set()
                if row[0] == _CLOSE:
                    return
                continue
            try:
                wall = row.pop('wall_ns')
                at = datetime.fromtimestamp(wall / 1e9).astimezone().isoformat(timespec='milliseconds')
                _append(self.path, (json.dumps({'at': at, **row}) + '\n').encode())
            except Exception:
                self.lost = True  # the next row is still tried


def released_owner_row(pid, start, members):
    from .service_processes import released_owner_observation

    wall_ns = time.time_ns()
    return dict(event=OWNER_STILL_LIVE, pid=pid, start=start, wall_ns=wall_ns,
                **released_owner_observation(pid, start, members))


def log_refused(runtime, pid, start, stop_ns, gate, journals=None, deferrals=()) -> bool:
    """Write the first refusal once, while locked. Only a proved drain permits exit after refusal."""
    word = gate if gate in REFUSAL_WORDS else 'unknown'
    try:
        from . import stop_record
        row = dict(wall_ns=time.time_ns(), event=EXIT_REFUSED, pid=pid, start=start,
                   stop_ns=stop_ns, gate=word, leader=stop_record.leader(pid, start),
                   deferrals=sorted(DEFERRALS.intersection(deferrals)),
                   journals=vars(journals) if journals is not None else None)
        observations = _Observations(runtime / 'log' / 'service.jsonl')
        observations.put(row)
        return observations.flush(FLUSH_SECONDS, close=True) is True
    except Exception:
        return False


def log_released_owner(runtime, row):
    """Write the stopper's observation after the stop has finished, through the usual bounded sink."""
    try:
        observations = _Observations(runtime / 'log' / 'service.jsonl')
        observations.put(row)
        observations.flush(FLUSH_SECONDS, close=True)
    except Exception:
        pass  # observation failure cannot change the stop result


def _deferral(delivering: bool, relaunching: bool) -> str:
    return ('delivery+relaunch' if delivering and relaunching else 'delivery' if delivering
            else 'relaunch' if relaunching else 'none')


def process_start(pid: int) -> str | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return fields[19] if fields[0] not in EXITED else None
    except (OSError, IndexError, UnicodeError):
        return None


def process_gone(expected: dict) -> bool:
    """An unreadable identity is unknown; without a start, only an exited or absent pid proves gone."""
    try:
        fields = Path(f"/proc/{expected['pid']}/stat").read_text().rsplit(")", 1)[1].split()
        return fields[0] in EXITED or (expected["start"] is not None and fields[19] != expected["start"])
    except (FileNotFoundError, ProcessLookupError):
        return True  # absent, or reaped between the file's open and its read (ESRCH): gone either way
    except (OSError, IndexError, UnicodeError):
        return False


def pointer_path(runtime: Path) -> Path:
    return runtime / "service.delivery"


@dataclass(frozen=True)
class Journals:
    delivery: str
    claim: str
    request: str | None = None

    @property
    def clear(self):
        return self.delivery == self.claim == 'clear'

    @property
    def known(self):
        return {self.delivery, self.claim} <= {'clear', 'present'}


def _canonical_id(name: str) -> bool:
    """Recognize the queue's fixed forms. Never echo a free-form component such as a seat name."""
    from .request_queue import INTERACTIVE, SEAT_KINDS
    if re.fullmatch(r'[0-9a-f]{32}', name):
        return True
    clock = r'(?:[01][0-9]|2[0-3])[0-5][0-9][0-5][0-9]-'
    if re.fullmatch(clock + r'refresh-(?:[0-9a-f]{4}|[0-9a-f]{6})', name):
        return True
    # Ordinary requests end in a PID, counted relaunches add a nonce. Both can have a collision suffix.
    match = re.fullmatch(clock + r'([a-z-]+)-[1-9][0-9]{0,6}(-[0-9a-f]{8})?(?:-(?:[2-9]|[1-9][0-9]{1,6}))?', name)
    if not match:
        return False
    word, counted = match.groups()
    kinds = (SEAT_KINDS - INTERACTIVE) | {'fresh-ready', 'resend', 'service-sample', 'profile-status',
                                         'release-unfreeze', 'release-supersede'}
    return word in kinds and (not counted or word == 'relaunch')


def probe_journals(runtime: Path) -> Journals:
    """Read both gates. Identify the first claim without opening either journal or logging arbitrary names."""
    try:
        delivery = 'present' if stat.S_ISREG(pointer_path(runtime).lstat().st_mode) else 'unknown'
    except FileNotFoundError:
        delivery = 'clear'
    except OSError:
        delivery = 'unreadable'
    folder = runtime / 'requests'
    try:
        mode = folder.lstat().st_mode
    except FileNotFoundError:
        return Journals(delivery, 'clear')
    except OSError:
        return Journals(delivery, 'unreadable')
    if not stat.S_ISDIR(mode):
        return Journals(delivery, 'unknown')
    try:
        with os.scandir(folder) as requests:
            for row in requests:
                if row.name.endswith('.claimed'):
                    identifier = row.name.removesuffix('.claimed')
                    valid = _canonical_id(identifier)
                    regular = stat.S_ISREG(row.stat(follow_symlinks=False).st_mode)
                    return Journals(delivery, 'present' if valid and regular else 'unknown',
                                    identifier if valid else None)
    except OSError:
        return Journals(delivery, 'unreadable')
    return Journals(delivery, 'clear')


class CleanServiceExit(SystemExit):
    """The standalone service unwound with its service-owned writers closed. It carries the service's own lock release
    (Service.release_locks), the direct exit's literal last act, and its refusal row (Service.exit_refused)."""

    def __init__(self, code=None, *, release=None, refused=None):
        super().__init__(code)
        self.release, self.refused = release, refused


def _flush_log_handlers() -> None:
    """Flush every open logging handler, raising on any failure: logging.shutdown, an exit callback, swallows a
    handler's OSError and ValueError, so its run alone proves nothing. Nothing where logging was never imported."""
    import sys
    logging = sys.modules.get('logging')
    if logging is None:
        return
    for reference in reversed(list(getattr(logging, '_handlerList', ()))):
        handler = reference()
        if handler is None:
            continue
        handler.acquire()
        try:
            handler.flush()
        finally:
            handler.release()


def exit_after_callbacks(status, *, release=None) -> str:
    """End the process with os._exit(STATUS) after the last Python callback, every flush and RELEASE (the service's
    locks, legacy then primary, each closed once); or return the fixed word of the gate that declined (EXIT_WORDS,
    'unknown' for an exception no gate names), for normal finalization. Every gate is tried before RELEASE, so a lock
    is closed only on the way to the exit, and a close that raises declines it ('lock-close'), never tried again.

    What os._exit skips, and why nothing of it is needed: Python exit callbacks run here, once (atexit, which also
    runs logging.shutdown and weakref.finalize, TemporaryDirectory's cleanup among them), after the logging handlers
    are flushed explicitly; a pending threading exit hook (concurrent.futures' executor) declines; with the main thread
    alone, threading's own shutdown has nothing to join; no service state relies on an object's finalizer, a module's
    teardown or a cache's deletion (docs/design/door.md)."""
    import atexit
    import ctypes
    import sys

    if sys.implementation.name != 'cpython' or sys.platform != 'linux' or not hasattr(atexit, '_run_exitfuncs'):
        return 'platform'
    if type(status) is not int or not 0 <= status <= 255:
        return 'status'
    if threading.enumerate() != [threading.main_thread()]:
        return 'threads'
    if getattr(threading, '_threading_atexits', None) != []:
        return 'thread-exit-hooks'
    try:
        _flush_log_handlers()
    except Exception:
        return 'log-flush'

    failed = False
    old_hook = sys.unraisablehook

    def note_failure(error):
        nonlocal failed
        failed = True
        old_hook(error)

    try:
        # CPython drains and clears the Python callbacks, including on callback error. If a later flush
        # fails, normal interpreter shutdown sees the already-drained list and does not run them twice.
        sys.unraisablehook = note_failure
        try:
            atexit._run_exitfuncs()
        finally:
            hook_unchanged = sys.unraisablehook is note_failure
            if hook_unchanged:
                sys.unraisablehook = old_hook
        if failed:
            return 'callback'
        if not hook_unchanged:
            return 'hook-changed'
        if threading.enumerate() != [threading.main_thread()]:
            return 'threads'
        if threading._threading_atexits:
            return 'thread-exit-hooks'
        try:
            for stream in (sys.stdout, sys.stderr):
                if stream is not None:
                    stream.flush()
        except Exception:
            return 'flush'
        # Interpreter teardown flushes Python streams and libc exit flushes any native stdio.
        fflush = ctypes.CDLL(None).fflush
        fflush.argtypes = (ctypes.c_void_p,)
        if fflush(None) != 0:
            return 'native-flush'
        if release is not None:
            try:
                release()  # the literal last acts: the earlier place's lock, then the service lock
            except Exception:
                return 'lock-close'
    except Exception:
        return 'unknown'
    os._exit(status)


def _read(path: Path, limit: int):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                return None
            raw = os.read(fd, limit + 1)
            return json.loads(raw), info
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return None


def owner(runtime: Path, pid: int | None = None) -> dict | None:
    from .servicectl import lock_path
    read = _read(lock_path(runtime), 4096)
    if read is None:
        return None
    data, info = read
    if (not isinstance(data, dict) or data.get("version") != 1 or type(data.get("pid")) is not int
            or data["pid"] <= 0 or pid is not None and data["pid"] != pid
            or not isinstance(data.get("start"), str) or not data["start"]
            or not isinstance(data.get("token"), str) or not data["token"]
            or data.get("device") != info.st_dev or data.get("inode") != info.st_ino):
        return None
    return data


def journal_kind(runtime: Path, path: Path) -> str | None:
    try:
        parts = path.relative_to(runtime).parts
    except ValueError:
        return None
    if '..' in parts:
        return None
    if len(parts) == 4 and parts[:2] == ('post', 'pending'):
        return 'pending'
    if len(parts) == 3 and parts[:2] == ('post', 'attempts'):
        return 'attempt'
    if len(parts) == 3 and parts[0] == 'trusted' and parts[2] == 'human-wake.json':  # trusted_files
        return 'human wake'
    return None


def wake_token(data: dict) -> str:
    # Bind the reservation's immutable identity, not its evolving receipt/phase.
    fields = {key: data[key] for key in
              ('format', 'seat', 'identity', 'at', 'since', 'payload', 'attempts', 'generation')}
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def _journal_location(runtime: Path, path: Path) -> str:
    try:
        relative = path.relative_to(runtime)
        if journal_kind(runtime, path) is None:
            return 'unreadable'
        current = runtime
        if current.is_symlink():
            return 'unreadable'
        for index, part in enumerate(relative.parts):
            current /= part
            try:
                info = current.lstat()
            except FileNotFoundError:
                return 'missing leaf' if index == len(relative.parts) - 1 else 'missing parent'
            if stat.S_ISLNK(info.st_mode):
                return 'unreadable'
            if index < len(relative.parts) - 1 and not stat.S_ISDIR(info.st_mode):
                return 'unreadable'
        return 'regular' if stat.S_ISREG(info.st_mode) else 'unreadable'
    except (OSError, ValueError):
        return 'unreadable'


def confined(runtime: Path, path: Path, *, missing=False) -> bool:
    location = _journal_location(runtime, path)
    return location == 'regular' or missing and location == 'missing leaf'


def _pointer_data(runtime: Path) -> dict | None:
    read = _read(pointer_path(runtime), 4096)
    if read is None:
        return None
    data, _ = read
    if (not isinstance(data, dict) or data.get("version") != 1
            or not isinstance(data.get("token"), str) or not data["token"]
            or type(data.get("before_paste")) is not bool or not isinstance(data.get("journal"), str)):
        return None
    relative = Path(data["journal"])
    if relative.is_absolute() or data.get('kind', 'pending') != journal_kind(runtime, runtime / relative):
        return None
    if data.get('kind') == 'attempt' and not data['before_paste']:
        return None
    return data


def inflight(runtime: Path, expected: dict | None) -> dict | None:
    if expected is None or (data := _pointer_data(runtime)) is None or data.get("owner") != expected:
        return None
    return data if confined(runtime, runtime / data["journal"]) else None


def never_pasted(data: dict) -> bool:
    return (data.get("paste_boundary") == BEFORE_PASTE and data.get("phase") == "prepared"
            and data.get("shown") is None and not data.get("paste_clear") and not data.get("recovery"))


_JOURNAL_STOP_REASONS = {
    'read': "delivery journal unreadable or too large for bounded stop annotation; left unchanged",
    'attempt': "delivery attempt unreadable; left unchanged",
    'shape': "delivery journal identity unknown; left unchanged",
    'identity': "delivery journal identity unknown; left unchanged",
    'boundary': "delivery journal boundary unknown; left unchanged",
}


def _journal_check(path: Path, pointer: dict, expected: dict) -> tuple[dict | None, str | None]:
    """Read and validate the saved delivery evidence without annotating it."""
    read = _read(path, MAX_JOURNAL_BYTES)
    if read is None:
        return None, 'read'
    journal, _ = read
    if pointer.get('kind') == 'attempt':
        from .post import Attempt
        try:
            Attempt(**journal, path=path)
        except (TypeError, ValueError):
            return None, 'attempt'
        return journal, None
    if not isinstance(journal, dict):
        return None, 'shape'
    from .pending import validate

    try:
        if pointer.get('kind') == 'human wake':
            from .human_wake import validate as validate_wake
            validate_wake(journal, path.parent.name)
            matched = wake_token(journal) == pointer['token']
        else:
            validate(journal, path.parent.name)
            matched = journal.get('service_owner') == expected and journal.get('delivery_token') == pointer['token']
        if not matched:
            return None, 'identity'
    except (ValueError, TypeError, KeyError):
        return None, 'boundary'
    return journal, None


def _service_unowned(runtime: Path) -> bool:
    from . import lock_holders, servicectl

    locks = (servicectl.lock_path(runtime), servicectl.legacy_lock_path(runtime))
    return all((reading := lock_holders.reading(path)) is not None and reading[0] is not True for path in locks)


def _startup_problem(runtime: Path) -> str | None:
    expected = owner(runtime)
    if expected is None:
        return 'unknown service owner stamp'
    if not process_gone(expected):
        return None
    pointer = _pointer_data(runtime)
    if pointer is None:
        return 'unreadable delivery pointer'
    if pointer.get('owner') != expected:
        return 'saved delivery identity mismatch'
    path = runtime / pointer['journal']
    location = _journal_location(runtime, path)
    if location in ('missing leaf', 'missing parent'):
        return 'displaced delivery journal'
    if location != 'regular':
        return 'unreadable delivery journal'
    _, problem = _journal_check(path, pointer, expected)
    if problem is not None:
        return 'saved delivery identity mismatch' if problem == 'identity' else 'unreadable delivery journal'
    return None


def finish_would_resolve(runtime: Path) -> bool:
    """Whether ``finish`` would clear the pointer. Read only: it never calls ``finish`` and writes nothing.

    The same predicates ``finish`` uses before it mutates. A true result is a pointer a start clears; the
    delivery-boundary act refuses it.
    """
    if not pointer_path(runtime).exists():
        return False
    expected = owner(runtime)
    if expected is None or not process_gone(expected):
        return False
    data = inflight(runtime, expected)
    if data is None:
        return False
    _, problem = _journal_check(runtime / data['journal'], data, expected)
    return problem is None


def _pointer_stamp(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns


def startup_diagnosis(runtime: Path) -> str | None:
    """One fixed status line for unresolved startup evidence. Never takes a service lock."""
    pointer = pointer_path(runtime)
    stamp = _pointer_stamp(pointer)
    if stamp is None or not _service_unowned(runtime):
        return None
    try:
        problem = _startup_problem(runtime)
    except (OverflowError, RecursionError):
        problem = 'unreadable delivery evidence'
    if problem is not None and _service_unowned(runtime) and _pointer_stamp(pointer) == stamp:
        return f'startup held by service.delivery: {problem}'
    return None


def finish(runtime: Path, expected: dict | None, *, forced: bool | None) -> str:
    """Called only with the original lock held nonblocking after its service is gone."""
    if not pointer_path(runtime).exists():
        return ""
    if (expected is None or owner(runtime) != expected
            or not process_gone(expected)):
        return "delivery owner unknown or still alive; journal left unchanged"
    data = inflight(runtime, expected)
    if data is None:
        return "delivery boundary unknown; journal left unchanged"
    path = runtime / data["journal"]
    journal, problem = _journal_check(path, data, expected)
    if problem is not None:
        return _JOURNAL_STOP_REASONS[problem]
    if data.get('kind') == 'attempt':
        # This grants stop grace, never a delivery receipt or permission to resend.
        # A process crash here leaves the ordinary unjournaled-attempt rules in charge.
        pointer_path(runtime).unlink()
        return "delivery stopped before journal; attempt retained for receipt reconciliation"
    wake = data.get('kind') == 'human wake'
    from .pending import Proof

    phase = journal["phase"]
    fields = {}
    if wake and phase == 'prepared':
        # The wake owns its reservation and already proves prepared means unsent.
        # Keep it byte-for-byte for the wake's existing next-pass settlement.
        pointer_path(runtime).unlink()
        return "human wake stopped before paste; reservation unchanged and unsent"
    if never_pasted(journal):
        fields.update(phase="cancelled", resolution="service stopped before paste; never typed")
        detail = "delivery cancelled before paste"
    elif phase in ("submitted", "queued", "delivered", "cancelled", "withheld"):
        detail = f"delivery reached {phase}"
    else:
        detail = f"delivery {'cut' if forced else 'unresolved'} at {phase}; outcome uncertain; never resent"
    fields["service_stop"] = dict(kind="interrupted" if forced is None else "forced" if forced else "stopped", phase=phase,
                                  at=datetime.now(timezone.utc).isoformat(), detail=detail)
    if not confined(runtime, path):
        return "delivery journal path changed; left unchanged"
    Proof(path, journal).save(**fields)
    pointer_path(runtime).unlink()
    return detail


def annotate(runtime: Path, expected: dict | None, *, forced: bool) -> str:
    """One nonblocking claim of the original inode; never wait for a new owner."""
    if expected is None:
        return "delivery owner unknown; journal left unchanged" if pointer_path(runtime).exists() else ""
    try:
        from .servicectl import lock_path
        fd = os.open(lock_path(runtime), os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (expected["device"], expected["inode"]):
                return "delivery lock identity changed; journal left unchanged"
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return "delivery lock has another owner; journal left unchanged"
            detail = finish(runtime, expected, forced=forced)
            if owner(runtime) == expected and process_gone(expected):
                from .servicectl import read_heartbeat, remove_heartbeat
                beat = read_heartbeat(runtime)
                if beat is not None and beat[0] == expected["pid"]:
                    remove_heartbeat(runtime)
            return detail
        finally:
            os.close(fd)
    except OSError:
        return "delivery stop annotation unavailable; journal left unchanged"


class Stop:
    """The service's stop: SIGTERM ends it at once, or, inside a delivery or relaunch section, when that section ends.

    Once it observes into a log (``observe``), it also says when and where a stop met the service, without changing
    the stop: at SIGTERM the handler records the duty the main loop last stamped and its age, which deferral holds
    the stop and for how long; the end of a deferral that held a stop is recorded; and Service.run records the end of
    its unwinding (``unwound``). A deferral held past the grace is recorded when it ends, whether or not a stop came.
    Every row carries the pid, the process start and the stop's own monotonic stamp, in numbers and fixed labels.

    Recording is a hand-off, never a write (_Observations): the stop puts the row in memory and a thread of its own
    writes it, so neither the handler nor the unwinding waits for the file. At the very end of unwinding the writer
    gets at most FLUSH_SECONDS; the process does not wait longer. So a row can be lost (a full channel, a stalled or
    failing sink, a process ended first), and a stop with no unwinding row has an UNPROVED completion, not a missing
    one."""

    def __init__(self, runtime: Path, lock=None, *, log_path: Path | None = None):
        self.runtime, self.pid, self.lock = runtime, os.getpid(), lock
        self.log_path, self.observations = None, None
        self.requested = False
        self._delivering = False
        self._relaunching = False  # inside a relaunch section (relaunch_intent.section): held like a delivery
        self.owner = None
        self.duty, self.duty_ns = None, None  # the main loop's last stamp (note_duty), a fixed label
        self.stop_ns = None  # the first SIGTERM's monotonic stamp: the stop's identity in every line
        self.observations_closed = False
        self.stop_deferred = False  # history: a received stop met a deferral (never cleared)
        self.deferrals = set()  # each deferral a received stop met ('delivery', 'relaunch', 'delivery+relaunch')
        self.relaunch_settled = False  # the relaunch section that held it ended done, its intent proved gone
        self.held_ns = None  # when the current deferral began holding, None while nothing holds
        self.observe(log_path)

    def observe(self, log_path: Path | None) -> None:
        """Record into ``log_path`` from now on, through a writer thread of its own; None records nothing. Optional:
        a writer that cannot start (Thread.start's RuntimeError, or any other failure) leaves the stop with none, and
        the service starts and stops exactly as without it."""
        if log_path is None or self.observations is not None:
            return
        try:
            observations = _Observations(log_path)
        except Exception:
            return  # no writer: nothing is recorded, and nothing else changes
        self.log_path, self.observations = log_path, observations

    @property
    def delivering(self) -> bool:
        return self._delivering

    @delivering.setter
    def delivering(self, value: bool) -> None:
        self._hold(bool(value), self._relaunching, 'delivering')

    @property
    def relaunching(self) -> bool:
        return self._relaunching

    @relaunching.setter
    def relaunching(self, value: bool) -> None:
        self._hold(self._delivering, bool(value), 'relaunching')

    def _hold(self, delivering: bool, relaunching: bool, which: str) -> None:
        """Set the flags; note when a deferral starts holding and, at its end, how long it held."""
        was = _deferral(self._delivering, self._relaunching)
        now = _clock()
        held_ns = self.held_ns
        self._delivering, self._relaunching = delivering, relaunching
        if was == 'none' and (delivering or relaunching):
            self.held_ns = now
        elif was != 'none' and not (delivering or relaunching):
            self.held_ns = None
            held = now - held_ns if held_ns is not None else None
            if held is not None and held > LONG_DEFERRAL_NS:
                self._observe(LONG_DEFERRAL, deferral=was, held_ms=held // 10**6)
            if self.requested:
                self._observe(RELEASED, deferral=was, held_ms=None if held is None else held // 10**6,
                              since_signal_ms=self._since_stop(now))

    def note_duty(self, duty: str) -> None:
        self.duty, self.duty_ns = duty, _clock()

    def _since_stop(self, now: int) -> int | None:
        return None if self.stop_ns is None else (now - self.stop_ns) // 10**6

    def _observe(self, event: str, **fields) -> None:
        """A row handed to the writer: numbers only, built and put in memory, never written here."""
        if self.observations is None:
            return
        try:
            self.observations.put({'wall_ns': time.time_ns(), 'event': event, 'pid': self.pid,
                                   'start': (self.owner or {}).get('start'), 'stop_ns': self.stop_ns, **fields})
        except Exception:
            self.observations.lost = True  # the stop is unaffected

    def signal(self, *_):
        now = _clock()
        repeat = self.requested
        self.requested = True
        if self.stop_ns is None:
            self.stop_ns = now
        deferral = _deferral(self._delivering, self._relaunching)
        if deferral != 'none':
            self.stop_deferred = True
            self.deferrals.add(deferral)
            self.relaunch_settled = False  # a stop held anew needs its own section's proof
        self._observe(SIGNALLED, signal_ns=now, repeat=repeat, duty=self.duty,
                      duty_ms=None if self.duty_ns is None else (now - self.duty_ns) // 10**6, deferral=deferral,
                      held_ms=None if self.held_ns is None else (now - self.held_ns) // 10**6)
        if deferral == 'none':
            raise SystemExit(0)

    def settle_relaunch(self) -> None:
        """The outermost relaunch section that held a received stop ended done and its own intent is proved gone
        (relaunch_intent._section): nothing of it is left for the next service to recover."""
        if self.requested and self.stop_deferred:
            self.relaunch_settled = True

    @property
    def deferral_outstanding(self) -> bool:
        """Whether a deferral that held a received stop may have left recovery behind. A stop held by relaunch
        sections alone, the one that held it proved settled (settle_relaunch), has none; a delivery's, a mixed one, a
        section that failed, was interrupted or kept its intent, or any doubt keeps it, as ever."""
        return self.stop_deferred and not (self.deferrals == {'relaunch'} and self.relaunch_settled)

    @property
    def known_deferral(self) -> bool:
        """The refusal came from a protected interval the signal handler positively identified."""
        return self.deferral_outstanding and bool(self.deferrals) and self.deferrals <= DEFERRALS

    def unwound(self, *, ledger_close_ms: int | None = None) -> bool:
        """The end of the service's unwinding (Service.run, last): a received stop's row, then the writer is given at
        most FLUSH_SECONDS for what is left. Prove a fully written and closed observation channel for an ordinary
        stop only. Keep the independent drain proof for a deferred stop, without flushing twice."""
        self.observations_closed = False
        if self.stop_ns is not None:
            fields = dict(since_signal_ms=self._since_stop(_clock()))
            if ledger_close_ms is not None:
                fields['ledger_close_ms'] = ledger_close_ms
            self._observe(UNWOUND, **fields)
        if self.observations is not None:
            try:
                closed = self.observations.flush(FLUSH_SECONDS, close=True)
                self.observations_closed = closed is True
                return self.observations_closed and self.stop_ns is not None and not self.deferral_outstanding
            except Exception:
                pass
        return False

    @contextmanager
    def installed(self):
        global _controller
        from .servicectl import acquire_lock

        previous = _controller
        old_handler = signal.getsignal(signal.SIGTERM)
        own_lock = self.lock is None
        if own_lock:
            self.lock = acquire_lock(self.runtime)
        try:
            old_owner = owner(self.runtime)
            if pointer_path(self.runtime).exists():
                detail = finish(self.runtime, old_owner, forced=None)
                if pointer_path(self.runtime).exists():
                    raise RuntimeError(f"previous delivery boundary unresolved: {detail}")
            info = os.fstat(self.lock.fileno())
            start = process_start(self.pid)
            if start is None:
                raise RuntimeError("service process start identity unavailable")
            self.owner = dict(version=1, pid=self.pid, start=start, token=uuid.uuid4().hex,
                              device=info.st_dev, inode=info.st_ino)
            self.lock.seek(0)
            self.lock.truncate()
            self.lock.write(json.dumps(self.owner) + "\n")
            self.lock.flush()
            _controller = self
            signal.signal(signal.SIGTERM, self.signal)
            yield
        finally:
            signal.signal(signal.SIGTERM, old_handler)
            _controller = previous
            if own_lock:
                self.lock.close()

    def reserve(self) -> dict:
        return dict(service_owner=self.owner, delivery_token=uuid.uuid4().hex)

    def opened(self, attempt):
        if journal_kind(self.runtime, attempt.path) != 'attempt' or not confined(self.runtime, attempt.path):
            raise RuntimeError("delivery attempt is not a confined regular runtime file")
        data = dict(version=1, owner=self.owner, token=uuid.uuid4().hex, kind='attempt',
                    before_paste=True, journal=attempt.path.relative_to(self.runtime).as_posix())
        durable.replace_file(pointer_path(self.runtime), json.dumps(data) + "\n")

    def publish(self, proof):
        if not confined(self.runtime, proof.path):
            raise RuntimeError("delivery journal is not a confined regular runtime file")
        kind = journal_kind(self.runtime, proof.path)
        if kind == 'human wake':
            from .human_wake import validate
            validate(proof.data, proof.path.parent.name)
            token = wake_token(proof.data)
            before = proof.data['phase'] == 'prepared' and proof.data['shown'] is None
        else:
            token = proof.data['delivery_token']
            before = proof.data.get('paste_boundary') == BEFORE_PASTE
        data = dict(version=1, owner=self.owner, token=token, kind=kind,
                    before_paste=before, journal=proof.path.relative_to(self.runtime).as_posix())
        durable.replace_file(pointer_path(self.runtime), json.dumps(data) + "\n")

    @contextmanager
    def delivery(self, proof):
        previous = self.delivering
        self.delivering = True
        path = pointer_path(self.runtime)
        try:
            active = inflight(self.runtime, self.owner)
            wake = journal_kind(self.runtime, proof.path) == 'human wake'
            token = wake_token(proof.data) if wake else proof.data.get('delivery_token')
            if (active is None or active['journal'] != proof.path.relative_to(self.runtime).as_posix()
                    or active['token'] != token):
                if not wake:
                    proof.save(**self.reserve())
                self.publish(proof)
            yield
        finally:
            try:
                if self.requested:
                    if never_pasted(proof.data):
                        proof.save(phase="cancelled", resolution="service stopped before paste; never typed")
                    # Leave the pointer for the exclusive stopper or next owner.
                else:
                    path.unlink(missing_ok=True)
            finally:
                self.delivering = previous
                if self.requested:
                    raise SystemExit(0)


def _takes_part(owner, proof, runtime) -> bool:
    """Whether the installed stop takes part in an operation on ``proof``, decided before any reservation, publication,
    delivery flag or pointer is touched. The stop stands outside only where that is positive both as named and as
    resolved: an explicitly named runtime that is not the stop's own, lexically or on disk; the journal in that
    runtime's own journal layout, lexically and through its existing folders with no link (its leaf, or folders above
    it, may not exist yet: a before-paste reservation precedes its journal); and the journal in the stop's own layout
    neither way. That is a throwaway ship's delivery run from a thread of the service. An unnamed, unreadable or
    ambiguous runtime keeps the stop's present validation; the stop's own runtime takes part at once."""
    if runtime is None:
        return True
    path = getattr(proof, 'path', None)
    if path is None:
        return True
    runtime, path = Path(runtime), Path(path)
    if runtime == owner.runtime:
        return True  # the ordinary same-runtime path
    try:
        relative = path.relative_to(runtime)
        named = Path(os.path.realpath(runtime, strict=True))
        own = Path(os.path.realpath(owner.runtime, strict=True))
    except (OSError, ValueError, RuntimeError):
        return True  # unreadable or not the named runtime's journal at all
    if named == own or journal_kind(runtime, path) is None or journal_kind(owner.runtime, path) is not None:
        return True
    resolved = named / relative
    if (_journal_location(named, resolved) not in ('regular', 'missing leaf', 'missing parent')
            or journal_kind(named, resolved) is None or journal_kind(own, resolved) is not None):
        return True
    return False


def prepare(proof, runtime=None) -> dict:
    owner = _controller
    return owner.reserve() if owner is not None and _takes_part(owner, proof, runtime) else {}


def prepared(proof, runtime=None):
    owner = _controller
    if owner is not None and _takes_part(owner, proof, runtime):
        owner.publish(proof)


def opened(runtime, attempt):
    if _controller is not None and _controller.runtime == runtime and _controller.delivering:
        _controller.opened(attempt)


def requested() -> bool:
    return _controller is not None and _controller.requested


def note_duty(runtime, duty: str) -> None:
    """The main loop's duty, as it stamps it (Service.loop_stamp), for the stop's observation."""
    if _controller is not None and _controller.runtime == runtime:
        _controller.note_duty(duty)


@contextmanager
def transaction_scope(service):
    """Defer from the first delivery write, after interruptible preflight reads."""
    owner = _controller
    if owner is None or owner.runtime != service.runtime:
        yield
        return
    previous = owner.delivering
    if owner.requested and not previous:
        raise SystemExit(0)
    owner.delivering = True
    try:
        yield
    finally:
        owner.delivering = previous
        if not previous and not owner.requested:
            active = inflight(owner.runtime, owner.owner)
            if active is not None and active.get('kind') == 'attempt':
                pointer_path(owner.runtime).unlink(missing_ok=True)
        if owner.requested and not previous:
            raise SystemExit(0)


def transaction(method):
    @wraps(method)
    def wrapped(service, *args, **kwargs):
        with transaction_scope(service):
            return method(service, *args, **kwargs)
    return wrapped


@contextmanager
def delivery(proof, runtime=None):
    """The stop's delivery section for ``proof``, only where the stop takes part (_takes_part). Its refusal is the
    caller's: shutdown.requested() stays global, so a delivery outside the stop is still withheld before its paste
    while the service is stopping."""
    owner = _controller
    if owner is None or proof is None or not _takes_part(owner, proof, runtime):
        yield
    else:
        with owner.delivery(proof):
            yield
