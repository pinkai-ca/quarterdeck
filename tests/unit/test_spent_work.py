"""A spent crew launch can leave without a new turn only on positive evidence."""

from dataclasses import replace
from datetime import datetime, timedelta
import fcntl
import json

import pytest

from quarterdeck import (check_capacity, handoff_refresh, pool_plan, post, process_tree, quota, spent_work,
                         subscription_break, subscription_choice)
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.types import Screen
from .test_cross_program_failover import current_handoff, running, usage  # noqa: F401
from .test_grok_weekly_limit import moved, route, unmoved  # noqa: F401


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def idle_crew(tmp_path, monkeypatch):
    folder = tmp_path / 'slots'
    folder.mkdir(mode=0o700)
    for name in check_capacity.NAMES:
        (folder / name).touch()
    monkeypatch.setattr(check_capacity, 'folder', lambda ship: folder)
    monkeypatch.setattr(process_tree, 'observe', lambda: {101: (1, '1')})
    return folder


@pytest.mark.parametrize('historical', ['same launch', None, 'previous launch'])
def test_spent_crew_moves_once_with_the_ordinary_opening(running, idle_crew, historical, monkeypatch):
    r = running
    store = r.svc.store
    if historical:
        launch_at = datetime.fromisoformat(r.seat.launched().at)
        previous = historical == 'previous launch'
        request = None
        with monkeypatch.context() as clock:
            if previous:
                clock.setattr(post, 'now', lambda: launch_at - timedelta(seconds=3))
                request = store.new('order', 'issuer', 'worker', handoff_refresh.request_text(False),
                                    subject=handoff_refresh.SUBJECT)
                clock.setattr(post, 'now', lambda: launch_at - timedelta(seconds=2))
            # As in cmd_post, mark the prepared self-order before its admitted write.
            order = store.prepare('order', 'worker', 'worker', 'older complete notes', re=request)
            handoff = replace(order, speed=post.HANDOFF_SPEED)
            store.write(handoff)
            assert post.marked_handoff(r.svc.runtime, store.get(handoff.id))
            if previous:
                clock.setattr(post, 'now', lambda: launch_at - timedelta(seconds=1))
                report = store.new('report', 'worker', post.SHIP,
                                   f'Handoff: {handoff.id}\nProtected work: none open\nHanded on: none', re=request)
                assert request.at < handoff.at < report.at < launch_at and not store.is_open(request)
        if not previous:
            initial = r.seat.harness.state(r.seat.record()).completed_turns[-1]
            assert launch_at <= initial.ended < handoff.at
            r.svc.failover()
            assert not r.launches  # no later completed turn yet
            r.source.begin('subsequent input', r.seat.spec.model, 'high')
            r.source.end('complete')
        last = r.seat.harness.state(r.seat.record()).completed_turns[-1]
        assert last.timed and handoff.at < last.started <= last.ended
        newer = store.new('order', 'worker', 'worker', 'another assignment')
        assert handoff.at < newer.at
    work = store.new('order', 'issuer', 'worker', 'open assignment')
    r.svc.failover()
    r.svc.failover()
    assert len(r.launches) == 1 and r.seat.pool.name == 'second'
    assert r.seat.launched().resume is None and '--resume' not in r.launches[0]
    opening = r.launches[0][-1]
    assert f'qd thread {work.id}' in opening and work.body not in opening
    if historical:
        assert handoff.body in opening and handoff.id in opening
        assert newer.id in opening and newer.body not in opening
    assert pool_plan.read(r.seat).departure == dict(home='codex', away='claude', reason='limit')
    notes = [m.body for m in store.for_seat('worker') if m.kind == 'report']
    assert sum('no current handoff was available because the seat was spent' in n for n in notes) == 1


@pytest.mark.parametrize('running', [True], indirect=True)
def test_human_still_needs_a_handoff_with_all_other_evidence_clear(running, idle_crew):
    running.svc.failover()
    assert not running.launches
    current_handoff(running)
    running.svc.failover()
    assert len(running.launches) == 1
    assert all(subscription_break.SPENT not in m.body for m in running.svc.store.for_seat('worker'))


@pytest.mark.parametrize('case', ['open turn', 'pending', 'queued', 'tool', 'unknown', 'draft', 'not spent',
                                  'signed out', 'missing', 'protected', 'delivery'])
def test_no_handoff_waives_only_the_handoff(running, idle_crew, monkeypatch, case):
    r = running
    seat = r.seat
    if case == 'draft':
        monkeypatch.setattr(CodexHarness, 'screen', lambda *a: Screen('', 'draft', working=False))
    elif case == 'not spent':
        monkeypatch.setattr(quota, 'proved_spent', lambda *a, **kw: False)
    elif case == 'signed out':
        from quarterdeck import signed_out
        usage(r.svc, 'first', 0.1)
        signed_out.observe(r.svc, seat, 'login')
    elif case == 'protected':
        current_handoff(r, protected=True)
    elif case == 'delivery':
        message = r.svc.store.new('order', 'issuer', 'worker', 'open work')
        attempt = r.svc.attempts.open(message, seat.name, '%1', 101, seat.launched().at)
        r.svc.attempts.close(attempt, 'blind', 'unconfirmed')
    elif case == 'missing':
        store = r.svc.store
        parent = store.prepare('order', 'issuer', seat.name, 'absent')
        store.new('order', seat.name, seat.name, 'self order', re=parent)
        assert subscription_break.current(seat) is subscription_break.MISSING
    else:
        state = seat.harness.state(seat.record())
        change = {'open turn': dict(turn_open=True), 'pending': dict(pending_tools=('Bash',)),
                  'queued': dict(queued=('waiting',)), 'tool': dict(open_tool='shell'),
                  'unknown': dict(pending_tools=None)}[case]
        monkeypatch.setattr(CodexHarness, 'state', lambda *a: replace(state, **change))
    launch = seat.launched()
    r.svc.failover()
    assert not r.launches and seat.launched() == launch


@pytest.mark.parametrize('note,locked,allowed', [
    ('', True, True), ('{', True, False), ('{}', True, False),
    ('{"seat":"worker"}', True, False), ('{"seat":"other"}', True, True),
    ('{"seat":"worker"}', False, True), ('{', False, True)])
def test_only_a_held_slot_with_an_owner_note_counts(running, idle_crew, note, locked, allowed):
    with (idle_crew / check_capacity.NAMES[-1]).open('w') as slot:
        if locked:
            fcntl.flock(slot, fcntl.LOCK_EX)
        slot.write(note)
        slot.flush()
        running.svc.failover()
    assert len(running.launches) == int(allowed)


@pytest.mark.parametrize('case', ['test tool', 'unknown', 'unreadable', 'changed', 'wrong start'])
def test_every_descendant_must_be_classified_and_stable(running, idle_crew, monkeypatch, case):
    launch = running.seat.launched()
    table = {101: (1, '1'), 102: (101, '2'), 103: (102, '3')}
    if case == 'wrong start':
        table[101] = (1, '9')
    if case == 'unreadable':
        table = None
    second = {101: (1, '1')} if case == 'changed' else table
    readings = iter((table, second))
    monkeypatch.setattr(process_tree, 'observe', lambda: next(readings))
    child = {'test tool': b'python3\0-I\0tests/testrun.py\0run\0', 'unknown': b'unclassified\0'}
    monkeypatch.setattr(spent_work, '_command', lambda pid: child.get(case, b'codex\0') if pid == 103 else b'codex\0')
    assert not spent_work.clear(running.seat, launch)


@pytest.mark.parametrize('case', ['slot', 'input', 'destination', 'reset', 'handoff', 'lost reply'])
def test_final_check_cannot_change_departure_evidence(running, idle_crew, monkeypatch, case):
    r = running
    seat = r.seat
    if case == 'lost reply':
        current_handoff(r)
    move = subscription_choice.at_limit(r.svc, seat, 'second')
    assert move.ready()
    final = seat._final_down_binding
    checked = []
    with (idle_crew / check_capacity.NAMES[0]).open('w') as slot:
        def change(launch):
            checked.append(launch)
            if case == 'slot':
                fcntl.flock(slot, fcntl.LOCK_EX)
                json.dump({'seat': seat.name}, slot)
                slot.flush()
            elif case == 'input':
                monkeypatch.setattr(CodexHarness, 'screen', lambda *a: Screen('', 'draft', working=False))
            elif case == 'destination':
                usage(r.svc, 'second', 1.0)
            elif case == 'reset':
                usage(r.svc, 'first', 0.0)
            elif case == 'handoff':
                monkeypatch.setattr(subscription_break, 'current', lambda *a, **kw: 'new reply')
            else:
                monkeypatch.setattr(subscription_break, 'current', lambda *a, **kw: None)
            return final(launch)

        monkeypatch.setattr(seat, '_final_down_binding', change)
        move.apply()
    assert checked == [seat.launched()] and not r.launches
    assert seat.pool.name == 'first' and not seat._retirement_attempted


@pytest.mark.parametrize('changed', [True, False])
def test_measured_dialog_pins_the_same_break_without_a_new_turn(route, idle_crew, monkeypatch, changed):
    r = route
    if changed:
        final = r.seat._final_down_binding

        def changed_tree(launch):
            monkeypatch.setattr(process_tree, 'observe', lambda: None)
            return final(launch)

        monkeypatch.setattr(r.seat, '_final_down_binding', changed_tree)
    r.svc.failover()
    if changed:
        unmoved(r)
        assert not r.seat._retirement_attempted
    else:
        r.svc.failover()
        moved(r)
        assert len(r.launches) == 1
        assert pool_plan.read(r.seat).departure == dict(home='grok', away='codex', reason='limit')
        assert any(subscription_break.SPENT in m.body for m in r.svc.store.for_seat('worker'))


@pytest.mark.parametrize('how', ['restart', 'fresh'])
@pytest.mark.usefixtures('program_at_rest')
def test_restart_that_finds_a_limit_uses_the_same_departure(running, idle_crew, how):
    r = running
    proof = getattr(r.seat, how)()
    assert len(r.launches) == 1 and r.seat.pool.name == 'second'
    assert subscription_break.SPENT in proof and r.seat.launched().resume is None
    assert pool_plan.read(r.seat).departure == dict(home='codex', away='claude', reason='limit')


@pytest.mark.parametrize('case', ['matching', 'digest', 'record', 'unanswered', 'turn', 'lost'])
def test_old_reply_needs_an_expired_match_and_a_later_complete_turn(running, idle_crew, monkeypatch, case):
    from quarterdeck import delivery_hold
    r = running
    reply = current_handoff(r)
    r.source.begin('subsequent input', r.seat.spec.model, 'high')
    r.source.end('complete')
    r.svc.failover()
    assert not r.launches
    held = delivery_hold.end(r.svc.runtime, r.seat.name, 'expired', handoff=reply.id)
    assert held
    newer = r.svc.store.new('order', 'worker', 'worker', 'unrelated assignment')
    if case == 'digest':
        delivery_hold.save(r.svc.runtime, r.seat.name, dict(held, digest='changed'))
    elif case == 'record':
        delivery_hold.save(r.svc.runtime, r.seat.name, dict(held, turn=dict(held['turn'], file=[123, 456])))
    elif case == 'unanswered':
        r.svc.store.new('order', 'issuer', 'worker', 'another request', subject=handoff_refresh.SUBJECT)
    elif case == 'turn':
        state, turns = r.seat.harness.read(r.seat.record())
        monkeypatch.setattr(CodexHarness, 'read', lambda *a: (state, turns[:-1]))
    elif case == 'lost':
        monkeypatch.setattr(delivery_hold, 'load', lambda *a: None)
    r.svc.failover()
    if case != 'matching':
        assert not r.launches and r.seat.pool.name == 'first'
        return
    assert len(r.launches) == 1
    opening = r.launches[0][-1]
    assert reply.body in opening and newer.body not in opening and newer.id in opening
    assert any(subscription_break.SPENT in m.body for m in r.svc.store.for_seat('worker'))
