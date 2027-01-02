"""The Service: the ship's one long-running process, not a seat.

Started by ``qd up`` and owned by whoever ran it, it renders inboxes, delivers messages
through the doors, writes attempts, answers requests (controls, stops, resends), starts
workers fresh after their orders, re-briefs seats when the orders change, and writes the
heartbeat the status line reads. Every tick is one pass; nothing waits on a clock longer
than the tick (law: events-not-clocks).
"""

from __future__ import annotations

import contextlib
import errno
import json
import hashlib
import os
import signal
import sqlite3
import sys
import time
import traceback
import threading
from collections import OrderedDict
from copy import deepcopy
from contextlib import ExitStack, contextmanager
from typing import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import cached_property
from pathlib import Path
from types import SimpleNamespace

from . import post_notices, trusted_files
from . import harness as harnesses
from . import file_watch, service_status, service_timing, service_wait
from . import shutdown, lifecycle, resting_failover, signed_out, selection_outcome
from .harness import admission_keys, held_reading, json_record
from . import pending as pending_delivery, delivery_record
from . import accounting_health, credential, delivery_wait, durable, idle, install, machine, move_hold, post, post_dir, presentation, quota, record_owner, recovery, servicectl, ship as shipmod, ship_locks, standing
from .door import CONFIRM_SECONDS, PROVIDER_WAIT_ALARM, TURN_FAILURE_HOLD, Door
from .harness.base import record_fingerprint
from .harness.record_presence import source_present
from .harness.capabilities import provider_wait_reader, validate_effort, validate_mode
from . import ledger
from .ledger import Ledger
from .provenance import UNKNOWN
from .post import Attempts, Store
from .seat import BUSY_HELD, SEAT_HOLDS, BusyHeld, DeskBusy, Seat, SelectionChanging, SelectionError, TransitionBusy, UnresolvedSeat, launch_pool_refusal, seats
from .servicectl import (  # noqa: F401  (the process control, reachable as service.* too)
    acquire_lock, alive, heartbeat_path, locked, read_heartbeat, remove_heartbeat, request, request_counted, stale,
    start, stop, write_heartbeat,
)
from .ship import Ship, ShipError
from .tmux import Tmux, TmuxError, ship_sessions

TYPING_QUIET = 30  # seconds since a client's last key or mouse input before its session may be switched
STATUS_INTERVAL = 0.7  # cheap change checks; deadlines start after the check/collection finishes
FULL_STATUS_INTERVAL = 5.0  # space out metadata-triggered readings; post traffic refreshes at once
ACCOUNT_RETRY = 60.0  # unchanged transient source failures, never provider pacing
RELAUNCH_RETRY = 30.0  # transient automatic lifecycle failures, per seat and decision
LIMIT_REFUSED = 'limit-refused'  # a wall move's allowance past an open turn (Service._wall_move_reading)
CLOSED_HISTORY = 'closed-history'  # its allowance past the ended launch's queue history, each hold proved
BACKGROUND_NOTICES = 'background-notices'  # a person's: past background-notice items, by place and proof (fixed counts)
SCRATCH_REPORT_INTERVAL = 60 * 60
REQUEST_BUSY = 'its post is busy for the moment, so nothing was ended; the request waits for the next pass'
SELF_REPLY = 'its own report or answer to itself; filed in its thread, not typed'
UNREAD_FRAME = '\x00no frame read\x00'  # a withholding's remembered frame when none could be read: no screen's text


@dataclass(frozen=True)
class HeldOn:
    """A withholding remembered by the named hold it was decided on (door.Delivery.hold), not by a frame."""
    hold: str


# The one named hold: a turn failure recorded after the door's first reading (door.py, turn_failure.obstruction). It can
# clear with the screen unchanged, and a redraw does not clear it, so its retry reads the hold itself, never the screen.
TURN_FAILURE_WITHHELD = HeldOn(TURN_FAILURE_HOLD)

# The holder kind (post.holder) of each duty whose post admissions a long hold names; any other duty is 'other', and
# a fresh start inside a duty names its own (Service.relaunch, handoff_refresh.act).
# The drains between duties name their own (drain_drops, drain_deliveries) wherever they are entered; anything else a
# drain checkpoint runs is 'other', never the duty it interrupts.
# Lines that are no work of the pass: logging them leaves pass_had_work as it was, so the service's pacing (_rest) and
# its idle retirement (retire_post) read the same pass either way. The delivery wait lines are diagnostics only.
QUIET_EVENTS = ('post-retired', 'service-timing', 'delivery-wait', 'delivery-wait-end', 'delivery-wait-journal',
                'delivery-wait-bound', 'delivery-wait-error')
ADMISSION_HOLDERS = {'deliveries': 'delivery', 'inboxes': 'inbox render', 'model_differences': 'model mismatch',
                     'compactions': 'compaction', 'file_drops': 'qd post', 'fresh_handoffs': 'fresh start',
                     'fresh_after_order': 'fresh start', 'requested_starts': 'fresh start'}
MAIL_CHECK_SECONDS = 0.25  # cooperative, only between independent seats
QUICK_REQUEST_SECONDS = 0.02
QUICK_REQUEST_OPERATIONS = 128


@dataclass(frozen=True)
class RelaunchRetry:
    inputs: tuple
    after: float
    down: bool


class FreshMoveHeld(ShipError):
    """The shared handoff stopped before attempting a fresh start."""


class FreshMoveFailed(ShipError):
    """The shared handoff could not confirm that the fresh start succeeded."""


def empty_record(fingerprint: tuple) -> bool:
    """A record present and empty, with no write-ahead log: it holds no turn, whatever program wrote it."""
    record, wal = fingerprint
    return record[0] and record[2] == 0 and not wal[0]


def settlement_of(stamp: tuple, reason: str | None) -> str:
    """What settles a record of unknown reader: its bytes on disk and why its reader is unknown.

    A changed record, or a reader named for it (its stamp's reader name), is a new attempt; the
    rest of the seat's registry and its launch prices cannot change what an unreadable record gives.
    """
    return "v1:" + hashlib.sha256(json.dumps([stamp, reason], default=str).encode()).hexdigest()

# Door alarms only a person can clear: a sign-in (every adapter names that dialog "login"),
# or a delivery whose paste or submit outcome is uncertain (the pending journal's own reasons).
# This reason category does not determine routing: crew alarms go to systems
# first, with the desk's escalation owned by the durable alarm reading.
PERSON_ONLY = (
    "login",
    "human wake",
    "inbox watch",
)


def person_only(reason: str) -> bool:
    from .harness.types import AUTHENTICATION
    return reason.startswith((*PERSON_ONLY, AUTHENTICATION)) or pending_delivery.uncertain_delivery(reason)
BLIND_INTERVAL = 60.0  # how often the blind attempts are read against the records
OWN_TURN_RULE = object()  # handoff_fresh does not decide: the asking turn's own rule does
NOTICE_NOT_READ = object()  # notice_rest: the last turn is no completed notice, so the ordinary path decides
# A person's seat's own fresh start, asked with no counted handoff, is decided at its first handling at or past this
# many seconds after the request was filed (its created_at, written once): acted on before it, refused after it, and
# never applied later. Each look reads the seat's record (10 to 20 s for a long one), and a request deferred without
# end was weighed at every pause: drain_requests then took 40 to 60 s of each minute, and 0.06 s once it was cancelled.
OWN_FRESH_SECONDS = 90.0
QUEUE_REFUSAL = "refused: the seat's queue cannot be read; nothing was applied"  # unknown or positively queued input
OWN_FRESH_WAITED = ('refused: {seat} did not come to rest within {bound:g} s of its own fresh start request: {reason}; '
                    'nothing was applied')
OWN_FRESH_LATE = ('refused: {seat} came to rest only after {bound:g} s of its own fresh start request; '
                  'nothing was applied')
TELL_HELD_AFTER = 60.0  # seconds one tool-state hold of a waiting relaunch stands before its seat is told; when to tell, never proof


def ship_file_stamp(ship) -> tuple | None:
    """The ship file's identity and change times, or None where it is not on disk."""
    try:
        info = ship.file.stat()
    except (OSError, AttributeError):
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def watch_cause(error: BaseException) -> str:
    """A failure's kind and a stable reason, never its message: a token or a path's secret part could be in it."""
    if isinstance(error, OSError) and error.errno in errno.errorcode:
        return f"{type(error).__name__} {errno.errorcode[error.errno]}"
    return type(error).__name__


# What a held live change promises, and no more: no resumed effect of a launch flag has been measured.
LIVE_DEFERRED = 'the next launch receives it, and a resumed conversation may keep its own'


def _unreserved_door(seat: Seat) -> Door:
    """A batch check has no final envelope. Leave the first composer to Door.deliver
    once the resend and any standing-orders head have been included in the reservation."""
    door = Door(seat)
    door.read_first_composer = False
    return door


class Service:
    def __init__(self, ship: Ship, tmux: Tmux):
        self.ship, self.tmux = ship, tmux
        self.ship_stamp = None  # the ship file's identity as this pass's load read it; None: not loaded by a pass
        self.runtime = ship.runtime
        self.store_inventory = False  # run() keeps the service's own store inventory; a constructed service does not
        self.store = self.new_store()
        from .fleet_post import ExportWorklist
        self.fleet_exports = ExportWorklist()
        self.inbox_certificate = None  # a new service always renders its first inbox pass
        self.attempts = Attempts(self.runtime)
        from . import follow_geometry
        self.follow_windows = (follow_geometry.ServiceWindows(self.runtime)
                               if follow_geometry.disposable(ship, tmux) else None)
        self.drop_filer = post.FilingSlice()
        self.filed_recipients = {}  # insertion order, one hint per recipient, never delivery authority
        self.batch_tried = {}  # IDs already visited in an interrupted automatic sweep, never saved messages
        self.delivery_ready = False
        self.quick_request_scan = None
        self.quick_request_retry = None
        self.stale_claims_pending = True
        self.log_path = self.runtime / "log" / "service.jsonl"
        # (message, seat) -> what its withholding waits on: the screen it was withheld on, or a named hold (HeldOn)
        self.withheld: dict[tuple[str, str], str | HeldOn] = {}
        self.told: dict[str, str | None] = {}  # seat -> the obstruction the desk was last told of
        self.wake_errors: set[tuple[str, str]] = set()  # safe seat/reason log deduplication only
        self.status_framework = presentation.framework_stamp()
        self.brief_stamp = self._brief_stamp()
        copy = install.installed(self.runtime) if install.running_from(self.runtime / 'venv' / 'bin') else None
        expected = {key: copy.get(key) for key in ('commit', 'instance', 'package_digest')} if copy else None
        self.copy_identity = install.LOADED_COPY if install.LOADED_COPY == expected else None
        self.framework_commit = (self.copy_identity['commit'] if self.copy_identity is not None
                                 else copy['commit'] if copy else None)
        self.copy_start_token = os.environ.pop('QD_COPY_START', None)
        self.ledger = Ledger(self.runtime / "ledger.sqlite", usage_outcome=self._usage_commit_outcome,
                             sources_changed=self.source_status_changed)
        self.admission_identity = admission_keys.snapshot(self.ship)
        reader_keys = admission_keys.attributions(self.admission_identity)
        self.accounting_epoch = reader_keys if all(reader_keys.values()) else None
        self.ledger.begin_catchup(self.accounting_epoch)
        self.meters: dict[str, machine.Meter] = {}
        self.usage_read: dict[str, float] = {}
        self.usage_hold: dict[str, float] = {}  # a refused pool's Retry-After, by the monotonic clock
        self.usage_logged: dict[str, str] = {}  # each pool's last logged usage failure
        self.read_marks: dict[Path, tuple] = {}  # record -> the fingerprint it was last read at
        # record -> when its mark, made inside a reader's time-bound unknown, is read again though its bytes stand still
        self.read_holds: dict[Path, held_reading.Hold] = {}
        self.account_errors: dict[Path, tuple] = {}  # evidence, error, next transient read time
        self.accounting_health = accounting_health.Health()  # a new process starts unchecked
        self.usage_accounting_health = accounting_health.Health()
        self.accounting_health_error = None
        self.accounting_health_due = 0.0
        self.heartbeat_lock = threading.Lock()
        self.credential_watch: tuple[list, list[Path]] = ([], [])  # (seats, linked names), from the last pass
        self.working: dict[str, bool] = {}  # seat -> whether its record last showed a turn open
        self.work_marks: dict[str, tuple] = {}  # seat -> (record, fingerprint) its working state was read at
        self.blind_checked = -BLIND_INTERVAL  # when the blind attempts were last read against the records
        self.loaded_attempts: list | None = None  # the attempts reconcile loaded this pass; the look reads these
        self.next_status = 0.0
        self.status_checked: float | None = None
        self.status_inputs = None
        self.status_facts = service_status.QuietFacts()
        self.status_refresh = 0.0
        self.status_full_after = 0.0  # a non-post change waits until then for its reading
        self.status_kept = None  # the last full collection, which a post refresh reuses (watch.Collection)
        self.status_request = ('full', frozenset())  # full or a partial refresh
        self.status_done = None  # which mode actually published
        self.status_sample = None  # measurement for the current scheduled request
        from .structure_outcome import Passes
        self.structure_passes = Passes()
        self.earlier_installer: tuple[int, str] | None = None  # an earlier-code installer that started this service
        self.legacy_lock: int | None = None  # the earlier service lock, held for that installer until it exits

    def new_store(self) -> Store:
        """The service's own store, wherever it is made or replaced (service_inbox.refresh): from run() on, one that
        keeps its proved inventory across filings and drains (post._Inventory)."""
        store = Store(self.runtime, inventory=bool(getattr(self, 'store_inventory', False)))
        # The same outage can span many delivery passes and replacement stores.
        store._delivery_watch_failures = self.__dict__.setdefault('delivery_watch_failures', set())
        return store

    def replace_store(self) -> None:
        """A new store from the factory; the replaced one's watch is closed."""
        old, self.store = getattr(self, 'store', None), self.new_store()
        close = getattr(old, 'close', None)
        if close is not None and old is not self.store:
            close()

    def run(self) -> None:
        self.shutdown_complete = self.exit_after_refusal = False
        self.stop_journals = None
        self.shutdown_refusal = None  # the first term that kept the direct exit, by its fixed word (shutdown)
        from . import disposable_lease, pool_fence
        pool_fence.require(self.ship, "service start")  # a disposable ship's pools are its staged ones, or nothing runs
        disposable_lease.admit(self.ship, "service start")  # and its lifetime timer runs, within its life
        self.lock = acquire_lock(self.runtime)  # one service per ship, for its whole life
        from . import install
        if install.EARLIER_INSTALLER is not None:
            # Started by an installer of the earlier code, which sees a service only at the lock's earlier place.
            self.earlier_installer = install.EARLIER_INSTALLER
            self.legacy_lock = servicectl.hold_legacy(self.runtime)
        servicectl.acknowledge(self.runtime, self.copy_identity, self.copy_start_token)
        self.log("start", pid=os.getpid())
        self.store_inventory = True
        self.replace_store()
        self.clean_server_environment()
        self.move_seat_files()
        (self.runtime / SEAT_HOLDS).unlink(missing_ok=True)  # an earlier service's holds are its own; this one observes anew
        self.first_beat()
        from .shutdown import Stop
        beat_stop = threading.Event()
        def keep_heartbeat():
            while not beat_stop.wait(2.0):
                try:
                    with self.heartbeat_lock:
                        self.beat()
                except OSError:
                    pass  # the main step reports storage failures through its usual path
        beat = threading.Thread(target=keep_heartbeat, name='service-heartbeat', daemon=True)
        beat.start()
        writer_watch = threading.Thread(target=accounting_health.WriteWatch().run, args=(self, beat_stop),
                                        name='service-ledger-watch', daemon=True)
        writer_watch.start()
        self.seed_credential_watch()  # before the watch starts: a renewal during the long first pass is seen at once
        watch = threading.Thread(target=self.watch_credentials, args=(beat_stop,), name='service-credentials', daemon=True)
        watch.start()
        from . import jail_end, write_bound  # noqa: F401  (jail_end registers its hold with relaunch_intent)
        bound = write_bound.Alarm(self).start()  # its own thread and period: a hung pass never delays it
        from . import local_engines
        # Its own cadence, off this pass. A ship that declares no local engine is not probed.
        engines = local_engines.Watch(self).start()
        from . import inotify_pressure
        self.inotify_monitor = inotify_pressure.Monitor()
        arrivals = service_wait.Arrivals(self.runtime)
        arrival_status = file_watch.Publication(self.runtime, file_watch.SERVICE)
        watch_status = getattr(arrivals, 'status', None)
        coverage = getattr(arrivals, 'coverage', None)
        if coverage is not None:
            arrivals.pace()
        from .status_worker import Reader
        # A standalone ship always has an explicit socket. An embedded, in-memory transport cannot
        # be reconstructed in another interpreter and must retain its own synchronous publisher.
        self.status_reader = Reader() if getattr(getattr(self, 'tmux', None), 'socket', None) else None
        stop = Stop(self.runtime, self.lock)
        self.stop = stop  # its stop's identity, for the declined exit's row (exit_refused)
        if (observe := getattr(stop, 'observe', None)) is not None:
            observe(getattr(self, 'log_path', None))  # its stop's rows go to this log, by a writer of their own
        try:
            from .harness.service_scans import background_scans
            with (self.status_readings.inventory.job(), stop.installed(),
                  background_scans(lambda: service_wait.defer(self))):
                self.claim_service_start = None
                try:
                    info = servicectl.lock_path(self.runtime).lstat()
                    owner = shutdown.owner(self.runtime, os.getpid())
                    if (owner is not None and owner['start'] == servicectl.process_start(os.getpid())
                            and (owner['device'], owner['inode']) == (info.st_dev, info.st_ino)):
                        self.claim_service_start = dict(ctime_ns=info.st_ctime_ns, device=info.st_dev)
                except OSError:
                    pass  # no published start: legacy claims stay held; the service loop still runs
                self.settle_stale_claims()
                while True:
                    covered = coverage() if coverage is not None else None
                    started = time.monotonic()
                    self.rest = service_wait.Rest()
                    self.loop_stamp('pass')
                    self.tick()
                    self.loop_stamp('drain_accounting')
                    with self.timings().measure('drain_accounting'):
                        self.drain_accounting()
                    self.loop_stamp('arrivals')
                    follow_windows = self.__dict__.get('follow_windows')
                    if follow_windows is not None:
                        arrivals.refresh(self.ship.seats, extra=(follow_windows.directory,))
                    else:
                        arrivals.refresh(self.ship.seats)
                    self._rest(arrivals, started, covered)
                    if watch_status is not None:
                        arrival_status.update(watch_status())
                    self.timings().publish(self.log)
        finally:
            sample = getattr(self, 'service_sample', None)
            sample_closed = sample is None or sample.close()
            store_closed = True
            try:
                getattr(self.store, 'close', lambda: None)()
            except Exception:  # its watch's descriptor alone; the shutdown goes on, without the direct exit
                store_closed = False
            try:
                status_closed = self.status_reader is None or self.status_reader.close()
                arrival_status.clear()
                arrivals.close()
                beat_stop.set()
                beat.join(timeout=0.2)
                writer_watch.join(timeout=0.2)
                watch.join(timeout=0.2)
                bound.close()
                engines.close()
                driver = getattr(self, 'account_driver', None)
                # The stop waits for the killed planner's exit within its one bound (accounting_slices.STOP_REAP).
                accounting_closed = driver is None or driver.close(stopping=True) is True
                from . import usage_poll
                polls_closed = usage_poll.close(self)
            finally:
                ledger_close_ms, ledger_closed = self._close_writable_ledger()
            if (unwound := getattr(stop, 'unwound', None)) is not None:
                ordinary = unwound(ledger_close_ms=ledger_close_ms)
                drained = getattr(stop, 'observations_closed', False) is True
                self.stop_journals = shutdown.probe_journals(self.runtime)
                # Name the first failure in shutdown.INCOMPLETE_WORDS order, keeping every independent veto.
                terms = (('not-received', getattr(stop, 'stop_ns', None) is not None),
                         ('deferred', not getattr(stop, 'deferral_outstanding',
                                                  getattr(stop, 'stop_deferred', False))),
                         ('observations', drained), ('accounting', bool(accounting_closed)),
                         ('ledger', bool(ledger_closed)), ('status-reader', bool(status_closed)),
                         ('sample', bool(sample_closed)), ('store', store_closed), ('usage-poll', bool(polls_closed)),
                         ('journals', self.stop_journals.clear))
                failures = [word for word, holds in terms if not holds]
                self.shutdown_refusal = failures[0] if failures else None
                self.shutdown_complete = not failures and ordinary is True
                # A deferral can mask *any* later failure, including a lost observation or an unreadable claim.
                self.exit_after_refusal = (
                    bool(failures) and set(failures) <= {'deferred', 'journals'} and self.stop_journals.known
                    and not stop.delivering and not stop.relaunching
                    and (ordinary is True or stop.known_deferral))
            # The borrowed lock is still self.lock. The second starts here, not at the kernel's release.
            try:
                from . import stop_trace
                stop_trace.arm_stopping(
                    self.runtime, getattr(stop, 'owner', None),
                    stopping=getattr(self, 'arm_stop_trace', False) is True,
                    received=getattr(stop, 'stop_ns', None) is not None)
            except Exception:
                pass

    def release_locks(self) -> None:
        """The direct exit's literal last acts (shutdown.exit_after_callbacks), after every check: the earlier place's
        lock, then the service lock, each closed once. A close that raises is never tried again, and the exit declines:
        the legacy descriptor is forgotten before its close, and the lock's own close marks its descriptor closed
        before the system call, so nothing closes either a second time. A legacy close that raises leaves the service
        lock untouched and held."""
        legacy, self.legacy_lock = getattr(self, 'legacy_lock', None), None
        if legacy is not None:
            os.close(legacy)
        lock, self.lock = self.lock, None
        if lock is not None:
            lock.close()

    def exit_refused(self, gate) -> bool:
        """A received stop whose direct exit was declined: its one row, naming GATE (shutdown.log_refused). Nothing
        for a service that received no stop."""
        received = getattr(self, 'stop', None)
        if received is None or getattr(received, 'stop_ns', None) is None:
            return False
        return shutdown.log_refused(self.runtime, getattr(received, 'pid', os.getpid()),
                                    (getattr(received, 'owner', None) or {}).get('start'), received.stop_ns, gate,
                                    getattr(self, 'stop_journals', None), getattr(received, 'deferrals', ()))

    def _rest(self, arrivals, started, covered):
        """One absolute rest. Only the status reader can run without ending it."""
        tick = time.monotonic() + self.ship.tick
        paced = covered is not None and covered == arrivals.coverage()
        rest = self.rest
        driver = getattr(self, 'account_driver', None)
        if (getattr(self, 'pass_had_work', True)
                or getattr(getattr(self, 'status_reader', None), 'job', None) is not None
                or getattr(self, 'filed_recipients', None)
                or getattr(self, 'quick_request_scan', None) is not None
                or getattr(self, 'quick_deferred_acts', None)
                or getattr(self, 'stale_claims_pending', False)
                or getattr(getattr(self, 'drop_filer', None), 'steps', None) is not None
                or driver is not None and (driver.active is not False or driver.events or driver.retry_seats)):
            rest.pending = True
        if not paced:
            self.loop_stamp('rest')
            with self.timings().measure('sleep'):
                arrivals.wait(max(0, min(self.ship.tick, rest.deadline - time.monotonic())))
            return
        target = max(tick, started + service_wait.PACE)
        while True:
            # Unknown coverage and pending work keep the original tick. A known
            # earlier duty still wins, even if the pass is using the tick.
            quiet = paced and not rest.pending and not self.pass_had_work
            end = min(target if quiet else tick, rest.deadline)
            now = time.monotonic()
            self.loop_stamp('rest')
            if now >= end:
                return
            status_at = self.next_status
            wait_until = min(end, status_at)
            with self.timings().measure('sleep'):
                seconds = max(0, wait_until - time.monotonic())
                arrived = (arrivals.wait(seconds, paced=True) if quiet
                           else arrivals.wait(seconds))
            if arrived:
                return
            if arrivals.coverage() != covered:
                return
            now = time.monotonic()
            if now >= min(end, rest.deadline):
                return
            if now >= status_at:
                self.loop_stamp('status')
                self.status_due()
                if quiet and (rest.pending or self.pass_had_work):
                    return  # the status reading discovered work for its ordinary owner

    def _close_writable_ledger(self) -> tuple[int, bool]:
        started = time.monotonic_ns()
        failure = None
        try:
            self.ledger.close()
        except Exception as error:
            failure = type(error).__name__
        elapsed = (time.monotonic_ns() - started) // 10**6
        if failure is not None:
            with contextlib.suppress(Exception):
                self.log('error', step='ledger_close', error=failure)
        return elapsed, failure is None

    def rebind(self) -> None:
        """A service that found its ship on tmux's default server follows it to its own once it has moved.

        The move is a ``qd down`` and a ``qd up``; a service left running across it would otherwise keep
        reading a server that no longer holds the ship. A binding to the old server, inherited from a seat
        launched before the move, is obsolete then and is dropped from this process."""
        if not getattr(getattr(self, "tmux", None), "legacy", False):
            return
        try:
            if ship_sessions(self.tmux, self.ship):
                return
            if os.environ.get("QD_TMUX_SOCKET") == self.tmux.socket:
                os.environ.pop("QD_TMUX_SOCKET")
            found = Tmux.for_ship(self.ship)
        except TmuxError as error:
            self.log("error", step="tmux", error=str(error))
            return
        if found.socket != self.tmux.socket:
            self.log("tmux", socket=found.socket, was=self.tmux.socket)
            self.tmux = found

    def release_earlier_installer(self) -> None:
        """Once the earlier-code installer that started this service has exited, its lock's earlier place goes."""
        if getattr(self, 'legacy_lock', None) is None:
            return
        pid, start = self.earlier_installer
        try:
            if servicectl.process_start(pid) == start:
                return
            servicectl.release_legacy(self.runtime, self.legacy_lock)
        except Exception as error:  # outside the steps' guard: a failure here must not stop the service
            self.log("error", step="release_earlier_installer", error="earlier-installer release failed",
                     kind=type(error).__name__, detail=str(error))
            return  # the lock is still held; the next pass tries again
        self.legacy_lock = None
        self.log("earlier-installer-done", pid=pid)

    def timings(self):
        if getattr(self, 'service_timings', None) is None:
            exports = getattr(self, 'fleet_exports', None)
            self.service_timings = service_timing.Timings(changes=lambda: self.ledger.db.total_changes,
                                                          export_counts=getattr(exports, 'counts', None))
        return self.service_timings

    def tick(self) -> None:
        with self.status_readings.inventory.job(), self.timings().measure('pass'):
            self._tick()
        if (sample := getattr(self, 'service_sample', None)) is not None:
            if sample.thread.is_alive():
                sample.pass_finished()
            else:
                self.last_sample_end = sample.finished
                self.service_sample = None
        self.timings().publish(self.log)

    def _tick(self) -> None:
        """One pass: the ship file read afresh, then every duty, each failing alone."""
        from . import post_retirement
        self.pass_had_work = False
        self.retirement_inputs = post_retirement.activity_stamp(getattr(self, 'runtime', None))
        self.release_earlier_installer()
        try:
            stamp = ship_file_stamp(self.ship)  # before the read: a write during it reads as a change later
            self.ship = shipmod.load(self.ship.folder)  # law: ship-file
            self.ship_stamp = stamp
        except ShipError as error:
            self.log("error", step="load", error=str(error))
        from . import pool_fence
        if refused := pool_fence.refusals(self.ship):
            service_wait.defer(self)
            # A disposable ship whose declaration no longer names its staged pools does nothing of a pass:
            # no reseed, usage read, launch or delivery falls back to ordinary behavior.
            if getattr(self, 'fence_logged', None) != refused:
                self.fence_logged = refused
                self.log("error", step="pool-fence", error="; ".join(refused))
            return
        self.fence_logged = None
        from . import disposable_lease
        try:
            disposable_lease.require_armed(self.ship, "service pass")
        except ShipError as error:
            service_wait.defer(self)
            # A throwaway past its life does nothing of a pass; its timer ends this service.
            if getattr(self, 'lease_logged', None) != str(error):
                self.lease_logged = str(error)
                self.log("error", step="lifetime", error=str(error))
            return
        self.lease_logged = None
        admission = admission_keys.snapshot(self.ship)
        if admission != getattr(self, 'admission_identity', None):
            self.admission_identity = admission
            keys = admission_keys.attributions(admission)
            self.accounting_epoch = keys if all(keys.values()) else None
            self.ledger.begin_catchup(self.accounting_epoch)
        self.rebind()
        self.structure_passes.begin()
        self._accounting_tick = True
        try:
            with self._track_usage_pass():
                filed = (self.ship.runtime, self.__dict__.setdefault('filed_recipients', {}))
                with post.service_pass(filed=filed):  # one busy seat costs a pass at most PASS_WAIT
                    self._tick_steps()
        finally:
            self._accounting_tick = False
            self.loop_stamp('pass_end')
            self.structure_passes.finish()
            self.log_parse_cache()
            self.observe_store_watch()
        if getattr(self.ship, 'release_sources', ()) or getattr(self.ship, 'release_qualification', None):
            self.loop_stamp('program_releases')
            try:
                self.stage_program_releases()
            except Exception as error:
                self.log('error', step='program_releases', error=watch_cause(error))
        self.observe_tended_copies()

    def observe_tended_copies(self, *, clock=time.monotonic) -> None:
        """Each tended ship's copy against this ship's own, every tended_copies.PERIOD (the behind hour)."""
        from . import fleet, tended_copies

        ship, runtime = self.__dict__.get('ship'), self.__dict__.get('runtime')
        if ship is None or runtime is None:
            return  # a partial service built for one step's test tends nothing
        at = clock()
        last = self.__dict__.get('tended_copies_at')
        if last is not None and at - last < tended_copies.PERIOD:
            return
        self.tended_copies_at = at
        try:
            peers = fleet.tended_ships(ship)
            if peers or tended_copies.read(runtime):
                self.loop_stamp('tended_copies')
                from .install import source_repo
                try:
                    repo = source_repo(ship)
                except ShipError:
                    repo = None  # every new pair reads unproved until a checkout can be found
                tended_copies.update(ship, peers, repo=repo)
        except Exception as error:
            self.log('error', step='tended_copies', error=watch_cause(error))

    def stage_program_releases(self) -> None:
        from .harness import claude_release, opencode_release

        if getattr(self, 'release_schedule', None) is None:
            self.release_schedule = claude_release.Schedule()
        if getattr(self, 'opencode_release_schedule', None) is None:
            self.opencode_release_schedule = opencode_release.Schedule()
        if getattr(self, 'codex_release_schedule', None) is None:
            from .harness import codex_release

            self.codex_release_schedule = codex_release.Schedule()
        self.release_schedule.tick(self.ship)
        self.opencode_release_schedule.tick(self.ship)
        self.codex_release_schedule.tick(self.ship)  # its background batch discovers, verifies and qualifies
        if getattr(self.ship, 'release_qualification', None):
            from .harness.claude_qualification import Schedule as QualificationSchedule

            if getattr(self, 'qualification_schedule', None) is None:
                self.qualification_schedule = QualificationSchedule()
            self.qualification_schedule.tick(self.ship)

    STORE_WATCH_NOTICE = 'store-watch.json'

    def observe_store_watch(self) -> None:
        """Whether the service's own store inventory can watch its directory: when it cannot, said once in the log
        and kept in the status Systems reads while it lasts (operational_notices); its recovery said once, and the
        notice removed. A store that has not yet tried a watch changes nothing. Best effort: nothing here stops a
        pass."""
        from . import operational_notices
        inventory = getattr(getattr(self, 'store', None), '_inventory', None)
        if inventory is None or not inventory.tried:
            return
        cause, before = inventory.unavailable, getattr(self, 'store_watch_unavailable', None)
        try:
            if cause is not None:
                if before is None:
                    self.log('store-watch-unsupported', cause=cause)
                operational_notices.publish(self.runtime, Service.STORE_WATCH_NOTICE,
                                            f'post store watch unsupported: {cause}; reading in full')
            elif before is not None:
                self.log('store-watch-recovered')
                operational_notices.remove(self.runtime, Service.STORE_WATCH_NOTICE)
        except (OSError, ValueError) as error:
            self.log('error', step='store-watch', error=type(error).__name__)
        self.store_watch_unavailable = cause

    def log_parse_cache(self) -> None:
        """The record cache's size, read once a pass, so its bound is seen live (harness/json_record). It is written
        with the minute's service-timing line, not a line of its own: an idle pass writes nothing to the log."""
        records, held = json_record.cache_size()
        self.timings().cache_reading(records, held)

    @resting_failover.reading_pass()
    @admission_keys.proof_pass()
    def _tick_steps(self):
        # Operational duties keep their order and never wait behind the slice. Every stretch of the loop is stamped
        # under its own name: the drain and the status work between duties too, so neither reads as the duty before.
        self.delivery_ready = False  # recover the prior pass's journals before opening a new attempt
        self.loop_stamp('drain')
        self._drain_between_duties()
        follow_windows = (self.update_follow_windows,) if self.__dict__.get('follow_windows') is not None else ()
        monitor = self.__dict__.get('inotify_monitor')
        pressure = (self.inotify_headroom,) if monitor and monitor.due() else ()
        for step in (self.server_recovery, self.relaunch_intents, self.reconcile, self.file_drops, self.groups, self.fleet_post, self.inboxes, self.views, self.recoveries, self.refusals, self.set_asides, self.answers, self.looks, self.jailed_watches, self.write_bound_floor, self.launch_openings, self.deliveries, self.crew_exits, self.follow, self.requests, *follow_windows, self.fresh_handoffs, self.compactions, self.requested_starts, self.output_limits, self.person_quiet, self.fresh_after_order,
                     self.rebrief, self.push_reminders, self.credentials, self.authentications, self.model_differences, self.failover, self.retire_hand_transcripts, self.account, self.refresh_usage, self.pool_forecasts, self.record_growth, self.retire_post,
                     self.retire_watch_markers, self.retire_scratch, *pressure):
            self.loop_stamp(step.__name__)  # a slow duty reads as busy, then stuck, never as ok; the beat thread
            self.heartbeat()  # proves only that the process is alive, never that this loop is moving
            try:
                with (self.timings().measure(step.__name__), Service.non_accounting(self, step.__name__),
                      post.holder(ADMISSION_HOLDERS.get(step.__name__, 'other'))):
                    step()
                    if step == self.reconcile:
                        self.delivery_ready = True
            except Exception as error:  # one failing step never stops the others
                self.log("error", step=step.__name__, error=repr(error), trace=traceback.format_exc())
            self.loop_stamp('drain')
            self._drain_between_duties()
            self.loop_stamp('status')
            self.status_due()
            self.timings().publish(self.log)

    def inotify_headroom(self) -> None:
        self.inotify_monitor.step(self)

    def update_follow_windows(self) -> None:
        if self.follow_windows.tick(self.ship, self.tmux, self.attempts):
            service_wait.defer(self)

    # The duties whose ledger rows may be counted apart from the accounting gate's other writers, and the tables
    # those rows may touch: usage refresh writes its cache, pacing and receipt tables. No record accounting reads
    # them. A duty's rows are counted apart only when every table it wrote, triggers included, is one of these.
    NON_ACCOUNTING_DUTIES = frozenset(('refresh_usage',))
    # Quotas' usage_reads triggers can delete usage_holds even on a successful read that leaves no hold.
    # The accounting driver reads and writes wall evidence, so the wall tables stay outside this set.
    NON_ACCOUNTING_TABLES = frozenset(('pools', 'usage_samples', 'usage_reads', 'usage_holds', 'usage_commit',
                                       'usage_expired_access', 'usage_absent', 'usage_polls'))

    @contextmanager
    def non_accounting(self, name):
        if name not in Service.NON_ACCOUNTING_DUTIES:
            yield
            return
        try:
            db = self.ledger.db
            before = db.total_changes
        except Exception:  # a ledger being reopened: nothing is counted apart, and the barrier holds
            yield
            return
        tables = set()
        def authorize(action, table, *_):
            if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                tables.add(table)
            return sqlite3.SQLITE_OK
        db.set_authorizer(authorize)
        try:
            yield
        finally:
            db.set_authorizer(None)
            after = db.total_changes
            # A write to any other table (an accounting one above all) leaves the whole duty another writer's.
            if after >= before and tables <= Service.NON_ACCOUNTING_TABLES:
                self.non_accounting_writes = getattr(self, 'non_accounting_writes', 0) + after - before

    def _drain_between_duties(self):
        for name in ('drain_drops', 'drain_deliveries', 'drain_accounting', 'drain_requests'):
            if name == 'drain_deliveries' and not getattr(self, 'filed_recipients', None):
                continue
            with self.timings().measure(name), post.holder('other'):  # a drain names its own holder
                getattr(self, name)()
        self.next_mail_check = time.monotonic() + MAIL_CHECK_SECONDS

    def drain_deliveries(self, *, exclude=None):
        """Spend one turn on one newly filed address. Re-read its entire queue in normal delivery order.

        The regular walk still handles earlier waits, changed screens, unobserved writes and recovery. A
        failed or busy seat cannot retain the front of this queue. No lock spans the turn boundary.
        """
        # This turn belongs to delivery even when it interrupts a measured sweep.
        with json_record.projection_scope(), post.holder('delivery'):
            if not self.delivery_ready or not getattr(self, 'filed_recipients', None):
                post.finish_filed_reading()
                return
            name = next((name for name in self.filed_recipients if name != exclude), None)
            if name is None:
                post.finish_filed_reading()
                return  # leave the active act's hint exactly where it was
            del self.filed_recipients[name]
            if name not in self.ship.seats or name in getattr(self.ship, 'forward', {}):
                post.finish_filed_reading()
                return
            try:
                seat = self.seat(name)
                with post.reading_pass(store=self.store, fresh=True, filed_to=name):
                    post.render_inbox(self.runtime, self.store, name, open_only=seat.spec.role == 'hand')
                if name in self._viewed_seats():
                    self._refresh_views([name])
                self.deliveries(only=seat)
            except SelectionError as error:
                if exclude is not None:
                    self.filed_recipients[name] = None
                self.hold_selection(error)
            except Exception as error:
                if exclude is not None:
                    self.filed_recipients[name] = None
                self.log('error', step='drain_deliveries', seat=name, error=repr(error))
            finally:
                post.finish_filed_reading()

    def mail_checkpoint(self, duty):
        """Long seat walks yield only between seats, outside lifecycle, delivery and post admission."""
        if getattr(self, '_accounting_tick', False) is not True or time.monotonic() < self.next_mail_check:
            return
        self.loop_stamp('drain')
        try:
            with json_record.projection_scope(), post.suspend_reading(), post.holder('other'):
                self.heartbeat()
                self.drain_drops()
                self.drain_deliveries()
                if getattr(self, 'status_reader', None) is not None:
                    self.status_due()
        finally:
            self.next_mail_check = time.monotonic() + MAIL_CHECK_SECONDS
            self.loop_stamp(duty)

    def drain_drops(self) -> None:
        """Give queued post a bounded turn between duties, independently of pass length."""
        try:
            with post.holder('qd post'):
                self.file_drops()
        except Exception as error:
            self.log('error', step='file_drops', error=repr(error), trace=traceback.format_exc())

    def act_checkpoint(self, seat):
        """Only between observations of an act, after releasing request coordination.

        Neither the act nor its observation holds post admission or a lifecycle lock.
        Keep its durable claim and request context. Never run another request here.
        Check status before opening another door, which may itself take time.
        """
        if getattr(self, '_accounting_tick', False) is not True:
            return
        with json_record.projection_scope(), post.suspend_reading(), post.holder('other'):
            for name in ('drain_drops', 'status_due', 'drain_deliveries'):
                try:
                    if name == 'drain_deliveries':
                        self.drain_deliveries(exclude=seat.name)
                    else:
                        getattr(self, name)()
                except Exception as error:
                    # No failure here, even writing the diagnostic, can interrupt confirmation.
                    with contextlib.suppress(Exception):
                        self.log('error', step='act-checkpoint', duty=name, error=type(error).__name__)

    def _quick_act(self, data) -> bool:
        """Use the act's own authority for scheduling. Dispatch will check it again on the current seat."""
        from . import acts, request_queue
        kind, caller, name = data.get('kind'), data.get('caller'), data.get('seat')
        if kind not in request_queue.INTERACTIVE or not isinstance(caller, str) or not isinstance(name, str):
            return False
        try:
            seat = self.seat(name)
        except ShipError:
            return False  # the full step names it
        return acts.authority(self.ship, caller, seat, desk=kind == 'press') is None

    def drain_requests(self) -> None:
        """Quick requests between duties, under the existing request owner.

        Like filing, the budget is cooperative: a file inspection or one quick
        request finishes before yielding, within its existing door/lock bounds.
        Lifecycle requests never run here, save a refresh: it is refused unless
        taken within its few seconds, every check of its act made as in the full
        step. It waits for that step while an earlier request for its seat waits.
        A seat's own relaunch request runs here too (request_queue.quick), by every
        check of the full step, and likewise waits while an earlier one waits. So
        does a stall restart, and a desk recovery that binds a stall, each decided
        once within its answer time (stalled_restart). So do interactive acts. Take at most one per slice, then keep scanning
        for other quick work. During an act's observation waits, act_checkpoint
        gives other seats and due status a turn.
        """
        from . import request_queue
        if self.quick_request_scan is None:
            self.quick_request_scan = request_queue.arrival_paths(self.runtime, kinds=request_queue.QUICK_SCAN)
        # Keep skipped paths in arrival order even across scans. They are only
        # hints: the full step or a cancellation may have settled one meanwhile.
        deferred = self.__dict__.setdefault('quick_deferred_acts', OrderedDict())
        self.quick_act_started = False
        deadline = time.monotonic() + QUICK_REQUEST_SECONDS
        try:
            for _ in range(QUICK_REQUEST_OPERATIONS):
                if deferred and not self.quick_act_started:
                    # Even a busy retry from later in the scan follows these acts.
                    path = next(iter(deferred))
                    if not self._requests((path,), kinds=request_queue.QUICK_SCAN):
                        break
                    del deferred[path]
                else:
                    path = self.quick_request_retry
                    if path is None:
                        path = next(self.quick_request_scan)
                    if path is not None and not self._requests((path,), kinds=request_queue.QUICK_SCAN):
                        self.quick_request_retry = path
                        break  # a busy owner cannot let a later arrival overtake this one
                    self.quick_request_retry = None
                if time.monotonic() >= deadline:
                    break
        except StopIteration:
            self.quick_request_scan = None
        except Exception as error:
            self.quick_request_scan = None
            self.quick_request_retry = None
            self.log('error', step='quick_requests', error=repr(error), trace=traceback.format_exc())

    @record_owner.reader_pass()
    def drain_accounting(self):
        """Use ready plans between duties; the accounting duty alone starts jobs."""
        if driver := getattr(self, 'account_driver', None):
            driver.drain(self)

    def pool_forecasts(self) -> None:
        from . import usage_forecast
        from .harness import claude_extra_usage as extra_usage
        usage_forecast.notify(self)
        extra_usage.notify(self)

    def record_growth(self) -> None:
        from . import record_growth
        record_growth.notify(self)

    def retire_hand_transcripts(self) -> None:
        if getattr(self, 'ledger', None) is None:
            return
        from . import hand_transcripts
        hand_transcripts.due(self)

    def retire_post(self) -> None:
        """Move only finished, settled delivery files after accounting catch-up."""
        from . import post_retirement
        before = getattr(self, 'retirement_inputs', None)
        driver = getattr(self, 'account_driver', None)
        idle_pass = (getattr(self, 'pass_had_work', True) is False and before is not None
                     and before == post_retirement.activity_stamp(self.runtime)
                     and (driver is None or getattr(driver, 'active', None) is False))
        post_retirement.due(self, idle=idle_pass)

    def retire_scratch(self) -> None:
        if self.__dict__.get('ship') is None:
            return
        try:
            from .harness.scratch_retention import Sweep

            if getattr(self, '_scratch_retirement', None) is None:
                self._scratch_retirement = Sweep()
            self._scratch_retirement.tick(self, on_error=self._report_scratch_error)
        except Exception as error:
            self._report_scratch_error(error)

    def _report_scratch_error(self, error: Exception) -> None:
        kind = type(error)
        now = time.monotonic()
        reported = self.__dict__.setdefault('_scratch_reported_at', {})
        last = reported.get(kind)
        if last is not None and now - last < SCRATCH_REPORT_INTERVAL:
            return
        event = 'skipped' if isinstance(error, (lifecycle.Busy, ship_locks.Busy)) else 'error'
        try:
            self.log(event, step='retire_scratch', error=kind.__name__)
        except OSError:
            return  # an unavailable log leaves the sweep and the pass free to continue
        reported[kind] = now

    def retire_watch_markers(self) -> None:
        """Move superseded inbox-watch markers no reader can consult, after post retirement has read its inputs."""
        from . import watch_marker_retirement
        watch_marker_retirement.due(self)

    def status_due(self) -> None:
        self.timings().status_checks += 1
        self._status_due()

    def _status_due(self) -> None:
        now = time.monotonic()
        reader = getattr(self, 'status_reader', None)
        if reader is not None and reader.job is not None:
            self.finish_status(reader, now)
            return
        if self.status_checked is not None and self.status_checked <= now < self.next_status:
            return
        reversed_clock = self.status_checked is not None and now < self.status_checked
        self.status_checked = now
        try:
            sessions = [session.title for session in self.ship.sessions.values()]
            demand = self.tmux.clients_attached(sessions) if hasattr(self.tmux, 'clients_attached') else None
            profile = getattr(self, 'status_profile', None)  # an asked profile collects whether or not anyone watches
            from . import status_snapshot, status_worker

            headless = demand is False and profile is None
            whole_stale = getattr(self, 'status_whole_stale', False)
            requested = status_snapshot.requested(self.ship) if headless or whole_stale else None
            line_only = headless and not requested
            if line_only and getattr(self.ship, 'tended_by', None) is None:
                return
            whole_owed = not line_only and (getattr(self, 'status_last_line_only', False)
                                            or whole_stale and requested)
            # Headless readers use the periodic publication. A newly requested whole reading is due at once.
            pending_post = reader is not None and reader.pending_post
            if (headless and not pending_post and not whole_owed and not reversed_clock and self.status_inputs is not None
                    and now < getattr(self, 'status_refresh', 0.0)):
                return
            files = service_status.inputs(self.ship)
            if files is None:
                service_wait.defer(self)
            # Accounting transitions are post refreshes. Non-post changes keep their own guard;
            # the periodic deadline is renewed only by a full collection.
            accounting = accounting_health.visible(self).shown()
            split = service_status.split if reader is None else status_worker.split
            post_now, other_now = split(self.ship, files) if isinstance(files, tuple) else ((), files)
            last = getattr(self, 'status_inputs', None)
            # (A post refresh with no kept collection collects in full: publish_status falls back.)
            periodic_due = now >= getattr(self, 'status_refresh', 0.0)
            forced = profile is not None or whole_owed or reversed_clock or files is None or last is None or periodic_due
            before = last[1] if last is not None else None
            facts = getattr(self, 'status_facts', None)
            if isinstance(other_now, tuple) and (last is None or before != other_now) and facts is not None:
                before = facts.before(self, before, other_now)
            other_due = last is not None and other_now != before and now >= getattr(self, 'status_full_after', 0.0)
            post_changed = last is not None and (pending_post or post_now != last[0] or accounting != last[2])
            # An asynchronous post result must never reinstall a line from before an already observed alarm.
            if reader is not None and last is not None and before != other_now and not other_due:
                (self.runtime / presentation.NAME).unlink(missing_ok=True)
                other_due = post_changed
            if forced or other_due:
                request = ('full', frozenset())
                trigger = next(reason for applies, reason in (
                    (profile is not None, service_timing.StatusTrigger.PROFILE),
                    (last is None, service_timing.StatusTrigger.FIRST),
                    (reversed_clock, service_timing.StatusTrigger.REVERSED),
                    (files is None, service_timing.StatusTrigger.UNREADABLE),
                    (whole_owed, service_timing.StatusTrigger.WHOLE),
                    (periodic_due, service_timing.StatusTrigger.PERIODIC),
                    (other_due, service_timing.StatusTrigger.METADATA),
                ) if applies)
                mode = service_timing.StatusMode.FULL
                if not forced:
                    try:
                        alerts = service_status.alert_change(self.ship, before, other_now)
                    except (OSError, TypeError, ValueError, AttributeError, ShipError):
                        alerts = False
                    if alerts and not (status_snapshot.requested(self.ship) if requested is None else requested):
                        request = ('metadata', frozenset())
                        mode = service_timing.StatusMode.METADATA
            elif post_changed:
                request = ('post', service_status.door_seats(self.ship, last[0], post_now))
                trigger = service_timing.StatusTrigger.POST
                mode = service_timing.StatusMode.POST
            else:
                if before == other_now and before != last[1]:
                    self.status_inputs = (last[0], before, last[2])
                    facts.accept()
                return
            self.heartbeat()
            self.status_request, self.status_done = request, None
            self.status_line_only = line_only
            sample = self.status_sample = service_timing.StatusSample(trigger, mode)
            sample.coalescing = self.status_coalescing(request[0], now)
            if trigger is service_timing.StatusTrigger.METADATA:
                (sample.metadata_sources, sample.metadata_unknown_families,
                 sample.metadata_trusted_other_kinds) = service_status.metadata_attribution(
                    self.ship, before, other_now)
            if reader is not None:
                try:
                    reader.start(self, files, (post_now, other_now, accounting), sample, line_only, profile)
                except Exception:
                    reader.close()
                    service_wait.defer(self)
                    raise
                return
            duty = {'full': 'status', 'post': 'status_post', 'metadata': 'status_metadata'}[request[0]]
            from . import status_work
            with self.timings().measure(duty, status=sample):
                with status_work.job(getattr(self, 'fleet_exports', None)) as work:
                    if request[0] == 'post':
                        work.add('door_seats', len(request[1]))
                    try:
                        if profile is not None and request[0] == 'full':
                            from . import status_profile
                            published = status_profile.run(self, profile, self.publish_status)
                        else:
                            published = self.publish_status()
                    finally:
                        # Charged with the request whatever its outcome: a raised collection did this work too.
                        sample.work, sample.work_state = work.packet(), service_timing.StatusWork.CHARGED
                sample.failed = published is False
            if published is False:
                service_wait.defer(self)
                return
            self.accept_status(self.status_done or request[0], line_only, (post_now, other_now, accounting),
                               getattr(getattr(self, 'status_kept', None), 'pending_work', False))
        except Exception as error:
            self.log('error', step='publish_status', error=repr(error), trace=traceback.format_exc())
        finally:
            self.status_sample = None
            # A collection can cost more than an interval. Starting the deadline
            # here prevents the next duty/resting loop from being already overdue.
            self.next_status = time.monotonic() + STATUS_INTERVAL

    def finish_status(self, reader, now):
        job = reader.job
        sample = job.sample
        duty = {'full': 'status', 'post': 'status_post', 'metadata': 'status_metadata'}[sample.mode.value]
        cpu = 0.0
        packet = None
        try:
            packet = reader.poll(self, now)
            if packet is None:
                return
            from . import status_work
            work = status_work.valid(packet.get('work'))
            sample.work, sample.work_state = work, (service_timing.StatusWork.CHARGED if work is not None
                                                    else service_timing.StatusWork.INVALID)
            sample.coalescing = service_timing.coalescing_after(sample, job.traffic)  # before the observed mode
            cpu = packet['cpu']
            sample.mode = service_timing.StatusMode(packet['observed'])
            prepared = packet['prepared']
            if job.obsolete:  # superseded, or late (status_worker.Reader.poll): dropped, and the reader kept
                sample.superseded, sample.late = job.superseded, job.late  # either, both; its work is charged alike
                self.status_checked = None  # take the newest request at the next boundary
                self.status_refresh = 0
                service_wait.defer(self)
                return
            if not prepared or prepared['data']['framework'] != self.status_framework:
                raise ValueError('status collection refused or copy changed')
            if job.traffic:
                presentation.mark_pending_post(prepared['data'])
            self.status_sample = sample
            self.status_prepared = prepared
            self.status_done = packet['mode']
            try:
                if not self.publish_status():
                    raise ValueError('status owner or declaration changed')
            finally:
                self.status_prepared = self.status_sample = None
            reader.reuse = job.generation
            reader.pending_post = job.traffic
            sample.failed = False
            self.accept_status(packet['mode'], job.line_only, job.inputs, packet['pending'])
        except Exception as error:
            if packet is not None and not job.obsolete:
                sample.publication_failed = True  # a result came back and could not be published
            reader.close()
            self.status_refresh = 0
            service_wait.defer(self)
            try:
                from .status_worker import publications
                if publications(self.runtime) == job.outputs:
                    (self.runtime / presentation.NAME).unlink(missing_ok=True)
            except OSError:
                pass
            self.log('error', step='publish_status', error=repr(error))
        finally:
            if reader.job is None:
                if job.profile is not None and getattr(self, 'status_profile', None) is job.profile:
                    self.status_profile = None
                self.timings().record_duration(duty, max(0, time.monotonic() - job.started), cpu, status=sample)
                self.next_status = time.monotonic() + STATUS_INTERVAL

    def status_coalescing(self, mode, now):
        """The coalescing rules a new status request falls under (service_timing.StatusCoalescing), for a post-only
        one; every request's start is kept to judge the next. Counted only: no request is held, merged or moved."""
        try:
            return self._status_coalescing(mode, now)
        except Exception:  # a count never changes a request: an unreadable one is simply not counted
            return frozenset()

    def _status_coalescing(self, mode, now):
        rules = service_timing.StatusCoalescing
        current = getattr(self.timings(), 'passes_done', None)
        last = getattr(self, 'status_last_starts', {})
        found = set()
        if mode == 'post':
            if current is not None and last.get('post', (None, None))[0] == current:
                found.add(rules.SAME_PASS)
            if current is not None and last.get('whole', (None, None))[0] == current:
                found.add(rules.AFTER_FULL_SAME_PASS)
            before = last.get('post', (None, None))[1]
            if before is not None and 0 <= now - before < FULL_STATUS_INTERVAL:
                found.add(rules.WITHIN_FULL_INTERVAL)
            if before is not None and 0 <= now - before < service_timing.INTERVAL:
                found.add(rules.WITHIN_SUMMARY_INTERVAL)
        self.status_last_starts = dict(last, **{'post' if mode == 'post' else 'whole': (current, now)})
        return frozenset(found)

    def accept_status(self, done, line_only, inputs, pending):
        """Only a successful publication accepts input stamps and renews the corresponding deadlines."""
        if pending:
            service_wait.defer(self)
        post_now, other_now, accounting = inputs
        finished = time.monotonic()
        if done == 'full':
            self.status_last_line_only = line_only
            self.status_refresh = finished + self.ship.status_refresh
        if done in ('full', 'metadata'):
            self.status_whole_stale = done == 'metadata'
            self.status_full_after = finished + FULL_STATUS_INTERVAL
            facts = getattr(self, 'status_facts', None)
            if facts is not None:
                if isinstance(other_now, tuple):
                    facts.accept()
                else:
                    facts.clear()
        self.status_inputs = (post_now, self.status_inputs[1] if done == 'post' else other_now, accounting)

    @cached_property
    def status_readings(self):
        from .watch import HeldReadings
        return HeldReadings()

    def publish_status(self) -> bool:
        """Publish a full or partial collection. A declined refresh falls back to a full read."""
        if (prepared := getattr(self, 'status_prepared', None)) is not None:
            return presentation.commit(self.ship, prepared, self.status_sample)
        if getattr(self, 'journal_reader', None) is None:
            self.journal_reader = pending_delivery.JournalReader()
        mode, door_seats = getattr(self, 'status_request', ('full', frozenset()))
        line_only = getattr(self, 'status_line_only', False)
        self.status_line_only = False
        self.status_request = ('full', frozenset())  # a request is used once; a direct call collects in full
        kept = getattr(self, 'status_kept', None)
        sample = getattr(self, 'status_sample', None)
        from .fleet_post import status_worklist
        from .watch import held_readings
        # An unchanged native record is read once across collections, not again in each (watch.HeldReadings).
        with (held_readings(self.status_readings), pending_delivery.journal_reading(self.journal_reader),
              status_worklist(getattr(self, 'fleet_exports', None))):
            if mode != 'full' and kept is not None:
                options = dict(kept=kept, door_seats=door_seats, observed=sample)
                if mode == 'metadata':
                    options['metadata'] = True
                try:
                    written, refreshed = presentation.publish_collected(
                        self.ship, self.tmux, self.status_framework, self.store, self.attempts, **options)
                except Exception:
                    if mode == 'post':
                        raise
                    written = None  # the ordinary collector may be able to publish
                if written is True or mode == 'post' and written is False:
                    if written:
                        self.status_kept = refreshed
                    self.status_done = mode
                    return written
            if mode != 'full' and sample is not None:
                sample.mode = (service_timing.StatusMode.NO_KEPT if kept is None else service_timing.StatusMode.DECLINED)
            keep = []
            written = presentation.publish(self.ship, self.tmux, self.status_framework, self.store, self.attempts,
                                           keep, line_only=line_only, observed=sample)
            self.status_done = 'full'
            self.status_kept = keep[0] if keep else None
            return written

    def push_reminders(self) -> None:
        """A local origin/main change starts a durable reminder, without reading GitHub."""
        from . import push_reminder
        push_reminder.run(self)

    def first_beat(self) -> None:
        """At the start, a beat this service did not write goes, and its own first beat follows at once.

        A service that ended without clearing its beat (killed, or a sync that rolled back) leaves a dead pid in the
        folder, and the copy that moved the beat left one at its earlier place too; no reader is left with either."""
        with getattr(self, 'heartbeat_lock', None) or contextlib.nullcontext():
            remove_heartbeat(self.runtime)
            try:
                self.beat()
            except OSError:
                pass  # the beat thread and the main step try again; storage failures are reported there
        self.loop_stamp('start')

    def loop_stamp(self, duty: str) -> None:
        """The main loop's own stamp, as it begins a pass, a duty or its rest (servicectl.write_pass). Only the main
        loop writes it: the beat thread proves the process alive, this proves the loop is making passes, so a loop
        stuck in one duty reads busy, then stuck, never ok (law: nothing-waits-silently)."""
        runtime = getattr(self, 'runtime', None)
        if runtime is None:
            return  # a partial service built for one step's test has no runtime to stamp
        shutdown.note_duty(runtime, duty)  # in memory: what a stop finds the loop doing
        try:
            servicectl.write_pass(runtime, duty)
        except OSError:
            pass  # the status reading holds what it cannot read as unknown, never as ok

    def beat(self) -> None:
        """The heartbeat, in its folder (servicectl.write_heartbeat)."""
        write_heartbeat(self.runtime)

    def heartbeat(self) -> None:
        with self.heartbeat_lock:
            self.beat()
        self.publish_accounting_health()

    def publish_accounting_health(self, *, force=False) -> None:
        now = time.monotonic()
        if not force and now < self.accounting_health_due:
            return
        self.accounting_health_due = now + self.ship.tick  # once a pass, alongside the heartbeat
        try:
            accounting_health.publish(self.runtime, accounting_health.visible(self))
        except OSError as error:
            reason = accounting_health.cause(error)
            if self.accounting_health_error is None:
                self.log('accounting-health-unavailable', cause=reason)
            self.accounting_health_error = reason
        else:
            if self.accounting_health_error is not None:
                self.log('accounting-health-available')
            self.accounting_health_error = None

    def move_seat_files(self) -> None:
        """Once per seat, at the start: what the service once kept in a seat's own folder, which its jail can write,
        is considered and taken into the seat's trusted folder only where live state confirms it (seat_migration).
        Before any step reads a launch. Names and outcomes are logged, never contents."""
        from . import seat_migration

        server = getattr(self, 'tmux', None)  # the server it reaches its seats on; a seat whose windows it cannot read waits
        try:
            specs = list(self.ship.seats.values())
        except AttributeError as error:  # a step of the start never stops the service: logged, and the pass goes on
            self.log('seat-files-move-unchecked', reason=f'{type(error).__name__}: {str(error)[:200]}')
            return
        for spec in specs:
            try:
                outcome = seat_migration.migrate(self.ship, spec, server)
            except Exception as error:  # one seat's failure is that seat's: logged, and the others go on
                self.log('seat-files-move-failed', seat=spec.name, reason=f'{type(error).__name__}: {str(error)[:200]}')
                continue
            if outcome:
                self.log('seat-files-moved', seat=spec.name, outcome=outcome)

    def clean_server_environment(self) -> None:
        """Bring the ship's own running tmux server's global environment to the unjailed list, at each start.

        A server keeps the environment it started with, and gives it to every new window: one started before the
        declared lists, from a desktop's shell, would hand its secrets to every unjailed seat launched after. So
        every name the unjailed list would not keep is unset there. Only the ship's own server, on its own socket,
        never the operator's default server nor a test's; none running, nothing to do. Names are logged, never values.
        """
        from .jail_environment import unjailed_environment
        from .tmux import Tmux

        try:
            server = Tmux.for_ship(self.ship)
            if not server.ship or server.legacy or not server.running():
                return
            names = [line.split('=', 1)[0] for line in server.run('show-environment', '-g').splitlines()
                     if '=' in line and not line.startswith('-')]
            kept = unjailed_environment(dict.fromkeys(names, ''))
            removed = [name for name in names if name not in kept]
            for name in removed:
                server.run('set-environment', '-g', '-u', name)
        except Exception as error:  # a step of the start never stops the service: logged, and the pass goes on
            self.log('server-environment-unchecked', reason=f'{type(error).__name__}: {str(error)[:200]}')
            return
        if removed:
            self.log('server-environment-cleaned', names=removed)

    def log(self, event: str, **data) -> None:
        if event not in QUIET_EVENTS:
            self.pass_had_work = True
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a") as f:
            f.write(json.dumps({"at": datetime.now().astimezone().isoformat(timespec="seconds"), "event": event, **data}) + "\n")

    def seat(self, name: str) -> Seat:
        seat = Seat(self.ship, self.ship.seat(name), self.tmux)
        seat.defer_opening = True
        return seat

    def refresh_ship(self) -> None:
        """Read the service's own ship again when its file changed since this pass loaded it; else keep it."""
        if self.ship_stamp is None:
            return  # not loaded by a pass from a file: nothing on disk to be newer than
        stamp = ship_file_stamp(self.ship)
        if stamp is None or stamp == self.ship_stamp:
            return
        self.ship = shipmod.load(self.ship.folder)  # law: ship-file; a refusal here is the request's refusal
        self.ship_stamp = stamp
        self.log("ship", reloaded="declaration changed since this pass loaded it")

    def start_waits(self, name: str, error: BaseException) -> bool:
        """Whether ``error`` is G1 for a start that is a wait (seat.start_waits): read again on the next pass, with no
        G line and no alarm. Past the gate's bound, or unproved, it is G1 as ever."""
        from .seat import start_waits
        waiting = start_waits(self.ship.runtime, name, error)
        if waiting and getattr(self, 'rest', None) is not None:
            from . import start_attempt, trusted_files
            service_wait.defer(self)
            remaining = start_attempt.undecided_wait(trusted_files.folder(self.runtime, name), name, error.undecided)
            if remaining is not None:
                service_wait.defer(self, at=time.monotonic() + remaining)
        return waiting

    def hold_selection(self, error: SelectionError) -> None:
        if isinstance(error, SelectionChanging):
            service_wait.defer(self)
            return  # a moving launch is read again on the next service pass
        if Service.start_waits(self, error.seat, error):
            return  # a start inside its gate's bound: read again on the next pass, its alarm left as it stands
        service_wait.defer(self)
        from . import alarms
        reason = str(error)
        if self.told.get(error.seat) != reason:
            self.told[error.seat] = reason
            self.log('held', seat=error.seat, error=reason)
        spec = self.ship.seat(error.seat)
        try:
            alarms.notify(self, error.seat, self.ship.session_of(spec).human, reason,
                          f'{reason}; seat held, restore its declared selection', channel='selection',
                          up=self.systems_recipients(spec))
        except ship_locks.Busy:
            pass  # its post is busy: the alarm's journal is unchanged, and the next reading of the seat raises it

    @contextmanager
    def seat_guard(self, step: str, seat) -> Iterator[None]:
        """One seat's failure in a step over every seat holds that seat alone: logged once, named on the line.

        A seat's folder is written by its own jail, so a bad file there must never stop the step for the others.
        """
        try:
            yield
        except resting_failover.Held:
            Service.seat_hold(self, step, seat, None)  # the resting hold has its own status
        except BusyHeld as held:
            Service.seat_hold(self, step, seat, str(held))  # its own words, whole: nothing was ended
        except Exception as error:
            if Service.start_waits(self, seat.name, error):
                return  # a start inside its gate's bound: this step reads the seat again next pass; its hold stands
            Service.seat_hold(self, step, seat, error)
        else:
            Service.seat_hold(self, step, seat, None)

    def seat_hold(self, step: str, seat, error: Exception | str | None, *, count_only=False) -> None:
        """Record (or, with None, clear) one seat's hold in one step: logged once, published for the line."""
        holds = self.__dict__.setdefault('seat_holds', {})
        key = (seat.name, step)
        if error is None:
            holds.pop(key, None)
        else:
            service_wait.defer(self)
            text = error if isinstance(error, str) else f'{type(error).__name__}: {str(error)[:200]}'
            if holds.get(key) != text:
                holds[key] = text
                if not count_only:
                    event = 'skipped' if isinstance(error, ship_locks.Busy) else 'error'
                    self.log(event, step=step, seat=seat.name, error=text, held='this seat alone')
        Service._publish_seat_holds(self)

    def _publish_seat_holds(self) -> None:
        """runtime/seat-holds.json, written by the service alone, outside every seat's folder, when it changes."""
        holds = self.__dict__.get('seat_holds', {})
        if self.__dict__.get('seat_holds_written', {}) == holds:
            return  # nothing new to say; the start of the service clears what an earlier one wrote
        shown = {}
        for (name, step), text in sorted(holds.items()):
            shown.setdefault(name, {})[step] = text
        try:
            durable.replace_file(self.runtime / SEAT_HOLDS, json.dumps(shown, indent=2, sort_keys=True) + "\n")
        except OSError as error:
            self.log('error', step='seat-holds', error=repr(error))
            return
        self.seat_holds_written = dict(holds)

    @staticmethod
    def _relaunch_inputs(seat):
        launch = seat.launched()
        identity = (launch.at, launch.pane, launch.pid) if launch is not None else None
        return identity, seat.pool, getattr(seat, 'declaration', seat.spec), seat.session.human

    def _clear_relaunch_retry(self, seat, step, *, keep_down=False):
        retries = self.__dict__.get('relaunch_retries', {})
        key = seat.name, step
        retry = retries.get(key)
        if (keep_down and retry is not None and retry.down and retry.inputs[0] == Service._relaunch_inputs(seat)
                and not seat.is_up):
            return
        retries.pop(key, None)
        Service.seat_hold(self, step, seat, None)

    def _automatic_transition(self, seat, step, action, *, target=None, returning=False):
        """Pace failures of one decision on one seat after the caller's recovery check."""
        from . import program_holds, relaunch_intent
        from .harness import resume_target

        if relaunch_intent.pending(seat):
            Service._clear_relaunch_retry(self, seat, step)
            return
        retries = self.__dict__.setdefault('relaunch_retries', {})
        key = seat.name, step
        destination = seat.ship.pools.get(target) if target is not None else None
        inputs = (Service._relaunch_inputs(seat), destination, returning)
        retry = retries.get(key)
        if retry is not None and not retry.down and retry.inputs == inputs and time.monotonic() < retry.after:
            service_wait.defer(self, at=retry.after)
            if key in getattr(self, 'seat_holds', {}):
                service_wait.defer(self)
            return
        name = (f'return to {target}' if returning else f'move to {target}') if target else step
        category = None
        try:
            action()
        except program_holds.Blocked:
            pass  # the program hold's own reading names it; its expiry needs no retry delay
        except (resting_failover.Held, relaunch_intent.Pending):
            pass  # their own status records the hold
        except resume_target.Refused as error:
            if error.proved:
                category = 'refused-conversation'  # left as it was: no fallback to a new conversation, no retry soon
                reason, wait = ('its provider refused the conversation it would resume; qd fresh starts a new one',
                                float('inf'))
            else:
                # Not read is not refused: held, never a new conversation, and the next pass reads it again.
                category = error.kind
                reason, wait = move_hold.SELECTED[error.kind], 0.0
        except resume_target.Unproved:
            category = 'resume-unproved'
            if seat.session.human:
                reason, wait = 'conversation resume unproved; needs the desk', float('inf')
            else:
                reason, wait = 'conversation resume unproved; retry delayed', RELAUNCH_RETRY
        except FreshMoveHeld:
            category = 'fresh-handoff-held'
            reason, wait = 'conversation handoff held; retry delayed', RELAUNCH_RETRY
        except FreshMoveFailed:
            category = 'outcome-unknown'
            reason, wait = 'new conversation launch outcome unknown; retry delayed', RELAUNCH_RETRY
        except lifecycle.Busy:
            category = 'lifecycle-busy'
            reason, wait = 'another lifecycle transition is in progress; retry delayed', RELAUNCH_RETRY
        except TransitionBusy:  # nothing was ended: the seat is as it was; no cooldown, so the next pass tries again
            category = 'post-busy'
            due = 'return' if returning else 'move' if target else 'fresh start'
            reason, wait = BUSY_HELD.format(due=due), 0.0
        except (OSError, ShipError, TmuxError, sqlite3.DatabaseError) as error:
            category = 'outcome-unknown'
            reason, wait = f'could not finish ({type(error).__name__}); retry delayed', RELAUNCH_RETRY
        # A failing action may have left a durable hold since the decision was read.
        if category is None or relaunch_intent.pending(seat) or recovery.held(seat):
            Service._clear_relaunch_retry(self, seat, step)
            return
        try:
            down = not seat.is_up
        except (OSError, ShipError, TmuxError):
            down = False  # unreadable is not proof that the seat is down
        if category == 'post-busy':
            down = False  # a busy post ended nothing: a seat down now was down before it, and nothing keeps it so
        if down:
            reason, wait = 'seat is down after the failed transition; needs a human', float('inf')
            inputs = (Service._relaunch_inputs(seat), destination, returning)
        retries[key] = RelaunchRetry(inputs, time.monotonic() + wait, down)
        if wait > 0:
            service_wait.defer(self, at=retries[key].after)
        else:
            service_wait.defer(self)  # zero cooldown still belongs to the next pass
        Service.seat_hold(self, step, seat, f'{name} held: {reason}')
        if target is not None and not returning:
            move_hold.publish_wall(seat, move_hold.generation(seat), seat.pool.name, category, target=target)

    def resolved_seats(self, *, retry_changing: str | None = None) -> list[Seat]:
        found = []
        for seat in seats(self.ship, self.tmux, False):
            if isinstance(seat, UnresolvedSeat):
                if seat.name == retry_changing and isinstance(seat.error, SelectionChanging):
                    raise seat.error  # keep this request queued for the next reading
                self.hold_selection(seat.error)
            else:
                from . import alarms
                if alarms.path(self.runtime, seat.name, 'selection').exists():
                    try:
                        alarms.notify(self, seat.name, seat.session.human, None, None, channel='selection')
                    except ship_locks.Busy:
                        pass  # its post is busy: the journal is unchanged, and a later reading settles it
                seat.defer_opening = True
                found.append(seat)
        return found


    def server_recovery(self) -> None:
        """The ship's own tmux server proved gone: bring back exactly the formerly-up seats, at most twice an hour."""
        from . import server_recovery
        with post.ordinary_waits():  # main's full wait: its attempt is counted before any start (its own review)
            done = server_recovery.pass_once(self)
        if done:
            service_wait.defer(self)
            if not done.startswith('unknown'):
                self.log('server-recovery', outcome=done)

    def crew_exits(self) -> None:
        """A crew seat whose program ended with no act of the ship: relaunched once, after the delivery pass recorded
        the end and raised its one alarm, outside every lifecycle claim (crew_exit)."""
        from . import crew_exit
        seats = [seat for seat in self.resolved_seats() if crew_exit.scope(seat)]
        if not seats:
            return
        with post.ordinary_waits():  # its attempt is charged before any start, as server_recovery's is
            done = crew_exit.pass_once(self, seats)
        said = self.__dict__.setdefault('crew_exit_said', set())
        for outcome in done:
            if outcome not in said:  # a standing line (an unreadable journal, say) is logged once, not every pass
                self.log('crew-exit', outcome=outcome)
        said.clear()
        said.update(done)

    def relaunch_intents(self) -> None:
        """A relaunch a stopped service left between its down and its up: finished once, here, before anything else
        reads the seat (relaunch_intent)."""
        from . import program_rollout, relaunch_intent
        program_rollout.recover(self)
        relaunch_intent.finish(self)

    def reconcile(self) -> None:
        """Reconcile journals first, then unjournaled attempts through the same fresh receipt rule.

        Live owners keep their confirm window; queued inputs need consumption.
        Blind attempts are re-read at their existing minute cadence, never resent.
        Journal recovery owns the first inventory. Reuse is local to this call;
        a metadata-only recheck sees intervening in-place or atomic changes. Settlements
        remain outside read-only views and retain their fresh write-owner checks.
        """
        self.loaded_attempts = None
        self._reconcile_attempt_inventory = None
        tracked = pending_delivery.reconcile(self)
        retry_blind = time.monotonic() - self.blind_checked >= BLIND_INTERVAL
        if retry_blind:
            self.blind_checked = time.monotonic()
        snapshot = self._reconcile_attempt_inventory
        self._reconcile_attempt_inventory = None
        records = self.attempts.recheck_inventory(snapshot) if snapshot is not None else self.attempts.all()
        self.loaded_attempts = records
        if not getattr(self.attempts, 'inventory_complete', lambda: False)():
            service_wait.defer(self)
        latest = self.attempts.latest(attempts=records)
        queued = {message for message, result in latest.items() if result == 'queued'}
        blind = {message for message, result in latest.items() if result == 'blind'}
        if queued or retry_blind and blind:
            service_wait.defer(self)
        elif blind:
            service_wait.defer(self, at=self.blind_checked + BLIND_INTERVAL)
        from . import watch_broker
        offered = watch_broker.offered(self.runtime)  # a jailed watch's attempts close on the broker's next pass
        for index, attempt in enumerate(records):
            if index % 200 == 0:
                self.heartbeat()
            if attempt.path in tracked or attempt.seat not in self.ship.seats:
                continue
            result = attempt.result
            if result is None:
                from .delivery_boundary import HOLD_DETAIL, held_path
                if held_path(self.runtime, attempt.path):
                    self.attempts.judge(attempt, "uncertain", HOLD_DETAIL)
                    continue
                service_wait.defer(self)
                remaining = attempt.when.timestamp() + CONFIRM_SECONDS - time.time()
                if remaining > 0:
                    service_wait.defer(self, at=time.monotonic() + remaining)
                    continue
                if attempt.pane is None:
                    remaining = attempt.when.timestamp() + watch_broker.OFFER_SECONDS - time.time()
                    if attempt.path.name in offered and remaining > 0:
                        service_wait.defer(self, at=time.monotonic() + remaining)
                        continue  # offered to a jailed watch: its receipt is settled by the broker, which runs later
                    self.attempts.judge(attempt, "blind", "a watch opened it and never reported printing it; qd post resend")
                    continue
            elif not (result == "queued" and attempt.message in queued
                      or result == "blind" and retry_blind and attempt.message in blind):
                continue
            try:
                seat = self.seat(attempt.seat)
            except SelectionError as error:
                self.hold_selection(error)
                continue
            message = self.store.get(attempt.message)
            seen = delivery_record.receipt_anywhere(seat, message, attempt.receipt_since)
            if result is None:
                if self.attempts.judge(attempt, seen or "blind", "found in the record on reconciliation" if seen else
                                      "the service died mid-delivery and the record does not show it; qd post resend"):  # law: one-door
                    self.log("reconciled", message=message.id, seat=seat.name, result=seen or "blind")
            elif result == "queued":
                if seen == "delivered":
                    self.attempts.close(attempt, "delivered", "queued, then read: the record names it")
            elif seen:
                self.attempts.close(attempt, seen, "found in the record later")
                self.log("reconciled", message=message.id, seat=seat.name, result=seen,
                         detail="a blind attempt, found in the record later")
        from . import turn_failure
        turn_failure.settle(self)  # after receipts: a turn that ended in an error unsettles what it took

    def refusals(self) -> None:
        """A crew seat whose provider refused its conversation starts fresh, once, without the refused message."""
        from . import refusal
        refusal.run(self)
        if getattr(self, 'refusal_errors', None):
            service_wait.defer(self)

    def set_asides(self) -> None:
        """A message whose journal a systems seat set aside: marked and its sender told once, a cut completed."""
        from . import acts
        acts.settle_set_asides(self)

    def jailed_watches(self) -> None:
        """Serve brokered watches and retain live watch acknowledgements before deliveries."""
        from . import inbox_watch, watch_broker
        served = []
        for seat in self.resolved_seats():
            if not seat.session.human or seat.name in getattr(self.ship, 'forward', {}):
                continue
            served.append(seat)
        # qd check's human-wake seat is declared nowhere: only its check's live lease admits it, as qd inbox does.
        served += watch_broker.check_seats(self.ship)
        for seat in served:
            try:
                watch_broker.run(self, seat)
                if (callable(getattr(getattr(seat, 'harness', None), 'inbox_watch_binding_dir', None))
                        and post.watch_reading(self.runtime, seat.name).armed is True):
                    with post.admission(self.runtime, seat.name, wait=watch_broker.WAIT):
                        inbox_watch.retain_binding(seat)
                # Before this pass's deliveries and its wake: a watch that cannot be told apart is kept as a fact the
                # wake, the status line and the desk's hearing read at once (inbox_watch.conflict).
                inbox_watch.observe_conflict(seat)
            except ship_locks.Busy as busy:
                self.log('skipped', step='watch_broker', seat=seat.name, reason=str(busy))
            except Exception as error:
                self.log('error', step='watch_broker', seat=seat.name, error=repr(error))

    def launch_openings(self) -> None:
        """Observe each reserved opening once; startup never sleeps in a service pass."""
        from . import launch_opening, lifecycle, program_rollout
        for seat in self.resolved_seats():
            if not getattr(seat.harness, 'requires_deferred_opening', False) or not seat.is_up:
                continue
            try:
                with lifecycle.claim(self.runtime, seat.name):
                    if program_rollout.launch_held(seat) is None:
                        launch_opening.advance(seat, service=self)
                    else:
                        service_wait.defer(self)
            except lifecycle.Busy:
                service_wait.defer(self)
                continue
            except (ShipError, OSError, TmuxError) as error:
                self.log('opening held', seat=seat.name, reason=str(error))

    def delivery_seats(self, only):
        if only is not None:
            yield only
            return
        for seat in self.resolved_seats():
            yield seat
            Service.mail_checkpoint(self, 'deliveries')

    @delivery_wait.walk  # the pass's delivery wait log, flushed after the outermost walk's last seat
    def deliveries(self, *, only=None) -> None:
        from . import delivery_hold, program_rollout, render_lend, seat_exit

        with (json_record.projection_scope(),
              post.reader_scope(store=self.store, attempts=self.attempts, delivery_candidates=True) as readers,
              contextlib.closing(post_notices.DeliveryPass(self.store)) as notices):
            candidates = readers.delivery_attempts
            select_results = candidates.results if candidates is not None else getattr(
                self.attempts, 'delivery_results', self.attempts.latest)
            results = select_results()
            complete = getattr(self.attempts, 'inventory_complete', lambda: False)()
            if not complete:
                service_wait.defer(self)
            for seat in Service.delivery_seats(self, only):
                if only is None and getattr(self, 'runtime', None) is not None:
                    with Service.seat_guard(self, 'delivery-hold', seat):
                        delivery_hold.settle_expiry(self, seat.name)
                with Service.seat_guard(self, 'deliveries', seat):
                    with post.reading_pass(store=self.store, attempts=self.attempts, delivery_candidates=True,
                                           observe_store=notices.observe,
                                           filed_to=seat.name if only is not None else None):
                        if only is None:
                            with Service.seat_guard(self, 'seat-exit', seat):
                                seat_exit.observe(self, seat)
                        if seat.name in getattr(self.ship, 'forward', {}):
                            continue  # the old address cannot take delivery
                        launch_held = program_rollout.launch_held(seat)
                        aside = None
                        if not launch_held and not seat.session.human:
                            if candidates is not None:
                                results = candidates.results()
                                complete = self.attempts.inventory_complete()
                                if not complete:
                                    service_wait.defer(self)
                            replied = []
                            aside = delivery_wait.observe(self, seat.name)  # for the log, from memory only
                            with post.delivery_aside(seat.name, aside):
                                waiting = self.attempts.undelivered(self.store, seat.name, results=results,
                                                                    replied=replied)
                            pending = [m for m in waiting if self._due(m, seat)]
                            observation = notices.observation_for_selection()
                    if only is None:  # the full pass, on a held launch too: an uncertain act is told
                        Service.stall_restart_pass(self, seat)
                    if launch_held:
                        service_wait.defer(self)
                        if seat.session.human:
                            Service.desk_recovery_alarm(self, seat)  # an uncertain recovery is told on a held launch too
                            Service.overdue_mail(self, seat)  # an hour-old message waits on a held launch too
                        if reason := program_rollout.launch_held(seat, alarm=True):
                            self.needs_human(seat, release_hold=reason)
                        continue  # an unproved launch cannot take delivery
                    if seat.session.human:
                        from . import alarms, human_wake, turn_failure
                        from .auth_failure import status as authentication_status, waiting as authentication_waiting
                        phase = 'ownership'
                        try:
                            signin = authentication_status(seat)  # a sign-in failure the waking line may cure reads as waiting
                            if seat.is_up and not (recovery.held(seat) or signin and not authentication_waiting(signin)
                                                   or turn_failure.obstruction(seat, self.store)):
                                phase = 'pass'
                                human_wake.run(seat)
                        except Exception as error:
                            self.human_wake_error(seat, phase, error)
                        Service.overdue_mail(self, seat)  # before needs_human: another journal's error never skips it
                        Service.desk_recovery_alarm(self, seat)  # first: a rearm ending the episode never hides it
                        try:
                            self.needs_human(seat)  # genuine alarms survive a down seat or failed wake
                        except alarms.JournalError:
                            raise  # the delivery hold is visible even without a human wake launch
                        except ship_locks.Busy:
                            service_wait.defer(self)  # its post is busy: the alarm's journal is unchanged and the next pass raises it
                        except Exception as error:
                            self.human_wake_error(seat, 'alarm', error)
                        Service.desk_watch_absence(self, seat)
                        Service.refused_fresh_clear(self, seat)
                        continue
                    if replied:
                        with post.suspend_reading(), post.admission(self.runtime, seat.name):
                            pending = self.attempts.after_replies(self.store, seat.name, pending, replied)
                        observation = None  # a candidate with a visible reply cannot reuse a negative check
                    # A render makes this a down seat for new work. Leave its
                    # queue and launch alone, including any order finishing now.
                    # The lifecycle claim repeats the check if a lend races us.
                    lent = bool(pending) and render_lend.held(self.ship.runtime, seat.name)
                    up = bool(pending) and not lent and seat.is_up
                    if up or lent:
                        service_wait.defer(self)
                    if up:
                        with notices.selected(observation, pending):
                            self.deliver(seat, pending)
                    elif getattr(self, 'batch_tried', None):
                        self.batch_tried.pop(seat.name, None)
                    if pending and not up:
                        for message in pending:
                            delivery_wait.note(self, seat.name, message, 'delivery hold' if lent else 'seat down')
                    # This visit, into the pass's record in memory; the log is flushed after the walk (delivery_wait).
                    delivery_wait.visit(self, seat.name, aside, results, complete)
                    self.needs_human(seat, waiting=waiting)

    def desk_recovery_alarm(self, seat: Seat) -> None:
        """An uncertain recovery of the desk, told once to the systems and captain seats (desk_hearing.alarm), and each
        step left as it is, retried until every recipient has its report (desk_hearing.left_alarm). Each on its own:
        a failure is logged by its kind and never stops the pass or the other; the journals keep what was saved."""
        from . import alarms, desk_hearing
        if not desk_hearing.is_desk(seat):
            return
        for step, tell in (('desk-recovery-alarm', desk_hearing.alarm), ('desk-recovery-left', desk_hearing.left_alarm)):
            try:  # each alarm on its own: one's failure never holds the other
                tell(self, seat)
            except ship_locks.Busy:
                service_wait.defer(self)  # a recipient's post is busy: the next pass files it
            except alarms.JournalError:
                self.log('held', step=step, seat=seat.name, reason='alarm journal unreadable; reports held')
            except Exception as error:
                self.log('error', step=step, seat=seat.name, error=type(error).__name__)

    def stall_restart_pass(self, seat: Seat) -> None:
        """A stall restart's readback left pending is finished, and an uncertain one told once to the systems and
        captain seats (stalled_restart.complete, .alarm). A stat where no act stands; a failure is logged by its kind
        and never stops the pass."""
        if getattr(seat, 'trusted', None) is None:
            return  # a seat with no trusted folder keeps no stall act; a real seat's unreadable record is still told
        from . import alarms, stalled_restart
        for step, run in (('stall-restart-readback', lambda: stalled_restart.complete(seat)),
                          ('stall-restart-alarm', lambda: stalled_restart.alarm(self, seat))):
            try:
                run()
            except ship_locks.Busy:
                service_wait.defer(self)
            except alarms.JournalError:
                self.log('held', step=step, seat=seat.name, reason='alarm journal unreadable; reports held')
            except Exception as error:
                self.log('error', step=step, seat=seat.name, error=type(error).__name__)

    def desk_watch_absence(self, seat: Seat) -> None:
        """Keep when a person's seat's watch was first seen absent (desk_hearing.observe): the desk's, and each office
        seat's for its stall restart. Its failure is logged by its kind and never stops the pass."""
        from . import desk_hearing
        if not desk_hearing.is_person(seat):
            return
        if not desk_hearing.is_desk(seat) and getattr(seat, 'trusted', None) is None:
            return  # an office seat's observation keeps its trusted record; a seat object with none keeps no absence
        try:
            desk_hearing.observe(seat)
        except ship_locks.Busy:
            service_wait.defer(self)  # its post is busy: the next pass observes it
        except Exception as error:
            self.log('error', step='desk-watch-absence', seat=seat.name, error=type(error).__name__)

    def note_refused_fresh(self, data, meta, answer) -> None:
        """A refused fresh start of a person's seat, kept with that launch and moment (refused_fresh). Best effort. A
        refresh the service refused keeps its refusal whole as the last line where its answer says its order's outcome
        first (handoff_refresh.kept_refusal): that refusal is accounted, as it is alone."""
        if isinstance(data, dict) and data.get('kind') == 'refresh' and isinstance(answer, str):
            from .handoff_refresh import kept_refusal
            answer = kept_refusal(data.get('seat'), answer) or answer
        if not isinstance(answer, str) or not answer.startswith('refused:') or not isinstance(data, dict):
            return
        kind = data.get('kind')
        if kind == 'relaunch' and not data.get('resume'):
            route = 'counted' if (meta or {}).get('counted_handoff') or 'expected_handoff' in (meta or {}) else 'queued'
        elif kind == 'refresh':
            route = 'counted'
        elif kind == 'fresh-ready':
            route = 'manual'
        else:
            return
        try:
            from . import refused_fresh
            try:
                seat = self.seat(data['seat'])
            except ShipError:
                return  # no seat can own this refusal: the request's own answer stands, and nothing is shown
            wait = getattr(self, 'request_wait', None)
            # The launch the request was filed against, where it names one: a stale request never stands as a later
            # launch's refusal. A request that names none is decided on this pass, on the launch running now.
            origin = (meta or {}).get('origin', data.get('origin'))
            refused_fresh.record(seat, route, refused_fresh.classify(wait[0] if isinstance(wait, tuple) else None, answer),
                                 filed_against=origin if origin is not None else None)
        except Exception as error:
            self.log('error', step='refused-fresh', seat=str(data.get('seat')), error=type(error).__name__)

    def refused_fresh_clear(self, seat: Seat) -> None:
        """A watch seen armed, or a new launch, clears a refused fresh start's record; an unknown reading, nothing."""
        if not hasattr(seat, 'trusted'):
            return  # a delivery-only view supplies no trusted launch evidence
        from . import refused_fresh
        try:
            refused_fresh.observe(seat)
        except Exception as error:
            self.log('error', step='refused-fresh', seat=seat.name, error=type(error).__name__)

    def overdue_mail(self, seat: Seat) -> None:
        """A message an hour old for a person's seat, told to the systems seats and the desk. One seat's failure is
        logged by its kind and never stops the pass; its journal and the status line keep what stands."""
        if not hasattr(seat, 'trusted'):
            return  # a delivery-only view supplies no trusted launch evidence
        from . import alarms, overdue_mail
        try:
            overdue_mail.step(self, seat)
        except ship_locks.Busy:
            service_wait.defer(self)  # a recipient's post is busy: the journal is unchanged and the next pass files it
        except alarms.JournalError:
            self.log('held', step='overdue-mail', seat=seat.name, reason='alarm journal unreadable; reports held')
        except Exception as error:
            self.log('error', step='overdue-mail', seat=seat.name, error=type(error).__name__)

    def human_wake_error(self, seat: Seat, phase: str, error: Exception, *, publish: bool = True) -> None:
        """One seat's failure cannot stop the crew; no arbitrary exception data escapes."""
        from . import human_wake
        reason = human_wake.service_failure_reason(phase, error)
        key = (seat.name, reason)
        if key not in self.wake_errors:
            self.wake_errors.add(key)
            try:
                self.log('held', step='human_wake', seat=seat.name, reason=reason)
            except Exception:
                pass  # publication below remains independent of an unavailable service log
        if publish:
            try:
                human_wake.observe_failure(seat, reason)
            except Exception as failure:
                self.human_wake_error(seat, 'observation', failure, publish=False)

    def recoveries(self) -> None:
        recovery.run(self)

    def answers(self) -> None:
        """A question the orders answer for the account holder is answered as soon as it shows, message or not.

        Only for adapters that declare such a question, only in seats no human owns, through the door alone.
        """
        for seat in self.resolved_seats():
            if seat.session.human or not seat.harness.answers_questions or not seat.is_up:
                continue
            door = Door(seat)
            screen = door.screen()
            if screen is None or screen.interruption is None or screen.interruption.click is None:
                continue
            before = seat.launched()
            door.clear_known(screen)
            after = seat.launched()
            if after is not None and after != before and after.answered:
                done = after.answered[-1]
                self.log("answered", seat=seat.name, question=done.get("question"), choice=done.get("choice"),
                         pressed_at=done.get("at"), outcome=done.get("outcome"))

    def _due(self, message: post.Message, seat: Seat) -> bool:
        """A withheld message is tried again when the screen has changed since, not on a clock (law: events-not-clocks).
        One withheld on a recorded turn failure is tried again when that hold reads cleared, whatever the screen."""
        last = self.withheld.get((message.id, seat.name))
        if last is None:
            return True
        service_wait.defer(self)  # withheld input still needs its one-tick screen-change check
        if last == TURN_FAILURE_WITHHELD:
            # The real hold first, by the door's own check, before any attempt opens and whatever the screen shows:
            # still in force, nothing is tried or typed, even after a redraw or on an unread frame; cleared, the message
            # is due and the door decides that delivery afresh, every check included. The exceptions caught below keep
            # the hold in place. An unreadable record counts as no current failure, so the message is due and the door
            # checks again.
            from . import turn_failure
            try:
                return turn_failure.obstruction(seat, self.store) is None
            except (OSError, ValueError, KeyError):
                return False
        screen = Door(seat).screen()
        return screen is None or screen.text != last  # law: events-not-clocks

    def needs_human(self, seat: Seat, *, release_hold=None, waiting=None) -> None:
        """Observe the standing alarm; the shared owner routes it once per reading. Given the messages the crew seat's
        delivery pass found WAITING, its door's reading is observed for the closed-door bound as well (door_wait)."""
        from . import alarms, program_rollout, turn_failure, unconfirmed_alert
        release_hold = release_hold or program_rollout.fresh_start_hold(seat)
        reason, renewing = release_hold or turn_failure.error_hold(seat), False
        provider_wait = None
        signed = None
        door = reading = None
        if reason is None:
            door = Door(seat)
            reading, reason = door.human_obstruction()
            provider_wait = getattr(reading, 'provider_wait', None)
            from .auth_failure import status as authentication_status, waiting as authentication_waiting
            authentication = authentication_status(seat)
            # A pending renewal stays visible in status; call a person only after its bounded retries.
            renewing = authentication_waiting(authentication)
            signed = signed_out.cause(reason, authentication, renewing)
            reason = None if renewing else authentication or reason
            if not reason:
                detached = pending_delivery.detached(seat)
                if detached:
                    service_wait.defer(self)
                unconfirmed_alert.step(self, seat, detached)
                reason = next(iter(detached), None)
        if not seat.session.human:
            signed_out.observe(self, seat, signed)  # the failover pass moves it to another subscription it names
        if waiting is not None:
            Service.door_wait(self, seat, reading, waiting, busy=bool(getattr(door, 'capture_busy', False)))
        # A door obstruction masks the detached observation; it does not clear
        # that standing reading or change the door alarm's ownership.
        if seat.session.human and release_hold is None:
            from . import human_wake
            with post.reading_pass(store=getattr(self, 'store', None), attempts=getattr(self, 'attempts', None)):
                wake = human_wake.status(seat)
            if wake is not None:
                service_wait.defer(self)
            reason = reason or (wake if human_wake.action_required(seat, wake) else None)
        stalled = None
        if seat.session.human and release_hold is None:
            from . import stalled_turn
            stalled = stalled_turn.alarm(seat)
        if reason is None and stalled is None and door is not None and getattr(door, 'capture_busy', False):
            # A busy capture alone: no reading of the screen this pass, and nothing else to tell. The door's standing
            # alarm, its age, its frame and the provider wait stay as they are; the next pass reads the screen again.
            service_wait.defer(self)
            return
        before = self.told.get(seat.name)
        if reason != before:
            self.told[seat.name] = reason
        door_reason = reason if reason and not reason.startswith(unconfirmed_alert.PREFIX) else None
        if door is not None:  # the frame the door read, where it raised this alarm: evidence only, never a decision
            from . import box_text_frames
            box_text_frames.keep(self, seat, door, reading, door_reason, before)
        body = f'{seat.name} obstructed, {door_reason}' if door_reason else None
        if seat.session.human and release_hold is None:
            # The systems seat's to judge: a report only, never a restart, a wake or any other act. Beside a reason
            # already standing it changes the alarm's words, so a new report says both rather than one hiding it.
            if stalled:
                door_reason = f'{door_reason}; {stalled}' if door_reason else stalled
                body = f'{body}; {stalled}' if body else f'{seat.name}: {stalled}'
        alarms.notify(self, seat.name, seat.session.human, door_reason, body,
                      initial=self.alarm_recipients(seat, door_reason) if door_reason else [],
                      recover_initial=not renewing, ship=seat.ship)
        if provider_wait_reader(getattr(getattr(seat, 'harness', None), 'name', None)):
            from .watch import STALL_SECONDS

            key = list(provider_wait) if provider_wait is not None else None
            alarms.notify(self, seat.name, seat.session.human, key, f'{seat.name}: {PROVIDER_WAIT_ALARM}',
                          channel='provider-wait', ship=seat.ship, delay=STALL_SECONDS)

    def door_wait(self, seat: Seat, reading, waiting, *, busy: bool) -> None:
        """A crew door closed past its bound for a reason that clears by time, with messages waiting, told to the
        systems seats (door_wait). One seat's failure is logged by its kind and never stops the pass or the door's
        own alarm; its journal keeps what stands."""
        from . import alarms, door_wait
        try:
            complete = self.store.inventory_complete() and self.attempts.inventory_complete()
            door_wait.step(self, seat, reading, waiting, complete=complete, busy=busy)
        except ship_locks.Busy:
            service_wait.defer(self)  # a recipient's post is busy: the journal is unchanged and the next pass files it
        except alarms.JournalError:
            self.log('held', step='door-wait', seat=seat.name, reason='alarm journal unreadable; reports held')
        except Exception as error:
            self.log('error', step='door-wait', seat=seat.name, error=type(error).__name__)

    def screen_acted(self, seat, act) -> None:
        """A systems seat's act on a crew seat's screen (acts) has ended pressed or typed: that seat's held delivery is
        tried again at once, through the ordinary door, which reads the screen again (law: one-door). A screen that
        still shows a sign holds again, and its unchanged alarm is not raised twice. Any other outcome, or a seat
        this ship does not name, changes nothing: the held delivery's own retry decides."""
        name = getattr(seat, 'name', seat)
        if (not isinstance(act, dict) or act.get('outcome') not in ('pressed', 'typed') or not isinstance(name, str)
                or name not in self.ship.seats or name in getattr(self.ship, 'forward', {})):
            return
        queue = self.__dict__.setdefault('filed_recipients', {})
        queue.pop(name, None)
        queue[name] = None  # the event queue the service drains next, before any tick (drain_deliveries)

    def alarm_recipients(self, seat: Seat, reason: str) -> list[str]:
        """Immediate recipients for a door or detached delivery alarm."""
        from . import alarms, unconfirmed_alert
        systems = getattr(self, 'systems_recipients', None)
        up = systems(seat) if systems is not None else Service.systems_recipients(self, seat)
        return alarms.recipients(self, seat.name, seat.session.human, up=up,
                                 desk_now=reason.startswith(unconfirmed_alert.PREFIX))

    def write_bound_floor(self) -> None:
        """A seat stopped by its disk's free-space floor is told to the desk and the systems seats at once, by the
        alarm road a held seat's selection takes; the hold's lift clears it. The write-bound thread only writes holds."""
        from . import alarms, write_bound
        for spec in self.ship.seats.values():
            try:
                words = write_bound.floor_reason(self.runtime, spec.name)
                alarms.notify(self, spec.name, self.ship.session_of(spec).human, words,
                              f'{spec.name}: {words}' if words else None, channel='write-bound-floor',
                              desk_now=True, up=self.systems_recipients(spec))
            except ship_locks.Busy as busy:
                self.log('skipped', step='write-bound-floor', seat=spec.name, reason=str(busy))
            except Exception as error:  # one seat's alarm never keeps the others'
                self.log('error', step='write-bound-floor', seat=spec.name, error=repr(error))
            self.jail_sweep_alarm(spec)

    def jail_sweep_alarm(self, spec) -> None:
        """A stray sandbox the sweep ended is told to the systems seats, by the same alarm road; a second within a day
        goes to security as well, as a sign that the seats' sandboxes want a scope of their own."""
        from . import alarms, jail_end
        try:
            key, words, second = jail_end.alarm(self.runtime, spec.name)
            told = self.systems_recipients(spec)
            if second:
                told += [other.name for other in self.ship.seats.values()
                         if other.role == 'security' and other.name != spec.name and other.name not in told]
            alarms.notify(self, spec.name, self.ship.session_of(spec).human, key, words, channel='jail-sweep',
                          initial=told)
        except ship_locks.Busy as busy:
            self.log('skipped', step='jail-sweep-alarm', seat=spec.name, reason=str(busy))
        except Exception as error:  # one seat's alarm never keeps the others'
            self.log('error', step='jail-sweep-alarm', seat=spec.name, error=repr(error))

    def systems_recipients(self, seat: Seat) -> list[str]:
        """Prefer up local systems seats, with the proved tender as fallback."""
        from . import alarms
        return alarms.systems(self, seat.name)

    def model_differences(self) -> None:
        from . import model_mismatch, request_queue
        if not hasattr(self, 'model_records'):
            self.model_records = model_mismatch.RecordModels()
        for seat in self.resolved_seats():
            try:
                model_mismatch.step(self, seat, request_queue.pending_model)
            except ship_locks.Busy as busy:
                self.log('skipped', step='model-mismatch', seat=seat.name, reason=str(busy))
            except Exception as error:
                self.log('error', step='model-mismatch', seat=seat.name, error=repr(error))

    def _up(self, name: str) -> bool:
        try:
            return self.seat(name).is_up
        except ShipError:
            return False  # an unresolved or unconfirmed launch is not a seat that can take the alarm

    def deliver(self, seat: Seat, messages: list[post.Message], resend: bool = False) -> str:
        from . import lifecycle

        try:
            with lifecycle.claim(self.runtime, seat.name):
                return self._deliver_claimed(seat, messages, resend)
        except lifecycle.Busy as error:
            if not resend:
                from . import delivery_wait
                for message in messages:
                    delivery_wait.note(self, seat.name, message, 'seat busy')
            return str(error)

    def _deliver_claimed(self, seat: Seat, messages: list[post.Message], resend: bool = False,
                         carried_head: str | None = None) -> str:
        """One seat's batch, with its existing lifecycle claim already held. ``carried_head``: the standing-orders
        head an earlier typing of this one message held (the door's one look retypes it with it)."""
        from . import delivery_wait, program_rollout
        if reason := program_rollout.launch_held(seat):
            if not resend:
                for message in messages:
                    delivery_wait.note(self, seat.name, message, 'launch held')
            return f'{seat.name}: delivery held ({reason})'
        if resend:
            from . import paste_refusal
            door = _unreserved_door(seat)
            screen = door.screen()
            if reading := door.initial_obstruction(screen):
                return f'{seat.name}: {reading}'
            if len(messages)==1 and (reason:=paste_refusal.refused(seat,post.typed(messages),screen)):
                return f'{messages[0].short} to {seat.name} · withheld: {reason}'
            pending_delivery.explicit_resend(self, seat, messages, screen)
            from .delivery_boundary import message_held
            messages = [message for message in messages if not message_held(self.runtime, seat.name, message.id)]
        latest = self.attempts.last_results(seat.name)
        ordered = sorted(messages, key=lambda message: latest.get(message.id) == "withheld")
        automatic = not resend and getattr(self, 'delivery_ready', False)
        if automatic:
            deadline = time.monotonic() + MAIL_CHECK_SECONDS
            tried = self.batch_tried.pop(seat.name, set())
            if tried:
                # A held first item can remain due. Finish the sweep before trying it again.
                tried.intersection_update(message.id for message in ordered)
                ordered = [message for message in ordered if message.id not in tried]
        lines = []
        for index, message in enumerate(ordered):
            lines.append(self._deliver_current(seat, message, resend, carried_head))
            reading = _unreserved_door(seat).reading()
            if not reading.open and reading.clears != "dismissable":
                if not resend:  # the rest wait on this same reading (delivery_wait, in memory only)
                    for later in ordered[index + 1:]:
                        delivery_wait.note(self, seat.name, later, delivery_wait.door_word(reading))
                break  # an occupied or uncertain door holds every remaining item
            if automatic and index + 1 < len(ordered):
                tried.add(message.id)
                another = len(self.filed_recipients) > int(seat.name in self.filed_recipients)
                if another or time.monotonic() >= deadline:
                    # Only queue the continuation here. Exit the claim before filing or opening any door.
                    self.batch_tried[seat.name] = tried
                    self.filed_recipients.pop(seat.name, None)
                    self.filed_recipients[seat.name] = None
                    break
        return "\n".join(lines)

    def _deliver(self, seat: Seat, message: post.Message, resend: bool = False) -> str:
        """One isolated transport, journaled before typing."""
        from . import lifecycle

        try:
            with lifecycle.claim(self.runtime, seat.name):
                return self._deliver_current(seat, message, resend)
        except lifecycle.Busy as error:
            return str(error)

    def _deliver_current(self, seat: Seat, message: post.Message, resend: bool = False,
                         carried_head: str | None = None) -> str:
        """The caller owns the same seat claim as every lifecycle transition."""
        from . import delivery_wait

        def waits(word, end=False):  # in memory only, for the log settled after this delivery (delivery_wait)
            if not resend:
                (delivery_wait.note_end if end else delivery_wait.note)(self, seat.name, message, word)
        if post_notices.delivery_settled(self.store, seat.name, message, resend=resend):
            waits('settled', end=True)
            return f'{message.short} to {seat.name} · settled notice; not delivered'
        from . import pr_screen
        if not pr_screen.admits(self.runtime, seat.name, message.id):
            # A hand's conversation holds an outsider's text while its screen's hold stands: nothing but the screen's
            # own instruction is typed there. The message waits, unread and with no attempt, until the release.
            waits('screening')
            return f'{message.short} to {seat.name} · waits: {pr_screen.SCREENING}'
        from . import hand_door, program_rollout
        if held := hand_door.held(seat, self.store, getattr(self, 'attempts', None), message):
            # A hand holds one order at a time: what does not belong to its order in hand waits, unread and with
            # no attempt, for the report on it and the fresh start that carries the next (hand_door).
            waits('hand order')
            return f'{message.short} to {seat.name} · {held}'
        if program_rollout.fresh_candidate_delivery_wait(seat, self.store, getattr(self, 'attempts', None), message):
            waits('program release')
            return f'{message.short} to {seat.name} · waits: its order starts on the next program release'
        door = _unreserved_door(seat)
        speed = message.speed
        reading = door.reading()
        clearable = reading.clears == "dismissable" or (speed == "interrupt" and reading.clears == "time")
        if not reading.open and not clearable:  # the door itself clears a known notice or interrupts; this only spares an attempt file
            waits(delivery_wait.door_word(reading))
            return f"{seat.name}: {reading}"
        with ExitStack() as delivery_scope:
            with post.admission(self.runtime, seat.name):
                if post_notices.delivery_settled(self.store, seat.name, message, resend=resend):
                    waits('settled', end=True)
                    return f'{message.short} to {seat.name} · settled notice; not delivered'
                from . import compaction, fresh_handoff, render_lend
                # A claim can span a batch. A render declared mid-batch holds
                # the next message before any new attempt opens.
                if render_lend.held(self.runtime, seat.name) and not pending_delivery.retyping(seat.name, message.id):
                    waits('delivery hold')
                    return f'{seat.name}: waiting for the render to return its model card'
                if fresh_handoff.blocks_delivery(self.runtime, message):
                    waits('next conversation')
                    return f'{seat.name}: handoff waits for the next conversation'
                if post.successor_only(self.runtime, self.store, message):
                    waits('successor handoff')
                    return f'{seat.name}: its handoff waits for its fresh start; it is not typed'
                if post.self_reply(message):
                    return f'{message.short} to {seat.name} · {SELF_REPLY}'
                reserved, transitioning = compaction.withheld(self.runtime, seat.name)
                if transitioning or message.id in reserved:
                    waits('reserved')
                    return f"{seat.name}: compaction handoff/transition reserved; held for successor"
                from . import delivery_hold  # read under the same admission that armed it: no attempt is opened
                if message.id in delivery_hold.handoffs(self.runtime, seat.name):
                    waits('successor handoff')
                    return f'{seat.name}: its handoff waits for its fresh start; it is not typed'
                # The one look of an attempt already open goes on: it was in flight before any hold.
                if (not pending_delivery.retyping(seat.name, message.id)
                        and delivery_hold.holds(self.runtime, self.store, seat.name, message, now=post.now())):
                    waits('delivery hold')
                    return f'{message.short} to {seat.name} · {delivery_hold.HELD_DETAIL}'
                if not pr_screen.admits(self.runtime, seat.name, message.id):  # a hold set since the first look
                    waits('screening')
                    return f'{message.short} to {seat.name} · waits: {pr_screen.SCREENING}'
                if held := hand_door.held(seat, self.store, getattr(self, 'attempts', None), message):  # read again under admission
                    waits('hand order')
                    return f'{message.short} to {seat.name} · {held}'
                if program_rollout.fresh_candidate_delivery_wait(seat, self.store, getattr(self, 'attempts', None), message):
                    waits('program release')
                    return f'{message.short} to {seat.name} · waits: its order starts on the next program release'
                if (message.obligation and not resend and not pending_delivery.retyping(seat.name, message.id)
                        and not post_notices.still_selected(self.store, seat.name, message)
                        and self.attempts.settle_replies(self.store, seat.name, [message])):
                    waits('replied', end=True)
                    return f'{message.short} to {seat.name} · already replied'
                bound = pending_delivery.current_identity(seat)
                if bound is None:
                    waits('identity unproved')
                    return f'{seat.name}: current pane/process/launch unproved; message waits unread'
                # Read mutable history before the first delivery write, while TERM
                # may still exit immediately. Keep attempt creation through submit together.
                history = self.attempts.for_message(message.id)
                if not resend and post.delivery_attempt_pass(self.runtime) is not None:
                    if not self.attempts.inventory_complete():
                        waits('inventory incomplete')
                        return f'{message.short} to {seat.name} · current attempt inventory incomplete; delivery waits'
                    if history and post.attempt_holds_delivery(history[-1].result):
                        waits('attempt holding')
                        return f'{message.short} to {seat.name} · current attempt holds delivery'
                delivery_scope.enter_context(shutdown.transaction_scope(self))
                attempt = self.attempts.open(message, seat.name, bound['pane'], bound['pid'], bound['launch'])
                text = post.typed([message], second=(message.id,) if resend else ())  # a resend says it is one
                # A change to the seat's standing orders since it last read them rides at the head of this message,
                # typed with it as one input: the box check and the record's confirmation both take this whole text,
                # and every matcher reads the message past the head (input_receipt.without_brief_head).
                from . import brief_change
                changed = None
                if carried_head:
                    # The one look types again exactly what the first typing carried, head included; the brief it
                    # told of was marked told then, and a later change waits for the next message.
                    text = post.line_ends(carried_head) + text
                elif seat.spec.role != 'hand' and (changed := brief_change.head(self.runtime, seat.name)):
                    text = post.line_ends(changed[0]) + text  # typed as the message is: no line ends in a space
                try:
                    proof = pending_delivery.Proof.begin(seat, attempt, text, before_paste=True, attempt_history=history)
                except pending_delivery.NoCurrentLaunch as error:
                    self.attempts.close(attempt, 'withheld', 'launch ended before reservation; no input typed')
                    waits('withheld')
                    return str(error)
            delivery = door.deliver(text, speed, proof=proof)
            if proof:
                proof.finish(delivery.result)
            detail = delivery.detail + (" · resend" if resend else "")
            self.attempts.close(attempt, delivery.result, detail)
            if not resend:  # a final result ends a wait; withheld waits on; any other result ends nothing
                delivery_wait.note_attempt(self, seat.name, message, delivery.result)
            if changed and delivery.result != "withheld":
                told_errors = self.__dict__.setdefault('brief_told_errors', {})  # the last failure per seat, logged once
                try:
                    brief_change.mark(self.runtime, seat.name, changed[1])  # typed: the seat has been told
                except OSError as error:
                    # As the watch and the launch: left untold, the next message carries the head once more, and
                    # the delivery below is still logged. Never lost, never raised out of a delivery.
                    if told_errors.get(seat.name) != str(error):
                        told_errors[seat.name] = str(error)
                        self.log('error', step='brief-told', seat=seat.name, error=str(error))
                else:
                    told_errors.pop(seat.name, None)
            if delivery.result == "withheld":
                key = attempt.message, seat.name
                if detail.startswith('held: '):
                    self.withheld.pop(key, None)  # a record can clear a turn hold while the screen stays the same
                elif getattr(delivery, 'hold', None) == TURN_FAILURE_HOLD:
                    # Named by the door's decision itself, never read from its words: it replaces any earlier memory.
                    self.withheld[key] = TURN_FAILURE_WITHHELD
                else:
                    # The frame the withholding itself was decided on, never a later capture: a redraw between the
                    # two (a box finishing its drawing) would otherwise be the frame every later retry waits to see
                    # change. A withholding decided before any frame was read (a hold, a stopping service, a refused
                    # payload) keeps the frame seen now, as before: its retry still waits for a change, not a tick.
                    # A frame that could not be read is remembered as none, never as an empty screen.
                    refused = getattr(door, 'refused_frame', None)
                    read, screen = refused() if refused is not None else (False, None)
                    if not read:
                        screen = door.screen()
                    self.withheld[key] = screen.text if screen is not None else UNREAD_FRAME
            self.log("delivery", seat=seat.name, messages=[message.id], speed=speed, result=delivery.result, detail=detail)
            return f"{message.short} to {seat.name} · {delivery.result}: {detail}"

    def fleet_post(self) -> None:
        from . import fleet_post
        try:
            errors = fleet_post.run(self.ship, self.store, worklist=self.fleet_exports)
            path = self.runtime / 'post' / 'transport-holds.json'
            if errors:
                fleet_post.prepare_outbound(self.runtime)
                text = json.dumps(errors, sort_keys=True) + '\n'
                if not path.exists() or path.read_text() != text:
                    fleet_post.replace_status(path, text)
            else:
                try:
                    path.lstat()
                except FileNotFoundError:
                    pass
                else:
                    path.unlink(missing_ok=True)
        except BaseException:
            self.fleet_exports.certificate = None
            raise

    def views(self) -> None:
        """Each jailed seat's view of the post, after the inboxes and before any delivery types a message to it, from
        one snapshot of the store for the pass. A view no seat should have is removed: its seat is no longer declared
        and its folder is gone, or is no longer jailed and is not still running in a jail. One seat's failure
        never stops the others'."""
        from . import post_view
        try:
            snapshot = post_view.Snapshot(self.runtime)
        except Exception as error:
            self.log("error", step="views", error=repr(error))
            return
        for name in post_view.seats(self.runtime):
            try:
                if not self._view_kept(name):
                    post_view.remove(self.runtime, name)
                    self.log("view-removed", seat=name)
            except Exception as error:
                self.log("error", step="views", seat=name, error=repr(error))
        self._refresh_views(self._viewed_seats(), snapshot)

    def _viewed_seats(self) -> list[str]:
        """The declared seats whose view of the post the service keeps: a jailed seat, or one whose view stands."""
        from . import post_view
        return [name for name, spec in self.ship.seats.items()
                if self.ship.jailed(spec) or post_view.folder(self.runtime, name).is_dir()]

    def _refresh_views(self, names, snapshot=None) -> None:
        """Refresh these seats' views from one snapshot of the store; one seat's failure never stops the others'."""
        from . import post_view
        if snapshot is None:
            try:
                snapshot = post_view.Snapshot(self.runtime)
            except Exception as error:
                self.log("error", step="views", error=repr(error))
                return
        for name in names:
            try:
                post_view.refresh(self.runtime, name, snapshot)
            except Exception as error:
                self.log("error", step="views", seat=name, error=repr(error))

    def _view_kept(self, name: str) -> bool:
        spec = self.ship.seats.get(name)
        if spec is None:
            # A temporary seat (a check's) is undeclared: its folder stands from before its launch until its teardown
            # proves its program ended, and while it stands the jail may hold the view. No lock is taken to know it.
            return (self.runtime / "seats" / name).is_dir()
        if self.ship.jailed(spec):
            return True
        seat = self.seat(name)
        launched = seat.launched()
        from . import sandbox
        return launched is not None and sandbox.seats_hidden(launched.argv) is not False and seat.is_up

    def inboxes(self) -> None:
        from . import service_inbox
        with Service.timings(self).inbox_sample() as sample:
            service_inbox.refresh(self, sample)

    def file_drops(self) -> None:
        """File each seat's drop. The service sets the sender from the folder; a refusal is held and logged once.

        Then the view of each viewed seat whose drop a message left is refreshed at once, in the same step: a jailed
        seat sees the post only through its view, so a message it just posted is in its drop or in its view, never
        in neither until the pass's views step. Only those seats, and only when a message left: a pass that files
        nothing of theirs reads no store listing for it."""
        try:
            before = {name: self._drop_names(name) for name in self._viewed_seats()}
        except Exception as error:  # the views never stop the filing; the pass's views step still refreshes them
            self.log("error", step="views", error=repr(error))
            before = {}
        for folder, reason in post.file_drops(self.store, self.ship, filing=self.drop_filer):
            # Its words from the seat's own facts: a fresh start that has succeeded is never told as still waiting.
            self.log("drop-held", folder=folder, reason=post.drop_event_reason(self.runtime, folder, reason))
        left = [name for name, names in before.items() if names - self._drop_names(name)]
        if left:
            self._refresh_views(left)
        self._take_thread_reads()

    def _take_thread_reads(self) -> None:
        """Receipt what each seat's qd thread claims it printed whole: the service, unjailed, writes the receipt into
        the seat's trusted folder, which no jail sees. A seat with no claim costs one lstat. A claim that cannot be
        taken is logged once while it stands (post_reads.refused); so is an error of the take itself, here."""
        from . import post_reads
        logged = self.__dict__.setdefault("thread_read_errors", {})
        for name in self.ship.seats:
            try:
                post_reads.take(self.runtime, name, lambda name=name: (
                    message.id for message in self.store.all() if name in (message.sender, message.to)))
            except Exception as error:  # one seat's claim never stops the filing of another's; logged once
                if logged.get(name) != repr(error):
                    logged[name] = repr(error)
                    self.log("error", step="thread-reads", seat=name, error=repr(error))
                continue
            logged.pop(name, None)

    def _drop_names(self, seat: str) -> set[str]:
        """The names in a seat's drop, by the post folder's no-follow listing, bounded as the filing's own window is,
        so a flooded drop costs no more here than there; none when it cannot be read."""
        try:
            return {name for name, _ in post_dir.list_children(self.runtime / "post" / "drop" / seat,
                                                               limit=post.DROP_MAX_FILES)}
        except (OSError, ShipError):
            return set()

    def groups(self) -> None:
        """Recover fixed group copies and publish one all-filed or failure notice."""
        from . import group_post, structure_outcome
        changed = group_post.advance(self.ship, self.store,
                                     lambda name, copy: group_post.member_failure(self, name, copy),
                                     outcomes=lambda name, copy: structure_outcome.observe(self, name, copy))
        for request, reason in changed:
            self.log('group-held', request=request, reason=reason)


    def log_claim_settlement(self, path, data, meta, *, answered):
        self.log('request-settled', request=path.stem, seat=data.get('seat'),
                 kind=data['kind'], answer=meta.get('terminal'), prior_answer=answered, claimer=meta.get('claim_owner'),
                 before_service_start=meta.get('claim_before_start'))

    def settle_attempt(self, path, proof) -> bool:
        """The service alone saves a counted attempt's outcome, before its answer. True where it could not be saved:
        the caller then keeps the queue's metadata as the attempt's last evidence (read as unknown), and replays
        nothing. An answer that is no counted attempt's saves nothing and returns False."""
        from . import refresh_attempts
        try:
            owed = refresh_attempts.settle(self.runtime, path, proof)
            if owed is not None:  # its notice is still owed: posted by a later pass (refusal_notices)
                pending = getattr(self, 'refusal_pending', None)
                if pending is not None:
                    pending.add(owed)
            return False
        except Exception as error:
            self.log('error', step='refresh-attempt', request=path.name, error=type(error).__name__)
            return True

    def finish_request_terminal(self, path, data, meta, *, restarted=False):
        from . import request_queue
        try:
            path.with_suffix('.done').lstat()
            answered = True  # the answer was published already; keep it, even if it is unreadable now
        except FileNotFoundError:
            answered = False
        selection = selection_outcome.REQUEST.fullmatch(path.stem)
        needs_answer = not answered and 'terminal' not in meta
        counted = None
        # Every pass settling a tracked selection checks its counted start, including
        # a saved terminal intent without a published answer. Legacy recovery is unchanged.
        if 'counted_move' in meta and (selection or restarted and needs_answer):
            from . import queued_subscription
            counted = queued_subscription.outcome(self, path, data, meta)
        if restarted and (selection or needs_answer):
            if needs_answer:
                unknown = request_queue.SELECTION_INTERRUPTED if selection else request_queue.RESTART_SETTLEMENT
                meta['terminal'] = counted or unknown
            meta['settlement'] = 'service-restarted'
            request_queue.save_metadata(path, meta)  # keep the interruption across a retry
        if 'terminal' in meta:
            proof = meta['terminal']
            if not isinstance(proof, str) or not proof:
                raise ShipError('request retirement intent unknown; retained')
            Service.complete_request_notice(self, path, data, meta, proof)
        if selection:
            owed = selection_outcome.record(path, data, meta, meta.get('terminal'), counted=counted,
                                             interrupted=meta.get('settlement') == 'service-restarted',
                                             store=getattr(self, 'store', None))
            pending = getattr(self, 'selection_notices', None)
            if owed and pending is not None:
                pending.add(path.stem)
        unsaved = Service.settle_attempt(self, path, meta['terminal']) if 'terminal' in meta else False
        if answered:
            request_queue.retire(path, clear_claim=True, keep_metadata=unsaved)
        else:
            request_queue.settle(path, meta['terminal'], clear_claim=True, kind=data['kind'], keep_metadata=unsaved)
        if restarted or meta.get('settlement') == 'service-restarted':
            self.log_claim_settlement(path, data, meta, answered=answered)

    def settle_stale_claims(self) -> bool:
        """On startup, finish dead service claims without ever dispatching them."""
        from . import request_queue
        self.stale_claims_pending = False
        if not (self.runtime / 'requests').exists():
            return True  # an absent queue has no claims; do not create a new arrival-watch target
        with request_queue.coordination(self.runtime, wait=False) as owned:
            if not owned:
                self.stale_claims_pending = True
                return False
            for path in sorted((self.runtime / 'requests').glob('*.json')):
                try:
                    start = getattr(self, 'claim_service_start', None)
                    if not request_queue.stale_claim(path, service_start=start):
                        continue
                    meta = request_queue.metadata(path)
                    data = request_queue.load(path)
                    # All dispatch branches claim here except the installer's durable, resumable rebrief.
                    # Even a control continuation can still send a dialog key, so no dispatch follows a dead claim.
                    if 'claim_owner' not in meta:
                        meta['claim_before_start'] = dict(start,
                            claim_ctime_ns=path.with_suffix('.claimed').lstat().st_ctime_ns,
                            margin_ns=post.POST_TIMESTAMP_TICK_NS)
                    Service.finish_request_terminal(self, path, data, meta, restarted=True)
                except FileNotFoundError:
                    continue
                except (OSError, ValueError, TypeError, ShipError) as error:
                    self.stale_claims_pending = True
                    self.log('error', step='stale-request-claims', request=path.name, error=repr(error))
        return True  # failed individual settlements retain claims; healthy requests may still run

    @resting_failover.reading_pass()
    def requests(self) -> None:
        """Each request answered alone, in arrival order: none keeps a later one waiting.

        A rebrief persists its intent and posts each notice once, so one that fails stays to be tried
        again; its error is raised once every other request has had its answer, and the tick logs it.
        """
        from . import request_queue
        Service.prune_request_notices(self)
        paths = [path for path in request_queue.arrival_paths(self.runtime) if path is not None]
        self._requests(paths)
        Service.refusal_notices(self)
        selection_outcome.notices(self)
        Service.override_outcomes(self)
        if getattr(self, 'rest', None) is not None:
            for path in paths:
                try:
                    path.lstat()
                except FileNotFoundError:
                    continue
                service_wait.defer(self)
                break  # an unreadable path raises to the ordinary duty error handler

    def _requests(self, paths, *, kinds=None) -> bool:
        """The one claim/dispatch/settlement path; False defers a busy quick candidate."""
        if getattr(self, 'stale_claims_pending', False) and not self.settle_stale_claims():
            return False  # no dispatch can overtake a busy startup settlement
        retry = []
        for path in paths:
            from . import request_queue
            with ExitStack() as ownership:
                if not ownership.enter_context(request_queue.coordination(self.runtime, wait=False)):
                    if kinds is not None:
                        return False
                    continue  # owner busy: defer without delaying the remaining service duties
                if not path.exists():
                    continue
                data = None
                try:
                    claim = path.with_suffix(".claimed")
                    try:
                        claim.lstat()
                        claimed = True
                    except FileNotFoundError:
                        claimed = False
                    try:
                        data, meta = request_queue.load(path), request_queue.metadata(path)
                    except (OSError, ValueError, TypeError, ShipError):
                        if claimed:
                            continue  # unreadable request evidence cannot end an existing claim
                        raise
                    if data['kind'] != 'select' and selection_outcome.REQUEST.fullmatch(path.stem):
                        raise selection_outcome.Conflict('selection request kind changed')
                    if kinds is not None and (data['kind'] not in kinds
                                              or not (request_queue.quick(data, meta) or self._quick_act(data))):
                        continue  # other requests wait for the full step
                    if ('terminal' in meta or (claimed and selection_outcome.REQUEST.fullmatch(path.stem)
                                                and request_queue.owns_control_claim(path, meta)
                                                and request_queue._answered(path))):
                        if data.get('kind') not in request_queue.SEAT_KINDS and meta.get('settlement') != 'service-restarted':
                            raise request_queue.RequestHold('terminal', 'request retirement intent unknown; retained')
                        try:
                            Service.finish_request_terminal(self, path, data, meta)
                        except selection_outcome.Conflict:
                            raise
                        except (OSError, ValueError, TypeError, ShipError):
                            raise request_queue.RequestHold('terminal', 'request retirement unavailable; intent retained') from None
                        continue  # recover cancellation/supersession without ever dispatching it
                    if data.get('kind') == 'refresh' and getattr(self, 'rest', None) is not None:
                        from . import handoff_refresh
                        remaining = handoff_refresh.remaining(meta.get('created_at'))
                        if remaining is not None and remaining > 0:
                            service_wait.defer(self, at=time.monotonic() + remaining)
                    if kinds is not None and data['kind'] in request_queue.INTERACTIVE and self.quick_act_started:
                        self.quick_deferred_acts[path] = data['seat']
                        continue  # recheck authority and same-seat order next slice, before claiming
                    from . import queued_subscription
                    if data['kind'] == 'select' and 'counted_move' in meta:
                        if claimed:
                            try:
                                queued_subscription.finish(self, path, data, meta)
                            except (OSError, ValueError, TypeError, ShipError):
                                raise request_queue.RequestHold('terminal', 'subscription outcome held') from None
                        continue  # never dispatch a move already taken by a counted start
                    selection = queued_subscription.pair(self, path, data, meta)
                    if selection is not None and selection.path == path:
                        continue  # the following counted request decides the two together
                    if (kinds is not None and selection is None
                            and (data['kind'] in ('refresh', 'relaunch', 'press', 'type', *request_queue.STALL_KINDS)
                                 or data['kind'] == 'submit' and data.get('seat') in self.quick_deferred_acts.values())
                            and (ahead := request_queue.earlier_waiting(self.runtime, path, data))):
                        # This pause saw it and left it. A refresh is refused when next reached (handoff_refresh.act),
                        # never applied later. Other requests wait their turn.
                        # The full step keeps this seat's requests in their arrival order.
                        if data['kind'] == 'refresh':
                            self.__dict__.setdefault('refresh_passed_over', {}).setdefault(path.name, ahead)
                        continue
                    if 'control_confirmation' in meta and not request_queue.owns_control_claim(path, meta):
                        continue  # only the original service can observe and advance its continuation
                    try:
                        continuation = request_queue.control_continuation(path, data, meta)
                    except (OSError, ValueError, TypeError, ShipError):
                        raise request_queue.RequestHold('control-confirmation',
                                                       'control continuation unknown; retained without retyping') from None
                    if continuation is None and claimed:
                        continue  # an earlier action may have run; never replay an ambiguous claim
                    raw = path.read_text()
                    if continuation is None and not request_queue.supersede(self.runtime, path, data):
                        continue
                    meta = request_queue.metadata(path)  # supersession may add retired identities
                    interactive = data['kind'] in request_queue.INTERACTIVE
                    first_dispatch = interactive and not meta.get('act_dispatched')
                    if first_dispatch:
                        meta['act_dispatched'] = True  # persist with the claim, including across held retries
                    if continuation is None and data.get("kind") != "rebrief":
                        request_queue.claim(path, raw, meta)  # before dispatch: preserve owner and immutable payload
                        if data.get('kind') == 'relaunch':
                            from . import refresh_attempts
                            try:  # the service's first write of a counted attempt: its binding, phase claimed
                                refresh_attempts.claimed(self.runtime, path, meta, data)
                            except Exception:
                                pass  # the claimed queue entry stays its pending identity; its answer settles it
                    # The durable claim excludes cancellation/supersession while dispatch runs.
                    # A seat transition must never hold the global request coordination lock.
                    ownership.close()
                    try:
                        self.request_wait = None
                        self.request_own = False  # set only by relaunch_request, from the recorded proof
                        self.request_metadata = meta
                        self.request_path = path
                        if interactive and kinds is not None:
                            self.quick_act_started = True
                        if first_dispatch:
                            request_queue.act_timing(path, data['kind'], 'dispatched')
                        with queued_subscription.dispatch(selection):
                            answer = self.answer(data)
                    except request_queue.RequestHold:
                        raise
                    except SelectionError as error:
                        self.hold_selection(error)
                        reason = str(error) if isinstance(error, SelectionChanging) else 'seat selection unknown or held'
                        request_queue.hold(path, meta, 'selection', reason)
                        if 'control_confirmation' not in meta:
                            self.clear_request_claim(claim)
                        continue  # this request stays held; later healthy-seat requests still run
                    except TransitionBusy:
                        # Its relaunch ended nothing: the request is not used up. It waits, its reason shown, and the
                        # next pass weighs it again from the start, its quiet moment included.
                        answer, self.request_wait = None, ('post-busy', REQUEST_BUSY)
                    except ShipError as error:
                        if isinstance(data, dict) and data.get("kind") == "rebrief":
                            raise  # an immutable notice conflict must retain the rebrief's durable baseline/notices
                        answer = f"refused: {error}"  # a refusal is an answer: its asker reads why
                    Service.tell_held(self, data, meta, answer)  # by the class: a stand-in service has no method of its own
                    Service.note_refused_fresh(self, data, meta, answer)
                    if answer is None:
                        if isinstance(data, dict) and data.get('kind') in request_queue.SEAT_KINDS:
                            # No hold was measured on this pass: say so, and let the next measured hold replace it.
                            dimension, reason = self.request_wait or ('undecided', 'the service has not yet measured '
                                                                       'what the request waits for')
                            request_queue.hold(path, meta, dimension, reason)
                        if 'control_confirmation' not in meta:
                            self.clear_request_claim(claim)
                        continue  # not yet: the request waits for the seat's turn to end
                    # The final name is the client's completion signal, never an open writer.
                    retired = meta.get('retired')
                    if retired:
                        answer += f'; retired pending {data["kind"]} request(s): {", ".join(retired)}'
                    Service.complete_request_notice(self, path, data, meta, answer, dispatched=True)
                    unsaved = Service.settle_attempt(self, path, answer)
                    published = request_queue.answer(path, answer)
                    if interactive:
                        self.pass_had_work = True
                        request_queue.act_timing(path, data['kind'], 'answered', at=published)
                    else:
                        from . import tended_access
                        self.log("request", **data, **tended_access.logged(data, meta), answer=answer)
                    request_queue.retire(path, keep_metadata=unsaved)
                    self.clear_request_claim(claim)
                except selection_outcome.Conflict:
                    self.log('error', step='selection-outcome', request=path.name, error='inconsistent or unavailable')
                    continue
                except request_queue.RequestHold as hold:
                    try:
                        request_queue.hold(path, meta, hold.dimension, str(hold))
                    except Exception as error:
                        self.log('error', step='request-hold', request=path.name, error=repr(error))
                    continue  # an unproved order never archives one candidate and admits its sibling
                except Exception as error:
                    if isinstance(data, dict) and data.get("kind") == "rebrief":
                        retry.append(error)
                    else:
                        try:
                            self.failed_request(path, error)
                        except Exception as failure:
                            try:
                                self.log("error", step="requests", request=path.name, failure_handling=True,
                                         error=repr(failure), trace=traceback.format_exc())
                            except Exception:
                                pass  # the surviving claim stays visible in status even when the log cannot be written
                    continue
        if retry:
            raise retry[0]
        return True

    def complete_request_notice(self, path, data, meta, proof, *, dispatched=False):
        """Only the service promotes a told relaunch's terminal intent to trusted evidence."""
        if data.get('kind') != 'relaunch' or not meta.get('told'):
            return
        from . import request_queue
        if dispatched:
            # This argument is supplied only at the service's own dispatch return,
            # never from a request field or a recovered terminal intent.
            state = 'retired' if proof.startswith(('refused:', 'failed:', 'settled without applying:')) else 'applied'
        else:
            state = 'withdrawn' if meta.get('notice_terminal_state') == 'withdrawn' else 'retired'
        meta['terminal'], meta['notice_terminal_state'] = proof, state
        try:
            request_queue.save_metadata(path, meta)  # a receipt retry must never dispatch the act again
            request_queue.record_notice_completion(path, data, meta, state)
        except (OSError, ValueError, TypeError, ShipError):
            raise request_queue.RequestHold('notice-receipt', 'trusted request receipt unavailable; terminal intent retained') from None

    def refusal_notices(self):
        """Post the notices still owed to seats whose own fresh start was refused (refresh_attempts.deliver_owed): the
        same report under its saved id, never a second. Recovery: the attempts folder is listed until a listing
        succeeds, and each seat in it is looked at (refresh_attempts.unposted) until one look reads every record; a
        seat looked at in full is never read again by this service. After that only the attempts this service's own
        settlement left owed (settle_attempt) are read, one record each. One that cannot be posted is logged by
        attempt name alone and stays owed; its outcome line says it is not yet posted."""
        from . import refresh_attempts
        declared = getattr(getattr(self, 'ship', None), 'seats', None)
        if not declared or getattr(self, 'runtime', None) is None:
            return  # no declared seat to owe a notice to (a service or stand-in built without its ship)
        pending = getattr(self, 'refusal_pending', None)
        if pending is None:
            pending = self.refusal_pending = set()
        unlooked = getattr(self, 'refusal_unlooked', None)
        if unlooked is None:  # the folder not yet listed: listed again on every pass until it is
            try:
                listed = os.listdir(Path(self.runtime) / 'post' / 'refresh-attempts')
            except FileNotFoundError:
                listed = []
            except OSError as error:
                listed = None
                self.log('error', step='refresh-attempt-notice', error=type(error).__name__)
            if listed is not None:
                unlooked = self.refusal_unlooked = {entry for entry in listed if entry in declared}
        for name in sorted(unlooked or ()):
            try:
                owed, complete = refresh_attempts.unposted(self.runtime, name)
            except (OSError, ValueError, ShipError) as error:
                self.log('error', step='refresh-attempt-notice', seat=name, error=type(error).__name__)
                continue
            pending.update((name, attempt) for attempt in owed)
            if complete:
                unlooked.discard(name)
            else:
                self.log('error', step='refresh-attempt-notice', seat=name, error='unreadable-record')
        for name, attempt in sorted(pending):
            try:
                refresh_attempts.deliver_owed(self.runtime, name, attempt)
            except refresh_attempts.NOTICE_FAILURES as error:
                self.log('error', step='refresh-attempt-notice', seat=name, attempt=attempt, error=type(error).__name__)
                continue
            pending.discard((name, attempt))

    def override_outcomes(self):
        """Report the outcomes still owed by systems seats' override stops (override_stop.deliver_outcomes): the same
        report under its saved id, never a second, whether the stop's own path failed to post it, the seat stays down,
        or the stop was made by a direct qd down after this service started. Each pass stats each declared seat's
        record alone; a record is read only when its stamp changed since this service last read it in full, or while
        it still owes a report. No post folder is listed. Under the seat's lifecycle claim, taken without waiting: a
        busy seat is looked at on a later pass. A failure is logged by seat alone and stays owed."""
        from . import lifecycle, override_stop
        declared = getattr(getattr(self, 'ship', None), 'seats', None)
        if not declared or getattr(self, 'runtime', None) is None:
            return
        seen = getattr(self, 'override_seen', None)
        if seen is None:
            seen = self.override_seen = {}
        for name in sorted(declared):
            try:
                stamp = override_stop.stamp(self.runtime, name)
            except OSError as error:
                self.log('error', step='override-outcome', seat=name, error=type(error).__name__)
                continue
            if stamp is None or seen.get(name) == stamp:
                continue
            try:
                with lifecycle.claim(self.runtime, name, wait=0):
                    override_stop.deliver_outcomes(self.runtime, name)
                    if not override_stop.owed(self.runtime, name):
                        seen[name] = override_stop.stamp(self.runtime, name)
            except lifecycle.Busy:
                continue
            except (ShipError, OSError, ValueError) as error:
                self.log('error', step='override-outcome', seat=name, error=type(error).__name__)

    def prune_request_notices(self):
        """After a later canonical launch, terminal receipts no longer carry any evidence."""
        from . import post_notices, request_queue
        store = getattr(self, 'store', None)
        if store is None:
            return
        cache = getattr(store, '_notice_launch_cache', None)
        if cache is None:
            cache = store._notice_launch_cache = post_notices._LaunchCache()
        for name in getattr(getattr(self, 'ship', None), 'seats', {}):
            try:
                if request_queue.notice_stamp(self.runtime, name) == (None,):
                    continue
                records = post_notices.request_records(self.runtime, name, cache=cache)
                launched = post_notices.launched_at(self.runtime, name, cache=cache)
                request_queue.prune_notice_records(self.runtime, name, launched, records=records)
            except (OSError, ValueError, TypeError, ShipError) as error:
                self.log('error', step='request-notice-prune', seat=name, error=type(error).__name__)

    def clear_request_claim(self, claim: Path) -> None:
        claim.unlink(missing_ok=True)

    def failed_request(self, path: Path, error: Exception) -> None:
        """Keep the raw request and trace; an archival/answer failure leaves a visible claim, never a replay."""
        claim = path.with_suffix(".claimed")
        if not claim.exists():
            durable.replace_file(claim, path.read_text())  # malformed input also leaves the active queue on a terminal error
        from . import request_queue
        kind = None
        selection = selection_outcome.REQUEST.fullmatch(path.stem)
        try:
            data = request_queue.load(path)
            kind = data['kind']
            meta = request_queue.metadata(path)
        except (OSError, ValueError, TypeError, ShipError):
            if selection:
                raise  # preserve its claim for recovery
        else:
            Service.complete_request_notice(self, path, data, meta, 'failed: ' + type(error).__name__)
        kept = path.parent / "failed" / path.name
        if kind in request_queue.INTERACTIVE:
            self.log("error", step="requests", kind=kind, error=type(error).__name__)
        else:
            self.log("error", step="requests", request=path.name, error=repr(error), trace=traceback.format_exc())
        # A selection's result must survive the archival rename too. Never replace an answer
        # already visible to its client, including when the original error was in logging.
        if selection:
            if request_queue._answered(path) or 'terminal' in meta:
                Service.finish_request_terminal(self, path, data, meta)
                return
            request_queue.answer(path, f'failed: {error!r}, selection outcome unknown')
        try:
            kept.parent.mkdir(exist_ok=True)
            if kept.exists():
                raise FileExistsError(f"failed request evidence already exists: {kept.name}")
            os.replace(path, kept)
        except OSError as archive_error:
            kept = claim
            self.log("error", step="requests", request=path.name, archive_unavailable=True,
                     error=repr(archive_error), trace=traceback.format_exc())
        try:
            trace = "" if kind in request_queue.INTERACTIVE else " and the service log has the trace"
            proof = f"failed: {error!r}; the request is kept in requests/{kept.relative_to(path.parent)}{trace}"
            unsaved = Service.settle_attempt(self, path, proof)  # its claim still holds the published request
            if not selection:
                published = request_queue.answer(path, proof)
                request_queue.act_timing(path, kind, 'answered', at=published)
            if kept != claim:
                self.clear_request_claim(claim)
                if not unsaved:
                    request_queue.clear_metadata(path)
        except OSError as answer_error:
            self.log("error", step="requests", request=path.name, answer_unavailable=True,
                     error=repr(answer_error), trace=traceback.format_exc())

    def answer(self, data: dict) -> str | None:
        kind = data["kind"]
        from . import tended_access
        # A tended ship's qualified actor is proved here again, for this act and seat, by the tender's declaration.
        refused = tended_access.service_refusal(self, data, getattr(self, 'request_metadata', None))
        if kind == "press" and getattr(self, 'request_path', None) is not None:
            from . import press_outcome
            return press_outcome.dispatch(self, data, refused)
        if refused is not None:
            return refused
        if kind == 'hold-program':
            from . import program_holds
            return program_holds.act(self, data)
        if kind == 'service-sample':
            from . import service_sample
            return service_sample.ask(self, data.get('caller'), data.get('seconds'), data.get('issued_ns'))
        if kind == "profile-status":  # one full status collection of its own, profiled (status_profile)
            from . import status_profile
            return status_profile.ask(self, data.get("caller"))
        if kind == 'rebrief':
            copy = install.installed(self.runtime)
            if copy is None or copy['commit'] != data['commit']:
                return json.dumps(dict(token=data['token'], status='superseded'))
            if self.framework_commit != data['commit']:
                return None  # only the requested installed/running revision may render and announce it
            return self.upgrade_rebrief(data)
        if kind == "stop":
            seat = self.seat(data['seat'])
            from . import compaction
            if compaction.path(self.runtime, seat.name).exists():
                with seat._lifecycle():
                    return Door(seat).interrupt()
            return Door(seat).interrupt()
        if kind == 'refresh':  # the refresh rule's one act, on the handoff the seat posted for this request
            from . import handoff_refresh
            return handoff_refresh.act(self, data)
        if kind == 'fresh-ready':
            from . import compaction
            return compaction.arm(self.seat(data['seat']), data['revision'], data['report'], data['binding'])
        if kind == "resend":
            with post.ordinary_waits():  # main's wait: a resend never waits for a later pass, where it may be stale
                message = self.store.get(data["message"])
                seat = self.seat(message.to)
                from . import compaction, fresh_handoff
                if fresh_handoff.blocks_delivery(self.runtime, message):
                    return f'{seat.name}: handoff waits for the next conversation'
                if post.successor_only(self.runtime, self.store, message):
                    return f'{seat.name}: its handoff waits for its fresh start; it is not typed'
                if post.self_reply(message):
                    return f'{message.short} to {seat.name} · {SELF_REPLY}'
                reserved, transitioning = compaction.withheld(self.runtime, seat.name)
                if transitioning or message.id in reserved:
                    return f"{message.short}: held for the compaction successor"
                from . import delivery_hold
                if message.id in delivery_hold.handoffs(self.runtime, seat.name):
                    return f'{seat.name}: its handoff waits for its fresh start; it is not typed'
                # Refused before anything below can cancel or change an attempt: a resend is never turned blind here.
                if delivery_hold.holds(self.runtime, self.store, seat.name, message, now=post.now()):
                    return delivery_hold.RESEND_HELD.format(short=message.short, seat=seat.name)
                from . import refusal
                if message.id in refusal.excluded(self.runtime, seat.name):
                    return (f"{message.short}: {seat.name}'s provider refused the turn that took this message; "
                            f"it is not typed again (law: one-door); send a reworded message instead")
                if seat.session.human:  # the Office is reached by its watch alone: the message is offered to it again
                    with post.admission(self.runtime, seat.name):  # the hold's own admission decides
                        if post.successor_only(self.runtime, self.store, message):
                            return f'{seat.name}: its handoff waits for its fresh start; it is not typed'
                        if delivery_hold.holds(self.runtime, self.store, seat.name, message, now=post.now()):
                            return f'{message.short} to {seat.name} · {delivery_hold.HELD_DETAIL}'
                        self.attempts.close(self.attempts.open(message, seat.name, None, None, None), "resend",
                                            "re-offered to the watch")
                    from . import inbox_watch
                    if conflict := inbox_watch.conflict(seat):
                        return f"{message.short} re-offered to {seat.name}'s watch; {conflict}"
                    return f"{message.short} re-offered to {seat.name}'s watch; " + ("it prints it now" if post.watch_armed(self.runtime, seat.name) else "no watch is armed yet")
                if not seat.is_up:
                    return f"{message.short}: {seat.name} is down; it is delivered at qd up"
                from .delivery_boundary import message_held
                if message_held(self.runtime, seat.name, message.id):
                    return f"{message.short}: delivery boundary settled; outcome uncertain; never resent"
                return self.deliver(seat, [message], resend=True)
        if kind == "submit":
            return pending_delivery.submit(self, self.seat(data["seat"]))
        if kind in ("press", "type", "set-aside"):  # Systems' acts on what the door cannot settle (law: one-door)
            from . import acts
            seat = self.seat(data["seat"])
            if kind == "press":
                return acts.press(self, seat, str(data["choice"]), data.get("caller"))
            if kind == "set-aside":
                return acts.set_aside(self, seat, str(data["journal"]), data.get("caller"))
            return acts.type_line(self, seat, str(data["line"]), data.get("caller"))
        if kind == "control":
            # The CLI writes the declaration, then queues the control: when that write came after this pass loaded
            # its ship, the service's own ship is read again first, so the control starts from the current
            # declaration and through the service's own seat, its kept continuation included (law: ship-file).
            self.refresh_ship()
            return self.control(self.seat(data["seat"]), data["name"], str(data["value"]))
        if kind in ("release-move", "release-catch-up"):
            from . import program_rollout
            self.refresh_ship()
            return program_rollout.move(self, self.seat(data['seat']), side=data.get('side'), proof=data.get('proof'),
                                        canary=data.get('canary'), after=data.get('after'),
                                        command=self.request_path.stem, catch_up=kind == 'release-catch-up')
        if kind in ('release-unfreeze', 'release-supersede', 'release-settle',
                    'release-depart', 'release-restart-canary'):
            from . import program_rollout
            # Advisory when a caller is supplied. Frontier seats share the operator's access.
            if (getattr(self, 'request_metadata', None) or {}).get('caller') is not None or data.get('caller') is not None:
                return 'refused: release reviews are requested from an operator shell'
            self.refresh_ship()
            review = dict(proof=data.get('proof'), reason=data.get('reason'), command=self.request_path.stem)
            if kind == 'release-settle':
                return program_rollout.settle(self, self.seat(data['seat']), move=data.get('move'),
                                              side=data.get('side'), fresh=data.get('fresh', False), **review)
            if kind == 'release-depart':
                return program_rollout.depart(self, name=data.get('seat'), program=data.get('program'), **review)
            if kind == 'release-restart-canary':
                return program_rollout.restart_canary(self, self.seat(data['seat']), **review)
            action = program_rollout.unfreeze if kind == 'release-unfreeze' else program_rollout.supersede
            return action(self, program=data.get('program'), **review)
        if kind == "relaunch":
            return self.relaunch_request(data)
        if kind == "recover":
            from . import desk_hearing
            return desk_hearing.act(self, self.seat(data['seat']), getattr(self, 'request_metadata', {}) or {})
        if kind == "stall-restart":  # explicit, decided at its first handling: never an ordinary relaunch, never waiting
            from . import stalled_restart
            return stalled_restart.act(self, self.seat(data['seat']), getattr(self, 'request_metadata', {}) or {})
        if kind == "select":  # the seats failover acts on: a seat whose selection is unknown is held, not guessed
            self.refresh_ship()
            name = data['seat']
            seat = next((s for s in self.resolved_seats(retry_changing=name) if s.name == name), None)
            if seat is None:
                return f"{data['seat']} not moved: its pool selection is unknown or held; inspect with qd status"
            return self.select_request(seat, str(data["pool"]), data)
        return f"unknown request {kind!r}"

    def tell_held(self, data, meta, answer) -> None:
        """Tell a seat once, through the post, that a relaunch of it stops at its tool state, and what its own
        word does. Where neither its record nor its screen settles what it has running, the seat itself is the
        one that knows: it lets that end or stops it, or it releases it. A report from the ship, never an
        obligation; one for each request, whether the request still waits or was retired at its turn's end. It
        ends by naming that request, so that a reader can tell when the request, and the report with it, is over.
        A waiting request is told only once the same hold has stood for TELL_HELD_AFTER seconds, by the request's
        own waiting record: a program draws passing hints on its bottom line (a helper that just ended), and a
        request that applies by itself a moment later needs no report and no turn of the seat's. A seat's own
        request that was retired at its turn's end has no later moment, and is told at once. A fresh start that still
        waits is never told: the seat's turn on the report would stale the handoff it waits to carry."""
        wait = getattr(self, 'request_wait', None)
        if (not isinstance(data, dict) or data.get('kind') != 'relaunch' or meta.get('told')
                or not isinstance(wait, tuple) or wait[0] not in ('tools-unknown', 'tools-pending')
                or not isinstance(data.get('seat'), str)):
            return
        # The seat's own only by the proof relaunch_request read for this request, never by the caller it names.
        seat, own = data['seat'], getattr(self, 'request_own', False) is True
        if answer is not None and not (own and answer.startswith('refused:')):
            return  # applied, or refused to another asker, who has the answer
        if answer is None and not data.get('resume'):
            # A fresh start still waiting is never told to the very seat it waits on, whoever asked: the seat's turn on
            # that notice is a later turn, which stales the handoff the start would carry. Its wait stays recorded on
            # the request (its waiting reason) and shows in status and watch; a restart's wait, and the report of an
            # own request refused at its turn's end, are told as before.
            return
        if answer is None:
            standing = meta.get('waiting')
            try:
                since = (datetime.fromisoformat(standing['since'])
                         if isinstance(standing, dict) and (standing.get('dimension'), standing.get('reason')) == wait
                         else None)
            except (KeyError, TypeError, ValueError):
                since = None
            if since is None or since.tzinfo is None or (post.now() - since).total_seconds() < TELL_HELD_AFTER:
                return  # not yet the same hold for long enough: the next pass looks again
        verb, name = ('restart', 'restart') if data.get('resume') else ('fresh', 'fresh start')
        request = getattr(self, 'request_path', None)
        word = (f'give your own word as the last act of a turn: qd {verb} {seat} --release'
                + (f' · request {request.stem}' if request is not None else ''))
        if answer is not None:
            said = (f'your own {name} was not applied: your turn ended with it held · {wait[1]} · ask again once '
                    f'that has ended; or, losing what you have running, {word}')
        else:
            head = (f'your own {name} waits' if own else
                    f"a {name} of this seat, asked by {meta.get('caller') or 'the operator'}, waits")
            said = (f'{head} · {wait[1]} · it applies once that has ended; to apply it without waiting, losing '
                    f'what you have running, {word}')
        try:
            store = getattr(self, 'store', None) or Store(self.runtime)
            meta['told'] = store.new('report', post.SHIP, seat, said).id
        except (OSError, ShipError) as error:
            self.log('error', step='tell-held', seat=seat, error=repr(error))

    @resting_failover.reading_pass()
    def relaunch_request(self, data):
        """The person's later input retires an own restart; framework work waits for the next quiet break.

        Without classified person-input evidence the existing exact-asking-turn rule still decides.
        """
        from . import counted_approval, request_queue
        meta = getattr(self, 'request_metadata', {})
        if not isinstance(meta, dict):
            meta = {}
        # The payload route and the metadata route are compared before either is merged over the other. A marked
        # route is this counted start or a refusal, before require_clear and pin_restart, and never an ordinary
        # relaunch when the ready branch is gone.
        if 'bound_reply' in data or 'posted_reply' in meta or 'self_release' in data:
            # A different seat can ask only on an already published reply. Never
            # put a failed selection back on the ordinary immediate-break path.
            from . import refresh_attempts
            bound = meta.get('posted_reply')
            target = bound.get('target') if isinstance(bound, dict) else None
            standalone = 'self_release' in data
            fields = {'kind', 'seat', 'resume', 'bound_reply'}
            if standalone:
                fields.update(('release', 'self_release'))
            if (data.get('bound_reply') is not True or not isinstance(target, dict)
                    or standalone != ('publication' in target)
                    or counted_approval.marked(data, meta) or not refresh_attempts.counted(meta)
                    or data.get('resume') is not False or data.keys() - fields
                    or bound.get('caller') != meta.get('caller')
                    or (target.get('seat'), target.get('origin'), target.get('record'),
                        target.get('order'), target.get('handoff')) != (
                        data.get('seat'), meta.get('origin'), meta.get('counted_record'),
                        meta.get('counted_request'), meta.get('expected_handoff'))):
                return 'refused: the counted handoff filing cannot be proved'
            seat = self.seat(data['seat'])
            options = {}
            if standalone:
                own = request_queue.proved_own(seat.name, meta, request_queue.launch_binding(seat))
                deadline = Service.own_fresh_deadline(meta, own)
                if data.get('release') is not True or deadline is None:
                    return 'refused: the self release request cannot be proved'
                self.request_own = True
                if post.now() >= deadline:
                    return Service.own_fresh_bound(self, seat, deadline)
                options['deadline'] = deadline
            try:
                answer = self.relaunch(seat, False, counted=meta['expected_handoff'],
                                       counted_record=meta['counted_record'], **options)
            except TransitionBusy:
                return f'refused: {seat.name}: its counted fresh start is busy; nothing was ended'
            if answer is None:
                if standalone and self.request_wait and self.request_wait[0] in ('turn-open', 'filing'):
                    return Service.own_fresh_bound(self, seat, deadline)
                reason = (self.request_wait or (None, 'its counted turn is unproved'))[1]
                self.request_wait = None
                return f'refused: {seat.name}: {reason}; no deferred fresh start'
            return answer
        if counted_approval.marked(data, meta):
            self.request_own = False
            refusal = counted_approval.dispatch_refusal(self, data, meta)
            name = data.get('seat')
            if refusal is not None:
                declared = getattr(getattr(self, 'ship', None), 'seats', {})
                target = name if isinstance(name, str) and name in declared else '?'
                return f'refused: {target}: {refusal}'
            seat = None
            try:
                seat = self.seat(data['seat'])
                name = seat.name
                origin = request_queue.launch_binding(seat)
                merged = {key: value for key, value in data.items()
                          if key not in ('caller', 'own', 'expected_handoff', 'caller_proof')}
                merged.update(meta)
                self.request_own = request_queue.proved_own(name, merged, origin)
            except Exception:
                self.request_own = False
                return f'refused: {name}: {counted_approval.words("launch")}'
            expected = meta.get('expected_handoff')
            if seat is None or not isinstance(expected, str) or not expected:
                return f'refused: {name}: {counted_approval.words("metadata")}'
            from . import handoff_refresh
            if 'counted_record' not in meta:
                record = handoff_refresh.joined_record(seat)
                if record is None:
                    return f'refused: {name}: {counted_approval.words("source-record")}'
                meta['counted_record'] = record
            return self.relaunch(seat, False, counted=expected, counted_record=meta['counted_record'])
        # Who asked, and the proof that it was the seat itself, are read from the metadata enqueue wrote, never from
        # the body: a body's caller or proof can never stand where the metadata carries none.
        data = {**{key: value for key, value in data.items() if key not in ('caller', 'own', 'expected_handoff')},
                **meta}
        seat = self.seat(data['seat'])
        origin = request_queue.launch_binding(seat)
        # Whether the request is the seat's own is decided here, once, by the proof enqueue recorded, for the launch
        # the seat still runs; never by the caller it names. Every branch below, and the report of a held request
        # (tell_held), reads this: a request without the proof is another caller's.
        own = self.request_own = request_queue.proved_own(data['seat'], data, origin)  # the name the seat was found by
        if data.get('origin') is not None and data['origin'] != origin:
            return f'refused: {seat.name} launch changed; request retired without applying'
        resting_failover.require_clear(seat)
        if isinstance(data.get('program_pin'), dict):
            return self.pin_restart(seat, data['program_pin'])
        released = self.released_at(seat, data, origin)
        expected = meta.get('expected_handoff')
        if not data['resume'] and (own or 'expected_handoff' in meta):
            from . import handoff_refresh
            if 'expected_handoff' in meta:
                if not isinstance(expected, str) or not expected or origin is None or meta.get('origin') != origin:
                    return f'refused: {seat.name}: counted handoff request has no proved launch or handoff identity'
                if seat.session.human and not own and data.get('caller') is not None:
                    return f"refused: {seat.name}: only its own or the operator's request can defer a counted fresh start"
            if 'counted_handoff' not in meta:
                # Keep even the decision to use the ordinary proof across a hold.
                meta['counted_handoff'] = None
                candidate, why = handoff_refresh.explicit_handoff(seat, Store(self.runtime), expected=expected)
                if candidate is not None:
                    _, handoff, held = candidate
                    try:
                        asked = datetime.fromisoformat(meta['created_at'])
                        if handoff.at <= datetime.fromisoformat(held['at']) <= asked <= post.now():
                            meta['counted_handoff'] = handoff.id
                        else:
                            why = 'its counted handoff was not published before the request'
                    except (KeyError, TypeError, ValueError):
                        why = 'the ordering of its counted handoff and request cannot be read'
                if (expected is not None or why == handoff_refresh.COUNTED_UNSETTLED) and meta['counted_handoff'] is None:
                    return f'refused: {seat.name}: {why}; no deferred fresh start'
            if (counted := meta['counted_handoff']) is not None:
                if 'counted_record' not in meta:  # also binds requests held by the previous copy
                    if (record := handoff_refresh.joined_record(seat)) is None:
                        return f'refused: {seat.name}: its record is not joined to the counted handoff launch'
                    meta['counted_record'] = record
                return self.relaunch(seat, False, released=released, counted=counted,
                                     counted_record=meta['counted_record'])
        if not seat.session.human:
            return self.relaunch(seat, bool(data['resume']), released=released,
                                 caller=data.get('caller'))
        deadline = Service.own_fresh_deadline(data, own)
        if deadline is not None and post.now() >= deadline:
            # Its first handling at or past the bound decides it before any pane or record is read: nothing was
            # applied, whatever its queue would read now.
            self.request_wait = None
            return QUEUE_REFUSAL
        pane = seat.pane()
        if pane is None or pane.dead:
            return Service.own_fresh_act(self, seat, deadline, bool(data['resume']))
        proved = idle.reading(seat, explicit=True, relaunch=True)
        state, hold = proved
        if data['resume'] and (state is None or state.conversation is None):
            seat.require_restart_target()
        try:
            asked = datetime.fromisoformat(data['created_at'])
        except (KeyError, TypeError, ValueError):
            return f'refused: {seat.name} asking turn unknown; no request will apply later'
        if state is None and hold is None:
            from .servicectl import ANSWER_SECONDS
            if asked.tzinfo is None or not 0 <= (post.now() - asked).total_seconds() <= ANSWER_SECONDS:
                return f'refused: {seat.name} no-record request expired; no deferred restart'
            return Service.own_fresh_act(self, seat, deadline, bool(data['resume']), reading=proved)
        if own and not data['resume'] and asked.tzinfo is not None:
            handed = self.handoff_fresh(seat, asked, proved, released=released, deadline=deadline)
            if handed is not OWN_TURN_RULE:
                return handed
        if own and asked.tzinfo is not None and asked <= post.now():
            person = self.relaunch_person_input(seat)
            if person is not None and person['at'] is not None:
                if datetime.fromisoformat(person['at']) > asked:
                    return f"refused: {seat.name} superseded by the person's later input; no deferred restart"
                action = 'own restart' if data['resume'] else 'own fresh start'
                self.request_wait = self.handoff_quiet(seat, state, hold, action=action)
                if self.request_wait is not None:
                    return Service.own_fresh_bound(self, seat, deadline)
                return Service.own_fresh_act(self, seat, deadline, bool(data['resume']), reading=proved,
                                             released=released)
        if (not own and data['resume'] and state is not None and state.last_input_at is None
                and data.get('caller') not in (seat.name, data['seat'])):
            noticed = self.notice_restart(seat, asked, proved, origin)
            if noticed is not None:
                return noticed
        if (state is None or state.last_input_at is None or asked.tzinfo is None
                or state.last_input_at.tzinfo is None or state.last_input_at > asked or asked > post.now()):
            return f'refused: {seat.name} asking turn unknown or superseded by later input; no deferred restart'
        if not own:
            from .servicectl import ANSWER_SECONDS
            ending = state.completed_turns[-1] if state.completed_turns else None
            question = seat.harness.waiting_for_human(state)
            if ((post.now() - asked).total_seconds() > ANSWER_SECONDS
                    or not question and (ending is None or ending.ended is None or ending.ended > asked)):
                return f'refused: {seat.name} was not proved at an immediate break when requested; no deferred restart'
            answer = self.relaunch(seat, bool(data['resume']), reading=proved)
            return answer if answer is not None else f'refused: {seat.name} waits for {(self.request_wait or (None, "idle proof unknown"))[1]}; human request not deferred'
        scope = dict(origin=origin, input_at=state.last_input_at.isoformat(),
                     input_id=state.input_id, work_id=state.work_id,
                     conversation=state.conversation)
        bound = data.get('asking_turn')
        if bound is not None and (not isinstance(bound, dict) or any(bound.get(key) != value for key, value in scope.items())):
            return f'refused: {seat.name} asking turn changed; no deferred restart'
        if state.turn_open is True:
            # Accounting row counts can advance inside one native turn. Only
            # an explicit completed turn can establish that this break passed.
            if any(turn.ended is not None and turn.ended >= asked for turn in state.completed_turns):
                return f'refused: {seat.name} asking turn already ended; no deferred restart'
            meta['asking_turn'] = scope
            self.request_wait = ('turn-open', 'own asking turn has not ended')
            return Service.own_fresh_bound(self, seat, deadline)  # None, waiting, before the bound of an own fresh
        if state.turn_open is not False:
            return f'refused: {seat.name} asking turn state unknown; no deferred restart'
        ending = state.completed_turns[-1] if state.completed_turns else None
        if (ending is None or not ending.timed or ending.started is None or ending.ended is None
                or not ending.started <= asked <= ending.ended):
            return f'refused: {seat.name} exact asking-turn end not proved; no deferred restart'
        answer = Service.own_fresh_act(self, seat, deadline, bool(data['resume']), reading=proved, released=released)
        return answer if answer is not None else f'refused: {seat.name} asking turn ended with {(self.request_wait or (None, "idle proof unknown"))[1]}; request retired, never applied at a later turn'

    def notice_rest(self, seat, asked, proved):
        """Why a seat whose last turn was the program's own completed notice is not proved at rest for another
        caller's restart that keeps its conversation, or None where it is. NOTICE_NOT_READ where its last turn is no
        such notice (the adapter's completed_notice_turn): the request then takes the ordinary path, unchanged.

        The notice turn holds no person input, so the record dates none (last_input_at stays None) and its completion
        cannot be read against one. Only that completion hold and that absent time yield here, and only together with
        everything else: the turn ended, timed, before the request, which is timely; no input since and none of
        unknown time, by the record and by the person's own input times; nothing queued and no queue error; no
        delivery unconfirmed; no tool pending, active or unknown; no named input or error hold; no question; and the
        door reading the composer at rest, its box empty. Never a fresh start, and never the seat's own request."""
        from .servicectl import ANSWER_SECONDS
        state, hold = proved
        finder = getattr(seat.harness, 'completed_notice_turn', None)
        turn = finder(state) if callable(finder) else None
        if turn is None:
            return NOTICE_NOT_READ
        if hold is not None and hold.dimension != 'completion':
            return hold.reason
        if (state.turn_open is not False or state.last_input_at is not None
                or not state.completed_turns or state.completed_turns[-1] is not turn):
            return 'its last completed notice is not its latest turn'
        if (state.queued != () or state.queue_error or getattr(state, 'unrecorded_queued', 0)
                or getattr(state, 'queue_holds', ())):
            return 'its queue is not proved empty'
        if (state.pending_tools != () or state.active_tools or state.open_tool is not None
                or getattr(state, 'input_hold', None) or getattr(state, 'error_hold', None)):
            return 'its tools or input are not proved at rest'
        if seat.harness.waiting_for_human(state):
            return 'it asks a question'
        now = post.now()
        if (asked.tzinfo is None or not turn.ended <= asked <= now
                or (now - asked).total_seconds() > ANSWER_SECONDS):
            return 'the notice turn did not end before a timely request'
        person = self.relaunch_person_input(seat)
        if person is None or (person.get('at') is None and person.get('reason') != 'no person input recorded'):
            return "the person's input times cannot be read"
        if person.get('at') is not None and datetime.fromisoformat(person['at']) > turn.started:
            return "the person's input is later than the notice"
        if any(result in (None, 'pending', 'blind', 'queued')
               for result in Attempts(self.runtime).latest(seat.name).values()):
            return 'a delivery to the seat is not confirmed'
        from .tmux import TmuxError
        try:
            screen = Door(seat).screen()
        except (OSError, TmuxError):
            screen = None
        if not idle.at_rest(screen):
            return 'the box is not proved empty and idle'
        return None

    def notice_restart(self, seat, asked, proved, origin) -> str | None:
        """Another caller's restart that keeps the conversation of a seat whose last turn was the program's own
        completed notice (notice_rest), or None where that turn is not read and the ordinary path decides.

        The seat's launch, pane, joined record and the conversation a resume would continue are bound positively
        (Seat.notice_binding) before the reading the act rests on, and bound again after it: the two must be equal,
        that reading must prove the same rest on the same last turn as the one that brought the request here, and the
        act carries the binding into the seat's own lifecycle claim, where the exact resume is proved again before
        anything of the old launch ends (Seat.restart's notice). Any drift, an absent binding, another conversation or
        a restart that would start fresh refuses at once, and nothing is deferred."""
        from . import request_queue
        from .harness import resume_target
        from .seat import NoticeBinding, NoticeResumeHeld
        why = self.notice_rest(seat, asked, proved)
        if why is NOTICE_NOT_READ:
            return None
        if why is not None:
            return f'refused: {seat.name} after its completed notice: {why}; no deferred restart'

        def bind():
            if origin is None or request_queue.launch_binding(seat) != origin:
                return None
            try:
                return seat.notice_binding()
            except (NoticeResumeHeld, resume_target.Unproved, resume_target.Refused) as error:
                return str(error)

        def last(reading):
            turns = reading.state.completed_turns if reading.state is not None else ()
            return (len(turns), turns[-1].index, turns[-1].started, turns[-1].ended) if turns else None

        first = bind()
        if not isinstance(first, NoticeBinding):
            held = first or f'{seat.name}: its launch is not the bound one'
            return f'refused: {held}; no deferred restart'
        again = idle.reading(seat, explicit=True, relaunch=True)
        second = bind()
        if (second != first or self.notice_rest(seat, asked, again) is not None or last(again) != last(proved)
                or seat.pane() is None):
            return f'refused: {seat.name} changed after its completed notice was read; no deferred restart'
        conversation = getattr(again.state, 'conversation', None)
        if conversation is not None and conversation != first.target.id:
            return (f'refused: {seat.name} after its completed notice: its conversation is not the bound one; '
                    'no deferred restart')
        try:
            answer = self.relaunch(seat, True, reading=idle.Reading(again.state, None), notice=second)
        except (NoticeResumeHeld, resume_target.Unproved, resume_target.Refused) as error:
            return f'refused: {error}; nothing was ended'
        if answer is None:
            return (f'refused: {seat.name} waits for {(self.request_wait or (None, "idle proof unknown"))[1]}; '
                    f'human request not deferred')
        return f'{answer}\nat rest by its record: its last turn was its own completed notice, with no input since'

    def relaunch_person_input(self, seat):
        """Classify the person's input, excluding whole known transports, never a matching prefix."""
        from . import person_quiet
        if not callable(getattr(seat.harness, 'person_inputs', None)):
            return None
        store = getattr(self, 'store', None) or Store(self.runtime)
        attempts = getattr(self, 'attempts', None) or Attempts(self.runtime)
        attempted = attempts.latest(seat.name)
        excluded = person_quiet.transport_lines(message for message in store.for_seat(seat.name)
                                                if message.id in attempted)
        return person_quiet.read(seat, post.now(), excluded=excluded)

    def pin_restart(self, seat: Seat, pin: dict) -> str | None:
        """A restart filed by qd sync --tended once a carried program pin is declared (tended_sync.reconcile_restarts):
        the seat's own conversation resumed on that program's pin at its quiet moment, and never a new conversation.

        The request is bound to its program and digest. One the declaration has since superseded, a seat that now
        runs another program, and a seat already on the pin are answered and retired, never applied. A seat that is
        down needs nothing: its next launch starts the pin. A seat in a human session, an unreadable launch, a
        conversation that would not continue on that program (Seat.strict_resume) and a moment not yet proved quiet
        (an open group round, then the handoff rule) are measured waits: named in status, read again each pass, and
        cancellable. The same strict check is made again under the seat's lifecycle claim before anything changes.
        """
        from . import tended_sync
        from .seat import LaunchUnreadable, StrictResumeHeld
        program, digest = pin.get('program'), pin.get('sha256')
        if not isinstance(program, str) or not isinstance(digest, str):
            return f'refused: {seat.name} pin restart names no program and digest; never applied'
        try:
            declared = shipmod.load(self.ship.folder).program_pins.get(program)
        except (ShipError, OSError) as error:
            self.request_wait = ('declaration', f'{seat.name}: the ship file could not be read ({type(error).__name__})')
            return None
        if declared is None or declared.sha256 != digest:
            return f'{seat.name}: superseded: the declared {program} pin is no longer {digest[:12]}; not applied'
        if seat.session.human:
            self.request_wait = ('human-session', f'{seat.name} is in a human session: the {program} pin waits for '
                                 f'its person to restart it (qd restart {seat.name})')
            return None
        live, why = tended_sync.seat_live(seat)
        if live == 'uncertain':
            self.request_wait = ('launch-unreadable', f'{seat.name}: {why}')
            return None
        if live == 'down':
            return f'{seat.name} is down; its next launch starts the {program} pin'
        try:
            launched = seat.launched()
        except (LaunchUnreadable, OSError, ValueError) as error:
            self.request_wait = ('launch-unreadable', f'{seat.name}: its launch record is unreadable ({error})')
            return None
        running = tended_sync.launch_program(launched, seat)
        if running is None:
            self.request_wait = ('launch-unreadable', f'{seat.name}: its launch does not say which program it runs')
            return None
        if running != program:
            return f'{seat.name} runs {running or "an unknown program"}, not {program}; not applied'
        if tended_sync.runs_pin(launched, declared):
            return f'{seat.name} already runs the {program} pin {digest[:12]}; nothing to do'
        try:
            seat.strict_resume(program, digest)
        except StrictResumeHeld as error:
            self.request_wait = (error.dimension, str(error))
            return None
        if (found := tended_sync.open_round(self.runtime)) is not None:
            self.request_wait = ('group-round' if found[0] == 'busy' else 'quiet-unproved', found[1])
            return None
        reading = idle.reading(seat, explicit=True, relaunch=True)
        state, hold = reading
        self.request_wait = self.handoff_quiet(seat, state, hold, action=f'{program} pin restart')
        if self.request_wait is not None:
            return None
        return self.relaunch(seat, True, reading=reading, strict=(program, digest))

    @staticmethod
    def released_at(seat: Seat, data: dict, origin) -> datetime | None:
        """When the seat itself released what it has running, or None. Only the seat's own request can: one that
        names the seat as its caller with the proof enqueue made, for the launch it still runs. The flag of any
        other request, and one whose asking time is unreadable, releases nothing."""
        from . import request_queue
        if data.get('release') is not True or not request_queue.proved_own(seat.name, data, origin):
            return None
        try:
            asked = datetime.fromisoformat(data['created_at'])
        except (KeyError, TypeError, ValueError):
            return None
        return asked if asked.tzinfo is not None else None

    def handoff_fresh(self, seat: Seat, asked: datetime, reading, *, released=None, deadline=None):
        """A human seat's own fresh start, asked once it has an open handoff to itself, applies at its next quiet
        moment. What reaches it later, a delivery or the program's own notice, is carried into the fresh start as
        an open message and never retires the request; the person's own input does. Where no such handoff was
        posted before the request, or the person's input cannot be told from the program's notices, the asking
        turn's own rule decides (OWN_TURN_RULE)."""
        meta = getattr(self, 'request_metadata', {})
        store = Store(self.runtime)
        bound = meta.get('handoff')
        if bound is None:
            posted = [m for m in store.open_for(seat.name)
                      if m.kind == 'order' and m.sender == seat.name and m.at <= asked]
            if not posted:
                return OWN_TURN_RULE
            handoff = max(posted, key=lambda m: m.at)
        else:
            handoff = store.get(bound)
            if not store.is_open(handoff):
                return f'refused: {seat.name} handoff {handoff.short} closed before its fresh start applied; no deferred restart'
        person = self.relaunch_person_input(seat)
        if person is None or person['at'] is None:
            if bound is None:
                return OWN_TURN_RULE
            reason = person['reason'] if person is not None else 'reader unavailable'
            return f"refused: {seat.name} person's input unknown ({reason}); no deferred restart"
        if datetime.fromisoformat(person['at']) > asked:
            return f"refused: {seat.name} superseded by the person's later input; no deferred restart"
        meta['handoff'] = handoff.id
        state, hold = reading
        self.request_wait = self.handoff_quiet(seat, state, hold, unrecorded=True)
        if self.request_wait is not None:
            # A turn, a queued input, an unread queue, an unconfirmed delivery or the box: the next quiet moment, or
            # at its bound the one refusal (own_fresh_bound).
            return Service.own_fresh_bound(self, seat, deadline)
        if hold is not None and hold.dimension == 'queue-unrecorded':
            reading = (state, None)  # its own handoff: the orders start it whatever waits in its program
        # its own hold, if any, also waits
        return Service.own_fresh_act(self, seat, deadline, False, reading=reading, released=released)

    @staticmethod
    def own_fresh_deadline(data, own):
        """When an own fresh start (including a self release with a counted handoff) must be decided:
        OWN_FRESH_SECONDS after its created_at, the time written once when it was filed, so that no claim, pass or
        restart moves it. None for any other request, and where that time cannot be read (its own refusal decides).
        relaunch_request reads it first in the person's branch: a dispatch at or past it is refused at once, before
        any pane or record is read, with QUEUE_REFUSAL."""
        if not own or data.get('resume'):
            return None
        try:
            asked = datetime.fromisoformat(data['created_at'])
        except (KeyError, TypeError, ValueError):
            return None
        return asked + timedelta(seconds=OWN_FRESH_SECONDS) if asked.tzinfo is not None else None

    def own_fresh_bound(self, seat, deadline) -> str | None:
        """A wait of the bounded request (request_wait set): None before its deadline, so that it waits for the next
        quiet moment, and its one refusal at or past it, before anything was applied. An unread queue or queued input
        is refused in QUEUE_REFUSAL's exact words; any other wait in OWN_FRESH_WAITED's, with its own reason. The wait
        is cleared with it, so that nothing reports the refusal as a held turn's (tell_held)."""
        if deadline is None or post.now() < deadline:
            return None
        wait, self.request_wait = self.request_wait, None
        if wait is not None and wait[0] in ('queue-unknown', 'queued'):
            return QUEUE_REFUSAL
        if wait is None:
            return OWN_FRESH_LATE.format(seat=seat.name, bound=OWN_FRESH_SECONDS)
        return OWN_FRESH_WAITED.format(seat=seat.name, bound=OWN_FRESH_SECONDS, reason=wait[1])

    def own_fresh_act(self, seat, deadline, resume, **reading) -> str | None:
        """Every step to an act of the bounded request, its dead-pane, no-record, after-handoff and asking-turn
        routes alike: refused unapplied where its deadline has passed by then, a pass that began before it included;
        relaunch checks the deadline once more at its last point before the act (_relaunch), and a hold it finds on
        the way is the bound's to decide. Without a deadline it is the plain relaunch it always was."""
        if deadline is None:
            return self.relaunch(seat, resume, **reading)  # any other request: exactly as before
        if post.now() >= deadline:
            return Service.own_fresh_bound(self, seat, deadline)
        answer = self.relaunch(seat, resume, deadline=deadline, **reading)
        # A wait found on the way (a recovery hold, a tool hold) is the bound's to decide.
        return answer if answer is not None else Service.own_fresh_bound(self, seat, deadline)

    def handoff_quiet(self, seat: Seat, state, hold, *, action: str = 'own fresh start after its handoff',
                      unrecorded: bool = False, counted: bool = False) -> tuple[str, str] | None:
        """Why this is not yet a quiet moment for the relaunch, or None. ``unrecorded``: a fresh start on the seat's
        own handoff, which the orders start whatever waits, so queued input whose text is not recorded does not hold
        it (all other queued input still does). ``counted``: that handoff is proved to count (reported in its last
        completed turn, with no input after it), so no row of its queue holds it; every other row still does, and so
        does a grouped restart unread (idle.unlifted_queue_error), which is not a row of waiting input."""
        if state is None:
            return (hold.dimension, hold.reason) if hold is not None else ('record', 'turn state unknown')
        if state.turn_open is not False:
            return ('turn-open', f'{action} waits for the turn in progress')
        ending = state.completed_turns[-1] if state.completed_turns else None
        # A turn the program gave its own notice may hold no input: the proof is no input after the last proved end.
        if (state.last_input_at is None or ending is None or not ending.timed or ending.ended is None
                or state.last_input_at > ending.ended):
            return ('turn-end', 'no proved turn end after the latest input')
        only_unrecorded = bool(state.queued) and getattr(state, 'unrecorded_queued', 0) == len(state.queued)
        if state.queue_error and (not counted or idle.unlifted_queue_error(state)):  # candidate history only
            return ('queue-unknown', "the seat's queue cannot be read")
        if state.queued and not counted and not (unrecorded and only_unrecorded):
            return ('queued', 'an input is queued in the seat')
        if any(result in (None, 'pending', 'blind', 'queued')
               for result in Attempts(self.runtime).latest(seat.name).values()):
            return ('delivery', 'a delivery to the seat is not confirmed')
        if not idle.at_rest(Door(seat).screen()):
            return ('box', 'the box is not proved empty and idle')
        return None

    @resting_failover.reading_pass()
    def relaunch(self, seat: Seat, resume: bool, *, reading=None, released=None, caller=None,
                 strict=None, counted=None, counted_record=None, deadline=None, notice=None) -> str | None:
        from . import fresh_handoff
        from .harness import resume_target
        from .seat import StrictResumeHeld
        try:
            if strict is not None:
                return Service._relaunch(self, seat, resume, reading=reading, released=released, strict=strict)
            if notice is not None:  # a restart after a completed notice: its exact resume, or nothing (notice_restart)
                return Service._relaunch(self, seat, True, reading=reading, released=released, notice=notice)
            if counted is not None:
                return Service._relaunch(self, seat, resume, reading=reading, released=released, counted=counted,
                                         counted_record=counted_record, deadline=deadline)
            if deadline is not None:
                return Service._relaunch(self, seat, resume, reading=reading, released=released, deadline=deadline)
            return Service._relaunch(self, seat, resume, reading=reading, released=released)
        except StrictResumeHeld as error:
            if self is None or strict is None:
                raise
            # Refused at the last boundary, under the seat's lifecycle claim: a measured wait, never a new conversation.
            self.request_wait = (error.dimension, str(error))
            return None
        except resume_target.Unproved as error:
            if strict is not None and self is not None:
                self.request_wait = ('continuity', f'{seat.name}: its conversation is not proved resumable '
                                     f'({error.reason}); a pin restart never starts a new conversation')
                return None
            if self is None or seat.session.human:
                raise
            return fresh_handoff.resume_unproved(seat, error, caller=caller or seat.ship.operator.lower(),
                                                 service=self).proof

    def _relaunch(self, seat: Seat, resume: bool, *, reading=None, released=None, strict=None,
                  counted=None, counted_record=None, deadline=None, notice=None) -> str | None:
        """Explicit recovery alone may interrupt a proven question-only wait. ``released`` is when the seat
        itself released what it has running, by its own proved request: it lifts a hold of the tool state alone,
        at the end of the turn it was given in."""
        resting_failover.require_clear(seat)
        if reason := recovery.held(seat):
            if self is not None:
                self.request_wait = ('recovery', reason)
            return None
        pane = seat.pane()
        witness = idle.RECORD
        candidate = None
        if counted is not None:
            from . import approval_words, counted_approval, handoff_refresh
            metadata = getattr(self, 'request_metadata', None)
            approved = isinstance(metadata, dict) and metadata.get('route') == counted_approval.ROUTE
            acting = SimpleNamespace(request=getattr(self, 'request_path', None), handoff=counted,
                                     counted_record=counted_record, metadata=metadata,
                                     posted_reply=isinstance(metadata, dict) and 'posted_reply' in metadata,
                                     explicit_fresh=resume is False and not approved and strict is None)
            acting.self_release = deadline is not None and acting.posted_reply
            acting.deadline = deadline
            if acting.self_release:
                from . import counted_reply
                candidate, why = handoff_refresh.explicit_handoff(seat, expected=counted, acting=acting)
                if why == counted_reply.UNFILED:
                    self.request_wait = ('filing', why)
                    return None
            else:
                candidate, why = handoff_refresh.explicit_handoff(seat, expected=counted)
            if candidate is None:
                if approved:
                    why = approval_words.words(approval_words.handoff_reason(why))
                return f'refused: {seat.name}: {why}; no deferred fresh start'
            if counted_record is not None and handoff_refresh.joined_record(seat) != counted_record:
                why = approval_words.words('source-record') if approved else 'its joined record changed'
                return f'refused: {seat.name}: {why}; no deferred fresh start'
            if approved and isinstance(metadata.get('approval'), str) and metadata['approval']:
                acting.approval = metadata['approval']
        if pane is not None and not pane.dead:
            proved = reading if reading is not None else idle.reading(seat, explicit=True, relaunch=True)
            state, hold = proved
            if candidate is not None:
                order, handoff, _ = candidate
                if (state is not None and state.turn_open is True and state.last_input_at is not None
                        and state.last_input_at <= handoff.at):
                    if self is not None:
                        self.request_wait = ('turn-open', 'its counted handoff turn has not ended')
                    return None
                runtime = seat.ship.runtime
                from . import queued_subscription
                with queued_subscription.counted(seat, acting.request, order.id):
                    _, why = handoff_refresh.check(SimpleNamespace(runtime=runtime), seat, order.id, Store(runtime),
                                                   acting=acting)
                if why is not None:
                    from . import refresh_attempts
                    if refresh_attempts.counted(metadata):
                        # A counted attempt is the act qd fresh once ran itself: its refusal is in the act's own words
                        # (handoff_refresh.first_check), which a crew seat's refused down also quotes.
                        return f'refused: {seat.name}: not started fresh on request {order.id}: {why}; nothing was ended'
                    return f'refused: {seat.name}: {why}; no deferred fresh start'
                if getattr(acting, 'grouped_stop', None) is not None:
                    # The counted check owns both this exception and its recheck at the stop. Nothing
                    # here turns the published queue or tool state into an idle reading.
                    if (hold is None or hold.dimension not in ('queue-pending', 'tools-unknown') or state is None
                            or getattr(state, '_unread_restart', (None,))[0] != acting.grouped_stop):
                        return f'refused: {seat.name}: grouped restart reading changed'
                    hold = None
                if acting.posted_reply and hold is not None:
                    # check just proved the counted close and the origin of the
                    # background work. Preserve independent holds in BOTH reads.
                    from . import counted_reply
                    if hold.dimension in ('queue-unrecorded', 'queue-pending', 'queue-unknown', 'tools-pending',
                                          'tools-unknown', 'input-unknown') and state is not None:
                        if not counted_reply.independent_hold(seat, state, proved_tools=acting.proved_tools,
                                                              aside=getattr(acting, 'counted_aside', ()),
                                                              settled=getattr(acting, 'restart_settlement', None)):
                            hold = None
                elif hold is not None and hold.dimension in ('queue-unrecorded', 'queue-pending', 'queue-unknown'):
                    hold = idle.check(state, explicit=True, ignore_waiting=True)
                if (hold is not None and hold.dimension == 'tools-unknown' and acting.takeover is not None
                        and state is not None and not state.active_tools and not state.open_tool):
                    hold = None  # the same automatic revision must pass again under lifecycle and post admission
            if state is None or not seat.harness.waiting_for_human(state):
                witness = getattr(proved, 'witness', idle.RECORD)
                if hold is not None and released is not None and (candidate is None or acting.takeover is None):
                    if counted is None:
                        hold = idle.release(seat, state, hold, released)
                    else:
                        hold = idle.release(seat, state, hold, released, ignore_waiting=True)
                    witness = idle.RECORD_AND_WORD if hold is None else witness
                if hold is not None:
                    if resume and self is not None and not seat.session.human and (state is None or state.conversation is None):
                        seat.require_restart_target()
                    if self is not None:
                        self.request_wait = (hold.dimension, hold.reason)
                    return None  # deferred-request answers/lifetime are separate; the reason is shared
        if deadline is not None and post.now() >= deadline:  # the last point before the act: nothing has begun
            if self is not None:
                self.request_wait = None
            return OWN_FRESH_LATE.format(seat=seat.name, bound=OWN_FRESH_SECONDS)
        from . import relaunch_intent
        seat.defer_opening = True
        seat.acting_request = getattr(self, 'request_path', None)  # its own request, for a counting handoff's check
        with (relaunch_intent.section(self, seat, 'relaunch', resume=resume,
                                      counted_successor=counted is not None and not resume),
              post.holder('other' if resume else 'fresh start')):
            if resume:
                proof = (seat.restart(strict=strict) if strict is not None
                         else seat.restart(notice=notice) if notice is not None else seat.restart())
            elif counted is not None:
                proof = seat.fresh(explicit=getattr(seat, 'withdrawn_pool', None) is not None, counted=counted,
                                   counted_record=counted_record, counted_act=acting)
            elif getattr(seat, 'withdrawn_pool', None) is not None:
                proof = seat.fresh(explicit=True)
            else:
                proof = seat.fresh()
        # The proof line says which witness settled the tool state where the record alone could not.
        if witness == idle.RECORD_AND_SCREEN:
            return f'{proof}\nat rest by its record and its screen'
        if witness == idle.RECORD_AND_WORD:
            return f'{proof}\nat rest by its record and its own word: what it had running was released'
        return proof

    def control(self, seat: Seat, name: str, value: str) -> str | None:
        """Apply a control by its in-session form, through the door, when the seat is idle."""
        from . import request_queue
        meta = getattr(self, 'request_metadata', {})
        if 'control_confirmation' in meta:
            return self.continue_model_control(seat, name, value)
        if reason := recovery.held(seat):
            return f'{name} held: {reason}'
        if seat.spec.pool_choices and (name in {"harness", "model", "effort", "model_mode", "effort_mode"} or name not in shipmod.SEAT_KEYS):
            return f"{name} not applied: inline pool choices require an explicit edit in ship.toml; queued program controls have no choice scope"
        if name in {'model_mode', 'effort_mode'}:
            key = name.removesuffix('_mode')
            validate_mode(getattr(seat.spec, key), value, key, f'seat {seat.name}')
            return f"{name} written; qd restart {seat.name} applies it"
        if name == 'model':
            validate_mode(value, 'named', 'model', f'seat {seat.name}')
        note, bound_effort = None, False
        if name == 'effort':
            launched = seat.launched()
            version = launched.version if launched and record_owner.launch_reader(launched) == seat.harness.name else None
            note = validate_effort(seat.harness, value, version=version,
                                   installed=True, context=f'seat {seat.name}')
            bound_effort = getattr(seat.harness, 'request_bound_effort', lambda _: False)(version)
        unchecked = f" · {note}" if note else ''
        control = seat.harness.control(name)
        if control is None or control.session is None:
            return f"{name} written; qd restart {seat.name} applies it{unchecked}"
        if not seat.is_up:
            return f"{name} written; {seat.name} is down, so qd up {seat.name} applies it{unchecked}"
        if (refused := seat.harness.written_value_error(control, value)) is not None:
            return f"{name} held: {refused}; nothing typed"  # checked before it is ever interpolated
        version = seat.harness.running_version(seat)
        command = seat.harness.session_command(control, value, version)
        # Deferred is written, never typed later by itself; where the adapter's screen decides, a resumed
        # conversation keeps its own settings, so only a fresh start is promised. A value the launch takes but
        # no live command carries, and any other or unknown version, is deferred before the seat is waited for.
        later = ('a fresh start takes it from the ship file, and a resumed conversation may keep its own'
                 if seat.harness.decisive_controls else 'it applies at the next start')
        if command is None:
            return (f"{name} written; {seat.harness.name} {version or '(version unknown)'} has no measured live form "
                    f"of {name}={value}: {later}{unchecked}")
        hold = getattr(seat.harness, 'live_control_hold', None)  # declared by an adapter whose controls need it
        if hold is not None and (missing := hold(control, value, version)) is not None:
            # Named at once, idle or working, before any wait or transport: the declaration stands, nothing is typed,
            # and nothing restarts the seat by itself.
            return (f"{name} held: {missing}; the ship file keeps {name}={value}, nothing is typed later and nothing "
                    f"restarts the seat: {LIVE_DEFERRED}{unchecked}")
        if self is not None:
            # A different consumed control owns the seat until its record settles or its deadline
            # expires. It must not be interleaved with a second transport.
            for path in (seat.ship.runtime / 'requests').glob('*.json'):
                if path == getattr(self, 'request_path', None):
                    continue
                try:
                    other = request_queue.load(path)
                    if other.get('seat') == seat.name and request_queue.claimed(path) is not False:
                        self.request_wait = ('control-confirmation', 'another consumed request owns the seat')
                        return None
                except (OSError, ValueError, ShipError):
                    self.request_wait = ('control-confirmation', 'request ownership unknown')
                    return None
        working = seat.is_working()
        if working is not False:
            if self is not None:
                self.request_wait = (('turn-open', 'a turn is open') if working is True else
                                     ('activity-unknown', 'current pane identity or activity unknown'))
            return None  # retain the existing control admission
        state, hold = idle.reading(seat)
        if (state is None and hold is not None) or (state is not None and state.pending_tools != ()):
            if self is not None:
                self.request_wait = (('record', hold.reason) if state is None else
                                     ('tools-unknown' if state.pending_tools is None else 'tools-pending',
                                      idle.tool_reason(state)))
            return None  # controls do not inherit the move's timed/queue predicate
        door = Door(seat)
        # A model's control keeps its request-bound continuation, except where the adapter's screen decides alone.
        if (name == 'model' and not seat.harness.decisive_controls) or bound_effort:
            if self is None:
                return f'{name} held: durable request owner unavailable; command not typed'
            return self.begin_model_control(seat, control, value, door)
        if seat.harness.decisive_controls:
            # The current value is read whole first: shown already, nothing is typed; not readable, nothing is
            # typed and it holds (a cut, unframed or stale status row reads as unknown).
            try:
                record = seat.record()
                now_state = seat.harness.state(record) if record else None
            except OSError:
                now_state = None
            current = seat.harness.confirms(control, value, door.screen(), now_state)
            if current is True:
                return f"{name} = {value} · already in effect in {seat.pane().id}; nothing typed{unchecked}"
            if current is None:
                return (f"{name} held: the screen does not show the current {name} whole; nothing typed: "
                        f"{later}{unchecked}")
            path, meta = getattr(self, 'request_path', None), getattr(self, 'request_metadata', None)
            if path is None or meta is None:
                return f'{name} held: durable request owner unavailable; command not typed'
            # law: one-door: recorded before it is typed, once; this claimed request is never replayed
            meta['control_typed'] = dict(name=name, value=value, command=command, at=post.now().isoformat())
            from . import request_queue
            request_queue.save_metadata(path, meta)
        delivery = door.deliver(command, confirm=False)
        if delivery.result != "typed":
            return f"{name}: {delivery}; not typed again{unchecked}"
        time.sleep(0.5)
        door.clear_known()  # a program that asks "switch?" after the command is answered yes
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            record = seat.record()
            try:
                state = seat.harness.state(record) if record else None
            except OSError:
                state = None
            confirmed = seat.harness.confirms(control, value, door.screen(), state)
            if confirmed:
                return (f"{name} = {value} · applied by {command} in {seat.pane().id} · confirmed by "
                        f"{control.confirmed_by} · the ship file keeps it for the next start{unchecked}")
            time.sleep(0.2)
        return (f"{name} = {value} · typed {command} once in {seat.pane().id} · not confirmed by the "
                f"{control.confirmed_by}; held, and never typed again by itself{unchecked}")

    def begin_model_control(self, seat, control, value, door):
        """Reserve the sole transport of a request-bound control before using the door."""
        from . import control_confirmation as confirmation, request_queue
        name = control.name
        path = getattr(self, 'request_path', None)
        if path is None:
            return f'{name} held: durable request owner unavailable; command not typed'
        record = seat.record()
        inputs = confirmation.input_scope(seat, record)
        bind = seat.harness.model_control_origin if name == 'model' else seat.harness.effort_control_origin
        bound = bind(seat, record, value)
        launch = request_queue.launch_binding(seat)
        if inputs is None or bound is None or launch is None:
            self.request_wait = ('control-confirmation', f'request-bound {name} record/target evidence unknown')
            return None
        origin = dict(seat=seat.name, launch=launch, inputs=inputs, record=bound,
                      declaration=[seat.harness.name, getattr(seat.spec, f'{name}_mode'), getattr(seat.spec, name)])
        state = confirmation.Continuation.begin(name, value, origin, post.now())
        meta = self.request_metadata

        def persist(state):
            meta['control_confirmation'] = state.metadata()
            request_queue.save_metadata(path, meta)

        persist(state)  # consumed reservation survives a crash BEFORE the sole command transport
        if (request_queue.launch_binding(seat) != launch
                or confirmation.input_scope(seat, record) != inputs):
            return f'{name} unconfirmed: source changed before command; not retyped'
        if record is not None and bound['display'].get('version') is not None:
            def current():
                return (request_queue.control_continuation(path) == state
                        and request_queue.launch_binding(seat) == launch and seat.record() == record
                        and confirmation.input_scope(seat, record) == inputs
                        and seat.harness.bound_control_current(seat, record, control, value, bound) is True)

            delivery = door.deliver(control.command(value), confirm=False, verify=current)
        else:
            delivery = door.deliver(control.command(value), confirm=False)
        if delivery.result == 'typed':
            state = confirmation.submitted(state)
            persist(state)
        else:
            # A withheld or ambiguous transport is never permission to send this command again.
            self.request_wait = ('control-confirmation', f'control transport {delivery.result}; record confirmation pending')
            return None
        return self.continue_model_control(seat, name, value)

    def continue_model_control(self, seat, name, value):
        from . import control_confirmation as confirmation, request_queue
        path, meta = self.request_path, self.request_metadata
        state = request_queue.control_continuation(path, meta=meta)
        control = seat.harness.control(name)
        if state is None or control is None or state.control != name or state.value != value:
            raise request_queue.RequestHold('control-confirmation', 'control continuation unsupported; retained')
        native_result = seat.harness.model_control_result
        confirmed_by = control.confirmed_by
        if name == 'effort':
            launch = seat.launched()
            version = launch.version if launch and record_owner.launch_reader(launch) == seat.harness.name else None
            if not getattr(seat.harness, 'request_bound_effort', lambda _: False)(version):
                raise request_queue.RequestHold('control-confirmation', 'control continuation unsupported; retained')
            native_result = seat.harness.effort_control_result
            confirmed_by = 'record'

        def verify():
            current = request_queue.control_continuation(path)
            return (current == state and state.origin.get('launch') == request_queue.launch_binding(seat)
                    and (state.origin['inputs']['record'] is not None or getattr(seat.harness, 'synthetic', False) is True)
                    and state.origin.get('declaration') == [
                        seat.harness.name, getattr(seat.spec, f'{name}_mode'), getattr(seat.spec, name)])

        def persist(updated):
            nonlocal state
            meta['control_confirmation'] = updated.metadata()
            request_queue.save_metadata(path, meta)
            state = updated

        record = seat.record()
        if record is not None and state.origin['record']['path'] is None and verify():
            bound = seat.harness.model_control_join(seat, record, state.origin['record'])
            if bound is not None and bound != state.origin['record'] and verify():
                persist(replace(state, origin={**state.origin, 'record': bound}))

        def answer_current():
            if state.origin['inputs']['record'] is None:
                return None  # first-input synthetic continuation observes only; it owns no dialog key
            record = seat.record()
            if not verify() or confirmation.input_scope(seat, record) != state.origin.get('inputs'):
                return False
            if record is None:
                return None
            bound = state.origin.get('record', {})
            current = getattr(seat.harness, 'bound_control_current', None)
            return (current(seat, record, control, value, bound) if current is not None
                    else seat.harness.model_control_current(record, bound))

        try:
            decision = confirmation.observe_control(
                seat, control, state, post.now(), persist=persist, verify=verify, answer_current=answer_current,
                record_result=lambda record, current: native_result(
                    seat, record, current.value, current.origin.get('record', {})))
        except (OSError, ShipError, TmuxError) as error:
            # A failed observation/gesture keeps the durable reservation. Its next pass observes
            # the record or original deadline, never the command or an uncertain key a second time.
            decision = confirmation.advance(state, post.now(), confirmed=None)
            if decision.action == 'wait':
                self.request_wait = ('control-confirmation',
                                     f'control observation unavailable ({type(error).__name__}); not retyped')
                return None
            decision = replace(decision, reason=f'{decision.reason}; control observation unavailable ({type(error).__name__})')
        if decision.action == 'confirmed':
            pane = decision.state.origin['launch']['pane']
            return (f'{name} = {value} · applied by {control.command(value)} in {pane} · '
                    f'{confirmation.proof(decision.state)} · confirmed by {confirmed_by}')
        if decision.action == 'unconfirmed':
            return f'{name} = {value} · {confirmation.unconfirmed_proof(decision.state)}: {decision.reason}'
        self.request_wait = ('control-confirmation', decision.reason)
        return None


    def follow(self) -> None:
        """When a seat starts working, the session it sits in shows its window.

        A start is a turn the seat's record opens after the service saw it closed (law: record-first);
        the first reading of a seat is its baseline, never a start. Seats in a human's session are never
        followed, and a switch is refused while a human scrolls or types in the session, or when it would
        resize the window shown.
        """
        for seat in self.resolved_seats():
            Service.mail_checkpoint(self, 'follow')
            with Service.seat_guard(self, 'follow', seat):
                if seat.session.human:
                    continue  # law: one-door; the human's session is theirs
                working = self._working(seat)
                if working is None:
                    continue  # an unreadable or uncertain record is no transition
                before = self.working.get(seat.name)
                self.working[seat.name] = working
                if working is True and before is False:
                    refused = self.show_window(seat)
                    self.log("followed" if refused is None else "not followed", seat=seat.name,
                             **({"reason": refused} if refused else {}))

    def _working(self, seat: Seat) -> bool | None:
        if seat.launched() is None:
            self.work_marks.pop(seat.name, None)
            return False
        record = seat.record()
        if record is None:
            return False  # follow needs a baseline before the first recorded turn
        mark = (record, record_fingerprint(record))
        if self.work_marks.get(seat.name) == mark:
            return self.working.get(seat.name)
        try:
            state = seat.harness.state(record)
        except OSError:
            return None
        self.work_marks[seat.name] = mark
        return state.turn_open

    def pane_died(self, seat: Seat, pane, launch=None) -> None:
        """Retain death from the pane already read and fill in facts that become known later."""
        from . import pane_death

        logged = self.__dict__.setdefault("dead_panes", {})
        stamp = (launch.at if launch is not None and (launch.pane, launch.pid) == (pane.id, pane.pid) else None)
        identity = (pane.id, pane.pid, stamp)
        previous = logged.get(seat.name)
        when, status = pane.died_at, pane.exit_status
        if previous is not None and previous[0] == identity:
            when = when if when is not None else previous[1]
            status = status if status is not None else previous[2]
        observed = (identity, when, status)
        if observed != previous:
            died = when.isoformat(timespec='seconds') if when is not None else None
            binding = {'launch_at': stamp} if stamp is not None else {}
            self.log("pane-dead", seat=seat.name, pane=pane.id, pid=pane.pid, died=died, status=status, **binding)
            logged[seat.name] = observed

        errors = self.__dict__.setdefault('pane_death_errors', {})
        if stamp is None or not seat.spec.up:
            errors.pop(seat.name, None)
            return
        if observed == previous and seat.name not in errors:
            return
        try:
            pane_death.remember(seat.trusted, launch, when, status)
        except OSError as error:
            # A seat's marker is supplemental evidence. Retry on the next observation without relogging the death.
            reason = f'could not save {pane_death.FILE}: {error.strerror or error}'
            if errors.get(seat.name) != reason:
                errors[seat.name] = reason
                self.log('error', step='pane-death', seat=seat.name, error=reason)
        else:
            errors.pop(seat.name, None)

    def looks(self) -> None:
        """The door's one look at what it could not confirm (law: one-door): record first, then the screen.

        Its candidates come from the attempts reconcile already loaded this pass: a pass with nothing
        unconfirmed resolves no seat and opens no journal."""
        records = self.loaded_attempts if self.loaded_attempts is not None else self.attempts.all()
        waiting = pending_delivery.candidates(records)
        if not waiting:
            return
        for seat in self.resolved_seats():
            if seat.name not in waiting:
                continue
            service_wait.defer(self)
            try:
                for line in pending_delivery.one_look(self, seat, records):
                    self.log("look", seat=seat.name, proof=line)
            except (ShipError, OSError, TmuxError) as error:
                self.log("error", step="looks", seat=seat.name, error=str(error))

    def show_window(self, seat: Seat) -> str | None:
        """Show the seat's window in its session, or say why not; nothing is typed, closed or resized."""
        session = seat.session
        if session.human:
            return "a human's session"
        pane = seat.pane()  # law: identity
        if pane is None or pane.dead:
            return "no live pane of its launch"
        if pane.session != session.title:
            return f"its pane is in session {pane.session!r}, not {session.title!r}"
        if self.tmux.session_environment(session.title, "QD_SHIP") != str(self.ship.folder):
            return f"session {session.title!r} is not this ship's"
        view = self.tmux.session_view(session.title)
        if view is None or pane.id not in view.pane_windows:
            return "session unreadable"
        target = view.pane_windows[pane.id]
        if target == view.active:
            return None
        if view.scrolling:
            return "a human is scrolling in the session"
        if any(time.time() - last < TYPING_QUIET for last in view.inputs):
            return "a human is typing in the session"
        if view.inputs and view.windows[target][1:] != view.windows[view.active][1:]:
            return "showing it would resize its window"
        try:
            self.tmux.select_window(pane.id, expected_pid=pane.pid)
        except TmuxError as error:
            return str(error)
        return None

    @resting_failover.reading_pass()
    def compactions(self) -> None:
        from . import break_alert, compaction, compaction_alert
        previous = getattr(self, '_desk_deferrals', {})
        self._desk_deferrals = {}  # only consecutive busy passes of the very same start count
        selected = {spec.name for spec in self.ship.seats.values()
                    if spec.fresh_after_compactions or compaction.path(self.runtime, spec.name).exists()
                    or compaction_alert.path(self.runtime, spec.name).exists()}
        if not selected:
            return
        for seat in self.resolved_seats():
            if seat.name not in selected:
                continue
            held = None  # a busy post's hold, in its own words, whole: nothing was ended; any other outcome clears it
            count_only = False
            try:
                try:  # the pass's short wait for its post; once owned, its fresh start waits for no post
                    compaction.tick(seat, store=self.store, service=self)
                except DeskBusy as busy:
                    start, count, until, was_expired = previous.get(seat.name, (None, 0, None, False))
                    if start != busy.start:
                        count, until = 0, None
                    # Keep the original window if expiry has already taken the hold out of force.
                    count += 1
                    until = until or busy.until
                    expired = until is not None and post.now() >= until
                    self._desk_deferrals[seat.name] = busy.start, count, until, expired
                    held = str(busy)  # stable before expiry, so the service need not rewrite it every pass
                    if until is None or expired:
                        held += f" ({count} {'pass' if count == 1 else 'passes'})"
                        count_only = count > 1 and (until is None or was_expired)
                    if expired:
                        held += f', delivery hold expired at {until.isoformat()}'
                except BusyHeld as busy:
                    held = str(busy)
                compaction_alert.step(self, seat)
                break_alert.step(self, seat)  # the requester's one wake about this seat's break (compaction._break)
            except ship_locks.Busy as busy:
                self.log('skipped', step='compactions', seat=seat.name, reason=str(busy))
            except (OSError, ShipError) as error:
                self.log('error', step='compactions', seat=seat.name, error=repr(error))
            finally:
                Service.seat_hold(self, 'compactions', seat, held, count_only=count_only)

    @resting_failover.reading_pass()
    def requested_starts(self) -> None:
        """The ship's own counted start of a refresh-enabled crew seat at its break, on its systems seat's request
        (requested_start): decided under the seat's post, filed after it, and its one wake (break_alert.requested)."""
        from . import break_alert, requested_start
        for seat in self.resolved_seats():
            if not requested_start.eligible(seat) and not requested_start.path(self.runtime, seat.name).exists():
                continue
            try:
                filing = requested_start.step(seat, self.store, service=self)
                if filing is not None:
                    requested_start.file(seat, *filing)
                break_alert.requested(self, seat)
                requested_start.release_refused(seat)  # after the decision: its refused request's own hold, if any
            except ship_locks.Busy as busy:
                self.log('skipped', step='requested-starts', seat=seat.name, reason=str(busy))
            except (OSError, ShipError) as error:
                self.log('error', step='requested-starts', seat=seat.name, error=repr(error))

    def output_limits(self) -> None:
        """A seat whose last turn stopped at its output limit with its order open: its alarm, once, to the systems seats."""
        from . import output_limit
        for seat in self.resolved_seats():
            try:
                output_limit.step(self, seat)
            except ship_locks.Busy as busy:
                self.log('skipped', step='output-limits', seat=seat.name, reason=str(busy))
            except (OSError, ShipError) as error:
                self.log('error', step='output-limits', seat=seat.name, error=repr(error))

    def person_quiet(self) -> None:
        """For each seat in a human session: keep the person's quiet time, and post its one wake when due; and keep
        the fact of a turn left open with no new step, which the status line and the alarm read on later passes."""
        from . import person_quiet, stalled_turn
        for seat in self.resolved_seats():
            if not seat.session.human:
                continue
            try:
                person_quiet.tick(seat, self.store)
            except ship_locks.Busy as busy:
                self.log('skipped', step='person_quiet', seat=seat.name, reason=str(busy))
            except (OSError, ShipError) as error:
                self.log('error', step='person_quiet', seat=seat.name, error=repr(error))
            stalled_turn.observe(seat)  # raises nothing: a failed reading keeps the fact as it was

    def request_fresh_handoff(self, seat: Seat, *, reason: str, caller: str | None = None,
                              expected_launch=None):
        """Stage the record-size handoff for this launch (record_growth), returning its disposition and proof."""
        from . import fresh_handoff
        return fresh_handoff.request(seat, reason=reason, caller=caller, expected_launch=expected_launch, service=self,
                                     record_size=True)

    @resting_failover.reading_pass()
    def fresh_handoffs(self) -> None:
        from . import fresh_handoff
        if not fresh_handoff.folder(self.runtime).is_dir():
            return
        for seat in self.resolved_seats():
            Service.mail_checkpoint(self, 'fresh_handoffs')
            with Service.seat_guard(self, 'fresh_handoffs', seat):
                fresh_handoff.tick(self, seat)

    @resting_failover.reading_pass()
    def fresh_after_order(self) -> None:
        """Read each fresh decision once; start fresh outside that read-only view."""
        from . import program_rollout, render_lend

        attempts = getattr(self, 'attempts', None)
        for seat in self.resolved_seats():
            Service.mail_checkpoint(self, 'fresh_after_order')
            with Service.seat_guard(self, 'fresh_after_order', seat):
                def candidate_ready():
                    return program_rollout.fresh_candidate_ready(seat, self.store, attempts)

                with post.reading_pass(store=self.store, attempts=attempts):
                    candidate = candidate_ready()
                    ready = candidate or Service._fresh_after_order_ready(self, seat)
                if not ready:
                    Service._clear_relaunch_retry(self, seat, 'after-order fresh start', keep_down=True)
                    continue
                # A fresh start can carry the next order itself. Keep the
                # closing report as the trigger for the first pass after return.
                if render_lend.held(self.ship.runtime, seat.name):
                    service_wait.defer(self)
                    continue
                action = (lambda: Service._fresh_closed_order(self, seat, candidate_ready)) if candidate else (
                    lambda: Service._fresh_closed_order(self, seat))
                Service._automatic_transition(self, seat, 'after-order fresh start', action)

    def _fresh_closed_order(self, seat, recheck=None):
        from . import relaunch_intent
        from . import end_proof
        # An automatic fresh start under its own rules (hand_door, the closed order): not the hand's input proof.
        from .seat import warm_post_readers
        # The service's warm readers are lent to this seat's carriage alone (warm_post_readers); the decision and its
        # recheck read as before, outside any new view.
        with (relaunch_intent.section(self, seat, 'after-order', resume=False, automatic=True), end_proof.automatic(),
              warm_post_readers(seat, getattr(self, 'store', None), getattr(self, 'attempts', None))):
            proof = seat.fresh(recheck=recheck) if recheck is not None else seat.fresh()  # law: context-is-cache
        self.log('fresh', seat=seat.name, proof=proof)

    def _fresh_after_order_ready(self, seat) -> bool:
        """The current orders, recovery and recorded completion; never a lifecycle action."""
        from . import compaction, fresh_handoff
        from . import hand_door
        if (getattr(seat, 'withdrawn_pool', None) is not None
                or seat.session.human or seat.spec.fresh != "after-order" or not seat.is_up
                or resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR
                or fresh_handoff.active(seat.ship.runtime, seat.name)
                or hand_door.blocks_fresh(seat, self.store, getattr(self, 'attempts', None)) or recovery.held(seat)):
            return False
        launched = seat.launched()
        if launched is None:
            return False
        try:
            protocol = compaction.protocol_requests(seat)
        except ShipError:
            return False  # unknown protocol identity cannot authorize another automatic path
        closed = max((report.at for order in self.store.for_seat(seat.name)
                      if order.kind == "order" and order.id not in protocol
                      and not (order.sender == order.to and order.re in protocol)
                      and not (seat.spec.role == 'hand' and post.marked_handoff(self.runtime, order))
                      and (report := self.store.closing_report(order))
                      and report.at > launched.when), default=None)
        if seat.spec.role == "hand":
            # A hand's order in hand may be a question: closed by the hand's own answer, it ends that order as a
            # report ends an order, and the fresh start carries the next (hand_door).
            from . import hand_door
            answered = hand_door.closed_by_hand(self.store, seat.name, launched.when, protocol)
            closed = max((at for at in (closed, answered) if at is not None), default=None)
        if closed is None or (record := seat.record()) is None:
            return False
        try:
            state = seat.harness.state(record)
        except OSError:
            return False  # no screen or default idle reading can prove a recorded closing turn
        if (state.turn_open is False and state.queue_error is None and not state.queued
                and any(turn.timed and turn.started is not None and turn.ended is not None
                        and turn.started <= closed <= turn.ended for turn in state.completed_turns)):
            return True
        return False

    def _brief_stamp(self) -> tuple:
        """Fingerprint rendered inputs through the renderer, including session and selection.

        No publication or selection alarm belongs to this reading. An unresolved seat
        keeps a marker until ordinary rebrief can resolve and render it.
        """
        selected = seats(self.ship, self.tmux, False)
        texts = {seat.name: standing.brief(self.ship, seat.spec).text
                 for seat in selected if not isinstance(seat, UnresolvedSeat)}
        self.brief_texts = texts  # reuse this pass's exact text when publication owns it
        return tuple((seat.name, hashlib.sha256(texts[seat.name].encode()).digest()
                      if seat.name in texts else None) for seat in selected)

    def credentials(self) -> None:
        """A seat whose credential link became a file has refreshed the token: reseed the pool and relink.

        A seat whose program outlived its closed pane at down is not reseeded while that program lives;
        once it has ended, its retirement is finished here: reseeded, and its launch removed. A seat whose sandbox
        was held at its stop is taken here too, retiring or not: each pass ends its held processes again, and the
        hold lifts once none of them runs (never by age; an unreadable hold still holds).
        """
        ready = []
        for seat in self.resolved_seats():
            if self.credential_ready(seat):
                ready.append(seat)
                continue
            service_wait.defer(self)  # the main pass still owns this lifecycle retirement
            try:
                if proof := seat.finish_retirement():
                    self.log("retired", seat=seat.name, proof=proof)
            except lifecycle.Busy:
                continue  # the owner of the transition still owns its retirement
            except ShipError as error:
                self.log("error", step="retire", seat=seat.name, error=str(error))
        for line in credential.reseed(self.ship, ready):
            self.log("credential", proof=line)
        try:
            for line in credential.settle_held(self.ship):  # a retired seat's home kept for its renewal
                self.log("credential", proof=line, by="held")
        except Exception as error:
            self.log("error", step="credential-held", cause=watch_cause(error))
        try:
            names = credential.linked_names(self.ship, ready)
        except Exception as error:
            names = []
            self.log("error", step="credential-watch", error=repr(error))
        self.credential_watch = (ready, names)

    @staticmethod
    def credential_ready(seat: Seat) -> bool:
        """Whether a seat's home is the pool's to reseed now: neither retiring nor held at its sandbox's stop."""
        from . import jail_end
        return seat.retiring() is None and jail_end.held(seat.trusted) is None

    def seed_credential_watch(self) -> None:
        """At the start, before the first pass: the seats the watch reseeds and the linked names it looks at.

        The pass names them only at its credential step, a minute or more into the first pass; a renewal in that
        time would leave the other seats on the retired token until then. This reading only names: it finishes
        no retirement, settles no held home and reseeds nothing, and it raises no selection alarm. A name already
        detached at the start is a renewal the watch handles on its first tick. A failure leaves the watch empty
        until the pass names its seats, as before.
        """
        try:
            ready = []
            for seat in seats(self.ship, self.tmux, False):
                if isinstance(seat, UnresolvedSeat):
                    continue  # the pass holds its selection, as ever
                seat.defer_opening = True  # as resolved_seats: service-owned seats advance their opening on passes
                if self.credential_ready(seat):
                    ready.append(seat)
            names = credential.linked_names(self.ship, ready)
        except Exception as error:
            self.log("error", step="credential-watch", cause=watch_cause(error))
            return
        self.credential_watch = (ready, names)

    def watch_credentials(self, stop: threading.Event) -> None:
        """Between passes: a linked credential name that became a file is a renewal; reseed the pool at once.

        A renewal retires the token the other seats still hold, so they fail until the pool's file has it; the pass
        alone left that gap for minutes. Only names are looked at, twice a second; a detached file already handled
        is not handled again until it changes. The pass still reseeds as before.
        """
        handled: frozenset = frozenset()
        failing: set[str] = set()  # the causes logged since the watch last ran clean: each once, never per tick
        while not stop.wait(credential.WATCH_SECONDS):
            try:
                seats, names = self.credential_watch
                marks = credential.detached_marks(names)
                skipped = False
                if marks and not marks <= handled:
                    lines = credential.reseed(self.ship, seats)
                    for line in lines:
                        self.log("credential", proof=line, by="watch")
                    skipped = credential.deferred(lines)
                    if not skipped:  # deferred work stays eligible for the next tick
                        marks = credential.detached_marks(names)  # what is left detached after the reseed: retained ones
                if not skipped:
                    handled = marks
            except Exception as error:  # the watch never stops the service; the pass still reseeds
                cause = watch_cause(error)
                if cause not in failing:
                    failing.add(cause)
                    self.log("error", step="credential-watch", cause=cause)
                continue
            if failing and not skipped:  # a round skipped on the lock did no work: it is not a clean round
                self.log("credential-watch-cleared", causes=sorted(failing))
                failing = set()

    def authentications(self) -> None:
        from . import auth_failure
        auth_failure.run(self)


    @record_owner.reader_pass()
    def account(self) -> None:
        """Read sources first, commit record accounting once, then make due usage attempts.

        Program/screen/provider calls never run under the record write lock.
        Checkpoints and machine/source caches describe only committed accounting.
        """
        if getattr(self, '_accounting_tick', False):
            from .accounting_slices import Driver
            if not hasattr(self, 'account_driver'):
                self.account_driver = Driver()
            # Schedule the independent quota duty when accounting actually runs,
            # including while its child is busy. A disabled duty schedules no work.
            self.usage_pending = True
            return self.account_driver.step(self)
        before = accounting_health.visible(self).shown()
        try:
            observations, notices, human_readings = self.account_records()
        except Exception as error:
            accounting_health.report_record_failure(self, error, post.now())
            self.publish_accounting_health(force=True)
            self.accounting_shown_changed(before)
            return  # no per-pass raw exception log; the bounded operational alarm owns this failure
        accounting_health.report_success(self, self.accounting_health)
        self.publish_accounting_health(force=True)
        self.accounting_shown_changed(before)
        # These duties happen after commit. Their failures retain tick's existing
        # error visibility and cannot be misreported as rolled-back accounting.
        for event, data in notices:
            self.log(event, **data)
        for seat, record, state, turns, stamp in human_readings:
            from . import turn_failure
            turn_failure.publish(seat, record, state, turns, stamp)
        with self._track_usage_pass():
            for seat, _, launched, live, _, _, _, _ in observations:
                quota.refresh(self, seat, live, launched)
            quota.refresh_declared(self)

    def source_status_changed(self) -> None:
        """A source loss, return or unattended-order transition supersedes even an unfinished status reading."""
        from . import status_snapshot

        self.status_checked = None
        self.status_refresh = 0
        if (reader := getattr(self, 'status_reader', None)) is not None and reader.job is not None:
            reader.job.obsolete = reader.job.superseded = True
        for path in (self.runtime / presentation.NAME, status_snapshot.path(self.runtime)):
            try:
                path.unlink(missing_ok=True)
            except OSError as error:
                # A publication fault cannot roll back or reclassify committed accounting.
                with contextlib.suppress(OSError):
                    self.log('error', step='invalidate_status', error=type(error).__name__)

    def accounting_shown_changed(self, before) -> None:
        """A status snapshot taken before the outcome would disagree with it: the next status check republishes."""
        if accounting_health.visible(self).shown() != before:
            self.status_checked = None

    @contextmanager
    def _track_usage_pass(self):
        """Coalesce confirmed rollbacks across the duty, including an earlier settlement in this tick."""
        if getattr(self, '_usage_pass', None) is not None:
            yield
            return
        started = self._usage_pass = accounting_health.UsagePass()
        try:
            yield
        finally:
            self._usage_pass = None
            if started.rollback is not None or started.committed:
                self._usage_commit_outcome(started.rollback)

    def _usage_commit_outcome(self, error):
        if (active := getattr(self, '_usage_pass', None)) is not None:
            active.note(error)
            return
        health = self.usage_accounting_health
        if error is None and not health.failures:
            return
        before = accounting_health.visible(self).shown()
        if error is None:
            accounting_health.report_success(self, health)
        else:
            accounting_health.report_failure(self, error, post.now(), health=health)
        self.publish_accounting_health(force=True)
        self.accounting_shown_changed(before)

    def refresh_usage(self):
        """Live provider evidence is independent of a historical accounting backlog."""
        if not getattr(self, 'usage_pending', False):
            return
        self.usage_pending = False
        with self._track_usage_pass():
            for seat in self.resolved_seats():
                with Service.seat_guard(self, 'refresh_usage', seat):
                    pane = seat.pane()
                    quota.refresh(self, seat, pane is not None and not pane.dead, seat.launched())
            try:
                quota.refresh_declared(self)
            except ledger.UsageCommitRolledBack:
                pass  # the ledger reported the rollback to this pass

    @admission_keys.proof_pass()
    def account_records(self, *, source_records=None, source_screens=None, source_walls=None,
                        replay=True, process_table=None, source_reader_keys=None, program_reader=None):
        """Prepare and commit the pass; callers handle only its accounting outcome."""
        # The epoch this pass reads for: a full replay pass that commits under it records its completion.
        epoch = getattr(self, 'accounting_epoch', None)
        # Settle a standalone usage write before reading records. A failed settlement counts as a failed pass.
        self.ledger.prepare_usage()
        if process_table is None:
            process_table = machine.processes()
            program_reader = machine.executable_basename
        observations, notices, human_readings = [], [], []
        marks, errors = dict(self.read_marks), dict(self.account_errors)
        holds, held = dict(getattr(self, 'read_holds', {})), {}
        spans = {}  # record -> (raw size, limit, resource, unit): read stopped at a bound
        projections = {}  # scalar budget evidence from guarded native streams
        meters = deepcopy(self.meters)
        checkpoints, record_marks = {}, {}
        admission = admission_keys.snapshot(getattr(self, 'ship', None)) if replay or source_reader_keys is None else None
        reader_keys = admission_keys.readers(admission) if source_reader_keys is None else source_reader_keys
        for seat in self.resolved_seats():
            try:
                pane, launched = seat.pane(), seat.launched()
            except ShipError as error:  # its own launch record refused: that seat alone is held, never the pass
                if not Service.start_waits(self, seat.name, error):  # a start inside its gate's bound waits instead
                    Service.seat_hold(self, 'account_records', seat, error)
                continue
            Service.seat_hold(self, 'account_records', seat, None)
            live = pane is not None and not pane.dead
            if pane is not None and pane.dead:
                self.pane_died(seat, pane, launched)
            current = seat.record()
            prepared = self.ledger.provenance.prepare(seat, current, launched)
            meter = meters.get(seat.name)
            if live:
                launch_start = getattr(launched, 'start', None)
                details = machine.process_details_allowed(seat)
                if (meter is None or meter.root != pane.pid or meter.launch_start != launch_start
                        or meter.process_details != details):
                    meter = meters[seat.name] = machine.Meter(pane.pid, launch_start=launch_start, process_details=details)
                meter.sample(process_table, program_reader=program_reader)
            reads = []
            for owned in (source_records[seat.name] if source_records is not None else record_owner.records(seat)):  # law: every-turn-accounted
                record = owned.path
                # law: every-turn-accounted -- a pool not declared for the seat is never charged; the turn counts unattributed
                pool = (launched.pool if (record == current and launched and launch_pool_refusal(seat, launched) is None)
                        else UNKNOWN)
                stamp, evidence = None, None
                try:
                    stamp = ledger.record_stamp(owned)
                    if not owned.transient and not stamp[1][0][0] and source_present(str(record)) is False:
                        # Only metadata proves absence. A registry failure, permissions error or
                        # unsupported representation still follows its own ordinary error path.
                        errors.pop(record, None)
                        marks.pop(record, None)
                        reads.append((record, pool, stamp, None, (), None, None, ledger.GONE_EVIDENCE))
                        continue
                    if owned.reader is None and not owned.transient:
                        # law: every-turn-accounted -- a record whose reader is unknown is settled once
                        errors.pop(record, None)
                        if empty_record(stamp[1]):
                            reads.append((record, pool, stamp, None, (), None, None, None))  # no turns, whatever reads it
                            continue
                        settlement = settlement_of(stamp, owned.reason)
                        if self.ledger.settled(record) != (owned.reason, settlement):
                            notices.append(("error", dict(step="account", seat=seat.name, record=record.name,
                                                          error=owned.reason, settled=True)))
                            reads.append((record, pool, stamp, None, (), owned.reason, None, settlement))
                        continue
                    # The launches joined to this record. A down seat or a newer launch of another record does not move it.
                    launch = self.ledger.provenance.owning_launch(prepared[0], record)
                    framework, mark = admission_keys.accounting_keys(seat, owned, reader_keys, stamp)
                    record_marks[record] = mark
                    evidence = (mark, owned.reason, record_fingerprint(record_owner.registry(seat.trusted)), launch)
                    # New launch/price evidence for this record must be reconciled even if its bytes stand still.
                    # A mark made inside a time-bound unknown is read again once that unknown has passed: once, since
                    # the read that follows sets a new hold or none.
                    if marks.get(record) == mark and prepared[2] is None:
                        if not held_reading.due(holds.get(record)):
                            continue
                        holds.pop(record)
                    checkpoint = self.ledger.accounting_evidence(
                        seat.name, stamp, owned.reason, launch, framework)
                    # Even a restored file matching the last checkpoint must clear its absence notice.
                    if (checkpoint is not None and self.ledger.accounted(record, checkpoint)
                            and self.ledger.settled(record) is None):
                        marks[record] = mark
                        continue
                    prior = errors.get(record)
                    if prior is not None and prior[0] == evidence and time.monotonic() < prior[2]:
                        continue
                    state, turns = owned.read()
                    # Reading concurrently appended bytes must not certify the later file.
                    try:
                        stable = stamp == ledger.record_stamp(owned)
                    except OSError:
                        stable = False
                    if (stable and getattr(owned.reader, 'native_status_stream', False)
                            and (usage := getattr(state, 'projection_usage', None)) is not None
                            and ledger.projection_matches(usage, stamp)):
                        projections[record] = usage
                    # A stable record read whole is accounted: one with turns and a known turn state, or one that reads
                    # as no turns with no turn open, a complete reading of nothing. A record whose turn state is
                    # unknown keeps its ordinary read/error checks, empty or not.
                    complete_empty = not turns and state.turns == 0 and state.turn_open is False
                    if stable and state.turns is not None and state.turn_open is not None and (turns or complete_empty):
                        checkpoints[record] = checkpoint
                    if stable and state.turn_open is None and (hold := held_reading.unknown_until(owned)) is not None:
                        held[record] = hold
                except OSError as error:
                    message = str(error)
                    if (getattr(owned.reader, 'native_status_stream', False)
                            and (usage := getattr(error, 'projection_usage', None)) is not None):
                        try:
                            pass_stamp = ledger.record_stamp(owned)
                        except OSError:
                            pass_stamp = None
                        if pass_stamp == stamp and ledger.projection_matches(usage, stamp):
                            projections[record] = usage
                            if usage.exhausted is not None and getattr(error, 'limit', None) is not None:
                                spans[record] = usage.stamp[2], error.limit, usage.exhausted, error.unit
                    if getattr(error, 'size', None) is not None and getattr(error, 'bound', None) is not None:
                        spans[record] = error.size, error.bound, None, None
                    prior = errors.get(record)
                    if prior is None or prior[:2] != (evidence, message):
                        notices.append(("error", dict(step="account", seat=seat.name, record=record.name, error=message,
                                                      error_type=accounting_health.error_type(
                                                          error, accounting_health.record_failure_types(),
                                                          accounting_health.OTHER_RECORD_FAILURE))))
                    errors[record] = evidence, message, time.monotonic() + ACCOUNT_RETRY
                    reads.append((record, pool, stamp, None, (), message, owned.reader, None))
                    continue
                errors.pop(record, None)
                reads.append((record, pool, stamp, state, turns, None, owned.reader, None))
            screen = (source_screens.get(seat.name) if source_screens is not None else
                      Door(seat).screen() if live and seat.harness.screen_walls else None)
            observations.append((seat, pane, launched, live, current, prepared, reads, screen))

        with self.ledger.record_pass() as book:
            pass_changes = book.db.total_changes  # the accounting writes of this one pass, measured from here
            for seat, pane, launched, live, current, prepared, reads, screen in observations:
                for changed in book.provenance.sync(seat, current, launched, commit=False, prepared=prepared):
                    marks.pop(changed, None)
                meter = meters.get(seat.name)
                for record, pool, stamp, state, turns, error, reader, settlement in reads:
                    if settlement == ledger.GONE_EVIDENCE:
                        if notice := book.note_absence(record, seat.name, pool):
                            message, new = notice
                            notices.append(("error", dict(step="account", seat=seat.name, record=record.name,
                                                          error=message, settled=True, newly_gone=new)))
                        continue
                    if record in projections:
                        book.save_projection_usage(record, projections[record])
                    if error is not None:
                        # A failed probe has its own notice above. It cannot prove that a missing
                        # file returned, so keep the absence and the last successful checkpoint.
                        if stamp is None or not stamp[1][0][0]:
                            prior = book.settled(record)
                            if prior and prior[1] in (ledger.GONE_EVIDENCE, ledger.NEW_LOSS):
                                continue
                        book.mark_accounted(record, None)
                        book.mark_record(record, seat.name, pool, error, commit=False, evidence=settlement)
                        if record in spans:  # law: every-turn-accounted: what was never read is shown, not guessed
                            size, limit, resource, unit = spans[record]
                            book.mark_unread_span(record, seat.name, pool, size, limit, post.now().isoformat(),
                                                  resource=resource, unit=unit, commit=False)
                        marks.pop(record, None)
                        continue
                    complete = record in checkpoints
                    span_remains = not complete and book.has_unread_span(record)
                    if span_remains and stamp[1][0][0]:
                        prior = book.settled(record)
                        if prior and prior[1] in (ledger.GONE_EVIDENCE, ledger.NEW_LOSS):
                            # Presence clears the loss even when this reading cannot close an earlier span.
                            book.mark_record(record, seat.name, pool, 'source returned with unread span',
                                             commit=False, evidence=ledger.PRESENT_INCOMPLETE)
                    if state is None:  # an empty record of unknown reader: settled, with nothing to account
                        if not span_remains:
                            book.mark_record(record, seat.name, pool, None, commit=False)
                        continue
                    extra = getattr(state, 'extra_usage', ())
                    if source_walls is None:
                        book.quota.record(record, seat.name, state.walls, book.provenance, post.now(),
                                          commit=False, extra_readings=extra)
                    else:
                        source_walls(record, seat.name, state.walls, post.now(), extra)
                    incomplete = "incomplete turn state in record" if (state.turns is None or state.turn_open is None) else None
                    # Usage the reader found outside every turn (its unassigned_usage): unattributed ledger turns,
                    # priced as any turn is, filed before the conversation's own turns so its last turn stays last.
                    unassigned = list(getattr(state, 'unassigned_usage', ()) or ())
                    if turns or unassigned:
                        qualify = getattr(reader, "price_turn", lambda turn, price: turn)
                        from .harness import key_prices

                        def priced(items):
                            prices = [book.provenance.price(record, t.started, t.ended) for t in items]
                            return [key_prices.priced(qualify(t, price), price) for t, price in zip(items, prices)]
                        turns, unassigned = priced(turns), priced(unassigned)
                        measure = (live and record == current and meter is not None and state.turn_open is False
                                   and bool(turns))
                        figures = meter.result(turn_started=turns[-1].started) if measure else None
                        written = book.ingest(seat.name, UNKNOWN, record, [*unassigned, *turns], self.store, figures,
                                              commit=False)
                        if written:
                            if live and record == current and turns:
                                meters[seat.name] = meter.next_turn(turns[-1].started, turns[-1].ended)
                            notices.append(("ledger", dict(seat=seat.name, record=record.name, turns=written)))
                    if incomplete or not span_remains:
                        seen = ledger.PRESENT_INCOMPLETE if incomplete and stamp[1][0][0] else None
                        book.mark_record(record, seat.name, pool, incomplete, commit=False, evidence=seen)
                    if complete:
                        book.clear_unread_span(record, commit=False)
                    if not span_remains or record in held:
                        marks[record] = record_marks[record]
                    else:
                        marks.pop(record, None)
                    if record in held:
                        holds[record] = held[record]
                    else:
                        holds.pop(record, None)
                    if complete:
                        book.mark_accounted(record, checkpoints[record])
                    if record == current and seat.session.human:
                        human_readings.append((seat, record, state, turns, stamp[1]))
                quota.observe_screen(book, seat, screen, launched, commit=False)
            if replay:
                book.attributions.replay(self.store, self.runtime, commit=False, retry_interval=ACCOUNT_RETRY,
                                         framework=getattr(self, 'status_framework', None),
                                         reader_keys=admission_keys.attributions(admission)
                                         if getattr(self, 'status_framework', None) is not None else None,
                                         release=admission_keys.service_attribution_release(
                                             getattr(self, 'ship', None), self.resolved_seats()))
                settling = book.catching_up()  # a read: no transaction begins for it
                book.finish_catchup(getattr(self, 'accounting_epoch', None))
                # A full pass that committed accounting changes or settled its catch-up records its completion in
                # this same transaction; an unchanged pass attempts no write (design/ledger.md: no DML unchanged).
                if (source_records is None and epoch is not None and epoch == getattr(self, 'accounting_epoch', None)
                        and (book.db.total_changes != pass_changes or (settling and not book.catching_up()))):
                    book.record_completion(epoch)  # guarded on the progress row itself (Ledger.record_completion)

        self.read_marks, self.account_errors, self.meters = marks, errors, meters
        self.read_holds = {record: hold for record, hold in holds.items() if record in marks}
        return observations, notices, human_readings

    @staticmethod
    def resumes_on(seat: Seat, pool: str) -> bool:
        """Whether a move to ``pool`` keeps the conversation, as Seat.failover_to decides."""
        return getattr(seat, 'declaration', seat.spec).for_pool(pool).harness == seat.spec.harness and seat.resumable()

    @staticmethod
    def _record_identity_hold(reason: str) -> bool:
        """A hold that means the joined conversation itself cannot be read."""
        return reason in (idle.REASONS['record'], 'its record is unreadable', 'it has no joined record')

    def _stage_unproved_select(self, seat: Seat, error, pool: str) -> str:
        """The current pool can still take a turn, so the chosen pool waits on the shared handoff."""
        from . import fresh_handoff
        result = fresh_handoff.request(seat, reason=error.reason, expected_launch=error.launch, service=self,
                                       restart=True, pool=pool, immediate=False, explicit=True)
        return result.proof

    def _fresh_unproved_move(self, seat: Seat, error, pool: str, *, ready=None):
        """Start with the ordinary fresh carriage on the pool the relaunch section already chose."""
        from . import fresh_handoff
        return fresh_handoff.request(seat, reason=error.reason, expected_launch=error.launch, service=self,
                                     restart=True, pool=pool, enclosed=True, ready=ready)

    def _fresh_unproved_select(self, seat: Seat, error, pool: str, source: str, *, binding, ready=None) -> str | None:
        result = self._fresh_unproved_move(seat, error, pool, ready=ready)
        if result.disposition == 'waiting-idle':
            return None
        if result.disposition != 'started':
            category = 'outcome-unknown' if result.disposition == 'start-failed' else 'fresh-handoff-held'
            move_hold.publish_wall(seat, binding, source, category, target=pool)
            self.log('select', seat=seat.name, pool=pool, skipped=result.proof)
            return result.proof
        self.report_pool_move(seat, f'moved to pool {pool} from {source} by qd set')
        self.log('select', seat=seat.name, pool=pool, came_from=source, proof=result.proof)
        return f'{seat.name} moved to {pool} from {source}\n{result.proof}'

    @resting_failover.reading_pass()
    def failover(self) -> None:
        """At a wall, try eligible later choices first, then earlier choices in declared order."""
        for seat in self.resolved_seats():
            Service.mail_checkpoint(self, 'failover')
            with Service.seat_guard(self, 'failover', seat):
                Service._failover_seat(self, seat)

    def _failover_seat(self, seat: Seat) -> None:
        from . import relaunch_intent
        from .harness import resume_target

        if getattr(seat, 'withdrawn_pool', None) is not None:
            Service._clear_relaunch_retry(self, seat, 'pool move')
            return  # the running launch can receive post while its move is held
        held = resting_failover.hold_state(seat)
        attempt = resting_failover.current_attempt(seat)
        if held is not resting_failover.Hold.CLEAR:
            service_wait.defer(self)
            Service._clear_relaunch_retry(self, seat, 'pool move')
            if (attempt is not None and attempt.phase == 'launched' and seat.is_up
                    and (started := seat.launched()) is not None and started.at == attempt.destination):
                resting_failover.observe_screen(seat, attempt, Door(seat).screen(), started)
            return  # authentication resolves first use from the record before routing resumes
        if getattr(seat.pool, 'paid_by_key', False) and seat.is_up:
            try:
                with self.ledger.record_pass() as book:
                    quota.observe_key_refusal(book, seat, commit=False)
            except (OSError, ValueError) as error:
                self.log('failover', seat=seat.name, skipped=f'key refusal unread: {type(error).__name__}')
        signed_out.settle(seat)  # forget each subscription proved signed in again since it was observed signed out
        signed = signed_out.observed(self, seat)
        if signed is None:
            signed_out.clear(seat)
        elif len(seat.spec.pools) < 2:
            signed_out.publish(seat, signed, signed_out.SINGLE)  # law: nothing-waits-silently
        if len(seat.spec.pools) < 2 or recovery.held(seat) or relaunch_intent.pending(seat):
            Service._clear_relaunch_retry(self, seat, 'pool move')
            return
        if not seat.is_up:
            Service._clear_relaunch_retry(self, seat, 'pool move', keep_down=True)
            return
        from .limit_dialog import Move
        if (dialog := Move.observe(self, seat)) is not None:
            if dialog.ready():
                def move():
                    if (proof := dialog.apply()) is not None:
                        self._report_failover(seat, dialog.target, dialog.launch.pool, proof, returning=False,
                                              cause=(dialog.crossing_proof and dialog.crossing_proof.notice)
                                              or dialog.screen.quota)

                Service._automatic_transition(self, seat, 'pool move', move, target=dialog.target)
            return
        retry = self.__dict__.get('relaunch_retries', {}).get((seat.name, 'pool move'))
        if retry is not None and (retry.down or retry.inputs[0] != Service._relaunch_inputs(seat)):
            Service._clear_relaunch_retry(self, seat, 'pool move')
        if (getattr(seat.harness, 'screen_walls', False) and self.ledger.catching_up()
                and not quota.current_walled(seat, self.ledger)):
            screen = Door(seat).screen()
            if screen is not None and screen.quota:
                with self.ledger.record_pass() as book:
                    quota.observe_screen(book, seat, screen, seat.launched(), commit=False)
        walled = quota.current_walled(seat, self.ledger)
        from . import subscription_break, subscription_choice
        move = subscription_choice.routine(self, seat, weekly=not walled and signed is None)
        if move is subscription_break.MISSING:
            move.publish(seat)
        elif move:
            if move.ready():
                Service._automatic_transition(self, seat, 'pool move', move.apply, target=move.choice.pool)
                return
        if not walled and signed is None:
            self._back_from_key(seat)
            return
        if not walled:
            # Signed out, at no wall: moved as at one, to another subscription it names (signed_out).
            Service._signed_out_move(self, seat, signed)
            return

        binding, came_from = move_hold.generation(seat), seat.pool.name
        unproved = None
        hold, allowance = Service._wall_move_reading(self, seat)
        if hold:
            if not seat.session.human and self._record_identity_hold(hold.reason):
                try:
                    # A conversation that can be named keeps the idle hold. No destination is weighed first.
                    seat._require_resume(seat.spec)
                except resume_target.Unproved as error:
                    unproved = error
                except resume_target.Refused:
                    pass  # the idle hold stands, and a refused conversation is never moved to resume
            if unproved is None:
                category = 'record-missing' if hold.reason == 'it has no joined record' else hold.dimension
                move_hold.publish_wall(seat, binding, came_from, category, detail=hold.reason)
                return
        ordered = quota.candidate_pools(seat)
        target, _ = quota.destination(self.ledger, seat, lambda name: self.known_open(seat, name))
        if target is None:
            move_hold.publish_wall(seat, binding, came_from)
            runtime = getattr(self, 'runtime', None)
            if (unproved is None and binding is not None and runtime is not None
                    and (attempt is None or not attempt.matches(seat.launched()))
                    and resting_failover.eligible_source(seat)
                    and resting_failover.snapshot(runtime).problem is None):
                self._try_resting_failover(seat, ordered, binding, came_from)
            else:
                Service._clear_relaunch_retry(self, seat, 'pool move')
            return
        if isinstance(allowance, idle.InboxProof) and not self.resumes_on(seat, target):
            move_hold.publish_wall(seat, binding, came_from, 'resume-unproved', target=target)
            return
        if unproved is not None and not self.resumes_on(seat, target):
            category = 'record-missing' if hold.reason == 'it has no joined record' else hold.dimension
            move_hold.publish_wall(seat, binding, came_from, category, detail=hold.reason)
            return
        Service._automatic_transition(self, seat, 'pool move',
                                      lambda: self._move_at_break(seat, target, unproved=unproved,
                                                                  allowance=allowance),
                                      target=target)

    def _signed_out_move(self, seat: Seat, signed: str) -> None:
        """A signed-out crew seat: its idle proof as at a wall, then the first open subscription it names. Where it
        cannot move, its hold is named for the status line; nothing signs in and nothing is typed."""
        from .harness import resume_target

        if unkept := signed_out.kept(seat):  # no move that the next pass could undo
            signed_out.publish(seat, signed, unkept)
            Service._clear_relaunch_retry(self, seat, 'pool move')
            return
        unproved = None
        if hold := self._wall_idle_hold(seat):
            if self._record_identity_hold(hold.reason):
                try:
                    seat._require_resume(seat.spec)
                except resume_target.Unproved as error:
                    unproved = error
                except resume_target.Refused:
                    pass
            if unproved is None:
                signed_out.publish(seat, signed, f'its move waits: {hold.reason}')
                return
        target, why = quota.destination(self.ledger, seat, lambda name: self.known_open(seat, name))
        if target is None:
            detail = signed_out.EVERY if signed_out.every_other_remembered(seat) else signed_out.NO_DESTINATION
            signed_out.publish(seat, signed, detail + (f' ({why})' if why else ''))
            Service._clear_relaunch_retry(self, seat, 'pool move')
            return
        if unproved is not None and not self.resumes_on(seat, target):
            signed_out.publish(seat, signed, f'its move waits: {hold.reason}')
            return
        signed_out.clear(seat)
        Service._automatic_transition(self, seat, 'pool move',
                                      lambda: self._move_at_break(seat, target, unproved=unproved,
                                                                  cause=f'signed out: {signed}'),
                                      target=target)

    def _move_at_break(self, seat, pool, *, returning=False, unproved=None, cause=None, allowance=None,
                       recheck=False):
        """ALLOWANCE (_wall_move_reading's, where one admitted the move) is proved again at the last boundary, under the
        seat's lifecycle claim (failover_to's ready), and such a move resumes its conversation or does not happen:
        never a new conversation in its place. RECHECK asks the same last proof of a move no allowance admitted (qd
        recover's first step)."""
        from . import fresh_handoff, keyfile, program_holds, relaunch_intent
        from .harness import resume_target

        source = seat.pool.name
        from . import subscription_choice
        if not returning and not recheck:
            signed = signed_out.observed(self, seat) if cause else None
            if move := subscription_choice.at_limit(self, seat, pool, signed=signed):
                from . import compaction
                staged = fresh_handoff.load(seat.ship.runtime, seat.name)
                if (staged and staged['phase'] == 'failed' and staged.get('pool') == pool
                        and staged.get('failed_launch', staged.get('launch')) == compaction.launch_key(seat)):
                    raise FreshMoveFailed()  # retain the failed start's outcome until it is settled
                if allowance == LIMIT_REFUSED and move.mode == 'limit' and not move.crossing:
                    move.refusal = allowance
                if move.ready():
                    move.apply()
                else:
                    why = move.hold or ('current handoff and idle break required' if move.crossing
                                        else 'idle break and conversation resume required')
                    if signed:
                        signed_out.publish(seat, signed, why)
                    else:
                        move_hold.publish_wall(seat, move_hold.generation(seat), source, 'input-unknown', detail=why)
                return
        ready = None
        if allowance is not None or recheck:
            launched, record = seat.launched(), seat.record()

            def ready():
                # The last boundary, under the lifecycle claim: the same pool, launch and record; the pool still
                # walled; no delivery in flight; the same reading and allowance (turn, record, tools and queue,
                # the teardown record); the box read and empty. The resume is proved next, by the move itself.
                try:
                    if seat.pool.name != source or seat.launched() != launched or seat.record() != record:
                        return False
                    if not quota.current_walled(seat, self.ledger) or pending_delivery.active(seat):
                        return False
                    hold, again = Service._wall_move_reading(self, seat)
                    if hold is not None or again != allowance:
                        return False
                    screen = Door(seat).screen()
                    if isinstance(allowance, idle.InboxProof):
                        return self.resumes_on(seat, pool) and idle.same_inbox(seat, allowance, screen)
                    return idle.at_rest(screen)
                except Exception:
                    return False  # a last reading that fails proves nothing: the move holds
        if not program_holds.policy(seat).permits(seat, pool):
            return
        if not returning and quota.by_key(seat.ship.pools.get(pool)):
            # Read again at the move, from the readings the decision left: a subscription that has room, or is no
            # longer proved spent, since the decision keeps the seat off its key, which waits for the next pass.
            chosen, why = quota.destination(self.ledger, seat,
                                            lambda name: quota.cached_open(seat.ship, self.ledger, name, seat))
            if chosen != pool:
                self.log('failover', seat=seat.name, pool=pool, skipped=why or 'its key is no longer the destination')
                return
        with relaunch_intent.section(self, seat, 'failover',
                                     resume=lambda: unproved is None and self.resumes_on(seat, pool),
                                     automatic=True):
            try:
                if unproved is not None:
                    raise unproved
                if returning and not self.resumes_on(seat, pool):
                    reason = ('the subscription uses a different program'
                              if seat.declaration.for_pool(pool).harness != seat.spec.harness
                              else 'the existing conversation could not be identified')
                    raise resume_target.Unproved(seat.name, reason, launch=seat.launched(), pool=pool)
                last = {} if ready is None else {'ready': ready}  # an allowed move's last boundary, under its claim
                if isinstance(allowance, idle.InboxProof):
                    last['recheck'] = True
                if not returning and quota.by_key(seat.ship.pools.get(pool)):
                    proof = seat.failover_to(pool, key_rule=True, **last)  # the key rule again, the step before the down
                else:
                    proof = seat.failover_to(pool, **last)
            except resume_target.Unproved as error:
                if relaunch_intent.destination_recorded(seat):
                    raise ShipError(f'{seat.name}: resume became unproved after the move began') from error
                if seat.session.human or allowance is not None or recheck:
                    raise  # such a move keeps its conversation or holds: no new conversation from it
                if returning and seat.pool.provider != self.ship.pools[pool].provider:
                    if not keyfile.usable(seat.pool):
                        raise FreshMoveHeld()
                    result = fresh_handoff.request(seat, reason=error.reason, expected_launch=error.launch,
                                                   service=self, pool=pool, immediate=False, return_from=source)
                    if result.disposition in ('staged', 'already-staged'):
                        return
                else:
                    result = self._fresh_unproved_move(seat, error, pool)
                if result.disposition == 'program-hold':
                    return
                if result.disposition != 'started':
                    self.log('failover', seat=seat.name, pool=pool, skipped=result.disposition)
                    if result.disposition == 'start-failed':
                        raise FreshMoveFailed()
                    raise FreshMoveHeld()
                proof = result.proof
        if proof is not None:
            self._report_failover(seat, pool, source, proof, returning=returning, cause=cause, allowance=allowance)

    def _report_failover(self, seat, pool, source, proof, *, returning, cause=None, allowance=None, settled=None):
        notice = (f'moved back to pool {pool} from its key {source}: the subscription has room'
                  if returning else f'moved to pool {pool} from {source}: {cause}' if cause
                  else f'moved to pool {pool} from {source} at its wall')
        if settled:
            notice += f'; {settled}'  # the final admission read a machine restart's settled notice (idle.Reading)
        if isinstance(allowance, str) and allowance.startswith(f'{BACKGROUND_NOTICES}: '):
            # Fixed kinds and counts alone (_background_notices_proved): no text, id or position of any item.
            notice += ('; background notices that may not reach the new process, kept in the old conversation: '
                       + allowance.removeprefix(f'{BACKGROUND_NOTICES}: '))
        self.report_pool_move(seat, notice)
        self.log('failover', seat=seat.name, pool=pool, came_from=source, proof=proof)

    def _try_resting_failover(self, seat, ordered, binding, came_from):
        """One reserved trial of an eligible resting subscription.

        The person, user-unit, launch, wall, delivery, screen and candidate decisions are read before the
        conversation's continuation is proved, so a route-proof failure never masks them, and again at the
        reservation. The conversation must resume on the same route.
        """
        from . import program_holds

        def first_candidate():
            now = post.now()
            program = program_holds.policy(seat, now=now)
            return next((choice for name in ordered if program.permits(seat, name)
                         and (choice := resting_failover.candidate(self, seat, name, now)) is not None), None)

        choice = first_candidate()
        if choice is None:
            Service._clear_relaunch_retry(self, seat, 'pool move')
            return
        Service._automatic_transition(
            self, seat, 'pool move',
            lambda: self._move_to_resting_pool(seat, ordered, binding, came_from, choice, first_candidate),
            target=choice.pool)

    def _move_to_resting_pool(self, seat, ordered, binding, came_from, choice, first_candidate):
        from . import relaunch_intent, unit_hold

        attempt = None

        def admitted():
            if relaunch_intent.held(seat):
                return False
            if reason := resting_failover.unit_reason(self.ship):
                category = 'resting-unit-unknown' if reason == unit_hold.UNKNOWN else 'resting-unit'
                move_hold.publish_wall(seat, binding, came_from, category, target=choice.pool)
                return False
            launch = seat.launched()
            if (launch is None or launch.pool != came_from or launch.harness != seat.spec.harness
                    or not seat.is_up or move_hold.generation(seat) != binding
                    or not quota.current_walled(seat, self.ledger) or self._wall_idle_hold(seat) is not None):
                return False
            try:
                if any(proof.data['phase'] != 'queued' or not proof.same_launch(seat)
                       for proof in pending_delivery.active(seat)):
                    return False
            except (OSError, pending_delivery.RecordError):
                return False
            screen = Door(seat).screen()
            # At a crew wall the ordinary delivery carriage may take the queued work.
            if (screen is None or not idle.at_rest(replace(screen, queued=0))
                    or move_hold.generation(seat) != binding):
                return False
            current = quota.candidate_pools(seat)
            chosen, _ = quota.destination(self.ledger, seat,
                                          lambda name: quota.cached_open(self.ship, self.ledger, name, seat))
            return not (current != ordered
                        or chosen is not None
                        or first_candidate() != choice
                        or move_hold.generation(seat) != binding)

        def reserve(target, error):
            nonlocal attempt
            if target is None:
                return False  # a trial must keep the conversation
            if not admitted() or (target is not None and seat.record() != target.record):
                return False
            launch = seat.launched()
            if launch is None:
                return False
            attempt = resting_failover.claim(seat, choice, launch.at)
            return attempt is not None

        launch_error = None
        try:
            with (seat._lifecycle(automatic=True, resting_clear=True),
                  relaunch_intent.section(self, seat, relaunch_intent.RESTING, resume=True, automatic=True)):
                if not admitted():
                    return
                try:
                    proof = seat._failover_to(choice.pool, reserve=reserve)
                    if proof is None:
                        return
                    launch = seat.launched()
                    if attempt is None or launch is None or launch.pool != choice.pool or not seat.is_up:
                        raise ShipError('the resting subscription did not start')
                except (OSError, ShipError, TmuxError, sqlite3.DatabaseError) as error:
                    launch_error = error
                    if attempt is not None:
                        launch = seat.launched()
                        destination = launch.at if launch is not None and launch.pool == choice.pool else None
                        if not resting_failover.outcome(self.ship.runtime, attempt, 'failed', destination):
                            raise ShipError('the resting subscription failure could not be recorded') from error
                else:
                    if not resting_failover.outcome(self.ship.runtime, attempt, 'launched', launch.at):
                        raise ShipError('the resting subscription launch outcome could not be recorded')
        except (OSError, ShipError, TmuxError, sqlite3.DatabaseError) as error:
            launch_error = error
        if launch_error is not None:
            if attempt is None:
                raise launch_error  # admission failed; the service may reevaluate after a delay
            move_hold.publish_wall(seat, binding, came_from, 'outcome-unknown', target=choice.pool)
            self.log(relaunch_intent.RESTING, seat=seat.name, pool=choice.pool, outcome='held')
            return
        started = replace(attempt, phase='launched', destination=launch.at)
        if resting_failover.observe_screen(seat, started, Door(seat).screen(), launch):
            self.log(relaunch_intent.RESTING, seat=seat.name, pool=choice.pool, outcome='login')
            return
        notice = f"moved to resting pool {choice.pool} from {came_from} at its wall; destination usage unverified"
        self.report_pool_move(seat, notice)
        self.log(relaunch_intent.RESTING, seat=seat.name, pool=choice.pool, came_from=came_from, proof=proof)

    def _key_return_target(self, seat: Seat, *, cached=False) -> str | None:
        from . import program_holds

        source = seat.pool.name
        if (not getattr(seat.pool, 'paid_by_key', False) or source not in seat.spec.pools
                or getattr(seat.launched(), 'pool_selected', None) == source):
            return None  # an explicit key choice remains in effect for the current launch
        earlier = seat.spec.pools[:seat.spec.pools.index(source)]
        program = program_holds.policy(seat)
        passed = signed_out.remembered(seat)  # a subscription it was observed signed out on is never its way back
        return next((name for name in earlier if self.ship.pools[name].kind == 'subscription'
                     and name not in passed and program.permits(seat, name)
                     and (quota.cached_open(self.ship, self.ledger, name, seat) if cached
                          else self.known_open(seat, name))), None)

    def _back_from_key(self, seat: Seat) -> None:
        """At idle, an automatically selected key gives way to the first earlier subscription with room."""
        from . import compaction, fresh_handoff

        if getattr(seat.pool, 'paid_by_key', False) and not seat.session.human:
            staged = fresh_handoff.load(seat.ship.runtime, seat.name)
            if (staged is not None and staged.get('pool') is not None
                    and staged['launch'] == compaction.launch_key(seat)
                    and (staged['phase'] in ('waiting', 'starting') or staged.get('return_from') is not None)):
                return  # the shared handoff owns the move or still holds its outcome
        target = self._key_return_target(seat)
        if target is None:
            Service._clear_relaunch_retry(self, seat, 'pool move')
        elif self._wall_idle_hold(seat) is None:
            Service._automatic_transition(self, seat, 'pool move',
                                          lambda: self._move_at_break(seat, target, returning=True),
                                          target=target, returning=True)

    def not_idle(self, seat: Seat) -> str | None:
        """The ordinary live proof shared by failover, select and relaunch."""
        _, hold = idle.reading(seat)
        return hold.reason if hold is not None else None

    def _wall_move_reading(self, seat: Seat) -> tuple[idle.Hold | None, str | idle.InboxProof | None]:
        """The automatic move off a walled pool, and qd recover's first step at one: (hold, allowance).

        A person's inbox proof carries the same launch, registration and record extent through the last check.
        The ordinary wall proof also has these allowances, for this move only, and only while the
        seat's current pool is walled; the move then proves everything again at its last boundary (_move_at_break)
        and keeps its conversation or does not happen. Turn accounting and the generic idle reading are unchanged.

        LIMIT_REFUSED, past an open turn alone: the reader proves the open turn's last row is the provider's refusal
        at a limit on this launch, with every tool answered and none live (harness.limit_refused_turn), and the same
        reading with that turn taken as ended holds nothing else: the queue certain and empty, a person's typing
        included, no tool pending or active, every other hold.

        CLOSED_HISTORY, past the program's stopped notices of tasks the ended launch left running, and no other queue
        hold: the reader proves each notice's task, one by one, the launch just before this one's and unseen since,
        and every other task of an earlier launch ended (harness.closed_history_turn). Where the record cannot prove a
        stopped task ended with its program, qd's own teardown must have recorded that the ended launch's processes
        ended (launch_teardown). The proof was read against this very launch; the record shows the turn ended and
        nothing queued; the screen shows the box read and empty with nothing queued; and the same reading with those
        notices set aside holds nothing else. Every other queue cause, mixed, missing or unread, holds.

        BACKGROUND_NOTICES, for a person's seat alone, past the program's background-notice items and the background
        Bash it cannot end (_background_notices_proved). Its value names the items and tasks at risk by fixed kind and
        count, so the last boundary must read the very same."""
        if getattr(getattr(seat, 'session', None), 'human', False) and hasattr(seat.harness, 'inbox_version'):
            reading = idle.move_reading(seat)
            hold = reading.hold
            if hold is None and isinstance(reading.witness, idle.InboxProof):
                return None, reading.witness
        else:
            hold = self._wall_idle_hold(seat)
        if isinstance(hold, idle.InboxHold):
            return hold, None
        if hold is None:
            return None, None
        if hold.dimension == 'turn-open' and Service._limit_refused_proved(self, seat):
            return None, LIMIT_REFUSED
        if hold.dimension == 'queue-unknown' and Service._closed_history_proved(self, seat):
            return None, CLOSED_HISTORY
        if hold.dimension in ('turn-open', 'queue-unknown', 'tools-unknown'):
            risk, reason = Service._background_notices_proved(self, seat)
            if risk:
                return None, f'{BACKGROUND_NOTICES}: {risk}'
            if reason:  # the wall reading names what holds it, in fixed words, never only its queue's doubt
                return idle.Hold(hold.dimension, f'{hold.reason}; background notices held: {reason}'), None
        return hold, None

    @staticmethod
    def _proved_prefix_rows(seat, launched, record) -> int:
        """The physical lines of the launch's proved pre-start prefix (handoff_prefix), read between two equal
        observations of its record and launch files; 0 where the proof is missing, fails, changes or cannot be read,
        so that every item reads as current. Never a date."""
        from .harness import handoff_prefix
        try:
            before = handoff_prefix._observation(seat, launched, record)
            if before is None:
                return 0
            rows = handoff_prefix._old_rows(seat, launched, record)
            if handoff_prefix._observation(seat, launched, record) != before or type(rows) is not int or rows < 0:
                return 0
            return rows
        except Exception:
            return 0

    @staticmethod
    def _wall_evidence(seat, launched, record):
        """The identities of the record and the seat's trusted launch files (pointer, launch and journal), and the
        launch itself: read before and after the whole background-notice proof, which holds where any differ or
        cannot be read."""
        from . import provenance, trusted_cache
        try:
            if seat.launched() != launched:
                return None  # another launch: never equal to anything, so the proof holds
            paths = (record, *(seat.trusted / name for name in (trusted_files.LAUNCH, trusted_files.RECORD,
                                                                trusted_files.LAUNCHES)))
            stamps = tuple(trusted_cache.link_stamp(path) for path in paths)
            if None in stamps:
                return None
            try:
                companion = trusted_cache.link_stamp(provenance.launch_route_path(seat.trusted, launched))
            except AttributeError:
                companion = 'no route binding'  # a launch without the fields that name its companion
            return stamps, companion or 'no companion'
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def _background_notices_proved(self, seat: Seat) -> tuple[str | None, str | None]:
        """_background_notices_reading, failing closed: any exception it did not expect holds the move in one fixed
        reason and never reaches the move itself."""
        try:
            return Service._background_notices_reading(self, seat)
        except Exception:
            return None, 'the proof failed'

    def _background_notices_reading(self, seat: Seat) -> tuple[str | None, str | None]:
        """The move of a person's seat at its wall past background notices: (risk, None) where it passes, naming the
        items and tasks at risk by fixed kind and count; (None, reason) where it holds, naming why in fixed words;
        (None, None) where it does not apply (a crew seat, no wall, no queue in doubt).

        The harness proves every hold of its reading a placed background-notice item and every active tool a background
        Bash this record registered (harness.background_notice_turn), or names what else holds. The launch's proved
        physical prefix (handoff_prefix) places each: wholly inside it is prior; a missing, failed or changing prefix
        proof, or an unplaced row, is current; no date places anything. A prior item needs nothing more; a current
        item needs its own native link (BackgroundItem.proved); an open item holds. A prior task needs the joined
        launches to show it of the launch just before this one, and qd's teardown record of that launch. A current
        task needs its call and acknowledgement inside this launch's proved part: live work by the record holds, a
        watch must be this launch's registered one, and every such task needs the final-boundary process proof
        (process_tree.sole_watch). The turn is closed, or open only in its proved limit refusal (the reader's own
        checked mark, harness.limit_refused_turn) on this launch; with the queue and those tools set aside the reading
        holds nothing else; and no input of the record (harness.person_inputs, every input row read as possibly the
        person's) comes after the last proved turn end, or the refusal. The screen reads the box empty with nothing
        queued, here and again at the last boundary (_move_at_break). The record and launch evidence read the same
        around the whole proof."""
        from collections import Counter
        from . import inbox_watch, launch_teardown, process_tree
        reader = getattr(seat.harness, 'background_notice_turn', None)
        if (not callable(reader) or not getattr(getattr(seat, 'session', None), 'human', False)
                or not quota.current_walled(seat, self.ledger)):
            return None, None
        try:
            launched, record = seat.launched(), seat.record()
            if launched is None or record is None or getattr(launched, 'pool', None) != seat.pool.name:
                return None, None  # no launch of this pool to prove against: the ordinary hold stands as it is
            before = Service._wall_evidence(seat, launched, record)
            proof = reader(record)
            if proof is None:
                blocker = getattr(seat.harness, 'background_notice_blocker', None)
                return None, blocker(record) if callable(blocker) else None
            if before is None:
                return None, 'the record or launch evidence cannot be read'
            old = Service._proved_prefix_rows(seat, launched, record)
            state, hold = idle.move_reading(seat)
        except (OSError, ValueError, TypeError, ShipError):
            return None, 'the reading cannot be read'
        tools_variant = proof.reason is None  # discharged notices and their own tasks (_Reader.discharged_notices)
        dimensions = ('turn-open', 'tools-unknown') if tools_variant else ('turn-open', 'queue-unknown')
        if (state is None or hold is None or not proof.items or hold.dimension not in dimensions
                or state.queue_error != proof.reason
                or tools_variant and (not proof.tasks or state.pending_tools is not None)):
            return None, 'the reading changed'

        def prior(lines):
            return old > 0 and bool(lines) and all(type(line) is int and 0 < line <= old for line in lines)

        def current(lines):
            return old > 0 and bool(lines) and all(type(line) is int and line > old for line in lines)

        risk = Counter()
        for item in proof.items:
            if item.open:
                return None, f'a {item.kind} item still open'
            if prior(item.lines):
                risk[f'prior {item.kind}'] += 1
            elif item.proved:
                risk[item.kind] += 1
            else:
                return None, f'a current {item.kind} item without its own native link'
        live = False
        for task in proof.tasks:
            lines = (task.call_line, task.ack_line)
            if prior(lines):
                if not task.of_previous or proof.previous is None or not launch_teardown.proved(seat.trusted,
                                                                                               proof.previous):
                    return None, "an earlier background task without its own launch's teardown"
                risk['prior background task'] += 1
            elif current(lines):
                if task.phase == 'pending' and not task.watch:
                    return None, 'live background work'
                if task.phase == 'unknown' and not task.held_only:
                    return None, 'a task invalidated by other evidence'
                if task.phase == 'pending' and not inbox_watch.current(seat, task.called_at,
                                                                       getattr(proof, 'watch_calls', None)):
                    return None, "a watch that is not this launch's registered one"
                live = True
                risk['background task'] += 1
            else:
                return None, 'a background task without a proved place'
        if live and not process_tree.sole_watch(seat, launched):
            return None, 'live processes under the program'
        refused = None
        if state.turn_open is True:
            # The reader's own checked refusal: its ordinary mark, or the wall-only candidate that is the same check
            # with its background clause stood in for by the proof judged above. Never a bare reader mark.
            refused = (getattr(seat.harness, 'limit_refused_turn', lambda record: None)(record)
                       or getattr(seat.harness, 'wall_limit_refused_turn', lambda record: None)(record))
            if refused is None or refused.at < datetime.fromisoformat(launched.at):
                return None, 'an open turn without its proved limit refusal'
        elif state.turn_open is not False:
            return None, 'an unknown turn'
        rest = idle.check(replace(state, turn_open=False, queue_error=None, pending_tools=(), active_tools=()))
        if rest is not None and not (refused is not None and rest.dimension == 'completion'
                                     and state.last_input_at is not None and state.last_input_at <= refused.at):
            return None, rest.reason
        ends = [turn.ended for turn in state.completed_turns if turn.timed and turn.ended is not None]
        end = refused.at if refused is not None else max(ends, default=None)
        try:
            inputs = seat.harness.person_inputs(record, ())
        except (OSError, ValueError, TypeError, AttributeError):
            return None, 'the record\'s inputs cannot be read'
        if inputs is None or any(end is None or at > end for at in inputs):
            return None, 'input after the last proved turn end'
        try:
            if not idle.at_rest(Door(seat).screen()):  # a person's typing is never inferred from the record alone
                return None, 'a box not proved empty'
        except Exception:
            return None, 'a box not proved empty'
        if Service._wall_evidence(seat, launched, record) != before:
            return None, 'the record or launch changed during the proof'
        return ', '.join(f'{kind} {count}' for kind, count in sorted(risk.items())), None

    def _closed_history_proved(self, seat: Seat) -> bool:
        from . import launch_teardown
        reader = getattr(seat.harness, 'closed_history_turn', None)
        if not callable(reader) or not quota.current_walled(seat, self.ledger):
            return False
        try:
            launched, record = seat.launched(), seat.record()
            if launched is None or record is None or launched.pool != seat.pool.name:
                return False
            proof = reader(record)
            if proof is None or proof.launch != (datetime.fromisoformat(launched.at), launched.pid, launched.pool):
                return False
            state, hold = idle.move_reading(seat)
        except (OSError, ValueError, TypeError, ShipError):
            return False
        if (state is None or hold is None or hold.dimension != 'queue-unknown' or state.queue_error != proof.reason
                or state.turn_open is not False or state.queued != ()
                or idle.check(replace(state, queue_error=None, pending_tools=proof.pending,
                                      active_tools=proof.active)) is not None):
            return False
        if proof.teardown and not launch_teardown.proved(seat.trusted, proof.previous):
            return False  # a stopped task the record cannot end, and no teardown of its launch on record: held
        try:
            return idle.at_rest(Door(seat).screen())  # a person's typing is never inferred from the record alone
        except Exception:
            return False

    def _limit_refused_proved(self, seat: Seat) -> bool:
        reader = getattr(seat.harness, 'limit_refused_turn', None)
        if not callable(reader) or not quota.current_walled(seat, self.ledger):
            return False
        try:
            launched, record = seat.launched(), seat.record()
            if launched is None or record is None:
                return False
            refused = reader(record)
            if refused is None or refused.at < datetime.fromisoformat(launched.at):
                return False  # a refusal before this launch belongs to another, possibly on another subscription
            state, hold = idle.move_reading(seat)
        except (OSError, ValueError, TypeError, ShipError):
            return False
        if state is None or hold is None or hold.dimension != 'turn-open' or state.turn_open is not True:
            return False
        rest = idle.check(replace(state, turn_open=False))
        # The turn stays uncounted, so its last input has no completed turn: the refusal is the end the move counts.
        # Completion is the check's last: everything before it (queue, input, tools) has passed.
        return rest is None or (rest.dimension == 'completion' and state.last_input_at is not None
                                and state.last_input_at <= refused.at)

    def not_idle_at_wall(self, seat: Seat) -> str | None:
        hold = self._wall_idle_hold(seat)
        return hold.reason if hold is not None else None

    def _wall_idle_hold(self, seat: Seat) -> idle.Hold | None:
        """The live proof for a move off a pool, with one allowance at its wall: input queued in the program.

        A walled program never takes its queue, so a seat with input queued there would be held at its wall for
        good (its own notices of background commands are queued so). When its only hold is that queue, its turn
        is ended and nothing else is pending, and its pool is walled, it may move: the framework's own queued
        deliveries are carried into the new launch, as every relaunch carries them. Never in a person's session,
        where a queued input may be the person's own typing, which no carriage brings back. A person's seat whose
        own inbox watch completed with its notice waiting may move (idle.move_reading).
        """
        # Only _wall_move_reading and select_request carry a new inbox witness into failover_to.
        state, hold = (idle.ordinary_move(seat) if getattr(getattr(seat, 'session', None), 'human', False)
                       and hasattr(seat.harness, 'inbox_version') else idle.move_reading(seat))
        if hold is None:
            return None
        if (hold.dimension in ('queue-pending', 'queue-unrecorded') and state is not None and not seat.session.human
                and idle.check(replace(state, queued=())) is None
                and quota.current_walled(seat, self.ledger)):
            return None
        return hold

    def idle_reading(self, seat: Seat):
        """Compatibility wrapper for callers that already hold the service."""
        return idle.reading(seat)

    def select_request(self, seat: Seat, pool: str, data: dict) -> str | None:
        """Leave an accepted choice in the normal request queue until this launch is at rest."""
        from . import relaunch_intent, request_queue
        origin = request_queue.launch_binding(seat)
        meta = getattr(self, 'request_metadata', {})
        expected = data.get('origin', meta.get('select_origin', origin))
        if origin is None or expected != origin or not seat.is_up:
            return f'{seat.name} not moved: its launch changed or ended'
        from .subscription_choice import manual_reason
        departure = data.get('departure')
        manual_reason(seat, pool, departure)
        if pool == seat.pool.name and pool in seat.declaration.pools and not seat.pool.paid_by_key:
            # Selecting the running subscription can make a one-launch override permanent.
            with seat._lifecycle(automatic=True, resting_clear=True, disarm=False):
                if request_queue.launch_binding(seat) != origin or not seat.is_up:
                    return f'{seat.name} not moved: its launch changed or ended'
                seat.save_plan(pool)
                return f'{seat.name} is already on {pool}, saved for later starts'
        if pool not in seat.declaration.pools or pool == seat.pool.name:
            return self.select(seat, pool)

        def wait(dimension, reason):
            meta.update(select_wait=True, select_origin=origin)
            self.request_wait = (dimension, f'move to pool {pool}: {reason}')
            return False

        from .limit_dialog import Move
        dialog = Move.observe(self, seat, pool)
        if reason := relaunch_intent.held(seat):
            if dialog is not None:
                wait('limit-dialog', reason)
                return None
            return f'{seat.name} not moved: {reason}'
        seat._accept_pool(seat.declaration.for_pool(pool), self.ship.pool(pool))
        proved_record = proved_inbox = proved_settled = None

        def ready():
            nonlocal proved_record, proved_inbox, proved_settled
            if request_queue.launch_binding(seat) != origin or not seat.is_up:
                raise ShipError(f'{seat.name}: its launch changed or ended before the pool move')
            if reason := relaunch_intent.held(seat):
                raise ShipError(f'{seat.name}: {reason}')
            try:
                record = seat.record()
                reading = idle.move_reading(seat)
                if reading.hold is not None:
                    return wait(reading.hold.dimension, reading.hold.reason)
                inbox = reading.witness if isinstance(reading.witness, idle.InboxProof) else None
                if proved_record is not None and proved_inbox != inbox:
                    return wait('identity', 'the inbox move proof changed')
                settled = None if reading.settled is None else reading.settled.pairs
                if proved_record is not None and proved_settled != settled:
                    return wait('identity', 'the restart settlement changed')
                if inbox is not None and not self.resumes_on(seat, pool):
                    return wait('resume-unproved', 'the destination cannot resume this conversation')
                if pending_delivery.active(seat):
                    return wait('delivery', 'a delivery to the seat is not confirmed')
                screen = Door(seat).screen()
                if not idle.at_rest(screen):
                    return wait(idle.BOX.dimension, idle.BOX.reason)
                if inbox is not None and not idle.same_inbox(seat, inbox, screen):
                    return wait('identity', 'the inbox move proof changed')
                if (request_queue.launch_binding(seat) != origin or seat.record() != record
                        or proved_record is not None and record != proved_record):
                    return wait('identity', 'launch or record changed during the idle proof')
            except (OSError, TmuxError):
                return wait('idle-unknown', 'the record, delivery or composer could not be read')
            proved_record, proved_inbox, proved_settled = record, inbox, settled
            ready.settled = reading.settled  # the latest admission's own: select reads it after the final recheck
            # A true reading with an inbox witness or a settled notice also requests the pre-teardown recheck.
            return inbox if inbox is not None else reading.settled if reading.settled is not None else True

        try:
            if dialog is None:
                if departure is None:
                    return self.select(seat, pool, ready=ready)
                return self.select(seat, pool, ready=ready, departure=departure)
            if request_queue.launch_binding(seat) != origin:
                return f'{seat.name} not moved: its launch changed or ended'
            proof = dialog.apply(departure=departure) if dialog.ready() else None
            if proof is None:
                wait('limit-dialog', dialog.hold or 'limit move not admitted')
                return None
            self.report_pool_move(seat, f'moved to pool {pool} from {dialog.launch.pool} by qd set at its limit')
            self.log('select', seat=seat.name, pool=pool, came_from=dialog.launch.pool, usage_unknown=False, proof=proof)
            return f'{seat.name} moved to {pool} from {dialog.launch.pool} at its limit\n{proof}'
        except lifecycle.Busy:
            wait('lifecycle-busy', 'another lifecycle transition is in progress')
            return None

    def select(self, seat: Seat, pool: str, *, ready=None, departure=None) -> str | None:
        """An explicit move to one of a seat's declared choices, by failover's path and refusals.

        The operator may choose a destination while the current pool still has room. Selection
        requires the same idle proof and refuses a walled destination. An unknown destination
        moves on the explicit act, and the answer says so. An unproved crew conversation starts
        at once only when the current pool is walled; an open current pool stages the shared
        handoff on the chosen pool and starts there after the report and a proved idle break.
        """
        declaration = getattr(seat, 'declaration', seat.spec)
        if pool not in declaration.pools:
            return f"{seat.name}: {pool} is not one of its declared choices ({', '.join(declaration.pools)}); nothing moved"
        if pool == seat.pool.name:
            return f"{seat.name} is already on {pool}"
        if reason := recovery.held(seat):
            return f"{seat.name} not moved: {reason}"
        if not seat.is_up:
            return f"{seat.name} not moved: it is down; qd up {seat.name} first"
        if ready is None and (reason := self.not_idle_at_wall(seat)):
            if self._record_identity_hold(reason) and self.resumes_on(seat, pool):
                from .harness import resume_target
                try:
                    seat._require_resume(declaration.for_pool(pool), pool=pool)
                except resume_target.Unproved as error:
                    if seat.session.human:
                        raise
                    refused, _ = self.select_destination(seat, pool)
                    if refused:
                        return f"{seat.name} not moved: {refused}"
                    came_from = seat.pool.name
                    if getattr(self, 'ledger', None) is not None and not quota.current_walled(seat, self.ledger):
                        return self._stage_unproved_select(seat, error, pool)
                    binding = move_hold.generation(seat)
                    from . import relaunch_intent
                    with relaunch_intent.section(self, seat, 'select', resume=False, selected_pool=pool):
                        return self._fresh_unproved_select(seat, error, pool, came_from, binding=binding)
            return f"{seat.name} not moved: {reason}; ask again when its turn has ended"
        refused, unknown = self.select_destination(seat, pool)
        if refused:
            return f"{seat.name} not moved: {refused}"
        admission = ready() if ready is not None else True
        if not admission:
            return None
        settling = admission is not True and getattr(ready, 'settled', None) is admission  # idle.restart_settled
        came_from = seat.pool.name
        binding = move_hold.generation(seat)
        from . import relaunch_intent
        from .harness import resume_target
        # A stand-in with no ledger or no pool table keeps the ordinary move.
        if (not seat.session.human and getattr(self, 'ledger', None) is not None
                and callable(getattr(declaration, 'for_pool', None)) and self.resumes_on(seat, pool)):
            try:
                seat._require_resume(declaration.for_pool(pool), pool=pool)
            except resume_target.Unproved as error:
                if not quota.current_walled(seat, self.ledger):
                    return self._stage_unproved_select(seat, error, pool)
        with relaunch_intent.section(self, seat, 'select', resume=lambda: self.resumes_on(seat, pool),
                                     selected_pool=pool, departure=departure):
            try:
                if isinstance(admission, idle.InboxProof) or settling:
                    proof = seat.failover_to(pool, ready=ready, recheck=True)
                else:
                    proof = seat.failover_to(pool) if ready is None else seat.failover_to(pool, ready=ready)
            except resume_target.Unproved as error:
                if seat.session.human:
                    raise
                return self._fresh_unproved_select(seat, error, pool, came_from, binding=binding, ready=ready)
        if proof is None:
            return None
        # The words only where the final admission itself read the settled notice, never from the first reading.
        final = getattr(ready, 'settled', None) if settling else None
        settled = f"; {final.words}" if final is not None else ""
        self.report_pool_move(seat, f"moved to pool {pool} from {came_from} by qd set{settled}")
        self.log("select", seat=seat.name, pool=pool, came_from=came_from, usage_unknown=unknown, proof=proof)
        note = (f"; {pool} usage unknown; moved on the explicit act" if unknown else "") + settled
        return f"{seat.name} moved to {pool} from {came_from}{note}\n{proof}"

    def select_destination(self, seat: Seat, pool: str) -> tuple[str | None, bool]:
        """Read a declared destination for an immediate or staged selection. Unknown usage is the caller's choice."""
        if pool not in seat.spec.pools:
            return f"{pool} is not one of its declared choices ({', '.join(seat.spec.pools)})", False
        unknown = not self.known_open(seat, pool)
        if unknown and self.ledger.walled(pool, self.ship, scope=quota.model_scope(seat, pool)):
            return f"{pool} is walled", unknown
        return None, unknown

    def report_pool_move(self, seat: Seat, notice: str) -> None:
        from .harness import resume_target

        launched = seat.launched()
        if getattr(launched, 'resume', '') is None:
            notice += f' and {resume_target.NEW_CONVERSATION}'
        self.store.new("report", post.SHIP, seat.name, notice)

    def known_open(self, seat: Seat, pool_name: str) -> bool:
        """A destination pool, judged by its own adapter's existing usage rules.

        A background provider uses its paced cache; other unread pools are read before the move; a program that reads no usage
        has only the Ledger's walls to go by, and the move says so."""
        pool = self.ship.pools[pool_name]
        if pool.kind in ("key", "endpoint"):  # no usage windows to read: a key is measured by spend, an endpoint has no quota
            return quota.cached_open(self.ship, self.ledger, pool_name, seat)
        reader = harnesses.native_for(pool.provider)
        if reader.background_usage or not reader.reads_usage or getattr(reader, "strict_usage_interval", False):
            return quota.cached_open(self.ship, self.ledger, pool_name, seat)
        if not self.ledger.usage_known(pool_name, scope=quota.model_scope(seat, pool_name)):
            if quota.held(self, pool_name) or not self.ledger.quota.due(pool_name, post.now(), interval=reader.usage_interval):
                return False  # retained failures retry by attempt time, including after a restart, and a refusal's hold
            usage = quota.read_usage(self, pool, reader)
            if usage is None or usage.error:
                from .harness.limits import Usage
                usage = usage or Usage((), post.now(), "provider usage unavailable")
                quota.record_read(self, pool_name, usage, reader.usage_interval, post.now())
                self.log("failover", seat=seat.name, pool=pool_name, skipped=f"its usage could not be read: {usage.error}")
                return False
            quota.record_read(self, pool_name, usage, reader.usage_interval, post.now())
        return quota.cached_open(self.ship, self.ledger, pool_name, seat)

    def rebrief(self) -> None:
        """When rendered content changes, refresh briefs and tell affected running seats."""
        if self.framework_commit:
            from . import receipt_refresh
            try:
                receipt_refresh.run(self, self.framework_commit)
            except Exception as error:
                key = (type(error).__name__, str(error))
                if getattr(self, 'receipt_refresh_error', None) != key:
                    self.receipt_refresh_error = key
                    try:
                        self.log('error', step='receipt-refresh', error=str(error))
                    except OSError:
                        pass  # a refresh or logging failure cannot suppress brief publication
            else:
                self.receipt_refresh_error = None
        if self.framework_commit and (self.runtime / 'requests' / f'upgrade-rebrief-{self.framework_commit}.json').exists():
            return  # the durable upgrade publisher owns these edits until its request completes
        from . import brief_change
        stamp = self._brief_stamp()
        if stamp == self.brief_stamp:
            # Nothing new to publish; a git that has not answered is still asked, at most once a minute, so its
            # alarm counts and clears (law: nothing-waits-silently).
            if (waiting := brief_change.unread(self.runtime)) is not None and (
                    time.time() - float(waiting.get('at') or 0) >= brief_change.UNREAD_RETRY):
                self._brief_editor()
            return
        # A changed brief wakes no seat: nothing is posted. The change reaches each seat at the head of its next
        # message (brief_change); the seat whose own commit made it is not told of it. Where git does not answer,
        # the change is no one's own: every seat it changed is told, its editor included.
        own = self._brief_editor()
        selected = self.resolved_seats()
        for seat in selected:
            if (text := self.brief_texts.get(seat.name)) is None:
                continue  # a selection resolved after the stamp; retry it next pass
            path = self.runtime / 'brief' / f'{seat.name}.md'
            before = path.read_text() if path.exists() else None
            brief_change.seed(self.runtime, seat.name, before if before is not None else text)
            path = standing.render(self.ship, seat.spec, text=text)
            if seat.name == own and brief_change.told(self.runtime, seat.name) == before:
                brief_change.mark(self.runtime, seat.name, path.read_text())
        if len(selected) == len(self.brief_texts) == len(self.ship.seats):
            self.brief_stamp = stamp
        self.log("rebrief", seats=[seat.name for seat in selected])

    def _brief_editor(self) -> str | None:
        """The seat whose own commit made the ship folder's change, or None. A git that does not answer gives None,
        leaves the ship-head reading where it was (brief_change.editor) and counts one failing pass."""
        from . import brief_change
        if not getattr(self.ship, 'is_repository', False):
            return None
        try:
            own = brief_change.editor(self.ship.folder, self.runtime)
        except brief_change.Unread as error:
            brief_change.note_unread(self.runtime, str(error), time.time())
            if getattr(self, 'brief_change_error', None) != str(error):
                self.brief_change_error = str(error)
                self.log('error', step='brief-change', error=str(error))
            return None
        if self.__dict__.pop('brief_change_error', None) is not None or brief_change.unread(self.runtime) is not None:
            brief_change.answered(self.runtime)
        return own

    def upgrade_rebrief(self, data: dict) -> str | None:
        """A durable baseline survives rendering and retries. A changed brief wakes no seat: nothing is posted, and
        each change reaches its seat at the head of that seat's next message (brief_change)."""
        from . import brief_change
        stamp = self._brief_stamp()
        changed = []
        selected = self.resolved_seats()
        for seat in selected:
            if (text := self.brief_texts.get(seat.name)) is None:
                continue  # a selection resolved after the stamp; retry it next pass
            launch = seat.trusted / trusted_files.LAUNCH
            same = (data['launches'].get(seat.name) is not None
                    and install.launch_stamp(launch) == data['launches'][seat.name] and seat.is_up)
            if same and data['before'].get(seat.name) is None:
                return None  # no known prior brief to compare; never overwrite that unknown baseline
            digest = hashlib.sha256(text.encode()).hexdigest()
            path = self.runtime / 'brief' / f'{seat.name}.md'
            before = path.read_text() if path.exists() else None
            brief_change.seed(self.runtime, seat.name, before if before is not None else text)
            standing.render(self.ship, seat.spec, text=text)
            if digest != data['before'].get(seat.name):
                changed.append(seat.name)
        if len(selected) != len(self.ship.seats) or len(self.brief_texts) != len(self.ship.seats):
            return None  # healthy briefs progressed; the unresolved seat keeps this operation held
        self.brief_stamp = stamp  # edits arriving during this pass still belong to ordinary rebrief
        if changed:
            proof = ('rebrief complete · changed briefs: ' + ', '.join(changed)
                     + " · each carried at the head of its seat's next message; no notice posted")
        else:
            proof = 'rebrief complete · no brief changed'
        return json.dumps(dict(token=data['token'], status='complete', proof=proof))
