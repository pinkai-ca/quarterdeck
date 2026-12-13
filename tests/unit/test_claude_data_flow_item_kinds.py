"""A refused data-flow row's shape and item kinds, named in qd watch's detail from the reader's fixed recognizers alone.

Where a data-flow-records row refuses, qd watch on the seat says whether the row is plain or a snapshot and counts its
items by kind, each kind one of the reader's own: anything else is an 'unmeasured item'. No value, id, text or length
beyond the fixed words reaches the reason; the compact status, its JSON and the status line say what they said before.
Every row here is generated; no identifier is a real one."""

from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, ledger, person_quiet, watch
from quarterdeck.harness import claude

from .test_claude_data_flow_metadata import (
    LINK, LISTED_RESPONSE, MEMORY, READ_EVENT, REMOTE_INPUT, RESPONSE, SESSION_EVENT, SHORT_MEMORY, UNKNOWN_EVENT, WEB,
    memory, metadata)
from .test_claude_data_flow_remaining_forms import MEMORY_49, SERVER
from .test_claude_data_flow_tool_forms import FETCH, ended
from .test_person_quiet import AT, desk, latest  # noqa: F401 (desk is a fixture)
from tests.compaction_shapes import Native

UNKNOWN_ROW = claude.UNKNOWN_ROW + ' [data-flow-records]'
# Values a record might write, each distinctive, so that a leak into any reading is seen.
SECRET_TOOL = 'SyntheticSecretTool'
SECRET_TEXT = 'synthetic secret words a record wrote'
SECRET_ID = 'msg_SyntheticSecretResponse'
ODD = [
    {'event_id': 'event_00000000-0000-4000-8000-000000000099', 'tool_name': SECRET_TEXT},  # a name no tool has
    {'response_id': SECRET_ID, 'text': SECRET_TEXT},  # a key beyond a response's
    memory(id=MEMORY[:50]),  # a memory id of a length never measured
    {'secret': SECRET_TEXT},
    [SECRET_TEXT],
    SECRET_TEXT,
    7,
    None,
]

KINDS = [
    pytest.param(LISTED_RESPONSE, 'listed response', id='listed-response'),
    pytest.param(RESPONSE, 'response', id='response'),
    pytest.param({'response_id': 'msg_SyntheticNew'}, 'response', id='bare-response'),
    pytest.param(memory(), 'memory write 55', id='memory-55'),
    pytest.param(MEMORY_49, 'memory write 49', id='memory-49'),
    pytest.param(SHORT_MEMORY, 'memory write 42', id='memory-42'),
    pytest.param(SESSION_EVENT, 'session-source event', id='session-source'),
    pytest.param(UNKNOWN_EVENT, 'unknown-source event', id='unknown-source'),
    pytest.param(SERVER, 'server event', id='server'),
    pytest.param(LINK, 'Remote Control link', id='link'),
    pytest.param(REMOTE_INPUT, 'Remote Control input', id='remote-input'),
    pytest.param(READ_EVENT, 'Read event', id='read-event'),
    pytest.param(dict(READ_EVENT, tool_name='Bash'), 'tool event', id='tool-event'),
    pytest.param(dict(READ_EVENT, tool_name=SECRET_TOOL), 'tool event', id='tool-event-own-name'),
    pytest.param(ended(), 'tool record', id='tool-record-ended'),
    pytest.param(FETCH, 'tool record', id='tool-record-fetch'),
    pytest.param(WEB, 'web search', id='web-search'),
    pytest.param({'tool_name': 'Bash', 'tool_use_id': 'toolu_SyntheticBash'}, 'tool reference', id='tool-reference'),
    *(pytest.param(item, 'unmeasured item', id=f'unmeasured-{index}') for index, item in enumerate(ODD)),
]


def refused(tmp_path, records, *, snapshot=False):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    fields = dict(records=records, snapshot=True) if snapshot else dict(records=records)
    native.rows.append(metadata(native, 'data-flow-records', **fields))
    native.flush()
    return native


@pytest.mark.parametrize(('item', 'kind'), KINDS)
def test_each_item_is_named_by_the_reader_s_own_kind(item, kind):
    row = dict(type='data-flow-records', v=1, sessionId='synthetic-session', records=[item])
    assert claude.data_flow_items(row) == ('plain', ((kind, 1),))
    assert kind in claude.DATA_FLOW_ITEM_KINDS


def test_the_kinds_are_counted_in_their_fixed_order_and_a_snapshot_says_so():
    records = [UNKNOWN_EVENT, READ_EVENT, LISTED_RESPONSE, *ODD, READ_EVENT, LISTED_RESPONSE]
    row = dict(type='data-flow-records', v=1, sessionId='synthetic-session', records=records)
    items = claude.data_flow_items(row)
    assert items == ('plain', (('listed response', 2), ('unknown-source event', 1), ('Read event', 2),
                               ('unmeasured item', len(ODD))))
    assert claude.data_flow_items_text(items) == (
        f'plain row: 2 listed response, 1 unknown-source event, 2 Read event, {len(ODD)} unmeasured item')
    assert claude.data_flow_items(dict(row, snapshot=True))[0] == 'snapshot'
    assert claude.data_flow_items_text(('plain', ())) == 'plain row: no items'


@pytest.mark.parametrize('row', [
    dict(type='data-flow-records', v=1, sessionId='s', records=[READ_EVENT], snapshot=False),
    dict(type='data-flow-records', v=1, sessionId='s', records=[READ_EVENT], extra=SECRET_TEXT),
    dict(type='data-flow-records', v=1, sessionId='s', records={'secret': SECRET_TEXT}),
    dict(type='data-flow-incomplete', v=1, sessionId='s', codes=[SECRET_TEXT]),
    dict(type='derived-from', v=1, sessionId='s', sessions=[]),
    [SECRET_TEXT],
], ids=['snapshot-false', 'extra-key', 'records-not-a-list', 'incomplete', 'derived-from', 'not-a-row'])
def test_an_odd_row_gives_no_items_and_keeps_its_kind_label(row):
    assert claude.data_flow_items(row) is None


def _leaks(text):
    return [value for value in (SECRET_TOOL, SECRET_TEXT, SECRET_ID, 'event_', 'msg_', 'toolu_', MEMORY[:42])
            if value in text]


def test_the_fourth_form_is_named_in_watch_detail_and_no_value_reaches_the_fact(desk):
    """The fourth measured row form: a listed response, a Read event and an unknown-source event, with unmeasured items
    beside it here. The fact keeps the reason as before and the kinds as fixed words and counts only."""
    w = desk()
    w.native.finish()
    w.native.rows.append(metadata(w.native, 'data-flow-records',
                                  records=[LISTED_RESPONSE, READ_EVENT, UNKNOWN_EVENT, *ODD]))
    w.native.flush()
    with pytest.raises(ValueError) as raised:
        w.seat.harness.person_inputs(w.native.path, ())
    assert str(raised.value) == UNKNOWN_ROW
    fact = person_quiet.observe(w.seat, latest(w.native))
    assert fact['at'] is None and fact['reason'] == UNKNOWN_ROW
    assert fact['items'] == dict(shape='plain', counts=[['listed response', 1], ['unknown-source event', 1],
                                                        ['Read event', 1], ['unmeasured item', len(ODD)]])
    kept = (w.seat.trusted / person_quiet.FACT).read_text()
    assert not _leaks(kept)

    now = AT + timedelta(hours=1)
    compact = person_quiet.summary(w.seat, now=now)
    assert compact == dict(text=f"person's quiet time unknown: {UNKNOWN_ROW}", last_input_at=None,
                           quiet_seconds=None, reason=UNKNOWN_ROW), 'status and its JSON are unchanged'
    detail = person_quiet.summary(w.seat, now=now, detail=True)
    assert detail['text'] == (f"person's quiet time unknown: {UNKNOWN_ROW} "
                              f"(plain row: 1 listed response, 1 unknown-source event, 1 Read event, "
                              f"{len(ODD)} unmeasured item)")
    assert detail['reason'] == UNKNOWN_ROW and detail['items'] == fact['items']
    assert not _leaks(json.dumps(detail))


def test_only_watch_detail_asks_for_the_kinds(desk, monkeypatch):
    """watch.reading passes detail for qd watch on one seat and never for status, its JSON or the status line."""
    w = desk()
    asked = []
    monkeypatch.setattr(person_quiet, 'summary', lambda seat, **kwargs: asked.append(kwargs) or None)
    monkeypatch.setattr(watch, 'activity', lambda seat: watch.Activity('off', 'off'))
    monkeypatch.setattr(watch, 'tokens_today', lambda seat: ledger.Count())
    watch.reading(w.seat)  # qd watch <seat>: seat_reading's own call
    watch.reading(w.seat, summary=True)  # status_reading's call, for the table, its JSON and the public page
    assert asked == [dict(detail=True), dict(detail=False)]


def test_the_detail_line_reaches_watch_and_not_the_status_table(desk):
    w = desk()
    w.native.finish()
    w.native.rows.append(metadata(w.native, 'data-flow-records', records=[LISTED_RESPONSE, READ_EVENT, SESSION_EVENT]))
    w.native.flush()
    person_quiet.observe(w.seat, latest(w.native))
    now = AT + timedelta(hours=1)

    def row(shown):
        return SimpleNamespace(name='desk', activity='idle', door='open', order_text='-', today=ledger.Count(),
                               harness_text='claude', provider_name='Synthetic', pool='synthetic', model_text='-',
                               effort_text='-', compaction=None, wake=None, person_quiet=shown)
    detail = row(person_quiet.summary(w.seat, now=now, detail=True))
    full = watch.render_full(dict(seat=detail, record=None, state=None, record_absent=None, record_limits=None,
                                  receipt_error=None, receipt_skips=None, screen=None, usage=[]))
    assert (f"  person's quiet time unknown: {UNKNOWN_ROW} "
            '(plain row: 1 listed response, 1 session-source event, 1 Read event)') in full
    table = watch.render_table(dict(service='ok', seats=[row(person_quiet.summary(w.seat, now=now))],
                                    open_orders=[], usage=[]))
    assert not any('row:' in line or 'quiet' in line for line in table)


@pytest.mark.parametrize('items', [
    dict(shape='plain', counts=[[SECRET_TEXT, 1]]),
    dict(shape='plain', counts=[['Read event', 1], ['listed response', 1]]),  # out of the fixed order
    dict(shape='plain', counts=[['Read event', 1], ['Read event', 1]]),
    dict(shape='plain', counts=[['Read event', 0]]),
    dict(shape='plain', counts=[['Read event', True]]),
    dict(shape='plain', counts=[['Read event', '1']]),
    dict(shape=SECRET_TEXT, counts=[]),
    dict(shape='plain', counts=[], extra=SECRET_TEXT),
    dict(shape='plain', counts='plain row: 1 Read event'),
    'plain row: 1 Read event',
], ids=['own-kind', 'order', 'twice', 'zero', 'bool', 'text-count', 'shape', 'extra-key', 'text-counts', 'text'])
def test_a_kept_fact_with_items_outside_the_fixed_form_is_unreadable(desk, items):
    w = desk()
    launched = w.seat.launched()
    data = dict(version=1, launch=compaction.key_for(launched), at=None, reason=UNKNOWN_ROW, items=items)
    (w.seat.trusted / person_quiet.FACT).write_text(json.dumps(data))
    assert person_quiet.fact(w.seat)['reason'] == 'reading unreadable'
    good = dict(data, items=dict(shape='snapshot', counts=[['listed response', 2], ['unmeasured item', 1]]))
    (w.seat.trusted / person_quiet.FACT).write_text(json.dumps(good))
    assert person_quiet.fact(w.seat) == good
    timed = dict(good, at=AT.isoformat(), reason=None)
    (w.seat.trusted / person_quiet.FACT).write_text(json.dumps(timed))
    assert person_quiet.fact(w.seat)['reason'] == 'reading unreadable', 'items stand only beside a reason'


@pytest.mark.parametrize('items', [
    ('plain', ((SECRET_TEXT, 1),)), ('plain', (('Read event', -1),)), (SECRET_TEXT, ()), SECRET_TEXT, None,
], ids=['own-kind', 'negative', 'shape', 'text', 'none'])
def test_items_an_adapter_gives_outside_the_fixed_form_are_dropped(desk, monkeypatch, items):
    w = desk()
    failure = ValueError(UNKNOWN_ROW)
    failure.items = items

    def refuse(*args, **kwargs):
        raise failure
    monkeypatch.setattr(w.seat.harness, 'person_inputs', refuse)
    fact = person_quiet.read(w.seat, AT)
    assert fact['reason'] == UNKNOWN_ROW and 'items' not in fact


def test_an_adapter_that_declares_no_kinds_keeps_none(desk, monkeypatch):
    w = desk()
    failure = ValueError(UNKNOWN_ROW)
    failure.items = ('plain', (('Read event', 1),))
    monkeypatch.setattr(w.seat.harness, 'person_inputs', lambda *a, **k: (_ for _ in ()).throw(failure))
    monkeypatch.setattr(type(w.seat.harness), 'person_quiet_item_kinds', (), raising=False)
    assert 'items' not in person_quiet.read(w.seat, AT)


@pytest.mark.parametrize('snapshot', [False, True], ids=['plain', 'snapshot'])
def test_the_compaction_refusal_names_the_kinds_in_detail_and_status_says_the_check_alone(tmp_path, snapshot):
    records = [LISTED_RESPONSE, READ_EVENT, UNKNOWN_EVENT, REMOTE_INPUT, *ODD] if snapshot else [
        LISTED_RESPONSE, READ_EVENT, UNKNOWN_EVENT, *ODD]
    native = refused(tmp_path, records, snapshot=snapshot)
    native.rows[-1]['v'] = 2  # an exact envelope is counted; a malformed v still refuses and names the items
    native.flush()
    reason = claude.compactions(native.path).reason
    shape = 'snapshot' if snapshot else 'plain'
    remote = ', 1 Remote Control input' if snapshot else ''
    assert reason == ('native compaction history refused at data-flow-records row: unknown native data-flow metadata '
                      f'({shape} row: 1 listed response, 1 unknown-source event{remote}, 1 Read event, '
                      f'{len(ODD)} unmeasured item)')
    assert not _leaks(reason)
    assert compaction._summary_reason(reason) == (
        'its record has a row of a kind the ship does not know yet [data-flow-records]'), 'status is unchanged'


def test_other_refusals_say_what_they_said_before(tmp_path):
    native = refused(tmp_path, [LISTED_RESPONSE, READ_EVENT, SESSION_EVENT])
    row = native.rows[-1]
    words = 'native compaction history refused at '
    for check, status in (('mixed native conversation', None),
                          ('unknown automatic compaction boundary (row fields)', UNKNOWN_ROW)):
        reason = claude._history_refusal(row, ValueError(check))
        assert reason == f'{words}data-flow-records row: {check}'
        assert compaction._summary_reason(reason) == (status or reason)
    odd = dict(row, extra=True)
    assert claude._history_refusal(odd, ValueError(claude.UNKNOWN_DATA_FLOW)) == (
        f'{words}data-flow-records row: unknown native data-flow metadata')
    incomplete = dict(type='data-flow-incomplete', v=1, sessionId='s', codes=[])
    assert claude._history_refusal(incomplete, ValueError(claude.UNKNOWN_DATA_FLOW)) == (
        f'{words}data-flow-incomplete row: unknown native data-flow metadata')
    assert compaction._summary_reason(f'{words}data-flow-records row: unknown native data-flow metadata (anything') == (
        'its record has a row of a kind the ship does not know yet [data-flow-records]')
