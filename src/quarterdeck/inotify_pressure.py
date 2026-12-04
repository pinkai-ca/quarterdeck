"""Bounded inotify instance-limit reading for private status."""

import os
from pathlib import Path

LIMIT = Path('/proc/sys/fs/inotify/max_user_instances')
LIMIT_BYTES = 32


def read_limit(path=LIMIT):
    """Read one bounded kernel scalar, once per detailed status invocation."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            data = os.read(descriptor, LIMIT_BYTES)
        finally:
            os.close(descriptor)
    except OSError:
        return None
    if len(data) == LIMIT_BYTES or not data.strip().isdigit():
        return None
    limit = int(data)
    return limit if limit <= 2**31 - 1 else None
