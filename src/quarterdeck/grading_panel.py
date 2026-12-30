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

An unreadable or stale mark is never read as an empty panel. The file is read as the status snapshot reads its own
(status_snapshot._bounded_bytes): without following a link, without blocking, and only when it is a regular file of at
most MAX_BYTES.
"""

from datetime import datetime
import json
import os
from pathlib import Path

MARK = Path('status-marks') / 'grading-panel.json'
STALE = 15 * 60  # seconds: three of the grading round's five-minute ticks
SKEW = 5 * 60  # seconds a mark may be ahead of this clock before it is out of form
MAX_BYTES = 4096
FIELDS = {'version', 'at', 'hands'}
EMPTY = 'grading: no hand on the panel'
UNREADABLE = 'grading: panel state unreadable'
STALE_TEXT = 'grading: panel state stale'


def alert(runtime: Path, now: float) -> str | None:
    """The one fixed line the grading mark gives at ``now`` (seconds since the epoch), or None."""
    from .status_snapshot import _bounded_bytes, _unique_object

    try:
        try:
            raw = _bounded_bytes(Path(runtime) / MARK, MAX_BYTES, flags=os.O_NOFOLLOW)
        except FileNotFoundError:
            return None  # no grading round on this ship
        if raw is None:
            return UNREADABLE  # not a regular file, or too large
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object)  # strict UTF-8; a repeated key refused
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
