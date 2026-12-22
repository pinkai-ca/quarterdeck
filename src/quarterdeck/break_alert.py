"""Wake a crew seat's requester, once, about its break after a clean handoff report; never a lifecycle decision.

The compaction tick records one standing outcome in the seat's journal (compaction._break): a threshold clearance or
an explicit attestation whose arming refused, a stale or doubled clearance, or, for a counted request, whether the
exact-turn decision proved its break. This step, on the same pass and at once, tells the requester through the alarm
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
    'held': ('{seat}: it is armed to start fresh at its break on request {request}, handoff {handoff}, but the gate '
             'holds it after its turn ended ({word}). It starts by itself if that clears before its next turn.'),
    'failed': ('{seat}: the ship\'s counted start on request {request}, handoff {handoff}, did not complete ({word}). '
               'Nothing is tried again by itself; check its state before it is started again.'),
}
TAIL = 'Choose its idle break under the ship\'s orders.'
FIXED = frozenset({'more than one report on its request', 'its handoff and report are not both in its last turn',
                   'its report does not name its open handoff', 'its request has another answer besides its one report',
                   'its counted start found its handoff stale', 'its counted start was refused',
                   'its counted start failed', 'the outcome of its counted start is unknown',
                   'its launch changed before its start was filed',
                   'its record cannot be read, so its break cannot be proved', 'its turn cannot be proved ended'})


def reading(seat, told, data, store):
    """(key, body, initial) for a journal's standing outcome TOLD, or (None, None, None) where none stands or it does
    not hold up against the store. DATA is the journal that holds it."""
    if not isinstance(told, dict) or told.get('outcome') not in WORDS:
        return None, None, None
    try:
        request = store.get(told['request'])
        report = store.get(told['report'])
        handoff = store.get(told['handoff']) if told.get('handoff') else None
    except (ShipError, KeyError, TypeError):
        return None, None, None
    issuer = told.get('issuer')
    if (request.kind != 'order' or request.to != seat.name or request.sender != issuer
            or (report.kind, report.sender, report.re) != ('report', seat.name, request.id)
            or handoff is not None and (handoff.kind, handoff.sender, handoff.to) != ('order', seat.name, seat.name)):
        return None, None, None
    word = told.get('word')
    if not isinstance(word, str) or not (word in compaction.ARM_UNCERTAINTIES or word in FIXED or _plain(word)
                                         or word == _act_words(seat, data, told)):
        word = 'not readable'
    if told['outcome'] in ('refused', 'held', 'failed') and handoff is None:
        return None, None, None
    body = WORDS[told['outcome']].format(seat=seat.name, word=word, request=request.id,
                                         handoff=handoff.id if handoff is not None else 'none')
    if told['outcome'] != 'held':
        body += ' ' + TAIL
    generation = data.get('generation') if isinstance(data, dict) else None
    key = dict(generation=generation, request=request.id, report=report.id,
               handoff=handoff.id if handoff is not None else None, outcome=told['outcome'], word=word)
    systems = {spec.name for spec in seat.ship.seats.values() if spec.role == 'systems'}
    initial = None if issuer == post.SHIP or issuer in systems else [issuer]
    return key, body, initial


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


def _plain(word: str) -> bool:
    """A fixed reason the ship itself words (an idle hold, a counted statement check): short, one line, no id."""
    marks = ('ord-', 'rep-', 'que-', 'ans-')
    return 0 < len(word) <= 160 and '\n' not in word and not any(mark in word for mark in marks)


def _notify(service, seat, channel, told, data):
    key, body, initial = reading(seat, told, data, service.store)
    up = service.systems_recipients(seat) if initial is None else None
    alarms.notify(service, seat.name, False if initial is None else None, key, body, channel=channel, up=up,
                  initial=initial, accepts=lambda text: text == body)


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
