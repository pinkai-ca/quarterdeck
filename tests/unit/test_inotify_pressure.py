"""Synthetic proc trees and slow service ticks. No kernel census or limit changes."""

import errno
import json
import os
import time
from types import SimpleNamespace

import pytest

from quarterdeck import (
    alarms, cli, inotify_pressure as pressure, operational_notices as notices, post, presentation,
    servicectl, ship as shipmod, status_snapshot, watch,
)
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
    assert pressure.census(tmp_path, clock=lambda: 0) == pressure.Reading(3, 0)


@pytest.mark.parametrize('missing, expected', [
    ('empty', pressure.Reading(0, 0)),
    ('uid', pressure.Reading(1, 1)),
    ('status', pressure.Reading(1, 0)),
    ('fd', pressure.Reading(1, 0)),
    ('link', pressure.Reading(1, 0)),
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


def _owners(real_open):
    owners = {}

    def open_hook(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is not None:
            return real_open(path, flags, mode, dir_fd=dir_fd)
        fd = real_open(path, flags, mode)
        name = str(path)
        pid = name.rsplit('/', 1)[-1]
        if pid.isdigit():
            owners[fd] = pid
        return fd

    return owners, open_hook


def _same_open_file(fd, saved):
    """The open file is `saved`, even after the kernel reuses the number."""
    try:
        current = os.fstat(fd)
    except OSError:
        return False
    return os.path.samestat(current, saved)


def test_a_denied_descriptor_directory_is_counted_and_skipped(tmp_path, monkeypatch):
    (process(tmp_path) / '1').symlink_to('anon_inode:inotify')
    folder = process(tmp_path, 102)
    (folder / '9').symlink_to('anon_inode:inotify')
    real_open = os.open
    owners, open_hook = _owners(real_open)

    def blocked(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is not None and path == 'fd' and owners.get(dir_fd) == '102':
            raise PermissionError(errno.EACCES, 'Permission denied', path)
        return open_hook(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, 'open', blocked)
    assert pressure.census(tmp_path, clock=lambda: 0) == pressure.Reading(1, 1)


def test_denied_links_count_the_process_once(tmp_path, monkeypatch):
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
    assert pressure.census(tmp_path, clock=lambda: 0) == pressure.Reading(2, 1)


def test_one_reserve_covers_193_refusals_and_three_closed_directories(tmp_path, monkeypatch):
    heavy = process(tmp_path, 201)
    for number in range(193):
        (heavy / str(number)).symlink_to('anon_inode:inotify')
    for pid in (202, 203, 204):
        process(tmp_path, pid)
    (process(tmp_path, 205) / '1').symlink_to('anon_inode:inotify')
    heavy_dir = os.stat(heavy)
    closed_dirs = [os.stat(tmp_path / str(pid)) for pid in (202, 203, 204)]
    real_open, real_link = os.open, os.readlink
    link_denials = 0
    dir_denials = 0

    def blocked_open(path, flags, mode=0o777, *, dir_fd=None):
        nonlocal dir_denials
        if dir_fd is not None and path == 'fd' and any(
                _same_open_file(dir_fd, saved) for saved in closed_dirs):
            dir_denials += 1
            raise PermissionError(errno.EACCES, 'Permission denied', path)
        if dir_fd is None:
            return real_open(path, flags, mode)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    def blocked_link(name, dir_fd=None):
        nonlocal link_denials
        if dir_fd is not None and _same_open_file(dir_fd, heavy_dir):
            link_denials += 1
            raise PermissionError(errno.EACCES, 'Permission denied', name)
        if dir_fd is None:
            return real_link(name)
        return real_link(name, dir_fd=dir_fd)

    monkeypatch.setattr(os, 'open', blocked_open)
    monkeypatch.setattr(os, 'readlink', blocked_link)
    reading = pressure.census(tmp_path, clock=lambda: 0)
    assert link_denials == 193
    assert dir_denials == 3
    assert reading == pressure.Reading(1, 4)
    assert pressure.headroom(128, reading) == 123
    assert pressure.headroom(128, pressure.Reading(0, 4)) == 124
    assert pressure.headroom(128, pressure.Reading(105, 4)) == 19
    assert pressure.headroom(128, pressure.Reading(104, 4)) == 20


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
    assert pressure.census(tmp_path, clock=lambda: 0) == pressure.Reading(1, 0)


@pytest.mark.parametrize('code', [errno.ENOENT, errno.ESRCH])
def test_a_vanished_status_read_is_skipped(tmp_path, monkeypatch, code):
    (process(tmp_path) / '1').symlink_to('anon_inode:inotify')
    process(tmp_path, 102)
    saved = os.stat(tmp_path / '102' / 'status')
    real_read = os.read
    fires = 0

    def read_hook(fd, size):
        nonlocal fires
        if _same_open_file(fd, saved):
            fires += 1
            raise OSError(code, 'gone', 'status')
        return real_read(fd, size)

    monkeypatch.setattr(os, 'read', read_hook)
    assert pressure.census(tmp_path, clock=lambda: 0) == pressure.Reading(1, 0)
    assert fires == 1


def test_an_unlistable_process_table_is_cut_short(tmp_path, monkeypatch):
    (process(tmp_path) / '1').symlink_to('anon_inode:inotify')
    real = os.scandir

    def hooked(path):
        if os.fspath(path) == os.fspath(tmp_path):
            raise OSError(errno.EIO, 'cannot list', os.fspath(path))
        return real(path)

    monkeypatch.setattr(os, 'scandir', hooked)
    assert pressure.census(tmp_path, clock=lambda: 0) is None


def test_headroom_needs_a_limit_and_a_reading():
    assert pressure.headroom(None, pressure.Reading(0, 4)) is None
    assert pressure.headroom(128, None) is None
    assert pressure.notice_text(105, 4, 128, 19) == (
        'inotify 105 descriptors observed, 4 processes unreadable, limit 128, 19 estimated free')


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
    world.count = 108
    assert '20 estimated free' in world.advance()
    world.count = 110
    assert '18 estimated free' in world.advance()
    world.count = 103
    assert '25 estimated free' in world.advance()
    filed, = svc.store.all()
    assert filed.id == first.id and filed.body == low
    assert alarms.load(svc.runtime, post.SHIP, 'inotify')['body'].endswith('25 estimated free')
    world.restart()
    world.count = 99
    assert '29 estimated free' in world.advance()
    assert [m.id for m in svc.store.all()] == [first.id]
    assert alarms.load(svc.runtime, post.SHIP, 'inotify')['key'] == 'low'
    world.restart()
    world.count = None
    line = world.advance()
    assert 'unknown' not in line
    assert '29 estimated free' in line
    assert pressure.unknown_text(svc.runtime) == pressure.UNKNOWN_TEXT
    assert alarms.load(svc.runtime, post.SHIP, 'inotify')['key'] == 'low'
    world.count = 140
    assert '0 estimated free' in world.advance()
    assert [m.id for m in svc.store.all()] == [first.id]
    world.count = 98
    assert 'inotify' not in world.advance()
    assert pressure.unknown_text(svc.runtime) is None
    assert alarms.load(svc.runtime, post.SHIP, 'inotify')['key'] is None
    world.count = 109
    assert low in world.advance()
    assert len({m.id for m in svc.store.all()}) == 2


def test_middle_range_without_a_previous_low_stays_quiet(world):
    world.count = 108
    assert 'inotify' not in world.advance()
    world.count = 99
    assert 'inotify' not in world.advance()
    assert not world.service.store.all()
    assert alarms.load(world.service.runtime, post.SHIP, 'inotify')['key'] is None
    world.count = 109
    assert '19 estimated free' in world.advance()
    assert len(world.service.store.all()) == 1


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


def test_one_reserve_holds_through_104_and_clears_at_94(world):
    world.count = pressure.Reading(0, 4)
    assert 'inotify' not in world.advance()
    world.count = pressure.Reading(104, 4)
    assert 'inotify' not in world.advance()
    assert not world.service.store.all()
    world.count = pressure.Reading(105, 4)
    line = world.advance()
    assert '105 descriptors observed, 4 processes unreadable' in line
    assert '19 estimated free' in line
    first, = world.service.store.all()
    world.count = pressure.Reading(104, 4)
    line = world.advance()
    assert '104 descriptors observed, 4 processes unreadable' in line
    assert '20 estimated free' in line
    assert [m.id for m in world.service.store.all()] == [first.id]
    world.count = pressure.Reading(95, 4)
    assert '29 estimated free' in world.advance()
    assert [m.id for m in world.service.store.all()] == [first.id]
    world.count = pressure.Reading(94, 4)
    assert 'inotify' not in world.advance()
    assert [m.id for m in world.service.store.all()] == [first.id]
    assert alarms.load(world.service.runtime, post.SHIP, 'inotify')['key'] is None


def test_saved_detail_reaches_status_through_the_real_readers(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('[ship]\nname="synthetic"\ncode="checkout"\n')
    ship = shipmod.load(tmp_path)
    ship.runtime.mkdir()
    lock = servicectl.acquire_lock(ship.runtime)
    servicectl.write_heartbeat(ship.runtime)
    servicectl.write_pass(ship.runtime, 'pass')
    clock = [time.time_ns(), time.monotonic_ns()]
    monkeypatch.setattr(status_snapshot, 'time', SimpleNamespace(time_ns=lambda: clock[0], monotonic_ns=lambda: clock[1]))
    try:
        quiet = watch.status_reading(ship, SimpleNamespace())
        assert 'inotify_headroom' not in quiet
        status_snapshot.publish(ship, quiet, wall=clock[0], monotonic=clock[1],
                                framework=presentation.framework_stamp(), stamp=presentation.fingerprint(ship.file))
        saved = json.loads(status_snapshot.path(ship.runtime).read_text())
        assert 'inotify_headroom' not in saved['reading']
        public = json.loads(status_snapshot.path(ship.runtime, status_snapshot.PUBLIC).read_text())
        assert 'inotify_headroom' not in public['reading']

        seats = {role: SimpleNamespace(role=role, name=role) for role in ('systems', 'desk')}
        svc = Service.__new__(Service)
        svc.runtime = ship.runtime
        svc.ship = SimpleNamespace(runtime=ship.runtime, seats=seats)
        svc.store = post.Store(ship.runtime)
        svc._up = lambda name: True
        state = SimpleNamespace(now=0, count=pressure.Reading(105, 4))

        def tick():
            return state.now

        def ns():
            return (1 + tick()) * 10**9

        monkeypatch.setattr(notices, 'writer_start', lambda pid: '123')
        monkeypatch.setattr(notices, 'time', SimpleNamespace(time_ns=ns, monotonic_ns=ns))
        monkeypatch.setattr(pressure, 'census', lambda *args, **kwargs: state.count)
        monkeypatch.setattr(pressure, 'read_limit', lambda: 128)
        monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
        monkeypatch.setattr(cli.Tmux, 'for_ship', lambda ship: SimpleNamespace())
        svc.inotify_monitor = pressure.Monitor(clock=tick)
        state.now = pressure.PERIOD
        svc.inotify_headroom()
        low = 'inotify 105 descriptors observed, 4 processes unreadable, limit 128, 19 estimated free'
        state.count = None
        state.now += pressure.PERIOD
        svc.inotify_headroom()

        cold = watch.status_reading(ship, SimpleNamespace())
        assert cold['inotify_headroom'] == pressure.UNKNOWN_TEXT
        assert low in cold['facts'].operational_notices
        assert low in cold['facts'].line()
        assert pressure.UNKNOWN_TEXT not in cold['facts'].line()
        assert pressure.UNKNOWN_TEXT in watch.render_table(cold)
        served, reason = status_snapshot.served_result(ship)
        assert reason is None and served['inotify_headroom'] == pressure.UNKNOWN_TEXT
        on_disk = json.loads(status_snapshot.path(ship.runtime).read_text())
        assert on_disk == saved and 'inotify_headroom' not in on_disk['reading']
        public_now = json.loads(status_snapshot.path(ship.runtime, status_snapshot.PUBLIC).read_text())
        assert 'inotify_headroom' not in public_now['reading']
        detailed = cli.cmd_status(SimpleNamespace(json=False, line=False))
        assert detailed.data['inotify_headroom'] == pressure.UNKNOWN_TEXT
        assert pressure.UNKNOWN_TEXT in detailed.render(detailed.data)
        served_command = cli.cmd_status(SimpleNamespace(json=True, line=False))
        assert served_command.data['inotify_headroom'] == pressure.UNKNOWN_TEXT
        line = cli.cmd_status(SimpleNamespace(json=False, line=True))
        rendered = line.render(line.data)
        text = rendered if isinstance(rendered, str) else '\n'.join(rendered)
        assert low in text and pressure.UNKNOWN_TEXT not in text

        state.count = pressure.Reading(104, 4)
        state.now += pressure.PERIOD
        svc.inotify_headroom()
        held = watch.status_reading(ship, SimpleNamespace())
        held_notice = 'inotify 104 descriptors observed, 4 processes unreadable, limit 128, 20 estimated free'
        assert 'inotify_headroom' not in held
        assert held_notice in held['facts'].operational_notices
        assert held_notice in held['facts'].line()
        assert len(svc.store.all()) == 1

        state.count = pressure.Reading(94, 4)
        state.now += pressure.PERIOD
        svc.inotify_headroom()
        recovered = watch.status_reading(ship, SimpleNamespace())
        assert 'inotify_headroom' not in recovered
        assert 'inotify' not in recovered['facts'].line()
    finally:
        lock.close()


def test_unreadable_journal_preserves_unknown(world, monkeypatch):
    world.count = 109
    assert '19 estimated free' in world.advance()
    ids = [m.id for m in world.service.store.all()]

    def broken(*args, **kwargs):
        raise alarms.JournalError('alarm journal unreadable; reports held')

    monkeypatch.setattr(alarms, 'load', broken)
    world.count = None
    line = world.advance()
    assert pressure.unknown_text(world.service.runtime) == pressure.UNKNOWN_TEXT
    assert '19 estimated free' in line
    assert pressure.UNKNOWN_TEXT not in line
    assert [m.id for m in world.service.store.all()] == ids
    world.count = 110
    with pytest.raises(alarms.JournalError):
        world.advance()
    assert world.service.inotify_monitor.pending is True
    assert [m.id for m in world.service.store.all()] == ids
    world.restart()
    world.count = None
    world.advance()
    assert pressure.unknown_text(world.service.runtime) == pressure.UNKNOWN_TEXT
    assert [m.id for m in world.service.store.all()] == ids
    world.count = 103
    assert 'inotify' not in world.advance()
    assert world.service.inotify_monitor.pending is False
    assert [m.id for m in world.service.store.all()] == ids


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
