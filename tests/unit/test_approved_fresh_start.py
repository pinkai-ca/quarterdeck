"""One approved counted fresh start: the filing, the renewed publication, and a refusal before the stop."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import quarterdeck.seat as seatmod
import quarterdeck.service as servicemod
from quarterdeck import (
    approval_words, carriage_plan, cli, compaction, counted_approval, credential, delivery_hold, end_proof, handoff_refresh,
    idle, launch_opening, post, program_rollout, provenance, recovery, request_queue, sandbox,
    start_attempt, tended_access, trusted_files, write_bound,
)
from quarterdeck.door import Door
from quarterdeck.harness.base import Screen
from quarterdeck.harness.types import ActiveTool
from quarterdeck.post_threads import INDEXED_LAUNCH_DETAIL, index_rows
from quarterdeck.seat import FreshPreflight
from quarterdeck.service import Service
from quarterdeck.ship import ShipError, load
from quarterdeck.tmux import Tmux, ship_socket
from tests.compaction_shapes import AT
from . import test_restart_input_proof as restart_proof
from .test_compaction_protocol import cleared, explicit_proved, proved_handoff, ready, threshold, world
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


def _post_clock(monkeypatch, moment):
    clock = [moment]
    monkeypatch.setattr(post, 'now', lambda: clock[0])
    return clock


def _proof_stubs(monkeypatch, w):
    """The pane-ancestry stand-in proved_handoff uses. The test process descends from no pane."""
    monkeypatch.setattr(delivery_hold, '_seat', lambda ship, name: w.seat)
    monkeypatch.setattr(delivery_hold, '_seat_at', lambda runtime, name: w.seat)
    monkeypatch.setattr(request_queue, 'own_proof', lambda seat_name, origin: dict(
        pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='9'))


def _indexed(w, root, launched):
    """Receipt the journal request through the opening's index. Nothing is opened and nothing is invented."""
    rows = index_rows(w.svc.store, (root,), (), frozenset(), seat=w.seat.name)
    found = launch_opening.indexed_request(w.seat, rows, launched.resume)
    assert found is not None and found.id == compaction._request(w.seat.name, compaction.load(
        w.svc.runtime, w.seat.name)).id
    launch_opening.prepare(w.seat, launched, 'synthetic opening', indexed_request=found.id)
    launch_opening.settle_carried(launch_opening.Owner(w.seat, launched))
    return found


def _filing_clock(monkeypatch):
    mono = [0.0]
    monkeypatch.setattr(delivery_hold, 'monotonic', lambda: mono[0])
    return mono


def test_the_form_is_exact_and_a_short_text_fits_without_a_directory(tmp_path):
    fields = {name: f'value-{name}' for name in counted_approval.FIELDS}
    body = counted_approval.canonical(fields)
    assert body == ('counted-start-approval\ncaller value-caller\ntarget value-target\nrequest value-request\n'
                    'reply value-reply\nrevision value-revision\npane value-pane\npid value-pid\nat value-at\n'
                    'start value-start\nharness value-harness')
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
    with pytest.raises(ShipError, match=counted_approval.REFUSED) as error:
        cli.relaunch(ship, 'spock', False, cancel='*', approval='ord-approval')
    assert str(error.value) == approval_words.words('options')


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
    service = SimpleNamespace(seat=lambda name: called.append(name), ship=SimpleNamespace(seats={'spock': None}))
    answer = Service.relaunch_request(service, dict(seat='spock', resume=False, route='other'))
    assert answer == f'refused: spock: {approval_words.words("route")}'
    unknown = Service.relaunch_request(service, dict(seat='private-sentinel', resume=False, route='other'))
    assert unknown == f'refused: ?: {approval_words.words("route")}'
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
        service, dict(seat='spock', resume=False, route='other'), meta) == approval_words.words('route')
    assert counted_approval.dispatch_refusal(
        service, dict(seat='spock', resume=True, route=counted_approval.ROUTE), meta) == approval_words.words('incompatible')
    incomplete = dict(meta)
    del incomplete['expected_handoff']
    assert counted_approval.dispatch_refusal(
        service, dict(seat='spock', resume=False, route=counted_approval.ROUTE), incomplete) == approval_words.words('metadata')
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
    assert counted_approval.bound_refusal(seat, marked, None, object()) == approval_words.words('caller-proof')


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
    assert seat._act_destination is None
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
    other = replace(seat.pool, name='other')
    monkeypatch.setattr(seat, 'ship', replace(seat.ship, pools={**seat.ship.pools, other.name: other}))
    monkeypatch.setattr(seat, 'spec', replace(seat.spec, pools=(*seat.spec.pools, other.name)))
    select = type(seat.spec).for_pool

    def for_pool(self, name):
        seen.append(name)
        return select(self, name)

    monkeypatch.setattr(type(seat.spec), 'for_pool', for_pool)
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


def _state_files(runtime):
    folder = runtime / 'request-state'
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
    with pytest.raises(ShipError, match=counted_approval.REFUSED) as error:
        cli.relaunch(ship, 'spock', False, approval='')
    assert str(error.value) == approval_words.words('id')
    with pytest.raises(ShipError, match=counted_approval.REFUSED) as error:
        cli.relaunch(ship, 'spock', False, approval_form=True, approval='ord-approval')
    assert str(error.value) == approval_words.words('both')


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


def test_one_approved_order_completes_once_and_replay_refuses(tmp_path, monkeypatch, request):
    """The form, the recorded order, enqueue, the reloaded request and dispatch, through one admission.

    A missing approval, the wrong role, the wrong target and the wrong revision write nothing. The same order
    does not complete twice.
    """
    keep = request.addfinalizer
    monkeypatch.setattr(restart_proof, 'ship_with', _ship_roles)
    monkeypatch.setenv('QD_SEAT', 'uhura')
    assert tended_access.actor() is None
    real_seat_of = cli.seat_of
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

    read_sockets = []

    def read_pane(self, ident, history=0, **_kwargs):
        read_sockets.append(self.socket)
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
    assert request.at < hand.at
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
    private = Tmux.private(Path('/tmp'), use_environment=False)
    keep(private.close)
    monkeypatch.setenv('QD_TMUX_SOCKET', private.socket)
    seated = []
    real_seat = counted_approval._enqueue_seat

    def spy_seat(runtime_path, name):
        seat = real_seat(runtime_path, name)
        seated.append(seat)
        return seat

    monkeypatch.setattr(counted_approval, '_enqueue_seat', spy_seat)
    assert provenance.provider_route(r.seat.pool)  # the operations launch kept the worker's route beside it
    chosen = Tmux.for_ship(r.ship).socket
    assert read_sockets == []
    with monkeypatch.context() as form_patch:
        form_patch.setattr(cli, 'seat_of', real_seat_of)
        form = cli.relaunch(r.ship, 'worker', False, approval_form=True)
    assert read_sockets == [chosen] and not seen and not _filed(runtime)
    assert not _state_files(runtime) and not handoff_refresh.records(runtime)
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
    with pytest.raises(ShipError, match=counted_approval.REFUSED) as error:
        ask(bad.id)
    assert str(error.value) == approval_words.words('issuer')
    assert seen == [] and _filed(runtime) == []
    _rebind(r.seat)
    good = store.new('order', 'kirk', post.SHIP, form)
    assert counted_approval.order_matches(r.seat, good)
    journal = compaction.load(runtime, 'worker')
    kept = journal['manual_revision']
    journal['manual_revision'] = 'not-this-revision'
    compaction.save(runtime, 'worker', journal)
    with pytest.raises(ShipError, match=counted_approval.REFUSED) as error:
        ask(good.id)
    assert str(error.value) == approval_words.words('manual-revision')
    assert seen == [] and _filed(runtime) == []
    journal = compaction.load(runtime, 'worker')
    journal['manual_revision'] = kept
    compaction.save(runtime, 'worker', journal)
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        ask(good.id, seat='kirk')
    assert seen == [] and _filed(runtime) == [] and _state_files(runtime) == []
    bound = request_queue.launch_binding(r.seat)

    def ask_origin(origin):
        payload = dict(seat='worker', resume=False, route=counted_approval.ROUTE, approval=good.id, caller='uhura',
                       caller_origin=origin_caller, expected_handoff=hand.id)
        if origin is not None:
            payload['origin'] = origin
        request_queue.enqueue(runtime, 'relaunch', payload)

    origin_caller = counted_approval._launch_origin(r.ship, 'uhura')
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        ask_origin(None)
    dropped = dict(bound)
    dropped.pop('harness')
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        ask_origin(dropped)
    dropped = dict(bound)
    dropped.pop('start')
    with pytest.raises(ShipError, match=counted_approval.REFUSED):
        ask_origin(dropped)
    with pytest.raises(ShipError, match=counted_approval.REFUSED) as error:
        ask_origin(dict(bound, pane='%9'))
    assert str(error.value) == approval_words.words('origin')
    assert seen == [] and _filed(runtime) == [] and _state_files(runtime) == []
    assert read_sockets == [chosen]  # no additional screen for rejected orders
    # Check the same turn and binding that filing will read.
    candidate, why = handoff_refresh.explicit_handoff(r.seat, store, expected=hand.id)
    assert candidate is not None, why
    assert compaction.manual_ready_refusal(r.seat, compaction.load(runtime, 'worker'), store,
                                           candidate, live['screens'][0]) is None
    filed = []

    def filing(runtime_path, kind, **data):
        path = request_queue.enqueue(runtime_path, kind, data)
        filed.append(path)
        return path.name

    monkeypatch.setattr(servicemod, 'request', filing)
    assert cli.relaunch(r.ship, 'worker', False, approval=good.id) == filed[0].name
    assert seen == ['uhura']
    assert seated and all(one.tmux.socket == chosen for one in seated)
    assert chosen != str(runtime / 'tmux.sock') and chosen != str(ship_socket(r.ship))
    assert read_sockets == [chosen, chosen]  # filing must obtain its own reading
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
        assert again == f'refused: worker: {approval_words.words("origin")}'
        assert live['killed'] == ['%1'] and len(r.launches) == 1
    finally:
        service.ledger.close()
    seen.clear()
    before = _filed(runtime)
    with pytest.raises(ShipError, match=counted_approval.REFUSED) as error:
        ask(good.id)
    assert str(error.value) == approval_words.words('spent')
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


def _renewal_drop(w, monkeypatch, *, indexed):
    """An open request older than this resume, and a proved handoff that has not been filed yet."""
    clock = _post_clock(monkeypatch, AT + timedelta(seconds=10))
    request = threshold(w)
    assert w.svc.store.is_open(request) and request.at == AT + timedelta(seconds=10)
    w.source[0].call()
    launched = retarget(w, monkeypatch, AT + timedelta(seconds=30))
    if indexed:
        clock[0] = AT + timedelta(seconds=40)
        _indexed(w, request, launched)
    clock[0] = AT + timedelta(seconds=50)
    _proof_stubs(monkeypatch, w)
    message = w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Synthetic filed renewal', re=request.id)
    assert delivery_hold.prove(w.svc.ship, message) is not None
    proof = delivery_hold.posting_proof(delivery_hold.proofs(w.svc.runtime) / f'{message.id}.json', message)
    assert proof is not None and delivery_hold.load(w.svc.runtime, w.seat.name) is None
    return request, message, proof


def _file_on_first_sleep(monkeypatch, w, message):
    mono = _filing_clock(monkeypatch)
    filed = []

    def sleep(seconds):
        mono[0] += seconds
        if not filed:
            filed.append(True)
            w.svc.store.write(message)

    monkeypatch.setattr(delivery_hold, 'sleep', sleep)
    return mono


def test_a_first_publication_renewal_confirms_while_it_is_filing(world, monkeypatch):
    """No hold before the drop is not a refusal. Filing may still arm the first one.

    The request is older than this launch, so only the proved indexed same-conversation renewal confirms it.
    """
    w = world
    request, message, proof = _renewal_drop(w, monkeypatch, indexed=True)
    mono = _file_on_first_sleep(monkeypatch, w, message)
    assert delivery_hold.confirmed(w.svc.runtime, message, proof) is True
    assert 0 < mono[0] < delivery_hold.PUBLICATION_SECONDS
    hold = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert 'publication' not in hold and 'kind' not in hold
    assert (hold['handoff'], hold['request'], hold['state']) == (message.id, request.id, 'holding')


def test_a_missing_receipt_is_not_confirmation(world, monkeypatch):
    """A first hold filed during the wait, with no index receipt, stays unconfirmed while time remains."""
    w = world
    _request, message, proof = _renewal_drop(w, monkeypatch, indexed=False)
    mono = _file_on_first_sleep(monkeypatch, w, message)
    assert delivery_hold.confirmed(w.svc.runtime, message, proof) is False
    assert mono[0] < delivery_hold.PUBLICATION_SECONDS
    hold = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert hold is not None and hold['handoff'] == message.id and hold['state'] == 'holding'


def test_an_unfiled_renewal_stays_pending_at_the_deadline(world, monkeypatch):
    """Nothing was published. The deadline ends the wait as pending and writes no hold."""
    w = world
    _request, message, proof = _renewal_drop(w, monkeypatch, indexed=True)
    mono = _filing_clock(monkeypatch)

    def sleep(_seconds):
        mono[0] = delivery_hold.PUBLICATION_SECONDS

    monkeypatch.setattr(delivery_hold, 'sleep', sleep)
    assert delivery_hold.confirmed(w.svc.runtime, message, proof) is delivery_hold.FILING_PENDING
    assert delivery_hold.load(w.svc.runtime, w.seat.name) is None


def test_a_confirmation_that_finishes_at_the_deadline_is_pending(world, monkeypatch):
    """The renewal would pass, and the last check finishes as the deadline does. Pending wins."""
    w = world
    request, message, proof = _renewal_drop(w, monkeypatch, indexed=True)
    mono = _file_on_first_sleep(monkeypatch, w, message)
    real = delivery_hold.proved

    def late(*args, **kwargs):
        found = real(*args, **kwargs)
        mono[0] = delivery_hold.PUBLICATION_SECONDS
        return found

    monkeypatch.setattr(delivery_hold, 'proved', late)
    assert delivery_hold.confirmed(w.svc.runtime, message, proof) is delivery_hold.FILING_PENDING
    hold = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert hold['handoff'] == message.id and hold['request'] == request.id


def test_a_resume_publication_is_typed_when_it_is_read(world, monkeypatch):
    """Reading a nested publication requires typed, ordered launches and a compaction owner.

    A string pid, equal launch times and a refresh owner are unreadable. The same bytes, put back, still name the
    renewed handoff.
    """
    w = world
    clock = clocked(monkeypatch)
    request, _first = explicit_proved(w, monkeypatch)
    launched = retarget(w, monkeypatch, AT + timedelta(seconds=30))
    clock[0] = AT + timedelta(seconds=40)
    receipt(w, request, launched)
    clock[0] = AT + timedelta(seconds=50)
    second = second_proved(w, request)
    target = delivery_hold.path(w.svc.runtime, w.seat.name)
    raw = target.read_bytes()

    def reject(mutate):
        data = json.loads(raw)
        mutate(data)
        target.write_text(json.dumps(data) + '\n')
        try:
            with pytest.raises(ShipError, match='delivery hold unreadable'):
                delivery_hold.load(w.svc.runtime, w.seat.name)
        finally:
            target.write_bytes(raw)

    def string_pid(data):
        data['publication']['launch']['pid'] = '9'

    def equal_times(data):
        data['publication']['launch']['at'] = data['publication']['prior_launch']['at']

    def refresh_owners(data):
        data['owner'] = 'refresh'
        data['publication']['owner'] = 'refresh'

    reject(string_pid)
    reject(equal_times)
    reject(refresh_owners)
    restored = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert restored['publication']['handoff'] == second.id
    assert target.read_bytes() == raw


def _stand_counted(seat):
    """The one systems seat, the one operations seat, and a captain who can send the approval."""
    spec = seat.ship.seats[seat.name]
    systems = replace(spec, role='systems')
    seat.ship.seats[seat.name] = systems
    seat.spec = systems
    seat.ship.seats['uhura'] = replace(spec, name='uhura', role='operations')
    seat.ship.seats['kirk'] = replace(spec, name='kirk', role='captain')
    caller = replace(seat.launched(), pane='%2', pid=202, start='9')
    caller.write(trusted_files.path(seat.ship.runtime, 'uhura', trusted_files.LAUNCH))
    return systems


def test_a_renewed_handoff_confirms_and_retires_through_its_index(world, monkeypatch):
    """Indexed carriage, admission and confirmation of a renewal, then the counted fresh start that retires it.

    A report that names the first handoff does not clear the nested proof. A missing receipt and a check that
    finishes on the deadline are the other tests. The ordinary carriage test keeps the manual receipt.
    """
    w = world
    clock = _post_clock(monkeypatch, AT + timedelta(seconds=1))
    request = threshold(w)
    assert w.svc.store.is_open(request) and request.at == AT + timedelta(seconds=1)
    w.source[0].call()
    clock[0] = AT + timedelta(seconds=2)
    _proof_stubs(monkeypatch, w)
    first = proved_handoff(w, request, monkeypatch, body='Synthetic first handoff')
    cleared(w, request, first)
    assert w.svc.store.is_open(request) is False and w.svc.store.is_open(first)
    armed = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert armed['handoff'] == first.id and 'publication' not in armed and armed.get('clear_report')
    original = dict(armed['launch'])
    parent_clear = armed['clear_report']
    launched = retarget(w, monkeypatch, AT + timedelta(seconds=3))
    clock[0] = AT + timedelta(seconds=3.5)
    assert _indexed(w, first, launched).id == request.id
    clock[0] = AT + timedelta(seconds=4)
    second = w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Synthetic indexed renewal', re=request.id)
    assert delivery_hold.prove(w.svc.ship, second) is not None
    proof = delivery_hold.posting_proof(delivery_hold.proofs(w.svc.runtime) / f'{second.id}.json', second)
    assert proof is not None and 'publication' not in delivery_hold.load(w.svc.runtime, w.seat.name)
    mono = _file_on_first_sleep(monkeypatch, w, second)
    assert delivery_hold.confirmed(w.svc.runtime, second, proof) is True
    assert 0 < mono[0] < delivery_hold.PUBLICATION_SECONDS
    hold = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert hold['launch'] == original and hold['handoff'] == first.id and hold['state'] == 'holding'
    assert hold['publication']['kind'] == delivery_hold.RESUME_KIND
    assert hold['publication']['handoff'] == second.id and 'clear_report' not in hold['publication']
    assert hold.get('clear_report') == parent_clear
    stale = w.svc.store.prepare('report', w.seat.name, post.SHIP,
                                f'Handoff: {first.id}\nProtected work: none open', re=request.id)
    assert delivery_hold.prove(w.svc.ship, stale) is not None
    w.svc.store.write(stale)
    stayed = delivery_hold.load(w.svc.runtime, w.seat.name)
    assert 'clear_report' not in stayed['publication'] and stayed.get('clear_report') == parent_clear
    clock[0] = AT + timedelta(seconds=4.5)
    fresh = cleared(w, request, second)
    published = delivery_hold.load(w.svc.runtime, w.seat.name)
    fresh_clear = delivery_hold.digest(fresh)
    assert published['publication']['clear_report'] == fresh_clear
    assert fresh_clear != delivery_hold.digest(stale) and fresh_clear != parent_clear
    assert published.get('clear_report') == parent_clear and w.svc.store.is_open(second)
    chosen, why = handoff_refresh.explicit_handoff(w.seat)
    assert why is None and chosen[1].id == second.id and chosen[2]['kind'] == delivery_hold.RESUME_KIND
    assert chosen[2]['clear_report'] == fresh_clear
    monkeypatch.setattr(Door, 'screen', lambda _self: Screen('synthetic', '', working=False))
    act = compaction.prepare_ready(w.seat, request.id, second.id)
    assert compaction.arm(w.seat, **act)
    w.source[0].result()
    w.source[0].finish()
    execution = idle.execution

    def tools(seat, state):
        return replace(execution(seat, state), pending_tools=None)

    monkeypatch.setattr(idle, 'execution', tools)
    compaction.tick(w.seat)
    data = compaction.load(w.svc.runtime, w.seat.name)
    assert data['manual'].startswith(compaction.GATE_UNKNOWN) and data.get('ready') and data['transition'] is None
    assert w.calls == []
    _stand_counted(w.seat)
    _rebind(w.seat)
    again, why = handoff_refresh.explicit_handoff(w.seat)
    assert why is None and again[1].id == second.id and again[2]['turn'] == chosen[2]['turn']
    with monkeypatch.context() as preview:
        preview.setattr(w.seat, 'join', _forbid('publish join'))
        preview.setattr(w.seat, 'record', _forbid('discover resume record'))
        preview.setattr('quarterdeck.record_owner.register', _forbid('register record'))
        form = counted_approval.render(w.seat)
    assert form == counted_approval.canonical(counted_approval.binding(w.seat))
    good = w.svc.store.new('order', 'kirk', post.SHIP, form)
    assert counted_approval.order_matches(w.seat, good)
    origin = counted_approval._launch_origin(w.seat.ship, 'uhura')
    caller_proof = dict(pane=origin['pid'], pane_start=origin['start'], filer=7, filer_start='9')
    acting = SimpleNamespace(
        approval=good.id, handoff=second.id, admission_candidate=again, admission_revision=again[2]['turn'],
        admission_uses=[], metadata=dict(
            route=counted_approval.ROUTE, approval=good.id, caller='uhura', caller_origin=origin,
            caller_proof=caller_proof, expected_handoff=second.id))
    screen = Door(w.seat).screen()
    assert counted_approval.takeover_allowed(w.seat, acting)
    assert counted_approval.bound_refusal(w.seat, acting, w.svc.store, screen, again) is None
    # A form and a matching order cannot preserve readiness past a changed final reading.
    with monkeypatch.context() as drift:
        drift.setattr(idle, 'execution', lambda seat, state: replace(
            tools(seat, state), active_tools=(ActiveTool('private-sentinel'),)))
        with pytest.raises(ShipError) as error:
            counted_approval.require_admission(w.seat, acting)
        assert str(error.value) == approval_words.words('active-tools')
        assert not handoff_refresh.records(w.svc.runtime) and not w.calls
    counted_approval.require_admission(w.seat, acting)
    w.seat._counted_act = acting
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
        proof_line = w.seat._end_down(w.seat.launched(), pane, None, {}, True)
    assert 'Synthetic indexed renewal' in seen['text']
    assert isinstance(seen['brief_at'], datetime)
    assert killed == ['%1']
    assert w.seat._retirement_attempted is True
    assert 'down' in proof_line
    assert w.calls == []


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
    monkeypatch.setattr(seat, 'spec', replace(seat.spec, sandbox=True))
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


def test_a_fresh_only_conversion_is_preflighted_as_the_declaration(world, monkeypatch):
    """A destination that still says resume, while the seat can only start fresh, is preflighted.

    The harness is the declaration's. An unchecked destination string does not replace it. An ordinary resume and a
    down stay as they were.
    """
    seat = world.seat
    with seat._scoped_destination(resume=True):
        assert seat._fresh_preflight_due(True) is False
    monkeypatch.setattr(seat, 'fresh_only_reason', lambda: 'a hand starts fresh on every launch')
    seen = []

    def require(_seat, *, destination=None, pool=None):
        seen.append(destination.harness)
        raise ShipError('release held')

    monkeypatch.setattr(program_rollout, 'require_launch', require)
    monkeypatch.setattr(type(seat), '_retire_window', _forbid('window retired'))
    declared = seat.declaration.for_pool(seat.pool.name).harness
    with pytest.raises(FreshPreflight, match='release held'):
        with seat._scoped_destination(resume=True, harness='unchecked-string'):
            assert seat._fresh_preflight_due(True) is True
            seat._end_down(seat.launched(), None, None, {}, True)
    assert seen == [declared]
    assert seat._retirement_attempted is False
    assert seat._fresh_preflight_due(False) is False


def test_a_fresh_only_disagreement_keeps_the_declaration_harness(world, monkeypatch):
    """The jailed check and the adapter read the harness that will launch, not the destination string."""
    seat = world.seat
    _stub_known_gates(monkeypatch, seat)
    monkeypatch.setattr(seat, 'fresh_only_reason', lambda: 'a hand starts fresh on every launch')
    monkeypatch.setattr(seat, 'spec', replace(seat.spec, sandbox=True))
    calls, read = [], []
    real = seat._adapter_for

    def adapter(spec, *, pool=None):
        read.append(spec.harness)
        return real(spec, pool=pool)

    def refuse(_ship, name, spec):
        calls.append((name, spec.harness))
        raise ShipError('jailed work')

    monkeypatch.setattr(seat, '_adapter_for', adapter)
    monkeypatch.setattr(sandbox, 'refuse_own_work', refuse)
    path = seat.trusted / 'launch.json'
    before = path.read_bytes()
    declared = seat.declaration.for_pool(seat.pool.name).harness
    with pytest.raises(FreshPreflight, match='jailed work'):
        with seat._scoped_destination(resume=True, harness='unchecked-string'):
            seat._end_down(seat.launched(), None, None, {}, True)
    assert calls == [(seat.name, declared)]
    assert read == [declared]
    assert path.read_bytes() == before
    assert seat._retirement_attempted is False


def test_an_approved_refusal_is_unspent_only_before_the_window(world, monkeypatch):
    seat = world.seat
    monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: True)
    admitted = seat.launched()
    launch = dict(compaction.key_for(admitted), start=admitted.start)
    assert isinstance(admitted.start, str) and admitted.start
    assert set(compaction.key_for(admitted)) == {'pane', 'pid', 'at', 'harness'}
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


def _target(seat):
    admitted = seat.launched()
    return admitted, dict(compaction.key_for(admitted), start=admitted.start)


def test_a_changed_or_unreadable_start_spends_the_approval(world, monkeypatch):
    """Pane, pid, at and harness can match, and the process can read as alive. A different or unreadable start is spent.

    The shared compaction key still has no start. A saved target without that start is spent as well.
    """
    seat = world.seat
    seen = []

    def alive(pid, start):
        seen.append((pid, start))
        return True

    monkeypatch.setattr(seatmod, 'process_alive', alive)
    admitted, saved = _target(seat)
    path = seat.trusted / 'launch.json'
    original = path.read_bytes()
    identity = (admitted.pane, admitted.pid, admitted.at, admitted.harness)
    assert handoff_refresh._approved_unspent(seat, saved) is True
    assert seen == [(admitted.pid, admitted.start)]

    seen.clear()
    replace(admitted, start='changed-start').write(path)
    again = seat.launched()
    assert (again.pane, again.pid, again.at, again.harness) == identity
    assert compaction.key_for(again) == compaction.key_for(admitted)
    assert again.start == 'changed-start'
    assert handoff_refresh._approved_unspent(seat, saved) is False
    assert seen == []

    seen.clear()
    dropped = json.loads(original)
    dropped.pop('start', None)
    path.write_text(json.dumps(dropped) + '\n')
    missing = seat.launched()
    assert (missing.pane, missing.pid, missing.at, missing.harness) == identity
    assert compaction.key_for(missing) == compaction.key_for(admitted)
    assert missing.start is None
    assert handoff_refresh._approved_unspent(seat, saved) is False
    assert seen == []

    bad = json.loads(original)
    bad['start'] = 1
    path.write_text(json.dumps(bad) + '\n')
    assert (bad['pane'], bad['pid'], bad['at'], bad['harness']) == identity
    with pytest.raises(seatmod.LaunchUnreadable):
        seat.launched()
    assert handoff_refresh._approved_unspent(seat, saved) is False
    assert seen == []

    path.write_bytes(original)
    assert handoff_refresh._approved_unspent(seat, compaction.key_for(admitted)) is False
    assert handoff_refresh._approved_unspent(seat, dict(saved, start='')) is False
    assert handoff_refresh._approved_unspent(seat, dict(saved, start=None)) is False
    assert handoff_refresh._approved_unspent(seat, None) is False
    assert seen == []


def test_both_refusal_paths_require_the_admitted_start(world, monkeypatch):
    """The settled refusal and the start's own exception keep one in-memory target from admission.

    An unchanged start returns the approval unspent. A changed or unreadable start does not, on either path.
    The use record's launch stays the shared compaction key.
    """
    seat = world.seat
    monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: True)
    admitted, saved = _target(seat)
    path = seat.trusted / 'launch.json'
    original = path.read_bytes()
    handoff = SimpleNamespace(id='ord-handoff')
    acting = SimpleNamespace(approval='ord-approval')
    filed = []

    def save(_runtime, data):
        filed.append(json.loads(json.dumps(data)))

    monkeypatch.setattr(handoff_refresh, '_save', save)
    monkeypatch.setattr(handoff_refresh, 'first_check', lambda *args, **kwargs: (handoff, None))

    def restore():
        path.write_bytes(original)
        filed.clear()

    def changed():
        replace(seat.launched(), start='changed-start').write(path)

    def unreadable():
        data = json.loads(path.read_text())
        data['start'] = 1
        path.write_text(json.dumps(data) + '\n')

    def act(explicit):
        return handoff_refresh._claimed_act(
            world.svc, seat, None, None, seat.name, 'ord-request', 'asked', acting=acting, explicit_start=explicit)

    def settle(rewrite):
        restore()

        def refuse(*args, **kwargs):
            rewrite()
            return None, 'its check refused'

        monkeypatch.setattr(handoff_refresh, 'check', refuse)
        answer = act(lambda: 'proof')
        assert filed[0]['launch'] == compaction.key_for(admitted)
        assert 'start' not in filed[0]['launch']
        return answer, filed[-1]

    def explode(rewrite):
        restore()

        def start():
            rewrite()
            raise ShipError('stopped')

        monkeypatch.setattr(handoff_refresh, 'check', lambda *args, **kwargs: (handoff, None))
        answer = act(start)
        assert filed[0]['launch'] == compaction.key_for(admitted)
        assert 'start' not in filed[0]['launch']
        return answer, filed[-1]

    answer, use = settle(lambda: None)
    assert answer.startswith('refused:') and use['phase'] == 'refused' and use['unspent'] is True
    answer, use = settle(changed)
    assert answer.startswith('refused:') and use['phase'] == 'refused' and use['unspent'] is False
    answer, use = settle(unreadable)
    assert answer.startswith('refused:') and use['phase'] == 'refused' and use['unspent'] is False

    answer, use = explode(lambda: None)
    assert 'its start was refused before the stop' in answer and use['unspent'] is True
    assert approval_words.words('preflight') in answer and 'stopped' not in answer
    answer, use = explode(changed)
    assert approval_words.words('after-stop') in answer and 'stopped' not in answer
    assert answer.startswith('failed:') and use['phase'] == 'failed' and use.get('unspent') is not True
    answer, use = explode(unreadable)
    assert answer.startswith('failed:') and use['phase'] == 'failed' and use.get('unspent') is not True
    assert saved['start'] == admitted.start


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


@pytest.mark.parametrize('state', ['holding', 'taken', 'failed'])
def test_clear_input_cannot_override_a_reply_in_an_unsettled_start(world, monkeypatch, state):
    w, seat = world, world.seat
    _request, reply = explicit_proved(w, monkeypatch)
    if state != 'holding':
        assert delivery_hold.take_over(w.svc.runtime, w.svc.store, seat.name, now=post.now())
    if state == 'failed':
        assert delivery_hold.end(w.svc.runtime, seat.name, state, handoff=reply.id)
    before = compaction.load(w.svc.runtime, seat.name)
    hold = delivery_hold.load(w.svc.runtime, seat.name)
    assert hold['state'] == state and before['reserved'] == reply.id
    _stub_known_gates(monkeypatch, seat)
    monkeypatch.setattr(end_proof, 'require', lambda *_args: SimpleNamespace(blind=None))
    monkeypatch.setattr(seat, '_retire_window', _forbid('retirement'))
    with seat._input_proved('fresh'), seat._scoped_destination(resume=False):
        journal, projected = seat._carriage_projection()
        assert journal['reserved'] is None and reply.id in journal['used']
        if state == 'holding':
            assert projected['state'] == 'taken'
        else:
            assert projected is compaction.LIVE
        with pytest.raises(FreshPreflight, match='start not yet settled') as caught:
            seat._end_down(seat.launched(), None, None, {}, True)
        assert isinstance(caught.value.__cause__, compaction.ReplyHeld)
    assert seat._retirement_attempted is False and seat._act_destination is None
    assert compaction.load(w.svc.runtime, seat.name) == before
    assert delivery_hold.load(w.svc.runtime, seat.name) == hold


def _install_kill(monkeypatch, seat):
    # Give the synthetic launch the matching start decision real carriage needs after retirement.
    launch = seat.launched()
    attempt = start_attempt.begin(seat.trusted, seat.name, server=None, copy=None)
    attempt.decide(start_attempt.GO, dict(launch=start_attempt.launch_digest(seat.trusted), pane=launch.pane,
                                          pid=launch.pid, start=launch.start, at=launch.at,
                                          boot=start_attempt.boot_id()))
    killed = []
    live = {'pane': seat.tmux.pane(launch.pane)}

    def kill_window(ident, *, expected_pid=None):
        assert (ident, expected_pid) == (live['pane'].id, live['pane'].pid)
        killed.append(ident)
        live['pane'] = None

    monkeypatch.setattr(seat, 'tmux', SimpleNamespace(**vars(seat.tmux), kill_window=kill_window))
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
    assert w.seat.launched() is None
    assert w.seat._launch_carriage(None).text == seen['text']
    assert isinstance(seen['brief_at'], datetime)
    assert killed == ['%1']
    assert w.seat._retirement_attempted is True
    assert 'down' in proof
    assert w.calls == []


def test_earlier_delivery_and_intermediate_reply_index_do_not_receipt_the_request(world, monkeypatch):
    w = world
    seat, runtime = w.seat, w.svc.runtime
    clock = _post_clock(monkeypatch, AT + timedelta(seconds=1))
    request = threshold(w)
    old = seat.launched()
    attempts = post.Attempts(runtime)
    delivered = attempts.open(request, seat.name, old.pane, old.pid, old.at)
    attempts.close(delivered, 'delivered')
    w.source[0].call()
    clock[0] = AT + timedelta(seconds=2)
    first = proved_handoff(w, request, monkeypatch)
    cleared(w, request, first)
    assert not w.svc.store.is_open(request) and w.svc.store.is_open(first)
    delivery_hold.end(runtime, seat.name, 'expired', handoff=first.id)
    middle = retarget(w, monkeypatch, AT + timedelta(seconds=2.5))
    clock[0] = AT + timedelta(seconds=2.75)
    receipt(w, first, middle)  # the reply only
    current = retarget(w, monkeypatch, AT + timedelta(seconds=3))
    clock[0] = AT + timedelta(seconds=4)
    second = second_proved(w, request)
    assert request.at < datetime.fromisoformat(current.at) < second.at
    assert current.resume == seat.harness.session_id(seat.record())
    hold = delivery_hold.load(runtime, seat.name)
    assert hold['state'] == 'expired' and hold['handoff'] == first.id and 'publication' not in hold
    monkeypatch.setattr(Door, 'screen', lambda _self: Screen('synthetic', '', working=False))
    assert compaction.arm(seat, **compaction.prepare_ready(seat, request.id, second.id))
    w.source[0].result()
    w.source[0].finish()
    execution = idle.execution
    monkeypatch.setattr(idle, 'execution', lambda seat, state: replace(execution(seat, state), pending_tools=None))
    compaction.tick(seat)
    _stand_counted(seat)
    _rebind(seat)
    # Even a previously issued order matching every saved field cannot make up for the missing receipt.
    form = counted_approval.canonical(counted_approval.binding(seat))
    assert counted_approval.parse(form)['reply'] == second.id
    good = w.svc.store.new('order', 'kirk', post.SHIP, form)
    monkeypatch.setattr(counted_approval, '_enqueue_seat', lambda *_: seat)
    monkeypatch.setattr(request_queue, 'own_proof', _forbid('filing proof'))
    monkeypatch.setattr(Door, 'screen', _forbid('screen after missing receipt'))
    paths = [compaction.path(runtime, seat.name), delivery_hold.path(runtime, seat.name), seat.trusted / 'launch.json']
    before = [path.read_bytes() for path in paths]
    assert handoff_refresh.explicit_handoff(seat, expected=second.id) == (None, approval_words.RESUME_UNPROVED)
    with pytest.raises(ShipError) as preview:
        counted_approval.render(seat)
    assert str(preview.value) == approval_words.words('resume')
    with pytest.raises(ShipError) as error:
        request_queue.enqueue(runtime, 'relaunch', dict(
            seat=seat.name, resume=False, route=counted_approval.ROUTE, approval=good.id, caller='uhura',
            caller_origin=counted_approval._launch_origin(seat.ship, 'uhura'), expected_handoff=second.id,
            origin=request_queue.launch_binding(seat)))
    assert str(error.value) == approval_words.words('resume')
    assert [path.read_bytes() for path in paths] == before
    assert not _filed(runtime) and not _state_files(runtime) and not handoff_refresh.records(runtime) and not w.calls



# A refusal at any approval boundary must retain the first failed predicate.
# The independent fragments check both the diagnosis and what the operator can do.
@pytest.mark.parametrize('label,reason,action', [
    ('human-session', 'human-owned', 'owner'),
    ('seat-not-up', 'marked down', 'intended state'),
    ('screen-unknown', 'screen cannot', 'clear screen'),
    ('reading-unknown', 'reading is unknown', 'verify the session record'),
    ('transition', 'already claimed', 'settle'),
    ('not-ready', 'not armed', 'qd fresh-ready'),
    ('attestation-waiting', 'waits for its screen', 'after that pass'),
    ('no-attestation', 'not attested', 'qd fresh-ready'),
    ('attestation-refused', 'statement was refused', 'new handoff'),
    ('no-revision', 'no revision', 'new handoff'),
    ('binding-not-ready', 'prepared handoff', 'new handoff'),
    ('manual-revision', 'confirmed this revision', 'automatic check'),
    ('manual-not-gate-unknown', 'uncertain tool activity', 'automatic check'),
    ('threshold-not-reserved', 'No current handoff', 'open self-handoff'),
    ('report-refused', 'report could not', 'new handoff'),
    ('report-kind', 'not a report', 'new handoff'),
    ('report-not-stored', 'stored post', 'publication'),
    ('report-before-handoff', 'predates the handoff', 'new handoff'),
    ('reading-incomplete', 'reading is incomplete', 'verify the session record'),
    ('reading-no-turn', 'turn cannot', 'verify the session record'),
    ('reading-no-input', 'input time', 'verify the session record'),
    ('count-below-threshold', 'below the threshold', 'next threshold request'),
    ('count-changed', 'count changed', 'new observation'),
    ('source-launch', 'match this launch', 'to be observed'),
    ('source-record', 'recorded source', 'verify the session record'),
    ('record-prefix', 'earlier record history', 'verify the session record'),
    ('binding-invalid', 'no longer current', 'new handoff'),
    ('posting-turn', 'posting turn', 'new handoff'),
    ('idle-not-tools-unknown', 'sole hold', 'ordinary readiness'),
    ('active-tools', 'lists an active tool', 'work to finish'),
    ('open-tool', 'lists an open tool call', 'work to finish'),
    ('no-completed-turn', 'no completed turn', 'posting turn to finish'),
    ('last-turn-open', 'no confirmed end', 'completion'),
    ('report-after-turn', 'end of the posting turn', 'new handoff'),
    ('second-reading', 'second reading', 'Check readiness again'),
    ('private-sentinel', 'could not be completed', 'verify the filing'),
])
def test_first_readiness_reason_survives_filing_dispatch_and_last_admission(tmp_path, monkeypatch, label, reason, action):
    seats = dict(spock=SimpleNamespace(role='systems'), uhura=SimpleNamespace(role='operations'),
                 kirk=SimpleNamespace(role='captain'))
    ship = SimpleNamespace(runtime=tmp_path, seats=seats)
    seat = SimpleNamespace(name='spock', ship=ship, harness=None, tmux=None)
    service = SimpleNamespace(seat=lambda name: seat)
    fields = dict.fromkeys(counted_approval.FIELDS, 'private-sentinel')
    fields.update(request='ord-request', reply='ord-reply')
    message = SimpleNamespace(kind='order', id='ord-approval', to=post.SHIP, sender='kirk',
                              body=counted_approval.canonical(fields))
    candidate = (SimpleNamespace(id=fields['request']), SimpleNamespace(id=fields['reply']), dict(turn='turn'))
    meta = _marked(caller_proof={}, origin={'pid': 8})
    acting = SimpleNamespace(metadata=meta, approval=message.id, handoff=fields['reply'], admission_candidate=candidate,
                             admission_revision='turn', admission_uses=[])
    screen = object()
    monkeypatch.setattr(counted_approval, '_enqueue_seat', lambda *_: seat)
    monkeypatch.setattr(counted_approval, 'operations_current', lambda *_: True)
    monkeypatch.setattr(counted_approval, 'binding', lambda _: fields)
    monkeypatch.setattr(request_queue, 'launch_binding', lambda _: meta['origin'])
    monkeypatch.setattr(request_queue, 'own_proof', _forbid('proof after refusal'))
    monkeypatch.setattr(post.Store, 'get', lambda *_: message)
    monkeypatch.setattr(handoff_refresh, 'explicit_handoff', lambda *a, **kw: (candidate, None))
    monkeypatch.setattr(Door, 'screen', lambda _: screen)
    monkeypatch.setattr(compaction, 'load', lambda *_: {})
    calls = []

    def refuse(target, journal, store, selected, shown, *, read_only=False):
        assert target is seat and selected is candidate and shown is screen
        assert read_only == (not calls)  # form only
        calls.append(label)
        return label

    monkeypatch.setattr(compaction, 'manual_ready_refusal', refuse)
    expected = approval_words.words(label)
    assert expected.startswith('approved fresh start refused. ') and 'private-sentinel' not in expected
    assert reason in expected and action in expected.split('. ', 2)[-1]
    with pytest.raises(ShipError) as preview:
        counted_approval.render(seat)
    assert str(preview.value) == expected and not handoff_refresh.records(tmp_path)
    with pytest.raises(ShipError) as filed:
        request_queue.enqueue(tmp_path, 'relaunch', _marked(resume=False, origin=meta['origin']))
    assert str(filed.value) == expected and not _filed(tmp_path) and not _state_files(tmp_path)
    data = dict(route=counted_approval.ROUTE, seat='spock', resume=False)
    assert counted_approval.dispatch_refusal(service, data, meta) == expected
    monkeypatch.setattr(handoff_refresh, 'explicit_handoff', _forbid('admission selected twice'))
    with pytest.raises(ShipError) as admitted:
        counted_approval.require_admission(seat, acting)
    assert str(admitted.value) == expected and calls == [label] * 4
    logged = []
    monkeypatch.setattr(handoff_refresh, '_log_counted_refusal', lambda _, why: logged.append(why))
    assert handoff_refresh._takeover_problem(seat, acting, {}, None, candidate, screen) == expected
    assert calls == [label] * 5 and logged == [label]


@pytest.mark.parametrize('reason', [
    'roles', 'target', 'journal', 'request', 'threshold-not-reserved', 'no-attestation', 'not-ready',
    'binding-not-ready', 'no-revision', 'manual-revision', 'launch', 'source-launch',
    'reply-read', 'reply-wrong', 'reply-closed',
])
def test_form_reports_the_first_missing_prerequisite_without_probing_or_writing(tmp_path, monkeypatch, reason):
    seats = dict(spock=SimpleNamespace(role='systems'), uhura=SimpleNamespace(role='operations'))
    if reason == 'roles':
        del seats['uhura']
    ship = SimpleNamespace(runtime=tmp_path, seats=seats)
    identity = dict(pane='%1', pid=7, at=AT.isoformat())
    launch = SimpleNamespace(**identity, start='7', harness='claude')
    seat = SimpleNamespace(ship=ship, name='uhura' if reason == 'target' else 'spock',
                           launched=lambda: None if reason == 'launch' else launch)
    monkeypatch.setattr('quarterdeck.record_owner.launch_reader', lambda _: 'claude')
    monkeypatch.setattr(Door, 'screen', _forbid('screen on form'))
    bound = dict(turn='private-sentinel')
    journal = dict(request='ord-request', reserved='ord-reply', ready=bound, source_launch=identity,
                   attestation=dict(binding=bound, revision='rev'), manual_revision='rev')
    if reason in ('request', 'threshold-not-reserved', 'no-attestation', 'not-ready'):
        journal['ready'] = None
        if reason != 'not-ready':
            journal['attestation'] = None
        if reason != 'no-attestation' and reason != 'not-ready':
            journal['reserved'] = None
        if reason == 'request':
            journal['request'] = None
    elif reason == 'binding-not-ready':
        journal['attestation']['binding'] = {}
    elif reason == 'no-revision':
        journal['attestation']['revision'] = ''
    elif reason == 'manual-revision':
        journal['manual_revision'] = 'previous'
    elif reason == 'source-launch':
        journal['source_launch'] = dict(identity, pid=99)

    def broken(*_):
        raise ShipError('private-sentinel')

    monkeypatch.setattr(compaction, 'load', broken if reason == 'journal' else lambda *_: journal)
    monkeypatch.setattr(compaction, '_request', lambda *_: SimpleNamespace(id='ord-request'))
    hand = SimpleNamespace(id='ord-reply', re='other' if reason == 'reply-wrong' else 'ord-request')
    monkeypatch.setattr(post.Store, 'get', broken if reason == 'reply-read' else lambda *_: hand)
    monkeypatch.setattr(compaction, 'open_self_handoff', lambda *_: reason != 'reply-closed')
    with pytest.raises(ShipError) as error:
        counted_approval.render(seat)
    assert str(error.value) == approval_words.words(reason)
    assert 'private-sentinel' not in str(error.value)
    assert not _filed(tmp_path) and not _state_files(tmp_path)


@pytest.mark.parametrize('reason', ['order', 'short', 'address', 'issuer', 'fields', 'form'])
def test_live_order_refuses_without_echoing_the_order_or_lookup_error(tmp_path, monkeypatch, reason):
    ship = SimpleNamespace(runtime=tmp_path, seats=dict(kirk=SimpleNamespace(role='captain')))
    seat = SimpleNamespace(ship=ship)
    fields = dict.fromkeys(counted_approval.FIELDS, 'current')
    message = SimpleNamespace(id='ord-current', kind='order', sender='kirk', to=post.SHIP,
                              body=counted_approval.canonical(dict(fields, revision='private-sentinel')))
    if reason == 'address':
        message.to = 'private-sentinel'
    elif reason == 'issuer':
        message.sender = 'private-sentinel'
    elif reason == 'fields':
        message.body = 'private-sentinel'

    def get(store, reference):
        if reason == 'order':
            raise ShipError('private-sentinel')
        return message

    monkeypatch.setattr(post.Store, 'get', get)
    monkeypatch.setattr(counted_approval, 'binding', lambda _: fields)
    with pytest.raises(ShipError) as error:
        counted_approval._live_order(seat, 'current' if reason == 'short' else message.id)
    assert str(error.value) == approval_words.words(reason)
    assert 'private-sentinel' not in str(error.value)


@pytest.mark.parametrize('problem,code', [
    ('order already used', 'spent'),
    ('a fresh start record cannot be read', 'uses'),
    ('its counted handoff has already been used or released', 'used'),
    ('its counted handoff is stale: the posting launch is no longer current', 'launch'),
    (handoff_refresh.COUNTED_UNSETTLED, 'unsettled'),
    ('its counted handoff no longer has the exact posting proof', 'publication'),
    ('its delivery proof is bound to another handoff or launch', 'publication-launch'),
    ('its counted handoff has no proved publication after its post', 'publication-time'),
    ('its counted handoff evidence cannot be read', 'evidence'),
    ('its report says that protected work is open', 'work'),
    ('its threshold report does not prove that protected work is clear on this handoff', 'clearance'),
    ('its delivery attempts cannot all be read', 'delivery'),
    ('its handoff is stale: a later turn began at private-sentinel', 'turn'),
    ('it is held: private-sentinel', 'lifecycle'),
    ('it is held: its write bound', 'write-bound'),
    ('it is held: its provider refused this conversation', 'provider'),
    ('it is held: a compaction fresh start of it is claimed or unresolved', 'transition'),
    ('it is held: its compaction record cannot be read', 'journal'),
    ('private-sentinel', 'unknown'),
])
def test_late_approval_reasons_are_fixed_and_ordinary_diagnostics_stay_intact(monkeypatch, problem, code):
    monkeypatch.setattr(handoff_refresh, '_check', lambda *a, **kw: (None, problem))
    acting = SimpleNamespace(approval='private-sentinel')
    service = SimpleNamespace(runtime=None)
    monkeypatch.setattr(handoff_refresh, 'records', lambda _: [])
    expected = approval_words.words(code)
    assert handoff_refresh.check(service, None, None, None, acting=acting) == (None, expected)
    assert 'private-sentinel' not in expected
    assert handoff_refresh.check(service, None, None, None) == (None, problem)


def test_admission_recheck_preserves_only_known_approval_words(world, monkeypatch):
    seat = world.seat
    acting = SimpleNamespace(approval='ord-approval')
    monkeypatch.setattr(write_bound, 'require_clear', lambda _: None)
    why = approval_words.words('manual-revision')
    monkeypatch.setattr(handoff_refresh, 'check', lambda *args, **kwargs: (None, why))
    with pytest.raises(end_proof.Held) as error:
        seat._require_counted_handoff(dict(order='ord-request', acting=acting))
    # In the stop's own words around the fixed reason, the one form its attempt reads; kept for this seat alone.
    assert str(error.value) == approval_words.at_stop(seat, why) == end_proof.words(seat, 'fresh', why.rstrip('.'),
                                                                                      look=False)
    assert approval_words.failure(error.value, 'preflight', seat) == approval_words.at_stop(seat, why)
    assert approval_words.failure(error.value, 'preflight') == approval_words.words('preflight')
    problem = FreshPreflight('private-sentinel')
    problem.__cause__ = ShipError(why)
    assert approval_words.failure(problem, 'preflight') == why
    problem.__cause__ = ShipError('private-sentinel')
    assert approval_words.failure(problem, 'preflight') == approval_words.words('preflight')


@pytest.mark.parametrize('problem,expected', [
    ('unknown plus active', 'The record still lists an active tool. Wait for the work to finish and check readiness again.'),
    ('unknown plus open', 'The record still lists an open tool call. Wait for the work to finish and check readiness again.'),
    ('no pin', 'The compaction reading is unknown. Have Operations verify the session record first.'),
    ('unreadable', 'The compaction reading is unknown. Have Operations verify the session record first.'),
    ('no screen', 'The current screen cannot be verified. Wait for a clear screen and check again.'),
    ('changed revision', 'Readiness changed while preparing the form. Check the current request and readiness again.'),
    ('unknown alone', None),
])
def test_form_reads_current_tools_and_screen_without_registering_or_spending(world, monkeypatch, problem, expected):
    seat, runtime = world.seat, world.svc.runtime
    request, handoff = explicit_proved(world, monkeypatch)
    screen = Screen('synthetic', '', working=False)
    monkeypatch.setattr(Door, 'screen', lambda _: screen)
    assert compaction.arm(seat, **compaction.prepare_ready(seat, request.id, handoff.id))
    world.source[0].result()
    world.source[0].finish()
    execution = idle.execution

    def unknown(target, state):
        return replace(execution(target, state), pending_tools=None, active_tools=(), open_tool=None)

    monkeypatch.setattr(idle, 'execution', unknown)
    compaction.tick(seat)
    _stand_counted(seat)
    _rebind(seat)
    fields = counted_approval.binding(seat)
    assert fields['reply'] == handoff.id and fields['request'] == request.id
    paths = [compaction.path(runtime, seat.name), delivery_hold.path(runtime, seat.name),
             seat.trusted / 'launch.json', seat.trusted / 'record']
    before = [path.read_bytes() for path in paths]
    captured = []

    def capture(door):
        captured.append(door.seat)
        return None if problem == 'no screen' else screen

    def current_tools(target, state):
        state = unknown(target, state)
        if problem == 'unknown plus active':
            return replace(state, active_tools=(ActiveTool('private-sentinel'),))
        if problem == 'unknown plus open':
            return replace(state, open_tool='private-sentinel')
        return state

    def unreadable():
        raise OSError('private-sentinel')

    monkeypatch.setattr(idle, 'execution', current_tools)
    monkeypatch.setattr(Door, 'screen', capture)
    monkeypatch.setattr(seat, 'join', _forbid('discovered a record'))
    monkeypatch.setattr(seat, 'record', _forbid('published a record'))
    monkeypatch.setattr('quarterdeck.record_owner.register', _forbid('registered a reader'))
    monkeypatch.setattr(post.Store, 'write', _forbid('posted'))
    monkeypatch.setattr(request_queue, 'enqueue', _forbid('filed'))
    monkeypatch.setattr(handoff_refresh, '_save', _forbid('spent'))
    if problem == 'no pin':
        monkeypatch.setattr(seat, 'lookup_record', lambda: None)
    elif problem == 'unreadable':
        monkeypatch.setattr(seat, 'lookup_record', unreadable)
    elif problem == 'changed revision':
        monkeypatch.setattr(counted_approval, 'binding', lambda _: dict(fields, revision='previous'))

    if expected is None:
        assert counted_approval.render(seat) == counted_approval.canonical(fields)
    else:
        with pytest.raises(ShipError) as error:
            counted_approval.render(seat)
        assert str(error.value) == 'approved fresh start refused. ' + expected
    assert captured == [seat]
    assert [path.read_bytes() for path in paths] == before
    assert not handoff_refresh.records(runtime) and not world.calls
