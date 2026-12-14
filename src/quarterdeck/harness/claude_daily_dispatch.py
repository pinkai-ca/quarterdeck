"""Dormant, once per entry on the installed child's main thread. Nothing schedules or launches it.

Cutover still needs a drained legacy worker and a durable choice under poll.lock before discovery.
The future source caller must finish projection before rollover, wake this entry on commit and restart,
and enforce the same choice in the legacy caller under attempt.lock before its claim. Today's legacy
caller can read the receipt before taking that lock and claim after our check. Never enable both.
"""

from contextlib import ExitStack, contextmanager
from datetime import timedelta
import fcntl
import os
import threading

from .. import release_chain as chain, release_daily_rehearsal as daily, release_rehearsal as rr, ship
from . import claude_admission, claude_bounded_rehearsal as rehearsal
from . import claude_rehearsal_expiry as expiry, claude_rehearsal_identity as identity, claude_release as releases

PROGRAM = rehearsal.PROGRAM
UNREADABLE = (OSError, ValueError, TypeError, KeyError, OverflowError, ship.ShipError, releases.Held)


class Busy(Exception):
    pass


@contextmanager
def _gate(path):
    """Try an existing writer's lock. Never create a missing claim or change the source fence."""
    fd = releases._owned_file(path, os.O_RDONLY, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy from None
        yield
    finally:
        os.close(fd)


@contextmanager
def _source(runtime):
    with releases._directory(runtime) as root, releases._state_folder(root) as source:
        with _gate(source.path / 'poll.lock'):
            yield releases._read_state(source.path)


@contextmanager
def _legacy(runtime, digest):
    folder = claude_admission.location(runtime, digest)
    try:
        folder.parent.lstat()
    except FileNotFoundError:
        yield False
        return
    with releases._directory(folder.parent, 0o700) as parent, _gate(parent.path / 'attempt.lock'):
        # Any existing history for this digest needs review, including an incomplete first attempt.
        yield digest in os.listdir(parent.fd)


def _report(origin, record, pairs):
    def settle(result, *, deadline):
        return rehearsal._checked_settlement(origin, record.digest, pairs, None, result, deadline=deadline)

    return daily.report_held(origin.runtime, record, recipients=pairs, settlement=settle, now=rehearsal.now)


def _interrupted(origin, record, pairs):
    """An ended worker can leave a completion or cleanup. It cannot authorize another launch."""
    deadline = chain.rehearsal_deadline(record)
    try:
        with rehearsal.Budget(delivery_end=deadline).working(cleanup=True):
            rehearsal.recover()
    except rr.Refused:
        if rehearsal.now() < deadline:
            return chain.Step('cleanup-pending', record)
    with chain._locked(origin.runtime, PROGRAM, create=False) as place:
        if place is None:
            return chain.Step('lock-busy')
        saved = chain._read(place, PROGRAM, record.digest)
        if saved != record:
            return chain.Step('changed', saved)
        check = chain._check_owner(place, saved, rehearsal.now, chain.current_owner(), chain.process_start)
        if check.action == 'gone':
            reason = ('the rehearsal deadline passed without cleanup proof' if rehearsal.now() >= deadline
                      else 'the rehearsal owner ended without a completion')
            chain._hold(place, saved, chain.REHEARSING, reason)
        elif saved.stage != chain.HELD:
            return chain.Step('changed', saved) if saved.stage == chain.REHEARSED else check
    return _report(origin, saved, pairs)


def _outstanding(record):
    return (record.stage in (chain.FOUND, *chain.RUNNING)
            or record.stage == chain.HELD and (record.report or {}).get('state') != 'delivered')


def _project(origin, state, candidate, binding, pairs, expected, older):
    """Compare a cheap source snapshot under the locks after the expensive verification outside them."""
    runtime, digest = origin.runtime, candidate.sha256
    with _source(runtime) as current, _legacy(runtime, digest) as prior, chain._locked(runtime, PROGRAM) as place:
        if place is None:
            return chain.Step('lock-busy')
        if (current != state or current.candidate() != candidate or not current.binding
                or current.binding != binding.fields.get('discovery') or current.look['batch'] != binding.fields['batch']
                or releases._daily_time(current.look).isoformat() != binding.fields['look_at']):
            return chain.Step('changed')
        rows = chain.records(runtime, PROGRAM)
        if None in rows:
            return chain.Step('changed')
        records = {row.digest: row for row in rows}
        record = records.get(digest)
        if record != expected:
            return chain.Step('changed', record)
        if record and record.stage == chain.EXPIRED:
            return chain.Step(chain.EXPIRED, record)
        if {row.digest: row for row in rows if row.digest != digest and _outstanding(row)} != older:
            return chain.Step('outstanding')
        timing = dict(recipients=dict(pairs), delivery_at=None, completed_at=None, alarms={})
        found = chain.Record(PROGRAM, candidate.version, digest, binding.fields['look_at'],
                             identity=binding.fields['identity'], timing=timing)
        if record is not None and record != found:
            return chain.Step('changed', record)
        chain._validate(chain._fields(found), PROGRAM, digest)
        if record and chain._completed(place, digest, chain.REHEARSING):
            reason = 'the rehearsal claim was interrupted'
            return chain.Step(chain.HELD, chain._hold(place, record, chain.FOUND, reason))
        attempted = prior or expiry.attempted(runtime, digest)
        with ExitStack() as guards:
            closures = expiry.closures(runtime, place, records, older, pairs, rehearsal.chain_route(),
                                       binding, rehearsal.now, guards)
            if closures and (attempted or record is not None):
                return chain.Step('outstanding')
            # A crash here leaves either no changes or the exact successor binding. If that
            # reservation itself expires, the next verified release must supersede it as well.
            identity.prepare_locked(origin, candidate, binding, place)
            for closed in closures:
                chain._write(place, closed)
            if record is None:
                chain._write(place, found)
        if attempted:
            return chain.Step(chain.HELD, chain._hold(place, found, chain.FOUND, 'an earlier attempt already exists'))
        return chain.Step(chain.FOUND, found)


def _dispatch(origin, pairs, pending):
    runtime = origin.runtime
    with _source(runtime) as state:
        if state.result == 'attempting':
            return chain.Step('deferred')
        if (state.result not in releases.VERIFIED_RESULTS or not isinstance(state.look, dict)
                or state.look.get('route') != releases.DAILY_ROUTE):
            return chain.Step('mismatch' if pending else 'no-daily-look')
        at = releases._daily_time(state.look)
        candidate = state.candidate()
    if candidate is None:
        return chain.Step('mismatch')
    older = {row.digest: row for row in pending if row.digest != candidate.sha256}
    if any(rehearsal.now() < chain.rehearsal_deadline(row) for row in older.values()):
        return chain.Step('mismatch')
    record = chain.read(runtime, PROGRAM, candidate.sha256)
    if any(row != record for row in pending if row.digest == candidate.sha256):
        return chain.Step('changed', record)
    if record is not None:
        if record.stage == chain.EXPIRED:
            return chain.Step(chain.EXPIRED, record)
        if not record.timing or record.timing['recipients'] != dict(pairs):
            return chain.Step('mismatch', record)
        if record.stage == chain.HELD:
            return _report(origin, record, pairs)
        if record.stage not in (chain.FOUND, chain.REHEARSED):
            return chain.Step('changed', record)
    route, look = rehearsal.chain_route(), chain.Look(at)
    if record and record.stage == chain.REHEARSED:
        # A capped chain call can return a prior success without checking the current receipt or installation.
        identity.verify(origin, candidate, look, route, record, stage=chain.REHEARSED)
        if identity.check_delivery(origin, candidate.sha256, pairs) != record:
            return chain.Step('changed')
        return chain.Step(chain.REHEARSED, record)

    end = at + timedelta(minutes=chain.DEADLINES['rehearsed'])
    tick, now = rehearsal.time.monotonic(), rehearsal.now()
    if now < at:
        return chain.Step('clock-unknown', record)
    if now >= end:
        return chain.Step('expired', record)
    limit = tick + (end - now).total_seconds()
    with rehearsal.Budget(delivery_end=end).working(cleanup=True):
        binding = identity._binding(origin, candidate, look, route)
        # No daily claim while a manual rehearsal owns the root. The rehearsal itself takes
        # ownership again and checks its shared one-attempt marker before either launch.
        root = rr.disposable_root()
        with ExitStack() as locks:
            try:
                locks.enter_context(rr.owned_root(root))
            except rr.Refused:
                return chain.Step('busy')
            step = _project(origin, state, candidate, binding, pairs, record, older)
    if step.action == chain.HELD:
        return _report(origin, step.record, pairs)
    if step.action != chain.FOUND:
        return step
    return rehearsal.enter(origin, candidate=candidate, look=look, engineering=dict(pairs)['engineering'],
                           attempting=False, bounded=True, found=step.record, limit=limit, source=state)


def dispatch(origin, *, engineering) -> tuple[chain.Step, ...]:
    """Return every owner concern and any recovery steps, or the outcome of one projected batch."""
    findings = []
    try:
        current = ship.load(origin.folder)
        pairs = identity.declared(current)
        checks = daily.check_owners(origin.runtime, PROGRAM, recipients=pairs, now=rehearsal.now,
                                    starts=chain.process_start)
        findings.extend(step for step in checks if step.action not in
                        (chain.FOUND, chain.REHEARSED, chain.HELD, 'gone'))
        if pairs != identity.declared(origin) or dict(pairs)['engineering'] != engineering:
            return (*findings, chain.Step('mismatch'))
        if (threading.current_thread() is not threading.main_thread()
                or any(rehearsal.signal.getitimer(rehearsal.signal.ITIMER_REAL))):
            return (*findings, chain.Step('timer-busy'))
        # Finish pending reports even if a different digest has an uncertain or overdue owner.
        pending = [step.record for step in checks if step.action in (chain.HELD, 'gone') and _outstanding(step.record)]
        waiting = [step.record for step in checks if step.action == chain.FOUND]
        for record in sorted(pending, key=chain.rehearsal_deadline):
            if record.stage == chain.HELD and rehearsal.now() >= chain.rehearsal_deadline(record):
                waiting.append(record)
                continue
            try:
                recover = _report if record.stage == chain.HELD else _interrupted
                findings.append(recover(current, record, pairs))
            except UNREADABLE:
                findings.append(chain.Step('unreadable', record))
        if not findings:
            findings.append(_dispatch(origin, pairs, waiting))
    except expiry.Unprojected:
        findings.append(chain.Step('unprojected'))
    except Busy:
        findings.append(chain.Step('busy'))
    except rr.Refused:
        findings.append(chain.Step('mismatch'))
    except UNREADABLE:
        findings.append(chain.Step('unreadable'))
    return tuple(findings)
