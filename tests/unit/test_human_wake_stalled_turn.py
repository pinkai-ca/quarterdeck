"""A person's seat whose turn stalls, and the one waking line after its restart (law: one-door,
law: nothing-waits-silently).

The incident shape, synthetic: a turn left open after a tool result, a background notice queued
behind it by the program, no inbox watch, then a down and up. The record keeps that queued notice
unresolved for its whole life, so its tools and queue read unknown on every later reading. A turn
that the record proves completed is not held by that alone: the composer, read on its own, decides.
A turn the record shows open still holds, however old.
"""

from __future__ import annotations

import json
from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import human_wake, idle, post
from quarterdeck.harness.types import Screen
from quarterdeck.tmux import Pane
from tests.unit.test_human_wake_claude_validation import (  # noqa: F401 (the fixtures)
    DESK, EXACT, Composer, desk, launch, received, reservation)
from tests.contract.test_claude_2331_background import notice_text

VERSION = '2.1.331'
SHELL_CALL = 'synthetic-desk-shell-call'
SHELL = 'synthetic-desk-shell'


def rows(d, *entries):
    """Append native 2.1.331 rows to the desk's own record, in its session."""
    with d.record.path.open('a') as stream:
        for entry in entries:
            stream.write(json.dumps(entry) + '\n')


def at(seconds_ago: float) -> str:
    return (post.now() - timedelta(seconds=seconds_ago)).isoformat()


def native(d, kind, ago, **fields):
    return dict(type=kind, timestamp=at(ago), sessionId=d.record.session, isSidechain=False, version=VERSION,
                **fields)


def typed(d, ago, text='synthetic request'):
    return native(d, 'user', ago, message=dict(role='user', content=text), origin=dict(kind='human'))


def stalled(d, ago=600):
    """A turn left open after a tool result, then the program's own notice queued behind it."""
    notice = notice_text('bash', task=SHELL, call=SHELL_CALL, output='/synthetic/desk-shell.output')
    rows(d, typed(d, ago + 3),
         native(d, 'assistant', ago + 2, message=dict(role='assistant', stop_reason='tool_use', content=[
             dict(type='tool_use', id=SHELL_CALL, name='Bash',
                  input=dict(command='sleep 120', run_in_background=True))])),
         native(d, 'user', ago + 1, message=dict(role='user', content=[
             dict(type='tool_result', tool_use_id=SHELL_CALL, content='synthetic started')]),
             toolUseResult=dict(backgroundTaskId=SHELL, interrupted=False, isImage=False,
                                noOutputExpected=False, stdout='', stderr='')),
         dict(type='queue-operation', operation='enqueue', timestamp=at(ago), sessionId=d.record.session,
              content=notice))


def completed(d, ago=5):
    """After the restart: the person asks, the program answers, the turn ends."""
    rows(d, typed(d, ago + 2, 'synthetic request after the restart'),
         native(d, 'assistant', ago + 1, message=dict(role='assistant', stop_reason='end_turn', content=[
             dict(type='text', text='synthetic answer')])),
         native(d, 'system', ago, subtype='turn_duration'))


def restarted(d):
    moved = replace(DESK, pid=DESK.pid + 1)
    d.tmux.panes[DESK.id] = moved
    launch(d.seat, moved, minutes=0)


HELD = 'human wake held: record activity unknown (tools, queue)'


# -- the reproduced restart case --------------------------------------------------------------------------


def test_the_queued_notice_of_a_stalled_turn_stays_unresolved_after_the_restart(desk):
    """The cause: the reader keeps the earlier process's queued notice unresolved for the record's life."""
    stalled(desk)
    state = desk.seat.harness.state(desk.record.path)
    assert state.turn_open is True and state.pending_tools is None
    assert state.queue_error == 'task notification queue unresolved'
    restarted(desk)
    completed(desk)
    state = desk.seat.harness.state(desk.record.path)
    assert state.turn_open is False and state.completed_turns
    assert state.pending_tools is None and state.queue_error == 'task notification queue unresolved', \
        'the hold the wake met: unrelated to the turn the record proves completed'


def test_a_restart_whose_turn_the_record_proves_completed_gets_exactly_one_waking_line(desk):
    stalled(desk)
    restarted(desk)
    completed(desk)
    desk.order()
    for _ in range(3):
        human_wake.run(desk.seat)
    assert desk.pastes() == [EXACT] and desk.keys() == [('Enter',)], 'one wake across every retry'
    assert received(desk)
    assert human_wake.status(desk.seat) == human_wake.WAITING


def test_a_turn_the_record_shows_open_still_holds_after_the_restart_however_old(desk):
    """Do not infer an ended turn from age: the stalled turn is twelve hours old and still holds."""
    stalled(desk, ago=12 * 3600)
    restarted(desk)
    desk.order()
    for _ in range(3):
        assert human_wake.run(desk.seat) == HELD
    assert desk.tmux.typed() == []
    assert not (desk.seat.trusted / 'human-wake.json').exists()


@pytest.mark.parametrize('case', ['draft', 'working', 'dialog', 'blank'])
def test_an_occupied_active_or_unknown_composer_still_holds_and_names_the_record(desk, case):
    stalled(desk)
    restarted(desk)
    completed(desk)
    if case == 'draft':
        desk.tmux.box = 'half a sentence by the operator'
    elif case == 'working':
        desk.tmux.working = True
    elif case == 'dialog':
        desk.tmux.dialog = 'Synthetic unknown dialog'
    else:
        desk.tmux.frame = lambda: '\n'
    desk.order()
    for _ in range(2):
        reason = human_wake.run(desk.seat)
        assert reason and reason.startswith(HELD), reason
    assert [s for s in desk.tmux.typed() if s[0] == 'paste'] == []
    assert [s for s in desk.tmux.typed() if s[0] == 'keys'] == []


def test_the_screen_is_read_again_after_the_record_before_any_input(desk, monkeypatch):
    """The recheck: a composer that starts working between the reading and the typing is never typed into."""
    stalled(desk)
    restarted(desk)
    completed(desk)
    desk.order()
    from quarterdeck.door import Door
    captures = []
    original = Door.screen

    def screen(self, *args, **kwargs):
        captures.append(1)
        if len(captures) > 1:
            desk.tmux.working = True
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Door, 'screen', screen)
    human_wake.run(desk.seat)
    assert desk.pastes() == [] and desk.keys() == []


def test_an_armed_watch_still_holds_the_proved_completed_restart(desk):
    import os
    stalled(desk)
    restarted(desk)
    completed(desk)
    desk.watch(os.getpid(), 'c' * 32)
    desk.order()
    human_wake.run(desk.seat)
    assert desk.tmux.typed() == []


def test_a_named_adapter_input_hold_is_never_lifted_by_the_screen(desk, monkeypatch):
    stalled(desk)
    restarted(desk)
    completed(desk)
    from quarterdeck.harness import claude
    state = desk.seat.harness.state(desk.record.path)
    held = replace(claude._ClaudeState(**{f.name: getattr(state, f.name) for f in fields(state)}),
                   input_hold=claude.MIXED_REMOTE_INPUT)
    monkeypatch.setattr(desk.seat.harness, 'state', lambda record: held)
    desk.order()
    assert human_wake.run(desk.seat).startswith(HELD)  # the fake program declares no names to say
    assert desk.tmux.typed() == []


@pytest.mark.parametrize('case', ['turn-unknown', 'no-completion', 'queued', 'uncertain-slot', 'failure'])
def test_without_a_proved_completed_turn_unknown_tools_and_queue_still_hold(desk, monkeypatch, case):
    stalled(desk)
    restarted(desk)
    completed(desk)
    state = desk.seat.harness.state(desk.record.path)
    if case == 'turn-unknown':
        state = replace(state, turn_open=None)
    elif case == 'no-completion':
        state = replace(state, completed_turns=())
    elif case == 'queued':
        state = replace(state, queued=('synthetic queued input',))  # a candidate beside the notice queue
    elif case == 'uncertain-slot':
        state = replace(state, queue_error='unknown queue operation')
    else:
        from quarterdeck.harness.types import TurnFailure
        state = replace(state, failure=TurnFailure('synthetic failure', None))
    monkeypatch.setattr(desk.seat.harness, 'state', lambda record: state)
    desk.order()
    reason = human_wake.run(desk.seat)
    assert reason and desk.tmux.typed() == []
    if case == 'turn-unknown':
        assert reason.startswith('human wake held: record activity unknown (turn, tools')


@pytest.mark.parametrize('how', ['missing', 'unreadable'])
def test_an_absent_or_unreadable_record_still_holds(desk, monkeypatch, how):
    from quarterdeck.harness.types import Join
    if how == 'missing':
        monkeypatch.setattr(desk.seat, 'join', lambda: Join(None, 'record missing: synthetic'))
    else:
        def unreadable(record):
            raise OSError('synthetic unreadable record')
        monkeypatch.setattr(desk.seat.harness, 'state', unreadable)
    desk.order()
    assert human_wake.run(desk.seat) and desk.tmux.typed() == []


def test_a_stale_launch_identity_holds_the_proved_completed_restart(desk):
    stalled(desk)
    restarted(desk)
    completed(desk)
    desk.tmux.panes[DESK.id] = replace(DESK, pid=DESK.pid + 7)  # the pane is no longer the saved launch's
    desk.order()
    human_wake.run(desk.seat)
    assert desk.tmux.typed() == []


def test_the_existing_restart_refusal_holds_a_known_open_turn(desk):
    """The plain restart refused the open turn in the incident, and still does."""
    stalled(desk, ago=12 * 3600)
    restarted(desk)
    state = desk.seat.harness.state(desk.record.path)
    assert idle.check(state) == idle.Hold('turn-open', idle.REASONS['turn-open'])
    from quarterdeck.service import Service
    service = SimpleNamespace(request_wait=None)
    assert Service._relaunch(service, desk.seat, True) is None
    assert service.request_wait == ('turn-open', idle.REASONS['turn-open'])
    assert desk.tmux.typed() == []


def inbox_execution(desk, monkeypatch, *, version=VERSION, bottom=()):
    """Same synthetic door and receipt. Read a native record with the real measured inbox view."""
    from quarterdeck.harness import claude
    from tests.unit.test_claude_marked_read_tools import plain_marked_read
    adapter = claude.ClaudeHarness()
    for name in ('inbox_version', 'inbox_view', 'reading_fingerprint', 'background_rest_versions'):
        monkeypatch.setattr(desk.seat.harness, name, getattr(adapter, name), raising=False)
    monkeypatch.setattr(desk.seat.harness, 'background', lambda screen, version: bottom, raising=False)
    replace(desk.seat.launched(), version=version).write(desk.seat.trusted / 'launch.json')
    desk.record.path.write_text('')
    completed(desk)
    rows(desk, dict(plain_marked_read(), sessionId=desk.record.session))
    ordinary = desk.seat.harness.state(desk.record.path)
    assert ordinary.pending_tools is None and not ordinary.active_tools
    assert ordinary.queued == () and not ordinary.queue_error and ordinary.completed_turns
    assert desk.seat.harness.inputs(desk.record.path).diagnostics()['total']


def test_ended_unwatched_turn_with_only_measured_bookkeeping_gets_one_wake(desk, monkeypatch):
    inbox_execution(desk, monkeypatch)
    human_wake.run(desk.seat)
    assert desk.tmux.typed() == []
    waiting = desk.order()
    for _ in range(3):
        human_wake.run(desk.seat)
    assert desk.pastes() == [EXACT] and desk.keys() == [('Enter',)]
    assert received(desk)
    assert waiting.id in {message.id for message in desk.store.open_for('desk')}


@pytest.mark.parametrize('difference', [
    'unknown-row', 'working', 'draft', 'not-empty', 'unknown-footer', 'unmeasured', 'active-turn', 'queued',
    'watch', 'changed-extent', 'changed-footer', 'other-input', 'unread-child',
])
def test_unwatched_inbox_needs_each_independent_fact_at_the_last_capture(desk, monkeypatch, difference):
    inbox_execution(desk, monkeypatch, version='2.1.357' if difference == 'unmeasured' else VERSION,
                    bottom=idle.WATCH_ALONE if difference == 'not-empty' else None if difference == 'unknown-footer' else ())
    if difference == 'unknown-row':
        rows(desk, dict(type='unmeasured-bookkeeping'))
    if difference == 'working':
        desk.tmux.working = True
    if difference == 'draft':
        desk.tmux.box = 'Synthetic draft'
    if difference == 'active-turn':
        rows(desk, typed(desk, 1))
    if difference == 'queued':
        rows(desk, dict(type='queue-operation', operation='enqueue', timestamp=at(1),
                        sessionId=desk.record.session, content='Synthetic queued input'))
    if difference == 'watch':
        import os
        desk.watch(os.getpid())
    if difference == 'unread-child':
        path = desk.record.path.with_suffix('') / 'subagents' / 'agent-unread.jsonl'
        path.parent.mkdir(parents=True)
        path.write_text('incomplete')
    if difference == 'other-input':
        rows(desk, dict(type='ai-title', title=[]))
    if difference.startswith('changed-'):
        original = human_wake.final_screen_hold

        def final(seat, screen, proof):
            if difference == 'changed-extent':
                rows(desk, typed(desk, 0))
            else:
                monkeypatch.setattr(seat.harness, 'background', lambda *args: idle.WATCH_ALONE)
            return original(seat, screen, proof)

        monkeypatch.setattr(human_wake, 'final_screen_hold', final)
    desk.order()
    reason = human_wake.run(desk.seat)
    if difference == 'unmeasured':
        assert idle.EMPTY_VERSION in reason
    assert desk.tmux.typed() == []
