"""A refresh request is taken at the service's first pause between duties after it is filed, in the quick lane, so no
long duty makes it miss its window. One that a pause passed over is refused, never applied later, and so is one older
than the cap, as in a hung pass. The quick lane keeps each seat's requests in their arrival order: behind an earlier
request for its seat, a refresh waits, and is then refused, since a pause passed it over. Its asker waits for the
window and the act."""
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace

import pytest

from quarterdeck import handoff_refresh, post, request_queue, service, servicectl, ship

BASE = datetime(2032, 4, 5, 6, 7, tzinfo=timezone.utc)
SEAT = 'synthetic-seat'
TAKEN = 'refused: synthetic: its act was reached within the window'
ASKED = 'not started fresh on request ord-synthetic: '  # each refusal names its order (handoff_refresh.act)
LATE = (f'refused: {SEAT}: {ASKED}the service did not take up this refresh within 90 s; it is never applied later; '
        'nothing was ended')
EARLIER = (f'refused: {SEAT}: {ASKED}an earlier request for it stood before this refresh, so the service did not take '
           'it; it is never applied later; nothing was ended')
PASSED = (f'refused: {SEAT}: {ASKED}the service passed this refresh over at a pause between duties; it is never '
          'applied later; nothing was ended')
LONG, LONG_SECONDS, SHORT_SECONDS = 'deliveries', 41.0, 0.25  # 41 s: the longest single duty measured on 2 Dec
# The pass's duties in their order (Service._tick_steps); 'requests', the full request step, runs for real.
STEPS = ('server_recovery', 'relaunch_intents', 'reconcile', 'file_drops', 'groups', 'fleet_post', 'inboxes', 'views',
         'recoveries', 'refusals', 'set_asides', 'answers', 'looks', 'jailed_watches', 'write_bound_floor',
         'launch_openings', 'deliveries', 'crew_exits', 'follow', 'fresh_handoffs', 'compactions', 'requested_starts',
         'output_limits', 'person_quiet',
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
    ('inside the long duty', True),
    ('inside a hung duty, past the cap', False),
])
def test_a_refresh_is_taken_at_the_next_boundary_between_duties(world, arrival, taken):
    svc, clock = world
    if arrival == 'inside a hung duty, past the cap':
        hung = getattr(svc, LONG)

        def stuck():
            hung()
            clock.now += 60.0  # 101 s in all: past the 90 s cap
        stuck.__name__ = LONG
        setattr(svc, LONG, stuck)
    if arrival == 'in the rest before the pass':
        clock.arrivals.append((arrive(svc, clock), clock.now))
    clock.arrive_in = {'during a short duty before the long one': 'reconcile',
                       'during a short duty after the full request step': 'person_quiet',
                       'inside the long duty': LONG, 'inside a hung duty, past the cap': LONG}.get(arrival)
    for _ in range(2):  # a second pass: what the first did not take, its full step would
        svc._tick_steps()
        clock.arrive_in = None
    assert not [event for event in svc.events if event[0] == 'error'], svc.events
    ((path, filed),) = clock.arrivals
    assert outcome(path) == (TAKEN if taken else LATE)
    ((kind, at),) = svc.answered
    assert kind == 'refresh'
    if arrival == 'inside the long duty':
        assert LONG_SECONDS <= at - filed <= LONG_SECONDS + 1.0  # at the first pause after the long duty, and taken
    elif taken:
        assert at - filed <= 1.0  # the rest of a short duty and the drains before the quick lane
    else:
        assert at - filed > handoff_refresh.WAIT_SECONDS  # reached at the first pause, past the cap: refused there


def test_behind_an_earlier_request_for_its_seat_a_refresh_waits_then_is_refused_as_passed_over(world):
    svc, clock = world
    stop = file_request(svc, clock, 'stop', 'synthetic-stop')
    clock.now += 1
    refresh = arrive(svc, clock)
    clock.now += 0.1  # the pause comes after the filing
    svc.drain_requests()
    assert not svc.answered and refresh.exists(), 'the quick lane does not overtake the earlier request'
    svc.requests()  # the full step keeps their order: the earlier one first
    assert [kind for kind, _ in svc.answered] == ['stop', 'refresh']
    assert outcome(stop) == 'answered stop' and outcome(refresh) == EARLIER


def test_a_scratch_tick_failure_logs_only_its_class_and_the_pass_continues(world, monkeypatch):
    from quarterdeck.harness.scratch_retention import Sweep

    svc, _ = world
    svc.ship = SimpleNamespace(seats={})
    calls, steps = [], []
    svc.loop_stamp = steps.append

    def fail(_, owner, *, on_error):
        calls.append(owner)
        raise RuntimeError('synthetic scratch tick fault')

    monkeypatch.setattr(Sweep, 'tick', fail)
    svc._tick_steps()
    assert calls == [svc]
    assert [event for event in svc.events if event[0] == 'error'] == [
        ('error', {'step': 'retire_scratch', 'error': 'RuntimeError'}),
    ]
    assert steps[-3:] == ['retire_scratch', 'drain', 'status']


def test_a_refresh_passed_over_at_a_pause_is_refused_at_the_next(world):
    svc, clock = world
    stop = file_request(svc, clock, 'stop', 'synthetic-stop')
    clock.now += 1
    refresh = arrive(svc, clock)
    clock.now += 0.1
    svc.drain_requests()  # a whole scan: the refresh was seen and left behind its seat's earlier request
    request_queue.settle(stop, 'settled elsewhere')  # the earlier request no longer waits
    clock.now += 1
    svc.drain_requests()
    assert [kind for kind, _ in svc.answered] == ['refresh']
    assert outcome(refresh) == EARLIER


def test_behind_an_unreadable_request_a_refresh_is_passed_over_in_those_words(world):
    svc, clock = world
    unreadable = svc.runtime / 'requests' / 'synthetic-unreadable.json'
    refresh = arrive(svc, clock)
    unreadable.write_text('not a request\n')  # its seat and time cannot be read: it may be an earlier request for it
    clock.now += 0.1
    svc.drain_requests()
    assert not svc.answered and refresh.exists()
    unreadable.unlink()  # settled elsewhere, as the full step settles an unreadable request
    svc.drain_requests()
    assert [kind for kind, _ in svc.answered] == ['refresh']
    assert outcome(refresh) == PASSED


def test_a_refresh_no_pause_saw_is_never_refused_as_passed_over(world):
    """A request's time is its file's, written before the file appears by its rename: a whole scan may begin after
    that time and still not see it. Only a pause that saw it and left it passes it over."""
    svc, clock = world
    file_request(svc, clock, 'submit', 'synthetic-submit')
    clock.now += 1
    svc.drain_requests()  # a whole scan, begun after the refresh's own time, that never saw it
    refresh = file_request(svc, clock, 'refresh', 'synthetic-refresh', order='ord-synthetic', why='compactions')
    at = int((BASE + timedelta(seconds=0.5)).timestamp() * 1e9)
    os.utime(refresh, ns=(at, at))  # dated before that scan began
    svc.drain_requests()
    assert outcome(refresh) == TAKEN


@pytest.mark.parametrize('kind, seconds', [('refresh', 125.0), ('stop', servicectl.ANSWER_SECONDS)])
def test_the_asker_of_a_refresh_waits_for_its_window_and_its_act(drydock, monkeypatch, kind, seconds):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(servicectl, 'time', SimpleNamespace(monotonic=lambda: clock.now,
                                                            sleep=lambda dt: setattr(clock, 'now', clock.now + dt)))
    monkeypatch.setattr(servicectl, 'alive', lambda runtime: True)
    assert handoff_refresh.ASKER_SECONDS == (handoff_refresh.WAIT_SECONDS + handoff_refresh.POST_LIMIT
                                             + handoff_refresh.FINAL_RESERVE) == 125.0  # the 90 s window, unchanged
    servicectl.request(ship.load(drydock).runtime, kind, seat=SEAT, order='ord-synthetic', why='compactions')
    assert seconds <= clock.now <= seconds + 0.2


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
