"""The service's stop says when and where it met the service, and never changes the stop (shutdown.Stop).

Stand-in duties and an injected clock; one real SIGTERM to a process this test starts, on a private runtime folder."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import textwrap
import time

import pytest

from quarterdeck import shutdown
from quarterdeck import service as servicemod

KEYS = {'at', 'event', 'pid', 'start', 'stop_ns'}
FIELDS = {
    shutdown.SIGNALLED: {'signal_ns', 'repeat', 'duty', 'duty_ms', 'deferral', 'held_ms'},
    shutdown.RELEASED: {'deferral', 'held_ms', 'since_signal_ms'},
    shutdown.UNWOUND: {'since_signal_ms'},
    shutdown.LONG_DEFERRAL: {'deferral', 'held_ms'},
}
DEFERRALS = {'none', 'delivery', 'relaunch', 'delivery+relaunch'}


class Clock:
    def __init__(self):
        self.ns = 1_000_000_000

    def __call__(self):
        return self.ns

    def advance(self, seconds):
        self.ns += int(seconds * 1e9)


@pytest.fixture
def clock(monkeypatch):
    one = Clock()
    monkeypatch.setattr(shutdown, '_clock', one)
    return one


@pytest.fixture
def stop(tmp_path):
    return shutdown.Stop(tmp_path / 'runtime', log_path=tmp_path / 'service.log')


def lines(stop):
    try:
        rows = [json.loads(line) for line in Path(stop.log_path).read_text().splitlines()]
    except FileNotFoundError:
        return []
    for row in rows:
        assert set(row) == KEYS | FIELDS[row['event']], 'numbers and fixed labels only'
        assert row['pid'] == os.getpid() or isinstance(row['pid'], int)
        if 'deferral' in row:
            assert row['deferral'] in DEFERRALS
        for key in ('stop_ns', 'signal_ns', 'duty_ms', 'held_ms', 'since_signal_ms'):
            assert row.get(key) is None or type(row[key]) is int
    return rows


def test_an_ordinary_stop_says_its_duty_and_exits_at_once(stop, clock):
    stop.note_duty('status')
    clock.advance(4.25)
    with pytest.raises(SystemExit):
        stop.signal(signal.SIGTERM, None)
    (row,) = lines(stop)
    assert row['event'] == shutdown.SIGNALLED and row['duty'] == 'status' and row['duty_ms'] == 4250
    assert row['deferral'] == 'none' and row['held_ms'] is None and row['repeat'] is False
    assert row['stop_ns'] == row['signal_ns'] == clock.ns
    clock.advance(0.5)
    stop.unwound()
    signalled, unwound = lines(stop)
    assert unwound['event'] == shutdown.UNWOUND and unwound['stop_ns'] == signalled['stop_ns']
    assert unwound['since_signal_ms'] == 500 and unwound['pid'] == signalled['pid']


@pytest.mark.parametrize('flag, label', [('delivering', 'delivery'), ('relaunching', 'relaunch')])
def test_a_deferred_stop_says_what_holds_it_and_when_it_is_released(stop, clock, flag, label):
    stop.note_duty('deliver')
    setattr(stop, flag, True)
    clock.advance(2)
    stop.signal(signal.SIGTERM, None)  # held: no exit here
    assert stop.requested
    clock.advance(3)
    setattr(stop, flag, False)  # the section's end: its caller raises SystemExit now, as before
    signalled, released = lines(stop)
    assert signalled['deferral'] == label and signalled['held_ms'] == 2000
    assert released['event'] == shutdown.RELEASED and released['deferral'] == label
    assert released['held_ms'] == 5000 and released['since_signal_ms'] == 3000
    assert released['stop_ns'] == signalled['stop_ns']


def test_a_stop_inside_a_delivery_transaction_is_held_until_it_ends(stop, clock, monkeypatch, tmp_path):
    """The real transaction_scope: interruptible before, held within, exiting at its end, as it always did."""
    monkeypatch.setattr(shutdown, '_controller', stop)
    svc = type('Svc', (), {'runtime': stop.runtime})()
    with pytest.raises(SystemExit):
        with shutdown.transaction_scope(svc):
            assert stop.delivering
            stop.signal(signal.SIGTERM, None)  # held
            clock.advance(1)
    events = [row['event'] for row in lines(stop)]
    assert events == [shutdown.SIGNALLED, shutdown.RELEASED]
    assert lines(stop)[1]['deferral'] == 'delivery' and not stop.delivering


def test_nested_deferrals_release_once_at_the_outer_end(stop, clock):
    stop.relaunching = True
    stop.delivering = True
    stop.signal(signal.SIGTERM, None)
    stop.delivering = False  # still held by the relaunch: nothing is released yet
    assert [row['event'] for row in lines(stop)] == [shutdown.SIGNALLED]
    assert lines(stop)[0]['deferral'] == 'delivery+relaunch'
    clock.advance(1)
    stop.relaunching = False
    assert lines(stop)[-1]['event'] == shutdown.RELEASED and lines(stop)[-1]['deferral'] == 'relaunch'


def test_a_repeated_signal_keeps_the_first_stamp(stop, clock):
    stop.delivering = True
    stop.signal(signal.SIGTERM, None)
    first = stop.stop_ns
    clock.advance(10)
    stop.signal(signal.SIGTERM, None)
    one, two = lines(stop)
    assert two['repeat'] is True and two['stop_ns'] == first and two['signal_ns'] == first + 10 * 10**9


@pytest.mark.parametrize('seconds, said', [(29.9, False), (30.0, False), (30.001, True)])
def test_a_deferral_held_past_the_grace_is_said_when_it_ends(stop, clock, seconds, said):
    stop.delivering = True
    clock.advance(seconds)
    stop.delivering = False
    rows = lines(stop)
    assert [row['event'] for row in rows] == ([shutdown.LONG_DEFERRAL] if said else [])
    if said:
        assert rows[0]['deferral'] == 'delivery' and 30_000 <= rows[0]['held_ms'] <= 30_001


def test_without_a_log_or_a_stop_nothing_is_written_and_the_stop_is_the_same(tmp_path, clock):
    quiet = shutdown.Stop(tmp_path)
    quiet.delivering = True
    quiet.signal(signal.SIGTERM, None)
    quiet.delivering = False
    quiet.unwound()
    assert quiet.requested and list(tmp_path.iterdir()) == []
    unstopped = shutdown.Stop(tmp_path, log_path=tmp_path / 'service.log')
    unstopped.unwound()  # no stop came: no unwinding line
    assert not (tmp_path / 'service.log').exists()


def test_a_log_that_cannot_be_written_never_changes_the_stop(tmp_path, clock):
    (tmp_path / 'service.log').mkdir()  # a folder where the log should be: the write fails
    stop = shutdown.Stop(tmp_path, log_path=tmp_path / 'service.log')
    with pytest.raises(SystemExit):
        stop.signal(signal.SIGTERM, None)
    held = shutdown.Stop(tmp_path, log_path=tmp_path / 'service.log')
    held.delivering = True
    held.signal(signal.SIGTERM, None)
    held.delivering = False
    assert held.requested and not held.delivering


def test_the_service_loop_stamp_names_its_duty_to_the_stop(stop, clock, monkeypatch, tmp_path):
    monkeypatch.setattr(shutdown, '_controller', stop)
    svc = type('Svc', (), {'runtime': stop.runtime})()
    stop.runtime.mkdir(parents=True)
    servicemod.Service.loop_stamp(svc, 'drain_accounting')
    assert stop.duty == 'drain_accounting' and stop.duty_ns == clock.ns
    other = type('Svc', (), {'runtime': tmp_path / 'another'})()
    (tmp_path / 'another').mkdir()
    servicemod.Service.loop_stamp(other, 'status')  # another runtime's loop never names this stop's duty
    assert stop.duty == 'drain_accounting'


STAND_IN = textwrap.dedent('''
    import sys, time
    from pathlib import Path
    from quarterdeck import shutdown
    runtime, log, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    stop = shutdown.Stop(runtime, log_path=log)
    try:
        with stop.installed():
            stop.note_duty('stand_in_duty')
            if mode == 'held':
                stop.delivering = True  # a section that never ends: only a kill ends this process
            Path(sys.argv[4]).write_text('ready')
            while True:
                time.sleep(0.01)
    finally:
        stop.unwound()
''')


def stand_in(tmp_path, mode):
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    log, ready = tmp_path / 'service.log', tmp_path / 'ready'
    child = subprocess.Popen([sys.executable, '-c', STAND_IN, str(runtime), str(log), mode, str(ready)],
                             env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))
    while not ready.exists():
        assert child.poll() is None, 'the stand-in ended before it was ready'
        time.sleep(0.01)
    return child, log


def read(log):
    return [json.loads(line) for line in log.read_text().splitlines()]


def test_a_real_sigterm_is_said_at_once_and_its_unwinding_ends_the_record(tmp_path):
    child, log = stand_in(tmp_path, 'ordinary')
    child.send_signal(signal.SIGTERM)
    assert child.wait(timeout=30) == 0
    signalled, unwound = read(log)
    assert signalled['event'] == shutdown.SIGNALLED and signalled['duty'] == 'stand_in_duty'
    assert signalled['deferral'] == 'none' and signalled['pid'] == child.pid and signalled['start']
    assert unwound['event'] == shutdown.UNWOUND and (unwound['pid'], unwound['start'], unwound['stop_ns']) == (
        signalled['pid'], signalled['start'], signalled['stop_ns'])


def test_a_stop_that_never_finishes_has_no_unwinding_line(tmp_path):
    """A held stop, then a kill: its signal line stands alone, which is how an unfinished stop reads."""
    child, log = stand_in(tmp_path, 'held')
    child.send_signal(signal.SIGTERM)
    deadline = time.monotonic() + 30
    while not (log.exists() and log.read_text()):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert child.poll() is None, 'held: the stop waits for the section, as ever'
    child.kill()
    child.wait(timeout=30)
    (signalled,) = read(log)
    assert signalled['event'] == shutdown.SIGNALLED and signalled['deferral'] == 'delivery'
    assert not any(row['event'] == shutdown.UNWOUND for row in read(log))
