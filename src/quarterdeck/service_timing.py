"""One numeric service summary per minute; no message, seat or record identities."""

from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from inspect import isroutine
import json
import time

from . import service_projections

INTERVAL = 60.0
FIXED_NAMES = frozenset(('pass', 'sleep', 'status', 'status_post', 'status_metadata', 'status_checks',
                         'drain_drops', 'drain_accounting', 'drain_requests'))


class InboxReplacement(Enum):
    COLD = 'cold'
    UNKNOWN = 'unknown'
    YOUNG = 'young'
    DIRECTORY = 'directory'
    FILE = 'file'
    ABSENT_DIRECTORY_TIME = 'absent_directory_time'


@dataclass
class InboxSample:
    replacement: InboxReplacement | None = None
    body_reads: int = 0

    def body_read(self):
        self.body_reads += 1


class StatusTrigger(Enum):
    PROFILE = 'profile'
    FIRST = 'first_collection'
    REVERSED = 'clock_reversal'
    UNREADABLE = 'unreadable_hints'
    WHOLE = 'line_to_whole'
    PERIODIC = 'periodic_deadline'
    METADATA = 'metadata_change'
    POST = 'post_or_accounting_change'


class StatusMode(Enum):
    FULL = 'full'
    POST = 'post'
    METADATA = 'metadata'
    NO_KEPT = 'fallback_no_kept'
    DECLINED = 'fallback_declined'


class StatusWork(Enum):
    """How a request's work counts (status_work) reached the summary."""
    CHARGED = 'charged'  # a valid vector, charged to its bucket
    ABSENT = 'absent'  # no packet came back: the work done before the failure is unknown
    INVALID = 'invalid'  # a packet came back without a valid vector


class StatusCoalescing(Enum):
    """The fixed rules a post-only reading is counted under, to measure what folding it into another would save.
    Counted only, never acted on."""
    SAME_PASS = 'same_pass'  # another post-only reading already started in this pass
    AFTER_FULL_SAME_PASS = 'after_full_same_pass'  # a full or metadata reading already started in this pass
    WITHIN_FULL_INTERVAL = 'within_full_interval'  # started within the service's FULL_STATUS_INTERVAL of the last
    WITHIN_SUMMARY_INTERVAL = 'within_summary_interval'  # started within this summary's INTERVAL of the last
    TRAFFIC_DURING = 'traffic_during'  # post traffic arrived while it was being collected


def _charge_work(row, state, work):
    """One request's work into a bucket: its state counted (charged, absent or invalid: unknown work stays apart
    from zero), and a charged vector added. A vector that was partial, or that saturates the bucket, counts as
    partial."""
    from . import status_work
    states = row.setdefault('work_states', {})
    states[state.value] = states.get(state.value, 0) + 1
    if work is not None:
        saturated = status_work.charge(row, work['counts'])
        if saturated or not work['complete']:
            row['work_partial'] = row.get('work_partial', 0) + 1


def coalescing_after(sample, traffic):
    """The coalescing rules of a finished request: post traffic that arrived during its collection counts only for
    a reading requested as post-only (StatusCoalescing.TRAFFIC_DURING), never for a full or metadata one."""
    rules = frozenset(getattr(sample, 'coalescing', frozenset()))
    if traffic and sample.trigger is StatusTrigger.POST and sample.mode is StatusMode.POST:
        rules |= {StatusCoalescing.TRAFFIC_DURING}
    return rules


class StatusMetadataSource(Enum):
    DECLARATION = 'declaration'
    LAUNCH_OR_PIN = 'launch_or_pin'
    HINT = 'hint'
    SERVICE_OWNED = 'service_owned'
    UNKNOWN = 'unknown'


class StatusMetadataFamily(Enum):
    SEAT_WATCH = 'seat_watch'
    SEAT_LOCAL = 'seat_local'
    TRUSTED_WAKE = 'trusted_wake'
    TRUSTED_ALARM_OR_HOLD = 'trusted_alarm_or_hold'
    TRUSTED_OTHER = 'trusted_other'
    RUNTIME_WAKE = 'runtime_wake'
    SERVER_RECOVERY = 'server_recovery'
    SNAPSHOT_UNAVAILABLE = 'snapshot_unavailable'
    NO_CHANGED_PATH = 'no_changed_path'
    UNMATCHED = 'unmatched'


class StatusTrustedInputKind(Enum):
    ACTS = 'acts'
    ACT_NOTICES = 'act_notices'
    LAUNCH_ATTEMPTS = 'launch_attempts'
    LAUNCH_ROUTES = 'launch_routes'
    LAUNCH_UNCONFIRMED = 'launch_unconfirmed'
    MIGRATION_MARK = 'migration_mark'
    PANE_DEATH = 'pane_death'
    RECORD_GROWTH = 'record_growth'
    REQUEST_NOTICES = 'request_notices'
    ROUTE_RESUME_HOLD = 'route_resume_hold'
    SCRATCH_BINDINGS = 'scratch_bindings'
    STALLED_TURN = 'stalled_turn'
    TEMPORARY_SEAT = 'temporary_seat'
    THREAD_READS = 'thread_reads'
    THREAD_READ_REFUSAL = 'thread_read_refusal'
    WATCH_BINDINGS = 'watch_bindings'
    UNMATCHED = 'unmatched'


@dataclass
class StatusSample:
    trigger: StatusTrigger
    mode: StatusMode
    failed: bool = True  # remains true if the request raises
    line: str | None = None
    metadata_sources: frozenset[StatusMetadataSource] = frozenset()
    metadata_unknown_families: frozenset[StatusMetadataFamily] = frozenset()
    metadata_trusted_other_kinds: frozenset[StatusTrustedInputKind] = frozenset()
    work: dict | None = None  # the job's own counts (status_work.valid), where they came back
    work_state: StatusWork = StatusWork.ABSENT
    superseded: bool = False  # its inputs changed during collection: obsolete, not published
    late: bool = False  # older than a publication may be when it answered: obsolete, not published, reader kept
    publication_failed: bool = False  # a valid result came back, and publishing it failed
    coalescing: frozenset[StatusCoalescing] = frozenset()


def duty_name(name):
    # Imported when measuring, after Service's module has finished loading.
    from .service import Service
    if isinstance(name, str) and name.isidentifier():
        if name in FIXED_NAMES or isroutine(getattr(Service, name, None)):
            return name
    return 'other'


class Timings:
    def __init__(self, changes=None, *, export_counts=None):
        """``changes``: the service's ledger write count (its connection's total_changes). Each duty's row then counts
        the ledger rows it wrote, a number under its fixed name: which duties write the ledger outside the accounting
        job, read before any narrowing of the accounting gate's other-writers barrier is built on them."""
        self.since = time.monotonic()
        self.changes = changes
        self.export_counts = export_counts
        self.published_export_counts = {}
        self.inbox_store = None
        self.rows = {}
        self.projections = service_projections.Window()
        self.status_checks = 0
        self.status_requests = {}
        self.status_work = {}  # the same buckets' work counts (record_work); published only when there is one
        self.previous_line = None  # digest of the last published line, across summaries
        self.accounting_waits = 0
        self.parse_cache = None  # the record cache, read each pass: {records, record_bytes, max_record_bytes, max_records}
        self.passes_done = 0  # every pass this service has finished, across summaries: one pass's readings share it

    def cache_reading(self, records: int, held: int) -> None:
        """The record cache's size after a pass (harness/json_record): the last, and the most bytes in the minute."""
        before = self.parse_cache or {}
        self.parse_cache = dict(records=records, record_bytes=held,
                                max_record_bytes=max(held, before.get('max_record_bytes', 0)),
                                max_records=max(records, before.get('max_records', 0)))

    @contextmanager
    def measure(self, name, *, status=None):
        # New Service methods are carried automatically; other labels cannot
        # put runtime identities into the summary or create unbounded rows.
        wall, cpu = time.monotonic(), time.process_time()
        written = self.written()
        try:
            with self.projections.measure(name):
                yield
        finally:
            elapsed, used = max(0.0, time.monotonic() - wall), max(0.0, time.process_time() - cpu)
            after = self.written()
            count = after - written if written is not None and after is not None and after >= written else None
            self.record_duration(name, elapsed, used, status=status, writes=count)

    def record_duration(self, name, elapsed, used, *, status=None, writes=None):
        """Record a completed duty, including a reader whose CPU clock belongs to another process."""
        label = duty_name(name)
        if label == 'pass':
            self.passes_done += 1
        row = self.rows.setdefault(label, dict(calls=0, wall=0.0, cpu=0.0, max_wall=0.0, max_cpu=0.0))
        if writes is not None:
            row['ledger_writes'] = row.get('ledger_writes', 0) + writes
        row['calls'] += 1
        row['wall'] += elapsed
        row['cpu'] += used
        row['max_wall'] = max(row['max_wall'], elapsed)
        row['max_cpu'] = max(row['max_cpu'], used)
        if status is not None:
            self.record_status(status, elapsed, used)

    @contextmanager
    def inbox_sample(self):
        """Charge work to the minute the duty ends, even on a partial or failed pass."""
        sample = InboxSample()
        try:
            yield sample
        finally:
            if self.inbox_store is None:
                self.inbox_store = {cause.value: 0 for cause in InboxReplacement}
                self.inbox_store.update(replacements=0, body_reads=0)
            if sample.replacement is not None:
                self.inbox_store['replacements'] += 1
                self.inbox_store[sample.replacement.value] += 1
            self.inbox_store['body_reads'] += sample.body_reads

    def record_status(self, sample, wall, cpu):
        modes = self.status_requests.setdefault(sample.trigger.value, {})
        outcomes = modes.setdefault(sample.mode.value, {})
        row = outcomes.setdefault('failed' if sample.failed else 'ok',
                                  dict(calls=0, wall=0.0, cpu=0.0, line_compared=0, line_equal=0))
        row['calls'] += 1
        row['wall'] += wall
        row['cpu'] += cpu
        if sample.metadata_sources:
            sources = row.setdefault('metadata_sources', {})
            for source in sample.metadata_sources:
                sources[source.value] = sources.get(source.value, 0) + 1
        if sample.metadata_unknown_families:
            families = row.setdefault('metadata_unknown_families', {})
            for family in sample.metadata_unknown_families:
                families[family.value] = families.get(family.value, 0) + 1
        if sample.metadata_trusted_other_kinds:
            kinds = row.setdefault('metadata_trusted_other_kinds', {})
            for kind in sample.metadata_trusted_other_kinds:
                kinds[kind.value] = kinds.get(kind.value, 0) + 1
        self.record_work(sample, wall, cpu)
        if sample.line is not None:
            # The renderer supplies only successfully published lines, outside their publication envelope.
            digest = sha256(json.dumps(sample.line).encode()).digest()
            if self.previous_line is not None:
                row['line_compared'] += 1
                row['line_equal'] += int(self.previous_line == digest)
            self.previous_line = digest

    def record_work(self, sample, wall, cpu):
        """The request's work counts, charged once to the same bucket as its timing (trigger, mode, outcome) in the
        summary's own status_work section (status_work): the vector where it came back, the absent and invalid ones
        counted apart, never as zero work. For a post-only reading, each coalescing rule it falls under gets its
        calls, time and counts, so what folding such readings would save can be measured."""
        from . import status_work
        row = (self.status_work.setdefault(sample.trigger.value, {}).setdefault(sample.mode.value, {})
               .setdefault('failed' if sample.failed else 'ok', {}))
        state = getattr(sample, 'work_state', StatusWork.ABSENT)
        work = getattr(sample, 'work', None)
        charged = state is StatusWork.CHARGED and status_work.valid(work) is not None
        state = state if charged or state is not StatusWork.CHARGED else StatusWork.INVALID
        _charge_work(row, state, work if charged else None)
        for flag in ('superseded', 'late', 'publication_failed'):
            if getattr(sample, flag, False):
                row[flag] = row.get(flag, 0) + 1
        # Only a post-only reading enters the savings: a rule on any other request is never charged there.
        rules = getattr(sample, 'coalescing', frozenset()) if sample.trigger is StatusTrigger.POST else ()
        for rule in rules:
            folded = row.setdefault('coalescing', {}).setdefault(rule.value, dict(calls=0, wall=0.0, cpu=0.0))
            folded['calls'] += 1
            folded['wall'] += wall
            folded['cpu'] += cpu
            _charge_work(folded, state, work if charged else None)

    def written(self):
        if self.changes is None:
            return None
        try:
            return int(self.changes())
        except Exception:  # a ledger being reopened or closed: this duty's count is simply not taken
            return None

    def publish(self, log):
        now = time.monotonic()
        if now < self.since:
            self.since = now
        if now - self.since < INTERVAL:
            return
        duties = {name: dict(row) for name, row in self.rows.items()}
        if self.accounting_waits:
            # Count-only row: its time is already included in the account duty.
            duties['accounting_waits'] = dict(calls=self.accounting_waits, wall=0.0, cpu=0.0,
                                              max_wall=0.0, max_cpu=0.0)
        extra = {} if self.parse_cache is None else {'parse_cache': self.parse_cache}
        if self.projections.ticks:
            extra['parent_projections'] = self.projections.summary()
        if self.inbox_store is not None:
            extra['inbox_store'] = self.inbox_store
        if self.status_requests:
            extra['status_requests'] = self.status_requests
        if self.status_work:
            extra['status_work'] = self.status_work
        exports = self.export_counts() if self.export_counts is not None else None
        if exports is not None:
            extra['export_worklist'] = {
                source: {kind: count - self.published_export_counts.get(source, {}).get(kind, 0)
                         for kind, count in row.items()}
                for source, row in exports.items()
            }
        log('service-timing', seconds=now - self.since,
            passes=self.rows.get('pass', {}).get('calls', 0), status_checks=self.status_checks,
            duties=duties, **extra)
        if exports is not None:
            self.published_export_counts = exports
        self.rows.clear()
        self.projections.reset()
        self.inbox_store = None
        self.parse_cache = None
        self.status_checks = 0
        self.status_requests = {}
        self.status_work = {}
        self.accounting_waits = 0
        self.since = now
