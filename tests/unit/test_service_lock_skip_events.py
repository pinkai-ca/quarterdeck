"""Generated service log cases with injected lock outcomes."""

import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import acts, alarms, compaction, compaction_alert, jail_end
from quarterdeck import output_limit, person_quiet, post, record_growth, refusal
from quarterdeck import ship_locks, stalled_turn, watch_broker, write_bound
from quarterdeck.seat import SEAT_HOLDS, BusyHeld
from quarterdeck.service import Service
from quarterdeck.ship import ShipError


@pytest.fixture(params=[ship_locks.Busy, ShipError], ids=['lock-busy', 'error'])
def failure(request):
    # The words are the same for both exceptions and name a different seat.
    return request.param('recipient: post admission is busy')


@pytest.fixture
def service_seat(tmp_path):
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    session = SimpleNamespace(human=False)
    seat = SimpleNamespace(name='subject', session=session, harness=SimpleNamespace(),
                           fresh_after_compactions=2)
    service = object.__new__(Service)
    service.runtime = runtime
    service.ship = SimpleNamespace(runtime=runtime, seats={seat.name: seat}, session_of=lambda spec: session)
    seat.ship = service.ship
    service.resolved_seats = lambda: [seat]
    service.systems_recipients = lambda spec: []
    service.store = post.Store(runtime)
    service.log = Mock()
    return service, seat


def assert_event(service, seat, step, failure, *, error_text=repr, busy_reason=None):
    if isinstance(failure, ship_locks.Busy):
        service.log.assert_called_once_with('skipped', step=step, seat=seat.name,
                                            reason=busy_reason or str(failure))
    else:
        service.log.assert_called_once_with('error', step=step, seat=seat.name,
                                            error=error_text(failure))


def test_model_difference_uses_the_seat_being_checked(service_seat, monkeypatch, failure):
    service, seat = service_seat
    service.systems_recipients = lambda spec: ['recipient']
    attempted = []

    def admission(runtime, name):
        attempted.append(name)
        if name == 'recipient':
            raise failure
        return nullcontext()

    monkeypatch.setattr(post, 'admission', admission)
    service.model_differences()

    assert 'recipient' in attempted
    assert_event(service, seat, 'model-mismatch', failure)


def test_watch_binding_classifies_contention(service_seat, monkeypatch, failure):
    service, seat = service_seat
    seat.session.human = True
    seat.harness.inbox_watch_binding_dir = lambda path: path
    monkeypatch.setattr(watch_broker, 'check_seats', lambda ship: [])
    monkeypatch.setattr(watch_broker, 'run', Mock())
    monkeypatch.setattr(post, 'watch_reading', Mock(return_value=SimpleNamespace(armed=True)))
    monkeypatch.setattr(post, 'admission', Mock(side_effect=failure))

    service.jailed_watches()

    assert_event(service, seat, 'watch_broker', failure)


@pytest.mark.parametrize('step', ['write-bound-floor', 'jail-sweep-alarm'])
def test_alarm_steps_classify_contention(service_seat, monkeypatch, failure, step):
    service, seat = service_seat
    monkeypatch.setattr(alarms, 'notify', Mock(side_effect=failure))
    if step == 'write-bound-floor':
        monkeypatch.setattr(write_bound, 'floor_reason', lambda *args: None)
        service.jail_sweep_alarm = Mock()
        service.write_bound_floor()
        service.jail_sweep_alarm.assert_called_once_with(seat)
    else:
        monkeypatch.setattr(jail_end, 'alarm', lambda *args: (None, None, False))
        service.jail_sweep_alarm(seat)

    assert_event(service, seat, step, failure)


@pytest.mark.parametrize(('duty', 'module', 'port', 'step'), [
    ('compactions', compaction_alert, 'step', 'compactions'),
    ('output_limits', output_limit, 'step', 'output-limits'),
    ('person_quiet', person_quiet, 'tick', 'person_quiet'),
    ('record_growth', record_growth, 'observe', 'record_growth'),
])
def test_seat_duties_classify_contention(service_seat, monkeypatch, failure, duty, module, port, step):
    service, seat = service_seat
    monkeypatch.setattr(module, port, Mock(side_effect=failure))
    if duty == 'compactions':
        monkeypatch.setattr(compaction, 'tick', Mock())
    if duty == 'person_quiet':
        seat.session.human = True
        monkeypatch.setattr(stalled_turn, 'observe', Mock())

    getattr(service, duty)()

    if duty == 'record_growth':
        assert_event(service, seat, step, failure, error_text=lambda error: type(error).__name__,
                     busy_reason='lock busy')
    else:
        assert_event(service, seat, step, failure)
    if duty == 'person_quiet':
        stalled_turn.observe.assert_called_once_with(seat)


@pytest.mark.parametrize('step', ['refusals', 'set-asides'])
def test_journal_steps_classify_and_deduplicate_contention(service_seat, monkeypatch, failure, step):
    service, seat = service_seat
    if step == 'refusals':
        monkeypatch.setattr(refusal, 'step', Mock(side_effect=failure))
        run = service.refusals
        error_text = str
    else:
        act = dict(verb='set-aside', mark=True, outcome='set aside')
        monkeypatch.setattr(acts, '_acts', Mock(return_value={'act': act}))
        monkeypatch.setattr(acts, '_settle_aside', Mock(side_effect=failure))
        run = service.set_asides
        error_text = lambda error: f'{type(error).__name__}: {error}'

    run()
    run()

    assert_event(service, seat, step, failure, error_text=error_text)


@pytest.mark.parametrize('step', ['deliveries', 'fresh_handoffs'])
def test_guard_still_publishes_and_deduplicates_the_same_hold(service_seat, failure, step):
    service, seat = service_seat
    text = f'{type(failure).__name__}: {failure}'
    event = 'skipped' if isinstance(failure, ship_locks.Busy) else 'error'
    for _ in range(2):
        with service.seat_guard(step, seat):
            raise failure

    service.log.assert_called_once_with(event, step=step, seat=seat.name, error=text, held='this seat alone')
    assert json.loads((service.runtime / SEAT_HOLDS).read_text()) == {seat.name: {step: text}}


def test_guard_retains_busy_held_as_a_distinct_outcome(service_seat):
    service, seat = service_seat
    held = BusyHeld('fresh start', 'fresh start')
    with service.seat_guard('fresh_handoffs', seat):
        raise held

    service.log.assert_called_once_with('error', step='fresh_handoffs', seat=seat.name,
                                        error=str(held), held='this seat alone')
