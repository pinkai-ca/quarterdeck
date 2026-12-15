"""qd's own record that a launch's processes ended, written at its successful teardown, for one move exception alone.

A seat's down, restart, fresh start and move all end its launch through one teardown (Seat._end_down): the program's
whole process tree, read while its window still holds it, is ended and confirmed gone by pid and start, or the seat
is held on what is left (jail_end). Where that succeeds for a live program it read, this record says so, tied to that
exact launch: its time, pid and process start, and nothing else. One file per seat, written over at each teardown, so
it names only the latest ended launch.

Its one reader is the move off a walled pool past a previous launch's stopped notices, where the record cannot prove
the task ended with its program (Service._closed_history_proved). A record that is missing, unreadable, out of form or
of another launch proves nothing there and holds that move; it changes no down, restart, fresh start or other move.
It is prospective: a launch ended before this record existed has none.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from . import durable, trusted_files

BOUND = 512  # the record's own size bound: more is out of form


def record(trusted: Path, launched) -> bool:
    """Write the record for LAUNCHED, whose teardown has just ended every process of its tree. False where it could
    not be written: the teardown itself stands, and the move it serves holds."""
    try:
        data = dict(format=1, launch=launched.at, pid=launched.pid, start=str(launched.start))
        durable.replace_file(trusted / trusted_files.ENDED_LAUNCH, json.dumps(data, sort_keys=True) + '\n')
        return True
    except (OSError, TypeError, ValueError, AttributeError):
        return False


def proved(trusted: Path, launched_at: datetime) -> bool:
    """Whether qd's own teardown recorded that the launch started at LAUNCHED_AT ended with every process of its
    tree. Anything missing, unreadable or out of form is not proved."""
    try:
        with open(trusted / trusted_files.ENDED_LAUNCH, 'rb') as stream:
            raw = stream.read(BOUND + 1)
        if len(raw) > BOUND:
            return False
        data = json.loads(raw.decode('utf-8'))
        at = datetime.fromisoformat(data['launch'])
        return (set(data) == {'format', 'launch', 'pid', 'start'} and type(data['format']) is int
                and data['format'] == 1 and type(data['pid']) is int and data['pid'] > 0
                and isinstance(data['start'], str) and data['start'].isdigit()
                and at.utcoffset() is not None and at == launched_at)
    except (OSError, ValueError, TypeError, KeyError, UnicodeDecodeError, AttributeError):
        return False
