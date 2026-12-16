"""A person's seat at a spent subscription moves past the program's background notices, keeping its conversation, only
where each is proved: history wholly before the launch's proved physical prefix, or a current item with its own
native link (BACKGROUND_NOTICES). Every possible input of the person holds, by name: queued typing, an enqueue with no
text, an unbound Remote Control input, typing after the last proved turn end, and a box that is not empty. With no
proved prefix everything is current, and the move holds, naming why. Its notice names fixed kinds and counts alone.

Each measured family is read by the production reader from generated records of its 2.1.331 form, and decided by the
production wall reading: the ended launch's stopped notices (twice over, which closed history does not pass), a Bash
relaunch broken before its stopped carrier, a watch completion left absorbed at its turn's end, and the task queue's
held forms (enqueue-unproved, intervening-turn, recorded-carrier-unmatched). A popAll naming no queued item
(queue-disposition-unproved) is a possible input of the person and holds by name wherever it lies. In the measured forms
no current item passes: each task a current notice names carries other evidence beside its held notice. The seat, its
screen, the wall, the teardown record and the prefix proof are stand-ins; the prefix proof alone is set by each test, as
the launch's companion would give it. No record of any seat, and no process, is read.
"""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import launch_teardown, process_tree, service, trusted_files
from quarterdeck.harness import claude

from tests.contract import test_claude_2331_background as base_forms
from tests.contract import test_claude_monitor_callback as callback_forms
from tests.contract import test_claude_own_watch as forms
from tests.contract import test_claude_remaining_task_notices as cause_forms
from tests.contract import test_claude_2331_compact_bash_restoration as restoration
from tests.contract import test_claude_enqueue_hold_expiry as hold_forms
from tests.contract.test_claude_331_bash_resume import before_restart, resume_rows
from tests.contract.test_claude_spent_turn_move import TYPED_BOX, stopped_history, walled  # noqa: F401 (the fixture)
from tests.contract.test_claude_watch_resume_binding import append, launch
from tests.unit.test_idle_second_witness import NOTHING, case, text  # noqa: F401 (the case fixture)
from tests.unit.test_spent_only_walls import terminal_refusal_rows

UNBOUND_EVENT = 'event_00000000-0000-4000-8000-0000000000f1'
NOTICE = ('moved to pool pool-oak from synthetic at its wall; background notices that may not reach the new process, '
          'kept in the old conversation: ')
HELD = 'background notices held: '
QUEUE_FORMS = ('enqueue-unproved', 'intervening-turn', 'recorded-carrier-unmatched')
ALL = 10_000  # a proved prefix past every row of the generated record


# -- the generated families ---------------------------------------------------------------------------------------

def two_stops(tmp_path):
    """The ended launch's stopped notice of its shell, and a second one: closed history cannot pass them."""
    path, current = stopped_history(tmp_path)
    again = forms.resume_notice()
    again.update(uuid='synthetic-second', promptId='synthetic-second-prompt', timestamp=forms.stamp(6.5))
    append(path, again)
    return path, dict(at=current.at, pid=current.pid)


def relaunch(tmp_path):
    """A crew restart's ordinary Bash exit, broken before its stopped carrier, then a closed turn of the new launch."""
    path = forms.record(tmp_path, before_restart() + resume_rows()[:1]
                        + [forms.row('system', 5.5, forms.NEW, subtype='synthetic-interruption')] + closing_own(8))
    launch(path, -1)
    current = launch(path, 7, resume=True)
    return path, dict(at=current.at, pid=current.pid)


def completion(tmp_path):
    """The seat's own watch completion absorbed into its turn, and that turn's end before its proof."""
    rows = forms.started_watch()[:-1] + forms.immediate()[:1] + [forms.row('system', 6, forms.NEW,
                                                                            subtype='turn_duration', uuid='end-c')]
    path = forms.record(tmp_path, rows)
    launch(path, -1)
    current = launch(path, 20, resume=True)
    return path, dict(at=current.at, pid=current.pid)


def closing_own(second):
    """A typed turn of the new launch, ended (the own-watch forms' session and time)."""
    first = forms.typed(second, 'prompt-close', 'Synthetic closing turn.')
    first['uuid'] = 'close-input'
    reply = forms.row('assistant', second + 0.5, forms.NEW, uuid='close-reply', parentUuid='close-input',
                      message=dict(role='assistant', model='synthetic-model', stop_reason='end_turn',
                                   content=[dict(type='text', text='Synthetic reply.')]))
    return [first, reply, forms.row('system', second + 1, forms.NEW, subtype='turn_duration', uuid='close-end')]


def closing_queue(second):
    """The same closing turn in the queue forms' own session and time."""
    first = base_forms.row('user', second, uuid='close-input', promptId='prompt-close', turnPromptId='prompt-close',
                           origin=dict(kind='human'), promptSource='typed', turnOrigin='human',
                           message=dict(role='user', content='Synthetic closing turn.'))
    reply = base_forms.row('assistant', second + 0.5, uuid='close-reply', parentUuid='close-input',
                           message=dict(role='assistant', model='synthetic-model', stop_reason='end_turn',
                                        content=[dict(type='text', text='Synthetic reply.')]))
    return [first, reply, base_forms.native_end(second + 1, 'close-end', 'close-reply')]


def queue_form(tmp_path, form):
    """One measured task-queue hold, every row of it in the launch before this one, then a closed turn of this one;
    qd's teardown record of that launch, as launch_teardown writes it."""
    path = callback_forms.seat_record(tmp_path, cause_forms.held_rows(form) + closing_queue(90))
    callback_forms.launch(path, -1, 100)
    trusted = trusted_files.folder(path.parents[5], 'quill')
    assert launch_teardown.record(trusted, SimpleNamespace(at=callback_forms.stamp(-1), pid=52344, start='4242'))
    return path, dict(at=callback_forms.stamp(100), pid=52345, teardown=None)


def slug_absorbed(tmp_path, *, closed=True, slug=True, later=()):
    """The measured absorbed Bash completion (a thinking-start turn, its removal and its queued_command attachment),
    its attachment carrying the measured slug that the queue's absorption does not read and the ledger does: the
    notice is held (absorbed-carrier-unproved, never discharged), its slot natively linked, and its own task left
    unknown by the held notice and by the notice's own unmeasured evidence. CLOSED: the turn ends dated; otherwise the
    provider's limit refusal ends the turn on the attachment, the last row of its chain.
    One launch, before every row."""
    start, sequence, tail = base_forms.absorbed_bash_transcript()
    if slug:
        sequence[-1]['slug'] = 'synthetic-slug'
    if closed:
        rows = start + sequence + tail
    else:
        refusal = terminal_refusal_rows(at=base_forms.AT + timedelta(seconds=10), session=base_forms.SESSION)[-1]
        refusal.update(parentUuid=sequence[-1]['uuid'], version=base_forms.VERSION, uuid='synthetic-refusal')
        rows = start + sequence + [refusal]
    path = callback_forms.seat_record(tmp_path, rows + list(later))
    callback_forms.launch(path, -1)
    return path, dict(at=callback_forms.stamp(-1), pid=52345)


FAMILIES = {'stopped': two_stops, 'relaunch': relaunch, 'completion': completion,
            **{form: (lambda tmp_path, form=form: queue_form(tmp_path, form)) for form in QUEUE_FORMS}}


def texts(path):
    """Every string a row of the record carries in its message: none may reach a notice."""
    found = set()
    for line in path.read_text().splitlines():
        message = json.loads(line).get('message')
        content = message.get('content') if isinstance(message, dict) else None
        if isinstance(content, str) and content.strip():
            found.add(content)
        for block in content if isinstance(content, list) else ():
            for value in block.values() if isinstance(block, dict) else ():
                if isinstance(value, str) and len(value) > 12:
                    found.add(value)
    return found


def prefix(monkeypatch, *rows):
    answers = iter(rows)
    monkeypatch.setattr(service.Service, '_proved_prefix_rows', staticmethod(lambda *args: next(answers, rows[-1])))


def seated(walled, path, launch_fields, **options):
    fields = {key: value for key, value in launch_fields.items() if key in ('at', 'pid', 'teardown')}
    return walled(path, human=options.pop('human', True), **fields, **options)


# -- the reader ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('family', sorted(FAMILIES))
def test_the_reader_places_every_item_of_each_measured_family(tmp_path, family):
    path, _ = FAMILIES[family](tmp_path)
    proof = claude.ClaudeHarness().background_notice_turn(path)
    assert proof is not None, claude.ClaudeHarness().background_notice_blocker(path)
    assert proof.items and all(item.lines and all(type(line) is int and line > 0 for line in item.lines)
                               for item in proof.items if not item.open)
    assert not any(item.proved for item in proof.items if item.kind in ('stopped', 'relaunch', 'completion'))
    assert all(isinstance(task, claude.BackgroundTask) and task.phase in ('pending', 'unknown') for task in proof.tasks)


@pytest.mark.parametrize('form', ['queued-typing', 'missing-text', 'unbound-remote'])
def test_the_reader_names_what_holds_beside_a_possible_input(tmp_path, form):
    path, _ = two_stops(tmp_path)
    append(path, {'queued-typing': lambda: forms.queue('enqueue', 7, content='a typed line'),
                  'missing-text': lambda: forms.queue('enqueue', 7),
                  'unbound-remote': lambda: forms.plain_repeat(UNBOUND_EVENT)}[form]())
    harness = claude.ClaudeHarness()
    assert harness.background_notice_turn(path) is None
    assert harness.background_notice_blocker(path) in claude.BACKGROUND_BLOCKERS


# -- the wall decision: each family wholly before the prefix moves; current without its own link holds -------------

@pytest.mark.parametrize('family', sorted(FAMILIES))
def test_each_family_wholly_before_the_proved_prefix_moves_naming_only_kinds_and_counts(walled, tmp_path,
                                                                                      monkeypatch, family):
    path, launch_fields = FAMILIES[family](tmp_path)
    move = seated(walled, path, launch_fields)
    prefix(monkeypatch, ALL)
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    posts = []
    move.svc.store = SimpleNamespace(new=lambda *args: posts.append(args))
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is None and allowance.startswith(f'{service.BACKGROUND_NOTICES}: '), hold
    assert all(part.startswith('prior ') for part in allowance.removeprefix(f'{service.BACKGROUND_NOTICES}: ')
               .split(', ')), 'everything lies before the proved prefix'
    move.svc.failover()
    assert move.moves == ['pool-oak'] and move.readies == ['pool-oak'], 'proved again at its last boundary'
    notice = posts[-1][3]
    assert notice.startswith(NOTICE + allowance.removeprefix(f'{service.BACKGROUND_NOTICES}: '))
    assert not any(value in notice for value in texts(path)), 'no text of the record reaches the notice'


@pytest.mark.parametrize('family', sorted(FAMILIES))
def test_each_family_current_without_its_own_native_link_holds_by_name(walled, tmp_path, monkeypatch, family):
    path, launch_fields = FAMILIES[family](tmp_path)
    move = seated(walled, path, launch_fields)
    prefix(monkeypatch, 0)  # no proved prefix: every item is current
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert allowance is None and HELD in hold.reason, hold
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


@pytest.mark.parametrize('form', ['queued-typing', 'missing-text', 'unbound-remote', 'typing-after-the-last-end',
                                  'box-not-empty', 'crew'])
def test_every_possible_input_holds_even_wholly_before_the_prefix(walled, tmp_path, monkeypatch, form):
    path, launch_fields = two_stops(tmp_path)
    later = {'queued-typing': lambda: forms.queue('enqueue', 7, content='a typed line'),
             'missing-text': lambda: forms.queue('enqueue', 7),
             'unbound-remote': lambda: forms.plain_repeat(UNBOUND_EVENT),
             'typing-after-the-last-end': lambda: forms.typed(7, 'prompt-late', 'Synthetic late typing.')}.get(form)
    if later is not None:
        append(path, later())
    move = seated(walled, path, launch_fields, human=form != 'crew',
                  shown=text(NOTHING, box=TYPED_BOX) if form == 'box-not-empty' else text(NOTHING))
    prefix(monkeypatch, ALL)
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is not None and allowance is None
    assert (HELD in hold.reason) is (form != 'crew'), 'a person\'s seat names what holds; a crew seat as before'
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


def test_a_current_task_needs_the_final_boundary_process_proof(walled, tmp_path, monkeypatch):
    path, launch_fields = completion(tmp_path)
    move = seated(walled, path, launch_fields)
    prefix(monkeypatch, 1)  # the prefix ends before the watch's call: its registration is current
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: False)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert allowance is None and HELD in hold.reason


# -- the last boundary -------------------------------------------------------------------------------------------

def test_the_last_boundary_reads_the_partition_again(walled, tmp_path, monkeypatch):
    path, launch_fields = two_stops(tmp_path)
    move = seated(walled, path, launch_fields)
    prefix(monkeypatch, ALL, 0)  # the prefix proof fails between the decision and the boundary
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is None and allowance is not None
    service.Service._move_at_break(move.svc, move.seat, 'pool-oak', allowance=allowance)
    assert move.readies == ['pool-oak'] and move.moves == []


def test_the_last_boundary_reads_the_box_again(walled, tmp_path, monkeypatch):
    path, launch_fields = two_stops(tmp_path)
    move = seated(walled, path, launch_fields)
    prefix(monkeypatch, ALL)
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is None and allowance is not None
    move.made.shown = text(NOTHING, box=TYPED_BOX)  # typing arrives between the decision and the boundary
    service.Service._move_at_break(move.svc, move.seat, 'pool-oak', allowance=allowance)
    assert move.readies == ['pool-oak'] and move.moves == []


def test_the_closed_history_shape_keeps_its_own_allowance(walled, tmp_path, monkeypatch):
    path, current = stopped_history(tmp_path)
    move = walled(path, human=True, at=current.at, pid=current.pid)
    prefix(monkeypatch, ALL)
    assert service.Service._wall_move_reading(move.svc, move.seat) == (None, service.CLOSED_HISTORY)


# -- the real reader to the real wall decision: a current item proved by its own native link, closed and open ------

def current(monkeypatch, sole=True):
    prefix(monkeypatch, 1)  # a proved prefix of the first row alone: the notice and its task are this launch's
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: sole)


OTHER_EVIDENCE = f'{HELD}a task invalidated by other evidence'


def slug_task_errors(path):
    return sorted(claude._Reader(path).background.tasks[base_forms.SHELL_CALL].evidence_errors)


def test_a_closed_turns_absorbed_notice_is_placed_and_linked_but_holds_on_its_tasks_other_evidence(walled, tmp_path,
                                                                                                  monkeypatch):
    path, launch_fields = slug_absorbed(tmp_path)
    proof = claude.ClaudeHarness().background_notice_turn(path)
    assert proof is not None and proof.reason == 'task notification queue unresolved', 'the queue\'s own reading'
    assert [(item.kind, item.proved, item.open) for item in proof.items] == [('held', True, False)]
    assert all(type(line) is int and line > 1 for line in proof.items[0].lines), 'every row of it placed, past row 1'
    assert [(task.phase, task.held_only) for task in proof.tasks] == [('unknown', False)]
    assert slug_task_errors(path) == ['held-task-notification', 'unmeasured-or-conflicting-task-notification']
    move = seated(walled, path, launch_fields)
    current(monkeypatch)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert allowance is None and hold.dimension == 'queue-unknown' and hold.reason.endswith(OTHER_EVIDENCE), hold
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


def test_an_open_turn_takes_the_wall_only_refusal_candidate_but_holds_on_its_tasks_other_evidence(walled, tmp_path,
                                                                                                 monkeypatch):
    path, launch_fields = slug_absorbed(tmp_path, closed=False)
    harness = claude.ClaudeHarness()
    assert harness.limit_refused_turn(path) is None, 'the ordinary checked mark is unchanged: background work holds it'
    assert harness.wall_limit_refused_turn(path) is not None, harness.background_notice_blocker(path)
    proof = harness.background_notice_turn(path)
    assert [(item.kind, item.proved, item.open) for item in proof.items] == [('held', True, False)]
    assert [(task.phase, task.held_only) for task in proof.tasks] == [('unknown', False)]
    assert slug_task_errors(path) == ['held-task-notification', 'unmeasured-or-conflicting-task-notification']
    move = seated(walled, path, launch_fields)
    current(monkeypatch)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert allowance is None and hold.dimension == 'turn-open' and hold.reason.endswith(OTHER_EVIDENCE), hold
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


@pytest.mark.parametrize('turn', ['closed', 'open'])
@pytest.mark.parametrize('control', ['live-processes', 'no-proved-prefix', 'typed-after', 'box-not-empty'])
def test_the_native_link_positive_holds_on_every_other_doubt(walled, tmp_path, monkeypatch, turn, control):
    later = [base_forms.row('user', 12, uuid='late-typed', promptId='late-prompt', turnPromptId='late-prompt',
                            origin=dict(kind='human'), promptSource='typed', turnOrigin='human',
                            message=dict(role='user', content='Synthetic late typing.'))] \
        if control == 'typed-after' else []
    path, launch_fields = slug_absorbed(tmp_path, closed=turn == 'closed', later=later)
    move = seated(walled, path, launch_fields,
                  shown=text(NOTHING, box=TYPED_BOX) if control == 'box-not-empty' else text(NOTHING))
    current(monkeypatch, sole=control != 'live-processes')
    if control == 'no-proved-prefix':
        prefix(monkeypatch, 0)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert hold is not None and allowance is None
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


def test_a_popall_naming_no_queued_item_holds_by_name_even_wholly_before_the_prefix(walled, tmp_path, monkeypatch):
    """Which queued input a popAll returned to the draft is unknown: a possible input of the person, which holds
    wherever it lies, the proved prefix past every row included."""
    path, launch_fields = queue_form(tmp_path, 'queue-disposition-unproved')
    harness = claude.ClaudeHarness()
    assert harness.background_notice_turn(path) is None
    assert harness.background_notice_blocker(path) == 'an unknown queue operation'
    move = seated(walled, path, launch_fields)
    prefix(monkeypatch, ALL)
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert allowance is None and hold.dimension == 'queue-unknown'
    assert hold.reason.endswith(f'{HELD}an unknown queue operation'), hold
    move.svc.failover()
    assert move.moves == [] and move.fresh == []


def test_without_the_slug_the_reader_settles_the_notice_and_the_seat_moves_as_ever(walled, tmp_path, monkeypatch):
    path, launch_fields = slug_absorbed(tmp_path, slug=False)
    assert claude.ClaudeHarness().background_notice_turn(path) is None
    move = seated(walled, path, launch_fields)
    current(monkeypatch)
    assert service.Service._wall_move_reading(move.svc, move.seat) == (None, None)


# -- what a native link cannot carry: other evidence about its task, an unplaced row, an uncounted repeat ---------

def test_a_task_invalidated_by_other_evidence_keeps_its_discharged_notice_from_passing(walled, tmp_path, monkeypatch):
    status = base_forms.row('attachment', 9, attachment=dict(type='task_status', taskId=base_forms.SHELL,
                                                            status='completed', taskType='local_bash'))
    path, launch_fields = slug_absorbed(tmp_path, later=[status])
    task = claude._Reader(path).background.tasks[base_forms.SHELL_CALL]
    assert {'held-task-notification', 'unmeasured-or-conflicting-task-status'} <= set(task.evidence_errors)
    assert claude.ClaudeHarness().background_notice_turn(path) is None
    move = seated(walled, path, launch_fields)
    current(monkeypatch)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert allowance is None and hold is not None


def test_a_repeated_opener_uuid_leaves_the_notice_unplaced_and_unproved(walled, tmp_path, monkeypatch):
    repeat = base_forms.row('system', 9, subtype='synthetic', uuid='synthetic-attachment')
    path, launch_fields = slug_absorbed(tmp_path, later=[repeat])
    proof = claude.ClaudeHarness().background_notice_turn(path)
    assert [(item.kind, item.lines, item.proved) for item in proof.items] == [('held', None, False)]
    move = seated(walled, path, launch_fields)
    current(monkeypatch)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    assert allowance is None and hold.reason.endswith(f'{HELD}a current held item without its own native link'), hold


def test_the_measured_exact_dequeue_and_carrier_holds_before_any_link_on_unknown_tool_rows(tmp_path):
    """The measured restoration whose status the reader cannot take: the task is invalid by its own evidence, so its
    later notice, dequeued at the exact head with its one recorded carrier, is held as an unproved owner; the reading's
    tool rows are unknown besides, so the wall reader names that and judges no link: in the measured forms a
    registered, exactly linked dequeued notice is held only so, which is why no such current positive can pass."""
    record = restoration.saved(tmp_path, restoration.variant('nonempty-delta'), restoration.LAUNCHES)
    harness = claude.ClaudeHarness()
    assert harness.background_notice_turn(record) is None
    assert harness.background_notice_blocker(record) == 'unknown tool rows'
    tasks = claude._Reader(record).background.tasks.values()
    assert [sorted(task.evidence_errors) for task in tasks if task.phase == 'unknown'] == [
        ['held-task-notification', 'unmeasured-or-conflicting-task-status']]


def carrier_twice(tmp_path):
    """A recorded notice carrier with no enqueue of its own, filed by its text, and the same carrier again later: one
    ordinary hold (the first row), two raises."""
    start, rows = hold_forms.dequeued()
    carrier = rows[2]
    again = dict(carrier, uuid='synthetic-second-carrier', parentUuid='synthetic-callback-end',
                 timestamp=base_forms.row('user', 8.02)['timestamp'])
    reply = hold_forms.reply(9, 'synthetic-second-reply', again['uuid'])
    written = start + rows[2:] + [again, reply, base_forms.native_end(10, 'synthetic-second-end', reply['uuid'])]
    path = callback_forms.seat_record(tmp_path, written)
    callback_forms.launch(path, -1, 100)
    return path, dict(at=callback_forms.stamp(100), pid=52345), written.index(again)


@pytest.mark.parametrize('boundary', ['before-the-repeat', 'past-both'])
def test_each_raise_of_one_hold_is_placed_on_its_own(walled, tmp_path, monkeypatch, boundary):
    path, launch_fields, repeat = carrier_twice(tmp_path)
    move = seated(walled, path, launch_fields)
    prefix(monkeypatch, repeat if boundary == 'before-the-repeat' else ALL)  # line `repeat` is the row before it
    monkeypatch.setattr(process_tree, 'sole_watch', lambda seat, launched: True)
    hold, allowance = service.Service._wall_move_reading(move.svc, move.seat)
    if boundary == 'before-the-repeat':
        assert allowance is None and hold.reason.endswith(HELD + 'a current held item without its own native link')
    else:
        assert hold is None and allowance.startswith(f'{service.BACKGROUND_NOTICES}: prior held')


def test_the_raising_enqueue_is_its_own_item_whatever_became_of_the_held_slot(tmp_path):
    start, rows = hold_forms.dequeued()
    second = base_forms.queue(5.005, 'enqueue', content=base_forms.notice_text('bash', task='synthetic-task-b',
                                                                              call='synthetic-call-b'))
    written = start + rows[:1] + [second] + rows[1:]
    path = callback_forms.seat_record(tmp_path, written)
    callback_forms.launch(path, -1, 100)
    proof = claude.ClaudeHarness().background_notice_turn(path)
    assert proof is not None, claude.ClaudeHarness().background_notice_blocker(path)
    line = written.index(second) + 1
    assert any(item.lines and line in item.lines and not item.proved for item in proof.items if item.kind == 'held')
