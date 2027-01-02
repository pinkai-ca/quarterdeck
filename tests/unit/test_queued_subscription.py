"""A queued subscription and a counted start share one retirement and one launch decision."""

from dataclasses import replace
import os

import pytest

from quarterdeck import (compaction, delivery_hold, handoff_refresh, pool_plan, post, queued_subscription,
                         request_queue, shutdown, start_attempt)
from quarterdeck.harness import synthetic_record
from quarterdeck.ship import ShipError
from .test_cross_program_failover import publish_handoff, running, usage  # noqa: F401
from .test_crew_ready_at_break import answered, asked, clearance, crew, threshold  # noqa: F401
from .test_subscription_choice import week

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def ready(running, monkeypatch):
    r = running
    seat = r.seat
    seat.spec = replace(seat.spec, refresh=True, role='worker')
    seat.ship.seats[seat.name] = seat.declaration
    seat.ship.seats['desk'] = replace(seat.declaration, name='desk', role='desk')
    monkeypatch.setattr(r.svc, 'seat', lambda name: seat)
    monkeypatch.setattr(post, 'now', synthetic_record.now)
    week(r, 'second', 100)
    week(r, 'third', 5)
    return r


def reply(r):
    seat = r.seat
    source = r.created[-1] if r.created else r.source
    order = r.svc.store.new('order', 'issuer', seat.name, handoff_refresh.request_text(False),
                            subject=handoff_refresh.SUBJECT)
    source.begin(order.body, seat.spec.model, seat.spec.effort or 'none')
    turn = delivery_hold.open_turn(seat)
    assert turn
    handoff = publish_handoff(seat, turn, request=order)
    source.end('prepared')
    return handoff


def move(r, pool='third', **options):
    return request_queue.enqueue(r.svc.runtime, 'select', dict(
        seat=r.seat.name, pool=pool, origin=request_queue.launch_binding(r.seat), **options))


def start(r, handoff, *, explicit=False):
    if explicit:
        state, name = request_queue.file_counted(r.svc.runtime, dict(seat=r.seat.name, resume=False), dict(
            caller=None, origin=request_queue.launch_binding(r.seat), expected_handoff=handoff.id,
            counted_request=handoff.re, counted_record=handoff_refresh.joined_record(r.seat)))
        assert state == 'filed'
        return r.svc.runtime / 'requests' / f'{name}.json'
    return request_queue.enqueue(r.svc.runtime, 'refresh', dict(seat=r.seat.name, order=handoff.re, why='asked'))


def answer(path):
    assert not path.exists() and not path.with_suffix('.claimed').exists()
    return path.with_suffix('.done').read_text()


@pytest.mark.parametrize('lane', ['quick', 'full', 'relaunch'])
@pytest.mark.parametrize('choice', ['valid', 'spent', 'reset', 'absent'])
def test_one_fresh_start_at_the_current_choice(ready, lane, choice):
    r = ready
    r.seat.failover_to('second')
    handoff = reply(r)
    selection = None if choice == 'absent' else move(r)
    if choice == 'spent':
        week(r, 'third', 5, 1.0)
    if choice == 'reset':
        week(r, 'third', 168)
    fresh = start(r, handoff, explicit=lane == 'relaunch')
    if lane == 'quick':
        r.svc._requests((fresh,), kinds=request_queue.QUICK_SCAN)
    else:
        r.svc.requests()
    proof = answer(fresh)
    [use] = handoff_refresh.records(r.svc.runtime)
    assert (use['phase'], use['handoff']) == ('done', handoff.id), proof
    launch = r.seat.launched()
    destination = 'third' if choice == 'valid' else 'second'
    assert launch.pool == destination and launch.resume is None, proof
    if selection:
        disposition = answer(selection)
        assert fresh.stem in disposition
        if choice == 'valid':
            assert 'selection of third applied' in disposition
            assert pool_plan.read(r.seat).saved == 'third'
        else:
            assert 'retired as stale' in disposition and 'chose second' in disposition
            assert ('spent' if choice == 'spent' else 'week ends first') in disposition
    r.svc.requests()
    assert len(r.launches) == 2 and r.seat.launched() == launch  # initial switch and one counted fresh start


@pytest.mark.parametrize('reason', ['limit', 'safeguard'])
def test_change_of_program_keeps_the_counted_handoff_and_departure(ready, reason):
    r = ready
    if reason == 'safeguard':
        usage(r.svc, 'first', 0.1)
    handoff = reply(r)
    selection = move(r, 'second', departure=reason)
    fresh = start(r, handoff)
    r.svc.requests()
    assert len(r.launches) == 1 and r.seat.launched().pool == 'third', answer(fresh)
    assert r.seat.launched().resume is None and pool_plan.read(r.seat).departure['reason'] == reason
    assert 'retired as stale' in answer(selection)
    [use] = handoff_refresh.records(r.svc.runtime)
    assert (use['handoff'], use['phase']) == (handoff.id, 'done')


@pytest.mark.parametrize('block', ['another request', 'no room', 'handoff', 'program hold', 'drift', 'cancel'])
def test_before_retirement_a_hold_does_not_consume_an_untouched_selection(ready, monkeypatch, block):
    r = ready
    usage(r.svc, 'first', 0.2)
    old = r.seat.launched()
    handoff = reply(r)
    selection = move(r, departure='safeguard')
    fresh = start(r, handoff, explicit=block == 'program hold')
    if block == 'program hold':
        from quarterdeck import program_holds
        monkeypatch.setattr(program_holds, 'read', lambda *a, **kw: program_holds.Hold('damaged'))
    elif block == 'another request':
        request_queue.enqueue(r.svc.runtime, 'control', dict(seat=r.seat.name))
    elif block == 'no room':
        week(r, 'second', 20, 1.0)
        week(r, 'third', 10, 1.0)
    elif block == 'handoff':
        from quarterdeck import subscription_break
        monkeypatch.setattr(subscription_break, 'current', lambda *a, **kw: None)
    else:
        check = r.seat._final_down_binding
        reached = []

        def change(launch):
            reached.append(launch)
            if block == 'drift':
                week(r, 'third', 168)
            else:
                request_queue.terminal(selection, request_queue.load(selection), 'cancelled')
            check(launch)

        monkeypatch.setattr(r.seat, '_final_down_binding', change)
    r.svc._requests((fresh,))
    proof = answer(fresh)
    assert proof.startswith(('refused:', 'failed:')), proof
    assert r.seat.launched() == old and not r.launches
    if block in ('drift', 'cancel'):
        assert reached == [old]
    if block == 'cancel':
        assert 'cancelled' in answer(selection)
    else:
        assert selection.exists() and request_queue.claimed(selection) is False
        assert 'counted_move' not in request_queue.metadata(selection)


@pytest.mark.parametrize('changed', [False, True])
def test_restart_after_go_uses_only_the_bound_decision(ready, monkeypatch, changed):
    r = ready
    handoff = reply(r)
    selection = move(r, departure='limit')
    start(r, handoff)

    class Cut(BaseException):
        pass

    def cut(self):
        assert self.binding and self.binding['gate']['attempt']
        raise Cut

    monkeypatch.setattr(queued_subscription.Selection, 'finish', cut)
    with pytest.raises(Cut):
        r.svc.requests()
    assert request_queue.claimed(selection) and len(r.launches) == 1
    if changed:
        # The same pool and launch are present, but a different attempt now owns the gate.
        start_attempt.begin(r.seat.trusted, r.seat.name, server=None, copy=None)
    monkeypatch.setattr(shutdown, 'process_gone', lambda owner: True)
    assert r.svc.settle_stale_claims()
    proof = answer(selection)
    assert ('outcome unknown' if changed else 'selection of third applied') in proof
    assert r.svc.settle_stale_claims()
    r.svc.requests()
    assert len(r.launches) == 1 and answer(selection) == proof
    from quarterdeck import selection_outcome
    result = selection_outcome.lookup(r.svc.runtime, r.seat.name, selection.stem)
    assert ('outcome unknown' if changed else 'applied by a counted fresh start') in result


def test_a_failed_launch_does_not_dispatch_a_second_move(ready, monkeypatch):
    r = ready
    handoff = reply(r)
    selection = move(r, departure='limit')
    fresh = start(r, handoff)
    attempts = []

    def fail(*args, **kwargs):
        attempts.append(r.seat.pool.name)
        raise ShipError('synthetic launch failure')

    monkeypatch.setattr(r.seat, '_open_window', fail)
    r.svc.requests()
    assert 'failed:' in answer(fresh)
    assert 'outcome unknown' in answer(selection)
    r.svc.requests()
    assert attempts == ['third']


@pytest.mark.parametrize('route', ['compaction', 'requested'])
def test_automatic_crew_start_admits_one_selection(crew, monkeypatch, route):
    w = crew
    seat = w.seat
    seat.ship.pools['another'] = replace(seat.pool, name='another')
    seat.spec = replace(seat.spec, pools=('synthetic', 'another'))
    seat.ship.seats[seat.name] = seat.spec
    joined = seat.join
    monkeypatch.setattr(seat, 'join', lambda **kwargs: joined())
    with monkeypatch.context() as real_time:
        real_time.setattr(post, 'now', synthetic_record.now)
        usage(w.svc, 'synthetic', 1.0)
        usage(w.svc, 'another', 0.1)
    if route == 'compaction':
        handoff, _ = clearance(w, threshold(w))
    else:
        handoff, _ = answered(w, asked(w))
    selection = move(w, 'another')
    # The crew fixture dates refresh files to its native record's synthetic clock.
    at = post.now().timestamp()
    os.utime(selection, (at, at))
    w.source[0].finish()

    # The crew fixture stands in for stop and launch. Exercise the final admission
    # and the durable start decision on either side of those same synthetic acts.
    down, up = seat._down, seat._up

    def retire():
        seat._final_down_binding(seat.launched())
        return down()

    def launch(*, resume, observation=None):
        assert seat.pool.name == 'another' and not resume
        proof = up(resume=resume)
        successor = replace(seat.launched(), pool=seat.pool.name)
        attempt = start_attempt.begin(seat.trusted, seat.name, server=None, copy=None)
        successor.write(seat.trusted / 'launch.json', at_gate=True)
        seat._go(attempt, seat.tmux.pane(successor.pane), successor)
        return proof

    monkeypatch.setattr(seat, '_down', retire)
    monkeypatch.setattr(seat, '_up', launch)
    if route == 'compaction':
        compaction.tick(seat, service=w.svc)
    else:
        monkeypatch.setattr(seat, '_observe_selection', lambda *args: None)
        w.svc.requested_starts()
        w.svc.requests()
    assert w.calls == ['down', 'fresh'], handoff_refresh.records(w.runtime)
    assert handoff in w.carried[-1] and seat.launched().pool == 'another'
    assert 'selection of another applied' in answer(selection)
    w.svc.requests()
    assert w.calls == ['down', 'fresh']
