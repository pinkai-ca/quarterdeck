"""Another caller's restart of a human seat that keeps its conversation, where its last turn was the program's own
completed notice and nothing since.

Measured by structure on a person's seat (27 and 28 Dec 2026): Claude Code 2.1.331 stopped the seat's background
watch for low memory, on the single chain the reader proves (an unversioned enqueue, the bare dequeue and one
recorded carrier), and that carrier opened a turn the program answered and ended. That turn holds no person input,
so the record dates none, and a restart asked by another seat was refused for an asking turn it could not date,
though the seat was idle, its box empty and nothing queued. The reader now marks such a turn (completed_notice_turn),
and the service lets another caller's resume go ahead on it: only its completion hold and its absent input time
yield, and only with every other condition proved. A later or undatable input, a queued message, an unconfirmed
delivery, a box holding text, a tool not proved empty, a question, a late request, a fresh start and the seat's own
request each keep the path they had. The witness is read again just before the act, and drift refuses at once.

The service's own request loop and relaunch decision run here unchanged; the seat, its idle reading, its screen and
the clock are stood in. Rows and names are synthetic, and recreate only measured structure.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import idle, service as servicemod
from quarterdeck.harness import claude, resume_target
from quarterdeck.harness.types import Tokens
from quarterdeck.seat import NoticeBinding, NoticeResumeHeld
from tests.unit.test_claude_reaped_batch import measured, read as read_batch
from tests.unit.test_claude_reaped_linked import case, chain, near_miss, ordinary_start, read
from tests.unit.test_request_human_claude_validation import LAUNCH, SEAT, Desk, T0

HARNESS = claude.ClaudeHarness()
LAUNCH_AT = LAUNCH.at
OTHER = 'captain-larch'


# -- the reader's mark ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize('kind', ['watch', 'ordinary'])
def test_the_single_measured_chain_marks_its_turn_as_the_programs_completed_notice(tmp_path, kind):
    start, text = case(kind)
    rows = start + chain(text)
    _, state, _ = read(tmp_path, rows)
    turn = HARNESS.completed_notice_turn(state)
    assert turn is not None and turn is state.completed_turns[-1]
    assert turn.input == '' and turn.timed and turn.ended is not None and turn.started <= turn.ended
    carrier = next(entry for entry in rows if entry.get('uuid') == 'kill-carrier')
    assert turn.started == datetime.fromisoformat(carrier['timestamp'])
    _, cold, _ = read(tmp_path / 'cold', rows)
    assert HARNESS.completed_notice_turn(cold) == turn


def test_an_ordinary_turn_is_no_completed_notice(tmp_path):
    _, state, _ = read(tmp_path, ordinary_start())
    assert state.completed_turns and HARNESS.completed_notice_turn(state) is None


@pytest.mark.parametrize('fault', ['carrier-text', 'no-dequeue', 'carrier-release', 'carrier-first'])
def test_a_near_miss_of_the_chain_marks_nothing(tmp_path, fault):
    start, rows = near_miss('ordinary', fault)
    _, state, _ = read(tmp_path, start + rows)
    assert HARNESS.completed_notice_turn(state) is None


def test_the_batch_carried_together_is_not_the_single_chain(tmp_path):
    start, _, rows = measured()
    _, state, _ = read_batch(tmp_path, start + rows)
    assert state.turn_open is False and HARNESS.completed_notice_turn(state) is None


def test_the_mark_needs_a_timed_turn_without_input():
    marked = notice_turn()
    assert HARNESS.completed_notice_turn(rest(marked)) is marked
    for turn in (notice_turn(marked=False), notice_turn(timed=False), notice_turn(text='synthetic typed words')):
        assert HARNESS.completed_notice_turn(rest(turn)) is None
    assert HARNESS.completed_notice_turn(rest(notice_turn(), notice_turn(started=-15, ended=-12, marked=False))) is None
    assert HARNESS.completed_notice_turn(None) is None


# -- the service's decision -----------------------------------------------------------------------------------------


def notice_turn(*, started=-30, ended=-20, marked=True, timed=True, text='', index=0):
    return claude._ClaudeTurn(index, T0 + timedelta(seconds=started), T0 + timedelta(seconds=ended), text,
                              'synthetic reply', None, Tokens(), timed=timed, _claude_terminal_notice=marked)


def rest(*turns, **changes):
    """The measured chain as the reader leaves it: idle, its last turn the completed notice, no input dated."""
    fields = dict(turn_open=False, last_input_at=None, completed_turns=tuple(turns) or (notice_turn(),),
                  pending_tools=(), queued=(), input_id=None, work_id='work-larch', conversation='conv-larch')
    fields.update(changes)
    return claude._ClaudeState(**fields)


COMPLETION = idle.Hold('completion', idle.REASONS['completion'])
EMPTY = SimpleNamespace(box='', working=False, queued=0, unknown=False, interruption=None, starting=False, fresh=False)


class Resting(Desk):
    """The person's seat at rest after its completed notice: its screen, its person input times and its deliveries
    are each set by the test, as its reading and clock are."""

    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        self.state, self.hold = rest(), COMPLETION
        self.screen = EMPTY
        self.person = dict(at=(T0 - timedelta(hours=20)).isoformat(), reason=None)
        self.deliveries = {}
        self.record_path = tmp_path / 'record.jsonl'
        self.second = None  # a later reading, from the witness's second read on
        self.at_second = None  # a change made as the witness reads the seat the second time, just before the act
        self.seat.record = lambda: self.record_path
        self.seat.harness = SimpleNamespace(waiting_for_human=lambda state: False,
                                            completed_notice_turn=HARNESS.completed_notice_turn)
        self.conversation = 'conv-larch'  # the conversation a resume of the joined record would continue
        self.binding_error = None  # a seat whose binding cannot be proved, or that would not resume exactly
        self.act_error = None  # the same found at the act, under the seat's own claim
        self.events = []
        self.acts = []
        resting = self

        def notice_binding():
            resting.events.append(('bind', resting.reads))
            if resting.binding_error is not None:
                raise resting.binding_error
            launch, pane = resting.launch, resting.seat.pane()
            return NoticeBinding(launch.at, pane.id, pane.pid, resting.record_path,
                                 resume_target.Target(resting.conversation, resting.record_path))

        def restart(**binding):
            resting.acts.append(binding)
            if resting.act_error is not None:
                raise resting.act_error
            resting.applied.append('restart')
            return f'{SEAT} restarted (synthetic proof)'
        self.seat.notice_binding = notice_binding
        self.seat.restart = restart

        def reading(seat, *, explicit=False, relaunch=False):
            resting.reads += 1
            if resting.reads == 2 and resting.at_second is not None:
                resting.at_second()
            later = resting.second if resting.reads > 1 and resting.second is not None else None
            return idle.Reading(*(later or (resting.state, resting.hold)))
        monkeypatch.setattr(servicemod.idle, 'reading', reading)
        monkeypatch.setattr(servicemod, 'Door', lambda seat: SimpleNamespace(screen=lambda: resting.screen))

        class Deliveries(servicemod.Attempts):
            def latest(self, seat=None, *, attempts=None):
                return dict(resting.deliveries)  # each delivery's latest result as set; the rest is the real store
        monkeypatch.setattr(servicemod, 'Attempts', Deliveries)
        self.service.relaunch_person_input = lambda seat: resting.person

    def restart(self, caller=OTHER, resume=True):
        path = self.ask(caller=caller, seconds=0, resume=resume)
        self.tick(1)
        return path


@pytest.fixture
def resting(tmp_path, monkeypatch):
    return Resting(tmp_path, monkeypatch)


def test_the_measured_chain_resumes_once_on_another_callers_request(resting):
    path = resting.restart()
    answer = resting.answer(path)
    assert resting.applied == ['restart'] and 'restarted' in answer
    assert 'its own completed notice, with no input since' in answer
    assert resting.reads == 2, 'read once to decide and once more just before the act'
    assert resting.events == [('bind', 1), ('bind', 2)], 'bound before the reading the act rests on, and after it'
    (act,) = resting.acts
    assert act['notice'] == NoticeBinding(LAUNCH_AT, '%71', resting.launch.pid, resting.record_path,
                                          resume_target.Target('conv-larch', resting.record_path))
    resting.tick(2)
    assert resting.applied == ['restart'], 'exactly once'


def test_with_no_person_input_ever_recorded_it_also_resumes(resting):
    resting.person = dict(at=None, reason='no person input recorded')
    resting.restart()
    assert resting.applied == ['restart']


@pytest.mark.parametrize('person', [dict(at=(T0 - timedelta(seconds=10)).isoformat(), reason=None),
                                    dict(at=None, reason='record could not be classified'),
                                    dict(at=None, reason='record unreadable'), None],
                         ids=['later', 'undatable', 'unreadable', 'undeclared'])
def test_a_later_or_undatable_person_input_refuses(resting, person):
    resting.person = person
    path = resting.restart()
    assert resting.applied == [] and resting.answer(path).startswith(f'refused: {SEAT} after its completed notice')


def test_a_later_input_in_the_record_refuses(resting):
    resting.state = rest(last_input_at=T0 - timedelta(seconds=5), input_id='input-larch-later')
    path = resting.restart()
    assert resting.applied == [] and resting.answer(path).startswith('refused:')


def test_an_input_of_unknown_time_held_by_the_record_refuses(resting):
    resting.state = rest(input_hold=claude.MIXED_REMOTE_INPUT)
    resting.hold = idle.Hold('input-unknown', claude.MIXED_REMOTE_INPUT)
    path = resting.restart()
    assert resting.applied == [] and claude.MIXED_REMOTE_INPUT in resting.answer(path)


def test_a_queued_message_refuses(resting):
    resting.state = rest(queued=('synthetic queued message',))
    resting.hold = idle.Hold('queue-pending', idle.REASONS['queue-pending'])
    path = resting.restart()
    assert resting.applied == [] and resting.answer(path).startswith('refused:')


def test_a_queue_error_refuses_though_the_explicit_reading_passes_it(resting):
    resting.state = rest(queue_error='synthetic queue doubt')
    path = resting.restart()
    assert resting.applied == [] and 'queue is not proved empty' in resting.answer(path)


def test_an_unconfirmed_delivery_refuses(resting):
    resting.deliveries = {'synthetic-message': 'pending'}
    path = resting.restart()
    assert resting.applied == [] and 'delivery to the seat is not confirmed' in resting.answer(path)


@pytest.mark.parametrize('screen', [dict(box='synthetic draft'), dict(working=None), dict(queued=1)],
                         ids=['text-in-box', 'working-unknown', 'queued-on-screen'])
def test_a_box_not_proved_empty_and_idle_refuses(resting, screen):
    resting.screen = SimpleNamespace(**{**vars(EMPTY), **screen})
    path = resting.restart()
    assert resting.applied == [] and 'box is not proved empty and idle' in resting.answer(path)


@pytest.mark.parametrize('tools', [dict(pending_tools=None), dict(pending_tools=('Bash',))],
                         ids=['unknown', 'pending'])
def test_a_tool_not_proved_empty_refuses(resting, tools):
    resting.state = rest(**tools)
    resting.hold = idle.Hold('tools-unknown' if tools['pending_tools'] is None else 'tools-pending', 'tools held')
    path = resting.restart()
    assert resting.applied == [] and resting.answer(path).startswith('refused:')


def test_an_active_tool_beside_an_empty_pending_list_refuses(resting):
    resting.state = rest(open_tool='Bash')
    path = resting.restart()
    assert resting.applied == [] and 'tools or input are not proved at rest' in resting.answer(path)


def test_a_question_refuses(resting):
    resting.seat.harness.waiting_for_human = lambda state: True
    path = resting.restart()
    assert resting.applied == [] and resting.answer(path).startswith('refused:')


def test_a_request_older_than_the_answer_window_refuses(resting):
    path = resting.ask(caller=OTHER, seconds=0, resume=True)
    resting.tick(servicemod.servicectl.ANSWER_SECONDS + 1)
    assert resting.applied == [] and resting.answer(path).startswith('refused:')


def test_a_request_filed_before_the_notice_ended_refuses(resting):
    resting.state = rest(notice_turn(started=-1, ended=0.5))
    path = resting.restart()
    assert resting.applied == [] and resting.answer(path).startswith('refused:')


def test_a_fresh_start_is_never_taken_on_this_path(resting, monkeypatch):
    monkeypatch.setattr(servicemod.Service, 'notice_restart',
                        lambda *args: pytest.fail('a fresh start never reaches the completed-notice witness'))
    path = resting.restart(resume=False)
    assert resting.applied == []
    assert 'asking turn unknown or superseded by later input' in resting.answer(path)


def test_the_seats_own_request_keeps_its_ordinary_path(resting, monkeypatch):
    monkeypatch.setattr(servicemod.Service, 'notice_restart',
                        lambda *args: pytest.fail("the seat's own request never reaches the completed-notice witness"))
    resting.restart(caller=SEAT)
    assert resting.applied == []


def test_a_turn_that_is_no_completed_notice_keeps_its_ordinary_refusal(resting):
    resting.state = rest(notice_turn(marked=False))
    path = resting.restart()
    assert resting.applied == []
    assert resting.answer(path) == (f'refused: {SEAT} asking turn unknown or superseded by later input; '
                                    'no deferred restart')


@pytest.mark.parametrize('drift', ['later-input', 'later-turn', 'record', 'pane', 'launch', 'conversation'])
def test_drift_before_the_act_refuses_at_once(resting, drift):
    """Each change happens at the witness's second reading, after the request was decided on the first."""
    later_launch = SimpleNamespace(pane='%79', pid=797979, at=T0.isoformat(), harness='claude')
    later_input = rest(last_input_at=T0 + timedelta(seconds=0.5))
    later_turn = rest(notice_turn(), notice_turn(started=-10, ended=-5, index=1))
    changes = {
        'conversation': lambda: setattr(resting, 'conversation', 'conv-other'),
        'later-input': lambda: setattr(resting, 'second', (later_input, COMPLETION)),
        'later-turn': lambda: setattr(resting, 'second', (later_turn, COMPLETION)),
        'record': lambda: setattr(resting, 'record_path', resting.record_path.with_name('other.jsonl')),
        'pane': lambda: setattr(resting.seat, 'pane', lambda: SimpleNamespace(id='%79', pid=797979, dead=False)),
        'launch': lambda: setattr(resting, 'launch', later_launch),
    }
    resting.at_second = changes[drift]
    path = resting.restart()
    assert resting.applied == []
    assert resting.answer(path) == f'refused: {SEAT} changed after its completed notice was read; no deferred restart'


HELD = 'a restart after a completed notice never starts a new conversation'


@pytest.mark.parametrize('dimension', ['binding', 'launch', 'record', 'continuity', 'fresh-only', 'fallback'])
def test_a_binding_that_cannot_be_proved_refuses_before_any_act(resting, dimension):
    """No positive binding (its launch, pane, record or conversation unread), or a restart that would start fresh
    (a screened record, a walled pool's move to another choice, another program's included): refused, never acted."""
    resting.binding_error = NoticeResumeHeld(dimension, f'{SEAT}: synthetic {dimension}; {HELD}')
    path = resting.restart()
    assert resting.applied == [] and resting.acts == []
    assert resting.answer(path) == f'refused: {SEAT}: synthetic {dimension}; {HELD}; no deferred restart'
    assert resting.reads == 1, 'refused before the reading the act would rest on'


@pytest.mark.parametrize('dimension', ['changed', 'fallback', 'fresh-only', 'continuity'])
def test_a_restart_the_seat_would_not_resume_exactly_at_the_act_refuses_and_ends_nothing(resting, dimension):
    resting.act_error = NoticeResumeHeld(dimension, f'{SEAT}: synthetic {dimension} at the act; {HELD}')
    path = resting.restart()
    assert resting.applied == [] and len(resting.acts) == 1
    assert resting.answer(path) == f'refused: {SEAT}: synthetic {dimension} at the act; {HELD}; nothing was ended'


def test_another_conversation_in_the_reading_refuses(resting):
    resting.state = rest(conversation='conv-other')
    path = resting.restart()
    assert resting.applied == [] and resting.acts == []
    assert 'its conversation is not the bound one' in resting.answer(path)


def test_a_launch_that_is_not_the_requests_refuses_before_binding(resting):
    later_launch = SimpleNamespace(pane='%79', pid=797979, at=T0.isoformat(), harness='claude')
    path = resting.ask(caller=OTHER, seconds=0, resume=True)
    resting.launch = later_launch  # changed after filing: the request's launch is not the one it would act on
    resting.tick(1)
    assert resting.applied == [] and resting.acts == []
    assert resting.answer(path).startswith('refused:')
