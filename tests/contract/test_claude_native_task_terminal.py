"""Generated records. A background Bash task the queue holds is 'ended-native' in the projected tool state alone,
and only on its one measured root callback: never by a queued copy, a conflict, later evidence or an unmeasured form.
"""

import copy
import json
import re

import pytest

from quarterdeck.harness import claude, claude_background as background

from . import test_claude_2331_background as bash
from . import test_claude_held_background_notices as held
from .test_claude_monitor_callback import agree, launch, seat_record


def rows_for(mutate=None):
    """The held case of test_claude_held_background_notices: an exact root callback after an intervening turn."""
    start, queued, tail = held.completion('B', cross_turn=True)
    rows = copy.deepcopy(start + queued + tail)
    carrier = next(entry for entry in rows if entry.get('uuid') == 'synthetic-callback')
    if mutate is not None:
        rows = mutate(rows, carrier) or rows
    return rows


def read(tmp_path, rows, name='record', *, unterminated=False):
    path = seat_record(tmp_path / name, rows)
    if unterminated:
        path.write_text(path.read_text().removesuffix('\n'))
    launch(path, -1)
    reader = claude._Reader(path)
    return path, reader, claude.state(path)


def ended(reader):
    task = reader.background.tasks[bash.SHELL_CALL]
    return reader.background.native_ended(task), task


def overlap_hold(path):
    """This case's independent hold, checked by its cause: its callback opens a separate root turn while the next
    prompt's turn is still open (claude._Reader.start_notice_turn), so the reader's own tools_known is False and the
    tool state stays unknown, however the task ended. The background view itself is clear of the task."""
    from quarterdeck.harness.types import State
    causes, real = [], claude._Reader.__setattr__

    def record(self, name, value):
        if name == 'tools_known' and value is False:
            causes.append(__import__('sys')._getframe(1).f_code.co_name)
        real(self, name, value)
    claude._Reader.__setattr__ = record
    try:
        reader = claude._Reader(path)
        reader.state()
    finally:
        claude._Reader.__setattr__ = real
    assert reader.tools_known is False and set(causes) == {'start_notice_turn'}
    assert reader.background.state(State(pending_tools=()), native=True).pending_tools == ()
    return reader


def test_the_exact_callback_ends_the_tool_state_alone_and_changes_nothing_else(tmp_path):
    rows = rows_for()
    path, reader, state = read(tmp_path, rows)
    native, task = ended(reader)
    assert native
    # The shared task is never changed or called plain ended, and its queue evidence stands.
    assert task.phase == 'unknown' and task.invalid and task.terminal is None
    assert set(task.evidence_errors) == {'held-task-notification'}
    assert reader.task_queue.holds and task.bash_ack is not None  # an exact acknowledgement, by construction
    assert state.active_tools == () and state.pending_tools is None  # the task out; the overlap's hold stands
    overlap_hold(path)
    agree(tmp_path, path, rows, (-1,))
    # Every other reader keeps the reading before the change: the shared view, a provider error's turn end.
    from quarterdeck.harness.types import State
    assert reader.background.state(State(pending_tools=())).pending_tools is None
    assert reader.background.state(State(pending_tools=()), native=True).pending_tools == ()


def test_append_and_cold_readings_agree_at_every_prefix(tmp_path):
    rows = rows_for()
    base = len(rows) - 6
    path = seat_record(tmp_path / 'warm', rows[:base])
    launch(path, -1)
    claude.state(path)
    for count in range(base + 1, len(rows) + 1):
        bash.write(path, [rows[count - 1]], 'a')
        warm = claude.state(path)  # the retained reader, fed by appends: its projection carries the evidence
        _, _, cold = read(tmp_path, rows[:count], f'cold-{count}')
        assert (warm.pending_tools, [tool.name for tool in warm.active_tools], warm.queue_error) == (
            cold.pending_tools, [tool.name for tool in cold.active_tools], cold.queue_error), count
    assert warm.active_tools == () and warm.pending_tools is None  # the whole record, appended row by row
    overlap_hold(path)


def drop_carrier(rows, carrier):
    return [entry for entry in rows if entry is not carrier]


def second_callback(rows, carrier):
    other = dict(copy.deepcopy(carrier), uuid='synthetic-callback-again')
    rows.insert(rows.index(carrier) + 1, other)


def status(value):
    def mutate(rows, carrier):
        carrier['message']['content'] = carrier['message']['content'].replace(
            '<status>completed</status>', f'<status>{value}</status>')
    return mutate


def copy_with_other_status(rows, carrier):
    text = carrier['message']['content'].replace('<status>completed</status>', '<status>failed</status>')
    enqueue = next(entry for entry in rows if entry.get('type') == 'queue-operation')
    rows.append(dict(copy.deepcopy(enqueue), content=text, timestamp=bash.row('user', 9.5)['timestamp']))


def field(name, value):
    def mutate(rows, carrier):
        if value is None:
            carrier.pop(name)
        else:
            carrier[name] = value
    return mutate


def other_task(rows, carrier):
    carrier['message']['content'] = re.sub(r'<task-id>[^<]*</task-id>', '<task-id>bsynth9</task-id>',
                                           carrier['message']['content'])


def other_call(rows, carrier):
    carrier['message']['content'] = re.sub(r'<tool-use-id>[^<]*</tool-use-id>',
                                           '<tool-use-id>toolu_synthetic_other</tool-use-id>',
                                           carrier['message']['content'])


def noted(rows, carrier):
    carrier['message']['content'] = carrier['message']['content'].replace(
        '</summary>\n', '</summary>\n<note>synthetic</note>\n')


@pytest.mark.parametrize('mutate', [
    drop_carrier, second_callback, status('failed'), status('killed'), status('stopped'), copy_with_other_status,
    field('isSidechain', True), field('sessionId', 'synthetic-foreign-session'), field('timestamp', None),
    field('version', '2.1.999'), other_task, other_call, noted,
], ids=['queued-copy-only', 'two-callbacks', 'failed-text', 'killed-text', 'stopped', 'copy-conflicts',
        'sidechain', 'foreign-session', 'undated', 'unmeasured-version', 'other-task-id', 'other-call', 'note'])
def test_nothing_but_the_one_measured_callback_ends_it(tmp_path, mutate):
    rows = rows_for(mutate)
    _, reader, state = read(tmp_path, rows)
    if bash.SHELL_CALL in reader.background.tasks:
        native, task = ended(reader)
        assert not native
    assert state.pending_tools is None or [tool.name for tool in state.active_tools] == ['Bash']


def test_an_unterminated_callback_proves_nothing(tmp_path):
    rows = rows_for()
    carrier = next(index for index, entry in enumerate(rows) if entry.get('uuid') == 'synthetic-callback')
    _, reader, state = read(tmp_path, rows[:carrier + 1], unterminated=True)
    assert not ended(reader)[0] and state.pending_tools is None


def test_later_contrary_evidence_revokes_a_prior_match(tmp_path):
    rows = rows_for()
    path, reader, _ = read(tmp_path, rows)
    assert ended(reader)[0]
    claude.state(path)
    carrier = next(entry for entry in rows if entry.get('uuid') == 'synthetic-callback')
    later = copy.deepcopy(carrier)
    later.update(uuid='synthetic-callback-later', parentUuid=rows[-1]['uuid'], timestamp=bash.row('user', 10)['timestamp'])
    later['message']['content'] = later['message']['content'].replace('<status>completed</status>', '<status>failed</status>')
    bash.write(path, [later], 'a')  # a later root callback with another status: a contradiction
    assert not ended(claude._Reader(path))[0]
    assert claude.state(path).pending_tools is None or claude.state(path).active_tools != ()


def test_evidence_is_kept_as_bounded_counts_never_rows(tmp_path):
    rows = rows_for(second_callback)
    _, reader, _ = read(tmp_path, rows)
    for seen in reader.background.native.values():
        assert isinstance(seen, background.NativeSeen)
        assert seen.count <= 2 and seen.callbacks <= 2 and len(seen.names) <= 2 and len(seen.texts) <= 2


def placed(where, make):
    """A row made from the rows, put before the callback or at the very end."""
    def mutate(rows, carrier):
        entry = make(rows, carrier)
        if where == 'before':
            rows.insert(rows.index(carrier), entry)
        else:
            rows.append(entry)
    return mutate


def uuid_row(rows, name, uuid):
    found = copy.deepcopy(next(entry for entry in rows if entry.get('uuid') == name))
    found['uuid'] = uuid
    return found


def repeated_call(rows, carrier):
    return uuid_row(rows, 'synthetic-background-call', 'synthetic-call-again')


def repeated_ack(rows, carrier):
    return uuid_row(rows, 'synthetic-background-result', 'synthetic-result-again')


def reused_task_id(rows, carrier):
    other = bash.result(6.95, 'synthetic-other-call', 'synthetic result', backgroundTaskId=bash.SHELL)
    other['uuid'] = 'synthetic-other-result'
    return other


def running_backdated(rows, carrier):
    return bash.row('attachment', 1.5, uuid='synthetic-running-later', parentUuid=rows[-1]['uuid'],
                    attachment=dict(type='task_status', taskId=bash.SHELL, taskType='local_bash', status='running'))


def stop_asked(rows, carrier):
    stop = bash.tool(9.5, 'synthetic-stop-call', 'TaskStop', task_id=bash.SHELL)
    stop['uuid'] = 'synthetic-stop'
    return stop


@pytest.mark.parametrize('where', ['before', 'after'])
@pytest.mark.parametrize('make', [repeated_call, repeated_ack, reused_task_id],
                         ids=['repeated-call', 'repeated-ack', 'reused-task-id'])
def test_a_repeated_call_or_result_or_a_reused_task_id_disqualifies_it_for_good(tmp_path, where, make):
    _, reader, state = read(tmp_path, rows_for(placed(where, make)))
    if bash.SHELL_CALL in reader.background.tasks:
        assert not ended(reader)[0]
    assert state.pending_tools is None or [tool.name for tool in state.active_tools] == ['Bash']


@pytest.mark.parametrize('make', [running_backdated, stop_asked], ids=['running-backdated', 'stop-asked'])
def test_a_later_row_about_the_task_contradicts_it_by_row_order_even_backdated(tmp_path, make):
    _, reader, _ = read(tmp_path, rows_for(placed('after', make)))
    assert not ended(reader)[0]


@pytest.mark.parametrize('version', [None, '2.1.325', bash.VERSION + '.1'], ids=['missing', 'other', 'unmeasured'])
def test_one_explicit_measured_version_through_the_chain(tmp_path, version):
    _, reader, _ = read(tmp_path, rows_for(field('version', version)))
    assert not ended(reader)[0]


def test_an_inexact_watch_acknowledgement_never_proves_it(tmp_path):
    from dataclasses import replace
    _, reader, _ = read(tmp_path, rows_for())
    task = reader.background.tasks[bash.SHELL_CALL]
    assert reader.background.native_ended(task)
    task.watch = background.WatchOrigin('qd inbox --wait', 'Synthetic', task.bash_ack.output, None,
                                        exact_acknowledgement=False)
    assert not reader.background.native_ended(task)
    task.watch = replace(task.watch, exact_acknowledgement=True, description=task.bash_ack.description)
    assert reader.background.native_ended(task) == (
        reader.background.native_linked_form(task, reader.background.native[('call', bash.SHELL_CALL)].callback_text)
        is not None)


def test_only_the_reader_s_final_tool_projection_reads_it():
    import inspect
    reader = inspect.getsource(claude._Reader._state)
    assert reader.index('pair=True') < reader.index('own_watch_completion(state')
    assert reader.index('if native is not None:') > reader.index("end_reason='usage_limit_reached'")
    assert 'self.background.state(State(pending_tools=()))' in inspect.getsource(claude._Reader)  # unchanged
    assert reader.count('tools_held = True') == 3


def test_the_terminal_statuses_exclude_stopped():
    assert background.TERMINAL == frozenset({'completed', 'failed', 'killed'})


def test_both_tool_views_come_from_one_reading_of_the_children(tmp_path, monkeypatch):
    from quarterdeck.harness import claude_children
    path, reader, _ = read(tmp_path, rows_for())
    assert ended(reader)[0]
    real, scans = claude_children.child_paths, []
    monkeypatch.setattr(claude_children, 'child_paths', lambda record: scans.append(record) or real(record))
    state = claude._Reader(path).state()
    with_native = len(scans)
    scans.clear()
    with monkeypatch.context() as patch:
        patch.setattr(background.BackgroundBash, 'native_ended', lambda self, task: False)
        claude._Reader(path).state()
    assert with_native == len(scans) >= 1  # no second child scan for the native view
    assert state.active_tools == () and state.pending_tools is None  # the overlap's own hold, as below
    overlap_hold(path)


def test_an_unreadable_child_holds_both_views_alike(tmp_path, monkeypatch):
    from quarterdeck.harness import claude_children
    path, reader, _ = read(tmp_path, rows_for())
    assert ended(reader)[0]
    def unreadable(record):
        raise OSError('synthetic unreadable child folder')
    monkeypatch.setattr(claude_children, 'child_paths', unreadable)
    state = claude._Reader(path).state()
    assert state.pending_tools is None  # the one reading's error holds the native view too, never overwritten
    assert state.active_tools == ()


def test_child_work_found_once_reaches_both_views(tmp_path, monkeypatch):
    from quarterdeck.harness import claude_children
    from quarterdeck.harness.types import State
    _, reader, _ = read(tmp_path, rows_for())
    background_view, children = reader.background, reader.children
    monkeypatch.setattr(claude_children, 'child_paths', lambda record: [])
    children.unknown = True  # an error of this one reading
    base, native = children.project(State(pending_tools=()), background_view, (), lambda *a: True, pair=True)
    assert base.pending_tools is None and native.pending_tools is None
    children.unknown = False
    base, native = children.project(State(pending_tools=()), background_view, (), lambda *a: True, pair=True)
    assert base.pending_tools is None and native.pending_tools == () and native.active_tools == ()
    assert children.project(State(pending_tools=()), background_view, (), lambda *a: True) == base
