"""A resumed launch's index receipt, and a recorded override that keeps the reply that receipt carried.

Generated stand-ins only, on the Codex 0.177.1 resting screen and the synthetic records of
test_restart_input_proof. No live seat, program, account or tmux server is touched.
"""

import json
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, delivery_hold, end_proof, handoff_refresh, override_stop, post
from quarterdeck.post_threads import INDEXED_LAUNCH_DETAIL
from quarterdeck.service import Service
from quarterdeck.ship import ShipError
from quarterdeck.tmux import Pane

from .test_counted_stop_recovery import SYSTEMS, codex, counted
from .test_restart_input_proof import publish_reply

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

STALE = 'its counted handoff is stale: the posting launch is no longer current'
FALLBACK = 'is not proved by its publication for this fresh start'


def resumed(r, monkeypatch, *, receipt='indexed'):
    """The ship's threshold request on launch A, then a resume of that conversation as launch B.

    ``receipt`` is the index attempt relative to the handoff: ``indexed`` before it, ``after`` once it is posted,
    ``other-seat`` on another seat, or ``none`` for an index file and no attempt."""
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
    reply = publish_reply(r, store, order, monkeypatch)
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


@pytest.mark.parametrize('receipt', ['none', 'after', 'other-seat'])
def test_a_bare_index_a_late_attempt_or_another_seats_attempt_does_not_count(tmp_path, monkeypatch, receipt):
    r = codex(tmp_path, monkeypatch, threshold=True)
    order, reply, _launched = resumed(r, monkeypatch, receipt=receipt)
    assert not handoff_refresh.resume_carried(r.seat, r.seat.launched(), order, reply)
    _candidate, why = handoff_refresh._explicit_handoff(r.seat, post.Store(r.ship.runtime),
                                                       expected=reply.id, own=None)
    assert why == STALE
    with pytest.raises(end_proof.Held, match=FALLBACK):
        handoff_refresh.explicit_handoff(r.seat, post.Store(r.ship.runtime))


def test_another_conversation_does_not_count_after_the_journal_transition(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    order, reply, launched = resumed(r, monkeypatch)
    replace(launched, resume='other-session').write(r.seat.trusted / 'launch.json')
    assert compaction.load(r.ship.runtime, 'worker')['source_launch']['pane'] == '%2'
    assert not handoff_refresh.resume_carried(r.seat, r.seat.launched(), order, reply)
    _candidate, why = handoff_refresh._explicit_handoff(r.seat, post.Store(r.ship.runtime),
                                                       expected=reply.id, own=None)
    assert why == STALE


def test_a_resume_index_and_an_override_carry_the_same_reply(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    order, reply, launched = resumed(r, monkeypatch)
    runtime = r.ship.runtime
    stop(r, monkeypatch, launched)
    journal = compaction.load(runtime, 'worker')
    finished = compaction._ending_launch(r.seat)
    assert {key: journal['source_launch'][key] for key in ('pane', 'pid', 'at')} == {
        key: finished[key] for key in ('pane', 'pid', 'at')}
    assert order.at < datetime.fromisoformat(finished['at'])
    choice = carried(r, reply)
    assert choice.required and choice.handoff == reply
    assert delivery_hold.load(runtime, 'worker')['state'] == 'holding'
    assert handoff_refresh.same_posting(
        r.seat, reply, delivery_hold.publication(delivery_hold.load(runtime, 'worker'), reply.id))


def test_a_later_turn_during_the_stop_carries_nothing(tmp_path, monkeypatch):
    r = codex(tmp_path, monkeypatch, threshold=True)
    _order, reply, launched = resumed(r, monkeypatch)
    real = r.seat._down

    def during(*args, **kwargs):
        r.source.begin('Synthetic later input', 'synthetic-model', 'high')
        r.source.end('Synthetic later reply')
        return real(*args, **kwargs)

    monkeypatch.setattr(r.seat, '_down', during)
    stop(r, monkeypatch, launched)
    recorded = override_stop.load(r.ship.runtime, 'worker')
    assert reply.id in recorded['voided'] and reply.id not in recorded['acts'][-1]['preserved']
    assert not override_stop.counts(r.ship.runtime, 'worker', reply)
    hold = delivery_hold.load(r.ship.runtime, 'worker')
    assert hold is None or hold['state'] != 'holding'
    choice = carried(r, reply)
    assert choice.required and choice.handoff is None and 'voided' in choice.note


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
    stop(r, monkeypatch, launched)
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
    with pytest.raises(ShipError, match='synthetic cut'):
        r.seat.down(caller=SYSTEMS, override='a stall', cleared_by='qd down by spock')
    act = override_stop.load(runtime, 'worker')['acts'][-1]
    assert act['state'] == 'failed' and reply.id in act['preserved'] and order.id in act['indexed']
    assert override_stop.counts(runtime, 'worker', reply)
    assert delivery_hold.load(runtime, 'worker')['state'] == 'holding'
    assert handoff_refresh.still_current(r.seat, reply.id)
    monkeypatch.setattr(r.seat, '_retire_window', retire)
    ending(monkeypatch, launched)
    r.seat.down(caller=SYSTEMS, override='a stall, again', cleared_by='qd down by spock')
    recorded = override_stop.load(runtime, 'worker')
    assert len(recorded['acts']) == 1 and recorded['acts'][0]['state'] == 'stopped'
    assert reply.id in recorded['acts'][0]['preserved'] and order.id in recorded['acts'][0]['indexed']
    assert override_stop.counts(runtime, 'worker', reply)
    assert delivery_hold.load(runtime, 'worker')['state'] == 'holding'
    assert len([m for m in post.Store(runtime).for_seat('kirk') if m.sender == post.SHIP]) == 1
