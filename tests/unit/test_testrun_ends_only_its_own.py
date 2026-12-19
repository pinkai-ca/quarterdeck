"""The test tool ends only what its run started.

A service record can't lead it to end anything outside its run: no stop of the ship's own runs, and a service is ended
only when its own command line proves it is a service of a ship in the run's scratch, the very one its record names;
then it and its tree are ended by handle. And a step's session is signalled only while its leader is held uncollected,
each member by its own handle, read again in that session.

Every process here is a stand-in this test starts itself; each is ended in the end only through a handle the test opened
on it after checking its start."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.testrunner import procs, run, services
from tests.testrunner.run import Refused

BOUND = 30  # seconds for an awaited event to happen at all; never a measure of speed


def wait_for(predicate, seconds=BOUND):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if (value := predicate()):
            return value
        time.sleep(0.02)
    raise AssertionError('TIMED-OUT')


def started(argv, **kwargs) -> subprocess.Popen:
    process = subprocess.Popen(argv, **kwargs)
    wait_for(lambda: procs.start_time(process.pid))
    return process


def end_own(pid: int, start: str | None) -> None:
    """End a stand-in this test started (or its own stand-in started), only through a handle on that exact process."""
    if start is None:
        return
    handle = procs.hold(pid, start)
    if handle is not None:
        try:
            procs.send(handle, signal.SIGKILL)
        finally:
            os.close(handle)


SERVICE = r"""
import subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
Path(sys.argv[1]).write_text(str(child.pid))
time.sleep(600)
"""


def service_stand_in(tmp_path: Path, ship: Path, *, name='service'):
    """A stand-in whose command line is a service of ``ship``'s form, with a child of its own."""
    note = tmp_path / f'child-{secrets_hex()}'
    process = started([sys.executable, '-c', SERVICE, str(note), '--ship', str(ship), name], start_new_session=True)
    child = int(wait_for(lambda: note.exists() and note.read_text()))
    return process, procs.start_time(process.pid), child, wait_for(lambda: procs.start_time(child))


def secrets_hex():
    import secrets
    return secrets.token_hex(6)


def record(folder: Path, **data):
    folder.mkdir(exist_ok=True)
    (folder / f"{data['pid']}-{data['start']}.json").write_text(json.dumps(data))


@pytest.fixture
def scratch(tmp_path):
    ship = tmp_path / 'scratch' / 'ship'
    ship.mkdir(parents=True)
    return tmp_path / 'scratch', ship


# -- 1. a service record ends nothing outside its run ----------------------------------------------------------------

def test_the_runs_own_leftover_service_and_its_child_are_ended_by_handle(tmp_path, scratch, monkeypatch):
    monkeypatch.setattr(services, 'STOP_SECONDS', 0.5)  # the stand-in ignores nothing, but its grace need not be long
    root, ship = scratch
    process, start, child, child_start = service_stand_in(tmp_path, ship)
    try:
        stopped = services.stop(tmp_path / 'records', root)
        assert stopped['outcome'] == 'stopped', 'OWN-SERVICE-LEFT'
        assert procs.alive({process.pid: start, child: child_start}) == {}, 'OWN-SERVICE-LEFT'
    finally:
        end_own(child, child_start)
        end_own(process.pid, start)
        process.wait()


def test_a_planted_record_never_runs_its_named_program_or_stop(tmp_path, scratch, monkeypatch):
    monkeypatch.setattr(services, 'STOP_SECONDS', 0.5)
    root, ship = scratch
    marker = tmp_path / 'marker'
    package = tmp_path / 'package' / 'quarterdeck'
    package.mkdir(parents=True)
    (package / '__init__.py').write_text('')
    (package / 'servicectl.py').write_text(f'def stop(runtime):\n    open({str(marker)!r}, "w").write("ran")\n')
    fake = tmp_path / 'fake-python'
    fake.write_text(f'#!/bin/sh\necho ran > {marker}\n')
    fake.chmod(0o755)
    process, start, child, child_start = service_stand_in(tmp_path, ship)
    try:
        record(tmp_path / 'records', ship=str(ship), runtime='/', pid=process.pid, start=start,
               python=str(fake), package=str(package.parent))
        services.stop(tmp_path / 'records', root)
        assert not marker.exists(), 'NAMED-CODE-RAN'
    finally:
        end_own(child, child_start)
        end_own(process.pid, start)
        process.wait()


@pytest.mark.parametrize('planted', ['not a service', 'another ship', 'outside the scratch'])
def test_a_record_naming_a_process_that_is_not_its_service_never_signals_it(tmp_path, scratch, planted):
    root, ship = scratch
    other = root / 'other'
    other.mkdir()
    if planted == 'not a service':
        argv = [sys.executable, '-c', 'import time; time.sleep(600)']
    elif planted == 'another ship':
        argv = [sys.executable, '-c', 'import time; time.sleep(600)', '--ship', str(other), 'service']
    else:
        elsewhere = tmp_path / 'elsewhere'
        elsewhere.mkdir()
        argv = [sys.executable, '-c', 'import time; time.sleep(600)', '--ship', str(elsewhere), 'service']
    process = started(argv, start_new_session=True)
    start = procs.start_time(process.pid)
    try:
        record(tmp_path / 'records', ship=str(ship), pid=process.pid, start=start)
        stopped = services.stop(tmp_path / 'records', root)
        named = [entry for entry in stopped['entries'] if entry.get('pid') == process.pid and 'record' in entry]
        assert named and named[0]['outcome'] == 'held', 'PLANTED-NOT-HELD'
        assert process.poll() is None and procs.alive({process.pid: start}), 'PLANTED-SIGNALLED'
        assert stopped['outcome'] == 'held', 'CLEANUP-NOT-HELD'
    finally:
        end_own(process.pid, start)
        process.wait()


def test_a_number_now_another_process_is_never_held(tmp_path, scratch, monkeypatch):
    """Simulated: once its handle is open, the recorded number reads as a later start: it is another process now."""
    root, ship = scratch
    process, start, child, child_start = service_stand_in(tmp_path, ship)
    real = procs.stat_fields
    try:
        def later(pid):
            fields = real(pid)
            if pid == process.pid and fields:
                fields = [*fields[:19], str(int(fields[19]) + 1), *fields[20:]]
            return fields
        monkeypatch.setattr(procs, 'stat_fields', later)
        assert procs.hold(process.pid, start) is None, 'REUSED-NUMBER-HELD'
        monkeypatch.setattr(procs, 'stat_fields', real)
        assert procs.alive({process.pid: start, child: child_start}), 'REUSED-NUMBER-SIGNALLED'
    finally:
        monkeypatch.setattr(procs, 'stat_fields', real)
        end_own(child, child_start)
        end_own(process.pid, start)
        process.wait()


def test_an_unrelated_process_of_this_test_is_never_in_a_services_tree(tmp_path, scratch, monkeypatch):
    monkeypatch.setattr(services, 'STOP_SECONDS', 0.5)
    root, ship = scratch
    process, start, child, child_start = service_stand_in(tmp_path, ship)
    unrelated = started([sys.executable, '-c', 'import time; time.sleep(600)'], start_new_session=True)
    unrelated_start = procs.start_time(unrelated.pid)
    try:
        services.stop(tmp_path / 'records', root)
        assert unrelated.poll() is None and procs.alive({unrelated.pid: unrelated_start}), 'UNRELATED-SIGNALLED'
    finally:
        for pid, each in ((child, child_start), (process.pid, start), (unrelated.pid, unrelated_start)):
            end_own(pid, each)
        process.wait()
        unrelated.wait()


# -- 2. a step's session: its leader held uncollected, every member by handle -----------------------------------------

STEP = r"""
import os, subprocess, sys, time
from pathlib import Path
stay = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
left = subprocess.Popen([sys.executable, '-c', 'import os, time; os.setsid(); time.sleep(600)'])
Path(sys.argv[1]).write_text(f'{stay.pid} {left.pid}')
if sys.argv[2] == 'exit':
    os._exit(0)
time.sleep(600)
"""


def step(tmp_path, mode):
    note = tmp_path / f'step-{secrets_hex()}'
    process = started([sys.executable, '-c', STEP, str(note), mode], start_new_session=True)
    stay, left = map(int, wait_for(lambda: note.exists() and note.read_text().split()))
    starts = {pid: wait_for(lambda pid=pid: procs.start_time(pid)) for pid in (stay, left)}
    wait_for(lambda: procs.stat_fields(left) and procs.stat_fields(left)[3] == str(left))  # it has left the session
    return process, os.pidfd_open(process.pid), stay, left, starts


def runner():
    worker = run.Runner.__new__(run.Runner)  # only the session methods are used
    worker.trial = None
    return worker


def cleanup(process, handle, starts):
    for pid, start in starts.items():
        end_own(pid, start)
    procs.send(handle, signal.SIGKILL)
    os.close(handle)
    try:
        process.wait(timeout=BOUND)
    except ChildProcessError:
        pass


def test_a_finished_steps_members_are_ended_by_handle_while_its_leader_is_held(tmp_path):
    process, handle, stay, left, starts = step(tmp_path, 'exit')
    try:
        wait_for(lambda: runner().ended(process, handle))  # exited, not collected
        assert process.returncode is None, 'LEADER-COLLECTED'
        assert runner().sweep(process, handle) == 1, 'MEMBER-NOT-FOUND'
        assert not procs.alive({stay: starts[stay]}), 'MEMBER-LEFT'
        assert procs.alive({left: starts[left]}), 'OUTSIDE-SESSION-SIGNALLED'  # it left the session: not the step's
    finally:
        cleanup(process, handle, starts)


def test_a_stopped_step_ends_its_session_by_handle(tmp_path, monkeypatch):
    monkeypatch.setattr(run, 'GRACE', 1)
    process, handle, stay, left, starts = step(tmp_path, 'stay')
    try:
        runner().stop_group(process, handle)
        assert not procs.alive({stay: starts[stay]}) and runner().ended(process, handle), 'SESSION-LEFT'
        assert procs.alive({left: starts[left]}), 'OUTSIDE-SESSION-SIGNALLED'
    finally:
        cleanup(process, handle, starts)


def test_a_leader_collected_elsewhere_signals_nothing_and_holds(tmp_path):
    process, handle, stay, left, starts = step(tmp_path, 'exit')
    try:
        os.waitpid(process.pid, 0)  # collected by someone else: its number may be another's now
        with pytest.raises(Refused):
            runner().sweep(process, handle)
        assert procs.alive({stay: starts[stay]}), 'SIGNALLED-WITHOUT-PROOF'
    finally:
        for pid, start in starts.items():
            end_own(pid, start)
        os.close(handle)


def test_a_member_that_is_now_in_another_session_is_never_signalled(tmp_path, monkeypatch):
    """Simulated: once its handle is open, the member reads as in another session: its number is another's now."""
    process, handle, stay, left, starts = step(tmp_path, 'exit')
    real = procs.stat_fields
    try:
        wait_for(lambda: runner().ended(process, handle))
        opened = []
        real_hold = procs.hold

        def hold(pid, start):
            found = real_hold(pid, start)
            if found is not None:
                opened.append(pid)
            return found

        def moved(pid):
            fields = real(pid)
            if pid == stay and fields and pid in opened:
                fields = [*fields[:3], str(int(fields[3]) + 1), *fields[4:]]
            return fields
        monkeypatch.setattr(procs, 'hold', hold)
        monkeypatch.setattr(procs, 'stat_fields', moved)
        runner().signal_session(process, handle, signal.SIGKILL)
        monkeypatch.setattr(procs, 'stat_fields', real)
        assert procs.alive({stay: starts[stay]}), 'MOVED-MEMBER-SIGNALLED'
    finally:
        monkeypatch.setattr(procs, 'stat_fields', real)
        cleanup(process, handle, starts)


def test_the_step_loop_never_collects_its_leader_before_the_sweep():
    """The runner's own code: no Popen.poll(), wait(), communicate(), terminate(), kill() or send_signal() on a step's
    leader before its sweep; it is collected only after, by one wait()."""
    import inspect
    source = inspect.getsource(run.Runner.execute)
    forbidden = [word for word in ('.poll(', '.communicate(', '.terminate(', '.kill(', '.send_signal(')
                 if word in source]
    assert forbidden == [], 'LEADER-COLLECTED'
    assert source.index('self.sweep(process, handle)') < source.index('process.wait()'), 'LEADER-COLLECTED'
    for name in ('stop_group', 'sweep', 'signal_session', 'ended'):
        body = inspect.getsource(getattr(run.Runner, name))
        assert not any(word in body for word in ('.poll(', '.wait(', 'killpg', 'os.kill(')), 'SIGNAL-BY-NUMBER'


# -- a process that can't be held is never counted as ended -------------------------------------------------------------

def no_handles(monkeypatch, only=None):
    """pidfd_open fails as it does with no free descriptors: for every process, or only for ``only``'s pids."""
    import errno
    real = os.pidfd_open

    def failing(pid, *args):
        if only is None or pid in only():
            raise OSError(errno.EMFILE, 'Too many open files')
        return real(pid, *args)
    monkeypatch.setattr(os, 'pidfd_open', failing)
    return real


def test_a_stopped_step_whose_members_cant_be_held_is_held_not_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(run, 'GRACE', 0.2)
    process, handle, stay, left, starts = step(tmp_path, 'stay')
    real = no_handles(monkeypatch)
    try:
        with pytest.raises(Refused):
            runner().stop_group(process, handle)
        assert procs.alive({stay: starts[stay]}), 'UNHELD-SIGNALLED'
    finally:
        monkeypatch.setattr(os, 'pidfd_open', real)
        cleanup(process, handle, starts)


def test_a_finished_step_whose_members_cant_be_held_holds_the_run(tmp_path, monkeypatch):
    process, handle, stay, left, starts = step(tmp_path, 'exit')
    try:
        wait_for(lambda: runner().ended(process, handle))
        real = no_handles(monkeypatch)
        with pytest.raises(Refused):
            runner().sweep(process, handle)
        monkeypatch.setattr(os, 'pidfd_open', real)
        assert procs.alive({stay: starts[stay]}), 'UNHELD-SIGNALLED'
    finally:
        cleanup(process, handle, starts)


def test_a_service_child_that_cant_be_held_leaves_the_service_held(tmp_path, scratch, monkeypatch):
    monkeypatch.setattr(services, 'STOP_SECONDS', 0.5)
    root, ship = scratch
    process, start, child, child_start = service_stand_in(tmp_path, ship)
    real = no_handles(monkeypatch, only=lambda: {child})
    try:
        stopped = services.stop(tmp_path / 'records', root)
        monkeypatch.setattr(os, 'pidfd_open', real)
        [entry] = [entry for entry in stopped['entries'] if entry.get('pid') == process.pid]
        assert entry['outcome'] == 'held' and child in entry['left'], 'UNHELD-COUNTED-ENDED'
        assert stopped['outcome'] == 'held', 'CLEANUP-NOT-HELD'
        assert procs.alive({child: child_start}), 'UNHELD-SIGNALLED'
    finally:
        monkeypatch.setattr(os, 'pidfd_open', real)
        end_own(child, child_start)
        end_own(process.pid, start)
        process.wait()


STARTED = r"""
import subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
Path(sys.argv[1]).write_text(f'{child.pid}')
time.sleep(600)
"""


def test_a_step_started_without_a_handle_is_ended_and_holds_the_run(tmp_path, monkeypatch):
    note = tmp_path / 'started'
    real = os.pidfd_open

    def failing(pid, *args):  # once the stand-in has started its child, as a full descriptor table would refuse
        wait_for(note.exists)
        import errno
        raise OSError(errno.EMFILE, 'Too many open files')
    monkeypatch.setattr(os, 'pidfd_open', failing)
    monkeypatch.setattr(run, 'write_json', lambda *args, **kwargs: None)
    monkeypatch.setattr(run.clean, 'record', lambda *args, **kwargs: None)
    worker = runner()
    worker.console = (tmp_path / 'console').open('w')
    worker.lock = os.open('/dev/null', os.O_RDONLY)
    worker.state, worker.scratch_fd, worker.root, worker.run, worker.survivors = {}, None, None, 'synthetic', 0
    child = None
    try:
        with pytest.raises(Refused):
            worker.execute([sys.executable, '-c', STARTED, str(note)], env=dict(os.environ), cwd=tmp_path,
                           title='synthetic')
        monkeypatch.setattr(os, 'pidfd_open', real)
        leader, leader_start = worker.state['groups'][0]
        assert not procs.alive({leader: leader_start}), 'UNHELD-STEP-LEFT'
        child = int(note.read_text())
        assert procs.alive({child: procs.start_time(child)}), 'CHILD-COUNTED-ENDED'  # not proved ended: the run holds
    finally:
        monkeypatch.setattr(os, 'pidfd_open', real)
        if child is not None:
            end_own(child, procs.start_time(child))
        worker.console.close()
        os.close(worker.lock)
