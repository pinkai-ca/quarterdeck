"""The program's own records of its tool calls in data-flow rows, as measured on Claude Code 2.1.331 records.

The rows carry no program version: they are gated, as every earlier data-flow form, by their own v=1, exact key sets,
types and fixed values. Every item here is a generated stand-in of a measured form; no identifier is a real one."""

import pytest

from quarterdeck.harness import claude
from tests.compaction_shapes import Native

from .test_claude_data_flow_metadata import LINK, REMOTE_INPUT, RESPONSE, SHORT_MEMORY, WEB, metadata

UUID = '00000000-0000-4000-8000-00000000000{}'
LISTED = dict(listed=['msg_SyntheticOld'], response_id='msg_SyntheticNew')
SENT = dict(listed=['msg_SyntheticOld'], mark_sent_by='synthetic-session', response_id='msg_SyntheticNew')


def ended(name='Bash', call='toolu_SyntheticEnded'):
    """A native call that ended with no message."""
    return {'tool_name': name, 'tool_use_id': call, 'no_message': True}


FETCH = {'tool_name': 'WebFetch', 'tool_use_id': 'toolu_SyntheticFetch', 'web': [[1, 0, 12]]}
MCP = {'tool_name': 'mcp__synthetic-server__find_docs', 'tool_use_id': 'toolu_SyntheticMcp',
       'mcp_tool_name': 'find_docs', 'server': {'id': UUID.format(1), 'type': 'anthropic'}}
MCP_PUBLISH = dict(MCP, tool_name='mcp__synthetic-artifacts__publish_files', mcp_tool_name='publish_files')


def touched(name='Artifact', action='write', kind='artifact', ident=UUID.format(2), call='toolu_SyntheticTouch'):
    return {'tool_name': name, 'tool_use_id': call, 'touched': {'action': action, 'id': ident, 'kind': kind}}


WROTE = touched()
READ = touched(action='read')
MCP_WROTE = touched('mcp__synthetic-artifacts__publish_files')
MCP_READ_UNNAMED = touched('mcp__synthetic-artifacts__get_artifact', action='read', ident=None)
SESSION = touched('SendMessage', kind='session')
FORMS = [ended(), ended('AskUserQuestion'), FETCH, MCP, WROTE, READ, MCP_WROTE, MCP_READ_UNNAMED, SESSION]


def _readings(path):
    found = claude.inputs(path)
    state = claude.state(path)
    count = claude.compactions(path)
    return dict(person=claude.person_inputs(path, ()), receipts=[(item.text, item.at) for item in found],
                skipped=found.skipped, tools=state.pending_tools, queued=list(state.queued),
                turn_open=state.turn_open, count=count.count, reason=count.reason)


def _record(tmp_path, records, snapshot):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    before = _readings(native.path)
    fields = dict(records=records, snapshot=True) if snapshot else dict(records=records)
    native.rows.append(metadata(native, 'data-flow-records', **fields))
    native.flush()
    return native, before


ACCEPTED = [
    # Each measured form alone in a plain row, and restated in a compaction snapshot.
    *(pytest.param([form], False, id=f'alone-{index}') for index, form in enumerate(FORMS)),
    *(pytest.param([form], True, id=f'snapshot-{index}') for index, form in enumerate(FORMS)),
    # Each combination measured in a plain row.
    pytest.param([WROTE, LISTED], False, id='artifact-write-response'),
    pytest.param([READ, LISTED], False, id='artifact-read-response'),
    pytest.param([FETCH, LISTED], False, id='fetch-response'),
    pytest.param([MCP, SENT], False, id='mcp-response'),
    pytest.param([MCP_PUBLISH, MCP_WROTE, SENT], False, id='mcp-call-touch-response'),
    pytest.param([dict(MCP, tool_name='mcp__synthetic-artifacts__get_artifact', mcp_tool_name='get_artifact'),
                  MCP_READ_UNNAMED, SENT], False, id='mcp-call-read-response'),
    pytest.param([dict(MCP, tool_name='mcp__synthetic-server__get_doc', mcp_tool_name='get_doc'), MCP, LISTED],
                 False, id='two-mcp-response'),
    pytest.param([FETCH, MCP, LISTED], False, id='fetch-mcp-response'),
    pytest.param([FETCH, RESPONSE, WEB], False, id='fetch-websearch-response'),
    pytest.param([ended('AskUserQuestion', 'toolu_SyntheticA'), ended('Bash', 'toolu_SyntheticB'),
                  ended('Edit', 'toolu_SyntheticC'), ended('Read', 'toolu_SyntheticD'),
                  ended('Write', 'toolu_SyntheticE')], False, id='many-ended-calls'),
    # A measured snapshot's composition: the new forms beside the bookkeeping already known.
    pytest.param([{'tool_name': 'Bash', 'tool_use_id': 'toolu_SyntheticBash'}, *FORMS, WEB, LINK, RESPONSE,
                  SHORT_MEMORY], True, id='snapshot-composition'),
]


@pytest.mark.parametrize(('records', 'snapshot'), ACCEPTED)
def test_the_measured_tool_records_are_bookkeeping_and_add_no_input_receipt_queue_or_compaction(
        tmp_path, records, snapshot):
    native, before = _record(tmp_path, records, snapshot)
    after = _readings(native.path)
    assert after == before, 'bookkeeping: no input, receipt, queue operation, tool state or compaction'
    assert claude.data_flow_metadata(native.rows[-1])


@pytest.mark.parametrize('form', FORMS)
def test_a_person_typing_after_a_tool_record_is_still_dated(tmp_path, form):
    native, before = _record(tmp_path, [form], False)
    native.begin('Synthetic later prompt')
    native.finish()
    assert len(claude.person_inputs(native.path, ())) == len(before['person']) + 1


@pytest.mark.parametrize('form', FORMS)
def test_a_remote_control_input_beside_a_tool_record_stays_unknown(tmp_path, form):
    native, _ = _record(tmp_path, [form, REMOTE_INPUT], False)
    with pytest.raises(ValueError):
        claude.person_inputs(native.path, ())


REFUSED = [
    # A call ended with no message.
    pytest.param([dict(ended(), no_message=False)], id='ended-false'),
    pytest.param([dict(ended(), no_message=1)], id='ended-one'),
    pytest.param([ended('RemoteControlInput')], id='ended-remote-input'),
    pytest.param([ended('mcp__synthetic-server__find_docs')], id='ended-mcp'),
    pytest.param([ended('bash')], id='ended-lowercase'),
    pytest.param([dict(ended(), extra=True)], id='ended-extra-key'),
    pytest.param([dict(ended(), tool_use_id='synthetic-id')], id='ended-foreign-id'),
    # WebFetch's three counts.
    pytest.param([dict(FETCH, web=[[1, 0]])], id='fetch-two-counts'),
    pytest.param([dict(FETCH, web=[[1, 0, 12, 3]])], id='fetch-four-counts'),
    pytest.param([dict(FETCH, web=[[1, 0, 12], [1, 0, 12]])], id='fetch-two-lists'),
    pytest.param([dict(FETCH, web=[[1, True, 12]])], id='fetch-bool'),
    pytest.param([dict(FETCH, web=[[1, -1, 12]])], id='fetch-negative'),
    pytest.param([dict(FETCH, web=[[1, 0, '12']])], id='fetch-text'),
    pytest.param([dict(FETCH, tool_name='WebSearch')], id='fetch-as-websearch'),
    pytest.param([dict(FETCH, tool_name='Read')], id='fetch-another-tool'),
    pytest.param([dict(WEB, tool_name='WebFetch'), RESPONSE], id='fetch-with-one-count'),
    # An MCP call.
    pytest.param([dict(MCP, mcp_tool_name='other_tool')], id='mcp-other-tool-name'),
    pytest.param([dict(MCP, tool_name='find_docs')], id='mcp-not-prefixed'),
    pytest.param([dict(MCP, tool_name='mcp__synthetic-server__find__docs')], id='mcp-three-parts'),
    pytest.param([dict(MCP, server={'id': UUID.format(1), 'type': 'unknown'})], id='mcp-server-type'),
    pytest.param([dict(MCP, server={'id': 'synthetic-server', 'type': 'anthropic'})], id='mcp-server-id'),
    pytest.param([dict(MCP, server={'id': UUID.format(1), 'type': 'anthropic', 'name': 'x'})], id='mcp-server-extra'),
    pytest.param([dict(MCP, extra=True)], id='mcp-extra-key'),
    # A call that touched an artifact or a session.
    pytest.param([touched(action='delete')], id='touch-other-action'),
    pytest.param([touched(kind='memory')], id='touch-memory-kind'),
    pytest.param([touched(ident=None)], id='touch-write-without-id'),
    pytest.param([touched(ident='synthetic-artifact')], id='touch-foreign-id'),
    pytest.param([touched('Write')], id='touch-by-another-tool'),
    pytest.param([touched('SendMessage', action='read', kind='session')], id='session-read'),
    pytest.param([touched('Artifact', kind='session')], id='session-by-artifact'),
    pytest.param([touched('SendMessage', kind='session', ident=None)], id='session-without-id'),
    pytest.param([{**WROTE, 'touched': {**WROTE['touched'], 'extra': 1}}], id='touch-extra-field'),
    # Rows: the forms keep company only with responses and measured WebSearch records.
    pytest.param([WROTE, SHORT_MEMORY], id='with-memory-write'),
    pytest.param([WROTE, LINK], id='with-link'),
    pytest.param([WROTE, {'event_id': LINK['event_id'], 'tool_name': 'Read'}], id='with-tool-event'),
    pytest.param([WROTE, {'tool_name': 'Bash', 'tool_use_id': 'toolu_SyntheticBash'}], id='with-plain-tool-use'),
    pytest.param([FETCH, WEB], id='websearch-without-response'),
]


@pytest.mark.parametrize('records', REFUSED)
def test_a_close_variant_stays_unknown(tmp_path, records):
    native, _ = _record(tmp_path, records, False)
    found = claude.inputs(native.path)
    assert found.skipped == [dict(line=4, kind='data-flow-records', reason='unknown native data-flow metadata')]
    assert claude.state(native.path).pending_tools is None
    assert claude.compactions(native.path).count is None
    with pytest.raises(ValueError, match='unknown native data-flow metadata'):
        claude.person_inputs(native.path, ())


@pytest.mark.parametrize('records', [
    pytest.param([dict(ended(), no_message=False)], id='ended-false'),
    pytest.param([dict(FETCH, web=[[1, 0]])], id='fetch-two-counts'),
    pytest.param([dict(MCP, mcp_tool_name='other_tool')], id='mcp-other-tool-name'),
    pytest.param([touched(action='delete')], id='touch-other-action'),
])
def test_a_close_variant_in_a_snapshot_stays_unknown(tmp_path, records):
    native, _ = _record(tmp_path, [*records, RESPONSE], True)
    assert claude.compactions(native.path).count is None
    with pytest.raises(ValueError, match='unknown native data-flow metadata'):
        claude.person_inputs(native.path, ())


@pytest.mark.parametrize('records', [
    # The three other fixed forms the measurement met stay refused here: a memory write's id of an unmeasured length,
    # an event naming only an unknown server type, and a response beside two update events.
    pytest.param([{'event_id': SHORT_MEMORY['event_id'],
                   'touched': {**SHORT_MEMORY['touched'], 'id': 'a' * 49}}, LISTED], id='memory-other-length'),
    pytest.param([{'event_id': SHORT_MEMORY['event_id'], 'server': {'type': 'unknown'}}], id='unknown-server-event'),
    pytest.param([LISTED, {'event_id': SHORT_MEMORY['event_id'],
                           'source': {'type': 'unknown', 'id': None}}, SHORT_MEMORY], id='response-two-updates'),
])
def test_the_other_measured_forms_are_not_taken_by_this_change(tmp_path, records):
    native, _ = _record(tmp_path, records, False)
    with pytest.raises(ValueError, match='unknown native data-flow metadata'):
        claude.person_inputs(native.path, ())
