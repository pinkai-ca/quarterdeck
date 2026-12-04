"""The Claude Code forms measured again on 2.1.333 read on it as on 2.1.331; every other form holds there.

Each scenario is a generated 2.1.331 record of an existing test, read as written and relabelled: every row's version
2.1.331 becomes 2.1.333 and nothing else changes. A measured form (the leading bridge_status row and the compaction
history's origin, the manual compaction boundary, the root background Bash notice, the inbox watch's arm, the
end-of-turn dequeue with its callback and the typed root prompt) must read identically. A form not measured on
2.1.333 must hold: an unresolved queue, unknown tools or a refused compaction history, never the 2.1.331 reading."""

from copy import deepcopy
import json

import pytest

from quarterdeck import idle, input_receipt
from quarterdeck.harness import claude, claude_background
from quarterdeck.seat_command import qd_command

from tests.contract import test_claude_2331_background as background
from tests.contract import test_claude_2331_result_first_absorption as result_first
from tests.contract import test_claude_own_watch as own
from .test_claude_compactions_remote_start import started

REMEASURED = '2.1.333'


def relabel(rows):
    rows = deepcopy(rows)
    for entry in rows:
        if entry.get('version') == claude_background.LINKED_VERSION:
            entry['version'] = REMEASURED
    return rows


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(json.dumps(entry) + '\n' for entry in rows))
    return path


def reading(path):
    """Every reading the forms touch: state, turns, inputs, compactions, the person's inputs and the tasks."""
    state, turns = claude.read(path)
    reader = claude._Reader(path)
    reader.state()
    inputs = claude.inputs(path)
    compactions = claude.compactions(path)
    try:
        person = claude.person_inputs(path, ())
    except ValueError as error:
        person = str(error)
    check = idle.check(state)
    return dict(turn_open=state.turn_open, queue_error=state.queue_error, pending_tools=state.pending_tools,
                queued=state.queued, consumed=state.consumed, last_input_at=state.last_input_at,
                input_id=state.input_id, idle=None if check is None else check.dimension,
                turns=[(turn.input, turn.successful, turn.ended) for turn in turns],
                inputs=[item.text for item in inputs], skipped=len(inputs.skipped),
                compactions=(compactions.count, compactions.reason), person=person,
                tasks=sorted((task.call, task.phase, task.terminal) for task in reader.background.task_states()))


def held(found):
    """An unresolved queue or unknown tools. (These stand-ins carry no native identity rows, so their compaction
    history refuses on either version alike; the bridge test reads it on a whole native record.)"""
    return found['queue_error'] is not None or found['pending_tools'] is None


# -- the measured forms --------------------------------------------------------------------------------------------

def watch_arm(root):
    return own.started_watch()


def watch_dequeue_callback(root):
    return own.started_watch() + own.standalone_watch_callback()


def watch_immediate_callback(root):
    return own.started_watch()[:-1] + own.immediate()


def manual_compaction(root):
    command = qd_command(root, 'inbox', '--wait')
    return own.origin(own.NEW, command) + own.compact(command)


def bash_notice_dequeued(root, *, cwd_hint=False):
    """An own background Bash, acknowledged as measured on 2.1.333 (no cwd hint), its notice dequeued at the end."""
    start, _, _ = background.absorbed_bash_transcript()
    if not cwd_hint:
        acknowledgement = start[2]
        del acknowledgement['toolUseResult']['backgroundCwdHint']
        block = acknowledgement['message']['content'][0]
        block['content'] = block['content'].split('\n')[0]
    return [*start, background.duration(5), *background.bash_notice(7, output='/synthetic/shell.output'),
            background.duration(9)]


# Each source test's own record place: a seat's layout where the ship's own watch command is the record's place.
def own_place(root, rows):
    return write(own.record_path(root), rows)


def background_place(root, rows):
    return write(root / f'{background.SESSION}.jsonl', rows)


MEASURED = {'watch-arm': (watch_arm, own_place), 'watch-dequeue-callback': (watch_dequeue_callback, own_place),
            'watch-immediate-callback': (watch_immediate_callback, own_place),
            'manual-compaction': (manual_compaction, own_place),
            'bash-notice-dequeued': (bash_notice_dequeued, background_place)}


def both(tmp_path, build, place):
    """The 2.1.331 scenario and its relabelled copy, each in its own folder, read."""
    old_root, new_root = tmp_path / 'old', tmp_path / 'new'
    rows = relabel(build(new_root))
    assert any(entry.get('version') == REMEASURED for entry in rows)
    return reading(place(old_root, build(old_root))), reading(place(new_root, rows))


@pytest.mark.parametrize('name', MEASURED)
def test_a_measured_form_reads_on_the_new_release_as_on_the_linked_one(tmp_path, name):
    old, new = both(tmp_path, *MEASURED[name])
    assert not held(old), 'the 2.1.331 form is accepted'
    assert new == old


@pytest.mark.parametrize('compactions', [0, 1, 2])
def test_the_leading_bridge_status_row_opens_the_history_on_the_new_release(tmp_path, compactions):
    old = started(tmp_path / 'old', compactions)
    new = old.parent.parent / 'new' / old.name
    write(new, relabel([json.loads(line) for line in old.read_text().splitlines()]))
    assert claude.compactions(old).count == compactions
    assert (claude.compactions(new).count, claude.compactions(new).reason) == (compactions, None)


def test_the_typed_root_prompt_has_its_receipt_on_the_new_release(tmp_path):
    for root, rows in ((tmp_path / 'old', own.started_watch()), (tmp_path / 'new', relabel(own.started_watch()))):
        path = write(own.record_path(root), rows)
        assert input_receipt.confirmed(claude.ClaudeHarness(), path, 'Arm the inbox watch.', own.AT) == 'delivered'
        assert input_receipt.confirmed(claude.ClaudeHarness(), path, 'A line never sent.', own.AT) is None


# -- forms not measured on the new release ------------------------------------------------------------------------

def automatic_compaction(root):
    command = qd_command(root, 'inbox', '--wait')
    return own.origin(own.NEW, command) + own.auto_compact(command)


def bash_notice_absorbed(root):
    start, sequence, tail = background.absorbed_bash_transcript()
    return start + sequence + tail


def bash_timed_out(root):
    start, sequence, tail = background.timeout_bash_transcript()
    return start + sequence + tail


def task_stop(root):
    return background.shell_rows(background.SHELL) + [background.duration(3)] + background.stop_rows(5)


def watch_result_first(root):
    return result_first.armed() + result_first.result_first() + result_first.after()


def bash_notice_cwd_hint(root):
    """The acknowledgement with a cwd hint: measured on 2.1.331 only."""
    return bash_notice_dequeued(root, cwd_hint=True)


UNMEASURED = {'automatic-compaction': (automatic_compaction, own_place),
              'bash-notice-absorbed': (bash_notice_absorbed, background_place),
              'bash-timed-out': (bash_timed_out, background_place), 'task-stop': (task_stop, background_place),
              'watch-result-first': (watch_result_first, result_first.record),
              'bash-notice-cwd-hint': (bash_notice_cwd_hint, background_place)}


@pytest.mark.parametrize('name', UNMEASURED)
def test_a_form_not_measured_on_the_new_release_still_holds_there(tmp_path, name):
    old, new = both(tmp_path, *UNMEASURED[name])
    assert not held(old), 'the 2.1.331 form is accepted'
    assert held(new) and new != old
