"""A root API error in the native terminal shape, on a version with no measured terminal form, holds the seat by one
name: 'api error form unmeasured'. The turn stays open, a human is needed, the status line names it, and nothing
is typed. On 2.1.331, whose terminal forms are measured, the turn ends as before. Generated rows only, from the
measured 529 overload and 429 usage refusal fixtures."""

from types import SimpleNamespace

import pytest

from quarterdeck import headlines, idle, record_follow, watch
from quarterdeck.harness import claude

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


def test_another_error_shape_adds_no_hold(tmp_path):
    rows = overload(UNMEASURED)
    rows[1] = dict(rows[1], failedResponseHadNoToolCall=False)  # not the native terminal envelope
    _, state = state_of(tmp_path, rows)
    assert getattr(state, 'error_hold', None) is None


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
