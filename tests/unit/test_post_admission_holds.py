"""A long post admission hold, logged once its lock is released, by its holder's fixed kind.

Generated locks, or real ones under a generated runtime, on an injected clock: no real time passes and no real seat is
touched. The line carries exactly the holder's fixed kind, the seat whose lock it is and the seconds held; nothing of a
wait, a hold, a refusal or a decision changes."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from quarterdeck import post, servicectl, ship_locks
from quarterdeck.service import ADMISSION_HOLDERS, Service

from .test_counted_fresh_reasons import Clock, log_lines

EVENT = 'post-admission-held'


class HeldLock:
    """ship_locks.held for a generated lock: ``waits`` seconds of the injected clock to take it, and a record of what
    each call was given and when each lock was released."""

    def __init__(self, clock, *, waits=0.0):
        self.clock, self.waits = clock, waits
        self.calls, self.released = [], []

    @contextmanager
    def held(self, lock, what, *, wait=ship_locks.WAIT, shared=False, create=True):
        self.calls.append(dict(what=what, wait=wait))
        self.clock.now += self.waits
        try:
            yield 7
        finally:
            self.released.append(what)


@pytest.fixture
def lock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(post, 'time', clock)
    held = HeldLock(clock)
    monkeypatch.setattr(ship_locks, 'held', held.held)
    return held


def hold(runtime, seat, seconds, clock, *, owner=False):
    with (post.own_admission if owner else post.admission)(runtime, seat):
        clock.now += seconds


@pytest.mark.parametrize('seconds, logged', [(1.999, None), (2.0, None), (2.0004, 2.0), (2.001, 2.001), (41.5, 41.5)])
def test_only_a_hold_strictly_over_two_seconds_is_logged_compared_before_rounding(tmp_path, lock, seconds, logged):
    hold(tmp_path, 'worker-1', seconds, lock.clock)
    expected = [] if logged is None else [{'event': EVENT, 'kind': 'other', 'seat': 'worker-1', 'held_s': logged}]
    assert log_lines(tmp_path, EVENT) == expected


def test_the_hold_is_measured_from_the_acquisition_not_the_wait(tmp_path, lock):
    lock.waits = 25.0  # a long wait for the lock, then a short hold: no line
    hold(tmp_path, 'worker-1', 1.5, lock.clock)
    lock.waits = 0.5
    hold(tmp_path, 'worker-1', 2.5, lock.clock)
    assert log_lines(tmp_path, EVENT) == [{'event': EVENT, 'kind': 'other', 'seat': 'worker-1', 'held_s': 2.5}]


def test_the_line_is_written_after_the_lock_is_released(tmp_path, lock, monkeypatch):
    seen = []
    original = servicectl.append_log

    def observed(runtime, event, **data):
        if event == EVENT:
            seen.append(list(lock.released))
        original(runtime, event, **data)

    monkeypatch.setattr(servicectl, 'append_log', observed)
    hold(tmp_path, 'worker-1', 3.0, lock.clock)
    assert seen == [['worker-1: post admission']]


@pytest.mark.parametrize('kind', post.HOLDER_KINDS)
def test_the_innermost_named_path_at_the_acquisition_is_the_holder(tmp_path, lock, kind):
    with post.holder('delivery'), post.holder(kind):
        hold(tmp_path, 'worker-1', 3.0, lock.clock)
    with post.holder('compaction'):
        with post.admission(tmp_path, 'desk'):
            with post.holder('qd post'):  # named after the lock was taken: the taker stays the holder
                lock.clock.now += 3.0
    assert [(line['kind'], line['seat']) for line in log_lines(tmp_path, EVENT)] == [(kind, 'worker-1'),
                                                                                     ('compaction', 'desk')]


def test_an_unknown_kind_is_refused_and_names_nothing(tmp_path, lock):
    with pytest.raises(ValueError):
        with post.holder('anything else'):
            pytest.fail('never entered')
    hold(tmp_path, 'worker-1', 3.0, lock.clock)
    assert [line['kind'] for line in log_lines(tmp_path, EVENT)] == ['other']


@pytest.fixture
def clock(monkeypatch):
    """Only post's clock is injected: the locks are the real ones, under a generated runtime."""
    clock = Clock()
    monkeypatch.setattr(post, 'time', clock)
    return clock


def test_a_nested_owners_admission_is_not_a_second_hold_and_each_lock_counts_once(tmp_path, clock, monkeypatch):
    taken = []
    real = ship_locks.held

    def counted(lock, what, **options):
        taken.append(what)
        return real(lock, what, **options)

    monkeypatch.setattr(ship_locks, 'held', counted)
    with post.holder('fresh start'), post.own_admission(tmp_path, 'worker-1'):
        with post.admission(tmp_path, 'worker-1'):  # the owner's own: no lock is taken, nothing is counted twice
            clock.now += 2.5
        with post.admission(tmp_path, 'desk'):  # another seat's lock, its own hold
            clock.now += 2.5
    assert taken == ['worker-1: post admission', 'desk: post admission']
    assert log_lines(tmp_path, EVENT) == [
        {'event': EVENT, 'kind': 'fresh start', 'seat': 'desk', 'held_s': 2.5},
        {'event': EVENT, 'kind': 'fresh start', 'seat': 'worker-1', 'held_s': 5.0}]


def test_a_busy_admission_is_refused_as_before_and_logs_no_hold(tmp_path, clock):
    """A real lock another holder keeps: the admission is refused at once, by the same Busy, and no hold is logged,
    since none was taken; once it is free the next admission is taken and released as ever."""
    with ship_locks.held(post._admission_lock(tmp_path, 'worker-1'), 'another holder'):
        with pytest.raises(ship_locks.Busy, match='worker-1: post admission'):
            with post.holder('delivery'), post.admission(tmp_path, 'worker-1', wait=0):
                pytest.fail('a busy post admits nothing')
    with post.holder('delivery'), post.admission(tmp_path, 'worker-1', wait=0):
        clock.now += 3.0
    assert log_lines(tmp_path, EVENT) == [{'event': EVENT, 'kind': 'delivery', 'seat': 'worker-1', 'held_s': 3.0}]


def test_one_line_even_when_the_act_raises_and_the_error_is_unchanged(tmp_path, lock):
    class Generated(Exception):
        pass

    with pytest.raises(Generated, match='generated'):
        with post.holder('model mismatch'), post.admission(tmp_path, 'worker-1'):
            lock.clock.now += 4.0
            raise Generated('generated')
    assert lock.released == ['worker-1: post admission']
    assert log_lines(tmp_path, EVENT) == [{'event': EVENT, 'kind': 'model mismatch', 'seat': 'worker-1',
                                           'held_s': 4.0}]


@pytest.mark.parametrize('failure', [OSError, RuntimeError])
def test_a_line_that_cannot_be_written_changes_nothing(tmp_path, lock, monkeypatch, failure):
    def broken(runtime, event, **data):
        raise failure('generated')

    monkeypatch.setattr(servicectl, 'append_log', broken)
    admitted = []
    with post.admission(tmp_path, 'worker-1'):
        admitted.append(True)
        lock.clock.now += 3.0
    with pytest.raises(KeyError):  # the act's own error, never the log's
        with post.admission(tmp_path, 'worker-1'):
            lock.clock.now += 3.0
            raise KeyError('the act')
    assert admitted == [True] and lock.released == ['worker-1: post admission'] * 2


def test_short_holds_and_the_counted_lines_are_as_before(tmp_path, lock):
    with post.shared_limit(5.0), post.limit_label('direct'):
        hold(tmp_path, 'worker-1', 0.5, lock.clock)
    assert log_lines(tmp_path, EVENT) == []
    assert log_lines(tmp_path, 'counted-fresh-admission') == [
        {'event': 'counted-fresh-admission', 'path': 'direct', 'outcome': 'admitted',
         'waited_s': 0.0, 'bound_s': 5.0, 'budget_s': 5.0}]


def test_each_named_duty_is_a_real_step_of_the_service_and_names_its_own_kind():
    assert set(ADMISSION_HOLDERS.values()) <= set(post.HOLDER_KINDS)
    assert all(callable(getattr(Service, name, None)) for name in ADMISSION_HOLDERS)


def checkpoint_service(monkeypatch, seen, *, failing=None):
    """A stand-in service whose drains are the real ones: its drop filing and its delivery drain record the holder
    each runs under; ``failing`` names a step that raises."""
    def record(name):
        def step(*args, **kwargs):
            seen.append((name, post._HOLDER.get()))
            if name == failing:
                raise RuntimeError('generated')
        return step

    stand_in = SimpleNamespace(_accounting_tick=True, next_mail_check=0.0, delivery_ready=False,
                               filed_recipients={'worker-1': None}, status_reader=None,
                               loop_stamp=lambda name: None, log=lambda *a, **k: None,
                               heartbeat=record('heartbeat'), status_due=record('status_due'),
                               file_drops=record('file_drops'),
                               timings=lambda: SimpleNamespace(measure=lambda name: contextmanager(lambda: (yield))()))
    stand_in.drain_drops = lambda: Service.drain_drops(stand_in)
    stand_in.drain_deliveries = lambda exclude=None: Service.drain_deliveries(stand_in, exclude=exclude)
    stand_in.drain_accounting = record('drain_accounting')
    stand_in.drain_requests = record('drain_requests')
    # The delivery drain's first act, before it reads a seat, is its filed reading's end: its holder is seen there.
    monkeypatch.setattr(post, 'finish_filed_reading', record('drain_deliveries'))
    return stand_in


def test_the_drains_name_their_holders_between_duties(monkeypatch):
    seen = []
    stand_in = checkpoint_service(monkeypatch, seen)
    with post.holder('compaction'):
        Service._drain_between_duties(stand_in)
        assert post._HOLDER.get() == 'compaction'
    assert seen == [('file_drops', 'qd post'), ('drain_deliveries', 'delivery'), ('drain_accounting', 'other'),
                    ('drain_requests', 'other')]


def test_a_mail_checkpoint_names_its_drains_never_the_duty_it_interrupts(monkeypatch):
    seen = []
    stand_in = checkpoint_service(monkeypatch, seen)
    with post.holder('inbox render'):  # as service_inbox.render_seats calls mail_checkpoint('inboxes')
        Service.mail_checkpoint(stand_in, 'inboxes')
        assert post._HOLDER.get() == 'inbox render'
    assert seen == [('heartbeat', 'other'), ('file_drops', 'qd post'), ('drain_deliveries', 'delivery')]


def test_an_act_checkpoint_names_its_drains_never_the_act_it_interrupts(monkeypatch):
    seen = []
    stand_in = checkpoint_service(monkeypatch, seen)
    with post.holder('fresh start'):
        Service.act_checkpoint(stand_in, SimpleNamespace(name='worker-2'))
        assert post._HOLDER.get() == 'fresh start'
    assert seen == [('file_drops', 'qd post'), ('status_due', 'other'), ('drain_deliveries', 'delivery')]


@pytest.mark.parametrize('failing', ['heartbeat', 'file_drops', 'drain_deliveries'])
def test_the_outer_holder_is_restored_whatever_a_checkpoint_meets(monkeypatch, failing):
    seen = []
    stand_in = checkpoint_service(monkeypatch, seen, failing=failing)
    with post.holder('inbox render'):
        try:
            Service.mail_checkpoint(stand_in, 'inboxes')
        except RuntimeError:
            pass
        assert post._HOLDER.get() == 'inbox render'
    with post.holder('fresh start'):
        Service.act_checkpoint(stand_in, SimpleNamespace(name='worker-2'))  # its failures are suppressed, as before
        assert post._HOLDER.get() == 'fresh start'
    assert post._HOLDER.get() == 'other'
