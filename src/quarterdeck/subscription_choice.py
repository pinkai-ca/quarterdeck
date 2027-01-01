"""Rank declared subscriptions independently of the proof that a seat can move now."""

from dataclasses import dataclass
from functools import cache
from datetime import datetime, timezone

from . import program_holds, quota, signed_out
from .harness import subscription_weeks
from .usage_cache import parse


@dataclass(frozen=True)
class Choice:
    pool: str | None
    reason: str


def program(seat, name):
    return getattr(seat, 'declaration', seat.spec).for_pool(name).harness


def _week(book, seat, name, now):
    scope = quota.model_scope(seat, name, running=name == seat.pool.name, read_only=True, declared_fallback=True)
    rows = (row for row in book.usage.rows(name)
            if quota.window_applies(scope, name, row.group) is True)
    return subscription_weeks.week_end(rows, now)


def ranked(book, seat, names, is_open, *, now=None):
    """Choose within the first eligible program. Only competing weekly subscriptions need comparison.

    Keep the caller's order within other programs, including its existing rotation at a limit.
    Non-subscription routes stay with the caller.
    """
    now = now or datetime.now(timezone.utc)
    is_open = cache(is_open)
    home = program(seat, seat.spec.pools[0])
    members = set(quota.subscriptions(seat)).intersection(names)
    ordered = sorted((name for name in names if name in members), key=lambda n: program(seat, n) != home)
    for name in ordered:
        if not is_open(name):
            continue
        selected = program(seat, name)
        if not subscription_weeks.applies(selected):
            return Choice(name, 'own program has room' if selected == home else 'next program with room')
        eligible = [n for n in seat.spec.pools if n in members and program(seat, n) == selected
                    and (n == name or is_open(n))]
        if len(eligible) == 1:
            return Choice(name, 'only subscription with known room on this program')
        ends = {n: _week(book, seat, n, now) for n in eligible}
        if None in ends.values():
            return Choice(eligible[0], 'week end unknown, using declared order')
        first = min(ends, key=ends.get)
        if list(ends.values()).count(ends[first]) > 1:
            return Choice(first, 'equal week ends, using declared order')
        return Choice(first, 'week ends first at ' + ends[first].astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'))
    return Choice(None, 'no eligible subscription with known room')


def preferred(book, seat, *, current_program=False, within=None, automatic=False, now=None):
    """What the cached readings support. A missing reading is never a destination."""
    now = now or datetime.now(timezone.utc)
    # An explicit fresh start can carry a queued choice. The automatic ranking
    # within it must still observe any hold on changing programs.
    policy = program_holds.policy(seat, now=now, automatic=automatic)
    names = quota.subscriptions(seat)
    source = seat.pool.name
    if source not in names:
        return Choice(None, 'current pool is not a declared subscription')
    excluded = signed_out.remembered(seat, strict=True)
    candidates = [name for name in names if policy.permits(seat, name) and name not in excluded
                  and (within is None or program(seat, name) == within)
                  and (not current_program or program(seat, name) == seat.spec.harness)]
    if book is None:
        return Choice(None, 'usage unavailable')

    def room(name):
        if not quota.cached_open(seat.ship, book, name, seat, running=name == source):
            return False
        scope = quota.model_scope(seat, name, running=name == source, read_only=True, declared_fallback=True)
        return all((read := parse(row.read_at)) is not None and read <= now
                   for row in book.usage.rows(name)
                   if row.blocks and quota.window_applies(scope, name, row.group) is True)

    if not current_program and seat.spec.pool_choices:
        from . import pool_plan
        home = program(seat, seat.spec.pools[0])
        if home != seat.spec.harness:
            move = pool_plan.read(seat).departure
            allowed = bool(move and move['home'] == home and move['away'] == seat.spec.harness
                           and move['reason'] == 'limit')
            if move and move.get('observation') and move['home'] == home and move['away'] == seat.spec.harness:
                source_pool = move['observation']['source']
                allowed = (source_pool in candidates and program(seat, source_pool) == home
                           and signed_out.restored(seat, move['observation']) and room(source_pool))
            if not allowed:
                candidates = [n for n in candidates if program(seat, n) != home]
    return ranked(book, seat, candidates, room, now=now)


def status(seat):
    from .ledger import Ledger
    from .ship import ShipError
    import sqlite3

    if not quota.subscriptions(seat):
        return None
    try:
        book = Ledger.reading(seat.ship.runtime / 'ledger.sqlite')
        if book is None:
            return Choice(None, 'usage unavailable')
        with book:
            answer = preferred(book, seat)
            if getattr(seat.spec, 'role', None) == 'worker':
                from . import move_hold, subscription_break
                if move_hold.wall_reading(seat) == (subscription_break.MISSING.reason, True):
                    return Choice(answer.pool, subscription_break.MISSING.reason)
            return answer
    except (OSError, ValueError, sqlite3.Error, ShipError):
        return Choice(None, 'subscription evidence unreadable')


def weekly_move(book, seat):
    """A voluntary move stays on this program and needs room on both subscriptions."""
    from . import pool_plan

    if (not subscription_weeks.applies(getattr(seat.spec, 'harness', None))
            or seat.pool.name not in quota.subscriptions(seat)
            or pool_plan.read(seat).once or not seat.resumable()
            or not quota.cached_open(seat.ship, book, seat.pool.name, seat, running=True)):
        return None
    choice = preferred(book, seat, current_program=True)
    if choice.pool is not None and choice.pool != seat.pool.name:
        return choice
    return None


@dataclass
class Move:
    """The same launch, record, idle witness and destination up to the last check before retirement."""

    service: object
    seat: object
    choice: Choice
    launch: object
    mode: str = 'weekly'
    handoff: str | None = None
    departure: object = None
    evidence: tuple | None = None
    hold: str | None = None
    crossing_proof: object = None
    refusal: str | None = None
    settled: object = None  # the last admission's machine restart settlement (idle.restart_settled), if it used one

    @property
    def crossing(self):
        return program(self.seat, self.choice.pool) != self.seat.spec.harness

    def _resolved(self, result):
        from . import subscription_break
        if result is subscription_break.MISSING:
            self.hold = result.reason
            result.publish(self.seat)
            return False
        return True

    def destination(self):
        from . import subscription_break
        seat, service = self.seat, self.service
        book = service.ledger
        if self.mode == 'worker':
            result = subscription_break.home(seat, worker=True, book=book)
            return self._resolved(result) and result == (self.choice, self.handoff)
        walled = quota.current_walled(seat, book)
        signed = signed_out.observed(service, seat)
        if self.mode == 'weekly':
            return not walled and not signed and weekly_move(book, seat) == self.choice
        if self.mode == 'signed-out':
            if not signed or walled or not self.departure or signed_out.departure(seat) != self.departure:
                return False
        elif not walled:
            return False
        target, _ = quota.destination(book, seat, lambda n: quota.cached_open(seat.ship, book, n, seat))
        if target != self.choice.pool or target in signed_out.remembered(seat, strict=True):
            return False
        if self.crossing:
            if program(seat, target) == program(seat, seat.spec.pools[0]):
                return False  # return only at an independent fresh start or proved worker break
            if self.mode == 'limit':
                proof = subscription_break.departure(seat, self.launch, previous=self.crossing_proof, service=service)
                if not self._resolved(proof) or not proof:
                    return False
                self.crossing_proof, self.handoff = proof, proof.handoff
                return True
            current = subscription_break.current(seat, expected=self.handoff)
            if not self._resolved(current) or not current:
                return False
            self.handoff = current
        return True

    def ready(self):
        from . import compaction, handoff_refresh, idle, limit_dialog, relaunch_intent
        from .door import Door
        from .harness.base import record_fingerprint

        seat, service = self.seat, self.service
        runtime, name = seat.ship.runtime, seat.name
        if (self.launch is None or seat.launched() != self.launch or seat.pool.name != self.launch.pool
                or not seat.is_up or not self.crossing and not service.resumes_on(seat, self.choice.pool)
                or relaunch_intent.held(seat) or handoff_refresh.lifecycle_hold(seat, acting=self)
                or handoff_refresh.open_caller_request(runtime, name) or compaction.refresh_hold(seat)):
            return False
        if (record := seat.record()) is None:
            return False
        stamp = record_fingerprint(record)
        # A registered watch may disappear from the projected rest reading.
        # A routine switch cannot end a tool, even that watch.
        original = seat.harness.state(record)
        reading = idle.move_reading(seat)
        settled = reading.settled
        if settled is not None:
            original = reading.state  # the settled reading decides, by every check below (idle.restart_settled)
        if original is None or original.open_tool:
            return False
        if self.refusal is not None:
            # The provider ended this turn for a wall move alone. Accounting still shows it open.
            # Prove that same exception again, even if a later reading now looks ordinarily idle.
            if (self.mode != 'limit' or self.crossing or not reading.hold or reading.hold.dimension != 'turn-open'
                    or original.active_tools or original.pending_tools != ()
                    or service._wall_move_reading(seat) != (None, self.refusal)):
                return False
        elif reading.hold is not None:
            return False
        elif isinstance(reading.witness, idle.InboxProof):
            # Only the measured reread and a confirmed completion can resolve
            # bookkeeping doubt. Neither form of a still-running watch may move.
            if (reading.witness.form not in ('empty inbox tools', 'completed watch')
                    or idle.check(reading.state) or reading.state.open_tool or reading.state.active_tools):
                return False
        elif idle.check(original) or original.active_tools:
            return False
        evidence = record, stamp, reading.witness, None if settled is None else settled.pairs
        if self.evidence is not None and self.evidence != evidence:
            return False
        if not self.crossing and limit_dialog.delivery_hold_reason(service, seat, self.launch):
            return False
        if not self.destination():
            return False
        screen = Door(seat).screen()
        if not idle.at_rest(screen) or screen.quota:
            return False
        if isinstance(reading.witness, idle.InboxProof):
            if not idle.same_inbox(seat, reading.witness, screen) or not idle.inbox_screen(seat, self.launch, screen):
                return False
        if seat.launched() != self.launch or seat.record() != record or record_fingerprint(record) != stamp:
            return False
        self.evidence = evidence
        self.settled = settled
        return True

    def apply(self):
        from . import relaunch_intent, subscription_break
        from contextlib import nullcontext

        seat, service, pool = self.seat, self.service, self.choice.pool
        if not self.ready():
            return
        with (relaunch_intent.section(service, seat, 'failover', resume=not self.crossing, automatic=True,
                                      departure=self.departure if self.crossing else None, departure_pool=pool),
              subscription_break.carrying(seat, self.handoff, historical=self.handoff is None,
                                          departure=self.crossing_proof)
              if self.crossing else nullcontext()):
            proof = seat.failover_to(pool, ready=self.ready, recheck=True)
        if proof is not None:
            service._report_failover(seat, pool, self.launch.pool, proof, returning=False,
                                     cause=(self.crossing_proof and self.crossing_proof.notice)
                                     if self.mode == 'limit' else self.choice.reason,
                                     settled=None if self.settled is None else self.settled.words)


def manual_reason(seat, pool, reason):
    """Only a departure to another program needs a reason. A return clears it."""
    from .ship import ShipError
    if (pool in seat.spec.pools and getattr(seat.spec, 'pool_choices', None)
            and quota.between_subscriptions(seat, pool)
            and program(seat, pool) not in (seat.spec.harness, program(seat, seat.spec.pools[0]))):
        if reason not in ('limit', 'safeguard'):
            raise ShipError('leaving the program requires --departure limit or --departure safeguard')
        if reason == 'safeguard' and seat.spec.role != 'worker':
            raise ShipError('only a worker may leave for safeguard work')
    elif reason is not None:
        raise ShipError('--departure applies only when leaving for another subscription program')


def at_limit(service, seat, pool, *, signed=None):
    """Use the strict path only for a program change or a weekly subscription switch."""
    if not hasattr(seat.spec, 'for_pool') or not quota.between_subscriptions(seat, pool):
        return None
    if program(seat, pool) == seat.spec.harness and not subscription_weeks.applies(seat.spec.harness):
        return None
    cause = f'signed out: {signed}' if signed else 'subscription limit'
    return Move(service, seat, Choice(pool, cause), seat.launched(), 'signed-out' if signed else 'limit',
                departure=signed_out.departure(seat) if signed else 'limit')


def routine(service, seat, *, weekly=True):
    from . import subscription_break
    if getattr(seat.spec, 'role', None) == 'worker':
        result = subscription_break.home(seat, worker=True, book=service.ledger)
        if result is subscription_break.MISSING:
            return result
        if result:
            return Move(service, seat, result[0], seat.launched(), 'worker', result[1])
    if weekly and (choice := weekly_move(service.ledger, seat)):
        return Move(service, seat, choice, seat.launched())
