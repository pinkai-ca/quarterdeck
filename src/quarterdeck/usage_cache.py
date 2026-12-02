"""One complete real measurement per pool/window, plus its latest attempt verdict.

A failure changes freshness metadata, never pieces of the retained measurement.
Weekly accepted numeric readings also feed the bounded forecast history;
rejected numeric values are not stored.
"""

from dataclasses import astuple, dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import sqlite3

from .harness.limits import Usage, Window
from .harness.claude_sign_in import ExpiredAccess

from .quota import ACCESS_LOGIN_NEEDED, ACCESS_TOKEN_MISSING, ACCESS_WAITING_FOR_RENEWAL, reset_text

MAX_AGE = 3600  # the service's availability freshness bound
LAST_KNOWN = "LAST KNOWN"
MISSING = "window missing from latest usage read"
ABSENT_SPENT = "provider reports no such window in its latest complete reading; the spent reading stands until its reset"
READ_SKIPPED = "usage read skipped: "
RESET_PASSED = "retained reset has passed"


def skipped_access_read(error: str | None) -> str | None:
    """Recognize the three expired-access outcomes in retained rows and pool attempts."""
    # A pool attempt starts with the outcome, followed by any per-window diagnostics.
    reason = (error or "").partition("; ")[0].removeprefix(f"{MISSING}: ")
    if reason in (ACCESS_WAITING_FOR_RENEWAL, ACCESS_LOGIN_NEEDED, ACCESS_TOKEN_MISSING):
        return READ_SKIPPED + reason
    return None


def aware(value: object) -> bool:
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None


def parse(value: str | None) -> datetime | None:
    try:
        value = datetime.fromisoformat(value)
        return value if aware(value) else None
    except (TypeError, ValueError):
        return None


def invalid(used: object, reset: datetime | None, at: datetime | None) -> str | None:
    if type(used) not in (int, float) or not 0 <= used <= 1 or not math.isfinite(used):
        return "fraction unavailable, nonfinite or outside [0,1]"
    if not aware(reset):
        return "reset unavailable or invalid (timezone required)"
    if not aware(at):
        return "reading time unavailable or invalid"
    if reset <= at:
        return "reset is not after the reading time"
    return None


def warning_evidence(pool, window, used, resets_at, read_at, blocks, group) -> str | None:
    """Bind a provider's near-limit warning to its complete tuple; an older writer cannot leave a stale one.

    Stored in the column ``exhausted``, the name an earlier writer gave it when it read the same
    severity as a wall. It is warning evidence only: no wall is ever read from it.
    """
    if type(used) not in (int, float) or not isinstance(resets_at, str) or not isinstance(read_at, str):
        return None
    number = float(used)
    number = 0.0 if number == 0 else number  # SQLite REAL does not retain the sign of zero.
    identity = (pool, window, number, resets_at, read_at, bool(blocks), group)
    return "v1:" + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class Reading:
    pool: str
    window: str
    used: float | None
    resets_at: str | None
    read_at: str | None
    blocks: bool
    group: str | None
    bucket: str | None
    bucket_name: str | None
    attempted_at: str | None
    error: str | None
    warning: bool = False  # the provider marks it near or at its limit; never a wall

    @property
    def complete(self) -> bool:
        return invalid(self.used, parse(self.resets_at), parse(self.read_at)) is None

    def reason(self, now: datetime) -> str | None:
        if self.error:
            return self.error
        if not self.complete:
            return "no complete real reading available"
        if parse(self.resets_at) <= now:
            return RESET_PASSED
        if (now - parse(self.read_at)).total_seconds() >= MAX_AGE:
            return "reading is older than one hour"
        return None

    def current(self, now: datetime) -> bool:
        return self.reason(now) is None

    def display_reason(self, now: datetime) -> str | None:
        if skipped := skipped_access_read(self.error):
            if self.complete and parse(self.resets_at) <= now:
                return f"{RESET_PASSED} · {skipped}"
            return skipped
        return self.reason(now)

    @property
    def label(self) -> str:
        scope = f"{self.group} / " if self.group and self.group not in self.window else ""
        return f"{self.pool} {scope}{self.window}"

    @property
    def used_text(self) -> str:
        return f"{self.used:.0%} used"

    def describe(self, now: datetime | None = None, *, inspect_command: str | None = "qd ledger") -> str:
        now = now or datetime.now(timezone.utc)
        label = self.label
        reason = self.display_reason(now)
        next_step = f"; inspect with {inspect_command}" if reason and inspect_command else ""
        if not self.complete:
            return f"{label} usage unknown · {reason}{next_step}"
        age = max(0, int((now - parse(self.read_at)).total_seconds() // 60))
        reading = f"read {self.read_at} ({age}m ago)"
        if skipped_access_read(self.error) and parse(self.resets_at) <= now:
            return f"{label} usage unknown · {reason} · {reset_text(self.resets_at)} · last {reading}{next_step}"
        value = self.used_text + (f" ({self.bucket_name})" if self.bucket_name else "")
        stale = f" · {LAST_KNOWN} · {reason}" if reason else ""
        warning = " · provider warns it is near its limit" if self.warning else ""
        return f"{label} {value}{warning}{stale} · {reset_text(self.resets_at)} · {reading}{next_step}"


class UsageCache:
    def __init__(self, db: sqlite3.Connection, create: bool = True) -> None:
        self.db = db
        if not create:  # a reading opens the book read-only and migrates nothing
            return
        from .usage_forecast import SCHEMA
        db.execute(SCHEMA)
        # The windows the latest attempt proved absent by the provider's own report (Usage.absent), for the readers
        # that would otherwise name a declared headline window unknown. Rewritten whole by every attempt.
        db.execute("""CREATE TABLE IF NOT EXISTS usage_absent (
                   pool TEXT NOT NULL, window TEXT NOT NULL, read_at TEXT NOT NULL, attempted_at TEXT NOT NULL,
                   PRIMARY KEY (pool, window))""")
        db.execute("""CREATE TABLE IF NOT EXISTS usage_expired_access (
                   pool TEXT PRIMARY KEY, account TEXT NOT NULL, generation TEXT NOT NULL,
                   started TEXT NOT NULL, attempted TEXT NOT NULL, readings TEXT NOT NULL,
                   prior_errors TEXT NOT NULL)""")
        columns = {r[1] for r in db.execute("PRAGMA table_info(pools)")}
        for name in ("attempted_at", "error"):
            if name not in columns:
                db.execute(f"ALTER TABLE pools ADD COLUMN {name} TEXT")
        # Only attempt metadata is added; measurement tuples and identities stay intact.
        db.execute("UPDATE pools SET attempted_at=read_at WHERE attempted_at IS NULL")

    def rows(self, pool: str | None = None) -> list[Reading]:
        columns = {r[1] for r in self.db.execute("PRAGMA table_info(pools)")}
        warning = "exhausted" if "exhausted" in columns else "''"
        sql = (f"SELECT pool,window,used,resets_at,read_at,blocks,group_name,bucket,bucket_name,attempted_at,error,{warning} FROM pools"
               + (" WHERE pool=?" if pool is not None else "") + " ORDER BY pool,window")
        # A warning left by an older writer that no longer matches its measurement is simply no warning.
        return [Reading(*row[:5], bool(row[5]), *row[6:11], bool(row[11]) and row[11] == warning_evidence(*row[:7]))
                for row in self.db.execute(sql, (pool,) if pool is not None else ())]

    def record(self, pool: str, usage: Usage, attempted_at: datetime) -> str | None:
        previous = {r.window: r for r in self.rows(pool)}
        self._retain_expiry(pool, list(previous.values()), usage, attempted_at)
        grouped: dict[str, list[Window]] = {}
        for window in usage.windows:
            grouped.setdefault(window.name, []).append(window)
        errors = ([usage.error] if usage.error else []) + list(usage.diagnostics)
        accepted = []
        absent = self._proved_absent(usage, grouped, attempted_at)
        deferred = []  # retained windows the reading reports absent: judged once every reported window is accepted
        for name in sorted(set(previous) | set(grouped)):
            old, candidates = previous.get(name), grouped.get(name, [])
            new = candidates[0] if candidates else None
            if not candidates and name in absent:
                deferred.append(name)
                continue
            if not candidates:
                error = MISSING + (f": {usage.error}" if usage.error else "")
            elif len(candidates) != 1:
                error = "ambiguous duplicate bucket"
            else:
                error = new.error or invalid(new.used, new.resets_at, usage.read_at)
                if error and usage.error and not new.error:
                    error = usage.error
                if old and old.bucket is not None and new.bucket is not None and old.bucket != new.bucket:
                    error = "bucket identity changed; new reading could not be attributed to this window"
                if not error and old:
                    if parse(old.read_at) is not None and usage.read_at < parse(old.read_at):
                        error = "source observation older than retained reading"
                    elif old.error and parse(old.attempted_at) is not None and usage.read_at <= parse(old.attempted_at):
                        error = old.error  # recovery needs an observation newer than the failed attempt
                if not error and old and old.group is not None and new.group != old.group:
                    error = "group identity changed; new reading could not be attributed to this window"
            if error:
                errors.append(f"{name}: {error}")
                if old:
                    self.db.execute("UPDATE pools SET attempted_at=?,error=? WHERE pool=? AND window=?",
                                    (attempted_at.isoformat(), error, pool, name))
                else:
                    self.db.execute("INSERT INTO pools (pool,window,blocks,group_name,attempted_at,error) VALUES (?,?,?,?,?,?)",
                                    (pool, name, new.blocks, new.group, attempted_at.isoformat(), error))
                continue
            bucket = new.bucket if new.bucket is not None else (old.bucket if old else None)
            warning = warning_evidence(pool, name, new.used, new.resets_at.isoformat(),
                                       usage.read_at.isoformat(), new.blocks, new.group) if new.warning else ""
            self.db.execute("INSERT INTO pools (pool,window,used,resets_at,read_at,blocks,group_name,bucket,bucket_name,attempted_at,error,exhausted) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(pool,window) DO UPDATE SET "
                            "used=excluded.used,resets_at=excluded.resets_at,read_at=excluded.read_at,blocks=excluded.blocks,"
                            "group_name=excluded.group_name,bucket=excluded.bucket,bucket_name=excluded.bucket_name,"
                            "attempted_at=excluded.attempted_at,error=excluded.error,exhausted=excluded.exhausted",
                            (pool, name, new.used, new.resets_at.isoformat(), usage.read_at.isoformat(), new.blocks, new.group,
                             bucket, new.bucket_name, attempted_at.isoformat(), new.uncertainty, warning))
            if new.uncertainty:
                errors.append(f"{name}: {new.uncertainty}")
            from .usage_forecast import remember
            remember(self.db, pool, new, usage.read_at, bucket)
            accepted.append(new)
        # An absence counts only beside the acceptance of every window the same reading reports, each with its reset
        # still ahead at this attempt: a reading rejected for any of them (older than a retained one, failed, a changed
        # identity) proves nothing about the windows it leaves out, which then take the ordinary missing path.
        proved = (bool(absent) and len(accepted) == len(grouped) and {w.name for w in accepted} == set(grouped)
                  and not any(w.uncertainty for w in accepted) and all(w.resets_at > attempted_at for w in accepted))
        gone = set()
        for name in deferred:
            verdict = self._absence(previous[name], usage, attempted_at) if proved else None
            if verdict == 'retire':
                self.db.execute("DELETE FROM pools WHERE pool=? AND window=?", (pool, name))
                gone.add(name)
            elif verdict == 'spent':
                self.db.execute("UPDATE pools SET attempted_at=?,error=? WHERE pool=? AND window=?",
                                (attempted_at.isoformat(), ABSENT_SPENT, pool, name))
            else:
                errors.append(f"{name}: {MISSING}")
                self.db.execute("UPDATE pools SET attempted_at=?,error=? WHERE pool=? AND window=?",
                                (attempted_at.isoformat(), MISSING, pool, name))
        retired = self.reconcile(pool, previous, grouped, accepted, usage, attempted_at)
        self.db.execute("DELETE FROM usage_absent WHERE pool=?", (pool,))
        for name in sorted((absent - set(previous)) | gone) if proved else ():
            self.db.execute("INSERT INTO usage_absent VALUES (?,?,?,?)",
                            (pool, name, usage.read_at.isoformat(), attempted_at.isoformat()))
        errors = [error for error in errors if not any(error.startswith(name + ": ") for name in retired)]
        if not grouped and not errors:
            errors.append("usage windows unavailable")
        return "; ".join(dict.fromkeys(errors)) or None

    @staticmethod
    def _proved_absent(usage: Usage, grouped: dict, attempted_at: datetime) -> set[str]:
        """The windows a good, current reading proves absent by the provider's own report; none otherwise."""
        names = getattr(usage, 'absent', ())
        if (not names or usage.error or not grouped or not aware(usage.read_at) or not aware(attempted_at)
                or usage.read_at > attempted_at or (attempted_at - usage.read_at).total_seconds() >= MAX_AGE
                or any(len(found) != 1 or found[0].error for found in grouped.values())):
            return set()
        return set(names) - set(grouped)

    @staticmethod
    def _absence(old: Reading | None, usage: Usage, attempted_at: datetime) -> str | None:
        """What a proved absence does to a retained row. A row with no complete measurement (an older reader's
        placeholder, a failed read's) is retired. A complete measurement is retired only by a strictly newer
        observation, and one spent and not yet reset keeps its wall until its own reset ('spent'). None leaves the
        row to the ordinary missing-window path."""
        if old is None or not old.complete:
            return 'retire'
        observed = parse(old.read_at)
        if observed is None or usage.read_at <= observed:
            return None
        if (old.error and old.error != ABSENT_SPENT and parse(old.attempted_at) is not None
                and usage.read_at <= parse(old.attempted_at)):
            return None  # as for any recovery from a failed attempt: newer than that attempt
        if old.blocks and old.used >= 1.0 and parse(old.resets_at) > attempted_at:
            return 'spent'
        return 'retire'

    def absent(self, now: datetime) -> set[tuple[str, str]]:
        """(pool, window) whose absence a receipt proves now: written by the pool's latest attempt, from a reading
        less than an hour old (MAX_AGE, as for any current reading), for a window with no row of its own. A book an
        older writer kept has no such table and proves nothing."""
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='usage_absent'").fetchone() is None:
            return set()
        latest = {pool: parse(at) for pool, at in self.db.execute("SELECT pool,at FROM usage_reads")}
        rows = {(pool, window) for pool, window in self.db.execute("SELECT pool,window FROM pools")}
        found = set()
        for pool, window, read_at, attempted in self.db.execute(
                "SELECT pool,window,read_at,attempted_at FROM usage_absent"):
            observed = parse(read_at)
            if (latest.get(pool) is not None and parse(attempted) == latest[pool] and (pool, window) not in rows
                    and observed is not None and observed <= now and (now - observed).total_seconds() < MAX_AGE):
                found.add((pool, window))
        return found

    def _retain_expiry(self, pool, rows, usage, at):
        if (not isinstance(usage, ExpiredAccess) or usage.identity is None or usage.windows
                or usage.error != ACCESS_WAITING_FOR_RENEWAL or usage.called is not False
                or usage.retry_after is not None or usage.diagnostics):
            self.db.execute("DELETE FROM usage_expired_access WHERE pool=?", (pool,))
            return
        prior = self.expired_access(pool, usage.identity, rows, at)
        if prior is None:
            last = self._latest(pool)
            expected = "; ".join(f"{row.window}: {row.error}" for row in rows if row.error) or None
            # Only a complete prior attempt, or errors attributable to individual windows,
            # can establish the baseline. Global errors and diagnostics have unknown scope.
            previous_at = parse(last[0]) if last is not None else None
            if (last is not None and (last[1] != expected or previous_at is None or previous_at > at)
                    or rows and last is None):
                self.db.execute("DELETE FROM usage_expired_access WHERE pool=?", (pool,))
                return
            bad = [row.window for row in rows if (not row.current(at)
                   or parse(row.attempted_at) != previous_at or parse(row.read_at) > previous_at)]
            prior = at, bad
        started, bad = prior
        # This write and the error overwrite are in the same usage transaction.
        self.db.execute("INSERT OR REPLACE INTO usage_expired_access VALUES (?,?,?,?,?,?,?)",
                        (pool, *usage.identity, started.isoformat(), at.isoformat(),
                         self._measurements(rows), json.dumps(bad)))

    def _latest(self, pool):
        return self.db.execute("SELECT at,error FROM usage_reads WHERE pool=?", (pool,)).fetchone()

    @staticmethod
    def _measurements(rows):
        data = [values[:9] + values[11:] for values in map(astuple, rows)]
        return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()

    def expired_access(self, pool, identity, rows, now):
        """Recover pre-expiry evidence only while the exact failed read and its measurements stand."""
        saved = self.db.execute("SELECT started,attempted,readings,prior_errors FROM usage_expired_access "
                                "WHERE pool=? AND account=? AND generation=?", (pool, *identity)).fetchone()
        if saved is None:
            return None
        started, attempted = map(parse, saved[:2])
        error = f"{MISSING}: {ACCESS_WAITING_FOR_RENEWAL}"
        verdict = "; ".join([ACCESS_WAITING_FOR_RENEWAL, *(f"{row.window}: {error}" for row in rows)])
        last = self._latest(pool)
        if (started is None or attempted is None or not started <= attempted <= now
                or last is None or parse(last[0]) != attempted or last[1] != verdict
                or any(parse(row.attempted_at) != attempted or row.error != error for row in rows)
                or saved[2] != self._measurements(rows)):
            return None
        try:
            bad = json.loads(saved[3])
        except (TypeError, ValueError):
            return None
        names = {row.window for row in rows}
        if not isinstance(bad, list) or any(type(name) is not str or name not in names for name in bad):
            return None
        return started, bad


    def reconcile(self, pool, previous, grouped, accepted, usage, attempted_at) -> set[str]:
        """Retire one obsolete identity only on unique, newer same-group/cap/reset evidence."""
        candidates = {}
        if (usage.error or not aware(usage.read_at) or not aware(attempted_at)
                or (attempted_at - usage.read_at).total_seconds() >= MAX_AGE):
            return set()
        for new in accepted:
            if new.uncertainty:
                continue
            for name, tolerance in new.replaces:
                old = previous.get(name)
                if (old is None or name in grouped or not old.complete or old.group is None
                        or old.group != new.group or old.bucket != new.bucket or old.blocks != new.blocks
                        or usage.read_at <= parse(old.read_at)
                        or (parse(old.attempted_at) is not None and usage.read_at <= parse(old.attempted_at))
                        or type(tolerance) not in (int, float) or not math.isfinite(tolerance) or tolerance < 0
                        or abs((new.resets_at - parse(old.resets_at)).total_seconds()) > tolerance):
                    continue
                candidates.setdefault(name, set()).add(new.name)
        retired = set()
        for name, names in candidates.items():
            if len(names) != 1:
                continue
            old = previous[name]
            deleted = self.db.execute("DELETE FROM pools WHERE pool=? AND window=? AND group_name IS ? AND bucket IS ? "
                                      "AND resets_at IS ? AND read_at IS ? AND used IS ? AND blocks=?",
                                      (pool, name, old.group, old.bucket, old.resets_at, old.read_at, old.used, old.blocks))
            if deleted.rowcount == 1:
                retired.add(name)
        return retired
