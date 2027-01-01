"""Synthetic subscription windows and real lifecycle decisions without provider access."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import (cli, pool_plan, post, quota, signed_out, subscription_break,
                         subscription_choice as choice, watch)
from quarterdeck.harness.claude import ClaudeHarness
from quarterdeck.harness.limits import Usage, Window
from quarterdeck.harness.types import Screen
from quarterdeck.ship import ShipError
from .test_cross_program_failover import current_handoff, running, usage  # noqa: F401


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def week(r, name, hours, used=0.2, *, warning=False):
    now = post.now()
    r.svc.ledger.record_usage(name, Usage((
        Window('5h', 0.1, now + timedelta(hours=1)),
        Window('7d', used, now + timedelta(hours=hours), warning=warning)), now))


def test_rank_and_status_follow_reset_without_a_provider_read(running):
    r = running
    week(r, 'second', 10)
    week(r, 'third', 1)
    assert watch.reading(r.seat).preferred_pool == 'third'
    assert quota.destination(r.svc.ledger, r.seat, lambda name: True) == ('third', None)
    week(r, 'third', 168)
    reading = watch.reading(r.seat)
    assert reading.pool == 'first' and reading.preferred_pool == 'second'
    assert 'week ends first' in reading.pool_note
    week(r, 'second', 10, 1.0)
    assert choice.status(r.seat).pool == 'third'
    usage(r.svc, 'first', 0.99)
    assert choice.status(r.seat).pool == 'first'
    r.svc.failover()
    assert not r.launches


def test_unknown_week_keeps_list_order_among_known_open_subscriptions(running):
    r = running
    week(r, 'third', 1)
    answer = choice.status(r.seat)
    assert answer.pool == 'second' and 'week end unknown' in answer.reason
    r.svc.ledger.record_usage('second', Usage((), post.now(), 'unreadable'))
    assert choice.status(r.seat).pool == 'third'


@pytest.mark.parametrize('running', [True, False], indirect=True)
@pytest.mark.parametrize('source,target', [('second', 'third'), ('third', 'second')])
def test_switch_keeps_conversation_even_with_open_work(running, source, target):
    r = running
    r.seat.failover_to(source)
    record = r.seat.record()
    session = record.stem
    week(r, source, 100)
    week(r, target, 5)
    message = r.svc.store.new('order', 'issuer', 'worker', 'already delivered')
    launch = r.seat.launched()
    attempted = r.svc.attempts.open(message, 'worker', launch.pane, launch.pid, launch.at)
    r.svc.attempts.close(attempted, 'delivered')
    r.svc.failover()
    assert r.seat.pool.name == target and r.seat.record() == record
    assert r.seat.launched().resume == session and r.svc.store.is_open(message)
    assert '--resume' in r.launches[-1]


@pytest.mark.parametrize('busy', ['input', 'turn', 'queue', 'tool', 'week', 'destination'])
def test_recheck_cancels_with_no_retirement(running, monkeypatch, busy):
    r = running
    r.seat.failover_to('second')
    launch = r.seat.launched()
    week(r, 'second', 100)
    week(r, 'third', 5)
    move = choice.routine(r.svc, r.seat)
    assert move.ready()
    if busy == 'input':
        monkeypatch.setattr(ClaudeHarness, 'screen', lambda *a: Screen('', 'draft', working=False))
    elif busy == 'week':
        week(r, 'third', 160)
    elif busy == 'destination':
        week(r, 'third', 5, 1.0)
    else:
        state = r.seat.harness.state(r.seat.record())
        changed = dict(turn=replace(state, turn_open=True), queue=replace(state, queued=('waiting',)),
                       tool=replace(state, pending_tools=('Bash',)))[busy]
        monkeypatch.setattr(ClaudeHarness, 'state', lambda *a: changed)
    move.apply()
    assert r.seat.launched() == launch


def test_warning_alone_is_no_departure(running):
    r = running
    r.seat.failover_to('second')
    week(r, 'second', 1, 0.999, warning=True)
    week(r, 'third', 20)
    r.svc.failover()
    assert r.seat.pool.name == 'second' and not quota.current_walled(r.seat, r.svc.ledger)


def test_limit_departure_waits_for_independent_fresh_start(running):
    r = running
    current_handoff(r)
    r.svc.failover()
    assert pool_plan.read(r.seat).departure == dict(home='codex', away='claude', reason='limit')
    usage(r.svc, 'first', 0.1)
    current_handoff(r)
    r.svc.failover()
    assert len(r.launches) == 1 and choice.status(r.seat).pool == 'first'
    r.seat.fresh()
    assert r.seat.pool.name == 'first' and pool_plan.read(r.seat).departure is None


@pytest.mark.parametrize('why', [None, 'safeguard'])
def test_legacy_or_safeguard_does_not_auto_return(running, why):
    r = running
    r.seat.failover_to('second')
    if why:
        pool_plan.Plan('second', departure=pool_plan.departure(r.seat, 'second', why)).write(r.seat)
    usage(r.svc, 'first', 0.1)
    current_handoff(r)
    assert subscription_break.home(r.seat) is None
    assert choice.status(r.seat).pool == 'second'


def test_manual_departure_is_explicit_and_failed_start_cannot_commit_it(running, monkeypatch):
    r = running
    for reason in (None, 'unrecognized'):
        with pytest.raises(ShipError, match='departure'):
            cli.select(r.seat.ship, r.seat, ['pool=second'], departure=reason)

    def failed(*args, **kwargs):
        raise OSError('simulated failure')
    monkeypatch.setattr(r.seat, '_open_window', failed)
    with pytest.raises((ShipError, OSError)):
        r.svc.select(r.seat, 'second', departure='limit')
    assert pool_plan.read(r.seat).departure is None


@pytest.mark.parametrize('outcome,recipient,valid', [
    ('tested ' + 'a' * 40, 'lead', True), ('dropped', post.SHIP, True), ('overtaken', 'lead', True),
    ('tested ' + 'b' * 40, post.SHIP, False), ('tested abc', 'lead', False),
    ('dropped\nChange outcome: overtaken', 'lead', False), ('', 'lead', False)])
@pytest.mark.parametrize('claim', [False, True])
def test_worker_requires_own_latest_unambiguous_outcome(running, outcome, recipient, valid, claim):
    r = running
    store, seat = r.svc.store, r.seat
    seat.ship.seats['lead'] = replace(seat.spec, name='lead', role='captain')
    build = store.new('order', 'lead', 'worker', 'build')
    order = store.new('order', 'worker', 'worker', 'claim', re=build.id) if claim else build
    store.new('report', 'worker', recipient, 'Change outcome: ' + outcome, re=order.id)
    handoff = SimpleNamespace(at=post.now(), id='handoff', re='request')
    assert subscription_break.closed_change(seat, store, handoff) is valid
    newer = store.new('order', 'lead', 'worker', 'newer work')
    assert not subscription_break.closed_change(seat, store, handoff)
    store.new('report', 'worker', 'lead', 'no disposition', re=newer.id)
    assert not subscription_break.closed_change(seat, store, handoff)


def test_restoration_requires_the_exact_source_and_readable_evidence(running, monkeypatch):
    r = running
    original = [1, 2, 3, 4, 5]
    identities = {name: original for name in r.seat.spec.pools}
    monkeypatch.setattr(signed_out, 'identity', lambda pool: identities[pool.name])
    usage(r.svc, 'first', 0.1)
    current_handoff(r)
    signed_out.observe(r.svc, r.seat, 'login')
    r.svc.failover()
    move = pool_plan.read(r.seat).departure
    assert move['reason'] == 'signed-out' and move['observation']['source'] == 'first'
    identities['third'] = [9] * 5
    assert choice.status(r.seat).pool == 'second'
    identities['first'] = 'missing'
    signed_out.settle(r.seat)
    assert choice.status(r.seat).pool == 'second'
    identities['first'] = [8] * 5
    assert choice.status(r.seat).pool == 'first'
    r.svc.failover()
    assert r.seat.pool.name == 'second'
    memory = signed_out.memory_path(r.seat)
    memory.write_text('{')
    assert choice.status(r.seat).pool is None
    memory.unlink()
    current_handoff(r)
    r.seat.fresh()
    assert r.seat.pool.name == 'first' and pool_plan.read(r.seat).departure is None


@pytest.mark.parametrize('role', ['engineering', 'engineer'])
def test_direct_engineering_order_and_later_assignment(running, role):
    r = running
    seat, store = r.seat, r.svc.store
    seat.ship.seats['lead'] = replace(seat.spec, name='lead', role='captain')
    seat.ship.seats['builder'] = replace(seat.spec, name='builder', role=role)
    first = store.new('order', 'builder', seat.name, 'build this change')
    store.new('report', seat.name, 'lead', 'Change outcome: tested ' + '1' * 40, re=first.id)
    handoff = current_handoff(r)
    assert subscription_break.closed_change(seat, store, handoff)
    store.new('order', 'builder', seat.name, 'new assignment')
    assert not subscription_break.closed_change(seat, store, handoff)


@pytest.mark.parametrize('sender', [post.SHIP, 'builder'])
def test_reply_to_a_handoff_request_is_never_a_claim(running, sender):
    from quarterdeck import handoff_refresh
    r = running
    seat, store = r.seat, r.svc.store
    seat.ship.seats['lead'] = replace(seat.spec, name='lead', role='captain')
    seat.ship.seats['builder'] = replace(seat.spec, name='builder', role='engineering')
    request = store.new('order', sender, seat.name, handoff_refresh.request_text(False),
                        subject=handoff_refresh.SUBJECT)
    earlier = store.new('order', seat.name, seat.name, 'handoff', re=request.id)
    store.new('report', seat.name, post.SHIP, 'Change outcome: overtaken', re=earlier.id)
    handoff = current_handoff(r)
    assert not subscription_break.closed_change(seat, store, handoff)

@pytest.mark.parametrize('new_order', [False, True])
def test_worker_return_between_changes_rechecks_assignments(running, new_order):
    r = running
    seat, store = r.seat, r.svc.store
    seat.spec = replace(seat.spec, role='worker')
    seat.ship.seats[seat.name] = seat.spec
    seat.ship.seats['lead'] = replace(seat.spec, name='lead', role='captain')
    seat.ship.seats['builder'] = replace(seat.spec, name='builder', role='engineering')
    current_handoff(r)
    r.svc.failover()
    assert seat.pool.name == 'second'
    usage(r.svc, 'first', 0.1)
    order = store.new('order', 'builder', seat.name, 'build')
    store.new('report', seat.name, 'lead', 'Change outcome: tested ' + '2' * 40, re=order.id)
    current_handoff(r)
    move = choice.routine(r.svc, seat)
    assert move and move.ready()
    if new_order:
        store.new('order', 'builder', seat.name, 'another change')
    move.apply()
    assert seat.pool.name == ('second' if new_order else 'first')
    assert len(r.launches) == (1 if new_order else 2)


@pytest.mark.parametrize('missing', ['claim parent', 'request', 'reported handoff'])
def test_unresolved_reference_holds_worker_return_without_stopping_failover(running, monkeypatch, missing):
    r = running
    seat, store = r.seat, r.svc.store
    seat.spec = replace(seat.spec, role='worker')
    seat.ship.seats[seat.name] = seat.spec
    seat.ship.seats['lead'] = replace(seat.spec, name='lead', role='captain')
    current_handoff(r)
    r.svc.failover()
    usage(r.svc, 'first', 0.1)
    build = store.new('order', 'lead', seat.name, 'build')
    claim = store.new('order', seat.name, seat.name, 'claim', re=build.id)
    store.new('report', seat.name, 'lead', 'Change outcome: dropped', re=claim.id)
    handoff = current_handoff(r)
    move = choice.routine(r.svc, seat)
    assert move and move.ready() and seat.pool.name == 'second'
    ref = {'claim parent': build.id, 'request': handoff.re, 'reported handoff': handoff.id}[missing]
    get = post.Store.get

    def unavailable(self, key):
        if key == ref:
            raise ShipError(f'cannot resolve {ref}')
        return get(self, key)

    monkeypatch.setattr(post.Store, 'get', unavailable)
    held = choice.routine(r.svc, seat)
    assert not held and held.reason == 'a referenced message cannot be found'
    assert not move.destination() and move.hold == held.reason
    move.apply()
    checked = []
    monkeypatch.setattr(r.svc, '_back_from_key', checked.append)
    r.svc.failover()
    assert checked == [seat]
    assert choice.status(seat).reason == held.reason
    assert seat.pool.name == 'second' and len(r.launches) == 1


def test_only_unresolved_lookups_are_converted_to_a_hold(running, monkeypatch):
    current_handoff(running)

    def unreadable(*args):
        raise ShipError('cannot read the post inventory')

    monkeypatch.setattr(post.Store, 'replies', unreadable)
    with pytest.raises(ShipError, match='post inventory'):
        subscription_break.current(running.seat)
