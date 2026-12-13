"""Three more of the program's bookkeeping forms in data-flow rows, as measured on Claude Code 2.1.331 records.

The program's memory write with an id of a third measured length, 49; an event naming only a server of type 'unknown';
and one response reference beside two update events. The rows carry no program version: they are gated, as every
earlier data-flow form, by their own v=1, exact key sets, types, lengths and fixed values. Every item here is a
generated stand-in of a measured form; no identifier is a real one."""

import pytest

from quarterdeck.harness import claude

from .test_claude_data_flow_metadata import (
    LISTED_RESPONSE, MEMORY, READ_EVENT, REMOTE_INPUT, RESPONSE, SESSION_EVENT, SHORT_MEMORY, UNKNOWN_EVENT, memory)
from .test_claude_data_flow_tool_forms import _readings, _record

MEMORY_49 = memory(id=MEMORY[:49])
SERVER = {'event_id': 'event_00000000-0000-4000-8000-000000000011', 'server': {'type': 'unknown'}}
FORMS = {
    'memory-49': [MEMORY_49],
    'memory-49-response': [MEMORY_49, LISTED_RESPONSE],
    'server-response': [SERVER, LISTED_RESPONSE],
    'response-two-updates': [LISTED_RESPONSE, SHORT_MEMORY, UNKNOWN_EVENT],
    'response-two-updates-49': [MEMORY_49, LISTED_RESPONSE, UNKNOWN_EVENT],
}

ACCEPTED = [
    # Each measured plain row.
    *(pytest.param(records, False, id=name) for name, records in FORMS.items()),
    pytest.param([LISTED_RESPONSE, SERVER], False, id='response-server'),
    pytest.param([MEMORY_49, memory(), LISTED_RESPONSE], False, id='memory-49-beside-55-response'),
    pytest.param([UNKNOWN_EVENT, SHORT_MEMORY, LISTED_RESPONSE], False, id='two-updates-response'),
    # Restated in a compaction snapshot, alone and beside the bookkeeping already known.
    pytest.param([MEMORY_49], True, id='snapshot-memory-49'),
    pytest.param([SERVER], True, id='snapshot-server'),
    pytest.param([{'tool_name': 'Bash', 'tool_use_id': 'toolu_SyntheticBash'}, MEMORY_49, memory(), SHORT_MEMORY,
                  SERVER, UNKNOWN_EVENT, READ_EVENT, RESPONSE], True, id='snapshot-composition'),
]


@pytest.mark.parametrize(('records', 'snapshot'), ACCEPTED)
def test_the_measured_forms_are_bookkeeping_and_add_no_input_receipt_queue_or_compaction(tmp_path, records, snapshot):
    native, before = _record(tmp_path, records, snapshot)
    after = _readings(native.path)
    assert after == before, 'bookkeeping: no input, receipt, queue operation, tool state or compaction'
    assert claude.data_flow_metadata(native.rows[-1])


@pytest.mark.parametrize('records', FORMS.values(), ids=FORMS.keys())
def test_a_person_typing_after_a_measured_form_is_still_dated(tmp_path, records):
    native, before = _record(tmp_path, records, False)
    native.begin('Synthetic later prompt')
    native.finish()
    assert len(claude.person_inputs(native.path, ())) == len(before['person']) + 1


@pytest.mark.parametrize('records', FORMS.values(), ids=FORMS.keys())
def test_a_remote_control_input_beside_a_measured_form_stays_unknown(tmp_path, records):
    native, _ = _record(tmp_path, [*records, REMOTE_INPUT], False)
    with pytest.raises(ValueError):
        claude.person_inputs(native.path, ())


REFUSED = [
    # The memory write: only the measured lengths and its fixed fields.
    pytest.param([memory(id=MEMORY[:48])], id='memory-48'),
    pytest.param([memory(id=MEMORY[:50])], id='memory-50'),
    pytest.param([memory(id=MEMORY[:49].upper())], id='memory-49-upper'),
    pytest.param([memory(id=MEMORY[:48] + '.')], id='memory-49-other-class'),
    pytest.param([memory(id=MEMORY[:49], action='read')], id='memory-49-read'),
    pytest.param([memory(id=MEMORY[:49], kind='artifact')], id='memory-49-other-kind'),
    pytest.param([memory(event='event_other', id=MEMORY[:49])], id='memory-49-foreign-event'),
    pytest.param([dict(MEMORY_49, extra=True)], id='memory-49-extra-key'),
    pytest.param([MEMORY_49, REMOTE_INPUT], id='memory-49-remote-input'),
    # The server event: measured only beside one response reference.
    pytest.param([SERVER], id='server-alone'),
    pytest.param([dict(SERVER, server={'type': 'anthropic'}), LISTED_RESPONSE], id='server-anthropic'),
    pytest.param([dict(SERVER, server={'type': 'unknown', 'id': None}), LISTED_RESPONSE], id='server-with-id'),
    pytest.param([dict(SERVER, server={}), LISTED_RESPONSE], id='server-empty'),
    pytest.param([dict(SERVER, server='unknown'), LISTED_RESPONSE], id='server-text'),
    pytest.param([dict(SERVER, event_id='event_other'), LISTED_RESPONSE], id='server-foreign-event'),
    pytest.param([dict(SERVER, tool_name='Read'), LISTED_RESPONSE], id='server-extra-key'),
    pytest.param([SERVER, RESPONSE], id='server-response-sent-by'),
    pytest.param([SERVER, LISTED_RESPONSE, LISTED_RESPONSE], id='server-two-responses'),
    pytest.param([SERVER, SERVER, LISTED_RESPONSE], id='two-servers-response'),
    pytest.param([SERVER, SHORT_MEMORY, LISTED_RESPONSE], id='server-memory-response'),
    # One response beside two update events: exactly a memory write of 42 or 49 and an event of unknown source.
    pytest.param([LISTED_RESPONSE, memory(), UNKNOWN_EVENT], id='two-updates-memory-55'),
    pytest.param([LISTED_RESPONSE, SHORT_MEMORY, SESSION_EVENT], id='two-updates-session-source'),
    pytest.param([LISTED_RESPONSE, SHORT_MEMORY, SHORT_MEMORY], id='two-memory-writes'),
    pytest.param([LISTED_RESPONSE, UNKNOWN_EVENT, UNKNOWN_EVENT], id='two-unknown-sources'),
    pytest.param([RESPONSE, SHORT_MEMORY, UNKNOWN_EVENT], id='two-updates-response-sent-by'),
    pytest.param([LISTED_RESPONSE, LISTED_RESPONSE, SHORT_MEMORY, UNKNOWN_EVENT], id='two-updates-two-responses'),
    pytest.param([SHORT_MEMORY, UNKNOWN_EVENT], id='two-updates-no-response'),
    pytest.param([LISTED_RESPONSE, SHORT_MEMORY, UNKNOWN_EVENT, SERVER], id='two-updates-and-server'),
]


@pytest.mark.parametrize('records', REFUSED)
def test_a_close_variant_stays_unknown(tmp_path, records):
    native, _ = _record(tmp_path, records, False)
    found = claude.inputs(native.path)
    assert found.skipped == [dict(line=4, kind='data-flow-records', reason='unknown native data-flow metadata')]
    assert claude.state(native.path).pending_tools is None
    reading = claude.compactions(native.path)
    assert reading.reason is None and reading.count == 0  # exact envelope: the count does not read the items
    with pytest.raises(ValueError, match='unknown native data-flow metadata'):
        claude.person_inputs(native.path, ())


@pytest.mark.parametrize('records', [
    pytest.param([memory(id=MEMORY[:48])], id='memory-48'),
    pytest.param([memory(id=MEMORY[:49], action='read')], id='memory-49-read'),
    pytest.param([dict(SERVER, server={'type': 'anthropic'})], id='server-anthropic'),
    pytest.param([dict(SERVER, server={'type': 'unknown', 'id': None})], id='server-with-id'),
])
def test_a_close_variant_in_a_snapshot_stays_unknown(tmp_path, records):
    native, _ = _record(tmp_path, [*records, RESPONSE], True)
    reading = claude.compactions(native.path)
    assert reading.reason is None and reading.count == 0
    with pytest.raises(ValueError, match='unknown native data-flow metadata'):
        claude.person_inputs(native.path, ())
