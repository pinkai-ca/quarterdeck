"""Display evidence for file-watch fallback, scoped to its living owner."""

import errno
import json
import math
import os
import sys
import time

from . import operational_notices, post_dir, servicectl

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
    'targets-absent': 'watch target directories are absent',
    'awaiting-wait': 'reopened watches await a successful wait',
    'directory': 'directory could not be checked',
    'registration': 'watch registration failed',
    'select': 'inotify wait failed',
    'read': 'inotify read failed',
    'removed': 'watch removed',
    'replaced': 'post store directory replaced',
    'overflow': 'event queue overflowed',
    'drain': 'event queue could not be drained',
}
SUSTAINED_SECONDS = 5
MAX_BYTES = 4096
WRITE_FAILURE = 'file-watch evidence could not be written'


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
        self.runtime = runtime
        self.path = runtime / FILES[owner]
        self.notice = f'file-watch-{owner}-write.json'
        self.pid = os.getpid()
        self.start = None
        self.current = {}
        self.published = None
        self.notice_renew_at = None

    def update(self, issues):
        now = time.monotonic()
        # Keep one current cause per scope, even when several seat folders fail.
        reasons = dict(reversed(issues))
        # A shared instance failure overlaps every folder that relies on the tick.
        arrivals_since = self.current.get('arrivals', (None, now))[1]
        if 'arrivals' in reasons and 'arrivals' not in self.current:
            arrivals_since = min((since for _, since in self.current.values()), default=now)
        self.current = {scope: (cause, self.current.get(scope, (None, arrivals_since))[1])
                        for scope, cause in reasons.items()}
        if self.current != self.published:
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
                # The last atomic publication still stands. The next pass retries the current observation.
                self._notice_failure(now)
                return
            self.published = self.current
        self._clear_notice()

    def _notice_failure(self, now):
        if self.notice_renew_at is None or now >= self.notice_renew_at:
            try:
                operational_notices.publish(self.runtime, self.notice, WRITE_FAILURE)
            except OSError:
                return  # the independent notice path can fail too
            self.notice_renew_at = now + operational_notices.MAX_TTL_NS / 1e9 / 2

    def _clear_notice(self):
        if self.notice_renew_at is not None:
            try:
                operational_notices.remove(self.runtime, self.notice)
            except OSError:
                return  # retry on the next observation; the notice also expires
            self.notice_renew_at = None

    def clear(self):
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass  # only a matching, living owner may be displayed
        self._clear_notice()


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


def local_words(subject, cause, fallback):
    return f'{subject} file watch fallback ({cause}), {fallback}'


class LocalNotice:
    """One stderr notice per change, owned by the query that observed it."""

    def __init__(self, subject, fallback):
        self.subject, self.fallback = subject, fallback
        self.previous = None

    def update(self, cause):
        if cause == self.previous:
            return
        self.previous = cause
        message = (local_words(self.subject, cause, self.fallback) if cause
                   else f'{self.subject} file watch restored')
        try:
            print(f'qd: {message}', file=sys.stderr, flush=True)
        except OSError:
            pass  # the read or viewer does not depend on the diagnostic stream
