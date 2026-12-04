"""A running delivery hold on the real routes: the service's door and resend, a person's watch, and the refresh act
that takes it over and carries every held post once. A drydock copy, the fake program and a private tmux server.
The hold is armed on the case's own handoff (its drop-time proof is tested in tests/unit/test_delivery_hold.py)."""
from __future__ import annotations

import pytest

from quarterdeck import delivery_hold, handoff_refresh, post

from .test_handoff_refresh import Case, ship  # noqa: F401  (the fixture: refresh = true for worker-1 and desk)
from .test_refresh_handoff_held import opening

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def armed(case):
    with post.admission(case.ship.runtime, case.name):
        data = delivery_hold.arm(case.ship.runtime, case.store, case.handoff, case.order, owner='refresh',
                                 operator=str(case.ship.operator).lower(), now=post.now())
    assert data is not None and delivery_hold.held(case.ship.runtime, case.store, case.name)
    return data


def attempted(case, message):
    return post.Attempts(case.ship.runtime).latest(case.name).get(message.id)


def test_the_door_and_a_resend_open_no_attempt_while_it_holds(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    armed(case)
    later = case.store.new('order', 'synthetic-sender', 'worker-1', 'synthetic later work')
    for _ in range(3):
        case.service.deliveries()
    assert later.id not in post.Attempts(ship.runtime).latest(), 'no attempt was opened'
    assert 'synthetic later work' not in tmux.capture(case.seat.pane().id, history=200)
    assert case.service.answer({'kind': 'resend', 'message': later.id}) == (
        delivery_hold.RESEND_HELD.format(short=later.short, seat='worker-1'))
    assert later.id not in post.Attempts(ship.runtime).latest(), 'the resend changed no attempt'


def test_the_refresh_act_takes_it_over_and_carries_every_held_post_once(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    attempts = case.service.attempts  # the request reached the seat before it answered, as in life
    attempts.close(attempts.open(case.order, 'worker-1', None, None, None), 'delivered')
    armed(case)
    later = case.store.new('order', 'synthetic-sender', 'worker-1', 'synthetic held work')
    case.service.deliveries()
    assert attempted(case, later) is None
    said = case.act()
    assert said.splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id), said
    text = opening(case.now())
    assert f'"id": "{later.id}"' in text, 'the successor carries it, open, in its fresh index'
    assert attempted(case, later) == 'launch'
    assert delivery_hold.load(ship.runtime, 'worker-1')['state'] == 'done'
    case.service.deliveries()
    assert attempted(case, later) == 'launch', 'never typed after'


def test_a_persons_watch_prints_nothing_held_and_resumes_after_cancel(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch, name='desk')
    text, opened = post.wait(ship.runtime, 'desk', interval=0.1, stop_after=2)
    post.printed(ship.runtime, opened)  # the request itself reaches the person's seat as ever
    armed(case)
    later = case.store.new('order', 'synthetic-sender', 'desk', 'synthetic person work')
    assert post.wait(ship.runtime, 'desk', interval=0.1, stop_after=0.5) is None, 'the watch prints nothing held'
    assert delivery_hold.cancel(ship.runtime, 'desk')['state'] == 'cancelled'
    text, opened = post.wait(ship.runtime, 'desk', interval=0.1, stop_after=2)
    assert 'synthetic person work' in text and 'synthetic handoff' not in text
    assert later.id in [attempt.message for attempt in opened]
    post.printed(ship.runtime, opened)
