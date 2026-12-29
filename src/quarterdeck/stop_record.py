"""The stop caller's observations. No measurement contributes to the stop proof."""

import json
import os
from pathlib import Path
import secrets
import stat
from time import monotonic_ns

from .procstat import EXITED


TAIL = 65536


def _observe(operation, *args):
    """An unavailable reading or a failed publication must not mask the stop's own outcome."""
    try:
        return operation(*args)
    except Exception:
        return None


def _line(runtime):
    """Reference the complete line at the sampled end, without retaining its contents."""
    fd = os.open(runtime / 'log' / 'service.jsonl', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        size = min(TAIL, info.st_size)
        if not stat.S_ISREG(info.st_mode) or not size:
            return None
        base = info.st_size - size
        tail = os.pread(fd, size, base)
        if len(tail) != size or not tail.endswith(b'\n'):
            return None
        offset = tail.rfind(b'\n', 0, size - 1) + 1
        if (base and not offset) or offset == size - 1:
            return None
        return dict(device=info.st_dev, inode=info.st_ino, begin=base + offset, end=info.st_size)
    finally:
        os.close(fd)


def _ticks(pid, start):
    """Only the leader task. stat fields 14 and 15 are ticks, field 22 identifies the launch."""
    path = Path(f'/proc/{pid}/task/{pid}/stat')
    with path.open('rb', buffering=0) as stream:
        raw = stream.read(4096)
    if not raw.endswith(b'\n'):
        return None
    before, fields = raw.rsplit(b')', 1)
    parts = fields.split()
    if (len(parts) < 20 or not before.startswith(f'{pid} ('.encode()) or parts[19].decode() != start
            or parts[0].decode() in EXITED or not parts[11].isdigit() or not parts[12].isdigit()):
        return None
    return int(parts[11]) + int(parts[12])


def _publish(runtime, name, row):
    folder = runtime / 'evidence' / 'service-stops'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = (json.dumps(row, separators=(',', ':')) + '\n').encode()
    temporary = folder / f'.{secrets.token_hex(16)}.tmp'
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    try:
        try:
            if os.write(fd, data) != len(data):
                return
        finally:
            os.close(fd)
        os.link(temporary, folder / name)  # a competing publication cannot be overwritten
    finally:
        temporary.unlink(missing_ok=True)


class Record:
    def __init__(self, runtime):
        self.runtime = runtime
        self.sent = False
        self.origin = None
        self.free_seen = self.gone_seen = self.kill_started = False
        self.row = dict(free_ms=None, gone_ms=None, kill_ms=None, term_ticks=None,
                        free_ticks=None, last_ticks=None, last_ms=None)

    def prepare(self, pid, start):
        self.pid, self.start = pid, start
        rate = _observe(os.sysconf, 'SC_CLK_TCK')
        self.row.update(pid=pid, start=start, ticks_per_second=rate if rate and rate > 0 else None,
                        log_line=_observe(_line, self.runtime), term_ticks=_observe(_ticks, pid, start))

    def term(self):
        # Nothing blocking between the stop's final identity check and its signal.
        self.origin = _observe(monotonic_ns)

    def elapsed(self):
        now = _observe(monotonic_ns)
        if now is not None and self.origin is not None and now >= self.origin:
            return (now - self.origin) // 1_000_000
        return None

    def sample(self):
        """Keep just the last successful live reading after TERM and before tree termination."""
        if self.sent and not self.gone_seen and not self.kill_started:
            ticks = _observe(_ticks, self.pid, self.start)
            previous = self.row['last_ticks']
            if previous is None:
                previous = self.row['term_ticks']
            if ticks is not None and previous is not None and ticks < previous:
                return None
            if ticks is not None:
                self.row.update(last_ticks=ticks, last_ms=self.elapsed())
            return ticks
        return None

    def free(self, current, legacy):
        if self.sent and not self.free_seen:
            self.free_seen = True
            when = self.elapsed()
            ticks = self.sample()
            # With neither lock present locked() may be reporting a stale heartbeat alone.
            if _observe(current.is_file) or _observe(legacy.is_file):
                self.row.update(free_ms=when, free_ticks=ticks)

    def gone(self):
        if self.sent and not self.gone_seen:
            self.gone_seen = True
            self.row['gone_ms'] = self.elapsed()

    def killing(self):
        if self.sent:
            self.sample()
            self.kill_started = True
            self.row['kill_ms'] = self.elapsed()

    def publish(self):
        if self.sent:
            self.sent = False
            stamp = self.origin if self.origin is not None else _observe(secrets.token_hex, 16)
            if stamp is not None:
                _observe(_publish, self.runtime, f'{self.pid}-{stamp}.json', self.row)
