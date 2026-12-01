"""The refresh act's freshness rule on made-up records read by the real Claude and Codex readers.

The handoff is posted at +3 s and the report at +4 s, inside a turn whose input came at +2 s and which ended at
+5 s. Anything after it, or input inside it after the handoff, makes the handoff stale.
"""
from datetime import datetime, timedelta, timezone
import json
import os

import pytest

from quarterdeck import handoff_refresh
from quarterdeck.harness import claude, codex

AT = datetime(2032, 4, 5, 6, 7, tzinfo=timezone.utc)
HANDOFF, REPORT = AT + timedelta(seconds=3), AT + timedelta(seconds=4)


@pytest.fixture(autouse=True)
def reader_clock(monkeypatch):
    monkeypatch.setattr(claude._Reader, 'clock', staticmethod(lambda: AT + timedelta(hours=1)), raising=False)


def c(kind, second, **fields):
    return dict(type=kind, version='2.1.317', timestamp=(AT + timedelta(seconds=second)).isoformat(), **fields)


def prompt(second, text='synthetic input'):
    return c('user', second, message=dict(role='user', content=text))


def reply(second, text='synthetic reply', **fields):
    return c('assistant', second, message=dict(role='assistant', model='synthetic-model', stop_reason='end_turn',
                                               content=[dict(type='text', text=text)]), **fields)


def done(second):
    return c('system', second, subtype='turn_duration')


def notice(second):
    text = ('<task-notification>\n<task-id>task-willow</task-id>\n<tool-use-id>call-spruce</tool-use-id>\n'
            '<status>completed</status>\n<summary>synthetic summary</summary>\n</task-notification>')
    return {**c('user', second, origin=dict(kind='task-notification'), message=dict(role='user', content=text))}


THE_TURN = [prompt(2), reply(3.5), done(5)]


def claude_state(tmp_path, rows):
    path = tmp_path / 'record.jsonl'
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    os.utime(path, (AT.timestamp(), AT.timestamp()))
    return claude.state(path)


def test_claude_the_closing_turn_counts(tmp_path):
    state = claude_state(tmp_path, THE_TURN)
    assert state.turn_open is False and state.last_input_at == AT + timedelta(seconds=2)
    assert handoff_refresh.stale(state, HANDOFF, REPORT) is False


@pytest.mark.parametrize('case, rows', [
    ('a later prompt turn', [prompt(6), reply(7), done(8)]),
    ('a later turn interrupted', [prompt(6), c('user', 7, message=dict(role='user', content=[dict(
        type='text', text='[Request interrupted by user]')]))]),
    ('a later turn ending in an error', [prompt(6), reply(7, text='API Error: synthetic', isApiErrorMessage=True,
                                                       error='rate_limit'), done(8)]),
    ('a later turn begun by a notice', [notice(6), reply(7), done(8)]),
    ('input added after the handoff', None),
])
def test_claude_anything_after_the_handoff_makes_it_stale(tmp_path, case, rows):
    if rows is None:  # a prompt inside the turn, after the handoff and before the report
        rows = [prompt(2), reply(2.5), prompt(3.5), reply(3.8), done(5)]
        state = claude_state(tmp_path, rows)
    else:
        state = claude_state(tmp_path, THE_TURN + rows)
    assert handoff_refresh.stale(state, HANDOFF, REPORT) is True, (case, state.last_input_at, state.completed_turns)


def test_claude_a_record_with_no_input_is_stale(tmp_path):
    state = claude_state(tmp_path, [notice(2), reply(3.5), done(5)])
    assert state.last_input_at is None and handoff_refresh.stale(state, HANDOFF, REPORT) is True


@pytest.mark.parametrize('edge, handoff, report', [
    ('handoff a microsecond before the input', AT + timedelta(seconds=2) - timedelta(microseconds=1), REPORT),
    ('report a microsecond after the end', HANDOFF, AT + timedelta(seconds=5, microseconds=1)),
    ('report before the handoff', REPORT, HANDOFF),
])
def test_claude_no_allowance_at_either_edge(tmp_path, edge, handoff, report):
    assert handoff_refresh.stale(claude_state(tmp_path, THE_TURN), handoff, report) is True


def x(kind, second, payload):
    return {'type': kind, 'timestamp': (AT + timedelta(seconds=second)).isoformat(), 'payload': payload}


def codex_turn(start, input_at, end, *, ending='task_complete'):
    return [x('event_msg', start, {'type': 'task_started'}),
            x('response_item', input_at, {'type': 'message', 'role': 'user',
                                          'content': [{'type': 'input_text', 'text': 'synthetic input'}]}),
            x('event_msg', end, {'type': ending})]


def codex_state(tmp_path, rows):
    path = tmp_path / 'rollout.jsonl'
    path.write_text(''.join(json.dumps(row) + '\n' for row in [x('session_meta', 0, {}), *rows]))
    return codex.state(path)


def test_codex_the_closing_turn_counts(tmp_path):
    state = codex_state(tmp_path, codex_turn(2, 2, 5))
    assert state.turn_open is False
    assert handoff_refresh.stale(state, HANDOFF, REPORT) is False, (state.last_input_at, state.completed_turns)


@pytest.mark.parametrize('ending', ['task_complete', 'turn_aborted'])
def test_codex_a_later_turn_makes_it_stale(tmp_path, ending):
    state = codex_state(tmp_path, codex_turn(2, 2, 5) + codex_turn(6, 6, 8, ending=ending))
    assert handoff_refresh.stale(state, HANDOFF, REPORT) is True
