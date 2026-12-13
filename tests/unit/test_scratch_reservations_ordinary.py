"""Capacity and lifecycle examples using small modeled filesystems, never memory pressure."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
import socket
import subprocess
import threading
from types import SimpleNamespace

import pytest

from tests.testrunner import clean, cli, layout, owned, procs, scratch
from tests.testrunner.layout import RESULTS, Root, identity, new_run_id, reserve_run_id, write_json
from tests.unit.test_testrun_scratch_memory import stand_in_memory


@pytest.fixture
def capacity(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    project.mkdir()
    subprocess.run(['git', 'init', '-q', str(project)], check=True)
    (project / '.gitignore').write_text('.testruns/\n')
    base = tmp_path / 'memory'
    base.mkdir()
    free = SimpleNamespace(bytes=16 * 1024 ** 3)
    monkeypatch.setattr(scratch, 'candidates', lambda: [base])
    monkeypatch.setattr(scratch, 'filesystem', lambda fd: 'tmpfs')
    stand_in_memory(monkeypatch, base)  # a recorded reservation is reopened by its real reading
    monkeypatch.setattr(os, 'fstatvfs', lambda fd: SimpleNamespace(
        f_bavail=free.bytes, f_frsize=1, f_flag=0))
    root = Root(project)
    try:
        yield root, free
    finally:
        root.close()


def test_two_reservations_fit_and_third_uses_disk(capacity, capsys):
    root, free = capacity
    runs = [reserve_run_id(root) for _ in range(3)]
    assert len(set(runs)) == 3, 'each modeled run owns a distinct result directory'
    selected = [scratch.prepare(root, run) for run in runs]
    assert [row['kind'] for row in selected] == ['tmpfs', 'tmpfs', 'disk']
    assert selected[0]['path'] != selected[1]['path']
    assert all(row['bound_bytes'] == scratch.BOUND for row in selected[:2])
    assert scratch.pending(root) == sorted(runs[:2])
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3
    assert sum('working files on disk:' in line for line in lines) == 1
    assert '8 GiB margin' in lines[-1]
    assert scratch.record(root, runs[2]) is None


def test_concurrent_callers_cannot_promise_the_last_capacity_twice(capacity):
    root, free = capacity
    free.bytes = scratch.BOUND + scratch.MARGIN
    start = threading.Barrier(2)
    def reserve(run):
        start.wait(timeout=10)
        return scratch.prepare(root, run)
    runs = [new_run_id(), new_run_id()]
    with ThreadPoolExecutor(max_workers=2) as workers:
        selected = list(workers.map(reserve, runs))
    assert sorted(row['kind'] for row in selected) == ['disk', 'tmpfs']
    assert len(scratch.pending(root)) == 1


def test_capacity_measurement_is_inside_reservation_lock(capacity, monkeypatch):
    root, free = capacity
    observed = []
    original = os.fstatvfs
    def measure(fd):
        peer = os.open(root.path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(peer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            observed.append(True)
        finally:
            os.close(peer)
        return original(fd)
    monkeypatch.setattr(os, 'fstatvfs', measure)
    assert scratch.prepare(root, new_run_id())['kind'] == 'tmpfs'
    assert len(observed) >= 2  # selection and the fresh admission check


def test_dead_run_retirement_releases_only_its_own_reservation(capacity, monkeypatch):
    root, free = capacity
    dead, live, next_run = [new_run_id() for _ in range(3)]
    scratch.prepare(root, dead)
    scratch.prepare(root, live)
    live_storage = (root.path / RESULTS / live / scratch.RECORD).read_bytes()
    live_fd = scratch.child(root, live)
    live_lock = os.open('lock', os.O_RDWR | os.O_CREAT, 0o600, dir_fd=live_fd)
    fcntl.flock(live_lock, fcntl.LOCK_EX)
    live_file = scratch.path(root, live) / 'work.txt'
    live_file.write_text('still working\n')
    dead_fd = scratch.child(root, dead)
    try:
        (scratch.path(root, dead) / 'lock').touch()
        token = owned.mark(dead_fd)
        state = {'run': dead, 'change': 'finished-example', 'scratch': identity(os.fstat(dead_fd)),
                 'owner': token, 'boot': procs.boot_id(), 'groups': []}
        write_json(dead_fd, 'state.json', state)
        result_fd = root.child(RESULTS, dead)
        try:
            write_json(result_fd, 'result.json', {'run': dead, 'outcome': {'status': 'passed'}})
        finally:
            os.close(result_fd)
        with monkeypatch.context() as patch:
            patch.setattr(layout, '_process_lifetime', lambda pid: None)
            assert clean.retire_within(root, dead) == 0
        assert not scratch.path(root, dead).exists()
        assert scratch.record(root, dead) is None
        assert (root.path / RESULTS / live / scratch.RECORD).read_bytes() == live_storage
        assert live_file.read_text() == 'still working\n'
        assert scratch.pending(root) == [live]
        assert scratch.prepare(root, next_run)['kind'] == 'tmpfs'
    finally:
        os.close(dead_fd)
        os.close(live_lock)
        os.close(live_fd)


def test_each_sampler_measures_its_own_run(capacity):
    root, free = capacity
    runs = [new_run_id(), new_run_id()]
    for run in runs:
        scratch.prepare(root, run)
        os.close(scratch.child(root, run))
    paths = [scratch.path(root, run) for run in runs]
    (paths[0] / 'one').write_bytes(b'a' * 100)
    (paths[1] / 'two').write_bytes(b'b' * 9000)
    monitors = [scratch.Monitor(path) for path in paths]
    for monitor in monitors:
        monitor.check(force=True)
    assert [monitor.peak['files'] for monitor in monitors] == [1, 1]
    assert monitors[0].peak['file_bytes'] < monitors[1].peak['file_bytes']
    assert all(monitor.bound == scratch.BOUND for monitor in monitors)


def test_capacity_fallback_leaves_unused_candidate_bases_empty(capacity, monkeypatch):
    root, free = capacity
    first = new_run_id()
    assert scratch.prepare(root, first)['kind'] == 'tmpfs'
    bases = [root.project.parent / name for name in ('another-memory-base', 'last-memory-base')]
    for base in bases:
        base.mkdir()
    monkeypatch.setattr(scratch, 'candidates', lambda: bases)
    free.bytes = scratch.BOUND + scratch.MARGIN
    assert scratch.prepare(root, new_run_id())['kind'] == 'disk'
    assert all(list(base.iterdir()) == [] for base in bases)
    assert scratch.pending(root) == [first]


def promise(root, *, legacy=False):
    run = reserve_run_id(root)
    scratch.prepare(root, run)
    folder = root.path / RESULTS / run
    if legacy:
        data = scratch.record(root, run)
        for key in ('pid', 'pid_start', 'pidns'):
            del data[key]
        (folder / scratch.RECORD).write_text(json.dumps(data))
    return run, folder


def charge(root):
    return scratch.reserved(root, root.device)


@pytest.mark.parametrize('conflict', ['identity', 'boot', None])
def test_previous_boot_requires_consistent_storage_even_with_matching_ownership(capacity, monkeypatch, conflict):
    root, _ = capacity
    run, folder = promise(root)
    locator = folder / scratch.RECORD
    before = locator.read_bytes()
    saved = scratch.record(root, run)
    clean.record(root, run, {key: saved[key] for key in ('run', 'boot', 'pid', 'pid_start')})
    if conflict == 'identity':
        saved['identity'][1] += 1
    elif conflict == 'boot':
        saved['boot'] = 'different-recorded-boot'
    fd = root.child(RESULTS, run)
    try:
        write_json(fd, 'result.json', {'run': run, 'working_storage': saved, 'outcome': {'status': 'running'}})
    finally:
        os.close(fd)
    monkeypatch.setattr(procs, 'boot_id', lambda: 'new-boot')
    monkeypatch.setattr(layout, '_process_lifetime', lambda pid: pytest.fail('PID belongs to another boot'))
    lines = clean.recover(root, 'another-change')
    assert locator.read_bytes() == before
    if conflict:
        assert any('first result names different storage' in line for line in lines)
        assert charge(root) == scratch.BOUND
        assert not (folder / scratch.RELEASE).exists()
    else:
        assert f'run {run}: reservation released (previous boot)' in lines
        assert charge(root) == 0


def test_lock_only_session_and_socket_survive_a_finished_legacy_run(capacity, monkeypatch, capsys):
    root, free = capacity
    free.bytes = scratch.MARGIN + scratch.BOUND
    run, folder = promise(root, legacy=True)
    scratch_fd = scratch.child(root, run)
    os.close(scratch_fd)
    work = scratch.path(root, run)
    (work / 'lock').touch()
    (work / 'retained').write_text('kept')
    session = folder / 'sessions' / 'one'
    session.mkdir(parents=True)
    (session / 'lock').touch()
    fd = root.child(RESULTS, run)
    try:
        write_json(fd, 'result.json', {'run': run, 'outcome': {'status': 'failed'},
                                      'cleanup': {'outcome': 'held'}})
    finally:
        os.close(fd)
    (folder / 'report.md').write_text('first report')
    evidence = [folder / scratch.RECORD, folder / 'result.json', folder / 'report.md',
                session / 'lock', work / 'lock', work / 'retained']
    before = [(p.stat().st_ino, p.read_bytes()) for p in evidence]
    monkeypatch.chdir(work)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind('endpoint')
        endpoint = (work / 'endpoint').stat().st_ino
        with (session / 'lock').open() as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            clean.reservations(root)
            assert f'run {run}: reservation releasable (run finished)' in capsys.readouterr().out
            assert charge(root) == scratch.BOUND
            lines = clean.recover(root, 'different-change')
            assert f'run {run}: reservation released (run finished)' in lines
            assert charge(root) == 0
            assert scratch.prepare(root, reserve_run_id(root))['kind'] == 'tmpfs'
            with (session / 'lock').open() as peer, pytest.raises(BlockingIOError):
                fcntl.flock(peer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert (work / 'endpoint').stat().st_ino == endpoint
        assert list(session.iterdir()) == [session / 'lock']
        assert [(p.stat().st_ino, p.read_bytes()) for p in evidence] == before


def test_dead_runner_before_setup_frees_only_its_own_capacity(capacity, monkeypatch, capsys):
    root, _ = capacity
    dead, folder = promise(root)
    live, peer = promise(root)
    data = scratch.record(root, dead)
    assert data['pid_start'] == procs.start_time(data['pid'])
    assert data['pidns'] == layout._pid_namespace() and data['boot'] == procs.boot_id()
    data['pid'] = os.getpid() + 1
    (folder / scratch.RECORD).write_text(json.dumps(data))
    lifetime = layout._process_lifetime
    monkeypatch.setattr(layout, '_process_lifetime', lambda pid: None if pid == data['pid'] else lifetime(pid))
    monkeypatch.setattr(cli.gitops, 'resolve', lambda cwd: SimpleNamespace(project=root.project))
    assert cli.main(['reservations'], []) == 0
    lines = capsys.readouterr().out
    assert f'run {dead}: reservation releasable (runner {data["pid"]} exited)' in lines
    assert f'run {live}: reservation held (runner {os.getpid()} still live)' in lines
    assert charge(root) == 2 * scratch.BOUND
    clean.recover(root, 'other')
    assert charge(root) == scratch.BOUND
    assert not (peer / scratch.RELEASE).exists()
    assert scratch.released(root, data)
    assert not scratch.path(root, dead).exists()


def test_reused_pid_is_not_a_live_owner_and_a_live_owner_overrides_a_result(capacity, capsys):
    root, _ = capacity
    run, folder = promise(root)
    fd = root.child(RESULTS, run)
    try:
        write_json(fd, 'result.json', {'run': run, 'outcome': {'status': 'passed'}})
    finally:
        os.close(fd)
    clean.reservations(root, release=True)
    assert charge(root) == scratch.BOUND
    assert 'still live' in capsys.readouterr().out
    (folder / 'result.json').unlink()
    data = scratch.record(root, run)
    data['pid_start'] = str(int(data['pid_start']) - 1)
    (folder / scratch.RECORD).write_text(json.dumps(data))
    clean.reservations(root, release=True)
    assert f'PID {os.getpid()} reused' in capsys.readouterr().out
    assert charge(root) == 0


@pytest.mark.parametrize('case', ['legacy', 'namespace', 'start', 'unreadable', 'guard', 'slot', 'child',
                                  'group', 'changed', 'conflict'])
def test_uncertain_or_busy_promises_stay_charged(capacity, monkeypatch, case):
    root, _ = capacity
    run, folder = promise(root, legacy=case == 'legacy')
    data = scratch.record(root, run)
    path = folder / scratch.RECORD
    guard = layout.RunGuard(root, run)
    lock = slot = None
    try:
        if case == 'namespace':
            path.write_text(json.dumps({**data, 'pidns': [-1, -1]}))
        if case == 'start':
            path.write_text(json.dumps({**data, 'pid_start': None}))
        if case == 'unreadable':
            monkeypatch.setattr(procs, 'stat_fields', lambda pid: None)
        else:
            monkeypatch.setattr(layout, '_process_lifetime', lambda pid: None)
        if case == 'guard':
            guard.acquire()
        if case == 'slot':
            slot = layout.Slot(root)
            slot.acquire({'verb': 'run', 'run': run})
        if case == 'conflict':
            clean.record(root, run, {'run': run, 'pid': data['pid'] + 1, 'pid_start': data['pid_start']})
        if case == 'child':
            os.close(scratch.child(root, run))
            lock = (scratch.path(root, run) / 'lock').open('w')
            fcntl.flock(lock, fcntl.LOCK_EX)
        if case == 'group':
            clean.record(root, run, {'run': run, 'groups': [[os.getpgrp(), None]]})
        if case == 'changed':
            original = scratch.end_reservation
            def replace(root, guard, data, reason):
                path.write_text(json.dumps({**data, 'pid': data['pid'] + 1}))
                original(root, guard, data, reason)
            monkeypatch.setattr(scratch, 'end_reservation', replace)
        lines = clean.recover(root, 'other')
        assert any(run in line and 'left alone' in line for line in lines)
        assert charge(root) == scratch.BOUND and not (folder / scratch.RELEASE).exists()
    finally:
        guard.release()
        if slot is not None:
            slot.release()
        if lock is not None:
            lock.close()


def test_completed_retirement_is_proof_for_the_exact_legacy_run_only(capacity):
    root, _ = capacity
    run, folder = promise(root, legacy=True)
    other, peer = promise(root, legacy=True)
    clean.retirement_result(root, run, {'outcome': 'complete'})
    clean.retirement_result(root, other, {'outcome': 'held'})
    clean.reservations(root, release=True)
    assert charge(root) == scratch.BOUND and not (peer / scratch.RELEASE).exists()
    assert json.loads((folder / scratch.RELEASE).read_text())['reason'] == 'retirement complete'
    (peer / scratch.RELEASE).write_bytes((folder / scratch.RELEASE).read_bytes())
    with pytest.raises(layout.Refused, match='ending differs'):
        charge(root)


@pytest.fixture
def busy_then_free(capacity, monkeypatch):
    """A run of change 'mine' with a promise, scratch and its state, and original storage that conflicts with its
    first result. Its lock is seen held on the first try and free on every later one: a run that ends a moment
    after the reservation's judgment saw it live."""
    root, _ = capacity
    run, folder = promise(root)
    saved = scratch.record(root, run)
    fd = scratch.child(root, run)
    try:
        write_json(fd, 'state.json', {'run': run, 'change': 'mine', 'scratch': identity(os.fstat(fd)), 'owner': 'generated'})
    finally:
        os.close(fd)
    clean.record(root, run, {'run': run, 'change': 'mine', 'pid': saved['pid'], 'pid_start': saved['pid_start']})
    results = root.child(RESULTS, run)
    try:
        write_json(results, 'result.json', {'run': run, 'working_storage': {**saved, 'boot': 'a-conflicting-boot'},
                                            'outcome': {'status': 'running'}})
    finally:
        os.close(results)
    tries, acted = [], []
    monkeypatch.setattr(clean, 'try_lock', lambda fd: tries.append(fd) or (None if len(tries) == 1 else -1))
    for name in ('require_gone', 'record', 'finish_abandoned', 'retire_run', 'discard_records'):
        monkeypatch.setattr(clean, name, lambda *a, _name=name, **k: acted.append(_name) or {'outcome': 'complete'})
    monkeypatch.setattr(scratch, 'end_reservation', lambda *a, **k: acted.append('end_reservation'))
    return root, run, folder, tries, acted


def test_a_lock_seen_busy_keeps_recovery_read_only_though_it_frees_a_moment_later(busy_then_free):
    root, run, folder, tries, acted = busy_then_free
    lines = clean.recover(root, 'mine')
    assert len(tries) == 1, 'the lock is never tried again once it was seen held'
    assert acted == [], 'nothing of the run is changed'
    assert any(f'runs/{run}: left alone (reservation held: run lock is held)' == line for line in lines)
    assert any(f'run {run}: live (its lock is held by a run process); left alone' == line for line in lines)
    assert charge(root) == scratch.BOUND and not (folder / scratch.RELEASE).exists(), 'its conflicting storage stays held'
    assert scratch.path(root, run).is_dir() and (folder / 'ownership.json').is_file()


def test_a_lock_seen_busy_keeps_retirement_read_only_though_it_frees_a_moment_later(busy_then_free):
    root, run, folder, tries, acted = busy_then_free
    guard = layout.RunGuard(root, run)
    with pytest.raises(layout.Refused, match='run lock is held; nothing removed'):
        clean.retire_within(root, run)
    assert len(tries) == 1 and acted == []
    assert charge(root) == scratch.BOUND and not (folder / scratch.RELEASE).exists()
    assert scratch.path(root, run).is_dir() and (folder / 'ownership.json').is_file()
    guard.acquire()  # the invocation released its guard: nothing of the run is left held by it
    guard.release()



def test_an_unusual_run_lock_is_left_alone_and_a_later_run_still_recovers(capacity, monkeypatch):
    """A run whose lock is not a plain file of this user is named and left as it is; recovery goes on to the next."""
    import stat as stat_module
    root, free = capacity
    free.bytes = 0  # scratch on disk: no memory promise, so each run takes recovery's ordinary path
    odd, later = sorted(reserve_run_id(root) for _ in range(2))  # recovery takes runs in sorted order: odd comes first
    for run in (odd, later):
        scratch.prepare(root, run)
        fd = scratch.child(root, run)
        try:
            write_json(fd, 'state.json', {'run': run, 'change': 'mine', 'scratch': identity(os.fstat(fd)),
                                          'owner': 'generated'})
        finally:
            os.close(fd)
    os.mkfifo(scratch.path(root, odd) / 'lock')  # not a regular file: try_lock refuses it
    (scratch.path(root, later) / 'lock').write_text('')
    acted = []
    for name in ('require_gone', 'finish_abandoned', 'record', 'retire_run', 'discard_records'):
        monkeypatch.setattr(clean, name, lambda *args, _name=name, **kwargs: acted.append(
            (_name, [arg for arg in args if arg in (odd, later)])) or {'outcome': 'complete'})
    lock_before = os.lstat(scratch.path(root, odd) / 'lock')
    lines = clean.recover(root, 'mine')
    assert f'runs/{odd}: left alone (unverified run lock)' in lines
    lock_after = os.lstat(scratch.path(root, odd) / 'lock')
    assert stat_module.S_ISFIFO(lock_after.st_mode) and (lock_after.st_ino, lock_after.st_mtime_ns) == (
        lock_before.st_ino, lock_before.st_mtime_ns), 'the unusual lock stays untouched'
    assert all(odd not in runs for _, runs in acted), 'nothing of the unusual run is acted on'
    assert ('retire_run', [later]) in acted, 'the later run reaches its retirement'
    assert any(line.startswith(f'run {later}: abandoned · cleanup complete') for line in lines), (
        'and its cleanup completes')
