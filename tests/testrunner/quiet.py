"""Explicit non-signing whole trials. Readings are estimates, never permission to widen."""
from __future__ import annotations

import math
import os
import time

from . import headroom, resources, scratch
from .layout import Refused


GIB = 1024 ** 3
SECOND = 10**9
WIDE = 24
ORDINARY = 8


def validate(args):
    if not getattr(args, 'quiet_machine', False):
        return
    excluded = ('targets', 'ci_layout', 'jail', 'claude_standing', 'ci_ordered')
    if not math.isfinite(getattr(args, 'wait', 0)):
        raise Refused('a quiet reservation requires a finite slot wait')
    if (getattr(args, 'verb', None) != 'run' or getattr(args, 'lane', None) != 'whole'
            or getattr(args, 'workers', None) is not None or any(getattr(args, key, False) for key in excluded)):
        raise Refused('--quiet-machine requires ordinary run --whole without -n')


def priority(memory_mib):
    """Called only in the wide pytest child, before exec."""
    os.nice(5)
    resources.apply_memory(memory_mib)


def admission(value, promised):
    if value.cpus < 32:
        return 'fewer than 32 effective CPUs'
    if value.load > 8:
        return 'one-minute load above eight'
    if value.available - promised < 36 * GIB:
        return 'less than 36 GiB after reservations'
    return None


def pressure(changes):
    for key in ('pswpin', 'pswpout', 'swap_growth_bytes', 'high', 'max', 'oom', 'oom_kill', 'full_us'):
        if changes.get(key, 0):
            return 'new memory pressure: ' + key
    return None


class Trial:
    def __init__(self, requested):
        self.requested = requested
        self.wide = False
        self.fallback = None
        self.stop = None
        self.previous = None
        self.next_ns = 0
        self.low_idle = self.stalls = 0
        self.promised = 0
        self.data = dict(phases={}, first_issue=None, stop=None, eligible=False, non_signing=True,
                         time_units='[UTC ns, monotonic ns]', interval_ns=SECOND,
                         limits='sampled capacity, gaps possible, external service comparison required')

    def width(self, selection, args):
        args.workers = WIDE if self.wide else ORDINARY
        selection.update(workers=args.workers, slots=4 if self.wide else 1,
                         quiet_machine=dict(requested=WIDE, actual=args.workers, non_signing=True,
                                            reason=self.fallback))

    def acquire(self, slot, note, args, selection, started):
        deadline = started + max(0, args.wait)
        if self.requested:
            def admit():
                self.fallback = self.observe('setup', boundary='admission', root=slot.root)
                return self.fallback is None

            self.wide = slot.try_all(admit)
            if not self.wide:
                self.fallback = self.fallback or 'four slots unavailable'
            self.width(selection, args)
            note.update(workers=args.workers, quiet_machine=True)
            if self.wide:
                slot.describe(note)
                return
            slot.acquire(note, args.wait, deadline=deadline)
        else:
            slot.acquire(note, args.wait)
        self.observe('setup', boundary='ordinary', root=slot.root)

    def prelaunch(self, slot, note, args, result):
        self.observe('setup', boundary='prelaunch', root=slot.root, own=result['run'])
        if self.wide and self.data['first_issue']:
            self.fallback = self.data['first_issue']['reason']
            self.wide = False
            self.width(result['selection'], args)
            result['environment']['workers'] = args.workers
            note['workers'] = args.workers
            slot.narrow({**note, 'run': result['run']})
        self.low_idle = self.stalls = 0

    def observe(self, phase, *, boundary=None, root=None, own=None):
        """Forced boundary reads do not add a second vote to a sustained-pressure decision."""
        now = time.monotonic_ns()
        if boundary is None and now < self.next_ns:
            return None
        stats = self.data['phases'].setdefault(phase, dict(samples=0, max_gap_ns=0, maxima={}, minima={}))
        active = phase == 'pytest'
        try:
            if root is not None:
                self.promised = scratch.other_promises(root, own)
            value = headroom.sample()
            issue = self.record(stats, value, phase, boundary)
            stamp = [value.utc_ns, value.ns]
        except (OSError, ValueError, KeyError, IndexError, OverflowError, RecursionError, Refused) as error:
            stamp = [time.time_ns(), time.monotonic_ns()]
            issue = 'unknown capacity: ' + type(error).__name__
            self.previous = None
            stats['unknown'] = stats.get('unknown', 0) + 1
            stats.setdefault('first_unknown', dict(at=stamp, reason=issue, boundary=boundary))
        self.next_ns = stamp[1] + SECOND
        if issue:
            event = dict(phase=phase, at=stamp, reason=issue)
            if self.data['first_issue'] is None:
                self.data['first_issue'] = event
            if active and self.wide and self.stop is None:
                self.stop = issue
                self.data['stop'] = event
        return issue

    def record(self, stats, value, phase, boundary):
        stamp = [value.utc_ns, value.ns]
        stats['samples'] += 1
        stats.setdefault('start', stamp)
        stats['end'] = stamp
        levels = value.levels()
        levels['promised_bytes'] = self.promised
        levels['remaining_bytes'] = value.available - self.promised
        if boundary:
            stats[boundary] = dict(at=stamp, **levels)
        previous, self.previous = self.previous, value
        issue = None
        if previous is not None:
            ns, idle, changes = headroom.interval(previous, value)
            stats['max_gap_ns'] = max(stats['max_gap_ns'], ns)
            if phase == 'pytest' and ns > 3 * SECOND:
                issue = 'pytest sampling gap over three seconds'
            issue = issue or pressure(changes)
            levels.update(changes, interval_ns=ns, memory_some_percent=changes['some_us'] * 100_000 / ns)
            levels['idle_cpus'] = float(idle)
            if boundary is None:
                self.stalls = self.stalls + 1 if changes['some_us'] * 1000 * 100 >= ns else 0
                self.low_idle = self.low_idle + 1 if idle < 4 else 0
                if self.stalls >= 2:
                    issue = issue or 'sustained memory pressure'
                if self.low_idle >= 2:
                    issue = issue or 'sustained CPU pressure'
        for key, amount in levels.items():
            for collection, better in ((stats['minima'], min), (stats['maxima'], max)):
                if key not in collection or better(amount, collection[key][0]) != collection[key][0]:
                    collection[key] = [amount, *stamp]
        if phase == 'setup' and boundary:
            return issue or admission(value, self.promised)
        if value.cpus < 32:
            return issue or 'CPU capacity fell below 32'
        if levels['remaining_bytes'] <= 16 * GIB:
            return issue or 'service reserve threatened'
        return issue

    def finish(self, result):
        self.observe('cleanup', boundary='final')
        outcome = result['outcome']
        timing = result['evidence'].get('timing', {}).get('cases', {})
        proof = timing.get('identity_check', {})
        self.data['eligible'] = bool(
            not self.data['first_issue'] and self.requested == self.wide
            and outcome['status'] == 'passed' and outcome['wrapper_exit'] == outcome['pytest_exit'] == 0
            and result['cleanup']['outcome'] == 'complete' and proof.get('complete')
            and not timing.get('counts', {}).get('invalid', 0)
            and result['evidence']['complete'] and not outcome['group_survivors_stopped']
            and proof.get('workers') == result['selection']['workers']
            and self.data['phases'].get('pytest', {}).get('exit'))
