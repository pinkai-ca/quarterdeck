"""Generated general requests, with a real publication and two service entry points."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import cli, counted_reply, delivery_hold, handoff_refresh, pending, post, recovery
from quarterdeck import refusal, request_queue, service, write_bound
from quarterdeck import seat as seatmod
from quarterdeck.harness.claude import ClaudeHarness
from quarterdeck.harness.types import ActiveTool, State
from quarterdeck.service import Service
from tests.contract import test_claude_own_watch as forms

from .test_restart_input_proof import WAITING, publish_reply, stand_in

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def posted(tmp_path, monkeypatch):
    rig = stand_in(tmp_path, monkeypatch, human=True, refresh=True)
    store = post.Store(rig.ship.runtime)
    request = store.new('order', 'desk', 'worker', handoff_refresh.request_text(True),
                        subject=handoff_refresh.SUBJECT)
    reply = publish_reply(rig, store, request, monkeypatch, clearance=False)
    lines = [f'Handoff: {reply.short}', *(f'{kind}: none open' for kind in handoff_refresh.OFFICE)]
    store.new('report', 'worker', post.SHIP, '\n'.join(lines), re=request.id)
    rig.source.end('Synthetic closing answer')
    rig.live['screens'] = [WAITING['a draft']]
    # The stand-in has only the target pane. Give the caller a stable separate launch.
    origin = dict(pane='%91', pid=901, start='75', at=rig.seat.launched().at, harness='claude')
    monkeypatch.setattr(counted_reply.counted_approval, '_launch_origin', lambda ship, name: origin.copy())
    monkeypatch.setattr(seatmod, 'process_start', lambda pid: {101: '1', 901: '75'}.get(pid, str(pid)))
    rig.binding = counted_reply.prepare(rig.seat, 'desk', order_id=request.id)
    assert rig.binding is not None
    rig.reply, rig.order, rig.store = reply, request, store
    return rig


def file(rig, route):
    runtime = rig.ship.runtime
    target = rig.binding['target']
    if route == 'refresh':
        return request_queue.enqueue(runtime, 'refresh', dict(seat='worker', caller='desk', why='compactions',
                                                             order=rig.order.id, posted_reply=rig.binding))
    context = dict(caller='desk', origin=target['origin'], counted_request=rig.order.id,
                   counted_record=target['record'], expected_handoff=rig.reply.id, posted_reply=rig.binding)
    state, name = request_queue.file_counted(runtime, dict(seat='worker', resume=False), context)
    assert state == 'filed'
    assert request_queue.file_counted(runtime, dict(seat='worker', resume=False), context) == ('pending', name)
    return runtime / 'requests' / f'{name}.json'


def decide(rig, path, monkeypatch):
    service = Service(rig.ship, rig.seat.tmux)
    monkeypatch.setattr(service, 'seat', lambda _: rig.seat)
    try:
        service.requests()
        assert path.with_suffix('.done').exists(), request_queue.metadata(path)
        return path.with_suffix('.done').read_text()
    finally:
        service.ledger.close()


@pytest.mark.parametrize('route', ['refresh', 'fresh'])
def test_waiting_input_and_own_shell_survive_as_doubt_until_the_counted_decision(posted, monkeypatch, route):
    rig = posted
    path = file(rig, route)
    harness = rig.seat.harness
    read = harness.read
    task = ActiveTool('Bash', rig.reply.at)

    def pending(record):
        state, turns = read(record)
        state = replace(state, queue_error='task notification queue unresolved', queued=None,
                        pending_tools=None, active_tools=(task,))
        object.__setattr__(state, '_refresh_background', (task,))
        return state, turns

    monkeypatch.setattr(harness, 'read', pending)
    monkeypatch.setattr(harness, 'state', lambda record: pending(record)[0])
    monkeypatch.setattr(harness, 'state_for_relaunch', lambda record, at: pending(record)[0])
    carried = []
    opening = rig.seat._launch_carriage

    def capture(resume_id):
        plan = opening(resume_id)
        carried.append((rig.seat.bound_handoff, plan.text))
        return plan

    monkeypatch.setattr(rig.seat, '_launch_carriage', capture)
    checked = []
    current = counted_reply.current

    def observe(seat, *args):
        checked.append(post.admission_owner(seat.ship.runtime, seat.name) is not None)
        return current(seat, *args)

    monkeypatch.setattr(counted_reply, 'current', observe)
    answer = decide(rig, path, monkeypatch)
    assert handoff_refresh.started_line('worker', rig.order.id) in answer
    assert checked[-1] and len(checked) >= 3
    assert any(key == rig.reply.id and rig.reply.body in (text or '') for key, text in carried)
    assert rig.live['killed'] == ['%1'] and len(rig.launches) == 1
    use, = handoff_refresh.records(rig.ship.runtime)
    assert (use['phase'], use['handoff']) == ('done', rig.reply.id)
    assert len(use['notices']) == 2 and rig.reply.id in use['notices'][0]
    assert all(rig.reply.body not in text for text in use['notices'])
    assert use['notices'][-1] in handoff_refresh.status(rig.ship, lambda _: rig.seat)
    notices = [item.body for item in post.Store(rig.ship.runtime).all() if item.to == 'desk']
    assert len(notices) == 2 and all(rig.reply.body not in text for text in notices)
    assert rig.store.is_open(rig.reply)
    assert counted_reply.prepare(rig.seat, 'desk') is None


@pytest.mark.parametrize('route', ['refresh', 'fresh'])
@pytest.mark.parametrize('change', ['later turn', 'cancelled', 'at admission', 'caller', 'clearance',
                                    'delivery', 'recovery', 'program working', 'missing close',
                                    'provider refusal', 'write bound', 'newer reply', 'permission'])
def test_the_same_reply_must_still_count_at_the_stop(posted, monkeypatch, route, change):
    rig = posted
    path = file(rig, route)

    def later():
        rig.source.begin('Synthetic later input', 'synthetic-model', 'high')
        rig.source.end('Synthetic later answer')

    if change == 'later turn':
        later()
    elif change == 'cancelled':
        delivery_hold.cancel(rig.ship.runtime, 'worker')
    elif change == 'caller':
        monkeypatch.setattr(counted_reply.counted_approval, '_launch_origin', lambda *args: None)
    elif change == 'clearance':
        rig.store.new('report', 'worker', post.SHIP, handoff_refresh.NOT_READY, re=rig.order.id)
    elif change == 'delivery':
        monkeypatch.setattr(pending, 'active', lambda seat: True)
    elif change == 'provider refusal':
        key = refusal.launch_key(rig.seat)
        monkeypatch.setattr(refusal, 'conversations', lambda *args: [dict(launch=key)])
    elif change == 'write bound':
        monkeypatch.setattr(write_bound, 'reason', lambda *args: 'synthetic hold')
    elif change == 'newer reply':
        rig.store.new('order', 'worker', 'worker', 'Synthetic replacement', re=rig.order.id)
    elif change == 'permission':
        path = rig.ship.file
        path.write_text(path.read_text().replace('refresh = true', 'refresh = false'))
    elif change == 'recovery':
        monkeypatch.setattr(recovery, 'held', lambda seat: 'synthetic recovery')
    elif change == 'program working':
        rig.live['screens'] = [replace(WAITING['a draft'], working=True)]
    elif change == 'missing close':
        read = rig.seat.harness.read
        monkeypatch.setattr(rig.seat.harness, 'read', lambda record: (read(record)[0], []))
    else:
        rig.live['alive'] = True
        original = rig.seat._preflight_fresh

        def preflight(launch):
            original(launch)
            later()

        monkeypatch.setattr(rig.seat, '_preflight_fresh', preflight)
    answer = decide(rig, path, monkeypatch)
    assert 'refused' in answer
    if change in ('later turn', 'at admission'):
        assert 'stale' in answer or 'later turn' in answer
    assert not rig.live['killed'] and not rig.launches


@pytest.mark.parametrize('route', ['refresh', 'fresh'])
def test_a_failed_launch_is_recorded_and_never_repeated(posted, monkeypatch, route):
    from quarterdeck.ship import ShipError
    path = file(posted, route)
    attempted = []

    def fail(*args, **kwargs):
        attempted.append(posted.seat.bound_handoff)
        raise ShipError('synthetic launch failure')

    monkeypatch.setattr(posted.seat, '_open_window', fail)
    decide(posted, path, monkeypatch)
    use, = handoff_refresh.records(posted.ship.runtime)
    assert use['phase'] == 'failed' and use['handoff'] == posted.reply.id
    assert attempted == [posted.reply.id] and posted.live['killed'] == ['%1']
    assert counted_reply.prepare(posted.seat, 'desk') is None
    assert len([item for item in post.Store(posted.ship.runtime).all() if item.to == 'desk']) == 2


def test_both_commands_file_the_same_reply_and_restart_stays_ordinary(posted, monkeypatch):
    rig = posted
    monkeypatch.setenv('QD_SEAT', 'desk')
    monkeypatch.setattr(cli, 'load_ship', lambda args: rig.ship)
    monkeypatch.setattr(service, 'alive', lambda runtime: True)
    seen = []
    line = handoff_refresh.started_line('worker', rig.order.id)

    def request(runtime, kind, **data):
        seen.append((kind, data.get('posted_reply')))
        return line

    def counted(runtime, data, context):
        seen.append(('fresh', context['posted_reply']))
        return line

    monkeypatch.setattr(service, 'request', request)
    monkeypatch.setattr(service, 'request_counted', counted)
    args = SimpleNamespace(seat='worker', order=rig.order.short, request_text=False, why='compactions')
    cli.cmd_refresh(args)
    assert args.exit_code == 0
    for resume in (False, True):
        cli.person_seat_by_service(rig.ship, rig.seat, resume, {}, SimpleNamespace(kind='seat', name='desk'))
    assert seen == [('refresh', rig.binding), ('fresh', rig.binding), ('relaunch', None)]


def test_an_unused_refusal_releases_mail_and_preserves_only_the_original_publication(posted, monkeypatch):
    path = file(posted, 'refresh')
    monkeypatch.setattr(pending, 'active', lambda seat: True)
    assert 'refused' in decide(posted, path, monkeypatch)
    assert delivery_hold.load(posted.ship.runtime, 'worker')['state'] == 'expired'
    assert counted_reply.prepare(posted.seat, 'desk') == posted.binding
    assert not handoff_refresh.records(posted.ship.runtime)


def test_reader_identifies_the_own_background_watch_without_ending_it(tmp_path):
    record = forms.record(tmp_path, forms.started_watch())
    state, _ = ClaudeHarness().read(record)
    assert len(state.active_tools) == 1
    assert state._refresh_background == state.active_tools
    assert state.active_tools[0].inbox_watch_started == forms.AT + timedelta(seconds=1)


def test_an_unexplained_tool_does_not_become_background_work(posted):
    state = State(pending_tools=None, active_tools=(ActiveTool('Bash', posted.reply.at),))
    assert counted_reply.independent_hold(posted.seat, state)
    assert counted_reply.independent_hold(posted.seat, replace(state, open_tool='Read'))
