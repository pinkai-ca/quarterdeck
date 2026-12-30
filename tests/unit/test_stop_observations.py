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
import threading
import time

import pytest

from quarterdeck import shutdown
from quarterdeck import service as servicemod

KEYS = {'at', 'event', 'pid', 'start', 'stop_ns', 'dropped_before'}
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


def lines(stop, *, closed=False, measured_close=False):
    if stop.observations is not None and closed:
        stop.observations.thread.join(timeout=30)  # closed by the unwinding: its writer ends after its last row
        assert not stop.observations.thread.is_alive()
    elif stop.observations is not None:
        assert stop.observations.flush(30), 'the writer reached every row put so far'
    try:
        rows = [json.loads(line) for line in Path(stop.log_path).read_text().splitlines()]
    except FileNotFoundError:
        return []
    for row in rows:
        fields = FIELDS[row['event']]
        if measured_close and row['event'] == shutdown.UNWOUND:
            fields = fields | {'ledger_close_ms'}
        assert set(row) == KEYS | fields, 'numbers and fixed labels only'
        assert row['pid'] == os.getpid() or isinstance(row['pid'], int)
        if 'deferral' in row:
            assert row['deferral'] in DEFERRALS
        for key in ('stop_ns', 'signal_ns', 'duty_ms', 'held_ms', 'since_signal_ms', 'ledger_close_ms'):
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
    signalled, unwound = lines(stop, closed=True)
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
    import sys, threading, time
    from pathlib import Path
    from quarterdeck import shutdown
    runtime, log, mode, folder = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4])
    if 'stalled' in mode:
        shutdown._append = lambda path, data: threading.Event().wait()  # a sink that never returns
        real_wait = shutdown._wait
        def recorded(event, seconds):
            (folder / 'drain').write_text(repr(seconds))  # the bound the final drain was given
            return real_wait(event, seconds)
        shutdown._wait = recorded
    elif 'failing' in mode:
        def failing(path, data):
            raise OSError('synthetic: the sink refuses')
        shutdown._append = failing
    else:
        shutdown.FLUSH_SECONDS = 60  # a healthy sink: the end of unwinding gives it time to write the last row
    stop = shutdown.Stop(runtime, log_path=log)
    try:
        with stop.installed():
            stop.note_duty('stand_in_duty')
            if 'held' in mode:
                stop.delivering = True  # a section that holds a stop until it is released
            (folder / 'ready').write_text('ready')
            while True:
                if stop.requested and not (folder / 'requested').exists():
                    (folder / 'requested').write_text('held')
                if 'held' in mode and (folder / 'release').exists():
                    stop.delivering = False  # the section ends; its caller then exits, as transaction_scope does
                    if stop.requested:
                        raise SystemExit(0)
                time.sleep(0.01)
    finally:
        (folder / 'cleaned').write_text('cleanup ran before the last row')  # the service's own cleanup, in order
        stop.unwound()
''')


def stand_in(tmp_path, mode):
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    log = tmp_path / 'service.log'
    child = subprocess.Popen([sys.executable, '-c', STAND_IN, str(runtime), str(log), mode, str(tmp_path)],
                             env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))
    wait(lambda: (tmp_path / 'ready').exists() or child.poll() is not None)
    assert child.poll() is None, 'the stand-in ended before it was ready'
    return child, log


def wait(test, seconds=60):
    """A safety bound only: each wait ends at its event."""
    deadline = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < deadline, 'the event did not come'
        time.sleep(0.01)


def read(log):
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_a_real_sigterm_is_recorded_and_its_unwinding_row_follows(tmp_path):
    child, log = stand_in(tmp_path, 'ordinary')
    child.send_signal(signal.SIGTERM)
    assert child.wait(timeout=60) == 0
    signalled, unwound = read(log)
    assert signalled['event'] == shutdown.SIGNALLED and signalled['duty'] == 'stand_in_duty'
    assert signalled['deferral'] == 'none' and signalled['pid'] == child.pid and signalled['start']
    assert unwound['event'] == shutdown.UNWOUND and (unwound['pid'], unwound['start'], unwound['stop_ns']) == (
        signalled['pid'], signalled['start'], signalled['stop_ns'])


def test_a_stalled_sink_never_holds_an_ordinary_stop(tmp_path):
    """The sink never returns: the stop still ends at once, its cleanup runs in order, and the rows are lost."""
    child, log = stand_in(tmp_path, 'stalled')
    child.send_signal(signal.SIGTERM)
    assert child.wait(timeout=60) == 0, 'the process ended on SIGTERM with its writer stuck'
    assert (tmp_path / 'cleaned').exists() and read(log) == []
    assert (tmp_path / 'drain').read_text() == '0.1', 'its final drain was bounded at 0.1 s, the sink still blocked'


def test_a_stalled_sink_keeps_a_held_stop_held_and_then_ends_it(tmp_path):
    """The handler's decision is the same with the sink stuck: held while the section runs, ended when it ends."""
    child, log = stand_in(tmp_path, 'stalled-held')
    child.send_signal(signal.SIGTERM)
    wait(lambda: (tmp_path / 'requested').exists())
    assert child.poll() is None, 'held: the stop waits for the section'
    (tmp_path / 'release').write_text('end the section')
    assert child.wait(timeout=60) == 0 and (tmp_path / 'cleaned').exists()


def test_a_failing_sink_loses_rows_and_nothing_else(tmp_path):
    child, log = stand_in(tmp_path, 'failing')
    child.send_signal(signal.SIGTERM)
    assert child.wait(timeout=60) == 0 and (tmp_path / 'cleaned').exists() and read(log) == []


def test_a_stop_ended_by_a_kill_has_no_unwinding_row_so_its_completion_is_unproved(tmp_path):
    """A held stop, then a kill: its signal row stands alone. A row can also be lost, so an absent unwinding row
    leaves completion unproved; it does not prove an unfinished stop by itself."""
    child, log = stand_in(tmp_path, 'held')
    child.send_signal(signal.SIGTERM)
    wait(lambda: bool(read(log)))
    assert child.poll() is None
    child.kill()
    child.wait(timeout=60)
    (signalled,) = read(log)
    assert signalled['event'] == shutdown.SIGNALLED and signalled['deferral'] == 'delivery'


def test_the_handler_and_the_unwinding_never_write_the_file(tmp_path, clock, monkeypatch):
    writers = []
    real = shutdown._append
    monkeypatch.setattr(shutdown, '_append', lambda path, data: (writers.append(threading.current_thread().name),
                                                                  real(path, data))[1])
    stop = shutdown.Stop(tmp_path, log_path=tmp_path / 'service.log')
    with pytest.raises(SystemExit):
        stop.signal(signal.SIGTERM, None)
    stop.unwound()
    stop.observations.thread.join(timeout=30)
    assert writers == ['service-stop-observations'] * 2, 'only the writer thread touched the file'


def test_a_full_channel_drops_rows_and_says_how_many(tmp_path, clock, monkeypatch):
    gate = threading.Event()
    real = shutdown._append
    monkeypatch.setattr(shutdown, '_append', lambda path, data: (gate.wait(60), real(path, data))[1])
    monkeypatch.setattr(shutdown, 'CHANNEL_ROWS', 2)
    stop = shutdown.Stop(tmp_path, log_path=tmp_path / 'service.log')
    stop.delivering = True
    for _ in range(5):
        stop.signal(signal.SIGTERM, None)  # never waits, however full
    gate.set()
    wait(lambda: stop.observations.rows.qsize() == 0)
    stop.signal(signal.SIGTERM, None)
    rows = lines(stop)
    assert len(rows) < 6 and rows[-1]['dropped_before'] == 6 - len(rows)


def test_a_writer_that_cannot_start_leaves_the_stop_as_it_was(tmp_path, clock, monkeypatch):
    def cannot_start(path):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(shutdown, '_Observations', cannot_start)
    stop = shutdown.Stop(tmp_path, log_path=tmp_path / 'service.log')
    assert stop.observations is None and stop.log_path is None
    stop.delivering = True
    stop.signal(signal.SIGTERM, None)  # held, as ever
    with pytest.raises(SystemExit):
        stop.delivering = False
        if stop.requested:
            raise SystemExit(0)  # the section's caller, as transaction_scope
    stop.unwound()
    assert not (tmp_path / 'service.log').exists()


def test_the_service_starts_and_stops_with_its_normal_cleanup_when_the_writer_cannot_start(tmp_path, monkeypatch):
    """Service.run with its passes stood in: the writer's start fails, the service runs a pass, a SIGTERM ends it,
    and its cleanup runs in order with no writer."""
    from types import SimpleNamespace
    from quarterdeck import servicectl
    from tests.unit.test_ship_tick import load

    def cannot_start(path):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(shutdown, '_Observations', cannot_start)
    ship = load(tmp_path, 'tick = 0.25')
    service = servicemod.Service.__new__(servicemod.Service)
    service.ship, service.runtime = ship, ship.runtime
    service.copy_identity = service.copy_start_token = None
    service.next_status = 0.0
    service.log = lambda *args, **kwargs: None
    service.status_due = lambda: None
    service.log_path = tmp_path / 'service.log'
    cleanup = []
    service.ledger = SimpleNamespace(close=lambda: cleanup.append('ledger'))

    def tick():
        shutdown._controller.signal(signal.SIGTERM, None)  # a stop in a pass: no deferral, it ends at once

    def acquire_lock(runtime):
        runtime.mkdir(parents=True, exist_ok=True)
        return servicectl.acquire_lock(runtime)
    service.tick = tick
    monkeypatch.setattr(servicemod, 'acquire_lock', acquire_lock)
    monkeypatch.setattr(servicemod.servicectl, 'acknowledge', lambda *args: None)
    monkeypatch.setattr(servicemod.service_wait, 'Arrivals', lambda runtime: SimpleNamespace(
        wait=lambda seconds: None, refresh=lambda names: None, close=lambda: cleanup.append('arrivals')))
    try:
        with pytest.raises(SystemExit):
            service.run()
    finally:
        service.lock.close()
    assert cleanup == ['arrivals', 'ledger'], 'the normal cleanup ran'
    assert shutdown._controller is None, 'the stop was installed and removed as ever'
    assert not service.log_path.exists(), 'no writer, so no rows'


@pytest.mark.parametrize('fail_close', [False, True])
def test_the_service_closes_its_ledger_once_under_lock_and_records_the_duration(
        tmp_path, clock, monkeypatch, fail_close):
    import sqlite3
    from types import SimpleNamespace

    from quarterdeck import servicectl
    from tests.unit.test_ship_tick import load

    ship = load(tmp_path, 'tick = 0.25')
    service = servicemod.Service(ship, SimpleNamespace())
    original_close = service.ledger.close
    original_observe = shutdown.Stop.observe
    original_unwind = shutdown.Stop.unwound
    original_log = service.log
    cleanup = []
    stops = []

    def tick():
        stop = shutdown._controller
        stops.append(stop)
        stop.signal(signal.SIGTERM, None)

    def close_driver(*, stopping):
        assert stopping is True, "the service's own stop closes the planner with its stop bound"
        cleanup.append('driver')
        clock.advance(0.1)

    def close_ledger():
        assert servicectl.locked(ship.runtime)
        cleanup.append('ledger')
        clock.advance(0.037)
        if fail_close:
            raise sqlite3.OperationalError('generated private error')
        original_close()

    def unwind(stop, **kwargs):
        assert servicectl.locked(ship.runtime)
        cleanup.append('unwind')
        original_unwind(stop, **kwargs)

    def observe(stop, _):
        original_observe(stop, tmp_path / 'stop-observations.jsonl')

    def log(event, **kwargs):
        if kwargs.get('step') == 'ledger_close':
            clock.advance(0.05)
        original_log(event, **kwargs)

    service.tick = tick
    service.account_driver = SimpleNamespace(close=close_driver)
    monkeypatch.setattr(service, 'log', log)
    monkeypatch.setattr(service.ledger, 'close', close_ledger)
    monkeypatch.setattr(shutdown.Stop, 'observe', observe)
    monkeypatch.setattr(shutdown.Stop, 'unwound', unwind)
    monkeypatch.setattr(servicemod.time, 'monotonic_ns', clock)

    try:
        with pytest.raises(SystemExit) as stopped:
            service.run()
        assert stopped.value.code == 0
        assert cleanup == ['driver', 'ledger', 'unwind']
        stop, = stops
        observations = [row for row in lines(stop, closed=True, measured_close=True)
                        if row['event'] == shutdown.UNWOUND]
        row, = observations
        assert row['ledger_close_ms'] == 37
        assert row['since_signal_ms'] == (187 if fail_close else 137)
        errors = [json.loads(line) for line in service.log_path.read_text().splitlines()
                  if '"ledger_close"' in line]
        for error in errors:
            del error['at']
        assert errors == ([dict(event='error', step='ledger_close', error='OperationalError')] if fail_close else [])
    finally:
        service.lock.close()
        if fail_close:
            original_close()


def test_the_final_drain_waits_at_most_its_bound_for_a_stalled_sink(tmp_path, clock, monkeypatch):
    """The drain's wait, injected: one wait of FLUSH_SECONDS (0.1 s) after the unwinding row, never more, and it
    returns with the sink still blocked. No real-time assertion: the bound is the value the wait is given."""
    blocked = threading.Event()
    monkeypatch.setattr(shutdown, '_append', lambda path, data: blocked.wait())  # never returns in this test
    waits = []
    monkeypatch.setattr(shutdown, '_wait', lambda event, seconds: (waits.append(seconds), False)[1])
    stop = shutdown.Stop(tmp_path, log_path=tmp_path / 'service.log')
    with pytest.raises(SystemExit):
        stop.signal(signal.SIGTERM, None)
    stop.unwound()  # returns: the writer is left behind
    assert shutdown.FLUSH_SECONDS == 0.1 and waits == [0.1]
    assert stop.observations.thread.is_alive(), 'the sink is still blocked'
    blocked.set()  # let the stuck writer go, so the test leaves no thread waiting
