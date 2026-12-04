"""A disposable ship's lifetime: one deadline for its owned scratch, kept by a timer of its own.

Every framework-created throwaway (the two drill factories, the daily live check's copy, and a project that
``qd init --disposable`` or ``qd setup --disposable yes`` marks) is bound to one owned scratch root by the record
pool_fence keeps, ``<root>/.qd-disposable/scratch.json``. The lease lives in that record, so the two ships of one
marked project share it:

- ``life``: seconds, 30 minutes unless another finite life (1 minute to 8 hours) is chosen before the first start.
- ``armed_at`` and ``deadline``: written once, in one atomic replacement of the record, at the first start; never
  moved again. A restart, a rerun of
  init or setup, or a second timer extends nothing.

Startup entry points call ``admit`` to arm the lease and start its timer. The shared seat and temporary seat launch
paths and each service pass call ``require_armed``; they refuse an unarmed lease. Both gates require a running timer
(it holds ``timer.lock``). After the deadline they refuse starts and restarts; ``refusal`` also refuses new work at
the CLI, where inspection and exact cleanup remain. A marked root with a missing or unreadable lease is refused.

A gate proves a running timer without ever taking ``timer.lock`` itself (``timer_owner``): ``timer.json`` names a pid and
start that are alive now, and that very process holds a write flock on an open descriptor of this scratch's
``timer.lock`` file, as one fdinfo reading of that descriptor shows it: the descriptor's mount and inode, matched to the
gate's own read-only descriptor of the file, and the lock's inode, all in the same reading. A stale record, a live process alone, or any other holder of the lock
proves nothing. Only timers ever take the lock, so no observer can drive a starting timer out or pass for one.

Once a throwaway's tmux server runs, ``pin_server`` records its exact identity in the scratch: the socket, the
server's pid and start, and the socket's own identity. No other record of a server's birth outlives its creator.

The timer is a process of its own, in a systemd scope of its own where the user's manager answers (else its own
session), working from ``/``. It holds ``timer.lock`` for its life, so a second one exits at once. It exits when the
root is gone or is another folder. A second timer exits at once with DUPLICATE, which tells its gate to wait, within
the same bound, for the first to prove itself. At the deadline, for each bound ship whose folder is still the bound one, it ends:
its service, by the ordinary scoped stop of that runtime's lock holder (servicectl.stop); each pinned server, by a
kill-server guarded by the pinned pid through its own socket while that socket is the pinned one, then SIGTERM to the
pinned pid and start (a server at that path with another pid or start is held and named, never acted on, and a failed
query proves no end: only the pinned pid and start do); and each seat program still alive, declared or temporary (a
qd check's, as scratch_teardown.teardown_seats lists them), by the pid and start its launch record names. Then the one
checked settle of a scratch teardown (scratch_teardown.settle) carries each seat's renewal at the shared short bound,
each judged only once its program is proved ended, and returns every reason a home stays. It writes
``expiry.json``, the receipt, naming what was ended, what it could not prove and what cleanup remains. It deletes
nothing: no project, home, launch record or evidence.
"""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time

from . import durable, pool_fence
from .ship import ShipError

DEFAULT_LIFE = 30 * 60
MIN_LIFE = 60
MAX_LIFE = 8 * 60 * 60
TIMER_LOCK = "timer.lock"
TIMER_RECORD = "timer.json"
TIMER_OUT = "timer.out"
TIMER_COMMAND = ("import sys; sys.path.insert(0, sys.argv[1]); from quarterdeck import disposable_lease; "
                 "sys.exit(disposable_lease.main(sys.argv[2]))")
RECEIPT = "expiry.json"
DUPLICATE = 3  # a timer's exit when another timer holds the lock: its gate waits, within TIMER_WAIT, for that one
RECORD_LIMIT = 4096  # timer.json, read bounded
POLL = 5.0  # the timer's longest sleep: how soon it sees its root removed
TIMER_WAIT = 10.0  # how long a gate waits for a new timer to hold its lock before it refuses the start
STOP_WAIT = 2.0  # how long a refusing gate waits for its unproved child to end after SIGKILL before it retains it
END_WAIT = 10.0  # how long the timer watches an ended server or program go before it signals it
QUERY_WAIT = 5.0  # one tmux client command to the recorded socket

clock = time.time  # wall time: the deadline must hold across processes and restarts
sleep = time.sleep
_kill = os.kill  # the timer's own signals, bound once: only ever to a pid whose start was proved just before


class Expired(ShipError):
    """The throwaway's life has ended: no start, restart or new work."""


# -- the lease ---------------------------------------------------------------------------


def life_seconds(minutes) -> int:
    """A life in whole minutes, as the options take it, in seconds; refused outside 1 minute to 8 hours."""
    try:
        value = int(str(minutes).strip())
    except (TypeError, ValueError):
        raise ShipError(f"a throwaway's life is whole minutes, not {minutes!r}") from None
    seconds = value * 60
    if not MIN_LIFE <= seconds <= MAX_LIFE:
        raise ShipError(f"a throwaway's life is {MIN_LIFE // 60} to {MAX_LIFE // 60} minutes, not {value}")
    return seconds


def initial(life: int | None = None) -> dict:
    life = DEFAULT_LIFE if life is None else life
    if not isinstance(life, int) or isinstance(life, bool) or not MIN_LIFE <= life <= MAX_LIFE:
        raise ShipError(f"a throwaway's life is {MIN_LIFE} to {MAX_LIFE} seconds, not {life!r}")
    return dict(life=life, armed_at=None, deadline=None)


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _lease(scratch: pool_fence.Scratch) -> dict:
    """The record's lease, proved whole; a marked root without one is refused, never run as ordinary."""
    lease = scratch.data.get("lease")
    if (not isinstance(lease, dict) or not isinstance(lease.get("life"), int) or isinstance(lease.get("life"), bool)
            or not MIN_LIFE <= lease["life"] <= MAX_LIFE):
        raise ShipError(f"the disposable scratch at {scratch.root} records no lifetime; nothing of it starts. "
                        "Raise a new throwaway")
    armed, deadline = lease.get("armed_at"), lease.get("deadline")
    if (armed is None) != (deadline is None) or armed is not None and (
            not _number(armed) or not _number(deadline) or deadline != armed + lease["life"]):
        raise ShipError(f"the disposable scratch at {scratch.root} records an incomplete lifetime; nothing of it "
                        "starts. Raise a new throwaway")
    return lease


def _save(scratch: pool_fence.Scratch) -> None:
    """The record, replaced whole in one atomic rename, as every record of the scratch is."""
    pool_fence._write(scratch)


def set_life(root: Path, life: int) -> None:
    """Choose the life before the first start; once armed, only the same life is accepted (a harmless rerun)."""
    initial(life)
    root = Path(os.path.abspath(root))
    with pool_fence._locked(root):
        scratch = pool_fence._read(root)
        lease = _lease(scratch)
        if lease["life"] == life:
            return
        if lease["armed_at"] is not None:
            raise ShipError(f"the throwaway at {root} started with a life of {lease['life'] // 60} minutes; a life is "
                            "chosen before its first start and never changed after it")
        lease["life"] = life
        _save(scratch)


def reading(root: Path) -> dict:
    """The lease as recorded, and the receipt's path if the timer wrote one: for inspection."""
    root = Path(os.path.abspath(root))
    lease = dict(_lease(pool_fence._read(root)))
    receipt = root / pool_fence.SCRATCH / RECEIPT
    return {**lease, "receipt": str(receipt) if receipt.exists() else None}


def _expired_reason(root: Path, lease: dict) -> str:
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(lease["deadline"]))
    receipt = root / pool_fence.SCRATCH / RECEIPT
    return (f"the throwaway at {root} reached the end of its life at {when}; nothing of it starts again and it takes "
            f"no new work. Inspection and cleanup remain: its receipt is {receipt}, qd status reads it, qd down "
            "brings it down, and removing the folder is yours")


def _root(target) -> Path | None:
    """The scratch root of a ship, or of a ship folder; None for an ordinary ship or a stand-in with no folder."""
    folder = target if isinstance(target, (str, os.PathLike)) else getattr(target, "folder", None)
    if not isinstance(folder, (str, os.PathLike)):
        return None
    return pool_fence.root_of(Path(folder))


def refusal(target) -> str | None:
    """Why a throwaway ship takes no new work now, or None (an ordinary ship, or a throwaway within its life). Arms
    nothing. A throwaway past its deadline whose timer left no receipt has its timer started again to finish."""
    root = _root(target)
    return None if root is None else root_refusal(root)


def root_refusal(root: Path) -> str | None:
    """``refusal`` for a marked scratch root itself, such as a marked project before its ships exist."""
    root = Path(os.path.abspath(root))
    try:
        lease = _lease(pool_fence._read(root))
    except ShipError as error:
        return str(error)
    if lease["deadline"] is not None and clock() >= lease["deadline"]:
        _finish(root)
        return _expired_reason(root, lease)
    return None


def require_open(root: Path) -> None:
    if (reason := root_refusal(root)) is not None:
        raise ShipError(reason)


def admit(target, action: str) -> None:
    """Prepare an explicit startup by arming the lease and proving its timer."""
    _admit(target, action, arm=True)


def require_armed(target, action: str) -> None:
    """Admit an operation only on an already armed lease with a running timer."""
    _admit(target, action, arm=False)


def _admit(target, action: str, *, arm: bool) -> None:
    root = _root(target)
    if root is None:
        return
    with pool_fence._locked(root):
        scratch = pool_fence._read(root)
        lease = _lease(scratch)
        now = clock()
        if lease["deadline"] is not None and now >= lease["deadline"]:
            expired = lease
        else:
            expired = None
            if lease["armed_at"] is None:
                if not arm:
                    raise ShipError(f"{action} refused: the disposable lease at {root} is not armed; run qd up first")
                lease["armed_at"] = now
                lease["deadline"] = now + lease["life"]
                _save(scratch)
    if expired is not None:
        _finish(root)
        raise Expired(f"{action} refused: " + _expired_reason(root, expired))
    try:
        ensure_timer(root)
    except ShipError as error:
        raise ShipError(f"{action} refused: {error}") from None


def pin_server(target, tmux) -> None:
    """Once a throwaway's tmux server runs: record its exact identity (the socket, its pid and start, and the socket's
    own identity) in the scratch, durably, before anything more starts on it. The timer ends that server and no other;
    a server at the same path with another pid or start is held, never acted on. An ordinary ship passes untouched; an
    identity already pinned is not written again; one that cannot be read refuses the launch."""
    from .seat import process_start

    root = _root(target)
    if root is None:
        return
    folder = Path(getattr(target, "folder", target))
    socket = getattr(tmux, "socket", None)
    if not socket or not Path(socket).is_absolute():
        raise ShipError("the throwaway's tmux server has no absolute socket to pin; nothing more starts on it")
    pid = tmux.server_pid()
    start = process_start(pid) if pid else None
    try:
        info = Path(socket).lstat()
    except OSError:
        info = None
    if pid is None or start is None or info is None or not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise ShipError(f"the throwaway's tmux server on {socket} could not be pinned by pid, start and socket; "
                        "nothing more starts on it")
    pin = dict(socket=str(socket), pid=pid, start=start, socket_identity=list(pool_fence._identity(info)))
    relative = pool_fence._relative(root, folder)
    with pool_fence._locked(root):
        scratch = pool_fence._read(root)
        entry = scratch.data["ships"].get(relative)
        if not isinstance(entry, dict):
            raise ShipError(f"ship {relative} is not bound to the disposable scratch {root}")
        if entry.get("socket") not in (None, str(socket)):
            raise ShipError(f"{socket} is not the socket the disposable scratch recorded for {relative}; "
                            "nothing more starts on it")
        pins = entry.setdefault("servers", [])
        if pin in pins:
            return
        pins.append(pin)
        _save(scratch)


# -- the timer ---------------------------------------------------------------------------


def _scratch_folder(root: Path) -> Path:
    return root / pool_fence.SCRATCH


def _open_lock(root: Path) -> int:
    folder = os.open(_scratch_folder(root), pool_fence._DIRECTORY)
    try:
        descriptor = os.open(TIMER_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=folder)
    finally:
        os.close(folder)
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        os.close(descriptor)
        raise ShipError("the throwaway's timer lock is not a file of this user's own")
    return descriptor


def _lock_identity(root: Path) -> tuple[int, int] | None:
    """The timer lock file's own identity, never following a link or creating it; None while there is none."""
    try:
        info = os.lstat(_scratch_folder(root) / TIMER_LOCK)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        return None
    return info.st_dev, info.st_ino


def _recorded_timer(root: Path) -> tuple[int, str] | None:
    """The pid and start timer.json names, read bounded and without following a link; None for anything else."""
    try:
        descriptor = os.open(_scratch_folder(root) / TIMER_RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > RECORD_LIMIT:
            return None
        data = json.loads(os.read(descriptor, RECORD_LIMIT + 1))
    except (OSError, ValueError, UnicodeError):
        return None
    finally:
        os.close(descriptor)
    if not isinstance(data, dict):
        return None
    pid, start = data.get("pid"), data.get("start")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or not isinstance(start, str) or not start:
        return None
    return pid, start


def _fdinfo(text: str) -> tuple[int | None, int | None, list[list[str]]]:
    """A descriptor's fdinfo, as one reading gives it: its mount id, its inode, and its held locks' words."""
    mount = inode = None
    locks = []
    for line in text.splitlines():
        words = line.split()
        if words[:1] == ["mnt_id:"] and len(words) == 2 and words[1].isdigit():
            mount = int(words[1])
        elif words[:1] == ["ino:"] and len(words) == 2 and words[1].isdigit():
            inode = int(words[1])
        elif words[:1] == ["lock:"] and "->" not in words:  # "->" marks a waiter, not a holder
            locks.append(words)
    return mount, inode, locks


def _write_flock_on(text: str, mount: int, inode: int) -> bool:
    """Whether one fdinfo reading shows a held write flock on that very file: the descriptor's own mount and inode,
    and the lock's own inode, all from the same reading, so a descriptor replaced between reads cannot pass."""
    found_mount, found_inode, locks = _fdinfo(text)
    if found_mount != mount or found_inode != inode:
        return False
    for words in locks:
        identity = next((word for word in words if word.count(":") == 2), None)
        if "FLOCK" in words and "WRITE" in words and identity is not None and identity.rsplit(":", 1)[1] == str(inode):
            return True
    return False


def _lock_mount(root: Path, identity: tuple[int, int]) -> tuple[int, int] | None:
    """The lock file's mount id and inode, from this process's own read-only descriptor of it and that descriptor's
    fdinfo: opening takes no lock. None unless that descriptor is the very file ``identity`` names."""
    try:
        descriptor = os.open(_scratch_folder(root) / TIMER_LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or (info.st_dev, info.st_ino) != identity):
            return None
        with open(f"/proc/self/fdinfo/{descriptor}", encoding="ascii", errors="replace") as fdinfo:
            mount, inode, _ = _fdinfo(fdinfo.read(RECORD_LIMIT))
    except OSError:
        return None
    finally:
        os.close(descriptor)
    return (mount, inode) if mount is not None and inode == identity[1] else None


def _holds_lock(pid: int, mount: int, inode: int) -> bool:
    """Whether that process has an open descriptor of the lock file with a write flock on it: each descriptor judged
    from a single fdinfo reading of its own."""
    try:
        names = os.listdir(f"/proc/{pid}/fd")
    except OSError:
        return False
    for name in names:
        try:
            with open(f"/proc/{pid}/fdinfo/{name}", encoding="ascii", errors="replace") as fdinfo:
                text = fdinfo.read(RECORD_LIMIT)
        except OSError:
            continue
        if _write_flock_on(text, mount, inode):
            return True
    return False


def timer_owner(root: Path) -> int | None:
    """The pid of the timer proved to hold this scratch's lock now, or None. It takes no lock: timer.json's pid and
    start are alive, and that process holds a write flock on the lock file, read again after the start is checked."""
    from .seat import process_alive

    identity = _lock_identity(root)
    recorded = _recorded_timer(root)
    if identity is None or recorded is None:
        return None
    reference = _lock_mount(root, identity)
    if reference is None:
        return None
    pid, start = recorded
    if not process_alive(pid, start) or not _holds_lock(pid, *reference):
        return None
    if not process_alive(pid, start) or _lock_identity(root) != identity:
        return None  # the pid ended or was reused while its descriptors were read, or the lock file was replaced
    return pid


def timer_held(root: Path) -> bool:
    """Whether a timer is proved holding this scratch's lock now. Observes only: it never takes the lock."""
    return timer_owner(root) is not None


def _note(root: Path, line: str) -> None:
    """One line of the gate's own into timer.out, beside the timer's: what started where, and how it ended."""
    try:
        out = os.open(_scratch_folder(root) / TIMER_OUT,
                      os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        return
    try:
        os.write(out, f"gate {os.getpid()}: {line}\n".encode())
    except OSError:
        pass
    finally:
        os.close(out)


def _spawn(root: Path):
    """Start the timer detached: in a scope of its own where the user's manager answers, else a session of its own,
    from ``/``, with the service's declared environment, running this same package."""
    from types import SimpleNamespace
    from . import jail_environment, servicectl

    environment = jail_environment.service_environment(os.environ)
    for name in ("QD_SHIP", "QD_DEFAULT_SHIP", "QD_TMUX_SOCKET", "TMUX", "TMUX_PANE"):
        environment.pop(name, None)
    package = str(Path(__file__).resolve().parent.parent)
    command = [sys.executable, "-I", "-c", TIMER_COMMAND, package, str(root)]
    scope, why = servicectl.scoped(SimpleNamespace(name=f"throwaway-{root.name}"), environment, kind="lifetime")
    unit = next((word.removeprefix("--unit=") for word in scope if word.startswith("--unit=")), None)
    _note(root, f"starting the lifetime timer in scope {unit}" if scope else f"starting the lifetime timer standalone "
          f"in a session of its own ({why})")
    out = os.open(_scratch_folder(root) / TIMER_OUT,
                  os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        return subprocess.Popen([*scope, *command], stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                start_new_session=True, cwd="/", env=environment, close_fds=True)
    finally:
        os.close(out)


spawn = _spawn  # replaced in tests by a stand-in that holds the lock


def ensure_timer(root: Path) -> None:
    """A timer is proved holding this scratch's lock, or one is started and proved so within TIMER_WAIT; else the
    start is refused. A child that exits before proving itself refuses at once, unless it left as a DUPLICATE: then
    another timer holds the lock and the gate waits, within the same bound, for that one's proof. A child still
    unproved at the bound is killed and waited on for at most STOP_WAIT; the refusal stands either way and says whether
    the child ended or is retained for cleanup."""
    if timer_held(root):
        return
    process = spawn(root)
    deadline = time.monotonic() + TIMER_WAIT
    status = None
    child = getattr(process, "pid", None)
    while not timer_held(root):
        if process is not None and status is None and (status := process.poll()) is not None and not timer_held(root):
            _note(root, f"the timer pid {child} exited with status {status} before it proved its lock")
            if status != DUPLICATE:
                raise ShipError(f"the throwaway's lifetime timer exited at once with status {status} "
                                f"(see {_scratch_folder(root) / TIMER_OUT}); nothing was started")
        if time.monotonic() >= deadline:
            refusal = f"the throwaway's lifetime timer did not start within {TIMER_WAIT:g}s; nothing was started"
            if process is not None and status is None:
                outcome = _stop_child(process)
                _note(root, f"the timer pid {child} {outcome}: unproved within {TIMER_WAIT:g}s")
                refusal += f"; its child pid {child} {outcome}"
            raise ShipError(refusal)
        time.sleep(0.02)


def _stop_child(process) -> str:
    """End a refused start's unproved child, waiting at most STOP_WAIT: what became of it, in words. Never raises, so
    the refusal stands; a child that does not end in time is named as retained for cleanup, never waited on."""
    try:
        if process.poll() is not None:
            return "had exited"
        process.kill()  # unreaped, so the pid is still this child's own
        process.wait(timeout=STOP_WAIT)
        return "was ended"
    except subprocess.TimeoutExpired:
        return f"was signalled but had not ended within {STOP_WAIT:g}s and is retained for cleanup"
    except (OSError, ValueError) as error:
        return f"could not be stopped ({type(error).__name__}) and is retained for cleanup"


def _finish(root: Path) -> None:
    """Past the deadline with no receipt: a timer is started again so the expiry completes. Never raises."""
    try:
        if not (_scratch_folder(root) / RECEIPT).exists():
            ensure_timer(root)
    except (OSError, ShipError):
        pass


def take(root: Path) -> int | None:
    """The timer's own lock, held for its life; None when another timer holds it."""
    descriptor = _open_lock(root)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        return None
    return descriptor


def _write_json(path: Path, data: dict) -> None:
    durable.replace_file(path, json.dumps(data, indent=1, sort_keys=True) + "\n")


def run_timer(root: Path) -> str:
    """The timer's life, with its lock held: wait for the deadline, then expire. What it did, in a word."""
    root = Path(os.path.abspath(root))
    kept = None
    while True:
        try:
            identity = list(pool_fence._identity(root.lstat()))
        except OSError:
            return "root gone"
        try:
            kept = pool_fence._read(root)
        except ShipError:
            if kept is None or kept.data["root"].get("identity") != identity:
                return "root not proved"
            # An unreadable record does not end the bound: the last one read still names what to end.
        if kept.data["root"].get("identity") != identity:
            return "root not proved"
        if (_scratch_folder(root) / RECEIPT).exists():
            return "already expired"
        try:
            lease = _lease(kept)
        except ShipError:
            return "no lease"
        if lease["deadline"] is None:
            return "not armed"
        now = clock()
        if now >= lease["deadline"]:
            expire(kept, lease)
            return "expired"
        sleep(min(POLL, lease["deadline"] - now))


def record_owner(root: Path) -> None:
    """timer.json, written by the process that has just taken the lock: its pid and start, the owner a gate proves."""
    from .seat import process_start

    _write_json(_scratch_folder(root) / TIMER_RECORD, dict(pid=os.getpid(), start=process_start(os.getpid()), at=clock()))


def main(root: str) -> int:
    path = Path(os.path.abspath(root))
    try:
        descriptor = take(path)
    except (OSError, ShipError) as error:
        print(f"lifetime timer: {error}", file=sys.stderr)
        return 1
    if descriptor is None:
        print("lifetime timer: another timer holds the lock", file=sys.stderr)
        return DUPLICATE  # another timer keeps this scratch's lease: a duplicate is harmless
    try:
        record_owner(path)
        print(f"lifetime timer: {run_timer(path)}", file=sys.stderr)
        return 0
    finally:
        os.close(descriptor)


# -- the expiry --------------------------------------------------------------------------


def _alive(pid: int, start: str | None) -> bool:
    from .seat import process_alive
    return process_alive(pid, start)


def _watch_end(pid: int, start: str | None, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while _alive(pid, start):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def _signal(pid: int, start: str | None, number: int) -> bool:
    """Signal that exact process: the pid only while it still has the start it was recorded with."""
    if not _alive(pid, start):
        return False
    try:
        _kill(pid, number)
    except ProcessLookupError:
        return False
    return True


def _socket_owned(path: Path) -> str | None:
    """Why the recorded socket may not be acted on, or None: a creator's private endpoint, or a ship socket in a
    private folder of this user's, holding this user's socket. Nothing is changed or removed here."""
    from .tmux import TmuxError, _check_socket_path
    from .tmux_socket import private_endpoint

    if not path.is_absolute():
        return "the recorded socket is not an absolute path"
    if private_endpoint(path):
        return None
    try:
        _check_socket_path(path, create=False)
    except TmuxError as error:
        return str(error)
    return None


def _tmux(socket: Path, *args: str) -> subprocess.CompletedProcess:
    environment = {name: value for name, value in os.environ.items() if name not in ("TMUX", "TMUX_PANE")}
    return subprocess.run(["tmux", "-S", str(socket), "-N", *args], capture_output=True, text=True,
                          timeout=QUERY_WAIT, env=environment, stdin=subprocess.DEVNULL)


def _answering(path: Path) -> int | None:
    """The pid of the server answering on that socket now, or None; never starts one (-N)."""
    try:
        answered = _tmux(path, "display-message", "-p", "#{pid}")
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = answered.stdout.strip()
    return int(text) if answered.returncode == 0 and text.isdigit() else None


def _end_pinned(pin: dict) -> tuple[str, bool]:
    """End one pinned server by its exact identity: a guarded kill-server through its own socket while that socket is
    still the pinned one and answers with the pinned pid, then SIGTERM to that pid and start. Its end is proved by its
    pid and start alone; a query that fails proves nothing."""
    pid, start, path = pin.get("pid"), pin.get("start"), Path(str(pin.get("socket")))
    if not isinstance(pid, int) or not isinstance(start, str):
        return f"a pinned server on {path} has an unreadable identity; not acted on", False
    if not _alive(pid, start):
        return f"server {pid} on {path} had ended", True
    try:
        same_socket = (_socket_owned(path) is None
                       and list(pool_fence._identity(path.lstat())) == pin.get("socket_identity"))
    except OSError:
        same_socket = False
    if same_socket and _answering(path) == pid:
        try:
            _tmux(path, "if-shell", "-F", f"#{{==:#{{pid}},{pid}}}", "kill-server")
        except (OSError, subprocess.TimeoutExpired):
            pass  # a server ending as it is asked; its end is watched below
        if _watch_end(pid, start, END_WAIT):
            return f"server {pid} on {path} ended", True
    _signal(pid, start, signal.SIGTERM)  # tmux ends its panes on SIGTERM as on kill-server
    if _watch_end(pid, start, END_WAIT):
        return f"server {pid} on {path} ended on SIGTERM", True
    return f"server {pid} on {path} still runs after kill-server and SIGTERM", False


def end_servers(entry: dict) -> tuple[list[str], bool]:
    """End every server the scratch pinned for one ship, and name any other server at its socket, held untouched."""
    pins = [pin for pin in entry.get("servers") or [] if isinstance(pin, dict)]
    lines, proved = [], True
    for pin in pins:
        line, ended = _end_pinned(pin)
        lines.append(line)
        proved = proved and ended
    if len(pins) != len(entry.get("servers") or []):
        lines.append("a pinned server record is unreadable; not acted on")
        proved = False
    socket = entry.get("socket")
    if socket and Path(socket).is_absolute() and _socket_owned(Path(socket)) is None:
        try:
            present = stat.S_ISSOCK(Path(socket).lstat().st_mode)
        except OSError:
            present = False
        if present and (pid := _answering(Path(socket))) is not None:
            if not any(pin.get("pid") == pid for pin in pins):
                lines.append(f"server {pid} answers on {socket} but was never pinned by this scratch; held, not acted on")
            else:
                lines.append(f"server {pid} still answers on {socket}")
            proved = False
    if not lines:
        lines.append("no server was pinned and none answers on its socket")
    return lines, proved


def end_programs(seats) -> tuple[list[str], bool]:
    """Each seat program its launch record still names as running, ended by that pid and start alone."""
    lines, proved = [], True
    for seat in seats:
        try:
            launched = seat.launched()
        except ShipError as error:
            lines.append(f"{seat.name}: launch unreadable ({error}); its program was not ended")
            proved = False
            continue
        if launched is None or not _alive(launched.pid, getattr(launched, "start", None)):
            continue
        start = launched.start
        _signal(launched.pid, start, signal.SIGTERM)
        if not _watch_end(launched.pid, start, END_WAIT):
            _signal(launched.pid, start, signal.SIGKILL)
            if not _watch_end(launched.pid, start, END_WAIT):
                lines.append(f"{seat.name}: program {launched.pid} still runs")
                proved = False
                continue
        lines.append(f"{seat.name}: program {launched.pid} ended")
    return lines, proved


def _same_folder(folder: Path, entry: dict) -> bool:
    try:
        info = folder.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and list(pool_fence._identity(info)) == entry.get("identity")


def expire(scratch: pool_fence.Scratch, lease: dict) -> dict:
    """End every bound ship's service, server and programs, carry their renewals, and write the receipt."""
    from . import scratch_teardown, servicectl
    from . import ship as shipmod

    root = scratch.root
    ships = {name: entry for name, entry in sorted(scratch.data["ships"].items()) if isinstance(entry, dict)}
    rows = {name: dict(folder=str(root / name)) for name in ships}
    remaining: list[str] = []
    bound = {name: entry for name, entry in ships.items() if _same_folder(root / name, entry)}
    for name in ships.keys() - bound.keys():
        rows[name]["refused"] = "the folder is not the one bound; nothing of it was ended"
        remaining.append(f"{root / name}: not the bound folder; inspect it by hand")
    for name in bound:  # services first, so none starts a seat again while its server goes
        try:
            rows[name]["service"] = servicectl.stop(root / name / "runtime")
        except Exception as error:  # the last bound: one failure is written down, never the end of the rest
            rows[name]["service"] = f"not proved ended: {error}"
            remaining.append(f"qd --ship {root / name} down: its service was not proved ended")
    for name, entry in bound.items():  # the exact pinned servers next: their panes end with them
        try:
            lines, proved = end_servers(entry)
        except Exception as error:
            lines, proved = [f"server not ended: {error}"], False
        rows[name]["server"] = lines
        if not proved:
            remaining.append(f"{root / name}: a tmux server was not proved ended ({'; '.join(lines)})")
    for name in bound:
        folder = root / name
        row = rows[name]
        try:
            ship = shipmod.load(folder)
            # The one seat inventory of a scratch teardown: declared seats and the temporary seats left in its runtime.
            treated, seats, unproved = scratch_teardown.teardown_seats(ship)
            temporary = [name for name in treated.seats if name not in ship.seats]
        except Exception as error:
            row["carry"] = [f"declaration unreadable ({error}); no program ended and no renewal carried"]
            remaining.append(f"qd --ship {folder} down: its renewals were not carried")
            continue
        try:
            row["programs"], proved = end_programs(seats)
        except Exception as error:
            row["programs"], proved = [f"programs not ended: {error}"], False
        if unproved:
            row["programs"] += unproved
            proved = False
        if not proved:
            remaining.append(f"{folder}: a seat program was not proved ended")
        try:
            # The one checked settle of a scratch teardown, after the programs: each seat is judged only once its
            # program is proved ended, a merely held lock is polled within the shared short bound, and every reason
            # a home stays is returned. Nothing is removed here.
            settled = scratch_teardown.settle(ship)
            row["carry"], reasons = list(settled.lines), list(settled.reasons)
        except Exception as error:
            row["carry"], reasons = [f"not carried: {error}"], [f"{folder}: its renewals were not carried ({error})"]
        row["kept"] = reasons
        remaining.extend(f"{folder}: {reason}" for reason in reasons)
        if temporary:
            row["temporary"] = temporary
            remaining.append(f"{folder}: temporary seats left: {', '.join(temporary)} "
                             f"(qd --ship {folder} down SEAT retires each)")
    reasons = list(remaining) or ["its evidence: the timer deletes nothing"]
    remaining.append(f"{root}: nothing was deleted; remove the folder when its evidence is no longer needed")
    receipt = dict(root=str(root), armed_at=lease["armed_at"], deadline=lease["deadline"], life=lease["life"],
                   expired_at=clock(), ships=rows, remaining=remaining,
                   kept_scratch=dict(path=str(root), reasons=reasons))
    _write_json(_scratch_folder(root) / RECEIPT, receipt)
    return receipt
