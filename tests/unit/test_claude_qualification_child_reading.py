"""What a release check's child capture saw beside its root record (Collector.child_seen and
claude_qualification_shapes.child_reading): fixed words and counts only, unobserved told from empty, and a count never
zero by default. Generated folders only; their names are planted to prove that none is kept."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from quarterdeck.harness import claude_qualification_seat as collector
from quarterdeck.harness import claude_qualification_shapes as shapes

PRIVATE = 'private-session-name'


def root(tmp_path, layout):
    record = tmp_path / f'{PRIVATE}.jsonl'
    record.write_text('{}\n')
    folder = tmp_path / PRIVATE / 'subagents'
    if layout == 'absent':
        pass
    elif layout == 'not-a-folder':
        (tmp_path / PRIVATE).mkdir()
        folder.write_text('')
    else:
        folder.mkdir(parents=True)
        for number in range({'empty': 0, 'one': 1, 'two': 2}[layout]):
            (folder / f'agent-private{number}.jsonl').write_text('{}\n')
    return record


@pytest.mark.parametrize('layout, state, count, paths', [
    ('absent', 'absent', 0, 0), ('empty', 'empty', 0, 0), ('one', 'observed', 1, 1), ('two', 'observed', 2, 2),
    ('not-a-folder', 'unreadable', None, 0),
])
def test_each_reading_beside_the_root_is_kept_in_fixed_words(tmp_path, layout, state, count, paths):
    seat = SimpleNamespace()
    found = collector.Collector.child_seen(seat, root(tmp_path, layout))
    assert len(found) == paths
    assert seat.child_reading == {'polls': 1, 'state': state, 'count': count, 'most': count or 0}
    kept = shapes.child_reading(seat.child_reading)
    assert kept == {'state': state, 'polls': 1, 'count': count, 'most_seen': count or 0}
    assert PRIVATE not in json.dumps(kept) and 'agent-private' not in json.dumps(kept)


def test_polls_add_up_and_the_most_seen_is_kept(tmp_path):
    seat = SimpleNamespace()
    record = root(tmp_path, 'two')
    collector.Collector.child_seen(seat, record)
    for path in (tmp_path / PRIVATE / 'subagents').iterdir():
        path.unlink()
    collector.Collector.child_seen(seat, record)
    assert seat.child_reading == {'polls': 2, 'state': 'empty', 'count': 0, 'most': 2}


def test_a_record_that_is_not_a_native_root_is_said_so(tmp_path):
    seat = SimpleNamespace()
    assert collector.Collector.child_seen(seat, tmp_path / 'record.txt') == []
    assert seat.child_reading['state'] == 'not a native root' and seat.child_reading['count'] is None


@pytest.mark.parametrize('seen', [None, {}, {'polls': 0}])
def test_a_capture_that_never_looked_is_unobserved_not_zero(seen):
    assert shapes.child_reading(seen) == {'state': 'unobserved'}


def test_an_out_of_form_reading_is_never_taken_as_a_count():
    kept = shapes.child_reading({'polls': 3, 'state': 'private-state', 'count': -1, 'most': 'many'})
    assert kept == {'state': 'unreadable', 'polls': 3, 'count': None, 'most_seen': None}


def test_the_diagnostics_carry_the_child_reading():
    assert shapes.diagnostics()['child_paths'] == {'state': 'unobserved'}
    reading = {'polls': 4, 'state': 'record unavailable', 'count': None, 'most': 0}
    assert shapes.diagnostics(child=reading)['child_paths'] == {'state': 'record unavailable', 'polls': 4,
                                                                 'count': None, 'most_seen': 0}
