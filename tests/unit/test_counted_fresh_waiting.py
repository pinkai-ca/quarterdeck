"""The counted threshold reply lifts only the waiting-input question."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, end_proof, idle, pending, post, recovery, request_queue
from quarterdeck.harness.claude_admission import GROUPED_HOLD
from quarterdeck.harness.types import Screen
from quarterdeck.service import Service
from quarterdeck.ship import ShipError

from .test_codex_background_177 import NATIVE, ONE, framed
from .test_compaction_protocol import FIXTURES
from .test_delivery_hold import handoff, held, world  # noqa: F401
from .test_restart_input_proof import direct_fresh, publish_reply, queue_own_fresh, stand_in, went_ahead

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.mark.parametrize('route', ['direct', 'service'])
@pytest.mark.parametrize('case', ['proved', 'reservation alone', 'uncleared', 'successor', 'unproved successor'])
def test_explicit_codex_fresh(tmp_path, monkeypatch, route, case):
    r = stand_in(tmp_path, monkeypatch, harness='codex', version='0.177.1', threshold=True)
    r.live['text'] = framed()
    store = post.Store(r.ship.runtime)
    for i in range(2):
        r.source.line('compacted', {'message': f'Synthetic checkpoint {i}'})
    compaction.tick(r.seat)
    data = compaction.load(r.ship.runtime, 'worker')
    assert data['count'] == 2
    order = compaction.decode(data['request'])
    if 'successor' in case:
        publish_reply(r, store, order, monkeypatch)
        r.source.end('Synthetic previous turn')
    proved = case not in ('reservation alone', 'unproved successor')
    reply = publish_reply(r, store, order, monkeypatch, proved=proved, clearance=proved and case != 'uncleared')
    assert compaction.load(r.ship.runtime, 'worker')['reserved'] == reply.id
    r.source.end('Synthetic final answer')
    if route == 'service':
        path = queue_own_fresh(r, monkeypatch)
        svc = Service(r.ship, r.seat.tmux)
        monkeypatch.setattr(svc, 'seat', lambda _: r.seat)
        try:
            svc.requests()
            assert path.with_suffix('.done').exists(), request_queue.metadata(path).get('waiting')
            answer = path.with_suffix('.done').read_text()
        finally:
            svc.ledger.close()
    elif proved and case != 'uncleared':
        answer = direct_fresh(r)()
    else:
        with pytest.raises(end_proof.Held) as held_back:
            direct_fresh(r)()
        answer = str(held_back.value)
    if not proved:
        # 0.177.1's waiting input is read now; on this 24-row stand-in pane its preview could be clipped, so it holds.
        assert 'shorter than the 77 rows its program was measured at' in answer
    elif case == 'uncleared':
        assert 'needs exactly one report' in answer
    else:
        assert went_ahead(reply) in answer
        assert r.live['killed'] == ['%1'] and len(r.launches) == 1
        return
    assert not r.live['killed'] and not r.launches


def waiting(w, monkeypatch, kind):
    harness = w.seat.harness
    if kind in ('draft', 'screen queue'):
        monkeypatch.setattr(harness, 'screen', lambda _: Screen(
            'Synthetic', 'Draft' if kind == 'draft' else '', working=False, queued=int(kind == 'screen queue')))
        return
    changes = {'unknown': dict(queued=None), 'pending': dict(queued=('Synthetic',)),
               'error': dict(queue_error='Synthetic queue uncertainty'),
               'grouped': dict(queue_error=GROUPED_HOLD),
               'composite': dict(queue_error=f'Synthetic queue uncertainty + {GROUPED_HOLD}')}[kind]
    state, read = harness.state, harness.compactions
    monkeypatch.setattr(harness, 'state', lambda path: replace(state(path), **changes))

    def observe(path):
        original = read(path)
        return replace(original, state=replace(original.state, **changes))

    monkeypatch.setattr(harness, 'compactions', observe)


def split(w, monkeypatch, original, later):
    """The gate's original reading (the compaction reading its observation takes) with ORIGINAL's queue, and every
    later reading of the program's state (the shared idle proof) with LATER's: the two need not agree."""
    harness = w.seat.harness
    first = dict(error=dict(queue_error='Synthetic queue uncertainty'), grouped=dict(queue_error=GROUPED_HOLD),
                 composite=dict(queue_error=f'Synthetic queue uncertainty + {GROUPED_HOLD}'))
    state, read = harness.state, harness.compactions
    monkeypatch.setattr(harness, 'state', lambda path: replace(state(path), **first[later]))

    def observe(path):
        found = read(path)
        return replace(found, state=replace(found.state, **first[original]))

    monkeypatch.setattr(harness, 'compactions', observe)


def finish(w):
    w.source[0].result()
    w.source[0].finish()


@pytest.mark.parametrize('kind', ['unknown', 'pending', 'error', 'draft', 'screen queue'])
@pytest.mark.parametrize('proof', [True, False])
def test_waiting_at_arm_and_at_the_last_gate(held, monkeypatch, kind, proof):
    w = held
    if w.program == 'codex':
        replace(w.seat.launched(), version='0.177.1').write(w.seat.trusted / 'launch.json')
    reply = handoff(w, proof=proof)
    act = compaction.prepare_ready(w.seat, w.request.id, reply.id)
    with monkeypatch.context() as patch:
        waiting(w, patch, kind)
        if not proof and kind != 'unknown':
            with pytest.raises(ShipError, match='readiness cannot arm'):
                compaction.arm(w.seat, **act)
        else:
            compaction.arm(w.seat, **act)
    if not proof:
        compaction.arm(w.seat, **act)
    finish(w)
    waiting(w, monkeypatch, kind)
    compaction.tick(w.seat)
    if proof:
        assert w.calls == ['down', 'fresh'] and reply in w.carried[-1]
    else:
        assert w.calls == []


@pytest.mark.parametrize('original,later', [('grouped', 'grouped'), ('composite', 'composite'),
                                            ('grouped', 'error'), ('composite', 'error'),
                                            ('error', 'grouped'), ('error', 'composite')])
def test_a_grouped_restart_unread_holds_the_counted_last_gate(held, monkeypatch, original, later):
    """The counted turn arms over its queue as before, but the gate keeps a grouped restart unread, which is not
    waiting input, wherever it is read: in the gate's original reading (compaction.obstruction) whatever the idle
    proof later reads, and in that later proof (compaction.counted_idle) whatever the original read."""
    w = held
    if w.program == 'codex':
        replace(w.seat.launched(), version='0.177.1').write(w.seat.trusted / 'launch.json')
    reply = handoff(w, proof=True)
    act = compaction.prepare_ready(w.seat, w.request.id, reply.id)
    with monkeypatch.context() as patch:
        split(w, patch, original, later)
        compaction.arm(w.seat, **act)
    finish(w)
    split(w, monkeypatch, original, later)
    compaction.tick(w.seat)
    assert w.calls == []
    assert GROUPED_HOLD in (compaction.load(w.seat.ship.runtime, w.seat.name).get('reason') or '')


@pytest.mark.parametrize('guard', ['tools', 'unknown tools', 'input hold', 'recovery', 'delivery', 'queued post',
                                   'screen working', 'later turn', 'later attestation', 'unproved replacement'])
def test_waiting_does_not_clear_independent_holds(held, monkeypatch, guard):
    w = held
    reply = handoff(w)
    if guard == 'later attestation':
        finish(w)
        w.source[0].begin('Synthetic later task')
        w.source[0].call()
    if guard == 'unproved replacement':
        w.source[0].result()
        w.source[0].call()
        reply = handoff(w, proof=False)
    act = compaction.prepare_ready(w.seat, w.request.id, reply.id)
    compaction.arm(w.seat, **act)
    finish(w)
    waiting(w, monkeypatch, 'pending')
    state = w.seat.harness.state
    if guard in ('tools', 'unknown tools'):
        tools = ('Synthetic',) if guard == 'tools' else None
        monkeypatch.setattr(w.seat.harness, 'state', lambda path: replace(state(path), pending_tools=tools))
    elif guard == 'input hold':
        monkeypatch.setattr(w.seat.harness, 'state', lambda path: SimpleNamespace(
            **(vars(state(path)) | dict(input_hold='Synthetic hold'))))
    elif guard == 'recovery':
        monkeypatch.setattr(recovery, 'held', lambda seat: True)
    elif guard == 'delivery':
        monkeypatch.setattr(pending, 'active', lambda seat: True)
    elif guard == 'queued post':
        attempt = w.svc.attempts.open(w.request, w.seat.name, '%1', 123, None)
        w.svc.attempts.close(attempt, 'queued')
    elif guard == 'screen working':
        monkeypatch.setattr(w.seat.harness, 'screen', lambda _: Screen('Synthetic', '', working=True))
    elif guard == 'later turn':
        w.source[0].begin('Synthetic later input')
        w.source[0].call()
        finish(w)
    compaction.tick(w.seat)
    assert w.calls == []


@pytest.mark.parametrize('world', ['codex'], indirect=True)
@pytest.mark.parametrize('row', ['', ONE])
def test_an_unknown_queue_still_needs_an_independent_tool_witness(held, monkeypatch, row):
    w = held
    replace(w.seat.launched(), version='0.177.1').write(w.seat.trusted / 'launch.json')
    reply = handoff(w)
    compaction.arm(w.seat, **compaction.prepare_ready(w.seat, w.request.id, reply.id))
    finish(w)
    harness = w.seat.harness
    state = harness.state
    monkeypatch.setattr(harness, 'state', lambda path: replace(state(path), queued=None, pending_tools=None))
    monkeypatch.setattr(harness, 'screen', lambda _: NATIVE.screen(framed(row)))
    compaction.tick(w.seat)
    data = compaction.load(w.svc.runtime, w.seat.name)
    if row:
        assert not w.calls and 'terminal' in data['reason']
    else:
        assert w.calls == ['down', 'fresh'] and data['transition']['witness'] == idle.RECORD_AND_SCREEN


@pytest.mark.parametrize('guard', ['recovery', 'starting', 'interruption'])
def test_a_draft_cannot_mask_an_independent_arm_hold(held, monkeypatch, guard):
    w = held
    reply = handoff(w)
    act = compaction.prepare_ready(w.seat, w.request.id, reply.id)
    screen = Screen('Synthetic', 'Draft', working=True, starting=guard == 'starting',
                    interruption='Synthetic question' if guard == 'interruption' else None)
    monkeypatch.setattr(w.seat.harness, 'screen', lambda _: screen)
    monkeypatch.setattr(recovery, 'held', lambda seat: guard == 'recovery')
    with pytest.raises(ShipError, match='readiness cannot arm'):
        compaction.arm(w.seat, **act)
    data = compaction.load(w.svc.runtime, w.seat.name)
    reason = {'recovery': 'recovery held', 'starting': 'program starting', 'interruption': 'screen interrupted'}
    assert data['ready'] is None and data['reason'] == f'readiness refused: {reason[guard]}'


@pytest.mark.parametrize('world', ['claude'], indirect=True)
@pytest.mark.parametrize('case', ['record', 'screen', 'busy', 'unproved'])
def test_unrecorded_queue_preserves_the_tool_witness(held, monkeypatch, case):
    w = held
    replace(w.seat.launched(), version='2.1.317').write(w.seat.trusted / 'launch.json')
    reply = handoff(w)
    compaction.arm(w.seat, **compaction.prepare_ready(w.seat, w.request.id, reply.id))
    finish(w)
    w.source[0].add('queue-operation', operation='enqueue')
    harness = w.seat.harness
    state = harness.state
    if case != 'record':
        monkeypatch.setattr(harness, 'state', lambda path: replace(state(path), pending_tools=None))
    waiting_state = harness.state(w.source[0].path)
    assert waiting_state.queue_error is None and waiting_state.unrecorded_queued == len(waiting_state.queued) == 1
    assert idle.check(waiting_state).dimension == ('queue-unrecorded' if case == 'record' else 'tools-unknown')

    fixture = 'rest-one-shell-one-monitor.txt' if case == 'busy' else 'rest-nothing-running.txt'
    screen = type(harness).screen(harness, (FIXTURES / fixture).read_text())
    if case == 'unproved':
        screen = Screen('Synthetic unreadable footer', '', working=False)
    monkeypatch.setattr(harness, 'screen', lambda _: screen)
    second, readings = idle.second, []

    def observe_second(*args, **kwargs):
        result = second(*args, **kwargs)
        readings.append(result[1].dimension)
        return result

    monkeypatch.setattr(idle, 'second', observe_second)
    compaction.tick(w.seat)
    data = compaction.load(w.svc.runtime, w.seat.name)
    if case in ('busy', 'unproved'):
        assert readings == ['tools-pending' if case == 'busy' else 'tools-unknown']
        assert not w.calls and data['transition'] is None and data['ready'] is not None
    else:
        # The gate runs once before the desk notice and once again after it: one second-witness reading for each.
        assert readings == ([] if case == 'record' else ['queue-unrecorded', 'queue-unrecorded'])
        assert w.calls == ['down', 'fresh']
        assert data['transition']['witness'] == (idle.RECORD if case == 'record' else idle.RECORD_AND_SCREEN)
