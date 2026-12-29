"""The unrecorded-queue hold never masks another hold (the captain's correction of 7 December): 'queue-unrecorded' is
named only when it is the one hold left, so the acts that drop it drop nothing else. Generated states and the stand-in
seats of test_restart_input_proof only; no live record, seat or program."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import fresh_handoff, idle, post
from quarterdeck.harness import claude
from quarterdeck.harness.types import TurnFailure
from quarterdeck.service import Service

from .test_restart_input_proof import handed_off, stand_in, went_ahead
from .test_queue_hold_passes import no_caller, unrecorded_waits  # noqa: F401


def unrecorded_alone(r):
    """The stand-in's real reading with unrecorded input waiting, and nothing else held."""
    state = unrecorded_waits(r)
    assert idle.check(state).dimension == 'queue-unrecorded'
    return state


OTHERS = {
    'a background command pending': (dict(pending_tools=('Bash',)), 'tools-pending'),
    'tool state unknown': (dict(pending_tools=None), 'tools-unknown'),
    'a turn open': (dict(turn_open=True), 'turn-open'),
    'an input of unknown time': (dict(input_hold='synthetic named input'), 'input-unknown'),
    'an unmeasured error form': (dict(error_hold='synthetic error form'), 'error-unmeasured'),
    'no recorded completion': (dict(completed_turns=()), 'completion'),
}


@pytest.mark.parametrize('other', OTHERS)
def test_every_other_hold_is_named_before_the_unrecorded_one(tmp_path, monkeypatch, other):
    r = stand_in(tmp_path, monkeypatch)
    state = unrecorded_alone(r)
    changes, dimension = OTHERS[other]
    for explicit in (False, True):
        assert idle.check(replace(state, **changes), explicit=explicit).dimension == dimension


def reading_of(state):
    return lambda seat, **kwargs: idle.Reading(state, idle.check(state, explicit=kwargs.get('explicit', False)))


@pytest.mark.parametrize('pending', [True, False], ids=['with-a-pending-command', 'alone'])
def test_a_counting_handoff_by_the_services_relaunch(tmp_path, monkeypatch, pending):
    r = stand_in(tmp_path, monkeypatch, refresh=True)
    state = unrecorded_alone(r)
    handoff = handed_off(r)
    state = replace(state, pending_tools=('Bash',)) if pending else state
    monkeypatch.setattr(idle, 'reading', reading_of(state))
    svc = Service(r.ship, r.seat.tmux)
    try:
        proof = svc.relaunch(r.seat, False, counted=handoff.id)
        if pending:
            assert proof is None and svc.request_wait[0] == 'tools-pending', 'the pending command still holds it'
            assert r.live['killed'] == [] and r.launches == []
        else:
            assert went_ahead(handoff) in proof.splitlines() and r.live['killed'] == ['%1']
    finally:
        svc.ledger.close()


@pytest.mark.parametrize('pending', [True, False], ids=['with-a-pending-command', 'alone'])
def test_a_counting_handoff_by_the_ships_own_fresh_handoff(tmp_path, monkeypatch, pending):
    r = stand_in(tmp_path, monkeypatch, refresh=True)
    state = unrecorded_alone(r)
    # Posted and reported in its last completed turn, with no input after it: the one proof's counted handoff.
    report = SimpleNamespace(at=state.completed_turns[-1].ended)
    handoff = SimpleNamespace(id='synthetic-handoff', at=report.at)
    state = replace(state, pending_tools=('Bash',)) if pending else state
    monkeypatch.setattr(idle, 'reading', reading_of(state))
    monkeypatch.setattr(fresh_handoff, '_unavailable', lambda *a: False)
    monkeypatch.setattr(fresh_handoff, '_reported_handoff', lambda store, order: (report, handoff))
    monkeypatch.setattr(fresh_handoff.pending, 'active', lambda seat: False)
    monkeypatch.setattr(r.seat, '_lifecycle_pane', lambda launched: r.live['pane'])
    svc = Service(r.ship, r.seat.tmux)
    try:
        # The staged request as _publish_order gives it, in the form posted before the one form (no subject), so its
        # report is the one handoff line and no one-form statement is read (fresh_handoff._statement_refusal).
        order = SimpleNamespace(id='ord-synthetic', short='ord-synthetic', subject=None)
        ready = fresh_handoff._ready(svc, r.seat, {'restart': False, 'record': None}, order, None)
        assert (ready is None) if pending else (ready == (False, (report, handoff)))
    finally:
        svc.ledger.close()


# -- the three record-reader corrections -----------------------------------------------------------------------------
from .test_claude_queue_hold import (AT, BASE, dequeue, empty, enqueue, held, launches, on_2331, prompt,  # noqa: E402,F401
                                     read, reply, row, turn, end)


def absorbed(second, content='Synthetic absorbed', session='synthetic-conversation'):
    return row('queue-operation', second, session=session, operation='remove', content=content,
               reason='absorbed_mid_turn', commandUuid='synthetic-command', deliveryId='synthetic-delivery')


def test_the_remove_counts_only_as_measured_on_2331_and_against_a_queued_item(tmp_path):
    rows = [*turn(0), prompt(10, 'Synthetic long work'), enqueue(11), enqueue(12, 'Synthetic absorbed'), dequeue(13),
            absorbed(14), reply(15), end(16), *turn(20)]
    assert empty(read(tmp_path, on_2331(rows))[0]), 'the measured form, against the queued item, on 2.1.331'
    assert held(read(tmp_path, rows)[0]), 'the same rows on 2.1.317, where it was never measured'
    other = [absorbed(14, content='Synthetic never queued') if r.get('operation') == 'remove' else r for r in rows]
    assert held(read(tmp_path, on_2331(other))[0]), 'a remove of text no queued item has'
    elsewhere = [absorbed(14, session='synthetic-other') if r.get('operation') == 'remove' else r for r in rows]
    assert held(read(tmp_path, on_2331(elsewhere))[0]), 'a remove of another session'


def test_an_unreadable_complete_row_keeps_the_hold_open(tmp_path):
    rows = [*turn(0), enqueue(10), dequeue(11)]
    record = tmp_path / 'synthetic.jsonl'
    import json
    lines = [json.dumps(entry) for entry in rows]
    closing = [json.dumps(entry) for entry in turn(20)]
    record.write_text('\n'.join(lines + ['{an unreadable complete row'] + closing) + '\n')
    assert held(claude.state(record))
    record.write_text('\n'.join(lines + closing) + '\n')
    assert empty(claude.state(record)), 'the same rows, all readable, close it'
    record.write_text('\n'.join(['{an unreadable row before'] + lines + closing) + '\n')
    assert held(claude.state(record)), 'an unreadable row before it opened: what it was cannot be known'


def test_a_known_item_taken_by_its_text_alone_does_not_restart_the_count(tmp_path):
    """enqueue 'a', a user row 'a', a textless enqueue, a bare dequeue, one completed turn: the user row may be 'a'
    typed directly, so 'a' may still wait, the dequeue may have taken it, and the unrecorded item may still wait."""
    rows = [*turn(0), enqueue(10, 'Synthetic a'), prompt(11, 'Synthetic a'), reply(12), end(13),
            enqueue(14), dequeue(15), *turn(20)]
    assert held(read(tmp_path, rows)[0])
    proved = [*turn(0), enqueue(10, 'Synthetic a'), dequeue(10.5), prompt(11, 'Synthetic a'), reply(12), end(13),
              enqueue(14), dequeue(15), *turn(20)]
    assert empty(read(tmp_path, proved)[0]), 'where a departure row proved it gone, the count restarts there'
