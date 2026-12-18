"""One approved counted fresh start: the filing, the renewed publication, and a refusal before the stop."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from quarterdeck import (
    carriage_plan, cli, compaction, counted_approval, delivery_hold, handoff_refresh, post,
    program_rollout, recovery, request_queue, tended_access, write_bound,
)
from quarterdeck.post_threads import INDEXED_LAUNCH_DETAIL
from quarterdeck.seat import FreshPreflight
from quarterdeck.ship import ShipError
from tests.compaction_shapes import AT
from .test_compaction_protocol import explicit_proved, world


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def _forbid(name):
    def refuse(*_args, **_kwargs):
        raise AssertionError(name)
    return refuse


def _marked(**extra):
    data = dict(seat='spock', route=counted_approval.ROUTE, approval='ord-approval', caller='uhura',
                caller_origin=dict(pane='%1', pid=1, at=AT.isoformat(), harness='claude', start='1'),
                expected_handoff='ord-reply')
    data.update(extra)
    return data


def _use(phase, **extra):
    data = dict(version=1, phase=phase, seat='spock', order='ord-request', handoff='ord-reply',
                at=AT.isoformat(), launch=None, why='compactions', approval='ord-approval')
    data.update(extra)
    return data


def second_proved(w, request, body='Synthetic renewed handoff'):
    """A later handoff on the stand-ins ``proved_handoff`` already installed.

    That helper asserts the hold's top-level id becomes this message. A renewal keeps the first id and writes
    the new one only on the nested publication, so this files the drop and asserts nothing about that id.
    """
    message = w.svc.store.prepare('order', w.seat.name, w.seat.name, body, re=request.id)
    assert delivery_hold.prove(w.svc.ship, message) is not None
    w.svc.store.write(message)
    return message


def retarget(w, monkeypatch, at):
    """Point the live launch at a later resume of the same conversation, and the journal at that launch.

    The journal is written here. Nothing observes the record between the rewrite and the next handoff: a
    conversation change without a proved successor would wipe it.
    """
    seat = w.seat
    launched = seat.launched()
    replace(launched, at=at.isoformat(), start='2', resume='synthetic-conversation').write(seat.trusted / 'launch.json')
    monkeypatch.setattr(seat.harness, 'session_id', lambda _record: 'synthetic-conversation')
    data = compaction.load(w.svc.runtime, seat.name)
    data['source_launch'] = compaction.key_for(seat.launched())
    data['source'] = dict(record=str(seat.record()), harness=seat.spec.harness, conversation='synthetic-conversation')
    compaction.save(w.svc.runtime, seat.name, data)
    return seat.launched()


def receipt(w, request, launched):
    """An index receipt of the compaction request, on this launch, not of the handoff."""
    attempts = post.Attempts(w.svc.runtime)
    opened = attempts.open(request, w.seat.name, launched.pane, launched.pid, launched.at)
    attempts.close(opened, 'launch', INDEXED_LAUNCH_DETAIL)


def clocked(monkeypatch):
    clock = [AT + timedelta(seconds=10)]
    monkeypatch.setattr(post, 'now', lambda: clock[0])
    return clock


def test_the_form_is_exact_and_a_short_text_fits_without_a_directory(tmp_path):
    fields = {name: f'value-{name}' for name in counted_approval.FIELDS}
    body = counted_approval.canonical(fields)
    assert not body.endswith('\n')
    assert counted_approval.parse(body) == fields
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        counted_approval.parse(body + '\n')
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        counted_approval.parse(body + '\ncaller extra')
    directory = tmp_path / 'carried' / ('0' * 24)
    carriage_plan.fits(carriage_plan.in_hand('short handoff', directory=directory, limit=1000))
    assert not directory.exists()
    base = dict(version=1, phase='done', seat='spock', order='ord-request', handoff='ord-reply',
                at=AT.isoformat(), launch=None, why='compactions')
    assert handoff_refresh._shaped(dict(base, approval='ord-approval'))
    assert handoff_refresh._shaped(base)
    assert handoff_refresh._shaped(dict(base, approval='')) is False
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        counted_approval.render(SimpleNamespace(seats={}), 'spock')


@pytest.mark.parametrize('extra', [
    {},
    dict(resume=True),
    dict(resume=False, release=True),
    dict(resume=False, program_pin=dict(program='claude')),
    dict(resume=False, cancel='*'),
])
def test_an_incompatible_approval_refuses_before_a_file(tmp_path, monkeypatch, extra):
    runtime = tmp_path / 'runtime'
    monkeypatch.setattr(post, 'admission', lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(post, 'now', lambda: AT)
    monkeypatch.setattr(request_queue, 'own_proof', _forbid('own proof'))
    monkeypatch.setattr(request_queue.durable, 'replace_file', _forbid('wrote'))
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        request_queue.enqueue(runtime, 'relaunch', _marked(**extra))
    assert not (runtime / 'requests').exists()


def test_approval_with_cancel_refuses_before_cancel(monkeypatch):
    monkeypatch.setattr(request_queue, 'cancel', _forbid('cancel'))
    ship = SimpleNamespace(seat=lambda name: SimpleNamespace(name=name))
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        cli.relaunch(ship, 'spock', False, cancel='*', approval='ord-approval')


def test_an_ordinary_relaunch_carries_no_approval(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    monkeypatch.setattr(post, 'admission', lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(post, 'now', lambda: AT)
    path = request_queue.enqueue(runtime, 'relaunch', dict(seat='spock', resume=False))
    payload = json.loads(path.read_text())
    assert payload == dict(kind='relaunch', seat='spock', resume=False)
    assert not request_queue.state_path(path).exists()


def test_an_approved_relaunch_keeps_the_proof_in_metadata(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    monkeypatch.setattr(post, 'admission', lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(post, 'now', lambda: AT)
    monkeypatch.setattr(request_queue, 'own_proof', lambda _caller, origin: dict(
        pane=origin['pid'], pane_start=origin['start'], filer=7, filer_start='9'))
    path = request_queue.enqueue(runtime, 'relaunch', _marked(resume=False))
    payload = json.loads(path.read_text())
    assert payload['route'] == counted_approval.ROUTE
    assert 'approval' not in payload and 'caller_proof' not in payload and 'caller_origin' not in payload
    meta = json.loads(request_queue.state_path(path).read_text())
    assert meta['route'] == counted_approval.ROUTE
    assert meta['approval'] == 'ord-approval'
    assert meta['caller_origin']['start'] == '1'
    assert meta['caller_proof']['filer'] == 7
    assert meta['expected_handoff'] == 'ord-reply'


def test_a_spent_approval_refuses_and_an_unspent_refusal_reaches_the_proof(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    monkeypatch.setattr(post, 'admission', lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(post, 'now', lambda: AT)
    original = request_queue.durable.replace_file
    handoff_refresh._save(runtime, _use('done'))
    monkeypatch.setattr(request_queue, 'own_proof', _forbid('own proof'))
    monkeypatch.setattr(request_queue.durable, 'replace_file', _forbid('wrote'))
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        request_queue.enqueue(runtime, 'relaunch', _marked(resume=False))
    assert not (runtime / 'requests').exists()
    handoff_refresh._save(runtime, _use('refused', unspent=True))
    seen = []

    def proof(caller, origin):
        seen.append(caller)
        return dict(pane=origin['pid'], pane_start=origin['start'], filer=7, filer_start='9')

    monkeypatch.setattr(request_queue, 'own_proof', proof)
    monkeypatch.setattr(request_queue.durable, 'replace_file', original)
    path = request_queue.enqueue(runtime, 'relaunch', _marked(resume=False))
    assert seen == ['uhura']
    assert path.is_file()


def test_dispatch_refuses_a_bad_route_before_the_seat():
    called = []

    def seat(name):
        called.append(name)
        raise AssertionError('seat')

    service = SimpleNamespace(seat=seat)
    meta = dict(route=counted_approval.ROUTE, approval='ord-approval', caller_proof=dict(pane=1),
                caller_origin=dict(pane=1), expected_handoff='ord-reply')
    assert counted_approval.dispatch_refusal(
        service, dict(seat='spock', resume=False, route='other'), meta) == counted_approval.REFUSED
    assert counted_approval.dispatch_refusal(
        service, dict(seat='spock', resume=True, route=counted_approval.ROUTE), meta) == counted_approval.REFUSED
    incomplete = dict(meta)
    del incomplete['expected_handoff']
    assert counted_approval.dispatch_refusal(
        service, dict(seat='spock', resume=False, route=counted_approval.ROUTE), incomplete) == counted_approval.REFUSED
    assert called == []


def test_a_marked_act_does_not_fall_through_to_the_direct_caller(monkeypatch):
    monkeypatch.setattr(tended_access, 'caller', lambda: 'spock')
    monkeypatch.setattr(request_queue, 'launch_binding', lambda _seat: dict(pane='%1', pid=1))
    monkeypatch.setattr(request_queue, 'own_proof', lambda _name, _origin: dict(pane=1))
    seat = SimpleNamespace(name='spock', ship=SimpleNamespace(seats={'spock': SimpleNamespace(role='systems')}))
    marked = SimpleNamespace(approval='ord-approval', direct=True,
                             metadata=dict(route=counted_approval.ROUTE, approval='ord-approval'))
    assert handoff_refresh._can_take_over(seat, marked) is False
    assert handoff_refresh._can_take_over(seat, SimpleNamespace(direct=True, metadata={})) is True
    assert counted_approval.bound_refusal(seat, marked, None, object()) == counted_approval.REFUSED


def test_a_renewed_handoff_on_a_later_launch_is_a_nested_publication(world, monkeypatch):
    w = world
    clock = clocked(monkeypatch)
    request, first = explicit_proved(w, monkeypatch)
    prior = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert prior['handoff'] == first.id and 'publication' not in prior
    old_launch = dict(prior['launch'])
    launched = retarget(w, monkeypatch, AT + timedelta(seconds=30))
    clock[0] = AT + timedelta(seconds=40)
    receipt(w, request, launched)
    clock[0] = AT + timedelta(seconds=50)
    second = second_proved(w, request)
    hold = delivery_hold.load(w.svc.runtime, w.seat.name)
    proof = hold['publication']
    new = dict(pane=launched.pane, pid=launched.pid, at=launched.at)
    assert hold['handoff'] == first.id and hold['launch'] == old_launch and hold['state'] == 'holding'
    assert proof['kind'] == delivery_hold.RESUME_KIND and proof['handoff'] == second.id
    assert 'clear_report' not in proof
    assert delivery_hold.publication(hold, first.id) is None
    assert delivery_hold.publication(hold, second.id) == proof
    assert delivery_hold.current_resume(hold, new) == proof
    assert delivery_hold.current_resume(hold, old_launch) is None
    assert delivery_hold.active(w.svc.runtime, w.svc.store, w.seat.name, now=clock[0]) is None
    with pytest.raises(ShipError, match='does not match the joined record and last turn'):
        compaction.current_reply(w.seat, w.svc.store, [second], set())
    clock[0] = datetime.fromisoformat(hold['until']) + timedelta(seconds=1)
    again = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert again['state'] == 'holding' and again['launch'] == old_launch
    assert again['publication']['handoff'] == second.id
    assert delivery_hold.active(w.svc.runtime, w.svc.store, w.seat.name, now=clock[0]) is None


def test_a_changed_launch_without_an_index_receipt_writes_nothing(world, monkeypatch):
    """A reported request is not among the open roots, so a resume writes no receipt for it.

    The renewal still requires a receipt that is already on file. A missing one does not count, and this does
    not add one. The smallest remedy, not implemented, is to receipt the journal's compaction request when a
    resume launch indexes its opening, even when that request is closed.
    """
    w = world
    clock = clocked(monkeypatch)
    request, first = explicit_proved(w, monkeypatch)
    retarget(w, monkeypatch, AT + timedelta(seconds=30))
    clock[0] = AT + timedelta(seconds=50)
    second_proved(w, request)
    hold = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert hold['handoff'] == first.id and 'publication' not in hold


def test_a_renewal_after_the_original_window_writes_nothing(world, monkeypatch):
    """The hold's window is ten minutes from the first handoff and is not extended.

    A same-launch replacement does not read that deadline, so this changes the launch as well. Past the window
    the nested proof is not written. The smallest remedy, not implemented, is a separate immutable proof that
    is not the delivery hold.
    """
    w = world
    clock = clocked(monkeypatch)
    request, _first = explicit_proved(w, monkeypatch)
    until = datetime.fromisoformat(delivery_hold.load(w.svc.runtime, w.seat.name)['until'])
    clock[0] = until + timedelta(seconds=1)
    retarget(w, monkeypatch, AT + timedelta(seconds=30))
    second_proved(w, request, body='Synthetic late handoff')
    hold = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert hold['state'] == 'holding' and 'publication' not in hold
    assert delivery_hold.active(w.svc.runtime, w.svc.store, w.seat.name, now=clock[0]) is None


def test_the_same_launch_replaces_without_a_resume_kind(world, monkeypatch):
    w = world
    clock = clocked(monkeypatch)
    request, first = explicit_proved(w, monkeypatch)
    clock[0] = AT + timedelta(seconds=20)
    second = second_proved(w, request)
    hold = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert hold['handoff'] == first.id
    assert hold['publication']['handoff'] == second.id and 'kind' not in hold['publication']
    hold['publication']['launch'] = dict(hold['launch'], pane='%9')
    delivery_hold.save(w.svc.runtime, w.seat.name, hold)
    with pytest.raises(ShipError, match='delivery hold unreadable'):
        delivery_hold.load(w.svc.runtime, w.seat.name)


def test_a_knowable_refusal_leaves_the_launch_up(world, monkeypatch):
    seat = world.seat
    monkeypatch.setattr(program_rollout, 'require_launch', lambda _seat: None)
    monkeypatch.setattr(recovery, 'require_clear', lambda _seat: None)
    monkeypatch.setattr(seat, '_accept_pool', lambda *_args, **_kwargs: None)

    def bound(_seat):
        raise ShipError('write bound')

    monkeypatch.setattr(write_bound, 'require_clear', bound)
    monkeypatch.setattr(type(seat), '_retire_window', _forbid('window retired'))
    path = seat.trusted / 'launch.json'
    before = path.read_bytes()
    launched = seat.launched()
    with pytest.raises(FreshPreflight, match='write bound'):
        with seat._scoped_destination(resume=False):
            seat._end_down(launched, None, None, {}, True)
    assert path.read_bytes() == before
    assert seat.launched() == launched


def test_a_resume_and_a_missing_destination_are_not_preflighted(world):
    seat = world.seat
    assert seat._fresh_preflight_due(True) is False
    with seat._scoped_destination(resume=True):
        assert seat._fresh_preflight_due(True) is False
    assert seat._fresh_preflight_due(True) is False
    with seat._scoped_destination(resume=False):
        assert seat._fresh_preflight_due(False) is False


def test_only_this_ticks_transition_clears_while_the_launch_is_up(world, monkeypatch):
    seat = world.seat
    source = compaction.launch_key(seat)
    data = compaction.new()
    written = dict(source=source, generation=data['generation'], handoff='ord-hand')
    data['transition'] = dict(written, witness='kept-out')
    compaction.save(seat.ship.runtime, seat.name, data)
    compaction._release_preflight(seat, written, ShipError('write bound'))
    cleared = compaction.load(seat.ship.runtime, seat.name)
    assert cleared['transition'] is None and cleared['reason'] == 'write bound'
    assert not cleared.get('reading_unknown')
    data = compaction.load(seat.ship.runtime, seat.name)
    data['transition'] = dict(written)
    compaction.save(seat.ship.runtime, seat.name, data)
    compaction._release_preflight(seat, dict(written, generation='other'), ShipError('no'))
    stayed = compaction.load(seat.ship.runtime, seat.name)
    assert stayed['transition']['generation'] == written['generation']
    assert stayed['transition']['handoff'] == 'ord-hand'
    assert not stayed.get('reading_unknown')
    monkeypatch.setattr(seat.tmux, 'pane', lambda _pane: SimpleNamespace(id='%1', pid=123, dead=True))
    assert seat.is_up is False
    compaction._release_preflight(seat, written, ShipError('down'))
    down = compaction.load(seat.ship.runtime, seat.name)
    assert down['transition']['handoff'] == 'ord-hand'
    assert not down.get('reading_unknown')


def test_the_preflight_admits_the_scoped_pool(world, monkeypatch):
    seat = world.seat
    seen = []

    def for_pool(self, name):
        seen.append(name)
        return self

    monkeypatch.setattr(type(seat.spec), 'for_pool', for_pool)
    monkeypatch.setattr(seat.ship, 'pool', lambda name: SimpleNamespace(name=name))
    monkeypatch.setattr(program_rollout, 'require_launch', lambda _seat: None)

    def accept(_spec, pool):
        if pool.name == 'other':
            raise ShipError('other pool refused')

    monkeypatch.setattr(seat, '_accept_pool', accept)
    path = seat.trusted / 'launch.json'
    before = path.read_bytes()
    with pytest.raises(FreshPreflight, match='other pool refused'):
        with seat._scoped_destination(resume=False, pool='other'):
            seat._preflight_fresh(seat.launched())
    assert seen == ['other']
    assert path.read_bytes() == before
