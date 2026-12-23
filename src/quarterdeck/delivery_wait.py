"""Why a delivery first waits, and how its wait ends: one fixed word and the seconds since the message was posted.

Logging only: nothing here decides, delays or changes a delivery. The delivery records in memory what it decided
(note, note_attempt); the walk settles it after the seat's delivery has returned, outside every claim and admission
(settle), from what that pass already read: no reader scan of its own.

- A message's first wait before it is typed writes one line, event 'delivery-wait': its reason, a fixed word, and
  since_post. Once per message: the seat's wait journal (runtime/post/delivery-waits/SEAT.json) keeps it while it is
  active.
- Its end writes one line, event 'delivery-wait-end', with a fixed outcome word and since_post, only on a positive
  resolution: a final attempt result recorded for it (delivered, carried by a fresh start, replied, ...), a read
  receipt, a settled notice, or the delivery's own terminal decision. A withheld, unconfirmed, queued or pending
  attempt is not an end, and neither is a message no longer listed as waiting: a hold, a reservation or a successor's
  handoff only suppresses it for a while, and its wait stays active.
- No message id, text, subject or sender is logged, and no seat beyond the one the delivery line already names. A
  raw door reason or attempt result is never logged, only the fixed word it maps to.

The journal is written only when an entry is added or ended, before the lines are logged: a crash between the two
loses those lines, never repeats them. It holds active waits only, at most BOUND per seat; past that, a new wait is
not journaled or logged (one 'delivery-wait-bound' line per run and seat), and no active wait is ever dropped as
resolved. An unreadable journal logs nothing for its seat and is left as it is (one 'delivery-wait-journal' line per
run and seat).
"""
from datetime import datetime
import json

from . import durable

FOLDER = ('post', 'delivery-waits')
BOUND = 500
LIMIT = 256 * 1024

# The fixed reasons of a wait before the message is typed.
DOOR = {  # the door's own readings, by their exact constant words; anything else is classed by what clears it
    'current activity unknown': 'activity unknown',
    'working, program does not queue': 'working',
    'text in the box': 'box not empty',
    'no program in the pane': 'no program',
    'screen could not be captured': 'screen not captured',
    'box not found on the screen': 'box not found',
}
REASONS = frozenset({
    'activity unknown', 'working', 'box not empty', 'starting', 'capture busy', 'no program', 'screen not captured',
    'box not found', 'pool walled', 'interruption', 'needs a human', 'door closed',
    'seat busy', 'seat down', 'launch held', 'screening', 'hand order', 'program release', 'next conversation',
    'successor handoff', 'reserved', 'delivery hold', 'identity unproved', 'inventory incomplete', 'attempt holding',
    'withheld',
})
# The final attempt results, each to its own fixed outcome. Every other result (withheld, queued, blind, pending,
# unconfirmed, unacted, uncertain, none) can still wait, and ends nothing.
FINAL = {
    'delivered': 'delivered',
    'launch': 'carried by fresh start',
    'watch': 'delivered by watch',
    'replied': 'replied',
    'abandoned': 'abandoned',
    'not-in-closed-record': 'not in its record',
}
# The delivery's own terminal decisions, and the walk's positive filters.
ENDS = frozenset({*FINAL.values(), 'read in thread', 'settled'})


class Aside(dict):
    """What the walk's own read set aside, {message id: (word, posted)}. An end word (read in thread, settled) is
    kept only for a message whose wait is WATCHED (active), so a pass never collects every read message."""
    ENDS = frozenset({'read in thread', 'settled'})

    def __init__(self, watched=()):
        super().__init__()
        self.watched = frozenset(watched)


def watching(runtime, seat) -> Aside:
    """An Aside for the seat's active waits; an unreadable journal, or no runtime, watches nothing."""
    if runtime is None:
        return Aside()
    try:
        return Aside(load(runtime, seat))
    except (OSError, ValueError):
        return Aside()


def door_word(reading) -> str:
    """The fixed word for a closed door reading: its exact constant, else the class of what clears it."""
    from .door import CAPTURE_BUSY, PROVIDER_WAIT
    reason, clears = getattr(reading, 'reason', ''), getattr(reading, 'clears', '')
    if reason in DOOR:
        return DOOR[reason]
    if reason == PROVIDER_WAIT or getattr(reading, 'working', None) is True:
        return 'working'
    if reason == CAPTURE_BUSY:
        return 'capture busy'
    if clears == 'time' and (reason.startswith('starting') or reason.startswith('blank screen')):
        return 'starting'
    if clears == 'quota reset or another pool':
        return 'pool walled'
    if clears == 'dismissable':
        return 'interruption'
    if clears == 'needs a human':
        return 'needs a human'
    return 'door closed'


def _notes(service):
    return service.__dict__.setdefault('delivery_wait_notes', {})


def note(service, seat, message, word) -> None:
    """In memory only: this pass saw MESSAGE wait on WORD before it was typed. The first word in a pass stands."""
    try:
        if word in REASONS:
            _notes(service).setdefault(seat, {}).setdefault(message.id, ('wait', word, message.at))
    except Exception:
        pass  # a note never touches the delivery


def note_end(service, seat, message, outcome) -> None:
    """In memory only: the delivery itself decided MESSAGE's end (replied, settled)."""
    try:
        if outcome in ENDS:
            _notes(service).setdefault(seat, {})[message.id] = ('end', outcome, message.at)
    except Exception:
        pass


def note_attempt(service, seat, message, result) -> None:
    """In memory only: an attempt for MESSAGE closed with RESULT. Final, it ends the wait; withheld waits on."""
    if result in FINAL:
        note_end(service, seat, message, FINAL[result])
    elif result == 'withheld':
        note(service, seat, message, 'withheld')


def path(runtime, seat):
    return runtime.joinpath(*FOLDER, seat + '.json')


def load(runtime, seat) -> dict:
    """The seat's active waits: {message id: [reason, posted]}. Missing is empty; anything out of form raises."""
    try:
        with open(path(runtime, seat), 'rb') as handle:
            raw = handle.read(LIMIT + 1)
    except FileNotFoundError:
        return {}
    if len(raw) > LIMIT:
        raise ValueError('delivery wait journal too large')
    data = json.loads(raw)
    if not (isinstance(data, dict) and data.get('version') == 1 and isinstance(data.get('waits'), dict)):
        raise ValueError('delivery wait journal out of form')
    waits = data['waits']
    for key, value in waits.items():
        if not (isinstance(key, str) and isinstance(value, list) and len(value) == 2 and value[0] in REASONS
                and isinstance(value[1], str)):
            raise ValueError('delivery wait journal out of form')
        datetime.fromisoformat(value[1])
    return waits


def save(runtime, seat, waits) -> None:
    target = path(runtime, seat)
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, json.dumps(dict(version=1, waits=waits), sort_keys=True) + '\n')


def since(now, posted) -> int:
    moment = posted if isinstance(posted, datetime) else datetime.fromisoformat(posted)
    return max(0, int((now - moment).total_seconds()))


def _once(service, kind, seat, **fields) -> None:
    try:
        told = service.__dict__.setdefault('delivery_wait_told', set())
        if (kind, seat) not in told:
            told.add((kind, seat))
            service.log(kind, seat=seat, **fields)
    except Exception:
        pass  # a log that cannot be written changes nothing


def settle(service, seat, *, filtered=None, results=None) -> None:
    """After the seat's delivery has returned, outside every claim: end what positively resolved, then journal and
    log each first wait. FILTERED is what the walk's own read set aside, {message id: (word, posted)}; RESULTS its
    latest attempt results. Best effort: nothing here raises."""
    from . import post
    try:
        notes = _notes(service).pop(seat, {})
    except Exception:
        return
    if getattr(service, 'runtime', None) is None:
        return  # a service with no runtime of its own (a stand-in) keeps no journal
    filtered, results = filtered or {}, results or {}
    try:
        try:
            waits = load(service.runtime, seat)
        except (OSError, ValueError):
            _once(service, 'delivery-wait-journal', seat, state='unreadable')
            return
        now, ended, started = post.now(), [], []
        for identifier, (reason, posted) in list(waits.items()):
            kind, word, _ = notes.get(identifier, (None, None, None))
            filter_word = filtered.get(identifier, (None, None))[0]
            outcome = (word if kind == 'end' else FINAL.get(results.get(identifier))
                       or (filter_word if filter_word in ('read in thread', 'settled') else None))
            if outcome is not None:
                del waits[identifier]
                ended.append((outcome, since(now, posted)))
        waiting = [(identifier, word, at) for identifier, (kind, word, at) in notes.items() if kind == 'wait']
        waiting += [(identifier, word, at) for identifier, (word, at) in filtered.items()
                    if word in REASONS and identifier not in notes]
        full = False
        for identifier, word, at in waiting:
            if identifier in waits or FINAL.get(results.get(identifier)):
                continue
            if len(waits) >= BOUND:
                full = True
                continue
            posted = at.isoformat() if isinstance(at, datetime) else at
            waits[identifier] = [word, posted]
            started.append((word, since(now, posted)))
        if ended or started:
            save(service.runtime, seat, waits)  # persisted first: a crash before the lines loses them, never repeats
            for word, seconds in started:
                service.log('delivery-wait', seat=seat, reason=word, since_post=seconds)
            for word, seconds in ended:
                service.log('delivery-wait-end', seat=seat, outcome=word, since_post=seconds)
        if full:
            _once(service, 'delivery-wait-bound', seat, active=len(waits))
    except Exception as error:  # the delivery has already happened: logging never raises into it
        _once(service, 'error', seat, step='delivery-wait', error=type(error).__name__)
