"""Bounded Linux capacity readings. No process discovery, clock policy or admission decisions."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import math
import os
from pathlib import Path
import time


PROC = Path('/proc')
CG = Path('/sys/fs/cgroup')
MAX_DEPTH = 32
MAX_BYTES = 256 * 1024


def read(path):
    with path.open('rb') as stream:
        data = stream.read(MAX_BYTES + 1)
    if not data or len(data) > MAX_BYTES or not data.endswith(b'\n'):
        raise ValueError('incomplete capacity reading')
    return data.decode('ascii')


def number(word):
    if not word.isdecimal() or len(word) > 20:
        raise ValueError('invalid kernel counter')
    return int(word)


def field(text, key):
    values, = [line.split()[1:] for line in text.splitlines() if line.split()[:1] == [key]]
    return values


def counter(text, key):
    value, = field(text, key)
    return number(value)


def hierarchy():
    # No guesses about missing ancestors on a subtree mount or a hybrid layout.
    mounts = [line.split() for line in read(PROC / 'self/mountinfo').splitlines()
              if ' - cgroup2 ' in line]
    if len(mounts) != 1 or mounts[0][3:5] != ['/', str(CG)]:
        raise ValueError('unresolved unified mount')
    member, = read(PROC / 'self/cgroup').splitlines()
    if not member.startswith('0::/'):
        raise ValueError('unresolved membership')
    path = Path(member[3:])
    if path.anchor != '/' or '..' in path.parts or len(path.parts) > MAX_DEPTH + 1:
        raise ValueError('unresolved ancestor')
    return [CG.joinpath(*path.parts[1:i]) for i in range(1, len(path.parts) + 1)]


def pressure(text, kind):
    value, = [part[6:] for part in field(text, kind) if part.startswith('total=')]
    return number(value)  # microseconds, cumulative


def limit(word):
    return None if word == 'max' else number(word)


@dataclass(frozen=True)
class Sample:
    ns: int
    utc_ns: int
    identity: tuple
    host_bytes: int
    available: int
    load: float
    cpus: Fraction
    idle_ticks: tuple[int, ...]
    ticks_per_second: int
    counters: dict
    swaps: tuple
    quotas: tuple

    def levels(self):
        return dict(host_bytes=self.host_bytes, available_bytes=self.available, load1=self.load,
                    effective_cpus=float(self.cpus), allowed_cpus=len(self.identity[0]),
                    swap_max_bytes=max(self.swaps, default=0))


def sample():
    allowed = frozenset(os.sched_getaffinity(0))
    ticks = os.sysconf('SC_CLK_TCK')
    load = os.getloadavg()[0]
    if not allowed or ticks <= 0 or not math.isfinite(load) or load < 0:
        raise ValueError('invalid CPU reading')
    idle = {}
    for line in read(PROC / 'stat').splitlines():
        words = line.split()
        if words and words[0].startswith('cpu') and words[0][3:].isdecimal():
            cpu = number(words[0][3:])
            if cpu in idle:
                raise ValueError('repeated CPU')
            idle[cpu] = number(words[4])  # user nice system idle, exclude iowait
    idle_ticks = tuple(idle[cpu] for cpu in sorted(allowed))
    amount, unit = field(read(PROC / 'meminfo'), 'MemAvailable:')
    if unit != 'kB':
        raise ValueError('invalid MemAvailable unit')
    host = available = number(amount) * 1024
    cpus = Fraction(len(allowed))
    vm = read(PROC / 'vmstat')
    counters = {(0, key): counter(vm, key) for key in ('pswpin', 'pswpout', 'oom_kill')}
    swaps, quotas, identities = [], [], []
    paths = hierarchy()
    for index, path in enumerate(paths):
        info = path.stat()
        identities.append((info.st_dev, info.st_ino))
        memory = read(path / 'memory.pressure' if index else PROC / 'pressure/memory')
        cpu = read(path / 'cpu.pressure' if index else PROC / 'pressure/cpu')
        counters[index, 'some_us'] = pressure(memory, 'some')
        counters[index, 'full_us'] = pressure(memory, 'full')
        counters[index, 'cpu_us'] = pressure(cpu, 'some')
        if not index:
            continue  # root capacity is the host
        quota, period = read(path / 'cpu.max').split()
        quota, period = limit(quota), number(period)
        if not period or quota == 0:
            raise ValueError('invalid CPU quota')
        usage = read(path / 'cpu.stat')
        if quota is not None or any(line.startswith('throttled_usec ') for line in usage.splitlines()):
            counters[index, 'throttled_us'] = counter(usage, 'throttled_usec')
        if quota is not None:
            cpus = min(cpus, Fraction(quota, period))
            counters[index, 'usage_us'] = counter(usage, 'usage_usec')
            quotas.append((index, Fraction(quota, period)))
        used = number(read(path / 'memory.current').strip())
        for name in ('memory.high', 'memory.max'):
            cap = limit(read(path / name).strip())
            if cap is not None:
                available = min(available, max(0, cap - used))
        swaps.append(number(read(path / 'memory.swap.current').strip()))
        events = read(path / 'memory.events')
        for key in ('high', 'max', 'oom', 'oom_kill'):
            counters[index, key] = counter(events, key)
    if read(PROC / 'self/cgroup').strip() != '0::/' + '/'.join(paths[-1].relative_to(CG).parts):
        raise ValueError('membership changed')
    return Sample(time.monotonic_ns(), time.time_ns(), (allowed, tuple(identities)), host, available,
                  load, cpus, idle_ticks, ticks, counters, tuple(swaps), tuple(quotas))


def interval(old, new):
    """Use one elapsed interval. Overlapping host and subtree counters are never added."""
    ns = new.ns - old.ns
    if (ns <= 0 or new.identity != old.identity or old.ticks_per_second != new.ticks_per_second
            or old.quotas != new.quotas or old.counters.keys() != new.counters.keys()
            or len(old.swaps) != len(new.swaps)):
        raise ValueError('incomparable capacity readings')
    delta = {key: value - old.counters[key] for key, value in new.counters.items()}
    idle = [b - a for a, b in zip(old.idle_ticks, new.idle_ticks, strict=True)]
    if min(idle) < 0 or min(delta.values()) < 0:
        raise ValueError('counter regression')
    free = min(new.cpus, Fraction(sum(idle) * 10**9, ns * new.ticks_per_second))
    for index, quota in new.quotas:
        free = min(free, quota - Fraction(delta[index, 'usage_us'] * 1000, ns))
    maxima = {}
    for (_, key), value in delta.items():
        maxima[key] = max(maxima.get(key, 0), value)
    maxima['swap_growth_bytes'] = max([0] + [b - a for a, b in zip(old.swaps, new.swaps)])
    return ns, max(0, free), maxima
