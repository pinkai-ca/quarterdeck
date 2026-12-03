"""A watch-opened turn whose lineage holds 2.1.331's deferred-tools record is proved to its end (claude._WatchTurn).

Claude Code 2.1.331 files a root `deferred_tools_record` attachment (attachment keys exactly entries,
toolInputCopies and type) just before the assistant row parented to it, and sometimes stamps it 1 ms after that
child: measured on a seat's record as always exactly 1 ms, always an assistant child. That assistant child may be
dated up to 1 ms before the record; nothing else is allowed. Generated records only, in the measured 2.1.331 shape of
test_claude_own_watch's watch callback."""

import pytest

from .test_claude_own_watch import NEW, row
from .test_claude_watch_parallel_calls import proved, turn

KEYS = dict(entries=[], toolInputCopies=[])


def deferred(seconds, parent, *, kind='deferred_tools_record', version=NEW, **extra):
    return row('attachment', seconds, version, uuid='deferred', parentUuid=parent,
               attachment=dict(type=kind, **KEYS, **extra))


def with_record(skew_ms=1.0, *, before='call-0', **change):
    """The watch turn with the deferred-tools record put just before the row ``before``, which is dated ``skew_ms``
    earlier than the record."""
    rows = turn(1)
    child = next(entry for entry in rows if entry.get('uuid') == before)
    from datetime import datetime, timedelta
    child_at = datetime.fromisoformat(child['timestamp'])
    entry = deferred(0, child['parentUuid'], **change)
    entry['timestamp'] = (child_at + timedelta(milliseconds=skew_ms)).isoformat()
    child['parentUuid'] = 'deferred'
    rows.insert(rows.index(child), entry)
    return rows


def test_its_assistant_child_dated_one_ms_before_it_is_proved(tmp_path):
    assert proved(tmp_path, with_record(1.0))


def test_its_assistant_child_dated_after_it_is_proved_as_before(tmp_path):
    assert proved(tmp_path, with_record(0.0))
    assert proved(tmp_path / 'later', with_record(-5.0))


@pytest.mark.parametrize('change, skew', [
    (dict(), 2.0),  # more than the measured 1 ms
    (dict(), 1.001),
    (dict(kind='skill_listing'), 1.0),  # another attachment with the same keys
    (dict(extra=1), 1.0),  # an extra attachment key
])
def test_near_misses_drop_the_lineage(tmp_path, change, skew):
    assert not proved(tmp_path, with_record(skew, **change))


def test_the_allowance_is_for_its_assistant_child_alone(tmp_path):
    """Put before the duration row instead: a system row dated 1 ms before the record still ends nothing."""
    rows = turn(1)
    ending = rows[-1]
    from datetime import datetime, timedelta
    rows[-2]['timestamp'] = (datetime.fromisoformat(ending['timestamp']) - timedelta(seconds=0.1)).isoformat()
    assert not proved(tmp_path, with_record(1.0, before=ending['uuid']))


def test_the_allowance_does_not_carry_past_the_child(tmp_path):
    """The next row after the child keeps the ordinary rule: no earlier than the child itself."""
    rows = with_record(1.0)
    child = next(entry for entry in rows if entry.get('uuid') == 'call-0')
    result = next(entry for entry in rows if entry.get('uuid') == 'result-0')
    from datetime import datetime, timedelta
    result['timestamp'] = (datetime.fromisoformat(child['timestamp']) - timedelta(milliseconds=0.5)).isoformat()
    assert not proved(tmp_path, rows)
