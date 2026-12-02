"""A refresh request is taken between duties, in the quick lane, so that a long duty elsewhere in the pass cannot make
it miss its window. One that arrives inside a duty longer than its window is still refused, and never applied later.
The quick lane keeps each seat's requests in their arrival order: behind an earlier request for its seat, a refresh
waits for the full step."""
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace

import pytest

from quarterdeck import handoff_refresh, post, request_queue, service, ship

BASE = datetime(2032, 4, 5, 6, 7, tzinfo=timezone.utc)
SEAT = 'synthetic-seat'
TAKEN = 'refused: synthetic: its act was reached within the window'
LATE = (f'refused: {SEAT}: the service did not take up this refresh within {handoff_refresh.WAIT_SECONDS:.0f}s; it is '
        'never applied later; nothing was ended')
LONG, LONG_SECONDS, SHORT_SECONDS = 'deliveries', 41.0, 0.25  # 41 s: the longest single duty measured on 2 Dec
# The pass's duties in their order (Service._tick_steps); 'requests', the full request step, runs for real.
STEPS = ('server_recovery', 'relaunch_intents', 'reconcile', 'file_drops', 'groups', 'fleet_post', 'inboxes', 'views',
         'recoveries', 'refusals', 'set_asides', 'answers', 'looks', 'jailed_watches', 'write_bound_floor',
         'launch_openings', 'deliveries', 'follow', 'fresh_handoffs', 'compactions', 'output_limits', 'person_quiet',
         'fresh_after_order', 'rebrief', 'push_reminders', 'credentials', 'authentications', 'model_differences',
         'failover', 'retire_hand_transcripts', 'account', 'refresh_usage', 'pool_forecasts', 'record_growth',
         'retire_post')


@pytest.fixture
def world(drydock, monkeypatch):
    clock = SimpleNamespace(now=0.0, arrive_in=None, arrivals=[])
    monkeypatch.setattr(service, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    svc = object.__new__(service.Service)
    svc.runtime = ship.load(drydock).runtime
    svc.quick_request_scan = svc.quick_request_retry = None
    svc.events, svc.answered = [], []
    svc.log = lambda event, **fields: svc.events.append((event, fields))
    svc.heartbeat = svc.status_due = lambda: None
    svc.loop_stamp = lambda name: None

    def seat(name):
        # The act's first step after its window check: reaching it is taking the request in time.
        raise ship.ShipError('synthetic: its act was reached within the window')

    def answer(data):
        svc.answered.append((data['kind'], clock.now))
        if data['kind'] == 'refresh':
            return handoff_refresh.act(svc, data)
        return f"answered {data['kind']}"

    svc.seat, svc.answer = seat, answer

    def stand_in(name, seconds):
        def duty():
            if clock.arrive_in == name:
                clock.arrivals.append((arrive(svc, clock), clock.now))
            clock.now += seconds
        duty.__name__ = name
        return duty

    for name in STEPS:
        setattr(svc, name, stand_in(name, LONG_SECONDS if name == LONG else SHORT_SECONDS))
    for name in ('drain_drops', 'drain_accounting'):
        setattr(svc, name, stand_in(name, 0.05))
    monkeypatch.setattr(post, 'now', lambda: BASE + timedelta(seconds=clock.now))
    return svc, clock


def file_request(svc, clock, kind, name, **fields):
    path = request_queue.enqueue(svc.runtime, kind, dict(seat=SEAT, **fields), name=name)
    at = int((BASE + timedelta(seconds=clock.now)).timestamp() * 1e9)
    os.utime(path, ns=(at, at))
    return path


def arrive(svc, clock):
    return file_request(svc, clock, 'refresh', 'synthetic-refresh', order='ord-synthetic', why='compactions')


def outcome(path):
    return path.with_suffix('.done').read_text().rstrip('\n')


@pytest.mark.parametrize('arrival, taken', [
    ('in the rest before the pass', True),
    ('during a short duty before the long one', True),
    ('during a short duty after the full request step', True),
    ('inside the long duty', False),
])
def test_a_refresh_is_taken_at_the_next_boundary_between_duties(world, arrival, taken):
    svc, clock = world
    if arrival == 'in the rest before the pass':
        clock.arrivals.append((arrive(svc, clock), clock.now))
    clock.arrive_in = {'during a short duty before the long one': 'reconcile',
                       'during a short duty after the full request step': 'person_quiet',
                       'inside the long duty': LONG}.get(arrival)
    for _ in range(2):  # a second pass: what the first did not take, its full step would
        svc._tick_steps()
        clock.arrive_in = None
    assert not [event for event in svc.events if event[0] == 'error'], svc.events
    ((path, filed),) = clock.arrivals
    assert outcome(path) == (TAKEN if taken else LATE)
    ((kind, at),) = svc.answered
    assert kind == 'refresh'
    if taken:
        assert at - filed <= 1.0  # the rest of a short duty and the drains before the quick lane
    else:
        assert at >= LONG_SECONDS  # taken at the first boundary after the long duty, and refused there


def test_behind_an_earlier_request_for_its_seat_a_refresh_waits_for_the_full_step(world):
    svc, clock = world
    stop = file_request(svc, clock, 'stop', 'synthetic-stop')
    clock.now += 1
    refresh = arrive(svc, clock)
    svc.drain_requests()
    assert not svc.answered and refresh.exists(), 'the quick lane does not overtake the earlier request'
    svc.requests()
    assert [kind for kind, _ in svc.answered] == ['stop', 'refresh']
    assert outcome(stop) == 'answered stop' and outcome(refresh) == TAKEN


def test_an_earlier_request_for_another_seat_or_a_later_one_for_its_own_does_not_hold_it(world):
    svc, clock = world
    request_queue.enqueue(svc.runtime, 'stop', dict(seat='synthetic-other-seat'), name='synthetic-other')
    os.utime(svc.runtime / 'requests' / 'synthetic-other.json', ns=(0, 0))
    clock.now += 1
    refresh = arrive(svc, clock)
    clock.now += 1
    file_request(svc, clock, 'select', 'synthetic-later')
    svc.drain_requests()
    assert [kind for kind, _ in svc.answered] == ['refresh']
    assert outcome(refresh) == TAKEN
