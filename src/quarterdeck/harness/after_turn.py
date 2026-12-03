"""After a turn: whether a record holds anything after the row that ended it. A read-only check, not a reader.

No state, turn, account or stamp uses it: only handoff_refresh asks it, beside the reader, before a fresh start.
It reads back from the record's end, under LIMIT bytes, to the row that ended the turn the reader proved, and
answers why the handoff must not count, or None. Every row after that end row refuses, except Claude's block of
session rows below, as whole blocks only. A program with no form here refuses.

Claude's session block, one measured sample (the captain's own Claude Code record, one conversation, read for kind
names, field names, value types and times only, 1 December 2026): of 455 turn_duration rows, 50 were followed first
by a block of seven untimed rows, always in this order and always before any file-history-snapshot; in 405 nothing
came between the turn's end and the next input's first row. Every row of each kind (723 or 724 of each) had exactly
these fields, all strings. A file-history-snapshot is dated 0.00 to 0.12 s after the next input's row and was never
found to belong to the ended turn, so it is a sign of new input and refuses. Remote Control, measured on Claude Code
2.1.331 (kinds, field names and flags only): on a remote-control seat the block may be followed by one bridge
pointer row of the same session, in the reader's own measured bridge_pointer form; exactly one such row may follow
each block. Not measured: other versions and Codex, which stay strict here and may refuse. The block's values are never read, logged
or used, but for its one sessionId, compared within the block and with the end row's where that row has one.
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
CLAUDE_BLOCK = (('last-prompt', {'lastPrompt', 'leafUuid', 'sessionId', 'type'}),
                ('custom-title', {'customTitle', 'sessionId', 'type'}),
                ('agent-name', {'agentName', 'sessionId', 'type'}),
                ('mode', {'mode', 'sessionId', 'type'}),
                ('permission-mode', {'permissionMode', 'sessionId', 'type'}),
                ('session-owner', {'accountUuid', 'organizationUuid', 'sessionId', 'type'}),
                ('atis-latch', {'atis', 'sessionId', 'type'}))
BLOCKS = {'claude': CLAUDE_BLOCK}


def _claude_bridge(row, session) -> bool:
    """The Remote Control bridge pointer a remote-control seat writes after its session block (measured on 2.1.331, in
    the reader's own measured form), of that block's session."""
    from .claude_background import bridge_pointer
    return bridge_pointer(row) and row['sessionId'] == session


# At most one row that may follow each whole block, by program.
BLOCK_TAILS = {'claude': _claude_bridge}


def _blocks(program, end, after) -> str | None:
    """Why the rows after a turn's end are not whole measured blocks, or None. Only kinds, field names, types and the
    one sessionId are looked at; no other value is read."""
    block = BLOCKS.get(program)
    if not after:
        return None
    refused = f'its record holds {len(after)} row(s) after the end of its turn'
    if block is None:
        return refused
    tail = BLOCK_TAILS.get(program)
    start = 0
    while start < len(after):
        rows = after[start:start + len(block)]
        if len(rows) < len(block):
            return refused
        session = rows[0].get('sessionId')
        for row, (kind, fields) in zip(rows, block):
            if (row.get('type') != kind or set(row) != fields or not all(isinstance(row[key], str) for key in fields)
                    or row['sessionId'] != session):
                return refused
        if 'sessionId' in end and end['sessionId'] != session:
            return 'its record holds session rows of another session after the end of its turn'
        start += len(block)
        if tail is not None and start < len(after) and tail(after[start], session):
            start += 1  # the block's one measured following row
    return None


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
    after = []
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            return 'its record holds a line after its turn that is not a row'
        if not isinstance(row, dict):
            return 'its record holds a line after its turn that is not a row'
        if is_end(row) and _when(row) == ended:
            return _blocks(program, row, after[::-1])
        after.append(row)
    return ('the end of its turn was not found within the last 8 MiB of its record' if start > 0 else
            'the end of its turn was not found in its record')
