"""A synthetic watch and a human command absorbed together, notice first, inside one typed turn.

The foreground result is filed after both removals. Each attachment retains its own clock.
All identities and values are invented. No output files, program, or actual inbox are involved.
"""
from dataclasses import replace
from datetime import datetime
import json
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, idle, trusted_files
from quarterdeck.harness import claude, claude_eligibility, claude_record, claude_watch
from quarterdeck.harness.claude_qualification_seat import Collector
from tests.contract import test_claude_own_watch as own
from tests.contract.test_claude_2331_background import write
from .test_compaction_protocol import ready, world  # noqa: F401

VERSION = '2.1.358'
INPUT = 'Synthetic queued input'
HOLD = 'task queue: consumption-launch-unproved'
RELEASES = pytest.mark.parametrize('version', [own.NEW, VERSION])


def binding(version):
    if version == own.NEW:
        return claude_eligibility.UNBOUND
    return Collector.probe_binding(SimpleNamespace(candidate=SimpleNamespace(version=version, sha256='a' * 64)))


def paired(version):
    prompt, first, ack, _ = own.started_watch()
    prompt['uuid'] = 'prompt-row'
    first['parentUuid'], ack['uuid'] = prompt['uuid'], 'first-ack'
    _, foreground, enqueue, removal, result, attachment, *_ = own.absorbed()
    foreground['parentUuid'] = ack['uuid']
    foreground['message']['content'][0]['input'].update(description='Foreground', timeout=10000)
    result['promptId'] = prompt['promptId']
    other = own.queue('enqueue', 7, content=INPUT)
    removed = dict(removal, content=INPUT, commandUuid='input-command', deliveryId='input-delivery')
    rendered = [dict(content='Synthetic rendering')]
    attachment.update(session_id=own.SESSION, entrypoint='cli', cwd='/synthetic', gitBranch='synthetic',
                      userType='external', renderedRole='system', rendered=rendered, renderedInHumanTurn=rendered)
    companion = dict(attachment, uuid='input-attachment', parentUuid=attachment['uuid'], timestamp=own.stamp(6.95),
                     attachment=dict(type='queued_command', prompt=INPUT, commandMode='prompt', humanTurn=True,
                                     origin=dict(kind='human'), source_uuid=removed['commandUuid'],
                                     delivery_id=removed['deliveryId'], timestamp=own.stamp(6.95)))
    del companion['renderedInHumanTurn']
    reply = dict(own.answer(15, 'first-reply'), parentUuid=companion['uuid'], madeBy='model')
    reply['message']['id'] = 'first-message'
    rows = [prompt, first, ack, foreground, enqueue, other, removal, removed, result, attachment, companion,
            reply, own.duration(16, reply['uuid'], 'first-end')]
    return [dict(row, version=version) if 'version' in row else row for row in rows]


def journal(path, version, starts=(-1,)):
    folder = trusted_files.make(path.parents[5], 'quill')
    joins = [dict(record=str(path), at=own.stamp(at), harness='claude', pool='synthetic') for at in starts]
    launch = dict(joins[-1], version=version, resume=None, pane='%21', pid=12345)
    (folder / trusted_files.LAUNCH).write_text(json.dumps(launch))
    (folder / trusted_files.LAUNCHES).write_text(''.join(json.dumps(row) + '\n' for row in joins))
    (folder / trusted_files.RECORD).write_text(str(path) + '\n')


def saved(folder, rows, version):
    path = own.record(folder, rows)
    journal(path, version)
    return path


def read(path, policy):
    state, turns = claude.read_bound(path, policy)
    key = (claude._Reader, policy.key) if policy.key else claude._Reader
    reader = claude_record.parse(path).readers[key][0]
    return state, turns, reader, claude.inputs(path, policy)


def details(reader):
    task = reader.background.tasks[own.CALL]
    queue = reader.task_queue
    return (task.phase, task.terminal, task.invalid, task.evidence_errors, queue.hold_details(),
            queue.ledger.proved(queue.ledger.unique(own.completed_notice())), reader.tools_known)


@RELEASES
def test_each_prefix_and_final_predicates(tmp_path, version):
    policy, rows = binding(version), paired(version)
    base = tmp_path / version
    path = saved(base / 'append', rows[:3], version)
    assert claude_watch.joined_launches(path, policy, 'watch') is not None
    assert (claude.monitor_launch_scope(path) is None) == (version == VERSION)
    _, _, reader, _ = read(path, policy)
    for count in range(4, len(rows) + 1):
        write(path, [rows[count - 1]], 'a')
        state, turns, retained, receipts = read(path, policy)
        cold = saved(base / str(count), rows[:count], version)
        fresh, full, other, all_inputs = read(cold, policy)
        assert retained is reader
        assert state == replace(fresh, last_write=state.last_write) and turns == full, count
        assert details(reader) == details(other), count
        assert receipts == all_inputs and receipts.skipped == all_inputs.skipped, count
        assert receipts.queue_holds == all_inputs.queue_holds, count
        task = reader.background.tasks[own.CALL]
        if count == 5:
            assert reader.task_queue.pending and not task.invalid
        if count == 6:
            assert reader.task_queue.causes == {'queue-disposition-unproved'}
            assert task.evidence_errors == ('held-task-notification',)
        if count == 7:
            assert task.evidence_errors[-1] == 'unmeasured-or-conflicting-task-notification'
        if count in (6, 7):
            assert state.queued == (INPUT,)
        if count < len(rows):
            assert idle.check(state) is not None
    assert reader.task_queue.ledger.proved(reader.task_queue.ledger.unique(own.completed_notice()))
    assert not reader.task_queue.causes and task.watch.exact_acknowledgement
    assert state.turn_open is False and state.queued == () and state.consumed.count(INPUT) == 1
    assert [item for item in receipts if item.text == INPUT] == [
        claude.Input(INPUT, datetime.fromisoformat(own.stamp(7)), 'consumed', datetime.fromisoformat(own.stamp(12)))]
    assert not any(item.text == own.completed_notice() for item in receipts)
    assert len(turns) == len(state.completed_turns) == 1 and turns[0].timed
    assert [(tool.name, tool.seconds, tool.failed) for tool in turns[0].tools] == [
        ('Bash', 1, False), ('Bash', 6.9, False)]
    assert task.invalid and task.terminal is None and task.phase == 'unknown'
    assert getattr(state, 'absorbed_watch', None) is None
    assert len(state.active_tools) == 1 and state.pending_tools is None
    assert (state.queue_error is not None) == (version == VERSION)
    assert receipts.queue_holds == getattr(state, 'queue_holds', ()) == ((HOLD,) if version == VERSION else ())
    assert idle.check(state).dimension == ('queue-unknown' if version == VERSION else 'tools-unknown')
    assert idle.check(state, ignore_waiting=True).dimension == 'tools-unknown'


@pytest.mark.usefixtures('synthetic_disk_room')
@pytest.mark.parametrize('world', ['claude'], indirect=True)
@RELEASES
def test_fresh_obstruction(world, tmp_path, monkeypatch, version):
    # Supply the paired record's state to an otherwise ready synthetic gate. No second witness or fresh action.
    ready(world)
    world.source[0].result()
    world.source[0].finish()
    seat = world.seat
    data = compaction.load(world.svc.runtime, seat.name)
    record, reading, _ = compaction.current(seat)
    path = saved(tmp_path / version, paired(version), version)
    state, _ = claude.read_bound(path, binding(version))
    reading = replace(reading, state=state)
    data['ready'] = compaction.binding(seat, data, reading)
    monkeypatch.setattr(idle, 'reading', lambda seat, observe: idle.Reading(state, idle.check(state)))
    monkeypatch.setattr(compaction, '_counted_turn', lambda *args: False)
    reason = compaction.obstruction(seat, data, record, reading)
    assert reason.startswith('queue unknown' if version == VERSION else compaction.GATE_UNKNOWN)
    assert not world.calls
