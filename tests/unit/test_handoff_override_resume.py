"""A resumed launch's index receipt, and a recorded override that keeps the reply that receipt carried.

Generated stand-ins only, on the Codex 0.177.1 resting screen and the synthetic records of
test_restart_input_proof. No live seat, program, account or tmux server is touched.
"""

import json
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, delivery_hold, end_proof, handoff_refresh, override_stop, post, request_queue
from quarterdeck.post_threads import INDEXED_LAUNCH_DETAIL
from quarterdeck.service import Service
from quarterdeck.ship import ShipError
from quarterdeck.tmux import Pane

from .test_counted_stop_recovery import (SYSTEMS, USED, codex, counted, disarm_trace, fresh_opening, kept_across,
                                         reserved_before, voided_before)
from .test_restart_input_proof import publish_reply

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

INDEX_UNPROVED = ('The request predates this launch. No matching index receipt proves it was included '
                  'before the handoff. Have Operations verify the resumed opening or obtain a current request.')
FALLBACK = 'is not proved by its publication for this fresh start'


def resumed(r, monkeypatch, *, receipt='indexed', close=True):
    """The ship's threshold request on launch A, then a resume of that conversation as launch B.

    ``receipt`` is the index attempt relative to the handoff: ``indexed`` before it, ``after`` once it is posted,
    ``other-seat`` on another seat, or ``none`` for an index file and no attempt. ``close`` ends that posting turn.
    Left open, the turn is the one ``prepare_ready`` and ``arm`` attest inside."""
    runtime = r.ship.runtime
    store = post.Store(runtime)
    for i in range(2):
        r.source.line('compacted', {'message': f'Synthetic checkpoint {i}'})
    compaction.tick(r.seat)
    order = compaction.decode(compaction.load(runtime, 'worker')['request'])
    previous = r.seat.launched()
    at = (order.at + timedelta(microseconds=1)).isoformat()
    launched = replace(previous, pane='%2', pid=202, at=at, start='2')
    launched.write(r.seat.trusted / 'launch.json')
    r.live['pane'] = Pane('%2', 'crew', 'worker', 202, 80, 24, False, False, None)
    record, reading, current = compaction.current(r.seat)
    data = compaction.load(runtime, 'worker')
    origin = dict(data['source_launch'])
    compaction.observe(r.seat, data, record, reading, current)
    compaction.save(runtime, 'worker', data)
    journal = compaction.load(runtime, 'worker')
    assert journal['source_launch']['pane'] == '%2' and journal['source_launch'] != origin
    assert isinstance(journal['source'].get('conversation'), str) and journal['source']['conversation']
    assert order.at < datetime.fromisoformat(launched.at)
    attempts = post.Attempts(runtime)
    if receipt == 'indexed':
        attempt = attempts.open(order, 'worker', launched.pane, launched.pid, launched.at)
        attempts.close(attempt, 'launch', INDEXED_LAUNCH_DETAIL)
    elif receipt == 'other-seat':
        attempt = attempts.open(order, 'kirk', launched.pane, launched.pid, launched.at)
        attempts.close(attempt, 'launch', INDEXED_LAUNCH_DETAIL)
    elif receipt in ('other-launch', 'wrong-detail', 'early'):
        with monkeypatch.context() as context:
            if receipt == 'early':
                context.setattr(post, 'now', lambda: order.at)
            launch = previous if receipt == 'other-launch' else launched
            attempt = attempts.open(order, 'worker', launch.pane, launch.pid, launch.at)
            attempts.close(attempt, 'launch', 'other' if receipt == 'wrong-detail' else INDEXED_LAUNCH_DETAIL)
    reply = publish_reply(r, store, order, monkeypatch)
    if close:
        r.source.end('Synthetic final answer')
    if receipt == 'after':
        attempt = attempts.open(order, 'worker', launched.pane, launched.pid, launched.at)
        attempts.close(attempt, 'launch', INDEXED_LAUNCH_DETAIL)
    if receipt == 'none':
        index = runtime / 'carriage' / 'worker' / 'index.txt'
        index.parent.mkdir(parents=True)
        index.write_text(order.id + '\n')
    return order, reply, launched


def ending(monkeypatch, launched):
    monkeypatch.setattr(compaction, '_ending_launch', lambda seat: dict(
        pane=launched.pane, pid=launched.pid, at=launched.at, start=launched.start))


def stop(r, monkeypatch, launched):
    ending(monkeypatch, launched)
    r.seat.down(caller=SYSTEMS, override='a runaway loop', cleared_by='qd down by spock')


def carried(r, reply):
    return compaction.current_reply(r.seat, post.Store(r.ship.runtime), [reply], ())


def test_the_resume_index_passes_check_and_the_receipt_is_at_or_after_the_launch(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    order, reply, launched = resumed(r, monkeypatch)
    runtime = r.ship.runtime
    attempt = post.Attempts(runtime).for_message(order.id)[0]
    saved = json.loads(attempt.path.read_text())['at']

    def stamp(at):
        body = json.loads(attempt.path.read_text())
        body['at'] = at
        attempt.path.write_text(json.dumps(body))

    launch_at = datetime.fromisoformat(launched.at)
    stamp(launch_at.isoformat())
    assert handoff_refresh.resume_carried(r.seat, r.seat.launched(), order, reply)
    stamp((launch_at - timedelta(microseconds=1)).isoformat())
    assert not handoff_refresh.resume_carried(r.seat, r.seat.launched(), order, reply)
    stamp(saved)
    store = post.Store(runtime)
    candidate, why = handoff_refresh._explicit_handoff(r.seat, store, expected=reply.id, own=None)
    assert why is None and candidate[1].id == reply.id
    acting = SimpleNamespace(request=None, handoff=reply.id, counted_record=None, direct=True)
    svc = Service(r.ship, r.seat.tmux)
    try:
        found, why = handoff_refresh.check(svc, r.seat, order.id, store, acting=acting)
    finally:
        svc.ledger.close()
    assert why is None and found.id == reply.id
    assert FALLBACK not in (why or '')


@pytest.mark.parametrize('receipt', ['none', 'after', 'other-seat', 'other-launch', 'wrong-detail', 'early'])
def test_a_bare_index_a_late_attempt_or_another_seats_attempt_does_not_count(tmp_path, monkeypatch, receipt):
    r = codex(tmp_path, monkeypatch, threshold=True)
    order, reply, launched = resumed(r, monkeypatch, receipt=receipt)
    assert not handoff_refresh.resume_carried(r.seat, r.seat.launched(), order, reply)
    _candidate, why = handoff_refresh._explicit_handoff(r.seat, post.Store(r.ship.runtime),
                                                       expected=reply.id, own=None)
    assert why == INDEX_UNPROVED
    data = compaction.load(r.ship.runtime, 'worker')
    assert data['ready'] is None and data['attestation'] is None and data['transition'] is None
    store = post.Store(r.ship.runtime)
    candidate, wrapped = handoff_refresh.explicit_handoff(r.seat, store)
    assert candidate is None and wrapped == INDEX_UNPROVED
    named, named_why = handoff_refresh.explicit_handoff(r.seat, store, expected=reply.id)
    assert named is None and named_why == INDEX_UNPROVED
    trace = disarm_trace(r, monkeypatch, reply.id)
    stop(r, monkeypatch, launched)
    step = trace['steps'][0]
    voided_before(step, reply.id, INDEX_UNPROVED)  # the bare index, a late or another's receipt: the index refuses it
    assert step['after']['proved'] is False and step['after']['why'] == USED
    assert step['after']['published'] == (None, None) and reply.id in step['after']['used']
    recorded = override_stop.load(r.ship.runtime, 'worker')
    assert reply.id in recorded['voided'] and reply.id not in recorded['acts'][-1]['preserved']
    assert not override_stop.counts(r.ship.runtime, 'worker', reply)
    opening = fresh_opening(r)
    assert reply.body not in opening and r.seat.planned_launch == (None, opening)


@pytest.mark.parametrize('receipt', ['none', 'after', 'other-seat', 'other-launch', 'wrong-detail', 'early'])
def test_an_armed_reply_without_a_valid_index_holds_before_anything_ends(tmp_path, monkeypatch, receipt):
    """Readiness is armed on the open posting turn, then that turn ends. The selection is still stale, and the
    notice holds because the reply is armed: the unarmed journal above does not."""
    r = codex(tmp_path, monkeypatch, threshold=True)
    order, reply, _launched = resumed(r, monkeypatch, receipt=receipt, close=False)
    assert not handoff_refresh.resume_carried(r.seat, r.seat.launched(), order, reply)
    data = compaction.load(r.ship.runtime, 'worker')
    assert data['ready'] is None and data['attestation'] is None
    armed = compaction.arm(r.seat, **compaction.prepare_ready(r.seat, order.id, reply.id))
    assert armed and compaction.load(r.ship.runtime, 'worker')['ready'] is not None
    r.source.end('Synthetic final answer')
    _candidate, why = handoff_refresh._explicit_handoff(r.seat, post.Store(r.ship.runtime),
                                                       expected=reply.id, own=None)
    assert why == INDEX_UNPROVED
    with pytest.raises(end_proof.Held, match=FALLBACK):
        handoff_refresh.explicit_handoff(r.seat, post.Store(r.ship.runtime))
    assert compaction.load(r.ship.runtime, 'worker')['ready'] is not None


def test_another_conversation_does_not_count_after_the_journal_transition(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    order, reply, launched = resumed(r, monkeypatch)
    replace(launched, resume='other-session').write(r.seat.trusted / 'launch.json')
    assert compaction.load(r.ship.runtime, 'worker')['source_launch']['pane'] == '%2'
    assert not handoff_refresh.resume_carried(r.seat, r.seat.launched(), order, reply)
    _candidate, why = handoff_refresh._explicit_handoff(r.seat, post.Store(r.ship.runtime),
                                                       expected=reply.id, own=None)
    assert why == ('The saved resume and the joined conversation differ. '
                   'Have Operations verify the session record first.')


def test_a_resume_index_and_an_override_carry_the_same_reply(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    order, reply, launched = resumed(r, monkeypatch)
    runtime = r.ship.runtime
    trace = disarm_trace(r, monkeypatch, reply.id)
    stop(r, monkeypatch, launched)
    reserved_before(trace['steps'][0], reply.id)
    kept_across(trace['steps'][0], reply.id)
    journal = compaction.load(runtime, 'worker')
    finished = compaction._ending_launch(r.seat)
    assert {key: journal['source_launch'][key] for key in ('pane', 'pid', 'at')} == {
        key: finished[key] for key in ('pane', 'pid', 'at')}
    assert order.at < datetime.fromisoformat(finished['at'])
    choice = carried(r, reply)
    assert choice.required and choice.handoff == reply
    assert delivery_hold.load(runtime, 'worker')['state'] == 'holding'
    assert handoff_refresh.same_posting(
        r.seat, reply, delivery_hold.publication(delivery_hold.load(runtime, 'worker'), reply.id)) is True
    journal_bytes = compaction.path(runtime, 'worker').read_bytes()
    opening = fresh_opening(r)
    assert opening.count(reply.body) == 1
    r.seat.down(cleared_by='qd down by synthetic')
    compaction.path(runtime, 'worker').write_bytes(journal_bytes)
    delivery_hold.end(runtime, 'worker', 'done', handoff=reply.id)
    with pytest.raises(ShipError, match='already been used'):
        r.seat.up(resume=False)
    assert len(r.launches) == 1 and r.launches[0][-1].count(reply.body) == 1


def test_a_later_turn_during_the_stop_carries_nothing(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    _order, reply, launched = resumed(r, monkeypatch)
    real = r.seat._down

    def during(*args, **kwargs):
        r.source.begin('Synthetic later input', 'synthetic-model', 'high')
        r.source.end('Synthetic later reply')
        return real(*args, **kwargs)

    monkeypatch.setattr(r.seat, '_down', during)
    trace = disarm_trace(r, monkeypatch, reply.id)
    stop(r, monkeypatch, launched)
    reserved_before(trace['steps'][0], reply.id)
    kept_across(trace['steps'][0], reply.id)
    recorded = override_stop.load(r.ship.runtime, 'worker')
    assert reply.id in recorded['voided'] and reply.id not in recorded['acts'][-1]['preserved']
    assert not override_stop.counts(r.ship.runtime, 'worker', reply)
    hold = delivery_hold.load(r.ship.runtime, 'worker')
    assert hold is None or hold['state'] != 'holding'
    choice = carried(r, reply)
    assert choice.required and choice.handoff is None and 'voided' in choice.note
    opening = fresh_opening(r)
    assert reply.body not in opening and r.seat.planned_launch == (None, opening)


def test_a_competing_reply_at_the_last_check_is_voided(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    order, reply = counted(r, monkeypatch)
    launched = r.seat.launched()
    competing = {}
    real = r.seat._down

    def during(*args, **kwargs):
        store = post.Store(runtime)
        message = store.prepare('order', 'worker', 'worker', 'Generated competing handoff', re=order.id)
        store._write(message)
        competing['message'] = message
        return real(*args, **kwargs)

    monkeypatch.setattr(r.seat, '_down', during)
    trace = disarm_trace(r, monkeypatch, reply.id)
    stop(r, monkeypatch, launched)
    reserved_before(trace['steps'][0], reply.id)
    kept_across(trace['steps'][0], reply.id)
    recorded = override_stop.load(runtime, 'worker')
    assert reply.id in recorded['acts'][-1]['preserved'] and override_stop.counts(runtime, 'worker', reply)
    assert competing['message'].id in recorded['voided']
    assert not override_stop.counts(runtime, 'worker', competing['message'])
    assert delivery_hold.load(runtime, 'worker')['handoff'] == reply.id


def test_another_seat_carries_nothing(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    _order, reply = counted(r, monkeypatch)
    other = SimpleNamespace(name='kirk', ship=r.ship, launched=lambda: None, trusted=tmp_path / 'kirk')
    choice = compaction.current_reply(other, post.Store(r.ship.runtime), [reply], ())
    assert choice.handoff is None
    assert override_stop.counts(r.ship.runtime, 'kirk', reply)  # kirk has no override file; this is not a grant


def test_a_later_turn_and_another_seat_carry_nothing(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    _order, reply, launched = resumed(r, monkeypatch)
    real = r.seat._down

    def during(*args, **kwargs):
        r.source.begin('Synthetic later input', 'synthetic-model', 'high')
        r.source.end('Synthetic later reply')
        return real(*args, **kwargs)

    monkeypatch.setattr(r.seat, '_down', during)
    stop(r, monkeypatch, launched)
    assert carried(r, reply).handoff is None
    other = SimpleNamespace(name='kirk', ship=r.ship, launched=lambda: None, trusted=tmp_path / 'kirk')
    assert compaction.current_reply(other, post.Store(r.ship.runtime), [reply], ()).handoff is None


def test_a_carried_reply_is_not_reused(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    _order, reply, launched = resumed(r, monkeypatch)
    stop(r, monkeypatch, launched)
    assert carried(r, reply).handoff == reply
    delivery_hold.end(r.ship.runtime, 'worker', 'done', handoff=reply.id)
    with pytest.raises(ShipError, match='already been used'):
        carried(r, reply)
    with pytest.raises(ShipError, match='already been used'):
        r.seat.up(resume=False)
    assert r.launches == [] and all(reply.body not in item for argv in r.launches for item in argv
                                    if isinstance(item, str))


def test_an_old_override_without_preserved_still_voids_by_the_window(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    _order, reply = counted(r, monkeypatch)
    stop(r, monkeypatch, r.seat.launched())
    path = override_stop.path(r.ship.runtime, 'worker')
    data = json.loads(path.read_text())
    for act in data['acts']:
        act.pop('preserved')
        act.pop('indexed')
    path.write_text(json.dumps(data))
    loaded = override_stop.load(r.ship.runtime, 'worker')
    assert 'preserved' not in loaded['acts'][-1] and 'indexed' not in loaded['acts'][-1]
    assert not override_stop.counts(r.ship.runtime, 'worker', reply)


def test_a_deleted_index_receipt_returns_the_void_note(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    order, reply, launched = resumed(r, monkeypatch)
    stop(r, monkeypatch, launched)
    for path in (r.ship.runtime / 'post' / 'attempts').glob(f'{order.id}-*.json'):
        path.unlink()
    choice = carried(r, reply)
    assert choice.required and choice.handoff is None and 'voided' in (choice.note or '')


def test_a_reply_without_publication_is_not_preserved(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    _order, reply = counted(r, monkeypatch)
    delivery_hold.end(r.ship.runtime, 'worker', 'cancelled', handoff=reply.id)
    stop(r, monkeypatch, r.seat.launched())
    recorded = override_stop.load(r.ship.runtime, 'worker')
    assert reply.id in recorded['voided'] and reply.id not in recorded['acts'][-1]['preserved']
    assert not override_stop.counts(r.ship.runtime, 'worker', reply)


def test_a_cut_short_resume_keeps_the_reply_until_the_retry_stops(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    order, reply, launched = resumed(r, monkeypatch)
    retire = r.seat._retire_window
    monkeypatch.setattr(r.seat, '_retire_window', lambda _launched: (_ for _ in ()).throw(ShipError('synthetic cut')))
    trace = disarm_trace(r, monkeypatch, reply.id)
    with pytest.raises(ShipError, match='synthetic cut'):
        r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    reserved_before(trace['steps'][0], reply.id)
    kept_across(trace['steps'][0], reply.id)
    act = override_stop.load(runtime, 'worker')['acts'][-1]
    assert act['state'] == 'failed' and reply.id in act['preserved'] and order.id in act['indexed']
    assert override_stop.counts(runtime, 'worker', reply)
    assert delivery_hold.load(runtime, 'worker')['state'] == 'holding'
    assert handoff_refresh.still_current(r.seat, reply.id)
    data = compaction.load(runtime, 'worker')
    assert data['reserved'] == reply.id and reply.id not in data['used'], 'given back, as the stop found it'
    assert handoff_refresh.published_keep(r.seat, reply.id, {reply.id})[0] == reply.id
    monkeypatch.setattr(r.seat, '_retire_window', retire)
    ending(monkeypatch, launched)
    r.seat.down(caller=SYSTEMS, override='a stall, again', cleared_by='qd down by spock')
    reserved_before(trace['steps'][1], reply.id)
    kept_across(trace['steps'][1], reply.id)
    recorded = override_stop.load(runtime, 'worker')
    assert len(recorded['acts']) == 1 and recorded['acts'][0]['state'] == 'stopped'
    assert reply.id in recorded['acts'][0]['preserved'] and order.id in recorded['acts'][0]['indexed']
    assert override_stop.counts(runtime, 'worker', reply)
    assert delivery_hold.load(runtime, 'worker')['state'] == 'holding'
    assert len([m for m in post.Store(runtime).for_seat('kirk') if m.sender == post.SHIP]) == 1


def successor(r, order, monkeypatch, body):
    """A later proved reply on the same request, through the post's own write, while the hold is still holding."""
    store = post.Store(r.ship.runtime)
    monkeypatch.setattr(delivery_hold, '_seat', lambda *a: r.seat)
    monkeypatch.setattr(delivery_hold, '_seat_at', lambda *a: r.seat)
    monkeypatch.setattr(request_queue, 'own_proof', lambda name, origin: dict(
        pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='1'))
    r.source.begin('Generated successor posting turn', 'synthetic-model', 'high')
    message = store.prepare('order', 'worker', 'worker', body, re=order.id)
    assert delivery_hold.prove(r.ship, message) is not None
    store.write(message)
    r.source.end('Generated successor end')
    hold = delivery_hold.load(r.ship.runtime, 'worker')
    assert hold['state'] == 'holding' and hold['handoff'] != message.id
    assert hold['publication']['handoff'] == message.id
    assert delivery_hold.published_reply(hold) == message.id
    return message


def test_published_reply_names_the_current_proof_and_never_a_superseded_id():
    assert delivery_hold.published_reply(dict(state='holding', handoff='ord-old')) == 'ord-old'
    replaced = dict(state='holding', handoff='ord-old', publication=dict(handoff='ord-new'))
    assert delivery_hold.published_reply(replaced) == 'ord-new'
    assert delivery_hold.published_reply(dict(state='cancelled', handoff='ord-old')) is None
    assert delivery_hold.published_reply(dict(state='holding', started=True, handoff='ord-old')) is None
    assert delivery_hold.published_reply(dict(state='done', handoff='ord-old',
                                             publication=dict(handoff='ord-new'))) is None
    assert delivery_hold.published_reply(dict(state='holding', handoff='ord-old', publication='bad')) is None
    assert delivery_hold.published_reply(dict(state='holding', handoff='ord-old',
                                             publication={'digest': 'x'})) is None


def test_a_replaced_publication_is_the_reply_the_fresh_opening_carries(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    order, first = counted(r, monkeypatch)
    second = successor(r, order, monkeypatch, 'Generated successor handoff')
    launched = r.seat.launched()
    retire = r.seat._retire_window
    monkeypatch.setattr(r.seat, '_retire_window', lambda _launched: (_ for _ in ()).throw(ShipError('synthetic cut')))
    trace = disarm_trace(r, monkeypatch, second.id, rejected=first.id)
    with pytest.raises(ShipError, match='synthetic cut'):
        r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    assert first.id in trace['steps'][0]['before']['used'] and second.id not in trace['steps'][0]['before']['used']
    reserved_before(trace['steps'][0], second.id)
    kept_across(trace['steps'][0], second.id)
    assert trace['steps'][0]['before']['rejected'] == (None, None)
    assert trace['steps'][0]['after']['rejected'] == (None, None)
    recorded = override_stop.load(runtime, 'worker')
    assert second.id in recorded['acts'][-1]['preserved'] and first.id not in recorded['acts'][-1]['preserved']
    # A stop that did not complete voids nothing: the replaced reply stays as found (spent, never revived).
    assert first.id not in recorded['voided'] and second.id not in recorded['voided']
    assert handoff_refresh.still_current(r.seat, second.id) is True
    assert handoff_refresh.still_current(r.seat, first.id) is False
    hold = delivery_hold.load(runtime, 'worker')
    assert hold['state'] == 'holding' and hold['handoff'] == first.id
    assert delivery_hold.published_reply(hold) == second.id
    monkeypatch.setattr(r.seat, '_retire_window', retire)
    ending(monkeypatch, launched)
    r.seat.down(caller=SYSTEMS, override='a stall, again', cleared_by='qd down by spock')
    reserved_before(trace['steps'][1], second.id)
    assert first.id in trace['steps'][1]['before']['used']
    kept_across(trace['steps'][1], second.id)
    assert trace['steps'][1]['before']['rejected'] == (None, None)
    assert trace['steps'][1]['after']['rejected'] == (None, None)
    assert override_stop.counts(runtime, 'worker', second) and not override_stop.counts(runtime, 'worker', first)
    opening = fresh_opening(r)
    assert opening.count(second.body) == 1 and first.body not in opening


def test_a_publication_missing_its_file_holds_the_stop_and_types_nothing(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _order, reply = counted(r, monkeypatch)
    data = delivery_hold.load(runtime, 'worker')
    assert 'file' in data['turn']
    data['turn'].pop('file')
    delivery_hold.save(runtime, 'worker', data)
    evidence = delivery_hold.publication(delivery_hold.load(runtime, 'worker'), reply.id)
    assert handoff_refresh.same_posting(r.seat, reply, evidence) is None
    with pytest.raises(ShipError, match='cannot be read against the joined record and last turn'):
        handoff_refresh.still_current(r.seat, reply.id)
    ending(monkeypatch, r.seat.launched())
    with pytest.raises(ShipError, match='cannot be read against the joined record and last turn'):
        r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    assert r.live['killed'] == [] and r.launches == []
    hold = delivery_hold.load(runtime, 'worker')
    assert hold['state'] == 'holding' and delivery_hold.published_reply(hold) == reply.id
    recorded = override_stop.load(runtime, 'worker')
    assert recorded['acts'][-1]['state'] == 'failed'
    assert reply.id in recorded['acts'][-1]['preserved'] and reply.id not in recorded['voided']
    with pytest.raises(ShipError, match='cannot be read against the joined record and last turn of its publication'):
        carried(r, reply)
    with pytest.raises(ShipError, match='is up in'):
        r.seat.up(resume=False)
    assert r.launches == []


def test_a_replaced_publication_missing_its_file_does_not_keep_the_older_reply(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    order, first = counted(r, monkeypatch)
    second = successor(r, order, monkeypatch, 'Generated successor handoff')
    data = delivery_hold.load(runtime, 'worker')
    data['publication']['turn'].pop('file')
    delivery_hold.save(runtime, 'worker', data)
    assert handoff_refresh.same_posting(
        r.seat, second, delivery_hold.publication(delivery_hold.load(runtime, 'worker'), second.id)) is None
    ending(monkeypatch, r.seat.launched())
    with pytest.raises(ShipError, match='cannot be read against the joined record and last turn'):
        r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    assert r.live['killed'] == [] and delivery_hold.published_reply(delivery_hold.load(runtime, 'worker')) == second.id
    recorded = override_stop.load(runtime, 'worker')
    assert second.id in recorded['acts'][-1]['preserved'] and second.id not in recorded['voided']
    with pytest.raises(ShipError, match='cannot be read against the joined record and last turn of its publication'):
        carried(r, second)
    assert r.launches == []


def test_a_publication_with_the_wrong_digest_keeps_neither_reply(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    order, first = counted(r, monkeypatch)
    second = successor(r, order, monkeypatch, 'Generated successor handoff')
    data = delivery_hold.load(runtime, 'worker')
    data['publication']['digest'] = 'not-the-digest'
    delivery_hold.save(runtime, 'worker', data)
    assert delivery_hold.load(runtime, 'worker')['publication']['handoff'] == second.id
    stop(r, monkeypatch, r.seat.launched())
    recorded = override_stop.load(runtime, 'worker')
    assert first.id in recorded['voided'] and second.id in recorded['voided']
    assert not override_stop.counts(runtime, 'worker', first)
    assert not override_stop.counts(runtime, 'worker', second)
    hold = delivery_hold.load(runtime, 'worker')
    assert hold is None or hold['state'] != 'holding'
    opening = fresh_opening(r)
    assert first.body not in opening and second.body not in opening


def test_a_publication_naming_an_unknown_reply_keeps_neither(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _order, reply = counted(r, monkeypatch)
    data = delivery_hold.load(runtime, 'worker')
    data['publication'] = dict(handoff='ord-no-such-reply', request=data['request'], owner=data['owner'],
                               launch=data['launch'], digest='synthetic', at=data['at'], turn=dict(data['turn']))
    delivery_hold.save(runtime, 'worker', data)
    assert delivery_hold.published_reply(delivery_hold.load(runtime, 'worker')) == 'ord-no-such-reply'
    stop(r, monkeypatch, r.seat.launched())
    assert not override_stop.counts(runtime, 'worker', reply)
    hold = delivery_hold.load(runtime, 'worker')
    assert hold is None or hold['state'] != 'holding'
    opening = fresh_opening(r)
    assert reply.body not in opening


@pytest.mark.parametrize('case', ['not a dict', 'no handoff', 'at before the hold', 'handoff already used'])
def test_an_unreadable_publication_authorizes_no_fresh_handoff(tmp_path, monkeypatch, case):
    r = codex(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    _order, reply = counted(r, monkeypatch)
    data = delivery_hold.load(runtime, 'worker')
    proof = dict(handoff='ord-later-reply', request=data['request'], owner=data['owner'], launch=data['launch'],
                 digest='synthetic', at=data['at'], turn=dict(data['turn']))
    if case == 'not a dict':
        data['publication'] = ['nope']
    elif case == 'no handoff':
        proof.pop('handoff')
        data['publication'] = proof
    elif case == 'at before the hold':
        proof['at'] = (datetime.fromisoformat(data['at']) - timedelta(microseconds=1)).isoformat()
        data['publication'] = proof
    else:
        proof['handoff'] = data['handoff']
        data['publication'] = proof
    delivery_hold.save(runtime, 'worker', data)
    with pytest.raises(ShipError, match='unreadable'):
        delivery_hold.load(runtime, 'worker')
    assert delivery_hold.path(runtime, 'worker').is_file()
    stop(r, monkeypatch, r.seat.launched())
    assert not override_stop.counts(runtime, 'worker', reply)
    with pytest.raises(ShipError, match='unreadable'):
        delivery_hold.load(runtime, 'worker')
    opening = fresh_opening(r)
    assert reply.body not in opening
