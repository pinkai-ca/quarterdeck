"""Source presence for diagnostics, using file metadata alone."""

import stat
from pathlib import Path

from ..record_location import destination
from .codex import compressed_record_path


def source_present(value: str) -> bool | None:
    """Return None for unreadable evidence and False for a proved absent source."""
    if not isinstance(value, str) or not Path(value).is_absolute():
        return None
    record = Path(value)
    candidates = [(record, True), (destination(record), True)]
    if (compressed := compressed_record_path(record)) is not None:
        candidates.extend(((compressed, False), (destination(compressed), False)))
    for source, supported in candidates:
        if source is None:
            continue
        try:
            mode = source.stat().st_mode
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return None
        return True if supported and stat.S_ISREG(mode) else None
    return False
