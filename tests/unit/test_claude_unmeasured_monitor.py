"""A Monitor call or its notice on a version where no Monitor form is measured holds, and is never read as input.

Monitor's own forms are measured on 2.1.317 and its linked forms on 2.1.331. On any other version, 2.1.333 among
them, the reader once ignored the call and read the notice as an ordinary input. Now the call leaves the tools
unknown and its notice holds the queue under one fixed reason, with no input and no receipt. Every row here is a
generated stand-in from the Monitor callback tests, relabelled; 2.1.331 reads as before."""

from copy import deepcopy

import pytest

from quarterdeck import idle, input_receipt
from quarterdeck.harness import claude, claude_background

from tests.contract import test_claude_monitor_callback as monitor
from tests.contract.test_claude_2331_background import MONITOR_CALL, MONITOR_TASK, monitor_payload, queue, row

UNMEASURED = ['2.1.333', '2.1.325', '2.1.999']
REASON = 'monitor-version-unmeasured'


def relabel(rows, version):
    rows = deepcopy(rows)
    for entry in rows:
        if entry.get('version') == claude_background.LINKED_VERSION:
            entry['version'] = version
    return rows


def place(tmp_path, rows):
    path = monitor.seat_record(tmp_path, rows)
    monitor.launch(path, -1)
    return path


def held(path):
    state = claude.state(path)
    inputs = claude.inputs(path)
    return state, inputs, [hold for hold in inputs.queue_holds if REASON in hold]


def callback_rows(text=None):
    return monitor.monitor_start() + monitor.callback(monitor_payload() if text is None else text)


def test_the_measured_linked_monitor_callback_reads_as_before(tmp_path):
    path = place(tmp_path, callback_rows())
    state, inputs, reasons = held(path)
    assert state.queue_error is None and state.turn_open is False and state.pending_tools == ()
    assert [item.text for item in inputs] == ['synthetic prompt'] and not inputs.skipped and not reasons


@pytest.mark.parametrize('version', UNMEASURED)
def test_a_monitor_callback_on_an_unmeasured_version_holds_and_is_no_input(tmp_path, version):
    rows = relabel(callback_rows(), version)
    path = place(tmp_path, rows)
    state, inputs, reasons = held(path)
    assert reasons, 'the fixed reason is named'
    assert state.queue_error is not None and state.pending_tools is None
    assert idle.check(state) is not None
    assert [item.text for item in inputs] == ['synthetic prompt'], 'the notice is no ordinary input'
    assert input_receipt.confirmed(claude.ClaudeHarness(), path, monitor_payload(), monitor.AT) is None


@pytest.mark.parametrize('version', UNMEASURED)
def test_a_monitor_call_alone_on_an_unmeasured_version_leaves_the_tools_unknown(tmp_path, version):
    path = place(tmp_path, relabel(monitor.monitor_start(), version))
    state, _, reasons = held(path)
    assert state.pending_tools is None and reasons
    assert idle.check(state) is not None


@pytest.mark.parametrize('version', UNMEASURED)
def test_a_notice_naming_an_unmeasured_monitor_call_holds_in_any_envelope(tmp_path, version):
    # Not the measured event form: a plain completion envelope that names the call, as an unmeasured release might.
    text = (f'<task-notification>\n<task-id>{MONITOR_TASK}</task-id>\n<tool-use-id>{MONITOR_CALL}</tool-use-id>\n'
            '<output-file>/synthetic/monitor.output</output-file>\n<status>completed</status>\n'
            '<summary>Synthetic Monitor ended</summary>\n</task-notification>')
    path = place(tmp_path, relabel(callback_rows(text), version))
    state, inputs, reasons = held(path)
    assert reasons and state.queue_error is not None
    assert text not in [item.text for item in inputs]


@pytest.mark.parametrize('version', UNMEASURED)
def test_a_monitor_notice_in_a_queued_command_attachment_holds(tmp_path, version):
    text = monitor_payload()
    attachment = row('attachment', 7.5, uuid='synthetic-queued-monitor', parentUuid='synthetic-previous-end',
                     attachment=dict(type='queued_command', prompt=text, commandMode='task-notification',
                                     origin=dict(kind='task-notification', producer='session-task')))
    rows = relabel(monitor.monitor_start() + [queue(7, 'enqueue', content=text), attachment], version)
    state, inputs, reasons = held(place(tmp_path, rows))
    assert reasons and state.queue_error is not None
    assert text not in [item.text for item in inputs]


def test_the_measured_versions_and_the_reason_are_named():
    assert claude_background.UNMEASURED_MONITOR == REASON
    assert claude_background.MONITOR_MEASURED == claude_background.MONITOR_VERSIONS | {
        claude_background.LINKED_VERSION}
    assert REASON in claude_background.TaskNoticeQueue.NAMED
