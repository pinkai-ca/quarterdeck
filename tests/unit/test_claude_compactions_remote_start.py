"""A Remote Control seat's conversation may begin with the bridge's status row (Claude Code 2.1.331): a root system
bridge_status row with no parent, written before the first prompt, which is then parented to it. The compaction
history takes that one leading row as bookkeeping before its origin; every other origin rule stands. Generated
records only (the measured startup stand-in of test_claude_data_flow_metadata)."""

import json

import pytest

from quarterdeck.harness import claude
from tests.compaction_shapes import Native

from .test_claude_data_flow_metadata import remote_control_startup

LEAF = 'synthetic-bridge-status'


def started(tmp_path, compactions=0, **change):
    """A conversation whose first prompt follows the bridge's status row, then COMPACTIONS boundaries."""
    native = Native(tmp_path / 'record.jsonl', 'claude')
    for _ in range(compactions):
        native.compact()
    startup = remote_control_startup(native.conversation)
    native.rows[0]['parentUuid'] = LEAF
    rows = startup + native.rows
    for fault, apply in change.items():
        apply(rows)
    native.path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    return native.path


@pytest.mark.parametrize('compactions', [0, 1, 2])
def test_a_conversation_begun_by_the_bridges_status_row_has_its_compactions_counted(tmp_path, compactions):
    reading = claude.compactions(started(tmp_path, compactions))
    assert reading.reason is None and reading.count == compactions


def test_the_same_conversation_without_the_bridge_is_counted_as_before(tmp_path):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.compact()
    assert claude.compactions(native.path).count == 1


def status_row(rows):
    return next(row for row in rows if row.get('subtype') == 'bridge_status')


def prompt_row(rows):
    return next(row for row in rows if row.get('type') == 'user')


NEAR_MISSES = {
    'a status row with a parent': lambda rows: status_row(rows).update(parentUuid='synthetic-elsewhere'),
    # The prompt still names the status row, which now comes after it: the leading exception does not apply.
    'a status row after the prompt': lambda rows: rows.insert(rows.index(prompt_row(rows)) + 1, rows.pop(
        rows.index(status_row(rows)))),
    'two status rows': lambda rows: (
        rows.insert(rows.index(status_row(rows)) + 1, {**status_row(rows), 'uuid': 'synthetic-second-status',
                                                         'parentUuid': None}),
        prompt_row(rows).update(parentUuid='synthetic-second-status')),
    'another system subtype': lambda rows: status_row(rows).update(subtype='synthetic_status'),
    'a prompt not parented to it': lambda rows: prompt_row(rows).update(parentUuid=None),
    'a prompt of another session': lambda rows: [row.update(sessionId='another-session') for row in rows
                                                 if row.get('type') == 'user'],
    'another version': lambda rows: status_row(rows).update(version='2.1.330'),
}


@pytest.mark.parametrize('case', list(NEAR_MISSES))
def test_near_misses_leave_the_count_unknown(tmp_path, case):
    reading = claude.compactions(started(tmp_path, 1, fault=NEAR_MISSES[case]))
    assert reading.count is None, case
