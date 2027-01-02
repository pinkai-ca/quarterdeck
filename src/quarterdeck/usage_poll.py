"""An independent active clock for a declared subscription whose primary meter comes from joined records.

Only the service writes. Commit a reservation before launching a bounded child, then settle the attempt
and its chosen snapshot together through the ledger's ordinary standalone usage transaction.
"""

from dataclasses import dataclass
from datetime import UTC, timedelta
import json
import os
import subprocess
import sys
import time

from . import pool_fence, quota
from .harness import allowance
from .harness.limits import Usage
from .usage_cache import ABSENT_SPENT, parse

INTERVAL = 300
PENDING = 'status read unfinished'
CONFLICT = 'conflicting allowance snapshots at the same observation time'
INVALID = 'stored status read timing invalid; native reads held; needs a human'


@dataclass
class Job:
    process: subprocess.Popen
    deadline: float
    stamp: tuple
    pool: object


CHILD_ENVIRONMENT = ('HOME', 'PATH', 'LANG')


def _start(service, pool, deadline):
    from .service import ship_file_stamp
    stamp = service.ship_stamp
    if stamp is None or stamp != ship_file_stamp(service.ship) or pool_fence.refusal(pool):
        return None
    # The child reads the subscription's sign-in. As key_launch's child, it starts isolated (-I): neither the
    # service's working directory nor any PYTHON* variable joins its import path, and none is passed to it.
    process = subprocess.Popen(
        [sys.executable, '-I', '-B', '-m', allowance.__name__, str(service.ship.folder), pool.name,
         json.dumps(stamp), str(deadline), str(os.getpid())],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={k: os.environ[k] for k in CHILD_ENVIRONMENT if k in os.environ})
    return Job(process, deadline, stamp, pool)


def _stop(job):
    if job.process.poll() is None:
        job.process.kill()
        job.process.poll()
    job.process.stdout.close()


def discard_removed(service):
    logged = getattr(service, 'usage_poll_logged', {})
    for name in logged.keys() - service.ship.pools.keys():
        del logged[name]
    for name, job in list(getattr(service, 'usage_jobs', {}).items()):
        if service.ship.pools.get(name) != job.pool:
            _stop(job)
            del service.usage_jobs[name]


def close(service):
    jobs = getattr(service, 'usage_jobs', {})
    for job in jobs.values():
        _stop(job)
    deadline = time.monotonic() + 0.2
    for job in jobs.values():
        try:
            job.process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            return False
    return True


def _finish(service, pool, job, started, now):
    from .service import ship_file_stamp
    process = job.process
    if process.poll() is None:
        _stop(job)
        return Usage((), started, allowance.INTERRUPTED)
    with process.stdout:
        if process.returncode != 0:
            return Usage((), started, allowance.INTERRUPTED)
        raw = process.stdout.read(4096)
    if (job.stamp != service.ship_stamp or job.stamp != ship_file_stamp(service.ship)
            or job.pool != pool or pool_fence.refusal(pool)):
        return Usage((), started, allowance.CHANGED)
    return allowance.decode(raw, pool, started, now)


def _choose(rows, observation):
    """Do not let a replay invalidate a later tuple, a failed attempt or its absence receipts."""
    if any(r.error and r.error != ABSENT_SPENT and parse(r.attempted_at) is not None
           and observation.read_at <= parse(r.attempted_at) for r in rows):
        return None  # an old replay cannot advance the recovery threshold on a failed read
    latest = max((parse(r.read_at) for r in rows if r.complete), default=None)
    if latest is None:
        return observation
    if observation.read_at < latest:
        return None
    if observation.read_at == latest:
        previous = {(r.window, r.used, parse(r.resets_at)) for r in rows if parse(r.read_at) == latest}
        offered = {(w.name, w.used, w.resets_at) for w in observation.windows if not w.error}
        if previous == offered and len(offered) == len(observation.windows):
            return None
        return Usage((), latest, CONFLICT, called=False)
    return observation


def _fresh(book, name, rows, now, reader):
    if not rows or not all(row.current(now) and 0 <= (now - parse(row.read_at)).total_seconds() < INTERVAL
                           for row in rows):
        return False
    names = {row.window for row in rows} | {w for p, w in book.usage.absent(now) if p == name}
    return len({row.read_at for row in rows}) == 1 and names == {w for _, w in reader.headline_windows()}


def _state(book, name, now):
    row = book.db.execute('SELECT started,retry_at,error FROM usage_polls WHERE pool=?', (name,)).fetchone()
    if row is None:
        return None, None, None
    start, retry = parse(row[0]), parse(row[1])
    if (start is None or retry is None or not INTERVAL <= (retry - start).total_seconds() <= 2 * quota.BACKOFF_MAX
            or start > now + timedelta(seconds=quota.BACKOFF_MAX)):
        raise ValueError
    return start, retry, row[2]


def _settle(service, name, started, now, result, rows, record=None, *, interrupted_until=None):
    """A newer seat observation wins even over a late failure. Keep the poll verdict independently."""
    book = service.ledger
    retry = interrupted_until or max(now, started) + timedelta(seconds=max(INTERVAL, result.retry_after or 0))
    delay = max(0, (retry - now).total_seconds())
    skipped = isinstance(result, allowance.RecordOnly)
    selected = _choose(rows, result) if result.windows else None
    if skipped:
        # Settle the reservation alone unless the independent record scan has a new reading or error.
        selected = record
    elif record and not record.error:
        if selected and selected.read_at == record.read_at:
            def values(usage):
                return {(w.name, w.used, w.resets_at) for w in usage.windows}
            if values(selected) != values(record):
                selected = Usage((), now, CONFLICT, called=False)
        elif not selected or record.read_at > selected.read_at:
            selected = record
    error = result.error or (selected.error if selected else None)
    failed = (not skipped and not result.windows and not (selected and selected.read_at > started)
              and not any(r.complete and parse(r.read_at) > started for r in rows))

    def write():
        book.db.execute('UPDATE usage_polls SET retry_at=?,error=? WHERE pool=?',
                        (quota.stamp(retry), allowance.SKIPPED if skipped else error, name))
        if selected:
            reason = book.usage.record(name, selected, now)
        if failed:
            # Date a failed call at its reservation. A later event can recover it even if we
            # did not see the event until after the failure was collected.
            reason = book.usage.record(name, result, started)
        if selected or failed:
            book.quota.usage_read(name, started if failed else now, reason, commit=False)

    # A failed commit cannot grant an earlier request in the running service.
    service.usage_poll_floor[name] = max(service.usage_poll_floor.get(name, 0) if interrupted_until else 0,
                                         time.monotonic() + delay)
    book._commit_usage_attempt(write)
    if skipped:
        return  # no active failure or recovery
    # Passive record reads can clear quota's usage_logged between two identical
    # failed status reads. Only committed active outcomes change this notice.
    if not hasattr(service, 'usage_poll_logged'):
        service.usage_poll_logged = {}
    logged = service.usage_poll_logged
    if error:
        if logged.get(name) != (error, result.called):
            service.log('usage', pool=name, error=error, no_call=not result.called)
            logged[name] = (error, result.called)
    elif name in logged:
        service.log('usage', pool=name, recovered=True, no_call=not result.called)
        del logged[name]


def refresh(service, pool, reader, now, records):
    name, book = pool.name, service.ledger
    if not hasattr(service, 'usage_jobs'):
        service.usage_jobs, service.usage_poll_floor, service.usage_checks = {}, {}, {}
    book.prepare_usage()
    try:
        started, retry, error = _state(book, name, now)
    except ValueError:
        if service.usage_logged.get(name) != INVALID:
            service.log('usage', pool=name, error=INVALID, no_call=True)
            service.usage_logged[name] = INVALID
        return
    job = service.usage_jobs.get(name)
    if job and job.process.poll() is None and time.monotonic() < job.deadline:
        return
    checked = service.usage_checks.get(name)
    if (error != PENDING and checked and 0 <= (now - checked).total_seconds() < reader.usage_interval
            and not (retry and checked < retry <= now)):
        if not book.db.execute("SELECT 1 FROM wall_events WHERE pool=? AND superseded=0 AND observed_at>? LIMIT 1",
                               (name, quota.stamp(checked))).fetchone():
            return

    # Recheck joined events on return, including turns that arrived while the child ran. Validate the
    # child's generation after that potentially long scan. Never submit a stale reading as a new attempt.
    try:
        observation = records()
    except (OSError, ValueError, OverflowError):
        observation = Usage((), now, 'joined usage observation unavailable', called=False)
    now = quota.datetime.now(UTC)
    service.usage_checks[name] = now
    rows = book.usage.rows(name)
    result = None
    if error == PENDING:
        service.usage_jobs.pop(name, None)
        result = (_finish(service, pool, job, started, now) if job else
                  Usage((), started, allowance.INTERRUPTED))
    if observation.error:
        # The record reader dates failures at scan time. That is never evidence newer than a status reading.
        chosen = observation if any(r.bucket_name != allowance.STATUS and r.current(now) for r in rows) else None
    else:
        chosen = _choose(rows, allowance.from_record(reader, observation))
    if result:
        _settle(service, name, started, now, result, rows, chosen, interrupted_until=retry if not job else None)
        return
    if chosen:
        quota.record_read(service, name, chosen, reader.usage_interval, now)
        rows = book.usage.rows(name)
    if ((retry and now < retry) or time.monotonic() < service.usage_poll_floor.get(name, 0)
            or _fresh(book, name, rows, now, reader)):
        return

    # A crash between reservation and settlement must cover even a GET at the end of the child's lifetime.
    now = quota.datetime.now(UTC)
    deadline = time.monotonic() + allowance.TIMEOUT
    until = now + timedelta(seconds=INTERVAL + allowance.TIMEOUT)
    book._commit_usage_attempt(lambda: book.db.execute(
        'INSERT OR REPLACE INTO usage_polls VALUES (?,?,?,?)',
        (name, quota.stamp(now), quota.stamp(until), PENDING)))
    service.usage_poll_floor[name] = deadline + INTERVAL
    try:
        job = _start(service, pool, deadline)
    except Exception:
        job = None
    if job:
        service.usage_jobs[name] = job
    else:
        _settle(service, name, now, now, Usage((), now, allowance.INTERRUPTED, called=False), rows)
