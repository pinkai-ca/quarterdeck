"""Generated general requests, with a real publication and two service entry points."""

from dataclasses import replace
from datetime import datetime, timedelta
import itertools
import json
from types import SimpleNamespace

import pytest

from quarterdeck import caller_seat, cli, counted_reply, delivery_hold, handoff_refresh, pending, post, recovery
from quarterdeck import inbox_watch, refusal, request_queue, service, write_bound
from quarterdeck import seat as seatmod
from quarterdeck.harness import claude
from quarterdeck.harness.claude import ClaudeHarness
from quarterdeck.harness.types import ActiveTool, State
from quarterdeck.service import Service
from quarterdeck.ship import ShipError
from tests.contract import test_claude_own_watch as forms

from .test_claude_handoff_turn_rows import plain_marked_read, restating_snapshot
from .test_claude_task_notice_consumption import HELD, NOTICE
from .test_refresh_own_watch import receipt, remote_event, remote_snapshot
from .test_restart_input_proof import RESTING, SESSION, WAITING, publish_reply, stand_in
from .test_self_release_reason import FINAL

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.mark.parametrize('change', ['none', 'later turn', 'another launch', 'unproved poster'])
def test_standalone_post_binds_the_open_turn_without_holding_mail(tmp_path, monkeypatch, change):
    rig = stand_in(tmp_path, monkeypatch, human=True, refresh=True)
    runtime = rig.ship.runtime
    monkeypatch.setattr(delivery_hold, '_seat', lambda *_: rig.seat)

    def poster(name, origin):
        if change == 'unproved poster':
            raise ShipError('unproved posting process')
        return dict(pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='9')

    monkeypatch.setattr(request_queue, 'own_proof', poster)
    rig.source.begin('Synthetic self request', 'synthetic-model', 'high')
    message = replace(post.Store(runtime).prepare('order', 'worker', 'worker', 'Synthetic carry text'),
                      speed=post.HANDOFF_SPEED)
    counted_reply.post_self(rig.ship, message)
    drop = post.drop_dir(runtime, 'worker') / f'{message.id}.json'
    assert post.Message.from_json(drop.read_text()) == message
    assert delivery_hold.load(runtime, 'worker') is None
    proof = counted_reply.self_post(rig.seat, asking=True)
    if change == 'unproved poster':
        assert proof is None
        return
    assert proof['drop'] == message.id and proof['digest'] == delivery_hold.digest(message)
    assert proof['turn'] == delivery_hold.open_turn(rig.seat)
    rig.source.end('Synthetic end')
    assert counted_reply.self_post(rig.seat, asking=True) is None
    assert counted_reply.same_turn(rig.seat, rig.source.path, proof)
    if change == 'later turn':
        rig.source.begin('Later synthetic turn', 'synthetic-model', 'high')
        assert counted_reply.self_post(rig.seat, asking=True) is None
        rig.source.end('Later synthetic end')
        assert not counted_reply.same_turn(rig.seat, rig.source.path, proof)
    elif change == 'another launch':
        other = replace(rig.seat.launched(), start='2')
        monkeypatch.setattr(rig.seat, 'launched', lambda: other)
        assert counted_reply.self_post(rig.seat) is None
    else:
        assert counted_reply.self_post(rig.seat) == proof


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
    return bind_desk(rig, request, reply, store, monkeypatch)


def bind_desk(rig, request, reply, store, monkeypatch):
    rig.live['screens'] = [WAITING['a draft']]
    # The stand-in has only the target pane. Give the caller a stable separate launch.
    origin = dict(pane='%91', pid=901, start='75', at=rig.seat.launched().at, harness='claude')
    monkeypatch.setattr(counted_reply.counted_approval, '_launch_origin', lambda ship, name: origin.copy())
    monkeypatch.setattr(seatmod, 'process_start', lambda pid: {101: '1', 901: '75'}.get(pid, str(pid)))
    rig.binding = counted_reply.prepare(rig.seat, 'desk', order_id=request.id)
    assert rig.binding is not None
    rig.reply, rig.order, rig.store = reply, request, store
    return rig


def capture_handoff(rig, monkeypatch):
    carried = []
    rig.headers = []
    opening = rig.seat._launch_carriage

    def capture(resume_id):
        plan = opening(resume_id)
        carried.append((rig.seat.bound_handoff, plan.text))
        rig.headers.append(plan.header)
        return plan

    monkeypatch.setattr(rig.seat, '_launch_carriage', capture)
    return carried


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
    carried = capture_handoff(rig, monkeypatch)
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
                                    'delivery', 'recovery', 'program working', 'missing close', 'posting turn',
                                    'provider refusal', 'write bound', 'newer reply', 'permission', 'prior retirement'])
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
    elif change == 'prior retirement':
        rig.live['alive'] = True
        monkeypatch.setattr(rig.seat, 'retiring', lambda: dict(pid=None, start=None))
    elif change == 'permission':
        declaration = rig.ship.file
        declaration.write_text(declaration.read_text().replace('refresh = true', 'refresh = false'))
    elif change == 'recovery':
        monkeypatch.setattr(recovery, 'held', lambda seat: 'synthetic recovery')
    elif change == 'program working':
        rig.live['screens'] = [replace(WAITING['a draft'], working=True)]
    elif change == 'posting turn':
        monkeypatch.setattr(counted_reply, 'same_turn', lambda *args: False)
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
    if change == 'posting turn':
        assert 'its handoff may be stale because the ship cannot prove it was posted in the last closed turn' in answer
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


def native_reply(tmp_path, monkeypatch, form, *, self_release=False, role=None, refresh=True):
    """Publish inside an actual open native turn, append its report, watch and close."""
    if role == 'desk':
        from . import test_restart_input_proof as source
        original = source.ship_with

        def own_desk(*args, **kwargs):
            ship = original(*args, **kwargs)
            # A seat with no role takes its name as its role, so the seat named desk gets an ordinary one.
            text = ship.file.read_text().replace('role="desk"', 'role="worker"')
            ship.file.write_text(text.replace('[seats.worker]', '[seats.worker]\nrole="desk"'))
            return source.load(ship.folder)

        monkeypatch.setattr(source, 'ship_with', own_desk)
    # The self start takes the declaration the ordinary own counted route takes, so its seat declares refresh too.
    rig = stand_in(tmp_path, monkeypatch, human=role != 'crew', refresh=refresh, version=forms.NEW)
    runtime, record = rig.ship.runtime, rig.source.path
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    launch = rig.seat.launched()
    start = post.now() - timedelta(seconds=20)

    def moment(seconds):
        return start + timedelta(seconds=seconds)

    def append(*rows):
        with record.open('a') as stream:
            for row in rows:
                item = dict(row, sessionId=SESSION)
                if 'timestamp' in item:
                    delta = datetime.fromisoformat(item['timestamp']) - forms.AT
                    item['timestamp'] = (start + delta).isoformat()
                stream.write(json.dumps(item) + '\n')

    def answer(at, name, parent):
        return forms.row('assistant', at, forms.NEW, uuid=name, parentUuid=parent,
                         message=dict(role='assistant', stop_reason='end_turn',
                                      content=[dict(type='text', text='Synthetic answer')]))

    def duration(at, name, parent):
        return forms.row('system', at, forms.NEW, uuid=name, parentUuid=parent,
                         subtype='turn_duration', durationMs=1000)

    # An older closed root, a measured flow row and a notification left in
    # doubt when another prompt intervenes. It owns no call of the new turn.
    record.write_text('')
    previous = forms.typed(-12 if form == 'companion' else -9, 'previous', 'Earlier synthetic request')
    previous.update(uuid='prior', parentUuid=None)
    append(previous)
    parent = 'prior'
    if form == 'companion':
        # A second root shell is still running when this seat arms its watch.
        call, result = receipt('earlier', -10, parent, prompt='previous')
        call['message']['content'][0]['input'].update(
            command='printf synthetic', run_in_background=True, description='Synthetic background work')
        result['toolUseResult'].update(stdout='', backgroundTaskId='syntheticjob')
        result['message']['content'][0]['content'] = (
            'Command running in background with ID: syntheticjob. Output is being written to: /synthetic/job.output. '
            + forms.claude_background.BASH_ACK_GUIDANCE)
        append(call, result)
        parent = result['uuid']
    append(answer(-8, 'prior-answer', parent), duration(-7, 'prior-end', 'prior-answer'))
    flow = remote_event(mixed=True) if form == 'mixed' else remote_snapshot()
    if form == 'marked':
        append(plain_marked_read(), restating_snapshot())
    if form != 'in turn':
        append(flow)
    if form == 'unknown':
        append(dict(type='data-flow-records', v=1, records=[dict(unmeasured='synthetic')]))
    append(forms.queue('enqueue', -4, content=NOTICE))
    monkeypatch.setattr(delivery_hold, '_seat', lambda *args: rig.seat)
    monkeypatch.setattr(delivery_hold, '_seat_at', lambda *args: rig.seat)
    monkeypatch.setattr(request_queue, 'own_proof', lambda name, origin: dict(
        pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='1'))
    if self_release:
        prompt = forms.typed(0, 'prompt-refresh', 'Synthetic request to start a new conversation')
        prompt.update(uuid='prompt-refresh', parentUuid='prior-end')
        call, result = receipt('handoff', 3, 'prompt-refresh')
        append(prompt, call)
        if form == 'in turn':
            append(remote_event(mixed=True))
        with monkeypatch.context() as timing:
            timing.setattr(post, 'now', lambda: moment(3))
            reply = replace(store.prepare('order', 'worker', 'worker', 'Synthetic carry text'),
                            speed=post.HANDOFF_SPEED)
            counted_reply.post_self(rig.ship, reply)
        drop = post.drop_dir(runtime, 'worker') / f'{reply.id}.json'
        ask, asked = receipt('release', 6, 'handoff-result')
        append(result, ask)
        rig.reply, rig.store = reply, store
        lines = (['Protected work: none open', 'Handed on: none'] if role == 'crew' else
                 [f'{kind}: none open' for kind in handoff_refresh.OFFICE])
        rig.lines = [f'Handoff: {reply.short}', *lines]
        monkeypatch.setattr(seatmod, 'process_start', lambda pid: '1' if pid == 101 else str(pid))
        monkeypatch.setenv('QD_SEAT', 'worker')
        monkeypatch.setattr(cli, 'load_ship', lambda args: rig.ship)
        monkeypatch.setattr(caller_seat, 'read', lambda *_: SimpleNamespace(kind='seat', name='worker'))

        def file_self(lines):
            def filing(runtime, data, context, *, wait):
                assert wait == 0 and data == dict(seat='worker', resume=False, release=True)
                rig.context = context
                phase, name = request_queue.file_counted(runtime, data, context)
                assert phase == 'filed'
                return runtime / 'requests' / f'{name}.json'

            monkeypatch.setattr(service, 'request_counted', filing)
            words = ['fresh', '--release']
            for line in lines:
                words.extend(['--readiness', line])
            return cli.cmd_fresh(cli.build_parser().parse_args(words))

        def publish():
            store.publish_text(reply, drop.read_text())
            drop.unlink()

        def finish():
            append(asked, answer(10, 'final-answer', 'release-result'), duration(11, 'end', 'final-answer'))

        def later():
            prompt = forms.typed(12, 'later-prompt', 'Later synthetic input')
            prompt.update(uuid='later', parentUuid='end')
            append(prompt, answer(13, 'later-answer', 'later'), duration(14, 'later-end', 'later-answer'))

        rig.file_self, rig.publish, rig.finish, rig.later = file_self, publish, finish, later
        rig.moment = moment
        rig.live['screens'] = [WAITING['a draft']]
        return rig

    with monkeypatch.context() as timing:
        timing.setattr(post, 'now', lambda: moment(-2))
        request = store.new('order', 'desk', 'worker', handoff_refresh.request_text(True),
                            subject=handoff_refresh.SUBJECT)
        timing.setattr(post, 'now', lambda: moment(-1))
        attempts.close(attempts.open(request, 'worker', launch.pane, launch.pid, launch.at), 'delivered')
        prompt = forms.typed(0, 'prompt-refresh', post.typed([request]).rstrip('\n'))
        prompt.update(uuid='prompt-refresh', parentUuid='prior-end')
        call, result = receipt('handoff', 3, 'prompt-refresh')
        append(prompt, call)
        timing.setattr(post, 'now', lambda: moment(3))
        reply = store.prepare('order', 'worker', 'worker', 'Synthetic carry text', re=request.id)
        assert delivery_hold.prove(rig.ship, reply) is not None
        store.write(reply)
        report, reported = receipt('report', 6, 'handoff-result', tool='Read')
        append(result, report)
        timing.setattr(post, 'now', lambda: moment(6))
        lines = [f'Handoff: {reply.short}', *(f'{kind}: none open' for kind in handoff_refresh.OFFICE)]
        store.new('report', 'worker', post.SHIP, '\n'.join(lines), re=request.id)
    _, watch, ack, _ = forms.started_watch()
    watch.update(timestamp=forms.stamp(8), parentUuid='report-result')
    watch['message']['content'][0]['input']['command'] = str(runtime / 'bin/qd') + ' inbox --wait'
    ack.update(timestamp=forms.stamp(9), uuid='watch-result', promptId='prompt-refresh')
    append(reported, watch, ack, answer(10, 'final-answer', 'watch-result'), duration(11, 'end', 'final-answer'))
    if form == 'tail':
        append(dict(type='data-flow-records', v=1, records=[dict(unmeasured='synthetic')]))
    state, turns = rig.seat.harness.read(record)
    assert state.turn_open is False and state.last_input_at == start
    assert state.queue_error == HELD and state.pending_tools is None
    assert [t.inbox_watch_started for t in state.active_tools if t.inbox_watch_started] == [moment(8)]
    if form == 'companion':
        assert len(state.active_tools) == 2 and ActiveTool('Bash', moment(-9)) in state.active_tools
    else:
        assert len(state.active_tools) == 1
    assert getattr(state, '_refresh_background', None) is None
    with pytest.raises(ValueError):
        rig.seat.harness.person_inputs(record, ())
    close = rig.seat.harness.closed_for_refresh(state, forms.NEW)
    if form == 'mixed':
        assert close is None and state.input_hold
    else:
        assert close is not None and close.turn.index == turns[-1].index
        if form != 'tail':
            assert close.tail_clear
    assert turns[-1].started == start and turns[-1].ended == moment(11)
    assert counted_reply.independent_hold(rig.seat, state) == counted_reply.BACKGROUND_UNPROVED
    publication = delivery_hold.publication(delivery_hold.load(runtime, 'worker'), reply.id)
    assert counted_reply.same_turn(rig.seat, record, publication)
    rig.ordinary = state
    if form == 'companion':
        # Supply the registration. Let the ordinary check match the generated
        # call and acknowledgement itself before it asks whether the watch is alone.
        # It carries its generation, as every proved registration does; no binding of it is saved.
        registration = dict(watch=f'197 {moment(8.5).isoformat()}\n', previous=launch.at, generation='c' * 32)
        monkeypatch.setattr(inbox_watch, 'unoffered_registration', lambda seat, launched: registration)
        original = handoff_refresh.check(SimpleNamespace(runtime=runtime, attempts=attempts),
                                         rig.seat, request.id, store)
        assert original == (None, 'its person-input evidence cannot be read. The native fallback refused because '
                            'its post-report inbox watch is not proved to be the only armed tool')
        assert not handoff_refresh.records(runtime) and not rig.live['killed']

    def later():
        prompt = forms.typed(12, 'later-prompt', 'A later synthetic turn')
        prompt.update(uuid='later', parentUuid='end')
        append(prompt, answer(13, 'later-answer', 'later'), duration(14, 'later-end', 'later-answer'))

    rig.later = later
    bind_desk(rig, request, reply, store, monkeypatch)
    if form == 'companion':
        rig.live['screens'] = [RESTING]
    return rig


@pytest.mark.parametrize('route', ['refresh', 'fresh'])
@pytest.mark.parametrize('form', ['snapshot', 'mixed', 'marked', 'companion', 'unknown', 'tail', 'later'])
def test_native_waiting_doubt_needs_its_own_execution_and_turn_proof(tmp_path, monkeypatch, route, form):
    rig = native_reply(tmp_path, monkeypatch, form)
    monkeypatch.setenv('QD_SEAT', 'desk')
    monkeypatch.setattr(cli, 'load_ship', lambda args: rig.ship)
    monkeypatch.setattr(service, 'alive', lambda runtime: True)
    monkeypatch.setattr(caller_seat, 'read', lambda *_: SimpleNamespace(kind='seat', name='desk'))
    # Both commands must file the same selection. Replace the client's wait
    # with a service pass that decides from the native rows.

    def request(runtime, kind, **data):
        assert kind == 'refresh' and data['posted_reply'] == rig.binding
        return decide(rig, request_queue.enqueue(runtime, kind, data), monkeypatch)

    def counted(runtime, data, context):
        assert context['posted_reply'] == rig.binding
        phase, name = request_queue.file_counted(runtime, data, context)
        assert phase == 'filed'
        return decide(rig, runtime / 'requests' / f'{name}.json', monkeypatch)

    monkeypatch.setattr(service, 'request', request)
    monkeypatch.setattr(service, 'request_counted', counted)
    original = rig.seat._preflight_fresh
    seen = []
    carried = capture_handoff(rig, monkeypatch)

    def preflight(launch):
        original(launch)
        assert rig.seat.harness.state(rig.source.path) == rig.ordinary
        seen.append(rig.seat.bound_handoff)
        if form == 'later':
            rig.live['alive'] = True
            rig.later()
            held = delivery_hold.load(rig.ship.runtime, 'worker')
            assert not counted_reply.same_turn(rig.seat, rig.source.path, delivery_hold.publication(held, rig.reply.id))

    monkeypatch.setattr(rig.seat, '_preflight_fresh', preflight)
    args = SimpleNamespace(seat='worker', order=rig.order.short, why='compactions', request_text=False)
    answer = (cli.cmd_refresh if route == 'refresh' else cli.cmd_fresh)(args)
    if form in ('unknown', 'tail'):
        expected = ('the ship cannot classify all tool activity, so it cannot rule out unfinished foreground work'
                    if form == 'unknown' else
                    'a row after the handoff turn is unexplained, so the ship cannot rule out a later turn')
        assert 'refused' in answer and expected in answer
        assert not seen and not rig.live['killed'] and not carried and not rig.launches
    elif form == 'later':
        assert 'stale' in answer and seen == [rig.reply.id] and not rig.live['killed']
    else:
        assert handoff_refresh.started_line('worker', rig.order.id) in answer
        assert seen == [rig.reply.id] and rig.live['killed'] == ['%1'] and len(rig.launches) == 1
        use, = handoff_refresh.records(rig.ship.runtime)
        assert use['phase'] == 'done' and use['remote_input'] == ['before']
        assert use['handoff'] == rig.reply.id and len(use['notices']) == 2
        assert carried == [(rig.reply.id, post.typed([rig.reply], whole=True))]
        assert counted_reply.prepare(rig.seat, 'desk') is None


def read_native_reason(rig, state, counted):
    report, = [r for r in rig.store.replies(rig.order) if r.kind == 'report']
    return rig.seat.harness.refresh_handoff_turn(
        rig.source.path, rig.seat.launched(), rig.order, rig.reply, report,
        matches_request=lambda text: text.strip() == post.typed([rig.order]).strip(),
        delivery=((rig.order.at,), ()), state=state, watch_rest=None,
        allow_remote=True, counted_reply=counted)


@pytest.mark.parametrize(('reason', 'words'), [
    ('unclassified Remote Control row before the request turn',
     'the ship cannot identify what an earlier Remote Control row recorded before the request'),
    ('record chronology before the request turn is unproved',
     'the ship cannot put the earlier activity in time order with the request'),
    ('unreadable physical row before the request turn',
     'a row before the request cannot be read, so the ship cannot place the earlier input'),
    ('unreadable physical row in the handoff turn',
     'a record row is missing or unreadable, so the ship cannot rule out a later turn'),
    ("a tool or unclassified reply in its own notice's turn",
     'the ship cannot prove that the reply to its own notice made no tool call'),
    ("unclassified row in its own notice's turn",
     'the ship cannot show that a row belongs only to the handling of its own notice'),
    ('unclassified physical file-history row in the handoff turn',
     'the ship cannot tell whether a file history row in the handoff turn is only bookkeeping'),
    ('unclassified or unlinked physical row in the handoff turn',
     'the ship cannot place a record row in the chain of events in the handoff turn'),
    ('unclassified assistant row in the handoff turn',
     'the ship cannot identify the reply or tool activity in an assistant row in the handoff turn'),
    ('unclassified physical row in the handoff turn',
     'the ship cannot tell what happened in one row of the handoff turn'),
    ('later turn or unclassified row after the handoff turn',
     'a row after the handoff turn is unexplained, so the ship cannot rule out a later turn'),
    ('a Remote Control input of unknown time, unbound in its data-flow row',
     'the ship cannot place a Remote Control input before or after the handoff'),
])
def test_counted_refusals_name_the_missing_evidence_only_for_the_counted_reader(
        tmp_path, monkeypatch, reason, words):
    rig = native_reply(tmp_path, monkeypatch, 'snapshot')
    # Supply just the classifier's refusal. Exercise both renderings on the same request.
    classifier = '_refresh_before_request' if 'before the request' in reason else '_refresh_native_turn'
    monkeypatch.setattr(claude, classifier, lambda *args, **kwargs: (None, reason))
    for counted, expected in [(False, reason), (True, words)]:
        assert read_native_reason(rig, rig.ordinary, counted) == (expected, ())


@pytest.mark.parametrize(('changes', 'words'), [
    (dict(turn_open=None),
     'the ship cannot prove that the last turn ended'),
    (dict(open_tool='Read'),
     'a foreground tool is still open'),
    (dict(error_hold='synthetic'),
     'the second reading shows an unresolved failure'),
    (dict(input_hold='synthetic'),
     'the second reading still cannot account for the input'),
    (dict(last_input_at=forms.AT),
     'the two readings disagree about the time of the last input'),
    (dict(active_tools=(ActiveTool('Read', forms.AT),)),
     'the two readings disagree about which tools are active'),
    (dict(queue_error=HELD),
     'the two readings disagree about what is waiting in the queue'),
    (dict(pending_tools=None),
     "the ship cannot prove that the remaining tools are this seat's own background work"),
])
def test_execution_refusals_name_the_failed_check(changes, words):
    state = claude._ClaudeState(pending_tools=())
    view = SimpleNamespace(tools_known=True, state=lambda **kwargs: replace(state, **changes))
    complete = SimpleNamespace(ends_newline=True, skipped=())
    launch = SimpleNamespace(at=forms.stamp(-60))
    assert claude._counted_execution_refusal(view, complete, state, launch) == words


def test_counted_execution_names_an_incomplete_record():
    state = State(pending_tools=())
    view = SimpleNamespace(tools_known=True, state=lambda **kwargs: state)
    incomplete = SimpleNamespace(ends_newline=False, skipped=())
    assert claude._counted_execution_refusal(view, incomplete, state, None) == (
        'the ship cannot prove that every record row is complete and readable')


@pytest.mark.parametrize(('changes', 'words'), [
    (dict(input_hold='synthetic'), 'the ship cannot establish when the remaining input arrived'),
    (dict(error_hold='synthetic'), 'the ship cannot identify the error in the handoff turn'),
])
def test_counted_turn_names_the_remaining_hold(tmp_path, monkeypatch, changes, words):
    rig = native_reply(tmp_path, monkeypatch, 'snapshot')
    assert read_native_reason(rig, claude._ClaudeState(**changes), True) == (words, ())


def ask_self(rig, monkeypatch):
    with monkeypatch.context() as timing:
        timing.setattr(post, 'now', lambda: rig.moment(6))
        return rig.file_self(rig.lines)


@pytest.mark.parametrize('role,placement', [('desk', 'mixed'), ('office', 'in turn'), ('crew', 'mixed')])
def test_own_release_waits_for_filing_and_the_exact_turn_then_carries_once(tmp_path, monkeypatch, role, placement):
    rig = native_reply(tmp_path, monkeypatch, placement, self_release=True, role=role)
    path = ask_self(rig, monkeypatch)
    journal = request_queue.metadata(path)['posted_reply']
    assert journal['attempt'] == path.stem and journal['readiness'] == rig.lines
    assert journal['target']['publication']['digest'] == delivery_hold.digest(rig.reply)
    carried = capture_handoff(rig, monkeypatch)
    for dimension in ('filing', 'turn-open'):
        svc = Service(rig.ship, rig.seat.tmux)
        try:
            monkeypatch.setattr(svc, 'seat', lambda _: rig.seat)
            svc.requests()
        finally:
            svc.ledger.close()
        assert request_queue.metadata(path)['waiting']['dimension'] == dimension
        assert not rig.live['killed']
        if dimension == 'filing':
            rig.publish()
    rig.finish()
    assert rig.seat.harness.state(rig.source.path).input_hold == claude.MIXED_REMOTE_INPUT
    assert handoff_refresh.started_line('worker', rig.reply.id) in decide(rig, path, monkeypatch)
    assert rig.live['killed'] == ['%1'] and len(rig.launches) == 1
    assert any(key == rig.reply.id and rig.reply.body in (text or '') for key, text in carried)
    use, = handoff_refresh.records(rig.ship.runtime)
    assert use['phase'] == 'done' and use['handoff'] == rig.reply.id
    assert use['remote_input'] == ['untimed']
    assert len(use['notices']) == 2 and use['notices'][-1] in handoff_refresh.status(rig.ship, lambda _: rig.seat)
    notices = [item.body for item in post.Store(rig.ship.runtime).all() if item.to == 'desk']
    if role == 'desk':
        assert not notices and any(use['notices'][0] in header for header in rig.headers)
    else:
        assert len(notices) == 2
    assert all(rig.reply.body not in line for line in notices + use['notices'])
    assert request_queue.file_counted(rig.ship.runtime, dict(seat='worker', release=True, resume=False),
                                      rig.context)[0] == 'settled'


@pytest.mark.parametrize('change', ['missing', 'partial', 'mismatch', 'open work', 'earlier'])
def test_self_release_requires_its_own_complete_current_statement(tmp_path, monkeypatch, change):
    rig = native_reply(tmp_path, monkeypatch, 'mixed', self_release=True)
    rig.publish()
    reason = counted_reply.MISMATCH
    if change == 'missing':
        # Lines given but empty stay on this route. A release with no lines at all is ordinary (below).
        with pytest.raises(ShipError) as refused:
            counted_reply.prepare_self(rig.seat, [])
        assert str(refused.value) == counted_reply.MISSING
        rig.lines = ['']
        reason = counted_reply.PARTIAL
    elif change == 'partial':
        rig.lines.pop()
        reason = counted_reply.PARTIAL
    elif change == 'mismatch':
        rig.lines[0] = 'Handoff: ord-other'
    elif change == 'open work':
        rig.lines[1] = 'Public release: open'
    else:
        rig.finish()
        rig.later()
        reason = counted_reply.STALE
    with pytest.raises(ShipError) as refused:
        rig.file_self(rig.lines)
    assert str(refused.value) == reason
    assert not rig.live['killed'] and not rig.launches


@pytest.mark.parametrize('refresh', [True, False])
def test_crew_statement_and_no_standalone_handoff(tmp_path, monkeypatch, refresh):
    rig = stand_in(tmp_path, monkeypatch, refresh=refresh)
    assert counted_reply.prepare_self(rig.seat, None) is None
    lines = ['Handoff: ord-synthetic', 'Protected work: finished', 'Handed on: none']
    store = post.Store(rig.ship.runtime)
    assert counted_reply.readiness_problem(rig.seat, store, lines, 'ord-synthetic') is None
    assert counted_reply.readiness_problem(rig.seat, store, lines[:-1], 'ord-synthetic') == counted_reply.PARTIAL
    with pytest.raises(ShipError) as refused:
        counted_reply.prepare_self(rig.seat, lines)
    assert str(refused.value) == (counted_reply.STALE if refresh else counted_reply.NOT_ENABLED)


def no_self_filing(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError('a bare or refused release filed a counted self start')
    monkeypatch.setattr(service, 'request_counted', refuse)


@pytest.mark.parametrize('refresh', [True, False])
@pytest.mark.parametrize('role', ['crew', 'desk'])
@pytest.mark.parametrize('turn', ['same', 'later'])
def test_a_bare_release_after_a_standalone_handoff_stays_ordinary(tmp_path, monkeypatch, turn, role, refresh):
    from quarterdeck import refresh_attempts
    rig = native_reply(tmp_path, monkeypatch, 'mixed', self_release=True, role=role, refresh=refresh)
    rig.publish()
    if turn == 'later':
        rig.finish()
        rig.later()
        # The judge's case: the launch's self proof outlives its posting turn.
        assert counted_reply.self_post(rig.seat) is not None
    else:
        assert counted_reply.self_post(rig.seat, asking=True) is not None
    no_self_filing(monkeypatch)
    asked = []

    def ordinary(runtime, kind, **fields):
        asked.append((kind, fields))
        return 'synthetic ordinary answer'

    monkeypatch.setattr(service, 'request', ordinary)
    monkeypatch.setattr(service, 'alive', lambda runtime: True)
    monkeypatch.setattr(rig.seat, 'is_working', lambda *args, **kwargs: True)
    assert cli.cmd_fresh(cli.build_parser().parse_args(['fresh', '--release'])) == 'synthetic ordinary answer'
    (kind, fields), = asked
    assert kind == 'relaunch' and fields['seat'] == 'worker'
    assert fields['release'] is True and fields['resume'] is False and 'posted_reply' not in fields
    assert not refresh_attempts.lookup(rig.ship.runtime, 'worker')
    assert not rig.live['killed'] and not rig.launches


@pytest.mark.parametrize('point,lines', [('request', 'complete'), ('request', 'incomplete'), ('filing', 'complete')])
def test_a_seat_without_refresh_refuses_the_self_route_in_fixed_words(tmp_path, monkeypatch, point, lines):
    rig = native_reply(tmp_path, monkeypatch, 'mixed', self_release=True, refresh=point == 'filing')
    rig.publish()
    if lines == 'incomplete':
        rig.lines.pop()
    if point == 'filing':
        # The declaration changes between the request's own check and its filing, which checks it again.
        filing = request_queue.file_counted

        def changed(runtime, data, context, **kwargs):
            monkeypatch.setattr(rig.seat, 'spec', replace(rig.seat.spec, refresh=False))
            return filing(runtime, data, context, **kwargs)

        monkeypatch.setattr(request_queue, 'file_counted', changed)
    else:
        no_self_filing(monkeypatch)
    with pytest.raises(ShipError) as refused:
        rig.file_self(rig.lines)
    assert str(refused.value) == counted_reply.NOT_ENABLED
    assert not list((rig.ship.runtime / 'requests').glob('*'))
    assert not rig.live['killed'] and not rig.launches


def without_refresh(rig):
    text = rig.ship.file.read_text()
    assert text.count('refresh = true') == 1
    rig.ship.file.write_text(text.replace('refresh = true', ''))


@pytest.mark.parametrize('point', ['decision', 'final admission'])
def test_a_declaration_changed_after_filing_refuses_the_self_start(tmp_path, monkeypatch, point):
    from quarterdeck import end_proof, refresh_attempts
    rig = native_reply(tmp_path, monkeypatch, 'mixed', self_release=True)
    rig.publish()
    path = ask_self(rig, monkeypatch)
    rig.finish()
    if point == 'decision':
        without_refresh(rig)
    else:
        preflight = rig.seat._preflight_fresh

        def change(launch):
            preflight(launch)
            without_refresh(rig)

        monkeypatch.setattr(rig.seat, '_preflight_fresh', change)
    answer = decide(rig, path, monkeypatch)
    assert 'refused' in answer and counted_reply.NOT_ENABLED in answer
    assert not rig.live['killed'] and not rig.launches
    entry, = refresh_attempts.lookup(rig.ship.runtime, 'worker')
    assert entry['phase'] == 'refused' and entry.get('cause') == 'not-enabled'
    if point == 'final admission':
        # The stop's own last check refuses in end_proof's words, which carry the same fixed reason.
        assert end_proof.words(rig.seat, 'fresh', counted_reply.NOT_ENABLED, look=False).rstrip('.') in answer
        served_at_the_stop(answer, counted_reply.NOT_ENABLED)
    else:
        assert refresh_attempts._final_form().fullmatch(answer.splitlines()[0]) is None, "not the stop's form"


def served_at_the_stop(answer, why):
    """The answer the service records for a refusal at the stop: its one wrapper (Service.requests' f'refused:
    {error}') around the act's own line, which Seat._fresh_with_counted_handoff raised as end_proof.Held unchanged; and
    the seat and the fixed reason read back from it exactly."""
    from quarterdeck import refresh_attempts
    first = answer.splitlines()[0]
    assert first.startswith('refused: refused: worker: not started fresh on request ')
    found = refresh_attempts._final_form().fullmatch(first)
    assert found is not None and found.group('seat', 'why') == ('worker', why)


def at_the_last_check(rig, monkeypatch, check):
    """The stop's own last check (Seat._require_counted_handoff) reads CHECK in place of handoff_refresh.check, every
    check before the stop as it was: the preflight runs first, then the last check."""
    preflight = rig.seat._preflight_fresh

    def change(launch):
        preflight(launch)
        monkeypatch.setattr(handoff_refresh, 'check', check)

    monkeypatch.setattr(rig.seat, '_preflight_fresh', change)


# One reason for each fixed label the stop's last check can name.
LAST_CHECK = list({label: why for why, label in reversed(FINAL)}.items())


@pytest.mark.parametrize('label,why', LAST_CHECK, ids=[label for label, _ in LAST_CHECK])
def test_each_fixed_reason_refused_at_the_stop_is_recorded_and_the_launch_stays(tmp_path, monkeypatch, label, why):
    from quarterdeck import compaction, end_proof, refresh_attempts
    rig = native_reply(tmp_path, monkeypatch, 'mixed', self_release=True)
    rig.publish()
    path = ask_self(rig, monkeypatch)
    rig.finish()
    at_the_last_check(rig, monkeypatch, lambda *args, **kwargs: (None, why))
    answer = decide(rig, path, monkeypatch)
    assert compaction.PREFLIGHT_REFUSED in answer
    assert end_proof.words(rig.seat, 'fresh', why, look=False).rstrip('.') in answer
    served_at_the_stop(answer, why)
    assert not rig.live['killed'] and not rig.launches
    entry, = refresh_attempts.lookup(rig.ship.runtime, 'worker')
    assert (entry['phase'], entry['reason'], entry.get('cause')) == ('refused', 'act-check', label)


def test_a_grouped_reading_changed_at_the_stop_is_recorded_and_the_launch_stays(tmp_path, monkeypatch):
    """The seat's own grouped comparison at the stop: both readings pass, the second differs."""
    from quarterdeck import end_proof, refresh_attempts
    rig = native_reply(tmp_path, monkeypatch, 'mixed', self_release=True)
    rig.publish()
    path = ask_self(rig, monkeypatch)
    rig.finish()
    readings = itertools.count()

    def check(*args, acting=None, **kwargs):
        acting.grouped_stop, acting.grouped_reading = 'synthetic stop', next(readings)
        return None, None

    at_the_last_check(rig, monkeypatch, check)
    answer = decide(rig, path, monkeypatch)
    why = 'its grouped restart reading changed at the stop'
    assert end_proof.words(rig.seat, 'fresh', why, look=False).rstrip('.') in answer
    served_at_the_stop(answer, why)
    assert next(readings) >= 2, 'both readings were taken under the final admission'
    assert not rig.live['killed'] and not rig.launches
    entry, = refresh_attempts.lookup(rig.ship.runtime, 'worker')
    assert (entry['phase'], entry['reason'], entry.get('cause')) == ('refused', 'act-check', 'grouped-restart')


@pytest.mark.parametrize('hold', ['later', 'override', 'statement', 'publication', 'deadline', 'delivery',
                                  'working', 'write bound', 'refusal', 'recovery', 'unknown end', 'lock', 'last check'])
def test_own_release_preserves_independent_holds(tmp_path, monkeypatch, hold):
    from quarterdeck import override_stop
    rig = native_reply(tmp_path, monkeypatch, 'mixed', self_release=True)
    rig.publish()
    path = ask_self(rig, monkeypatch)
    rig.finish()
    if hold == 'later':
        rig.later()
    elif hold == 'override':
        monkeypatch.setattr(override_stop, 'counts', lambda *_: False)
    elif hold in ('statement', 'publication'):
        journal = request_queue.metadata(path)
        bound = journal['posted_reply']
        if hold == 'statement':
            bound['readiness'][-1] = 'File handed to a door: finished'
        else:
            bound['target']['publication']['digest'] = 'different'
        request_queue.save_metadata(path, journal)
    elif hold == 'last check':
        preflight = rig.seat._preflight_fresh

        def change(launch):
            preflight(launch)
            journal = request_queue.metadata(path)
            journal['posted_reply']['readiness'].pop()
            request_queue.save_metadata(path, journal)

        monkeypatch.setattr(rig.seat, '_preflight_fresh', change)
    elif hold == 'deadline':
        monkeypatch.setattr(post, 'now', lambda: rig.moment(6 + service.OWN_FRESH_SECONDS))
    elif hold == 'delivery':
        monkeypatch.setattr(pending, 'active', lambda seat: True)
    elif hold == 'working':
        rig.live['screens'] = [replace(RESTING, working=True)]
    elif hold == 'write bound':
        monkeypatch.setattr(write_bound, 'reason', lambda *_: 'synthetic bound')
    elif hold == 'refusal':
        monkeypatch.setattr(refusal, 'conversations', lambda *_: [dict(launch=refusal.launch_key(rig.seat))])
    elif hold == 'recovery':
        monkeypatch.setattr(recovery, 'held', lambda *_: 'synthetic recovery')
    elif hold == 'unknown end':
        with rig.source.path.open('a') as stream:
            stream.write(json.dumps(dict(type='data-flow-records', v=1, records=[dict(unmeasured='synthetic')])) + '\n')
    else:
        def busy(*args, **kwargs):
            raise seatmod.TransitionBusy('synthetic lock')
        monkeypatch.setattr(Service, 'relaunch', busy)
    answer = decide(rig, path, monkeypatch)
    assert 'refused' in answer and not rig.live['killed'] and not rig.launches
    if hold in ('statement', 'publication'):
        assert counted_reply.MISMATCH in answer
    if hold == 'last check':
        assert counted_reply.PARTIAL in answer
