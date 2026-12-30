"""Read-only replay planning in a low-priority child; bounded service-owned commits."""

from __future__ import annotations

from collections import Counter, deque
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
import json
import os
from pathlib import Path
import pickle
import resource
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

from . import trusted_files
from . import accounting_health, machine, post, quota, record_owner
from .attribution_cache import Attribution
from .cost_evidence import CostEvidence
from .door import Door
from .harness import get
from .harness import admission_keys
from .harness.sqlite_snapshot import snapshot
from .harness.json_record import release
from .harness.base import record_fingerprint
from .accounting_scope import SCOPE_END
from .ledger import Ledger
from .order_attribution import Threads
from .provenance import UNKNOWN, JobSeat, Provenance, history_pools
from . import pool_plan
from .seat import launch_pool_refusal
from .usage_cache import UsageCache
from .accounting_gate import Gate

BUDGET = 2.0
DRAIN_BUDGET = 0.02
PROGRESS_RECORDS = 200
MAX_PACKET = 8 * 1024 * 1024
STOP_REAP = 0.5  # seconds, one deadline after the kill in which the service's stop waits for every unconfirmed child


def frame(value):
    raw = pickle.dumps(value, protocol=4)
    if len(raw) > MAX_PACKET:
        raise ValueError('accounting plan exceeds packet bound')
    return struct.pack('!I', len(raw)) + raw


def receive(stream):
    header = stream.read(4)
    if not header:
        return None
    if len(header) != 4 or not 0 < (length := struct.unpack('!I', header)[0]) <= MAX_PACKET:
        raise ValueError('invalid accounting packet')
    raw = stream.read(length)
    if len(raw) != length:
        raise ValueError('incomplete accounting packet')
    return pickle.loads(raw)


class PlanningDB:
    """Execute against private memory and emit only complete logical write groups.

    Turn, cost and tool changes travel together. SQLite's triggers run in both
    databases; emitting their effects separately would apply them twice.
    """

    def __init__(self, db, send):
        self.raw, self.send, self.batch, self.turn = db, send, [], False

    def __getattr__(self, name):
        return getattr(self.raw, name)

    def flush(self):
        if self.batch:
            self.send(('sql', self.batch))
            self.batch = []

    def execute(self, sql, parameters=()):
        writing = sql.lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE', 'REPLACE'))
        if writing and sql.startswith('INSERT OR REPLACE INTO turns '):
            self.flush()
            self.turn = True
        result = self.raw.execute(sql, parameters)
        if writing:
            self.batch.append((sql, parameters, False))
            if not self.turn and (len(self.batch) >= 32 or 'INTO turn_attribution ' in sql
                                  or 'INTO record_accounting ' in sql or 'INTO attribution_records ' in sql):
                self.flush()
        return result

    def executemany(self, sql, parameters):
        values = list(parameters)
        result = self.raw.executemany(sql, values)
        self.batch.append((sql, values, True))
        self.turn = False
        self.flush()
        return result

    def __enter__(self):
        self.raw.__enter__()
        return self

    def __exit__(self, *error):
        result = self.raw.__exit__(*error)
        if error[0] is None:
            self.flush()
        else:
            self.batch = []
        return result


def planning_book(path, send):
    # Never open the operational ledger through SQLite, even read-only: a WAL
    # connection could create a shared-memory index beside it.
    _, data = snapshot(path, bound=None)  # the ship's own ledger, not a seat's record: no read bound
    memory = sqlite3.connect(':memory:')
    memory.deserialize(data)
    book = Ledger.__new__(Ledger)
    book.path, book.db = path, PlanningDB(memory, send)
    book._record_active = book._usage_staging = False
    book._usage_commit_pending = None
    book._usage_outcome = None
    book.attributions = Attribution(book.db, create=False)
    book.costs = CostEvidence(book.db, create=False)
    book.provenance = Provenance(book.db, create=False)
    book.quota = quota.Quotas(book.db, create=False)
    book.usage = UsageCache(book.db, create=False)
    return book


def held_packet(service, seat, record):
    """What the child tells the parent of a record it has just accounted: the hold it was left with, or None.

    The parent's gate starts a job for that seat once the hold is due, though nothing it watches has changed. The
    packet names the seat, never the record: the parent needs to know only whose records to read again.
    """
    hold = getattr(service, 'read_holds', {}).get(Path(record))
    return None if hold is None else ('hold', seat, hold)


UNBOUND_POLICY = ('unbound',)  # a collected seat with no rule inputs read before resolution: never accepted


def declaration_key(ship, name):
    """The loaded declaration's content that a seat's history rule reads (seat.declared_pools, seat.jailed_seat): its
    declared pools and sandbox, and the kind of every pool the ship names, by name. None where it declares no such
    seat."""
    spec = getattr(ship, 'seats', {}).get(name) if ship is not None else None
    if spec is None:
        return None
    pools = getattr(ship, 'pools', None) or {}
    return json.dumps([list(spec.pools), spec.sandbox, sorted((pool, getattr(value, 'kind', None))
                                                              for pool, value in pools.items())])


def forget_other_rule(service, history_rules, attribution_errors, item):
    """A mark made under another history rule certifies nothing under this one. Each record's mark is remembered
    with the seat and rule it was read under, so a record absent while its seat's rule changed is still read again
    when it returns; a changed declaration re-accounts exactly what it changes, once."""
    bound = (item['name'], item['history'])
    for path, *_ in item['sources']:
        if path in history_rules and history_rules[path] != bound:
            service.read_marks.pop(Path(path), None)
            service.account_errors.pop(Path(path), None)
            attribution_errors.pop(path, None)
        history_rules[path] = bound


def worker():
    """No provider calls, native launches, source writes or operational ledger writes."""
    os.nice(10)
    from .harness import json_record
    json_record.keep_rows()  # a job reads one record's lines through several readers: keep them, as before
    if sys.platform == 'linux':
        import ctypes
        parent = int(sys.argv[-1])
        if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or os.getppid() != parent:
            return
    limit = 8 * 1024**3
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    if hard != resource.RLIM_INFINITY:
        limit = min(limit, hard)
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    from .service import Service

    service = Service.__new__(Service)
    service.read_marks, service.account_errors, service.meters = {}, {}, {}
    attribution_errors = {}
    history_rules = {}  # each record's (seat, history rule) its mark was made under, across this child's jobs
    graph, graph_messages = None, None
    store_runtime = None
    service.pane_died = lambda *args: None  # the parent already observed and logged dead panes

    def send(value):
        sys.stdout.buffer.write(frame(value))
        sys.stdout.buffer.flush()

    while (job := receive(sys.stdin.buffer)) is not None:
        book = None
        token = admission_keys.proof_cache.set({})
        try:
            if job.get('reset'):
                if job.get('scope') is None:
                    service.read_marks, service.account_errors = {}, {}
                    attribution_errors = {}
                else:
                    # Rejected plans must be read again, without losing other seats' progress.
                    for item in job['seats']:
                        for path, *_ in item['sources']:
                            service.read_marks.pop(Path(path), None)
                            service.account_errors.pop(Path(path), None)
                            attribution_errors.pop(path, None)
            service.runtime = Path(job['runtime'])
            if service.runtime != store_runtime:
                service.store = post.Store(service.runtime)
                store_runtime = service.runtime
                graph, graph_messages = None, None
            service.accounting_epoch = job['epoch']
            book = planning_book(service.runtime / 'ledger.sqlite', send)
            service.ledger = book
            if job.get('reset') and job.get('scope') is not None:
                for name in job['scope']:
                    service.meters.pop(name, None)
                    for record, in book.db.execute('SELECT DISTINCT record FROM turns WHERE seat=?', (name,)):
                        service.read_marks.pop(Path(record), None)
                        service.account_errors.pop(Path(record), None)
                        attribution_errors.pop(record, None)
            selected, sources, live = [], {}, {}
            trial_ship = admission_keys.job_ship(job)
            for item in job['seats']:
                current = Path(item['record']) if item['record'] else None
                pane = SimpleNamespace(**item['pane']) if item['pane'] else None
                launch = SimpleNamespace(**item['launch']) if item['launch'] else None
                # A record reads under the admitted release its journal proves (admission_keys), as in the
                # service: the same pin reference, launch and journal, saved for this job.
                bound = admission_keys.saved_binder(Path(job['runtime']), job.get('admission'), Path(item['trusted']),
                                                    launch, current, ship=trial_ship)
                live[Path(item['trusted'])] = launch, current

                def adapter(name, bound=bound):
                    return admission_keys.reading_adapter(name, get(name), bound)
                # The seat's history rule as its service read it from the ship (Job.collect): never one judged here,
                # where no declaration is held, so this preparation keeps and drops exactly the pools the ordinary one
                # does.
                rule = item['history']
                forget_other_rule(service, history_rules, attribution_errors, item)
                seat = JobSeat(name=item['name'], home=Path(item['home']), trusted=Path(item['trusted']),
                               history_pools=tuple(rule) if rule is not None else None,
                               harness=adapter(item['harness']), trial_ship=trial_ship,
                               spec=SimpleNamespace(role=item.get('role')),
                               session=SimpleNamespace(human=item['human'], name=item.get('session')),
                               pane=lambda pane=pane: pane,
                               launched=lambda launch=launch: launch, record=lambda current=current: current)
                selected.append(seat)
                sources[seat.name] = [record_owner.Owned(Path(path), name, adapter(name) if name else None, reason,
                                                         transient)
                                      for path, name, reason, transient in item['sources']]
            table = machine.processes()
            admission = admission_keys.resolve(service.runtime, job.get('admission'))
            reader_keys = admission_keys.readers(admission)
            owners = {str(item.path): seat.name for seat in selected for item in sources[seat.name]}
            def context(record, names):
                book.db.flush()
                send(('context', str(record) if record else None, names))
            def walls(record, name, events, at, extra):
                book.db.flush()
                send(('walls', str(record), name, events, at, extra))
            for seat in selected:
                service.resolved_seats = lambda seat=seat: [seat]
                for item in sources[seat.name]:
                    names = {seat.name} | {row[0] for row in book.db.execute(
                        'SELECT DISTINCT seat FROM turns WHERE record=?', (str(item.path),))}
                    context(item.path, sorted(names))
                    observations, notices, human = service.account_records(source_records={seat.name: [item]}, source_screens={},
                                                               source_walls=walls, replay=False, process_table=table,
                                                               source_reader_keys=reader_keys,
                                                               program_reader=machine.executable_basename)
                    for event, data in notices:
                        send(('notice', event, data))
                    if (packet := held_packet(service, seat.name, item.path)) is not None:
                        send(packet)
                    for reading in human:
                        person, record, state, inputs, stamp = reading
                        failure = replace(state.failure, inputs=()) if state.failure else None
                        send(('human', person.name, str(record), failure, getattr(state, 'error_hold', None), stamp))
                        del person, record, state, inputs, failure, stamp, reading
                    release(item.path, keep_projection=True)
                    del notices, human, observations
            last_attribution = [None]
            def attribution_context(record, names):
                if last_attribution[0] is not None:
                    release(last_attribution[0], keep_projection=True)
                last_attribution[0] = Path(record)
                context(record, sorted(set(names) | ({owners[record]} if record in owners else set())))
            messages = service.store._loaded()[0]
            if messages is not graph_messages:
                graph = Threads(service.store)
                graph_messages = messages
            with book.record_pass() as staged:
                staged.attributions.replay_stream(service.store, service.runtime, job['epoch'], attribution_context,
                                                  lambda: send(('heartbeat',)), attribution_errors,
                                                  seats=set(job['scope']) if job.get('scope') is not None else None,
                                                  records=owners, graph=graph,
                                                  reader_keys=admission_keys.attributions(admission)
                                                  if job['epoch'] is not None else None,
                                                  release=admission_keys.attribution_release(
                                                      service.runtime, job.get('admission'), live, ship=trial_ship))
                context(None, [])
                if job.get('scope') is None:
                    staged.finish_catchup(job['epoch'])
            if last_attribution[0] is not None:
                release(last_attribution[0], keep_projection=True)
            # Every seat's attribution scope at the post this job's replay read: Threads.scope itself, at an unbounded
            # end, which holds every message any of the seat's verdicts can see. A superset: it may dirty a seat more
            # often than its turns need, never less. The parent compares them seat by seat (Partitions.record_scopes).
            send(('scopes', post_scopes(graph, job.get('names', ()))))
            send(('done',))
        except Exception as error:
            send(('error', accounting_health.cause(error)))
            service.read_marks, service.account_errors, service.meters = {}, {}, {}
            history_rules.clear()
        finally:
            admission_keys.proof_cache.reset(token)
            if book is not None:
                book.close()


def post_scopes(graph, names):
    """Each seat's attribution scope at this post: Threads.scope itself, at an unbounded end (SCOPE_END). Every message
    any of the seat's verdicts can see is in it, so it moves whenever a turn's own scope could: it may dirty a seat more
    often than its turns need, never less. The accounting child sends these; the parent compares them seat by seat."""
    return {name: graph.scope(name, SCOPE_END) for name in names}


@dataclass
class FullContinuation:
    generation: int
    completion: tuple
    remaining: set


class Driver:
    """One child and one resumable incoming plan; no database transaction spans calls."""

    def __init__(self):
        self.process = None
        self.reaping = []
        self.plan = None
        self.plan_offset = 0
        self.incoming, self.outgoing = bytearray(), bytearray()
        self.ready = deque()
        self.events = deque()
        self.inventory = None
        self.observations = None
        self.seats, self.screens = [], []
        self.active = False
        self.started = None
        self.context = (None, [])
        self.identities, self.invalid = {}, set()
        self.policies = {}  # each collected seat's history-rule inputs, as read just before its rule (policy)
        self.progress = 0
        self.reset_child = False
        self.changed = False
        # Whether this job's own screen observations, committed before its start, changed the ledger: counted with its
        # generation's accounting changes at its 'done' (never in Driver.changed, never for a start that is refused).
        self.screen_changed = False
        self.announce = True  # the first valid full job after the start, or after a catch-up begins, says caught up
        self.retry_seats = set()
        self.scope = None
        self.watched = set()
        self.completion = []
        self.scopes = None
        self.job = 0
        self.counts, self.records = Counter(), set()
        self.completed_records = self.reported_records = 0
        self.gate = Gate()
        self.step_changes = 0
        self.full_generation = 0
        self.full_continuation = self.continuing = None
        self.retry_generation = None
        # The accounting epoch each job was sent, and the full job's (generation, epoch): a continuation's retries
        # complete under the epoch of the full job that began it, never under one the service has replaced since.
        self.job_epoch = None
        self.full_epoch = (None, None)
        # A full generation one of whose retries ran under another epoch: its continuation is still accepted as today
        # (pending, scheduling and the gate are unchanged), but it records no completion time, even if the service
        # returns to the full job's epoch by the final validation.
        self.epoch_mixed = None
        # Whether the accepted full generation's jobs committed accounting changes, its retries included: a scoped job
        # outside a continuation, a discarded statement and a rolled-back slice never count. (generation, changed)
        self.generation_changed = (None, False)

    def reap(self):
        """Collect retired children without waiting for one that is still exiting."""
        self.reaping[:] = [child for child in self.reaping if child.poll() is None]

    def close(self, *, backstop=False, stopping=False) -> bool:
        """Close the parent's writer resources and say whether all its children were reaped.

        Every close terminates a running child, waits 0.2 s, kills it and reads its exit once without waiting; an
        exit not yet confirmed is kept and collected on a later pass. The service's own stop (stopping, from
        Service.run's final cleanup alone) then waits for every unconfirmed child, earlier retirees included, within
        one STOP_REAP deadline after the kill: no further signal, and no fresh timeout for each child. A child still
        unconfirmed at the deadline is kept, and the close says False."""
        self.gate.reject(backstop=backstop)
        self.full_generation += 1
        self.full_continuation = self.continuing = None
        self.retry_generation = None
        process, self.process = self.process, None
        plan, self.plan = self.plan, None
        self.plan_offset = 0
        try:
            self.reap()
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.poll()  # one non-blocking reap; the next pass collects a later exit
        finally:
            try:
                if process is not None:
                    if process.returncode is None:
                        self.reaping.append(process)
                    process.stdin.close()
            finally:
                if plan is not None:
                    plan.close()
        if stopping:
            self._reap_within(STOP_REAP)
        return not self.reaping

    def _reap_within(self, seconds):
        """One pass over the unconfirmed children, all within one monotonic deadline: each is read without waiting,
        then waited for only while the deadline lasts. Once it is spent, a child behind is still collected if it has
        already exited, and never waited for. Whoever is not seen gone is kept."""
        deadline = time.monotonic() + seconds
        kept = []
        for child in self.reaping:
            if child.poll() is not None:
                continue
            remaining = deadline - time.monotonic()
            if remaining > 0:
                try:
                    child.wait(timeout=remaining)
                    continue
                except subprocess.TimeoutExpired:
                    pass
            kept.append(child)
        self.reaping[:] = kept

    def collect(self, service):
        # Every seat's history-rule inputs, read before any seat is resolved: resolved_seats builds every seat, and so
        # reads each one's selection, at once, before the first is visited, and this generator yields between seats. A
        # change after this point is therefore a change after the rule was read, and the plan is rejected (valid).
        declared = getattr(getattr(service, 'ship', None), 'seats', None)
        before = {name: self.policy(service, name) for name in declared} if declared is not None else None
        for seat in service.resolved_seats():
            if self.scope is not None and seat.name not in self.scope:
                continue
            # One seat's bad file (its folder is its jail's to write) holds that seat alone, never the job.
            guard = getattr(service, 'seat_guard', None)
            collected = False
            with guard('accounting', seat) if guard is not None else nullcontext():
                pane, launch = seat.pane(), seat.launched()
                if pane is not None and pane.dead:
                    service.pane_died(seat, pane, launch)
                    pane = None
                record = seat.record()
                sources = [(str(item.path), item.name, item.reason, item.transient) for item in record_owner.records(seat)]
                screen = Door(seat).screen() if pane is not None and seat.harness.screen_walls else None
                # law: every-turn-accounted -- a pool not declared for the seat is never charged; its turns count unattributed
                pool = launch.pool if launch is not None and launch_pool_refusal(seat, launch) is None else UNKNOWN
                # The declared-pool rule of the seat's launch history, read here where the ship is held. Its inputs are
                # read first: a plan read under a rule whose inputs have moved since is rejected (valid).
                # A stand-in service with no declaration reads the inputs here; a seat missing from the ship's own
                # declaration has none to bind, and its plan is never accepted.
                policy = (self.policy(service, seat.name) if before is None
                          else before.get(seat.name, UNBOUND_POLICY))
                rule = history_pools(seat)
                entry = dict(name=seat.name, home=str(seat.home), trusted=str(seat.trusted), harness=seat.harness.name,
                             human=seat.session.human, session=getattr(seat.session, 'name', None),
                             role=getattr(getattr(seat, 'spec', None), 'role', None),
                             record=str(record) if record else None,
                             pane=dict(pid=pane.pid, dead=False) if pane else None,
                             launch=dict(at=launch.at, pool=pool, harness=record_owner.launch_reader(launch),
                                         price=getattr(launch, 'price', None), start=getattr(launch, 'start', None))
                             if launch else None,
                             sources=sources, history=list(rule) if rule is not None else None)
                self.policies[seat.name] = policy
                collected = True
            if not collected:
                continue
            self.screens.append((seat, screen, launch))
            self.seats.append(entry)
            yield

    def start(self, service):
        self.gate.configure(service, self.seats, self.scope)
        if self.gate.confirm(service, (path for item in self.seats for path, *_ in item['sources'])) is False:
            self.active = False
            return False  # inventory raced a barrier/outside seat; the next duty starts full
        if self.scope is None:
            self.full_generation += 1
            self.full_continuation = self.continuing = None
        if self.process is None:
            environment = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', OPENBLAS_NUM_THREADS='1')
            for name in ('QD_SEAT', 'QD_SHIP', 'QD_TMUX_SOCKET', 'TMUX', 'TMUX_PANE'):
                environment.pop(name, None)
            # An anonymous regular file cannot fill a pipe while the service is
            # occupied by a long duty. Only this parent and its child hold it.
            self.plan = tempfile.TemporaryFile(dir=service.runtime, buffering=0)
            self.process = subprocess.Popen([sys.executable, '-m', __name__, '--worker', str(os.getpid())],
                                            stdin=subprocess.PIPE, stdout=self.plan,
                                            stderr=subprocess.DEVNULL, env=environment)
            os.set_blocking(self.process.stdin.fileno(), False)
        else:
            # 'done' is the last flushed frame; the child now waits for its next
            # job. Reset the shared file offset only at this job boundary.
            self.plan.truncate(0)
            os.lseek(self.plan.fileno(), 0, os.SEEK_SET)
        self.plan_offset = 0
        # Historical names ask only for Threads.scope. They are never seats to collect or retry.
        names = set(self.gate.partitions.seats) if self.gate.partitions is not None else set()
        if self.gate.started is not None:
            names.update(self.gate.started.retired)
        self.scopes = None
        self.job_epoch = service.accounting_epoch
        if self.scope is None:
            self.full_epoch = (self.full_generation, self.job_epoch)
            self.generation_changed = (self.full_generation, False)
        elif (self.continuing is not None and self.continuing.generation == self.full_epoch[0]
              and self.job_epoch != self.full_epoch[1]):
            self.epoch_mixed = self.continuing.generation  # a retry of this generation sent under another epoch
        self.outgoing.extend(frame(dict(runtime=str(service.runtime), epoch=self.job_epoch,
                                        trial=admission_keys.trial_job(getattr(service, 'ship', None)),
                                        admission=admission_keys.reference(getattr(service, 'ship', None)),
                                        seats=self.seats, reset=self.reset_child, names=sorted(names),
                                        scope=sorted(self.scope) if self.scope is not None else None)))
        self.reset_child = False
        self.started = time.monotonic()
        self.job += 1
        service.log('accounting-gate-start', job=self.job, decision=self.gate.decision)
        service.log('accounting-job-start', job=self.job, seats=len(self.seats),
                    scope=sorted(self.scope) if self.scope is not None else None,
                    sources=sum(len(item['sources']) for item in self.seats))
        return True

    def pump(self):
        moved = False
        if self.outgoing:
            try:
                count = os.write(self.process.stdin.fileno(), self.outgoing[:65536])
                del self.outgoing[:count]
                moved = bool(count)
            except BlockingIOError:
                pass
        if self.ready:
            return moved  # retain at most one input chunk (or one bounded large frame)
        raw = os.pread(self.plan.fileno(), 65536, self.plan_offset)
        self.plan_offset += len(raw)
        if not raw and self.process.poll() is not None and not self.ready:
            raise OSError('accounting child ended')
        self.incoming.extend(raw)
        moved |= bool(raw)
        while len(self.incoming) >= 4:
            length = struct.unpack('!I', self.incoming[:4])[0]
            if not 0 < length <= MAX_PACKET:
                raise ValueError('invalid accounting plan frame')
            if len(self.incoming) < length + 4:
                break
            self.ready.append(pickle.loads(self.incoming[4:length + 4]))
            del self.incoming[:length + 4]
        return moved

    def drain(self, service):
        """Apply ready groups between duties, without waiting or starting a job."""
        if self.active:
            self.step(service, seconds=DRAIN_BUDGET, wait=False)

    def report_progress(self, service):
        if self.completed_records - self.reported_records >= PROGRESS_RECORDS:
            service.log('accounting-job-progress', job=self.job, records=self.completed_records,
                        unique_records=len(self.records), counts=dict(self.counts),
                        seconds=time.monotonic() - self.started,
                        plan_bytes=os.fstat(self.plan.fileno()).st_size)
            self.reported_records = self.completed_records

    @staticmethod
    def identity(runtime, name):
        if Path(name).name != name:
            raise ValueError('invalid accounting seat identity')
        folder = trusted_files.folder(runtime, name)
        return tuple(record_fingerprint(folder / part) for part in (trusted_files.LAUNCH, trusted_files.READERS,
                                                                    trusted_files.LAUNCHES))

    @staticmethod
    def policy(service, name):
        """What a seat's history rule (provenance.history_pools) is read from: the ship file's stamp as the service
        last loaded it, the loaded declaration's own content that the rule reads (declaration_key), and the seat's
        launch, pool choice, explicit choice and pool plan. Fingerprints and declared names only."""
        if Path(name).name != name:
            raise ValueError('invalid accounting seat identity')
        folder = trusted_files.folder(service.runtime, name)
        return (getattr(service, 'ship_stamp', None), declaration_key(getattr(service, 'ship', None), name),
                *(record_fingerprint(folder / part) for part in (trusted_files.LAUNCH, trusted_files.POOL,
                                                                 trusted_files.EXPLICIT, pool_plan.FILE)))

    def valid(self, service, names=None):
        names = self.context[1] if names is None else names
        self.watched.update(names)
        if self.continuing is not None and not self.current_continuation():
            self.invalid.update(self.scope or names)
            return False
        for name in names:
            if name not in self.identities or self.identity(service.runtime, name) != self.identities[name]:
                self.invalid.add(name)
            elif name in self.policies and (self.policies[name] is UNBOUND_POLICY
                                            or self.policy(service, name) != self.policies[name]):
                self.invalid.add(name)  # its history rule may have changed since this job read under it
        return not self.invalid.intersection(names)

    def current_continuation(self):
        return (self.continuing is not None and self.continuing is self.full_continuation
                and self.continuing.generation == self.full_generation
                and self.retry_generation == self.full_generation)

    def callbacks(self, service, deadline):
        while self.events and time.monotonic() < deadline:
            packet, names = self.events.popleft()
            if packet[0] != 'done' and not self.valid(service, names):
                continue
            if packet[0] == 'notice':
                service.log(packet[1], **packet[2])
            elif packet[0] == 'human':
                from .turn_failure import publish
                _, name, record, failure, error_hold, stamp = packet
                seat = next((s for s in service.resolved_seats() if s.name == name), None)
                if seat is not None and str(seat.record()) == record:
                    publish(seat, Path(record), SimpleNamespace(failure=failure, error_hold=error_hold), (), stamp)
            elif packet[0] == 'done':
                if self.scope is not None and self.completion:
                    # A record job cannot supply a global completion, even if
                    # it happens to name the seats of a held full-job retry.
                    raise RuntimeError('scoped accounting plan contains a global completion')
                # This job's committed slices belong to its full generation: the full job itself, or a retry of its
                # current continuation. Every slice before 'done' has committed; a failed one never reaches here.
                generation = (self.full_generation if self.scope is None
                              else self.continuing.generation if self.current_continuation() else None)
                if (generation is not None and (self.changed or self.screen_changed)
                        and self.generation_changed[0] == generation):
                    self.generation_changed = (generation, True)
                self.valid(service, tuple(self.watched))
                moved, emptied = (), False
                if self.invalid:
                    if self.scope is None:
                        self.full_continuation = FullContinuation(
                            self.full_generation, tuple(self.completion), set(self.invalid))
                    if (self.full_continuation is not None
                            and self.full_continuation.generation == self.full_generation):
                        # A retry that is itself reset re-queues every seat still in the continuation: its slices are
                        # discarded for every seat it read, not only the one that moved again, so none is stranded.
                        self.retry_seats = (set(self.invalid) if self.scope is None
                                            else set(self.full_continuation.remaining))
                        self.retry_generation = self.full_generation
                        if self.scope is None:
                            moved = set(self.invalid)  # the gate holds what this full job read of every other seat
                    else:
                        self.full_continuation = None
                        self.retry_seats.clear()
                        self.retry_generation = None
                    self.reset_child = True
                    service.log('accounting-job-reset', job=self.job, seats=sorted(self.invalid))
                else:
                    # Completion is global. Validate even identities changed after the last
                    # record group before committing it; never finish and then reopen history.
                    with service.ledger.record_pass() as book:
                        # Only a full job or a retry of its continuation can complete: no other job reads the flag.
                        eligible = self.scope is None or self.current_continuation()
                        settling = eligible and book.catching_up()  # a read: no transaction begins for it
                        for sql, parameters, many in self.completion:
                            (book.db.executemany if many else book.db.execute)(sql, parameters)
                        accepted = self.job_epoch if self.scope is None else None
                        completed_generation = self.full_generation if self.scope is None else None
                        if self.current_continuation():
                            generation = self.continuing.generation
                            self.continuing.remaining.difference_update(self.scope)
                            if not self.continuing.remaining:
                                # This fence came from the preceding full job,
                                # never from the scoped child's plan or a flag.
                                for sql, parameters, many in self.continuing.completion:
                                    (book.db.executemany if many else book.db.execute)(sql, parameters)
                                self.full_continuation = None
                                self.retry_generation = None
                                emptied = True  # every seat has been read whole once: the gate may stitch
                                if (self.full_epoch[0] == generation and self.epoch_mixed != generation
                                        and self.job_epoch == self.full_epoch[1]):
                                    accepted = self.full_epoch[1]  # one epoch through the full job and its retries
                                    completed_generation = generation
                        settled = settling and not book.catching_up()  # read only where settling was
                        changed = self.generation_changed == (completed_generation, True)
                        if (accepted is not None and accepted == service.accounting_epoch
                                and (settled or changed)):
                            # An accepted full pass that committed accounting changes or settled its catch-up, at
                            # its commit, under the epoch it was read for; the upsert's own guard needs that epoch
                            # settled in the progress row. An unchanged pass attempts no write at all. Not counted as
                            # this job's writing (Driver.changed), and the gate's later decision is its own.
                            book.record_completion(accepted)
                self.active = False
                accounting_health.report_success(service, service.accounting_health)
                service.log('accounting-job-end', job=self.job, seconds=time.monotonic() - self.started,
                            records=len(self.records), counts=dict(self.counts),
                            retry=sorted(self.invalid), pending=service.ledger.catching_up())
                if (self.scope is None and not self.invalid and self.announce
                        and not service.ledger.catching_up()):
                    # Caught up when the ledger is, whether or not this job wrote: a full job that found everything
                    # current says so too. Once, until a catch-up begins anew.
                    service.log('accounting-caught-up', seconds=time.monotonic() - self.started, wrote=self.changed)
                    self.announce = False
                self.gate.finish(service, self.step_changes, full=self.scope is None and not self.invalid
                                 and not service.ledger.catching_up(),
                                 committed=not self.invalid and not service.ledger.catching_up(),
                                 moved=moved, emptied=emptied, scopes=self.scopes, reset=bool(self.invalid))
        return not self.active

    def step(self, service, *, seconds=None, wait=True):
        deadline = time.monotonic() + (BUDGET if seconds is None else seconds)
        before = accounting_health.visible(service).shown()
        was_active, failed = self.active, False
        prepared = False
        self.step_changes = service.ledger.db.total_changes
        try:
            if getattr(service.ledger, 'usage_commit_pending', False):
                service.ledger.prepare_usage()  # settle even when an idle certificate would skip accounting
            prepared = True
            self.reap()  # even a gated step retires the previous pass's exiting child
            if (self.active and self.scope is not None
                    and self.continuing is None
                    and ((due := self.gate.full_due()) or service.ledger.catching_up())):
                # Each prior slice is already committed. Discard only the remaining
                # private plan, so a long scoped job cannot postpone the full scan.
                self.close(backstop=due)
                self.active = False
                self.inventory = self.observations = None
                self.incoming.clear()
                self.outgoing.clear()
                self.ready.clear()
                self.events.clear()
                self.retry_seats.clear()
                self.reset_child = True
                service.log('accounting-job-reset', job=self.job, seats=[], reason='full-scan-due')
            if self.events and self.callbacks(service, deadline):
                return
            if not self.active:
                if self.process is not None and self.process.poll() is not None:
                    raise OSError('accounting child ended')
                continuation = None
                if self.retry_seats:
                    candidate = self.full_continuation
                    if (candidate is not None and candidate.generation == self.full_generation
                            and self.retry_generation == self.full_generation
                            and self.retry_seats <= candidate.remaining):
                        continuation = candidate
                    else:
                        self.retry_seats.clear()
                        self.full_continuation = None
                        self.retry_generation = None
                        self.gate.reject()
                if not self.gate.allowed(service, retry=continuation is not None):
                    timings = getattr(service, 'timings', None)
                    if timings is not None:
                        timings().accounting_waits += 1
                    return
                self.active = True
                self.started = None
                self.changed = False
                self.screen_changed = False
                if service.ledger.catching_up():
                    self.announce = True  # a catch-up begun anew: an epoch change, or a failure's forced restart
                self.invalid = set()
                self.continuing = continuation
                self.scope = (set(self.retry_seats) if continuation is not None else
                              None if self.gate.force_full else self.gate.scope)
                self.gate.taken(self.scope)  # this job reads these seats' held records and reports their holds again
                self.retry_seats = set()
                self.completion = []
                self.counts, self.records = Counter(), set()
                self.completed_records = self.reported_records = 0
                self.context = (None, [])
                self.seats, self.screens = [], []
                self.policies = {}
                # The certificate's 'before' precedes collection, so a change made while collecting starts the next job.
                self.gate.begin(service, history=self.scope is None or continuation is not None)
                self.inventory = iter(self.collect(service))
            if self.inventory is not None:
                while time.monotonic() < deadline:
                    try:
                        next(self.inventory)
                    except StopIteration:
                        self.inventory = None
                        break
                if self.inventory is not None:
                    return
                self.observations = iter(self.screens)
            if self.observations is not None:
                with service.ledger.record_pass() as book:
                    observed = book.db.total_changes  # this transaction's own observation writes, nothing between steps
                    while time.monotonic() < deadline:
                        try:
                            seat, screen, launch = next(self.observations)
                        except StopIteration:
                            self.observations = None
                            break
                        quota.observe_screen(book, seat, screen, launch, commit=False)
                    observed = book.db.total_changes != observed
                self.screen_changed |= observed  # committed: the record pass has ended without an error
                if self.observations is not None:
                    return
                self.screens = []
                names = {item['name'] for item in self.seats} | {
                    row[0] for row in service.ledger.db.execute('SELECT DISTINCT seat FROM turns')} | (self.scope or set())
                self.identities = {name: self.identity(service.runtime, name) for name in names}
                self.watched = set(names) if self.scope is None else set(self.scope)
                if self.start(service) is False:
                    return
            with service.ledger.record_pass() as book:
                while time.monotonic() < deadline:
                    self.pump()
                    if not self.ready:
                        if not wait:
                            break
                        time.sleep(min(0.01, max(0, deadline - time.monotonic())))
                        continue
                    packet = self.ready.popleft()
                    self.counts[packet[0]] += 1
                    if packet[0] == 'context':
                        if self.context[0] is not None:
                            self.completed_records += 1
                        self.context = packet[1:]
                        self.watched.update(self.context[1])
                        if packet[1] is not None:
                            self.records.add(packet[1])
                    elif packet[0] == 'sql':
                        valid = self.valid(service)
                        for sql, parameters, many in packet[1]:
                            if 'accounting_progress' in sql:
                                self.completion.append((sql, parameters, many))
                            elif valid:
                                changes = book.db.total_changes
                                (book.db.executemany if many else book.db.execute)(sql, parameters)
                                self.counts['applied_statements'] += 1
                                if book.db.total_changes != changes:
                                    self.changed = True
                            else:
                                self.counts['discarded_statements'] += 1
                    elif packet[0] == 'walls' and self.valid(service):
                        changes = book.db.total_changes
                        book.quota.record(Path(packet[1]), packet[2], packet[3], book.provenance, packet[4],
                                          commit=False, extra_readings=packet[5])
                        self.changed |= book.db.total_changes != changes
                    elif packet[0] == 'heartbeat':
                        service.heartbeat()
                    elif packet[0] == 'hold':
                        self.gate.hold(packet[1], packet[2])
                    elif packet[0] == 'error':
                        raise RuntimeError(packet[1])
                    elif packet[0] == 'scopes':
                        self.scopes = packet[1]
                    elif packet[0] == 'done':
                        self.events.append((packet, self.context[1]))
                        break
                    elif packet[0] in ('notice', 'human') and self.valid(service):
                        self.events.append((packet, self.context[1]))
                    self.progress += 1
                    if self.progress % 200 == 0:
                        service.heartbeat()
            self.report_progress(service)  # after commit, never inside the write transaction
            self.callbacks(service, deadline)
        except Exception as error:
            if self.started is not None and self.active:
                service.log('accounting-job-end', job=self.job, seconds=time.monotonic() - self.started,
                            records=len(self.records), counts=dict(self.counts), error=accounting_health.cause(error))
            self.close()
            self.active, self.inventory, self.observations = False, None, None
            self.incoming.clear()
            self.outgoing.clear()
            self.ready.clear()
            self.events.clear()
            if prepared:
                try:
                    service.ledger.begin_catchup(service.accounting_epoch, force=True)
                except Exception as marker_error:
                    # The gate already rejected this job. Keep its original failure and
                    # distinguish a failed recovery write from the failed slice.
                    try:
                        service.log('accounting-catchup-failed', job=self.job, error=accounting_health.cause(marker_error))
                    except OSError:
                        pass  # the original failure still reaches accounting health
            failed = True
            accounting_health.report_record_failure(service, error, post.now())
        finally:
            self.gate.own(self.step_changes, service.ledger.db.total_changes)
            # Written at once only when what the health shows changed, or a job ended or failed in this step; else
            # the publisher's own once-a-pass rule (service.publish_accounting_health), however many drains step a job.
            ended = was_active and not self.active
            service.publish_accounting_health(force=failed or ended or accounting_health.visible(service).shown() != before)
            service.accounting_shown_changed(before)


if __name__ == '__main__':
    worker()
