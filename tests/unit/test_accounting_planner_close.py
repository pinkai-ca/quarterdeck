"""Retiring the planner always closes its files and reaps a delayed exit next pass."""

import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck.accounting_slices import Driver
from .test_accounting_slices import world

# A planner stand-in tied to its parent, as worker() is: it arms SIGKILL as its parent-death signal and checks that its
# parent is still the one given before it stops itself, and otherwise exits without stopping.
TIED_STOPPED = ('import ctypes, os, signal, sys; '
                'armed = ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) == 0 and os.getppid() == int(sys.argv[1]); '
                'signal.raise_signal(signal.SIGSTOP) if armed else sys.exit(3)')


def tied_stopped_child(plan):
    child = subprocess.Popen([sys.executable, '-c', TIED_STOPPED, str(os.getpid())],
                             stdin=subprocess.PIPE, stdout=plan, stderr=subprocess.DEVNULL)
    status = os.waitpid(child.pid, os.WUNTRACED)[1]
    if not os.WIFSTOPPED(status):
        child.returncode = os.waitstatus_to_exitcode(status)
        child.stdin.close()
        pytest.fail('the planner stand-in exited before stopping: its parent-death signal was not armed')
    return child


@pytest.mark.parametrize('reap_with', ['step', 'close'])
def test_delayed_killed_child_is_closed_now_and_reaped_on_next_pass(tmp_path, monkeypatch, reap_with):
    svc, _, _, _ = world(tmp_path, monkeypatch)
    driver = Driver()
    plan = tempfile.TemporaryFile(dir=svc.runtime)
    child = subprocess.Popen(
        [sys.executable, '-c', 'import signal; signal.raise_signal(signal.SIGSTOP)'],
        stdin=subprocess.PIPE, stdout=plan, stderr=subprocess.DEVNULL)
    exited = os.pidfd_open(child.pid)
    exit_ready = select.poll()
    exit_ready.register(exited, select.POLLIN)
    poll, kill, wait = child.poll, child.kill, child.wait
    killed, deferred = False, False
    waits, kill_polls = [], []

    def delayed_poll():
        nonlocal deferred
        if killed:
            kill_polls.append(True)
            if not deferred:
                deferred = True
                return None  # the first post-kill reading cannot confirm the exit yet
        return poll()

    def killed_now():
        nonlocal killed
        kill()
        killed = True

    def waited(timeout=None):
        waits.append(timeout)
        raise subprocess.TimeoutExpired(child.args, timeout)

    try:
        # A stopped child cannot handle terminate; inject the wait's timeout outcome.
        assert os.WIFSTOPPED(os.waitpid(child.pid, os.WUNTRACED)[1])
        monkeypatch.setattr(child, 'poll', delayed_poll)
        monkeypatch.setattr(child, 'kill', killed_now)
        monkeypatch.setattr(child, 'wait', waited)
        driver.process, driver.plan, driver.plan_offset = child, plan, 123
        driver.close()
        assert waits == [0.2], 'there must be no second blocking wait after kill'
        assert len(kill_polls) == 1, 'one non-blocking exit reading immediately after kill'
        assert driver.process is driver.plan is None and driver.plan_offset == 0
        assert child.stdin.closed and plan.closed
        assert driver.reaping == [child], 'an unconfirmed exit keeps its process handle'

        # Exit readiness does not reap: the next service pass must collect the zombie.
        exit_ready.poll()
        state = Path(f'/proc/{child.pid}/stat').read_text().rsplit(') ', 1)[1].split()[0]
        assert state == 'Z'
        if reap_with == 'step':
            # Even a step that has no new accounting job must collect the old exit.
            monkeypatch.setattr(type(driver.gate), 'allowed', lambda *args, **kwargs: False)
            driver.step(svc)
        else:
            driver.close()
        assert driver.reaping == [] and child.returncode == -signal.SIGKILL
        with pytest.raises(ChildProcessError):
            os.waitpid(child.pid, os.WNOHANG)
        assert not Path(f'/proc/{child.pid}').exists()
        assert child.stdin.closed and plan.closed
        assert driver.process is driver.plan is None
    finally:
        # Use the native methods so a failed assertion never leaves our stopped child behind.
        if poll() is None:
            kill()
        exit_ready.poll()
        wait()
        os.close(exited)
        child.stdin.close()
        plan.close()
        driver.close()
        svc.ledger.close()


def test_unexpected_wait_error_still_releases_both_files_and_the_process_slot(tmp_path):
    driver = Driver()
    stdin, plan = tempfile.TemporaryFile(dir=tmp_path), tempfile.TemporaryFile(dir=tmp_path)
    child = SimpleNamespace(returncode=None, stdin=stdin, poll=Mock(return_value=None),
                            terminate=Mock(), wait=Mock(side_effect=OSError('synthetic wait failure')),
                            kill=Mock())
    driver.process, driver.plan = child, plan
    try:
        with pytest.raises(OSError, match='synthetic wait failure'):
            driver.close()
        assert stdin.closed and plan.closed
        assert driver.process is driver.plan is None
        assert driver.reaping == [child]
        child.returncode = 0
        child.poll.return_value = 0
        driver.close()
        assert driver.reaping == []
    finally:
        stdin.close()
        plan.close()


def test_a_stopping_close_waits_for_the_killed_child_and_reaps_it(tmp_path, monkeypatch):
    """The service's stop: the first exit reading after the kill sees nothing yet, and the stop's one bound reaps it."""
    from quarterdeck import accounting_slices
    monkeypatch.setattr(accounting_slices, 'STOP_REAP', 30)  # the bound's value is pinned on an injected clock below
    driver = Driver()
    plan = tempfile.TemporaryFile(dir=tmp_path)
    child = tied_stopped_child(plan)  # stopped: it cannot exit on terminate
    poll, kill, wait = child.poll, child.kill, child.wait
    killed, deferred = False, False
    waits = []

    def delayed_poll():
        nonlocal deferred
        if killed and not deferred:
            deferred = True
            return None  # the one non-blocking reading after the kill cannot confirm the exit
        return poll()

    def killed_now():
        nonlocal killed
        kill()
        killed = True

    def recorded_wait(timeout=None):
        waits.append(timeout)
        return wait(timeout=timeout)

    try:
        monkeypatch.setattr(child, 'poll', delayed_poll)
        monkeypatch.setattr(child, 'kill', killed_now)
        monkeypatch.setattr(child, 'wait', recorded_wait)
        driver.process, driver.plan, driver.plan_offset = child, plan, 123
        assert driver.close(stopping=True) is True
        assert deferred, 'the first reading after the kill was the deferred one'
        # The 0.2 s wait after terminate; then the stop's pass reads it once more and waits only if it must.
        assert waits[0] == 0.2 and len(waits) <= 2 and all(0 < timeout <= 30 for timeout in waits[1:])
        assert child.returncode == -signal.SIGKILL and driver.reaping == []
        with pytest.raises(ChildProcessError):
            os.waitpid(child.pid, os.WNOHANG)
        assert not Path(f'/proc/{child.pid}').exists()
        assert child.stdin.closed and plan.closed
        assert driver.process is driver.plan is None and driver.plan_offset == 0
    finally:
        # The native methods, so that a failed assertion never leaves the stopped child behind.
        if child.returncode is None:
            kill()
            wait()
        child.stdin.close()
        plan.close()


class Unconfirmed:
    """A planner handle on an injected clock: each wait takes the time it says, and only a retiree ever exits."""

    def __init__(self, name, clock, calls, folder, *, exits_after=None, exits_at=None):
        self.name, self.clock, self.calls, self.exits_after, self.exits_at = name, clock, calls, exits_after, exits_at
        self.returncode, self.signals = None, []
        self.stdin = tempfile.TemporaryFile(dir=folder)

    def poll(self):
        if self.returncode is None and self.exits_at is not None and self.clock.now >= self.exits_at:
            self.returncode = -signal.SIGKILL  # it exited on its own while something else was waited for
        return self.returncode

    def terminate(self):
        self.signals.append('TERM')

    def kill(self):
        self.signals.append('KILL')

    def wait(self, timeout=None):
        self.calls.append((self.name, timeout))
        if self.exits_after is not None and timeout >= self.exits_after:
            self.clock.now += self.exits_after
            self.returncode = -signal.SIGKILL
            return self.returncode
        self.clock.now += timeout
        raise subprocess.TimeoutExpired(self.name, timeout)


def test_earlier_retirees_and_the_killed_child_share_the_one_stop_deadline(tmp_path, monkeypatch):
    from quarterdeck import accounting_slices
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(accounting_slices, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    calls = []
    retiree = Unconfirmed('retiree', clock, calls, tmp_path, exits_after=0.3)
    current = Unconfirmed('current', clock, calls, tmp_path)
    plan = tempfile.TemporaryFile(dir=tmp_path)
    driver = Driver()
    driver.reaping.append(retiree)
    driver.process, driver.plan = current, plan
    try:
        assert accounting_slices.STOP_REAP == 0.5
        assert driver.close(stopping=True) is False
        # The 0.2 s wait after terminate, then one shared 0.5 s: the retiree takes 0.3 of it, the current child gets
        # what is left, never a fresh 0.5.
        assert [name for name, _ in calls] == ['current', 'retiree', 'current']
        assert calls[0][1] == 0.2 and calls[1][1] == 0.5
        assert calls[2][1] == pytest.approx(0.2)
        assert retiree.signals == [] and current.signals == ['TERM', 'KILL'], 'no signal beyond the one kill'
        assert driver.reaping == [current], 'an unconfirmed child is kept'
        assert current.stdin.closed and plan.closed and driver.process is driver.plan is None
        # An ordinary close keeps its one non-blocking reading: no wait for the child still kept.
        before = len(calls)
        assert driver.close() is False
        assert len(calls) == before and driver.reaping == [current]
        current.returncode = -signal.SIGKILL
        assert driver.close() is True and driver.reaping == []
    finally:
        retiree.stdin.close()
        current.stdin.close()
        plan.close()


def test_a_retiree_that_spends_the_deadline_leaves_the_others_one_reading_each(tmp_path, monkeypatch):
    """The first retiree uses up the whole bound; another exits behind it meanwhile and is collected without a wait, and
    a third still running is kept without one."""
    from quarterdeck import accounting_slices
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(accounting_slices, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    calls = []
    first = Unconfirmed('first', clock, calls, tmp_path)
    behind = Unconfirmed('behind', clock, calls, tmp_path, exits_at=0.25)
    third = Unconfirmed('third', clock, calls, tmp_path)
    driver = Driver()
    driver.reaping.extend([first, behind, third])
    try:
        assert accounting_slices.STOP_REAP == 0.5
        assert driver.close(stopping=True) is False
        assert calls == [('first', 0.5)], 'one wait, for the whole bound; none for the children behind it'
        assert behind.returncode == -signal.SIGKILL, 'the child that exited behind it is collected'
        assert driver.reaping == [first, third], 'the unconfirmed handles are kept, in order'
        assert first.signals == behind.signals == third.signals == []
    finally:
        for child in (first, behind, third):
            child.stdin.close()
