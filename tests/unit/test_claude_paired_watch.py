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
from quarterdeck.harness import claude, claude_background as bg, claude_eligibility, claude_record, claude_watch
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
        if 6 <= count <= 10:
            assert reader.task_queue.pending.pair is not None
            assert not task.invalid and task.phase == 'pending' and not task.evidence_errors
        if 5 <= count < len(rows):
            assert state.queue_error and receipts.queue_holds
            assert getattr(state, 'absorbed_watch', None) is None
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
    assert not task.invalid and task.terminal == 'completed' and task.phase == 'ended'
    assert task.latest == state.absorbed_watch.enqueued_at == datetime.fromisoformat(own.stamp(6))
    assert state.absorbed_watch.task == own.TASK and state.absorbed_watch.output == own.OUT
    assert not reader.task_queue.raises and len(reader.task_queue.paired) == 1
    assert state.pending_tools == state.active_tools == () and state.queue_error is None
    assert receipts.queue_holds == state.queue_holds == () and not receipts.skipped
    assert idle.check(state) is None and idle.check(state, ignore_waiting=True) is None
    assert reader.task_queue.ledger.proved(reader.task_queue.ledger.unique(INPUT))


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
    assert reason is None and not world.calls
    monkeypatch.setattr(compaction, 'refresh_hold', lambda *args, **kwargs: 'independent hold')
    assert compaction.obstruction(seat, data, record, reading) == 'independent hold'
    assert not world.calls


@RELEASES
@pytest.mark.parametrize('case', ['missing', 'wrong-version', 'crossed', 'changed'])
def test_both_walks_recheck_the_launch_without_changing_the_record(tmp_path, monkeypatch, version, case):
    policy = binding(version)
    path = saved(tmp_path / version / case, paired(version), version)
    state, _, reader, receipts = read(path, policy)
    assert idle.check(state) is None and not receipts.queue_holds
    with monkeypatch.context() as patch:
        if case == 'missing':
            (trusted_files.make(path.parents[5], 'quill') / trusted_files.LAUNCHES).unlink()
        elif case == 'wrong-version':
            journal(path, '2.1.325')
        elif case == 'crossed':
            journal(path, version, (-1, 3))
        else:
            joined = claude_watch.joined_launches
            calls = []

            def disagree(record, binding=None, gate=None, **kwargs):
                if gate == 'watch':
                    calls.append(record)
                    if len(calls) % 2 == 0:
                        return None
                return joined(record, binding, gate, **kwargs)

            patch.setattr(claude_watch, 'joined_launches', disagree)
        held, _, _, evidence = read(path, policy)
        assert held.pending_tools is None and held.queue_error
        assert getattr(held, 'absorbed_watch', None) is None
        assert held.queue_holds == evidence.queue_holds == (HOLD,)
        assert idle.check(held).dimension == 'queue-unknown'
        assert evidence == receipts and held.consumed == state.consumed
    journal(path, version)
    restored, _, _, evidence = read(path, policy)
    assert idle.check(restored) is None and not evidence.queue_holds


@RELEASES
@pytest.mark.parametrize('change', [
    'ack', 'output', 'different-prompt', 'foreign', 'call', 'error', 'order', 'remove-id', 'removed-text',
    'source', 'notice-parent', 'human-parent', 'human-text', 'human-origin', 'notice-release', 'sidechain',
    'interrupted', 'missing', 'reused', 'other-branch', 'other-end', 'duplicate', 'second-watch', 'extra-call',
])
def test_incomplete_or_ambiguous_pair_cannot_prove_rest(tmp_path, version, change):
    rows = paired(version)
    _, _, ack, foreground, enqueue, other, removal, removed, result, notice, human, answer, end = rows
    if change == 'ack':
        ack['message']['content'][0]['content'] += 'extra'
    elif change == 'output':
        for row, key in ((enqueue, 'content'), (removal, 'content'), (notice['attachment'], 'prompt')):
            row[key] = row[key].replace(own.OUT, '/synthetic/different')
    elif change == 'different-prompt':
        ack['promptId'] = 'another'
    elif change == 'foreign':
        removed['sessionId'] = 'elsewhere'
    elif change == 'call':
        result['message']['content'][0]['tool_use_id'] = 'toolu_Other'
    elif change == 'error':
        result['message']['content'][0]['is_error'] = True
    elif change == 'order':
        rows[6:8] = [removed, removal]
    elif change == 'remove-id':
        removed['deliveryId'] = human['attachment']['delivery_id'] = removal['commandUuid']
    elif change == 'removed-text':
        removed['content'] = 'Something else'
    elif change == 'source':
        notice['attachment']['source_uuid'] = 'other'
    elif change == 'notice-parent':
        notice['parentUuid'] = foreground['uuid']
    elif change == 'human-parent':
        human['parentUuid'] = result['uuid']
    elif change == 'human-text':
        human['attachment']['prompt'] = 'Something else'
    elif change == 'human-origin':
        human['attachment']['origin'] = dict(kind='system')
    elif change == 'notice-release':
        notice['version'] = '2.1.333'
    elif change == 'sidechain':
        human['isSidechain'] = True
    elif change == 'interrupted':
        rows.insert(8, dict(type='api-request-blob', sessionId=own.SESSION))
    elif change == 'missing':
        rows.remove(human)
    elif change == 'reused':
        human['uuid'] = notice['uuid']
    elif change == 'other-branch':
        answer['parentUuid'] = notice['uuid']
    elif change == 'other-end':
        end['version'] = '2.1.333'
    elif change == 'duplicate':
        rows.insert(11, dict(human, uuid='another-human'))
    elif change == 'second-watch':
        rows.insert(5, enqueue)
    elif change == 'extra-call':
        rows.insert(3, dict(own.tool(4, version, 'toolu_Extra', 'Bash', command='true'), uuid='extra'))
    else:
        raise AssertionError(change)
    path = saved(tmp_path / version / change, rows, version)
    state, _ = claude.read_bound(path, binding(version))
    assert idle.check(state) is not None and getattr(state, 'absorbed_watch', None) is None
    if change == 'removed-text':
        assert INPUT in state.queued and INPUT not in state.consumed


@RELEASES
def test_later_ambiguity_and_real_queued_input(tmp_path, version):
    path = saved(tmp_path / version, paired(version), version)
    policy = binding(version)
    state, _, _, _ = read(path, policy)
    assert idle.check(state) is None
    write(path, [own.queue('enqueue', 17, content='Another input')], 'a')
    state, _, _, receipts = read(path, policy)
    assert idle.check(state).dimension == 'queue-pending' and state.queued == ('Another input',)
    assert [(item.text, item.kind) for item in receipts if item.kind == 'queued'] == [('Another input', 'queued')]
    write(path, [own.queue('enqueue', 18, content=INPUT)], 'a')
    state, _, _, receipts = read(path, policy)
    assert state.queued == ('Another input', INPUT) and state.pending_tools is None
    assert state.queue_error and state.queue_holds == receipts.queue_holds
    assert getattr(state, 'absorbed_watch', None) is None


@pytest.mark.parametrize('gate', ['root-turn', 'watch', 'queue', None])
def test_missing_release_evidence_keeps_the_hold(tmp_path, gate):
    policy = binding(VERSION)
    policy = replace(policy, gates=policy.gates - {gate}) if gate else claude_eligibility.UNBOUND
    path = saved(tmp_path / str(gate), paired(VERSION), VERSION)
    state, _ = claude.read_bound(path, policy)
    assert state.pending_tools is None and idle.check(state) is not None
    assert getattr(state, 'absorbed_watch', None) is None


def test_independent_expiry_still_needs_its_own_scope(tmp_path, monkeypatch):
    path = saved(tmp_path, paired(VERSION), VERSION)
    policy = binding(VERSION)
    _, _, reader, _ = read(path, policy)
    (_, same_span), = reader.task_queue.paired_spans()
    original = bg.TaskNoticeQueue.expiry_spans
    monkeypatch.setattr(bg.TaskNoticeQueue, 'expiry_spans', lambda queue: [same_span, *original(queue)])
    other = saved(tmp_path / 'other', paired(VERSION), VERSION)
    state, _, _, receipts = read(other, policy)
    assert state.queue_holds == receipts.queue_holds == (HOLD,)
    assert idle.check(state).dimension == 'queue-unknown'


@RELEASES
def test_unterminated_companion_never_finishes_the_pair(tmp_path, version):
    rows, policy = paired(version), binding(version)
    path = saved(tmp_path / version, rows[:10], version)
    with path.open('a') as stream:
        stream.write(json.dumps(rows[10]))
    state, _ = claude.read_bound(path, policy)
    assert state.pending_tools is None and getattr(state, 'absorbed_watch', None) is None
    assert claude.inputs(path, policy).skipped
    with path.open('a') as stream:
        stream.write('\n')
    write(path, rows[11:], 'a')
    state, _, _, receipts = read(path, policy)
    assert idle.check(state) is None and state.absorbed_watch.task == own.TASK
    assert not receipts.queue_holds and sum(item.text == INPUT for item in receipts) == 1
