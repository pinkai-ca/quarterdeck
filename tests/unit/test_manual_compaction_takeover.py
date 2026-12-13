"""A generated crew seat whose automatic start has reached the manual break."""

from dataclasses import replace

import pytest

from quarterdeck import compaction, delivery_hold, end_proof, handoff_refresh, idle, lifecycle, post, request_queue
from quarterdeck.service import Service
from .test_restart_input_proof import direct_fresh, publish_reply, saved_fresh_files, stand_in, went_ahead

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def manual(tmp_path, monkeypatch):
    r = stand_in(tmp_path, monkeypatch, threshold=True)
    monkeypatch.setitem(r.ship.seats, 'systems', replace(r.seat.spec, name='systems', role='systems'))
    monkeypatch.setenv('QD_SEAT', 'systems')
    runtime = r.ship.runtime
    store = post.Store(runtime)
    for _ in range(2):
        r.source.entry('system', {}, subtype='compact_boundary', compactMetadata=dict(trigger='manual'))
    compaction.tick(r.seat)
    data = compaction.load(runtime, 'worker')
    request = compaction.decode(data['request'])
    data['manual'] = compaction.GATE_UNKNOWN + ' (tool state unknown); choose an idle break'
    compaction.save(runtime, 'worker', data)
    hand = publish_reply(r, store, request, monkeypatch)
    assert compaction.load(runtime, 'worker')['manual'] == data['manual']
    compaction.arm(r.seat, **compaction.prepare_ready(r.seat, request.id, hand.id))
    assert not compaction.load(runtime, 'worker').get('manual')
    r.source.assistant([dict(type='text', text='done')], 'end_turn')
    r.source.entry('system', {}, subtype='turn_duration', durationMs=1)
    # The native turn and compactions are real generated rows. Only the tool reading is stood in for.
    r.tools = None
    execution = idle.execution

    def tools(seat, state):
        return replace(execution(seat, state), pending_tools=r.tools)

    monkeypatch.setattr(idle, 'execution', tools)
    compaction.tick(r.seat)
    assert '2/2: ' + compaction.GATE_UNKNOWN in compaction.status(r.seat)
    assert not r.live['killed']
    r.hand = hand
    return r


def queued(r, monkeypatch, caller):
    runtime = r.ship.runtime
    path = request_queue.enqueue(runtime, 'relaunch', dict(seat='worker', resume=False, caller=caller,
                                 expected_handoff=r.hand.id, origin=request_queue.launch_binding(r.seat)))
    service = Service(r.ship, r.seat.tmux)
    monkeypatch.setattr(service, 'seat', lambda _: r.seat)
    try:
        service.requests()
        return path.with_suffix('.done').read_text()
    finally:
        service.ledger.close()


@pytest.mark.parametrize('route', ['direct', 'queued'])
@pytest.mark.parametrize('caller', ['systems', 'worker'])
def test_manual_start_consumes_the_same_reservation_once(manual, monkeypatch, route, caller):
    r = manual
    runtime = r.ship.runtime
    retire = r.seat._retire_window

    def retiring(launch):
        assert post.admission_owner(runtime, 'worker') is not None
        with pytest.raises(lifecycle.Busy), r.seat._lifecycle(automatic=True):
            pytest.fail('a competing automatic start acquired the lifecycle claim')
        data = compaction.load(runtime, 'worker')
        assert data['ready']['handoff'] == data['reserved'] == r.hand.id
        assert delivery_hold.load(runtime, 'worker')['state'] == 'holding'
        [use] = handoff_refresh.records(runtime)
        assert (use['order'], use['handoff'], use['phase']) == (r.hand.re, r.hand.id, 'starting')
        retire(launch)

    monkeypatch.setattr(r.seat, '_retire_window', retiring)
    if route == 'direct':
        monkeypatch.setenv('QD_SEAT', caller)
        proof = direct_fresh(r)()
    else:
        monkeypatch.delenv('QD_SEAT')
        proof = queued(r, monkeypatch, caller)
    assert went_ahead(r.hand) in proof
    data = compaction.load(runtime, 'worker')
    assert data['ready'] is data['reserved'] is data['attestation'] is data['transition'] is None
    assert data['used'] == [r.hand.id] and not data.get('manual') and not data.get('manual_revision')
    assert delivery_hold.load(runtime, 'worker')['state'] == 'done'
    [use] = handoff_refresh.records(runtime)
    assert (use['phase'], use['order'], use['handoff']) == ('done', r.hand.re, r.hand.id)
    with pytest.raises(end_proof.Held):
        r.seat.fresh(counted=r.hand.id)
    compaction.tick(r.seat)
    assert r.live['killed'] == ['%1'] and len(r.launches) == 1


@pytest.mark.parametrize('caller', ['desk', None])
@pytest.mark.parametrize('route', ['direct', 'queued'])
def test_takeover_needs_the_callers_authority(manual, monkeypatch, route, caller):
    r = manual
    before = saved_fresh_files(r)
    if route == 'queued':  # even when the process handling the request has a systems environment
        assert 'refused' in queued(r, monkeypatch, caller)
    else:
        if caller:
            monkeypatch.setenv('QD_SEAT', caller)
        else:
            monkeypatch.delenv('QD_SEAT')
        with pytest.raises(end_proof.Held):
            direct_fresh(r)()
    assert saved_fresh_files(r) == before and not r.live['killed']


@pytest.mark.parametrize('case', ['claimed', 'unproved', 'missing turn', 'clearance', 'active', 'idle',
                                  'stale binding', 'unarmed', 'unfinished', 'error', 'different revision',
                                  'label only'])
def test_manual_label_alone_never_starts_or_cancels(manual, case):
    r = manual
    runtime = r.ship.runtime
    data = compaction.load(runtime, 'worker')
    held = delivery_hold.load(runtime, 'worker')
    if case == 'claimed':
        data['transition'] = dict(handoff=r.hand.id, generation=data['generation'])
    elif case == 'unproved':
        delivery_hold.path(runtime, 'worker').unlink()
    elif case in ('missing turn', 'clearance'):
        del held['turn' if case == 'missing turn' else 'clear_report']
        delivery_hold.save(runtime, 'worker', held)
    elif case in ('active', 'idle'):
        r.tools = ('Bash',) if case == 'active' else ()
    elif case == 'stale binding':
        for binding in (data['ready'], data['attestation']['binding']):
            binding['turn'] = 'earlier'
    elif case == 'unarmed':
        data['ready'] = None
    elif case == 'different revision':
        data['attestation']['revision'] = 'new'
    elif case == 'label only':
        del data['manual_revision']
    elif case == 'unfinished':
        data['intents'].append(data['attestation']['report'])
    else:
        data['error'] = 'unresolved'
    compaction.save(runtime, 'worker', data)
    before = saved_fresh_files(r)
    with pytest.raises(end_proof.Held):
        direct_fresh(r)()
    assert saved_fresh_files(r) == before and not r.live['killed'] and not r.launches
    if case == 'label only':
        # A journal from before revision tracking needs only the next ordinary gate observation.
        compaction.tick(r.seat)
        assert went_ahead(r.hand) in direct_fresh(r)()
        assert len(r.launches) == 1


@pytest.mark.parametrize('change', ['claim', 'revision', 'active'])
def test_change_before_admitted_final_check_prevents_retirement(manual, monkeypatch, change):
    r = manual
    runtime = r.ship.runtime
    check = r.seat._require_counted_handoff
    observed = []

    def race(proving):
        assert post.admission_owner(runtime, 'worker') is not None
        data = compaction.load(runtime, 'worker')
        if change == 'claim':
            data['transition'] = dict(handoff=r.hand.id, generation=data['generation'])
        elif change == 'revision':
            data['attestation']['revision'] = 'new'
        else:
            r.tools = ('Bash',)
        compaction.save(runtime, 'worker', data)
        observed.append(saved_fresh_files(r))
        check(proving)

    monkeypatch.setattr(r.seat, '_require_counted_handoff', race)
    with pytest.raises(end_proof.Held):
        direct_fresh(r)()
    assert observed == [saved_fresh_files(r)] and not r.live['killed']
    [use] = handoff_refresh.records(runtime)
    assert use['phase'] == 'refused' and use['unspent'] is True
