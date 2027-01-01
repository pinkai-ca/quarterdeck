"""The Watch: reading a seat, and the one line every ship session shows.

Two readings, taken together: activity from the record answers "what is it doing", and the
door from the screen answers "can the typing path deliver" (law: record-first). A reading
the Watch could not take is unknown, never dressed as a state. The status line is
refreshed by tmux itself, so a dead service never looks like a healthy idle ship
(law: nothing-waits-silently).
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from time import monotonic
from types import MappingProxyType

from . import press_outcome, delivery_hold, handoff_refresh, keyfile, override_stop, trusted_files
from . import post_retirement, accounting_health, acts, check_outcome, credential, idle, ledger, move_hold, server_recovery, pending as pending_delivery, post, post_dir, program_use, providers, quota, record_owner, recovery, request_queue, servicectl as service
from .door import PROVIDER_WAIT_ALARM, Door, Reading
from .harness.capabilities import provider_wait_reader, selection_label
from .harness import admission_keys, operational_models, queue_display, reading_scope, scratch as scratchmod
from .harness.base import record_fingerprint
from . import disposable_lease, pool_plan, resting_failover, status_work
from .provenance import owning_launch_evidence
from .seat import SEAT_HOLDS, LaunchUnreadable, Seat, SelectionChanging, UnresolvedSeat, launch_pool_refusal, leftover_seats, seats
from .ship import Ship, ShipError
from .servicectl import STALE_SECONDS
from .tmux import Pane, Tmux, TmuxError
from .usage_cache import LAST_KNOWN, MAX_AGE, MISSING, parse, skipped_access_read

STALL_SECONDS = 600
REFUSED_TURN = "refused turn"  # private status only: the public reading shows it as any ended turn (status_snapshot)
DISK_WARN = 0.90
NO_RECORD_YET = "no record yet"


@dataclass(frozen=True)
class Activity:
    state: str
    detail: str = ""

    def __str__(self) -> str:
        if self == Activity("idle", NO_RECORD_YET):
            return "waiting for its first record"
        return f"{self.state}, {self.detail}" if self.detail else self.state


def _ago(moment: datetime | None, now: datetime) -> str:
    if moment is None:
        return ""
    seconds = max((now - moment).total_seconds(), 0)
    return f"{int(seconds // 60)}m" if seconds >= 60 else f"{int(seconds)}s"


def _held_words(name: str, refused) -> str:
    """A refused launch's line without the seat's name that the row already shows: 'held: ...' stays as the line says."""
    text = str(refused)
    return (text[len(name):] if text.startswith(name) else text).removeprefix(': ').strip()


def activity(seat: Seat | UnresolvedSeat, now: datetime | None = None) -> Activity:
    """idle, working, question-only human wait, stalled, off, or an explicitly unknown reading."""
    if isinstance(seat, UnresolvedSeat):
        return Activity('unknown', str(seat.error))
    now = now or datetime.now(timezone.utc)
    try:
        pane = seat.pane()
    except (OSError, TmuxError):
        return Activity("unknown", "could not read the owned pane")
    except LaunchUnreadable as refused:  # held, in its own words: a start not decided, a record refused
        return Activity("unknown", _held_words(seat.name, refused))
    if pane is None:
        if seat.is_working() is None:
            return Activity("unknown", "owned pane identity or activity unreadable")
        return Activity("off", "no pane" if seat.launched() else "down")
    if pane.dead:
        if pane.exit_status is not None:
            return Activity("off", f"exited {pane.exit_status}")
        if getattr(pane, 'dead_signal', None) is not None:  # tmux names the signal and no exit code: it was killed
            return Activity("off", f"killed by signal {pane.dead_signal}")
        return Activity("off", "exit status not yet known")
    join = seat.join()
    if join.record is None:
        if join.reason and join.reason.split(":")[0] in (
                "record missing", "ambiguous", "record reader unknown", "record reader changed",
                "record unreadable", "record pointer unreadable", "record pointer empty"):
            return Activity("unknown", join.reason)  # what the Watch cannot see, it says, never a default
        if not getattr(seat.harness, 'screen_activity_before_record', False):
            return Activity("idle", join.reason or "")  # preserve the record-first startup reading
        screen = Door(seat).screen()
        if screen is None or screen.working is None:
            return Activity("unknown", join.reason or "could not see current activity")
        return Activity("working" if screen.working is True else "idle",
                        "screen reading; " + (join.reason or "record not joined"))
    try:
        state = seat.harness.state(join.record)
    except OSError as error:
        return Activity("unknown", f"record unreadable: {error}")
    reason = queue_display.reason(state.queue_error, queue_display.holds(getattr(state, 'queue_holds', ())))
    queue_detail = f"queue unknown: {reason}" if reason else ""
    if state.failure is not None and state.turn_open is False:  # law: record-first -- an error is never plain idle
        from .harness.types import AUTHENTICATION
        if state.failure.kind == AUTHENTICATION:
            from .auth_failure import detail
            return Activity(AUTHENTICATION, " · ".join(filter(None, (detail(seat, state.failure), queue_detail))))
        from .turn_failure import REFUSAL, TURN_REFUSAL, describe
        queued = f"{len(state.queued)} queued" if state.queued else ""
        shown = {REFUSAL: "refused", TURN_REFUSAL: REFUSED_TURN}.get(state.failure.kind, "failed")
        return Activity(shown,
                        " · ".join(filter(None, (describe(state.failure), queue_detail or queued))))
    if state.turn_open is None:
        return Activity("unknown", " · ".join(filter(None, ("turn state unknown in record", queue_detail))))
    if seat.harness.waiting_for_human(state):
        return Activity('needs a human', 'native question tool; ask through qd post question' +
                        (f" · {queue_detail}" if queue_detail else ""))
    if state.turn_open is False:
        if isinstance(state.queue_error, str) and 'grouped restart unread' in state.queue_error:
            return Activity("unknown", queue_detail)
        return Activity("idle", queue_detail or (f"{len(state.queued)} queued" if state.queued else ""))
    where = f"in {state.open_tool} {_ago(state.open_tool_since, now)}".rstrip() if state.open_tool else ""
    quiet = (now - state.last_write).total_seconds() if state.last_write else 0
    if quiet >= STALL_SECONDS:
        return Activity("stalled", " · ".join(filter(None, (where or f"{int(quiet // 60)}m without a step", queue_detail))))
    return Activity("working", " · ".join(filter(None, (where, queue_detail))))


@dataclass(frozen=True)
class OpenOrder:
    """What status shows of an open order: these fields, named one by one, and never its body. A field a message
    gains later is not shown unless it is added here."""
    id: str
    short: str
    sender: str
    to: str
    at: datetime
    subject: str | None


OPEN_ORDER_FIELDS = frozenset(('id', 'short', 'sender', 'to', 'at', 'subject'))


def open_order(message) -> OpenOrder:
    return OpenOrder(message.id, message.short, message.sender, message.to, message.at, message.subject)


@dataclass(frozen=True)
class SeatReading:
    name: str
    activity: Activity
    door: Reading
    order: str | None
    today: ledger.Count
    pool: str
    model: str | None
    harness: str
    declared_model: str | None = None
    version: str | None = None
    compaction: str | None = None
    provider_id: str | None = None
    provider_name: str | None = None
    program: str | None = None
    effort: str | None = None
    declared_effort: str | None = None
    model_mode: str | None = None
    effort_mode: str | None = None
    wake: str | None = None  # all wake states in detailed readings; the line filters actionable ones
    person_quiet: dict | None = None  # human sessions only, from the kept fact alone
    selection_warning: str | None = None
    model_screen_effort: str | None = None  # only from the same footer as the observed model
    scratch: scratchmod.Reading | None = None
    model_source: str | None = None  # record or screen that supplied the observed model
    saved_pool: str | None = None
    pool_once: bool = False
    pool_plan_unknown: bool = False
    preferred_pool: str | None = None
    preference_reason: str | None = None

    @property
    def pool_note(self):
        saved = self._saved_note()
        if self.preference_reason:
            preferred = f'preferred subscription {self.preferred_pool or "unknown"} ({self.preference_reason})'
            return f'{preferred} · {saved}' if saved else preferred
        return saved

    def _saved_note(self):
        if self.pool_plan_unknown:
            return 'saved pool unknown, selection unreadable'
        if self.pool_once:
            saved = f'saved pool {self.saved_pool}' if self.saved_pool else 'no saved manual choice'
            return f'pool {self.pool} for this launch only, {saved}'
        if self.saved_pool:
            return f'saved pool {self.saved_pool}'

    @property
    def selection_text(self) -> str | None:
        if not self.selection_warning:
            return None
        return (f'program selection fallback: declared {self.declared_model or "program default"} / '
                f'{self.declared_effort or "program default"}, running {self.model or "unknown"} / '
                f'{self.effort or "unknown"}; program: {self.selection_warning}')

    @property
    def model_text(self) -> str:
        if self.model_mode == 'program-default':
            declared = selection_label(self.declared_model, self.model_mode)
            return f"{self.model} (ship file: {declared})" if self.model else declared
        if self.model is None:
            return f"not seen yet (ship file: {self.declared_model})" if self.declared_model else "-"
        if self.declared_model is None:
            return self.model
        from .harness import get
        from .model_mismatch import compare
        try:
            if compare(get(self.harness), self.declared_model, self.model, version=self.version,
                       source=self.model_source,
                       screen_effort=self.model_screen_effort).status == 'match':
                return self.model
        except (ShipError, ValueError, TypeError):
            pass
        return f"{self.model} (ship file: {self.declared_model})"

    @property
    def effort_text(self) -> str:
        declared = selection_label(self.declared_effort, self.effort_mode)
        if self.effort is None:
            if self.effort_mode == 'program-default':
                return declared
            return f"- (ship file: {declared})" if declared else '-'
        if declared is None or self.effort == declared:
            return self.effort
        return f"{self.effort} (ship file: {declared})"

    @property
    def harness_text(self) -> str:
        return f"{self.harness} {self.version}".strip() if self.version else self.harness

    @property
    def order_text(self) -> str:
        return post.short_of(self.order) if self.order else "-"

    @property
    def needs_human(self) -> bool:
        return self.activity.state == 'needs a human' or (not self.door.open and self.door.clears == "needs a human")


def reading(seat: Seat | UnresolvedSeat, store: post.Store | None = None, *, summary=False) -> SeatReading:
    """One seat's row: activity, door, order, tokens today, pool and the model it runs.

    What the seat runs is read from its record first and its screen second; the ship file's
    model is shown beside it only where they disagree, and shown as declared, not as
    observed, where nothing observed it (law: record-first).
    """
    store = store or post.Store(seat.ship.runtime)
    act = activity(seat)
    open_orders = [m for m in store.open_for(seat.name) if m.kind == "order"]
    claimed = store.claimed(seat.name, post.now())
    order = claimed or (open_orders[0].id if len(open_orders) == 1 else None)
    if isinstance(seat, UnresolvedSeat):
        return SeatReading(seat.name, act, Reading(False, str(seat.error), 'needs a human'),
                           order, tokens_today(seat), 'unknown', None, 'unknown',
                           wake='human wake unknown: seat selection unresolved' if seat.ship.session_of(seat.spec).human else None)
    try:
        seat.launched()
    except LaunchUnreadable as refused:  # held: its start not decided, or its record refused. Nothing else is read.
        words = _held_words(seat.name, refused)
        return SeatReading(seat.name, Activity('unknown', words), Reading(False, words, 'needs a human'),
                           order, ledger.Count(None, 1), 'unknown', None, 'unknown')  # its records are not read
    if hold := getattr(seat, 'pool_move_hold', None):
        act = Activity(act.state, ' · '.join(filter(None, (act.detail, hold.partition(': ')[2]))))
    door = Door(seat).reading() if act.state not in ("off",) else Reading(False, act.detail or "off", "qd up")
    from . import pr_screen
    if pr_screen.held(seat.ship.runtime, seat.name):
        # A hand screening a pull request takes no work: nothing is typed to it until its hold is released, and its
        # row says so first, whatever its record reads (an unreadable hold holds the same).
        act = Activity('screening', f"a pull request · {act}")
        door = Reading(False, pr_screen.SCREENING, "the screen's release")
    launched = seat.launched()
    version = launched.version if launched else None
    observed = running_settings(seat, model_footer=True, version=version) if act.state != "off" else {}
    running = observed.get("model")
    pool = launched.pool if launched and launched.pool in seat.ship.pools else seat.pool.name
    provider = configured.provider if (configured := seat.ship.pools.get(pool)) is not None else None
    from .compaction import status as compaction_status
    from . import human_wake
    from .person_quiet import summary as person_quiet
    wake = human_wake.status(seat) if seat.session.human else None
    try:
        plan = pool_plan.read(seat) if isinstance(seat, Seat) else pool_plan.Plan()
    except (OSError, ShipError):
        plan = None
    from . import subscription_choice
    preference = subscription_choice.status(seat) if isinstance(seat, Seat) and len(seat.spec.pools) > 1 else None
    return SeatReading(seat.name, act, door, order, tokens_today(seat), pool, running,
                       seat.harness.name, seat.spec.model, version, compaction_status(seat, summary=summary),
                       provider, providers.display(provider) if provider is not None else None, seat.harness.program,
                       preferred_pool=preference.pool if preference else None,
                       preference_reason=preference.reason if preference else None,
                       saved_pool=plan.saved if plan else None, pool_plan_unknown=plan is None,
                       pool_once=bool(launched and plan and (plan.once or getattr(launched, 'pool_selected', None))),
                       effort=observed.get('effort'), declared_effort=seat.spec.effort,
                       model_mode=seat.spec.model_mode, effort_mode=seat.spec.effort_mode, wake=wake,
                       selection_warning=observed.get('selection_warning'),
                       model_source=observed.get('model_source'),
                       model_screen_effort=observed.get('model_screen_effort'),
                       person_quiet=person_quiet(seat, detail=not summary) if seat.session.human else None,
                       scratch=scratchmod.reading(seat.folder, seat.trusted))


def tokens_today(seat: Seat | UnresolvedSeat) -> ledger.Count:
    """Today's tokens: the Ledger's count, which outlives a fresh start; the records' while the Ledger has nothing.

    A ``+`` on the figure says some of today's turns could not be measured: a record that would not
    read, a turn whose usage the record does not hold, a turn count the record leaves uncertain.
    """
    day = date.today().isoformat()
    book = ledger.Ledger.reading(seat.ship.runtime / "ledger.sqlite")
    if book is not None:
        with book:
            if book.catching_up():
                return ledger.Count(None, 1)  # no all-record fallback while history catches up
            try:
                counted = book.today(seat.name, day)
            except sqlite3.OperationalError:  # a book written by an older service: read the records instead
                counted = ledger.Count()
            else:
                if not counted.known and not counted.unmeasured and not isinstance(seat, UnresolvedSeat):
                    # A zero is proved by the records it was counted from: only those the Ledger has not accounted
                    # at their current reader are read, for today's turns. A 0 today means no turn of today is in
                    # the Ledger, so nothing read here is counted twice.
                    missing = unaccounted_records(book, seat)
                    if missing is not None:
                        return counted + _today_in(missing, day)
        if counted.known or counted.unmeasured:
            return counted
    if isinstance(seat, UnresolvedSeat):
        return ledger.Count(0, 1)  # retained totals above are usable; guessing a record reader is not
    return _today_in(record_owner.records(seat), day)


def _today_in(items, day: str) -> ledger.Count:
    """Today's tokens in these owned records, read whole, in passing: a sweep the record cache must not keep, or it
    would push out the records the seats are reading now (json_record.passing)."""
    from .harness import json_record
    found = ledger.Count()
    with json_record.passing():
        for item in items:
            found += _count_owned_today(item, day)
    return found


def _count_owned_today(item, day: str) -> ledger.Count:
    """Keep a record's state and turns local to its own count."""
    try:
        reading = item.read()
    except OSError:
        reading = None
    if reading is None:
        return ledger.Count(0, 1)  # a record that would not read: whatever it holds is not in the figure
    state, turns = reading
    found = ledger.Count()
    for turn in turns:
        when = turn.ended or turn.started
        if when is not None and when.astimezone().date().isoformat() == day:
            found += ledger.Count(turn.tokens.total, turn.tokens.unmeasured)
    if state.turns is None or state.turn_open is None:
        found += ledger.Count(0, 1)  # the record leaves its own turn count uncertain
    return found


def unaccounted_records(book, seat):
    """The seat's owned records the Ledger has not accounted at their current reader: a record with no reader, a
    passing one, one whose reader has no key, or one whose accounting certificate does not match. None when that
    cannot be told (no accounting at all, or evidence that would not read): the caller then reads every record.
    A zero is measured too, but only matching successful certificates prove it."""
    try:
        if not book.db.execute('SELECT 1 FROM record_accounting LIMIT 1').fetchone():
            return None
        owned = record_owner.records(seat, publish=False)
        if not owned:
            return []
        try:
            named = (seat.trusted / trusted_files.RECORD).read_text().strip()
            current = Path(named) if named else None
        except FileNotFoundError:
            current = None
        launch_path, _, _ = book.provenance.prepare(seat, current, seat.launched())
        launches = book.provenance.launches_by_record(launch_path)
        reader_keys = admission_keys.readers(admission_keys.snapshot(getattr(seat, 'ship', None)))
        missing = []
        for item in owned:
            if item.reader is None or item.transient:
                missing.append(item)
                continue
            stamp = ledger.record_stamp(item)
            key, _ = admission_keys.accounting_keys(seat, item, reader_keys, stamp)
            if key is None:
                missing.append(item)
                continue
            record = str(item.path)
            launch = owning_launch_evidence(launches.get(record, ()), record)
            evidence = book.accounting_evidence(seat.name, stamp, item.reason, launch, key)
            if not book.accounted(item.path, evidence):
                missing.append(item)
        return missing
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        return None  # missing/changed/malformed evidence keeps the ordinary reading path


def setting_sources(seat: Seat, record, *, screen=None):
    """Read the record before the screen, keeping the two observations available to callers."""
    try:
        state = seat.harness.state(record) if record else None
    except OSError:
        state = None
    return state, screen if screen is not None else Door(seat).screen()


def running_settings(seat: Seat, *, screen=None, record=..., model_footer=False, version=None) -> dict[str, str]:
    """The model and effort the program reports, from its record first and its screen second (law: record-first).

    Watch also asks for the model's source and release-scoped footer evidence with ``model_footer``.
    """
    found: dict[str, str] = {}
    if record is ...:
        record = seat.record()
    state, screen = setting_sources(seat, record, screen=screen)
    for key in ("model", "effort"):
        value = (getattr(state, key, None) if state else None) or (screen.shows.get(key) if screen else None)  # law: record-first
        if value:
            found[key] = value
    if screen and (warning := screen.shows.get('selection_warning')):
        found['selection_warning'] = warning
    if model_footer:
        if getattr(state, 'model', None):
            found['model_source'] = 'record'
        elif screen and (model := operational_models.screen_model(seat.harness.name, screen, version=version)):
            found.update(model=model, model_source='screen')
            if seat.harness.name in operational_models.SPLIT_FOOTER and (effort := screen.shows.get('effort')):
                found['model_screen_effort'] = effort
    return found


def service_state(runtime: Path, *, now=None) -> str:
    """``ok``; ``busy <age> in <duty>`` while its main loop has made no new stamp for servicectl.BUSY_SECONDS, with
    ``main loop stuck``
    once that passes servicectl.LOOP_STUCK_SECONDS; or ``down`` when no process holds the lock.

    The beat, written from a thread of its own, proves only that the process is alive. The main loop's pass stamp,
    written as it begins each pass and each duty, proves it is moving: a loop stuck in one duty never reads ok."""
    if not service.alive(runtime):
        return "down"
    beat = service.read_heartbeat(runtime) if now is None else service.read_heartbeat(runtime, now=now)
    if beat is None or beat[1] < 0:
        return 'busy (heartbeat unknown)'
    if beat[1] > STALE_SECONDS:
        return f"busy {int(beat[1])}s"  # the whole process is silent, its beat thread too
    loop = service.read_pass(runtime, now=now)
    if loop is None or loop[0] != beat[0] or loop[1] < 0:
        return 'busy (main loop not yet seen)'
    pid, age, duty = loop
    if age > service.LOOP_STUCK_SECONDS:
        return f"busy {int(age)}s in {duty}: main loop stuck, nothing is delivered"
    return f"busy {int(age)}s in {duty}" if age > service.BUSY_SECONDS else "ok"


def reported_service(ship: Ship) -> str:
    """Keep the raw lock and heartbeat reading independent of the display policy."""
    from . import fleet
    state = service_state(ship.runtime)
    return 'at rest' if state == 'down' and fleet.declared_rest(ship) else state


class _UnreadSeats:
    """Keep independent readings available when no seat rows can be enumerated."""

    seats = MappingProxyType({})

    def __init__(self, ship):
        self.ship = ship

    def __getattr__(self, name):
        return getattr(self.ship, name)


def reading_ship(ship):
    """A view for seat iteration and the separate declaration evidence for ownership."""
    if isinstance(ship, _UnreadSeats):
        return ship, None
    try:
        declared = ship.seats
        # Only the names establish membership. Other readers may have just
        # the fields they need, or supply the resolved seats independently.
        if ledger.seat_names(declared) is not None:
            return ship, declared
    except (AttributeError, OSError, KeyError, TypeError, ValueError, RuntimeError, ShipError):
        pass
    return _UnreadSeats(ship), None


@post.reading_pass()
@reading_scope.reading_pass()
@admission_keys.proof_pass()
@record_owner.reader_pass()
@resting_failover.reading_pass()
def status_reading(ship: Ship, tmux: Tmux, *, store=None, collected=None) -> dict:
    from .harness import claude_extra_usage as extra_usage
    status_work.add('whole_readings')
    ship, declared = reading_ship(ship)
    if declared is None and isinstance(collected, Facts):
        collected = replace(collected, source_loss=_source_loss(ship.runtime, None))
    store, post_held = _post_listing(ship, post.Store(ship.runtime) if store is None else store)
    requests = request_queue.pending(ship.runtime)
    for row in requests:
        if row['seat'] not in ship.seats:
            row.pop('cancellable', None)
    selected = seats(ship, tmux, False)
    programs, program_error = program_use.collect(ship, selected)
    outcomes = check_outcome.collect(ship.runtime)
    seat_rows = [reading(seat, store, summary=True) for seat in selected]
    active = [row for row in seat_rows if row.activity.state != 'off']
    active_pools = {row.pool for row in active}
    unused_alternates = {pool for row in active
                         if (paying := ship.pools.get(row.pool)) is not None and paying.paid_by_key
                         for pool in ship.seats[row.name].pools} - active_pools
    usage = [row for row in headline_readings(ship) if row['pool'] not in unused_alternates or row.get('complete')]
    data = {"service": reported_service(ship), "service_memory_low": service.memory_low(ship.runtime),
            "seats": seat_rows,
            "programs": programs, "programs_error": program_error,
            "check_outcomes": outcomes[0], "check_outcome_errors": outcomes[1],
            "open_orders": [open_order(m) for m in store.all() if m.kind == "order" and store.is_open(m)],
            "requests": requests,
            "resting_provisional": resting_failover.provisional_status(
                ship, (seat for seat in selected if not isinstance(seat, UnresolvedSeat))),
            "facts": (collected if collected is not None else
                facts(ship, tmux, store=store, post_held=post_held, check_reading=outcomes)),
            "usage": usage, "extra_usage": extra_usage.readings(ship),
            **providers.identities(ship)}
    if keyed := [pool for pool in getattr(ship, 'pools', {}).values() if getattr(pool, 'paid_by_key', False)]:
        inside = _caller_jailed(ship)
        data['key_pools'] = [keyfile.status_line(pool, jailed_caller=inside) for pool in keyed]
    memo = reading_scope._READING.get()
    # A copied reading context alone does not own a witness on another thread.
    inventory = memo.inventory if isinstance(memo, HeldReadings) and memo.inventory.active else None
    data['native_records'] = None
    opened = None
    try:
        path = ship.runtime / 'ledger.sqlite'
        opened = path.stat()
        book = ledger.Ledger.reading(path)
        if book is not None:
            with book:
                if book.catching_up():
                    data['accounting_note'] = 'accounting catching up; historical figures are last known'
                if keyed:
                    from .ledger_reading import key_spends
                    data['key_pools'] += key_spends(ship, book, datetime.now().astimezone())
                data['native_records'] = (book.source_counts(ledger.SourceSeats(ship.runtime, declared))
                                          if inventory is None else inventory.read(book, opened, declared))
    except FileNotFoundError:
        if opened is None and (inventory is None or inventory.identity is None):
            data['native_records'] = ledger.SourceCounts()
    except (OSError, sqlite3.Error):
        data['native_records'] = None
        data['native_records_note'] = 'ledger record inventory unreadable'
    finally:
        if inventory is not None and (opened is None or data['native_records'] is None):
            inventory.close()
    if data['native_records'] is None:
        data.setdefault('native_records_note', 'counts unavailable during ledger change')
    elif declared is None:
        data['native_records_note'] = ledger.OWNERSHIP_UNREAD
    from . import release_chain
    if closures := release_chain.expiry_lines(ship.runtime):
        data['rehearsal_closures'] = closures
    from . import inotify_pressure
    inotify_pressure.attach(data, ship.runtime)
    return data


def _caller_jailed(ship: Ship) -> bool:
    """Whether the seat asking may be in a jail, where the key file cannot be seen. Display only: it reads no key."""
    spec = ship.seats.get(os.environ.get('QD_SEAT') or '')
    return spec is not None and any(ship.jailed(spec.for_pool(name), ship.pools[name]) for name in spec.pools)


def _door_text(door: Reading) -> str:
    # This describes the delivery route. The separate wake reading says whether it is armed.
    if door == Reading(False, "a human's session", "its watch delivers"):
        return "Messages go through the inbox watch"
    return str(door)


def render_table(data: dict) -> list[str]:
    from .compaction import display_status
    from .harness import claude_extra_usage as extra_usage
    state = data["service"]
    head = f"service {state}" + ("; qd up restarts it" if state == "down" else "")
    if 'service_memory_low' in data and state not in ('down', 'at rest'):
        low = data['service_memory_low']
        head += ' · memory.low ' + (f'{low} bytes' if low is not None else 'unknown')
    from . import file_watch
    from .headlines import details
    facts = data.get("facts")
    alerts = details(facts) if isinstance(facts, Facts) else []
    recovery_lines = list(getattr(facts, "render_details", ()))
    recovery_lines += list(getattr(facts, "server_recovery", None) or [])
    if startup_delivery := getattr(facts, "startup_delivery", None):
        recovery_lines.append(startup_delivery)
    recovery_lines += list(getattr(facts, "leftover_seats", None) or [])
    recovery_lines += list(getattr(facts, "credential_recoveries", None) or [])
    recovery_lines += list(getattr(facts, "post_waits", None) or [])
    recovery_lines += list(getattr(facts, "pool_forecasts", None) or [])
    recovery_lines.extend(file_watch.words(issue, detail=True) for issue in data.get('file_watches', ()))
    if 'inotify_instances' in data:
        recovery_lines.append(f"inotify instance limit: {data['inotify_instances']['limit']}")
    if isinstance(data.get('inotify_headroom'), str):
        recovery_lines.append(data['inotify_headroom'])
    rows = [head, *recovery_lines, f"{'seat':<10} {'activity':<24} {'door':<40} {'order':<10} {'tokens today':>12}  harness · provider · pool · model · effort"]
    if accounting := getattr(facts, 'accounting', None):
        rows.insert(1, accounting)
    if data.get('accounting_note'):
        rows.insert(1, data['accounting_note'])
    for r in data["seats"]:
        rows.append(f"{r.name:<10} {str(r.activity):<24} {_door_text(r.door):<40} {r.order_text:<10} {str(r.today):>12}  {r.harness_text} · {r.provider_name or 'unknown'} · {r.pool} · {r.model_text} · {r.effort_text}")
        if note := getattr(r, 'pool_note', None):
            rows.append(f"  {note}")
        if warning := getattr(r, 'selection_text', None):
            rows.append(f"  {warning}")
        if (scratch := getattr(r, 'scratch', None)) and (issue := scratch.issue_text()):
            rows.append(f"  {issue}")
        if r.compaction:
            rows.append(f"  {display_status(r.compaction)}")
        if r.wake:
            rows.append(f"  {r.wake}")
    rows += data.get('resting_provisional', [])
    rows += data.get('key_pools', [])
    # Each program's last use and its check outcome: detail, before the open orders.
    for program in data.get('programs', []):
        working = program['working_now']
        activity = 'working' if working is True else 'inactive' if working is False else 'unknown'
        rows.append(f"program {program['harness']}: {activity} · last turn ended {program['last_turn_ended'] or 'unknown'}")
    if data.get('programs_error'):
        rows.append(data['programs_error'])
    rows += check_outcome.alarms(data.get('check_outcomes', []))
    rows += check_outcome.unknown_alarms(data.get('check_outcomes', []))
    rows += data.get('check_outcome_errors', [])
    rows += data.get('rehearsal_closures', [])
    if 'native_records' in data:
        counts = data['native_records']
        note = data.get('native_records_note')
        detail = counts.detail(note) if counts else note or 'ledger record inventory unreadable'
        rows.append('  ship-wide native records · ' + detail)
    if extra := [line for line in dict.fromkeys(alerts) if line not in rows]:
        rows.extend(['  operational alerts:', *(f'    {line}' for line in extra)])
    for detail in getattr(facts, 'queue_diagnostics', ()):
        rows.append(f"  {detail['seat']}: {' · '.join(detail['holds'])}")
    for name, peer in data.get('tended_ships', {}).items():
        rows.append(f'  {name}: {peer["service"]}')
        if peer['service'] == 'service at rest' and peer.get('copy'):
            rows.append(f'    {peer["copy"]}')
        rows.extend(f'    {alert}' for alert in peer['alerts'])
    if relation := data.get('tender_alert'):
        rows.append(f'  {relation}')
    if unavailable := data.get('tended_ships_alert'):
        rows.append(f'  {unavailable}')
    reports = facts.get('fleet_reports', []) if isinstance(facts, dict) else getattr(facts, 'fleet_reports', [])
    rows.extend(f'  {report}' for report in reports)
    rows.append(f"open orders: {len(data['open_orders'])}")
    for m in data["open_orders"]:
        rows.append(f"  {m.short} {m.sender} → {m.to} · {m.at.strftime('%m-%d %H:%M')}" + (f" · {m.subject}" if m.subject else ""))
    rows += ['  ' + request_queue.describe(row) for row in data.get('requests', ())]
    from .request_answers import render as remaining_answers
    rows += remaining_answers(data.get('remaining_answers'))
    rows += [f"{row['pool']}: {extra_usage.describe(row)}" for row in data.get('extra_usage', ())]
    return rows + render_headlines(data["usage"])


def table(ship: Ship, tmux: Tmux) -> list[str]:
    return render_table(status_reading(ship, tmux))


def tool_reading(seat, state, screen=None) -> tuple[str | None, str | None]:
    """The tool reason as the idle proof reads it: a seat's own inbox watch, proved, is not a pending tool. Where
    the record cannot say, the line adds what the screen, read second, shows or lacks (law: record-first)."""
    if state is None:
        return None, None
    executed = idle.execution(seat, state)
    proved = executed is not state and len(executed.active_tools) < len(state.active_tools)
    reason = idle.tool_reason(executed)
    if executed.pending_tools is None:
        _, hold, saw = idle.second(seat, executed, idle.Hold('tools-unknown', reason), screen=screen)
        if hold is None:
            reason = f'{reason} in its record; its screen shows {saw}: at rest'
        elif hold.dimension == 'tools-pending':
            reason = f'{reason} in its record; its screen shows {saw}'
        else:
            reason = hold.reason
    return reason, ("own inbox watch, proved" if proved else None)


def seat_reading(seat: Seat | UnresolvedSeat) -> dict:
    r = reading(seat)
    if isinstance(seat, UnresolvedSeat):
        return dict(seat=r, record=None, state=None, record_error=str(seat.error),
                    requests=request_queue.pending(seat.ship.runtime, seat.name),
                    receipt_skips=dict(total=0, counts=[], examples=[], omitted=0),
                    receipt_error=str(seat.error), record_absent=str(seat.error),
                    record_limits=None, screen=None, answered=[], act=None, usage=[],
                    press=press_outcome.lookup(seat.ship.runtime, seat.name),
                    **providers.identities(seat.ship))
    record = seat.record()
    state, error = None, None
    skips, receipt_error = dict(total=0, counts=[], examples=[], omitted=0), None
    if record:
        try:
            state = seat.harness.state(record)
        except OSError as failure:
            error = str(failure)
        try:
            evidence = seat.harness.inputs(record)
            if hasattr(evidence, 'diagnostics'):
                skips = evidence.diagnostics()
        except OSError as failure:
            receipt_error = str(failure)
    screen = Door(seat).screen()
    tools, own_watch = tool_reading(seat, state, screen)
    # Only the display copy is decorated. The tool proof above sees the original reader state.
    if getattr(state, 'queue_error', None) or getattr(state, 'queue_holds', ()):
        holds = queue_display.holds(getattr(state, 'queue_holds', ()))
        fields = dict(queue_holds=holds) if hasattr(state, 'queue_holds') else {}
        state = replace(state, queue_error=queue_display.reason(state.queue_error, holds, full=True), **fields)
    if skips:
        skips = queue_display.receipt(skips)
    return {"seat": r, "record": record, "state": state, "record_error": error, "tools": tools, "own_watch": own_watch,
            "requests": request_queue.pending(seat.ship.runtime, seat.name),
            "receipt_skips": skips, "receipt_error": receipt_error,
            "record_absent": seat.join().reason if record is None else None,
            "record_limits": getattr(seat.harness, "record_limits", None),
            "screen": screen, "answered": list((launched.answered or []) if (launched := seat.launched()) else []),
            "act": acts.last(seat),
            "press": press_outcome.lookup(seat.ship.runtime, seat.name),
            "unread_delivery": unread_delivery(seat, launched),
            "launch_notice": launched.notice if launched else None,
            "usage": headline_readings(seat.ship, pools={r.pool}),
            **providers.identities(seat.ship)}


def unread_delivery(seat, launched) -> dict | None:
    """The latest delivery the door typed into this launch without reading its screen, or without seeing its program's
    activity after a closed turn (kind 'unseen'), as law one-door asks, or None."""
    from .door import UNREAD_NOTE
    try:
        note = json.loads((seat.trusted / UNREAD_NOTE).read_text())
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    if not isinstance(note, dict) or launched is None or note.get('launch') != launched.at:
        return None
    shown = dict(at=note.get('at'), message=note.get('message'))
    if note.get('kind') == 'unseen':  # its turn closed, its activity not seen (Door.unseen_admission), by class
        shown.update(kind='unseen', label=note.get('label'))
    return shown


def render_full(data: dict) -> list[str]:
    from .compaction import display_status
    r = data["seat"]
    today = f"{r.today} tokens today" + (" (+: some turns were not measured)" if r.today.unmeasured else "")
    lines = [f"{r.name}: {r.activity} · door {_door_text(r.door)} · order {r.order_text} · {today}",
             f"  {r.harness_text} · provider {r.provider_name or 'unknown'} · pool {r.pool} · model {r.model_text} · effort {r.effort_text}"]
    if note := getattr(r, 'pool_note', None):
        lines.append(f"  {note}")
    if warning := getattr(r, 'selection_text', None):
        lines.append(f"  {warning}")
    if scratch := getattr(r, 'scratch', None):
        lines.append(f"  {scratch.text()}")
    if r.compaction:
        lines.append(f"  {display_status(r.compaction)}")
    lines += ['  ' + request_queue.describe(row) for row in data.get('requests', ())]
    if r.wake:
        lines.append(f"  {r.wake}")
    if r.person_quiet:
        lines.append(f"  {r.person_quiet['text']}")
    if note := data.get("unread_delivery"):
        if note.get('kind') == 'unseen':
            # Written when the Enter was sent, before the record is read: only what is known, no claim of confirmation.
            lines.append(f"  last delivery submitted after its closed turn with activity not seen "
                         f"({note.get('label') or 'class unknown'}): {note.get('message') or 'a message'} at "
                         f"{note.get('at')}")
        else:
            lines.append(f"  last delivery typed without reading the screen: {note.get('message') or 'a message'} at "
                         f"{note.get('at')}; the record confirms it")
    record, state = data["record"], data["state"]
    if record:
        if data["record_error"] is not None:
            lines.append(f"  record {record} · unreadable: {data['record_error']}")
        else:
            turns_shown = state.turns if state.turns is not None else "unknown"
            lines.append(f"  record {record} · {turns_shown} turns · last input: {(state.last_input or '')[:60]!r}")
            if state.queue_error:
                lines.append(f"  queue unknown: {state.queue_error}; queued is candidate history")
            if detail := data.get("tools", idle.tool_reason(state)):
                lines.append(f"  {detail}")
            if data.get("own_watch"):
                lines.append(f"  {data['own_watch']}")
    elif (reason := data["record_absent"]) and not (reason == NO_RECORD_YET and r.activity == Activity("idle", NO_RECORD_YET)):
        lines.append(f"  record absent: {reason}")
    if data["record_limits"]:
        lines.append(f"  record limits: {data['record_limits']}")
    if data.get('receipt_error'):
        lines.append(f"  receipt evidence unreadable: {data['receipt_error']}")
    skips = data.get('receipt_skips')
    if skips and skips['total']:
        groups = '; '.join(f"{item['count']} {item['kind']}: {item['reason']}" for item in skips['counts'])
        examples = ','.join(str(item['line']) for item in skips['examples'])
        lines.append(f"  receipt skipped {skips['total']} rows · {groups} · example lines {examples} · {skips['omitted']} omitted")
        if queue_holds := skips.get('queue_holds'):
            detail = ' · '.join(queue_holds)
            lines.append(f"  receipt queue holds · {detail}")
    if data.get("launch_notice"):
        lines.append(f"  launch notice: {data['launch_notice']}")
    for done in data.get("answered") or []:
        lines.append(f"  answered for the account holder: {done.get('question')} · {done.get('choice')} pressed at "
                     f"{done.get('at')} · {done.get('outcome')}")
    if data.get("act"):
        lines.append(f"  {acts.describe(data['act'])}")
    if data.get('press'):
        lines.append(f"  {press_outcome.describe(data['press'])}")
    screen = data["screen"]
    if screen:
        lines.append(f"  screen: box {screen.box!r} · working {'unknown, not seen' if screen.working is None else screen.working} · queued {screen.queued} · shows {screen.shows}")
        if screen.interruption or screen.unknown:
            lines.append(f"  notice: {screen.interruption.name if screen.interruption else 'unknown: ' + screen.unknown}")
    else:
        lines.append("  screen: working unknown (could not see screen)")
    return lines + render_headlines(data["usage"])


def full(seat: Seat) -> list[str]:
    return render_full(seat_reading(seat))


def save_screen(seat: Seat) -> Path:
    """Record the screen for the adapter's next contract fixture."""
    folder = seat.ship.runtime / "screens"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{seat.name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.txt"
    pane = seat.pane()
    path.write_text(seat.tmux.capture(pane.id) if pane else "(no pane)\n")
    return path


# -- the status line -----------------------------------------------------------------------


@dataclass(frozen=True)
class Facts:
    service: str  # ok, busy <age>, down or at rest
    waiting: int
    oldest: int
    blind: int
    unsettled: int = 0  # typed into a turn that ended in a recorded error: unacted or uncertain
    needs_human: list[str] = field(default_factory=list)
    unarmed: list[str] = field(default_factory=list)
    stalled_turns: list[str] = field(default_factory=list)  # a person's seat: open turn, no new step, watch off
    watch_absorptions: list[str] = field(default_factory=list)
    walls: list[str] = field(default_factory=list)
    disks: list[tuple[str, int] | tuple[str, int, int]] = field(default_factory=list)
    scratch_leases: list[str] = field(default_factory=list)  # throwaways this ship made, kept or left at their end
    login: list[tuple[str, str]] = field(default_factory=list)
    queued: int = 0
    oldest_queued: int = 0
    usage: list[dict] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    routes: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    queue_unknown: list[str] = field(default_factory=list)
    queue_diagnostics: list[dict] = field(default_factory=list)  # detailed status only
    compactions: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)
    program_hold_alerts: list[str] = field(default_factory=list)
    turn_errors: list[str] = field(default_factory=list)
    output_limits: list[str] = field(default_factory=list)  # a seat stopped at its output limit with an order open
    group_held: list[str] = field(default_factory=list)
    drop_held: list[str] = field(default_factory=list)  # a refused post drop: the folder is named
    structure_waiting: list[str] = field(default_factory=list)
    manual_fresh: list[str] = field(default_factory=list)  # no systems recipient: retain names on overflow
    move_holds: list[str] = field(default_factory=list)
    ending: list[str] = field(default_factory=list)  # a seat down because its program is still ending: names kept
    refreshes: list[str] = field(default_factory=list)  # the refresh rule's start under way, or one that failed
    delivery_holds: list[str] = field(default_factory=list)  # ordinary deliveries held for a seat's fresh start
    override_stops: list[str] = field(default_factory=list)  # a seat a systems seat stopped over its handoff
    leftover_seats: list[str] = field(default_factory=list)  # a temporary seat that outlived its run, until it is gone
    raises: list[str] = field(default_factory=list)  # a crew qd raise started, until the desk reports on its order
    sign_in_failures: list[str] = field(default_factory=list)  # retain seat and fixed failure on overflow
    request_waits: list[str] = field(default_factory=list)
    cutover: str = ""  # the ship still runs on tmux's default server, until one qd down and qd up
    server_recovery: list[str] = field(default_factory=list)  # a gone ship server: stopped or unknown
    startup_delivery: str | None = None
    seat_holds: list[str] = field(default_factory=list)  # named holds that affect one seat
    screening: list[str] = field(default_factory=list)  # a hand screening a pull request: its posts are held (pr_screen)
    brief_git: list[str] = field(default_factory=list)  # the ship folder's git unanswered past its passes (brief_change)
    relaunches: list[str] = field(default_factory=list)  # a relaunch a stopped service left unfinished (relaunch_intent)
    write_bounds: list[str] = field(default_factory=list)  # a jailed seat stopped at its write bound (write_bound)
    jail_sweeps: list[str] = field(default_factory=list)  # a stray sandbox the sweep ended, within the day (jail_end)
    record_bounds: list[str] = field(default_factory=list)  # records and launch journals approaching a read bound
    record_sizes: list[str] = field(default_factory=list)  # large records with no current growth forecast: detailed only
    retirement: str | None = None
    accounting: str | None = None
    operational_notices: list[str] = field(default_factory=list)
    grading_panel: list[str] = field(default_factory=list)  # the grading round's mark: one fixed line (grading_panel)
    render_details: list[str] = field(default_factory=list)
    render_alerts: list[str] = field(default_factory=list)
    local_engines: list[str] = field(default_factory=list)  # a declared local model unit that is stalled, down or only alerting
    ledger_recovery: list[str] = field(default_factory=list)
    check_failed: list[str] = field(default_factory=list)
    check_unknown: list[str] = field(default_factory=list)
    model_mismatches: list[str] = field(default_factory=list)
    pane_obstructions: list[str] = field(default_factory=list)  # preserve named geometry diagnostics on overflow
    post_held: list[str] = field(default_factory=list)  # an error that stops the store listing, or a link at imports
    post_waits: list[str] = field(default_factory=list)
    fleet_reports: list[str] = field(default_factory=list)  # transport evidence, detailed private status only
    pool_forecasts: list[str] = field(default_factory=list)
    pool_forecast_headlines: list[str] = field(default_factory=list)
    oldest_waiting_seat: str | None = None
    usage_errors: list[str] = field(default_factory=list)
    release_failures: list[str] = field(default_factory=list)
    credential_recoveries: list[str] = field(default_factory=list)
    release_notices: list[str] = field(default_factory=list)
    release_waits: list[str] = field(default_factory=list)
    tended_relations: list[str] = field(default_factory=list)  # a ship naming this tender, unproved (tended_access)
    pane_exits: dict[str, tuple[datetime | None, int | None]] = field(default_factory=dict)
    release_limitations: list[str] = field(default_factory=list)  # one launch's nonblocking gates, not seats held
    source_loss: bool | None = None  # committed new loss, independent of the detailed inventory
    unattended_orders: list[str] = field(default_factory=list)
    wake_holds: dict[str, int] = field(default_factory=dict)  # unarmed human watches, waiting count by seat
    wake_since: dict[str, str] = field(default_factory=dict)  # local time of each held seat's oldest waiting message
    fresh_refusals: list[str] = field(default_factory=list)  # a refused fresh start of a seat that still cannot hear
    overdue_waits: tuple[str, ...] = ()  # standing crew door alarms with mail still waiting, oldest mail first

    def line(self) -> str:  # law: nothing-waits-silently
        from .headlines import status_line
        return status_line(self)


SCHEMA_BEHIND = "ledger written by an older service; qd up restarts it"


def accounting_reading(runtime, state: str) -> str | None:
    """Show a proven failure alongside the service state, which already explains an unavailable or pending check."""
    reading = accounting_health.reading(runtime)
    return None if state != "ok" and reading in (accounting_health.UNKNOWN, accounting_health.PENDING) else reading


def _source_loss(runtime, declared) -> bool | None:
    """Check only the writer's outstanding notes, including on post and metadata refreshes."""
    try:
        if (book := ledger.Ledger.reading(runtime / 'ledger.sqlite', timeout=0)) is None:
            return False
        with book:
            return book.source_loss(declared)
    except (OSError, sqlite3.Error):
        return None  # older schema or unavailable evidence


def held_scope(reason: str, pool: str) -> str:
    """The scope of a held seat's limit, short enough for the line: the group, or what is known of it."""
    head = reason.split(" · ")[0]
    head = head[len(pool) + 1:] if head.startswith(pool + " ") else head
    if head.endswith(")"):
        depth = 1
        for index in range(len(head) - 2, -1, -1):
            if head[index] == ")":
                depth += 1
            elif head[index] == "(":
                depth -= 1
                if depth == 0:
                    return head[index + 1:-1]
    return head


def headline_readings(ship: Ship, *, pools: set[str] | None = None) -> list[dict]:
    """Supported subscription headlines from the cache, optionally for active pools only."""
    from . import harness as harnesses
    from .ledger_reading import window_reading

    readers = {p.name: harnesses.native_for(p.provider) for p in ship.pools.values()
               if p.kind == "subscription" and (pools is None or p.name in pools)}
    selected = {name: reader for name, reader in readers.items() if reader.reads_usage and reader.headline_windows()}
    if not selected:
        return []
    found, skipped = {}, {}
    now = post.now()
    missing = {(pool, group, window): {"pool": pool, "group": group, "window": window,
                                      "reading": None, "reason": "usage unknown", "attempted_at": None, "error": None}
               for pool in sorted(selected) for group, window in selected[pool].headline_windows()}
    book = ledger.Ledger.reading(ship.runtime / "ledger.sqlite")
    if book is not None:
        with book:
            try:
                pool_rows = {pool: [] for pool in selected}
                for row in book.usage.rows():
                    if row.pool in selected:
                        pool_rows[row.pool].append(row)
                        if selected[row.pool].is_headline(row.group, row.window):
                            found[(row.pool, row.group, row.window)] = window_reading(row, now)
                absent = book.usage.absent(now)  # the provider reports no such window in the pool's latest reading
                for key in [key for key in missing if key[1] is None and (key[0], key[2]) in absent]:
                    del missing[key]
                for pool, at, error in book.db.execute("SELECT pool,at,error FROM usage_reads"):
                    if pool not in selected:
                        continue
                    reason = f"usage unknown: {error}" if error else "headline window missing from usage read"
                    if error is None and selected[pool].usage_from_records is not None:
                        reason = stale_usage_reason(pool_rows[pool], parse(at), now) or reason
                    for key, item in missing.items():
                        if key[0] == pool:
                            item.update(attempted_at=at, error=error, reason=reason)
                for key, item in missing.items():
                    pool = key[0]
                    reader = selected[pool]
                    rows = pool_rows[pool]
                    fallback_window = reader.headline_fallback
                    if fallback_window is not None and (reason := skipped_access_read(item["error"])):
                        attempted_at = parse(item["attempted_at"])
                        retained = [row for row in rows if row.complete and parse(row.attempted_at) == attempted_at
                                    and skipped_access_read(row.error) == reason
                                    and ((row.group, row.window) == fallback_window
                                         or reader.is_headline(row.group, row.window))]
                        retained.sort(key=lambda row: ((row.group, row.window) != fallback_window, row.group is not None))
                        skipped[pool] = [{**window_reading(row, now), "window": row.window} for row in retained] or [
                            {**item, "window": None, "reason": f"usage unknown · {reason}"}]
                        continue
                    fallback = reported_without(rows, key, fallback_window)
                    if fallback is not None:
                        found[key] = {**window_reading(fallback, now), "window": fallback.window,
                                      "note": f"provider reports no {key[2]} window"}
            except sqlite3.OperationalError:
                return [{"pool": None, "reading": None, "reason": SCHEMA_BEHIND}]
    return [row for key, item in missing.items() for row in skipped.get(key[0], [found.get(key, item)])] + [
        item for key, item in found.items() if key not in missing and key[0] not in skipped]


def stale_usage_reason(rows, attempted_at: datetime | None, now: datetime) -> str | None:
    """Describe a successful re-read whose newest retained observation is still old."""
    if attempted_at is None:
        return None
    observed = [(at, row) for row in rows if row.error is None and parse(row.attempted_at) == attempted_at
                and (at := parse(row.read_at)) is not None and at <= attempted_at]
    latest = max((at for at, _ in observed), default=None)
    if latest is None or (now - latest).total_seconds() < MAX_AGE:
        return None
    reason = "latest usage reading is older than one hour; current use unknown"
    figures = [row for at, row in observed if at == latest and row.complete]
    if len(figures) == 1:
        figure, = figures
        # The retained figure may be for a different window than the missing headline.
        reason += f" ({figure.window} {figure.used_text} · {LAST_KNOWN})"
    return reason


def reported_without(rows, key: tuple, fallback: tuple | None):
    """The fallback window's reading when the latest good read carried no headline window, else None.

    The provider reports no such window when a good read gave the fallback (its row has no
    error) and either never gave the headline window or its row says only that the latest
    read left it out. A failed read marks the fallback's row too, so it stays unknown.
    """
    if fallback is None:
        return None
    by = {(row.group, row.window): row for row in rows}
    own, other = by.get(key[1:]), by.get(fallback)
    if other is None or other.error is not None or not other.complete:
        return None
    return other if own is None or own.error == MISSING else None


def render_headlines(rows: list[dict]) -> list[str]:
    lines = []
    for row in rows:
        if row["reading"]:
            lines.append(row["reading"].describe(row["observed_at"]) + (f" · {row['note']}" if row.get("note") else ""))
        elif row["pool"]:
            window = " / ".join(part for part in (row.get("group"), row.get("window")) if part)
            lines.append(" ".join(part for part in (row["pool"], window, row["reason"]) if part))
        else:
            lines.append(row["reason"])
    return lines


def ledger_usage(ship: Ship) -> list[str]:
    return render_headlines(headline_readings(ship))


def ledger_walls(ship: Ship) -> list[str]:
    """The walls the Ledger knows of, read without opening a book the service has not written yet."""
    book = ledger.Ledger.reading(ship.runtime / "ledger.sqlite")
    if book is None:
        return []
    with book:
        try:
            return book.walls(ship)
        except sqlite3.OperationalError:
            return [SCHEMA_BEHIND]


def disks(paths: list[Path]) -> list[tuple[str, int, int]]:
    """Filesystems the ship writes to that are nearly full.

    Each row is the mount, the percent of usable room and the bytes a user can write.
    Usable room is what df uses: used / (used + available), with available from statvfs
    ``f_bavail``. Used over the whole device counts blocks reserved for root as room.
    The percent is the integer ceiling of that ratio when room is positive, and 0 when it is not.
    ``DISK_WARN`` compares the unrounded ratio. A reading that fails is skipped.
    """
    seen, found = set(), []
    for path in paths:
        try:
            info = os.statvfs(path)
        except OSError:
            continue
        used = (info.f_blocks - info.f_bfree) * info.f_frsize
        available = info.f_bavail * info.f_frsize
        room = used + available
        ratio = used / room if room else 0
        percent = (used * 100 + room - 1) // room if room > 0 else 0
        mount = _mount(path)
        if mount not in seen and ratio >= DISK_WARN:
            found.append((mount, percent, available))
        seen.add(mount)
    return found


def _mount(path: Path) -> str:
    path = path.resolve()
    while not path.is_mount() and path != path.parent:
        path = path.parent
    return str(path) if str(path) != "/" else "root"


def limit_holds(ship: Ship, selected: list[Seat | UnresolvedSeat]) -> tuple[list[str], list[str]]:
    """Keep wall outcomes and uncertainty separate from operational move-hold reasons."""
    held, unknown, _ = limit_state(ship, selected, show_moves=False)
    return held, unknown


def _launch_reads(seat: Seat) -> bool:
    try:
        seat.launched()
        return True
    except ShipError:
        return False


def _readable_up(seat: Seat, panes: dict[str, Pane | None] | None = None) -> bool:
    """Up by its launch record; a record refused is not up here, and the seat's own line names the refusal."""
    try:
        if panes is None:
            return seat.is_up
        pane = panes[seat.name] = seat.pane()
        return pane is not None and not pane.dead
    except ShipError:
        return False
    except (TmuxError, OSError):
        if panes is None:
            raise
        return False  # the layout's pane-exit reading can still use a recorded death


def limit_state(ship: Ship, selected: list[Seat | UnresolvedSeat], *, show_moves=True, panes=None):
    """Up seats at a limit with no eligible destination in the recorded evidence."""
    from . import program_holds

    up = [seat for seat in selected if not isinstance(seat, UnresolvedSeat) and _readable_up(seat, panes)]
    if not up:
        return [], [], []
    try:
        book = ledger.Ledger.reading(ship.runtime / "ledger.sqlite")
        if book is None:
            return [], [], []
        with book:
            held, moves = [], []
            for seat in up:
                if getattr(seat, 'withdrawn_pool', None) is not None:
                    continue  # its declared-source hold is reported independently of any wall
                try:
                    dialog = quota.live_limit(seat)
                    reasons = quota.current_walls(seat, book) if show_moves else None
                    if dialog and show_moves:
                        reasons.insert(0, f'{seat.pool.name} {dialog.quota} · reset unknown')
                    if not dialog and not (quota.current_walled(seat, book) if reasons is None else reasons):
                        continue
                except ShipError:
                    continue  # a seat whose own record is refused: its own line names it
                program = program_holds.policy(seat)
                hold, source = program.hold, program.source
                chosen, waits = quota.destination(
                    book, seat, lambda pool: quota.cached_open(ship, book, pool, seat), program=program)
                if chosen is None and hold.state == 'active' and source is not None:
                    held.append(program_holds.wall_label(seat.name, hold, source))
                elif chosen is None:
                    label = seat.name
                    parts = []
                    if seat.harness.model_scoped_quota:
                        scoped = reasons if reasons is not None else quota.current_walls(seat, book)
                        parts += dict.fromkeys(held_scope(r, seat.pool.name) for r in scoped)
                    if waits is not None:
                        parts.append(waits)  # law: nothing-waits-silently -- why its named key is not taken
                    if parts:
                        label += " (" + "; ".join(parts) + ")"
                    held.append(label)
                if show_moves and hold.state == 'active':
                    if message := (program.blocked(seat.name, None)
                                   or program_holds.preview(seat.name, hold, source, chosen)):
                        moves.append(message)
                if show_moves and (dialog or len(seat.spec.pools) > 1):
                    decision, observed = move_hold.wall_reading(seat)
                    if dialog:
                        destination = f'next eligible pool {chosen}' if chosen else 'no eligible destination'
                        detail = f' · {decision}' if decision else ''
                        moves.append(f'{seat.name} at limit ({reasons[0]}) · {destination}{detail}')
                        continue
                    if decision and observed:
                        cap = '; '.join(dict.fromkeys(reason.split(' · ', 1)[0] for reason in reasons))
                        moves.append(f'{seat.name} at limit ({cap}) · {decision}')
                    elif decision:
                        moves.append(f'{seat.name}: {decision}')
        return held, [], moves  # law: nothing-waits-silently -- show what the service established at its wall
    except (OSError, sqlite3.Error):
        return [], ["held seats unknown; ledger unreadable"], []


class _HeldStore:
    """No messages, once a link hold has already stopped the real listing."""

    held = True  # its readers may say so, rather than read its refusals as their own data unreadable

    def __init__(self, store):
        self.dir = store.dir

    def all(self):
        return []

    def for_seat(self, seat):
        return []

    def open_for(self, seat):
        return []

    def replies(self, message):
        return []

    def is_open(self, message):
        return False

    def claimed(self, seat, before):
        return None

    def get(self, ref):
        raise ShipError(f'no message {ref!r} in {self.dir}')

    def closing(self, message):
        return message

    def closing_report(self, order):
        return None


class _SourceInventory(threading.local):
    """The witness and its data_version cache belong to one thread for one job."""

    def __init__(self):
        self.active = False
        self.identity = self.witness = self.saved = None

    @contextmanager
    def job(self):
        """Nested collections borrow the outer job's witness. Only its opener closes it."""
        if self.active:
            yield
            return
        self.active = True
        try:
            yield
        finally:
            self.active = False
            self.close()

    def close(self):
        if self.witness is not None:
            self.witness.close()
        self.identity = self.witness = self.saved = None

    def version(self):
        # Finish the statement here. No cursor or read transaction survives the probe.
        rows = self.witness.execute('PRAGMA data_version').fetchall()
        if len(rows) != 1 or len(rows[0]) != 1 or type(rows[0][0]) is not int:
            raise sqlite3.OperationalError('ledger revision unavailable')
        return rows[0][0]

    def read(self, book, opened, declared):
        # The first stat preceded the ordinary book's open. Check again on both
        # sides of the witness open so a replacement cannot join two ledgers.
        path = book.path.absolute()
        if not os.path.samestat(opened, path.stat()):
            return None
        identity = path, opened.st_dev, opened.st_ino
        if self.identity != identity:
            self.close()
            self.witness = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, isolation_level=None)
            self.identity = identity
        revision = self.version()
        if not os.path.samestat(opened, path.stat()):
            return None
        now = monotonic()
        if declared is not None and self.saved is not None:
            previous, started, counts, seats = self.saved
            if previous == revision and 0 <= now - started < 600 and seats.unchanged(declared):
                return counts
        self.saved = None
        seats = ledger.SourceSeats(path.parent, declared)
        counts = book.source_counts(seats)
        if seats.declared is not None and not seats.unchanged(declared):
            return None
        if self.version() != revision or not os.path.samestat(opened, path.stat()):
            return None
        if seats.declared is None:
            return counts  # A stable ordinary inventory, with no retirement inference or reuse.
        if not counts.unreadable and None not in seats.folders.values():
            self.saved = revision, now, counts, seats
        return counts


class HeldReadings(dict):
    """The service's native record readings, kept across its status collections (held_readings).

    Each entry is reading_scope's own: a reading, its record's fingerprint (presence, inode, size, mtime, device and
    change time of the record and its write-ahead log) and the time it was read. reading_scope.read reuses one only
    while that fingerprint is unchanged and the record was older than its timestamp tick, so a changed or replaced
    record is always read again. Bounded: after each collection only the readings that collection used remain.
    Held by the service alone, here and not in a reader's module, so no reader stamp moves."""

    def __init__(self):
        super().__init__()
        self.used = set()
        # Separate from per-record pruning, including on metadata-only passes.
        self.inventory = _SourceInventory()

    def __setitem__(self, key, value):
        self.used.add(key)
        status_work.memo_put(key, value)  # counted in a status job alone: a hit puts back the very entry it popped
        super().__setitem__(key, value)

    def pop(self, key, *default):
        value = super().pop(key, *default)
        status_work.memo_popped(key, value)  # reading_scope.read pops once per logical read
        return value


@contextmanager
def held_readings(memo: HeldReadings):
    """One status collection whose native readings come from, and go back to, the service's memo."""
    from .harness import reading_scope
    memo.used = set()
    token = reading_scope._READING.set(memo)
    try:
        # A direct collection is a complete job unless a longer owner surrounds it.
        with memo.inventory.job():
            yield memo
    finally:
        reading_scope._READING.reset(token)
        dropped = [key for key in memo if key not in memo.used]
        for key in dropped:
            del memo[key]
        status_work.add('memo_dropped', len(dropped))


def _imports_hold(runtime) -> str | None:
    """A link at imports/, named, or None when that directory is absent or real."""
    import os
    try:
        descriptor = post_dir.open_directory(runtime / 'post' / 'imports', create=False)
    except FileNotFoundError:
        return None
    except ShipError as error:
        text = str(error)
        return text if text.startswith(post_dir.LINK_HELD) else None
    except OSError:
        return None
    os.close(descriptor)
    return None


def _post_listing(ship, store):
    """The store listing, and every error that stopped it, plus a link at imports/."""
    holds = []
    try:
        store.all()
    except (ShipError, OSError) as error:
        holds.append(str(error))
        store = _HeldStore(store)
    extra = _imports_hold(ship.runtime)
    if extra and extra not in holds:
        holds.append(extra)
    from . import pane_obstruction
    for line in pane_obstruction.held_links(ship.runtime):
        if line not in holds:
            holds.append(line)
    return store, holds


@post.reading_pass()
@reading_scope.reading_pass()
@admission_keys.proof_pass()
def facts(ship: Ship, tmux: Tmux, walls: list[str] | None = None, login: list[tuple[str, str]] | None = None,
          *, store=None, attempts=None, request_rows: list[dict] | None = None, check_reading=None,
          post_held=None, keep: list | None = None, alerts_only=False) -> Facts:
    """Everything the status line says; cheap enough for tmux to ask every few seconds. ``keep``, a list, receives
    the collection a post refresh reuses (refresh_post)."""
    facts, collection = collect(ship, tmux, walls, login, store=store, attempts=attempts, request_rows=request_rows,
                                check_reading=check_reading, post_held=post_held, alerts_only=alerts_only)
    if keep is not None:
        keep.append(collection)
    return facts


# A seat's reading is a fixed sequence of steps. Each is the post's (it reads only what the post's traffic changes:
# the store, the attempts, the pending journals, the seat's watch) or the slow part's (records, screens, launches,
# sign-ins, compactions). Each step records what it appends, in order; a step that raises ends the seat's reading
# there, said for that seat alone. A full collection runs every step. A post refresh reruns only the post steps,
# and the door step of a seat whose own pending or drop folder changed, over the slow steps kept from the last full
# collection, then replays every seat's appends in step order: the facts are those a full collection would give.
POST, SLOW, DOOR = 'post', 'slow', 'door'
_HUMAN_STEPS = (('pending', POST), ('unresolved', SLOW), ('ending', SLOW), ('launch', SLOW),
                ('admission', SLOW), ('auth', SLOW), ('obstruction', POST), ('compaction', SLOW), ('route', SLOW),
                ('human-held', SLOW), ('human-wake', SLOW), ('stalled', POST), ('unarmed', POST),
                ('desk-recovery', POST), ('overdue', POST), ('fresh-refused', POST), ('stall-restart', SLOW))
_CREW_STEPS = (('pending', POST), ('unresolved', SLOW), ('ending', SLOW), ('launch', SLOW), ('admission', SLOW),
               ('auth', SLOW), ('obstruction', POST), ('compaction', SLOW), ('route', SLOW), ('queue', SLOW),
               ('door', DOOR), ('detached', POST), ('stall-restart', SLOW))
_SEAT_LISTS = ('waiting', 'needs_human', 'unarmed', 'stalled_turns', 'pending', 'routes', 'unknown', 'queue_unknown',
               'queue_diagnostics', 'compactions', 'turn_errors', 'output_limits', 'sign_in_failures', 'ending',
               'pane_obstructions', 'seat_holds', 'delivery_holds', 'release_limitations', 'overdue_waits')


@dataclass
class _Step:
    ops: list  # (list, value, how): how is 'append', 'extend' or 'once' (append if absent)
    stop: bool = False  # the seat's reading ends after this step: it raised, or the seat is unresolved


@dataclass
class Collection:
    """What a full collection keeps for the post refreshes that follow it, until the next full collection."""
    ship: Ship
    tmux: Tmux
    selected: list
    readable: list
    steps: dict  # seat name -> list of _Step, as many as ran
    contexts: dict  # seat name -> values later steps read (authentication, launched, pending)
    prefix: dict  # list name -> what comes before the seats' appends
    suffix: dict  # list name -> what comes after them
    slow: dict  # every other Facts field from the slow part, as collected
    request_rows: list | None = None
    pending_work: bool = False

    def copy_for_post(self):
        """Keep the resolved seats but isolate the state a post refresh updates."""
        return replace(self, steps={name: list(ran) for name, ran in self.steps.items()},
                       contexts={name: dict(ctx) for name, ctx in self.contexts.items()})


def _held_line(name: str, error: Exception) -> str:
    text = str(error)[:200]
    return text if text.startswith(f"{name}:") else f"{name}: held for this seat alone: {type(error).__name__}: {text}"


def _steps_of(seat):
    return _HUMAN_STEPS if getattr(getattr(seat, 'session', None), 'human', False) else _CREW_STEPS


def _provider_wait_alert(seat, reading, ops):
    if getattr(reading, 'provider_wait', None) is None:
        return
    from . import alarms

    if alarms.aged(seat.ship.runtime, seat.name, 'provider-wait', list(reading.provider_wait), STALL_SECONDS):
        ops.append(('needs_human', seat.name, 'once'))
        ops.append(('seat_holds', f'{seat.name}: {PROVIDER_WAIT_ALARM}', 'append'))


def _run_step(step: str, seat, ctx: dict, store, attempts, latest, *, admission_resolved=None) -> _Step:
    ops, name = [], seat.name
    try:
        if step == 'pending':
            ctx['pending'] = pending = attempts.undelivered(store, name, results=latest)
            ops.append(('waiting', pending, 'extend'))
            # In the same reading that leaves held posts out of waiting: they are never shown nowhere.
            runtime = getattr(getattr(seat, 'ship', None), 'runtime', None)
            if pending and runtime is not None:
                from . import alarms, door_wait

                session = (seat.ship.session_of(seat.spec) if isinstance(seat, UnresolvedSeat)
                           else getattr(seat, 'session', None))
                if getattr(session, 'human', None) is False:
                    try:
                        if alarms.aged(runtime, name, door_wait.CHANNEL, door_wait.KEY, door_wait.BOUND):
                            ops.append(('overdue_waits', (min(message.at for message in pending), name), 'append'))
                    except alarms.JournalError:
                        ops.append(('seat_holds', f'{name}: door wait alarm unreadable', 'append'))
            if runtime is not None and (words := delivery_hold.line(runtime, store, name, now=post.now())):
                ops.append(('delivery_holds', words, 'append'))  # law: nothing-waits-silently
            if pending and getattr(getattr(seat, 'spec', None), 'role', None) == 'hand':
                from . import hand_door, render_lend
                if runtime is not None and render_lend.held(runtime, name):
                    return _Step(ops)  # counted together by render_lend.status
                for message in pending:  # a hand's one order at a time: what its door holds is named
                    if held := hand_door.held(seat, store, attempts, message):
                        ops.append(('pending', f"{name}: {message.short} {held}", 'append'))  # law: nothing-waits-silently
        elif step == 'unresolved':
            if isinstance(seat, UnresolvedSeat):
                if not isinstance(seat.error, SelectionChanging):
                    ops.append(('needs_human', name, 'append'))
                ops.append(('unknown', str(seat.error).partition(';')[0], 'append'))
                return _Step(ops, stop=True)
        elif step == 'ending':
            if (refused := getattr(seat, "relaunch_refused", None)) and (words := refused()):
                ops.append(('ending', words, 'append'))  # law: nothing-waits-silently
        elif step == 'launch':
            ctx['launched'] = launched = seat.launched()
            if (startup_hold := getattr(seat, 'local_endpoint_hold', None)) and (words := startup_hold()):
                ops.append(('seat_holds', words, 'append'))  # law: nothing-waits-silently
            if (resume_hold := getattr(seat, 'route_resume_hold', None)) and (words := resume_hold()):
                ops.append(('seat_holds', words, 'append'))  # law: nothing-waits-silently
                ops.append(('needs_human', name, 'once'))
            if hold := getattr(seat, 'pool_move_hold', None):
                ops.append(('seat_holds', hold, 'append'))  # law: nothing-waits-silently
            elif refused_pool := launch_pool_refusal(seat, launched):
                ops.append(('seat_holds', refused_pool, 'append'))  # law: nothing-waits-silently
        elif step == 'admission':
            # Nonblocking gates of the admission this launch proved. They are release limitations, not seats held
            # and not a person needed. A version match alone names nothing. One collection reads the admission once.
            from .harness.claude_default_eligibility import decision_for_launch, named_holds
            decision = decision_for_launch(getattr(seat, 'ship', None), ctx.get('launched'),
                                           resolved=admission_resolved, seat_name=name)
            if decision is not None:
                for hold in named_holds(decision):
                    ops.append(('release_limitations', f'{name}: {hold}', 'append'))
            from .harness.claude_trial_proof import visible_hold
            if line := visible_hold(seat, ctx.get('launched'), decision):
                ops.append(('release_limitations', f'{name}: {line}', 'append'))
        elif step == 'auth':
            from .auth_failure import status as authentication_status, waiting as authentication_waiting
            from .turn_failure import error_hold
            from . import signed_out
            ctx['authentication'] = authentication = authentication_status(seat)
            if reason := authentication:
                ops.append(('sign_in_failures', f"{name}: {reason}", 'append'))  # law: nothing-waits-silently
                if not authentication_waiting(reason):
                    ops.append(('needs_human', name, 'append'))
            if held := signed_out.line(seat):  # signed out and held, or a subscription it passes over signed out
                ops.append(('needs_human', name, 'once'))
                ops.append(('seat_holds', held, 'append'))  # law: nothing-waits-silently
            if getattr(seat.session, 'human', False) and (hold := error_hold(seat)):
                ops.append(('needs_human', name, 'once'))
                ops.append(('seat_holds', f'{name}: {hold}', 'append'))
        elif step == 'obstruction':
            from .turn_failure import obstruction as failure_obstruction
            if not ctx.get('authentication') and (reason := failure_obstruction(seat, store)):
                ops.append(('turn_errors', f"{name}: {reason}", 'append'))  # law: nothing-waits-silently
                ops.append(('needs_human', name, 'append'))
            from .output_limit import line as output_limit_line
            if stopped := output_limit_line(seat, store):
                ops.append(('output_limits', stopped, 'append'))  # law: nothing-waits-silently
        elif step == 'compaction':
            from .compaction import status as compaction_status
            if detail := compaction_status(seat, alerts_only=True, summary=True):
                ops.append(('compactions', f"{name}: {detail}", 'append'))
        elif step == 'route':
            launched = ctx.get('launched')
            if launched is not None and launched.pool in seat.spec.pools[1:]:
                ops.append(('routes', f"{name} on {seat.harness.name}/{launched.pool}", 'append'))
        elif step == 'human-held':
            if reason := recovery.held(seat):
                ops.append(('needs_human', name, 'once'))
                ops.append(('pending', f"{name}: {reason}", 'append'))
        elif step == 'human-wake':
            from . import human_wake
            reason = human_wake.status(seat)
            intervene = human_wake.action_required(seat, reason)
            ctx['wake_held'] = human_wake.held(seat, reason)  # kept with the slow reading (human_wake.held)
            if intervene:
                ops.append(('needs_human', name, 'once'))
                ops.append(('pending', f"{name}: {reason}", 'append'))
            elif reason in human_wake.RECORD_HOLDS:  # a waiting wake its record holds: named on every line
                ops.append(('seat_holds', f"{name}: {reason}", 'append'))  # law: nothing-waits-silently
        elif step == 'stalled':
            from . import stalled_turn
            if words := stalled_turn.line(seat):  # the kept fact and the watch alone, never the record
                ops.append(('stalled_turns', words, 'append'))  # law: nothing-waits-silently
            elif asked := stalled_turn.asking_status(seat):  # waiting on its person's answer: never a stall
                if asked[1]:  # the question confirmed on the screen, or the screen unread: the record's wait stands
                    ops.append(('needs_human', name, 'once'))
                ops.append(('pending', asked[0], 'append'))  # law: nothing-waits-silently
            if provider_wait_reader(getattr(getattr(seat, 'harness', None), 'name', None)):
                _provider_wait_alert(seat, Door(seat).human_obstruction()[0], ops)
        elif step == 'desk-recovery':
            from . import desk_hearing
            if desk_hearing.is_desk(seat) and (words := desk_hearing.status_words(seat)):
                ops.append(('pending', words, 'append'))  # law: nothing-waits-silently
        elif step == 'stall-restart':
            from . import stalled_restart
            # A seat with no trusted folder keeps no stall act (a lightweight reading's seat); a real one's unreadable
            # record is still told (status_words).
            if getattr(seat, 'trusted', None) is not None and (words := stalled_restart.status_words(seat)):
                ops.append(('pending', words, 'append'))  # law: nothing-waits-silently
        elif step == 'unarmed':
            from . import inbox_watch
            watch = post.watch_reading(seat.ship.runtime, name)
            conflict = inbox_watch.conflict(seat)  # the kept fact alone, never the record
            if conflict == inbox_watch.RIVALS or conflict and ctx.get('pending') and watch.armed is False:
                # Named at once, in fixed words; never 'no watch armed' (law: nothing-waits-silently).
                ops.append(('seat_holds', f'{name}: {conflict}', 'append'))
            elif ctx.get('pending') and watch.armed is False:
                ops.append(('unarmed', name, 'append'))
        elif step == 'fresh-refused':
            from . import refused_fresh
            ctx['fresh_refused'] = refused_fresh.words(seat)  # shown only while this seat cannot hear (_facts)
        elif step == 'overdue':
            from . import overdue_mail
            # The standing hour alarm, its unreadable journal or an unknown time: the waiting messages read above.
            if words := overdue_mail.status(seat, store, attempts):
                ops.append(('pending', words, 'append'))  # law: nothing-waits-silently
        elif step == 'queue':
            # Human alarms use owned metadata only; never read their conversation here.
            if seat.harness.reads_queue_error and (record := seat.record()) is not None:
                try:
                    from . import record_follow
                    state = record_follow.state(seat, record)
                except OSError:
                    pass  # ordinary unreadable-record reporting remains independent
                else:
                    holds = queue_display.holds(getattr(state, 'queue_holds', ()))
                    if reason := queue_display.reason(state.queue_error, holds):
                        ops.append(('queue_unknown', f"{name}: queue unknown: {reason}", 'append'))
                    if held := getattr(state, 'error_hold', None):
                        # An unmeasured provider error form holds the seat by name: a human decides it.
                        ops.append(('needs_human', name, 'once'))
                        ops.append(('seat_holds', f"{name}: {held}", 'append'))  # law: nothing-waits-silently
                    if holds:
                        ops.append(('queue_diagnostics', dict(seat=name, holds=holds), 'append'))
                    if unrecorded := getattr(state, 'unrecorded_hold', None):
                        ops.append(('seat_holds', f"{name}: {unrecorded}", 'append'))  # law: nothing-waits-silently
        elif step == 'door':
            from .auth_failure import waiting as authentication_waiting
            door, obstruction = Door(seat).human_obstruction()
            _provider_wait_alert(seat, door, ops)
            if diagnostic := getattr(door, "diagnostic", ""):
                ops.append(('pane_obstructions', f"{name}: {diagnostic}", 'append'))
            if obstruction and not authentication_waiting(ctx.get('authentication')):
                ops.append(('needs_human', name, 'once'))
                if door.named_hold:
                    ops.append(('seat_holds', f"{name}: {obstruction}", 'append'))  # law: nothing-waits-silently
            if door.waiting or "pending" in door.reason or "; qd submit " in door.reason:
                ops.append(('pending', f"{name}: {door.reason}", 'append'))
        elif step == 'detached':
            for reason in pending_delivery.detached(seat):
                ops.append(('needs_human', name, 'once'))
                ops.append(('pending', f"{name}: {reason}", 'append'))
    except Exception as error:  # law: nothing-waits-silently
        ops.append(('seat_holds', _held_line(name, error), 'append'))
        return _Step(ops, stop=True)
    return _Step(ops)


def _replay(reading: Collection) -> dict:
    lists = {name: list(reading.prefix.get(name, [])) for name in _SEAT_LISTS}
    for seat in reading.selected:
        for step in reading.steps.get(seat.name, []):
            for target, value, how in step.ops:
                if how == 'extend':
                    lists[target] += value
                elif how == 'once' or target == 'needs_human':
                    if value not in lists[target]:
                        lists[target].append(value)
                else:
                    lists[target].append(value)
            if step.stop:
                break
    for name, values in reading.suffix.items():
        lists[name] += values
    return lists


@resting_failover.reading_pass()
def _post_fields(ship, store, attempts, post_held, records, latest, waiting, reading: Collection) -> dict:
    """Post-dependent facts, beside the seats' replayed appends."""
    from . import group_post, relaunch_intent, structure_outcome, fleet_post
    from . import seat_exit, watch_absorption
    now = post.now()
    oldest = min(waiting, key=lambda message: message.at, default=None)
    queued = [a for a in records if a.result == "queued" and latest.get(a.message) == 'queued']
    state = reported_service(ship)
    resolved = {seat.name: seat for seat in reading.selected if not isinstance(seat, UnresolvedSeat)}
    fleet_reports = []
    from . import render_lend
    detail, alerts = render_lend.status(ship, waiting, now.timestamp())
    post_waits = fleet_post.status(ship, store, reports=fleet_reports)
    return dict(
        service=state,
        accounting=accounting_reading(ship.runtime, state),  # said by the service's state, read with it
        post_waits=post_waits + post.filing_waits(ship.runtime) + post.drop_waits(ship.runtime),
        fleet_reports=fleet_reports,
        render_details=detail, render_alerts=alerts,
        waiting=len(waiting),
        oldest=int((now - oldest.at).total_seconds() // 60) if oldest else 0,
        oldest_waiting_seat=oldest.to if oldest else None,
        blind=sum(result == 'blind' for result in latest.values()),
        watch_absorptions=watch_absorption.alerts(resolved, store, records),
        unattended_orders=seat_exit.headlines(resolved.values(), store),
        unsettled=_unsettled(store, latest),
        queued=len(queued),
        oldest_queued=int(max(((now - a.when).total_seconds() for a in queued), default=0) // 60),
        relaunches=relaunch_intent.status(ship, resolved) + resting_failover.status(ship, resolved),
        post_held=list(post_held),
        group_held=group_post.holds(ship.runtime),
        drop_held=post.drop_alarms(ship.runtime, seats={seat.name for seat in reading.selected}),
        structure_waiting=structure_outcome.waits(ship, reading.readable),
    )


def _unsettled(store, latest) -> int:
    """Messages whose latest attempt left them unsettled after an error and which have not reached their addressee,
    read for every kind as the waiting count (Attempts.undelivered) reads that: not read whole by the seat, not a
    screen's spent instruction, not a settled notice. An order since reported on, or a question since answered, no
    longer counts; an acknowledgment is never delivered, so never counts. One that cannot be read stays counted."""
    from .pr_screen import spent_instructions
    count, reached = 0, {}

    def reached_by(seat):
        if seat not in reached:
            try:
                reached[seat] = (store.read_ids(seat) | spent_instructions(store.dir.parent.parent, seat, store)
                                 | frozenset(store.settled_notices(seat)))
            except (ShipError, OSError, ValueError):
                reached[seat] = frozenset()  # what cannot be read proves nothing reached it: still counted
        return reached[seat]

    for identifier, result in latest.items():
        if result not in post.UNSETTLED:
            continue
        try:
            message = store.get(identifier)
        except ShipError:
            count += 1
            continue
        if message.kind == 'ack' or message.obligation and not store.is_open(message):
            continue
        count += message.id not in reached_by(message.to)
    return count


def _post_reading(ship, store, attempts, post_held):
    store = post.Store(ship.runtime) if store is None else store
    if post_held is None:
        if isinstance(store, post.Store):
            store, post_held = _post_listing(ship, store)
        else:
            post_held = []
    attempts = post.Attempts(ship.runtime) if attempts is None else attempts
    records = attempts.all()
    return store, attempts, post_held, records, attempts.latest(attempts=records)


def _facts(reading: Collection, lists: dict, fields: dict, *, reused=False, current=None) -> Facts:
    from . import operational_notices, shutdown

    values = dict(reading.slow)
    values.update(fields)
    # A post-only refresh keeps an earlier ship. Load today's declaration
    # only if there is a committed loss to classify.
    ship, declared = reading_ship(reading.ship)
    if reused and declared is not None:
        declared = ledger.RELOAD_SEATS if current is None or reading_ship(current)[1] is not None else None
    values['source_loss'] = _source_loss(ship.runtime, declared)
    values['operational_notices'] = operational_notices.readings(reading.ship.runtime)
    from . import grading_panel
    values['grading_panel'] = grading_panel.alerts(reading.ship.runtime, post.now().timestamp())
    from . import tended_access
    values['tended_relations'] = tended_access.relation_alerts(ship)
    if values['service'] in ('down', 'at rest'):
        values['startup_delivery'] = shutdown.startup_diagnosis(reading.ship.runtime)
    for name in _SEAT_LISTS:
        if name == 'overdue_waits':
            values[name] = tuple(seat for _, seat in sorted(lists[name]))
        elif name != 'waiting':
            values[name] = lists[name]
    # Both full and post-only readings replay unarmed only for human seats with undelivered mail.
    # Rejoin the current count here so a rearm or the last delivery clears this alarm immediately.
    holds = {name: len(reading.contexts[name]['pending']) for name in lists['unarmed']
             if reading.contexts[name].get('wake_held')}  # law: nothing-waits-silently
    values['wake_holds'] = holds
    # From the same waiting messages as the count, by their own posted times. Missing when any cannot say.
    from .headlines import waiting_since
    now = post.now()
    values['wake_since'] = {name: since for name in holds
                            if (since := waiting_since((m.at for m in reading.contexts[name]['pending']), now))}
    values['fresh_refusals'] = [reading.contexts[name]['fresh_refused'] for name in holds
                                if reading.contexts[name].get('fresh_refused')]
    if holds:
        values['needs_human'] = list(dict.fromkeys((*holds, *values['needs_human'])))
    reading.pending_work = any(values.get(key) for key in (
        'queued', 'unsettled', 'pending', 'request_waits', 'delivery_holds', 'unknown'))
    return Facts(**values)


def _launch_journal_bounds(ship: Ship) -> list[str]:
    """One active warning per declared seat, rebuilt on each collection even for seats that are down."""
    from .launch_teardown import JOURNAL_BOUND

    warnings = []
    for name in sorted(ship.seats):
        try:
            info = trusted_files.path(ship.runtime, name, trusted_files.LAUNCHES).lstat()
        except OSError:
            continue  # no measured size for this seat
        if stat.S_ISREG(info.st_mode) and 5 * info.st_size > 3 * JOURNAL_BOUND:
            warnings.append(f'{name} launch journal {info.st_size} B (over 60% of 1 MiB)')
    return warnings


def _record_bounds(ship, seats):
    return _record_reading(ship, seats)[0]


def _growth_gate(seats, observation, now=None):
    """(alerts, information): below its first bound a record asks for a fresh start only on the service's own
    current forecast (record_growth). At or past its bound, or with an exhausted read, its alerts are as they were."""
    import time
    from . import human_wake, record_growth
    from .harness import record_file

    alerts, information, now = [], [], int(time.time()) if now is None else now
    for seat in seats:
        try:
            human = seat.session.human
        except (AttributeError, KeyError, ValueError):
            human = getattr(getattr(seat, 'spec', None), 'human_session', False)
        try:
            if human:
                record = human_wake.owned_record(seat)
            elif callable(getattr(seat, 'lookup_record', None)):
                record = seat.lookup_record()
            else:
                continue
            pressure = None if record is None else record_file.pressure(seat, record, observation)
        except (OSError, ValueError):
            continue  # the seat's own reading says why its record cannot be named
        if pressure is None:
            continue
        if pressure.exhausted is not None or pressure.size >= pressure.first_bound:
            alerts += record_file.alarms([seat], owned=human_wake.owned_record, observation=observation)
            continue
        try:
            forecast, unreadable = record_growth.current(seat, record, pressure, now), False
        except (OSError, ValueError, TypeError, KeyError, AttributeError, ShipError):
            forecast, unreadable = None, True  # an unreadable journal says so; it never takes status down
        alert, line = record_growth.status_line(seat.name, pressure, forecast, unreadable)
        if line is not None:
            (alerts if alert else information).append(line)
    return alerts, information


def _record_reading(ship, seats):
    from . import human_wake

    ordinary, lines = [], []
    for seat in seats:
        alarm = getattr(getattr(seat, 'harness', None), 'stream_alarm', None)
        if alarm:
            try:
                path = human_wake.owned_record(seat) if seat.session.human else seat.lookup_record()
                if path and (line := alarm(seat.name, path)):
                    lines.append(line)
                    continue
            except (AttributeError, KeyError, OSError, ValueError):
                pass  # fall back to the ordinary metadata warning
        ordinary.append(seat)
    try:
        if (book := ledger.Ledger.reading(ship.runtime / 'ledger.sqlite')) is not None:
            with book:
                alerts, information = _growth_gate(ordinary, book.projection_usage)
                return lines + alerts, information
    except (OSError, sqlite3.Error):
        pass  # estimate with the dense shape when no scalar observation can be read
    alerts, information = _growth_gate(ordinary, None)
    return lines + alerts, information


def _pane_exits(reading: Collection, panes: dict[str, Pane | None]) -> dict[str, tuple[datetime | None, int | None]]:
    """Use launch and tmux metadata for both layouts, without opening records or screens."""
    from . import pane_death

    known = {}
    for seat in reading.selected:
        launch = reading.contexts[seat.name].get('launched')
        if launch is None or not seat.spec.up:
            continue
        pane = panes.get(seat.name)
        if pane is not None and (pane.id, pane.pid) != (launch.pane, launch.pid):
            continue  # the pane came from a different launch than the one collected
        if pane is not None and not pane.dead:
            continue
        if (seat.retiring() or {}).get('pid') == launch.pid:
            continue  # a planned close left a retirement bound to this launch
        when, status = (pane.died_at, pane.exit_status) if pane is not None else (None, None)
        if when is None or status is None:
            if (saved := pane_death.reading(seat.trusted, launch)) is not None:
                seen_at, seen_status = saved
                when = when if when is not None else seen_at
                status = status if status is not None else seen_status
            elif pane is None:
                if (seen := _unplanned_exit(seat, launch)) is None:
                    continue  # missing evidence cannot establish a death
                when, status = seen  # a vanished window: the seat's own observation of this exact launch's loss
        known[seat.name] = (when, status)
    return known


def _unplanned_exit(seat, launch) -> tuple[datetime | None, int | None] | None:
    """Positive evidence of an unplanned loss where the window itself is gone: for a crew seat crew_exit serves,
    seat_exit's recorded observation of this exact launch, not intentional, with nothing planned behind it. Every other
    seat is as before. Anything else, unreadable included, is None: one seat's reading never affects another's."""
    from . import crew_exit, seat_exit
    try:
        if not crew_exit.scope(seat):
            return None
        row = seat_exit._saved(seat)
        if (row is None or row['intentional'] or row['identity'] != seat_exit._identity(launch)
                or seat_exit._planned(seat, launch) is not False):
            return None
        died = datetime.fromisoformat(row['died']) if isinstance(row.get('died'), str) else None
        status = row['status'] if type(row.get('status')) is int else None
        return died, status
    except Exception:
        return None


@post.reading_pass()
@reading_scope.reading_pass()
@admission_keys.proof_pass()
def collect(ship: Ship, tmux: Tmux, walls: list[str] | None = None, login: list[tuple[str, str]] | None = None,
            *, store=None, attempts=None, request_rows: list[dict] | None = None, check_reading=None,
            post_held=None, alerts_only=False) -> tuple[Facts, Collection]:
    """Read operational alerts and retain the view used by a post refresh.

    The line alone has no use for the allowance and usage rows in a whole reading.
    Its independent alert readers still run, including those without a metadata stamp.
    """
    ship, _ = reading_ship(ship)
    store, attempts, post_held, records, latest = _post_reading(ship, store, attempts, post_held)
    selected = seats(ship, tmux, False)
    # Seats whose launch record reads: a refused record holds its seat alone, said by that seat's own line.
    readable = [seat for seat in selected if not isinstance(seat, UnresolvedSeat) and _launch_reads(seat)]
    panes = {}
    held, limit_unknown, move_reasons = limit_state(ship, selected, panes=panes)
    reading = Collection(ship, tmux, selected, readable, {}, {}, prefix=dict(pending=list(limit_unknown),
                      seat_holds=service_holds(ship.runtime)), suffix={}, slow={}, request_rows=request_rows)
    status_work.add('collections')
    status_work.add('seats_selected', len(selected))
    status_work.add('seats_readable', len(readable))
    # The admission file is immutable for this collection. The map dies with it: a later pass reads again.
    admission_resolved = {}
    for seat in selected:
        ctx, ran = {}, []
        for step, _ in _steps_of(seat):
            ran.append(result := _run_step(step, seat, ctx, store, attempts, latest,
                                           admission_resolved=admission_resolved))
            status_work.add('steps_run')
            if result.stop:
                status_work.add('steps_stopped')
                break
        reading.steps[seat.name], reading.contexts[seat.name] = ran, ctx
    reading.suffix['pending'] = [f"request claimed: {path.name}; inspect requests/ before retrying"
                                 for path in sorted((ship.runtime / "requests").glob("*.claimed"))]
    now = post.now()
    from . import brief_change, compaction_alert, jail_end, ledger_recovery, local_engines, model_mismatch, pr_screen, stop_barrier, write_bound
    from . import program_holds, program_rollout, raise_notice
    from .harness import claude_release
    outcomes, outcome_errors = check_reading if check_reading is not None else check_outcome.collect(ship.runtime)
    seat_programs = {}
    for seat in selected:
        if not isinstance(seat, UnresolvedSeat):
            with _one_seat(seat.name, reading.prefix['seat_holds']):
                program = getattr(seat.spec, 'harness', None)
                if not isinstance(program, str) or not program:
                    raise ValueError(f'{seat.name}: release program reading unavailable')
                seat_programs[seat.name] = program
    release_holds, release_notices = {}, []
    release_failures = program_rollout.status(ship, seat_holds=release_holds, details=release_notices,
                                             seat_programs=seat_programs,
                                             seats=[seat for seat in readable if seat.name in seat_programs],
                                             store=store, attempts=attempts)
    if release_holds:
        reading.prefix['needs_human'] = list(release_holds)  # law: nothing-waits-silently
        reading.prefix['seat_holds'].extend(f'{name}: {reason}' for name, reason in release_holds.items())
    if getattr(ship, "release_sources", ()) or getattr(ship, 'release_qualification', None):
        from .harness.release_sources import adapters

        for source in adapters():
            failures, notices = source.status(ship)
            release_failures.extend(failures)
            release_notices.extend(notices)
        from . import retry_caller  # a reviewed act whose outcome was not recorded (law: nothing-waits-silently)
        from .harness.release_sources import PUBLICATION_PROGRAMS, RETRY_PROGRAMS
        unrecorded_acts = [*(retry_caller.unrecorded(ship, program) for program in PUBLICATION_PROGRAMS),
                           *(retry_caller.unrecorded(ship, program, journal=retry_caller.JOURNAL)
                             for program in RETRY_PROGRAMS)]
        release_failures.extend(dict.fromkeys(alert for alerts in unrecorded_acts for alert in alerts))  # each once
    release_wait = claude_release.waiting(ship)
    from . import usage_forecast
    lists = _replay(reading)
    fields = _post_fields(ship, store, attempts, post_held, records, latest, lists['waiting'], reading)
    forecasts = [forecast for forecast in usage_forecast.readings(ship, now, wall_state=True) if forecast.warning]
    reading.slow = dict(
        pane_exits=_pane_exits(reading, panes),
        pool_forecasts=[forecast.describe() for forecast in forecasts],
        pool_forecast_headlines=[forecast.headline() for forecast in forecasts if not forecast.at_wall],
        manual_fresh=compaction_alert.unrouted(ship, readable),
        server_recovery=server_recovery.status(ship.runtime) + stop_barrier.status(ship.runtime),
        write_bounds=write_bound.status(ship),
        local_engines=local_engines.status(ship),
        jail_sweeps=jail_end.status(ship),
        record_bounds=(bounds := _record_reading(ship, readable))[0] + _launch_journal_bounds(ship),
        record_sizes=bounds[1],
        screening=pr_screen.status(ship.runtime),
        brief_git=brief_change.status(ship.runtime),
        model_mismatches=model_mismatch.unrouted(ship, readable, pending_model=request_queue.pending_model),
        held=held,
        program_hold_alerts=[program_holds.unreadable(name) for name in getattr(ship, 'seats', ())
                             if program_holds.read(ship.runtime, name).state == 'damaged'],
        move_holds=move_reasons,
        leftover_seats=leftover_seats(ship),
        refreshes=handoff_refresh.status(ship, lambda name: Seat(ship, ship.seat(name), tmux)),
        override_stops=override_stop.status(ship.runtime, getattr(ship, 'seats', ())),
        credential_recoveries=credential.recovery_words(ship.runtime),
        raises=raise_notice.unseen(ship.runtime, store),
        request_waits=[request_queue.headline(row) for row in
                       (request_queue.pending(ship.runtime) if request_rows is None else request_rows)],
        cutover=(f"tmux: still on the default server {tmux.socket}; qd down, then qd up, moves it"
                 if getattr(tmux, "legacy", False) else ""),
        retirement=post_retirement.reading(ship.runtime),
        ledger_recovery=ledger_recovery.alarms(ship.runtime),
        check_failed=check_outcome.alarms(outcomes),
        check_unknown=check_outcome.unknown_alarms(outcomes) + outcome_errors,
        usage_errors=quota.pacing_alerts(ship, now),
        release_failures=release_failures,
        release_notices=release_notices,
        release_waits=[release_wait] if release_wait else [],
        **({} if alerts_only else dict(walls=walls if walls is not None else ledger_walls(ship),
                                       usage=headline_readings(ship))),
        disks=disks([ship.runtime, ship.workspace, Path(tempfile.gettempdir())]),
        scratch_leases=disposable_lease.alerts(ship.runtime),
        login=login if login is not None else credential.login_needed(ship),
    )
    return _facts(reading, lists, fields), reading


@post.reading_pass()
@reading_scope.reading_pass()
@admission_keys.proof_pass()
def refresh_post(reading: Collection, *, store=None, attempts=None, door_seats=frozenset(), current=None) -> Facts | None:
    """The facts after post traffic alone: the post steps and fields read again, the rest as last collected.

    ``door_seats`` are seats whose own pending or drop folder changed: their door step is read again too. None
    when a seat's last reading stopped at a post step, whose later steps never ran: only a full collection can
    say what they give."""
    ship, _ = reading_ship(reading.ship)
    status_work.add('post_refreshes')
    store, attempts, post_held, records, latest = _post_reading(ship, store, attempts, None)
    for seat in reading.selected:
        ran, ctx = reading.steps.get(seat.name, []), reading.contexts.get(seat.name, {})
        kinds = dict(_steps_of(seat))
        order = [step for step, _ in _steps_of(seat)]
        if ran and ran[-1].stop and kinds[order[len(ran) - 1]] != SLOW:
            status_work.add('post_refreshes_declined')
            return None
        for index, result in enumerate(ran):
            kind = kinds[order[index]]
            if kind == POST or kind == DOOR and seat.name in door_seats:
                ran[index] = _run_step(order[index], seat, ctx, store, attempts, latest)
                status_work.add('post_steps_rerun')
                if ran[index].stop:
                    status_work.add('post_refreshes_declined')
                    return None  # a post step now stops the seat: the steps after it need a full collection
    lists = _replay(reading)
    return _facts(reading, lists, _post_fields(ship, store, attempts, post_held, records, latest, lists['waiting'],
                                               reading), reused=True, current=current)


@contextmanager
def _one_seat(name: str, lines: list[str]):
    """One seat's reading that fails is said for that seat alone; the rest of the line still reads."""
    try:
        yield
    except Exception as error:  # law: nothing-waits-silently
        text = str(error)[:200]
        lines.append(text if text.startswith(f"{name}:") else f"{name}: held for this seat alone: "
                     f"{type(error).__name__}: {text}")


def service_holds(runtime) -> list[str]:
    """The service's steps held for one seat alone (Service.seat_guard), from the file only it writes."""
    try:
        data = json.loads((runtime / SEAT_HOLDS).read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        return [f"seat holds unreadable: {type(error).__name__}"]
    if not isinstance(data, dict):
        return ["seat holds unreadable: not an object"]
    lines = []
    for name, steps in sorted(data.items()):
        if not isinstance(steps, dict):
            continue
        for step, text in sorted(steps.items()):
            detail = str(text)
            # Transition reasons already have a heading with the action and any destination.
            heading, colon, _ = detail.partition(':')
            prefix = '' if colon and heading.endswith(' held') else f'{step} held for this seat alone: '
            lines.append(f'{name}: {prefix}{detail[:160]}')
    return lines


def line(ship: Ship, tmux: Tmux) -> str:
    from .presentation import collected_line, fleet_reading, media_gates
    return collected_line(facts(ship, tmux), None, fleet=fleet_reading(ship), gates=media_gates(ship))
