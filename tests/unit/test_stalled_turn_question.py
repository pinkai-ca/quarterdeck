"""A person's seat waiting on its person's answer is read as waiting, never as stalled (law: nothing-waits-silently,
law: record-first).

The incident's shape, synthetic: the desk's record ended in an AskUserQuestion call with no result, then a queued
input; qd watch read 'in AskUserQuestion' while the stall alarm fired. The stall check now takes the watch's own
reading: no stall line, no stall alarm, and the status line names the seat as needing its person, with the time of
the call, for as long as the call has no result. The screen is read second: it confirms, cannot be read, shows no
form the ship knows, or contradicts, and each says so in its own words. Only a confirmed or unread screen names the
seat as needing its person; only a working program or another dialog, past the stall bound, reports to Systems.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from quarterdeck import headlines, stalled_turn, watch
from quarterdeck.door import Door
from quarterdeck.harness.types import ActiveTool, Interruption, Screen, State
from tests.unit.test_human_wake_claude_validation import DESK, desk  # noqa: F401 (the desk fixture)
from tests.unit.test_human_wake_stalled_turn import at, native, rows, typed

ASK = 'AskUserQuestion'
QUESTION_SCREEN = Screen('synthetic question', box=None,
                         interruption=Interruption(stalled_turn.QUESTION_FORM, '', key=None))


def ago(seconds: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(seconds=seconds)


def asking_state(seconds=1200, *, pending=(ASK,), started=True, open_tool=ASK):
    """A turn open on an unanswered question call, its last write as old as the call."""
    at = ago(seconds)
    return State(turn_open=True, open_tool=open_tool, open_tool_since=at if started else None, last_write=at,
                 pending_tools=pending, active_tools=(ActiveTool(ASK, at if started else None),))


def program(d, monkeypatch, state, *, tools=(ASK,), screen=QUESTION_SCREEN):
    """The desk's program asks through its question tool (or denies it: tools=()), its record reads as ``state``, and
    its screen shows ``screen`` (None: no frame read)."""
    monkeypatch.setattr(d.seat.harness, 'human_tools', tools, raising=False)
    monkeypatch.setattr(d.seat.harness, 'state', lambda record: state)
    if screen != 'composer':
        monkeypatch.setattr(Door, 'screen', lambda self: screen)


def facts(d):
    return watch.facts(d.ship, d.tmux, store=d.store)


def shown(d, words, *, needs):
    """The status reading and both headlines, compact and detailed: the words in the pending details, and the seat
    named as needing a human exactly where ``needs``."""
    reading = facts(d)
    assert words in reading.pending and reading.stalled_turns == []
    assert ('desk' in reading.needs_human) is needs
    detailed = headlines.details(reading)
    assert words in detailed and ('desk needs a human' in detailed) is needs
    compact = headlines.sections(reading)
    assert ('desk needs a human' in compact.immediate[0].details) is needs
    assert any(words in group.details for group in compact.immediate)


# -- the question: waiting, never stalled ----------------------------------------------------------------------------


def test_an_unanswered_question_gives_the_needs_person_status_and_no_stall_or_alarm(desk, monkeypatch):
    state = asking_state()
    program(desk, monkeypatch, state)
    fact = stalled_turn.observe(desk.seat)
    assert fact['asking'] == dict(since=state.open_tool_since.isoformat(), screen=stalled_turn.QUESTION, complete=True)
    assert stalled_turn.line(desk.seat) is None and stalled_turn.alarm(desk.seat) is None
    assert stalled_turn.standing(desk.seat) is None
    words = stalled_turn.asking_line(desk.seat)
    clock = state.open_tool_since.strftime('%H:%M:%S')
    assert words == f"desk: waiting on {desk.ship.operator}'s answer to its question since {clock} UTC (20m)"
    shown(desk, words, needs=True)


def test_the_wait_stands_from_the_first_second_and_whatever_the_watch(desk, monkeypatch):
    import os
    program(desk, monkeypatch, asking_state(seconds=1))
    desk.watch(os.getpid(), 'c' * 32)
    stalled_turn.observe(desk.seat)
    assert stalled_turn.asking_line(desk.seat).startswith("desk: waiting on ")


def test_the_same_call_once_its_result_is_written_gives_no_wait_and_the_ordinary_stall_returns(desk, monkeypatch):
    answered = State(turn_open=True, last_write=ago(1200), pending_tools=())
    program(desk, monkeypatch, answered)
    fact = stalled_turn.observe(desk.seat)
    assert 'asking' not in fact and stalled_turn.asking_line(desk.seat) is None
    assert stalled_turn.alarm(desk.seat).startswith('turn open with no new step since ')


@pytest.mark.parametrize('state', [
    State(turn_open=True, last_write=ago(1200), pending_tools=()),  # an open API request, no step past the limit
    State(turn_open=True, open_tool='Bash', open_tool_since=ago(1200), last_write=ago(1200), pending_tools=('Bash',),
          active_tools=(ActiveTool('Bash', ago(1200)),)),  # an ordinary tool call
], ids=['api-request', 'tool-call'])
def test_every_other_open_call_still_alarms(desk, monkeypatch, state):
    program(desk, monkeypatch, state)
    assert 'asking' not in stalled_turn.observe(desk.seat)
    assert stalled_turn.alarm(desk.seat).startswith('turn open with no new step since ')
    assert stalled_turn.line(desk.seat).endswith('; inbox watch off')
    assert stalled_turn.asking_line(desk.seat) is None


def test_a_seat_where_the_question_tool_is_denied_is_unchanged(desk, monkeypatch):
    """A crew seat: Claude denies the call at its launch, yet its adapter still lists the tool's name. The stall check
    reads no seat outside a person's session, as before, and names no wait."""
    from quarterdeck.harness.claude import ClaudeHarness
    assert ClaudeHarness.human_tools == (ASK,)
    program(desk, monkeypatch, asking_state(), tools=ClaudeHarness.human_tools)
    monkeypatch.setitem(desk.ship.sessions, desk.seat.spec.session, replace(desk.seat.session, human=False))
    assert desk.seat.session.human is False
    assert stalled_turn.observe(desk.seat) is None
    assert not (desk.seat.trusted / stalled_turn.FACT).exists()
    assert stalled_turn.asking_line(desk.seat) is None and stalled_turn.alarm(desk.seat) is None


def test_the_open_call_named_alone_is_read_as_a_wait_and_says_the_record_does_not_prove_it_alone(desk, monkeypatch):
    """The incident's reading: the watch named the call ('in AskUserQuestion'), its complete set unproved."""
    program(desk, monkeypatch, asking_state(pending=None))
    assert stalled_turn.observe(desk.seat)['asking']['complete'] is False
    assert stalled_turn.alarm(desk.seat) is None
    assert stalled_turn.asking_line(desk.seat).endswith('; the record does not prove it the only open call')


def test_a_call_the_reader_does_not_date_says_so(desk, monkeypatch):
    program(desk, monkeypatch, asking_state(started=False))
    stalled_turn.observe(desk.seat)
    assert 'at a time the record does not give' in stalled_turn.asking_line(desk.seat)


def test_a_dead_or_replaced_pane_or_a_new_launch_stands_nothing(desk, monkeypatch):
    program(desk, monkeypatch, asking_state())
    stalled_turn.observe(desk.seat)
    desk.tmux.panes[DESK.id] = replace(DESK, pid=DESK.pid + 7)
    assert stalled_turn.asking_line(desk.seat) is None


def test_a_failed_reading_after_the_question_keeps_its_own_line_first(desk, monkeypatch):
    program(desk, monkeypatch, asking_state())
    stalled_turn.observe(desk.seat)

    def unreadable():
        raise OSError('synthetic unreadable record')
    monkeypatch.setattr(desk.seat, 'record', unreadable)  # the reading fails: the kept fact is marked unread
    stalled_turn.observe(desk.seat)
    assert stalled_turn.asking_line(desk.seat) is None
    assert 'its reading failed since' in stalled_turn.alarm(desk.seat)


# -- the screen, second: confirmed, unread, unrecognised or contradicting --------------------------------------------


@pytest.mark.parametrize('screen,kept,words,needs', [
    (QUESTION_SCREEN, stalled_turn.QUESTION, "waiting on {person}'s answer to its question since {clock} UTC (20m)",
     True),
    (None, stalled_turn.UNREAD,
     "waiting on {person}'s answer to its question since {clock} UTC (20m); screen not read", True),
    (Screen('synthetic', box=None, unknown='synthetic layout'), stalled_turn.UNRECOGNISED,
     "record shows its question to {person} unanswered since {clock} UTC (20m); screen read, no question form "
     "recognised there", False),
    (Screen('synthetic', box=''), stalled_turn.UNRECOGNISED,  # an input box where the question form is unmeasured
     "record shows its question to {person} unanswered since {clock} UTC (20m); screen read, no question form "
     "recognised there", False),
], ids=['question', 'unread', 'unrecognised', 'unmeasured-box'])
def test_each_screen_reading_says_so_and_only_a_wait_names_the_seat(desk, monkeypatch, screen, kept, words, needs):
    state = asking_state()
    program(desk, monkeypatch, state, screen=screen)
    assert stalled_turn.observe(desk.seat)['asking']['screen'] == kept
    clock = state.open_tool_since.strftime('%H:%M:%S')
    words = 'desk: ' + words.format(person=desk.ship.operator, clock=clock)
    assert stalled_turn.asking_status(desk.seat) == (words, needs)
    assert stalled_turn.alarm(desk.seat) is None and stalled_turn.line(desk.seat) is None
    shown(desk, words, needs=needs)


@pytest.mark.parametrize('case,shows', [('working', 'the program working'), ('dialog', 'synthetic other dialog')])
def test_a_working_program_or_another_dialog_contradicts_names_no_one_and_reports_once(desk, monkeypatch, case, shows):
    screen = {'working': Screen('synthetic', box='', working=True),
              'dialog': Screen('synthetic', box=None, interruption=Interruption('synthetic other dialog', '',
                                                                                  key=None))}[case]
    state = asking_state()
    program(desk, monkeypatch, state, screen=screen)
    assert stalled_turn.observe(desk.seat)['asking']['screen'] == f'shows: {shows}'
    clock = state.open_tool_since.strftime('%H:%M:%S')
    words = (f"desk: record shows its question to {desk.ship.operator} unanswered since {clock} UTC (20m); "
             f"but the screen shows {shows}")
    assert stalled_turn.asking_status(desk.seat) == (words, False)
    report = (f'record shows its question unanswered since {clock} UTC, but the screen shows {shows}; '
              'not read as a stall')
    assert stalled_turn.alarm(desk.seat) == report and stalled_turn.alarm(desk.seat) == report  # the same words
    assert stalled_turn.line(desk.seat) is None
    shown(desk, words, needs=False)


def test_a_box_where_the_question_form_is_measured_contradicts_but_reports_nothing(desk, monkeypatch):
    state = asking_state()
    program(desk, monkeypatch, state, screen=Screen('synthetic', box=''))
    monkeypatch.setattr(desk.seat.harness, 'name', 'opencode', raising=False)
    from quarterdeck.harness.capabilities import question_screen_measured
    assert question_screen_measured('opencode') and not question_screen_measured('fake')
    assert stalled_turn.observe(desk.seat)['asking']['screen'] == stalled_turn.BOX
    assert stalled_turn.asking_status(desk.seat)[0].endswith('; but the screen shows its input box')
    assert stalled_turn.asking_status(desk.seat)[1] is False
    assert stalled_turn.alarm(desk.seat) is None and stalled_turn.line(desk.seat) is None


def test_a_young_contradiction_raises_no_report_but_is_shown(desk, monkeypatch):
    program(desk, monkeypatch, asking_state(seconds=30), screen=Screen('synthetic', box='', working=True))
    stalled_turn.observe(desk.seat)
    assert stalled_turn.alarm(desk.seat) is None
    assert 'but the screen shows the program working' in stalled_turn.asking_line(desk.seat)


def test_the_live_claude_composer_alone_reads_unrecognised_until_its_question_form_is_measured(desk, monkeypatch):
    """The real Door on the desk's drawn composer: one capture, nothing typed, no report."""
    program(desk, monkeypatch, asking_state(), screen='composer')
    from quarterdeck.harness.capabilities import question_screen_measured
    assert not question_screen_measured(desk.seat.harness.name)
    assert stalled_turn.observe(desk.seat)['asking']['screen'] == stalled_turn.UNRECOGNISED
    assert stalled_turn.alarm(desk.seat) is None
    assert desk.tmux.typed() == []


# -- the incident's record, through the reader -----------------------------------------------------------------------


def test_the_incident_record_reads_as_waiting_through_the_reader(desk, monkeypatch):
    monkeypatch.setattr(desk.seat.harness, 'human_tools', (ASK,), raising=False)
    monkeypatch.setattr(Door, 'screen', lambda self: None)
    rows(desk, typed(desk, 1203),
         native(desk, 'assistant', 1202, message=dict(role='assistant', stop_reason='tool_use', content=[
             dict(type='tool_use', id='synthetic-ask', name=ASK,
                  input=dict(questions=[dict(question='Synthetic choice?', header='Choice', multiSelect=False,
                                             options=[dict(label='One', description='First'),
                                                      dict(label='Two', description='Second')])]))])),
         dict(type='queue-operation', operation='enqueue', timestamp=at(1185),
              sessionId=desk.record.session, content='Synthetic queued input'))
    state = desk.seat.harness.state(desk.record.path)
    assert state.turn_open is True and state.open_tool == ASK
    assert stalled_turn.observe(desk.seat)['asking']['screen'] == stalled_turn.UNREAD
    assert stalled_turn.alarm(desk.seat) is None and stalled_turn.line(desk.seat) is None
    assert stalled_turn.asking_line(desk.seat).startswith(f"desk: waiting on {desk.ship.operator}'s answer")
