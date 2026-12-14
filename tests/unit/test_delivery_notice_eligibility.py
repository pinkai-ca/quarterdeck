"""Generated delivery comparisons against unconditional notice settlement."""

from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import timedelta
import os
import time
from types import SimpleNamespace

import pytest

from quarterdeck import fleet_post, pending, post, post_notices
from .test_delivery_reading import human_delivery
from .test_door_one_look import ready_to_retype, retyped_once, setup
from .test_fleet_post import pair
from .test_post_forwarding import forward
from .test_held_restart_notices_settle import finish, held, store
from .test_terminal_notice_carriage import group_notice

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


BRIEF = 'brief changed · read runtime/brief/reader.md'
POOL = 'moved to pool next from prior by qd set'


@pytest.fixture
def delivery(human_delivery, monkeypatch):
    w = human_delivery
    # Age routing inputs only for the notice proof. Store timestamps and delivery clocks stay real.
    now = time.time_ns() + 2 * post.POST_TIMESTAMP_TICK_NS
    monkeypatch.setattr(post_notices, 'time', SimpleNamespace(time_ns=lambda: now))
    w.reads, w.checks = [], []
    w.change = lambda: None
    lookup = w.svc.store.settled_notices
    admitted = False
    admission = post.admission
    check = post_notices.delivery_settled

    @contextmanager
    def locked(runtime, seat, **kwargs):
        nonlocal admitted
        with admission(runtime, seat, **kwargs):
            admitted = True
            try:
                yield
            finally:
                admitted = False

    def history(*args, **kwargs):
        if post._READING.get() is None:
            w.reads.append(admitted)
        return lookup(*args, **kwargs)

    def checked(*args, **kwargs):
        result = check(*args, **kwargs)
        w.checks.append((admitted, result))
        if len(w.checks) == 1:
            w.change()
        return result

    monkeypatch.setattr(post, 'admission', locked)
    monkeypatch.setattr(w.svc.store, 'settled_notices', history)
    monkeypatch.setattr(post_notices, 'delivery_settled', checked)
    monkeypatch.setattr(w.svc, 'needs_human', lambda seat: None)
    return w


def accepted_once(w, message, *, resend=False):
    text = post.typed([message], second=(message.id,) if resend else ())
    assert w.terminal.typed == w.terminal.entered == [text]
    assert [v.text for v in w.seat.harness.inputs(w.record.path) if v.kind == 'accepted'] == [
        'Earlier synthetic work', text]
    attempt, = w.svc.attempts.for_message(message.id)
    assert (attempt.message, attempt.seat, attempt.result) == (message.id, w.seat.name, 'delivered')
    assert attempt.detail.endswith(pending.RESEND_DETAIL) == resend
    journals, errors = pending.journals(w.seat)
    assert not errors
    proof, = journals
    assert proof.data['attempts'] == [attempt.path.name]
    assert (proof.data['message'], proof.data['payload'], proof.data['phase']) == (message.id, text, 'delivered')
    assert not w.svc.attempts.undelivered(w.svc.store, w.seat.name)


crew = pytest.mark.parametrize('human_delivery', [False], indirect=True)


@crew
@pytest.mark.parametrize('reference', [True, False])
@pytest.mark.parametrize('kind,sender,body,ordinary', [
    ('order', 'worker', 'Work', True), ('question', 'ship', 'Ready?', True),
    ('report', 'worker', BRIEF, True), ('answer', 'worker', POOL, True),
    ('report', 'ship', BRIEF, False), ('report', 'ship', POOL, False),
    ('report', 'ship', 'Near form', False),
])
def test_fresh_drop_matches_unconditional_delivery(delivery, monkeypatch, reference, kind, sender, body, ordinary):
    w = delivery
    if reference:
        monkeypatch.setattr(post_notices.DeliveryPass, 'excludes', lambda *args: False)
    message = w.svc.store.prepare(kind, sender, w.seat.name, body)
    post.write_drop(w.svc.runtime, message)
    assert not post.file_drops(w.svc.store)
    w.svc.deliveries()
    assert w.checks == [(False, False), (True, False)]
    assert w.reads == ([False, True] if reference or not ordinary else [])
    accepted_once(w, message)


@crew
@pytest.mark.parametrize('reference', [True, False])
@pytest.mark.parametrize('change', ['brief', 'pool', 'alias'])
def test_under_admission_a_new_settlement_prevents_any_attempt(delivery, monkeypatch, reference, change):
    w = delivery
    if reference:
        monkeypatch.setattr(post_notices.DeliveryPass, 'excludes', lambda *args: False)
    store = w.svc.store
    alias = change == 'alias'
    body = POOL if change == 'pool' else BRIEF
    message = store.new('order' if alias else 'report', 'worker' if alias else 'ship', w.seat.name, body)

    def settle():
        if alias:
            # This older notice claims the order's id under another filename.
            older = replace(message, sender='ship', kind='report', at=message.at - timedelta(days=2))
            (store.dir / 'other.json').write_text(older.to_json())
        else:
            store.write(replace(message, id=message.id + '-next', at=message.at + timedelta(seconds=1)))

    w.change = settle
    w.svc.deliveries()
    assert w.checks == [(False, False), (True, True)]
    assert w.reads == ([True] if alias and not reference else [False, True])
    assert not w.svc.attempts.for_message(message.id)
    assert not w.terminal.typed and pending.journals(w.seat) == ([], [])


@crew
@pytest.mark.parametrize('loss', ['incomplete', 'linked', 'event', 'overflow', 'unavailable', 'route', 'clock'])
def test_uncertainty_before_first_check_keeps_both_checks(delivery, monkeypatch, loss):
    w = delivery
    store = w.svc.store
    message = store.new('order', 'worker', w.seat.name, 'Work')
    if loss == 'incomplete':
        (store.dir / 'other.json').write_text(w.message.to_json())
    if loss == 'linked':
        os.link(store.dir / (w.message.id + '.json'), w.svc.runtime / 'second-name')
    original = w.svc.deliver
    watches = []

    def deliver(seat, messages):
        check = post_notices._DELIVERY.get()
        watches.append(check.watch)
        if loss in ('event', 'overflow'):
            # Only the first drain observes the change. A second empty drain proves nothing.
            events = iter([{'other.json'} if loss == 'event' else None])
            monkeypatch.setattr(check.watch, 'names', lambda: next(events, set()))
        elif loss == 'unavailable':
            check.watch.close()
        elif loss == 'route':
            (store.dir.parent / 'forwarded').mkdir(exist_ok=True)
            (store.dir.parent / 'forwarded' / 'other.json').write_text('{}')
        elif loss == 'clock':
            monkeypatch.setattr(post_notices.time, 'time_ns', lambda: 1)
        return original(seat, messages)

    monkeypatch.setattr(w.svc, 'deliver', deliver)
    w.svc.deliveries()
    assert w.reads == [False, True]
    assert len(watches) == 1 and watches[0].fd is None
    accepted_once(w, message)


@crew
def test_explicit_resend_without_selection_uses_both_checks(delivery):
    w = delivery
    message = w.svc.store.new('order', 'worker', w.seat.name, 'Work')
    w.svc.answer(dict(kind='resend', message=message.id))
    assert w.reads == [False, True]
    accepted_once(w, message, resend=True)


def test_one_look_resend_uses_both_checks(setup, monkeypatch):
    svc, seat, live, message, proof = ready_to_retype(setup, monkeypatch)
    calls = []
    history = svc.store.settled_notices

    def read(name):
        calls.append(name)
        return history(name)

    monkeypatch.setattr(svc.store, 'settled_notices', read)
    retyped_once(svc, seat, live, message, proof)
    assert calls == [seat.name, seat.name]


@pytest.mark.parametrize('route', ['import', 'forward', 'qualified ship'])
def test_identity_uses_the_observed_local_message(pair, monkeypatch, route):
    left, right, source, store = pair
    if route == 'forward':
        original = source.new('order', 'writer', 'captain', 'Work')
        left = forward(left)
    else:
        sender = 'ship' if route == 'qualified ship' else 'captain'
        original = source.new('report', sender, 'writer@beta', BRIEF)
    assert fleet_post.run(left, source) == []
    assert fleet_post.run(right, store) == []
    now = time.time_ns() + 2 * post.POST_TIMESTAMP_TICK_NS
    monkeypatch.setattr(post_notices, 'time', SimpleNamespace(time_ns=lambda: now))
    with closing(post_notices.DeliveryPass(store)) as check:
        with post.reading_pass(store=store, observe_store=check.observe):
            message, = store.for_seat('writer')
            observed = post.store_observation(right.runtime)
        assert message.id == original.id and message.sender.endswith('@alpha')
        with check.selected(observed):
            assert check.excludes(message, 'writer') == (route != 'qualified ship')
            assert not check.excludes(replace(message), 'writer')


@pytest.mark.parametrize('notice', ['held', 'terminal'])
def test_actual_request_and_group_completion_change_the_second_result(store, monkeypatch, notice):
    if notice == 'held':
        path, message = held(store, monkeypatch)

        def complete():
            finish(store, path)
    else:
        store, root, message = group_notice(store.dir.parent.parent)

        def complete():
            store.new('report', root.to, root.sender, 'Complete', re=root.id)
    now = time.time_ns() + 2 * post.POST_TIMESTAMP_TICK_NS
    monkeypatch.setattr(post_notices, 'time', SimpleNamespace(time_ns=lambda: now))
    with closing(post_notices.DeliveryPass(store)) as check:
        with post.reading_pass(store=store, observe_store=check.observe):
            selected = store.get(message.id)
            observation = check.observation_for_selection()
        with check.selected(observation):
            assert not post_notices.delivery_settled(store, message.to, selected)
            complete()
            with post.admission(store.dir.parent.parent, message.to):
                assert post_notices.delivery_settled(store, message.to, selected)


def test_lost_selection_does_not_keep_a_watch_or_a_delivery_context(store):
    store.new('order', 'issuer', 'reader', 'Work')
    with pytest.raises(RuntimeError, match='interrupted'):
        with closing(post_notices.DeliveryPass(store)) as check:
            with post.reading_pass(store=store, observe_store=check.observe):
                store.all()
                observation = check.observation_for_selection()
            with check.selected(observation):
                raise RuntimeError('interrupted')
    assert check.watch.fd is None and post_notices._DELIVERY.get() is None
