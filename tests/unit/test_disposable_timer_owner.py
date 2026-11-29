"""A gate proves a throwaway's lifetime timer without taking its lock: both faces of the probe race, deterministically.

Before, the gate probed ``timer.lock`` by taking it. A new timer that tried its one lock while a probe held it left as a
harmless duplicate, and the gate refused the start: "the throwaway's lifetime timer exited at once". A gate meeting
another gate's probe holding the lock took it for a running timer. Now only timers take the lock, and a gate proves the
owner from timer.json's live pid and start and that process's own write flock on the lock file. Every wait here ends on
its event; SAFETY only guards a hung test.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import disposable_lease as lease, pool_fence, seat as seatmod
from quarterdeck.ship import ShipError
from tests.unit.test_disposable_lease import SAFETY, sleeper, world  # noqa: F401 (world is a fixture)

HOLD_OTHER = ("import fcntl, os, signal, sys; fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600); "
              "fcntl.flock(fd, fcntl.LOCK_EX); print('held', flush=True); signal.pause()")


def scratch(root: Path) -> Path:
    return root / pool_fence.SCRATCH


def name_owner(root: Path, pid: int, start) -> None:
    (scratch(root) / lease.TIMER_RECORD).write_text(json.dumps(dict(pid=pid, start=start, at=1.0)))


def ended(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.kill()
    process.wait(timeout=SAFETY)


def test_an_observer_never_takes_the_timer_lock(world, monkeypatch):
    t = world.throwaway("a")
    lease.admit(t.ship, "service start")  # the fixture's stand-in takes the lock and names itself
    taken = []
    with monkeypatch.context() as patch:
        patch.setattr(lease, "fcntl", SimpleNamespace(flock=lambda *args: taken.append(args), LOCK_EX=0, LOCK_NB=0))
        assert lease.timer_owner(t.root) == os.getpid()
        assert lease.timer_held(t.root)
        (scratch(t.root) / lease.TIMER_RECORD).unlink()
        assert not lease.timer_held(t.root)
    assert taken == [], "a gate observes: the lifetime lock is only ever taken by a timer"


def test_a_busy_observer_or_a_stale_record_is_never_taken_for_a_timer(world, tmp_path):
    """Face two: whatever holds the lock, only a live recorded timer that holds it itself is a timer."""
    t = world.throwaway("a")
    descriptor = lease.take(t.root)  # another holder of the lock, such as an older gate's probe
    others = []
    try:
        assert descriptor is not None
        assert not lease.timer_held(t.root), "a busy lock with no record proves nothing"
        (scratch(t.root) / lease.TIMER_RECORD).write_text("not json")
        assert not lease.timer_held(t.root)
        gone = sleeper()
        start = seatmod.process_start(gone.pid)
        ended(gone)
        name_owner(t.root, gone.pid, start)
        assert not lease.timer_held(t.root), "a stale record: that timer has ended"
        alive = sleeper()
        others.append(alive)
        name_owner(t.root, alive.pid, seatmod.process_start(alive.pid))
        assert not lease.timer_held(t.root), "a live process alone, holding no lock"
        name_owner(t.root, alive.pid, "another start")
        assert not lease.timer_held(t.root), "a pid with another start is another process"
        elsewhere = subprocess.Popen([sys.executable, "-I", "-c", HOLD_OTHER, str(tmp_path / "other.lock")],
                                     stdout=subprocess.PIPE, text=True, start_new_session=True)
        others.append(elsewhere)
        assert elsewhere.stdout.readline() == "held\n"
        name_owner(t.root, elsewhere.pid, seatmod.process_start(elsewhere.pid))
        assert not lease.timer_held(t.root), "a live process holding a lock on another file"
        lease.record_owner(t.root)
        assert lease.timer_owner(t.root) == os.getpid(), "the recorded process holding this lock is the timer"
    finally:
        for process in others:
            ended(process)
        if descriptor is not None:
            os.close(descriptor)
    assert not lease.timer_held(t.root), "the lock given back: the record alone proves nothing"


def test_a_gate_meeting_a_busy_observer_refuses_within_its_bound(world, monkeypatch):
    t = world.throwaway("a")
    descriptor = lease.take(t.root)
    monkeypatch.setattr(lease, "TIMER_WAIT", 0.3)
    monkeypatch.setattr(lease, "spawn", lambda root: SimpleNamespace(pid=None, poll=lambda: lease.DUPLICATE))
    try:
        with pytest.raises(ShipError, match="service start refused: .*did not start within 0.3s"):
            lease.admit(t.ship, "service start")
    finally:
        os.close(descriptor)
    assert "exited with status 3 before it proved its lock" in (scratch(t.root) / lease.TIMER_OUT).read_text()


def test_a_duplicate_child_waits_for_the_timer_that_holds_the_lock(world, monkeypatch):
    """Two gates at once: this gate's child finds the other gate's timer holding the lock and leaves as a duplicate
    before that timer has named itself. The gate waits, within its bound, for that timer's proof."""
    t = world.throwaway("a")
    observations, held = [], []
    recorded = lease._recorded_timer

    def observing(root):
        observations.append(1)
        if len(observations) == 4:  # the other timer names itself only after this child has left
            held.append(lease.take(root))
            lease.record_owner(root)
        return recorded(root)

    monkeypatch.setattr(lease, "_recorded_timer", observing)
    monkeypatch.setattr(lease, "spawn", lambda root: SimpleNamespace(pid=None, poll=lambda: lease.DUPLICATE))
    try:
        lease.admit(t.ship, "service start")
        assert lease.timer_owner(t.root) == os.getpid() and len(observations) >= 4
        assert "exited with status 3 before it proved its lock" in (scratch(t.root) / lease.TIMER_OUT).read_text()
    finally:
        for each in held:
            if each is not None:
                os.close(each)


def test_a_child_that_fails_refuses_at_once_with_its_status(world, monkeypatch):
    t = world.throwaway("a")
    monkeypatch.setattr(lease, "spawn", lambda root: SimpleNamespace(pid=4321, poll=lambda: 1))
    begun = time.monotonic()
    with pytest.raises(ShipError, match=r"timer exited at once with status 1 \(see .*timer\.out\)"):
        lease.admit(t.ship, "service start")
    assert time.monotonic() - begun < lease.TIMER_WAIT, "no wait for a child that failed"
    assert "the timer pid 4321 exited with status 1" in (scratch(t.root) / lease.TIMER_OUT).read_text()


def test_a_child_that_never_proves_itself_is_ended_and_the_start_refused(world, monkeypatch):
    t = world.throwaway("a")
    child = sleeper()  # alive, never taking the lock
    monkeypatch.setattr(lease, "TIMER_WAIT", 0.3)
    monkeypatch.setattr(lease, "spawn", lambda root: child)
    try:
        with pytest.raises(ShipError, match="did not start within 0.3s"):
            lease.admit(t.ship, "service start")
        assert child.returncode is not None, "nothing of a refused start keeps running"
        assert f"the timer pid {child.pid} was ended" in (scratch(t.root) / lease.TIMER_OUT).read_text()
    finally:
        ended(child)


def test_a_timer_already_running_is_proved_and_no_second_one_starts(world, monkeypatch):
    """An armed scratch whose timer runs, named in timer.json as every timer has named itself: the gate proves it and
    starts nothing."""
    t = world.throwaway("a")
    lease.admit(t.ship, "service start")
    monkeypatch.setattr(lease, "spawn", lambda root: pytest.fail("a second timer was started"))
    lease.admit(t.ship, "desk's launch")
    lease.ensure_timer(t.root)


class Unreapable:
    """A child in uninterruptible I/O: SIGKILL is accepted but it does not end within any wait."""

    def __init__(self, kill_error=None):
        self.pid, self.killed, self.waits, self.kill_error = 4242, False, [], kill_error

    def poll(self):
        return None

    def kill(self):
        if self.kill_error is not None:
            raise self.kill_error
        self.killed = True

    def wait(self, timeout=None):
        self.waits.append(timeout)
        assert timeout is not None, "never an unbounded wait"
        raise subprocess.TimeoutExpired("timer", timeout)


@pytest.mark.parametrize("kill_error", [None, PermissionError(1, "denied")])
def test_a_child_that_will_not_end_leaves_the_refusal_standing_within_its_bounds(world, monkeypatch, kill_error):
    t = world.throwaway("a")
    child = Unreapable(kill_error)
    monkeypatch.setattr(lease, "TIMER_WAIT", 0.2)
    monkeypatch.setattr(lease, "STOP_WAIT", 0.1)
    monkeypatch.setattr(lease, "spawn", lambda root: child)
    begun = time.monotonic()
    with pytest.raises(ShipError, match="did not start within 0.2s; nothing was started; its child pid 4242 .*"
                                        "retained for cleanup") as refused:
        lease.admit(t.ship, "service start")
    assert time.monotonic() - begun < SAFETY
    out = (scratch(t.root) / lease.TIMER_OUT).read_text()
    if kill_error is None:
        assert child.killed and child.waits == [0.1]
        assert "had not ended within 0.1s and is retained for cleanup" in str(refused.value) and "4242" in out
    else:
        assert child.waits == [] and "could not be stopped (PermissionError)" in out


FDINFO = "pos:\t0\nflags:\t02100002\nmnt_id:\t{mount}\nino:\t{inode}\n{locks}"
HELD = "lock:\t1: FLOCK  ADVISORY  WRITE 999 00:35:{inode} 0 EOF\n"


def test_the_flock_and_the_file_it_is_on_come_from_one_reading():
    """A descriptor that changes between reads cannot pass: the mount, the inode and the lock's own inode must all be
    the lock file's within the same fdinfo text."""
    good = FDINFO.format(mount=7, inode=55, locks=HELD.format(inode=55))
    assert lease._write_flock_on(good, 7, 55)
    assert not lease._write_flock_on(FDINFO.format(mount=8, inode=55, locks=HELD.format(inode=55)), 7, 55), \
        "the same inode number on another mount is another file"
    assert not lease._write_flock_on(FDINFO.format(mount=7, inode=56, locks=HELD.format(inode=55)), 7, 55)
    assert not lease._write_flock_on(FDINFO.format(mount=7, inode=55, locks=HELD.format(inode=56)), 7, 55), \
        "a lock on another inode"
    assert not lease._write_flock_on(good.replace("WRITE", "READ "), 7, 55)
    assert not lease._write_flock_on(good.replace("FLOCK", "POSIX"), 7, 55)
    assert not lease._write_flock_on(good.replace("1: FLOCK", "1: -> FLOCK"), 7, 55), "a waiter holds nothing"
    assert not lease._write_flock_on(good.replace("ino:\t55\n", ""), 7, 55), "no inode in the reading: unproved"
    assert not lease._write_flock_on(FDINFO.format(mount=7, inode=55, locks=""), 7, 55)


def test_the_gate_reads_the_lock_files_own_mount_and_inode(world):
    t = world.throwaway("a")
    lease.admit(t.ship, "service start")
    identity = lease._lock_identity(t.root)
    mount, inode = lease._lock_mount(t.root, identity)
    assert inode == identity[1] and mount > 0
    assert lease._lock_mount(t.root, (identity[0], identity[1] + 1)) is None, "a replaced file is not the one named"
