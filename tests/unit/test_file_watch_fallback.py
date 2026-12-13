"""Exercise file notification reporting without opening kernel watches."""

from argparse import Namespace
from contextlib import closing
import ctypes
import errno
from io import StringIO
import json
import os
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import cli, file_watch, follow, inotify_pressure, post, post_index, post_lookup
from quarterdeck import operational_notices, presentation, service_wait, servicectl, ship as shipmod, status_snapshot, watch


@pytest.fixture
def standby(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    for folder in ('requests', 'post/store', 'post/drop/demo'):
        (runtime / folder).mkdir(parents=True)
    clock = [100.0]
    library = SimpleNamespace(inotify_init1=Mock(return_value=9000),
                              inotify_add_watch=Mock(side_effect=iter(range(100, 200))),
                              inotify_rm_watch=Mock(return_value=0))
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    monkeypatch.setattr('time.sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(ctypes, 'CDLL', Mock(return_value=library))
    real_close, real_read = os.close, os.read
    close = Mock(side_effect=lambda fd: None if fd == 9000 else real_close(fd))
    receive = Mock(side_effect=BlockingIOError)
    monkeypatch.setattr(os, 'close', close)
    monkeypatch.setattr(os, 'read', lambda fd, size: receive(size) if fd == 9000 else real_read(fd, size))
    rest = Mock(return_value=([], [], []))
    monkeypatch.setattr('select.select', rest)
    return SimpleNamespace(runtime=runtime, clock=clock, library=library, close=close,
                           receive=receive, rest=rest)


def refuse(errno_number):
    def failure(*_):
        ctypes.set_errno(errno_number)
        return -1
    return failure


@pytest.mark.parametrize('cause', [errno.EMFILE, errno.ENFILE, errno.ENOMEM, None])
def test_initial_refusal_polls_then_retries_one_instance(standby, cause):
    state = standby
    if cause is None:
        ctypes.CDLL.return_value = SimpleNamespace()
    else:
        state.library.inotify_init1.side_effect = refuse(cause)
    waiter = service_wait.Arrivals(state.runtime)
    waiter.refresh(['demo'])
    assert waiter.status() == (('arrivals', file_watch.reason('instance', cause)
                                if cause else file_watch.reason('unsupported')),)
    start = state.clock[0]
    assert not waiter.wait(0.25)
    assert state.clock[0] == start + 0.25
    for _ in range(20):
        waiter.refresh(['demo'])
    assert ctypes.CDLL.call_count == 1
    state.clock[0] = start + service_wait.RETRY_SECONDS
    ctypes.CDLL.return_value = state.library
    state.library.inotify_init1.side_effect = None
    waiter.refresh(['demo'])
    assert waiter.status(), 'registration alone does not clear a failed instance'
    assert len(waiter.watched) == 4
    assert not waiter.wait(0.25), 'an idle timeout is a successful wait'
    assert waiter.status() == ()
    assert ctypes.CDLL.call_count == 2
    waiter.close()


def test_canonical_post_arrival_is_still_read_on_the_polling_pass(standby):
    standby.library.inotify_init1.side_effect = refuse(errno.EMFILE)
    waiter = service_wait.Arrivals(standby.runtime)
    store = post.Store(standby.runtime)
    assert store.all() == []
    message = store.new('order', 'demo', 'other', 'Generated arrival')
    assert not waiter.wait(0.25)
    assert store.all() == [message]
    assert waiter.status()
    waiter.close()


@pytest.mark.parametrize('code', [errno.ENOSPC, errno.EACCES, errno.ENOMEM, errno.ENOENT])
def test_partial_registration_keeps_other_watches_keeps_tick_and_clears_after_wait(standby, code):
    state = standby
    add = state.library.inotify_add_watch
    add.side_effect = [100, -1, 102, 103]
    ctypes.set_errno(code)
    waiter = service_wait.Arrivals(state.runtime)
    waiter.refresh(['demo'])
    assert waiter.status() == (('post store', file_watch.reason('registration', code)),)
    for _ in range(20):
        waiter.refresh(['demo'])
    assert add.call_count == 4
    wait_tick = 0.25
    assert not waiter.wait(wait_tick)
    state.rest.assert_called_once_with([9000], [], [], wait_tick)
    assert waiter.status(), 'a successful wait on the other watches does not clear this scope'
    state.clock[0] += service_wait.RETRY_SECONDS
    add.side_effect = None
    add.return_value = 104
    waiter.refresh(['demo'])
    assert add.call_count == 5 and waiter.status()
    waiter.wait(wait_tick)
    assert waiter.status() == ()
    waiter.close()


@pytest.mark.parametrize('broken', ['select', 'read', 'descriptor range', 'malformed'])
def test_select_read_and_event_failures_preserve_a_tick_and_recover(standby, broken):
    state = standby
    waiter = service_wait.Arrivals(state.runtime)
    waiter.refresh([])
    state.rest.return_value = ([9000], [], [])
    if broken == 'select':
        state.rest.side_effect = OSError(errno.EIO, 'private diagnostic')
    elif broken == 'descriptor range':
        state.rest.side_effect = ValueError('private diagnostic')
    elif broken == 'read':
        state.receive.side_effect = OSError(errno.EIO, 'private diagnostic')
    else:
        state.receive.side_effect = None
        state.receive.return_value = b'bad'
    assert not waiter.wait(1)
    assert not waiter.watched and waiter.fd is None
    assert len(waiter.status()) == 1 and 'private diagnostic' not in str(waiter.status())
    assert state.receive.call_count <= 64
    waiter.refresh([])
    assert state.library.inotify_init1.call_count == 1
    assert not waiter.wait(1)
    state.clock[0] += service_wait.RETRY_SECONDS
    state.rest.side_effect = None
    state.rest.return_value = ([], [], [])
    waiter.refresh([])
    waiter.wait(1)
    assert len(waiter.watched) == 3 and waiter.status() == ()
    waiter.close()


@pytest.mark.parametrize('overflow', [True, False])
def test_queue_overflow_and_drain_bound_keep_all_registrations(standby, overflow):
    state = standby
    waiter = service_wait.Arrivals(state.runtime)
    waiter.refresh([])
    registered = waiter.watched.copy()
    state.rest.return_value = ([9000], [], [])
    if overflow:
        event = service_wait.EVENT.pack(-1, service_wait.OVERFLOW, 0, 0)
        state.receive.side_effect = [event, BlockingIOError]
    else:
        state.receive.side_effect = None
        state.receive.return_value = service_wait.EVENT.pack(101, 0, 0, 0)
    assert waiter.wait(1)
    assert state.receive.call_count == (2 if overflow else 64)
    assert waiter.fd == 9000 and waiter.watched == registered and waiter.status() == ()
    waiter.refresh([])
    assert state.clock[0] == 100
    assert state.library.inotify_init1.call_count == 1
    assert state.library.inotify_add_watch.call_count == 3
    state.library.inotify_rm_watch.assert_not_called()
    state.rest.return_value = ([], [], [])
    assert not waiter.wait(1) and waiter.status() == ()
    waiter.close()


@pytest.mark.parametrize('mask', [0x8000, 0x0400, 0x0800])
def test_lost_watch_rearms_even_with_same_directory_identity(standby, mask):
    state = standby
    waiter = service_wait.Arrivals(state.runtime)
    waiter.refresh([])
    state.receive.side_effect = [service_wait.EVENT.pack(101, mask, 0, 0), BlockingIOError]
    state.rest.return_value = ([9000], [], [])
    assert waiter.wait(1)
    assert waiter.status() == (('post store', file_watch.reason('removed')),)
    waiter.refresh([])
    assert state.library.inotify_add_watch.call_count == 4 and waiter.status()
    assert state.clock[0] == 100 and state.library.inotify_init1.call_count == 1
    state.rest.return_value = ([], [], [])
    waiter.wait(1)
    assert waiter.status() == ()
    waiter.close()


def test_removed_watch_backoff_begins_only_if_next_registration_fails(standby):
    state = standby
    add = state.library.inotify_add_watch
    waiter = service_wait.Arrivals(state.runtime)
    waiter.refresh([])
    state.receive.side_effect = [service_wait.EVENT.pack(101, 0x8000, 0, 0), BlockingIOError]
    state.rest.return_value = ([9000], [], [])
    assert waiter.wait(1)
    state.clock[0] += 1
    add.side_effect = refuse(errno.ENOSPC)
    waiter.refresh([])
    assert add.call_count == 4
    assert waiter.status() == (('post store', file_watch.reason('registration', errno.ENOSPC)),)

    state.clock[0] += service_wait.RETRY_SECONDS - 1
    waiter.refresh([])
    assert add.call_count == 4
    add.side_effect = [103]
    state.clock[0] += 1
    waiter.refresh([])
    assert add.call_count == 5
    state.rest.return_value = ([], [], [])
    assert not waiter.wait(1) and waiter.status() == ()
    waiter.close()


def test_directory_replacement_is_watched_and_late_old_event_cannot_clear_it(standby):
    state = standby
    waiter = service_wait.Arrivals(state.runtime)
    waiter.refresh([])
    old = state.runtime / 'post/store'
    old.rename(old.with_name('former'))
    old.mkdir()
    waiter.refresh([])
    state.library.inotify_rm_watch.assert_called_once_with(9000, 101)
    state.rest.return_value = ([9000], [], [])
    state.receive.side_effect = [service_wait.EVENT.pack(101, 0x8000, 0, 0), BlockingIOError]
    assert waiter.wait(1)
    assert waiter.status() == () and 103 in waiter.watched.values()
    waiter.close()


def test_directory_open_failure_does_not_leak_a_path(standby, monkeypatch):
    open_dir = service_wait.post_dir.open_directory
    def denied(path, *, create):
        if path.name == 'requests':
            raise PermissionError(errno.EACCES, 'sensitive path')
        return open_dir(path, create=create)
    monkeypatch.setattr(service_wait.post_dir, 'open_directory', denied)
    waiter = service_wait.Arrivals(standby.runtime)
    waiter.refresh([])
    assert waiter.status() == (('requests', file_watch.reason('directory', errno.EACCES)),)
    waiter.close()


@pytest.mark.parametrize('stage', ['instance', 'registration'])
def test_local_query_and_viewer_bound_attempts_and_report_only_their_own_recovery(standby, capsys, monkeypatch, stage):
    state = standby
    refused = state.library.inotify_init1 if stage == 'instance' else state.library.inotify_add_watch
    refused.side_effect = refuse(errno.EMFILE if stage == 'instance' else errno.ENOSPC)
    monkeypatch.setattr(post, 'POST_TIMESTAMP_TICK_NS', 0)
    store = post.Store(state.runtime)
    with post_index.MessageIndex(store) as index:
        for _ in range(30):
            assert index.replies('generated') == []
        viewer = follow.Arrivals(SimpleNamespace(runtime=state.runtime, forward={}), ())
        for _ in range(30):
            assert viewer.recipients() == set()
            assert 'follow viewer file watch fallback' in viewer.notice
        assert refused.call_count == 2
        refused.side_effect = None
        refused.return_value = 9000 if stage == 'instance' else 101
        state.clock[0] += post_index.WATCH_RETRY_SECONDS
        assert index.replies('generated') == []
        assert viewer.recipients() == set()
        assert viewer.notice is None
        viewer.close()
    messages = capsys.readouterr().err.splitlines()
    assert len(messages) == 2
    assert 'post query file watch fallback' in messages[0]
    assert messages[1].endswith('post query file watch restored')
    assert refused.call_count == 4


def test_private_directory_replacement_shows_fallback_without_early_reopen(standby, capsys, monkeypatch):
    store = post.Store(standby.runtime)
    monkeypatch.setattr(post, 'POST_TIMESTAMP_TICK_NS', 0)
    viewer = follow.Arrivals(SimpleNamespace(runtime=standby.runtime, forward={}), {'demo'})
    try:
        with post_index.MessageIndex(store) as index:
            assert index.replies('generated') == []
            assert viewer.notice is None
            store.dir.rename(store.dir.with_name('old-store'))
            message = store.new('order', 'author', 'demo', 'Generated replacement arrival')
            standby.clock[0] += 1

            assert index.get(message.id) == message
            assert viewer.recipients() == {'demo'}
            reason = file_watch.reason('replaced')
            assert reason in capsys.readouterr().err
            assert reason in viewer.notice
            assert standby.library.inotify_init1.call_count == 2

            standby.clock[0] += post_index.WATCH_RETRY_SECONDS - 1
            assert index.get(message.id) == message
            assert viewer.recipients() == set()
            assert 'post query file watch restored' in capsys.readouterr().err
            assert viewer.notice is None
            assert standby.library.inotify_init1.call_count == 4
    finally:
        viewer.close()


@pytest.mark.parametrize('first_frame_falls_back', [True, False])
def test_viewer_redraw_shows_current_fallback_and_clears_it(standby, monkeypatch, first_frame_falls_back):
    state = standby
    problem = refuse(errno.EMFILE)
    if first_frame_falls_back:
        state.library.inotify_init1.side_effect = problem
    ship = SimpleNamespace(runtime=state.runtime, forward={}, seats={}, name='synthetic')
    viewer = follow.Viewer(ship, None, [SimpleNamespace(name='crew', title='Crew')], None)
    terminal = StringIO()
    terminal.fileno = lambda: 9
    painted = []
    paint = follow.follow_view.TerminalFrames.paint

    def capture(frames, size, rows):
        painted.append((size, rows))
        paint(frames, size, rows)

    def wait(descriptors, writers, errors, delay):
        state.clock[0] += post_index.WATCH_RETRY_SECONDS
        if not first_frame_falls_back and len(painted) == 1:
            state.receive.side_effect = [OSError(errno.EIO, 'generated watch failure'), BlockingIOError]
            state.library.inotify_init1.side_effect = problem
        else:
            state.library.inotify_init1.side_effect = None
        count = 2 if first_frame_falls_back else 3
        return ([8000] if len(painted) == count else []), [], []

    read = os.read
    monkeypatch.setattr(os, 'read', lambda fd, size: b'q' if fd == 8000 else read(fd, size))
    monkeypatch.setattr(os, 'get_terminal_size', lambda _: os.terminal_size((80, 10)))
    monkeypatch.setattr(follow.select, 'select', wait)
    monkeypatch.setattr(follow, 'Records', lambda *_: SimpleNamespace(current=({}, 0.0), close=lambda: None))
    monkeypatch.setattr(follow, 'Liveness', lambda *_: SimpleNamespace(current=follow.Presence(follow.RUNNING),
                                                                       close=lambda: None))
    monkeypatch.setattr(follow.follow_view.TerminalFrames, 'paint', capture)

    viewer.run(8000, terminal, None, clock=lambda: state.clock[0])

    index = 0 if first_frame_falls_back else 1
    assert all('follow viewer file watch fallback' not in row for _, rows in painted[:index] for row in rows)
    assert 'follow viewer file watch fallback' in painted[index][1][0]
    assert all('follow viewer file watch fallback' not in row for row in painted[-1][1])
    assert all(len(rows) <= size[1] for size, rows in painted)
    recovered = terminal.getvalue().rsplit('follow viewer file watch fallback', 1)[1]
    assert '\033[1;1H\033[2K' in recovered


def test_persistent_index_failure_stays_until_certified_and_keeps_canonical_fallback(standby, monkeypatch):
    state = standby
    state.library.inotify_init1.side_effect = refuse(errno.EMFILE)
    store = post.Store(state.runtime)
    with closing(sqlite3.connect(':memory:')) as database:
        holder = post_lookup.Holder(store, database)
        for _ in range(30):
            holder.refresh()
            assert holder.answer('generated', 'demo', 0) is None
        assert state.library.inotify_init1.call_count == 1
        assert holder.watch_failure == file_watch.reason('instance', errno.EMFILE)
        state.library.inotify_init1.side_effect = None
        state.clock[0] += post_index.WATCH_RETRY_SECONDS
        monkeypatch.setattr(post_lookup, '_aged', lambda *_: False)
        holder.refresh()
        assert holder.watch_failure is not None and holder.certified is None
        monkeypatch.setattr(post_lookup, '_aged', lambda *_: True)
        holder.refresh()
        assert holder.watch_failure is None and holder.certified is not None
        holder.close()


@pytest.mark.parametrize('events, stage, close', [
    ([post_index.EVENT.pack(-1, 0x4000, 0, 0), BlockingIOError], 'overflow', False),
    ([post_index.EVENT.pack(100, 0x8000, 0, 0)], 'removed', True),
    ([OSError(errno.EIO, 'private name')], 'read', True),
    ([b'broken'], 'read', True),
])
def test_directory_change_loss_requests_inventory(standby, events, stage, close):
    folder = os.open(standby.runtime / 'post/store', os.O_RDONLY)
    try:
        changes = post_index.DirectoryChanges(folder, (0, 0))
        standby.receive.side_effect = events
        assert changes.names() is None
        assert changes.cause.startswith(file_watch.STAGES[stage])
        assert (changes.fd is None) == close
        changes.close()
    finally:
        os.close(folder)


def test_missing_and_invalid_status_do_not_invent_or_carry_fallback(tmp_path, monkeypatch):
    runtime = tmp_path
    ship = SimpleNamespace(runtime=runtime, post_index=True)
    service = file_watch.Publication(runtime, file_watch.SERVICE)
    holder = file_watch.Publication(runtime, file_watch.INDEX)
    clock = [10.0]
    start = ['700']
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    monkeypatch.setattr(servicectl, 'process_start', lambda pid: start[0])
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: True)
    monkeypatch.setattr(servicectl, 'read_heartbeat', lambda runtime: (os.getpid(), 0))
    assert file_watch.readings(ship) == []
    issue = (('requests', file_watch.reason('registration', errno.ENOSPC)),)
    service.update(issue)
    holder.update((('post index', file_watch.reason('instance', errno.EMFILE)),))
    before = service.path.stat().st_ino
    clock[0] += file_watch.SUSTAINED_SECONDS - 1
    service.update(issue)
    assert service.path.stat().st_ino == before
    assert not presentation.file_watch_notes(file_watch.readings(ship))
    clock[0] += 1
    readings = file_watch.readings(ship)
    assert len(presentation.file_watch_notes(readings)) == 2
    assert 'canonical store' in file_watch.words(readings[1], detail=True)
    service.update(())
    assert [row['scope'] for row in file_watch.readings(ship)] == ['post index']
    start[0] = '701'  # a new process with the same pid must prove its own watch
    assert file_watch.readings(ship) == []
    holder.path.write_text(json.dumps(dict(pid=os.getpid(), start=start[0],
                                           issues={'post index': ['private path', 10.0]})))
    assert file_watch.readings(ship) == []


@pytest.fixture
def status_ship(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    ship = shipmod.load(tmp_path)
    ship.runtime.mkdir(exist_ok=True)
    monkeypatch.setattr(servicectl, 'read_heartbeat', lambda runtime: (os.getpid(), 0))
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: True)
    monkeypatch.setattr(servicectl, 'read_pass', lambda runtime, **kw: (os.getpid(), 0, 'rest'))
    monkeypatch.setattr(watch, 'accounting_reading', lambda runtime, state: None)
    monkeypatch.setattr(watch, 'disks', lambda paths: [])
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setattr(cli.Tmux, 'for_ship', lambda ship: SimpleNamespace())
    monkeypatch.setattr(inotify_pressure, 'read_limit', lambda: None)
    return ship


def status_text(*, line=True):
    result = cli.cmd_status(Namespace(line=line, json=False))
    return result.render(result.data)


def test_failed_replacement_keeps_last_sustained_evidence_and_retries_next_tick(status_ship, monkeypatch):
    ship = status_ship
    clock = [100.0]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    publisher = file_watch.Publication(ship.runtime, file_watch.SERVICE)
    a = ('requests', file_watch.reason('registration', errno.ENOSPC))
    b = ('post store', file_watch.reason('registration', errno.EACCES))
    replace = Mock(wraps=file_watch.post_dir.replace_bytes)
    monkeypatch.setattr(file_watch.post_dir, 'replace_bytes', replace)
    publisher.update((a,))
    clock[0] += file_watch.SUSTAINED_SECONDS
    publisher.update((a,))
    prior = publisher.path.read_bytes()
    assert replace.call_count == 1
    assert 'requests file watch fallback' in status_text()

    with monkeypatch.context() as failure:
        failure.setattr(replace, 'side_effect', OSError(errno.ENOSPC, 'transient replacement'))
        publisher.update((a, b))
    assert publisher.path.read_bytes() == prior
    assert 'requests file watch fallback' in status_text()
    assert file_watch.WRITE_FAILURE in status_text()
    assert any(file_watch.WRITE_FAILURE in row for row in status_text(line=False))

    clock[0] += ship.tick
    publisher.update((a, b))
    assert {issue['scope']: issue['sustained'] for issue in file_watch.readings(ship)} == {
        'requests': True, 'post store': False}
    assert file_watch.WRITE_FAILURE not in status_text()
    assert replace.call_count == 3
    publisher.update((a, b))
    assert replace.call_count == 3
    clock[0] += file_watch.SUSTAINED_SECONDS
    assert 'post store file watch fallback' in status_text()


def test_failed_removal_is_retried_on_next_tick_after_fallback_ends(status_ship, monkeypatch):
    ship = status_ship
    clock = [100.0]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    publisher = file_watch.Publication(ship.runtime, file_watch.SERVICE)
    publisher.update((('requests', file_watch.reason('removed')),))
    clock[0] += file_watch.SUSTAINED_SECONDS
    prior = publisher.path.read_bytes()
    unlink = type(publisher.path).unlink
    def unavailable(path, **kwargs):
        if path == publisher.path:
            raise PermissionError('transient removal')
        unlink(path, **kwargs)
    with monkeypatch.context() as failure:
        failure.setattr(type(publisher.path), 'unlink', unavailable)
        publisher.update(())
    assert publisher.path.read_bytes() == prior
    assert file_watch.WRITE_FAILURE in status_text()

    clock[0] += ship.tick
    publisher.update(())
    assert not publisher.path.exists()
    assert not operational_notices.readings(ship.runtime)
    assert 'file watch fallback' not in status_text()
    assert file_watch.WRITE_FAILURE not in status_text()


@pytest.mark.parametrize('all_registrations_fail', [True, False])
def test_sustained_instance_failure_becomes_sustained_registration_failure(
        status_ship, standby, all_registrations_fail):
    state = standby
    init, add = state.library.inotify_init1, state.library.inotify_add_watch
    init.side_effect = refuse(errno.EMFILE)
    waiter = service_wait.Arrivals(state.runtime)
    publisher = file_watch.Publication(state.runtime, file_watch.SERVICE)
    waiter.refresh([])
    publisher.update(waiter.status())
    state.clock[0] += service_wait.RETRY_SECONDS
    assert 'arrivals file watch fallback (inotify instance unavailable (EMFILE))' in status_text()

    init.side_effect = None
    ctypes.set_errno(errno.ENOSPC)
    add.side_effect = [-1, -1, -1] if all_registrations_fail else [-1, 101, 102]
    waiter.refresh([])
    waiter.wait(0.25)
    publisher.update(waiter.status())
    line = status_text()
    assert ('requests polling' if all_registrations_fail else 'requests file watch fallback') in line
    table = status_text(line=False)
    assert ('requests file watch fallback (watch registration failed (ENOSPC)), '
            'request arrivals rely on the ship tick') in table
    assert all('inotify instance unavailable' not in row for row in table)
    assert 'inotify instance unavailable' not in status_text()
    waiter.close()


def test_reopened_instance_reports_absent_targets_until_watches_recover(status_ship, standby):
    state = standby
    for folder in ('requests', 'post'):
        (state.runtime / folder).rename(state.runtime / f'pending-{folder}')
    publisher = file_watch.Publication(status_ship.runtime, file_watch.SERVICE)
    init = state.library.inotify_init1
    init.side_effect = refuse(errno.EMFILE)

    with closing(service_wait.Arrivals(state.runtime)) as waiter:
        waiter.refresh([])
        waiter.wait(0.25)
        publisher.update(waiter.status())
        state.clock[0] += service_wait.RETRY_SECONDS
        assert 'arrivals file watch fallback (inotify instance unavailable (EMFILE))' in status_text()

        init.side_effect = None
        waiter.refresh([])
        waiter.wait(0.25)
        publisher.update(waiter.status())
        assert init.call_count == 2
        state.library.inotify_add_watch.assert_not_called()
        state.rest.assert_not_called()
        line = status_text()
        assert 'arrivals file watch fallback (watch target directories are absent)' in line
        assert 'inotify instance unavailable' not in line

        for folder in ('requests', 'post'):
            (state.runtime / f'pending-{folder}').rename(state.runtime / folder)
        waiter.refresh([])
        publisher.update(waiter.status())
        assert state.library.inotify_add_watch.call_count == 3
        assert 'arrivals file watch fallback (reopened watches await a successful wait)' in status_text()
        assert not waiter.wait(0.25)
        state.rest.assert_called_once_with([9000], [], [], 0.25)
        publisher.update(waiter.status())
        assert 'file watch fallback' not in status_text()


def test_healthy_instance_waits_for_lazy_targets_without_warning_or_backoff(standby):
    runtime = standby.runtime / 'lazy'
    runtime.mkdir()
    with closing(service_wait.Arrivals(runtime)) as waiter:
        waiter.refresh([])
        waiter.wait(0.25)
        assert waiter.status() == ()
        standby.library.inotify_add_watch.assert_not_called()

        (runtime / 'requests').mkdir()
        waiter.refresh([])
        standby.library.inotify_add_watch.assert_called_once()
        assert not waiter.wait(0.25)
        standby.rest.assert_called_once_with([9000], [], [], 0.25)
        assert waiter.status() == ()


def test_sustained_registration_failure_becomes_sustained_instance_failure(status_ship, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    publisher = file_watch.Publication(status_ship.runtime, file_watch.SERVICE)
    registration = file_watch.reason('registration', errno.ENOSPC)
    instance = file_watch.reason('instance', errno.EMFILE)
    publisher.update((('requests', registration),))
    clock[0] += file_watch.SUSTAINED_SECONDS
    assert f'requests file watch fallback ({registration})' in status_text()

    publisher.update((('arrivals', instance),))
    line = status_text()
    assert f'arrivals file watch fallback ({instance})' in line
    assert registration not in line

    publisher.update(())
    assert 'file watch fallback' not in status_text()
    clock[0] += status_ship.tick
    publisher.update((('arrivals', instance),))
    assert 'file watch fallback' not in status_text()
    clock[0] += file_watch.SUSTAINED_SECONDS
    assert f'arrivals file watch fallback ({instance})' in status_text()


def test_query_notice_allows_reuse_of_a_current_certified_inventory(standby, capsys, monkeypatch):
    monkeypatch.setattr(post, 'POST_TIMESTAMP_TICK_NS', 0)
    store = post.Store(standby.runtime)
    with post_index.MessageIndex(store) as index:
        assert index.replies('generated') == []
    standby.library.inotify_init1.side_effect = refuse(errno.EMFILE)
    with post_index.MessageIndex(store) as index:
        monkeypatch.setattr(index, '_update', Mock(side_effect=AssertionError('current inventory was reused')))
        assert index.replies('generated') == []
    assert 'reusing a current certified inventory when possible' in capsys.readouterr().err


def test_limit_scalar_reads_one_bounded_value_without_following_links(tmp_path, monkeypatch):
    limit = tmp_path / 'limit'
    assert inotify_pressure.read_limit(limit) is None
    for contents in (b'128\n', b'512\n', b'0\n'):
        limit.write_bytes(contents)
        assert inotify_pressure.read_limit(limit) == int(contents)
    for contents in (b'bad\n', b'-1\n', b'2147483648\n', b'9' * 32):
        limit.write_bytes(contents)
        assert inotify_pressure.read_limit(limit) is None
    link = tmp_path / 'link'
    link.symlink_to(limit)
    assert inotify_pressure.read_limit(link) is None

    limit.write_bytes(b'128\n')
    read = Mock(wraps=os.read)
    monkeypatch.setattr(os, 'read', read)
    assert inotify_pressure.read_limit(limit) == 128
    read.assert_called_once()
    assert read.call_args.args[1] == inotify_pressure.LIMIT_BYTES


def test_status_applies_current_evidence_to_private_warm_and_cold_readings(tmp_path, monkeypatch):
    ship = SimpleNamespace(runtime=tmp_path, folder=tmp_path, status_refresh=30, code='checkout', seats={}, pools={})
    reading = dict(service='ok', seats=[], open_orders=[], usage=[])
    issue = dict(scope='requests', cause=file_watch.reason('registration', errno.ENOSPC), sustained=True)
    diagnostics = Mock(return_value=[issue])
    limit_read = Mock(return_value=512)
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setattr(cli.Tmux, 'for_ship', lambda ship: object())
    monkeypatch.setattr(cli, '_remaining_answers', lambda ship: {})
    monkeypatch.setattr(file_watch, 'readings', diagnostics)
    monkeypatch.setattr(inotify_pressure, 'read_limit', limit_read)
    monkeypatch.setattr(presentation, 'fleet_reading', lambda ship: {})
    monkeypatch.setattr(watch, 'status_reading', lambda *a: reading)
    monkeypatch.setattr(watch, 'facts', lambda *a: SimpleNamespace(line=lambda: 'service ok · qd status'))
    monkeypatch.setattr(presentation, 'published_reading', lambda *a, **kw: (None, None))
    monkeypatch.setattr(cli.copy_state, 'select', lambda *a, **kw: SimpleNamespace(warning=None))
    monkeypatch.setattr(status_snapshot, 'request', lambda ship: True)
    monkeypatch.setattr(status_snapshot, 'served_result', lambda ship: (reading, None))

    text = cli.cmd_status(Namespace(line=True, json=False))
    assert 'requests file watch fallback' in text.render(text.data)
    limit_read.assert_not_called()
    for as_json in (True, False):
        reading_result = cli.cmd_status(Namespace(line=False, json=as_json))
        assert reading_result.data['inotify_instances'] == dict(limit=512)
        assert reading_result.data['file_watches'] == [issue]
        if not as_json:
            rendered = reading_result.render(reading_result.data)
            assert 'inotify instance limit: 512' in rendered
            assert any('request arrivals rely on the ship tick' in line for line in rendered)
    assert limit_read.call_count == 2
    assert not {'file_watches', 'inotify_instances'} & reading.keys()
    assert not {'file_watches', 'inotify_instances'} & status_snapshot.PUBLIC_TOP

    limit_read.return_value = None
    unknown = cli.cmd_status(Namespace(line=False, json=False))
    assert 'inotify_instances' not in unknown.data
    assert all('inotify instance limit' not in row for row in unknown.render(unknown.data))
