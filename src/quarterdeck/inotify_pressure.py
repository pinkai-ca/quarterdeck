"""Account-level inotify instance pressure for status display."""

from dataclasses import dataclass
import os
from pathlib import Path

LIMIT = Path('/proc/sys/fs/inotify/max_user_instances')
LIMIT_BYTES = 32
FREE_WARN, FREE_CLEAR = 16, 24
USED_WARN, USED_CLEAR = 256, 248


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


@dataclass(frozen=True)
class Pressure:
    limit: int | None
    used: int | None
    few_free: bool
    many_used: bool

    @property
    def free(self):
        return max(0, self.limit - self.used) if self.limit is not None and self.used is not None else None

    def alert(self):
        if self.free is None:
            return None
        reasons = []
        if self.few_free:
            reasons.append(f'{self.free} free')
        if self.many_used:
            reasons.append(f'{self.used} used')
        return f'inotify instances: {", ".join(reasons)}' if reasons else None


def observe(limit, exact_used=None, previous=None):
    """Keep each hysteresis latch through an unknown observation without showing a number."""
    few_free = previous.few_free if previous else False
    many_used = previous.many_used if previous else False
    if type(exact_used) is not int or exact_used < 0 or type(limit) is not int or limit < 0:
        return Pressure(limit, None, few_free, many_used)
    free = max(0, limit - exact_used)  # a lowered limit need not kill already open instances
    return Pressure(limit, exact_used, free < (FREE_CLEAR if few_free else FREE_WARN),
                    exact_used > (USED_CLEAR if many_used else USED_WARN))


def reading():
    # Linux publishes the limit, but no exact, account-scoped usage scalar.
    # Walking processes or their descriptors cannot certify that count.
    return observe(read_limit())


def detail(limit, used, free, warning):
    if free is None:
        limit_text = f'limit {limit}' if limit is not None else 'limit unknown'
        return f'inotify instances: account count unknown ({limit_text})'
    text = f'inotify instances: {used} used, {free} free (limit {limit})'
    return f'{text}, {warning}' if warning else text
