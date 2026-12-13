"""One more of the program's bookkeeping forms in a data-flow row, as measured on Claude Code 2.1.331 records.

One plain row of exactly three items: a response reference with its listed responses, the program's own Read event and
an event of unknown source. The row carries no program version: it is gated, as every earlier data-flow form, by its
own v=1, exact key sets, types and fixed values. Every item here is a generated stand-in of the measured form; no
identifier is a real one."""

from itertools import permutations

import pytest

from quarterdeck.harness import claude

from .test_claude_data_flow_metadata import (
    EVENT, LINK, LISTED_RESPONSE, READ_EVENT, REMOTE_INPUT, RESPONSE, SESSION_EVENT, SHORT_MEMORY, UNKNOWN_EVENT)
from .test_claude_data_flow_remaining_forms import SERVER
from .test_claude_data_flow_tool_forms import _readings, _record

# In the order measured.
FORM = [UNKNOWN_EVENT, READ_EVENT, LISTED_RESPONSE]

ACCEPTED = [
    # The measured row, and its three items in every other order.
    *(pytest.param(list(order), False, id='-'.join(str(FORM.index(item)) for item in order))
      for order in permutations(FORM)),
    pytest.param([UNKNOWN_EVENT, READ_EVENT, dict(LISTED_RESPONSE, listed=[])], False, id='nothing-listed'),
    pytest.param([UNKNOWN_EVENT, READ_EVENT, dict(LISTED_RESPONSE, listed=['msg_SyntheticOld', 'msg_SyntheticOlder'])],
                 False, id='two-listed'),
    # Restated in a compaction snapshot, which already took each of its items.
    pytest.param(FORM, True, id='snapshot'),
]


@pytest.mark.parametrize(('records', 'snapshot'), ACCEPTED)
def test_the_measured_form_is_bookkeeping_and_adds_no_input_receipt_queue_or_compaction(tmp_path, records, snapshot):
    native, before = _record(tmp_path, records, snapshot)
    after = _readings(native.path)
    assert after == before, 'bookkeeping: no input, receipt, queue operation, tool state or compaction'
    assert claude.data_flow_metadata(native.rows[-1])


def test_a_person_typing_after_the_measured_form_is_still_dated(tmp_path):
    native, before = _record(tmp_path, FORM, False)
    native.begin('Synthetic later prompt')
    native.finish()
    assert len(claude.person_inputs(native.path, ())) == len(before['person']) + 1


@pytest.mark.parametrize('index', range(4), ids=lambda index: f'at-{index}')
def test_a_remote_control_input_beside_the_measured_form_stays_unknown(tmp_path, index):
    records = list(FORM)
    records.insert(index, REMOTE_INPUT)
    native, _ = _record(tmp_path, records, False)
    with pytest.raises(ValueError):
        claude.person_inputs(native.path, ())


OTHER_SOURCE = dict(type='unknown', id=EVENT.format(8).removeprefix('event_'))

REFUSED = [
    # The tool: only the program's Read event, by its exact name and keys.
    pytest.param([UNKNOWN_EVENT, dict(READ_EVENT, tool_name='Bash'), LISTED_RESPONSE], id='bash-event'),
    pytest.param([UNKNOWN_EVENT, dict(READ_EVENT, tool_name='Edit'), LISTED_RESPONSE], id='edit-event'),
    pytest.param([UNKNOWN_EVENT, dict(READ_EVENT, tool_name='WebFetch'), LISTED_RESPONSE], id='fetch-event'),
    pytest.param([UNKNOWN_EVENT, dict(READ_EVENT, tool_name='read'), LISTED_RESPONSE], id='read-lowercase'),
    pytest.param([UNKNOWN_EVENT, dict(READ_EVENT, tool_name='ReadX'), LISTED_RESPONSE], id='read-longer'),
    pytest.param([UNKNOWN_EVENT, LINK, LISTED_RESPONSE], id='link-for-read'),
    pytest.param([UNKNOWN_EVENT, REMOTE_INPUT, LISTED_RESPONSE], id='remote-input-for-read'),
    pytest.param([UNKNOWN_EVENT, dict(READ_EVENT, event_id='event_other'), LISTED_RESPONSE], id='read-foreign-event'),
    pytest.param([UNKNOWN_EVENT, dict(READ_EVENT, extra=True), LISTED_RESPONSE], id='read-extra-key'),
    pytest.param([UNKNOWN_EVENT, {'event_id': READ_EVENT['event_id']}, LISTED_RESPONSE], id='read-no-name'),
    # The source: only unknown, with no id, and nothing beside it.
    pytest.param([SESSION_EVENT, READ_EVENT, LISTED_RESPONSE], id='session-source'),
    pytest.param([dict(UNKNOWN_EVENT, source=OTHER_SOURCE), READ_EVENT, LISTED_RESPONSE], id='unknown-source-with-id'),
    pytest.param([dict(UNKNOWN_EVENT, source=dict(type='unknown', id=None, name='x')), READ_EVENT, LISTED_RESPONSE],
                 id='source-extra-key'),
    pytest.param([dict(UNKNOWN_EVENT, source=dict(type='unknown')), READ_EVENT, LISTED_RESPONSE], id='source-no-id'),
    pytest.param([dict(UNKNOWN_EVENT, event_id='event_other'), READ_EVENT, LISTED_RESPONSE],
                 id='source-foreign-event'),
    pytest.param([dict(UNKNOWN_EVENT, extra=True), READ_EVENT, LISTED_RESPONSE], id='source-extra-field'),
    pytest.param([SERVER, READ_EVENT, LISTED_RESPONSE], id='server-for-source'),
    pytest.param([SHORT_MEMORY, READ_EVENT, LISTED_RESPONSE], id='memory-for-source'),
    # The response: one, with its listed responses and nothing else.
    pytest.param([UNKNOWN_EVENT, READ_EVENT, RESPONSE], id='response-sent-by'),
    pytest.param([UNKNOWN_EVENT, READ_EVENT, {'response_id': 'msg_SyntheticNew'}], id='response-not-listed'),
    pytest.param([UNKNOWN_EVENT, READ_EVENT, dict(LISTED_RESPONSE, listed=[None])], id='listed-not-an-id'),
    pytest.param([UNKNOWN_EVENT, READ_EVENT, dict(LISTED_RESPONSE, response_id='invalid')], id='response-not-an-id'),
    # The count: exactly one of each.
    pytest.param([UNKNOWN_EVENT, READ_EVENT], id='no-response'),
    pytest.param([UNKNOWN_EVENT, LISTED_RESPONSE, LISTED_RESPONSE], id='no-read-two-responses'),
    pytest.param([UNKNOWN_EVENT, READ_EVENT, READ_EVENT], id='no-response-two-reads'),
    pytest.param([READ_EVENT, READ_EVENT, LISTED_RESPONSE], id='two-reads-no-source'),
    pytest.param([UNKNOWN_EVENT, UNKNOWN_EVENT, READ_EVENT, LISTED_RESPONSE], id='two-sources'),
    pytest.param([UNKNOWN_EVENT, READ_EVENT, READ_EVENT, LISTED_RESPONSE], id='two-reads'),
    pytest.param([UNKNOWN_EVENT, READ_EVENT, LISTED_RESPONSE, LISTED_RESPONSE], id='two-responses'),
    pytest.param([*FORM, SHORT_MEMORY], id='and-memory'),
    pytest.param([*FORM, SERVER], id='and-server'),
    pytest.param([*FORM, LINK], id='and-link'),
    pytest.param([*FORM, *FORM], id='twice'),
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
