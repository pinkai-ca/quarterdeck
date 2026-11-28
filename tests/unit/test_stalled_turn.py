"""A person's seat whose turn stays open with no new step and no watch running, on the status line and the alarm
road (law: nothing-waits-silently). Injected time throughout; the record's write time is set, never waited for."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import timedelta, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import headlines, human_wake, post, ship as shipmod, stalled_turn, watch
from tests.unit.test_human_wake_claude_validation import DESK, desk, launch  # noqa: F401 (the fixture)
from tests.unit.test_human_wake_stalled_turn import completed, native, rows, stalled, typed

BOUND = timedelta(seconds=shipmod.STALLED_TURN)


def written(d, at):
    """Date the record's last write: what the reader reports as its last write, set exactly."""
    os.utime(d.record.path, (at.timestamp(), at.timestamp()))


def open_turn(d, at):
    """A turn left open after a tool result, as in the incident, with its last write at ``at``."""
    rows(d, typed(d, 3),
         native(d, 'assistant', 2, message=dict(role='assistant', stop_reason='tool_use', content=[
             dict(type='tool_use', id='synthetic-call', name='Read', input=dict(file_path='/synthetic'))])),
         native(d, 'user', 1, message=dict(role='user', content=[
             dict(type='tool_result', tool_use_id='synthetic-call', content='synthetic')])))
    written(d, at)


def step(d, name):
    return watch._run_step(name, d.seat, {}, None, None, None).ops


def test_the_default_bound_is_fifteen_minutes_and_the_ship_file_may_set_it(tmp_path):
    assert shipmod.STALLED_TURN == 900.0
    base = '[ship]\nname = "s"\n'
    assert shipmod._from_text(base, tmp_path).stalled_turn == 900.0
    assert shipmod._from_text(base + 'stalled_turn = 1800\n', tmp_path).stalled_turn == 1800.0
    for refused in ('299', '86401', 'true', '"900"', 'nan'):
        with pytest.raises(shipmod.ShipError, match='ship.stalled_turn must be a number of seconds from 300 to 86400'):
            shipmod._from_text(base + f'stalled_turn = {refused}\n', tmp_path)


def test_an_open_turn_with_no_new_step_past_the_bound_and_no_watch_is_named(desk):
    t0 = (post.now() - timedelta(hours=1)).astimezone(timezone.utc)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0 + timedelta(minutes=1))
    assert stalled_turn.line(desk.seat, t0 + BOUND - timedelta(seconds=1)) is None
    assert stalled_turn.line(desk.seat, t0 + BOUND) == 'desk: turn open, no new step for 15m; inbox watch off'
    assert (stalled_turn.line(desk.seat, t0 + timedelta(hours=8, minutes=46))
            == 'desk: turn open, no new step for 8h46m; inbox watch off')
    assert stalled_turn.alarm(desk.seat) == (
        f"turn open with no new step since {t0.strftime('%H:%M:%S')} UTC; inbox watch off")


def test_the_status_line_and_its_headline_name_the_seat(desk, monkeypatch):
    t0 = post.now() - timedelta(hours=1)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    ops = step(desk, 'stalled')
    assert ops == [('stalled_turns', stalled_turn.line(desk.seat), 'append')]
    facts = watch.Facts(service='ok', waiting=0, oldest=0, blind=0, stalled_turns=[ops[0][1]])
    group = next(g for g in headlines.sections(facts).immediate if g.summary == '1 stalled turn')
    assert group.details == (ops[0][1],) and group.details[0].startswith('desk: turn open, no new step for ')


def test_metadata_writes_never_restart_the_clock(desk):
    """A queued notice, a bookkeeping row: writes, not steps. A known stalled turn stays on the line."""
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    for minutes in (5, 10, 14, 20, 40):
        rows(desk, dict(type='queue-operation', operation='enqueue', timestamp=(t0 + timedelta(minutes=minutes))
                        .isoformat(), sessionId=desk.record.session, content=f'synthetic queued text {minutes}'))
        rows(desk, native(desk, 'attachment', 0, attachment=dict(type='date')))
        written(desk, t0 + timedelta(minutes=minutes))
        stalled_turn.observe(desk.seat, t0 + timedelta(minutes=minutes))
    assert stalled_turn.line(desk.seat, t0 + timedelta(minutes=41)) == \
        'desk: turn open, no new step for 41m; inbox watch off'


def test_a_new_step_clears_the_line_and_restarts_the_clock_at_its_write(desk):
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    assert stalled_turn.line(desk.seat, t0 + BOUND)
    rows(desk, native(desk, 'assistant', 0, message=dict(role='assistant', stop_reason='tool_use', content=[
        dict(type='tool_use', id='synthetic-second', name='Bash', input=dict(command='true'))])))
    stepped = t0 + timedelta(minutes=20)
    written(desk, stepped)
    stalled_turn.observe(desk.seat, stepped + timedelta(minutes=1))
    assert stalled_turn.line(desk.seat, stepped + timedelta(minutes=1)) is None
    assert stalled_turn.line(desk.seat, stepped + BOUND) == \
        'desk: turn open, no new step for 15m; inbox watch off', 'the seat, the time and the watch, no tool label'


def test_the_turns_end_clears_the_line(desk):
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    rows(desk, native(desk, 'assistant', 0, message=dict(role='assistant', stop_reason='end_turn', content=[
        dict(type='text', text='synthetic')])), native(desk, 'system', 0, subtype='turn_duration'))
    stalled_turn.observe(desk.seat, t0 + timedelta(hours=1))
    assert stalled_turn.line(desk.seat, t0 + timedelta(hours=1)) is None
    assert stalled_turn.alarm(desk.seat) is None


def test_a_running_watch_clears_the_line(desk):
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    desk.watch(os.getpid(), 'd' * 32)
    assert stalled_turn.line(desk.seat, t0 + timedelta(hours=1)) is None
    assert stalled_turn.alarm(desk.seat) is None


def test_a_new_launch_clears_the_kept_fact_until_the_service_reads_it(desk):
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    moved = replace(DESK, pid=DESK.pid + 1)
    desk.tmux.panes[DESK.id] = moved
    launch(desk.seat, moved, minutes=0)
    assert stalled_turn.line(desk.seat, t0 + timedelta(hours=1)) is None


def test_the_first_reading_is_dated_at_the_last_write_never_earlier(desk):
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0 + timedelta(minutes=30))
    stalled_turn.observe(desk.seat, t0 + timedelta(hours=1))
    data = json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())
    assert data['since'] == (t0 + timedelta(minutes=30)).isoformat() and data['open'] is True
    assert set(data) == {'version', 'launch', 'open', 'evidence', 'since'}, 'operational facts only'


@pytest.mark.parametrize('case', ['missing', 'unreadable', 'unknown-turn', 'ended'])
def test_no_line_without_a_known_open_turn(desk, monkeypatch, case):
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    if case == 'missing':
        monkeypatch.setattr(desk.seat, 'record', lambda: None)
    elif case == 'unreadable':
        def unreadable(record):
            raise OSError('synthetic unreadable record')
        monkeypatch.setattr(desk.seat.harness, 'state', unreadable)
    elif case == 'unknown-turn':
        state = desk.seat.harness.state(desk.record.path)
        monkeypatch.setattr(desk.seat.harness, 'state', lambda record: replace(state, turn_open=None))
    else:
        completed(desk)
    stalled_turn.observe(desk.seat, t0)
    assert stalled_turn.line(desk.seat, t0 + timedelta(hours=1)) is None


def test_a_crew_seat_is_never_read(desk, monkeypatch):
    monkeypatch.setattr(type(desk.seat), 'session', property(lambda self: SimpleNamespace(human=False)))
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    assert stalled_turn.observe(desk.seat, t0) is None
    assert not (desk.seat.trusted / stalled_turn.FACT).exists()
    assert stalled_turn.line(desk.seat, t0 + timedelta(hours=1)) is None


def test_the_alarm_reaches_the_systems_seat_once_and_starts_nothing(desk, monkeypatch):
    """The existing alarm road gets the fact; the report stays one while the stall stands, and nothing acts."""
    from quarterdeck import alarms
    from quarterdeck.service import Service
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    calls = []
    monkeypatch.setattr(alarms, 'notify', lambda *args, **kwargs: calls.append((args, kwargs)))
    acted = []
    service = SimpleNamespace(told={}, store=desk.store, attempts=None, alarm_recipients=lambda seat, reason: ['sentry'],
                              relaunch=lambda *a, **k: acted.append('relaunch'))
    monkeypatch.setattr('quarterdeck.door.Door.human_obstruction', lambda self: (self, None))
    monkeypatch.setattr('quarterdeck.auth_failure.status', lambda seat: None)
    monkeypatch.setattr('quarterdeck.pending.detached', lambda seat: [])
    monkeypatch.setattr(human_wake, 'status', lambda seat: None)
    for _ in range(3):
        Service.needs_human(service, desk.seat)
    calls = [(args, kwargs) for args, kwargs in calls if kwargs.get('channel', 'human') == 'human']
    keys = {args[3] for args, _ in calls}
    assert keys == {stalled_turn.alarm(desk.seat)}, 'one stable key: one report while it stands'
    assert calls[0][1]['initial'] == ['sentry'] and calls[0][1]['desk_now'] is False
    assert calls[0][0][4] == f'desk: {stalled_turn.alarm(desk.seat)}', 'operational words, no diagnosis'
    assert acted == [] and desk.tmux.typed() == [], 'no restart, no wake, no input'


# -- a wake its record holds, named on the status line --------------------------------------------------


@pytest.mark.parametrize('how', ['missing', 'unreadable'])
def test_a_missing_or_unreadable_record_holding_a_waiting_wake_is_named_on_the_line(desk, monkeypatch, how):
    from quarterdeck.harness.types import Join
    if how == 'missing':
        monkeypatch.setattr(desk.seat, 'join', lambda: Join(None, 'record missing: synthetic'))
        expected = human_wake.RECORD_MISSING
    else:
        def unreadable(record):
            raise OSError('synthetic unreadable record')
        monkeypatch.setattr(desk.seat.harness, 'state', unreadable)
        expected = human_wake.RECORD_UNREADABLE
    desk.order()
    assert human_wake.run(desk.seat) == expected and desk.tmux.typed() == []
    assert step(desk, 'human-wake') == [('seat_holds', f'desk: {expected}', 'append')]


def test_without_a_waiting_message_the_record_hold_is_not_named(desk, monkeypatch):
    from quarterdeck.harness.types import Join
    monkeypatch.setattr(desk.seat, 'join', lambda: Join(None, 'record missing: synthetic'))
    human_wake.run(desk.seat)
    assert step(desk, 'human-wake') == []


def test_a_prior_receipt_with_any_other_skip_still_holds(desk, monkeypatch):
    """The notice queue's own skip is the only one the proved completed turn lets through."""
    from quarterdeck.harness.types import Inputs
    stalled(desk)
    completed(desk)
    original = desk.seat.harness.inputs

    def inputs(record):
        found = original(record)
        found.skip(7, 'user', 'malformed input row')
        return found
    monkeypatch.setattr(desk.seat.harness, 'inputs', inputs)
    desk.order()
    assert human_wake.run(desk.seat) == 'human wake prior receipt parse incomplete; no waking input'
    assert desk.tmux.typed() == []
    assert isinstance(original(desk.record.path), Inputs)


def test_the_incidents_queued_notice_is_not_a_step(desk):
    """The notice queued behind the stalled turn leaves its tools unknown: not progress, and the line still stands."""
    t0 = post.now() - timedelta(hours=9)
    stalled(desk, ago=9 * 3600)
    written(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    rows(desk, native(desk, 'attachment', 0, attachment=dict(type='date')))
    written(desk, t0 + timedelta(minutes=2))
    stalled_turn.observe(desk.seat, t0 + timedelta(minutes=2))
    state = desk.seat.harness.state(desk.record.path)
    assert state.turn_open is True and state.pending_tools is None
    assert stalled_turn.line(desk.seat, t0 + timedelta(hours=8, minutes=46)) == \
        'desk: turn open, no new step for 8h46m; inbox watch off'


@pytest.mark.parametrize('how', ['dead', 'replaced', 'gone'])
def test_a_dead_or_replaced_pane_stops_the_line_though_the_launch_file_is_kept(desk, how):
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    assert stalled_turn.line(desk.seat, t0 + BOUND)
    if how == 'dead':
        desk.tmux.panes[DESK.id] = replace(DESK, dead=True)
    elif how == 'replaced':
        desk.tmux.panes[DESK.id] = replace(DESK, pid=DESK.pid + 9)
    else:
        del desk.tmux.panes[DESK.id]
    assert (desk.seat.trusted / 'launch.json').exists()
    assert stalled_turn.line(desk.seat, t0 + BOUND) is None
    assert stalled_turn.alarm(desk.seat) is None


def test_an_alarm_reason_already_standing_does_not_swallow_the_stall(desk, monkeypatch):
    """A standing obstruction and then the stall: the alarm's words change to name both, so a new report goes."""
    from quarterdeck import alarms
    from quarterdeck.service import Service
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    calls = []
    monkeypatch.setattr(alarms, 'notify', lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr('quarterdeck.door.Door.human_obstruction', lambda self: (self, 'synthetic standing obstruction'))
    monkeypatch.setattr('quarterdeck.auth_failure.status', lambda seat: None)
    monkeypatch.setattr('quarterdeck.pending.detached', lambda seat: [])
    monkeypatch.setattr(human_wake, 'status', lambda seat: None)
    service = SimpleNamespace(told={}, store=desk.store, attempts=None, alarm_recipients=lambda seat, reason: ['sentry'])
    Service.needs_human(service, desk.seat)
    stalled_turn.observe(desk.seat, t0)
    Service.needs_human(service, desk.seat)
    keys = [args[3] for args, kwargs in calls if kwargs.get('channel', 'human') == 'human']
    assert keys == ['synthetic standing obstruction',
                    f'synthetic standing obstruction; {stalled_turn.alarm(desk.seat)}']


def test_the_service_keeps_the_fact_in_its_persons_session_pass_only(desk, monkeypatch):
    """The record is read in the person's-session pass, apart from the wake and the alarms."""
    from quarterdeck import person_quiet
    from quarterdeck.service import Service
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    monkeypatch.setattr(person_quiet, 'tick', lambda seat, store: None)
    service = SimpleNamespace(store=desk.store, resolved_seats=lambda: [desk.seat], log=lambda *a, **k: None)
    Service.person_quiet(service)
    assert json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())['open'] is True
    assert stalled_turn.line(desk.seat, t0 + BOUND)


def test_a_reading_that_fails_raises_nothing_and_keeps_the_fact(desk, monkeypatch):
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    kept = (desk.seat.trusted / stalled_turn.FACT).read_text()
    monkeypatch.setattr(desk.seat, 'record', lambda: (_ for _ in ()).throw(OSError('synthetic')))
    assert stalled_turn.observe(desk.seat, t0 + BOUND) is None
    assert (desk.seat.trusted / stalled_turn.FACT).read_text() == kept


def test_an_unconfirmed_delivery_reason_does_not_swallow_the_stall(desk, monkeypatch):
    from quarterdeck import alarms, unconfirmed_alert
    from quarterdeck.service import Service
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    calls = []
    monkeypatch.setattr(alarms, 'notify', lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(unconfirmed_alert, 'step', lambda *args: None)
    monkeypatch.setattr('quarterdeck.door.Door.human_obstruction', lambda self: (self, None))
    monkeypatch.setattr('quarterdeck.auth_failure.status', lambda seat: None)
    monkeypatch.setattr('quarterdeck.pending.detached', lambda seat: [unconfirmed_alert.PREFIX + ' synthetic'])
    monkeypatch.setattr(human_wake, 'status', lambda seat: None)
    service = SimpleNamespace(told={}, store=desk.store, attempts=None, alarm_recipients=lambda seat, reason: ['sentry'])
    Service.needs_human(service, desk.seat)
    keys = [args[3] for args, kwargs in calls if kwargs.get('channel', 'human') == 'human']
    assert keys == [stalled_turn.alarm(desk.seat)]
