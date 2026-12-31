"""Synthetic proc trees and slow service ticks. No kernel census or limit changes."""

import errno
import os
from types import SimpleNamespace

import pytest

from quarterdeck import alarms, inotify_pressure as pressure, operational_notices as notices, post, watch
from quarterdeck.service import Service


def process(root, pid=101, *, uid=None):
    directory = root / str(pid)
    directory.mkdir()
    if uid is None:
        uid = os.getuid()
    (directory / 'status').write_text('Name:\ttask\nUid:\t' + '\t'.join([str(uid)] * 4) + '\n')
    folder = directory / 'fd'
    folder.mkdir()
    return folder


def test_counts_descriptors_across_processes_of_this_real_user_only(tmp_path):
    one = process(tmp_path)
    two = process(tmp_path, 102)
    other = process(tmp_path, 103, uid=os.getuid() + 1)
    for fd in (one / '2', one / '3', two / '4', other / '5'):
        fd.symlink_to('anon_inode:inotify')
    (one / '6').symlink_to('anon_inode:[eventpoll]')
    (tmp_path / 'self').symlink_to('101')
    assert pressure.census(tmp_path, clock=lambda: 0) == pressure.Reading(3, 0, 0)


@pytest.mark.parametrize('missing, expected', [
    ('empty', pressure.Reading(0, 0, 0)),
    ('uid', pressure.Reading(1, 1, 1)),
    ('status', pressure.Reading(1, 0, 0)),
    ('fd', pressure.Reading(1, 0, 0)),
    ('link', pressure.Reading(1, 0, 0)),
])
def test_a_finished_scan_keeps_readable_descriptors(tmp_path, missing, expected):
    if missing != 'empty':
        (process(tmp_path) / '1').symlink_to('anon_inode:inotify')
        folder = process(tmp_path, 102)
        if missing == 'uid':
            (folder.parent / 'status').write_text('Uid:\tunreadable\n')
        elif missing == 'status':
            (folder.parent / 'status').unlink()
        elif missing == 'fd':
            folder.rmdir()
        elif missing == 'link':
            (folder / '2').touch()
    assert pressure.census(tmp_path, clock=lambda: 0) == expected


@pytest.mark.parametrize('missing', ['budget', 'entries'])
def test_budget_or_entry_cap_reads_unknown(tmp_path, monkeypatch, missing):
    (process(tmp_path) / '1').symlink_to('anon_inode:inotify')
    process(tmp_path, 102)
    if missing == 'entries':
        monkeypatch.setattr(pressure, 'MAX_ENTRIES', 1)
    times = iter([0]) if missing == 'budget' else iter([])

    def clock():
        return next(times, pressure.BUDGET if missing == 'budget' else 0)

    assert pressure.census(tmp_path, clock=clock) is None


def _open(real):
    def hooked(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is None:
            return real(path, flags, mode)
        return real(path, flags, mode, dir_fd=dir_fd)
    return hooked


def test_a_denied_descriptor_directory_is_counted_and_skipped(tmp_path):
    (process(tmp_path) / '1').symlink_to('anon_inode:inotify')
    folder = process(tmp_path, 102)
    (folder / '9').symlink_to('anon_inode:inotify')
    folder.chmod(0)
    try:
        assert pressure.census(tmp_path, clock=lambda: 0) == pressure.Reading(1, 1, 1)
    finally:
        folder.chmod(0o700)


def test_denied_links_count_the_process_and_charge_each_refusal(tmp_path, monkeypatch):
    folder = process(tmp_path)
    (folder / '1').symlink_to('anon_inode:inotify')
    (folder / '2').symlink_to('anon_inode:inotify')
    (folder / '3').symlink_to('socket:[9]')
    (process(tmp_path, 102) / '4').symlink_to('anon_inode:inotify')
    real = os.readlink

    def blocked(name, dir_fd=None):
        if name == '2':
            raise PermissionError(errno.EACCES, 'Permission denied', name)
        return real(name, dir_fd=dir_fd)

    monkeypatch.setattr(os, 'readlink', blocked)
    assert pressure.census(tmp_path, clock=lambda: 0) == pressure.Reading(2, 1, 1)


def test_a_vanished_entry_is_skipped(tmp_path, monkeypatch):
    folder = process(tmp_path)
    (folder / '1').symlink_to('anon_inode:inotify')
    (folder / '2').symlink_to('anon_inode:inotify')
    (process(tmp_path, 102) / '3').symlink_to('anon_inode:inotify')
    real_open = os.open
    real_link = os.readlink

    def open_hook(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is None and str(path).endswith('/102'):
            raise FileNotFoundError(errno.ENOENT, 'No such file', path)
        return _open(real_open)(path, flags, mode, dir_fd=dir_fd)

    def link_hook(name, dir_fd=None):
        if name == '2':
            raise FileNotFoundError(errno.ENOENT, 'No such file', name)
        return real_link(name, dir_fd=dir_fd)

    monkeypatch.setattr(os, 'open', open_hook)
    monkeypatch.setattr(os, 'readlink', link_hook)
    assert pressure.census(tmp_path, clock=lambda: 0) == pressure.Reading(1, 0, 0)


def test_refused_descriptors_lower_estimated_free():
    reading = pressure.Reading(10, 2, 100)
    assert pressure.headroom(128, reading) == 18
    assert pressure.headroom(128, pressure.Reading(10, 1, 200)) == -82
    assert pressure.headroom(None, reading) is None
    assert pressure.headroom(128, None) is None
    assert pressure.notice_text(10, 1, 128, -82) == (
        'inotify 10 descriptors observed, 1 process unreadable, limit 128, 0 estimated free')


@pytest.fixture
def world(tmp_path, monkeypatch):
    seats = {role: SimpleNamespace(role=role, name=role) for role in ('systems', 'desk')}
    svc = Service.__new__(Service)
    svc.runtime = tmp_path
    svc.ship = SimpleNamespace(runtime=tmp_path, seats=seats)
    svc.store = post.Store(tmp_path)
    svc._up = lambda name: True
    state = SimpleNamespace(now=0, limit=128, count=109, calls=[], service=svc)
    def clock():
        return state.now

    def sample():
        state.calls.append(clock())
        return state.count

    def line():
        return watch.Facts('ok', 0, 0, 0, operational_notices=notices.readings(tmp_path)).line()

    def advance(seconds=pressure.PERIOD):
        state.now += seconds
        if svc.inotify_monitor.due():
            svc.inotify_headroom()
        return line()

    def restart():
        svc.inotify_monitor = pressure.Monitor(clock=clock)
        svc.store = post.Store(tmp_path)

    def ns():
        return (1 + clock()) * 10**9

    monkeypatch.setattr(notices, 'writer_start', lambda pid: '123')
    monkeypatch.setattr(notices, 'time', SimpleNamespace(time_ns=ns, monotonic_ns=ns))
    monkeypatch.setattr(pressure, 'census', sample)
    monkeypatch.setattr(pressure, 'read_limit', lambda: state.limit)
    state.advance, state.restart, state.line = advance, restart, line
    restart()
    return state


def test_alarm_once_until_recovery_including_service_restart(world):
    svc = world.service
    low = 'inotify 109 descriptors observed, 0 processes unreadable, limit 128, 19 estimated free'
    assert low in world.advance()
    first, = svc.store.all()
    assert (first.sender, first.to, first.kind, first.body) == (post.SHIP, 'systems', 'report', low)
    world.count = 110
    assert '18 estimated free' in world.advance()
    world.restart()
    world.count = None
    line = world.advance()
    assert 'unknown' not in line
    assert low in line
    assert pressure.unknown_text(svc.runtime) == pressure.UNKNOWN_TEXT
    assert alarms.load(svc.runtime, post.SHIP, 'inotify')['key'] == 'low'
    world.count = 140
    assert '0 estimated free' in world.advance()
    assert [m.id for m in svc.store.all()] == [first.id]
    world.count = 108
    assert 'inotify' not in world.advance()
    assert pressure.unknown_text(svc.runtime) is None
    assert alarms.load(svc.runtime, post.SHIP, 'inotify')['key'] is None
    world.count = 109
    assert low in world.advance()
    assert len({m.id for m in svc.store.all()}) == 2


def test_unknown_with_no_episode_publishes_nothing(world):
    world.limit = None
    assert 'inotify' not in world.advance()
    assert pressure.unknown_text(world.service.runtime) == pressure.UNKNOWN_TEXT
    assert not world.calls
    world.limit, world.count = 128, None
    assert 'inotify' not in world.advance()
    assert not world.service.store.all()
    shown = {}
    pressure.attach(shown, world.service.runtime)
    assert shown['inotify_headroom'] == pressure.UNKNOWN_TEXT
    table = watch.render_table({'service': 'ok', 'seats': [], 'open_orders': [], 'usage': [],
                                'facts': watch.Facts('ok', 0, 0, 0), **shown})
    assert pressure.UNKNOWN_TEXT in table
    assert 'inotify' not in watch.Facts('ok', 0, 0, 0).line()
    world.count = 0
    assert 'inotify' not in world.advance()
    assert pressure.unknown_text(world.service.runtime) is None


def test_withheld_descriptors_are_named_in_the_low_reading(world):
    world.count = pressure.Reading(10, 2, 100)
    line = world.advance()
    assert '10 descriptors observed, 2 processes unreadable' in line
    assert '18 estimated free' in line


def test_only_a_slow_pass_counts_and_renewal_uses_the_saved_reading(world):
    assert 'inotify' not in world.advance(179)
    assert not world.calls
    assert '19 estimated free' in world.advance(1)
    world.count = 0
    for _ in range(3):
        assert '19 estimated free' in world.line()
    for step in (60, 60, 59):
        assert '19 estimated free' in world.advance(step)
    assert world.calls == [180]
    assert 'inotify' not in world.advance(1)
    assert world.calls == [180, 360]


def test_notice_failure_does_not_lose_or_duplicate_the_report(world, monkeypatch):
    def failed(*args):
        raise OSError
    with monkeypatch.context() as patch:
        patch.setattr(notices, 'publish', failed)
        with pytest.raises(OSError):
            world.advance()
    assert len(world.service.store.all()) == 1
    assert '19 estimated free' in world.advance(60)
    assert len(world.service.store.all()) == 1
    assert world.calls == [180]


def test_interrupted_post_reuses_saved_id_without_a_new_census(world, monkeypatch):
    def interrupted(*args):
        raise OSError
    svc = world.service
    with monkeypatch.context() as patch:
        patch.setattr(alarms, 'publish', interrupted)
        with pytest.raises(OSError):
            world.advance()
    saved, = alarms.load(svc.runtime, post.SHIP, 'inotify')['reports']
    assert not svc.store.all()
    world.advance(60)
    report, = svc.store.all()
    assert report.id == post.Message.from_json(saved).id
    assert world.calls == [180]


def test_dispatch_only_includes_the_monitor_when_due(world):
    from contextlib import nullcontext

    class Duties:
        def timings(self):
            return SimpleNamespace(measure=lambda name: nullcontext(), publish=lambda log: None)

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    dispatcher = Duties()
    dispatcher.inotify_monitor = world.service.inotify_monitor
    dispatcher.inotify_headroom = world.service.inotify_headroom
    Service._tick_steps(dispatcher)
    assert not world.calls
    world.now = pressure.PERIOD
    Service._tick_steps(dispatcher)
    assert world.calls == [pressure.PERIOD]
    assert '19 estimated free' in world.line()
