"""A press its own authority admits is taken between duties, in the quick lane; every other press keeps the full step.

A permission prompt that the desk may answer blocks itself when its countdown runs out (120 s in the pinned 2.1.331),
and a service pass can take 34 to 87 s under load: a press that waited for the full step, once a pass, could arrive
after the prompt was gone. A press whose caller the press's own authority (acts.authority) lets press that crew seat is
taken between duties, the desk's and a systems seat's alike; a caller with no such authority, a press on a person's seat
and a press behind an earlier request for its seat wait for the full step, as before. The press itself (acts.press)
decides everything else at dispatch, unchanged, and refuses there what its guard refuses. The drydock ship and a
stand-in answer; names are synthetic.
"""
from dataclasses import replace
import os
from types import SimpleNamespace

import pytest

from quarterdeck import request_queue, service, ship

CREW = 'worker-1'  # a crew seat no person owns
PERSON = 'desk'  # a seat in the person's own session


@pytest.fixture
def owner(drydock, monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(service, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    found = object.__new__(service.Service)
    loaded = ship.load(drydock)
    loaded.seats['sentry'] = replace(loaded.seats['captain'], name='sentry', role='systems')
    found.ship, found.runtime, found.tmux = loaded, loaded.runtime, None
    found.quick_request_scan = found.quick_request_retry = None
    found.calls, found.events = [], []

    def answer(data):
        found.calls.append(data)
        return f"answered {data['kind']}"

    found.answer = answer
    found.log = lambda event, **fields: found.events.append((event, fields))
    return found


def press(owner, name, arrival, *, seat=CREW, caller='desk'):
    data = dict(seat=seat, choice='1. Yes', **({'caller': caller} if caller is not None else {}))
    path = request_queue.enqueue(owner.runtime, 'press', data, name=name)
    os.utime(path, ns=(arrival, arrival))
    return path


def pause(owner):
    """One pause between duties: the quick lane alone."""
    owner.quick_request_scan = owner.quick_request_retry = None
    owner.drain_requests()


def test_the_desks_press_is_taken_at_the_next_pause_between_duties(owner):
    path = press(owner, 'desk-press', 1)
    pause(owner)
    assert [(row['kind'], row['caller']) for row in owner.calls] == [('press', 'desk')]
    assert not path.exists() and path.with_suffix('.done').read_text() == 'answered press\n'
    owner.requests()
    assert len(owner.calls) == 1, 'answered once'


def test_a_systems_seats_press_that_its_authority_admits_is_taken_at_the_next_pause(owner):
    """The lane admits by the press's own authority, so a systems seat's press on a crew seat is taken between duties;
    the press itself, at dispatch, still decides and refuses what its guard refuses."""
    path = press(owner, 'systems-press', 1, caller='sentry')
    pause(owner)
    assert [(row['kind'], row['caller'], row['seat']) for row in owner.calls] == [('press', 'sentry', CREW)]
    assert not path.exists() and path.with_suffix('.done').read_text() == 'answered press\n'
    owner.requests()
    assert len(owner.calls) == 1, 'answered once'


@pytest.mark.parametrize('case', ['no-caller', 'captain', 'tended-actor', 'persons-seat', 'unknown-seat'])
def test_every_other_press_waits_for_the_full_step(owner, case):
    caller, seat = dict(captain=('captain', CREW), persons_seat=('desk', PERSON)).get(
        case.replace('-', '_'), ('desk', CREW))
    caller = {'no-caller': None, 'tended-actor': 'other-ship@desk'}.get(case, caller)
    seat = 'synthetic-absent-seat' if case == 'unknown-seat' else seat
    path = press(owner, f'press-{case}', 1, seat=seat, caller=caller)
    pause(owner)
    assert owner.calls == [] and path.exists(), case
    owner.requests()
    assert [row['kind'] for row in owner.calls] == ['press'] and not path.exists()


def test_an_earlier_request_for_its_seat_keeps_the_desks_press_for_the_full_step(owner):
    earlier = request_queue.enqueue(owner.runtime, 'stop', dict(seat=CREW), name='earlier-stop')
    os.utime(earlier, ns=(1, 1))
    path = press(owner, 'desk-press', 2)
    pause(owner)
    assert owner.calls == [] and path.exists(), 'never ahead of an earlier request for its seat'
    owner.requests()
    assert [row['kind'] for row in owner.calls] == ['stop', 'press']


def test_the_lane_keeps_arrival_order_with_the_other_quick_kinds(owner):
    first = request_queue.enqueue(owner.runtime, 'submit', dict(seat='captain'), name='z-submit')
    os.utime(first, ns=(1, 1))
    press(owner, 'a-desk-press', 2)
    later = request_queue.enqueue(owner.runtime, 'resend', dict(seat='captain'), name='m-resend')
    os.utime(later, ns=(3, 3))
    pause(owner)
    assert [row['kind'] for row in owner.calls] == ['submit', 'press', 'resend']


def test_the_lane_asks_the_presss_own_authority(owner, monkeypatch):
    """The admission is the press's authority, never a second rule: refused there, the press waits for the full step."""
    from quarterdeck import acts
    asked = []
    monkeypatch.setattr(acts, 'authority', lambda *a, **k: asked.append(k) or 'refused: synthetic')
    path = press(owner, 'desk-press', 1)
    pause(owner)
    assert owner.calls == [] and path.exists() and asked == [dict(desk=True)]


def test_a_systems_seats_other_acts_keep_the_full_step(owner):
    for kind, extra in (('type', dict(line='synthetic')), ('set-aside', dict(journal='synthetic'))):
        path = request_queue.enqueue(owner.runtime, kind, dict(seat=CREW, caller='desk', **extra), name=f'{kind}-1')
        os.utime(path, ns=(1, 1))
    pause(owner)
    assert owner.calls == []
    owner.requests()
    assert sorted(row['kind'] for row in owner.calls) == ['set-aside', 'type']
