"""Synthetic Claude records with source-backed metadata and intact native IDs."""

import json

import pytest

from quarterdeck.harness import claude, claude_record, json_record
from tests.compaction_shapes import Native
from .test_compactions_incremental import candidate_boundary


def metadata(native, kind, **fields):
    return dict(type=kind, v=1, sessionId=native.conversation, **fields)


def test_metadata_preserves_mixed_resume_and_manual_compaction(tmp_path):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    for row in native.rows:
        row['version'] = '2.1.317'
    native.flush()
    before = claude.compactions(native.path)
    assert before.reason is None and before.complete and before.count == 0
    old_inputs = claude.inputs(native.path)

    native.rows.extend([
        metadata(native, 'derived-from', sessions=[
            dict(type='claude_code_session', id=native.conversation, via='resume'),
        ]),
        metadata(native, 'data-flow-incomplete', codes=[9, 4]),
        metadata(native, 'data-flow-records', records=[], snapshot=True),
        metadata(native, 'data-flow-records', records=[
            dict(response_id='msg_SyntheticNew', mark_sent_by='synthetic-session', listed=['msg_SyntheticOld']),
        ]),
    ])
    native.flush()
    after = claude.compactions(native.path)
    assert after.conversation == before.conversation
    assert after.complete and after.frontier == before.frontier and after.turn == before.turn
    assert after.matches_prefix(before.extent, before.digest)
    assert claude.inputs(native.path) == old_inputs

    native.begin('New prompt after resume')
    native.finish()
    native.compact()
    native.rows[-1]['compactMetadata'] = dict(trigger='manual', preTokens=100, messagesSummarized=4)
    native.add('user', isCompactSummary=True, message=dict(role='user', content='Synthetic summary'))
    native.rows.extend([
        metadata(native, 'derived-from', sessions=[
            dict(type='claude_code_session', id=native.conversation, via='resume'),
            dict(type='claude_code_session', id=native.conversation, via='compact'),
        ]),
        metadata(native, 'data-flow-records', snapshot=True, records=[
            dict(tool_name='Bash', tool_use_id='toolu_Synthetic1'),
            dict(tool_name='Agent', tool_use_id='toolu_Synthetic2'),
            dict(tool_name='TaskStop', tool_use_id='toolu_Synthetic3'),
            dict(response_id='msg_SyntheticNew', mark_sent_by=native.conversation),
        ]),
    ])
    for row in native.rows:
        if 'uuid' in row:
            row.setdefault('version', '2.1.331')
    native.flush()

    history = claude.compactions(native.path)
    found = claude.inputs(native.path)
    assert history.reason is None and history.count == 1 and history.complete
    assert history.conversation == before.conversation
    assert history.matches_prefix(before.extent, before.digest)
    assert history.turn != before.turn and history.frontier != before.frontier
    assert history.state.turn_open is False and history.state.pending_tools == ()
    assert len(history.state.completed_turns) == 2
    assert [item.text for item in found] == ['Synthetic task', 'New prompt after resume']
    assert not found.skipped
    assert len(claude.person_inputs(native.path, ())) == 2


@pytest.mark.parametrize(('kind', 'fields'), [
    ('data-flow-records', {'records': [{'response_id': 'msg_Synthetic', 'listed': [None]}]}),
    ('data-flow-records', {'records': [{'tool_name': 'Bash', 'tool_use_id': 'toolu_Synthetic'}]}),
    ('data-flow-records', {'snapshot': True, 'records': [{'tool_name': 'Bash', 'tool_use_id': 'other-native-form'}]}),
    ('data-flow-records', {'records': [], 'snapshot': False}),
    ('data-flow-records', {'records': [], 'agentId': 'child-form'}),
    ('data-flow-records', {'records': [], 'isSidechain': False}),
    ('data-flow-records', {'records': [], 'content': 'Synthetic prompt'}),
    ('data-flow-records', {'records': [], 'version': '2.1.331'}),
    ('data-flow-incomplete', {'codes': [True]}),
    ('data-flow-incomplete', {'codes': [256]}),
    ('data-flow-incomplete', {'codes': [9], 'uuid': 'unexpected-field'}),
    ('derived-from', {'sessions': [{'type': 'claude_code_session', 'id': 'foreign', 'via': 'fork'}]}),
    ('derived-from', {'sessions': [{'type': 'claude_code_session', 'id': 'foreign', 'via': 'compact'}]}),
    ('derived-from', {'sessions': [{'type': 'claude_code_session', 'id': 'prior', 'via': 'resume', 'started': 'other'}]}),
])
def test_unmeasured_metadata_keeps_execution_and_compaction_unknown(tmp_path, kind, fields):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    assert not claude.inputs(native.path).skipped
    assert claude.compactions(native.path).complete
    native.rows.append(metadata(native, kind, **fields))
    native.flush()

    state = claude.state(native.path)
    found = claude.inputs(native.path)
    assert state.turn_open is False and state.pending_tools is None
    assert [item.text for item in found] == ['Synthetic task']
    assert found.skipped == [dict(line=4, kind=kind, reason='unknown native data-flow metadata')]
    history = claude.compactions(native.path)
    # An exact data-flow-records envelope is counted without its items. Any other envelope, and the other
    # data-flow kinds, still refuse.
    exact = (kind == 'data-flow-records' and set(fields) <= {'records', 'snapshot'}
             and isinstance(fields.get('records'), list) and fields.get('snapshot', True) is True)
    if exact:
        assert history.reason is None and history.count == 0
    else:
        assert history.count is None
    with pytest.raises(ValueError, match='unknown native data-flow metadata'):
        claude.person_inputs(native.path, ())


@pytest.mark.parametrize('position', [0, 3])
def test_metadata_cannot_establish_a_transcript_owner(tmp_path, position):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    row = metadata(native, 'data-flow-records', records=[])
    native.rows.insert(position, row)
    native.flush()
    assert claude.state(native.path).pending_tools == ()
    assert claude.compactions(native.path).complete

    row['sessionId'] = 'other-conversation'
    native.flush()
    assert claude.state(native.path).pending_tools is None
    assert claude.compactions(native.path).count is None
    assert [item.text for item in claude.inputs(native.path)] == ['Synthetic task']


def test_metadata_still_uses_the_bounded_full_reader_for_a_large_row(tmp_path, monkeypatch):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    before = claude.compactions(native.path)
    items = [dict(response_id=f'msg_Synthetic{i}') for i in range(128)]
    native.rows.append(metadata(native, 'data-flow-records', records=items))
    native.flush()
    monkeypatch.setattr(claude_record, 'ROW_BYTES', 1024)
    state = claude.state(native.path)
    assert state.projection_usage.compatibility
    assert state.pending_tools == ()
    history = claude.compactions(native.path)
    assert history.extent == native.path.stat().st_size
    assert history.matches_prefix(before.extent, before.digest)


def test_metadata_does_not_close_an_open_turn_or_identify_a_record(tmp_path):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    note = metadata(native, 'data-flow-incomplete', codes=[9])
    native.rows.append(note)
    native.flush()
    state = claude.state(native.path)
    assert state.turn_open is True and not state.completed_turns
    assert not claude.compactions(native.path).complete

    native.rows[:] = [note]
    native.flush()
    with pytest.raises(claude_record.record_file.RecordError, match='no Claude Code entries'):
        claude.state(native.path)
    assert claude.compactions(native.path).conversation is None


@pytest.mark.parametrize('version', [True, 2, '1'])
def test_unmeasured_metadata_schema_versions_stay_unknown(tmp_path, version):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    row = metadata(native, 'data-flow-records', records=[])
    row['v'] = version
    native.rows.append(row)
    native.flush()
    assert claude.state(native.path).pending_tools is None
    assert claude.compactions(native.path).count is None
    assert claude.inputs(native.path).skipped


def remote_control_startup(session):
    url = 'https://example.invalid/synthetic-bridge'
    leaf = 'synthetic-bridge-status'
    event = dict(tool_name='RemoteControlLinked', event_id='event_00000000-0000-4000-8000-000000000001')
    return [
        dict(type='custom-title', sessionId=session, customTitle='Synthetic seat'),
        dict(type='agent-name', sessionId=session, agentName='Synthetic seat'),
        dict(type='mode', sessionId=session, mode='normal'),
        dict(type='permission-mode', sessionId=session, permissionMode='bypassPermissions'),
        dict(type='session-owner', sessionId=session, accountUuid='synthetic-account',
             organizationUuid='synthetic-organization'),
        dict(type='bridge-session', sessionId=session, bridgeSessionId='synthetic-bridge', lastSequenceNum=0,
             ownerAccountUuid='synthetic-account', ownerOrganizationUuid='synthetic-organization'),
        dict(type='system', subtype='bridge_status', sessionId=session, uuid=leaf, parentUuid=None,
             isSidechain=False, version='2.1.331', dataFlowOn=True, userType='external', entrypoint='cli',
             cwd='/synthetic/workspace', gitBranch='HEAD', isMeta=False, url=url, timestamp='2030-01-01T00:00:00Z',
             content=f'/remote-control is active · Continue here, on your phone, or at {url}'),
        dict(type='data-flow-records', v=1, sessionId=session, records=[event], snapshot=True),
    ]


def test_remote_control_startup_keeps_the_root_idle_across_appends(tmp_path):
    record = tmp_path / 'synthetic-session.jsonl'
    rows = remote_control_startup(record.stem)
    record.write_text(''.join(json.dumps(row) + '\n' for row in rows[:7]))
    for row in [rows[7], dict(type='file-history-snapshot', isSnapshotUpdate=False),
                dict(type='atis-latch', sessionId=record.stem, atis='')]:
        assert claude.state(record).pending_tools == ()
        assert not claude.inputs(record).skipped
        with record.open('a') as stream:
            stream.write(json.dumps(row) + '\n')

    state = claude.state(record)
    assert state.turn_open is False and state.pending_tools == () and state.queue_error is None
    assert not state.completed_turns and not state.active_tools
    found = claude.inputs(record)
    assert not found and not found.skipped
    assert claude.person_inputs(record, ()) == []

    # Ordinary tool evidence still opens a turn after the startup and stays pending.
    native = Native(tmp_path / 'ordinary.jsonl', 'claude', conversation=record.stem)
    native.call()
    with record.open('a') as stream:
        for row in native.rows:
            stream.write(json.dumps(row) + '\n')
    state = claude.state(record)
    assert state.turn_open is True and state.pending_tools == ('Bash',)


@pytest.mark.parametrize('stripped', [False, True])
def test_remote_control_checkpoint_uses_ordinary_metadata_and_continuation_stays_unknown(tmp_path, stripped):
    record = tmp_path / 'synthetic-session.jsonl'
    rows = remote_control_startup(record.stem)
    checkpoint = dict(type='last-prompt', leafUuid=rows[6]['uuid'], sessionId=record.stem)
    record.write_text(''.join(json.dumps(row) + '\n' for row in [*rows, checkpoint]))

    assert claude.state(record).pending_tools == ()
    assert not claude.inputs(record).skipped
    assert claude.person_inputs(record, ()) == []

    continuation = rows[7]['records'][0]
    if stripped:
        continuation = dict(tool_name='<str 19>', event_id='<str 42>')
    with record.open('a') as stream:
        stream.write(json.dumps(dict(type='data-flow-records', v=1, sessionId=record.stem,
                                     records=[dict(continuation, no_message=True)])) + '\n')

    assert claude.state(record).pending_tools is None
    assert claude.inputs(record).skipped == [
        dict(line=10, kind='data-flow-records', reason='unknown native data-flow metadata'),
    ]
    with pytest.raises(ValueError, match='unknown native data-flow metadata'):
        claude.person_inputs(record, ())


@pytest.mark.parametrize(('index', 'changes', 'unknown_line'), [
    # Since 2 December (2 December 2026) the bridge link is bookkeeping wherever it stands: a startup whose other rows do
    # not match leaves the link row read as no input (None); a row that is not the measured link stays unknown.
    (5, {'lastSequenceNum': 1}, None),
    (6, {'version': '2.1.317'}, None),
    (6, {'entrypoint': 'sdk'}, None),
    (6, {'parentUuid': 'prior-turn'}, None),
    (6, {'isSidechain': True}, None),
    (6, {'sessionId': 'other-session'}, None),
    (7, {'snapshot': False}, 8),
    (7, {'agentId': 'child'}, 8),
    (7, {'sessionId': 'other-session'}, None),
    (7, {'records': [{'tool_name': 'RemoteControlInput', 'event_id':
                      'event_00000000-0000-4000-8000-000000000001'}]}, 8),
    (7, {'records': [{'tool_name': 'RemoteControlLinked', 'event_id': 'event_other'}]}, 8),
])
def test_unmatched_remote_control_startup_keeps_metadata_unknown(tmp_path, index, changes, unknown_line):
    record = tmp_path / 'synthetic-session.jsonl'
    rows = remote_control_startup(record.stem)
    rows[index].update(changes)
    record.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    if unknown_line is None:  # the link alone: bookkeeping, no input, the quiet time reads
        assert not claude.inputs(record).skipped
        claude.person_inputs(record, ())
        return
    assert claude.state(record).pending_tools is None
    assert claude.inputs(record).skipped[0] == dict(line=unknown_line, kind='data-flow-records',
                                                   reason='unknown native data-flow metadata')
    with pytest.raises(ValueError, match='unknown native data-flow metadata'):
        claude.person_inputs(record, ())


@pytest.mark.parametrize('other_context', ['different-file', 'after-a-turn'])
def test_remote_control_startup_requires_the_current_root_prefix(tmp_path, other_context):
    record = tmp_path / 'synthetic-session.jsonl'
    rows = remote_control_startup(record.stem)
    if other_context == 'different-file':
        record = tmp_path / 'other-session.jsonl'
    else:
        native = Native(record, 'claude', conversation=record.stem)
        native.finish()
        rows = [*native.rows, *rows]
    record.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    # Since 2 December (2 December 2026) the bridge link outside its startup is bookkeeping too: no input, no skip.
    assert not claude.inputs(record).skipped
    claude.person_inputs(record, ())


EVENT = 'event_00000000-0000-4000-8000-0000000000{:02d}'
MEMORY = 'synthetic-memory-' + 'a' * 38  # the measured class: 55 of '-', digits, '_' and lower case


@pytest.mark.parametrize('fields', [
    # D: the program's own memory write beside an ordinary response entry
    {'records': [{'event_id': EVENT.format(1), 'touched': {'action': 'write', 'id': MEMORY, 'kind': 'memory'}},
                 {'listed': ['msg_SyntheticOld'], 'mark_sent_by': 'synthetic-session', 'response_id': 'msg_SyntheticNew'}]},
    # C: a tool event restated in a compaction snapshot
    {'snapshot': True, 'records': [{'event_id': EVENT.format(2), 'tool_name': 'Read'}]},
    # The 2.1.331 snapshot tool-use names
    {'snapshot': True, 'records': [{'tool_name': name, 'tool_use_id': f'toolu_Synthetic{i}'}
                                   for i, name in enumerate(('Read', 'SendUserFile', 'Write'))]},
])
def test_measured_331_metadata_carries_no_input(tmp_path, fields):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    native.rows.append(metadata(native, 'data-flow-records', **fields))
    native.flush()
    found = claude.inputs(native.path)
    assert [item.text for item in found] == ['Synthetic task'] and not found.skipped
    assert claude.state(native.path).pending_tools == ()
    assert claude.compactions(native.path).count == 0
    assert len(claude.person_inputs(native.path, ())) == 1


REMOTE_INPUT = {'event_id': EVENT.format(3), 'tool_name': 'RemoteControlInput'}
RESPONSE = {'mark_sent_by': 'synthetic-session', 'response_id': 'msg_SyntheticNew'}


def memory(event=EVENT.format(5), **touched):
    return {'event_id': event, 'touched': {'action': 'write', 'id': MEMORY, 'kind': 'memory', **touched}}


SHORT_MEMORY = memory(id=MEMORY[:42])
SOURCE_SESSION = dict(type='claude_code_session', id=EVENT.format(8).removeprefix('event_'))
SESSION_EVENT = dict(event_id=EVENT.format(6), source=SOURCE_SESSION)
UNKNOWN_EVENT = dict(event_id=EVENT.format(7), source=dict(type='unknown', id=None))
LISTED_RESPONSE = dict(listed=['msg_SyntheticOld'], response_id='msg_SyntheticNew')
READ_EVENT = dict(event_id=EVENT.format(4), tool_name='Read')
LINK = {'event_id': EVENT.format(1), 'tool_name': 'RemoteControlLinked'}
# The program's record of its own WebSearch call (measured on 2.1.331): the call's id and one result count.
WEB = {'tool_name': 'WebSearch', 'tool_use_id': 'toolu_SyntheticWeb', 'web': [[3]]}
REMOTE_INPUT = {'event_id': EVENT.format(2), 'tool_name': 'RemoteControlInput'}


MEASURED_RECORDS = [
    pytest.param([dict(tool_name='Edit', tool_use_id='toolu_SyntheticEdit'),
                  dict(tool_name='ToolSearch', tool_use_id='toolu_SyntheticSearch')], True, id='snapshot-tool-uses'),
    pytest.param([dict(tool_name='SyntheticUnseenTool', tool_use_id='toolu_SyntheticUnseen'),
                  dict(event_id=EVENT.format(9), tool_name='SyntheticUnseenTool')], True, id='snapshot-unseen-tool'),
    pytest.param([READ_EVENT, SESSION_EVENT, UNKNOWN_EVENT, SHORT_MEMORY, LISTED_RESPONSE], True,
                 id='snapshot-events'),
    pytest.param([READ_EVENT, LISTED_RESPONSE], False, id='read-and-response'),
    pytest.param([LISTED_RESPONSE, READ_EVENT], False, id='response-and-read'),
    pytest.param([SHORT_MEMORY], False, id='memory'),
    pytest.param([LISTED_RESPONSE, SHORT_MEMORY], False, id='response-and-memory'),
    pytest.param([SESSION_EVENT], False, id='session-source'),
    pytest.param([SESSION_EVENT, LISTED_RESPONSE], False, id='session-source-and-response'),
    pytest.param([UNKNOWN_EVENT], False, id='unknown-source'),
    pytest.param([UNKNOWN_EVENT, LISTED_RESPONSE], False, id='unknown-source-and-response'),
    # Measured on 2.1.331 records since: a memory write of a third length, a server-only event, two update events.
    pytest.param([memory(id=MEMORY[:49]), LISTED_RESPONSE], False, id='memory-49-and-response'),
    pytest.param([dict(event_id=EVENT.format(11), server=dict(type='unknown')), LISTED_RESPONSE], False,
                 id='unknown-server-and-response'),
    pytest.param([LISTED_RESPONSE, SHORT_MEMORY, UNKNOWN_EVENT], False, id='response-and-two-updates'),
    pytest.param([memory(id=MEMORY[:49]), dict(event_id=EVENT.format(11), server=dict(type='unknown'))], True,
                 id='snapshot-memory-49-and-server'),
    # Measured on 2.1.331 since: a listed response sent by the row's own session, beside a memory write of 42 or Read.
    pytest.param([SHORT_MEMORY, dict(LISTED_RESPONSE, mark_sent_by='synthetic-conversation')], False,
                 id='memory-42-and-sent-response'),
    pytest.param([READ_EVENT, dict(LISTED_RESPONSE, mark_sent_by='synthetic-conversation')], False,
                 id='read-and-sent-response'),
    pytest.param([UNKNOWN_EVENT, READ_EVENT, LISTED_RESPONSE], False, id='unknown-source-read-and-response'),
]


@pytest.mark.parametrize(('records', 'snapshot'), MEASURED_RECORDS)
def test_331_snapshot_and_update_metadata_preserves_compaction_and_input(tmp_path, records, snapshot):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    native.compact()
    before = claude.compactions(native.path)
    assert before.count == 1
    inputs = claude.inputs(native.path)
    person = claude.person_inputs(native.path, ())
    fields = dict(records=records, snapshot=True) if snapshot else dict(records=records)
    row = metadata(native, 'data-flow-records', **fields)
    with native.path.open('a') as stream:
        stream.write(json.dumps(row) + '\n')

    after = claude.compactions(native.path)
    assert after.reason is None and after.count == 1 and after.complete
    assert after.frontier == before.frontier and after.turn == before.turn
    assert after.matches_prefix(before.extent, before.digest)
    found = claude.inputs(native.path)
    assert found == inputs and not found.skipped
    assert claude.person_inputs(native.path, ()) == person
    json_record._snapshots.clear()
    assert claude.compactions(native.path) == after
    cold = claude.inputs(native.path)
    assert cold == inputs and not cold.skipped


@pytest.mark.parametrize(('records', 'snapshot'), MEASURED_RECORDS)
def test_331_data_flow_metadata_leaves_a_real_queued_prompt_pending(tmp_path, records, snapshot):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    queued = 'Synthetic queued prompt'
    at = native.rows[-1]['timestamp']
    native.rows.append(dict(type='queue-operation', sessionId=native.conversation, timestamp=at,
                            operation='enqueue', content=queued))
    native.flush()
    before = claude.state(native.path)
    inputs = claude.inputs(native.path)
    person = claude.person_inputs(native.path, ())
    assert before.queued == (queued,) and before.pending_tools == () and before.queue_error is None
    assert [(item.text, item.kind) for item in inputs] == [('Synthetic task', 'accepted'), (queued, 'queued')]

    fields = dict(records=records, snapshot=True) if snapshot else dict(records=records)
    with native.path.open('a') as stream:
        stream.write(json.dumps(metadata(native, 'data-flow-records', **fields)) + '\n')

    state = claude.state(native.path)
    assert state.queued == before.queued and state.queue_error is None
    assert state.pending_tools == () and state.active_tools == before.active_tools
    assert state.consumed == before.consumed and state.completed_turns == before.completed_turns
    assert state.turn_open is before.turn_open
    found = claude.inputs(native.path)
    assert found == inputs and not found.skipped
    assert claude.person_inputs(native.path, ()) == person


@pytest.mark.parametrize('with_response', [False, True], ids=['alone', 'paired'])
@pytest.mark.parametrize('damage', [
    dict(sessionId='foreign-session'),
    dict(records=[dict(SESSION_EVENT, source=dict(SOURCE_SESSION, type='unmeasured'))]),
    dict(extra=True),
], ids=['foreign-session', 'unknown-source-type', 'extra-key'])
def test_two_automatic_boundaries_across_measured_data_flow_updates(tmp_path, monkeypatch, with_response, damage):
    monkeypatch.setattr(json_record, '_KEEP_ROWS', False)
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()

    def summary(anchor):
        row = native.add('user', isCompactSummary=True, message=dict(role='user', content='Synthetic summary'))
        row['uuid'] = native.previous = anchor
        native.flush()

    native.compact()
    native.rows[-1]['version'] = '2.1.317'
    summary('synthetic-first-summary')
    before = claude.compactions(native.path)
    assert before.count == 1
    reader = claude._Reader
    interpreter = claude_record.parse(native.path).interpreters[reader][0]

    response = [LISTED_RESPONSE] if with_response else []
    notes = [metadata(native, 'data-flow-records', records=items) for items in (
        [SHORT_MEMORY, *response], [SESSION_EVENT, *response], [UNKNOWN_EVENT, LISTED_RESPONSE],
    )]
    native.rows.extend(notes)
    with native.path.open('a') as stream:
        for note in notes:
            stream.write(json.dumps(note) + '\n')
    after = claude.compactions(native.path)
    assert claude_record.parse(native.path).interpreters[reader][0] is interpreter
    assert after.count == 1 and after.frontier == before.frontier
    assert after.state.pending_tools == ()
    assert not claude.inputs(native.path).skipped

    native.begin('Synthetic work after the first compaction')
    native.finish()
    candidate_boundary(native, 'auto', anchor='synthetic-second-summary', form='precomputed')
    summary('synthetic-second-summary')
    warm = claude.compactions(native.path)
    assert warm.count == 2 and warm.matches_prefix(before.extent, before.digest)
    assert claude_record.parse(native.path).interpreters[reader][0] is interpreter
    json_record._snapshots.clear()
    assert claude.compactions(native.path) == warm

    notes[1].update(damage)
    native.flush()
    # A different item list keeps the exact envelope, so the two boundaries still count. A foreign session or an
    # extra key does not.
    expected = 2 if 'records' in damage else None
    assert claude.compactions(native.path).count == expected
    json_record._snapshots.clear()
    assert claude.compactions(native.path).count == expected


@pytest.mark.parametrize('raw', ['{"type":"unmeasured-native-row"}\n', '{broken}\n', '[]\n', '{"type":'])
def test_damaged_or_unknown_append_leaves_cold_and_carried_counts_unknown(tmp_path, raw):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    native.compact()
    assert claude.compactions(native.path).count == 1
    with native.path.open('a') as stream:
        stream.write(raw)
    assert claude.compactions(native.path).count is None
    json_record._snapshots.clear()
    assert claude.compactions(native.path).count is None


@pytest.mark.parametrize(('records', 'snapshot'), [
    # E stays with its joins until measured: a person's Remote Control input is never plain metadata.
    ([REMOTE_INPUT], False),
    ([REMOTE_INPUT], True),
    ([REMOTE_INPUT, SHORT_MEMORY], True),
    ([REMOTE_INPUT, SHORT_MEMORY], False),
    ([REMOTE_INPUT, RESPONSE, {'tool_name': 'Write', 'tool_use_id': 'toolu_Synthetic'}], True),
    ([{'event_id': EVENT.format(1), 'tool_name': 'RemoteControlLinked', 'no_message': True}], False),
    # The bridge link's near misses (the link alone, beside responses, and in a snapshot are bookkeeping, below).
    ([LINK, LINK], False),  # two links in one row
    ([LINK, SHORT_MEMORY], False),  # a link beside a memory write
    ([LINK, READ_EVENT], False),  # a link beside a tool event
    ([LINK, REMOTE_INPUT], False),  # a link beside a Remote Control input
    ([dict(LINK, extra=True)], False),
    ([dict(LINK, event_id='event_other')], False),
    ([dict(LINK, extra=True)], True),
    ([REMOTE_INPUT, REMOTE_INPUT, RESPONSE], False),  # not the measured mixed form: two inputs
    ([REMOTE_INPUT, RESPONSE, {'tool_name': 'Write', 'tool_use_id': 'toolu_Synthetic'}], False),
    ([READ_EVENT, RESPONSE], False),  # a tool event is bookkeeping only alone in its row
    ([READ_EVENT, READ_EVENT], False),
    ([dict(READ_EVENT, tool_name='RemoteControlInput')], False),
    ([dict(READ_EVENT, tool_name='mcp__synthetic__tool')], False),  # not a native tool's name
    ([dict(READ_EVENT, tool_name='read')], False),
    ([READ_EVENT, dict(LISTED_RESPONSE, listed=[None])], False),
    ([READ_EVENT, dict(LISTED_RESPONSE, response_id='invalid')], False),
    ([READ_EVENT, dict(LISTED_RESPONSE, mark_sent_by='synthetic-session')], False),
    ([READ_EVENT, LISTED_RESPONSE, LISTED_RESPONSE], False),
    ([dict(READ_EVENT, tool_name='Edit'), LISTED_RESPONSE], False),
    ([{'tool_name': 'Write', 'tool_use_id': 'toolu_Synthetic'}], False),  # a tool-use entry outside a snapshot
    ([{'tool_name': '', 'tool_use_id': 'toolu_Synthetic'}], True),
    ([{'tool_name': 1, 'tool_use_id': 'toolu_Synthetic'}], True),
    ([{'tool_name': 'Edit', 'tool_use_id': 'toolu_Synthetic', 'extra': True}], True),
    ([dict(READ_EVENT, tool_name='')], True),
    ([dict(READ_EVENT, tool_name=None)], True),
    ([dict(READ_EVENT, event_id='event_other')], True),
    ([dict(READ_EVENT, extra=True)], True),
    ([dict(READ_EVENT, content='Synthetic prompt'), LISTED_RESPONSE], False),
    ([dict(READ_EVENT, operation='enqueue')], True),
    ([dict(SHORT_MEMORY, content='Synthetic prompt')], False),
    ([memory(action='read')], False),
    ([memory(id=MEMORY + 'b')], True),
    ([memory(id=MEMORY.upper())], False),
    ([memory(kind='other')], False),
    ([memory(event='event_other')], False),
    ([memory(id=MEMORY[:41])], True),
    ([memory(id=MEMORY[:42], action='read')], True),
    ([memory(id=MEMORY[:41])], False),
    ([dict(SESSION_EVENT, source=dict(SOURCE_SESSION, extra=True))], False),
    ([dict(SESSION_EVENT, source=dict(SOURCE_SESSION, id='not-a-uuid'))], False),
    ([dict(SESSION_EVENT, event_id='event_other')], False),
    ([dict(SESSION_EVENT, source=dict(SOURCE_SESSION, id='not-a-uuid'))], True),
    ([dict(SESSION_EVENT, source=dict(SOURCE_SESSION, extra=True))], True),
    ([dict(UNKNOWN_EVENT, source=dict(type='unknown', id='unexpected'))], True),
    ([dict(UNKNOWN_EVENT, source=dict(type='unknown', id='unexpected')), LISTED_RESPONSE], False),
    ([SESSION_EVENT, RESPONSE], False),
    ([SESSION_EVENT, LISTED_RESPONSE, LISTED_RESPONSE], False),
    ([SHORT_MEMORY, SESSION_EVENT], False),
    # Near misses of the measured WebSearch record: another tool, a bool, two numbers, an extra key, a mixed remote item.
    ([dict(WEB, tool_name='WebFetch'), RESPONSE], False),
    ([dict(WEB, web=[[True]]), RESPONSE], False),
    ([dict(WEB, web=[[3, 4]]), RESPONSE], False),
    ([dict(WEB, web=[[3], [4]]), RESPONSE], False),
    ([dict(WEB, web=[[-1]]), RESPONSE], False),
    ([dict(WEB, web=[3]), RESPONSE], False),
    ([dict(WEB, extra=1), RESPONSE], False),
    ([dict(WEB, tool_use_id='synthetic-id'), RESPONSE], False),
    ([WEB, REMOTE_INPUT, RESPONSE], False),
    ([WEB, SHORT_MEMORY], False),
    ([WEB], False),  # references alone in a plain row: measured only beside a response
    ([WEB, dict(WEB, tool_use_id='toolu_SyntheticWebTwo')], False),
    ([dict(WEB, tool_name='WebFetch')], True),
    ([dict(WEB, web=[[False]])], True),
    ([WEB, REMOTE_INPUT], True),
])
def test_331_remote_and_unmeasured_entries_stay_unknown(tmp_path, records, snapshot):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    fields = dict(records=records, snapshot=True) if snapshot else dict(records=records)
    native.rows.append(metadata(native, 'data-flow-records', **fields))
    native.flush()
    found = claude.inputs(native.path)
    assert found.skipped == [dict(line=4, kind='data-flow-records', reason='unknown native data-flow metadata')]
    assert claude.state(native.path).pending_tools is None
    reading = claude.compactions(native.path)
    assert reading.reason is None and reading.count == 0  # exact envelope: the count does not read the items
    with pytest.raises(ValueError, match='unknown native data-flow metadata'):
        claude.person_inputs(native.path, ())


def test_the_measured_mixed_remote_input_holds_quiet_time_under_its_own_name(tmp_path):
    from types import SimpleNamespace
    from quarterdeck import person_quiet

    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    native.rows.append(metadata(native, 'data-flow-records', records=[REMOTE_INPUT, RESPONSE]))
    native.flush()
    found = claude.inputs(native.path)
    # The typed root keeps its own proved time; the unbound event is neither dated nor dismissed.
    assert [item.text for item in found] == ['Synthetic task']
    assert found.skipped == [dict(line=4, kind='data-flow-records', reason=claude.MIXED_REMOTE_INPUT)]
    reading = claude.compactions(native.path)
    assert reading.reason is None and reading.count == 0  # the quiet hold is not a compaction
    with pytest.raises(ValueError, match='Remote Control input of unknown time'):
        claude.person_inputs(native.path, ())
    from datetime import datetime, timezone
    launch = SimpleNamespace(pane='%1', pid=1, at='2026-11-24T00:00:00+00:00', harness='claude', version='2.1.331')
    seat = SimpleNamespace(launched=lambda: launch, record=lambda: native.path, harness=claude.ClaudeHarness())
    fact = person_quiet.read(seat, datetime.now(timezone.utc))
    assert fact['at'] is None and fact['reason'] == claude.MIXED_REMOTE_INPUT


def test_the_mixed_remote_input_is_a_named_move_hold_in_the_record_reading(tmp_path):
    from quarterdeck import idle

    native = Native(tmp_path / 'synthetic-session.jsonl', 'claude', conversation='synthetic-session')
    native.finish()
    native.rows.append(metadata(native, 'data-flow-records', records=[REMOTE_INPUT, RESPONSE]))
    native.flush()
    state = claude.state(native.path)
    assert state.input_hold == claude.MIXED_REMOTE_INPUT
    assert idle.check(state) == idle.Hold('input-unknown', claude.MIXED_REMOTE_INPUT)
    native.rows[-1] = metadata(native, 'data-flow-records', records=[REMOTE_INPUT, REMOTE_INPUT, RESPONSE])
    native.flush()
    assert getattr(claude.state(native.path), 'input_hold', None) is None  # other unknown rows: the generic reason


@pytest.mark.parametrize(('records', 'snapshot'), [
    ([LINK], False),  # the bridge linking again, mid-conversation
    ([LINK, RESPONSE], False),
    ([RESPONSE, LINK, RESPONSE], False),
    ([LINK], True),  # a compaction snapshot restating the link
    ([LINK, RESPONSE, {'tool_name': 'Write', 'tool_use_id': 'toolu_Synthetic'}], True),
    ([READ_EVENT], False),  # one native tool event alone in its row
    ([dict(READ_EVENT, tool_name='WebFetch')], False),
    # The program's record of its WebSearch calls, beside response items, and in a compaction snapshot.
    ([WEB, RESPONSE], False),
    ([WEB, dict(WEB, tool_use_id='toolu_SyntheticWebTwo', web=[[0]]), RESPONSE, LISTED_RESPONSE], False),
    ([WEB], True),
    ([dict(tool_name='Bash', tool_use_id='toolu_SyntheticBash'), WEB, LINK, RESPONSE], True),
])
def test_the_measured_bookkeeping_rows_read_as_metadata_never_as_input(tmp_path, records, snapshot):
    """The two shapes of 2 December's diagnosis: no input in them, so nothing is skipped, the quiet time reads, the tool
    state and the count stay known. The person's own typed input is still dated."""
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    before = claude.person_inputs(native.path, ())
    fields = dict(records=records, snapshot=True) if snapshot else dict(records=records)
    native.rows.append(metadata(native, 'data-flow-records', **fields))
    native.flush()
    assert not claude.inputs(native.path).skipped
    assert claude.person_inputs(native.path, ()) == before, 'bookkeeping, never an input of the person'
    assert claude.state(native.path).pending_tools is not None
    assert claude.compactions(native.path).count is not None


def test_a_remote_control_input_beside_a_link_still_stays_unknown(tmp_path):
    """The phone's input is never taken for bookkeeping, whatever stands beside it."""
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    native.rows.append(metadata(native, 'data-flow-records', records=[LINK, REMOTE_INPUT]))
    native.flush()
    with pytest.raises(ValueError):
        claude.person_inputs(native.path, ())


@pytest.mark.parametrize(('records', 'label'), [
    ([dict(READ_EVENT, extra=True)], 'data-flow-records'),
    ([REMOTE_INPUT], 'data-flow-records: RemoteControlInput'),
    ([dict(LINK, extra=True)], 'data-flow-records: RemoteControlLinked'),
    ([dict(READ_EVENT, tool_name='Synthetic <name> a record wrote', extra=True)], 'data-flow-records'),
    ([LINK, REMOTE_INPUT], 'data-flow-records'),  # two event names: the kind alone
])
def test_the_quiet_time_says_the_desks_line_with_a_fixed_label(tmp_path, records, label):
    """The desk's words, and in brackets the row's kind, or its one Remote Control event: never a name a record wrote."""
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from quarterdeck import person_quiet

    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    native.rows.append(metadata(native, 'data-flow-records', records=records))
    native.flush()
    harness = claude.ClaudeHarness()
    with pytest.raises(ValueError) as raised:
        harness.person_inputs(native.path, ())
    reason = str(raised.value)
    assert reason == f'its record has a row of a kind the ship does not know yet [{label}]'
    assert person_quiet._known(SimpleNamespace(harness=harness), reason)
    line = person_quiet.describe(dict(at=None, reason=reason), datetime.now(timezone.utc))
    assert line == f"person's quiet time unknown: its record has a row of a kind the ship does not know yet [{label}]"
    with pytest.raises(ValueError, match='unknown native data-flow metadata'):  # the reader's own reason is unchanged
        claude.person_inputs(native.path, ())


def test_every_label_the_line_may_carry_is_a_known_reason():
    from types import SimpleNamespace
    from quarterdeck import person_quiet
    seat = SimpleNamespace(harness=claude.ClaudeHarness())
    assert len(claude.UNKNOWN_ROW_REASONS) == 6
    assert all(person_quiet._known(seat, reason) for reason in claude.UNKNOWN_ROW_REASONS)
    assert not person_quiet._known(seat, claude.UNKNOWN_ROW + ' [anything else]')


@pytest.mark.parametrize('tool_name', [['RemoteControlInput'], {'name': 'RemoteControlInput'}, 7, None],
                         ids=['list', 'dict', 'number', 'null'])
def test_an_odd_tool_name_in_an_unmeasured_row_gives_the_kind_alone_and_never_raises(tmp_path, tool_name):
    """A reader never fails on a record's odd field: an unhashable or other non-string tool_name in an unmeasured row
    gives the row's kind alone, and the quiet time reads unknown in its fixed words."""
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from quarterdeck import person_quiet

    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    native.rows.append(metadata(native, 'data-flow-records', records=[
        dict(event_id=EVENT.format(5), tool_name=tool_name), REMOTE_INPUT]))
    native.flush()
    harness = claude.ClaudeHarness()
    with pytest.raises(ValueError) as raised:
        harness.person_inputs(native.path, ())
    assert str(raised.value) == f'{claude.UNKNOWN_ROW} [data-flow-records]'
    launched = SimpleNamespace(pane='%1', pid=1, at='2032-01-01T00:00:00+00:00', harness='claude')
    seat = SimpleNamespace(harness=harness, launched=lambda: launched, record=lambda: native.path)
    fact = person_quiet.read(seat, datetime.now(timezone.utc))  # the caller: unknown, with the fixed words
    assert fact['at'] is None and fact['reason'] == f'{claude.UNKNOWN_ROW} [data-flow-records]'
