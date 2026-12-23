"""Why a delivery first waits, and how its wait ends: one fixed word and the seconds since the message was posted.

Logging only: nothing here decides, delays or changes a delivery, and nothing here raises into one. It costs the
delivery walk nothing on disk: no journal or log I/O of this module sits between one seat's delivery and the next.

- During the walk, memory only. Every path keeps its observations in the pass's one record per seat, each with its
  moment and its place in the order of observation: the waiting read, told from memory which waits to watch (the
  seat's active ones and those this pass has already noted for it), sets aside its words (post._waiting, contained
  there, through Aside.update); the delivery notes waits and ends (note, note_end, note_attempt); after the seat, a
  final attempt result from a complete inventory ends an active or retained wait (visit). A message keeps its first
  wait and its first proved end independently, whichever path saw them and on whichever visit, so a seat visited twice
  in a pass (a drain between seats) loses neither. New waits take at most BOUND places a seat per pass, and ends of
  messages neither active nor retained another BOUND; past them an observation is only counted, and an active or
  retained message always keeps its end.
- A closing report ends a wait too. Before it sets anything aside, the waiting read hands its scope the complete reply
  index it already holds, by reference (Aside.closure; none from an incomplete reading). The pass keeps the first and
  the latest such reading of a seat (Closure), and asks it only about the messages that matter: a message it sets
  aside that this same reading shows closed is no wait at all and takes no place; at the flush, an open entry or a
  wait of this pass that a kept reading shows closed ends, 'closed by its report', timed at that reading and placed in
  the order of observation, so a wait seen before its order closed logs both lines. An order is closed by its
  addressee's report; an acknowledgment, another seat's report or a message the reading does not hold ends nothing.
  This needs no attempt, so a seat's own handoff, set aside before any reply is looked at, still ends when its
  report is filed; and it is the flush's own matching, so the first flush after a restart settles every closed entry
  of a seat its walk visited, however quiet the pass.
- After the walk's last seat, outside every claim and admission, one step (flush, by the walk decorator on
  Service.deliveries) reads the journal of each seat that has something to settle (the first flush of a run reuses the
  read it found it with), writes it only if it changed and appends the lines; a wait and its end in one pass log both
  lines and write nothing. A count of what the walk's bounds left out is said there too, once a run and seat. A seat with nothing deferred and no open entry is not touched at all. A walk entered inside
  another (a drain between seats) never flushes; the outer walk does, after its own last seat. A drain on its own
  flushes after its seat.
- A first wait writes one line, event 'delivery-wait': a fixed reason word and since_post, the whole seconds from the
  post to the moment the wait was observed. Once per message: the seat's journal (runtime/post/delivery-waits/SEAT.json)
  keeps it while it is active, and is removed when its last entry closes.
- An end writes one line, event 'delivery-wait-end', a fixed outcome and since_post to the moment the end was observed,
  only on a proved resolution: the delivery's own final attempt in the pass; a final result recorded for it
  (delivered, replied, abandoned, delivered by watch, in a launch opening) read from a complete attempt inventory, at
  the moment that inventory was read; a read or report receipt or a settled notice from the waiting read itself; or
  the delivery's own terminal decision (replied, settled); or an order's closing report by its addressee (closed by its
  report, below). A withheld, unconfirmed, not-in-its-record, queued or
  pending attempt is no end, a result from an incomplete inventory proves nothing, and a message no longer listed as
  waiting has not ended: a hold, a reservation or a successor's handoff only suppresses it.
- No message id, text, subject or sender is logged, and no seat beyond the one the delivery line already names; never
  a raw door reason, attempt result or exception. Every line is quiet: no work of the pass (service.QUIET_EVENTS).

The index of active waits is found once per service run, at its first flush: one listing of the folder, and a read of
each journal there (each is a seat with open entries). Until then, in the first pass after a restart, an end found only
by the waiting read's receipts or by a recorded result is first observed by a later pass; a closing report is not,
since the flush matches it against the entries it has just found. The journal is written before its lines:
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
CLOSED = 'closed by its report'  # an order the seat itself reported on, in a complete reply reading (Closure)
ENDS = frozenset({*FINAL.values(), READ, SETTLED, CLOSED})


class Closure:
    """One complete reply reading a waiting read already made, by reference: the seat's own messages and the reply
    index of that same reading, SEEN its moment and ORDER its place in the order of observation. Asked in memory only,
    and only for the messages that matter (a wait of this pass or an open entry): never a store call, never a scan of
    every report. An order is closed by its addressee's report (law: open-until-closed); an acknowledgment, another
    seat's report, a message of another kind or one this reading does not hold proves nothing."""
    __slots__ = ('seat', 'messages', 'replies', 'seen', 'order', '_orders')

    def __init__(self, seat, messages, replies, seen, order):
        self.seat, self.messages, self.replies, self.seen, self.order = seat, messages, replies, seen, order
        self._orders = None

    def closes(self, identifier) -> bool:
        try:
            if not any(reply.kind == 'report' and reply.sender == self.seat and reply.re == identifier
                       for reply in self.replies.get(identifier, ())):
                return False
            if self._orders is None:  # only once a report is found: an open entry costs one lookup
                self._orders = frozenset(message.id for message in self.messages
                                         if message.kind == 'order' and message.to == self.seat)
            return identifier in self._orders
        except Exception:
            return False


class Aside(dict):
    """What one waiting read set aside, {message id: (word, posted, seen)}, SEEN the moment it set it aside. WATCHED
    is the seat's active waits and the waits this pass has already noted for it, from memory: an end word (READ,
    SETTLED) is kept only for them, so a pass never collects every read message. OBSERVED is the moment just after the
    attempt results this visit is settled with were read. Given its service and seat, each entry is kept in the pass's
    record the moment the read sets it aside (update), in that order, within the walk's bounds."""
    ENDS = frozenset({READ, SETTLED})

    def __init__(self, watched=(), observed=None, *, service=None, seat=None):
        super().__init__()
        self.watched, self.observed = frozenset(watched), observed
        self._service, self._seat = service, seat
        self._closure = None

    def closure(self, messages, replies) -> None:
        """The read's own complete reply reading (post._waiting gives it before it sets anything aside), kept by
        reference in the pass's record for the flush; a wait it already proves closed is not kept as a wait."""
        if self._service is not None:
            self._closure = _closure(self._service, self._seat, messages, replies)

    def update(self, pairs=(), **kwargs):
        for identifier, entry in (pairs.items() if isinstance(pairs, dict) else pairs):
            kept = True
            if self._service is not None:
                word, at, seen = entry
                end = word in Aside.ENDS
                if not end and self._closure is not None and self._closure.closes(identifier):
                    continue  # closed in this same reading: no wait of it, and no place taken (flush ends an entry)
                kept = _keep(self._service, self._seat, identifier, 'end' if end else 'wait', word, at, seen)
            if kept and identifier not in self and len(self) < 2 * BOUND:
                dict.__setitem__(self, identifier, entry)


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
    """The pass's record for SEAT: obs {id: {'wait': (word, at, seen, order), 'end': (...)}}, each the first of its kind
    observed in this pass, by every path; and its bounds' counts: waits new to the seat, ends of messages neither active
    nor retained, and what overflowed."""
    records = _state(service).setdefault('delivery_wait_pass', {})
    return records.setdefault(seat, dict(obs={}, waits=0, ends=0, overflow=0, closure=[]))


def _active(service, seat):
    return _state(service).setdefault('delivery_wait_active', {}).get(seat, frozenset())


def _order(service):
    state = _state(service)
    state['delivery_wait_order'] = state.get('delivery_wait_order', 0) + 1
    return state['delivery_wait_order']


def _keep(service, seat, identifier, kind, word, at, seen) -> bool:
    """Keep one observation in the pass's record, in memory: the first wait and the first proved end of a message, each
    independently, with its own moment and its place in the order of observation. A message new to the seat takes one
    of BOUND places for waits, an end of a message neither active nor retained one of BOUND places for ends; past them
    it is counted, not kept. An active or retained message always keeps its end. Never raises."""
    try:
        if kind == 'wait' and not (isinstance(word, str) and word in REASONS):
            return False
        if kind == 'end' and not (isinstance(word, str) and word in ENDS):
            return False
        record = _record(service, seat)
        found = record['obs'].get(identifier)
        if found is None:
            active = identifier in _active(service, seat)
            if not active:
                count = 'waits' if kind == 'wait' else 'ends'
                if record[count] >= BOUND:
                    record['overflow'] += 1
                    return False
                record[count] += 1
            found = record['obs'][identifier] = {}
        if kind not in found:
            found[kind] = (word, at, seen, _order(service))
        return True
    except Exception:
        return False


def _closure(service, seat, messages, replies):
    """Keep one waiting read's complete reply reading in the pass's record, by reference: the first of the pass and
    the latest, two at most a seat, so a closure is timed at the first reading that shows it within a visit or two.
    Never raises; None when it cannot be kept."""
    try:
        found = Closure(seat, messages, replies, _now(), _order(service))
        kept = _record(service, seat).setdefault('closure', [])
        if len(kept) < 2:
            kept.append(found)
        else:
            kept[1] = found
        return found
    except Exception:
        return None


def _closed(record, identifier):
    """The end a closing report proves for IDENTIFIER, from the first kept reading that shows it, or None."""
    for found in record.get('closure', ()):
        if found.closes(identifier):
            return CLOSED, None, found.seen, found.order
    return None


def start_pass(service) -> None:
    """An outermost walk begins: whatever a pass that failed before its flush left is dropped."""
    try:
        _state(service).pop('delivery_wait_pass', None)
    except Exception:
        pass


def note(service, seat, message, word) -> None:
    """In memory only: MESSAGE waits on WORD before it is typed, observed now."""
    try:
        _keep(service, seat, message.id, 'wait', word, message.at, _now())
    except Exception:
        pass  # a note never touches the delivery


def note_end(service, seat, message, outcome) -> None:
    """In memory only: the delivery itself decided MESSAGE's end (replied, settled, a final attempt), observed now."""
    try:
        _keep(service, seat, message.id, 'end', outcome, message.at, _now())
    except Exception:
        pass


def note_attempt(service, seat, message, result) -> None:
    """In memory only: an attempt for MESSAGE closed with RESULT. Final, it ends the wait; withheld waits on."""
    if isinstance(result, str) and result in FINAL:
        note_end(service, seat, message, FINAL[result])
    elif result == 'withheld':
        note(service, seat, message, 'withheld')


def _retained(service, seat):
    try:
        return frozenset(identifier for identifier, found in _record(service, seat)['obs'].items() if 'wait' in found)
    except Exception:
        return frozenset()


def observe(service, seat) -> Aside:
    """For the seat's waiting read, from memory only: what it watches (its active waits and the waits this pass has
    noted for it), the moment now, and the pass's record to keep its entries in. Never raises."""
    try:
        return Aside(_active(service, seat) | _retained(service, seat), _now(), service=service, seat=seat)
    except Exception:
        return Aside()


def visit(service, seat, aside, results, complete) -> None:
    """In memory only, after the seat's delivery: a final attempt result from a complete inventory ends the wait of an
    active or retained message, at the moment that inventory was read. Never a rescan. Never raises."""
    try:
        if not complete or results is None:
            return
        seen = aside.observed if aside is not None and aside.observed is not None else _now()
        for identifier in _active(service, seat) | _retained(service, seat):
            result = results.get(identifier)
            if isinstance(result, str) and result in FINAL:
                _keep(service, seat, identifier, 'end', FINAL[result], None, seen)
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


def _once(service, kind, seat, *, key=None, **fields) -> None:
    try:
        told = _state(service).setdefault('delivery_wait_told', set())
        if (key or kind, seat) not in told:
            told.add((key or kind, seat))
            service.log(kind, seat=seat, **fields)
    except Exception:
        pass  # a log that cannot be written changes nothing


def _discover(service, runtime) -> None:
    """Once per service run: the seats with open entries, from one listing of the folder and a read of each journal
    there, kept for this flush so a journal settled in it is not read twice. A journal out of form is left as it is and
    not read again in this run."""
    state = _state(service)
    state['delivery_wait_found'] = True
    active, unreadable = state.setdefault('delivery_wait_active', {}), state.setdefault('delivery_wait_unreadable', set())
    cache = state.setdefault('delivery_wait_read', {})
    try:
        names = os.listdir(runtime.joinpath(*FOLDER))
    except FileNotFoundError:
        return
    for name in names:
        if not name.endswith('.json') or name.startswith('.'):
            continue
        seat = name[:-len('.json')]
        try:
            waits = load(runtime, seat)
        except ValueError:
            unreadable.add(seat)
            continue
        active[seat], cache[seat] = frozenset(waits), waits


def flush(service) -> None:
    """After the walk's last seat, outside every claim: for each seat with something to settle, read its journal, end
    what is proved resolved, journal each first wait, write only what changed, then log. Never raises."""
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
    try:
        for seat, record in records.items():
            try:
                _settle(service, runtime, seat, record)
            except Exception:  # one seat's settling never keeps another's, nor names an exception
                _once(service, 'delivery-wait-error', seat, step='settle')
            if record['overflow']:  # the walk's bound, said after it
                _once(service, 'delivery-wait-bound', seat, key='walk-bound', dropped=record['overflow'])
    finally:
        _state(service).pop('delivery_wait_read', None)


def _settle(service, runtime, seat, record) -> None:
    state = _state(service)
    obs = record['obs']
    active = state.setdefault('delivery_wait_active', {}).get(seat, frozenset())
    ends = {identifier: found['end'] for identifier, found in obs.items() if 'end' in found}
    if record.get('closure'):  # only the messages that matter: an open entry and a wait of this pass
        for identifier in active | {identifier for identifier, found in obs.items() if 'wait' in found}:
            closed = _closed(record, identifier)
            if closed is not None and (identifier not in ends or closed[3] < ends[identifier][3]):
                ends[identifier] = closed  # each message keeps its first proved end
    starting = sorted((identifier for identifier, found in obs.items() if 'wait' in found and identifier not in active),
                      key=lambda identifier: obs[identifier]['wait'][3])  # in the order they were observed
    ending = sorted((identifier for identifier in active if identifier in ends),
                    key=lambda identifier: (ends[identifier][3], identifier))
    if not starting and not ending:
        return  # nothing to settle: no journal read, no write, no line
    if seat in state.setdefault('delivery_wait_unreadable', set()):
        _once(service, 'delivery-wait-journal', seat, state='unreadable')
        return
    cached = state.get('delivery_wait_read', {}).pop(seat, None)
    try:
        waits = dict(cached) if cached is not None else load(runtime, seat)
    except ValueError:
        state['delivery_wait_unreadable'].add(seat)
        _once(service, 'delivery-wait-journal', seat, state='unreadable')
        return
    initial = dict(waits)
    started, ended, full = [], [], False
    closing = []
    for identifier in ending:  # first: an end frees its place for a new wait
        if identifier not in waits:
            continue
        end = ends[identifier]
        posted = waits.pop(identifier)[1]
        closing.append((end[0], since(end[2], posted)))
    for identifier in starting:
        if identifier in waits:
            continue
        word, at, seen, order = obs[identifier]['wait']
        end = ends.get(identifier)
        if end is not None and end[3] < order:
            continue  # ended (or closed) before this wait was observed: not a wait of this message
        if end is None and len(waits) >= BOUND:
            full = True  # no place for one more open entry
            continue
        posted = at.isoformat() if isinstance(at, datetime) else at
        started.append((word, since(seen, posted)))
        if end is not None:  # a first wait and its first end in the same pass: both lines, in that order, no entry
            ended.append((end[0], since(end[2], posted)))
        else:
            waits[identifier] = [word, posted]
    ended = closing + ended
    if waits != initial:
        try:
            save(runtime, seat, waits)  # only a change, and first: a crash before the lines loses them, never repeats
        except ValueError:
            _once(service, 'delivery-wait-bound', seat, active=len(initial))
            return
        state['delivery_wait_active'][seat] = frozenset(waits)
    for word, seconds in started:
        service.log('delivery-wait', seat=seat, reason=word, since_post=seconds)
    for word, seconds in ended:
        service.log('delivery-wait-end', seat=seat, outcome=word, since_post=seconds)
    if full:
        _once(service, 'delivery-wait-bound', seat, active=len(waits))
