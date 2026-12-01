"""After a turn: whether a record holds anything after the row that ended it. A read-only check, not a reader.

No state, turn, account or stamp uses it: only handoff_refresh asks it, beside the reader, before a fresh start.
It reads back from the record's end, under LIMIT bytes, to the row that ended the turn the reader proved, and
answers why the handoff must not count, or None. Every row after that end row refuses: no kind of row after a
turn is measured as harmless in this repository, so none is listed, and a real program that writes one there makes
this check refuse until such a form is measured. A program with no form here refuses.
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path

# The rows after a closing turn are few: its end row is normally the last line. 8 MiB lets the check read past a
# few large rows (an image or a long tool result) and bounds its cost to one small read; a record whose end row
# lies further back than that refuses, as an unproved one.
LIMIT = 8 * 1024 * 1024


def _claude_end(row) -> bool:
    return row.get('type') == 'system' and row.get('subtype') == 'turn_duration'


def _codex_end(row) -> bool:
    payload = row.get('payload')
    return row.get('type') == 'event_msg' and isinstance(payload, dict) and payload.get('type') == 'task_complete'


# The row that ends a proved turn, by the forms the readers in this package measured (claude.py turn_duration;
# codex.py task_complete).
ENDS = {'claude': _claude_end, 'codex': _codex_end}


def _when(row):
    try:
        return datetime.fromisoformat(row['timestamp'])
    except (KeyError, TypeError, ValueError):
        return None


def later_work(program: str, record: Path, ended: datetime) -> str | None:
    """Why the record holds something after the end row of the turn that ended at ``ended``, or None."""
    is_end = ENDS.get(program)
    if is_end is None:
        return f'no after-turn check is known for {program}'
    try:
        with open(record, 'rb') as stream:
            size = os.fstat(stream.fileno()).st_size
            start = max(0, size - LIMIT)
            stream.seek(start)
            window = stream.read(size - start)
    except OSError as error:
        return f'its record cannot be read after its turn ({type(error).__name__})'
    if window and not window.endswith(b'\n'):
        return 'its record ends in a partial line'
    lines = window.split(b'\n')[:-1]
    if start > 0:
        lines = lines[1:]  # the window's first line may begin before it
    after = 0
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            return 'its record holds a line after its turn that is not a row'
        if not isinstance(row, dict):
            return 'its record holds a line after its turn that is not a row'
        if is_end(row) and _when(row) == ended:
            return None if after == 0 else f'its record holds {after} row(s) after the end of its turn'
        after += 1
    return ('the end of its turn was not found within the last 8 MiB of its record' if start > 0 else
            'the end of its turn was not found in its record')
