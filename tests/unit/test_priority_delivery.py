"""Service intake schedules a recipient, never a cached decision or a second door."""

from types import SimpleNamespace

import pytest

from quarterdeck import post, service, ship_locks
from .test_check_lifetime import synthetic_ship


@pytest.fixture
def worker(tmp_path):
    svc = service.Service(synthetic_ship(tmp_path, survivor=True), SimpleNamespace())
    seat = SimpleNamespace(name='survivor', spec=svc.ship.seat('survivor'), session=SimpleNamespace(human=False),
                           ship=svc.ship, is_up=True, launched=lambda: None)
    svc.seat = lambda name: seat
    svc.needs_human = lambda seat, **kwargs: None
    svc.resolved_seats = lambda: pytest.fail('a priority turn must not walk the crew')
    svc.log = lambda *a, **kw: pytest.fail(str(kw))
    try:
        with post.service_pass(filed=(svc.runtime, svc.filed_recipients)):
            yield svc, seat
    finally:
        svc.ledger.close()


def test_filing_between_duties_refreshes_one_inbox_and_serves_in_order_once(worker):
    svc, seat = worker
    sent = []

    def deliver(found, messages):
        assert found is seat and post._READING.get() is None
        with ship_locks.held(ship_locks.path(svc.runtime, 'filing.lock'), 'test', wait=0):
            with post.admission(svc.runtime, seat.name, wait=0):
                assert all(message.short in (svc.runtime / 'post/inbox/survivor.md').read_text() for message in messages)
        for message in messages:
            attempt = svc.attempts.open(message, seat.name, '%1', 12, '2026-01-01T00:00:00+00:00')
            svc.attempts.close(attempt, 'delivered')
            sent.append(message.id)

    svc.deliver = deliver
    svc.drain_accounting = svc.drain_requests = lambda: None
    messages = [svc.store.prepare('order', 'operator', seat.name, body) for body in ('first', 'second')]
    for message in messages:
        post.write_drop(svc.runtime, message)
    for _ in range(20):
        svc._drain_between_duties()
        if svc.drop_filer.steps is None:
            break
    assert svc.drop_filer.steps is None and not sent  # prior journals have not yet been reconciled
    assert list(svc.filed_recipients) == [seat.name]
    svc.delivery_ready = True
    svc._drain_between_duties()
    assert sent == [message.id for message in messages] and not svc.filed_recipients
    svc.resolved_seats = lambda: [seat]
    svc.deliveries()
    assert sent == [message.id for message in messages]


def test_hint_never_overrides_a_later_receipt_or_another_ships_post(worker):
    svc, seat = worker
    other = post.Store(svc.runtime / 'other')
    other.new('order', 'operator', seat.name, 'elsewhere')
    assert not svc.filed_recipients
    message = post.Store(svc.runtime).new('order', 'operator', seat.name, 'here')
    svc.store.new('ack', seat.name, 'operator', 'claimed', re=message)
    assert list(svc.filed_recipients) == [seat.name]
    attempt = svc.attempts.open(message, seat.name, '%1', 12, '2026-01-01T00:00:00+00:00')
    svc.attempts.close(attempt, 'delivered')
    svc.deliver = lambda *args: pytest.fail('the receipt already closed this message')
    svc.delivery_ready = True
    svc.drain_deliveries()
    assert not svc.filed_recipients


def test_long_walk_yields_between_seats_and_restores_its_stamp(worker, monkeypatch):
    svc, seat = worker
    svc._accounting_tick = True
    svc.next_mail_check = 11
    clock = SimpleNamespace(now=10)
    monkeypatch.setattr(service, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    events = []
    svc.loop_stamp = events.append
    svc.heartbeat = lambda: events.append('beat')
    svc.drain_drops = lambda: events.append('file')
    svc.drain_deliveries = lambda: events.append('serve')
    svc.resolved_seats = lambda: [seat, seat]
    seats = svc.delivery_seats(None)
    next(seats)
    assert not events
    clock.now = 11
    next(seats)
    assert events == ['drain', 'beat', 'file', 'serve', 'deliveries']
    assert list(seats) == [] and events.count('serve') == 1


def test_restart_walk_finds_backlog_without_a_hint_and_is_idempotent(worker):
    svc, seat = worker
    message = svc.store.new('order', 'operator', seat.name, 'pending before restart')
    svc.filed_recipients.clear()
    svc.store = post.Store(svc.runtime)
    svc.attempts = post.Attempts(svc.runtime)
    svc.resolved_seats = lambda: [seat]
    seen = []

    def deliver(found, messages):
        assert found is seat
        seen.extend(messages)
        attempt = svc.attempts.open(message, seat.name, '%1', 12, '2026-01-01T00:00:00+00:00')
        svc.attempts.close(attempt, 'delivered')

    svc.deliver = deliver
    svc.deliveries()
    svc.deliveries()
    assert seen == [message]


def test_inbox_walk_yields_outside_its_view_and_sees_admissions_on_resume(worker):
    svc, seat = worker
    svc._accounting_tick = svc.delivery_ready = True
    svc.next_mail_check = 0
    svc.loop_stamp = lambda duty: None
    svc.heartbeat = lambda: None
    svc.drain_drops = lambda: svc.store.new('order', 'operator', seat.name, 'new during rendering')
    seen = []

    def deliver(found, messages):
        assert post._READING.get() is None and found is seat
        seen.extend(messages)

    svc.deliver = deliver
    with post.reading_pass(store=svc.store):
        assert svc.store.all() == []
        svc.mail_checkpoint('inboxes')
        assert len(seen) == 1 and svc.store.all() == seen
