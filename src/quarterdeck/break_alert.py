"""Wake a crew seat's requester, once, about its break after a clean handoff report; never a lifecycle decision.

The compaction tick records one standing outcome in the seat's journal (compaction._break): a threshold clearance or
an explicit attestation whose arming refused, a stale or doubled clearance, or, for a counted request, whether the
exact-turn decision proved its break; or, where fresh-ready named the seat's handoff on its systems seat's request in
another form than the ship's one, that it cannot be counted ('custom', told to that systems seat with no report). This
step, on the same pass and at once, tells the requester through the alarm
journal (channel 'break'): its key is the outcome itself, saved before publication, so each outcome is told once,
across a restart too. The ship's own threshold request goes to the systems seats; a counted request's goes to its
issuer. The journal sits where the seat's jail can write, so every field is checked against the store and the fixed
words before it is used, and none of a message's body is ever quoted.
"""

from . import alarms, compaction, post
from .ship import ShipError

WORDS = {
    'refused': ('{seat}: readiness to start fresh at its break was refused ({word}) for request {request}, '
                'handoff {handoff}. It was not started, and nothing is tried again by itself.'),
    'stale': ('{seat}: its report on request {request} does not prove its break ({word}). It was not started, and '
              'nothing is tried again by itself.'),
    'duplicate': ('{seat}: request {request} has more than one report from it, so its break cannot be established. '
                  'It was not started, and nothing is tried again by itself.'),
    'failed': ('{seat}: the ship\'s counted start on request {request}, handoff {handoff}, did not complete ({word}). '
               'Nothing is tried again by itself; check its state before it is started again.'),
    # fresh-ready named its handoff on its systems seat's request in another form (compaction._systems_ready).
    'custom': ('{seat}: its handoff {handoff} answers request {request}, which is not in the ship\'s form for a refresh '
               'request, so it cannot be counted. It was not started, and nothing is tried again by itself. Ask again '
               'with qd refresh {seat} --request-text: the subject "{subject}", answered by its three-line report to '
               'ship.'),
}
TAIL = 'Choose its idle break under the ship\'s orders.'


def reading(seat, told, data, store):
    """(key, body, initial) for a journal's standing outcome TOLD, or (None, None, None) where none stands or it does
    not hold up against the store. DATA is the journal that holds it."""
    if not isinstance(told, dict) or told.get('outcome') not in WORDS:
        return None, None, None
    custom = told['outcome'] == 'custom'  # told before any report: its request, its handoff and its issuer alone
    try:
        request = store.get(told['request'])
        report = None if custom else store.get(told['report'])
        handoff = store.get(told['handoff']) if told.get('handoff') else None
    except (ShipError, KeyError, TypeError):
        return None, None, None
    issuer = told.get('issuer')
    if (request.kind != 'order' or request.to != seat.name or request.sender != issuer
            or not custom and (report.kind, report.sender, report.re) != ('report', seat.name, request.id)
            or handoff is not None and (handoff.kind, handoff.sender, handoff.to) != ('order', seat.name, seat.name)):
        return None, None, None
    if custom:
        spec = getattr(seat.ship, 'seats', {}).get(issuer)
        if (told.get('report') is not None or handoff is None or handoff.re != request.id or request.re is not None
                or spec is None or spec.role != 'systems'):
            return None, None, None
    word = told.get('word')
    if not isinstance(word, str) or not (word in fixed() or word == _act_words(seat, data, told)):
        word = compaction.GATE_WORD  # never a free text from a file the seat's jail can write
    if told['outcome'] in ('refused', 'failed') and handoff is None and word != compaction.RECORD_UNREADABLE:
        return None, None, None
    from .handoff_refresh import SUBJECT
    body = WORDS[told['outcome']].format(seat=seat.name, word=word, request=request.id, subject=SUBJECT,
                                         handoff=handoff.id if handoff is not None else 'none')
    if not custom:
        body += ' ' + TAIL
    generation = data.get('generation') if isinstance(data, dict) else None
    key = dict(generation=generation, request=request.id, report=report.id if report is not None else None,
               handoff=handoff.id if handoff is not None else None, outcome=told['outcome'], word=word)
    # The ship's own threshold request wakes the systems seats; a counted request wakes its own issuer.
    initial = None if issuer == post.SHIP else [issuer]
    return key, body, initial


def fixed():
    """Every word a wake may carry: the arming words and the ship's fixed refusal words of both routes."""
    from . import requested_start
    return set(compaction.ARM_UNCERTAINTIES) | set(compaction.FIXED_WORDS) | set(requested_start.FIXED_WORDS)


def _act_words(seat, data, told):
    """A filed counted act's own refusal words, read again from the service's own answer file, never the journal."""
    from . import auto_refresh
    filed = data.get('filed') if isinstance(data, dict) else None
    if not isinstance(filed, dict) or filed.get('id') != told.get('request'):
        return None
    try:
        return auto_refresh._refusal(seat.ship.runtime, filed, seat.name)
    except Exception:
        return None


def _started(store, seat, key, since, until):
    """Read just this request's use, including a unique short spelling. An attempt alone proves nothing."""
    from . import handoff_refresh
    try:
        _, forms, doubtful = handoff_refresh._order_ids(store, seat.name, key['request'])
    except handoff_refresh._Unresolved:
        return False
    if doubtful is not None:
        return False
    found, use = handoff_refresh._order_use(seat.ship.runtime, forms)
    return (found == 'found' and use['phase'] == 'done' and use['seat'] == seat.name and use['order'] in forms
            and (key['handoff'] is None or use['handoff'] == key['handoff'])
            and handoff_refresh._handoff_proved(store, seat.name, use, forms)
            and (at := handoff_refresh.start_of(use)) is not None and since < at <= until)


def _cleared(service, seat, key, since, standing_request):
    """Under post admission, require positive evidence against this particular 'not started' report.

    A decided launch is a record of a start even if the seat has since stopped. A different pid, an absent
    journal or a newer unanswered request alone is no reason to withhold the desk's copy.
    """
    try:
        launched = seat.launched()
        if launched is not None and since < launched.when <= alarms.now():
            return 'later launch'
    except (OSError, ShipError, AttributeError, TypeError, ValueError):
        pass  # a counted start or a retired request can still be proved independently
    try:
        if _started(service.store, seat, key, since, alarms.now()):
            return 'counted start on this request'
        # Its report already closed the order in post before the refusal. Only the journal that owned
        # this request at the first alarm can prove that it was retired or armed in the meantime.
        if standing_request != key['request']:
            return None
        data = compaction.load(service.runtime, seat.name)
        if not data or data.get('error') or data['generation'] != key['generation']:
            return None
        request = service.store.get(standing_request)
        if (compaction._retired(data, request)
                and (data['request'] is None or compaction._request(seat.name, data) is not None)):
            return 'threshold request retired'
        attestation = data.get('attestation')
        if (not data.get('break') and data.get('ready') and attestation and data['ready'] == attestation['binding']
                and compaction._request(seat.name, data) == request and data.get('reserved') == key['handoff']):
            report = compaction.decode(attestation['report'])
            if report.id == key['report'] and report.re == key['request']:
                return 'same clearance armed'
    except (OSError, ShipError, AttributeError, KeyError, TypeError, ValueError):
        pass
    return None


def _notify(service, seat, channel, told, data):
    key, body, initial = reading(seat, told, data, service.store)
    up = service.systems_recipients(seat) if initial is None else None
    check = key and key['outcome'] in ('refused', 'stale', 'duplicate', 'custom')
    request = compaction._request(seat.name, data) if check and channel == 'break' and not data.get('error') else None

    def cleared(since, standing_request):
        return _cleared(service, seat, key, since, standing_request)

    alarms.notify(service, seat.name, False if initial is None else None, key, body, channel=channel, up=up,
                  initial=initial, accepts=lambda text: text == body,
                  escalation_cleared=cleared if check else None,
                  standing_request=request.id if request and request.id == key['request'] else None)


def step(service, seat):
    """The one wake for the compaction journal's standing outcome (channel 'break'), on the compactions pass."""
    if seat.session.human or not seat.spec.fresh_after_compactions:
        return
    try:
        data = compaction.load(service.runtime, seat.name)
    except ShipError:
        return  # the compaction status already says its journal cannot be read
    _notify(service, seat, 'break', data.get('break') if isinstance(data, dict) else None, data)


def requested(service, seat):
    """The one wake for the requested start journal's standing outcome (channel 'requested'), on its own pass."""
    from . import requested_start
    if seat.session.human:
        return
    try:
        data = requested_start.load(service.runtime, seat.name)
    except ShipError:
        return
    _notify(service, seat, 'requested', data.get('told'), data)
