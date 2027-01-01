"""A posted refresh reply or standalone self handoff, bound to one filing.

The publication proves the posting process. The caller's proof only says who
may ask. Neither replaces the last-turn proof in handoff_refresh.check.
"""

from dataclasses import replace
from datetime import datetime
from hashlib import sha256
import json
from types import SimpleNamespace

from . import counted_approval, delivery_hold, handoff_refresh, post, post_dir, request_queue
from .ship import ShipError


def _self_path(runtime, name):
    return delivery_hold.proofs(runtime) / 'self' / f'{name}.json'


def post_self(ship, message):
    """Keep one proof per seat, outside the delivery holds. A drop alone never authorizes a start."""
    try:
        proof = delivery_hold.posting(ship, message)
    except Exception:
        proof = None  # an unproved post is still mail
    post.write_drop(ship.runtime, message)  # law: can-post
    if proof is not None:
        try:
            proof.update(at=post.now().isoformat(), boot=delivery_hold.boot(), owner='self')
            path = _self_path(ship.runtime, message.sender)
            post_dir.ensure_directory(path.parent)
            post_dir.replace_bytes(path, json.dumps(proof, sort_keys=True).encode(), mode=0o600)
        except (OSError, ShipError, ValueError, TypeError):
            pass  # the drop succeeded, so never ask the caller to post it again


def self_post(seat, *, asking=False):
    """Both CLI processes must belong to this same pane process, birth and boot.

    The caller checks the still-open posting turn. At dispatch the service
    must also match the stored order and prove that very turn closed last.
    """
    try:
        runtime = seat.ship.runtime
        proof = json.loads(post_dir.read_text(_self_path(runtime, seat.name)))
        origin = request_queue.launch_binding(seat)
        turn = proof['turn']
        posted = datetime.fromisoformat(proof['at'])
        given = datetime.fromisoformat(turn['input_at'])
        if (not origin or not origin.get('start') or proof['version'] != delivery_hold.VERSION
                or proof['owner'] != 'self' or proof['seat'] != seat.name or proof['request'] is not None
                or not proof['drop'] or not proof['digest'] or not proof['boot'] or proof['boot'] != delivery_hold.boot()
                or not request_queue.proved_own(seat.name, dict(caller=seat.name, origin=proof['launch'],
                                                              own=proof['own']), origin)
                or not turn['turn'] or not turn['conversation'] or turn['start'] != origin['start']
                or [turn['record'], *turn['file']] != handoff_refresh.joined_record(seat)
                or not datetime.fromisoformat(origin['at']) <= given <= posted <= post.now()
                or asking and turn != delivery_hold.open_turn(seat)):
            return None
        return proof
    except (AttributeError, KeyError, OSError, TypeError, ValueError, ShipError):
        return None


MISSING = 'the release request has no readiness lines'
PARTIAL = 'the release request has incomplete readiness lines'
MISMATCH = 'the readiness lines do not match the release request and its handoff'
STALE = 'the self handoff is stale or its posting process and asking turn cannot be proved'
UNFILED = 'the exact self handoff has not been filed'
# The ordinary own counted route's own words (handoff_refresh._check), so a refusal reads as the same declaration.
NOT_ENABLED = 'its declaration does not set refresh = true'


def readiness_problem(seat, store, lines, identifier):
    """Only the request supplies the statement."""
    if not lines:
        return MISSING
    if not isinstance(lines, list) or any(not isinstance(line, str) or '\n' in line or '\r' in line for line in lines):
        return MISMATCH
    human = seat.session.human
    if len(lines) < (1 + len(handoff_refresh.OFFICE) if human else 3) or any(not line.strip() for line in lines):
        return PARTIAL
    named, why = handoff_refresh._statement(SimpleNamespace(body='\n'.join(lines)), human, seat.ship, store, seat)
    if why or named not in (identifier, post.short_of(identifier)):
        return MISMATCH
    return None


def enabled(seat, spec):
    """The self start takes the declaration the ordinary own counted route takes: no seat gains it by this route."""
    return bool(getattr(getattr(seat, 'spec', None), 'refresh', False) and getattr(spec, 'refresh', False))


def prepare_self(seat, lines):
    """Choose the standalone route before ordinary recovery can change a hold.

    Only readiness lines choose it. A bare release takes the ordinary own-release path, whatever self proof this
    launch holds; lines given, even incomplete ones, stay on this route and refuse in its own words."""
    if lines is None:
        return None
    spec = seat.ship.seat(seat.name)
    if not enabled(seat, spec):
        raise ShipError(NOT_ENABLED)
    proof = self_post(seat, asking=True)
    if not proof or not spec.up:
        raise ShipError(STALE)
    identifier = proof['drop']
    if why := readiness_problem(seat, post.Store(seat.ship.runtime), lines, identifier):
        raise ShipError(why)
    origin = proof['launch']
    turn = proof['turn']
    record = [turn['record'], *turn['file']]
    target = dict(seat=seat.name, origin=origin, record=record, order=identifier, handoff=identifier,
                  publication=proof, human=seat.session.human)
    binding = dict(target=target, caller=seat.name, source=origin, readiness=lines)
    return dict(caller=seat.name, origin=origin, expected_handoff=identifier, counted_request=identifier,
                counted_record=record, posted_reply=binding)


def _seal(bound):
    return sha256(json.dumps(bound, sort_keys=True).encode()).hexdigest()


def bind_self(runtime, context, data, name, born):
    """Under filing admission, bind the journal to the immutable queue payload."""
    bound = context['posted_reply']
    seat = delivery_hold._seat_at(runtime, data['seat'])
    prepared = prepare_self(seat, bound['readiness'])
    if (not prepared or data.get('release') is not True or data.get('resume') is not False
            or prepared['posted_reply']['target'] != bound['target'] or context.get('own') != bound['proof']
            or not datetime.fromisoformat(bound['target']['publication']['at']) < datetime.fromisoformat(born)):
        raise ShipError(STALE)
    bound.update(attempt=name, created_at=born)
    return _seal(bound)


def self_candidate(seat, store, expected, acting):
    """Read the original request again at each decision, including the admitted stop.
    The handoff keys the use record. The ask is the queue attempt.
    """
    from . import ship as shipmod
    from .seat import process_start
    try:
        if post.now() >= acting.deadline:
            return None, 'the time for this self release has passed'
        path = acting.request
        meta = request_queue.metadata(path)
        data = request_queue.load(path)
        bound = meta['posted_reply']
        target = bound['target']
        proof = target['publication']
        if why := readiness_problem(seat, store, bound.get('readiness'), expected):
            return None, why
        if (bound != acting.metadata['posted_reply'] or data.get('self_release') != _seal(bound)
                or data.get('release') is not True or data.get('seat') != seat.name
                or data.get('resume') is not False or data.get('bound_reply') is not True
                or path.stem != bound['attempt'] or meta['attempt'] != path.stem
                or meta['created_at'] != bound['created_at'] or meta['attempt_release'] is not True
                or meta['expected_handoff'] != expected or meta['counted_request'] != expected
                or meta['counted_record'] != target['record'] or meta['own'] != bound['proof']):
            return None, MISMATCH
        ship = shipmod.load(seat.ship.runtime.parent)
        spec = ship.seat(seat.name)
        origin = request_queue.launch_binding(seat)
        filed = datetime.fromisoformat(bound['created_at'])
        desks = [s.name for s in ship.seats.values() if s.role == 'desk']
        if not enabled(seat, spec):
            return None, NOT_ENABLED  # the declaration as it reads now, before any other change is named
        if (spec != seat.ship.seat(seat.name) or not spec.up or ship.session_of(spec).human != target['human']
                or desks != [s.name for s in seat.ship.seats.values() if s.role == 'desk']
                or seat.session.human != target['human'] or bound['caller'] != seat.name
                or not request_queue.proved_own(seat.name, meta, origin) or bound['source'] != origin
                or process_start(origin['pid']) != origin['start'] or self_post(seat) != proof
                or proof['drop'] != expected or not datetime.fromisoformat(proof['at']) < filed <= post.now()):
            return None, STALE
        try:
            handoff = store.get(expected)
        except ShipError:
            return None, UNFILED
        reference = handoff_refresh.HANDOFF.fullmatch(bound['readiness'][0].strip())[1]
        if store.get(reference).id != expected:
            return None, MISMATCH
        given = datetime.fromisoformat(proof['turn']['input_at'])
        if (handoff.id != expected or handoff.sender != seat.name or handoff.re is not None
                or not post.marked_handoff(ship.runtime, handoff) or delivery_hold.digest(handoff) != proof['digest']
                or not given <= handoff.at <= datetime.fromisoformat(proof['at'])):
            return None, STALE
        return (handoff, handoff, proof), None
    except (AttributeError, KeyError, OSError, TypeError, ValueError, ShipError):
        return None, STALE


def _crew_seat(seat, spec=None) -> bool:
    """A crew seat this act may count for: not in a person's session, declared refresh, with a compaction mark, up."""
    spec = spec if spec is not None else getattr(seat, 'spec', None)
    return bool(not getattr(getattr(seat, 'session', None), 'human', True) and getattr(spec, 'refresh', False)
                and getattr(spec, 'fresh_after_compactions', None) and getattr(spec, 'up', False))


def _crew_caller(ship, seat, caller) -> bool:
    """The crew form's caller: the seat itself or a systems seat, as the threshold takeover admits; never the desk, and
    never a caller that cannot be named."""
    return isinstance(caller, str) and (caller == seat.name
                                        or getattr(ship.seats.get(caller), 'role', None) == 'systems')


def _crew_threshold(seat, store, candidate) -> bool:
    """The crew form's one binding, read at filing and at every recheck: the candidate is the seat's own reply to the
    ship's threshold request in the one form (ship_request 'threshold', from compaction.threshold_body), that request is
    the compaction journal's current one and reserves this reply (threshold_reserves), and the seat's delivery hold is
    the journal's own for it, this boot, with exactly this publication. Whether the journal's readiness is armed is not
    read here: filing takes only the unarmed shape, and an armed one holds at the check in its own words."""
    from . import compaction
    try:
        order, reply, publication = candidate
        runtime = seat.ship.runtime
        if (not isinstance(publication, dict) or publication.get('owner') != 'compaction'
                or publication.get('request') != order.id or handoff_refresh.ship_request(order) != 'threshold'):
            return False
        data = compaction.load(runtime, seat.name)
        if (data is None or compaction._request(seat.name, data) != order
                or not handoff_refresh.threshold_reserves(seat, order, reply, data)):
            return False
        held = delivery_hold.load(runtime, seat.name)
        return bool(held and held['owner'] == 'compaction' and held['request'] == order.id
                    and held['state'] in ('holding', 'expired') and held['boot'] == delivery_hold.boot()
                    and delivery_hold.boot() and delivery_hold.publication(held, reply.id) == publication)
    except (AttributeError, KeyError, OSError, TypeError, ValueError, ShipError):
        return False


def _crew_identity(seat, store, candidate, origin, joined, turn):
    """The crew form of _identity: the same launch, record and turn, the threshold route's own one report
    (_threshold_report, its clearance bound to the publication), and the crew binding (_crew_threshold)."""
    order, reply, publication = candidate
    if not _crew_threshold(seat, store, candidate):
        return None
    reports = handoff_refresh._reports_for_handoff(
        store, order, reply, [item for item in store.replies(order) if item.kind == 'report'], threshold=True)
    report, why = handoff_refresh._threshold_report(store, seat, order, reply, publication, reports)
    if (why or report is None or not origin or not origin.get('start') or turn.get('start') != origin['start']
            or not joined or turn.get('record') != joined[0] or turn.get('file') != joined[1:]
            or not turn.get('input_at') or not turn.get('turn') or not turn.get('conversation')
            or not order.at < reply.at <= report.at):
        return None
    return dict(seat=seat.name, form='crew', origin=origin, record=joined, order=order.id, handoff=reply.id,
                ask_digest=delivery_hold.digest(order), digest=publication['digest'],
                posted=publication['at'], turn=turn['turn'],
                conversation=turn['conversation'], input_at=turn['input_at'],
                report=report.id, report_digest=delivery_hold.digest(report))


def _identity(seat, store, candidate):
    order, reply, publication = candidate
    origin = request_queue.launch_binding(seat)
    joined = handoff_refresh.joined_record(seat)
    turn = publication.get('turn') or {}
    if not seat.session.human:
        return _crew_identity(seat, store, candidate, origin, joined, turn)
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


def _prepare_crew(seat, caller, order_id):
    """qd refresh's order-id entry alone, for a crew seat's own reply to the ship's threshold request: the caller is the
    seat or a systems seat, the journal's readiness is not armed or attested (an armed one keeps today's route and its
    own hold), and the candidate carries the crew binding. Nothing is noticed or changed where it does not hold."""
    from . import compaction
    if not _crew_seat(seat) or not _crew_caller(seat.ship, seat, caller):
        return None
    runtime = seat.ship.runtime
    try:
        data = compaction.load(runtime, seat.name)
    except ShipError:
        return None
    if data is None or data.get('ready') is not None or data.get('attestation') is not None:
        return None
    store = post.Store(runtime)
    candidate, _ = handoff_refresh._explicit_handoff(seat, store, expected=None, own=None, read_only=True)
    if candidate is None or store.get(order_id).id != candidate[0].id or not _crew_threshold(seat, store, candidate):
        return None
    identity = _identity(seat, store, candidate)
    if identity is None:
        return None
    origin = counted_approval._launch_origin(seat.ship, caller)
    if not origin:
        raise ShipError('The requesting launch cannot be proved. Nothing filed.')
    return dict(target=identity, caller=caller, source=origin)


def prepare(seat, caller, *, order_id=None, candidate=None):
    """An ordinary request stays ordinary. It cannot acquire this permission later."""
    if not getattr(getattr(seat, 'spec', None), 'refresh', False):
        return None
    if not getattr(getattr(seat, 'session', None), 'human', False):
        # The crew form: qd refresh's order-id entry only; qd fresh and the own relaunch ask stay as they were.
        return _prepare_crew(seat, caller, order_id) if order_id is not None and candidate is None else None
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
    result = dict(target=binding['target'], caller=caller, source=binding['source'], proof=proof)
    if 'readiness' in binding:
        result['readiness'] = binding['readiness']
    return result


def current(seat, store, candidate, metadata):
    """Recheck the exact filing, including authority, at every decision and under final admission."""
    from . import ship as shipmod
    from .seat import process_start
    try:
        bound = metadata['posted_reply']
        target = bound['target']
        crew = not seat.session.human  # the crew form (_crew_identity); never a person's seat
        if (not seat.spec.refresh or not isinstance(target, dict) or (target.get('form') == 'crew') != crew
                or crew and not _crew_seat(seat)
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
        if (spec != seat.ship.seat(seat.name) or not spec.refresh or ship.session_of(spec).human == crew
                or crew and not _crew_seat(seat, spec)
                or len(desks) != 1 or desks != [s.name for s in seat.ship.seats.values() if s.role == 'desk']):
            return False
        caller = bound['caller']
        if crew and not _crew_caller(ship, seat, caller):
            return False  # the seat itself or a systems seat, as at filing
        if caller is None:
            return bound['source'] is None and bound['proof'] is None
        if not crew and caller != seat.name and ship.seat(caller).role != 'desk':
            return False
        origin = counted_approval._launch_origin(ship, caller)
        proof = dict(caller=caller, origin=bound['source'], own=bound['proof'])
        return (request_queue.proved_own(caller, proof, origin)
                and process_start(origin['pid']) == origin['start'])
    except (AttributeError, KeyError, OSError, TypeError, ValueError, ShipError):
        return False


def same_turn(seat, record, publication, order=None, handoff=None):
    """Compare the native turn identity as well as the close and its timing. A publication that answers a request
    names its turn by the handoff's own rule (delivery_hold.turn_identity, given ORDER and HANDOFF); a standalone self
    handoff, which answers none, keeps the reading's own turn."""
    from . import compaction
    reading = seat.harness.compactions(record)
    answered = ((order, handoff.at) if publication.get('request') is not None and order is not None
                and handoff is not None else (None, None))
    return (not reading.reason and reading.state is not None and reading.state.turn_open is False
            and reading.state.last_input_at is not None and reading.turn is not None
            and compaction._posting_turn(seat, record, reading, *answered) == publication['turn'])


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


def _reading_hold(state):
    """A hold of the reading itself, whatever its tools: an unresolved failure, an open turn or foreground tool, or a
    queue error no counted lift clears (idle.unlifted_queue_error). None else."""
    from . import idle
    if state.failure is not None or getattr(state, 'error_hold', None):
        return 'its last turn ended with an unresolved failure'
    if state.turn_open is not False or state.open_tool is not None:
        return 'its turn or a foreground tool has not proved its end'
    if idle.unlifted_queue_error(state):
        return state.queue_error
    return None


def _settled_again(seat, settlement):
    """The settled reading SETTLEMENT gives on the seat's record now (the program's own proof, harness capability
    restart_settlement): read again only where the launch and the record are still exactly those it was proved on,
    before the read and after it (proof.unchanged); None wherever that is not proved."""
    from .harness import capabilities
    proof = capabilities.restart_settlement(getattr(seat.harness, 'name', None))
    if proof is None:
        return None
    try:
        record, launched = seat.record(), seat.launched()
        if record is None or not proof.unchanged(record, launched, settlement):
            return None
        read = proof.settled_read(seat.harness, record, settlement)
        if (read is None or seat.record() != record or seat.launched() != launched
                or not proof.unchanged(record, launched, settlement)):
            return None
    except (OSError, ValueError, ShipError):
        return None
    return read[0]


def independent_hold(seat, state, *, proved_tools=None, aside=(), settled=None):
    """A counted decision may lose waiting input and the seat's own background tasks.

    The service also sees an idle projection with registered watches removed.
    Only the unprojected reading in the counted check grants the exception.
    ASIDE, the explicit counted route's set-aside its full check just proved (acting.counted_aside): exactly those
    tools leave both this reading and the proved tools, each present in both, and the rest is judged as before.
    SETTLED, the machine restart's settlement that full check decided on (acting.restart_settlement): a hold of the
    reading itself (_reading_hold) is checked on STATE and on the settled reading read again from it (_settled_again),
    and the tools, with ASIDE, are judged on that settled reading alone. Where it cannot be read again on the same
    launch and record, the hold stands: ASIDE is never applied to another reading.
    """
    if why := _reading_hold(state):
        return why
    if settled is not None:
        state = _settled_again(seat, settled)
        if state is None:
            return BACKGROUND_UNPROVED
        if why := _reading_hold(state):
            return why
    held = getattr(state, 'input_hold', None)
    if not aside and not held and state.pending_tools == () and not state.active_tools:
        return None  # with ASIDE, every tool set aside must still stand in both readings (below)
    allows = getattr(seat.harness, 'counted_background', None)
    if aside:
        rest, proved = list(state.active_tools), list(proved_tools or ())
        try:
            for tool in aside:
                rest.remove(tool)
                proved.remove(tool)
        except ValueError:
            return BACKGROUND_UNPROVED  # a tool set aside is missing from this reading or from the proved ones
        if state.pending_tools is not None and state.pending_tools != tuple(tool.name for tool in state.active_tools):
            return BACKGROUND_UNPROVED
        state = replace(state, active_tools=tuple(rest),
                        pending_tools=None if state.pending_tools is None else tuple(tool.name for tool in rest))
        proved_tools = tuple(proved)
        if not held and state.pending_tools == () and not state.active_tools:
            return None
    if allows is not None and allows(state, seat.launched(), proved_tools=proved_tools):
        return None
    return BACKGROUND_UNPROVED if allows is not None else held or BACKGROUND_UNPROVED
