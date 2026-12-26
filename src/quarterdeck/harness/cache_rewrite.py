"""An estimate within the write counter. Never part of a provider bill."""

from dataclasses import dataclass
from datetime import datetime, timedelta

DEFAULT_CACHE_SECONDS = 3600
_ABSENT = object()


def timestamp(value):
    """Only an explicit offset can establish elapsed time across calls."""
    if isinstance(value, str):
        try:
            at = datetime.fromisoformat(value)
        except ValueError:
            return None
        if at.tzinfo is not None:
            return at
    return None


def _count(n):
    return type(n) is int and n >= 0


def _lifetime(write, split):
    if split is _ABSENT:
        return DEFAULT_CACHE_SECONDS
    if not isinstance(split, dict):
        return None
    short = split.get('ephemeral_5m_input_tokens')
    long = split.get('ephemeral_1h_input_tokens')
    if (not _count(short) or not _count(long) or short + long != write or not write
            or len(split) != 2):
        return None
    # With both buckets present we cannot identify which part a later read retained.
    return 3600 if long else 300


@dataclass(frozen=True)
class Call:
    started: datetime
    ended: datetime
    read: int
    write: int
    lifetime: int

    @classmethod
    def measured(cls, started, ended, usage, read_key, write_key):
        if (not isinstance(usage, dict) or started is None or ended is None
                or started.tzinfo is None or ended.tzinfo is None or ended < started):
            return None
        read, write = usage.get(read_key), usage.get(write_key)
        if not _count(read) or not _count(write):
            return None
        lifetime = _lifetime(write, usage.get('cache_creation', _ABSENT))
        if lifetime is None:
            return None
        return cls(started, ended, read, write, lifetime)


class History:
    """One conversation, one preceding actual call. An unproved step breaks adjacency."""

    def __init__(self):
        self.previous = None

    def clear(self):
        self.previous = None

    def advance(self, current):
        prior = self.previous
        self.previous = current
        if current is None or prior is None:
            return 0
        if current.started <= prior.ended:
            self.clear()
            return 0
        if current.started - prior.ended <= timedelta(seconds=prior.lifetime):
            return 0
        return min(current.write, max(0, prior.read + prior.write - current.read))
