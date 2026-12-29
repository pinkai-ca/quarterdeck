"""Synthetic proc trees and slow service ticks. No kernel census or limit changes."""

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
    assert pressure.census(tmp_path, clock=lambda: 0) == 3


@pytest.mark.parametrize('missing', ['empty', 'uid', 'status', 'fd', 'link', 'budget', 'entries'])
def test_partial_census_discards_even_a_known_count(tmp_path, monkeypatch, missing):
    if missing == 'empty':
        assert pressure.census(tmp_path, clock=lambda: 0) is None
        return
    (process(tmp_path) / '1').symlink_to('anon_inode:inotify')
    folder = process(tmp_path, 102)
    if missing == 'uid':
        (folder.parent / 'status').write_text('Uid:\tunreadable\n')
    if missing == 'status':
        (folder.parent / 'status').unlink()
    if missing == 'fd':
        folder.rmdir()
    if missing == 'link':
        (folder / '2').touch()
    if missing == 'entries':
        monkeypatch.setattr(pressure, 'MAX_ENTRIES', 1)
    times = iter([0]) if missing == 'budget' else iter([])
    assert pressure.census(tmp_path, clock=lambda: next(times, pressure.BUDGET if missing == 'budget' else 0)) is None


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
    low = 'inotify 109 observed descriptors, limit 128, 19 estimated free'
    assert low in world.advance()
    first, = svc.store.all()
    assert (first.sender, first.to, first.kind, first.body) == (post.SHIP, 'systems', 'report', low)
    world.count = 110
    assert '18 estimated free' in world.advance()
    world.restart()
    world.count = None
    assert 'inotify estimated headroom unknown' in world.advance()
    world.count = 140
    assert '0 estimated free' in world.advance()
    assert [m.id for m in svc.store.all()] == [first.id]
    world.count = 108
    assert 'inotify' not in world.advance()
    assert alarms.load(svc.runtime, post.SHIP, 'inotify')['key'] is None
    world.count = 109
    assert low in world.advance()
    assert len({m.id for m in svc.store.all()}) == 2


def test_missing_evidence_is_unknown_from_the_first_reading(world):
    world.limit = None
    assert 'inotify estimated headroom unknown' in world.advance()
    assert not world.calls
    world.limit, world.count = 128, None
    assert 'inotify estimated headroom unknown' in world.advance()
    assert not world.service.store.all()
    world.count = 0
    assert 'inotify' not in world.advance()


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
