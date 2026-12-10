"""A crew seat whose provider refused its conversation starts fresh once, without the refused message.

Synthetic records and invented messages only. The relaunch itself is the ordinary lifecycle, replaced
here by a stand-in that takes the launch's first message exactly as ``Seat.first_message`` builds it.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest

from quarterdeck import post, provenance, refusal, relaunch_intent, service, ship_locks, shutdown, turn_failure, watch
from quarterdeck.seat import Seat
from quarterdeck.ship import ShipError
from quarterdeck.tmux import TmuxError
from tests.unit.refusal_ship import OTHER, REFUSED, World
from tests.unit.thread_reading import index_rows, thread_text
from .resting_attempts import UNSETTLED, save_attempt, settle


@pytest.fixture
def world(tmp_path, monkeypatch):
    built = World(tmp_path)
    built.fresh = []

    def fresh(seat):
        first, carried = seat.first_message()
        built.fresh.append((seat.name, first, [m.id for m in carried]))
        built.launch(seat.name)
        return f'{seat.name} fresh (stand-in)'
    monkeypatch.setattr(Seat, 'fresh', fresh)
    yield built
    built.svc.ledger.close()


def notices(world, to=None):
    return [m for m in world.svc.store.all() if m.sender == post.SHIP and (to is None or m.to == to)]


def test_a_refused_seat_starts_fresh_once_without_the_refused_message_and_its_sender_is_told(world):  # law: context-is-cache
    world.launch('worker')
    other = world.order('worker', 'An earlier invented order that stays open.', sender='sentry')
    refused = world.order('worker', 'The invented order the provider refused.')
    world.refuse('worker', refused)
    world.svc.refusals()
    assert len(world.fresh) == 1
    name, first, carried = world.fresh[0]
    assert carried == [other.id], 'every other open message is carried'
    assert other.id in first and f'qd thread {other.id}' in first, 'indexed, its body one command away'
    assert other.body in thread_text(world.svc.store, other.id, 'worker'), 'in full'
    assert refused.body not in first
    [row] = [row for row in index_rows(first) if refused.id in row['withheld']]
    assert row['notice'] == refusal.WITHHELD and row['subject'] is None, 'named, never retyped'
    assert refused.body not in thread_text(world.svc.store, refused.id, 'worker')
    told = notices(world, 'tester')
    assert len(told) == 1 and told[0].re == refused.id and told[0].kind == 'report'
    assert refused.body not in told[0].body and 'refused' in told[0].body
    assert world.svc.store.is_open(refused), 'the order stays open; nothing is closed or relabelled delivered'
    events = refusal.load(world.svc.runtime, 'worker')
    assert [e['stage'] for e in events] == ['launched']
    assert events[0]['quarantined'] == [{'message': refused.id, 'sender': 'tester', 'kind': 'order'}]
    world.svc.refusals()
    world.svc.refusals()
    assert len(world.fresh) == 1 and len(notices(world, 'tester')) == 1, 'once'


def test_the_refused_message_is_never_typed_again_by_a_tick_a_launch_or_a_resend(world):  # law: one-door
    world.launch('worker')
    refused = world.order('worker', 'The invented order the provider refused.')
    world.refuse('worker', refused)
    world.svc.refusals()
    assert refused.id in refusal.excluded(world.svc.runtime, 'worker')
    assert refused.id not in {m.id for m in world.svc.attempts.undelivered(world.svc.store, 'worker')}
    first, carried = world.seat('worker').first_message()
    assert refused.id not in {m.id for m in carried} and refused.body not in first
    answer = world.svc.answer({'kind': 'resend', 'message': refused.id})
    assert 'not typed again' in answer


@pytest.mark.parametrize('case', ['two-messages', 'unmatched-input', 'no-input'])
def test_an_ambiguous_refused_input_is_held_and_shown_never_guessed(world, case):
    seat = world.launch('worker')
    world.refused_before('worker')
    world.event('worker', {'type': 'task_started'})
    if case == 'two-messages':
        world.typed('worker', world.order('worker', 'First invented.'), world.order('worker', 'Second invented.'))
    elif case == 'unmatched-input':
        world.human_input('worker', 'Something no door typed.')
    world.event('worker', {'type': 'task_complete', 'error': REFUSED, 'last_agent_message': None})
    world.svc.refusals()
    assert world.fresh == [] and notices(world) == []
    events = refusal.load(world.svc.runtime, 'worker')
    assert [e['stage'] for e in events] == ['held'] and events[0]['quarantined'] == [], 'nothing quarantined on a guess'
    assert refusal.excluded(world.svc.runtime, 'worker') == frozenset()
    reason = turn_failure.obstruction(seat)
    assert 'held:' in reason and 'not identified and must be kept out by hand before any qd fresh worker' in reason
    assert 'inspect, then qd fresh' not in reason, 'no unqualified cue to start it fresh by hand'
    world.svc.refusals()
    assert world.fresh == [], 'a held refusal is not retried by itself'


def test_a_fresh_conversation_refused_again_before_a_normal_turn_is_held_not_started_fresh_twice(world):
    world.launch('worker')
    world.refuse('worker', world.order('worker', 'First invented refused order.'))
    world.svc.refusals()
    assert len(world.fresh) == 1
    second = world.order('worker', 'Second invented refused order.')
    world.refuse('worker', second)
    world.svc.refusals()
    assert len(world.fresh) == 1
    held = refusal.load(world.svc.runtime, 'worker')[-1]
    assert held['stage'] == 'held' and [q['message'] for q in held['quarantined']] == [second.id]
    assert second.id in refusal.excluded(world.svc.runtime, 'worker') and len(notices(world, 'tester')) == 2
    assert 'not started fresh twice' in turn_failure.obstruction(world.seat('worker'))


def test_after_a_normal_turn_a_new_refusal_is_its_own_event(world):
    world.launch('worker')
    world.refuse('worker', world.order('worker', 'First invented refused order.'))
    world.svc.refusals()
    world.turn('worker', world.order('worker', kind='answer'), last='done')
    world.refuse('worker', world.order('worker', 'Later invented refused order.'))
    world.svc.refusals()
    assert len(world.fresh) == 2


@pytest.mark.parametrize('seat_name,error', [('worker', OTHER), ('aide', REFUSED)], ids=['other-error', 'human-session'])
def test_no_automatic_fresh_for_another_error_or_a_human_session(world, seat_name, error):
    world.launch(seat_name)
    world.turn(seat_name, world.order(seat_name), error=error)
    world.svc.refusals()
    assert world.fresh == [] and refusal.load(world.svc.runtime, seat_name) == []


def test_an_open_turn_or_queued_input_waits(world):
    world.launch('worker')
    world.refuse('worker', world.order('worker'))
    world.event('worker', {'type': 'task_started'})
    world.svc.refusals()
    assert world.fresh == [] and refusal.load(world.svc.runtime, 'worker') == []


def test_a_claim_survives_a_crash_and_is_adopted_or_held_never_repeated(world, monkeypatch):
    world.launch('worker')
    refused = world.order('worker', 'The invented order the provider refused.')
    world.refuse('worker', refused)
    monkeypatch.setattr(Seat, 'fresh', lambda seat: (_ for _ in ()).throw(RuntimeError('synthetic service death')))
    with pytest.raises(RuntimeError):
        world.svc.refusals()  # the service dies mid-relaunch, after its durable claim
    events = refusal.load(world.svc.runtime, 'worker')
    assert [e['stage'] for e in events] == ['claimed'] and len(notices(world, 'tester')) == 1
    world.launch('worker')  # someone else's explicit fresh happened meanwhile
    world.svc.refusals()
    assert [e['stage'] for e in refusal.load(world.svc.runtime, 'worker')] == ['launched']
    assert len(notices(world, 'tester')) == 1, 'the fixed notice is published once'


def test_a_failed_relaunch_is_held_once_shown_and_never_retried(world, monkeypatch):
    world.launch('worker')
    refused = world.order('worker', 'The invented order the provider refused.')
    world.refuse('worker', refused)
    tried = []

    def failing(seat):
        tried.append(seat.name)
        raise ShipError('synthetic lifecycle refusal')
    monkeypatch.setattr(Seat, 'fresh', failing)

    def failures():
        lines = world.svc.log_path.read_text().splitlines() if world.svc.log_path.exists() else []
        return [line for line in lines if '"step": "refusals"' in line]
    world.svc.refusals()
    events = refusal.load(world.svc.runtime, 'worker')
    assert tried == ['worker'] and len(failures()) == 1
    assert [e['stage'] for e in events] == ['held'] and 'synthetic lifecycle refusal' in events[0]['reason']
    assert refusal.excluded(world.svc.runtime, 'worker') == {refused.id}, 'the quarantine stands'
    assert len(notices(world, 'tester')) == 1, 'the sender was told once'
    reason = turn_failure.obstruction(world.seat('worker'))
    assert 'held:' in reason and 'inspect, then qd fresh worker' in reason
    world.svc.refusals()
    world.svc.refusals()
    assert tried == ['worker'] and len(failures()) == 1, 'no retry and no second log on later ticks'
    assert refusal.load(world.svc.runtime, 'worker') == events and len(notices(world, 'tester')) == 1


@pytest.fixture
def refusal_hold(world, monkeypatch):
    seat = world.launch('worker')
    old = seat.launched()
    provenance.remember_launch(seat.trusted, seat.record(), old)
    refused = world.order(seat.name)
    world.refuse(seat.name, refused)

    def failing(seat):
        raise ShipError('synthetic lifecycle refusal')

    monkeypatch.setattr(Seat, 'fresh', failing)
    world.svc.refusals()
    [event] = refusal.load(world.svc.runtime, seat.name)
    assert event['stage'] == 'held'
    return seat, old, refused, event


def later_launch(world):
    seat = world.launch('worker')
    provenance.remember_launch(seat.trusted, seat.record(), seat.launched())
    return seat


def ended_pid(pid, signal):
    assert signal == 0
    raise ProcessLookupError


def test_earlier_refusal_settles_once_and_normal_selection_proceeds(world, refusal_hold, monkeypatch):
    _, old, refused, event = refusal_hold
    seat = later_launch(world)
    world.turn(seat.name, world.order(seat.name), last='Completed on the later launch.')
    declaration = replace(seat.declaration, pools=('test', 'other'))
    seat.spec = declaration
    world.svc.ship.pools['other'] = replace(seat.pool, name='other')
    sent = notices(world, 'tester')

    def choose(member, pool, *, ready):
        assert member is seat and pool == 'other' and callable(ready)
        return 'selection passed the refusal check'

    monkeypatch.setattr(world.svc, 'select', choose)
    assert 'its refusal hold' in world.svc.select_request(seat, 'other', {})

    calls = []

    def ended(pid, signal):
        assert pid == old.pid and signal == 0
        calls.append(pid)
        with pytest.raises(ship_locks.Busy):
            refusal.step(world.svc, seat)  # a concurrent writer cannot use the same journal snapshot
        raise ProcessLookupError

    monkeypatch.setattr(refusal, 'os', SimpleNamespace(kill=ended))
    refusal.step(world.svc, seat)
    runtime = world.svc.runtime
    prior, settlement = refusal.load(runtime, seat.name)
    assert prior == event
    assert settlement['stage'] == refusal.SETTLED and settlement['launch'] == event['launch']
    assert settlement['record'] == event['record'] and settlement['turn'] == event['turn']
    later = settlement['later']
    assert (later['at'], later['record']) == (seat.launched().at, str(seat.lookup_record()))
    assert refusal.excluded(runtime, seat.name) == {refused.id}
    assert refusal.told(runtime, seat.name) == {refused.id}
    assert notices(world, 'tester') == sent
    assert world.svc.select_request(seat, 'other', {}) == 'selection passed the refusal check'

    refusal.step(world.svc, seat)
    assert refusal.load(runtime, seat.name) == [prior, settlement] and calls == [old.pid]


@pytest.mark.parametrize('case', ['current', 'active-prior', 'unjoined', 'ambiguous', 'open', 'aborted', 'failed',
                                  'partial', 'record-missing', 'wrong-turn', 'unlinked', 'undated-end', 'foreign-root'])
def test_unproved_refusal_settlement_keeps_the_hold(world, refusal_hold, monkeypatch, case):
    seat, _, _, event = refusal_hold
    if case == 'unjoined':
        monkeypatch.setattr(provenance, 'remember_launch', lambda *args: None)
    if case != 'current':
        seat = later_launch(world)
    if case == 'ambiguous':
        provenance.remember_launch(seat.trusted, seat.home / 'another.jsonl', seat.launched())
    if case in ('open', 'aborted'):
        world.event(seat.name, {'type': 'task_started', 'turn_id': 'synthetic-aborted'})
        if case == 'aborted':
            world.event(seat.name, {'type': 'turn_aborted', 'turn_id': 'synthetic-aborted'})
    else:
        world.turn(seat.name, world.order(seat.name), error=OTHER if case == 'failed' else None, last='Complete.')
    if case == 'partial':
        record = seat.lookup_record()
        before, completion = record.read_bytes().rstrip(b'\n').rsplit(b'\n', 1)
        record.write_bytes(before + b'\n')
        assert seat.harness.state(record).turn_open is True
        with record.open('ab') as stream:
            stream.write(completion)
    elif case == 'record-missing':
        seat.lookup_record().unlink()
    elif case in ('wrong-turn', 'unlinked', 'undated-end', 'foreign-root'):
        completion = world.rows[seat.name][-1]
        if case == 'wrong-turn':
            completion['payload']['turn_id'] = 'synthetic-unrelated'
        elif case == 'unlinked':
            del completion['payload']['turn_id']
        elif case == 'undated-end':
            del completion['timestamp']
        else:
            completion['payload']['root_turn_id'] = 'synthetic-unrelated'
        world._flush(seat.name)

    if case == 'partial':
        state, turns = seat.harness.read(record)
        [completed] = state.completed_turns
        assert turns == [completed] and completed.timed
        assert completed.end_reason is None and completed.successful is None
    probe = (lambda pid, signal: None) if case == 'active-prior' else ended_pid
    monkeypatch.setattr(refusal, 'os', SimpleNamespace(kill=probe))
    refusal.step(world.svc, seat)
    assert relaunch_intent.hold(seat) == 'its refusal hold'
    assert refusal.load(world.svc.runtime, seat.name) == [event]
    if case == 'partial':
        with record.open('ab') as stream:
            stream.write(b'\n')
        refusal.step(world.svc, seat)
        assert relaunch_intent.hold(seat) is None


def test_a_resumed_records_earlier_turn_cannot_settle_the_hold(world, refusal_hold, monkeypatch):
    old_seat, _, _, hold = refusal_hold
    world.turn(old_seat.name, world.order(old_seat.name), last='Completed on the old launch.')
    old_record, old_rows = old_seat.lookup_record(), world.rows[old_seat.name]
    seat = world.launch(old_seat.name)
    (seat.trusted / 'record').write_text(str(old_record))
    world.rows[seat.name] = old_rows
    provenance.remember_launch(seat.trusted, old_record, seat.launched())
    monkeypatch.setattr(refusal, 'os', SimpleNamespace(kill=ended_pid))

    refusal.step(world.svc, seat)
    assert refusal.load(world.svc.runtime, seat.name) == [hold]

    world.turn(seat.name, world.order(seat.name), last='Completed on the later launch.')
    refusal.step(world.svc, seat)
    prior, settlement = refusal.load(world.svc.runtime, seat.name)
    assert prior == hold and settlement['stage'] == refusal.SETTLED


def test_unrelated_unknown_tool_does_not_hide_a_proved_completion(world, refusal_hold, monkeypatch):
    seat = later_launch(world)
    world.turn(seat.name, world.order(seat.name), last='Completed normally.')
    world.event(seat.name, {'type': 'item_completed', 'item': {'type': 'UnknownTool'}})
    assert seat.harness.state(seat.lookup_record()).pending_tools is None
    monkeypatch.setattr(refusal, 'os', SimpleNamespace(kill=ended_pid))

    refusal.step(world.svc, seat)
    prior, settlement = refusal.load(world.svc.runtime, seat.name)
    assert prior == refusal_hold[-1] and settlement['stage'] == refusal.SETTLED


@pytest.mark.parametrize('case', ['joined', 'not-yet-joined', 'overlap', 'current-hold'])
def test_earlier_later_launch_can_supply_a_bounded_completion(world, refusal_hold, monkeypatch, case):
    earlier = later_launch(world)
    world.turn(earlier.name, world.order(earlier.name), last='Completed on the intermediate launch.')
    earlier_at, earlier_record, earlier_rows = earlier.launched().at, earlier.lookup_record(), world.rows[earlier.name]
    if case == 'not-yet-joined':
        newest = world.launch(earlier.name)
    else:
        newest = later_launch(world)
    newest_at = newest.launched().at
    runtime = world.svc.runtime
    old_hold = refusal_hold[-1]
    if case == 'overlap':
        earlier_rows[-1]['timestamp'] = newest_at  # this end cannot belong to the earlier interval
        world.rows[earlier.name] = earlier_rows
        world._flush(earlier.name, earlier_record)
    if case == 'current-hold':
        current_hold = dict(old_hold, launch=refusal.launch_key(newest), record=str(newest.lookup_record()),
                            turn=None, quarantined=[], notices=[])
        refusal.save(runtime, newest.name, [old_hold, current_hold])
    monkeypatch.setattr(refusal, 'os', SimpleNamespace(kill=ended_pid))

    refusal.step(world.svc, newest)
    events = refusal.load(runtime, newest.name)
    assert events[0] == old_hold
    if case == 'overlap':
        assert events == [old_hold] and relaunch_intent.hold(newest) == 'its refusal hold'
    else:
        witness = events[-1]['later']
        assert (witness['at'], witness['before']) == (earlier_at, newest_at)
        if case == 'current-hold':
            assert events[1] == current_hold and relaunch_intent.hold(newest) == 'its refusal hold'
        else:
            assert relaunch_intent.hold(newest) is None


def test_stopped_seat_settles_from_its_retained_join(world, refusal_hold, monkeypatch):
    seat = later_launch(world)
    world.turn(seat.name, world.order(seat.name), last='Completed before the seat stopped.')
    world.panes.pop(seat.launched().pane)
    (seat.trusted / 'launch.json').unlink()
    monkeypatch.setattr(refusal, 'os', SimpleNamespace(kill=ended_pid))

    refusal.step(world.svc, seat)
    assert relaunch_intent.hold(seat) is None
    prior, settlement = refusal.load(world.svc.runtime, seat.name)
    assert prior == refusal_hold[-1] and settlement['stage'] == refusal.SETTLED


def test_unreadable_journal_is_held_by_normal_selection(world, refusal_hold):
    seat, _, _, _ = refusal_hold
    journal = refusal.path(world.svc.runtime, seat.name)
    journal.write_bytes(b'\xff')
    world.svc.refusals()
    assert relaunch_intent.hold(seat) == 'refusal journal unreadable (JournalError)'
    assert journal.read_bytes() == b'\xff'


@pytest.fixture
def claimed_fresh(world, monkeypatch):
    seat = world.launch('worker')
    refused = world.order(seat.name)
    notice = world.svc.store.prepare('report', post.SHIP, refused.sender, '', re=refused.id)
    launch = refusal.launch_key(seat)
    refusal.save(world.svc.runtime, seat.name, [{
        'launch': launch, 'turn': launch['at'], 'code': None, 'stage': 'claimed', 'reason': None,
        'quarantined': [{'message': refused.id, 'sender': refused.sender, 'kind': refused.kind}],
        'notices': [{'message': refused.id, 'id': notice.id, 'at': notice.at.isoformat()}],
    }])
    failure = SimpleNamespace(kind=refusal.REFUSAL, at=datetime.fromisoformat(launch['at']))
    monkeypatch.setattr(refusal, 'current', lambda member: failure if member.name == seat.name else None)
    return seat, refused, notice


@pytest.mark.parametrize(('error_type', 'cause'), [(OSError, 'filesystem error'), (TmuxError, 'tmux error')])
@pytest.mark.parametrize('uncertain', [False, True])
def test_refusal_fresh_lifecycle_failure_keeps_its_hold(world, claimed_fresh, monkeypatch, error_type, cause, uncertain):
    seat, refused, notice = claimed_fresh
    runtime = world.svc.runtime
    controller = shutdown.Stop(runtime)
    controller.owner = {'pid': 101, 'start': 'synthetic service start'}
    monkeypatch.setattr(shutdown, '_controller', controller)
    attempts = []

    def failing(seat):
        attempts.append(seat.name)
        if uncertain:
            relaunch_intent.record_destination(seat, False)
        raise error_type('synthetic adapter detail')

    monkeypatch.setattr(Seat, 'fresh', failing)
    original_launch = seat.launched()
    for _ in range(4):
        world.svc.refusals()
    assert attempts == [seat.name] and seat.launched() == original_launch
    [event] = refusal.load(runtime, seat.name)
    reason = f'the automatic fresh start failed ({cause})'
    assert (event['stage'], event['reason']) == ('held', reason)
    assert f'held: {reason};' in refusal.state_note(seat)
    assert refusal.excluded(runtime, seat.name) == {refused.id}
    assert [m.id for m in notices(world, refused.sender)] == [notice.id]
    assert watch.service_holds(runtime) == []
    intent_path = relaunch_intent.path(runtime, seat.name)
    if uncertain:
        intent = relaunch_intent.read(runtime, intent_path.name, {seat.name})
        assert (intent['kind'], intent['phase'], intent['error']) == (
            'refusal', relaunch_intent.FAILED, relaunch_intent.AUTOMATIC_OUTCOME_UNKNOWN,
        )
        assert intent['destination'] == {'pool': seat.pool.name, 'harness': seat.harness.name}
    else:
        assert not intent_path.exists()


def test_refusal_fresh_lifecycle_failure_is_paced_when_its_hold_cannot_be_saved(world, claimed_fresh, monkeypatch):
    seat, _, _ = claimed_fresh
    runtime = world.svc.runtime
    attempts = []
    clock = [100.0]
    monkeypatch.setattr(service, 'time', SimpleNamespace(monotonic=lambda: clock[0]))

    def failing(seat):
        attempts.append(seat.name)
        raise OSError('synthetic launch failure')

    save = refusal.save

    def unavailable(runtime, name, events):
        raise OSError('synthetic write failure')

    monkeypatch.setattr(Seat, 'fresh', failing)
    monkeypatch.setattr(refusal, 'save', unavailable)
    for _ in range(4):
        world.svc.refusals()
    assert attempts == [seat.name]
    assert refusal.load(runtime, seat.name)[0]['stage'] == 'claimed'
    assert watch.service_holds(runtime) == [
        'worker: refusal fresh start held: could not finish (OSError); retry delayed']

    monkeypatch.setattr(refusal, 'save', save)
    clock[0] += service.RELAUNCH_RETRY
    for _ in range(4):
        world.svc.refusals()
    assert attempts == [seat.name, seat.name]
    assert refusal.load(runtime, seat.name)[0]['stage'] == 'held'
    assert watch.service_holds(runtime) == []


def test_an_unreadable_journal_holds_every_launch(world):
    seat = world.launch('worker')
    refusal.path(world.svc.runtime, 'worker').write_text('{not json')
    with pytest.raises(ShipError, match='refusal journal unreadable'):
        seat.first_message()
    world.refuse('worker', world.order('worker'))
    world.svc.refusals()
    assert world.fresh == []
    assert 'no automatic fresh' in turn_failure.obstruction(seat)


def test_the_inbox_shows_the_refused_message_as_a_notice_and_the_store_keeps_its_text(world):  # law: context-is-cache
    world.launch('worker')
    refused = world.order('worker', 'The invented order the provider refused.')
    kept = world.order('worker', 'Another invented order, shown whole.')
    world.refuse('worker', refused)
    world.svc.refusals()
    text = post.inbox_text(world.svc.store, 'worker')
    assert refused.body not in text and refusal.WITHHELD in text and refused.short in text
    assert kept.body in text
    reading = post.inbox_reading(world.svc.store, 'worker')
    assert [m.body for m in reading['open'] if m.id == refused.id] == [refusal.WITHHELD], 'the JSON reading too'
    assert world.svc.store.get(refused.id).body == refused.body, 'the post itself is unchanged'


def test_an_unknown_tool_set_holds_only_the_fresh_start_and_still_quarantines_and_tells(world, monkeypatch):  # law: context-is-cache
    world.launch('worker')
    other = world.order('worker', 'An earlier invented order that stays open.', sender='sentry')
    refused = world.order('worker', 'The invented order the provider refused.')
    world.refused_before('worker')
    world.event('worker', {'type': 'task_started'})
    world.typed('worker', refused)
    world.item('worker', {'type': 'future_execution_item'})
    world.event('worker', {'type': 'task_complete', 'error': REFUSED, 'last_agent_message': None})
    publish = refusal._publish

    def dies(store, message):
        raise RuntimeError('synthetic service death after the durable hold')
    monkeypatch.setattr(refusal, '_publish', dies)
    with pytest.raises(RuntimeError):
        world.svc.refusals()
    events = refusal.load(world.svc.runtime, 'worker')
    assert [e['stage'] for e in events] == ['held'] and 'tool set is unknown' in events[0]['reason']
    assert events[0]['quarantined'] == [{'message': refused.id, 'sender': 'tester', 'kind': 'order'}]
    assert refusal.excluded(world.svc.runtime, 'worker') == {refused.id} and notices(world) == []
    monkeypatch.setattr(refusal, '_publish', publish)
    for _ in range(3):
        world.svc.refusals()
    assert world.fresh == [] and refusal.load(world.svc.runtime, 'worker') == events
    told = notices(world, 'tester')
    assert len(told) == 1 and told[0].re == refused.id and refused.body not in told[0].body, 'one notice, completed after the crash'
    reason = turn_failure.obstruction(world.seat('worker'))
    assert 'withheld; inspect, then qd fresh worker' in reason
    first, carried = world.seat('worker').first_message()  # a person's qd fresh
    assert [m.id for m in carried] == [other.id] and other.id in first and f'qd thread {other.id}' in first
    assert other.body in thread_text(world.svc.store, other.id, 'worker')
    assert refused.body not in first
    [row] = [row for row in index_rows(first) if refused.id in row['withheld']]
    assert row['notice'] == refusal.WITHHELD and row['subject'] is None, 'named, never retyped'
    assert refused.body not in thread_text(world.svc.store, refused.id, 'worker')
    assert world.svc.store.is_open(refused) and world.svc.store.get(refused.id).body == refused.body


def test_a_held_refusal_survives_a_later_change_of_its_notices_words(world, monkeypatch):
    """A notice already published is recognized by its id; republication never rebuilds its text."""
    world.launch('worker')
    refused = world.order('worker', 'The invented order the provider refused.')
    world.refuse('worker', refused)
    monkeypatch.setattr(Seat, 'fresh', lambda seat: (_ for _ in ()).throw(ShipError('synthetic relaunch failure')))
    world.svc.refusals()
    events = refusal.load(world.svc.runtime, 'worker')
    assert [e['stage'] for e in events] == ['held'] and len(notices(world, 'tester')) == 1
    published = notices(world, 'tester')[0]
    original = refusal.notice
    monkeypatch.setattr(refusal, 'notice', lambda event, entry, seat: post.Message(
        *[getattr(original(event, entry, seat), f) for f in ('id', 'kind', 'sender', 'to', 'at')],
        'Synthetic reworded notice text, as a later version might write it.', re=entry['message']))
    logged = []
    monkeypatch.setattr(world.svc, 'log', lambda *args, **kwargs: logged.append((args, kwargs)))
    for _ in range(3):
        world.svc.refusals()
    assert not any(kwargs.get('step') == 'refusals' for _, kwargs in logged), 'no conflict, on any tick'
    assert notices(world, 'tester') == [published], 'the published notice stands, unrebuilt, and is not doubled'


def test_one_seats_refusal_failure_never_stops_the_next_seat_and_is_logged_once(world, monkeypatch):
    seen, logged = [], []
    original = refusal.step

    def step(service, seat):
        seen.append(seat.name)
        if seat.name == 'worker':
            raise ShipError('synthetic notice conflict')
        return original(service, seat)
    monkeypatch.setattr(refusal, 'step', step)
    monkeypatch.setattr(world.svc, 'log', lambda *args, **kwargs: logged.append(kwargs))
    for _ in range(3):
        world.svc.refusals()
    assert seen.count('tester') == 3, 'the seats after it still ran, every tick'
    errors = [entry for entry in logged if entry.get('step') == 'refusals' and entry.get('seat') == 'worker']
    assert len(errors) == 1 and 'synthetic notice conflict' in errors[0]['error'], 'logged once while it stands'


OTHER_SHIP = '''[ship]
name = "other"
operator = "operator"
[pools.test]
provider = "codex"
[sessions.crew]
title = "Crew"
[seats.lead]
session = "crew"
role = "worker"
harness = "codex"
pool = "test"
'''


@pytest.fixture
def fleet_world(tmp_path, monkeypatch):
    """The refusal world as one ship of a fleet: ships/synthetic, beside ships/other with its seat 'lead'."""
    here = tmp_path / 'ships' / 'synthetic'
    here.mkdir(parents=True)
    (tmp_path / 'ships' / 'other').mkdir()
    (tmp_path / 'ships' / 'other' / 'ship.toml').write_text(OTHER_SHIP)
    built = World(here)
    built.fresh = []

    def fresh(seat):
        first, carried = seat.first_message()
        built.fresh.append((seat.name, first, [m.id for m in carried]))
        built.launch(seat.name)
        return f'{seat.name} fresh (stand-in)'
    monkeypatch.setattr(Seat, 'fresh', fresh)
    yield built
    built.svc.ledger.close()


def test_a_refused_message_from_another_ships_seat_is_told_through_the_fleet_post(fleet_world):  # law: post-is-files
    from quarterdeck import fleet_post as fleet, ship as shipmod
    world = fleet_world
    world.launch('worker')
    other = shipmod.load(world.svc.ship.folder.parent / 'other')
    sent = post.Store(other.runtime).new('order', 'lead', 'worker@synthetic',
                                         'An invented order from another ship that the provider refused.')
    fleet.run(other, post.Store(other.runtime))  # filed on other, carried by the fleet post
    fleet.run(world.svc.ship, world.svc.store)
    [refused] = [m for m in world.svc.store.all() if m.body == sent.body]  # an imported id names its ship
    assert refused.sender == 'lead@other' and refused.to == 'worker'
    world.refuse('worker', refused)
    world.svc.refusals()
    [told] = notices(world, 'lead@other')
    assert told.re == refused.id and told.kind == 'report' and refused.body not in told.body
    events = refusal.load(world.svc.runtime, 'worker')
    assert [n['message'] for n in events[0]['notices']] == [refused.id], 'the event holds the notice it made'
    assert refusal.told(world.svc.runtime, 'worker') == {refused.id}
    [row] = [row for row in index_rows(world.fresh[0][1]) if refused.id in row['withheld']]
    assert row['notice'] == refusal.WITHHELD, 'its sender was told, and the stub says so'
    fleet.run(world.svc.ship, world.svc.store)  # the fleet post carries the notice as the same file
    fleet.run(other, post.Store(other.runtime))
    arrived = [m for m in post.Store(other.runtime).all() if m.kind == 'report' and m.sender != 'lead'
               and m.body == told.body]
    assert arrived and arrived[0].re == sent.id and arrived[0].to == 'lead', [(m.re, m.to) for m in arrived]


def test_a_refused_message_from_no_seat_says_its_sender_was_not_told(world):
    world.launch('worker')
    refused = world.order('worker', 'An invented order the ship itself sent, which the provider refused.',
                          sender=post.SHIP)
    world.refuse('worker', refused)
    world.svc.refusals()
    assert notices(world, post.SHIP) == [] and refusal.told(world.svc.runtime, 'worker') == frozenset()
    events = refusal.load(world.svc.runtime, 'worker')
    assert events[0]['notices'] == [] and [q['message'] for q in events[0]['quarantined']] == [refused.id]
    [row] = [row for row in index_rows(world.fresh[0][1]) if refused.id in row['withheld']]
    assert row['notice'] == refusal.NOT_TOLD, 'the stub never claims a notice the event does not hold'
    text = post.inbox_text(world.svc.store, 'worker')
    assert refusal.NOT_TOLD in text and refusal.WITHHELD not in text and refused.body not in text


def test_a_seats_refused_message_with_no_notice_held_says_plainly_it_was_not_told(world):
    """A seat of this ship whose refused message has no notice in its event (a journal written so by hand): the stub
    says only that its sender was not told, never that it is not a seat."""
    world.launch('worker')
    refused = world.order('worker', 'An invented order from a seat, refused, with no notice held.')
    refusal.save(world.svc.runtime, 'worker', [{'stage': 'held', 'launch': {}, 'turn': None, 'notices': [],
                                                 'quarantined': [{'message': refused.id}]}])
    text = post.inbox_text(world.svc.store, 'worker')
    assert refusal.UNTOLD in text and refusal.NOT_TOLD not in text and refusal.WITHHELD not in text
    words = refusal.withheld_words
    assert words(False, True) == refusal.UNTOLD and words(False, None) == refusal.UNTOLD
    assert words(False, False) == refusal.NOT_TOLD and words(True, False) == refusal.WITHHELD


def test_the_unsettled_count_counts_every_kind_until_it_reaches_its_addressee(world):
    """As the waiting count reads it: an unsettled message counts until it has reached its addressee, whatever its
    kind; an order since reported on drops out; one that cannot be read stays counted."""
    from quarterdeck import post_reads, watch
    unsettled = sorted(post.UNSETTLED)[0]
    world.launch('worker')
    report = world.svc.store.new('report', 'tester', 'worker', 'An invented report whose delivery was unsettled.')
    attempt = world.svc.attempts.open(report, 'worker', '%1', 1, None)
    world.svc.attempts.close(attempt, unsettled, 'synthetic unsettled')
    assert watch._unsettled(world.svc.store, {report.id: unsettled}) == 1, 'a report not yet delivered counts'
    post_reads.record(world.svc.runtime, 'worker', [report.id])  # the seat read it whole: it has reached the seat
    world.svc.file_drops()  # the service's pass receipts the seat's claim
    assert watch._unsettled(post.Store(world.svc.runtime), {report.id: unsettled}) == 0
    assert watch._unsettled(world.svc.store, {report.id: 'delivered'}) == 0, 'a later delivery settles it'
    order = world.order('worker', 'An invented order whose delivery was left unsettled.')
    latest = {order.id: unsettled}
    assert watch._unsettled(post.Store(world.svc.runtime), latest) == 1
    world.svc.store.new('report', 'worker', 'tester', 'Invented report.', re=order.id)
    assert watch._unsettled(post.Store(world.svc.runtime), latest) == 0, 'reported on: no longer counted'
    assert watch._unsettled(world.svc.store, {'ord-missing-zzzz': unsettled}) == 1, 'unreadable stays'


def test_an_inbox_render_pass_reads_each_journal_once_and_the_ship_at_most_once(world, monkeypatch):
    from quarterdeck import service_inbox, ship as shipmod
    world.launch('worker')
    refused = world.order('worker', 'An invented order the provider refused, with no notice held.')
    refusal.save(world.svc.runtime, 'worker', [{'stage': 'held', 'launch': {}, 'turn': None, 'notices': [],
                                                 'quarantined': [{'message': refused.id}]}])
    for name in world.svc.ship.seats:
        world.svc.store.new('report', 'ship', name, f'An invented report to {name}, so its inbox changes.')
    journals, ships = [], []
    load, load_ship = refusal.load, shipmod.load
    monkeypatch.setattr(refusal, 'load', lambda runtime, seat: journals.append(seat) or load(runtime, seat))
    monkeypatch.setattr(shipmod, 'load', lambda folder: ships.append(folder) or load_ship(folder))
    store = post.Store(world.svc.runtime)
    succeeded, _ = service_inbox.render_pass(world.svc, store)
    assert succeeded
    assert sorted(journals) == sorted(world.svc.ship.seats), 'each seat journal read once in the pass'
    assert len(ships) <= 1, 'the ship read at most once in the pass'
    text = (world.svc.runtime / 'post' / 'inbox' / 'worker.md').read_text()
    assert refusal.UNTOLD in text and refused.body not in text, 'the stub is the same as without the pass context'


@pytest.mark.parametrize('phase', UNSETTLED)
def test_refusal_notifies_but_waits_for_an_intentless_resting_move(world, phase):
    world.launch('worker')
    seat = world.seat('worker')
    refused = world.order('worker', 'Invented work the provider refused.')
    world.refuse('worker', refused)
    _, attempt = save_attempt(seat, phase)
    for _ in range(2):
        world.svc.refusals()
        assert not world.fresh
        [event] = refusal.load(world.svc.runtime, seat.name)
        assert event['stage'] == 'claimed'
        assert refused.id in refusal.excluded(world.svc.runtime, seat.name)
        assert [message.re for message in notices(world, 'tester')] == [refused.id]
    settle(seat, attempt)
    world.svc.refusals()
    assert len(world.fresh) == 1 and len(notices(world, 'tester')) == 1
