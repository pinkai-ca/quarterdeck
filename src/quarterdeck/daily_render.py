"""Nightly checks waiting for a healthy render return. No timer or service pass scans the queue."""

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from . import check, daily_live, harness, local_engines, post, render_lend, ship, ship_locks
from .harness import record_file

FILE = 'daily-render.json'
LIMIT = 65536


@dataclass(frozen=True)
class Pending:
    program: str
    day: str
    engine: str
    endpoint: str
    generation: str
    ready: bool = False


def _generation(hold):
    # Phase changes during a lend. The binding and the start time stay fixed.
    return hashlib.sha256(json.dumps([asdict(hold.binding), hold.since], sort_keys=True).encode()).hexdigest()


def _lock(runtime):
    return ship_locks.held(ship_locks.path(runtime, 'daily-render.lock'), 'deferred daily checks')


def _load(runtime):
    try:
        raw, _ = record_file.read_bytes(runtime / FILE, LIMIT)
    except FileNotFoundError:
        return []
    try:
        rows = [Pending(**item) for item in json.loads(raw)]
        for row in rows:
            if (type(row.ready) is not bool or not daily_live.checkable(row.program)
                    or not all(isinstance(value, str) and value for value in
                               (row.engine, row.endpoint, row.generation))
                    or date.fromisoformat(row.day).isoformat() != row.day):
                raise ValueError
    except (TypeError, ValueError, RecursionError):
        raise ship.ShipError('invalid deferred daily check') from None
    return rows


def _save(runtime, rows):
    data = json.dumps([asdict(row) for row in rows], sort_keys=True).encode()
    if len(data) > LIMIT:
        raise ship.ShipError('too many deferred daily checks')
    local_engines._replace(runtime / FILE, data, durable=True)


def defer(origin, program, day):
    """Serialize the final lend read and registration with release, including a return mid-preflight."""
    with _lock(origin.runtime):
        hold = check.lent(origin, harness.get(program))
        if hold is None:
            return False
        rows = _load(origin.runtime)
        generation = _generation(hold)
        if not any(row.program == program and row.generation == generation for row in rows):
            rows.append(Pending(program, day.isoformat(), hold.binding.name, hold.binding.endpoint, generation))
            _save(origin.runtime, rows)
        return True


def release(runtime, hold, *, healthy) -> bool:
    """Record the positive health event before dropping the hold. A failed drain has no such event."""
    with _lock(runtime):
        if render_lend.read(runtime) != hold:
            raise ship.ShipError('render hold changed')
        recorded = True
        try:
            rows = _load(runtime)
            generation = _generation(hold)
            updated = [replace(row, ready=True) if row.generation == generation else row
                       for row in rows if healthy or row.generation != generation]
            if updated != rows:
                _save(runtime, updated)
        except (ship.ShipError, OSError):
            # A damaged nightly queue cannot prolong a card hold or prove a check due.
            recorded = False
        if render_lend.read(runtime) != hold:
            raise ship.ShipError('render hold changed')
        (runtime / render_lend.FILE).unlink()
        return recorded


def _claim(runtime):
    with _lock(runtime):
        rows = _load(runtime)
        if not rows or render_lend.read(runtime) is not None:
            return None
        for row in rows:
            if row.ready:
                # A cut after the claim can lose an attempt, never spend it twice.
                _save(runtime, [r for r in rows if (r.generation, r.program) != (row.generation, row.program)])
                return row
    return None


def resume(origin, qd):
    """A separate result, never a second daily filing. Recheck the original route, wall and slot."""
    desk = daily_live.desk_name(origin)
    while row := _claim(origin.runtime):
        pool, _ = check.check_pool(origin, harness.get(row.program))
        if (pool and pool.name == row.engine and pool.kind == 'endpoint'
                and pool.endpoint.rstrip('/') in (row.endpoint, row.endpoint + '/v1')
                and any(e.name == row.engine and e.endpoint == row.endpoint for e in origin.local_engines)):
            run = daily_live.one(origin, row.program, date.fromisoformat(row.day), qd=qd)
        else:
            run = daily_live.CheckRun(row.program, None, '', not_tested='the declared check pool changed')
        choice = daily_live.Choice(row.program, 'check', 'unused', 'deferred until the render ended')
        body = daily_live.report_body(datetime.fromisoformat(row.day), [choice], {row.program: run}, None)
        store = post.Store(origin.runtime)
        store.write(store.prepare('report', post.SHIP, desk, body, subject='Daily live test after render'))


def _worker(folder, qd):
    from .servicectl import append_log
    try:
        resume(ship.load(folder), qd)
    except Exception as error:
        append_log(folder / ship.RUNTIME, 'error', step='daily-render', error=type(error).__name__)


def wake(origin):
    """One process on return or service restart, outside delivery, the card transition and the service environment."""
    if not any(row.ready for row in _load(origin.runtime)) or render_lend.read(origin.runtime) is not None:
        return
    script = ('import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; '
              'from quarterdeck.daily_render import _worker; _worker(Path(sys.argv[2]), sys.argv[3])')
    subprocess.Popen([sys.executable, '-I', '-B', '-c', script, str(Path(__file__).resolve().parents[1]),
                      str(origin.folder), daily_live.installed_qd(origin)], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
