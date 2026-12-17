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
``expiry.json``, the receipt, naming what was ended, what it could not prove (``blockers``) and what cleanup remains.

Then it decides the folder (``conclude``). Only a root the framework made, by the creation evidence written with its
record (pool_fence.created), is ever removed, and only through scratch_teardown.removal: under its removal lock every
proof is read again (the root and creation it pinned, the deadline passed, the receipt's blockers empty, no dated
reason running, the same bound ships at their identities, no service, server or answering socket, every program
ended and renewal carried, no hold), and the root is moved aside to a tombstone proved the same before it is deleted.
A dated reason (scratch_teardown.retain) delays the removal to its end without delaying the expiry; a root kept only
for a program still ending is read again for REMOVAL_RETRY; anything else unproved keeps the root. A project a user
marked, or a record without the evidence, is never removed. Each decision is one line in the timer's output, in the
receipt while the leased root stands, and in the creating ship's own log, proved by the identity written at creation;
a root kept, waiting, past its reason or partly removed has a small alert file there that its status line reads.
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
    """Past the deadline with no receipt, or with a receipt whose removal is not yet decided: a timer is started
    again so the expiry and the removal complete. Never raises."""
    try:
        if not (_scratch_folder(root) / RECEIPT).exists() or not removal_settled(root):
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
    """The timer's life, with its lock held: wait for the deadline, then expire, then decide the folder's removal.
    What it did, in a word.

    The root's identity and its creation evidence are pinned at the first reading and held across every sleep: a
    different folder at the same path, even a validly marked one, is never followed. The bound ships are those of
    the latest reading of that same root. A root missing ends the timer; one unreadable, replaced or whose marker is
    gone is never acted on, and past its deadline that uncertainty is told to the creating ship pinned at the start."""
    root = Path(os.path.abspath(root))
    pinned = latest = None

    def lost(why: str, cause: str) -> str:
        if pinned is not None and latest is not None and _deadline_passed(latest):
            created = pool_fence.created(pinned)
            if created is not None:
                _decide(root, created, "kept", why, identity=pinned.data["root"]["identity"], cause=cause, alert=True)
        return "root not proved"

    while True:
        from . import scratch_teardown
        try:
            identity = list(pool_fence._identity(root.lstat()))
        except FileNotFoundError:
            return "root gone"
        except OSError:
            return lost("the folder at the lease's root cannot be read; nothing of it was acted on",
                        scratch_teardown.CAUSE_UNREADABLE)
        if pinned is not None and identity != pinned.data["root"]["identity"]:
            return lost("another folder stands at the lease's root; nothing of it was acted on",
                        scratch_teardown.CAUSE_CHANGED)
        try:
            scratch = pool_fence._read(root)
        except ShipError:
            if latest is None:
                return "root not proved"
            if scratch_teardown.gone(root / pool_fence.SCRATCH):
                return lost("the lease's scratch folder is gone from its root; nothing of it was acted on",
                            scratch_teardown.CAUSE_CHANGED)
            scratch = None  # an unreadable record does not end the bound: the last one read names what to end
        if scratch is not None:
            if scratch.data["root"].get("identity") != identity:
                return "root not proved"
            if pinned is None:
                pinned = scratch
            elif pool_fence.created(scratch) != pool_fence.created(pinned):
                return lost("the lease's creation evidence changed; nothing of it was acted on",
                            scratch_teardown.CAUSE_CHANGED)
            latest = scratch
        if (_scratch_folder(root) / RECEIPT).exists():
            # A timer started again after the expiry: the removal is decided afresh, never on the receipt's word.
            if not removal_settled(root):
                conclude(root, latest, identity=pinned.data["root"]["identity"], created=pool_fence.created(pinned))
            return "already expired"
        try:
            lease = _lease(latest)
        except ShipError:
            return "no lease"
        if lease["deadline"] is None:
            return "not armed"
        now = clock()
        if now >= lease["deadline"]:
            try:
                expire(latest, lease, identity=pinned.data["root"]["identity"])
            except (OSError, ShipError) as error:
                lost(f"its expiry ended what it could but its receipt was not written ({type(error).__name__}); its "
                     "removal is not decided", scratch_teardown.CAUSE_UNREADABLE)
                return "expired"
            conclude(root, latest, identity=pinned.data["root"]["identity"], created=pool_fence.created(pinned))
            return "expired"
        sleep(min(POLL, lease["deadline"] - now))


def _deadline_passed(scratch: pool_fence.Scratch) -> bool:
    try:
        deadline = _lease(scratch)["deadline"]
    except ShipError:
        return False
    return deadline is not None and clock() >= deadline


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


def expire(scratch: pool_fence.Scratch, lease: dict, *, identity: list[int] | None = None) -> dict:
    """End every bound ship's service, server and programs, carry their renewals, and write the receipt: only into
    the root still proved the one leased (``identity``, pinned by the timer), never into a folder put in its place;
    else ShipError, and the timer tells the creating ship."""
    from . import scratch_teardown, servicectl
    from . import ship as shipmod

    root = scratch.root
    ships = {name: entry for name, entry in sorted(scratch.data["ships"].items()) if isinstance(entry, dict)}
    rows = {name: dict(folder=str(root / name)) for name in ships}
    remaining: list[str] = []
    blockers: list[str] = []  # what the expiry could not prove: none of it is read again as proved by the removal
    bound = {name: entry for name, entry in ships.items() if _same_folder(root / name, entry)}
    for name in ships.keys() - bound.keys():
        rows[name]["refused"] = "the folder is not the one bound; nothing of it was ended"
        remaining.append(f"{root / name}: not the bound folder; inspect it by hand")
        blockers.append(f"{root / name}: not the bound folder")
    for name in bound:  # services first, so none starts a seat again while its server goes
        try:
            rows[name]["service"] = servicectl.stop(root / name / "runtime")
        except Exception as error:  # the last bound: one failure is written down, never the end of the rest
            rows[name]["service"] = f"not proved ended: {error}"
            remaining.append(f"qd --ship {root / name} down: its service was not proved ended")
            blockers.append(f"{root / name}: its service was not proved ended")
    for name, entry in bound.items():  # the exact pinned servers next: their panes end with them
        try:
            lines, proved = end_servers(entry)
        except Exception as error:
            lines, proved = [f"server not ended: {error}"], False
        rows[name]["server"] = lines
        if not proved:
            remaining.append(f"{root / name}: a tmux server was not proved ended ({'; '.join(lines)})")
            blockers.append(f"{root / name}: a tmux server was not proved ended")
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
            blockers.append(f"{folder}: its declaration was unreadable, so no program was ended")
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
    if pool_fence.created(scratch) is None:
        reasons = list(remaining) or ["its evidence: the timer deletes nothing of a folder the framework did not make"]
        remaining.append(f"{root}: nothing was deleted; remove the folder when its evidence is no longer needed")
    else:
        reasons = list(remaining) or ["the framework made it: removed once every proof holds again (see removal)"]
        remaining.append(f"{root}: the framework made it; its removal is decided once every proof is read again")
    receipt = dict(root=str(root), armed_at=lease["armed_at"], deadline=lease["deadline"], life=lease["life"],
                   expired_at=clock(), ships=rows, remaining=remaining, blockers=blockers,
                   kept_scratch=dict(path=str(root), reasons=reasons))
    pinned = scratch.data["root"]["identity"] if identity is None else identity
    if not _same_root(root, pinned):
        raise ShipError(f"{root} is no longer the root its lease was made with; no receipt was written")
    _write_json(_scratch_folder(root) / RECEIPT, receipt)
    return receipt


# -- the folder's removal ----------------------------------------------------------------------------------------------

REMOVAL_RETRY = 10 * 60  # how long after the expiry a root kept only for a program still ending is read again
ALERTS = "scratch-leases"  # in the creating ship's runtime: one small file per root whose removal is not done
ALERT_LIMIT = 64  # alert files a status reading reads
ALERT_BYTES = 4096
FINAL = ("removed", "already removed", "kept", "not removed whole", "not framework-created")
DATED = "a dated retained reason keeps it"


def removal_settled(root: Path) -> bool:
    """Whether the receipt records a removal decision that is final: a kept root is not tried again by itself. A
    receipt with no such decision, or one unreadable, is not settled; it never stands for a removal's proof."""
    try:
        receipt = json.loads((_scratch_folder(root) / RECEIPT).read_text())
    except (OSError, ValueError):
        return False
    decision = receipt.get("removal") if isinstance(receipt, dict) else None
    return isinstance(decision, dict) and decision.get("final") is True


def _origin(created: dict | None) -> Path | None:
    """The creating ship's runtime, proved by the path and identity written at creation; else None."""
    origin = (created or {}).get("origin")
    if not origin:
        return None
    runtime = Path(origin["runtime"])
    try:
        info = runtime.lstat()
    except OSError:
        return None
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or list(pool_fence._identity(info)) != origin["identity"]):
        return None
    return runtime


def _alert_path(runtime: Path, root: Path) -> Path:
    import hashlib

    return runtime / ALERTS / f"{hashlib.sha256(str(root).encode()).hexdigest()[:24]}.json"


def _same_root(root: Path, identity: list[int] | None) -> bool:
    """The root at its path is still the one leased, by its record and its device and inode."""
    if identity is None:
        return False
    try:
        return pool_fence._read(root).data["root"]["identity"] == identity
    except ShipError:
        return False


def _decide(root: Path, created: dict | None, decision: str, words: str, *, identity: list[int] | None = None,
            cause: str | None = None, until: float | None = None, left: Path | None = None, alert: bool = False,
            timer: bool = True) -> None:
    """One line for one decision: in the timer's own output, in the receipt while the leased root stands (never in a
    folder put in its place), and in the creating ship's log, with its current alert written or cleared, when that
    ship is proved by the identity written at creation."""
    from . import scratch_teardown

    final = decision in FINAL
    row = dict(decision=decision, words=words, cause=cause, until=until, left=None if left is None else str(left),
               final=final)
    if timer:
        print(f"removal: {decision}: {words}", file=sys.stderr, flush=True)
    if _same_root(root, identity):
        receipt = _scratch_folder(root) / RECEIPT
        try:
            data = json.loads(receipt.read_text())
            if isinstance(data, dict):
                data["removal"] = dict(row, decided_at=clock())
                _write_json(receipt, data)
        except (OSError, ValueError):
            pass  # its receipt cannot be read: the line above and the ship's log still say it
    runtime = _origin(created)
    if runtime is None:
        return
    from . import servicectl

    try:
        servicectl.append_log(runtime, "scratch-lease", root=str(root), by=created["by"], **row)
    except OSError:
        pass
    path = _alert_path(runtime, root)
    try:
        if alert:
            path.parent.mkdir(mode=0o700, exist_ok=True)
            _write_json(path, dict(root=str(root), left=str(left or root), decision=decision, cause=cause,
                                   until=until, at=clock()))
            return
        try:
            standing = json.loads(path.read_text())
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            standing = {}
        left_before = standing.get("left") if isinstance(standing, dict) else None
        if isinstance(left_before, str) and left_before != str(root) and not scratch_teardown.gone(Path(left_before)):
            return  # a partial removal's tombstone still stands: its alert stays until it is gone
        path.unlink(missing_ok=True)
    except OSError:
        pass


def record_partial(root: Path, created: dict, outcome) -> None:
    """A root the framework made, left partly removed by any teardown: logged and named on its creating ship's
    status line until what is left is gone."""
    _decide(root, created, "not removed whole", outcome.words or "", cause=outcome.cause, left=outcome.left,
            alert=True, timer=False)


def _receipt_blockers(root: Path) -> list[str] | None:
    """What the expiry could not prove, from its receipt; None when the receipt or its list cannot be read."""
    try:
        receipt = json.loads((_scratch_folder(root) / RECEIPT).read_text())
    except (OSError, ValueError):
        return None
    blockers = receipt.get("blockers") if isinstance(receipt, dict) else None
    if not isinstance(blockers, list) or not all(isinstance(item, str) for item in blockers):
        return None
    return blockers


def _proofs(identity: list[int], created: dict, expected: dict, state: dict):
    """The lease's own proofs for its final removal, read under the removal lock from the record as it is now: the
    creation evidence and the armed deadline passed, read again from the record; the expiry's receipt with nothing
    it could not prove; no dated reason still running; the same bound ships at the same identities; each ship's
    service not running, each pinned server ended by its pid and start, and no server answering at a ship's socket.
    Nothing is signalled: a proof that fails keeps the root. ``state`` gets a dated reason's end and words."""
    from . import scratch_teardown, servicectl, stop_barrier

    def proved(scratch: pool_fence.Scratch) -> tuple[list[str], str | None]:
        state.clear()
        if scratch.data["root"]["identity"] != identity or pool_fence.created(scratch) != created:
            return ["its record is not the one its lease was made with"], scratch_teardown.CAUSE_CHANGED
        try:
            lease = _lease(scratch)
        except ShipError:
            return ["its lease cannot be read"], scratch_teardown.CAUSE_UNREADABLE
        if lease["deadline"] is None or clock() < lease["deadline"]:
            return ["its lease's deadline has not passed"], scratch_teardown.CAUSE_CHANGED
        blockers = _receipt_blockers(scratch.root)
        if blockers is None:
            return ["its expiry's receipt is missing or unreadable"], scratch_teardown.CAUSE_UNREADABLE
        if blockers:
            state["final"] = True
            return [f"its expiry could not prove: {item}" for item in blockers], scratch_teardown.CAUSE_RUNNING
        if (hold := scratch_teardown.held_until(scratch)) is not None and clock() < hold[0]:
            state.update(until=hold[0], reason=hold[1])
            return [f"kept until its retained reason ends: {hold[1]}"], DATED
        ships = {name: entry for name, entry in scratch.data["ships"].items() if isinstance(entry, dict)}
        if ({name: entry.get("identity") for name, entry in ships.items()} != expected
                or len(ships) != len(scratch.data["ships"])):
            return ["its bound ships are not the ones its lease ended"], scratch_teardown.CAUSE_CHANGED
        reasons = []
        for name, entry in ships.items():
            folder = scratch.root / name
            if not _same_folder(folder, entry):
                return [f"{folder} is not the bound folder"], scratch_teardown.CAUSE_CHANGED
            try:
                if servicectl.alive(folder / "runtime"):
                    reasons.append(f"{folder}: its service runs")
                elif (barrier := stop_barrier.read(folder / "runtime")) and stop_barrier.remaining(barrier):
                    reasons.append(f"{folder}: its service's stop left processes running")
            except (OSError, ShipError):
                reasons.append(f"{folder}: its service could not be read")
            servers = entry.get("servers") or []
            for pin in servers:
                if (not isinstance(pin, dict) or not isinstance(pin.get("pid"), int)
                        or not isinstance(pin.get("start"), str) or _alive(pin["pid"], pin["start"])):
                    reasons.append(f"{folder}: a pinned server is not proved ended")
            socket = entry.get("socket")
            if socket and Path(socket).is_absolute() and not scratch_teardown.gone(Path(socket)):
                if _socket_owned(Path(socket)) is not None or _answering(Path(socket)) is not None:
                    reasons.append(f"{folder}: a server may still answer at {socket}")
        return reasons, scratch_teardown.CAUSE_RUNNING if reasons else None

    return proved


def conclude(root: Path, first: pool_fence.Scratch, *, identity: list[int] | None = None,
             created: dict | None | bool = False) -> str:
    """After the expiry: remove the root the framework made, or say why it stays, once. Every proof is read again
    under the removal lock (scratch_teardown.removal): the root, its creation and lease, the expiry's own unproved
    findings, a dated reason, its bound ships by identity, their services and servers, every seat's program end and
    renewal, every hold. A dated retained reason delays the removal to its end. A root kept only for a program still
    ending is read again every POLL for REMOVAL_RETRY, and named at once. Anything else keeps the root, named. A
    folder the framework did not make is never removed. ``first`` is the latest reading of the leased root: its bound
    ships are the ones every proof requires; ``identity`` and ``created`` are what the timer pinned at its start."""
    from . import scratch_teardown

    root = Path(os.path.abspath(root))
    identity = first.data["root"]["identity"] if identity is None else identity  # pinned by the timer when given
    created = pool_fence.created(first) if created is False else created
    if created is None:
        _decide(root, None, "not framework-created",
                "the folder was not made by the framework (a project marked by a user, or a record older than the "
                "evidence); it is never removed by its lease", identity=identity)
        return "kept: not framework-created"
    expected = {name: entry.get("identity") for name, entry in first.data["ships"].items() if isinstance(entry, dict)}
    retry_end, announced, state = None, None, {}
    while True:
        try:
            proofs = _proofs(identity, created, expected, state)
            outcome = scratch_teardown.removal(root, identity=identity, before=proofs)
        except Exception as error:  # the last bound: an unreadable step keeps the root, named, never ends the timer
            outcome = scratch_teardown.Removal([], scratch_teardown.retained_words(root, [f"{type(error).__name__}"]),
                                               left=root, cause=scratch_teardown.CAUSE_UNREADABLE)
        if outcome.words is None:
            if outcome.gone_before:
                _decide(root, created, "already removed", "the folder was already gone, removed by its own teardown",
                        identity=identity)
                return "already removed"
            _decide(root, created, "removed", "every proof held again; the folder was removed", identity=identity)
            return "removed"
        if outcome.cause == DATED and "until" in state:
            until = state["until"]
            if announced != ("delayed", until):
                announced = ("delayed", until)
                _decide(root, created, "delayed", outcome.words, identity=identity, cause=DATED, until=until,
                        alert=True)
            sleep(max(0.0, min(POLL, until - clock())))
            continue
        if outcome.transient:
            retry_end = clock() + REMOVAL_RETRY if retry_end is None else retry_end
            if clock() < retry_end:
                if announced != ("waiting", retry_end):
                    announced = ("waiting", retry_end)
                    _decide(root, created, "waiting", outcome.words, identity=identity, cause=outcome.cause,
                            until=retry_end, left=outcome.left, alert=True)
                sleep(max(0.0, min(POLL, retry_end - clock())))
                continue
        if outcome.cause == scratch_teardown.CAUSE_PARTIAL:
            return "not removed whole"  # removal() recorded it, with what is left, as it does for any teardown
        _decide(root, created, "kept", outcome.words, identity=identity, cause=outcome.cause, left=outcome.left,
                alert=True)
        return f"kept: {outcome.cause}"


def alerts(runtime: Path) -> list[str]:
    """The creating ship's current scratch alerts, from their own small files (never its log): each root kept, not
    removed whole, still waiting for a program's end, or past its retained reason's end. A root whose folder is gone
    no longer alerts; a path that cannot be read is never taken for gone. Fixed words, no error's text."""
    from . import scratch_teardown

    folder = Path(runtime) / ALERTS
    try:
        names = sorted(entry for entry in os.listdir(folder) if entry.endswith(".json"))
    except FileNotFoundError:
        return []
    except OSError:
        return [f"scratch alerts unreadable at {folder}"]
    words = []
    for name in names[:ALERT_LIMIT]:
        try:
            with open(folder / name, "rb") as stream:
                row = json.loads(stream.read(ALERT_BYTES + 1))
            root, left = Path(row["root"]), Path(row["left"])
        except (OSError, ValueError, KeyError, TypeError):
            words.append(f"scratch alert unreadable: {folder / name}")
            continue
        try:
            left.lstat()
        except FileNotFoundError:
            continue  # resolved: what was left is gone
        except OSError:
            words.append(f"scratch {root}: its folder cannot be read")
            continue
        decision, until = row.get("decision"), row.get("until")
        if decision == "delayed":
            if _number(until) and clock() < until:
                continue  # a dated reason still keeps it: not yet an alert
            words.append(f"scratch {root}: kept past its retained reason's end")
        elif decision == "waiting":
            words.append(f"scratch {root}: kept, {scratch_teardown.CAUSE_ENDING}; read again until "
                         + (time.strftime('%H:%M', time.localtime(until)) if _number(until) else "its bound"))
        elif decision == "not removed whole":
            words.append(f"scratch {root}: not removed whole; what is left stays at {left}")
        else:
            cause = row.get("cause") if row.get("cause") in scratch_teardown.CAUSES else "not proved"
            words.append(f"scratch {root}: kept, {cause}")
    if len(names) > ALERT_LIMIT:
        words.append(f"{len(names) - ALERT_LIMIT} more scratch alerts in {folder}")
    return words
