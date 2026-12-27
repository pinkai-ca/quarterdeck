"""A person's seat whose turn stays open with no new step and no watch running, on the status line and the alarm
road (law: nothing-waits-silently). Injected time throughout; the record's write time is set, never waited for, and
each step's own row is stamped at the injected time it stands for, since the reader dates its last step from it."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import timedelta, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import headlines, human_wake, post, ship as shipmod, stalled_turn, watch
from quarterdeck.harness import claude
from quarterdeck.harness.types import State
from tests.unit.test_human_wake_claude_validation import DESK, desk, launch  # noqa: F401 (the fixture)
from tests.unit.test_human_wake_stalled_turn import completed, native, rows, stalled, typed

BOUND = timedelta(seconds=shipmod.STALLED_TURN)


def written(d, at):
    """Date the record's last write: what the reader reports as its last write, set exactly."""
    os.utime(d.record.path, (at.timestamp(), at.timestamp()))


def stamped(entry, moment):
    """The row as written at ``moment``: its own time, which the reader dates a step by."""
    return dict(entry, timestamp=moment.isoformat())


def call(d, moment, ident='synthetic-call', name='Read'):
    return stamped(native(d, 'assistant', 0, message=dict(role='assistant', stop_reason='tool_use', content=[
        dict(type='tool_use', id=ident, name=name, input=dict(file_path='/synthetic'))])), moment)


def result(d, moment, ident='synthetic-call'):
    return stamped(native(d, 'user', 0, message=dict(role='user', content=[
        dict(type='tool_result', tool_use_id=ident, content='synthetic')])), moment)


def open_turn(d, at):
    """A turn left open after a tool result, as in the incident: the result returned at ``at``, and the record's
    last write is ``at``."""
    rows(d, stamped(typed(d, 0), at - timedelta(seconds=3)), call(d, at - timedelta(seconds=2)), result(d, at))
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


def test_a_new_step_clears_the_line_and_restarts_the_clock_at_the_step(desk):
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    assert stalled_turn.line(desk.seat, t0 + BOUND)
    stepped = t0 + timedelta(minutes=20)
    rows(desk, stamped(native(desk, 'assistant', 0, message=dict(role='assistant', stop_reason='tool_use', content=[
        dict(type='tool_use', id='synthetic-second', name='Bash', input=dict(command='true'))])), stepped))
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
    assert calls[0][1]['initial'] == ['sentry'] and calls[0][0][2] is True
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


def failing(desk, monkeypatch):
    monkeypatch.setattr(desk.seat, 'record', lambda: (_ for _ in ()).throw(OSError('synthetic')))


def test_a_reading_that_fails_raises_nothing_and_marks_the_kept_fact_unread(desk, monkeypatch):
    """Law: record-first. The kept fact stays bound to its launch, and says from when its readings failed."""
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    kept = json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())
    failing(desk, monkeypatch)
    assert stalled_turn.observe(desk.seat, t0 + BOUND) is None
    assert json.loads((desk.seat.trusted / stalled_turn.FACT).read_text()) == dict(
        kept, unread=(t0 + BOUND).isoformat())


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


# -- the reader's own progress mark (claude.Progress) ---------------------------------------------------------


def mark_of(d):
    return claude.progress(d.seat.harness.state(d.record.path))


def test_a_long_turn_of_short_calls_read_only_between_steps_never_alarms(desk):
    """The false alarm's shape: every call and its result fall between two passes. The digest reads one value at
    every pass; the reader's mark moves with each step, so the line never stands."""
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0 + timedelta(seconds=50))
    baseline = stalled_turn.evidence(replace(desk.seat.harness.state(desk.record.path)))
    for minute in range(1, 31):
        ident = f'synthetic-call-{minute}'
        rows(desk, call(desk, t0 + timedelta(minutes=minute, seconds=10), ident),
             result(desk, t0 + timedelta(minutes=minute, seconds=20), ident))
        written(desk, t0 + timedelta(minutes=minute, seconds=20))
        sample = t0 + timedelta(minutes=minute, seconds=50)
        stalled_turn.observe(desk.seat, sample)
        state = desk.seat.harness.state(desk.record.path)
        assert stalled_turn.evidence(replace(state)) == baseline, 'without the mark, every pass reads the same'
        assert claude.progress(state).at == t0 + timedelta(minutes=minute, seconds=20)
        assert stalled_turn.line(desk.seat, sample) is None
    fact = json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())
    assert fact['since'] == (t0 + timedelta(minutes=30, seconds=20)).isoformat()


def test_the_same_passes_without_the_mark_alarm_as_before(desk, monkeypatch):
    """The digest alone, as for every other program: the same passes stand the line at the bound."""
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0)
    original = desk.seat.harness.state
    monkeypatch.setattr(desk.seat.harness, 'state', lambda record: replace(original(record)))
    stalled_turn.observe(desk.seat, t0 + timedelta(seconds=50))
    for minute in range(1, 17):
        ident = f'synthetic-call-{minute}'
        rows(desk, call(desk, t0 + timedelta(minutes=minute, seconds=10), ident),
             result(desk, t0 + timedelta(minutes=minute, seconds=20), ident))
        written(desk, t0 + timedelta(minutes=minute, seconds=20))
        stalled_turn.observe(desk.seat, t0 + timedelta(minutes=minute, seconds=50))
    assert stalled_turn.line(desk.seat, t0 + timedelta(minutes=16, seconds=50)) == \
        'desk: turn open, no new step for 16m; inbox watch off'


def test_a_true_stall_still_alarms_at_the_bound_from_the_steps_own_time(desk):
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0)
    for minutes in (1, 7, 14):
        stalled_turn.observe(desk.seat, t0 + timedelta(minutes=minutes))
    assert mark_of(desk).at == t0
    assert stalled_turn.line(desk.seat, t0 + BOUND - timedelta(microseconds=1)) is None
    assert stalled_turn.line(desk.seat, t0 + BOUND) == 'desk: turn open, no new step for 15m; inbox watch off'


def test_writes_after_the_step_do_not_date_it(desk):
    """Bookkeeping written after the step moves the record's last write, never the step's own time."""
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0)
    rows(desk, dict(type='queue-operation', operation='enqueue', timestamp=(t0 + timedelta(minutes=3)).isoformat(),
                    sessionId=desk.record.session, content='synthetic queued text'),
         stamped(native(desk, 'attachment', 0, attachment=dict(type='date')), t0 + timedelta(minutes=4)))
    written(desk, t0 + timedelta(minutes=4))
    stalled_turn.observe(desk.seat, t0 + timedelta(minutes=5))
    assert json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())['since'] == t0.isoformat()
    assert stalled_turn.line(desk.seat, t0 + BOUND) == 'desk: turn open, no new step for 15m; inbox watch off'


def test_without_a_mark_the_digest_decides_from_the_last_write(desk, monkeypatch):
    """A reading with no mark (a state rebuilt, an unmeasured step, another program): the existing method."""
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0)
    written(desk, t0 + timedelta(minutes=4))
    original = desk.seat.harness.state
    monkeypatch.setattr(desk.seat.harness, 'state', lambda record: replace(original(record)))
    stalled_turn.observe(desk.seat, t0 + timedelta(minutes=5))
    assert json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())['since'] == \
        (t0 + timedelta(minutes=4)).isoformat()


def test_another_programs_reading_keeps_the_digest_it_always_had():
    """No mark: the digest is the one computed before the mark existed, so no other program's kept fact moves."""
    import hashlib
    state = State(turn_open=True, open_tool='Bash', turns=2)
    facts = dict(open=True, tool='Bash', tool_since=None, active=[], turns=2, completed=0)
    assert stalled_turn.evidence(state) == hashlib.sha256(
        json.dumps(facts, sort_keys=True, default=str).encode()).hexdigest()
    assert stalled_turn.progress_at(state) is None


def test_a_mark_ahead_of_the_clock_holds_the_line_at_the_pass(desk):
    """A step stamped in the future dates nothing later than the pass that saw it, and delays, never advances."""
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0 + timedelta(hours=1))
    stalled_turn.observe(desk.seat, t0)
    assert json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())['since'] == t0.isoformat()
    stalled_turn.observe(desk.seat, t0 + timedelta(minutes=30))
    assert stalled_turn.line(desk.seat, t0 + timedelta(minutes=30) + BOUND - timedelta(seconds=1)) is None


def test_the_line_says_the_reading_failed_while_the_mark_stands_and_never_no_new_step(desk, monkeypatch):
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    failing(desk, monkeypatch)
    first = t0 + timedelta(minutes=3)
    stalled_turn.observe(desk.seat, first)
    stalled_turn.observe(desk.seat, first + timedelta(minutes=5))  # a second failure keeps the first time
    words = stalled_turn.line(desk.seat, t0 + BOUND)
    assert words == f"desk: turn open, its reading failed since {first.strftime('%H:%M:%S')} UTC; inbox watch off"
    assert 'no new step' not in words
    assert stalled_turn.alarm(desk.seat) == (
        f"turn open, its reading failed since {first.strftime('%H:%M:%S')} UTC; inbox watch off")
    assert stalled_turn.line(desk.seat, t0 + BOUND - timedelta(seconds=1)) is None, 'the bound still applies'


def test_the_next_good_reading_clears_the_unread_mark(desk, monkeypatch):
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0)
    with monkeypatch.context() as patch:
        failing(desk, patch)
        stalled_turn.observe(desk.seat, t0 + timedelta(minutes=3))
    assert 'unread' in json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())
    stalled_turn.observe(desk.seat, t0 + timedelta(minutes=4))
    fact = json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())
    assert set(fact) == {'version', 'launch', 'open', 'evidence', 'since'}
    assert stalled_turn.line(desk.seat, t0 + BOUND) == 'desk: turn open, no new step for 15m; inbox watch off'


def test_a_failed_reading_leaves_a_closed_turns_fact_alone(desk, monkeypatch):
    t0 = post.now() - timedelta(hours=2)
    open_turn(desk, t0)
    completed(desk)
    stalled_turn.observe(desk.seat, t0)
    kept = (desk.seat.trusted / stalled_turn.FACT).read_text()
    assert json.loads(kept)['open'] is False
    failing(desk, monkeypatch)
    stalled_turn.observe(desk.seat, t0 + BOUND)
    assert (desk.seat.trusted / stalled_turn.FACT).read_text() == kept


# -- rows after the last measured step that went unread (claude.Progress.tail_known) ---------------------------


def unmeasured(d, moment):
    """A row the reader cannot classify: it holds the tools unknown, and may have held a step."""
    return dict(type='synthetic-unmeasured-row', timestamp=moment.isoformat(), sessionId=d.record.session)


def test_later_unread_rows_qualify_both_the_line_and_the_alarm(desk):
    """Record-first: no measured step since the mark, and the rows after it unread; never plainly no new step."""
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0)
    rows(desk, unmeasured(desk, t0 + timedelta(minutes=2)))
    written(desk, t0 + timedelta(minutes=2))
    stalled_turn.observe(desk.seat, t0 + timedelta(minutes=3))
    fact = json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())
    assert fact['since'] == t0.isoformat() and fact['later_unread'] is True
    clock = t0.strftime('%H:%M:%S')
    assert stalled_turn.line(desk.seat, t0 + BOUND - timedelta(seconds=1)) is None, 'the bound still applies'
    assert stalled_turn.line(desk.seat, t0 + BOUND) == \
        f'desk: turn open, no measured step since {clock} UTC; later rows unread; inbox watch off'
    assert stalled_turn.alarm(desk.seat) == \
        f'turn open, no measured step since {clock} UTC; later rows unread; inbox watch off'


def test_a_failed_reading_comes_before_the_unread_rows(desk, monkeypatch):
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0)
    rows(desk, unmeasured(desk, t0 + timedelta(minutes=2)))
    stalled_turn.observe(desk.seat, t0 + timedelta(minutes=3))
    failing(desk, monkeypatch)
    failed = t0 + timedelta(minutes=4)
    stalled_turn.observe(desk.seat, failed)
    fact = json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())
    assert fact['later_unread'] is True and fact['unread'] == failed.isoformat()
    assert stalled_turn.line(desk.seat, t0 + BOUND) == \
        f"desk: turn open, its reading failed since {failed.strftime('%H:%M:%S')} UTC; inbox watch off"


def test_a_good_reading_with_its_tail_known_clears_the_unread_rows(desk):
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0)
    rows(desk, unmeasured(desk, t0 + timedelta(minutes=2)))
    stalled_turn.observe(desk.seat, t0 + timedelta(minutes=3))
    stepped = t0 + timedelta(minutes=5)
    rows(desk, call(desk, stepped, 'synthetic-after-unread'))
    stalled_turn.observe(desk.seat, stepped + timedelta(seconds=30))
    fact = json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())
    assert set(fact) == {'version', 'launch', 'open', 'evidence', 'since'} and fact['since'] == stepped.isoformat()
    assert stalled_turn.line(desk.seat, stepped + BOUND) == 'desk: turn open, no new step for 15m; inbox watch off'


def listed(d):
    """The program's data-flow row in its measured listed-response form: untimed, generated identifiers only."""
    from tests.unit.test_claude_data_flow_metadata import LISTED_RESPONSE
    return dict(type='data-flow-records', v=1, sessionId=d.record.session, records=[LISTED_RESPONSE])


def test_short_calls_with_listed_response_rows_between_them_never_alarm_and_earn_no_credit(desk):
    """The measured span's shape, generated: data-flow rows between every call and result. The mark moves with the
    calls and results alone, is never spent, and its tail stays known; the passes fall between steps."""
    t0 = (post.now() - timedelta(hours=2)).astimezone(timezone.utc)
    open_turn(desk, t0)
    stalled_turn.observe(desk.seat, t0 + timedelta(seconds=50))
    for minute in range(1, 21):
        ident = f'synthetic-listed-call-{minute}'
        done = t0 + timedelta(minutes=minute, seconds=20)
        rows(desk, call(desk, t0 + timedelta(minutes=minute, seconds=10), ident), listed(desk),
             result(desk, done, ident), listed(desk))
        written(desk, t0 + timedelta(minutes=minute, seconds=40))
        sample = t0 + timedelta(minutes=minute, seconds=50)
        stalled_turn.observe(desk.seat, sample)
        mark = mark_of(desk)
        assert mark is not None and mark.at == done and mark.tail_known, 'moved by the result, not the rows after'
        fact = json.loads((desk.seat.trusted / stalled_turn.FACT).read_text())
        assert fact['since'] == done.isoformat() and 'later_unread' not in fact
        assert stalled_turn.line(desk.seat, sample) is None
    rows(desk, listed(desk), listed(desk))
    written(desk, t0 + timedelta(minutes=40))
    stalled_turn.observe(desk.seat, t0 + timedelta(minutes=40))
    assert mark_of(desk).at == t0 + timedelta(minutes=20, seconds=20), 'bookkeeping alone earns no credit'
    assert stalled_turn.line(desk.seat, t0 + timedelta(minutes=20, seconds=20) + BOUND) == \
        'desk: turn open, no new step for 15m; inbox watch off'
