"""A stop received during a relaunch section: once that section has ended done and its intent is proved gone, the past
deferral no longer keeps the usual exit (Stop.deferral_outstanding). Every other deferral, and every doubt, still does.
Stand-in seats, a synthetic child process, and the real Service.run on a loaded synthetic ship for its own shutdown
decision; no live service, seat or program."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

import quarterdeck
from quarterdeck import relaunch_intent, shutdown

from .test_relaunch_intent import Seat, service


class FailingSeat(Seat):
    """The stop arrives between the down and the up, and the up then fails."""

    def fresh(self):
        super().fresh()
        raise RuntimeError('synthetic up failure')


def observed_stop(runtime):
    """A stop whose observation channel writes into the ship's log folder, made first as a real ship has it: the writer
    creates no folder, and unwound() proves the channel written and closed (a lost row is never a clean exit)."""
    (runtime / 'log').mkdir(parents=True, exist_ok=True)
    return shutdown.Stop(runtime, log_path=runtime / 'log' / 'stop.jsonl')


def relaunch(runtime, seat, **options):
    svc = service(runtime)
    stop = observed_stop(runtime)
    with stop.installed():
        with pytest.raises(SystemExit) as exit:
            with relaunch_intent.section(svc, seat, 'after-order', resume=False, **options):
                seat.fresh()
        assert exit.value.code == 0
    return stop


def test_a_stop_during_a_relaunch_that_ends_done_leaves_no_deferral_outstanding(tmp_path):
    runtime = tmp_path / 'runtime'
    seat = Seat(runtime, stop_between=True)
    stop = relaunch(runtime, seat)
    assert seat.events == ['down', 'up'] and not relaunch_intent.path(runtime, 'worker-1').exists()
    assert stop.stop_deferred and stop.deferrals == {'relaunch'}, 'the history stays as it was'
    assert stop.relaunch_settled and not stop.deferral_outstanding
    assert stop.unwound() is True, 'the direct exit is no longer declined for this past deferral'
    assert not stop.observations.lost, 'its channel written and closed'


@pytest.mark.parametrize('automatic', [False, True])
def test_a_relaunch_that_fails_keeps_the_deferral_outstanding(tmp_path, automatic):
    runtime = tmp_path / 'runtime'
    seat = FailingSeat(runtime, stop_between=True)
    svc = service(runtime)
    stop = observed_stop(runtime)
    with stop.installed():
        with pytest.raises((SystemExit, RuntimeError)):
            with relaunch_intent.section(svc, seat, 'after-order', resume=False, automatic=automatic):
                seat.fresh()
    assert stop.stop_deferred and not stop.relaunch_settled and stop.deferral_outstanding
    assert stop.unwound() is False, 'an unresolved section keeps the usual exit'
    assert not stop.observations.lost, 'declined by the deferral, not by a lost row'


def test_an_intent_that_cannot_be_proved_gone_keeps_it(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    monkeypatch.setattr(relaunch_intent, '_intent_gone', lambda runtime, seat: False)  # a failed read or a leftover
    stop = relaunch(runtime, Seat(runtime, stop_between=True))
    assert stop.stop_deferred and not stop.relaunch_settled and stop.deferral_outstanding
    assert stop.unwound() is False, 'an intent not proved gone keeps the usual exit'
    assert not stop.observations.lost and not stop.observations.thread.is_alive(), 'its channel written and closed'


def test_a_failed_read_is_never_an_absence(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'

    def unreadable(path):
        raise PermissionError('synthetic unreadable intent folder')

    monkeypatch.setattr(relaunch_intent.post_dir, 'mode', unreadable)
    assert relaunch_intent._intent_gone(runtime, 'worker-1') is False


@pytest.mark.parametrize('held', ['delivery', 'delivery+relaunch'])
def test_a_delivery_or_mixed_deferral_stays_outstanding(tmp_path, held):
    stop = shutdown.Stop(tmp_path / 'runtime')
    stop._delivering, stop._relaunching = True, held == 'delivery+relaunch'
    stop.signal()
    stop.settle_relaunch()
    assert stop.deferrals == {held} and stop.deferral_outstanding


def test_a_stop_held_anew_after_a_settlement_needs_its_own(tmp_path):
    stop = shutdown.Stop(tmp_path / 'runtime')
    stop._relaunching = True
    stop.signal()
    stop.settle_relaunch()
    assert not stop.deferral_outstanding
    stop.signal()  # held again by a relaunch still open
    assert not stop.relaunch_settled and stop.deferral_outstanding


def test_an_ordinary_stop_is_unchanged(tmp_path):
    stop = shutdown.Stop(tmp_path / 'runtime')
    with pytest.raises(SystemExit):
        stop.signal()
    assert not stop.stop_deferred and not stop.deferral_outstanding and stop.deferrals == set()
    stop.settle_relaunch()
    assert not stop.relaunch_settled, 'no deferral, nothing to settle'


CHILD = r'''
import json, os, signal, sys
from pathlib import Path
from types import SimpleNamespace
from quarterdeck import relaunch_intent, servicectl, shutdown
runtime = Path(sys.argv[1])
events = []
(runtime / 'log').mkdir()  # the ship's log folder, as a real ship has it: the stop's writer creates none
svc = SimpleNamespace(runtime=runtime, log=lambda event, **data: None)
seat = SimpleNamespace(name='worker-1', ship=SimpleNamespace(runtime=runtime),
                       launched=lambda: SimpleNamespace(at='2000-01-01T00:00:00+00:00'))
stop = shutdown.Stop(runtime, log_path=runtime / 'log' / 'stop.jsonl')
try:
    with stop.installed():
        servicectl.write_heartbeat(runtime)
        with relaunch_intent.section(svc, seat, 'after-order', resume=False):
            events.append('down')
            os.kill(os.getpid(), signal.SIGTERM)  # a sync's stop, received inside the relaunch
            events.append('up')
except SystemExit as exit:
    code = exit.code
else:
    code = 'no exit'
(runtime / 'result.json').write_text(json.dumps(dict(
    code=code, events=events, unwound=stop.unwound(), outstanding=stop.deferral_outstanding,
    lost=stop.observations is None or stop.observations.lost,
    intent=relaunch_intent.path(runtime, 'worker-1').exists())))
'''


def test_term_during_the_relaunch_reaches_a_clean_exit_when_it_completes(tmp_path):
    """The process ends by itself at the section's end, with no kill and no second launch, and its unwinding no longer
    declines the direct exit on the past deferral."""
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    env = dict(os.environ, PYTHONPATH=str(Path(quarterdeck.__file__).resolve().parents[1]))
    child = subprocess.Popen([sys.executable, '-c', CHILD, str(runtime)], env=env, start_new_session=True)
    try:
        code = child.wait(timeout=60)  # containment only, never a speed the test asserts
    finally:
        if child.poll() is None:
            child.kill()  # a failure of the test, never the outcome it asserts
            child.wait(timeout=10)
    assert code == 0 and child.returncode != -signal.SIGKILL
    result = json.loads((runtime / 'result.json').read_text())
    assert result == dict(code=0, events=['down', 'up'], unwound=True, outstanding=False, lost=False, intent=False)


# -- the service's own shutdown decision (Service.run's terms, then cli.cmd_service's choice) ---------------------
# The real Service.run on a loaded synthetic ship (as test_stop_observations drives it): its first pass makes one
# relaunch of a stand-in seat, whose stop arrives between the down and the up. Service.run's unwinding then decides:
# cli.cmd_service can also exit after a recorded refusal once every independent gate passes.

def service_stop(tmp_path, monkeypatch, seat_class, **options):
    from types import SimpleNamespace

    from quarterdeck import service as servicemod
    from tests.unit.test_ship_tick import load

    ship = load(tmp_path, 'tick = 0.25')
    running = servicemod.Service(ship, SimpleNamespace())
    seat = seat_class(ship.runtime)
    original_observe = shutdown.Stop.observe

    def tick():
        with relaunch_intent.section(running, seat, 'after-order', resume=False, **options):
            seat.fresh()

    seat.signal = lambda: shutdown._controller.signal(signal.SIGTERM, None)  # the stop, as the handler takes it
    running.tick = tick
    running.account_driver = SimpleNamespace(close=lambda *, stopping: True)  # its planner closed, as on a real stop
    monkeypatch.setattr(shutdown.Stop, 'observe',
                        lambda stop, _: original_observe(stop, tmp_path / 'stop-observations.jsonl'))
    try:
        with pytest.raises((SystemExit, RuntimeError)):
            running.run()
    finally:
        running.lock.close()
    return running, seat


class SignallingSeat(Seat):
    def fresh(self):
        self.events.append('down')
        self.signal()
        self.events.append('up')
        return 'worker-1 up'


class SignallingInterruptedSeat(SignallingSeat):
    """The stop arrives between the down and the up, and the up is then interrupted (not an ordinary failure): the
    automatic section keeps its intent for the next service to finish (relaunch_intent._section)."""

    def fresh(self):
        super().fresh()
        raise SystemExit('synthetic interruption of the up')


def test_the_service_takes_the_direct_exit_after_a_settled_relaunch(tmp_path, monkeypatch):
    running, seat = service_stop(tmp_path, monkeypatch, SignallingSeat)
    assert seat.events == ['down', 'up'] and not relaunch_intent.path(running.runtime, 'worker-1').exists()
    assert running.stop.stop_deferred and not running.stop.deferral_outstanding
    assert running.shutdown_refusal is None and running.shutdown_complete is True  # the direct exit is chosen


def test_the_service_still_refuses_the_direct_exit_after_an_unresolved_relaunch(tmp_path, monkeypatch):
    running, seat = service_stop(tmp_path, monkeypatch, SignallingInterruptedSeat, automatic=True)
    kept = json.loads(relaunch_intent.path(running.runtime, 'worker-1').read_text())
    assert kept['seat'] == 'worker-1' and kept['kind'] == 'after-order', 'the intent stays for the next service'
    assert running.stop.deferral_outstanding
    assert running.shutdown_refusal == 'deferred' and running.shutdown_complete is False
    assert running.exit_after_refusal is True


def test_the_second_path_requires_a_proved_refusal():
    """The two branches are exclusive. The second one passes no additional refusal callback."""
    import inspect

    from quarterdeck import cli
    source = inspect.getsource(cli.cmd_service)
    assert "if getattr(running, 'shutdown_complete', False):" in source
    assert source.count('raise shutdown.CleanServiceExit(') == 2
    assert "if recorded is True and getattr(running, 'exit_after_refusal', False):" in source
    assert source.count('refused=running.exit_refused') == 1
    assert "running.exit_refused(getattr(running, 'shutdown_refusal', None) or 'unknown')" in source
