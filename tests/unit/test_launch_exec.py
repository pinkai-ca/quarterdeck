"""A just-started launch is proved at its program's own exec: one classified reading per observation, generated."""

from types import SimpleNamespace

import pytest

from quarterdeck import program_rollout as rollout
from quarterdeck import seat as seats

PIN = SimpleNamespace(path='/generated/pin')
LAUNCH = SimpleNamespace(pid=7, start='70', at='generated', pane='%7')


class Readings:
    """The process's executable as a sequence of readings, one per stat of /proc/7/exe; the last one repeats."""

    def __init__(self, monkeypatch, sequence, *, final=True, starts=None, stages=('sh', 'env', 'python')):
        self.sequence, self.reads, self.starts = list(sequence), 0, list(starts or [])
        names = {'sh': '/generated/sh', 'env': '/generated/env', 'python': '/generated/python'}
        self.identities = {'/generated/pin': ('file', 'pin'), '/generated/other': ('file', 'other'),
                           **{path: ('file', name) for name, path in names.items()}}
        monkeypatch.setattr(rollout, '_file_identity', self.identity)
        monkeypatch.setattr(rollout, '_launch_stages', lambda: {('file', name) for name in stages})
        monkeypatch.setattr(seats, 'process_start', self.start)
        monkeypatch.setattr(rollout.os.path, 'samefile',
                            lambda left, right: final if str(left) == '/proc/7/exe' else left == right)
        monkeypatch.setattr(rollout.time, 'sleep', lambda seconds: None)

    def identity(self, path):
        if str(path) != '/proc/7/exe':
            return self.identities.get(str(path))
        self.reads += 1
        now = self.sequence[min(self.reads, len(self.sequence)) - 1]
        return None if now is None else ('file', now)

    def start(self, pid):
        return self.starts.pop(0) if self.starts else '70'


class Seat:
    def __init__(self, launches=None):
        self.launches = list(launches or [])

    def launched(self):
        return self.launches.pop(0) if self.launches else LAUNCH


def test_a_stage_then_the_pin_is_proved_on_the_reading_that_saw_the_pin(monkeypatch):
    readings = Readings(monkeypatch, ['python', 'env', 'pin'])
    assert rollout.executed(LAUNCH, PIN, seat=Seat(), wait=True) is True
    assert readings.reads == 3  # one stat per observation: a stage read, then the pin read, never mixed


def test_a_change_between_two_reads_of_one_observation_cannot_be_called_another_executable(monkeypatch):
    # The earlier form read samefile and then a second stat: a gate seen first and the pin second was refused as
    # "another executable". One reading per observation sees either the stage or the pin.
    readings = Readings(monkeypatch, ['python', 'pin'])
    assert rollout.executed(LAUNCH, PIN, seat=Seat(), wait=True) is True
    assert readings.reads == 2


def test_without_a_fresh_start_a_stage_is_not_waited_for(monkeypatch):
    readings = Readings(monkeypatch, ['python', 'pin'])
    assert rollout.executed(LAUNCH, PIN, seat=Seat(), wait=False) == 'it still runs a launch stage, not its program'
    assert readings.reads == 1


def test_anything_but_a_stage_or_the_pin_is_refused_at_once(monkeypatch):
    readings = Readings(monkeypatch, ['python', 'other', 'pin'])
    assert rollout.executed(LAUNCH, PIN, seat=Seat(), wait=True) == 'it runs another executable than the pin'
    assert readings.reads == 2


def test_an_ended_process_is_unreadable_not_waited_for(monkeypatch):
    Readings(monkeypatch, ['python', None, 'pin'])
    assert rollout.executed(LAUNCH, PIN, seat=Seat(), wait=True) == 'its executable cannot be read'


def test_a_stage_past_the_bound_is_refused(monkeypatch):
    Readings(monkeypatch, ['python'])
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(rollout.time, 'monotonic', lambda: next(clock))
    monkeypatch.setattr(rollout, 'EXEC_SECONDS', 25)
    assert rollout.executed(LAUNCH, PIN, seat=Seat(), wait=True) == 'its program did not start within 25 s'


def test_a_changed_process_while_waiting_is_refused(monkeypatch):
    Readings(monkeypatch, ['python', 'pin'], starts=['71'])
    assert rollout.executed(LAUNCH, PIN, seat=Seat(), wait=True) == (
        'its process or launch changed before its program started')


def test_a_changed_launch_while_waiting_is_refused(monkeypatch):
    Readings(monkeypatch, ['python', 'pin'])
    other = SimpleNamespace(**{**vars(LAUNCH), 'at': 'another'})
    assert rollout.executed(LAUNCH, PIN, seat=Seat([other]), wait=True) == (
        'its process or launch changed before its program started')


def test_identity_is_checked_again_when_a_wait_ends_at_the_pin(monkeypatch):
    Readings(monkeypatch, ['python', 'pin'], starts=['70', '71'])
    assert rollout.executed(LAUNCH, PIN, seat=Seat(), wait=True) == (
        'its process or launch changed while its program started')


def test_the_final_samefile_proof_is_kept(monkeypatch):
    Readings(monkeypatch, ['pin'], final=False)
    assert rollout.executed(LAUNCH, PIN, seat=Seat(), wait=True) == 'it runs another executable than the pin'


def test_an_unreadable_pin_proves_nothing(monkeypatch):
    readings = Readings(monkeypatch, ['pin'])
    assert rollout.executed(LAUNCH, SimpleNamespace(path='/generated/absent'), seat=Seat(), wait=True) == (
        'the pin cannot be read')
    assert readings.reads == 0


@pytest.mark.parametrize('started, expected', [
    (None, 'launched executable identity is unproved (it still runs a launch stage, not its program)'),
    ({'at': 'another', 'pane': '%7', 'pid': 7, 'start': '70'},
     'launched executable identity is unproved (it still runs a launch stage, not its program)'),
    ({'at': 'generated', 'pane': '%7', 'pid': 7, 'start': '70'}, None),
])
def test_only_the_launch_this_move_just_started_is_waited_for(monkeypatch, started, expected):
    Readings(monkeypatch, ['python', 'pin'])
    checks = []
    monkeypatch.setattr(rollout, '_require_launch_fields', lambda *args: checks.append(args[1]))
    seat = Seat()
    seat._release_started = started
    if expected is None:
        assert rollout._launch(seat, PIN, 'v') is LAUNCH
        assert checks == [LAUNCH, LAUNCH]  # the pane and the launch fields again, after the wait
        assert seat._release_started is None  # taken by its one destination proof
    else:
        with pytest.raises(rollout.Held, match=r'\(it still runs a launch stage'):
            rollout._launch(seat, PIN, 'v')
        assert checks == [LAUNCH]


def test_a_later_check_on_the_same_seat_does_not_wait_again(monkeypatch):
    readings = Readings(monkeypatch, ['pin', 'python', 'pin'])
    monkeypatch.setattr(rollout, '_require_launch_fields', lambda *args: None)
    seat = Seat()
    seat._release_started = {'at': 'generated', 'pane': '%7', 'pid': 7, 'start': '70'}
    assert rollout._launch(seat, PIN, 'v') is LAUNCH
    with pytest.raises(rollout.Held, match=r'\(it still runs a launch stage'):
        rollout._launch(seat, PIN, 'v')
    assert readings.reads == 2


def test_the_mark_is_taken_even_when_the_first_proof_refuses(monkeypatch):
    def refused(*args):
        raise rollout.Held('pane, process or launched release differs from its proof')

    monkeypatch.setattr(rollout, '_require_launch_fields', refused)
    seat = Seat()
    seat._release_started = {'at': 'generated', 'pane': '%7', 'pid': 7, 'start': '70'}
    with pytest.raises(rollout.Held):
        rollout._launch(seat, PIN, 'v')
    assert seat._release_started is None


def test_readings_are_bounded_even_when_the_clock_never_passes_the_deadline(monkeypatch):
    readings = Readings(monkeypatch, ['python'])
    monkeypatch.setattr(rollout.time, 'monotonic', lambda: 0.0)  # every reading scheduled "in time"
    monkeypatch.setattr(rollout, 'EXEC_SECONDS', 0.1)
    monkeypatch.setattr(rollout, 'EXEC_POLL', 0.02)
    assert rollout.executed(LAUNCH, PIN, seat=Seat(), wait=True) == 'its program did not start within 0.1 s'
    assert readings.reads == int(0.1 / 0.02) + 2


def test_a_pin_read_after_a_late_reschedule_is_still_proved(monkeypatch):
    readings = Readings(monkeypatch, ['python', 'pin'])
    now = [0.0]
    monkeypatch.setattr(rollout.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(rollout.time, 'sleep', lambda seconds: now.__setitem__(0, 99.0))  # woken past the deadline
    monkeypatch.setattr(rollout, 'EXEC_SECONDS', 1.0)
    assert rollout.executed(LAUNCH, PIN, seat=Seat(), wait=True) is True  # the reading it woke to is the pin
    assert readings.reads == 2


def test_a_stage_read_after_a_late_reschedule_is_refused_without_another_reading(monkeypatch):
    readings = Readings(monkeypatch, ['python', 'python', 'pin'])
    now = [0.0]
    monkeypatch.setattr(rollout.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(rollout.time, 'sleep', lambda seconds: now.__setitem__(0, 99.0))
    monkeypatch.setattr(rollout, 'EXEC_SECONDS', 1.0)
    assert rollout.executed(LAUNCH, PIN, seat=Seat(), wait=True) == 'its program did not start within 1 s'
    assert readings.reads == 2
