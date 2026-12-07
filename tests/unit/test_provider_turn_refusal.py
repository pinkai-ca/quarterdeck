"""A provider that refused one turn has not refused the conversation: the seat stays up in it.

Generated records only, in the forms measured on Claude (shape only): on 7 December a refused turn was followed,
hours later, by a turn the same conversation took normally; on 11 November refused turns came in a row. A first
refused turn withholds the message it took, where it is named, and tells its sender; the seat is neither held nor
started fresh, and its next message goes into the same conversation. A second refusal in a row, with no normally
completed turn between, is the refused conversation and takes the fresh start as before.
"""
from __future__ import annotations

import pytest

from quarterdeck import handoff_refresh, post, refusal, turn_failure, watch
from quarterdeck.door import Door
from quarterdeck.seat import Seat
from tests.unit.refusal_ship import REFUSED, World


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


def turn_words(refused, failure):
    return (f"worker's provider refused the turn that took your order {refused.short} "
            f"(cyber_policy, {failure.at.isoformat()}). worker is still up in its conversation, and its next message "
            f"is the test: a second refusal in a row would start it fresh. The ship will not type your order to worker "
            f"again. It stays open: send a reworded message, or close it.")


def test_a_first_refused_turn_withholds_its_message_tells_its_sender_and_holds_nothing(world):  # law: context-is-cache
    seat = world.launch('worker')
    other = world.order('worker', 'An earlier invented order that stays open.', sender='sentry')
    refused = world.order('worker', 'The invented order whose turn the provider refused.')
    world.turn('worker', refused, error=REFUSED)
    failure = turn_failure.current(seat)
    assert failure.kind == 'provider turn refusal'
    assert 'withholding the refused message' in turn_failure.obstruction(seat), 'held only until it is withheld'
    world.svc.refusals()
    assert world.fresh == [], 'never started fresh for one refused turn'
    [event] = refusal.load(world.svc.runtime, 'worker')
    assert event['stage'] == 'noted' and event['reason'] is None
    assert event['quarantined'] == [{'message': refused.id, 'sender': 'tester', 'kind': 'order'}]
    assert turn_failure.obstruction(seat) is None, 'the conversation goes on'
    assert not handoff_refresh.lifecycle_hold(seat), 'a noted turn never holds a fresh start on a handoff'
    reading = Door(seat)._reading(None)
    assert reading.clears != 'needs a human'
    [told] = notices(world, 'tester')
    assert told.re == refused.id and told.kind == 'report' and told.body == turn_words(refused, failure)
    assert refused.body not in told.body and world.svc.store.is_open(refused)
    assert refused.id in refusal.excluded(world.svc.runtime, 'worker')
    assert other.id in {m.id for m in world.svc.attempts.undelivered(world.svc.store, 'worker')}, 'the next goes in'
    assert watch.activity(seat).state == 'refused turn'
    world.svc.refusals()
    assert len(notices(world, 'tester')) == 1 and len(refusal.load(world.svc.runtime, 'worker')) == 1, 'once'


def test_the_withheld_message_is_never_typed_again_by_a_tick_a_launch_or_a_resend(world):  # law: one-door
    world.launch('worker')
    refused = world.order('worker', 'The invented order whose turn the provider refused.')
    world.turn('worker', refused, error=REFUSED)
    world.svc.refusals()
    assert refused.id not in {m.id for m in world.svc.attempts.undelivered(world.svc.store, 'worker')}
    first, carried = world.seat('worker').first_message()
    assert refused.id not in {m.id for m in carried} and refused.body not in first
    assert 'not typed again' in world.svc.answer({'kind': 'resend', 'message': refused.id})


def test_the_measured_incident_a_refused_turn_of_no_ship_message_withholds_and_holds_nothing(world):
    """7 December: the refused turn took no message the door typed on that launch."""
    seat = world.launch('worker')
    world.order('worker', 'An open invented order.')
    world.event('worker', {'type': 'task_started'})
    world.human_input('worker', 'Something no door typed.')
    world.event('worker', {'type': 'task_complete', 'error': REFUSED, 'last_agent_message': None})
    world.svc.refusals()
    [event] = refusal.load(world.svc.runtime, 'worker')
    assert event['stage'] == 'noted' and event['quarantined'] == [] and 'not one message' in event['reason']
    assert world.fresh == [] and notices(world) == [] and refusal.excluded(world.svc.runtime, 'worker') == frozenset()
    assert turn_failure.obstruction(seat) is None, 'an open order and a refused turn hold nothing'
    world.turn('worker', world.order('worker', kind='answer'), last='done')
    assert turn_failure.current(seat) is None and watch.activity(seat).state == 'idle', 'the conversation took it'


def test_a_second_refusal_in_a_row_is_the_refused_conversation_and_starts_fresh_once(world):
    """11 November: refused again, with no normally completed turn between."""
    seat = world.launch('worker')
    first = world.order('worker', 'The first invented order refused.')
    world.turn('worker', first, error=REFUSED)
    world.svc.refusals()
    second = world.order('worker', 'The second invented order refused.')
    world.turn('worker', second, error=REFUSED)
    assert turn_failure.current(seat).kind == 'provider refusal'
    world.svc.refusals()
    assert len(world.fresh) == 1
    events = refusal.load(world.svc.runtime, 'worker')
    assert [e['stage'] for e in events] == ['noted', 'launched']
    assert [e['stage'] for e in refusal.conversations(events)] == ['launched']
    assert {first.id, second.id} <= refusal.excluded(world.svc.runtime, 'worker'), 'neither typed again'
    _, opening, carried = world.fresh[0]
    assert first.id not in carried and second.id not in carried and first.body not in opening
    told = {m.re: m.body for m in notices(world, 'tester')}
    assert 'still up in its conversation' in told[first.id]
    assert 'refused its conversation' in told[second.id] and 'still up' not in told[second.id]


def test_after_a_normal_turn_a_refused_turn_is_a_first_again(world):
    seat = world.launch('worker')
    world.turn('worker', world.order('worker', 'An invented order refused.'), error=REFUSED)
    world.svc.refusals()
    world.turn('worker', world.order('worker', kind='answer'), last='done')
    world.turn('worker', world.order('worker', 'A later invented order refused.'), error=REFUSED)
    world.svc.refusals()
    assert world.fresh == [] and [e['stage'] for e in refusal.load(world.svc.runtime, 'worker')] == ['noted', 'noted']
    assert turn_failure.obstruction(seat) is None


def test_a_noted_notice_a_crash_left_unpublished_is_published_on_the_next_pass(world, monkeypatch):
    world.launch('worker')
    refused = world.order('worker', 'The invented order whose turn the provider refused.')
    world.turn('worker', refused, error=REFUSED)
    publish = refusal._publish

    def dies(store, message):
        raise RuntimeError('synthetic service death after the durable note')
    monkeypatch.setattr(refusal, '_publish', dies)
    with pytest.raises(RuntimeError):
        world.svc.refusals()
    assert [e['stage'] for e in refusal.load(world.svc.runtime, 'worker')] == ['noted'] and notices(world) == []
    monkeypatch.setattr(refusal, '_publish', publish)
    world.svc.refusals()
    assert [m.re for m in notices(world, 'tester')] == [refused.id] and world.fresh == []


def test_a_persons_seat_takes_the_same_first_versus_second_rule(world):
    seat = world.launch('aide')
    world.turn('aide', world.order('aide', 'Invented private subject matter.'), error=REFUSED)

    def published():
        record = seat.record()
        state, turns = seat.harness.read(record)
        turn_failure.publish(seat, record, state, turns)
        return turn_failure.current(seat)
    assert published().kind == 'provider turn refusal'
    assert turn_failure.obstruction(seat) is None, "a person's seat is never held for one refused turn"
    world.turn('aide', world.order('aide', 'More invented private subject matter.'), error=REFUSED)
    assert published().kind == 'provider refusal'
    assert 'the desk starts it fresh' in turn_failure.obstruction(seat)
    world.svc.refusals()
    assert world.fresh == [] and refusal.load(world.svc.runtime, 'aide') == [], 'its seats stay with the desk'


def test_an_unreadable_journal_holds_the_refused_turn(world):
    seat = world.launch('worker')
    world.turn('worker', world.order('worker'), error=REFUSED)
    refusal.path(world.svc.runtime, 'worker').write_text('not json')
    assert 'cannot be withheld' in turn_failure.obstruction(seat)


def test_a_refused_conversation_the_service_holds_still_holds_the_handoff_fresh_start(world):
    """Two refused turns in a row of input no door typed: the first is noted and holds nothing; the second is the
    refused conversation, held for a person, and its event holds a fresh start on a handoff as before."""
    seat = world.launch('worker')
    world.order('worker', 'An open invented order.')
    stages = []
    for _ in range(2):
        world.event('worker', {'type': 'task_started'})
        world.human_input('worker', 'Something no door typed.')
        world.event('worker', {'type': 'task_complete', 'error': REFUSED, 'last_agent_message': None})
        world.svc.refusals()
        stages.append([e['stage'] for e in refusal.load(world.svc.runtime, 'worker')])
        if len(stages) == 1:
            assert not handoff_refresh.lifecycle_hold(seat), 'the first refused turn holds nothing'
    assert stages == [['noted'], ['noted', 'held']] and world.fresh == []
    assert handoff_refresh.lifecycle_hold(seat) == 'its provider refused this conversation'


def test_the_state_note_never_reads_a_noted_turn_as_a_conversation_claim(world, monkeypatch):
    """Should the same turn later read as the refused conversation, its noted event still keeps the step from
    handling it twice, and the note says what the journal holds: one refused turn, noted, with no fresh start
    claimed."""
    from dataclasses import replace
    seat = world.launch('worker')
    refused = world.order('worker', 'The invented order whose turn the provider refused.')
    world.turn('worker', refused, error=REFUSED)
    world.svc.refusals()
    failure = turn_failure.current(seat)
    monkeypatch.setattr(refusal, 'current', lambda seat: replace(failure, kind=turn_failure.REFUSAL))
    note = refusal.state_note(seat)
    assert note == ('this turn was noted as one refused turn, so no automatic fresh start follows it; '
                    'inspect, then qd fresh worker'), note
    world.svc.refusals()
    assert world.fresh == [] and [e['stage'] for e in refusal.load(world.svc.runtime, 'worker')] == ['noted']
    assert len(notices(world, 'tester')) == 1, 'the noted event still prevents handling the turn twice'
