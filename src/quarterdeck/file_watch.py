"""Display evidence for file-watch fallback, scoped to its living owner."""

import errno
import json
import math
import os
import sys
import time

from . import post_dir, servicectl

SERVICE = 'service'
INDEX = 'post-index'
FILES = {SERVICE: 'file-watch-arrivals.json', INDEX: 'file-watch-post-index.json'}
DETAIL = {
    'arrivals': 'affected requests, post arrivals and follow controls rely on the ship tick',
    'requests': 'request arrivals rely on the ship tick',
    'post store': 'newly filed post relies on the ship tick',
    'post drops': 'affected post drops rely on the ship tick',
    'follow controls': 'follow control arrivals rely on the ship tick',
    'post index': 'thread and post-reference lookups use the canonical store',
}
STAGES = {
    'unsupported': 'inotify unavailable',
    'instance': 'inotify instance unavailable',
    'directory': 'directory could not be checked',
    'registration': 'watch registration failed',
    'select': 'inotify wait failed',
    'read': 'inotify read failed',
    'removed': 'watch removed',
    'overflow': 'event queue overflowed',
    'drain': 'event queue could not be drained',
}
SUSTAINED_SECONDS = 5
MAX_BYTES = 4096


def reason(stage, code=None):
    label = STAGES[stage]
    return f'{label} ({errno.errorcode[code]})' if code in errno.errorcode else label


def _valid_reason(value):
    if not isinstance(value, str):
        return False
    label, separator, code = value.partition(' (')
    return label in STAGES.values() and (not separator or code.endswith(')') and code[:-1] in errno.errorcode.values())


class Publication:
    """Write only changes, keeping the onset of each continuing affected scope."""

    def __init__(self, runtime, owner):
        self.path = runtime / FILES[owner]
        self.pid = os.getpid()
        self.start = None
        self.current = {}
        self.published = None
        self.retry_at = float('-inf')

    def update(self, issues):
        now = time.monotonic()
        # Keep one current cause per scope, even when several seat folders fail.
        reasons = dict(reversed(issues))
        self.current = {scope: (cause, self.current.get(scope, (None, now))[1]) for scope, cause in reasons.items()}
        if self.current == self.published or now < self.retry_at:
            return
        try:
            if self.current:
                self.start = self.start or servicectl.process_start(self.pid)
                if self.start is None:
                    raise OSError('file-watch owner unavailable')
                data = dict(pid=self.pid, start=self.start, issues=self.current)
                post_dir.replace_bytes(self.path, json.dumps(data).encode(), mode=0o600)
            else:
                self.path.unlink(missing_ok=True)
        except (OSError, ValueError):
            self.retry_at = now + 60
            self.clear()
        else:
            self.published = self.current

    def clear(self):
        self.published = None
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass  # only a matching, living owner may be displayed


def _read(runtime, owner, now):
    from .status_snapshot import _bounded_bytes

    try:
        data = json.loads(_bounded_bytes(runtime / FILES[owner], MAX_BYTES, flags=os.O_NOFOLLOW))
        pid, start, issues = data['pid'], data['start'], data['issues']
        if type(pid) is not int or pid <= 0 or not isinstance(start, str) or not start.isascii() or not start.isdigit():
            return []
        if not isinstance(issues, dict) or len(issues) > len(DETAIL):
            return []
        if owner == SERVICE:
            beat = servicectl.read_heartbeat(runtime)
            if beat is None or beat[0] != pid or not servicectl.alive(runtime):
                return []
        if servicectl.process_start(pid) != start:
            return []
        allowed = DETAIL.keys() - {'post index'} if owner == SERVICE else {'post index'}
        return [dict(scope=scope, cause=cause, sustained=now - since >= SUSTAINED_SECONDS)
                for scope, (cause, since) in sorted(issues.items())
                if (scope in allowed and _valid_reason(cause) and type(since) in (int, float)
                    and math.isfinite(since) and 0 <= since <= now)]
    except (OSError, TypeError, ValueError, KeyError, OverflowError, RecursionError):
        return []


def readings(ship):
    now = time.monotonic()
    found = _read(ship.runtime, SERVICE, now)
    if getattr(ship, 'post_index', False):
        found += _read(ship.runtime, INDEX, now)
    return found


def words(issue, *, detail=False):
    scope, cause = issue['scope'], issue['cause']
    affected = DETAIL[scope] if detail else ('canonical lookup' if scope == 'post index' else 'polling')
    return f'{scope} file watch fallback ({cause}), {affected}'


class LocalNotice:
    """One notice per change, each owned by the query or viewer that observed it."""

    def __init__(self, subject, fallback):
        self.subject, self.fallback = subject, fallback
        self.previous = None

    def update(self, cause):
        if cause == self.previous:
            return
        self.previous = cause
        message = (f'{self.subject} file watch fallback ({cause}), {self.fallback}' if cause
                   else f'{self.subject} file watch restored')
        try:
            print(f'qd: {message}', file=sys.stderr, flush=True)
        except OSError:
            pass  # the read or viewer does not depend on the diagnostic stream
