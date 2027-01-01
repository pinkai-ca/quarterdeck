"""Evidence for carrying one current conversation handoff between programs."""

from contextlib import contextmanager
from datetime import datetime
import re

from . import delivery_hold, handoff_refresh, idle, pending, pool_plan, post
from .door import Door
from .ship import ShipError


OUTCOME = re.compile(r'Change outcome: (tested [0-9a-f]{40}|dropped|overtaken)')


class MissingReference:
    """A failed lookup is neither a successful proof nor evidence of absence."""

    reason = 'a referenced message cannot be found'

    def __bool__(self):
        return False

    def publish(self, seat):
        from . import move_hold
        move_hold.publish_wall(seat, move_hold.generation(seat), seat.pool.name, 'reference')


MISSING = MissingReference()


def reference(store, ref):
    try:
        return store.get(ref)
    except ShipError:
        return MISSING


def closed_change(seat, store, handoff):
    """Use the latest assignment, never the latest success. A claim replies to a build order."""
    captains = [s.name for s in seat.ship.seats.values() if s.role == 'captain']
    if len(captains) != 1:
        return False
    issuers = {s.name for s in seat.ship.seats.values() if s.role in ('captain', 'engineering', 'engineer')}
    orders = [o for o in store.for_seat(seat.name) if o.kind == 'order' and o.id != handoff.id]

    def assignment(order):
        return (order.kind == 'order' and order.sender in issuers
                and order.subject != handoff_refresh.SUBJECT)

    changes = []
    for order in orders:
        if order.id == handoff.re or post.marked_handoff(seat.ship.runtime, order):
            continue
        if assignment(order):
            changes.append(order)
        elif order.sender == seat.name and order.re:
            parent = reference(store, order.re)
            if parent is MISSING:
                return MISSING
            if assignment(parent):
                changes.append(order)
    if not changes:
        return False
    latest = max(o.at for o in changes)
    newest = [o for o in changes if o.at == latest]
    if len(newest) != 1:
        return False
    order = newest[0]
    report = store.closing_report(order)
    if (not report or report.re != order.id or report.sender != seat.name
            or not order.at < report.at <= handoff.at or report.at < datetime.fromisoformat(seat.launched().at)
            or [m for m in store.replies(order) if m.kind == 'report' and m.sender == seat.name] != [report]):
        return False
    lines = [line for line in report.body.splitlines() if line.strip().lower().startswith('change outcome')]
    if len(lines) != 1 or not (match := OUTCOME.fullmatch(lines[0])):
        return False
    if report.to != captains[0] and (report.to != post.SHIP or match[1].startswith('tested ')):
        return False
    return not any(o.at >= report.at and store.is_open(o) for o in orders)


def current(seat, *, expected=None, worker=False, limit_reading=None):
    """Read the publication, exact statement and the turn again under post admission."""
    runtime, name = seat.ship.runtime, seat.name
    store = post.Store(runtime)
    with post.reading_pass(store=store, fresh=True):
        launch = seat.launched()
        if launch is None or not seat.is_up or pending.active(seat):
            return None
        handoff = seat.newest_handoff(store, post.Attempts(runtime))
        if not handoff or not handoff.re or expected is not None and handoff.id != expected:
            return None
        request = reference(store, handoff.re)
        if request is MISSING:
            return MISSING
        if ((request.kind, request.to, request.subject) != ('order', name, handoff_refresh.SUBJECT)
                or request.sender == name or request.at < datetime.fromisoformat(launch.at)
                or request.at > handoff.at):
            return None
        reports = [m for m in store.replies(request) if m.kind == 'report']
        if len(reports) != 1 or (reports[0].sender, reports[0].to) != (name, post.SHIP):
            return None
        report = reports[0]
        person = seat.session.human
        named, why = handoff_refresh._statement(report, person, seat.ship, store, seat)
        if why:
            return None
        reply = reference(store, named)
        if reply is MISSING:
            return MISSING
        if reply != handoff:
            return None
        if any(o.kind == 'order' and o.subject == handoff_refresh.SUBJECT and o.sender != name
               and o.id != request.id and o.at >= request.at for o in store.for_seat(name)):
            return None
        groups = handoff_refresh.OFFICE if person else ('Protected work',)
        if report.body.strip().splitlines()[1:1 + len(groups)] != [f'{k}: none open' for k in groups]:
            return None
        if expected and getattr(seat, 'bound_handoff', None) == expected:
            # A counted start has already taken its own hold. It retains the same publication.
            held = delivery_hold.load(runtime, name)
            if not held or held.get('state') != 'taken':
                if not handoff_refresh.still_current(seat, handoff.id):
                    return None
            elif (handoff_refresh._handoff_origin(runtime, seat, launch, store, request, handoff, owner=held['owner'])
                  or handoff_refresh.same_posting(seat, handoff, held) is not True):
                return None
        elif not handoff_refresh.still_current(seat, handoff.id):
            return None
        record = seat.record()
        if record is None:
            return None
        # A live limit dialog has its own reader for settled work across compaction.
        # Its caller pins the record fingerprint and dialog through retirement.
        state, turns = limit_reading if limit_reading is not None else seat.harness.read(record)
        if (idle.check(state) or state.active_tools or state.open_tool
                or handoff_refresh.stale(state, turns, handoff.at, report.at)):
            return None
        if worker:
            closed = closed_change(seat, store, handoff)
            if not closed:
                return MISSING if closed is MISSING else None
        return handoff.id


@contextmanager
def carrying(seat, handoff):
    previous = getattr(seat, 'bound_handoff', None)
    if previous and previous != handoff:
        raise ShipError('another handoff is bound to this start')
    seat.bound_handoff = handoff
    try:
        yield
    finally:
        seat.bound_handoff = previous


def home(seat, *, worker=False, book=None):
    """An independent fresh start or a worker's completed change can use known room at home."""
    from . import subscription_choice as choice
    from .ledger import Ledger

    if not getattr(seat.spec, 'pool_choices', None) or getattr(seat, 'withdrawn_pool', None) is not None:
        return None
    plan = pool_plan.read(seat)
    if (plan.once or not plan.departure or plan.departure['reason'] == 'safeguard'
            or plan.departure != pool_plan.departure(seat, seat.pool.name, plan.departure.get('observation', 'limit'))
            or worker and seat.spec.role != 'worker'):
        return None
    if book is None:
        reading = Ledger.reading(seat.ship.runtime / 'ledger.sqlite')
        if reading is None:
            return None
        with reading:
            return home(seat, worker=worker, book=reading)
    preferred = choice.preferred(book, seat)
    if not preferred.pool or choice.program(seat, preferred.pool) != plan.departure['home']:
        return None
    expected = getattr(seat, 'bound_handoff', None)
    handoff = current(seat, expected=expected, worker=worker)
    if handoff is MISSING:
        return MISSING
    if handoff:
        screen = Door(seat).screen()
        if idle.at_rest(screen) and not screen.quota:
            return preferred, handoff


@contextmanager
def fresh_return(seat, result):
    """Pin the chosen pool and handoff through the fresh start's final retirement check."""
    previous = getattr(seat, '_pool_recheck', None)

    def recheck():
        from .seat import FreshPreflight
        again = home(seat) if not previous or previous() else None
        if again is MISSING:
            raise FreshPreflight(MISSING.reason)
        if again != result:
            raise FreshPreflight('subscription return evidence changed before retirement')
        return True

    with carrying(seat, result[1]):
        seat._pool_recheck = recheck
        try:
            yield result[0].pool
        finally:
            seat._pool_recheck = previous


@contextmanager
def wall_departure(seat, target, handoff):
    """A restart that discovers a limit carries the same evidence as a service move."""
    from . import relaunch_intent
    previous = getattr(seat, '_pool_recheck', None)
    launch = seat.launched()

    def recheck():
        if previous and not previous():
            raise ShipError('the earlier move check no longer holds')
        if (launch is None or seat.launched() != launch or not seat._walled_now()
                or not (destination := seat._off_wall_destination()) or destination[0] != target
                or not idle.at_rest(Door(seat).screen())):
            raise ShipError('subscription departure evidence changed before retirement')
        again = current(seat, expected=handoff)
        if again is MISSING:
            raise ShipError(MISSING.reason)
        if again != handoff:
            raise ShipError('subscription departure evidence changed before retirement')
        return True

    with carrying(seat, handoff), relaunch_intent.selecting_pool(seat, None, departure='limit', target=target):
        seat._pool_recheck = recheck
        try:
            yield
        finally:
            seat._pool_recheck = previous
