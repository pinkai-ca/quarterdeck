"""Generated API error rows and ordinary Door/Watch/Service lifecycle stand-ins."""

from datetime import datetime, timezone
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from quarterdeck import headlines, idle, record_follow, service, ship as shipmod, turn_failure, watch
from quarterdeck.door import Delivery, Door
from quarterdeck.harness import claude
from quarterdeck.harness.base import record_fingerprint
from quarterdeck.harness.types import Screen
from quarterdeck.seat import Launched

from .test_claude_background_ordinary import notice
from .test_claude_streaming import append_rows, overload_error, overload_prompt
from .test_spent_only_walls import terminal_refusal_rows

UNMEASURED = '2.1.333'


def relabel(rows, version):
    return [dict(row, version=version) if 'version' in row else row for row in rows]


def overload(version):
    return relabel([overload_prompt(), overload_error()], version)


def refusal(version):
    return relabel(terminal_refusal_rows(), version)


def state_of(tmp_path, rows):
    record = tmp_path / 'synthetic.jsonl'
    append_rows(record, *rows)
    return record, claude.ClaudeHarness().state(record)


def duration():
    return dict(type='system', subtype='turn_duration', sessionId='synthetic', isSidechain=False,
                version=UNMEASURED, timestamp='2026-11-23T09:44:00.000Z')


@pytest.mark.parametrize('form', [overload, refusal], ids=['529-overload', '429-usage-refusal'])
def test_an_unmeasured_terminal_error_holds_the_seat_by_name(tmp_path, form):
    _, state = state_of(tmp_path, form(UNMEASURED))
    assert state.error_hold == claude.API_ERROR_UNMEASURED == 'api error form unmeasured'
    assert state.turn_open is True, 'the turn is never guessed ended'
    held = idle.check(state)
    assert (held.dimension, held.reason) == ('error-unmeasured', 'api error form unmeasured'), 'nothing is typed'


@pytest.mark.parametrize('form', [overload, refusal], ids=['529-overload', '429-usage-refusal'])
def test_on_the_measured_release_the_error_ends_its_turn_as_before(tmp_path, form):
    _, state = state_of(tmp_path, form(claude.TERMINAL_ERROR_VERSION))
    assert getattr(state, 'error_hold', None) is None
    assert state.turn_open is False and idle.check(state) is None


def test_a_later_turn_ends_the_hold(tmp_path):
    later = [dict(type='user', isSidechain=False, version=UNMEASURED, sessionId='synthetic', uuid='later',
                  parentUuid='error', timestamp='2026-11-23T09:50:00.000Z',
                  message=dict(role='user', content='Synthetic later prompt.'))]
    _, state = state_of(tmp_path, overload(UNMEASURED) + later)
    assert getattr(state, 'error_hold', None) is None


@pytest.mark.parametrize('version,expected', [(UNMEASURED, claude.API_ERROR_UNMEASURED), ('2.1.331', None)])
def test_a_root_error_without_the_terminal_envelope(tmp_path, version, expected):
    rows = overload(version)
    rows[1] = dict(rows[1], failedResponseHadNoToolCall=False)  # not the native terminal envelope
    _, state = state_of(tmp_path, rows)
    assert state.turn_open is True and getattr(state, 'error_hold', None) == expected


def test_an_error_outside_an_open_root_turn_does_not_hold(tmp_path):
    rows = overload(UNMEASURED)
    record, state = state_of(tmp_path, rows[:1] + [dict(rows[1], isSidechain=True)])
    assert state.turn_open is True and getattr(state, 'error_hold', None) is None
    append_rows(record, duration(), rows[1])
    state = claude.state(record)
    assert state.turn_open is False and getattr(state, 'error_hold', None) is None


@pytest.mark.parametrize('close', [duration(), dict(overload_prompt(), uuid='interrupt', parentUuid='error',
                                                  message=dict(role='user', content='[Request interrupted by user]'))],
                         ids=['duration', 'interruption'])
def test_a_proved_close_clears_the_open_turn_hold(tmp_path, close):
    record, state = state_of(tmp_path, overload(UNMEASURED))
    assert state.error_hold == claude.API_ERROR_UNMEASURED
    append_rows(record, close)
    state = claude.state(record)
    assert state.turn_open is False and getattr(state, 'error_hold', None) is None
    assert state == claude._Reader(record).state()


@pytest.mark.parametrize('recovered', [False, True], ids=['notice-reply', 'recovered-carrier'])
def test_a_new_notice_turn_does_not_inherit_the_error_hold(tmp_path, recovered):
    record, state = state_of(tmp_path, overload(UNMEASURED))
    assert state.error_hold == claude.API_ERROR_UNMEASURED
    append_rows(record, duration())
    carrier = notice('user')
    if recovered:
        carrier.update(version='2.1.331', sessionId='synthetic', isSidechain=False,
                       uuid='carrier', parentUuid='error', promptId='new-prompt', turnPromptId='new-prompt',
                       promptSource='system', rowSource='recorded', turnOrigin='task_notification',
                       queueSkipAttachments=True,
                       origin=dict(kind='task-notification', producer='session-task', runId='test-run'))
        append_rows(record,
                    dict(type='queue-operation', operation='enqueue', sessionId='synthetic',
                         timestamp='2032-04-05T06:07:03.000Z', content=carrier['message']['content']),
                    dict(type='queue-operation', operation='dequeue', sessionId='synthetic',
                         timestamp='2032-04-05T06:07:03.500Z'), carrier)
    else:
        append_rows(record, carrier, dict(type='assistant', timestamp='2032-04-05T06:07:05Z',
                                         message=dict(role='assistant', content=[dict(type='text', text='Generated reply')])))
    state = claude.state(record)
    assert state.turn_open is True and getattr(state, 'error_hold', None) is None
    cold = claude._Reader(record)
    assert state == cold.state()
    if recovered:
        assert cold.open['input'] == '' and cold.open['refresh_input'] is not None
    else:
        assert cold.open['input'] == carrier['message']['content']
    assert state.last_input == overload_prompt()['message']['content']


def generated_seat(ship, record, *, human=False):
    name = 'worker-1'
    trusted = ship.runtime / 'trusted' / name
    trusted.mkdir(parents=True)
    pane = SimpleNamespace(id='%1', pid=12, height=40, width=100, dead=False, in_mode=False)
    launch = Launched(pane.id, pane.pid, datetime.now(timezone.utc).isoformat(), 'local', None,
                      ['claude'], UNMEASURED, 'claude')
    return SimpleNamespace(name=name, harness=claude.ClaudeHarness(), record=lambda: record,
                           launched=lambda: launch, pane=lambda: pane, trusted=trusted, ship=ship,
                           spec=ship.seat(name), session=SimpleNamespace(human=human), tmux=Mock())


def test_door_holds_then_delivers_with_the_same_empty_screen(tmp_path, drydock, monkeypatch):
    record, _ = state_of(tmp_path, overload(UNMEASURED))
    seat = generated_seat(shipmod.load(drydock), record)
    seat.home = tmp_path / 'home'
    seat.home.mkdir()
    (seat.home / '.claude.json').write_text('{"hasSeenAutoDefaultNudge": true}')
    door = Door(seat)
    box = ['']
    seat.tmux.paste.side_effect = lambda pane, text, **kwargs: box.__setitem__(0, '' if text == '\r' else text)
    monkeypatch.setattr(door, 'screen', lambda **kwargs: Screen('', box=box[0], working=False))
    monkeypatch.setattr(door, 'wall', lambda screen: None)

    assert str(door.reading()) == 'held: api error form unmeasured'
    assert door.deliver('Generated next input', speed='interrupt') == Delivery('withheld', 'held: api error form unmeasured')
    assert seat.tmux.mock_calls == []

    append_rows(record, duration())
    delivery = door.deliver('Generated next input', confirm=False)
    assert delivery.result == 'typed', delivery
    assert seat.tmux.paste.call_args_list == [call('%1', 'Generated next input'), call('%1', '\r', bracketed=False)]
    seat.tmux.keys.assert_not_called()


def account_turn(svc, seat, record):
    path = seat.trusted / turn_failure.FILE
    stamp = json.loads(json.dumps(record_fingerprint(record)))
    until = time.monotonic() + 20
    while time.monotonic() < until:
        svc.account()
        assert svc.accounting_health.failures == 0
        driver = svc.account_driver
        if driver.job and not driver.active and path.is_file():
            value = json.loads(path.read_text())
            if value['fingerprint'] == stamp:
                return value
        time.sleep(0.01)
    pytest.fail('sliced accounting did not publish the current record reading')


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'human-sliced-accounting'])
def test_service_files_the_named_alarm_once(drydock, human, monkeypatch):
    ship = shipmod.load(drydock)
    home = ship.runtime / 'seats' / 'worker-1' / 'home'
    record = home / 'projects' / 'generated' / 'synthetic.jsonl'
    record.parent.mkdir(parents=True)
    append_rows(record, *overload(UNMEASURED))
    seat = generated_seat(ship, record, human=human)
    seat.home = home
    svc = service.Service(ship, seat.tmux)
    svc.resolved_seats = lambda: [seat]
    try:
        if human:
            (seat.trusted / 'record').write_text(str(record) + '\n')
            svc._accounting_tick = True  # the service tick selects the real child and sliced publication
            published = account_turn(svc, seat, record)
            assert published['format'] == 1 and published['failure'] is None
            assert published.get('error_hold') == claude.API_ERROR_UNMEASURED
            assert set(published) == {'format', 'identity', 'record', 'fingerprint', 'failure', 'error_hold'}
            assert 'Synthetic prompt.' not in json.dumps(published)
            assert 'Synthetic API error.' not in json.dumps(published)
        with monkeypatch.context() as looking:
            if human:
                looking.setattr(seat, 'record',
                                Mock(side_effect=AssertionError('a human alarm reads only published metadata')))
                assert str(Door(seat).reading()) == 'held: api error form unmeasured'
                step = watch._run_step('auth', seat, {}, None, None, None)
                assert ('seat_holds', 'worker-1: api error form unmeasured', 'append') in step.ops
            for _ in range(2):
                svc.needs_human(seat)
            assert [(m.kind, m.sender, m.to, m.body) for m in svc.store.all()] == [
                ('report', 'ship', 'desk', 'worker-1 obstructed, api error form unmeasured')]
        if human:
            job = svc.account_driver.job
            append_rows(record, duration())
            closed = account_turn(svc, seat, record)
            assert svc.account_driver.job > job
            assert closed['format'] == 1 and closed['failure'] is None
            assert 'error_hold' not in closed
            assert turn_failure.error_hold(seat) is None
            assert Door(seat).reading().reason == "a human's session"
            svc.needs_human(seat)
            assert svc.told[seat.name] is None
    finally:
        if getattr(svc, 'account_driver', None) is not None:
            svc.account_driver.close()
        svc.ledger.close()


def test_the_collection_raises_the_needs_human_alarm_and_names_the_hold(tmp_path, monkeypatch):
    record, state = state_of(tmp_path, overload(UNMEASURED))
    seat = SimpleNamespace(name='synthetic-seat', harness=claude.ClaudeHarness(), record=lambda: record)
    monkeypatch.setattr(record_follow, 'state', lambda actual, path: state)
    step = watch._run_step('queue', seat, {}, None, None, None)
    assert ('needs_human', 'synthetic-seat', 'once') in step.ops
    assert ('seat_holds', 'synthetic-seat: api error form unmeasured', 'append') in step.ops
    facts = watch.Facts(service='ok', waiting=0, oldest=None, blind=0, unsettled=0, needs_human=['synthetic-seat'],
                        seat_holds=['synthetic-seat: api error form unmeasured'])
    assert 'synthetic-seat: api error form unmeasured' in headlines.details(facts), 'the detailed status names it'
    assert 'synthetic-seat' in facts.line(), 'the status line shows the held seat'
