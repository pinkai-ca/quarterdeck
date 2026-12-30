"""Private, tick-bounded evidence for waiting between completed accounting jobs.

No persistent configuration or native parsing. Reuse requires settled global
evidence and proven owners for stale record paths. The monotonic backstop also
covers inputs metadata cannot see.
"""

from dataclasses import dataclass, field, replace
from collections import Counter
import os
from pathlib import Path
import sqlite3
import time

from . import accounting_history, trusted_files
from . import post, record_owner, record_location
from .harness import admission_keys, held_reading, reader_stamp
from .accounting_scope import Partitions, written

BACKSTOP = 600.0


@dataclass(frozen=True)
class Reading:
    inputs: tuple
    sql: tuple
    checked_at: int = field(compare=False)
    classes: tuple = field(default=(), compare=False, repr=False)
    young: tuple = field(default=(), compare=False, repr=False)
    began: int = field(default=0, compare=False, repr=False)
    # The service's count of ledger rows written by duties proven to touch no table the accounting job reads
    # (Service.NON_ACCOUNTING_DUTIES): never another writer's (accounting_scope.written).
    foreign: int = field(default=0, compare=False, repr=False)
    retained: frozenset = field(default=frozenset(), repr=False)  # (logical, physical) from this observation
    absences: frozenset = field(default=frozenset(), repr=False, compare=False)  # (exclusive watch, missing key)
    retired: dict = field(default_factory=dict, compare=False, repr=False)
    raw: frozenset = field(default=frozenset(), compare=False, repr=False)
    mixed: frozenset = field(default=frozenset(), compare=False, repr=False)
    unknown: frozenset = field(default=frozenset(), compare=False, repr=False)
    history: dict = field(default_factory=dict, compare=False, repr=False)


def capture(service, records, *, issues=None, retain=False):
    """Metadata must precede this read by a whole filesystem timestamp tick.

    Post bodies are immutable: folder identity/times establish publication and
    projection changes. An in-place body rewrite is outside that contract and
    is revisited by the unconditional backstop, not 24,000 stats per duty.
    """
    started = time.time_ns()
    valid = True
    current_class = 'settings'
    young = []
    def note(reason, kind):
        if issues is not None:
            issues.setdefault(reason, Counter())[kind] += 1
    def stamp(path, kind):
        nonlocal valid
        try:
            info = Path(path).stat()
        except FileNotFoundError:
            return None
        if max(info.st_mtime_ns, info.st_ctime_ns) + post.POST_TIMESTAMP_TICK_NS >= started:
            valid = False
            young.append(str(path))
            note('tick-young', kind)
        return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns)
    try:
        runtime = Path(service.runtime)
        seats = service.resolved_seats()
        paths = {service.ship.folder / 'ship.toml', runtime / 'seats', trusted_files.root(runtime)}
        classes = {path: 'settings' for path in paths}
        folders = {runtime / 'seats' / name for name in service.ship.seats}
        for parent in (runtime / 'seats', trusted_files.root(runtime)):  # a seat known by either of its folders
            if parent.is_dir():
                folders.update(runtime / 'seats' / path.name for path in parent.iterdir() if path.is_dir())
        folders.update(runtime / 'seats' / seat.name for seat in seats)
        for folder in folders:
            trusted = trusted_files.of_seat_folder(folder)
            paths.update(trusted / name for name in (trusted_files.LAUNCH, trusted_files.PRICE, trusted_files.RECORD,
                         trusted_files.POOL, trusted_files.READERS, trusted_files.LAUNCHES))
            paths.add(folder / 'home' / 'conversations.owned')
        declarations = []
        for seat in seats:
            paths.add(seat.home / 'conversations.owned')
            declarations.append((seat.name, str(seat.home), seat.harness.name, repr(seat.spec),
                                 seat.pool.name, seat.session.human))
        for name in ('store', 'imports', 'forwarded', 'addressed'):
            paths.add(runtime / 'post' / name)
            classes[runtime / 'post' / name] = 'post-folder'
        retained = set()
        missing = set()
        for record in records:
            current_class = 'record'
            path = Path(os.path.abspath(record))
            if not path.is_relative_to(runtime):
                continue  # an external legacy binding grants no new stat authority
            logical = path
            path = record_location.resolve(logical)
            if path != logical:
                retained.add((str(logical), str(path)))
            paths.update((path, Path(str(path) + '-wal')))
            classes[path], classes[Path(str(path) + '-wal')] = 'record', '-wal'
            if not path.exists():
                missing.add(path)
        # A directory watched for some other reason cannot use the proof for an absence alone.
        absences = frozenset((str(path.parent), str(path)) for path in missing if path.parent not in paths)
        for path in missing:
            paths.add(path.parent)
            classes.setdefault(path.parent, 'record')
        files, file_classes = [], []
        for path in sorted(paths):
            current_class = classes.get(path, 'launch-metadata')
            name = str(path)
            files.append((name, stamp(path, current_class)))
            file_classes.append((name, current_class))
        files = tuple(files)
        current_class = 'sql-revision'
        db = service.ledger.db
        identity = (runtime / 'ledger.sqlite').stat()
        sql = (id(db), db.execute('PRAGMA data_version').fetchone()[0], db.total_changes,
               identity.st_dev, identity.st_ino)
        current_class = 'hashes'
        readers = admission_keys.scope_attributions(reader_stamp.attributions(), admission_keys.snapshot(service.ship))
        if not readers or not all(readers.values()):
            note('unreadable', 'hashes')
            return None
        # Keep the full declaration too: unresolved/disabled seats can change
        # even when they are absent from the resolved working-seat list.
        current_class = 'settings'
        inputs = (files, tuple(declarations), repr(service.ship), readers, service.accounting_epoch)
        ended = time.time_ns()
        if started > ended:
            note('unreadable', 'settings')
        foreign = int(getattr(service, 'non_accounting_writes', 0) or 0)
        return (Reading(inputs, sql, ended, tuple(file_classes), tuple(young), started, foreign,
                        frozenset(retained), absences)
                if (valid or retain) and started <= ended else None)
    except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error):
        note('unreadable', current_class)
        return None  # the ordinary job owns failures; blindness never certifies idle


def admit(service, before, records):
    """Give 'before' the paths first watched after it, when every one predates it by a tick.

    A path whose stamp is older than the reading was unchanged when it was taken;
    one created or touched since leaves 'before' as it was, so it differs at finish.
    """
    fresh = capture(service, records, retain=True)
    if before is None or fresh is None:
        return before
    known = dict(before.inputs[0])
    added = [(path, stamp) for path, stamp in fresh.inputs[0] if path not in known]
    if not added or any(stamp is not None and max(stamp[4], stamp[5]) + post.POST_TIMESTAMP_TICK_NS >= before.began
                        for path, stamp in added):
        return before
    names = {path for path, _ in added}
    files = tuple(sorted((*before.inputs[0], *added), key=lambda item: Path(item[0])))  # capture's own order
    classes = (*before.classes, *(item for item in fresh.classes if item[0] in names))
    # Only a newly admitted record brings its resolution. Never rebind a key already watched at begin.
    retained = before.retained.union((source, path) for source, path in fresh.retained
                                     if path in names and source not in known)
    # Do not retrofit an absence role to a stamp already present at begin.
    absences = before.absences.union((parent, child) for parent, child in fresh.absences
                                      if parent in names and child in names)
    return replace(before, inputs=(files, *before.inputs[1:]), classes=classes, retained=retained,
                   absences=absences)


def differences(before, after):
    """Reduce private identities to a fixed set of class counts; never log values."""
    counts = Counter()
    old, new = dict(before.inputs[0]), dict(after.inputs[0])
    classes = dict(before.classes)
    classes.update(after.classes)
    for path in old.keys() | new.keys():
        if path not in old or path not in new or old[path] != new[path]:
            counts[classes.get(path, 'settings')] += 1
    if before.inputs[1:3] != after.inputs[1:3]:
        counts['settings'] += 1
    if before.inputs[3:] != after.inputs[3:]:
        counts['hashes'] += 1
    return dict(counts)


def sql_changes(before, after, own=0):
    total = written(after) - written(before)
    return dict(total_changes=total, driver_changes=own, other_changes=total - own,
                non_accounting_changes=after.foreign - before.foreign,
                data_version=after.sql[1] - before.sql[1],
                connection_changed=int(before.sql[0] != after.sql[0]),
                database_changed=int(before.sql[3:] != after.sql[3:]))


def evidence(before, after, issues, *, own=0):
    result = {reason: dict(counts) for reason, counts in issues.items()}
    if before is not None and after is not None:
        changed = differences(before, after)
        if changed:
            result['changed-input'] = changed
        result['sql'] = sql_changes(before, after, own)
        if (result['sql']['other_changes'] or result['sql']['data_version']
                or result['sql']['connection_changed'] or result['sql']['database_changed']):
            result['sql-revision'] = 1
    return result


class Gate:
    def __init__(self):
        self.records = set()
        self.completed = self.started = None
        self.own_changes = 0
        self.due = 0.0
        self.decision = {}
        self.previous = {}
        self.begin_issues = {}
        self.partitions = None
        self.scope = self.job_scope = None
        self.job_retry = False
        self.force_full = False
        # seat -> the holds its records were left with by the job that last read them: a record whose unknown lasts
        # only for a time is read again once that time has passed, though no input the certificate sees has changed.
        self.holds = {}
        self.held = set()  # the seats whose due holds the last allowed() added to its scope

    def hold(self, seat, hold):
        """The child left one of 'seat''s records held until 'hold' (held_reading.Hold) is due."""
        self.holds.setdefault(seat, []).append(hold)

    def taken(self, scope):
        """A job that reads these seats (all of them if None) starts: their holds are its to read and report again."""
        if scope is None:
            self.holds.clear()
        else:
            for seat in scope:
                self.holds.pop(seat, None)

    def due_holds(self):
        """The seats with a due hold, and how many holds are due; judged on each hold's own reader clock."""
        seats, count = set(), 0
        for seat, holds in self.holds.items():
            due = sum(1 for hold in holds if held_reading.due(hold))
            if due:
                seats.add(seat)
                count += due
        return seats, count

    def configure(self, service, inventory, scope):
        if self.partitions is None:
            self.partitions = Partitions()
        self.partitions.configure(service, inventory, scope)
        self.job_scope = None if scope is None else set(scope)
        self.job_retry = bool(self.decision.get('retry'))

    @staticmethod
    def catching_up(service):
        return getattr(service.ledger, 'catching_up', lambda: False)()

    def full_due(self):
        return (self.partitions is not None and self.partitions.baseline is not None
                and time.monotonic() >= self.partitions.due)

    def route_counts(self, service, reading):
        p = self.partitions
        if reading is None:
            return {}
        keys = p.unrouted - {parent for parent, _ in reading.absences}
        locations = dict(reading.retained)
        claims = {(key, owner) for key, owners in p.listed.items()
                  if locations.get(key, key) in keys or locations.get(key, key) + '-wal' in keys
                  for owner in owners - p.seats}
        proof = accounting_history.retirements(service, reading, {name for _, name in claims})
        _, mixed, unknown = accounting_history.corroborate(service.ledger.db, claims, locations)
        return accounting_history.split(p, keys, proof, reading.retained, mixed, unknown)

    def reject(self, *, backstop=False):
        self.previous = dict(completed=0, rejected=1, begin_valid=int(self.started is not None),
                             begin=evidence(None, None, self.begin_issues))
        self.completed = self.started = None
        self.own_changes = 0
        if self.partitions is not None:
            self.partitions.reject()
            self.previous['partition-certified'] = 0
            self.previous['backstop' if backstop else 'no-completed-certificate'] = 1

    def allowed(self, service, *, retry=False):
        self.scope = None
        self.force_full = False
        self.held = set()
        if self.partitions is not None and not retry and (self.catching_up(service) or self.full_due()):
            self.force_full = True
            self.decision = {'catch-up' if self.catching_up(service) else 'backstop': 1}
            if self.previous:
                self.decision['previous-job'] = self.previous
            return True
        if self.partitions is not None and not retry:
            p = self.partitions
            now = time.monotonic()
            if p.baseline is None or self.catching_up(service) or now >= p.due:
                reason = ('no-completed-certificate' if p.baseline is None else
                          'catch-up' if self.catching_up(service) else 'backstop')
                if reason == 'no-completed-certificate':
                    for cause in ('backstop', 'changed-claims-without-route', 'lost-certificate-after-scoped-reset'):
                        if cause in self.previous:
                            reason = cause
                            break
                self.decision = {reason: 1}
                if 'claim-counts' in self.previous:
                    self.decision['claim-counts'] = self.previous['claim-counts']
                if self.previous:
                    self.decision['previous-job'] = self.previous
                return True
            issues = {}
            reading = capture(service, self.records, issues=issues, retain=True)
            self.scope = p.choose(reading, now)
            held, due = self.due_holds()
            if held and self.scope is not None:
                # A held seat the partitions no longer know cannot be read alone: the job is full.
                self.held = held
                self.scope = self.scope | held if held <= p.seats else None
            # Only the post moved: a job that reads no seat takes every seat's scope again (Partitions.record_scopes).
            post_only = self.scope is not None and not self.scope and p.post_due
            allowed = self.scope is None or bool(self.scope) or post_only
            self.decision = evidence(p.baseline, reading, issues) if allowed else {}
            if p.unrouted:
                self.decision['changed-claims-without-route'] = 1
                if counts := self.route_counts(service, reading):
                    self.decision['claim-counts'] = counts
            elif self.scope is None:
                self.decision['no-completed-certificate'] = 1  # this reading cannot reuse the baseline
            if post_only:
                self.decision['post-scopes'] = 1
            if due and allowed:
                self.decision['held-reading'] = due  # a class and a count: never a seat, path or record
            if self.scope:
                self.decision['scoped-seats'] = len(self.scope)
            if allowed and self.previous:
                self.decision['previous-job'] = self.previous
            return allowed
        if retry or self.completed is None or time.monotonic() >= self.due:
            reason = ('retry' if retry else 'no-completed-certificate' if self.completed is None
                      else 'backstop')
            self.decision = {reason: 1}
            if self.previous:
                self.decision['previous-job'] = self.previous
            return True
        held, due = self.due_holds()
        if due:
            self.decision = {'held-reading': due}
            if self.previous:
                self.decision['previous-job'] = self.previous
            return True
        issues = {}
        reading = capture(service, self.records, issues=issues)
        allowed = reading != self.completed
        self.decision = evidence(self.completed, reading, issues) if allowed else {}
        if allowed and self.previous:
            self.decision['previous-job'] = self.previous
        return allowed

    def begin(self, service, sources=(), *, history=True):
        """The certificate's 'before', read before the job collects its inventory.

        A change made while collecting is then newer than the certificate and
        starts the next job. A record first found while collecting joins it in
        confirm() only if it predates this reading.
        """
        self.begin_issues = {}
        self.records.update(sources)
        try:
            db = service.ledger.db
            rows = list(accounting_history.turns(db)) if history else None
            if rows is None:
                self.records.update(row[0] for row in db.execute('SELECT DISTINCT record FROM turns'))
            else:
                self.records.update(row[0] for row in rows)
            self.started = capture(service, self.records, issues=self.begin_issues, retain=True)
            if self.started is not None and rows is not None:
                self.started = accounting_history.observe(service, self.started, rows)
        except (AttributeError, sqlite3.Error):
            self.started = None
            self.begin_issues = {'unreadable': {'sql-revision': 1}}
        self.own_changes = 0
        # A partial job cannot leave an older certificate usable.
        self.completed = None
        return True

    def confirm(self, service, sources):
        """After collection and configure(): watch what it found; a raced scope is refused."""
        known = len(self.records)
        self.records.update(sources)
        if len(self.records) != known:
            self.started = admit(service, self.started, self.records)
        if self.started and self.started.history and self.started.inputs[4] != service.accounting_epoch:
            self.started = replace(self.started, history={})  # the child will read under another epoch
        if self.partitions is not None and self.job_scope is not None and not self.job_retry:
            now = time.monotonic()
            chosen = self.partitions.choose(self.started, now, catching_up=self.catching_up(service))
            if chosen is not None and self.held:
                chosen = chosen | self.held  # the seats allowed() added for their due holds
            if chosen != self.job_scope:
                counts = self.route_counts(service, self.started) if self.partitions.unrouted else {}
                self.reject(backstop=self.partitions.baseline is not None and now >= self.partitions.due)
                if self.partitions.unrouted:
                    self.previous.pop('no-completed-certificate', None)
                    self.previous['changed-claims-without-route'] = 1
                    if counts:
                        self.previous['claim-counts'] = counts
                return False
        return True

    def own(self, before, after):
        if self.started is not None:
            self.own_changes += after - max(before, self.started.sql[2])

    def finish(self, service, step_before, *, full, committed=True, moved=(), emptied=False, scopes=None,
               reset=False):
        """``moved``: the seats a full job found moved, whose continuation retries them; ``emptied``: this retry
        emptied that continuation, so every seat has now been read whole once (Partitions.stitch); ``scopes``: every
        seat's attribution scope at the post the job's child read (Partitions.record_scopes)."""
        issues = {}
        before = self.started
        after = (capture(service, self.records, issues=issues) if self.partitions is None else
                 capture(service, self.records, issues=issues, retain=True))
        extra = (service.ledger.db.total_changes - max(step_before, before.sql[2])) if before else 0
        if (full and before is not None and after is not None and not before.young and not after.young
                and before.inputs == after.inputs
                and before.sql[:2] == after.sql[:2] and before.sql[3:] == after.sql[3:]
                and written(after) - written(before) == self.own_changes + extra):
            self.completed = after
            self.due = time.monotonic() + BACKSTOP
        else:
            self.completed = None
        stitched = False
        if self.partitions is not None:
            # Only this finish can say it kept a baseline across a reset: never a flag left by an earlier one, whatever
            # path (a held full job, a retry, a stitch) this finish takes.
            self.partitions.kept_reset = False
            own = self.own_changes + extra
            if after is not None and (moved or self.job_retry and self.partitions.pending is not None):
                try:
                    after = accounting_history.observe(service, after, list(accounting_history.turns(service.ledger.db)))
                except sqlite3.Error:
                    after = None
                    self.partitions.reject()
            if self.job_scope is None and moved:
                self.partitions.hold_full(before, after, own, moved, service.runtime, scopes)
            elif self.job_retry and self.partitions.pending is not None:
                if committed:
                    self.partitions.add_retry(before, after, self.job_scope, own, scopes)
                    if emptied:
                        stitched = self.partitions.stitch(time.monotonic(), BACKSTOP, book=service.ledger)
                        if not stitched and self.partitions.refusal:
                            log = getattr(service, 'log', None)
                            if log is not None:
                                counts = self.partitions.refusal_counts
                                log('accounting-stitch-refused', classes=list(self.partitions.refusal),
                                    **({'counts': counts} if counts else {}),
                                    **({'claims': self.partitions.claim_counts} if self.partitions.claim_counts else {}))
                else:
                    # A retry that moved again: the continuation retries its seats, and the stitch waits for it.
                    self.partitions.discard_retry(own)
            else:
                # An ordinary scoped job reset by a scoped seat's identity, with no catch-up pending: the partitions keep
                # the baseline only on their own whole proof (Partitions.keep_after_reset).
                ordinary_reset = (reset and self.job_scope is not None and not self.job_retry
                                  and self.partitions.pending is None and not service.ledger.catching_up())
                self.partitions.finish(before, after, own, time.monotonic(), BACKSTOP,
                                       scope=self.job_scope, full=full, committed=committed, retry=self.job_retry,
                                       scopes=scopes, runtime=service.runtime, reset=ordinary_reset)
            self.due = self.partitions.due
        self.previous = dict(completed=int(self.completed is not None), full=int(full), stitched=int(stitched),
                             begin_valid=int(before is not None and not before.young),
                             end_valid=int(after is not None and not after.young),
                             begin=evidence(None, None, self.begin_issues),
                             end=evidence(before, after, issues, own=self.own_changes + extra))
        if self.partitions is not None:
            self.previous['partition-certified'] = int(self.partitions.baseline is not None)
            self.previous['dirty-records'] = len(self.partitions.dirty)
            if self.partitions.unrouted or 'claim-changed' in self.partitions.refusal_counts:
                self.previous['changed-claims-without-route'] = 1
                split = self.partitions.claim_counts if emptied else self.route_counts(service, after)
                if split:
                    self.previous['claim-counts'] = split
            elif self.partitions.baseline is None and not moved and (not self.job_retry or emptied):
                # Only the Driver knows whether identity validation reset an ordinary scope.
                if reset and self.job_scope is not None and not self.job_retry:
                    self.previous['lost-certificate-after-scoped-reset'] = 1
                else:
                    self.previous['no-completed-certificate'] = 1
            if self.partitions.kept_reset and self.partitions.baseline is not None:
                self.previous['kept-after-scoped-reset'] = 1  # proved: the baseline outlived an ordinary scoped reset
            if self.partitions.refusal and not stitched and emptied:
                self.previous['stitch-refused'] = list(self.partitions.refusal)
                if self.partitions.refusal_counts:
                    self.previous['record-owner-counts'] = self.partitions.refusal_counts
        self.started = None
        self.own_changes = 0
