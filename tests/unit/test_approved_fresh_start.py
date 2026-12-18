"""One approved counted fresh start: the filing, the renewed publication, and a refusal before the stop."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import pytest

import quarterdeck.seat as seatmod
import quarterdeck.service as servicemod
from quarterdeck import (
    carriage_plan, cli, compaction, counted_approval, credential, delivery_hold, handoff_refresh,
    idle, launch_opening, post, program_rollout, provenance, recovery, request_queue, sandbox,
    tended_access, trusted_files, write_bound,
)
from quarterdeck.post_threads import INDEXED_LAUNCH_DETAIL, index_rows
from quarterdeck.seat import FreshPreflight
from quarterdeck.service import Service
from quarterdeck.ship import ShipError, load
from quarterdeck.tmux import Tmux
from tests.compaction_shapes import AT
from . import test_restart_input_proof as restart_proof
from .test_compaction_protocol import explicit_proved, ready, threshold, world
from .test_restart_input_proof import publish_reply, stand_in, went_ahead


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
        counted_approval.render(SimpleNamespace(ship=SimpleNamespace(seats={}), name='spock'))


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


def test_an_approved_relaunch_without_a_live_binding_writes_nothing(tmp_path, monkeypatch):
    """A runtime with no ship has nothing to bind. The route refuses before the proof and before any file."""
    runtime = tmp_path / 'runtime'
    monkeypatch.setattr(post, 'admission', lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(post, 'now', lambda: AT)
    monkeypatch.setattr(request_queue, 'own_proof', _forbid('own proof'))
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        request_queue.enqueue(runtime, 'relaunch', _marked(resume=False))
    assert not (runtime / 'requests').exists()


def test_a_spent_approval_refuses_and_an_unspent_refusal_without_a_binding_writes_nothing(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    monkeypatch.setattr(post, 'admission', lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(post, 'now', lambda: AT)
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
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        request_queue.enqueue(runtime, 'relaunch', _marked(resume=False))
    assert seen == []
    assert not (runtime / 'requests').exists()


def test_dispatch_returns_before_the_seat_is_read():
    called = []
    service = SimpleNamespace(seat=lambda name: called.append(name))
    answer = Service.relaunch_request(service, dict(seat='spock', resume=False, route='other'))
    assert answer == f'refused: spock: {counted_approval.REFUSED}'
    assert called == []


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
    """A resume launch receipts the journal's request only when an opening's index names it.

    This handoff is filed with no such receipt on file. A missing receipt does not count, and the publication
    is not invented. The request stays closed.
    """
    w = world
    clock = clocked(monkeypatch)
    request, first = explicit_proved(w, monkeypatch)
    retarget(w, monkeypatch, AT + timedelta(seconds=30))
    clock[0] = AT + timedelta(seconds=50)
    second_proved(w, request)
    hold = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert hold['handoff'] == first.id and 'publication' not in hold


def test_a_renewal_after_the_original_window_keeps_the_hold(world, monkeypatch):
    """Past the original window the same nested proof may be recorded. The hold is not revived.

    Its state, deadline and launch stay what they were. Ordinary delivery still sees nothing in force.
    """
    w = world
    clock = clocked(monkeypatch)
    request, first = explicit_proved(w, monkeypatch)
    prior = delivery_hold.load(w.svc.runtime, w.seat.name)
    until = prior['until']
    clock[0] = datetime.fromisoformat(until) + timedelta(seconds=1)
    launched = retarget(w, monkeypatch, AT + timedelta(seconds=30))
    receipt(w, request, launched)
    clock[0] = datetime.fromisoformat(until) + timedelta(seconds=2)
    second = second_proved(w, request, body='Synthetic late handoff')
    hold = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert hold['state'] == 'holding' and hold['until'] == until and hold['launch'] == prior['launch']
    assert hold['handoff'] == first.id
    assert hold['publication']['kind'] == delivery_hold.RESUME_KIND
    assert hold['publication']['handoff'] == second.id
    assert delivery_hold.published_reply(hold) == second.id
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
    monkeypatch.setattr(program_rollout, 'require_launch', lambda _seat, **_kwargs: None)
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
    path = seat.trusted / 'launch.json'
    before = path.read_bytes()
    with pytest.raises(FreshPreflight, match='no destination'):
        seat._end_down(seat.launched(), None, None, {}, True)
    assert path.read_bytes() == before
    assert seat._retirement_attempted is False


def test_only_this_ticks_transition_clears_while_the_launch_is_up(world, monkeypatch):
    seat = world.seat
    source = compaction.launch_key(seat)
    data = compaction.new()
    written = dict(source=source, generation=data['generation'], handoff='ord-hand', witness='kept-out')
    data['transition'] = dict(written)
    compaction.save(seat.ship.runtime, seat.name, data)
    compaction._release_preflight(seat, written, ShipError('write bound'))
    cleared = compaction.load(seat.ship.runtime, seat.name)
    assert cleared['transition'] is None and cleared['reason'] == 'write bound'
    assert not cleared.get('reading_unknown')
    data = compaction.load(seat.ship.runtime, seat.name)
    data['transition'] = dict(written)
    compaction.save(seat.ship.runtime, seat.name, data)
    compaction._release_preflight(seat, dict(written, witness='other'), ShipError('no'))
    other = compaction.load(seat.ship.runtime, seat.name)
    assert other['transition']['witness'] == 'kept-out'
    seat._retirement_attempted = True
    compaction._release_preflight(seat, written, ShipError('late'))
    uncertain = compaction.load(seat.ship.runtime, seat.name)
    assert uncertain['transition']['witness'] == 'kept-out'
    assert not uncertain.get('reading_unknown')
    seat._retirement_attempted = False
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
    calls = []

    def require(_seat, *, destination=None, pool=None):
        calls.append((destination.harness, pool.name))

    monkeypatch.setattr(program_rollout, 'require_launch', require)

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
    assert calls == [(seat.spec.harness, 'other')]
    assert path.read_bytes() == before


def _ship_roles(tmp_path, harness, provider, human=False, refresh=False, threshold=False):
    """The stand-in's ship, with the one systems seat, the one operations seat, a captain and the desk."""
    fresh = 'fresh_after_compactions = 2\n' if threshold else ''
    refresh_line = 'refresh = true\n' if refresh else ''
    (tmp_path / 'ship.toml').write_text(
        '[ship]\nname="synthetic"\n[pools.only]\n'
        f'provider="{provider}"\n[sessions.crew]\n'
        f"human={'true' if human else 'false'}\n"
        '[seats.worker]\nsession="crew"\nrole="systems"\n'
        f'harness="{harness}"\nmodel="synthetic-model"\npool="only"\n'
        f'{refresh_line}{fresh}'
        '[seats.kirk]\nsession="crew"\nrole="captain"\n'
        f'harness="{harness}"\nmodel="synthetic-model"\npool="only"\n'
        '[seats.uhura]\nsession="crew"\nrole="operations"\n'
        f'harness="{harness}"\nmodel="synthetic-model"\npool="only"\n'
        '[seats.desk]\nsession="crew"\nrole="desk"\n'
        f'harness="{harness}"\nmodel="synthetic-model"\npool="only"\n')
    return load(tmp_path)


def _filed(runtime):
    folder = runtime / 'requests'
    return sorted(path.name for path in folder.glob('*')) if folder.exists() else []


def _rebind(seat):
    """The ready binding after a post changed what the seat has incoming. The form's own fields do not move."""
    data = compaction.load(seat.ship.runtime, seat.name)
    _record, reading, _launched = compaction.current(seat)
    bound = compaction.binding(seat, data, reading)
    data['ready'] = bound
    data['attestation']['binding'] = bound
    compaction.save(seat.ship.runtime, seat.name, data)


def _stub_known_gates(monkeypatch, seat):
    """The gates before the carriage decision. The destination-aware launch check still receives its arguments."""
    monkeypatch.setattr(program_rollout, 'require_launch', lambda _seat, **_kwargs: None)
    monkeypatch.setattr(recovery, 'require_clear', lambda _seat: None)
    monkeypatch.setattr(write_bound, 'require_clear', lambda _seat: None)
    monkeypatch.setattr(seat, '_accept_pool', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(credential, 'reseed', lambda *_args, **_kwargs: [])


def test_empty_approval_and_both_flags_refuse_before_the_seat(monkeypatch):
    monkeypatch.setattr(cli, 'seat_of', _forbid('seat'))
    ship = SimpleNamespace(seat=lambda name: SimpleNamespace(name=name))
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        cli.relaunch(ship, 'spock', False, approval='')
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        cli.relaunch(ship, 'spock', False, approval_form=True, approval='ord-approval')


@pytest.mark.parametrize('shape', ['route only', 'approval only', 'origin only', 'empty approval',
                                  'counted handoff', 'malformed approval'])
def test_a_partial_or_conflicting_marker_refuses_before_a_file(tmp_path, monkeypatch, shape):
    runtime = tmp_path / 'runtime'
    monkeypatch.setattr(post, 'admission', lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(post, 'now', lambda: AT)
    monkeypatch.setattr(request_queue, 'own_proof', _forbid('own proof'))
    if shape == 'route only':
        data = _marked(resume=False, approval=None)
    elif shape == 'approval only':
        data = _marked(resume=False)
        data.pop('route')
    elif shape == 'origin only':
        data = dict(seat='spock', resume=False, caller='uhura', expected_handoff='ord-reply',
                    caller_origin=dict(pane='%1', pid=1, at=AT.isoformat(), harness='claude', start='1'))
    elif shape == 'empty approval':
        data = _marked(resume=False, approval='')
    elif shape == 'counted handoff':
        data = _marked(resume=False, counted_handoff='ord-other')
    else:
        data = _marked(resume=False, approval=1)
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        request_queue.enqueue(runtime, 'relaunch', data)
    assert not (runtime / 'requests').exists()


def test_a_lone_counted_handoff_is_an_ordinary_relaunch(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    monkeypatch.setattr(post, 'admission', lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(post, 'now', lambda: AT)
    monkeypatch.setattr(request_queue, 'own_proof', _forbid('own proof'))
    path = request_queue.enqueue(runtime, 'relaunch', dict(seat='spock', resume=False, counted_handoff='ord-reply'))
    payload = json.loads(path.read_text())
    assert payload['kind'] == 'relaunch' and 'route' not in payload
    assert payload['counted_handoff'] == 'ord-reply'


def test_one_approved_order_completes_once_and_replay_refuses(tmp_path, monkeypatch):
    """The form, the recorded order, enqueue, the reloaded request and dispatch, through one admission.

    A missing approval, the wrong role, the wrong target and the wrong revision write nothing. The same order
    does not complete twice.
    """
    monkeypatch.setattr(restart_proof, 'ship_with', _ship_roles)
    monkeypatch.setenv('QD_SEAT', 'uhura')
    assert tended_access.actor() is None
    r = stand_in(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    uhura = replace(r.seat.launched(), pane='%2', pid=202, start='9')
    uhura.write(trusted_files.path(runtime, 'uhura', trusted_files.LAUNCH))
    origin = counted_approval._launch_origin(r.ship, 'uhura')
    assert origin['pid'] == 202 and origin['start'] == '9'
    live = r.live

    def pane(self, ident):
        found = live['pane']
        return found if found is not None and found.id == ident else None

    def capture(self, *_args, **_kwargs):
        return live['text']

    def read_pane(self, ident, history=0, **_kwargs):
        found = pane(self, ident)
        return None if found is None or found.dead else (found, live['text'])

    monkeypatch.setattr(Tmux, 'pane', pane)
    monkeypatch.setattr(Tmux, 'capture', capture)
    monkeypatch.setattr(Tmux, 'read_pane', read_pane)
    store = post.Store(runtime)
    for _ in range(2):
        r.source.entry('system', {}, subtype='compact_boundary', compactMetadata=dict(trigger='manual'))
    compaction.tick(r.seat)
    data = compaction.load(runtime, 'worker')
    request = compaction.decode(data['request'])
    data['manual'] = compaction.GATE_UNKNOWN + ' (tool state unknown); choose an idle break'
    compaction.save(runtime, 'worker', data)
    hand = publish_reply(r, store, request, monkeypatch)
    compaction.arm(r.seat, **compaction.prepare_ready(r.seat, request.id, hand.id))
    r.source.assistant([dict(type='text', text='done')], 'end_turn')
    r.source.entry('system', {}, subtype='turn_duration', durationMs=1)
    r.tools = None
    execution = idle.execution

    def tools(seat, state):
        return replace(execution(seat, state), pending_tools=r.tools)

    monkeypatch.setattr(idle, 'execution', tools)
    compaction.tick(r.seat)
    assert '2/2: ' + compaction.GATE_UNKNOWN in compaction.status(r.seat)
    assert not live['killed']
    r.hand = hand
    seen = []

    def proof(caller, caller_origin):
        seen.append(caller)
        return dict(pane=caller_origin['pid'], pane_start=caller_origin['start'], filer=7, filer_start='9')

    monkeypatch.setattr(request_queue, 'own_proof', proof)
    assert provenance.provider_route(r.seat.pool)  # the operations launch kept the worker's route beside it
    form = cli.relaunch(r.ship, 'worker', False, approval_form=True)
    fields = counted_approval.parse(form)
    assert (fields['caller'], fields['target'], fields['reply']) == ('uhura', 'worker', hand.id)

    def ask(approval, seat='worker'):
        request_queue.enqueue(runtime, 'relaunch', dict(
            seat=seat, resume=False, route=counted_approval.ROUTE, approval=approval, caller='uhura',
            caller_origin=origin, expected_handoff=hand.id, origin=request_queue.launch_binding(r.seat)))

    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        request_queue.enqueue(runtime, 'relaunch', dict(
            seat='worker', resume=False, route=counted_approval.ROUTE, caller='uhura',
            caller_origin=origin, expected_handoff=hand.id))
    assert seen == [] and _filed(runtime) == []
    bad = store.new('order', 'worker', post.SHIP, form)
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        ask(bad.id)
    assert seen == [] and _filed(runtime) == []
    _rebind(r.seat)
    good = store.new('order', 'kirk', post.SHIP, form)
    assert counted_approval.order_matches(r.seat, good)
    journal = compaction.load(runtime, 'worker')
    kept = journal['manual_revision']
    journal['manual_revision'] = 'not-this-revision'
    compaction.save(runtime, 'worker', journal)
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        ask(good.id)
    assert seen == [] and _filed(runtime) == []
    journal = compaction.load(runtime, 'worker')
    journal['manual_revision'] = kept
    compaction.save(runtime, 'worker', journal)
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        ask(good.id, seat='kirk')
    assert seen == [] and _filed(runtime) == []
    filed = []

    def filing(runtime_path, kind, **data):
        path = request_queue.enqueue(runtime_path, kind, data)
        filed.append(path)
        return path.name

    monkeypatch.setattr(servicemod, 'request', filing)
    assert cli.relaunch(r.ship, 'worker', False, approval=good.id) == filed[0].name
    assert seen == ['uhura']
    path = filed[0]
    payload = json.loads(path.read_text())
    meta = request_queue.metadata(path)
    assert payload == dict(kind='relaunch', seat='worker', resume=False, route=counted_approval.ROUTE)
    assert meta['approval'] == good.id and meta['caller'] == 'uhura' and meta['expected_handoff'] == hand.id
    assert meta['caller_proof']['pane'] == meta['caller_origin']['pid']
    assert meta['caller_proof']['pane_start'] == meta['caller_origin']['start']
    assert 'caller_proof' not in payload
    admitted = []
    real_admit = counted_approval.require_admission

    def admit(seat, acting):
        admitted.append(getattr(acting, 'approval', None))
        return real_admit(seat, acting)

    monkeypatch.setattr(counted_approval, 'require_admission', admit)
    service = Service(r.ship, r.seat.tmux)
    monkeypatch.setattr(service, 'seat', lambda _name: r.seat)
    service.request_path = path
    service.request_metadata = dict(meta)
    try:
        proof_line = service.relaunch_request(payload)
        assert went_ahead(hand) in proof_line
        assert live['killed'] == ['%1'] and len(r.launches) == 1
        assert admitted == [good.id]
        [use] = handoff_refresh.records(runtime)
        assert (use['phase'], use['order'], use['handoff'], use['approval']) == (
            'done', hand.re, hand.id, good.id)
        again = service.relaunch_request(payload)
        assert again == f'refused: worker: {counted_approval.REFUSED}'
        assert live['killed'] == ['%1'] and len(r.launches) == 1
    finally:
        service.ledger.close()
    seen.clear()
    before = _filed(runtime)
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        ask(good.id)
    assert seen == [] and _filed(runtime) == before


def test_an_indexed_resume_receipts_the_closed_request_when_the_opening_settles(world, monkeypatch):
    """The opening's index names the journal request. Settlement receipts that request and does not open it.

    A request the store does not hold is not receipted. A launch with no resume receipts nothing.
    """
    w = world
    clocked(monkeypatch)
    request, first = explicit_proved(w, monkeypatch)
    assert w.svc.store.is_open(request) is False
    launched = retarget(w, monkeypatch, AT + timedelta(seconds=30))
    rows = index_rows(w.svc.store, (first,), (), frozenset(), seat=w.seat.name)
    assert request.id in {row.id for row in rows}
    found = launch_opening.indexed_request(w.seat, rows, launched.resume)
    assert found is not None and found.id == request.id
    launch_opening.prepare(w.seat, launched, 'synthetic opening', indexed_request=found.id)
    owner = launch_opening.Owner(w.seat, launched)
    launch_opening.settle_carried(owner)
    attempts = post.Attempts(w.svc.runtime)
    accepted = [one for one in attempts.for_message(request.id) if one.accepted]
    assert any(one.result == 'launch' and one.detail == INDEXED_LAUNCH_DETAIL for one in accepted)
    assert w.svc.store.is_open(request) is False
    owner.save(indexed_request='ord-not-a-request')
    launch_opening.settle_carried(owner)
    assert attempts.for_message('ord-not-a-request') == []
    bare = replace(launched, resume=None)
    before = len(attempts.for_message(request.id))
    launch_opening.receipt_indexed(w.seat, bare, request)
    assert len(attempts.for_message(request.id)) == before


def test_an_expired_resume_stays_current_and_is_borne_after_retirement(world, monkeypatch):
    """An expired never-started hold may take the same nested proof. Expiry does not publish it for delivery.

    While the launch is up the reply is still current. Once that launch is gone, the proved ending and the
    journal's transition carry it.
    """
    w = world
    clock = clocked(monkeypatch)
    request, _first = explicit_proved(w, monkeypatch)
    launched = retarget(w, monkeypatch, AT + timedelta(seconds=30))
    clock[0] = AT + timedelta(seconds=40)
    receipt(w, request, launched)
    held = delivery_hold.load(w.svc.runtime, w.seat.name)
    held['state'] = 'expired'
    delivery_hold.save(w.svc.runtime, w.seat.name, held)
    clock[0] = AT + timedelta(seconds=50)
    second = second_proved(w, request, body='Synthetic expired handoff')
    hold = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert hold['state'] == 'expired' and hold['until'] == held['until'] and hold['launch'] == held['launch']
    assert delivery_hold.published_reply(hold) is None
    assert delivery_hold.current_resume(hold)['handoff'] == second.id
    w.source[0].finish()
    assert handoff_refresh.still_current(w.seat, second.id)
    ending = compaction._ending_launch(w.seat)
    journal = compaction.load(w.svc.runtime, w.seat.name)
    monkeypatch.setattr(w.seat, 'launched', lambda: None)
    launch = {key: ending[key] for key in compaction.LAUNCH_KEYS}
    assert compaction._resume_borne(
        w.seat, hold, hold['publication'], request, journal, ending, launch) is True


def test_a_cancelled_hold_does_not_take_a_resume_publication(world, monkeypatch):
    w = world
    clock = clocked(monkeypatch)
    request, _first = explicit_proved(w, monkeypatch)
    held = delivery_hold.load(w.svc.runtime, w.seat.name)
    held['state'] = 'cancelled'
    delivery_hold.save(w.svc.runtime, w.seat.name, held)
    launched = retarget(w, monkeypatch, AT + timedelta(seconds=30))
    clock[0] = AT + timedelta(seconds=40)
    receipt(w, request, launched)
    clock[0] = AT + timedelta(seconds=50)
    second_proved(w, request)
    hold = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert hold['state'] == 'cancelled'
    assert hold.get('publication', {}).get('kind') != delivery_hold.RESUME_KIND
    assert delivery_hold.current_resume(hold) is None
    assert delivery_hold.published_reply(hold) is None


def test_an_older_request_with_no_hold_is_refused_without_waiting(world, monkeypatch):
    w = world
    request = threshold(w)
    launched = w.seat.launched()
    replace(launched, at=(request.at + timedelta(hours=1)).isoformat()).write(w.seat.trusted / 'launch.json')
    message = w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Synthetic unposted handoff', re=request.id)
    slept = []
    monkeypatch.setattr(delivery_hold, 'sleep', lambda *_args, **_kwargs: slept.append(True))
    proof = dict(turn=dict(input_at=request.at.isoformat(), start='1'))
    assert delivery_hold.confirmed(w.svc.runtime, message, proof) is False
    assert slept == []
    assert delivery_hold.load(w.svc.runtime, w.seat.name) is None


def test_an_opening_that_cannot_fit_refuses_before_retirement(world, monkeypatch):
    seat = world.seat
    _stub_known_gates(monkeypatch, seat)

    def preview(*_args, **_kwargs):
        return SimpleNamespace(in_hand=True, text='synthetic', rows=(), header='', history=None)

    monkeypatch.setattr(seat, 'carriage_preview', preview)

    def refuse(_planned):
        raise carriage_plan.ImpossibleBudget('opening will not fit')

    monkeypatch.setattr(carriage_plan, 'fits', refuse)
    path = seat.trusted / 'launch.json'
    before = path.read_bytes()
    with pytest.raises(FreshPreflight, match='opening will not fit'):
        with seat._scoped_destination(resume=False):
            seat._end_down(seat.launched(), None, None, {}, True)
    assert path.read_bytes() == before
    assert seat._retirement_attempted is False


def test_a_jailed_destinations_own_work_refuses_before_retirement(world, monkeypatch):
    seat = world.seat
    _stub_known_gates(monkeypatch, seat)
    monkeypatch.setattr(seat.ship, 'jailed', lambda *_args, **_kwargs: True)
    calls = []

    def refuse(ship, name, spec):
        calls.append((name, spec.harness))
        raise ShipError('jailed work')

    monkeypatch.setattr(sandbox, 'refuse_own_work', refuse)
    path = seat.trusted / 'launch.json'
    before = path.read_bytes()
    with pytest.raises(FreshPreflight, match='jailed work'):
        with seat._scoped_destination(resume=False):
            seat._end_down(seat.launched(), None, None, {}, True)
    assert calls == [(seat.name, seat.spec.harness)]
    assert path.read_bytes() == before
    assert seat._retirement_attempted is False


def test_an_approved_refusal_is_unspent_only_before_the_window(world, monkeypatch):
    seat = world.seat
    monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: True)
    launch = compaction.key_for(seat.launched())
    assert handoff_refresh._approved_unspent(seat, launch) is True
    seat._retirement_attempted = True
    assert handoff_refresh._approved_unspent(seat, launch) is False
    seat._retirement_attempted = False
    seat._end_proof = dict(verb='fresh', retiring=True, ended=False)
    assert handoff_refresh._approved_unspent(seat, launch) is False
    seat._end_proof = None
    _stub_known_gates(monkeypatch, seat)

    def bound(_seat):
        raise ShipError('write bound')

    monkeypatch.setattr(write_bound, 'require_clear', bound)
    path = seat.trusted / 'launch.json'
    before = path.read_bytes()
    with pytest.raises(FreshPreflight, match='write bound'):
        with seat._scoped_destination(resume=False):
            seat._end_down(seat.launched(), None, None, {}, True)
    assert path.read_bytes() == before
    assert seat._retirement_attempted is False
    assert handoff_refresh._approved_unspent(seat, launch) is True
    seat._retirement_attempted = True
    assert handoff_refresh._approved_unspent(seat, launch) is False


def test_an_automatic_pool_refusal_releases_the_transition(world, monkeypatch):
    w = world
    ready(w)
    compaction.tick(w.seat)
    assert w.calls == []
    w.source[0].result()
    compaction.tick(w.seat)
    assert w.calls == []
    w.source[0].finish()

    def refuse(*_args, **_kwargs):
        raise ShipError('pool refused')

    monkeypatch.setattr(w.seat, '_accept_pool', refuse)
    compaction.tick(w.seat)
    data = compaction.load(w.svc.runtime, w.seat.name)
    assert data['transition'] is None and data['reason'] == 'pool refused'
    assert not data.get('reading_unknown')
    assert w.calls == []


def _install_kill(monkeypatch, seat):
    killed = []
    live = {'pane': seat.tmux.pane(seat.launched().pane)}

    def kill_window(ident, *, expected_pid=None):
        killed.append(ident)
        live['pane'] = None

    monkeypatch.setattr(seat.tmux, 'kill_window', kill_window)
    monkeypatch.setattr(seat.tmux, 'pane', lambda _ident: live['pane'])
    return killed


def test_a_renewed_handoff_is_carried_through_the_real_retirement(world, monkeypatch):
    """Past the original window the nested proof is what the fresh start carries, through the real down boundary.

    The world's stand-in down is not this path. The preview runs before the window, and the pane is closed after it.
    """
    w = world
    clock = clocked(monkeypatch)
    request, first = explicit_proved(w, monkeypatch)
    prior = delivery_hold.load(w.svc.runtime, w.seat.name)
    until = datetime.fromisoformat(prior['until'])
    launched = retarget(w, monkeypatch, AT + timedelta(seconds=30))
    clock[0] = until + timedelta(seconds=1)
    receipt(w, request, launched)
    clock[0] = until + timedelta(seconds=2)
    second = second_proved(w, request, body='Synthetic renewed handoff')
    assert delivery_hold.load(w.svc.runtime, w.seat.name)['handoff'] == first.id
    w.source[0].finish()
    choice = compaction.current_reply(w.seat, w.svc.store, [second], set())
    assert choice.handoff.id == second.id
    seen = {}
    real = w.seat.carriage_preview

    def preview(*args, **kwargs):
        result = real(*args, **kwargs)
        seen['brief_at'] = kwargs.get('brief_at')
        seen['text'] = result.text
        return result

    monkeypatch.setattr(w.seat, 'carriage_preview', preview)
    _stub_known_gates(monkeypatch, w.seat)
    killed = _install_kill(monkeypatch, w.seat)
    pane = w.seat.tmux.pane(w.seat.launched().pane)
    with w.seat._scoped_destination(resume=False):
        proof = w.seat._end_down(w.seat.launched(), pane, None, {}, True)
    assert 'Synthetic renewed handoff' in seen['text']
    assert isinstance(seen['brief_at'], datetime)
    assert killed == ['%1']
    assert w.seat._retirement_attempted is True
    assert 'down' in proof
    assert w.calls == []
