"""The Ledger: what the crew spends, by pool, by seat and by order.

One SQLite file in the runtime, written by the service alone and opened read-only by every reading.
Turns come from each harness's own record and are ingested idempotently, a turn read twice counted
once (law: every-turn-accounted). Each turn carries its tokens in the provider's classes, the tool
calls it made, its duration, the machine it used, and the order it is charged to: the one the seat
claimed with an ack, else its only open order, else unattributed and counted as such. What a record
did not hold is not guessed and not hidden: a turn whose usage is missing in part is counted and
marked, and a figure built on such turns carries a trailing ``+``, meaning at least this much. Pools
carry the provider's utilization windows and their walls; a key pool carries its spend against its
budget.
"""

from __future__ import annotations

import re
import sqlite3
import json
import secrets
from collections.abc import Mapping
from contextlib import contextmanager
from bisect import bisect_left, bisect_right
from copy import copy
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from functools import wraps
from pathlib import Path
from time import monotonic
import weakref
from weakref import WeakKeyDictionary

from .harness.base import Turn, Usage
from .post import Store
from .pricing import amount
from .cost_evidence import CostEvidence
from .attribution_cache import Attribution
from .provenance import Provenance, UNKNOWN
from .quota import Quotas, reset_text, window_applies
from .ship import Ship, ShipError, valid_name
from .usage_cache import UsageCache, aware, parse

UNATTRIBUTED = "-"
PERIODS = {"day": 1, "week": 7, "month": 30}
PREPAID = re.compile(r"(\d+(?:\.\d+)?)\s+([A-Z]{3})\s+from\s+(\d{4}-\d{2}-\d{2})\s+until\s+(\d{4}-\d{2}-\d{2})")


GONE_EVIDENCE = "source-gone:v1"
NEW_LOSS = "source-gone:previously-present:v1"
PRESENT_INCOMPLETE = "source-present:incomplete:v1"
GONE_COUNTED = "source gone after counting; completeness unproved"
GONE_EMPTY = "source gone without ledger rows"
GONE_CHECKPOINT = "source gone since last successful read"
OWNERSHIP_UNREAD = "ownership unread"
RELOAD_SEATS = object()  # Only an explicit runtime lookup may consult a different declaration.


@dataclass(frozen=True)
class SourceCounts:
    """Distinct logical records. Records gone with a retired seat stand apart."""

    with_rows: int = 0
    without_rows: int = 0
    unproved: int = 0
    newly_gone: int = 0
    unreadable: int = 0
    unread_spans: int = 0
    unknown_spans: int = 0
    retired: int = 0

    @property
    def passed(self) -> bool:
        return not (self.newly_gone or self.unreadable or self.unread_spans or self.unknown_spans)

    def detail(self, note=None) -> str:
        return (f"{self.with_rows} gone with ledger rows · {self.without_rows} gone without ledger rows"
                f" · {self.unproved} completeness unproved · {self.newly_gone} newly gone"
                f" · {self.unreadable} unreadable · {self.unread_spans} gone with unread spans"
                f" · {self.unknown_spans} gone with unknown span coverage"
                f" · {self.retired} gone with its retired seat" + (f" · {note}" if note else ""))


def seat_names(declared):
    """None means unread, including a malformed or only partially readable mapping."""
    if not isinstance(declared, Mapping):
        return None
    try:
        names = frozenset(declared)
        if len(names) == len(declared) and all(isinstance(name, str) and valid_name(name) for name in names):
            return names
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, ShipError):
        pass
    return None


class SourceSeats:
    """Ownership and seat availability for one reading. Never infer a seat from a record path."""

    def __init__(self, runtime: Path, declared=RELOAD_SEATS):
        self.runtime = runtime
        self.folders = {}
        self.query = None
        self.reload = declared is RELOAD_SEATS
        self.declared = seat_names(declared)
        self.note = OWNERSHIP_UNREAD if not self.reload and self.declared is None else None

    def _declaration(self):
        from .ship import RUNTIME, load

        if self.runtime.name != RUNTIME:
            return None
        try:
            ship = load(self.runtime.parent)
            if ship.runtime == self.runtime:
                return seat_names(ship.seats)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, ShipError):
            pass
        return None

    def _absent(self, seat):
        try:
            (self.runtime / 'seats' / seat).lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return None
        return False

    def unchanged(self, declared):
        return (self.declared == seat_names(declared)
                and all(self._absent(seat) == old for seat, old in self.folders.items()))

    def retired(self, db, record):
        if not self.reload and self.declared is None:
            return False
        if self.query is None:
            # Older books can lack whole tables or ownership columns. Consult
            # only the named record, including a checkpoint with zero turns.
            parts = []
            for table in ('records', 'record_launches', 'launch_harnesses', 'launch_prices', 'turns',
                          'unread_spans', 'unread_projection_spans', 'record_accounting'):
                columns = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
                if not columns:
                    continue
                checkpoint = table == 'record_accounting'
                column = 'evidence' if checkpoint else 'seat'
                value = column if column in columns else 'NULL'
                parts.append(f'SELECT {int(checkpoint)}, {value} FROM {table} WHERE record=:record')
            self.query = ' UNION '.join(parts)
        owners = set()
        for checkpoint, seat in db.execute(self.query, {'record': record}):
            if checkpoint:
                try:
                    evidence = json.loads(seat)
                except (ValueError, TypeError, RecursionError):
                    return False
                if (not isinstance(evidence, list) or len(evidence) != 5 or not evidence[1]
                        or evidence[2] is not None or not evidence[4]):
                    return False
                seat = evidence[0]
            if (not isinstance(seat, str) or seat == UNKNOWN or not valid_name(seat)
                    or (self.declared is not None and seat in self.declared)):
                return False
            owners.add(seat)
        if len(owners) != 1:
            return False
        seat = owners.pop()
        if seat not in self.folders:
            self.folders[seat] = self._absent(seat)
        if self.folders[seat] is not True:
            return False
        if self.reload:
            # Only an absent seat folder can require a declaration lookup.
            # Standalone ledgers outside a ship runtime have no such lookup.
            from .ship import RUNTIME
            self.reload = False
            self.declared = self._declaration()
            if self.declared is None and self.runtime.name == RUNTIME:
                self.note = OWNERSHIP_UNREAD
        return self.declared is not None and seat not in self.declared


@dataclass(frozen=True)
class Budget:
    """A key pool's wall: ``200 USD/month`` in the ship file, or a one-off credit (PrepaidBudget)."""

    amount: float
    currency: str
    period: str

    @classmethod
    def parse(cls, text: str | None) -> "Budget | None":
        if not text:
            return None
        if prepaid := PREPAID.fullmatch(text.strip()):
            try:
                start, end = date.fromisoformat(prepaid[3]), date.fromisoformat(prepaid[4])
            except ValueError:
                start, end = None, None
            if start is None or end < start:
                raise ShipError(f"a prepaid budget runs from one date until a later one, not {text!r}") from None
            return PrepaidBudget(float(prepaid[1]), prepaid[2], "prepaid", start.isoformat(), end.isoformat())
        try:
            figure, period = text.split("/")
            amount, currency = figure.split()
            if period.strip() not in PERIODS:
                raise ValueError(period)
            return cls(float(amount), currency.strip(), period.strip())
        except ValueError:
            raise ShipError(f"a budget reads like \"200 USD/month\" (day, week or month) or "
                            f"\"50 USD from 2026-11-21 until 2026-12-15\", not {text!r}") from None

    def ended(self, now: datetime) -> bool:
        return False

    @property
    def shown(self) -> str:
        return f"{self.amount:.0f} {self.currency}/{self.period}"

    def period_start(self, now: datetime) -> datetime:
        if self.period == "month":
            return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if self.period == "week":
            return (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        return now.replace(hour=0, minute=0, second=0, microsecond=0)


@dataclass(frozen=True)
class PrepaidBudget(Budget):
    """A one-off credit, ``50 USD from 2026-11-21 until 2026-12-15``: spend counts from the first date, and the wall
    stands once the amount is spent or the last date has passed, so that a seat moves before the provider refuses."""

    start: str = ""
    end: str = ""

    def ended(self, now: datetime) -> bool:
        return now.date() > date.fromisoformat(self.end)

    @property
    def shown(self) -> str:
        return f"{self.amount:.0f} {self.currency} prepaid until {self.end}"

    def period_start(self, now: datetime) -> datetime:
        return datetime.combine(date.fromisoformat(self.start), time.min, tzinfo=now.tzinfo)


# Existing writers reuse the machine columns on source refresh. Retain a same-turn sample across
# INSERT OR REPLACE and discard a copied reading when the replacement changes its identity.
SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    record TEXT NOT NULL, turn INTEGER NOT NULL, seat TEXT NOT NULL, pool TEXT NOT NULL, order_id TEXT NOT NULL,
    started TEXT, ended TEXT, seconds REAL, model TEXT,
    read_cached INTEGER, read_uncached INTEGER, cache_written INTEGER, written INTEGER, cost REAL,
    tool_calls INTEGER, tool_failures INTEGER, subagent_turns INTEGER,
    cpu_seconds REAL, peak_rss INTEGER, max_processes INTEGER, write_bytes INTEGER,
    unmeasured INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (record, turn)
);
-- A sparse breakdown. Older writers still use positional inserts into turns.
CREATE TABLE IF NOT EXISTS turn_idle_rewrites (
    record TEXT NOT NULL, turn INTEGER NOT NULL, tokens INTEGER NOT NULL CHECK(tokens >= 0),
    PRIMARY KEY (record, turn)
);
CREATE TRIGGER IF NOT EXISTS rewrite_after_delete AFTER DELETE ON turns
BEGIN
    DELETE FROM turn_idle_rewrites WHERE record=OLD.record AND turn=OLD.turn;
END;
CREATE TRIGGER IF NOT EXISTS rewrite_after_insert AFTER INSERT ON turns
BEGIN
    DELETE FROM turn_idle_rewrites WHERE record=NEW.record AND turn=NEW.turn;
END;
CREATE TRIGGER IF NOT EXISTS rewrite_after_update
AFTER UPDATE OF record, turn, started, ended, seat, pool, model, cache_written, read_cached ON turns
BEGIN
    DELETE FROM turn_idle_rewrites WHERE record=OLD.record AND turn=OLD.turn;
END;
CREATE TABLE IF NOT EXISTS turn_cpu_samples (
    record TEXT NOT NULL, turn INTEGER NOT NULL, seat TEXT NOT NULL, started TEXT, cpu_seconds REAL NOT NULL,
    PRIMARY KEY (record, turn)
);
CREATE TABLE IF NOT EXISTS turn_cpu_attribution (
    record TEXT NOT NULL, turn INTEGER NOT NULL, program_cpu TEXT NOT NULL, earlier_child INTEGER NOT NULL,
    PRIMARY KEY (record, turn)
);
CREATE TRIGGER IF NOT EXISTS turn_cpu_attribution_after_delete AFTER DELETE ON turn_cpu_samples
BEGIN
    DELETE FROM turn_cpu_attribution WHERE record=OLD.record AND turn=OLD.turn;
END;
CREATE TRIGGER IF NOT EXISTS turn_cpu_after_delete AFTER DELETE ON turns
BEGIN
    DELETE FROM turn_cpu_samples WHERE record=OLD.record AND turn=OLD.turn;
END;
CREATE TRIGGER IF NOT EXISTS turn_cpu_after_insert AFTER INSERT ON turns
BEGIN
    UPDATE turns SET cpu_seconds=NULL WHERE record=NEW.record AND turn=NEW.turn AND NEW.cpu_seconds > 0
        AND EXISTS (SELECT 1 FROM turn_cpu_samples c WHERE c.record=NEW.record AND c.turn=NEW.turn
                    AND c.cpu_seconds IS NEW.cpu_seconds AND NOT (c.seat IS NEW.seat AND c.started IS NEW.started));
    DELETE FROM turn_cpu_samples WHERE record=NEW.record AND turn=NEW.turn
        AND NOT (seat IS NEW.seat AND started IS NEW.started AND cpu_seconds IS NEW.cpu_seconds);
END;
CREATE TRIGGER IF NOT EXISTS turn_cpu_after_identity_change
AFTER UPDATE OF record, turn, seat, started, cpu_seconds ON turns
WHEN NOT (OLD.record IS NEW.record AND OLD.turn IS NEW.turn AND OLD.seat IS NEW.seat
    AND OLD.started IS NEW.started AND OLD.cpu_seconds IS NEW.cpu_seconds)
BEGIN
    UPDATE turns SET cpu_seconds=NULL WHERE record=NEW.record AND turn=NEW.turn
        AND NEW.cpu_seconds > 0 AND NEW.cpu_seconds IS OLD.cpu_seconds
        AND EXISTS (SELECT 1 FROM turn_cpu_samples c WHERE c.record=OLD.record AND c.turn=OLD.turn
                    AND c.cpu_seconds IS OLD.cpu_seconds AND c.seat IS OLD.seat AND c.started IS OLD.started);
    DELETE FROM turn_cpu_samples WHERE record=OLD.record AND turn=OLD.turn;
END;
CREATE TABLE IF NOT EXISTS tool_calls (
    record TEXT NOT NULL, turn INTEGER NOT NULL, name TEXT NOT NULL, seconds REAL, failed INTEGER
);
CREATE INDEX IF NOT EXISTS tool_calls_turn ON tool_calls(record, turn);
CREATE TABLE IF NOT EXISTS pools (
    pool TEXT NOT NULL, window TEXT NOT NULL, used REAL, resets_at TEXT, read_at TEXT,
    blocks INTEGER NOT NULL DEFAULT 1, group_name TEXT, bucket TEXT, bucket_name TEXT, exhausted TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (pool, window)
);
CREATE TABLE IF NOT EXISTS records (
    record TEXT PRIMARY KEY, seat TEXT NOT NULL, pool TEXT NOT NULL, error TEXT NOT NULL, evidence TEXT
);
CREATE TABLE IF NOT EXISTS record_accounting (
    record TEXT PRIMARY KEY, evidence TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS unread_spans (
    record TEXT PRIMARY KEY, seat TEXT NOT NULL, pool TEXT NOT NULL, size INTEGER NOT NULL, bound INTEGER NOT NULL,
    passed_at TEXT NOT NULL, seen_at TEXT NOT NULL, counted INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS unread_projection_spans (
    record TEXT PRIMARY KEY, seat TEXT NOT NULL, pool TEXT NOT NULL, size INTEGER NOT NULL,
    limit_value INTEGER NOT NULL, resource TEXT NOT NULL, unit TEXT NOT NULL,
    passed_at TEXT NOT NULL, seen_at TEXT NOT NULL, counted INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS record_projection_usage (
    record TEXT PRIMARY KEY, stamp TEXT NOT NULL, lines INTEGER, retained INTEGER, memory INTEGER, exhausted TEXT
);
CREATE TABLE IF NOT EXISTS accounting_progress (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), epoch TEXT NOT NULL, pending INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS accounting_completion (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), completed_at TEXT NOT NULL, epoch TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS usage_commit (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), attempt TEXT NOT NULL
);
"""
# Columns added since a table was first written; an older file gains them when the service opens it.
ADDED_COLUMNS = {
    "turns": (("unmeasured", "INTEGER NOT NULL DEFAULT 0"),),
    "pools": (("blocks", "INTEGER NOT NULL DEFAULT 1"), ("group_name", "TEXT"), ("bucket", "TEXT"), ("bucket_name", "TEXT"), ("exhausted", "TEXT NOT NULL DEFAULT ''")),
    "records": (("evidence", "TEXT"),),
}
# A turn whose tokens are not wholly known: a step without usage, or a class an older row left null.
PARTLY_UNMEASURED = "unmeasured > 0 OR read_cached IS NULL OR read_uncached IS NULL OR cache_written IS NULL OR written IS NULL"
TURN_COLUMNS = ("record", "turn", "seat", "pool", "order_id", "started", "ended", "seconds", "model",
                "read_cached", "read_uncached", "cache_written", "written", "cost", "tool_calls", "tool_failures",
                "subagent_turns", "cpu_seconds", "peak_rss", "max_processes", "write_bytes", "unmeasured")
TOOL_COLUMNS = ("record", "turn", "name", "seconds", "failed")


@dataclass(frozen=True)
class Machine:
    """What a turn cost the machine, from its seat's process tree."""

    cpu_seconds: float | None = None
    peak_rss: int = 0
    max_processes: int = 0
    write_bytes: int = 0
    cpu_measured: bool | None = None  # None leaves historic zeroes ambiguous
    program_cpu: dict[str, float] = field(default_factory=dict)
    earlier_child: bool = False


@dataclass(frozen=True)
class Count:
    """A figure and how many turns it could not measure; shown as ``1234+`` when some are."""

    known: int | None = 0
    unmeasured: int = 0

    def __str__(self) -> str:
        if self.known is None:
            return 'unknown'
        return f"{self.known}{'+' if self.unmeasured else ''}"

    def __add__(self, other: "Count") -> "Count":
        known = self.known + other.known if self.known is not None and other.known is not None else None
        return Count(known, self.unmeasured + other.unmeasured)


@dataclass(frozen=True)
class Row:
    """One line of a rollup: the sums, and beside them how many turns each sum could not measure."""

    key: str
    turns: int
    read_cached: int
    read_uncached: int
    cache_written: int
    written: int
    cost: float | None
    tool_calls: int
    tool_failures: int
    minutes: float
    cpu_seconds: float | None
    write_bytes: int
    unmeasured: int = 0  # turns with tokens the record did not hold, and records that could not be read
    untimed: int = 0  # turns without a duration
    unjudged: int = 0  # turns with a tool call whose failure is unknown
    unpriced: int = 0  # turns whose cost is not established, plus unreadable records
    cpu_measured_turns: int = 0
    # Of ``turns``, the entries of usage a record holds outside every turn (a negative turn index): in every sum and
    # flag above, never a turn of a conversation, never timed, never measured for CPU and attributed to no order.
    outside: int = 0


def figure(value, flagged: int, form: str = "") -> str:
    """A number as the tables print it, with the ``+`` that says some turns were not measured."""
    return f"{value:{form}}" + ("+" if flagged else "")


class UsageCommitUnproved(RuntimeError):
    """The closed standalone usage transaction's receipt could not be read."""


class UsageCommitRolledBack(RuntimeError):
    """The receipt proves the standalone usage transaction rolled back."""


def _observe_transaction(operation):
    """Only the writer thread consults SQLite. A failed COMMIT can leave the same transaction open."""
    @wraps(operation)
    def observed(self, *args, **kwargs):
        try:
            return operation(self, *args, **kwargs)
        finally:
            if not self.in_transaction:
                self.transaction_since = None
            elif self.transaction_since is None:
                self.transaction_since = monotonic()
    return observed


class _Writer(sqlite3.Connection):
    """The ledger writes through the connection, including implicit BEGIN and context exits."""
    transaction_since = None
    execute = _observe_transaction(sqlite3.Connection.execute)
    executemany = _observe_transaction(sqlite3.Connection.executemany)
    executescript = _observe_transaction(sqlite3.Connection.executescript)
    commit = _observe_transaction(sqlite3.Connection.commit)
    rollback = _observe_transaction(sqlite3.Connection.rollback)
    __exit__ = _observe_transaction(sqlite3.Connection.__exit__)



COMPLETION_ABSENT = 'the ledger records none'
COMPLETION_MALFORMED = 'malformed'


@dataclass(frozen=True)
class Completion:
    """``at``: the last accepted pass's time, re-rendered from the parsed value; ``reason``: why there is none
    (COMPLETION_ABSENT or COMPLETION_MALFORMED); ``current``: True where it was recorded under the epoch the progress
    row names now, False where under a different one (which says nothing of whether the current epoch has completed),
    None where either epoch is unusable: no progress row, the text 'null' that an unknown epoch is stored as, text that
    is not JSON, or a value that is not text."""

    at: str | None
    reason: str | None
    current: bool | None


def _usable_epoch(stored) -> bool:
    """An epoch as stored that names one: text holding JSON of a value. begin_catchup(None) on incomplete reader keys
    stores the text 'null', which names none, and text that is not JSON names nothing either."""
    if not isinstance(stored, str):
        return False
    try:
        return json.loads(stored) is not None
    except ValueError:
        return False


COMPLETION_LINE = "Last recorded full pass with changes at {at}; an unchanged pass records no time"
COMPLETION_OTHER_EPOCH = "recorded under a different accounting epoch than the ledger's current one"
COMPLETION_NONE = "Last accounting time unavailable (the ledger records none)"
COMPLETION_BAD = "Last accounting time unreadable (malformed)"


def completion_words(completion: Completion) -> str:
    """The one wording the office's crew view and doctor give a Completion."""
    if completion.at is None:
        return COMPLETION_NONE if completion.reason == COMPLETION_ABSENT else COMPLETION_BAD
    line = COMPLETION_LINE.format(at=completion.at)
    return f"{line}; {COMPLETION_OTHER_EPOCH}" if completion.current is False else line


def completion_time() -> str:
    """The parent's UTC wall clock to the second, sampled just before the completing commit."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Ledger:
    """The book. The service opens it to write; a reading opens it read-only with ``Ledger.reading``."""

    _sources_changed = None  # only the service writer owns status, never the planning child

    def __init__(self, path: Path, readonly: bool = False, *, usage_outcome=None, read_timeout=5.0,
                 sources_changed=None):
        self.path = path
        self._record_active = False
        self._usage_staging = False
        self._usage_commit_pending: str | None = None
        self._usage_outcome = usage_outcome
        self._sources_changed = sources_changed
        if readonly:
            self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=read_timeout)
            self.attributions = Attribution(self.db, create=False)
            self.costs = CostEvidence(self.db, create=False)
            self.provenance = Provenance(self.db, create=False)
            self.quota = Quotas(self.db, create=False)
            self.usage = UsageCache(self.db, create=False)
            return
        from . import ledger_recovery
        with ledger_recovery.opening(path) as recovered:
            try:
                self._initialize(path)
                if recovered:
                    self.begin_catchup('ledger rebuilt from malformed database')
            except BaseException:
                if hasattr(self, 'db'):
                    self.db.close()
                raise

    def _initialize(self, path):
        self.db = sqlite3.connect(path, factory=_Writer)
        self.db.execute("PRAGMA synchronous=OFF")
        if self.db.execute("PRAGMA synchronous").fetchone() != (0,):
            self.db.close()
            raise RuntimeError("ledger writer requires synchronous=OFF")
        self.db.execute("PRAGMA journal_mode=DELETE")
        self.db.executescript(SCHEMA)
        for table, columns in ADDED_COLUMNS.items():
            present = {row[1] for row in self.db.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns:
                if name not in present:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        self.attributions = Attribution(self.db)
        self.costs = CostEvidence(self.db)
        self.provenance = Provenance(self.db)
        for table in ('turns', 'turn_costs', 'record_launches', 'launch_prices', 'launch_harnesses'):
            for event in ('INSERT', 'UPDATE', 'DELETE'):
                source = 'OLD' if event == 'DELETE' else 'NEW'
                previous = ' OR record=OLD.record' if event == 'UPDATE' else ''
                self.db.execute(f'''CREATE TRIGGER IF NOT EXISTS accounting_after_{table}_{event.lower()}
                    AFTER {event} ON {table} BEGIN
                    DELETE FROM record_accounting WHERE record={source}.record{previous};
                    END''')
        self.quota = Quotas(self.db, commit_attempt=self._commit_usage_attempt)
        self.usage = UsageCache(self.db)
        self.db.commit()

    @classmethod
    def reading(cls, path: Path, *, timeout=5.0) -> "Ledger | None":
        """The book opened read-only, for a status, a watch or a ledger table; None while the service has not written one."""
        return cls(path, readonly=True, read_timeout=timeout) if path.exists() else None

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Ledger":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def usage_commit_pending(self) -> bool:
        return self._usage_commit_pending is not None

    def prepare_usage(self):
        """Only a completed standalone usage writer authorizes an entry commit."""
        if self._record_active or self._usage_staging:
            raise RuntimeError("ledger writer already active")
        if self.usage_commit_pending:
            self._finish_usage_commit()
        if self.db.in_transaction:
            raise RuntimeError("unclassified ledger transaction remains open")

    def _settle_usage_commit(self) -> bool:
        """Read the attempt's receipt after SQLite has left its transaction."""
        try:
            row = self.db.execute('SELECT attempt FROM usage_commit WHERE singleton=1').fetchone()
        except (sqlite3.Error, OSError):
            raise UsageCommitUnproved('standalone usage commit outcome unreadable') from None
        return row == (self._usage_commit_pending,)

    def _finish_usage_commit(self) -> None:
        committed = False
        if self.db.in_transaction:
            try:
                self.db.commit()
            except Exception:
                if self.db.in_transaction:
                    raise  # an open transaction can see its own receipt, so only retry COMMIT
            else:
                committed = True
        committed = committed or self._settle_usage_commit()
        self._usage_commit_pending = None
        error = None if committed else UsageCommitRolledBack('standalone usage commit rolled back')
        if self._usage_outcome is not None:
            self._usage_outcome(error)
        if error is not None:
            raise error

    def _commit_usage_attempt(self, write, *, commit=True):
        if not commit:
            if self._record_active or not self._usage_staging:
                raise RuntimeError("usage staging requires its standalone owner")
            return write()
        self.prepare_usage()
        attempt = secrets.token_hex(16)
        self._usage_staging = True
        try:
            try:
                write()  # all cache and pacing DML must succeed before completion is marked
                self.db.execute('INSERT OR REPLACE INTO usage_commit VALUES (1,?)', (attempt,))
            except BaseException:
                self.db.rollback()  # incomplete DML, never a completed writer's failed commit
                raise
        finally:
            self._usage_staging = False
        self._usage_commit_pending = attempt
        self._finish_usage_commit()  # outside the incomplete-DML rollback handler

    def _absences(self):
        return set(self.db.execute("SELECT record, evidence FROM records WHERE evidence IN (?, ?)",
                                   (GONE_EVIDENCE, NEW_LOSS)))

    @contextmanager
    def record_pass(self):
        """One lazy transaction; speculative reader caches become public only after commit.

        Record writers inside this boundary explicitly use commit=False. Usage
        attempts own separate transactions and must run outside this boundary.
        A standalone writer whose commit failed is settled before accounting.
        Only an open transaction with that owner may retry its COMMIT.
        """
        self.prepare_usage()
        staged = copy(self)
        staged.provenance = copy(self.provenance)
        staged.provenance.sources = dict(self.provenance.sources)
        staged.attributions = copy(self.attributions)
        staged.attributions.sources = dict(self.attributions.sources)
        staged.attributions.retries = dict(self.attributions.retries)
        # Both direct reads and replayed SQL use this boundary. Compare only outstanding
        # absence notes, including a return and a different loss in the same transaction.
        before = self._absences() if self._sources_changed is not None else None
        changes = self.db.total_changes
        self._record_active = staged._record_active = True
        try:
            with self.db:
                yield staged
                changed = before is not None and changes != self.db.total_changes and before != self._absences()
            self.provenance.sources = staged.provenance.sources
            self.attributions.sources = staged.attributions.sources
            self.attributions.retries = staged.attributions.retries
            self.attributions.last = staged.attributions.last
        finally:
            self._record_active = staged._record_active = False
        if changed:
            self._sources_changed()

    # -- turns -----------------------------------------------------------------------------

    def catching_up(self) -> bool:
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='accounting_progress'").fetchone():
            return False
        row = self.db.execute('SELECT pending FROM accounting_progress WHERE singleton=1').fetchone()
        return bool(row and row[0])

    def begin_catchup(self, epoch, *, force=False) -> None:
        self.prepare_usage()
        value = json.dumps(epoch)
        row = self.db.execute('SELECT epoch FROM accounting_progress WHERE singleton=1').fetchone()
        if row != (value,) or force and not self.catching_up():
            # The failed slice has already rolled back. Its recovery marker is a separate
            # transaction, subject to the same busy reader even at COMMIT.
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO accounting_progress VALUES (1,?,1)', (value,))

    def finish_catchup(self, epoch) -> None:
        if epoch is not None and self.catching_up():
            self.db.execute('UPDATE accounting_progress SET pending=0 WHERE singleton=1 AND epoch=?',
                            (json.dumps(epoch),))

    def record_completion(self, epoch, at: str | None = None) -> bool:
        """The time of an accepted full accounting pass that committed accounting changes or settled its catch-up,
        inside the transaction that commits it (Driver's global completion, Service.account_records' synchronous pass).
        Callers never call it for an unchanged pass, which attempts no write at all (design/ledger.md).

        The one statement is its own guard: it writes only while the progress row names this exact epoch, in its
        stored form, with pending the integer 0, so a stale epoch or a pending catch-up never relabels a pass; an
        identical epoch and second change nothing. The time is the parent's UTC wall clock to the second, as sampled: a clock
        set back records an earlier time, never an invented one. Returns whether the row changed."""
        if epoch is None:
            return False
        stamp = completion_time() if at is None else at
        changes = self.db.total_changes
        self.db.execute(
            "INSERT INTO accounting_completion (singleton, completed_at, epoch) "
            "SELECT 1, ?, epoch FROM accounting_progress "
            "WHERE singleton=1 AND epoch=? AND typeof(pending)='integer' AND pending=0 "
            "ON CONFLICT(singleton) DO UPDATE SET completed_at=excluded.completed_at, epoch=excluded.epoch "
            "WHERE accounting_completion.completed_at IS NOT excluded.completed_at "
            "OR accounting_completion.epoch IS NOT excluded.epoch",
            (stamp, json.dumps(epoch)))
        return self.db.total_changes != changes

    def last_completion(self) -> Completion:
        """The last recorded accepted pass, read as stored and never echoed unvalidated: absent where the book (an
        older one, or one never completed since) holds none, malformed where the value is not a time with an offset,
        and whether its epoch is the one the progress row names now (Completion.current)."""
        tables = {row[0] for row in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('accounting_completion', 'accounting_progress')")}
        if 'accounting_completion' not in tables:
            return Completion(None, COMPLETION_ABSENT, None)
        row = self.db.execute('SELECT completed_at, epoch FROM accounting_completion WHERE singleton=1').fetchone()
        if row is None:
            return Completion(None, COMPLETION_ABSENT, None)
        stored, epoch = row
        try:
            at = datetime.fromisoformat(stored) if isinstance(stored, str) else None
        except ValueError:
            at = None
        if at is None or at.utcoffset() is None:
            return Completion(None, COMPLETION_MALFORMED, None)
        current = None  # an unusable epoch on either side establishes nothing either way
        if 'accounting_progress' in tables and _usable_epoch(epoch):
            progress = self.db.execute('SELECT epoch FROM accounting_progress WHERE singleton=1').fetchone()
            if progress is not None and _usable_epoch(progress[0]):
                current = progress[0] == epoch  # the exact stored text, as the writer compares it
        return Completion(at.isoformat(), None, current)

    @staticmethod
    def accounting_evidence(seat, stamp, reason, launch, framework):
        return json.dumps([seat, stamp, reason, launch, framework]) if framework else None

    def accounted(self, record: Path, evidence: str) -> bool:
        """A successful committed read of exactly this source and accounting implementation."""
        row = self.db.execute('SELECT evidence FROM record_accounting WHERE record=?', (str(record),)).fetchone()
        return row == (evidence,)

    def mark_accounted(self, record: Path, evidence: str | None) -> None:
        """Join the record transaction; failed or unstable reads never advance the checkpoint."""
        if evidence is None:
            if self.db.execute('SELECT 1 FROM record_accounting WHERE record=?', (str(record),)).fetchone():
                self.db.execute('DELETE FROM record_accounting WHERE record=?', (str(record),))
        elif not self.accounted(record, evidence):
            self.db.execute('INSERT OR REPLACE INTO record_accounting VALUES (?,?)', (str(record), evidence))

    def ingested(self, record: Path) -> int:
        """How many turns of this record are already in the Ledger."""
        return self.db.execute("SELECT COUNT(*) FROM turns WHERE record = ?", (str(record),)).fetchone()[0]

    def source_loss(self, declared=RELOAD_SEATS) -> bool:
        """A committed new loss remains actionable unless its owner retired with the folder."""
        seats = SourceSeats(self.path.parent, declared)
        rows = self.db.execute('SELECT record, seat FROM records WHERE evidence=?', (NEW_LOSS,)).fetchall()
        return any((seats.declared is not None and seat in seats.declared)
                   or not seats.retired(self.db, record) for record, seat in rows)

    def source_counts(self, seats: SourceSeats | None = None) -> SourceCounts:
        """Inventory older books too. Release the SQL cursor before checking files."""
        from .harness.record_presence import source_present

        tables = {row[0] for row in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'turns', 'records'} <= tables:
            raise sqlite3.OperationalError("ledger record inventory unreadable")
        spans = {'unread_spans', 'unread_projection_spans'}
        inventory = ('turns', 'records', 'record_launches', 'record_accounting', 'unread_spans',
                     'unread_projection_spans', 'record_projection_usage')
        # The old records table lacks evidence. A launch or a turn alone cannot date a loss.
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(records)")}
        query = " UNION ".join(f"SELECT record, '{table}' AS origin FROM {table}"
                               for table in inventory if table in tables)
        parameters = ()
        if 'evidence' in columns:
            query += " UNION SELECT record, 'seen' FROM records WHERE evidence IN (?, ?)"
            parameters = (PRESENT_INCOMPLETE, NEW_LOSS)
        rows = self.db.execute(f"""SELECT record, MAX(origin='turns'), MAX(origin='record_accounting'),
                                    MAX(origin='seen'), MAX(origin IN ('unread_spans', 'unread_projection_spans'))
                                    FROM ({query}) GROUP BY record""", parameters).fetchall()
        seats = seats or SourceSeats(self.path.parent)
        with_rows = without_rows = unproved = newly_gone = unreadable = unread = unknown = retired = 0
        for record, counted, checked, seen, span in rows:
            present = source_present(record)
            if present is None:
                unreadable += 1
            elif present is False:
                if seats.retired(self.db, record):
                    retired += 1
                    continue
                if counted:
                    with_rows += 1
                    if not checked:
                        unproved += 1
                else:
                    without_rows += 1
                if checked or seen:
                    newly_gone += 1
                if span:
                    unread += 1
                elif not spans <= tables:
                    unknown += 1
        return SourceCounts(with_rows, without_rows, unproved, newly_gone, unreadable, unread, unknown, retired)

    def note_absence(self, record: Path, seat: str, pool: str) -> tuple[str, bool] | None:
        """One notice per absence. Preserve the previous reading even when the checkpoint later expires."""
        prior = self.settled(record)
        if prior and prior[1] in (GONE_EVIDENCE, NEW_LOSS):
            return None
        checked = self.db.execute("SELECT 1 FROM record_accounting WHERE record=?", (str(record),)).fetchone()
        new = bool(checked or (prior and prior[1] == PRESENT_INCOMPLETE))
        if checked:
            message = GONE_CHECKPOINT
        else:
            message = GONE_COUNTED if self.ingested(record) else GONE_EMPTY
        self.mark_record(record, seat, pool, message, commit=False, evidence=NEW_LOSS if new else GONE_EVIDENCE)
        return message, new

    def mark_record(self, record: Path, seat: str, pool: str, error: str | None, *, commit: bool = True,
                    evidence: str | None = None) -> None:
        """Note a record that could not be read, or clear the note: its seat's figures carry a ``+`` while it stands.

        Evidence can settle a missing source or an unknown reader until a change. For an incomplete
        reading it only establishes prior presence and does not suppress another read.
        """
        old = self.db.execute("SELECT seat,pool,error,evidence FROM records WHERE record=?", (str(record),)).fetchone()
        if (error is None and old is None) or old == (seat, pool, error, evidence):
            return
        if error is None:
            self.db.execute("DELETE FROM records WHERE record = ?", (str(record),))
        else:
            self.db.execute("INSERT OR REPLACE INTO records (record,seat,pool,error,evidence) VALUES (?,?,?,?,?)",
                            (str(record), seat, pool, error, evidence))
        if commit and self.db.in_transaction:
            self.db.commit()

    def settled(self, record: Path) -> tuple[str, str] | None:
        """The error and evidence a record was settled with, or None when it is not settled."""
        row = self.db.execute("SELECT error, evidence FROM records WHERE record=? AND evidence IS NOT NULL",
                              (str(record),)).fetchone()
        return tuple(row) if row else None

    def _unread_evidence(self, record: Path) -> list[tuple]:
        return self.db.execute(
            "SELECT seat,pool,size,bound,NULL,NULL,passed_at,counted FROM unread_spans WHERE record=? "
            "UNION ALL SELECT seat,pool,size,limit_value,resource,unit,passed_at,counted "
            "FROM unread_projection_spans WHERE record=?", (str(record), str(record))).fetchall()

    def has_unread_span(self, record: Path) -> bool:
        return bool(self._unread_evidence(record))

    def mark_unread_span(self, record: Path, seat: str, pool: str, size: int, limit: int, at: str, *,
                         resource: str | None = None, unit: str | None = None, commit: bool = True) -> None:
        """Keep a limited read's raw size and actual limit (law: every-turn-accounted).

        The first observation and the ledger entries counted before it (ingested: turns, and any usage outside
        turns) survive a change of limit. Raw-bound evidence
        remains alongside projection evidence until a complete read. Repeated evidence writes nothing.
        """
        evidence = self._unread_evidence(record)
        old = next((row for row in evidence if (row[4] is None) == (resource is None)), None)
        if old is None:
            passed, counted = evidence[0][6:] if evidence else (at, self.ingested(record))
        else:
            prior_seat, prior_pool, prior_size, prior_limit, prior_resource, prior_unit, passed, counted = old
            if (prior_seat, prior_size, prior_limit, prior_resource, prior_unit) == (seat, size, limit, resource, unit):
                # A fresh launch can remove the current pool fallback without changing this record's known owners.
                if prior_pool == pool or (self.provenance.owners(str(record), seat, prior_pool)
                                          == self.provenance.owners(str(record), seat, pool)):
                    return
        if resource is None:
            self.db.execute("INSERT OR REPLACE INTO unread_spans (record,seat,pool,size,bound,passed_at,seen_at,counted) "
                            "VALUES (?,?,?,?,?,?,?,?)", (str(record), seat, pool, size, limit, passed, at, counted))
        else:
            self.db.execute("INSERT OR REPLACE INTO unread_projection_spans "
                            "(record,seat,pool,size,limit_value,resource,unit,passed_at,seen_at,counted) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (str(record), seat, pool, size, limit, resource, unit, passed, at, counted))
        if commit and self.db.in_transaction:
            self.db.commit()

    def _delete_unread_span(self, record: Path, resource: str | None) -> None:
        table = 'unread_spans' if resource is None else 'unread_projection_spans'
        self.db.execute(f"DELETE FROM {table} WHERE record=?", (str(record),))

    def clear_unread_span(self, record: Path, *, commit: bool = True) -> None:
        """Clear the span after a complete, stable read of its owned record."""
        evidence = self._unread_evidence(record)
        if not evidence:
            return
        for row in evidence:
            self._delete_unread_span(record, row[4])
        if commit and self.db.in_transaction:
            self.db.commit()

    def save_projection_usage(self, record, usage):
        """Keep only the last guarded projection observation in the accounting transaction."""
        # An older copy can still write this table and treats the new observation shape as unmeasured.
        refusal = getattr(usage, 'row_refusal', None)
        stamp = usage.stamp
        if refusal is not None or usage.compatibility:
            stamp = dict(stamp=stamp, compatibility=usage.compatibility)
            if usage.compatibility:
                stamp['row_or_shape'] = True
            if refusal is not None:
                stamp['row_refusal'] = {key: value for key, value in asdict(refusal).items() if value is not None}
        values = (json.dumps(stamp), usage.lines, usage.retained, usage.memory, usage.exhausted)
        old = self.db.execute('SELECT stamp,lines,retained,memory,exhausted FROM record_projection_usage WHERE record=?',
                              (str(record),)).fetchone()
        if old != values:
            self.db.execute('INSERT OR REPLACE INTO record_projection_usage VALUES (?,?,?,?,?,?)', (str(record), *values))

    def projection_usage(self, record):
        try:
            row = self.db.execute('SELECT stamp,lines,retained,memory,exhausted FROM record_projection_usage WHERE record=?',
                                  (str(record),)).fetchone()
            return self._projection_usage(record, row) if row is not None else None
        except sqlite3.Error:
            return None  # an earlier ledger supplies no measured counts

    @staticmethod
    def _projection_usage(record, row):
        from .harness.record_file import ProjectionUsage

        try:
            stamp, lines, retained, memory, exhausted = row
            document = json.loads(stamp)
            metadata = document if isinstance(document, dict) else {}
            identity = metadata.get('stamp') if metadata else document
            if (isinstance(identity, list) and len(identity) == 5 and all(type(n) is int for n in identity)
                    and all(n is None or type(n) is int and n >= 0 for n in (lines, retained, memory))):
                detail = None
                if isinstance(refusal := metadata.get('row_refusal'), dict):
                    from .harness.claude_record import RefusedProjectionUsage, RowRefusal
                    detail = RowRefusal.read(refusal)
                # Earlier writers also used the flag for aggregate fallback, with no refusal detail.
                compatibility = (metadata.get('compatibility') is True
                                 and (detail is not None or metadata.get('row_or_shape') is True))
                fields = (tuple(identity), lines, retained, memory, exhausted, compatibility)
                if detail is not None and _current_projection_stamp(record) == fields[0]:
                    return RefusedProjectionUsage(*fields, row_refusal=detail)
                return ProjectionUsage(*fields)
        except (ValueError, TypeError):
            return None  # an unreadable observation supplies no measured counts
        return None

    def projection_refusals(self):
        """Show only diagnostics that still describe the current owned file."""
        try:
            rows = self.db.execute("SELECT record,stamp,lines,retained,memory,exhausted "
                                   "FROM record_projection_usage WHERE stamp LIKE '%\"row_refusal\"%' ORDER BY record")
            found = []
            for record, *row in rows:
                usage = self._projection_usage(record, row)
                if (detail := getattr(usage, 'row_refusal', None)) is not None:
                    fields = {key: value for key, value in asdict(detail).items() if value is not None}
                    fields['path'] = list(detail.path)
                    found.append(dict(record=record, compatibility=usage.compatibility,
                                      exhausted=usage.exhausted, **fields))
            return found
        except sqlite3.Error:
            return []

    def unread_spans(self) -> list[dict]:
        """One unread span per owned key, oldest first, with any raw and projection evidence."""
        query = ("SELECT record,seat,pool,size,bound AS limit_value,NULL AS resource,NULL AS unit,"
                 "passed_at,seen_at,counted FROM unread_spans")
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='unread_projection_spans'").fetchone():
            query += (" UNION ALL SELECT record,seat,pool,size,limit_value,resource,unit,passed_at,seen_at,counted "
                      "FROM unread_projection_spans")
        try:
            rows = self.db.execute(query + " ORDER BY record,resource").fetchall()
        except sqlite3.OperationalError:
            return []  # no such table: written before spans were kept
        spans = {}
        for record, seat, pool, size, limit, resource, unit, passed, seen, counted in rows:
            evidence = dict(size=size, passed_at=passed, seen_at=seen, counted=counted)
            if resource is None:
                evidence['bound'] = limit
            else:
                evidence.update(resource=resource, limit=limit, unit=unit)
            if record in spans:
                spans[record]['projection'] = evidence  # raw first in the query order
            else:
                spans[record] = dict(record=record, seat=seat, pool=pool, turns_since=None, **evidence)
        return [dict(span, seat=owner, pool=charged)
                for span in sorted(spans.values(), key=lambda span: (span['passed_at'], span['record']))
                for owner, charged in self.provenance.owners(span['record'], span['seat'], span['pool'])]

    def incomplete_records(self) -> list[tuple[str, str, str, str]]:
        errors = self.db.execute("SELECT record, seat, pool, error FROM records ORDER BY record").fetchall()
        return [(r, s, p, error) for r, seat, pool, error in errors
                for s, p in self.provenance.owners(r, seat, pool)]

    def ingest(self, seat: str, pool: str, record: Path, turns: list[Turn], store: Store,
               machine: dict[int, Machine] | Machine | None = None, *, commit: bool = True) -> int:
        """Write the turns of a record not yet written, or changed since; the count written. Reading twice counts once."""
        stored = self.db.cursor()
        stored.row_factory = sqlite3.Row  # only stored source rows use names; public query tuples stay unchanged
        known = {row["turn"]: dict(row) for row in stored.execute(
            f"SELECT {', '.join(TURN_COLUMNS)} FROM turns WHERE record = ?", (str(record),))}
        rewrites = dict(self.db.execute("SELECT turn, tokens FROM turn_idle_rewrites WHERE record=?", (str(record),)))
        if isinstance(machine, Machine):
            # The service meter covers the interval since the last ingest. It cannot split CPU among coalesced turns.
            # Unattributed usage outside every turn (a negative index) is no turn of the program: it takes no CPU.
            own = [turn for turn in turns if turn.index >= 0]
            if sum(turn.index not in known for turn in own) > 1:
                machine = replace(machine, cpu_seconds=None, cpu_measured=False, program_cpu={}, earlier_child=False)
            machine = {own[-1].index: machine} if own else {}
        changed = 0
        matcher = OrderMatch.lazy(store)  # one index per post snapshot, not a scan of the post per turn
        for turn in turns:
            previous = known.get(turn.index)
            evidence = self.costs.get(record, turn.index)
            detail = self.costs.details(record, turn.index)
            unpriced = turn.unpriced_steps
            steps = json.dumps([asdict(step) for step in turn.cost_steps], sort_keys=True) if turn.cost_steps is not None else None
            owner, charged_pool = ((previous["seat"], previous["pool"]) if previous and previous["pool"] != UNKNOWN else
                                   self.provenance.resolve(record, turn.started, turn.ended, seat, pool))
            if previous:
                owner = previous["seat"]  # an unknown pool does not undo an established seat identity
            used = (Machine(previous["cpu_seconds"], previous["peak_rss"], previous["max_processes"],
                            previous["write_bytes"])
                    if previous else (machine or {}).get(turn.index, Machine(cpu_measured=False)))
            started = turn.started.astimezone().isoformat() if turn.started else None
            ended = turn.ended.astimezone().isoformat() if turn.ended else None
            failures = sum(bool(t.failed) for t in turn.tools) if all(t.failed is not None for t in turn.tools) else None
            cost = amount(turn.cost)
            basis = (turn.cost_basis or "record") if cost is not None else None
            recorded = amount(turn.recorded_cost) if turn.recorded_cost is not None or turn.cost_steps is not None else cost
            prior_record = ((evidence.valid and evidence.cost_basis == "record") if evidence else previous and previous["cost"] is not None and previous["cost"] > 0)
            if previous and cost is None and prior_record and turn.cost_steps is None:
                cost, basis = previous["cost"], "record"
                unpriced = max(unpriced, detail.unpriced_steps if detail else 0)
            if previous and recorded is None:
                recorded = evidence.recorded_cost if evidence else previous["cost"]
            row = dict(record=str(record), turn=turn.index, seat=owner, pool=charged_pool,
                       order_id=matcher(owner, turn), started=started, ended=ended,
                       seconds=turn.seconds, model=turn.model, read_cached=turn.tokens.read_cached,
                       read_uncached=turn.tokens.read_uncached, cache_written=turn.tokens.cache_written,
                       written=turn.tokens.written, cost=cost, tool_calls=len(turn.tools), tool_failures=failures,
                       subagent_turns=turn.subagent_turns,
                       cpu_seconds=None if used.cpu_measured is False else used.cpu_seconds, peak_rss=used.peak_rss,
                       max_processes=used.max_processes, write_bytes=used.write_bytes, unmeasured=turn.tokens.unmeasured)
            tool_rows = [dict(record=str(record), turn=turn.index, name=t.name, seconds=t.seconds, failed=t.failed)
                         for t in turn.tools]
            previous_tools = [dict(row) for row in stored.execute(
                f"SELECT {', '.join(TOOL_COLUMNS)} FROM tool_calls WHERE record = ? AND turn = ? ORDER BY rowid",
                (str(record), turn.index))]
            # Only an adapter that measures idle rewrites supplies this subset. Absence and an observed zero differ.
            rewrite = getattr(turn, '_claude_idle_rewrite', None)
            if type(rewrite) is not int or not 0 <= rewrite <= turn.tokens.cache_written or turn.index < 0:
                rewrite = None
            if previous == row and previous_tools == tool_rows and evidence == (recorded, basis, 1) and detail == (unpriced, steps):
                if rewrite != rewrites.get(turn.index):
                    self._store_rewrite(record, turn.index, rewrite)
                    changed += 1
                continue
            changed += 1
            self.db.execute(f"INSERT OR REPLACE INTO turns ({', '.join(TURN_COLUMNS)}) "
                            f"VALUES ({', '.join(':' + name for name in TURN_COLUMNS)})", row)
            if rewrite is not None:
                self._store_rewrite(record, turn.index, rewrite)
            if used.cpu_measured is True and row['cpu_seconds'] is not None:
                # Only new turn measurements write proof. A same-identity refresh keeps it, including on rollback.
                self.db.execute("""INSERT INTO turn_cpu_samples (record, turn, seat, started, cpu_seconds)
                                   VALUES (:record, :turn, :seat, :started, :cpu_seconds)""", row)
                if owner == seat and (used.program_cpu or used.earlier_child):
                    self.db.execute("""INSERT INTO turn_cpu_attribution (record, turn, program_cpu, earlier_child)
                                       VALUES (?, ?, ?, ?)""",
                                    (str(record), turn.index, json.dumps(used.program_cpu), used.earlier_child))
            self.costs.put(record, turn.index, recorded, basis, unpriced, steps)
            self.db.execute("DELETE FROM tool_calls WHERE record = ? AND turn = ?", (str(record), turn.index))
            self.db.executemany(f"INSERT INTO tool_calls ({', '.join(TOOL_COLUMNS)}) "
                                f"VALUES ({', '.join(':' + name for name in TOOL_COLUMNS)})", tool_rows)
        if commit and self.db.in_transaction:
            self.db.commit()
        return changed

    def _store_rewrite(self, record, index, tokens):
        if tokens is not None:
            self.db.execute("INSERT OR REPLACE INTO turn_idle_rewrites (record, turn, tokens) VALUES (?, ?, ?)",
                            (str(record), index, tokens))
        else:
            self.db.execute("DELETE FROM turn_idle_rewrites WHERE record=? AND turn=?", (str(record), index))

    def rollup(self, by: str) -> list[Row]:
        """Turns summed by ``seat``, ``order`` (order_id) or ``pool``, each sum with the count of turns it could not measure."""
        column = {"seat": "seat", "order": self.attributions.grouping(), "pool": "pool"}[by]
        known_cost = self.known_cost()
        measured_cpu = "cpu_seconds > 0"
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='turn_cpu_samples'").fetchone():
            measured_cpu += """ OR (cpu_seconds = 0 AND EXISTS (
                SELECT 1 FROM turn_cpu_samples c WHERE c.record=turns.record AND c.turn=turns.turn
                    AND c.seat=turns.seat AND c.started IS turns.started AND c.cpu_seconds=turns.cpu_seconds))"""
        cpu = f"CASE WHEN {measured_cpu} THEN cpu_seconds END"
        rows = self.db.execute(
            f"SELECT {column}, COUNT(*), SUM(COALESCE(read_cached, 0)), SUM(COALESCE(read_uncached, 0)), "
            f"SUM(COALESCE(cache_written, 0)), SUM(COALESCE(written, 0)), SUM(CASE WHEN {known_cost} THEN cost END), SUM(tool_calls), "
            f"SUM(COALESCE(tool_failures, 0)), SUM(COALESCE(seconds, 0)) / 60.0, SUM({cpu}), SUM(write_bytes), "
            f"SUM(CASE WHEN {PARTLY_UNMEASURED} THEN 1 ELSE 0 END), SUM(seconds IS NULL), SUM(tool_failures IS NULL), "
            f"SUM(CASE WHEN {self.costs.complete()} THEN 0 ELSE 1 END), COUNT({cpu}), SUM(turn < 0) "
            f"FROM turns GROUP BY {column} ORDER BY {column}"
        ).fetchall()
        by_key = {r[0]: Row(*r[:11], r[11] or 0, *r[12:]) for r in rows}
        for key in self.affected(by):  # a record that could not be read: its figures are at least what was read
            prev = by_key.get(key) or Row(key, 0, 0, 0, 0, 0, None, 0, 0, 0.0, None, 0)
            by_key[key] = replace(prev, unmeasured=prev.unmeasured + 1, untimed=prev.untimed + 1, unjudged=prev.unjudged + 1, unpriced=prev.unpriced + 1)
        return [by_key[k] for k in sorted(by_key)]

    def affected(self, by: str) -> set[str]:
        """The keys of a rollup that an unreadable record touches."""
        incomplete = self.incomplete_records()
        if not incomplete:
            return set()
        if by == "seat":
            return {s for _, s, _, _ in incomplete}
        if by == "pool":
            return {p for _, _, p, _ in incomplete}
        orders = self.db.execute(f"SELECT DISTINCT {self.attributions.grouping()} FROM turns WHERE record IN (SELECT record FROM records)")
        return {"[unresolved]"} | {r[0] for r in orders}

    def today(self, seat: str, day: str) -> Count:
        """Tokens of every class a seat used in turns that ended on ``day``, a local ISO date, and how many of them were not measured."""
        known, unmeasured = self.db.execute(
            "SELECT SUM(COALESCE(read_cached, 0) + COALESCE(read_uncached, 0) + COALESCE(cache_written, 0) + COALESCE(written, 0)), "
            f"SUM(CASE WHEN {PARTLY_UNMEASURED} THEN 1 ELSE 0 END) FROM turns "
            "WHERE seat = ? AND (substr(ended, 1, 10) = ? OR (ended IS NULL AND substr(started, 1, 10) = ?))",
            (seat, day, day),
        ).fetchone()
        unreadable = sum(1 for _, owner, _, _ in self.incomplete_records() if owner == seat)
        return Count(int(known or 0), int(unmeasured or 0) + unreadable)

    def known_cost(self) -> str:
        return self.costs.known()

    def unknown_pool(self) -> tuple[int, int]:
        """Entries charged to no known pool, and of those the usage outside every turn: one aggregate, so the subset
        never comes from a later commit than its total."""
        total, outside = self.db.execute("SELECT COUNT(*), COALESCE(SUM(turn < 0), 0) FROM turns WHERE pool = ?",
                                         (UNKNOWN,)).fetchone()
        return total, outside

    def spend_triple(self, pool: str, since: datetime) -> tuple[float | None, int, int]:
        """A pool's stated cost since a moment, how many of its entries stated no cost, and of those the usage
        outside every turn (OUTSIDE_NOTE): one aggregate, so the three come from one snapshot. The subset takes the
        same inclusive CASE as the count, so an undecided completeness (an old book's cost > 0 on a NULL cost)
        counts as unpriced in both."""
        known_cost, complete = self.known_cost(), self.costs.complete()
        row = self.db.execute(f"SELECT SUM(CASE WHEN {known_cost} THEN cost END), "
                              f"SUM(CASE WHEN {complete} THEN 0 ELSE 1 END), "
                              f"SUM(CASE WHEN turn >= 0 THEN 0 WHEN {complete} THEN 0 ELSE 1 END) "
                              "FROM turns WHERE pool = ? AND ended >= ?",
                              (pool, since.astimezone().isoformat())).fetchone()
        return row[0], row[1] or 0, row[2] or 0

    def spend(self, pool: str, since: datetime) -> tuple[float | None, int]:
        """A pool's stated cost since a moment, and how many of its turns stated no cost."""
        return self.spend_triple(pool, since)[:2]

    @staticmethod
    def _key_pools(ship, choice) -> list[str]:
        """Every pool of the ship that names the same key as CHOICE (CHOICE alone where it names none)."""
        return ([pool.name for pool in ship.pools.values() if pool.api_key == choice.api_key]
                if choice.api_key else [choice.name])

    @staticmethod
    def _key_sums(readings) -> tuple:
        """The key's cost (None where no pool stated one) and the sum of every further figure, pool by pool."""
        readings = list(readings)
        known = [reading[0] for reading in readings if reading[0] is not None]
        width = len(readings[0]) if readings else 2
        return ((sum(known) if known else None),
                *(sum(reading[index] for reading in readings) for index in range(1, width)))

    def key_spend(self, ship, choice, since: datetime) -> tuple[float | None, int]:
        """What the key this pool names has cost since a moment, over every pool of the ship that names the same key.
        The wall path: each pool through spend."""
        return self._key_sums(self.spend(name, since) for name in self._key_pools(ship, choice))

    def key_spend_triple(self, ship, choice, since: datetime) -> tuple[float | None, int, int]:
        """key_spend for display, with the outside subset of its unpriced count beside it, each pool's three read
        together (spend_triple)."""
        cost, unpriced, *outside = self._key_sums(self.spend_triple(name, since)
                                                  for name in self._key_pools(ship, choice))
        return cost, unpriced, outside[0] if outside else 0

    def tools(self) -> list[tuple[str, int, float, int, int, int]]:
        """Tool calls by name: count, seconds, failures; then how many calls had no duration and how many no verdict."""
        return self.db.execute(
            "SELECT name, COUNT(*), SUM(COALESCE(seconds, 0)), SUM(COALESCE(failed, 0)), SUM(seconds IS NULL), SUM(failed IS NULL) "
            "FROM tool_calls GROUP BY name ORDER BY COUNT(*) DESC, name"
        ).fetchall()

    # -- pools -----------------------------------------------------------------------------

    def record_usage(self, pool: str, usage: Usage, attempted_at: datetime | None = None, *,
                     retry_at: datetime | None = None, retry_reason: str | None = None) -> None:
        attempted_at = attempted_at or (usage.read_at if aware(usage.read_at) else datetime.now().astimezone())
        def write():
            error = self.usage.record(pool, usage, attempted_at)
            self.quota.usage_read(pool, attempted_at, error, retry_at=retry_at,
                                  retry_reason=retry_reason, commit=False)

        self._commit_usage_attempt(write)

    def pool_windows(self, pool: str | None = None) -> list[tuple[str, str, float | None, str | None, str | None]]:
        query = "SELECT pool, window, used, resets_at, read_at FROM pools" + (" WHERE pool = ?" if pool else "") + " ORDER BY pool, window"
        return self.db.execute(query, (pool,) if pool else ()).fetchall()

    def walls(self, ship: Ship | None = None, now: datetime | None = None, *, scope=None, pool: str | None = None) -> list[str]:
        """Pools with a window spent and not yet reset, ``subscription 7d``, key pools past their budget,
        and pools whose provider refused work at a limit.

        A window is spent only when the provider reports it used in full. A provider's mark that
        a limit is near (Reading.warning) never makes a wall, so no allowance is left unused.
        """
        now = now or datetime.now().astimezone()
        found = []
        for reading in self.usage.rows(pool):
            # A spent window is a wall until its own reset. A failed or stale read keeps the
            # last complete measurement, marked last known; only a newer good reading replaces it.
            if (window_applies(scope, reading.pool, reading.group) is True and reading.blocks and reading.complete
                    and reading.used >= 1.0 and parse(reading.resets_at) > now):
                found.append(reading.label +
                             (f" · {reset_text(reading.resets_at)}" if reading.group is not None else "") +
                             ("" if reading.current(now) else " · last known"))
        for choice in (ship.pools.values() if ship else ()):
            if pool is not None and choice.name != pool:
                continue
            budget = Budget.parse(choice.budget)
            if budget is not None:
                spent, _ = self.key_spend(ship, choice, budget.period_start(now))
                if budget.ended(now) or spent is not None and spent >= budget.amount:
                    found.append(f"{choice.name} budget")
        return found + self.quota.walls(now, scope=scope, pool=pool, ship=ship)

    def walled(self, pool: str, ship: Ship | None = None, *, scope=None) -> bool:
        return bool(self.walls(ship, scope=scope, pool=pool))

    def usage_known(self, pool: str, *, scope=None) -> bool:
        rows = [r for r in self.usage.rows(pool) if r.blocks and (window_applies(scope, pool, r.group) is not False)]
        now = datetime.now().astimezone()
        return bool(rows) and all((window_applies(scope, pool, r.group) is True) and r.current(now) for r in rows)


def attribution(store: Store, seat: str, turn: Turn) -> str:
    """The order a turn is charged to: the one closed by a report sent in the turn, the one claimed
    with an ack, else the seat's only open order at the time; failing all, unattributed."""
    if turn.ended is None or turn.index < 0:
        return UNATTRIBUTED  # law: every-turn-accounted; usage outside every turn (a negative index) has no order proved
    messages = store.all()
    closing = [m for m in messages if m.kind == "report" and m.sender == seat and m.re
               and turn.started is not None and turn.started <= m.at <= turn.ended]
    if closing:
        return closing[-1].re
    claimed = store.claimed(seat, turn.ended)
    if claimed:
        return claimed
    open_then = [m for m in messages if m.kind == "order" and m.to == seat and m.at <= turn.ended
                 and not any(r.kind == "report" and r.sender == seat and r.re == m.id and r.at <= turn.ended for r in messages)]
    return open_then[0].id if len(open_then) == 1 else UNATTRIBUTED  # law: every-turn-accounted


class OrderMatch:
    """``attribution`` for every turn of one post snapshot, by lookup in place of a scan of the whole post per turn.

    The answers are ``attribution``'s, which stays the rule and the tests' oracle: a report the seat sent in the turn,
    the latest in post order; else ``Store.claimed`` at the turn's end; else the seat's only order open at its end.
    The snapshot is the store's own reading, its messages and their replies, captured once: each seat's part is
    finished from it the first time a turn of that seat asks, and no lookup reads the post again. ``of`` keeps one
    index per store for as long as the store's reading is the same list, so a later record, an ingest or an accounting
    job reads a changed post afresh and never a stale index. The index holds its store only weakly.
    """

    _kept: WeakKeyDictionary = WeakKeyDictionary()

    def __init__(self, store: Store, loaded: tuple):
        self._store = weakref.ref(store)  # only for a reading out of time order; never a key's strong reference
        self.messages, self.replies = loaded
        messages = self.messages
        # The post is read oldest first, by (at, id). Should a reading ever come otherwise, this snapshot asks
        # attribution itself, turn by turn, rather than trust an order it cannot prove.
        self.ordered = all(a.at <= b.at for a, b in zip(messages, messages[1:]))
        self.by_id: dict[str, object] = {}
        self.reports: dict[str, list] = {}  # sender -> its reports that refer to a message, in post order
        self.acks: dict[str, list] = {}  # sender -> its acks that refer to a message, in post order
        self.orders: dict[str, list] = {}  # addressee -> its orders, in post order
        self.first_report: dict[tuple[str, str], object] = {}  # (sender, referenced id) -> its earliest report time
        for m in messages:
            self.by_id[m.id] = m  # the last of one id, as Store.claimed's own map
            if m.kind == "report" and m.re:
                self.reports.setdefault(m.sender, []).append(m)
                first = self.first_report.get((m.sender, m.re))
                if first is None or m.at < first:
                    self.first_report[m.sender, m.re] = m.at
            elif m.kind == "ack" and m.re:
                self.acks.setdefault(m.sender, []).append(m)
            elif m.kind == "order":
                self.orders.setdefault(m.to, []).append(m)
        self.seats: dict[str, tuple] = {}

    @classmethod
    def of(cls, store: Store):
        loaded = getattr(store, '_loaded', None)
        if loaded is None:  # a stand-in without the store's reading: attribution itself, turn by turn
            return lambda seat, turn: attribution(store, seat, turn)
        # The store's own reading, uncopied: the list it keeps while its proof holds, as the accounting child's thread
        # graph reads it. Holding the list here keeps its identity from being reused while the index stands.
        reading = loaded()
        kept = cls._kept.get(store)
        if kept is None or kept.messages is not reading[0]:
            kept = cls._kept[store] = cls(store, reading)
        return kept

    @classmethod
    def lazy(cls, store: Store):
        """The match for one ingest: a turn that is negative or unfinished is unattributed without reading the post,
        as in ``attribution``; the post is read at the first turn that needs it."""
        found = []

        def match(seat: str, turn: Turn) -> str:
            if turn.ended is None or turn.index < 0:
                return UNATTRIBUTED  # law: every-turn-accounted; as attribution, before any reading of the post
            if not found:
                found.append(cls.of(store))
            return found[0](seat, turn)
        return match

    def _closed_at(self, claim):
        """When ``claim`` closed, by ``Store.closing``'s rule, read from this snapshot's replies: an order by its
        addressee's first report, a question by its earliest answer; any other kind stands closed by itself."""
        replies = self.replies.get(claim.id, [])
        if claim.kind == "order":
            closed = next((m for m in replies if m.kind == "report" and m.sender == claim.to), None)
        elif claim.kind == "question":
            closed = min((m for m in replies if m.kind == "answer"), key=lambda m: m.at, default=None)
        else:
            closed = claim
        return None if closed is None else closed.at

    def _seat(self, seat: str) -> tuple:
        view = self.seats.get(seat)
        if view is not None:
            return view
        reports = self.reports.get(seat, [])
        acks = []
        for ack in self.acks.get(seat, []):
            claim = self.by_id.get(ack.re)
            acks.append((ack.at, claim.id if claim else None, self._closed_at(claim) if claim else None))
        # The seat's open orders, as a step function of time: an order is open at T from its own time until the first
        # report the seat sent on it, both read at or before T. Events at one time are applied together.
        orders = self.orders.get(seat, [])
        events: dict = {}
        for position, order in enumerate(orders):
            events.setdefault(order.at, []).append((position, True))
            first = self.first_report.get((seat, order.id))
            if first is not None:
                events.setdefault(max(order.at, first), []).append((position, False))
        times, states, open_now = sorted(events), [], set()
        for at in times:
            for position, opening in sorted(events[at], key=lambda event: not event[1]):
                (open_now.add if opening else open_now.discard)(position)
            states.append((len(open_now), orders[next(iter(open_now))].id if len(open_now) == 1 else None))
        view = self.seats[seat] = ([m.at for m in reports], reports, [a[0] for a in acks], acks, times, states)
        return view

    def __call__(self, seat: str, turn: Turn) -> str:
        if turn.ended is None or turn.index < 0:
            return UNATTRIBUTED  # law: every-turn-accounted; as attribution
        if not self.ordered:
            return attribution(self._store(), seat, turn)
        report_at, reports, ack_at, acks, times, states = self._seat(seat)
        if turn.started is not None:
            low, high = bisect_left(report_at, turn.started), bisect_right(report_at, turn.ended)
            if high > low:
                return reports[high - 1].re
        for position in range(bisect_right(ack_at, turn.ended) - 1, -1, -1):  # the seat's own acks, latest first
            _, claim, closed = acks[position]
            if claim and (closed is None or closed > turn.ended):
                return claim
        at = bisect_right(times, turn.ended) - 1
        if at >= 0 and states[at][0] == 1:
            return states[at][1]
        return UNATTRIBUTED  # law: every-turn-accounted

PLUS_NOTE = "a figure with + has turns beside it that the record did not measure: at least this much"
OUTSIDE_NOTE = ("usage a record holds outside every turn: in the token and cost sums, never counted as a turn, "
                "timed or measured for CPU, and attributed to no order")


def outside_count(count: int, status: str = '') -> str:
    """A numbered count of such entries, in words: '1 usage entry outside turns', '2 unassociated usage entries
    outside turns'."""
    return f"{count} {status + ' ' if status else ''}usage {'entry' if count == 1 else 'entries'} outside turns"


def _current_projection_stamp(record):
    from os import close
    from .harness import record_file
    from .record_location import resolve

    try:
        descriptor, info = record_file.open_record(resolve(Path(record)))
    except OSError:
        return None
    close(descriptor)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def table(ledger: Ledger, by: str) -> list[str]:
    from .ledger_reading import collect, render
    return render(collect(ledger, by=by))


def tools_table(ledger: Ledger) -> list[str]:
    from .ledger_reading import collect, render
    return render(collect(ledger, tools=True))


def pools_table(ledger: Ledger, ship: Ship | None = None) -> list[str]:
    from .ledger_reading import collect, render
    return render(collect(ledger, ship))


def projection_matches(usage, stamp):
    """Match the guarded projection's source to the accounting observation."""
    if stamp is None:
        return False
    dev, ino, size, mtime, ctime = usage.stamp
    return stamp[1][0] == (True, ino, size, mtime, dev, ctime)


def record_stamp(owned) -> tuple:
    """A record's accounting stamp: its reader's name and the record's file fingerprint, and anything else its reader
    names as deciding its reading (``stamp_extra``), such as whether a later launch exists that closes a turn the
    record's own launch left open. Without it a record accounted before that change would never be read again. Here,
    beside the ledger, so that no reader's identity changes."""
    from .harness.base import record_fingerprint
    stamp = (owned.name, record_fingerprint(owned.path))
    extra = getattr(owned.reader, 'stamp_extra', None)
    value = extra(owned.path) if callable(extra) else None
    return stamp if value is None else (*stamp, value)
