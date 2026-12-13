"""Every row's structure in a held release check's record shapes (claude_qualification_shapes.structure): fixed words
and key sets only, parentage by row index, time as offsets, bounded by rows and bytes with every omission flagged.
Generated rows only; private values are planted to prove that none is kept."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import pytest

from quarterdeck.harness import claude_qualification_shapes as shapes

ZERO = datetime(2030, 1, 1, tzinfo=timezone.utc)
PRIVATE = ('private-uuid-one', 'private-uuid-two', 'Private prompt text', 'private-argument-key',
           'private argument value', 'private-agent-id', 'private-output-path', 'private-tool-name',
           'private-row-kind', 'private-status-word')


def at(seconds):
    return (ZERO + timedelta(seconds=seconds)).isoformat()


def lines(*rows):
    return [json.dumps(row).encode() if not isinstance(row, bytes) else row for row in rows]


def records():
    return lines(
        {'type': 'user', 'uuid': 'private-uuid-one', 'parentUuid': None, 'timestamp': at(0), 'isSidechain': False,
         'message': {'role': 'user', 'content': 'Private prompt text'}},
        {'type': 'assistant', 'uuid': 'private-uuid-two', 'parentUuid': 'private-uuid-one', 'timestamp': at(1.5),
         'message': {'role': 'assistant', 'content': [
             {'type': 'tool_use', 'id': 'x', 'name': 'Agent',
              'input': {'description': 'd', 'prompt': 'Private prompt text', 'run_in_background': 'true',
                        'subagent_type': 's', 'private-argument-key': 'private argument value'}},
             {'type': 'tool_use', 'id': 'y', 'name': 'private-tool-name',
              'input': {'run_in_background': True}},
             {'type': 'tool_use', 'id': 'z', 'name': 'Bash', 'input': {'command': 'c', 'run_in_background': 'yes'}}]}},
        {'type': 'user', 'uuid': 'u3', 'parentUuid': 'private-uuid-two', 'timestamp': at(2),
         'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'x', 'is_error': False}]},
         'toolUseResult': {'agentId': 'private-agent-id', 'isAsync': True, 'outputFile': 'private-output-path',
                           'status': 'async_launched', 'private-argument-key': 1}},
        {'type': 'private-row-kind', 'uuid': 'u4', 'parentUuid': 'missing-parent', 'timestamp': 'not a time',
         'toolUseResult': {'status': 'private-status-word'}},
        b'{not json',
    )


def test_every_row_is_kept_by_its_structure_alone():
    kept = shapes.structure(records(), ZERO)
    raw = json.dumps(kept)
    for value in PRIVATE:
        assert value not in raw, value
    assert (kept['row_count'], kept['kept_rows'], kept['omitted_rows'], kept['bound']) == (5, 5, 0, None)
    assert kept['omitted_range'] is None
    first, second, third, fourth, fifth = kept['rows']
    assert (first['type'], first['parent'], first['offset_ms']) == ('user', None, 0)
    assert 'sidechain' not in first and first['keys']['isSidechain'] == 'boolean', 'a flag by its type alone'
    assert (second['parent'], second['offset_ms']) == (1, 1500), 'parentage is a row index, time an offset'
    agent, unnamed, bash = second['items']
    assert agent == {'type': 'tool_use', 'name': 'Agent', 'arguments': {
        'keys': {'description': 'string', 'prompt': 'string', 'run_in_background': 'string',
                 'subagent_type': 'string'}, 'other_keys': {'string': 1}}}
    assert unnamed['name'] == '<other>' and unnamed['arguments']['keys'] == {'run_in_background': 'boolean'}
    assert bash['arguments']['keys'] == {'command': 'string', 'run_in_background': 'string'}, 'types, never values'
    assert third['result'] == {'keys': {'agentId': 'string', 'isAsync': 'boolean', 'outputFile': 'string',
                                        'status': 'string'}, 'other_keys': {'integer': 1}}, 'keys and types only'
    assert first['keys'] == {'isSidechain': 'boolean', 'message': 'object', 'parentUuid': 'null',
                             'timestamp': 'string', 'type': 'string', 'uuid': 'string'}, 'every field with its type'
    assert third['items'] == [{'type': 'tool_result', 'is_error': 'boolean'}]
    assert (fourth['type'], fourth['parent'], fourth['offset_ms']) == ('<other>', 'unmatched', 'unreadable')
    assert fourth['result'] == {'keys': {'status': 'string'}, 'other_keys': {}}
    assert fifth == {'row': 5, 'type': 'unavailable'}


def test_the_row_bound_keeps_the_first_and_last_rows_and_names_the_range_between(monkeypatch):
    monkeypatch.setattr(shapes, 'STRUCTURE_ROWS', 2)
    kept = shapes.structure(records(), ZERO)
    assert (kept['kept_rows'], kept['omitted_rows'], kept['bound']) == (2, 3, 'rows')
    assert [row['row'] for row in kept['rows']] == [1, 5] and kept['omitted_range'] == {'from_row': 2, 'to_row': 4}
    assert kept['limits']['rows'] == 2


def test_a_long_record_keeps_its_end(monkeypatch):
    monkeypatch.setattr(shapes, 'STRUCTURE_ROWS', 4)
    rows = lines(*({'type': 'user', 'uuid': f'u{n}', 'timestamp': at(n)} for n in range(8)),
                 {'type': 'tools-used', 'tools': ['Bash']}, {'type': 'bridge-session', 'lastSequenceNum': 7})
    kept = shapes.structure(rows, ZERO)
    assert [row['row'] for row in kept['rows']] == [1, 2, 9, 10] and kept['omitted_range'] == {'from_row': 3, 'to_row': 8}
    assert kept['rows'][-1]['type'] == 'bridge-session' and kept['rows'][-1]['keys']['lastSequenceNum'] == 'integer'
    assert '7' not in json.dumps(kept['rows'][-1]), 'a sequence number is a type, never its value'


def test_the_byte_bound_keeps_whole_rows_from_both_ends_and_flags_the_rest(monkeypatch):
    whole = len(json.dumps(shapes.structure(records(), ZERO)['rows'][0])) + 4
    monkeypatch.setattr(shapes, 'STRUCTURE_BYTES', whole)
    kept = shapes.structure(records(), ZERO)
    assert kept['bound'] == 'bytes' and kept['omitted_rows'] == 5 - kept['kept_rows'] > 0
    assert kept['rows'] and kept['rows'][-1]['row'] == 5, 'the last row is kept first of the tail'
    assert len(json.dumps(kept['rows'])) <= whole


def test_a_tools_used_inventory_names_only_the_programs_own_tools():
    row = shapes.structure(lines({'type': 'tools-used', 'sessionId': 's',
                                  'tools': ['Bash', 'Agent', 'mcp__private__tool', 'private-tool-name', 'Bash', 3]}),
                           ZERO)['rows'][0]
    assert row['inventory'] == {'tools': ['Bash', 'Agent', '<other>', '<other>', 'Bash', '<other>'], 'total': 6,
                                'omitted': 0}
    assert row['keys'] == {'sessionId': 'string', 'tools': 'array', 'type': 'string'}
    assert 'private' not in json.dumps(row)
    assert shapes.structure(lines({'type': 'tools-used', 'tools': 'x'}), ZERO)['rows'][0]['inventory'] == {
        'type': 'string'}


def test_many_items_are_bounded_and_counted(monkeypatch):
    monkeypatch.setattr(shapes, 'STRUCTURE_ITEMS', 1)
    row = shapes.structure(records(), ZERO)['rows'][1]
    assert len(row['items']) == 1 and row['omitted_items'] == 2


def test_without_a_baseline_time_offsets_are_unavailable_not_guessed():
    assert all(row.get('offset_ms') is None for row in shapes.structure(records(), None)['rows'])


@pytest.mark.parametrize('snapshot', [None])
def test_an_unavailable_reading_has_no_structure(snapshot):
    assert shapes._view(snapshot, [], aliases={}, zero=None) == {'status': 'unavailable'}


def test_the_diagnostics_carry_the_structure_of_the_reading_before_cleanup():
    raw = b'\n'.join(records()) + b'\n'
    snapshot = ('path', 'file', 'session', raw)
    data = shapes.diagnostics(cleanup=snapshot)
    assert data['format'] == 5
    assert data['before_cleanup']['structure']['row_count'] == 5
    assert 'structure' not in data['saved_prefix'], 'the saved prefix keeps its own bytes count, as before'
    for value in PRIVATE:
        assert value not in json.dumps(data)


def test_a_queue_operation_its_attachment_kind_and_its_known_keys_are_kept_in_fixed_words():
    rows = shapes.structure(lines(
        {'type': 'queue-operation', 'operation': 'enqueue', 'timestamp': at(1), 'content': 'Private prompt text'},
        {'type': 'queue-operation', 'operation': 'remove', 'timestamp': at(2)},
        {'type': 'queue-operation', 'operation': 'private-row-kind', 'timestamp': at(3)},
        {'type': 'attachment', 'attachment': {'type': 'queued_command', 'prompt': 'Private prompt text'},
         'noHistoryBackfill': True},
        {'type': 'attachment', 'attachment': {'type': 'private-row-kind'}}), ZERO)['rows']
    assert [row['operation'] for row in rows] == ['enqueue', 'remove', '<other>', None, None]
    assert rows[3]['attachment'] == 'queued_command' and rows[3]['keys']['noHistoryBackfill'] == 'boolean'
    assert rows[4]['attachment'] == '<other>'
    for value in PRIVATE:
        assert value not in json.dumps(rows)


def test_a_uuid_on_more_than_one_row_makes_its_childs_parent_ambiguous():
    rows = shapes.structure(lines({'type': 'user', 'uuid': 'private-uuid-one'},
                                  {'type': 'user', 'uuid': 'private-uuid-one'},
                                  {'type': 'assistant', 'uuid': 'u3', 'parentUuid': 'private-uuid-one'},
                                  {'type': 'assistant', 'uuid': 'u4', 'parentUuid': 'u3'}), ZERO)['rows']
    assert [row['parent'] for row in rows] == [None, None, 'ambiguous', 3]


@pytest.mark.parametrize('stamp, zero, expected', [
    (None, ZERO, None), (at(1), None, None), ('not a time', ZERO, 'unreadable'), (5, ZERO, 'unreadable'),
    (at(1), ZERO.replace(tzinfo=None), 'incompatible'),
    ('9999-12-31T23:59:59+00:00', ZERO,
     round((datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone.utc) - ZERO).total_seconds() * 1000)),
])
def test_a_time_that_cannot_be_compared_is_said_so_never_guessed(stamp, zero, expected):
    assert shapes._offset(stamp, zero) == expected


def test_an_inventory_keeps_its_own_order_and_its_repeats_so_two_orders_never_read_alike():
    def inventory(tools):
        return shapes.structure(lines({'type': 'tools-used', 'tools': tools}), ZERO)['rows'][0]['inventory']['tools']
    forward, backward = inventory(['Bash', 'Agent', 'TaskStop']), inventory(['TaskStop', 'Agent', 'Bash'])
    assert forward == ['Bash', 'Agent', 'TaskStop'] and backward == ['TaskStop', 'Agent', 'Bash'] and forward != backward
    assert inventory(['Bash', 'Bash']) != inventory(['Bash']), 'a repeat is kept'
    assert inventory(['Task', 'private-tool-name', 'mcp__private__x']) == ['Task', '<other>', '<other>']


def test_an_inventory_past_its_slots_is_counted(monkeypatch):
    monkeypatch.setattr(shapes, 'INVENTORY_SLOTS', 2)
    kept = shapes.structure(lines({'type': 'tools-used', 'tools': ['Bash', 'Agent', 'Read']}), ZERO)['rows'][0]
    assert kept['inventory'] == {'tools': ['Bash', 'Agent'], 'total': 3, 'omitted': 1}


def test_a_tool_call_is_named_by_the_inventorys_own_vocabulary():
    items = shapes.structure(lines({'type': 'assistant', 'message': {'role': 'assistant', 'content': [
        {'type': 'tool_use', 'name': 'Task', 'input': {}}, {'type': 'tool_use', 'name': 'Read', 'input': {}},
        {'type': 'tool_use', 'name': 'private-tool-name', 'input': {}}]}}), ZERO)['rows'][0]['items']
    assert [item['name'] for item in items] == ['Task', 'Read', '<other>']
