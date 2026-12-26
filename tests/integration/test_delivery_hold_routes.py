"""A running delivery hold on the real routes: the service's door and resend, a person's watch, and the refresh act
that takes it over and carries every held post once. A drydock copy, the fake program and a private tmux server.
The hold is armed on the case's own handoff (its drop-time proof is tested in tests/unit/test_delivery_hold.py)."""
from __future__ import annotations

from dataclasses import replace

import pytest

from quarterdeck import compaction, delivery_hold, handoff_refresh, post, request_queue, watch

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


def answered_request(case):
    # Case has already filed the desk's own closing report before the watch starts.
    assert post.wait(case.ship.runtime, case.name, stop_after=0) is None
    assert case.order.short not in case.service.tmux.capture(case.seat.pane().id, history=200)
    receipt, = case.service.attempts.for_message(case.order.id)
    assert (receipt.message, receipt.seat, receipt.result, receipt.detail) == (
        case.order.id, case.name, 'replied', case.report.id)
    assert not receipt.accepted and (receipt.pane, receipt.pid, receipt.launched_at) == (None, None, None)


def test_a_persons_watch_prints_nothing_held_and_resumes_after_cancel(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch, name='desk')
    answered_request(case)
    armed(case)
    later = case.store.new('order', 'synthetic-sender', 'desk', 'synthetic person work')
    assert post.wait(ship.runtime, 'desk', interval=0.1, stop_after=0.5) is None, 'the watch prints nothing held'
    assert delivery_hold.cancel(ship.runtime, 'desk')['state'] == 'cancelled'
    text, opened = post.wait(ship.runtime, 'desk', interval=0.1, stop_after=2)
    assert 'synthetic person work' in text and 'synthetic handoff' not in text
    assert later.id in [attempt.message for attempt in opened]
    post.printed(ship.runtime, opened)


def queue_refresh(case, order, *, automatic=False):
    fields = dict(seat=case.name, order=order, why='compactions' if automatic else 'asked')
    if automatic:
        fields.update(asker=post.SHIP, count=2)
    path = request_queue.enqueue(case.ship.runtime, 'refresh', fields)
    assert case.service._requests([path])
    assert not path.exists() and not path.with_suffix('.claimed').exists()
    return path.with_suffix('.done').read_text()


@pytest.mark.parametrize('automatic', [False, True])
def test_a_terminal_refusal_before_use_releases_only_the_held_request(ship, tmux, monkeypatch, automatic):
    case = Case(ship, tmux, monkeypatch, request_sender=post.SHIP if automatic else 'operator')
    case.service.attempts.close(case.service.attempts.open(case.order, case.name, None, None, None), 'delivered')
    armed(case)
    later = case.store.new('order', 'synthetic-sender', case.name, 'Synthetic waiting work')
    assert watch.facts(ship, tmux).delivery_holds == [delivery_hold.LINE.format(seat=case.name)]
    assert attempted(case, later) is None

    case.state = replace(case.state, turn_open=True)
    answer = queue_refresh(case, case.order.id, automatic=automatic)
    assert answer.startswith('refused:') and 'nothing was ended' in answer
    assert not case.uses() and case.now().launched().pid == case.pid
    assert watch.facts(ship, tmux).delivery_holds == []
    pending = case.service.attempts.undelivered(case.store, case.name)
    assert later in pending and case.handoff not in pending
    assert delivery_hold.load(ship.runtime, case.name)['state'] == 'cancelled'
    assert attempted(case, later) is None  # the hold releases through the ordinary door, not by opening an attempt


@pytest.mark.parametrize('other', ['another-request', 'taken', 'starting'])
def test_a_refusal_leaves_other_or_running_delivery_holds_unchanged(ship, tmux, monkeypatch, other):
    case = Case(ship, tmux, monkeypatch)
    data = armed(case)
    order = case.order
    if other == 'another-request':
        order = case.store.new('order', 'operator', case.name, handoff_refresh.request_text(False),
                               subject=handoff_refresh.SUBJECT)
    elif other == 'taken':
        with post.admission(ship.runtime, case.name):
            data = delivery_hold.take_over(ship.runtime, case.store, case.name, now=post.now())
    else:
        handoff_refresh._save(ship.runtime, dict(version=1, why='asked', seat=case.name, order=order.id,
                                                handoff=case.handoff.id, phase='starting', at=post.now().isoformat(),
                                                launch=compaction.key_for(case.seat.launched())))
    case.state = replace(case.state, turn_open=True)
    said = queue_refresh(case, order.id)
    if other == 'starting':  # another act's start still under way: never an absolute refusal while it may land
        assert said.startswith('unknown:'), said
        assert said.rstrip('\n').split('\n')[-1].startswith(handoff_refresh.SUBMISSION_REFUSED), said
    else:
        assert said.startswith('refused:'), said
    assert delivery_hold.load(ship.runtime, case.name) == data
    assert watch.facts(ship, tmux).delivery_holds == [delivery_hold.LINE.format(seat=case.name)]


def test_a_persons_watch_holds_a_routine_notice_prints_due_work_and_then_the_notice_once(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch, name='desk')
    answered_request(case)
    data = armed(case)
    routine = case.store.new('report', post.SHIP, 'desk', handoff_refresh.before_line(
        'worker-1', 'ord-20991231-2359-worker-1-5a17c4e', at=post.now(), order_id='ord-20991231-2359-ship-5a17c3e'))
    due = case.store.new('order', 'synthetic-sender', 'desk', 'synthetic due work', due=data['until'])
    text, opened = post.wait(ship.runtime, 'desk', interval=0.1, stop_after=2)
    assert 'synthetic due work' in text and 'starts fresh now' not in text, 'due work passes; the notice waits'
    assert [attempt.message for attempt in opened] == [due.id]
    post.printed(ship.runtime, opened)
    assert post.wait(ship.runtime, 'desk', interval=0.1, stop_after=0.5) is None
    assert delivery_hold.cancel(ship.runtime, 'desk')['state'] == 'cancelled'
    text, opened = post.wait(ship.runtime, 'desk', interval=0.1, stop_after=2)
    assert 'starts fresh now' in text and [attempt.message for attempt in opened] == [routine.id]
    post.printed(ship.runtime, opened)
    assert post.wait(ship.runtime, 'desk', interval=0.1, stop_after=0.5) is None, 'printed once'
