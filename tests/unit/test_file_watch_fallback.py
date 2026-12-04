"""Exercise file notification and pressure reporting without opening kernel watches."""

from argparse import Namespace
from contextlib import closing
import ctypes
import errno
import json
import os
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import cli, file_watch, follow, inotify_pressure, post, post_index, post_lookup
from quarterdeck import presentation, service_wait, servicectl, status_snapshot, watch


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


@pytest.mark.parametrize('broken', ['select', 'read', 'descriptor range', 'malformed', 'overflow', 'busy drain'])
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
        event = service_wait.EVENT.pack(-1, service_wait.OVERFLOW if broken == 'overflow' else 0, 0, 0)
        state.receive.side_effect = None
        state.receive.return_value = b'bad' if broken == 'malformed' else event
    assert waiter.wait(1) is (broken in ('overflow', 'busy drain'))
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
    assert state.library.inotify_add_watch.call_count == 3
    state.clock[0] += service_wait.RETRY_SECONDS
    waiter.refresh([])
    assert state.library.inotify_add_watch.call_count == 4 and waiter.status()
    state.rest.return_value = ([], [], [])
    waiter.wait(1)
    assert waiter.status() == ()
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
        assert refused.call_count == 2
        refused.side_effect = None
        refused.return_value = 9000 if stage == 'instance' else 101
        state.clock[0] += post_index.WATCH_RETRY_SECONDS
        assert index.replies('generated') == []
        assert viewer.recipients() == set()
        assert viewer.recipients() == set()
        viewer.close()
    messages = capsys.readouterr().err.splitlines()
    assert ['post query file watch fallback' in messages[0],
            'follow viewer file watch fallback' in messages[1],
            messages[2].endswith('post query file watch restored'),
            messages[3].endswith('follow viewer file watch restored')] == [True] * 4
    assert all('service' not in message for message in messages)
    assert refused.call_count == 4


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


@pytest.mark.parametrize('failed', ['replace', 'remove'])
def test_failed_publication_retries_even_when_the_previous_issue_returns(tmp_path, monkeypatch, failed):
    clock = [10.0]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    monkeypatch.setattr(servicectl, 'process_start', lambda pid: '700')
    publisher = file_watch.Publication(tmp_path, file_watch.SERVICE)
    a = (('requests', file_watch.reason('registration', errno.ENOSPC)),)
    b = (('post store', file_watch.reason('registration', errno.EACCES)),)
    replace = Mock(wraps=file_watch.post_dir.replace_bytes)
    monkeypatch.setattr(file_watch.post_dir, 'replace_bytes', replace)
    publisher.update(a)
    publisher.update(a)
    assert publisher.path.is_file() and replace.call_count == 1

    if failed == 'replace':
        with monkeypatch.context() as failure:
            failure.setattr(replace, 'side_effect', OSError(errno.ENOSPC, 'transient replacement'))
            publisher.update(b)
    else:
        original_unlink = type(publisher.path).unlink
        def fail_once(path, **kwargs):
            monkeypatch.setattr(type(path), 'unlink', original_unlink)
            raise PermissionError('transient removal')
        monkeypatch.setattr(type(publisher.path), 'unlink', fail_once)
        publisher.update(())
    assert not publisher.path.exists()
    publisher.update(a)
    assert not publisher.path.exists()

    clock[0] = publisher.retry_at
    publisher.update(a)
    assert json.loads(publisher.path.read_text())['issues']['requests'][0] == a[0][1]
    calls = replace.call_count
    publisher.update(a)
    assert replace.call_count == calls
    publisher.update(())
    assert not publisher.path.exists()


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


def test_unknown_limit_and_counts_and_two_independent_thresholds(tmp_path):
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

    observe = inotify_pressure.observe
    assert observe(128, 112).alert() is None
    low = observe(128, 113)
    assert low.alert() == 'inotify instances: 15 free'
    assert observe(128, 105, low).alert() == 'inotify instances: 23 free'
    assert observe(128, 104, low).alert() is None
    assert observe(512, 256).alert() is None
    high = observe(512, 257)
    assert high.alert() == 'inotify instances: 257 used'
    assert observe(512, 249, high).alert() == 'inotify instances: 249 used'
    assert observe(512, 248, high).alert() is None
    both = observe(512, 497, high)
    assert both.alert() == 'inotify instances: 15 free, 497 used'
    unknown = observe(512, None, both)
    assert unknown.alert() is None and unknown.free is None
    assert observe(None, 498, both).alert() is None
    assert observe(512, 492, unknown).alert() == 'inotify instances: 20 free, 492 used'
    assert observe(1024, 492, both).alert() == 'inotify instances: 492 used'
    assert observe(128, 492, both).alert() == 'inotify instances: 0 free, 492 used'


def test_status_applies_current_evidence_to_private_warm_and_cold_readings(tmp_path, monkeypatch):
    ship = SimpleNamespace(runtime=tmp_path, folder=tmp_path, status_refresh=30, code='checkout', seats={})
    reading = dict(service='ok', seats=[], open_orders=[], usage=[])
    issue = dict(scope='requests', cause=file_watch.reason('registration', errno.ENOSPC), sustained=True)
    diagnostics = Mock(return_value=[issue])
    pressure_read = Mock(return_value=inotify_pressure.observe(512))
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setattr(cli.Tmux, 'for_ship', lambda ship: object())
    monkeypatch.setattr(cli, '_remaining_answers', lambda ship: {})
    monkeypatch.setattr(file_watch, 'readings', diagnostics)
    monkeypatch.setattr(inotify_pressure, 'reading', pressure_read)
    monkeypatch.setattr(presentation, 'fleet_reading', lambda ship: {})
    monkeypatch.setattr(watch, 'status_reading', lambda *a: reading)
    monkeypatch.setattr(watch, 'facts', lambda *a: SimpleNamespace(line=lambda: 'service ok · qd status'))
    monkeypatch.setattr(presentation, 'published_reading', lambda *a, **kw: (None, None))
    monkeypatch.setattr(cli.copy_state, 'select', lambda *a, **kw: SimpleNamespace(warning=None))
    monkeypatch.setattr(status_snapshot, 'request', lambda ship: True)
    monkeypatch.setattr(status_snapshot, 'served_result', lambda ship: (reading, None))

    text = cli.cmd_status(Namespace(line=True, json=False))
    assert 'requests file watch fallback' in text.render(text.data)
    pressure_read.assert_not_called()
    for as_json in (True, False):
        reading_result = cli.cmd_status(Namespace(line=False, json=as_json))
        assert reading_result.data['inotify_instances'] == dict(limit=512, used=None, free=None, warning=None)
        assert reading_result.data['file_watches'] == [issue]
        if not as_json:
            rendered = reading_result.render(reading_result.data)
            assert 'inotify instances: account count unknown (limit 512)' in rendered
            assert any('request arrivals rely on the ship tick' in line for line in rendered)
    assert pressure_read.call_count == 2
    assert not {'file_watches', 'inotify_instances'} & reading.keys()
    assert not {'file_watches', 'inotify_instances'} & status_snapshot.PUBLIC_TOP
