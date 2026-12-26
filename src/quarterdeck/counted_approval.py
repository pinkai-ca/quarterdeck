"""One approved fresh start of the sole systems seat, taken once by the sole operations seat.

A prior immutable order to ship, from a declared captain or desk, authorizes that one act and nothing else.
Its body is the purpose ``counted-start-approval`` and the binding fields, one a line. The relaunch request
carries the same literal as its route. The caller proof is made at enqueue the way a recovery's is, and lives
only in the request metadata. The body and the daemon environment are not authority.

The service checks the binding at enqueue, again at dispatch, and again at the last admission before the old
session ends. The ready branch has to be present at each of those readings. Readiness disappearing, or a
cached counted handoff of none, does not become an ordinary relaunch. A refusal before the stop leaves the
session up. Only a proved refusal with that same session still up is unspent.

What the preflight cannot know, and does not pretend to, is settled only after the stop: whether ``owner_only``
can make the home and its mode, what ``harness.build_home``, ``keyfile.prepare_home`` and
``credential.drop_plain_copy`` write, the carriage publish itself, a misfit or a refused opening and
``force_files``, version observation and the program path at the moment of the command, the wait for the
launch lock, the new pane, the successor's joined record, a hold moving from taken to done or failed, and
whether the program accepts the opening. ``program_holds.blocked`` stays with the callers that already read
it before the stop. The automatic compaction tick does not, so this preflight does not either. The carriage
decision does read ``same_posting`` when the reply's proof requires it. That is the joined record, not version
observation. Version observation remains one of the post-stop uncertainties above.

A delivery hold's window stays ten minutes from its first handoff. Its state, deadline and ordinary delivery
eligibility are not changed. A nested publication may still be recorded on that same never-started hold after
the window has elapsed, or once the hold is expired. A resume launch receipts the journal's compaction request
when the opening's index rows name that request, including when the request is closed. A missing row is not a
receipt. Neither change opens the request, claims delivery or revives the hold.
"""

from __future__ import annotations

import json

from . import post
from .approval_words import REFUSED, Refused, handoff_reason, words
from .ship import ShipError

ROUTE = 'counted-start-approval'
PURPOSE = ROUTE
FIELDS = ('caller', 'target', 'request', 'reply', 'revision', 'pane', 'pid', 'at', 'start', 'harness')
_ROLES = ('captain', 'desk')


def canonical(fields: dict) -> str:
    """The order body, one field a line, with no trailing newline."""
    lines = [PURPOSE]
    for name in FIELDS:
        value = fields.get(name)
        if not isinstance(value, str) or not value or '\n' in value:
            raise Refused('fields')
        lines.append(f'{name} {value}')
    return '\n'.join(lines)


def parse(body: str) -> dict:
    """The canonical body, or a refusal. Leading or trailing whitespace, a trailing newline, an extra line,
    a field out of order and an empty value all refuse."""
    if not isinstance(body, str) or body != body.strip():
        raise Refused('fields')
    lines = body.split('\n')
    if len(lines) != 1 + len(FIELDS) or lines[0] != PURPOSE:
        raise Refused('fields')
    found = {}
    for line, name in zip(lines[1:], FIELDS):
        key, sep, value = line.partition(' ')
        if key != name or not sep or not value:
            raise Refused('fields')
        found[name] = value
    return found


def sole(ship) -> tuple[str, str]:
    """The one operations seat and the one systems seat, or a refusal."""
    seats = getattr(ship, 'seats', {}) or {}
    operations = [name for name, spec in seats.items() if getattr(spec, 'role', None) == 'operations']
    systems = [name for name, spec in seats.items() if getattr(spec, 'role', None) == 'systems']
    if len(operations) != 1 or len(systems) != 1:
        raise Refused('roles')
    return operations[0], systems[0]


def _launch_origin(ship, name):
    """The caller's launch as the file records it, without constructing a seat."""
    if not isinstance(name, str) or not name or name not in getattr(ship, 'seats', {}):
        return None
    from . import trusted_files
    try:
        data = json.loads(trusted_files.path(ship.runtime, name, trusted_files.LAUNCH).read_text())
    except (OSError, ValueError, ShipError):
        return None
    if not isinstance(data, dict):
        return None
    return dict(pane=data.get('pane'), pid=data.get('pid'), at=data.get('at'),
                harness=data.get('harness'), start=data.get('start'))


def binding(seat) -> dict:
    """The fields shared by the form, the stored order and each independent readiness check."""
    from . import compaction, record_owner
    _operations, systems = sole(seat.ship)
    if seat.name != systems:
        raise Refused('target')
    try:
        data = compaction.load(seat.ship.runtime, seat.name)
    except (ShipError, OSError, ValueError, TypeError, KeyError, AttributeError):
        raise Refused('journal') from None
    if not data:
        raise Refused('request')
    intent = data.get('attestation') or {}
    ready = data.get('ready')
    if not ready or not intent:
        # Explain the first prerequisite already visible in the same journal. No extra store read.
        if not data.get('request'):
            raise Refused('request')
        if not data.get('reserved'):
            raise Refused('threshold-not-reserved')
        if intent.get('refused'):
            raise Refused('attestation-refused')
        if isinstance(intent.get('waiting'), dict):
            raise Refused('attestation-waiting')  # the ship starts it itself (compaction.rearm_waiting)
        raise Refused('no-attestation' if not intent else 'not-ready')
    if intent.get('binding') != ready:
        raise Refused('binding-not-ready')
    if not intent.get('revision'):
        raise Refused('no-revision')
    if data.get('manual_revision') != intent.get('revision'):
        raise Refused('manual-revision')
    try:
        launched = seat.launched()
        harness = record_owner.launch_reader(launched) if launched is not None else None
    except (ShipError, OSError, ValueError, TypeError, KeyError, AttributeError):
        raise Refused('launch') from None
    source = data.get('source_launch')
    if launched is None or not getattr(launched, 'start', None) or not harness:
        raise Refused('launch')
    if (not isinstance(source, dict)
            or (source.get('pane'), source.get('pid'), source.get('at')) != (launched.pane, launched.pid, launched.at)):
        raise Refused('source-launch')
    request = compaction._request(seat.name, data)
    reserved = data.get('reserved')
    if request is None:
        raise Refused('request')
    if not isinstance(reserved, str) or not reserved:
        raise Refused('threshold-not-reserved')
    try:
        handoff = post.Store(seat.ship.runtime).get(reserved)
        if handoff.re != request.id:
            raise Refused('reply-wrong')
        if not compaction.open_self_handoff(post.Store(seat.ship.runtime), seat.name, handoff):
            raise Refused('reply-closed')
    except Refused:
        raise
    except (ShipError, OSError, ValueError, TypeError, KeyError, AttributeError):
        raise Refused('reply-read') from None
    return dict(caller=_operations, target=systems, request=request.id, reply=handoff.id,
                revision=str(intent['revision']), pane=str(launched.pane), pid=str(launched.pid),
                at=str(launched.at), start=str(launched.start), harness=str(harness))


def render(seat) -> str:
    """Offer the form only for a proved ready reply. No registration, filing or use."""
    fields = binding(seat)
    _require_ready(seat, fields['reply'], form=fields)
    return canonical(fields)


def order_matches(seat, message, fields=None) -> bool:
    """The stored order is an order to ship, from a captain or a desk, and its body is this seat's live form."""
    try:
        _require_order(seat, message, fields)
    except ShipError:
        return False
    return True


def _require_order(seat, message, fields):
    if (getattr(message, 'kind', None) != 'order' or not isinstance(getattr(message, 'id', None), str)
            or not message.id or getattr(message, 'to', None) != post.SHIP):
        raise Refused('address')
    spec = seat.ship.seats.get(message.sender)
    if spec is None or spec.role not in _ROLES:
        raise Refused('issuer')
    if message.body != canonical(binding(seat) if fields is None else fields):
        # Distinguish a malformed order from a valid form for an older binding only on refusal.
        parse(message.body)
        raise Refused('form')


def marked(data, meta) -> bool:
    """Either half of the route, or an approval marker, is this path and no other."""
    data = data if isinstance(data, dict) else {}
    meta = meta if isinstance(meta, dict) else {}
    if data.get('route') is not None or meta.get('route') is not None:
        return True
    return any(key in data or key in meta for key in ('approval', 'caller_proof', 'caller_origin'))


def marked_acting(acting) -> bool:
    if getattr(acting, 'approval', None):
        return True
    return marked({}, getattr(acting, 'metadata', None) or {})


def halves_conflict(data, meta) -> bool:
    """The payload route and the metadata route disagree, or a route is some other literal."""
    data = data if isinstance(data, dict) else {}
    meta = meta if isinstance(meta, dict) else {}
    payload, side = data.get('route'), meta.get('route')
    if payload != side:
        return True
    return payload not in (None, ROUTE)


def incompatible(data) -> bool:
    """Resume, release, a program pin or cancellation cannot ride this route."""
    if not isinstance(data, dict) or data.get('resume') is not False:
        return True
    if data.get('release'):
        return True
    if isinstance(data.get('program_pin'), dict):
        return True
    return data.get('cancel') not in (None, False)


def _smuggled(meta) -> bool:
    if not isinstance(meta, dict):
        return False
    if 'resume' in meta and meta.get('resume') is not False:
        return True
    if meta.get('release') or isinstance(meta.get('program_pin'), dict):
        return True
    return meta.get('cancel') not in (None, False)


def _complete(meta) -> bool:
    if not isinstance(meta, dict) or meta.get('route') != ROUTE:
        return False
    if not isinstance(meta.get('approval'), str) or not meta['approval']:
        return False
    if not isinstance(meta.get('caller_proof'), dict) or not isinstance(meta.get('caller_origin'), dict):
        return False
    return isinstance(meta.get('expected_handoff'), str) and bool(meta['expected_handoff'])


def saved_use(use, *, order, handoff, approval) -> bool:
    """The one starting record this act saved: this order, this handoff and this approval."""
    return (isinstance(use, dict) and use.get('phase') == 'starting' and use.get('order') == order
            and use.get('handoff') == handoff and use.get('approval') == approval)


def approval_used(records, approval, *, saved=None) -> bool:
    """A use of this approval counts, except a refused unspent one and the precise use ``saved`` accepts.

    A done, failed or unreadable use of the same order is not that starting record, and still counts.
    """
    for use in records:
        if use.get('approval') != approval:
            continue
        if saved is not None and saved(use):
            continue
        if use.get('phase') == 'refused' and use.get('unspent') is True:
            continue
        return True
    return False


def _enqueue_seat(runtime, name):
    """The named seat for the enqueue checks, on the server Tmux.for_ship selects.

    The same resolution cli.seat_of uses. Neither path is hardcoded here."""
    from .seat import Seat
    from .ship import load
    from .tmux import Tmux
    ship = load(runtime.parent)
    return Seat(ship, ship.seat(name), Tmux.for_ship(ship))


def prepare_enqueue(runtime, data, context) -> dict:
    """Validate a marked relaunch before any request file is written.

    An ordinary relaunch returns nothing. On this route the payload keeps the route literal and the proof
    moves into the metadata returned here. The target's live launch is the origin carried at enqueue, the
    same full binding dispatch reads, and it is checked before either file is written. The full order, the
    live binding, readiness and the operations caller are checked before the proof is made. A partial marker,
    a conflicting cached handoff or any failure refuses. It never becomes an ordinary relaunch.
    """
    route = data.pop('route', None)
    approval = data.pop('approval', None)
    caller_origin = data.pop('caller_origin', None)
    if route is None and approval is None and caller_origin is None and 'caller_proof' not in context:
        return {}
    if incompatible(data) or _smuggled(data):
        raise Refused('incompatible')
    caller = context.get('caller')
    expected = context.get('expected_handoff')
    if route != ROUTE:
        raise Refused('route')
    if not isinstance(approval, str) or not approval:
        raise Refused('id')
    if not isinstance(caller_origin, dict) or not isinstance(caller, str) or not caller or '@' in caller:
        raise Refused('caller')
    if not isinstance(expected, str) or not expected:
        raise Refused('metadata')
    if 'counted_handoff' in data and data.pop('counted_handoff') != expected:
        raise Refused('changed')
    from . import handoff_refresh, request_queue
    stage = 'uses'
    try:
        if approval_used(handoff_refresh.records(runtime), approval):
            raise Refused('spent')
        stage = 'seat'
        seat = _enqueue_seat(runtime, data.get('seat'))
        stage = 'launch'
        origin = request_queue.launch_binding(seat)
        if origin is None:
            raise Refused('launch')
        if context.get('origin') != origin:
            raise Refused('origin')
        operations, systems = sole(seat.ship)
        if data.get('seat') != systems:
            raise Refused('target')
        if caller != operations:
            raise Refused('caller')
        fields = binding(seat)
        message, live = _live_order(seat, approval)
        if live != fields or message.id != approval or not order_matches(seat, message, fields):
            raise Refused('form')
        if fields['reply'] != expected:
            raise Refused('changed')
        _require_ready(seat, expected)
        stage = 'caller-proof'
        proof = request_queue.own_proof(caller, caller_origin)
        if not operations_current(seat.ship, caller, caller_origin, proof):
            raise Refused('caller-proof')
    except Refused:
        raise
    except (OSError, ShipError, ValueError, TypeError, KeyError, AttributeError):
        raise Refused(stage) from None
    data['route'] = ROUTE
    return dict(route=ROUTE, approval=approval, caller_origin=caller_origin, caller_proof=proof)


def _require_ready(seat, expected, *, form=None):
    from . import compaction, handoff_refresh
    from .door import Door
    from .tmux import TmuxError

    # Printing may consult a retained record, never discover or publish a join.
    options = {'read_only': True} if form is not None else {}
    stage = 'evidence'
    try:
        store = post.Store(seat.ship.runtime)
        candidate, why = handoff_refresh.explicit_handoff(seat, store, expected=expected, **options)
        if candidate is None:
            raise Refused(handoff_reason(why))
        stage = 'screen-unknown'
        screen = Door(seat).screen()
        if screen is None:
            raise Refused(stage)
        stage = 'journal'
        journal = compaction.load(seat.ship.runtime, seat.name)
        if journal is None:
            raise Refused('request')
        stage = 'reading-unknown'
        why = compaction.manual_ready_refusal(seat, journal, store, candidate, screen, **options)
        if why is not None:
            raise Refused(why)
        if form is not None and (candidate[0].id != form['request']
                                 or journal['attestation']['revision'] != form['revision']):
            raise Refused('form-changed')
    except Refused:
        raise
    except (OSError, ShipError, TmuxError, ValueError, TypeError, KeyError, AttributeError):
        raise Refused(stage) from None


def operations_current(ship, caller, caller_origin, caller_proof) -> bool:
    """The caller is the sole operations seat, on the launch the file still records. No seat is constructed."""
    if not isinstance(caller, str) or not caller or '@' in caller:
        return False
    try:
        operations, _systems = sole(ship)
    except ShipError:
        return False
    if caller != operations:
        return False
    current = _launch_origin(ship, caller)
    if not isinstance(caller_origin, dict) or caller_origin != current or not isinstance(caller_proof, dict):
        return False
    return (caller_proof.get('pane') == caller_origin.get('pid') and caller_proof.get('pane_start') is not None
            and caller_proof.get('pane_start') == caller_origin.get('start'))


def _live_order(seat, approval):
    try:
        message = post.Store(seat.ship.runtime).get(approval)
    except (OSError, ShipError, ValueError, TypeError, KeyError, AttributeError):
        raise Refused('order') from None
    if message.id != approval:
        raise Refused('short')
    fields = binding(seat)
    _require_order(seat, message, fields)
    return message, fields


def takeover_allowed(seat, acting) -> bool:
    """True only when this act's approval matches the live form and the operations caller. A marked act that
    does not match is false, and is not an ordinary systems takeover."""
    return takeover_refusal(seat, acting) is None


def takeover_refusal(seat, acting):
    meta = getattr(acting, 'metadata', None)
    if not isinstance(meta, dict):
        return words('metadata')
    approval = meta.get('approval')
    if meta.get('route') != ROUTE or not isinstance(approval, str) or not approval:
        return words('metadata')
    if not isinstance(meta.get('caller_proof'), dict):
        return words('caller-proof')
    if getattr(acting, 'approval', None) not in (None, approval):
        return words('route')
    try:
        if not operations_current(seat.ship, meta.get('caller'), meta.get('caller_origin'), meta.get('caller_proof')):
            return words('caller-proof')
        _operations, systems = sole(seat.ship)
        if seat.name != systems:
            return words('target')
        _message, fields = _live_order(seat, approval)
        if meta.get('expected_handoff') != fields['reply'] or getattr(acting, 'handoff', None) not in (None, fields['reply']):
            return words('changed')
    except Refused as refusal:
        return str(refusal)
    except Exception:
        return words('unknown')
    return None


def bound_refusal(seat, acting, store, screen, candidate=None) -> str | None:
    """The admitted check's own candidate and revision. Never select a replacement."""
    if screen is None:
        return words('screen-unknown')
    if why := takeover_refusal(seat, acting):
        return why
    if not isinstance(candidate, tuple) or len(candidate) != 3:
        return words('publication')
    from . import compaction
    try:
        fields = binding(seat)
        order, handoff, evidence = candidate
        if order.id != fields['request'] or handoff.id != fields['reply']:
            return words('changed')
        revision = getattr(acting, 'admission_revision', None)
        live = evidence.get('turn') if isinstance(evidence, dict) else None
        if revision != live:
            return words('posting-turn')
        data = compaction.load(seat.ship.runtime, seat.name)
        if data is None:
            return words('request')
        why = compaction.manual_ready_refusal(seat, data, store, candidate, screen)
    except Refused as refusal:
        return str(refusal)
    except (OSError, ShipError, ValueError, TypeError, KeyError, AttributeError):
        return words('reading-unknown')
    return words(why) if why is not None else None


def dispatch_refusal(service, data, meta) -> str | None:
    """Verify the two halves before looking up a seat. Return only fixed explanations."""
    meta = meta if isinstance(meta, dict) else {}
    if halves_conflict(data, meta):
        return words('route')
    if incompatible(data) or _smuggled(meta):
        return words('incompatible')
    if not _complete(meta):
        return words('metadata')
    if 'counted_handoff' in meta and meta.get('counted_handoff') != meta.get('expected_handoff'):
        return words('changed')
    try:
        seat = service.seat(data['seat'])
    except Exception:
        return words('seat')
    from . import handoff_refresh, request_queue
    try:
        origin = request_queue.launch_binding(seat)
        if origin is None:
            return words('launch')
        if meta.get('origin') != origin:
            return words('origin')
        if not operations_current(seat.ship, meta.get('caller'), meta.get('caller_origin'), meta.get('caller_proof')):
            return words('caller-proof')
        _message, fields = _live_order(seat, meta['approval'])
        if fields['reply'] != meta.get('expected_handoff'):
            return words('changed')
        if approval_used(handoff_refresh.records(seat.ship.runtime), meta['approval']):
            return words('spent')
        _require_ready(seat, fields['reply'])
    except Refused as refusal:
        return str(refusal)
    except Exception:
        return words('unknown')
    return None


def require_admission(seat, acting) -> None:
    """Recheck the order and readiness against this check's exact candidate and use reading."""
    from .door import Door
    approval = getattr(acting, 'approval', None)
    candidate = getattr(acting, 'admission_candidate', None)
    uses = getattr(acting, 'admission_uses', None)
    if not isinstance(approval, str) or not approval:
        raise Refused('id')
    if why := takeover_refusal(seat, acting):
        raise ShipError(why)
    if not isinstance(candidate, tuple) or len(candidate) != 3:
        raise Refused('publication')
    if not isinstance(uses, list):
        raise Refused('uses')
    order, handoff, _evidence = candidate
    store = post.Store(seat.ship.runtime)
    _message, fields = _live_order(seat, approval)
    if fields['request'] != order.id or fields['reply'] != handoff.id or fields['reply'] != getattr(acting, 'handoff', None):
        raise Refused('changed')
    try:
        screen = Door(seat).screen()
    except (OSError, ShipError, ValueError, TypeError, KeyError, AttributeError):
        raise Refused('screen-unknown') from None
    if why := bound_refusal(seat, acting, store, screen, candidate=candidate):
        raise ShipError(why)
    if approval_used(uses, approval, saved=lambda use: saved_use(
            use, order=order.id, handoff=handoff.id, approval=approval)):
        raise Refused('spent')


def file_request(ship, seat, approval: str) -> str:
    """File the relaunch through the service. The caller's launch is read from its file. Nothing is lifted."""
    from . import request_queue, service as servicemod, tended_access
    fields = binding(seat)
    caller = tended_access.caller()
    return servicemod.request(ship.runtime, 'relaunch', seat=seat.name, resume=False, route=ROUTE,
                              approval=approval, expected_handoff=fields['reply'], caller=caller,
                              origin=request_queue.launch_binding(seat),
                              caller_origin=_launch_origin(ship, caller))
