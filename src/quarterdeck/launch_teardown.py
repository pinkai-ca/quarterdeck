"""qd's own record that a launch's processes ended, written at its successful teardown, for one move exception alone.

A seat's down, restart, fresh start and move all end its launch through one teardown (Seat._end_down): the program's
whole process tree, read while its window still holds it, is ended and confirmed gone by pid and start, or the seat
is held on what is left (jail_end). Where that succeeds for a live program it read, this record says so, tied to that
exact launch: its time, pid and process start, and nothing else. One file per seat, written over at each teardown, so
it names only the latest ended launch.

Its readers are the move off a walled pool past a previous launch's stopped notices, where the record cannot prove
the task ended with its program (Service._closed_history_proved), and a seat reader's settlement of the previous
launch's registered watch stopped by a restart (harness.claude_watch.restart_watches), read again at every reading. A record that is missing, unreadable, out of form or
of another launch proves nothing there and holds that move; it changes no down, restart, fresh start or other move.
It is prospective: a launch ended before this record existed has none.

Its format says which teardown wrote it. Format 2 is written by the teardown that checks every process it observed
while ending the tree, the late children included (jail_end._ended), and only once that check found none left;
format 1 was written by the teardown before it. Every reader accepts either, unchanged in meaning (FORMATS), save a
reader that rests on that stronger check, which asks for format 2 alone (STRENGTHENED).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from . import durable, trusted_files

BOUND = 512  # the record's own size bound: more is out of form
FORMAT = 2  # written by the teardown that checks every observed process (jail_end._ended)
FORMATS = (1, 2)  # what every reader accepts, unchanged in meaning
STRENGTHENED = (2,)  # for a reader that rests on every observed process having been checked
JOURNAL_BOUND = 1 << 20  # the launch journal's bound, as its other readers keep it (claude_watch.joined_launches)


def record(trusted: Path, launched) -> bool:
    """Write the record for LAUNCHED, whose teardown has just ended every process of its tree. False where it could
    not be written: the teardown itself stands, and the move it serves holds."""
    try:
        data = dict(format=FORMAT, launch=launched.at, pid=launched.pid, start=str(launched.start))
        durable.replace_file(trusted / trusted_files.ENDED_LAUNCH, json.dumps(data, sort_keys=True) + '\n')
        return True
    except (OSError, TypeError, ValueError, AttributeError):
        return False


def proved(trusted: Path, launched_at: datetime, formats=FORMATS) -> bool:
    """Whether qd's own teardown recorded that the launch started at LAUNCHED_AT ended with every process of its
    tree. Anything missing, unreadable or out of form is not proved.

    A time names one launch only where the seat's own launch journal holds exactly one launch at it, whatever record
    it joined: two at one time, one launch joined to two records, a journal missing, over its bound or with a line
    out of form, and the record cannot say which launch it ended, so nothing is proved."""
    return ended_pid(trusted, launched_at, formats) is not None


def ended_pid(trusted: Path, launched_at: datetime, formats=FORMATS) -> int | None:
    """The pid of the launch at LAUNCHED_AT, from one read of the record fully checked as proved() checks it (its
    one reader), in one of FORMATS; None wherever that launch is not proved."""
    if not _one_launch_at(trusted, launched_at):
        return None
    try:
        with open(trusted / trusted_files.ENDED_LAUNCH, 'rb') as stream:
            raw = stream.read(BOUND + 1)
    except OSError:
        return None
    found = ended_identity(raw, launched_at, formats)
    return None if found is None else found[0]


def ended_identity(raw: bytes, launched_at: datetime, formats=FORMATS) -> tuple[int, str] | None:
    """The record's own check, on its bytes as read: (pid, process start) of the launch at LAUNCHED_AT, in one of
    FORMATS; None for anything out of form or of another launch. ended_pid reads the file and the journal around it;
    a caller holding the bytes alone (the release check's capture of its own seat) compares the launch it knows."""
    try:
        if len(raw) > BOUND:
            return None
        data = json.loads(raw.decode('utf-8'))
        at = datetime.fromisoformat(data['launch'])
        if (set(data) == {'format', 'launch', 'pid', 'start'} and type(data['format']) is int
                and data['format'] in formats and type(data['pid']) is int and data['pid'] > 0
                and isinstance(data['start'], str) and data['start'].isdigit()
                and at.utcoffset() is not None and at == launched_at):
            return data['pid'], data['start']
        return None
    except (ValueError, TypeError, KeyError, UnicodeDecodeError, AttributeError):
        return None


def _one_launch_at(trusted: Path, launched_at: datetime) -> bool:
    try:
        with open(trusted / trusted_files.LAUNCHES, 'rb') as stream:
            raw = stream.read(JOURNAL_BOUND + 1)
        if len(raw) > JOURNAL_BOUND:
            return False
        found = 0
        for line in raw.decode('utf-8').splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            at = datetime.fromisoformat(entry['at'])
            if not isinstance(entry.get('record'), str) or at.utcoffset() is None:
                return False
            found += at == launched_at
        return found == 1
    except (OSError, ValueError, TypeError, KeyError, UnicodeDecodeError, AttributeError):
        return False
