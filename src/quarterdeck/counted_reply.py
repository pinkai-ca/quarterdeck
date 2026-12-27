"""A posted general handoff on a human seat, bound to one filing.

The publication proves the posting process. The caller's proof only says who
may ask. Neither replaces the last-turn proof in handoff_refresh.check.
"""

from datetime import datetime
from types import SimpleNamespace

from . import counted_approval, delivery_hold, handoff_refresh, post, request_queue
from .ship import ShipError


def _identity(seat, store, candidate):
    order, reply, publication = candidate
    origin = request_queue.launch_binding(seat)
    joined = handoff_refresh.joined_record(seat)
    turn = publication.get('turn') or {}
    reports = handoff_refresh._reports_for_handoff(
        store, order, reply, [item for item in store.replies(order) if item.kind == 'report'])
    if (publication['owner'] != 'refresh' or order.body != handoff_refresh.request_text(True)
            or not origin or not origin.get('start') or turn.get('start') != origin['start']
            or not joined or turn.get('record') != joined[0] or turn.get('file') != joined[1:]
            or not turn.get('input_at') or not turn.get('turn') or not turn.get('conversation')
            or len(reports) != 1 or (reports[0].sender, reports[0].to) != (seat.name, post.SHIP)
            or not order.at < reply.at <= reports[0].at):
        return None
    report = reports[0]
    identifier, why = handoff_refresh._statement(report, True, seat.ship, store, seat)
    if why or identifier not in (reply.id, reply.short):
        return None
    return dict(seat=seat.name, origin=origin, record=joined, order=order.id, handoff=reply.id,
                ask_digest=delivery_hold.digest(order), digest=publication['digest'],
                posted=publication['at'], turn=turn['turn'],
                conversation=turn['conversation'], input_at=turn['input_at'],
                report=report.id, report_digest=delivery_hold.digest(report))


def prepare(seat, caller, *, order_id=None, candidate=None):
    """An ordinary request stays ordinary. It cannot acquire this permission later."""
    if (not getattr(getattr(seat, 'session', None), 'human', False)
            or not getattr(getattr(seat, 'spec', None), 'refresh', False)):
        return None
    runtime = seat.ship.runtime
    if candidate is None:
        held = delivery_hold.load(runtime, seat.name)
        if not held or held['owner'] != 'refresh' or held['state'] not in ('holding', 'expired'):
            return None
    store = post.Store(runtime)
    if candidate is None:
        candidate, _ = handoff_refresh.explicit_handoff(seat, store, read_only=True)
    if candidate is None or not isinstance(candidate[2], dict) or candidate[2].get('owner') != 'refresh':
        return None
    if order_id is not None and store.get(order_id).id != candidate[0].id:
        return None
    identity = _identity(seat, store, candidate)
    if identity is None:
        return None
    if caller is None and order_id is not None:
        from . import caller_seat
        from .seat import Seat
        observed = caller_seat.read(seat.ship, [Seat(seat.ship, s, seat.tmux) for s in seat.ship.seats.values()])
        if observed.kind != 'terminal':
            raise ShipError('The requesting terminal cannot be proved. Nothing filed.')
    if caller is not None:
        if caller != seat.name and getattr(seat.ship.seats.get(caller), 'role', None) != 'desk':
            return None
        origin = counted_approval._launch_origin(seat.ship, caller)
        if not origin:
            raise ShipError('The requesting launch cannot be proved. Nothing filed.')
    else:
        origin = None
    return dict(target=identity, caller=caller, source=origin)


def filing(binding, caller):
    """Mint the caller proof in the filing process, never from supplied proof fields."""
    if not isinstance(binding, dict) or binding.get('caller') != caller:
        raise ShipError('Counted handoff caller changed. Nothing filed.')
    proof = request_queue.own_proof(caller, binding['source']) if caller is not None else None
    if caller is not None and not request_queue.proved_own(
            caller, dict(caller=caller, origin=binding['source'], own=proof), binding['source']):
        raise ShipError('Counted handoff caller cannot be proved. Nothing filed.')
    return dict(target=binding['target'], caller=caller, source=binding['source'], proof=proof)


def current(seat, store, candidate, metadata):
    """Recheck the exact filing, including authority, at every decision and under final admission."""
    from . import ship as shipmod
    from .seat import process_start
    try:
        bound = metadata['posted_reply']
        target = bound['target']
        if (not seat.session.human or not seat.spec.refresh or not isinstance(target, dict)
                or target != _identity(seat, store, candidate) or not delivery_hold.boot()
                or process_start(target['origin']['pid']) != target['origin']['start']):
            return False
        _, reply, published = candidate
        held = delivery_hold.load(seat.ship.runtime, seat.name)
        if (not held or held['state'] not in ('holding', 'expired') or held['boot'] != delivery_hold.boot()
                or delivery_hold.publication(held, reply.id) != published):
            return False
        filed = datetime.fromisoformat(metadata['created_at'])
        published_at = max(datetime.fromisoformat(target['posted']), store.get(target['report']).at)
        if not published_at <= filed <= post.now():
            return False
        ship = shipmod.load(seat.ship.runtime.parent)
        spec = ship.seat(seat.name)
        desks = [s.name for s in ship.seats.values() if s.role == 'desk']
        if (spec != seat.ship.seat(seat.name) or not spec.refresh or not ship.session_of(spec).human
                or len(desks) != 1 or desks != [s.name for s in seat.ship.seats.values() if s.role == 'desk']):
            return False
        caller = bound['caller']
        if caller is None:
            return bound['source'] is None and bound['proof'] is None
        if caller != seat.name and ship.seat(caller).role != 'desk':
            return False
        origin = counted_approval._launch_origin(ship, caller)
        proof = dict(caller=caller, origin=bound['source'], own=bound['proof'])
        return (request_queue.proved_own(caller, proof, origin)
                and process_start(origin['pid']) == origin['start'])
    except (AttributeError, KeyError, OSError, TypeError, ValueError, ShipError):
        return False


def same_turn(seat, record, publication):
    """Compare the native turn identity as well as the close and its timing."""
    from . import compaction
    reading = seat.harness.compactions(record)
    return (not reading.reason and reading.state is not None and reading.state.turn_open is False
            and reading.state.last_input_at is not None and reading.turn is not None
            and compaction._posting_turn(seat, record, reading) == publication['turn'])


def refresh_act(service, data, seat, order_id):
    meta = getattr(service, 'request_metadata', None) or {}
    if 'posted_reply' not in meta and 'bound_reply' not in data:
        return None
    binding = meta.get('posted_reply')
    target = binding.get('target') if isinstance(binding, dict) else None
    if (data.get('bound_reply') is not True or not isinstance(target, dict)
            or binding.get('caller') != data.get('caller') or data.get('asker') is not None
            or target.get('seat') != seat.name or target.get('order') != order_id or not target.get('handoff')):
        raise ShipError('The refresh filing does not match its counted handoff.')
    return SimpleNamespace(request=service.request_path, handoff=target['handoff'], counted_record=target['record'],
                           metadata=meta, posted_reply=True)


BACKGROUND_UNPROVED = 'its remaining tools are not proved to be its own background work'


def independent_hold(seat, state, *, proved_tools=None):
    """A counted decision may lose waiting input and the seat's own background tasks.

    The service also sees an idle projection with registered watches removed.
    Only the unprojected reading in the counted check grants the exception.
    """
    from . import idle
    if state.failure is not None or getattr(state, 'error_hold', None):
        return 'its last turn ended with an unresolved failure'
    if state.turn_open is not False or state.open_tool is not None:
        return 'its turn or a foreground tool has not proved its end'
    if idle.unlifted_queue_error(state):
        return state.queue_error
    held = getattr(state, 'input_hold', None)
    if not held and state.pending_tools == () and not state.active_tools:
        return None
    allows = getattr(seat.harness, 'counted_background', None)
    if allows is not None and allows(state, seat.launched(), proved_tools=proved_tools):
        return None
    return BACKGROUND_UNPROVED if allows is not None else held or BACKGROUND_UNPROVED
