"""Two more of the program's bookkeeping forms in a data-flow row, as measured on Claude Code 2.1.331 records.

A listed response the program marks as sent by the row's own session (exactly listed, mark_sent_by and response_id),
beside one event: its memory write with an id of 42, or its own Read event. Exactly these two items in a plain row,
in either order, as their listed-response siblings. Every item is a generated stand-in; no identifier is a real one."""

from itertools import permutations

import pytest

from quarterdeck.harness import claude

from .test_claude_data_flow_metadata import (
    LISTED_RESPONSE, MEMORY, READ_EVENT, REMOTE_INPUT, RESPONSE, SESSION_EVENT, SHORT_MEMORY, UNKNOWN_EVENT, memory)
from .test_claude_data_flow_remaining_forms import SERVER
from .test_claude_data_flow_tool_forms import _readings, _record

SESSION = 'synthetic-conversation'  # the generated row's own session (Native's conversation)
SENT = dict(LISTED_RESPONSE, mark_sent_by=SESSION)
# In the order measured: the event first, then the sent response.
FORMS = {'memory-42': [SHORT_MEMORY, SENT], 'read': [READ_EVENT, SENT]}

ACCEPTED = [
    *(pytest.param(list(order), False, id=f'{name}-{index}') for name, form in FORMS.items()
      for index, order in enumerate(permutations(form))),
    pytest.param([SHORT_MEMORY, dict(SENT, listed=[])], False, id='memory-42-nothing-listed'),
    pytest.param([READ_EVENT, dict(SENT, listed=['msg_SyntheticOld', 'msg_SyntheticOlder'])], False,
                 id='read-two-listed'),
    pytest.param(FORMS['read'], True, id='snapshot-read'),
    pytest.param(FORMS['memory-42'], True, id='snapshot-memory-42'),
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
@pytest.mark.parametrize('index', range(3), ids=lambda index: f'at-{index}')
def test_a_remote_control_input_beside_a_measured_form_stays_unknown(tmp_path, records, index):
    records = list(records)
    records.insert(index, REMOTE_INPUT)
    native, _ = _record(tmp_path, records, False)
    with pytest.raises(ValueError):
        claude.person_inputs(native.path, ())


# Not variants here, so not listed: forms the reader took before this change, a sent response alone or beside a
# memory write of 55 or 49 or a bridge link; and a Remote Control input, refused under its own reason (tested above).
REFUSED = [
    # The sent response: exactly listed, mark_sent_by and response_id, marked by the row's own session.
    pytest.param([READ_EVENT, dict(SENT, mark_sent_by='synthetic-other-session')], id='sent-by-another-session'),
    pytest.param([READ_EVENT, {k: v for k, v in SENT.items() if k != 'listed'}], id='sent-not-listed'),
    pytest.param([READ_EVENT, dict(SENT, mark_sent_by='')], id='sent-by-nothing'),
    pytest.param([READ_EVENT, dict(SENT, extra=True)], id='sent-extra-key'),
    pytest.param([READ_EVENT, dict(SENT, listed=[None])], id='sent-listed-not-an-id'),
    pytest.param([READ_EVENT, dict(SENT, response_id='invalid')], id='sent-response-not-an-id'),
    pytest.param([READ_EVENT, RESPONSE], id='response-without-listed'),
    # The event: the memory write of 42 or the Read event, exactly.
    pytest.param([memory(id=MEMORY[:41]), SENT], id='memory-41'),
    pytest.param([memory(id=MEMORY[:42], action='read'), SENT], id='memory-42-read'),
    pytest.param([dict(READ_EVENT, tool_name='Bash'), SENT], id='bash-event'),
    pytest.param([dict(READ_EVENT, tool_name='read'), SENT], id='read-lowercase'),
    pytest.param([dict(READ_EVENT, extra=True), SENT], id='read-extra-key'),
    pytest.param([SESSION_EVENT, SENT], id='session-source-for-event'),
    pytest.param([UNKNOWN_EVENT, SENT], id='unknown-source-for-event'),
    pytest.param([SERVER, SENT], id='server-for-event'),
    # The count: exactly the two.
    pytest.param([READ_EVENT, SHORT_MEMORY, SENT], id='both-events'),
    pytest.param([READ_EVENT, SENT, LISTED_RESPONSE], id='and-listed'),
    pytest.param([SHORT_MEMORY, SENT, UNKNOWN_EVENT], id='and-unknown-source'),
    pytest.param([READ_EVENT, READ_EVENT, SENT], id='two-reads'),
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
