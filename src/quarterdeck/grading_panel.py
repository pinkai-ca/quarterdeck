"""The grading panel's mark, as one fixed operational alert.

A ship's grading round may keep a mark at runtime/status-marks/grading-panel.json: {"version": 1, "at": <ISO time
with offset>, "hands": <the number of hands on its panel, or null where it could not read the panel>}. The status
line reads that file alone, and shows one of three fixed lines, never any text from the file:

- the mark is absent: nothing (a ship with no grading round);
- older than STALE: 'grading: panel state stale';
- unreadable, not a regular file, too large, malformed (a repeated key included), of another version, or with
  "hands": null: 'grading: panel state unreadable';
- "hands": 0: 'grading: no hand on the panel';
- a positive count: nothing.

An unreadable or stale mark is never read as an empty panel. The file is opened without following a link and without
blocking, and read only when it is a regular file of at most MAX_BYTES.
"""

from datetime import datetime
import json
import os
from pathlib import Path
import stat

MARK = Path('status-marks') / 'grading-panel.json'
STALE = 15 * 60  # seconds: three of the grading round's five-minute ticks
SKEW = 5 * 60  # seconds a mark may be ahead of this clock before it is out of form
MAX_BYTES = 4096
FIELDS = {'version', 'at', 'hands'}
EMPTY = 'grading: no hand on the panel'
UNREADABLE = 'grading: panel state unreadable'
STALE_TEXT = 'grading: panel state stale'
_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def _unique(pairs):
    """A repeated key (two "hands" that disagree, say) establishes nothing: the mark is out of form."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('repeated field')
    return fields


def _read(path: Path) -> bytes | None:
    """The mark's bytes; None when it is absent. OSError or ValueError when it is there but cannot be read as a mark."""
    try:
        fd = os.open(path, _FLAGS)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError('not a small regular file')
        raw = os.read(fd, MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_BYTES:
        raise ValueError('too large')
    return raw


def alert(runtime: Path, now: float) -> str | None:
    """The one fixed line the grading mark gives at ``now`` (seconds since the epoch), or None."""
    try:
        raw = _read(Path(runtime) / MARK)
        if raw is None:
            return None
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
        if not isinstance(data, dict) or set(data) != FIELDS:
            return UNREADABLE
        version, at, hands = data['version'], data['at'], data['hands']
        if type(version) is not int or version != 1 or not isinstance(at, str):
            return UNREADABLE
        if hands is not None and (type(hands) is not int or hands < 0):
            return UNREADABLE
        moment = datetime.fromisoformat(at)
        if moment.utcoffset() is None:
            return UNREADABLE
        age = now - moment.timestamp()
    except (OSError, ValueError, RecursionError, OverflowError):
        return UNREADABLE
    if age < -SKEW:
        return UNREADABLE
    if age > STALE:
        return STALE_TEXT
    if hands is None:
        return UNREADABLE
    return EMPTY if hands == 0 else None


def alerts(runtime: Path, now: float) -> list[str]:
    """The status line's list for this ship: at most one fixed line."""
    line = alert(runtime, now)
    return [line] if line else []
