"""Generated transcript of a subscription limit at the end of an inbox-watch turn."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import follow, handoff_refresh, idle, output_limit, post, provenance, quota, refusal, trusted_files, watch
from quarterdeck.door import Door
from quarterdeck.harness import claude, claude_background
from quarterdeck.harness.limits import Usage, Window
from quarterdeck.harness.types import Screen
from quarterdeck.seat import Launched, Seat
from quarterdeck.service import Service
from quarterdeck.ship import Pool, SeatSpec, Session, Ship
from quarterdeck.tmux import Pane

from tests.contract.test_claude_own_watch import AT, OUT, SESSION, completed_notice, queue, row, started_watch
from tests.unit.test_spent_only_walls import terminal_refusal_rows


VERSION = claude_background.LINKED_VERSION
START = 5
REFUSAL = START + .339


def generated_rows(version=VERSION):
    history = started_watch()
    # Pad the invented output path to the reported notice length. The path is never opened.
    notice = completed_notice()
    output = OUT + 'x' * (456 - len(notice))
    notice = notice.replace(OUT, output)
    result = history[2]['message']['content'][0]
    result['content'] = result['content'].replace(OUT, output)
    carrier = row('user', START + .045, VERSION, parentUuid=history[-1]['uuid'], uuid='notice',
                  promptSource='system', rowSource='recorded', turnOrigin='task_notification',
                  promptId='notice-prompt', turnPromptId='notice-prompt', queueSkipAttachments=True,
                  origin=dict(kind='task-notification', producer='session-task', runId='synthetic-run'),
                  message=dict(role='user', content=notice))
    request = dict(type='api-request', sessionId=SESSION, version=VERSION, querySource='repl_main_thread',
                   timestamp=row('system', START + .110, VERSION)['timestamp'], id='request',
                   shapeHash='1' * 64, params={}, keep=0, tail=['2' * 64], cacheControl=[], requestDigest='3' * 64)
    refusal = terminal_refusal_rows(at=AT + timedelta(seconds=REFUSAL), session=SESSION)[-1]
    refusal.update(parentUuid=carrier['uuid'])
    rows = history + [queue('enqueue', START, content=notice), queue('dequeue', START + .027),
                      carrier, request, refusal]
    return [dict(entry, version=version) if 'version' in entry else entry for entry in rows]


def append(path, *rows):
    with path.open('a', encoding='utf-8') as stream:
        stream.writelines(json.dumps(row) + '\n' for row in rows)


@pytest.fixture
def record(tmp_path):
    return tmp_path / f'{SESSION}.jsonl'


@pytest.mark.parametrize('version', sorted(claude_background.DEQUEUE_VERSIONS))
@pytest.mark.parametrize('with_request', [True, False])
def test_the_last_native_plan_limit_ends_the_watch_turn(record, version, with_request):
    rows = generated_rows(version)
    if not with_request:
        del rows[-2]
    append(record, *rows)
    state, turns = claude.read(record)
    wall, = state.walls
    assert wall.at == AT + timedelta(seconds=REFUSAL)
    assert state.queue_error is None and state.queued == state.pending_tools == ()
    assert state.turn_open is False
    assert state.ended_at_limit is True
    assert state.completed_turns[-1] == turns[-1]
    assert turns[-1].ended == wall.at and turns[-1].successful is False
    assert idle.check(state) is None


def assert_open(state):
    assert state.turn_open is True and state.ended_at_limit is None
    assert len(state.completed_turns) == 1
    assert idle.check(state) is not None


def later_row(kind):
    if kind == 'retry':
        return dict(generated_rows()[-2], id='retry', timestamp=row('system', 6, VERSION)['timestamp'])
    if kind == 'queued-input':
        return queue('enqueue', 6, content='Another generated prompt.')
    block = dict(type='text', text='Further generated output.')
    if kind == 'tool':
        block = dict(type='tool_use', id='toolu_Generated', name='Read', input={})
    return row('assistant', 6, VERSION, uuid='later', parentUuid='synthetic-refusal',
               message=dict(role='assistant', stop_reason='end_turn', content=[block]))


@pytest.mark.parametrize('kind', ['retry', 'queued-input', 'tool', 'output'])
def test_later_work_reopens_the_tail_proof_on_both_readers(record, tmp_path, kind):
    rows = [*generated_rows(), later_row(kind)]
    for index, entry in enumerate(rows):
        append(record, entry)
        actual, turns = claude.read(record)
        # A separate path with the same native session and a complete copy has no append cache.
        cold = tmp_path / str(index) / record.name
        cold.parent.mkdir()
        append(cold, *rows[:index + 1])
        full, full_turns = claude.read(cold)
        assert replace(actual, last_write=full.last_write) == full and turns == full_turns
        if index == len(rows) - 3:
            assert_open(actual)  # the request has no terminal row yet
        elif index == len(rows) - 2:
            assert actual.turn_open is False and actual.ended_at_limit is True
    assert_open(actual)
    assert len(actual.walls) == 1
    if kind == 'queued-input':
        assert actual.queued == ('Another generated prompt.',)


@pytest.mark.parametrize('change', [
    dict(error='server_error'),
    dict(isApiErrorMessage=False),
    dict(failedResponseHadNoToolCall=False),
    dict(apiErrorIsTransient=True),
    dict(apiErrorStatus=503),
    dict(parentUuid='other'),
    dict(sessionId='foreign'),
    dict(isSidechain=True),
    dict(version='0.0.0'),
    dict(uuid='notice'),
], ids=['other-error', 'flag', 'tool-evidence', 'transient', 'status', 'parent', 'session', 'sidechain',
        'version', 'duplicate-id'])
def test_a_nearby_error_form_keeps_the_turn_open(record, change):
    *prompt, limit = generated_rows()
    append(record, *prompt, dict(limit, **change))
    assert_open(claude.state(record))


@pytest.mark.parametrize('part', ['newline', 'json'])
def test_an_incomplete_terminal_row_is_held_until_its_last_bytes(record, part):
    *prompt, limit = generated_rows()
    append(record, *prompt)
    line = json.dumps(limit) + '\n'
    split = -1 if part == 'newline' else -5
    with record.open('a') as stream:
        stream.write(line[:split])
    assert_open(claude.state(record))
    with record.open('a') as stream:
        stream.write(line[split:])
    assert claude.state(record).ended_at_limit is True
    with record.open('a') as stream:
        stream.write('{"type":')
    assert_open(claude.state(record))


def test_stop_reason_without_the_native_error_can_never_supply_a_turn_end(record):
    *prompt, limit = generated_rows()
    append(record, *prompt, dict(limit, message=dict(limit['message'], stop_reason='end_turn')))
    before = claude.state(record)
    assert_open(before)
    assert len(before.walls) == 1
    record.unlink()
    append(record, *prompt, limit)
    assert claude.state(record).ended_at_limit is True


@pytest.fixture
def running(tmp_path, monkeypatch):
    pools = {name: Pool(name, 'anthropic') for name in ('first', 'second')}
    spec = SeatSpec('worker', 'crew', 'worker', 'claude', tuple(pools), model='claude-sonnet-4-6',
                    sandbox=False, refresh=True, pool_choices={name: {} for name in pools})
    ship = Ship(tmp_path / 'ship', 'synthetic', 'operator', tmp_path, pools,
                {'crew': Session('crew', 'Synthetic')}, {spec.name: spec})
    pane = Pane('%1', 'Synthetic', spec.name, 1201, 100, 40, False, False, None)
    tmux = SimpleNamespace(pane=lambda identifier: pane if identifier == pane.id else None)
    seat = Seat(ship, spec, tmux)
    path = seat.home / 'projects' / 'generated' / f'{SESSION}.jsonl'
    path.parent.mkdir(parents=True)
    seat.move_to('first')
    launch = Launched(pane.id, pane.pid, (AT - timedelta(seconds=1)).isoformat(), 'first', None,
                      [seat.harness.program], VERSION, 'claude', start='1',
                      provider_route=provenance.provider_route(seat.pool))
    launch.write(seat.trusted / trusted_files.LAUNCH)
    (seat.trusted / trusted_files.RECORD).write_text(f'{path}\n')
    monkeypatch.setattr(Door, 'screen', lambda *_: Screen('', box='', working=False))
    monkeypatch.setattr(post, 'now', lambda: AT + timedelta(seconds=8))
    service = Service(ship, tmux)
    # Both the initial choice and the final check need a current reading of the second subscription.
    now = datetime.now(timezone.utc)
    service.ledger.record_usage('second', Usage((Window('5h', 0.1, now + timedelta(hours=1)),
                                                 Window('7d', 0.2, now + timedelta(days=2))), now))
    assert quota.cached_open(ship, service.ledger, 'second', seat)
    try:
        yield service, seat, path
    finally:
        service.ledger.close()


def test_status_and_follower_observe_the_same_stop(running, monkeypatch):
    service, seat, path = running
    monkeypatch.setattr(follow, 'read_seat', lambda *_: seat)
    *prefix, terminal = generated_rows()
    append(path, *prefix)
    assert watch.activity(seat, datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)).state == 'working'
    assert follow.observe(service.ship, [seat.spec], seat.tmux)[seat.name].turn_open is True
    append(path, terminal)
    assert watch.activity(seat, datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)).state == 'idle'
    assert follow.observe(service.ship, [seat.spec], seat.tmux)[seat.name].turn_open is False
    append(path, later_row('retry'))
    assert watch.activity(seat, datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)).state == 'working'
    assert follow.observe(service.ship, [seat.spec], seat.tmux)[seat.name].turn_open is True


@pytest.mark.parametrize('operation', ['auto-pool', 'select-pool', 'restart', 'fresh'])
def test_service_gates_use_the_record_end_before_acting(running, monkeypatch, operation):
    service, seat, path = running
    move = Mock(return_value='generated pool operation')
    restart = Mock(return_value='generated restart')
    fresh = Mock(return_value='generated fresh start')
    monkeypatch.setattr(seat, 'failover_to', move)
    monkeypatch.setattr(seat, 'restart', restart)
    monkeypatch.setattr(seat, 'fresh', fresh)
    monkeypatch.setattr(service, 'resumes_on', lambda *_: True)
    operations = {
        'auto-pool': (lambda: service._failover_seat(seat), move),
        'select-pool': (lambda: service.select(seat, 'second'), move),
        'restart': (lambda: service.relaunch(seat, True), restart),
        'fresh': (lambda: service.relaunch(seat, False), fresh),
    }
    act, expected = operations[operation]
    *prefix, terminal = generated_rows()
    append(path, *prefix, terminal, later_row('retry'))
    now = post.now()
    wall, = seat.harness.state(path).walls
    service.ledger.quota.observe(str(path), seat.name, seat.pool.name, wall, now)
    assert quota.current_walled(seat, service.ledger)
    act()
    expected.assert_not_called()
    path.write_text('')
    append(path, *prefix, terminal)
    act()
    expected.assert_called_once()
    if operation == 'auto-pool':
        assert move.call_args.args == ('second',)
        assert move.call_args.kwargs['recheck'] is True


def test_the_office_move_gate_holds_if_input_follows_the_limit(running, monkeypatch):
    service, seat, path = running
    monkeypatch.setitem(service.ship.sessions, seat.spec.session, replace(seat.session, human=True))
    append(path, *generated_rows())
    assert service.not_idle_at_wall(seat) is None
    append(path, later_row('queued-input'))
    assert service.not_idle_at_wall(seat) == 'a turn is open'
    assert seat.harness.state(path).queued == ('Another generated prompt.',)


def test_the_limit_stays_out_of_the_refusal_journal_and_output_alarm(running, monkeypatch):
    service, seat, path = running
    monkeypatch.setattr(post, 'now', lambda: AT)
    service.store.new('order', 'operator', seat.name, 'Generated current order.')
    append(path, *generated_rows())
    state = seat.harness.state(path)
    assert state.ended_at_limit is True and state.failure is None and state.walls
    refusal.step(service, seat)
    assert refusal.load(service.runtime, seat.name) == []
    assert output_limit.line(seat, service.store) is None
    # The same reading with an output reason would raise an alarm for the still-open order.
    last = replace(state.completed_turns[-1], end_reason='length')
    monkeypatch.setattr(seat.harness, 'state', lambda _: replace(state, completed_turns=(*state.completed_turns[:-1], last)))
    assert output_limit.line(seat, service.store) == output_limit.LINE.format(seat=seat.name)


def test_a_closed_limit_does_not_prove_a_successful_handoff(running, monkeypatch):
    service, seat, path = running
    monkeypatch.setattr(post, 'now', lambda: AT)
    order = service.store.new('order', 'operator', seat.name, handoff_refresh.request_text(False),
                              subject=handoff_refresh.SUBJECT)
    handoff = service.store.new('order', seat.name, seat.name, 'Generated handoff.', re=order.id)
    service.store.new('report', seat.name, post.SHIP,
                      f'Handoff: {handoff.id}\nProtected work: none open\nHanded on: none', re=order.id)
    *prefix, terminal = generated_rows()
    append(path, *prefix)
    assert handoff_refresh.check(service, seat, order.id, service.store) == (
        None, 'its turn is open or its record cannot be read')
    append(path, terminal)
    assert handoff_refresh.check(service, seat, order.id, service.store) == (
        None, f'its last turn is not proved complete: {handoff_refresh.UNPROVED_END}')
