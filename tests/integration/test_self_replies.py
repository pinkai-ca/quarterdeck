"""A seat's own report or answer is filed and never typed: the real service's delivery step and resend, across a
service restart, and the carriage of the seat's next start; a drydock copy and a private tmux server."""
from __future__ import annotations

import pytest

from quarterdeck import post_threads, seat as seatmod
from quarterdeck.service import SELF_REPLY, Service

from .test_handoff_refresh import ship  # noqa: F401  (the fixture)
from .waiting import wait_for

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def up(ship, tmux, name):
    seat = seatmod.Seat(ship, ship.seat(name), tmux)
    seat.up()
    wait_for(lambda: seat.is_working() is False)
    return seat


def test_own_reports_and_answers_are_filed_never_typed_and_self_orders_still_delivered(ship, tmux):
    seat = up(ship, tmux, 'worker-1')
    service = Service(ship, tmux)
    try:
        store = service.store
        notes = store.new('order', 'worker-1', 'worker-1', 'Synthetic ordinary self-work.')
        done = store.new('order', 'worker-1', 'worker-1', 'Synthetic self-work it reports on.')
        report = store.new('report', 'worker-1', 'worker-1', 'Synthetic own report, nothing to act on.', re=done)
        question = store.new('question', 'worker-1', 'worker-1', 'Synthetic own question.')
        answer = store.new('answer', 'worker-1', 'worker-1', 'Synthetic own answer, nothing to act on.', re=question)
        for _ in range(2):
            service.deliveries()
    finally:
        service.ledger.close()
    service = Service(ship, tmux)  # a restarted service holds them the same way
    try:
        service.deliveries()
        wait_for(lambda: seat.is_working() is False)  # the door reads an idle seat before any guard of its own
        latest = service.attempts.latest()
        assert latest[notes.id] == 'delivered', 'a self-order that is not a handoff stays deliverable'
        for own in (report, answer):
            assert own.id not in latest, 'no attempt was opened: nothing was typed'
            assert service._deliver(seat, own) == f'{own.short} to worker-1 · {SELF_REPLY}'
            assert service.answer({'kind': 'resend', 'message': own.id}) == f'{own.short} to worker-1 · {SELF_REPLY}'
            assert service.attempts.for_message(own.id) == []
            assert own.id not in [m.id for m in service.attempts.undelivered(service.store, 'worker-1',
                                                                              for_launch=True)]
        screen = tmux.capture(seat.pane().id, history=200)
        assert 'nothing to act on' not in screen
        text, carried = seat.first_message()
        assert report.id not in [m.id for m in carried] and answer.id not in [m.id for m in carried]
        assert 'nothing to act on' not in (text or '')
        thread = post_threads.render(post_threads.whole(service.store, done.id, 'worker-1'))
        assert report.body in thread, 'filed and readable in its thread'
    finally:
        service.ledger.close()
