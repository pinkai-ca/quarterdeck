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
from .test_refresh_own_watch import refresh  # noqa: F401 - the fixture, by its name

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


def notice_text(call=CALL, task=TASK, status='stopped', note=STOPPED_NOTE):
    return (f'<task-notification>\n<task-id>{task}</task-id>\n<tool-use-id>{call}</tool-use-id>\n'
            f'<status>{status}</status>\n<summary>Background command "Synthetic" was {status}</summary>\n'
            + (f'<note>{note}</note>\n' if note is not None else '') + '</task-notification>')


def transcript(seconds, call=CALL, task=TASK):
    """The transcript-only user row of a resumed launch's stopped notice."""
    return forms.row('user', seconds, forms.NEW, message=dict(role='user', content=notice_text(call, task)),
                     origin=dict(kind='task-notification'), rowSource='harness', promptSource='system',
                     queueSkipAttachments=True, queueTranscriptOnly=True,
                     promptId='synthetic-prompt-' + str(seconds).replace('-', 'm').replace('.', '_'))  # a native id


def killed(seconds, call=CALL, task=TASK, note=None, dequeued=True):
    """The earlier process's own killed notice of its task as it died, in a queue enqueue that carries its text, and
    its dequeue (the live shape, read on the two legacy records). Without DEQUEUED, the enqueue is the process's last
    row, as on one of them: the dequeue after the stopped enqueue is then the first after both."""
    enqueue = forms.queue('enqueue', seconds, content=notice_text(call, task, 'killed', note))
    return [enqueue, forms.queue('dequeue', seconds + .01)] if dequeued else [enqueue]


def snapshot(seconds):
    """An undated file-history-snapshot row, as the live records carry around the notice's queue rows."""
    return dict(type='file-history-snapshot', messageId=f'synthetic-snapshot-{seconds}', isSnapshotUpdate=False)


def stopped(seconds, call=CALL, task=TASK):
    """A resumed launch's stopped notice of a task the previous process left running, in its live shape: the stopped
    enqueue that carries its text and the resume note, a file-history-snapshot, its dequeue, the content-less queue
    pair, another snapshot, the transcript-only row, the program's answer to it and the turn's end (the completed turn
    that settles the content-less item, as on the live records)."""
    answer = forms.row('assistant', seconds + .5, forms.NEW, message=dict(
        role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Synthetic answer.')]))
    return [forms.queue('enqueue', seconds, content=notice_text(call, task)), snapshot(seconds),
            forms.queue('dequeue', seconds + .003), forms.queue('enqueue', seconds + .005),
            forms.queue('dequeue', seconds + .01), snapshot(seconds + .01), transcript(seconds + .02, call, task),
            answer, forms.row('system', seconds + 1, forms.NEW, subtype='turn_duration')]


def measured(seconds, call=CALL, task=TASK):
    """The repository's measured resume stopped notice (content-less queue pair and the transcript row alone), which
    never reaches its task."""
    return [forms.queue('enqueue', seconds), forms.queue('dequeue', seconds + .01),
            transcript(seconds + .02, call, task), forms.row('system', seconds + 1, forms.NEW, subtype='turn_duration')]


def next_turn(seconds):
    """A normal completed turn after the notice (a typed prompt after its last dequeue, the answer, the turn's end):
    on the live record it is what settles the notice's content-less queued item."""
    answer = forms.row('assistant', seconds + 1, forms.NEW, message=dict(
        role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Synthetic next answer.')]))
    return [forms.typed(seconds, 'prompt-next', 'Synthetic next input.'), answer,
            forms.row('system', seconds + 2, forms.NEW, subtype='turn_duration')]


def data_flow(call=CALL):
    """An undated data-flow-records row naming the call, as the live records carry after the cut: it places nothing."""
    return dict(type='data-flow-records', records=[dict(tool_use_id=call)])


def task_stop(seconds, task=TASK, call='synthetic-stop-call'):
    """A stop asked of TASK (TaskStop), the task's native contrary, and its failed result: a stop that fails ends only
    its own invocation, never the task (the live record's task stays unknown after it)."""
    ask = forms.row('assistant', seconds, forms.NEW, message=dict(role='assistant', stop_reason='tool_use', content=[
        dict(type='tool_use', id=call, name='TaskStop', input=dict(task_id=task))]))
    failed = forms.row('user', seconds + 1, forms.NEW, message=dict(role='user', content=[
        dict(type='tool_result', tool_use_id=call, is_error=True, content='Synthetic stop failure')]))
    return [ask, failed]


def running(seconds, task=TASK):
    """A dated task_status attachment: the task seen running, work of the task placed where it lies."""
    return forms.row('attachment', seconds, forms.NEW,
                     attachment=dict(type='task_status', taskType='local_bash', taskId=task, status='running'))


def world(person, monkeypatch, *, before=None, after=None, boot=True, oldest=False, last=()):  # noqa: F811
    """Launch 30's task inside the prefix (an hour before the current launch, inside its window) with the process's
    own killed notice of it, launch 31 joined after the boot, then the rows after the cut: its stopped notice and an
    undated data-flow row naming the call, by default. With OLDEST, launch 29 is journaled two hours before launch 30
    on the same record. LAST is written at the very end of the prefix, as the earlier process's last rows."""
    from datetime import datetime, timedelta
    import json

    from quarterdeck import trusted_files
    person.earlier = [*([*shell(-3600), *killed(-3590)] if before is None else before), *person.earlier, *last]
    launch, history, booted = restarted(person)
    # restarted() journals the earlier launch without its program; a real line (provenance.launch_event) always names
    # it, and the reader's launch scope (claude_watch.joined_launches) reads it.
    journal = person.seat.trusted / trusted_files.LAUNCHES
    earlier, *rest = journal.read_text().splitlines()
    real = {**json.loads(earlier), 'harness': 'claude', 'price': None}
    lines = [json.dumps(real), *rest]
    if oldest:
        at = (datetime.fromisoformat(real['at']) - timedelta(hours=2)).isoformat()
        lines.insert(0, json.dumps({**real, 'at': at}))
    journal.write_text('\n'.join(lines) + '\n')
    history = earlier_launches._history(person.seat.trusted)
    monkeypatch.setattr(earlier_launches, 'boot_time', lambda: booted if boot else None)
    append(person, *([*stopped(1), data_flow(), *next_turn(5)] if after is None else after))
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
    # What the settlement owns: the notice's hold, its queued carriers and its task leave the reading. Any other hold,
    # a tool hold included, is not the settlement's to lift.
    assert settled.queue_error is None and settled.queued == () and settled.active_tools == ()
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


OLD_CALL, OLD_TASK = 'synthetic-old-call', 'synthetic-old'


def test_a_killed_notice_that_is_the_earlier_processs_last_row_settles(person, monkeypatch):  # noqa: F811
    """The other live form: the killed enqueue is the earlier process's last row, undequeued, and the one dequeue after
    the resumed launch's stopped enqueue is the first after both."""
    launch, _, _ = world(person, monkeypatch, before=shell(-3600), last=killed(-3590, dequeued=False))
    found = settle(person, launch)
    assert found is not None and found.pairs == frozenset({(0, CALL)})


def test_a_stop_asked_of_the_task_inside_the_prefix_is_the_earlier_launchs_own(person, monkeypatch):  # noqa: F811
    launch, _, _ = world(person, monkeypatch, before=[*shell(-3600), *killed(-3590), *task_stop(-3585)])
    found = settle(person, launch)
    assert found is not None and found.pairs == frozenset({(0, CALL)})


def test_an_earlier_resumed_launchs_notice_inside_the_prefix_settles_with_the_last_one(
        person, monkeypatch):  # noqa: F811
    """Three launches on one record: the oldest started a task and wrote its killed notice as it died; the next,
    resumed, wrote that task's stopped notice and asked a stop of it (all inside the current launch's prefix); then
    the last restart, as by default."""
    before = [*shell(-12000, OLD_CALL, OLD_TASK), *killed(-11990, OLD_CALL, OLD_TASK),
              *stopped(-7000, OLD_CALL, OLD_TASK), *task_stop(-6990, OLD_TASK), *shell(-3600), *killed(-3590)]
    launch, _, _ = world(person, monkeypatch, before=before, oldest=True,
                         after=[*stopped(1), data_flow(), data_flow(OLD_CALL), *next_turn(5)])
    found = settle(person, launch)
    assert found is not None and found.pairs == frozenset({(0, OLD_CALL), (1, CALL)})
    settled, _ = claude_restart.settled_read(person.seat.harness, person.record, found)
    assert settled.queue_error is None


@pytest.mark.parametrize('case', [
    'unknown task', 'task rows after the cut', 'current-launch task', 'unprovable boot', 'second notice of it',
    'a stop asked of it after the cut', 'seen running after the cut', 'a second unproved notice',
    'the measured notice that never reaches its task', 'no killed notice kept when two', 'killed with a note',
    'killed after the cut', 'killed before its window', 'an earlier notice without its older launch'])
def test_anything_else_holds(person, monkeypatch, case):  # noqa: F811
    before = after = None
    boot, oldest = True, False
    if case == 'unknown task':
        after = stopped(1, call='synthetic-unknown-call', task='synthetic-unknown')
    elif case == 'task rows after the cut':
        before = []
        after = [*shell(-3600), *killed(-3590), *stopped(1)]  # dated inside the window, written after the cut
    elif case == 'current-launch task':
        before = []
        after = [*shell(1), *stopped(10)]
    elif case == 'unprovable boot':
        boot = False
    elif case == 'second notice of it':
        first = stopped(1)
        after = [*first[:7], first[6], first[7]]  # the transcript row twice at one time: a time never tells them apart
    elif case == 'a stop asked of it after the cut':
        after = [*stopped(1), *task_stop(3)]
    elif case == 'seen running after the cut':
        after = [*stopped(1), running(3)]  # a dated row after the cut that places work of the task
    elif case == 'a second unproved notice':
        after = [*stopped(1), *stopped(5, call=OTHER_CALL, task=OTHER_TASK)]
    elif case == 'the measured notice that never reaches its task':
        before, after = shell(-3600), measured(1)
    elif case == 'no killed notice kept when two':
        before = [*shell(-3600), *killed(-3590), *killed(-3580)]
    elif case == 'killed with a note':
        before = [*shell(-3600), *killed(-3590, note='Synthetic note.')]
    elif case == 'killed after the cut':
        before, after = shell(-3600), [*killed(0.5), *stopped(1)]
    elif case == 'killed before its window':
        before = [*shell(-3600), *killed(-3 * 3600)]  # before its launch began: not the earlier process's own end
    else:
        before = [*shell(-12000, OLD_CALL, OLD_TASK), *killed(-11990, OLD_CALL, OLD_TASK),
                  *stopped(-7000, OLD_CALL, OLD_TASK), *shell(-3600), *killed(-3590)]  # no launch journaled for it
    launch, _, _ = world(person, monkeypatch, before=before, after=after, boot=boot, oldest=oldest)
    assert settle(person, launch) is None


def test_a_task_outside_the_window_holds(person, monkeypatch):  # noqa: F811
    launch, _, _ = world(person, monkeypatch, before=[*shell(-3 * 3600), *killed(-3 * 3600 + 10)])
    assert settle(person, launch) is None


def test_a_record_that_moves_after_the_proof_settles_nothing(person, monkeypatch):  # noqa: F811
    launch, _, _ = world(person, monkeypatch)
    found = settle(person, launch)
    assert found is not None
    append(person, forms.row('system', 30, forms.NEW, subtype='turn_duration'))
    assert not claude_restart.unchanged(person.record, launch, found)
    assert claude_restart.settled_read(person.seat.harness, person.record, found) is None


def test_without_a_turn_after_the_notice_its_unrecorded_input_still_holds(person, monkeypatch):  # noqa: F811
    """The shape one legacy record shows: no normal turn follows the notice, so the content-less queued item the
    notice's queue pair left stays unrecorded input. The settlement clears the notice and its carriers, never that
    item: the settled reading still holds, and the move reads nothing settled as ready."""
    published = []
    launch, _, _ = world(person, monkeypatch, after=[*stopped(1), data_flow()])
    found = settle(person, launch)
    assert found is not None and found.pairs == frozenset({(0, CALL)})
    settled, _ = claude_restart.settled_read(person.seat.harness, person.record, found)
    assert settled.queue_error is None and claude.UNRECORDED in settled.queued and settled.unrecorded_hold
    moved = idle.reading(move_seat(person, monkeypatch, published), _inbox_move_requested=True)
    assert moved.hold is not None


def test_a_settled_notices_own_carriers_leave_the_queue_and_nothing_else_does():
    """The carrier ruling (claude.settled_carriers): a queued text that is a settled notice's own killed or stopped
    notice leaves the queue reading; real input, another task's notice, a differing note and unrecorded input stay."""
    settled = [(None, CALL, TASK)]
    queued = (notice_text(), notice_text(status='killed', note=None), 'Synthetic typed input.',
              notice_text(OTHER_CALL, OTHER_TASK), notice_text(status='killed', note='Synthetic note.'),
              notice_text(note='Another note.'), claude.UNRECORDED)
    state = claude.settled_carriers(queued_state(queued), settled)
    assert state.queued == queued[2:]
    assert claude.settled_carriers(queued_state(queued), []).queued == queued  # nothing settled, nothing goes


def queued_state(queued):
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class State:
        queued: tuple
    return State(queued)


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

def at_rest():
    """A stand-in screen at rest, the real harness Screen with every field it has: an empty text, its box read and
    empty, not working, and each other field at its own default (nothing queued, unknown, interrupted, starting or
    fresh; no quota, shows or echoes)."""
    from quarterdeck.harness.types import Screen
    return Screen(text='', box='', working=False)


def move_seat(person, monkeypatch, published):  # noqa: F811
    from quarterdeck import door, move_hold
    monkeypatch.setattr(door.Door, 'screen', lambda _, **__: at_rest())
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
    notice_hold = idle.Hold('queue-unknown', f'queue unknown: {STOPPED_RESUME}')
    # The move no longer holds on the stopped notice; whatever else holds it is not the settlement's to lift.
    assert moved.hold != notice_hold and moved.state.queue_error is None, 'it read the settled reading'
    assert published[-1] == notice_hold
    plain = idle.reading(seat)  # any other reading never takes it
    assert plain.hold == notice_hold and plain.settled is None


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


# -- end to end: the automatic counted start through the whole refresh route ---------------------------------------
# The route is the counted tests' own (test_counted_earlier_launches: the desk's shape, its history and census), with
# one more shell of the launch before, left running, and the resumed launch's stopped notice of it. Only the proof's
# verdict is stood in (a Settlement of this very record and launch): the proof itself is read on real prefixes above.

RESTART_CALL = 'toolu_RestartShell'


def restart_shape():
    from .test_counted_earlier_launches import WATCH, WRAPPER, rearm, turn
    from .test_refresh_own_watch import remote_event

    def edit(rows):
        rearm(rows)
        notice = forms.row('user', -4.93, forms.NEW, uuid='restart-notice', parentUuid=None,
                           message=dict(role='user', content=notice_text(RESTART_CALL, 'taskrestartshell')),
                           origin=dict(kind='task-notification'), rowSource='harness', promptSource='system',
                           queueSkipAttachments=True, queueTranscriptOnly=True, promptId='synthetic-restart-prompt')
        earlier = [*turn('OldWatchOne', -50, WATCH), *turn('WrapperOne', -45, WRAPPER),
                   *turn('RestartShell', -25, WRAPPER), *turn('WrapperTwo', -20, WRAPPER),
                   *turn('OldWatchTwo', -15, WATCH),
                   forms.queue('enqueue', -4.95), forms.queue('dequeue', -4.94), notice,
                   *turn('WrapperNow', -4.8, WRAPPER)]
        rows[:0] = [remote_event(mixed=True), *earlier]
    return edit


def stand_in_proof(monkeypatch, verdicts):
    """The proof's verdict, one per call, from VERDICTS (True: a Settlement of the record and launch as they stand)."""
    calls = []

    def settle(seat, launched, record, binding):
        calls.append(record)
        if not verdicts[min(len(calls), len(verdicts)) - 1]:
            return None
        return claude_restart.Settlement(frozenset({(0, RESTART_CALL)}), claude_restart._identity(record),
                                         claude_restart._launch(launched), forms.AT, 1)

    monkeypatch.setattr(claude_restart, 'settle', settle)
    return calls


def counted(refresh, monkeypatch, **options):  # noqa: F811 - the fixture is passed in
    from .test_counted_earlier_launches import prepared
    prepared(refresh, monkeypatch)
    return refresh('armed', watched_request=True, edit=restart_shape(), act_as='desk', reason='compactions', count=2,
                   **options)


class _Refused(Exception):
    """The claimed act refused at its first check: it saved no use record, which the shared fixture cannot unpack."""


def counted_refused(refresh, monkeypatch):  # noqa: F811 - the fixture is passed in
    """The answer of a counted act refused at its first check, which returns before any use record is saved
    (handoff_refresh._claimed_act), with the runtime's use records read at once: none, so nothing started."""
    from quarterdeck import handoff_refresh
    real, seen = handoff_refresh._claimed, []

    def claimed(service, *args, **kwargs):
        answer = real(service, *args, **kwargs)
        seen.append((answer, handoff_refresh.records(service.runtime)))
        raise _Refused()

    monkeypatch.setattr(handoff_refresh, '_claimed', claimed)
    with pytest.raises(_Refused):
        counted(refresh, monkeypatch)
    (answer, uses), = seen
    return answer, uses


def words(*texts):
    return sum(str(text).count(claude_restart.WORDS) for text in texts)


SHIP = pytest.mark.parametrize('refresh', ['ship'], indirect=True)


def decisions(monkeypatch, *, ordinary_refuses, between=None):
    """Each pass of the counted decision (handoff_refresh._check): True for the settled pass. Every pass is the real
    decision on its own real reading. With ORDINARY_REFUSES (a refusal's words), the ordinary pass's admission stands in
    as that refusal: claude_restart.REFUSAL is the legacy seats' refusal on exactly the notice, which this record's
    counted decision does not reach (its landed watch-rest path lifts the queue error by itself). BETWEEN runs after the
    ordinary pass, before any settled pass."""
    from quarterdeck import handoff_refresh
    real, passes = handoff_refresh._check, []

    def decide(*args, settle_notice=None, **kwargs):
        passes.append(settle_notice is not None)
        found, why = real(*args, settle_notice=settle_notice, **kwargs)
        if ordinary_refuses and settle_notice is None and why is None:
            found, why = None, ordinary_refuses
        if settle_notice is None and between is not None:
            between()
        return found, why

    monkeypatch.setattr(handoff_refresh, '_check', decide)
    return passes


@SHIP
def test_a_counted_start_the_ordinary_decision_admits_says_nothing_of_a_settlement(refresh, monkeypatch):  # noqa: F811
    calls, passes = stand_in_proof(monkeypatch, [True]), decisions(monkeypatch, ordinary_refuses=False)
    answer, use, staged, _, _, notices = counted(refresh, monkeypatch)
    assert answer.startswith('quill started fresh') and len(staged) == 1, answer
    assert calls == [] and True not in passes, 'the ordinary decision admitted: the settlement is never read'
    assert words(answer, *notices, *use['notices']) == 0


@SHIP
def test_where_the_ordinary_decision_refuses_on_the_notice_the_settlement_admits_and_says_so_once(
        refresh, monkeypatch):  # noqa: F811
    from quarterdeck import handoff_refresh
    calls, passes = stand_in_proof(monkeypatch, [True]), decisions(monkeypatch, ordinary_refuses=claude_restart.REFUSAL)
    answer, use, staged, status, confirmed, notices = counted(refresh, monkeypatch)
    assert answer.startswith('quill started fresh'), answer
    assert answer.splitlines()[0] == handoff_refresh.started_line('quill', refresh.order.id)  # cli.py reads it whole
    assert use['phase'] != 'refused' and len(staged) == 1 and len(calls) >= 2  # the first check and the final one
    assert passes.count(True) >= 2, 'the first check and the final admission each decide again on the settlement'
    assert words(answer) == 1 and words(use['notices'][-1]) == 1
    assert words(*notices) == 1  # the desk's after-start notice alone; its before-start notice says nothing of it
    assert words(*use['notices'][:-1]) == 0


@SHIP
def test_without_the_settlement_the_ordinary_refusal_stands(refresh, monkeypatch):  # noqa: F811
    from quarterdeck import handoff_refresh
    calls = stand_in_proof(monkeypatch, [False])
    passes = decisions(monkeypatch, ordinary_refuses=claude_restart.REFUSAL)
    answer, uses = counted_refused(refresh, monkeypatch)
    assert not answer.startswith('quill started fresh') and uses == [], answer
    assert claude_restart.REFUSAL in answer and handoff_refresh.NO_SETTLEMENT not in answer, 'the ordinary refusal'
    assert calls and True in passes and words(answer) == 0, 'decided again, the settlement read and not proved'


@SHIP
@pytest.mark.parametrize('refused', ['a delivery to it is in progress',  # an unrelated refusal that clears on reread
                                     f'its last turn is not proved complete: {STOPPED_RESUME}'])  # not the fixed form
def test_any_other_refusal_stands_and_the_settlement_is_never_read(refresh, monkeypatch, refused):  # noqa: F811
    calls, passes = stand_in_proof(monkeypatch, [True]), decisions(monkeypatch, ordinary_refuses=refused)
    answer, uses = counted_refused(refresh, monkeypatch)
    assert not answer.startswith('quill started fresh') and uses == [] and refused in answer, answer
    assert calls == [] and passes and True not in passes, 'never decided again on the settlement'
    assert words(answer) == 0


@SHIP
def test_a_reading_changed_since_the_ordinary_refusal_keeps_that_refusal(refresh, monkeypatch):  # noqa: F811
    calls = stand_in_proof(monkeypatch, [True])
    passes = decisions(monkeypatch, ordinary_refuses=claude_restart.REFUSAL, between=lambda: append(
        SimpleNamespace(record=refresh.record), forms.row('system', 40, forms.NEW, subtype='turn_duration')))
    answer, uses = counted_refused(refresh, monkeypatch)
    assert not answer.startswith('quill started fresh') and uses == [] and claude_restart.REFUSAL in answer, answer
    assert calls == [] and True in passes, 'the settled pass stopped at the changed record, before any settlement'
    assert words(answer) == 0


@SHIP
def test_a_final_recheck_the_settlement_fails_starts_nothing_and_says_nothing(refresh, monkeypatch):  # noqa: F811
    verdicts = [True]
    stand_in_proof(monkeypatch, verdicts)
    decisions(monkeypatch, ordinary_refuses=claude_restart.REFUSAL)
    answer, use, staged, _, _, notices = counted(refresh, monkeypatch, before_recheck=lambda: verdicts.append(False))
    assert not answer.startswith('quill started fresh') and not staged, answer
    assert words(answer, *notices, *use['notices']) == 0


# -- the two passes of handoff_refresh.check itself: the existing decision unchanged ----------------------------------

NOTICE_READING = dict(launch=('%1', 1, 'synthetic-at'), record='synthetic-record', identity=(1, 2, 3, 4),
                      queue_error=STOPPED_RESUME)


@pytest.mark.parametrize(('route', 'ordinary', 'reading', 'settled', 'expected'), [
    ('automatic', None, NOTICE_READING, 'unused', (('ordinary pass',), 'ordinary')),
    ('automatic', claude_restart.REFUSAL, NOTICE_READING, None, (('ordinary pass', 'settled pass'), 'ordinary')),
    ('automatic', claude_restart.REFUSAL, NOTICE_READING, 'admits', (('ordinary pass', 'settled pass'), 'settled')),
    ('automatic', f'synthetic ordinary refusal. The native fallback refused because {claude_restart.REFUSAL}',
     NOTICE_READING, 'admits', (('ordinary pass', 'settled pass'), 'settled')),
    ('automatic', 'a delivery to it is in progress', NOTICE_READING, 'admits', (('ordinary pass',), 'ordinary')),
    ('automatic', claude_restart.REFUSAL, {**NOTICE_READING, 'queue_error': 'unknown queue operation'}, 'admits',
     (('ordinary pass',), 'ordinary')),
    ('requested', claude_restart.REFUSAL, NOTICE_READING, 'admits', (('ordinary pass',), 'ordinary')),
])
def test_check_decides_again_only_after_a_refusal_on_exactly_the_notice(monkeypatch, route, ordinary, reading,
                                                                        settled, expected):
    from quarterdeck import handoff_refresh
    passes, evidence, sink = [], [], []

    def decide(service, seat, order_id, store, *, evidence, settle_notice=None, settled=None, observed=None,
               **options):
        name = 'settled pass' if settle_notice is not None else 'ordinary pass'
        passes.append(name)
        evidence.append(name)
        if settle_notice is not None:
            assert settle_notice == reading and settled is sink, 'the ordinary reading, and the one settlement sink'
            return ('synthetic handoff', None) if verdict == 'admits' else (None, handoff_refresh.NO_SETTLEMENT)
        assert settled is None
        observed.update(reading)
        return ('synthetic handoff', None) if ordinary is None else (None, ordinary)

    verdict = settled
    monkeypatch.setattr(handoff_refresh, '_check', decide)
    monkeypatch.setattr(handoff_refresh, 'records', lambda runtime: [])
    seat = SimpleNamespace(name='quill', harness=SimpleNamespace(name='claude'))
    found, why = handoff_refresh.check(SimpleNamespace(runtime='synthetic-runtime'), seat, 'synthetic-order', None,
                                       evidence=evidence, automatic=True, settled=sink,
                                       requested='synthetic-request' if route == 'requested' else None)
    assert tuple(passes) == expected[0]
    if expected[1] == 'settled':
        assert (found, why) == ('synthetic handoff', None) and evidence == ['settled pass']
    else:
        assert why == ordinary and evidence == ['ordinary pass'], 'the ordinary decision and its evidence stand'


def test_the_notice_refusal_is_the_counted_decisions_own_fixed_form():
    import inspect
    source = inspect.getsource(claude.ClaudeHarness.refresh_handoff_turn)
    assert "reason = 'its tools are open or cannot all be read'" in source
    assert "return (f'{reason}: {state.queue_error}' if state.queue_error else reason), ()" in source
    assert claude_restart.REFUSAL == f'its tools are open or cannot all be read: {STOPPED_RESUME}'
    assert claude_restart.notice_refusal(claude_restart.REFUSAL)
    assert claude_restart.notice_refusal(f'{claude_restart.REFUSAL}. The native fallback gave the same reason')
    assert claude_restart.notice_refusal(f'x. The native fallback refused because {claude_restart.REFUSAL}')
    for other in ('its tools are open or cannot all be read', f'{claude_restart.REFUSAL} and more',
                  'its tools are open or cannot all be read: unknown queue operation', STOPPED_RESUME):
        assert not claude_restart.notice_refusal(other)


# -- end to end: the queued selection through its final recheck -----------------------------------------------------
# Service.select on the ordinary stand-in service (test_idle_proof_ordinary.service_case), its seat's failover_to
# following Seat.failover_to's own order: with recheck, one ready() under the transition and one at the last step
# before retirement (_final_down_binding); without, one ready().

def selection(tmp_path, monkeypatch, answers):
    from .test_idle_proof_ordinary import completed, service_case
    service, seat, moved = service_case(tmp_path, monkeypatch, completed())
    reported, rechecks, found = [], [], claude_restart.Settlement(frozenset({(0, CALL)}), (), (), forms.AT, 1)
    service.store = SimpleNamespace(new=lambda kind, sender, to, body, **_: reported.append(body))

    def ready():
        answer = answers[min(ready.calls, len(answers) - 1)]
        ready.calls += 1
        ready.settled = found if answer == 'settled' else None
        return found if answer == 'settled' else answer == 'plain'
    ready.calls, ready.settled = 0, None

    def failover_to(pool, ready=None, recheck=False):
        rechecks.append(recheck)
        if ready is not None and not ready():
            return None
        if recheck and not ready():  # Seat._final_down_binding: _MoveChanged
            return None
        moved.append(pool)
        return 'synthetic move proof'

    seat.failover_to = failover_to
    return service.select(seat, 'pool-oak', ready=ready), reported, rechecks, moved


def test_a_settled_selection_asks_the_final_recheck_and_says_so_once(tmp_path, monkeypatch):
    answer, reported, rechecks, moved = selection(tmp_path, monkeypatch, ['settled'])
    assert moved == ['pool-oak'] and rechecks == [True]
    assert words(answer) == 1 and words(*reported) == 1
    assert answer.splitlines()[0].startswith('seat-fern moved to pool-oak from pool-willow')


def test_a_failed_final_recheck_moves_nothing_and_says_nothing(tmp_path, monkeypatch):
    answer, reported, rechecks, moved = selection(tmp_path, monkeypatch, ['settled', 'settled', 'held'])
    assert answer is None and moved == [] and rechecks == [True] and reported == []


def test_a_final_admission_without_the_settlement_carries_no_words(tmp_path, monkeypatch):
    answer, reported, rechecks, moved = selection(tmp_path, monkeypatch, ['settled', 'settled', 'plain'])
    assert moved == ['pool-oak'] and words(answer, *reported) == 0


def test_an_ordinary_selection_is_unchanged(tmp_path, monkeypatch):
    answer, reported, rechecks, moved = selection(tmp_path, monkeypatch, ['plain'])
    assert moved == ['pool-oak'] and rechecks == [False] and words(answer, *reported) == 0


# -- the move's report, beside the landed crossing proof (subscription_choice.Move.apply) ---------------------------

def move_report(monkeypatch, *, mode, crossing_notice=None, settled=True, proof='synthetic move proof'):
    from contextlib import nullcontext
    from functools import partial

    from quarterdeck import relaunch_intent, subscription_choice
    from quarterdeck.service import Service

    told = []
    stand_in = SimpleNamespace(report_pool_move=lambda seat, notice: told.append(notice), log=lambda *a, **k: None)
    service = SimpleNamespace(_report_failover=partial(Service._report_failover, stand_in))
    seat = SimpleNamespace(name='quill', failover_to=lambda pool, **_: proof)
    move = subscription_choice.Move(
        service, seat, subscription_choice.Choice('pool-oak', 'its week ends first'),
        SimpleNamespace(pool='pool-willow'), mode=mode,
        crossing_proof=None if crossing_notice is None else SimpleNamespace(notice=crossing_notice),
        settled=claude_restart.Settlement(frozenset({(0, CALL)}), (), (), forms.AT, 1) if settled else None)
    monkeypatch.setattr(subscription_choice.Move, 'ready', lambda self: True)  # its final admission, as admitted
    monkeypatch.setattr(subscription_choice.Move, 'crossing', property(lambda self: False))
    monkeypatch.setattr(relaunch_intent, 'section', lambda *a, **k: nullcontext())
    move.apply()
    return told


def test_the_crossing_notice_and_the_settlement_words_both_stand_once(monkeypatch):
    told = move_report(monkeypatch, mode='limit', crossing_notice='synthetic crossing notice')
    assert told == ['moved to pool pool-oak from pool-willow: synthetic crossing notice; '
                    'the notice settled by the restart proof']
    assert told[0].count('synthetic crossing notice') == 1 and words(*told) == 1


@pytest.mark.parametrize(('mode', 'crossing', 'settled', 'expected'), [
    ('weekly', None, True, 'moved to pool pool-oak from pool-willow: its week ends first; '
                           'the notice settled by the restart proof'),
    ('weekly', None, False, 'moved to pool pool-oak from pool-willow: its week ends first'),
    ('limit', None, True, 'moved to pool pool-oak from pool-willow at its wall; '
                          'the notice settled by the restart proof'),
    ('limit', 'synthetic crossing notice', False, 'moved to pool pool-oak from pool-willow: synthetic crossing notice'),
])
def test_each_notice_stands_alone_where_only_it_applies(monkeypatch, mode, crossing, settled, expected):
    assert move_report(monkeypatch, mode=mode, crossing_notice=crossing, settled=settled) == [expected]


def test_a_refused_move_reports_neither(monkeypatch):
    assert move_report(monkeypatch, mode='limit', crossing_notice='synthetic crossing notice', proof=None) == []


# -- the landed limit refusal beside the settlement (subscription_choice.Move.ready) -------------------------------
# A move admitted on the provider's limit refusal proves that same exception again at every admission: the turn the
# refusal ended still reads open (the 'turn-open' hold). A later reading that would admit by the settlement instead
# (no hold, the settled state idle) is not that exception, so the refusal move fails; the same reading admits a move
# that carries no refusal. Every other input of the admission stands in as admitting.

def refusal_move(monkeypatch, *, refusal, reading, wall=(None, 'synthetic refusal')):
    from quarterdeck import compaction, door, handoff_refresh, limit_dialog, relaunch_intent, subscription_choice
    from quarterdeck.harness import base

    idle_state = SimpleNamespace(open_tool=None, active_tools=(), pending_tools=())
    launch = SimpleNamespace(pool='pool-willow')
    seat = SimpleNamespace(name='quill', ship=SimpleNamespace(runtime='synthetic-runtime'), is_up=True,
                           pool=SimpleNamespace(name='pool-willow'), launched=lambda: launch,
                           record=lambda: 'synthetic-record', harness=SimpleNamespace(state=lambda record: idle_state))
    service = SimpleNamespace(resumes_on=lambda seat, pool: True, _wall_move_reading=lambda seat: wall)
    reached = []
    for module, attribute, value in [
            (relaunch_intent, 'held', lambda seat: False),
            (handoff_refresh, 'lifecycle_hold', lambda seat, acting=None: None),
            (handoff_refresh, 'open_caller_request', lambda runtime, name: None),
            (compaction, 'refresh_hold', lambda seat: None),
            (base, 'record_fingerprint', lambda record: 'synthetic-stamp'),
            (idle, 'move_reading', lambda seat: reading(idle_state)),
            (idle, 'check', lambda state: None),
            (idle, 'at_rest', lambda screen: True),
            (limit_dialog, 'delivery_hold_reason', lambda service, seat, launch: None),
            (door, 'Door', lambda seat: SimpleNamespace(screen=lambda: SimpleNamespace(quota=None))),
            (subscription_choice.Move, 'crossing', property(lambda self: False)),
            (subscription_choice.Move, 'destination', lambda self: reached.append('destination') or True)]:
        monkeypatch.setattr(module, attribute, value)
    move = subscription_choice.Move(service, seat, subscription_choice.Choice('pool-oak', 'its wall'), launch,
                                    mode='limit', refusal=refusal)
    return move, move.ready(), reached


def settled_reading(state):
    settlement = claude_restart.Settlement(frozenset({(0, CALL)}), (), (), forms.AT, 1)
    return SimpleNamespace(hold=None, settled=settlement, state=state, witness='synthetic witness')


def refused_reading(state):
    return SimpleNamespace(hold=idle.Hold('turn-open', 'turn open: synthetic'), settled=None, state=state,
                           witness='synthetic witness')


def test_a_refusal_move_fails_where_a_later_reading_would_admit_by_settlement(monkeypatch):
    move, admitted, reached = refusal_move(monkeypatch, refusal='synthetic refusal', reading=settled_reading)
    assert admitted is False and reached == [], 'refused at the refusal recheck, before any later check'
    assert move.settled is None and move.evidence is None


def test_the_same_settled_reading_admits_a_move_without_a_refusal(monkeypatch):
    move, admitted, reached = refusal_move(monkeypatch, refusal=None, reading=settled_reading)
    assert admitted is True and reached == ['destination']
    assert move.settled is not None and move.evidence[-1] == frozenset({(0, CALL)})


@pytest.mark.parametrize(('wall', 'expected'), [((None, 'synthetic refusal'), True), ((None, None), False)])
def test_the_refusal_still_admits_only_on_its_own_exception(monkeypatch, wall, expected):
    move, admitted, _ = refusal_move(monkeypatch, refusal='synthetic refusal', reading=refused_reading, wall=wall)
    assert admitted is expected and move.settled is None
    if expected:
        assert move.evidence[-1] is None, 'a refusal move carries no settlement'
