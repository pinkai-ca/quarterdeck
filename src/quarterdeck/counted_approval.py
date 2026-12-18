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

A delivery hold's window stays ten minutes from its first handoff. A renewal after that window writes nothing
here. A resume indexes carried messages, so a request that is already reported gets no receipt from the launch
and the renewal writes nothing unless a receipt is already on file. Neither limit is widened here.
"""

from __future__ import annotations

import json

from . import post
from .ship import ShipError

ROUTE = 'counted-start-approval'
PURPOSE = ROUTE
REFUSED = 'approved fresh start refused'
FIELDS = ('caller', 'target', 'request', 'reply', 'revision', 'pane', 'pid', 'at', 'start', 'harness')
_ROLES = ('captain', 'desk')


def canonical(fields: dict) -> str:
    """The order body, one field a line, with no trailing newline."""
    lines = [PURPOSE]
    for name in FIELDS:
        value = fields.get(name)
        if not isinstance(value, str) or not value or '\n' in value:
            raise ShipError(REFUSED)
        lines.append(f'{name} {value}')
    return '\n'.join(lines)


def parse(body: str) -> dict:
    """The canonical body, or a refusal. Leading or trailing whitespace, a trailing newline, an extra line,
    a field out of order and an empty value all refuse."""
    if not isinstance(body, str) or body != body.strip():
        raise ShipError(REFUSED)
    lines = body.split('\n')
    if len(lines) != 1 + len(FIELDS) or lines[0] != PURPOSE:
        raise ShipError(REFUSED)
    found = {}
    for line, name in zip(lines[1:], FIELDS):
        key, sep, value = line.partition(' ')
        if key != name or not sep or not value:
            raise ShipError(REFUSED)
        found[name] = value
    return found


def sole(ship) -> tuple[str, str]:
    """The one operations seat and the one systems seat, or a refusal."""
    seats = getattr(ship, 'seats', {}) or {}
    operations = [name for name, spec in seats.items() if getattr(spec, 'role', None) == 'operations']
    systems = [name for name, spec in seats.items() if getattr(spec, 'role', None) == 'systems']
    if len(operations) != 1 or len(systems) != 1:
        raise ShipError(REFUSED)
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
    """The live ready binding the form has to match. Rendering reads these fields and nothing past them.
    Dispatch and the last admission run the full readiness refusal on top of this."""
    from . import compaction, record_owner
    _operations, systems = sole(seat.ship)
    if seat.name != systems:
        raise ShipError(REFUSED)
    try:
        data = compaction.load(seat.ship.runtime, seat.name)
    except ShipError:
        raise ShipError(REFUSED) from None
    intent = (data or {}).get('attestation') or {}
    ready = (data or {}).get('ready')
    if (not data or not ready or not intent or intent.get('binding') != ready
            or not intent.get('revision') or data.get('manual_revision') != intent.get('revision')):
        raise ShipError(REFUSED)
    launched = seat.launched()
    harness = record_owner.launch_reader(launched) if launched is not None else None
    source = data.get('source_launch')
    if (launched is None or not getattr(launched, 'start', None) or not harness
            or not isinstance(source, dict)
            or (source.get('pane'), source.get('pid'), source.get('at')) != (launched.pane, launched.pid, launched.at)):
        raise ShipError(REFUSED)
    request = compaction._request(seat.name, data)
    reserved = data.get('reserved')
    if request is None or not isinstance(reserved, str) or not reserved:
        raise ShipError(REFUSED)
    try:
        handoff = post.Store(seat.ship.runtime).get(reserved)
    except ShipError:
        raise ShipError(REFUSED) from None
    if handoff.re != request.id or not compaction.open_self_handoff(post.Store(seat.ship.runtime), seat.name, handoff):
        raise ShipError(REFUSED)
    return dict(caller=_operations, target=systems, request=request.id, reply=handoff.id,
                revision=str(intent['revision']), pane=str(launched.pane), pid=str(launched.pid),
                at=str(launched.at), start=str(launched.start), harness=str(harness))


def render(ship, target: str) -> str:
    """The form for the live ready binding, or the refusal. Nothing is posted."""
    _operations, systems = sole(ship)
    if target != systems:
        raise ShipError(REFUSED)
    return canonical(binding(ship.seat(target)))


def order_matches(seat, message, fields=None) -> bool:
    """The stored order is to ship, from a captain or a desk, and its body is this seat's live form."""
    if getattr(message, 'to', None) != post.SHIP:
        return False
    spec = seat.ship.seats.get(message.sender)
    if spec is None or spec.role not in _ROLES:
        return False
    try:
        fields = binding(seat) if fields is None else fields
        return message.body == canonical(fields)
    except ShipError:
        return False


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


def approval_used(records, approval, *, own=None) -> bool:
    """A use of this approval counts, except a refused unspent one and this act's own order."""
    for use in records:
        if use.get('approval') != approval:
            continue
        if own is not None and use.get('order') == own:
            continue
        if use.get('phase') == 'refused' and use.get('unspent') is True:
            continue
        return True
    return False


def prepare_enqueue(runtime, data, context) -> dict:
    """Validate a marked relaunch before any request file is written.

    An ordinary relaunch returns nothing. On this route the payload keeps the route literal and the proof
    moves into the metadata returned here. An incompatible option refuses before the caller proof is made.
    """
    route = data.pop('route', None)
    approval = data.pop('approval', None)
    caller_origin = data.pop('caller_origin', None)
    if route is None and approval is None and caller_origin is None and 'caller_proof' not in context:
        return {}
    if incompatible(data):
        raise ShipError(REFUSED)
    if route != ROUTE or not isinstance(approval, str) or not approval or not isinstance(caller_origin, dict):
        raise ShipError(REFUSED)
    caller = context.get('caller')
    if not isinstance(caller, str) or not caller or '@' in caller:
        raise ShipError(REFUSED)
    from . import handoff_refresh, request_queue
    if approval_used(handoff_refresh.records(runtime), approval):
        raise ShipError(REFUSED)
    proof = request_queue.own_proof(caller, caller_origin)
    data['route'] = ROUTE
    return dict(route=ROUTE, approval=approval, caller_origin=caller_origin, caller_proof=proof)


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
    message = post.Store(seat.ship.runtime).get(approval)
    if message.id != approval:
        raise ShipError(REFUSED)
    fields = binding(seat)
    if not order_matches(seat, message, fields):
        raise ShipError(REFUSED)
    return message, fields


def takeover_allowed(seat, acting) -> bool:
    """True only when this act's approval matches the live form and the operations caller. A marked act that
    does not match is false, and is not an ordinary systems takeover."""
    meta = getattr(acting, 'metadata', None) or {}
    approval = meta.get('approval')
    if meta.get('route') != ROUTE or not isinstance(approval, str) or not approval:
        return False
    if not isinstance(meta.get('caller_proof'), dict):
        return False
    named = getattr(acting, 'approval', None)
    if named not in (None, approval):
        return False
    try:
        if not operations_current(seat.ship, meta.get('caller'), meta.get('caller_origin'), meta.get('caller_proof')):
            return False
        _operations, systems = sole(seat.ship)
        if seat.name != systems:
            return False
        _message, fields = _live_order(seat, approval)
        if meta.get('expected_handoff') != fields['reply']:
            return False
        if getattr(acting, 'handoff', None) not in (None, fields['reply']):
            return False
    except Exception:
        return False
    return True


def bound_refusal(seat, acting, store, screen) -> str | None:
    """The ready branch itself, on a fresh reading, or the refusal. A missing ready branch refuses here even
    when nothing else holds the seat."""
    if screen is None or not takeover_allowed(seat, acting):
        return REFUSED
    from . import compaction, handoff_refresh
    try:
        fields = binding(seat)
        candidate, _why = handoff_refresh.explicit_handoff(seat, store, expected=fields['reply'])
        data = compaction.load(seat.ship.runtime, seat.name)
    except (OSError, ShipError, ValueError, TypeError):
        return REFUSED
    if candidate is None or compaction.manual_ready_refusal(seat, data, store, candidate, screen) is not None:
        return REFUSED
    return None


def dispatch_refusal(service, data, meta) -> str | None:
    """``REFUSED`` when a marked relaunch must not run, else None.

    A conflict or an incompatible option is decided before any seat is used. Every later failure uses the
    same phrase, including a seat that cannot be found, so the readiness label is not the answer.
    """
    meta = meta if isinstance(meta, dict) else {}
    if halves_conflict(data, meta) or incompatible(data) or _smuggled(meta) or not _complete(meta):
        return REFUSED
    try:
        seat = service.seat(data['seat'])
    except Exception:
        return REFUSED
    from . import compaction, handoff_refresh, request_queue
    from .door import Door
    try:
        origin = request_queue.launch_binding(seat)
        if origin is None or meta.get('origin') != origin:
            return REFUSED
        if not operations_current(seat.ship, meta.get('caller'), meta.get('caller_origin'), meta.get('caller_proof')):
            return REFUSED
        _message, fields = _live_order(seat, meta['approval'])
        if fields['reply'] != meta.get('expected_handoff'):
            return REFUSED
        if approval_used(handoff_refresh.records(seat.ship.runtime), meta['approval']):
            return REFUSED
        store = post.Store(seat.ship.runtime)
        candidate, _why = handoff_refresh.explicit_handoff(seat, store, expected=fields['reply'])
        screen = Door(seat).screen()
        journal = compaction.load(seat.ship.runtime, seat.name)
        if (candidate is None or screen is None
                or compaction.manual_ready_refusal(seat, journal, store, candidate, screen) is not None):
            return REFUSED
    except Exception:
        return REFUSED
    return None


def require_admission(seat, acting) -> None:
    """The last admission, on a fresh reading of the order, the form and the ready branch."""
    from . import handoff_refresh
    from .door import Door
    approval = getattr(acting, 'approval', None)
    if not isinstance(approval, str) or not approval or not takeover_allowed(seat, acting):
        raise ShipError(REFUSED)
    store = post.Store(seat.ship.runtime)
    _message, fields = _live_order(seat, approval)
    screen = Door(seat).screen()
    if bound_refusal(seat, acting, store, screen) is not None:
        raise ShipError(REFUSED)
    own = None
    handoff = getattr(acting, 'handoff', None)
    if isinstance(handoff, str) and handoff:
        try:
            own = store.get(handoff).re
        except (OSError, ShipError, ValueError, TypeError, AttributeError):
            raise ShipError(REFUSED) from None
    if approval_used(handoff_refresh.records(seat.ship.runtime), approval, own=own):
        raise ShipError(REFUSED)
    if fields['reply'] != handoff:
        raise ShipError(REFUSED)


def file_request(ship, seat, approval: str) -> str:
    """File the relaunch through the service. The caller's launch is read from its file. Nothing is lifted."""
    from . import request_queue, service as servicemod, tended_access
    fields = binding(seat)
    caller = tended_access.caller()
    return servicemod.request(ship.runtime, 'relaunch', seat=seat.name, resume=False, route=ROUTE,
                              approval=approval, expected_handoff=fields['reply'], caller=caller,
                              origin=request_queue.launch_binding(seat),
                              caller_origin=_launch_origin(ship, caller))
