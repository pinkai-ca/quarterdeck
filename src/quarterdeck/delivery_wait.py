"""Why a delivery first waits, and how its wait ends: one fixed word and the seconds since the message was posted.

Logging only: nothing here decides, delays or changes a delivery, and nothing here raises into one. It costs the
delivery walk nothing on disk: no journal or log I/O of this module sits between one seat's delivery and the next.

- During the walk, memory only. The waiting read is told which of the seat's waits are active from an index kept in
  memory (observe), and sets aside its own words with the moment it saw them (post._waiting, contained there). The
  delivery notes waits and ends with the moment it saw them (note, note_end, note_attempt). After the seat, the walk
  folds that visit into the pass's record (visit): what was set aside, and the final attempt results of the seat's
  active and noted messages from a complete inventory. A seat visited twice in a pass (a drain between seats) adds to
  the same record: a first wait stays first, and an end follows it.
- After the walk's last seat, outside every claim and admission, one step (flush, by the walk decorator on
  Service.deliveries) reads the journal of each seat that has something to settle, writes only what changed and
  appends the lines. A seat with nothing deferred and no open entry is not touched at all. A walk entered inside
  another (a drain between seats) never flushes; the outer walk does, after its own last seat. A drain on its own
  flushes after its seat.
- A first wait writes one line, event 'delivery-wait': a fixed reason word and since_post, the whole seconds from the
  post to the moment the wait was observed. Once per message: the seat's journal (runtime/post/delivery-waits/SEAT.json)
  keeps it while it is active, and is removed when its last entry closes.
- An end writes one line, event 'delivery-wait-end', a fixed outcome and since_post to the moment the end was observed,
  only on a proved resolution: the delivery's own final attempt in the pass; a final result recorded for it
  (delivered, replied, abandoned, delivered by watch, in a launch opening) read from a complete attempt inventory, at
  the moment that inventory was read; a read or report receipt or a settled notice from the waiting read itself; or
  the delivery's own terminal decision (replied, settled). A withheld, unconfirmed, not-in-its-record, queued or
  pending attempt is no end, a result from an incomplete inventory proves nothing, and a message no longer listed as
  waiting has not ended: a hold, a reservation or a successor's handoff only suppresses it.
- No message id, text, subject or sender is logged, and no seat beyond the one the delivery line already names; never
  a raw door reason, attempt result or exception. Every line is quiet: no work of the pass (service.QUIET_EVENTS).

The index of active waits is found once per service run, at its first flush: one listing of the folder, and a read of
each journal there (each is a seat with open entries). Until then, in the first pass after a restart, an end found only
by the waiting read or by a recorded result is first observed by a later pass. The journal is written before its lines:
a crash between them loses those lines, never repeats them. At most BOUND entries and LIMIT bytes a seat; past that a
new wait is not journaled or logged (one 'delivery-wait-bound' line per run and seat) and no active wait is dropped as
resolved. A journal out of form in any way is left as it is and not read again in that run (one 'delivery-wait-journal'
line per run and seat). A slow flush can delay only the next pass, never a delivery of the pass that produced it; what
a crash or an overload before the flush loses is the pass's lines, and a still-waiting message is noted again later.
"""
from datetime import datetime
import functools
import json
import os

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
    """What one waiting read set aside, {message id: (word, posted, seen)}, SEEN the moment it set it aside. WATCHED
    is the seat's active waits, from memory: an end word (READ, SETTLED) is kept only for them, so a pass never collects
    every read message. OBSERVED is the moment just after the attempt results this visit is settled with were read."""
    ENDS = frozenset({READ, SETTLED})

    def __init__(self, watched=(), observed=None):
        super().__init__()
        self.watched, self.observed = frozenset(watched), observed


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


# -- the pass, in memory ------------------------------------------------------------------------------------------

def _state(service):
    return service.__dict__


def _record(service, seat):
    """The pass's record for SEAT: notes {id: {'wait': (word, at, seen), 'end': (...)}}, aside {id: (word, at, seen)},
    results {id: (result, seen)} from complete inventories only."""
    records = _state(service).setdefault('delivery_wait_pass', {})
    return records.setdefault(seat, dict(notes={}, aside={}, results={}))


def _active(service, seat):
    return _state(service).setdefault('delivery_wait_active', {}).get(seat, frozenset())


def start_pass(service) -> None:
    """An outermost walk begins: whatever a pass that failed before its flush left is dropped."""
    try:
        _state(service).pop('delivery_wait_pass', None)
    except Exception:
        pass


def note(service, seat, message, word) -> None:
    """In memory only: MESSAGE waits on WORD before it is typed, observed now. The first wait in a pass stands."""
    try:
        if isinstance(word, str) and word in REASONS:
            _record(service, seat)['notes'].setdefault(message.id, {}).setdefault(
                'wait', (word, message.at, _now()))
    except Exception:
        pass  # a note never touches the delivery


def note_end(service, seat, message, outcome) -> None:
    """In memory only: the delivery itself decided MESSAGE's end (replied, settled, a final attempt), observed now."""
    try:
        if isinstance(outcome, str) and outcome in ENDS:
            _record(service, seat)['notes'].setdefault(message.id, {}).setdefault(
                'end', (outcome, message.at, _now()))
    except Exception:
        pass


def note_attempt(service, seat, message, result) -> None:
    """In memory only: an attempt for MESSAGE closed with RESULT. Final, it ends the wait; withheld waits on."""
    if isinstance(result, str) and result in FINAL:
        note_end(service, seat, message, FINAL[result])
    elif result == 'withheld':
        note(service, seat, message, 'withheld')


def observe(service, seat) -> Aside:
    """For the seat's waiting read, from memory only: its active waits, and the moment now. Never raises."""
    try:
        return Aside(_active(service, seat), _now())
    except Exception:
        return Aside()


def visit(service, seat, aside, results, complete) -> None:
    """In memory only, after the seat's delivery: fold this visit into the pass's record. A result counts only from a
    complete inventory, and only for the seat's active and noted messages: never a rescan. Never raises."""
    try:
        record = _record(service, seat)
        if aside is not None:
            for identifier, entry in aside.items():
                record['aside'].setdefault(identifier, entry)
        if complete and results is not None:
            seen = aside.observed if aside is not None and aside.observed is not None else _now()
            for identifier in _active(service, seat) | set(record['notes']) | set(record['aside']):
                result = results.get(identifier)
                if isinstance(result, str) and result in FINAL:
                    record['results'].setdefault(identifier, (result, seen))
    except Exception:
        pass


def walk(method):
    """Service.deliveries: the outermost walk flushes the pass after its last seat, outside every claim; a walk inside
    it (a drain between seats) adds to the same pass and never flushes."""
    @functools.wraps(method)
    def walking(service, *args, **kwargs):
        try:
            depth = _state(service).get('delivery_wait_depth', 0)
            if depth == 0:
                start_pass(service)
            _state(service)['delivery_wait_depth'] = depth + 1
        except Exception:
            depth = None
        try:
            return method(service, *args, **kwargs)
        finally:
            if depth is not None:
                try:
                    _state(service)['delivery_wait_depth'] = depth
                except Exception:
                    depth = None
            if depth == 0:
                flush(service)
    return walking


# -- the journal --------------------------------------------------------------------------------------------------

def path(runtime, seat):
    return runtime.joinpath(*FOLDER, seat + '.json')


def _aware(text):
    if not isinstance(text, str) or len(text) > TIME_LIMIT:
        raise ValueError('time')
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError('time without its zone')
    return moment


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


def save(runtime, seat, waits) -> None:
    """Written whole, in the same form and limits it is read by; an empty journal is removed, so a seat whose last entry
    closed is never touched again. Out of form or past the limits, nothing is written (ValueError)."""
    target = path(runtime, seat)
    if not waits:
        try:
            os.unlink(target)
        except FileNotFoundError:
            pass
        return
    _checked(waits)
    text = json.dumps(dict(version=1, waits=waits), sort_keys=True) + '\n'
    if len(text.encode()) > LIMIT:
        raise ValueError('past the bound')
    target.parent.mkdir(parents=True, exist_ok=True)
    durable.replace_file(target, text)


def since(observed, posted) -> int:
    moment = posted if isinstance(posted, datetime) else _aware(posted)
    return max(0, int((observed - moment).total_seconds()))


def _once(service, kind, seat, **fields) -> None:
    try:
        told = _state(service).setdefault('delivery_wait_told', set())
        if (kind, seat) not in told:
            told.add((kind, seat))
            service.log(kind, seat=seat, **fields)
    except Exception:
        pass  # a log that cannot be written changes nothing


def _discover(service, runtime) -> None:
    """Once per service run: the seats with open entries, from one listing of the folder and a read of each journal
    there. A journal out of form is left as it is and not read again in this run."""
    state = _state(service)
    state['delivery_wait_found'] = True
    active, unreadable = state.setdefault('delivery_wait_active', {}), state.setdefault('delivery_wait_unreadable', set())
    try:
        names = os.listdir(runtime.joinpath(*FOLDER))
    except FileNotFoundError:
        return
    for name in names:
        if not name.endswith('.json') or name.startswith('.'):
            continue
        seat = name[:-len('.json')]
        try:
            active[seat] = frozenset(load(runtime, seat))
        except ValueError:
            unreadable.add(seat)


def flush(service) -> None:
    """After the walk's last seat, outside every claim: for each seat with something to settle, read its journal, end
    what is proved resolved, journal each first wait, write what changed, then log. Never raises."""
    try:
        records = _state(service).pop('delivery_wait_pass', {})
    except Exception:
        return
    runtime = getattr(service, 'runtime', None)
    if runtime is None or not records:
        return  # a stand-in with no runtime of its own keeps no journal; an empty pass touches nothing
    try:
        if not _state(service).get('delivery_wait_found'):
            _discover(service, runtime)
    except Exception:
        _once(service, 'delivery-wait-error', '', step='discover')
    for seat, record in records.items():
        try:
            _settle(service, runtime, seat, record)
        except Exception:  # one seat's settling never keeps another's, nor names an exception
            _once(service, 'delivery-wait-error', seat, step='settle')


def _settle(service, runtime, seat, record) -> None:
    state = _state(service)
    notes, aside, results = record['notes'], record['aside'], record['results']
    active = state.setdefault('delivery_wait_active', {}).get(seat, frozenset())

    def end_of(identifier):
        found = notes.get(identifier, {}).get('end')
        if found is not None:
            return found[0], found[2]
        if identifier in results:
            result, seen = results[identifier]
            return FINAL[result], seen
        entry = aside.get(identifier)
        if entry is not None and entry[0] in Aside.ENDS:
            return entry[0], entry[2]
        return None

    waits_noted = {identifier: note_['wait'] for identifier, note_ in notes.items() if 'wait' in note_}
    waits_noted.update({identifier: entry for identifier, entry in aside.items()
                        if entry[0] in REASONS and identifier not in waits_noted})
    starting = [identifier for identifier in waits_noted if identifier not in active]
    ending = [identifier for identifier in active if end_of(identifier) is not None]
    if not starting and not ending:
        return  # nothing to settle: no journal read, no write, no line
    if seat in state.setdefault('delivery_wait_unreadable', set()):
        _once(service, 'delivery-wait-journal', seat, state='unreadable')
        return
    try:
        waits = load(runtime, seat)
    except ValueError:
        state['delivery_wait_unreadable'].add(seat)
        _once(service, 'delivery-wait-journal', seat, state='unreadable')
        return
    started, ended, full = [], [], False
    for identifier in sorted(waits_noted, key=lambda key: waits_noted[key][2]):  # in the order they were observed
        if identifier in waits:
            continue
        word, at, seen = waits_noted[identifier]
        end = end_of(identifier)
        if end is not None and end[1] < seen:
            continue  # ended before this wait was seen: not a wait of this message
        if len(waits) >= BOUND:
            full = True
            continue
        posted = at.isoformat() if isinstance(at, datetime) else at
        started.append((word, since(seen, posted)))
        if end is not None:  # a first wait and its end in the same pass: both lines, in that order
            ended.append((end[0], since(end[1], posted)))
        else:
            waits[identifier] = [word, posted]
    for identifier, (reason, posted) in list(waits.items()):
        end = end_of(identifier)
        if end is not None and identifier in active:
            del waits[identifier]
            ended.append((end[0], since(end[1], posted)))
    if started or ended:
        try:
            save(runtime, seat, waits)  # first: a crash before the lines loses them, never repeats them
        except ValueError:
            _once(service, 'delivery-wait-bound', seat, active=len(waits))
            return
        state['delivery_wait_active'][seat] = frozenset(waits)
        for word, seconds in started:
            service.log('delivery-wait', seat=seat, reason=word, since_post=seconds)
        for word, seconds in ended:
            service.log('delivery-wait-end', seat=seat, outcome=word, since_post=seconds)
    if full:
        _once(service, 'delivery-wait-bound', seat, active=len(waits))
