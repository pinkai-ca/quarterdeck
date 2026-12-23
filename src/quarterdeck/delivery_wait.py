"""Why a delivery first waits, and how its wait ends: one fixed word and the seconds since the message was posted.

Logging only: nothing here decides, delays or changes a delivery, and nothing here raises into one. The walk reads the
seat's wait journal once before its delivery (watching); the delivery notes in memory what it decided, with the moment
it observed it (note, note_end, note_attempt); the walk settles both after the seat's delivery has returned, outside
every claim and admission (settle), from what that pass already read: no reader scan of its own.

- A message's first wait before it is typed writes one line, event 'delivery-wait': a fixed reason word and
  since_post, the whole seconds from the post to the moment the wait was observed. Once per message: the seat's wait
  journal (runtime/post/delivery-waits/SEAT.json) keeps it while it is active.
- Its end writes one line, event 'delivery-wait-end', with a fixed outcome and since_post to the moment the end was
  observed, only on a proved resolution: the delivery's own final attempt result in this pass; a final result recorded
  for it (delivered, replied, abandoned, delivered by watch, in a launch opening) read from a complete attempt
  inventory, at the moment that pass's read first observed it; a read or report receipt or a settled notice from the
  waiting read itself; or the delivery's own terminal decision (replied, settled). A withheld, unconfirmed,
  not-in-its-record, queued or pending attempt is no end, a result from an incomplete inventory proves nothing, and a
  message no longer listed as waiting has not ended: a hold, a reservation or a successor's handoff only suppresses it.
- No message id, text, subject or sender is logged, and no seat beyond the one the delivery line already names. A raw
  door reason, attempt result or exception is never logged, only fixed words.

The journal is written only when an entry is added or ended, before the lines are logged: a crash between the two loses
those lines, never repeats them. It holds active waits only, at most BOUND per seat and LIMIT bytes; past that a new
wait is not journaled or logged (one 'delivery-wait-bound' line per run and seat) and no active wait is dropped as
resolved. A journal out of form in any way (size, nesting, count, a field's type, a time without its zone) logs nothing
for its seat and is left as it is (one 'delivery-wait-journal' line per run and seat).
"""
from datetime import datetime
import json

from . import durable

FOLDER = ('post', 'delivery-waits')
# Every line this module logs; each is quiet, no work of the pass (service.QUIET_EVENTS).
EVENTS = ('delivery-wait', 'delivery-wait-end', 'delivery-wait-journal', 'delivery-wait-bound', 'delivery-wait-error')
BOUND = 500
LIMIT = 128 * 1024
KEY_LIMIT = 200
TIME_LIMIT = 64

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
# The attempt results that end a wait, each to its own fixed outcome. 'launch' is a fresh start's carriage or a resume
# opening's index line alike, so its word claims neither. Every other result (withheld, not-in-closed-record, which a
# later closed receipt can still settle, queued, blind, pending, unacted, uncertain, none) ends nothing.
FINAL = {
    'delivered': 'delivered',
    'replied': 'replied',
    'abandoned': 'abandoned',
    'watch': 'delivered by watch',
    'launch': 'in a launch opening',
}
READ = 'read or reported on'  # post.Store.read_ids: read whole, or a report on it by the seat
SETTLED = 'settled'
ENDS = frozenset({*FINAL.values(), READ, SETTLED})


class Aside(dict):
    """The seat's journal as read once for this pass, and what the walk's own waiting read set aside,
    {message id: (word, posted, seen)}, SEEN the moment that read set it aside. OBSERVED is the moment of the journal
    read, just after the attempt results it is settled with were read. An end word (READ, SETTLED) is kept only for a
    message whose wait is active (watched), so a pass never collects every read message."""
    ENDS = frozenset({READ, SETTLED})

    def __init__(self, waits=None, *, readable=True, observed=None):
        super().__init__()
        self.waits = dict(waits or {})
        self.watched = frozenset(self.waits)
        self.readable, self.observed = readable, observed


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


def _now():
    from . import post
    return post.now()


def _notes(service):
    return service.__dict__.setdefault('delivery_wait_notes', {})


def begin(service, seat) -> None:
    """A seat's notes belong to one pass: whatever an earlier pass left, after an error, is dropped."""
    try:
        _notes(service).pop(seat, None)
    except Exception:
        pass


def note(service, seat, message, word) -> None:
    """In memory only: MESSAGE waits on WORD before it is typed, observed now. The first word in a pass stands."""
    try:
        if isinstance(word, str) and word in REASONS:
            _notes(service).setdefault(seat, {}).setdefault(message.id, ('wait', word, message.at, _now()))
    except Exception:
        pass  # a note never touches the delivery


def note_end(service, seat, message, outcome) -> None:
    """In memory only: the delivery itself decided MESSAGE's end (replied, settled, a final attempt), observed now."""
    try:
        if isinstance(outcome, str) and outcome in ENDS:
            _notes(service).setdefault(seat, {})[message.id] = ('end', outcome, message.at, _now())
    except Exception:
        pass


def note_attempt(service, seat, message, result) -> None:
    """In memory only: an attempt for MESSAGE closed with RESULT. Final, it ends the wait; withheld waits on."""
    if isinstance(result, str) and result in FINAL:
        note_end(service, seat, message, FINAL[result])
    elif result == 'withheld':
        note(service, seat, message, 'withheld')


def path(runtime, seat):
    return runtime.joinpath(*FOLDER, seat + '.json')


def _aware(text):
    if not isinstance(text, str) or len(text) > TIME_LIMIT:
        raise ValueError('time')
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError('time without its zone')
    return moment


def load(runtime, seat) -> dict:
    """The seat's active waits, {message id: [reason, posted]}. Missing is empty. Anything out of form raises
    ValueError, and only ValueError: size, nesting, count, a field's type or a time without its zone."""
    try:
        with open(path(runtime, seat), 'rb') as handle:
            raw = handle.read(LIMIT + 1)
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise ValueError('unreadable') from error
    try:
        if len(raw) > LIMIT:
            raise ValueError('too large')
        data = json.loads(raw)
        if (type(data) is not dict or set(data) != {'version', 'waits'} or type(data['version']) is not int
                or data['version'] != 1):  # the integer 1: never true, never 1.0
            raise ValueError('out of form')
        return _checked(data['waits'])
    except ValueError:
        raise
    except Exception as error:  # nesting too deep, a field of the wrong type: out of form, by one class
        raise ValueError('out of form') from error


def _checked(waits):
    """The waits in the one form load accepts and save writes, or ValueError."""
    if type(waits) is not dict or len(waits) > BOUND:
        raise ValueError('out of form')
    for key, value in waits.items():
        if (type(key) is not str or not 0 < len(key) <= KEY_LIMIT or type(value) is not list or len(value) != 2
                or type(value[0]) is not str or value[0] not in REASONS):
            raise ValueError('out of form')
        _aware(value[1])
    return waits


def save(runtime, seat, waits) -> None:
    """Written whole, in the same form and limits it is read by, so nothing published is refused on the next read;
    out of form or past them, nothing is written (ValueError)."""
    _checked(waits)
    text = json.dumps(dict(version=1, waits=waits), sort_keys=True) + '\n'
    if len(text.encode()) > LIMIT:
        raise ValueError('past the bound')
    target = path(runtime, seat)
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, text)


def watching(runtime, seat) -> Aside:
    """The one read of the seat's journal for this pass, before its delivery. Never raises: a journal out of form is an
    unreadable Aside, which settle reports once and never writes over."""
    try:
        observed = _now()
    except Exception:
        observed = None
    if runtime is None:
        return Aside(readable=False, observed=observed)
    try:
        return Aside(load(runtime, seat), observed=observed)
    except Exception:
        return Aside(readable=False, observed=observed)


def since(observed, posted) -> int:
    moment = posted if isinstance(posted, datetime) else _aware(posted)
    return max(0, int((observed - moment).total_seconds()))


def _once(service, kind, seat, **fields) -> None:
    try:
        told = service.__dict__.setdefault('delivery_wait_told', set())
        if (kind, seat) not in told:
            told.add((kind, seat))
            service.log(kind, seat=seat, **fields)
    except Exception:
        pass  # a log that cannot be written changes nothing


def settle(service, seat, *, aside=None, results=None, complete=False) -> None:
    """After the seat's delivery has returned, outside every claim: end what is proved resolved, then journal and log
    each first wait. ASIDE is this pass's one journal read and what its waiting read set aside; RESULTS the latest
    attempt results that read used, trusted only when COMPLETE, the completeness of that same selection. Never raises."""
    try:
        notes = _notes(service).pop(seat, {})
    except Exception:
        return
    if getattr(service, 'runtime', None) is None:
        return  # a service with no runtime of its own (a stand-in) keeps no journal
    try:
        if aside is None:
            aside = watching(service.runtime, seat)
        if not aside.readable:
            _once(service, 'delivery-wait-journal', seat, state='unreadable')
            return
        results = results if complete and results is not None else {}
        waits = dict(aside.waits)
        if not notes and not waits and not any(entry[0] in REASONS for entry in aside.values()):
            return
        ended, started, done = [], [], set()
        for identifier, (reason, posted) in list(waits.items()):
            kind, word, _, seen = notes.get(identifier, (None, None, None, None))
            filter_word, _, filter_seen = aside.get(identifier, (None, None, None))
            if kind == 'end':
                outcome, observed = word, seen
            elif results.get(identifier) in FINAL:
                outcome, observed = FINAL[results[identifier]], aside.observed  # first observed with this pass's results
            elif filter_word in Aside.ENDS:
                outcome, observed = filter_word, filter_seen
            else:
                continue
            del waits[identifier]
            done.add(identifier)
            ended.append((outcome, since(observed, posted)))
        candidates = [(identifier, word, at, seen) for identifier, (kind, word, at, seen) in notes.items()
                      if kind == 'wait']
        candidates += [(identifier, word, at, seen) for identifier, (word, at, seen) in aside.items()
                       if word in REASONS and identifier not in notes]
        full = False
        for identifier, word, at, observed in candidates:
            if (identifier in waits or identifier in done or results.get(identifier) in FINAL
                    or notes.get(identifier, ('',))[0] == 'end'):
                continue
            if len(waits) >= BOUND:
                full = True
                continue
            posted = at.isoformat() if isinstance(at, datetime) else at
            waits[identifier] = [word, posted]
            started.append((word, since(observed, posted)))
        if ended or started:
            try:
                save(service.runtime, seat, waits)  # first: a crash before the lines loses them, never repeats them
            except ValueError:
                _once(service, 'delivery-wait-bound', seat, active=len(aside.waits))
                return
            for word, seconds in started:
                service.log('delivery-wait', seat=seat, reason=word, since_post=seconds)
            for word, seconds in ended:
                service.log('delivery-wait-end', seat=seat, outcome=word, since_post=seconds)
        if full:
            _once(service, 'delivery-wait-bound', seat, active=len(waits))
    except Exception:  # the delivery has already happened: logging never raises into it, nor names an exception
        _once(service, 'delivery-wait-error', seat, step='settle')
