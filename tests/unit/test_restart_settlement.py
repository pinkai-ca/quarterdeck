"""The stopped notice a machine restart settles (harness/claude_restart.py), on generated records alone: launch 30 with
a background task before the boot, launch 31 resumed after it with that task's stopped notice. No live record, process
or program is read."""

from types import SimpleNamespace

import pytest

from quarterdeck import earlier_launches, idle
from quarterdeck.harness import capabilities, claude, claude_restart
from quarterdeck.harness.claude_background import STOPPED_NOTE, STOPPED_RESUME
from quarterdeck.harness.claude_eligibility import UNBOUND

from .test_claude_handoff_turn_rows import forms, person  # noqa: F401 - the fixture, by its name
from .test_handoff_prefix import append, restarted

CALL, TASK = 'synthetic-shell-call', 'synthetic-shell'
OTHER_CALL, OTHER_TASK = 'synthetic-other-call', 'synthetic-other'


def shell(seconds, call=CALL, task=TASK):
    """One whole turn that starts one acknowledged background shell: its call row and its one result row carrying the
    background task id (the task's start and acknowledgement)."""
    given = forms.typed(seconds, f'prompt-{call}', 'Run the synthetic shell.')
    block = dict(type='tool_use', id=call, name='Bash', input=dict(command='sleep 120', run_in_background=True))
    tool = forms.row('assistant', seconds + 1, forms.NEW,
                     message=dict(role='assistant', stop_reason='tool_use', content=[block]))
    result = forms.row('user', seconds + 2, forms.NEW, message=dict(role='user', content=[
        dict(type='tool_result', tool_use_id=call, content='synthetic result')]),
        toolUseResult=dict(backgroundTaskId=task, interrupted=False, isImage=False, noOutputExpected=False,
                           stdout='', stderr=''))
    return [given, tool, result, forms.row('system', seconds + 3, forms.NEW, subtype='turn_duration')]


def notice_text(call=CALL, task=TASK):
    return (f'<task-notification>\n<task-id>{task}</task-id>\n<tool-use-id>{call}</tool-use-id>\n'
            f'<status>stopped</status>\n<summary>Background command "Synthetic" was stopped</summary>\n'
            f'<note>{STOPPED_NOTE}</note>\n</task-notification>')


def stopped(seconds, call=CALL, task=TASK):
    """The resumed launch's stopped notice of a task the previous process left running: its queue pair and its
    transcript-only carrier, then the turn's end."""
    return [forms.queue('enqueue', seconds), forms.queue('dequeue', seconds + .01),
            forms.row('user', seconds + .02, forms.NEW, message=dict(role='user', content=notice_text(call, task)),
                      origin=dict(kind='task-notification'), rowSource='harness', promptSource='system',
                      queueSkipAttachments=True, queueTranscriptOnly=True, promptId=f'synthetic-prompt-{seconds}'),
            forms.row('system', seconds + 1, forms.NEW, subtype='turn_duration')]


def world(person, monkeypatch, *, before=None, after=None, boot=True):  # noqa: F811
    """Launch 30's task inside the prefix (an hour before the current launch, inside its window), launch 31 joined
    after the boot, then the rows after the cut (its stopped notice by default)."""
    person.earlier = [*(shell(-3600) if before is None else before), *person.earlier]
    launch, history, booted = restarted(person)
    monkeypatch.setattr(earlier_launches, 'boot_time', lambda: booted if boot else None)
    append(person, *(stopped(1) if after is None else after))
    return launch, history, booted


def settle(person, launch):  # noqa: F811
    return claude_restart.settle(person.seat, launch, person.record, UNBOUND)


def test_the_ordinary_reading_holds_on_the_notice_and_the_proof_settles_it(person, monkeypatch):  # noqa: F811
    launch, history, boot = world(person, monkeypatch)
    ordinary = claude.state(person.record)
    assert ordinary.queue_error == STOPPED_RESUME
    found = settle(person, launch)
    assert found is not None and found.pairs == frozenset({(0, CALL)}) and found.boot == boot
    assert found.words == claude_restart.WORDS == 'the notice settled by the restart proof'
    settled, _ = claude_restart.settled_read(person.seat.harness, person.record, found)
    assert settled.queue_error is None and settled.active_tools == () and settled.pending_tools == ()
    assert idle.check(settled) is None
    # No cache, task or shared reading is changed: the ordinary reading still holds, on both readers.
    assert claude.state(person.record).queue_error == STOPPED_RESUME
    assert person.seat.harness.state(person.record).queue_error == STOPPED_RESUME
    assert claude_restart.unchanged(person.record, launch, found)


def test_the_one_form_both_consumers_take(person, monkeypatch):  # noqa: F811
    launch, _, _ = world(person, monkeypatch)
    ordinary = person.seat.harness.state(person.record)
    (state, turns), found = idle.restart_settled(person.seat, launch, person.record, ordinary)
    assert found.pairs == frozenset({(0, CALL)}) and state.queue_error is None and turns
    assert capabilities.restart_settlement('claude') is claude_restart
    assert capabilities.restart_settlement('codex') is None and capabilities.restart_settlement(None) is None
    other = SimpleNamespace(queue_error='task notification queue unresolved')
    assert idle.restart_settled(person.seat, launch, person.record, other) is None  # only its own hold


@pytest.mark.parametrize('case', ['unknown task', 'task rows after the cut', 'current-launch task',
                                  'unprovable boot', 'second notice of it', 'a stop asked of it',
                                  'a second unproved notice', 'notice inside the prefix'])
def test_anything_else_holds(person, monkeypatch, case):  # noqa: F811
    before = after = None
    boot = True
    if case == 'unknown task':
        after = stopped(1, call='synthetic-unknown-call', task='synthetic-unknown')
    elif case == 'task rows after the cut':
        before = []
        after = [*shell(-3600), *stopped(1)]  # dated inside the window, written after the cut: the cut itself holds
    elif case == 'current-launch task':
        before = []
        after = [*shell(1), *stopped(10)]
    elif case == 'unprovable boot':
        boot = False
    elif case == 'second notice of it':
        first = stopped(1)
        after = [*first[:3], first[2], first[3]]  # the same carrier twice at one time: a time never tells them apart
    elif case == 'a stop asked of it':
        stop = forms.row('assistant', 3, forms.NEW, message=dict(role='assistant', stop_reason='tool_use', content=[
            dict(type='tool_use', id='synthetic-stop-call', name='TaskStop', input=dict(task_id=TASK))]))
        after = [*stopped(1), stop]
    elif case == 'a second unproved notice':
        after = [*stopped(1), *stopped(5, call=OTHER_CALL, task=OTHER_TASK)]
    else:
        before = [*shell(-3600), *stopped(-3500)]
        after = []
    launch, _, _ = world(person, monkeypatch, before=before, after=after, boot=boot)
    assert settle(person, launch) is None


def test_a_task_outside_the_window_holds(person, monkeypatch):  # noqa: F811
    launch, _, _ = world(person, monkeypatch, before=shell(-3 * 3600))  # before the earlier launch began
    assert settle(person, launch) is None


def test_a_record_that_moves_after_the_proof_settles_nothing(person, monkeypatch):  # noqa: F811
    launch, _, _ = world(person, monkeypatch)
    found = settle(person, launch)
    assert found is not None
    append(person, forms.row('system', 30, forms.NEW, subtype='turn_duration'))
    assert not claude_restart.unchanged(person.record, launch, found)
    assert claude_restart.settled_read(person.seat.harness, person.record, found) is None


def test_the_reader_reads_only_exact_pairs(person, monkeypatch):  # noqa: F811
    world(person, monkeypatch)
    reader = claude._Reader(person.record, binding=UNBOUND)
    assert reader.state(restart=frozenset({(0, 'synthetic-wrong-call')})).queue_error == STOPPED_RESUME
    assert claude._Reader(person.record, binding=UNBOUND).state(
        restart=frozenset({(1, CALL)})).queue_error == STOPPED_RESUME
    assert claude._Reader(person.record, binding=UNBOUND).state(restart=frozenset()).queue_error == STOPPED_RESUME
    assert claude._Reader(person.record, binding=UNBOUND).state(
        restart=frozenset({(0, CALL)})).queue_error is None


# -- the move reading ---------------------------------------------------------------------------------------------

def move_seat(person, monkeypatch, published):  # noqa: F811
    from quarterdeck import move_hold
    monkeypatch.setattr(move_hold, 'generation', lambda seat: None)
    monkeypatch.setattr(move_hold, 'publish', lambda seat, binding, hold: published.append(hold))
    monkeypatch.setattr(idle, 'execution', lambda seat, state: state)
    monkeypatch.setattr(idle, 'inbox_extent', lambda seat, record: None)
    return person.seat


def test_the_move_reads_the_settled_notice_and_the_status_keeps_the_ordinary_hold(person, monkeypatch):  # noqa: F811
    world(person, monkeypatch)
    published = []
    seat = move_seat(person, monkeypatch, published)
    moved = idle.reading(seat, _inbox_move_requested=True)
    assert moved.hold is None and moved.settled is not None and moved.settled.pairs == frozenset({(0, CALL)})
    assert published[-1] == idle.Hold('queue-unknown', f'queue unknown: {STOPPED_RESUME}')
    plain = idle.reading(seat)  # any other reading never takes it
    assert plain.hold == idle.Hold('queue-unknown', f'queue unknown: {STOPPED_RESUME}') and plain.settled is None


def test_a_move_whose_settled_reading_still_holds_carries_no_settlement(person, monkeypatch):  # noqa: F811
    world(person, monkeypatch, after=[*stopped(1), forms.typed(5, 'prompt-later', 'Synthetic later input')])
    published = []
    moved = idle.reading(move_seat(person, monkeypatch, published), _inbox_move_requested=True)
    assert moved.hold is not None and moved.settled is None


# -- the fixed words ----------------------------------------------------------------------------------------------

def test_the_failover_report_carries_the_words_only_where_given():
    from quarterdeck.service import Service
    told = []
    stand_in = SimpleNamespace(report_pool_move=lambda seat, notice: told.append(notice), log=lambda *a, **k: None)
    seat = SimpleNamespace(name='quill')
    Service._report_failover(stand_in, seat, 'b', 'a', 'proof', returning=False, cause='weekly reset',
                             settled=claude_restart.WORDS)
    Service._report_failover(stand_in, seat, 'b', 'a', 'proof', returning=False, cause=None,
                             settled=claude_restart.WORDS)
    Service._report_failover(stand_in, seat, 'b', 'a', 'proof', returning=False, cause='weekly reset')
    assert told == ['moved to pool b from a: weekly reset; the notice settled by the restart proof',
                    'moved to pool b from a at its wall; the notice settled by the restart proof',
                    'moved to pool b from a: weekly reset']
    assert [notice.count(claude_restart.WORDS) for notice in told] == [1, 1, 0]


def test_the_claude_restart_module_is_named_in_no_reader_set_and_in_both_closures():
    from quarterdeck.harness import reader_stamp, release_sources
    assert all('harness/claude_restart.py' not in names for names in reader_stamp.MODULES.values())
    assert all('harness/claude_restart.py' in release_sources.REHEARSAL_CLOSURE[program]
               for program in ('codex', 'claude'))
    assert claude_restart.NOTICE_INVALIDATION == ('unmeasured-or-conflicting-task-notification',)
