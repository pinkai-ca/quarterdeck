"""Generated delivery comparisons against unconditional notice settlement."""

from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import timedelta
import os
import time
from types import SimpleNamespace

import pytest

from quarterdeck import fleet_post, pending, post, post_notices, seat_exit
from tests.watch_standin import host_proof, standin_watches  # noqa: F401 - fixture
from .test_delivery_reading import human_delivery
from .test_door_one_look import ready_to_retype, retyped_once, setup
from .test_fleet_post import pair
from .test_post_forwarding import forward
from .test_held_restart_notices_settle import finish, held, store
from .test_terminal_notice_carriage import group_notice

# Every watch here is the host-free stand-in (tests/watch_standin.py), and the host has no inotify instance to give, so
# no case depends on how busy the machine is: the notice watch of the ordinary cases and the loss cases among them.
pytestmark = pytest.mark.usefixtures('synthetic_disk_room', 'standin_watches')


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
    monkeypatch.setattr(w.svc, 'needs_human', lambda seat, **kwargs: None)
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
@pytest.mark.parametrize('count,proved', [
    (1, True), ('missing', False), ('unreadable', False), (None, False),
    (True, False), (1.0, False), ('1', False), (0, False), (2, False),
])
def test_only_one_integer_link_allows_skipping_history(delivery, monkeypatch, count, proved):
    w = delivery
    store = w.svc.store
    message = store.new('order', 'worker', w.seat.name, 'Work')
    listing = post.post_dir.list_children

    class Unreadable(SimpleNamespace):
        @property
        def st_nlink(self):
            raise OSError('link count unavailable')

    def listed(folder, **kwargs):
        rows = listing(folder, **kwargs)
        if folder == store.dir and kwargs.get('with_stat'):
            # Only the older, already delivered message has a stand-in.
            for index, (name, info) in enumerate(rows):
                if name == w.message.id + '.json':
                    fields = ('st_dev', 'st_ino', 'st_mode', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
                    metadata = Unreadable if count == 'unreadable' else SimpleNamespace
                    observed = metadata(**{field: getattr(info, field) for field in fields})
                    if count not in ('missing', 'unreadable'):
                        observed.st_nlink = count
                    rows[index] = name, observed
        return rows

    monkeypatch.setattr(post.post_dir, 'list_children', listed)
    w.svc.deliveries()
    assert w.checks == [(False, False), (True, False)]
    assert w.reads == ([] if proved else [False, True])
    assert store.get(w.message.id) == w.message and store.get(message.id) == message
    assert store.inventory_complete()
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


@crew
def test_nested_selection_cannot_borrow_another_watch_or_its_cached_settlement(delivery):
    w = delivery
    store = w.svc.store
    message = store.new('order', 'worker', w.seat.name, 'Work')

    def late_notice():
        alias = replace(message, kind='report', sender='ship', body=BRIEF, at=message.at - timedelta(days=2))
        (store.dir / 'other.json').write_text(alias.to_json())

    w.change = late_notice
    with closing(post_notices.DeliveryPass(store)) as outer:
        with post.reading_pass(store=store, observe_store=outer.observe):
            assert not store.settled_notices(w.seat.name)
            assert outer.observation_for_selection() is not None
            w.svc.deliveries()
    assert w.checks == [(False, False), (True, True)]
    assert w.reads == [False, True]
    assert not w.terminal.typed and not w.svc.attempts.for_message(message.id)


@crew
@pytest.mark.parametrize('alarm', [False, True])
def test_scheduled_exit_shares_selection_until_an_alarm_changes_the_store(delivery, monkeypatch, alarm):
    w = delivery
    svc, store = w.svc, w.svc.store
    ended = svc.seat('worker')
    ended.trusted.mkdir(parents=True, exist_ok=True)
    launch = replace(w.seat.launched(), pane='%2', pid=5002, start='567')
    launch.write(ended.trusted / 'launch.json')
    monkeypatch.setattr(seat_exit, '_gone', lambda current: current == launch)
    svc.ship.seats['sentry'] = replace(ended.spec, name='sentry', role='systems')
    svc._up = lambda name: name == 'sentry'
    svc.resolved_seats = lambda: [ended, w.seat]
    if alarm:
        store.new('order', 'operator', ended.name, 'Unattended')
    message = store.new('order', 'operator', w.seat.name, 'For the live seat')

    loads, selected, observations = [], [], []
    load = store._load_current
    select = svc.attempts.undelivered
    observe_open = seat_exit._open

    def counted():
        reading = post._READING.get()
        if reading is not None and reading.observe_store is not None:
            loads.append(reading)
        return load()

    def opened(reader, name):
        result = observe_open(reader, name)
        observations.append(post.store_observation(svc.runtime))
        return result

    def pending_for(reader, name, **kwargs):
        result = select(reader, name, **kwargs)
        selected.append((name, post.store_observation(svc.runtime)))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(store, '_load_current', counted)
        patch.setattr(seat_exit, '_open', opened)
        patch.setattr(svc.attempts, 'undelivered', pending_for)
        svc.deliveries()
    assert [name for name, _ in selected] == [ended.name, w.seat.name]
    first, = observations
    assert first is not None and first[1] is not None and first[1] == first[2]
    assert (selected[0][1] is first) == (not alarm)
    assert len(loads) == 2 + int(alarm)  # only a publication requires a new candidate read
    assert (loads[0] is loads[1]) == alarm and loads[0] is not loads[-1]
    assert seat_exit._saved(ended)['logged'] and not svc.seat_holds
    reports = [m for m in store.for_seat('sentry') if m.sender == post.SHIP and m.kind == 'report']
    assert [m.body for m in reports] == (['seat worker is down with an open order'] if alarm else [])
    assert w.checks == [(False, False), (True, False)]
    # Draining the alarm event while reloading cannot give the next seat a clean watch.
    assert w.reads == ([False, True] if alarm else [])
    accepted_once(w, message)


def test_the_host_has_no_inotify_instance_to_give_for_this_file(tmp_path):
    """The shim and the stand-in this file runs under (watch_standin.host_proof)."""
    host_proof(tmp_path)
